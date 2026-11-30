import json
import sys
from datetime import UTC, date, datetime, timedelta

import pytest

from desk import krx, market_diagnosis
from tests.test_api import OWNER, PASSWORD, _client

FRIDAY = date(2026, 11, 27)
THURSDAY = FRIDAY - timedelta(days=1)
MONDAY = FRIDAY - timedelta(days=4)
HOLIDAY = MONDAY + timedelta(days=2)
AFTER_RELEASE = datetime(2026, 11, 26, 23, 30, tzinfo=UTC)
ROUTE = "/api/market/diagnosis"


def _export(sessions, rows, *, as_of=THURSDAY, breadth=None, pbr=None, baseline_start=date(2024, 1, 1)):
    header = {"version": 1, "index": "kospi", "sessions": sessions, "as_of": as_of,
              "breadth_source": breadth, "pbr_source": pbr, "baseline_start": baseline_start}
    return [json.dumps(row, default=str) for row in (header, *rows)]


def test_breadth_uses_point_in_time_members_and_day_weighting_with_a_holiday_and_gaps():
    sessions = [d for d in krx.open_days(date(2025, 9, 1), FRIDAY) if d != HOLIDAY]
    flat = {ticker: (10, 5) for ticker in ("A", "B", "OUT", "IN")}
    rows = [{"date": day, "bars": flat} for day in sessions if day < MONDAY]
    members = ["A", "B", "IN", "NEW"]
    rows.extend([
        {"date": MONDAY, "members": members,
         "bars": {"A": (11, 5), "B": (10, 4), "OUT": (50, 1), "IN": (12, 3), "NEW": (20, 2)}},
        {"date": MONDAY + timedelta(days=1), "members": members,
         "bars": {"A": (12, 5), "B": (10, 5), "IN": None, "NEW": (20, 2)}},
        {"date": THURSDAY, "members": members,
         "bars": {"A": (12, 5), "B": (10, 0), "IN": (30, 1), "NEW": (20, 2)}},
        {"date": FRIDAY, "members": members, "bars": {"A": (100, 1)}},
    ])
    snapshot = market_diagnosis.build(_export(sessions, rows, breadth="Approved fixture"))
    week = snapshot.breadth[-1]
    assert (week.week, week.as_of, week.partial) == (MONDAY, THURSDAY, True)
    assert week.coverage.model_dump() == {"observed_days": 3, "expected_days": 3}
    assert (week.sample_size, week.eligible_members) == (6, 12)
    assert week.high_pct == pytest.approx((2 / 3 * 100 + 50) / 3)
    assert week.low_pct == pytest.approx(2 / 3 * 100 / 3)
    assert week.value == pytest.approx(50 / 3)


def test_a_record_requires_252_sessions_and_expires_when_the_previous_extreme_leaves():
    window = market_diagnosis.PriceWindow()
    assert window.push(0, 500, 1) is None
    for i in range(1, 251):
        assert window.push(i, 20, 10) is None
    assert window.push(251, 21, 9) == (False, False)
    assert window.push(252, 22, 8) == (True, True)
    assert window.push(254, 23, 7) is None


def _pbr_export():
    days = [
        date(2024, 1, 2), date(2024, 1, 3),
        date(2026, 11, 9), date(2026, 11, 10),
        date(2026, 11, 16), date(2026, 11, 17),
        MONDAY, MONDAY + timedelta(days=1), HOLIDAY, THURSDAY, FRIDAY,
    ]
    values = (1, 3, 100, None, 3, 5, 5, 6, 0, 7, 1000)
    return _export(days, [{"date": d, "pbr": v} for d, v in zip(days, values, strict=True)],
                   pbr="Official index PBR fixture")


def test_pbr_baseline_ignores_future_partial_and_missing_weeks_and_is_range_invariant(tmp_path):
    snapshot = market_diagnosis.build(_pbr_export())
    path = tmp_path / "kospi.json"
    market_diagnosis.publish(snapshot, path)
    reader = market_diagnosis.Diagnosis(path)
    views = [reader.read("kospi", span, AFTER_RELEASE) for span in ("1y", "3y", "max")]
    assert [len(v["pbr"]["series"]) for v in views] == [3, 4, 4]
    assert all(v["pbr"]["baseline"] == views[0]["pbr"]["baseline"] for v in views)
    baseline = views[0]["pbr"]["baseline"]
    assert (baseline.start, baseline.end, baseline.count) == (date(2024, 1, 1), date(2026, 11, 17), 2)
    assert (baseline.sd, baseline.mean, baseline.minus_1sd, baseline.plus_1sd) == (1, 3, 2, 4)
    assert (baseline.minus_2sd, baseline.plus_2sd) == (1, 5)
    pbr = views[0]["pbr"]
    assert pbr["status"] == "ok" and views[0]["breadth"]["status"] == "missing"
    assert pbr["latest"].value == 6 and pbr["latest"].partial
    assert pbr["latest"].coverage.model_dump() == {"observed_days": 3, "expected_days": 4}
    assert reader.read("kospi", "1y", datetime(2026, 11, 30, 0, 30, tzinfo=UTC))["pbr"]["status"] == "stale"
    early = market_diagnosis.build(_pbr_export(), date(2026, 11, 16))
    assert early.pbr[-1].partial and early.pbr[-1].value == 3
    market_diagnosis.publish(early, path)
    early_view = market_diagnosis.Diagnosis(path).read("kospi", "max", AFTER_RELEASE)
    assert early_view["pbr"]["baseline"].count == 1
    assert early_view["pbr"]["baseline"].reason == "insufficient_weeks"
    assert early_view["pbr"]["interpretation"] is None


def test_valid_zero_and_null_week_and_stale_cutoff_are_distinct(tmp_path):
    path = tmp_path / "kospi.json"
    previous_week = MONDAY - timedelta(days=7)
    sessions = [d for d in krx.open_days(date(2025, 9, 1), FRIDAY)]
    rows = [{"date": d, "bars": {"A": (10, 5)}} for d in sessions if d <= THURSDAY]
    rows[sessions.index(THURSDAY)]["members"] = ["A"]
    snapshot = market_diagnosis.build(_export(sessions, rows, breadth="Approved fixture"))
    market_diagnosis.publish(snapshot, path)
    reader = market_diagnosis.Diagnosis(path)
    breadth = reader.read("kospi", "1y", AFTER_RELEASE)["breadth"]
    assert breadth["latest"].value == 0 and breadth["status"] == "ok"
    old_week = next(p for p in breadth["series"] if p.week == previous_week)
    assert old_week.value is None and old_week.as_of is None

    # At the release boundary a previously current Wednesday is stale when Thursday is missing.
    wednesday = THURSDAY - timedelta(days=1)
    rows[sessions.index(THURSDAY)].pop("members")
    rows[sessions.index(wednesday)]["members"] = ["A"]
    market_diagnosis.publish(market_diagnosis.build(_export(sessions, rows, breadth="Approved fixture")), path)
    reader = market_diagnosis.Diagnosis(path)
    assert reader.read("kospi", "max", AFTER_RELEASE - timedelta(seconds=1))["breadth"]["status"] == "ok"
    assert reader.read("kospi", "max", AFTER_RELEASE)["breadth"]["status"] == "stale"


def test_cached_snapshot_refreshes_and_invalid_or_unknown_sources_fail_closed(tmp_path):
    path = tmp_path / "kospi.json"
    reader = market_diagnosis.Diagnosis(path)
    assert reader.read("kospi", "3y", AFTER_RELEASE)["pbr"]["status"] == "missing"
    market_diagnosis.publish(market_diagnosis.build(_pbr_export()), path)
    assert reader.read("kospi", "max", AFTER_RELEASE)["pbr"]["status"] == "missing"
    reader.cache.clear()  # represents expiry
    assert reader.read("kospi", "1y", AFTER_RELEASE)["pbr"]["status"] == "ok"
    assert reader.read("nasdaq100", "1y", AFTER_RELEASE)["pbr"]["status"] == "unsupported"
    path.write_text('{"index": "sp500"}', encoding="utf-8")
    reader.cache.clear()
    assert reader.read("kospi", "1y", AFTER_RELEASE)["pbr"]["status"] == "missing"


def test_cli_keeps_previous_snapshot_if_input_cannot_be_built(tmp_path, monkeypatch):
    source, output = tmp_path / "export.jsonl", tmp_path / "market-diagnosis" / "kospi.json"
    lines = _pbr_export()
    source.write_text("\n".join(lines), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["market_diagnosis", "--input", str(source), "--out", str(output)])
    market_diagnosis.main()
    snapshot = output.read_bytes()
    assert market_diagnosis.Snapshot.model_validate_json(snapshot).pbr[-1].value == 6

    source.write_text("\n".join([*lines[:2], *lines[1:]]), encoding="utf-8")
    with pytest.raises(ValueError, match="unique exchange sessions"):
        market_diagnosis.main()
    assert output.read_bytes() == snapshot


def test_diagnosis_route_requires_session_validates_query_and_serializes_latest(db_url, monkeypatch, tmp_path):
    path = tmp_path / "kospi.json"
    market_diagnosis.publish(market_diagnosis.build(_pbr_export()), path)
    monkeypatch.setattr(market_diagnosis, "DEFAULT_PATH", path)
    read = market_diagnosis.Diagnosis.read
    monkeypatch.setattr(market_diagnosis.Diagnosis, "read",
                        lambda reader, index, span: read(reader, index, span, AFTER_RELEASE))
    with _client(db_url, login=False) as client:
        assert client.get(ROUTE).status_code == 401
        assert client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD}).status_code == 204
        response = client.get(ROUTE, params={"index": "kospi", "range": "max"})
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "private, no-store"
        out = response.json()
        assert out["as_of"] == THURSDAY.isoformat() and out["range"] == "max"
        assert out["pbr"]["latest"]["value"] == 6 and out["pbr"]["baseline"]["mean"] == 3
        assert out["breadth"]["status"] == "missing" and out["breadth"]["latest"] is None
        for index in ("nasdaq100", "sp500"):
            item = client.get(ROUTE, params={"index": index}).json()
            assert item["index"] == index and item["pbr"]["status"] == item["breadth"]["status"] == "unsupported"
            assert item["pbr"]["series"] == [] and item["breadth"]["series"] == []
        assert client.get(ROUTE, params={"index": "../../x"}).status_code == 422
        assert client.get(ROUTE, params={"range": "5y"}).status_code == 422
