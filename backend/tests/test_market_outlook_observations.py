from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest

from desk.market_outlook import MarketOutlook
from desk.market_outlook_observations import ObservationArchive
from tests.test_market_outlook import LAST_CLOSE, NOW, RECOVERY, VIX_DOWN, _candles, _evidence, _measure


def _row(*, day=LAST_CLOSE, published=None, revised=None, fetched=None, value=64, direction="positive"):
    published = published if published is not None else day + timedelta(minutes=5)
    return {
        "session": day.date().isoformat(),
        "observed_at": day.isoformat(),
        "published_at": published.isoformat(),
        "revised_at": revised.isoformat() if revised is not None else None,
        "fetched_at": (fetched or revised or published).isoformat(),
        "value": value,
        "direction": direction,
    }


def _series(*rows):
    return {"source": "synthetic observation", "observations": rows}


def _load(tmp_path, **series):
    path = tmp_path / "observations.json"
    path.write_text(json.dumps({"version": 1, **series}), encoding="utf-8")
    return ObservationArchive.load(path)


def _read(archive, as_of=NOW, **sources):
    service = MarketOutlook(candles=_candles(RECOVERY, VIX_DOWN), observations=archive,
                            clock=lambda: as_of, **sources)
    return asyncio.run(service.read())


def test_publication_and_desk_capture_bound_the_regime(tmp_path):
    publication = NOW + timedelta(minutes=1)
    fetched = publication + timedelta(minutes=1)
    archive = _load(
        tmp_path,
        breadth=_series(_row()),
        credit_spread=_series(_row(published=publication, fetched=fetched, value=345, direction="negative")),
    )
    for as_of in (NOW, publication):
        result = _read(archive, as_of)
        assert result["as_of"] == as_of.isoformat()
        assert result["regime"]["state"] == "recovery_watch"
        credit = _evidence(result)["credit_spread"]
        assert (credit["status"], credit["reason"]) == ("missing", "no_observation")
        assert credit["value"] is credit["observed_at"] is credit["fetched_at"] is None

    result = _read(archive, fetched)
    assert result["regime"]["state"] == "undetermined"
    assert result["regime"]["opposing"] == ["credit_spread"]
    credit = _evidence(result)["credit_spread"]
    assert (credit["status"], credit["unit"], credit["value"]) == ("available", "bps", 345)
    assert credit["observed_at"] == LAST_CLOSE.isoformat()
    assert credit["fetched_at"] == fetched.isoformat()
    assert credit["source"] == "synthetic observation"


def test_latest_session_and_then_latest_visible_revision_win(tmp_path):
    original = LAST_CLOSE + timedelta(minutes=5)
    correction = NOW + timedelta(minutes=1)
    gathered = correction + timedelta(minutes=1)
    older_session = LAST_CLOSE - timedelta(days=1)
    later_session = NOW.replace(hour=21)
    archive = _load(tmp_path, breadth=_series(
        _row(day=later_session, value=71),
        _row(revised=correction, fetched=gathered, value=20, direction="negative"),
        _row(day=older_session, revised=NOW, value=88),
        _row(published=original, value=64),
    ))
    for as_of in (NOW, correction):
        result = _read(archive, as_of)
        assert _evidence(result)["breadth"]["value"] == 64
        assert result["regime"]["state"] == "recovery_watch"

    result = _read(archive, gathered)
    assert _evidence(result)["breadth"]["value"] == 20
    assert result["regime"]["state"] == "undetermined"
    assert _evidence(_read(archive, later_session + timedelta(minutes=5)))["breadth"]["value"] == 71


def test_revision_cannot_reuse_original_publication_instant_without_original_row(tmp_path):
    publication = LAST_CLOSE + timedelta(minutes=5)
    same_instant = publication.astimezone(UTC)
    with pytest.raises(ValueError, match="publication order"):
        _load(tmp_path, breadth=_series(
            _row(published=publication, revised=same_instant, value=20, direction="negative"),
        ))


def test_explicit_missing_revision_does_not_fall_back_to_another_value(tmp_path):
    older_session = LAST_CLOSE - timedelta(days=1)
    archive = _load(tmp_path, breadth=_series(
        _row(day=older_session, value=52),
        _row(),
        _row(revised=NOW, value=None, direction=None),
    ))
    result = _read(archive)
    breadth = _evidence(result)["breadth"]
    assert (breadth["status"], breadth["reason"], breadth["value"]) == ("missing", "no_observation", None)
    assert result["regime"]["state"] == "undetermined"


def test_absent_series_is_disabled_and_existing_callable_takes_precedence(tmp_path):
    for archive in (None, _load(tmp_path)):
        result = _read(archive)
        for name in ("breadth", "credit_spread"):
            indicator = _evidence(result)[name]
            assert (indicator["status"], indicator["reason"]) == ("disabled", "source_unconfigured")

    archive = _load(tmp_path, breadth=_series(_row(value=28, direction="negative")))
    result = _read(archive, breadth=_measure(65, source="callable fixture"))
    assert _evidence(result)["breadth"]["value"] == 65
    assert _evidence(result)["breadth"]["source"] == "callable fixture"
    assert _evidence(result)["credit_spread"]["status"] == "disabled"
    assert result["regime"]["state"] == "recovery_watch"


def test_short_session_observation_can_enter_after_the_conservative_cutoff(tmp_path):
    closed = datetime(2026, 11, 27, 18, tzinfo=UTC)  # 추수감사절 다음 날 13:00 ET
    regular_close = closed + timedelta(hours=3)
    row = _row(day=closed, fetched=regular_close)
    archive = _load(tmp_path, breadth=_series(row))
    assert _evidence(_read(archive, regular_close - timedelta(seconds=1)))["breadth"]["status"] == "missing"
    breadth = _evidence(_read(archive, regular_close))["breadth"]
    assert (breadth["status"], breadth["observed_at"]) == ("available", closed.isoformat())

    with pytest.raises(ValueError, match="session close"):
        _load(tmp_path, breadth=_series({**row, "fetched_at": closed.isoformat()}))


@pytest.mark.parametrize("change", [
    {"session": 20261120},
    {"session": "2026-11-26"},  # NYSE Thanksgiving
    {"session": "2026-11-22"},  # Sunday
    {"session": "2026-11-19"},  # Open, but different from the observed trading date
    {"observed_at": "2026-11-20T15:59:59-05:00"},
    {"observed_at": "2026-11-20T16:00:00"},
    {"published_at": "2026-11-20T15:59:59-05:00"},
    {"revised_at": "2026-11-20T16:04:59-05:00"},
    {"revised_at": "2026-11-20T16:05:01-05:00"},
    {"fetched_at": "2026-11-20T16:04:59-05:00"},
    {"fetched_at": 1795208400},
    {"value": True},
    {"value": "64"},
    {"value": float("nan")},
    {"value": float("inf")},
    {"value": -0.1},
    {"value": 100.1},
    {"value": None},
    {"direction": None},
    {"direction": "up"},
    {"another_value": 64},
])
def test_invalid_observation_cannot_enter_archive(tmp_path, change):
    with pytest.raises(ValueError, match="breadth observation 1"):
        _load(tmp_path, breadth=_series({**_row(), **change}))


@pytest.mark.parametrize(("rows", "reason"), [
    ((_row(), _row(value=11)), "duplicate publication"),
    ((_row(), _row(published=LAST_CLOSE, revised=NOW)), "inconsistent initial publication"),
])
def test_ambiguous_revisions_are_rejected(tmp_path, rows, reason):
    with pytest.raises(ValueError, match=reason):
        _load(tmp_path, breadth=_series(*rows))


@pytest.mark.parametrize("content", ['{"version": true}', '{"version": 2}', '{"version": 1, "version": 1}'])
def test_archive_has_one_integer_version(tmp_path, content):
    path = tmp_path / "observations.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError):
        ObservationArchive.load(path)
