import hashlib
import json
import sys
from datetime import timedelta

import pytest

from desk import nq_weekly_history as history
from desk import nq_weekly_signal as signal
from tests.test_nq_weekly_signal import LAST, _monday, _rows, _rules, _scheduled_confirmation, _source


def test_contiguous_report_matches_signal_replay_and_ignores_forming_values():
    rows = _rows()[:LAST + 2]
    rows[44]["low"] = 50
    rows[-1] = {"at": rows[-1]["at"], "low": -1}
    cutoff = _scheduled_confirmation(LAST)
    live_replay = signal.view(_source(rows, cutoff), _rules(), cutoff, weeks=LAST + 1)["study"]

    result = history.report(rows, cutoff, _rules())
    assert result["horizons"] == live_replay["horizons"]
    assert result["coverage"]["segments"] == [live_replay["coverage"]]
    assert result["coverage"]["after_confirmation_cutoff_weeks"] == 1
    assert result["coverage"]["missing_weeks"] == 0
    assert result["prior_drawdown"]["unverified_count"] == 2
    assert result["horizons"]["4w"]["severe_additional_decline_count"] == 1


def test_gap_retains_completed_follow_up_and_blocks_later_horizon():
    rows = _rows()[:LAST + 2]
    rows[44]["low"] = 50
    del rows[47]
    result = history.report(rows, _scheduled_confirmation(LAST), _rules())

    coverage = result["coverage"]
    assert coverage["missing_ranges"] == [
        {"first_week": _monday(47).isoformat(), "last_week": _monday(47).isoformat(), "weeks": 1},
    ]
    assert coverage["weeks_without_next_label"] == [_monday(46).isoformat()]
    assert [(segment["first_week"], segment["last_week"]) for segment in coverage["segments"]] == [
        (_monday(0).isoformat(), _monday(45).isoformat()),
        (_monday(48).isoformat(), _monday(LAST).isoformat()),
    ]
    assert coverage["edge_sample_count"] == 2
    edge = result["edges"][0]
    assert edge["week"] == _monday(41).isoformat()
    assert edge["follow_up"]["4w"]["through_week"] == _monday(45).isoformat()
    assert edge["follow_up"]["4w"]["max_additional_decline_pct"] == pytest.approx(100 * (1 - 50 / rows[41]["close"]))
    assert edge["follow_up"]["12w"]["status"] == "unverified"
    assert result["horizons"]["12w"]["observed_count"] == 0
    assert result["horizons"]["12w"]["unverified_count"] == 2
    assert result["horizons"]["12w"]["max_additional_decline_pct"] is None


def test_cli_hash_and_next_open_boundary(tmp_path, monkeypatch, capsys):
    rows = _rows()[:47]
    path = tmp_path / "approved.json"
    raw = json.dumps(rows).encode()
    path.write_bytes(raw)
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps(_rules()), encoding="utf-8")
    closes = _scheduled_confirmation(45)
    before = closes - timedelta(seconds=1)
    for cutoff, status in ((before, "unverified"), (closes, "observed")):
        monkeypatch.setattr(sys, "argv", ["history", str(path), "--as-of", cutoff.isoformat(),
                                        "--settings", str(settings)])
        history.main()
        result = json.loads(capsys.readouterr().out)
        assert result["input_sha256"] == hashlib.sha256(raw).hexdigest()
        assert result["edges"][0]["follow_up"]["4w"]["status"] == status
        assert "bars" not in result


def test_invalid_confirmed_ohlc_and_duplicate_labels_fail():
    cutoff = _scheduled_confirmation(2)
    rows = _rows()[:4]
    with pytest.raises(ValueError, match="unique"):
        history.report([rows[0], *rows], cutoff, _rules())
    rows[0]["close"] = 0
    with pytest.raises(ValueError, match="positive finite"):
        history.report(rows, cutoff, _rules())


def test_prior_drawdown_counts_a_severe_edge_with_full_lookback():
    warmup = [{"at": _monday(i).isoformat(), "open": 98, "high": 99, "low": 97, "close": 98}
              for i in range(-20, 0)]
    rows = _rows()[:LAST + 2]
    rows[22]["high"] = 200
    result = history.report(warmup + rows, _scheduled_confirmation(LAST), _rules())

    prior = result["prior_drawdown"]
    assert prior["observed_count"] == result["coverage"]["edge_sample_count"]
    assert prior["severe_count"] >= 1
    assert prior["unverified_count"] == 0


def test_drop_inconsistent_turns_a_settlement_close_into_a_recorded_gap():
    cutoff = _scheduled_confirmation(LAST)
    rows = _rows()[:LAST + 2]
    rows[44]["low"] = 50
    rows[47]["close"] = rows[47]["high"] + 1          # a quarterly settlement close outside the traded range
    with pytest.raises(ValueError, match="inconsistent"):
        history.report(rows, cutoff, _rules())

    result = history.report(rows, cutoff, _rules(), drop_inconsistent=True)
    expected = history.report(rows[:47] + rows[48:], cutoff, _rules())
    assert result["coverage"]["dropped_inconsistent_weeks"] == [_monday(47).isoformat()]
    assert result["coverage"]["input_weeks"] == len(rows)
    assert result["coverage"]["missing_ranges"] == expected["coverage"]["missing_ranges"]
    assert result["horizons"] == expected["horizons"]
    assert result["edges"] == expected["edges"]


def test_drop_inconsistent_keeps_strict_validation_and_forming_weeks():
    cutoff = _scheduled_confirmation(LAST)
    rows = _rows()[:LAST + 2]
    assert history.report(rows, cutoff, _rules())["coverage"]["dropped_inconsistent_weeks"] == []

    forming = [dict(row) for row in rows]
    forming[-1]["close"] = forming[-1]["high"] + 1    # not yet confirmed: never validated, so never dropped
    assert history.report(forming, cutoff, _rules(), drop_inconsistent=True) == history.report(forming, cutoff, _rules())

    for field, value in (("high", 0), ("low", -1), ("open", float("nan"))):
        malformed = [dict(row) for row in rows]
        malformed[30][field] = value
        with pytest.raises(ValueError, match="positive finite"):
            history.report(malformed, cutoff, _rules(), drop_inconsistent=True)

    duplicated = [dict(row) for row in rows]
    duplicated.insert(31, {**duplicated[30], "close": duplicated[30]["high"] + 1})
    with pytest.raises(ValueError, match="unique and in ascending order"):
        history.report(duplicated, cutoff, _rules(), drop_inconsistent=True)


def test_cli_passes_drop_inconsistent(tmp_path, monkeypatch, capsys):
    rows = _rows()[:LAST + 2]
    rows[47]["close"] = rows[47]["high"] + 1
    path = tmp_path / "approved.json"
    path.write_text(json.dumps(rows))
    cutoff = _scheduled_confirmation(LAST)
    monkeypatch.setattr(sys, "argv", ["history", str(path), "--as-of", cutoff.isoformat(), "--drop-inconsistent"])
    history.main()
    assert json.loads(capsys.readouterr().out)["coverage"]["dropped_inconsistent_weeks"] == [_monday(47).isoformat()]
