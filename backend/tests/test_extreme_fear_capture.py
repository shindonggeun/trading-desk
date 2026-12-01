import hashlib
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from desk import extreme_fear_capture as capture
from desk import extreme_fear_reports as reports
from tests.test_extreme_fear_reports import _synthetic

FIXTURE = Path(__file__).with_name("fixtures") / "extreme_fear_capture_cases.json"


def _raw(value):
    return json.dumps(value).encode("utf-8")


def test_example_cli_keeps_prelisting_and_capture_notes_separate():
    result = subprocess.run(
        [sys.executable, "-m", "desk.extreme_fear_capture", str(FIXTURE)],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, encoding="utf-8", check=False,
    )
    assert result.returncode == 0 and result.stderr == ""
    report = json.loads(result.stdout)
    assert report["dataset"] is None and report["as_of"] is None
    assert report["rules_sha256"] == reports._rules_hash()
    rows = report["comparisons"]
    assert [row["reason"] for row in rows] == [
        "capture_date_unknown", "capture_symbol_unknown", "before_inception",
        "approved_point_in_time_data_unavailable",
    ]
    assert all(row["status"] == "unverified" and row["episode"] is None for row in rows)
    assert rows[-1]["capture_note"] == "holding_period_not_elapsed"


def test_exact_symbol_and_day_conditions_group_with_existing_episode_starts():
    raw = _synthetic()
    for i, bar in enumerate(raw["prices"]["SOXL"]):
        bar.update(open=100 - i, high=102 - i, low=99 - i, close=100 - i)
    raw["prices"]["KORU"] = [
        {**bar, "open": 90 + i, "high": 92 + i, "low": 89 + i, "close": 90 + i}
        for i, bar in enumerate(raw["prices"]["SOXL"])
    ]
    for i in (15, 16, 18, 20):
        raw["cnn"][i]["value"] = 10
    raw["cnn"].pop(17)  # no confirmed break of the episode across an unknown day
    days = [date.fromisoformat(session["date"]) for session in raw["sessions"]]
    data = reports.load_input(_raw(raw))
    claims = [capture.Capture("SOXL", days[i]) for i in range(15, 21)]
    claims += [capture.Capture("KORU", days[15]), capture.Capture("SOXL", date(2024, 10, 12))]
    result = capture.compare(claims, data)
    first, adjacent, missing, after_gap, mismatch, new, other_symbol, wrong_day = result["comparisons"]
    assert result["dataset"]["kind"] == "synthetic"
    assert first["status"] == adjacent["status"] == after_gap["status"] == new["status"] == "matched"
    assert first["episode"] == {"status": "first", "start_date": days[15].isoformat()}
    assert adjacent["episode"] == after_gap["episode"] == {"status": "grouped", "start_date": days[15].isoformat()}
    assert new["episode"] == {"status": "first", "start_date": days[20].isoformat()}
    assert missing["status"] == "unverified" and missing["reason"] == "condition_evidence_missing"
    assert missing["conditions"]["cnn"]["reason"] == "no_same_session_fixing"
    assert mismatch["status"] == other_symbol["status"] == "not_matched"
    assert mismatch["conditions"]["cnn"]["status"] == "not_matched"
    assert other_symbol["conditions"]["rsi"]["status"] == "not_matched"
    assert wrong_day["reason"] == "session_not_in_dataset"
    selected = reports.build(_raw(raw), "SOXL")["signal_history"]
    assert {row["signal_date"] for row in selected} == {days[15].isoformat(), days[20].isoformat()}
    assert not {"strategies", "signal_history", "outcomes"} & result.keys()
    assert all("outcomes" not in row for row in result["comparisons"])


def test_publication_and_cutoff_never_fill_in_missing_proof():
    raw = _synthetic()
    sessions = raw["sessions"]
    # Terminate the dataset clock before the second session has completed.
    raw["as_of"] = sessions[17]["opens_at"]
    raw["cnn"][16]["available_at"] = sessions[17]["closes_at"]
    raw["vix"][16]["value"] = 25  # a known failing condition does not fill the publication gap
    claims = [capture.Capture("SOXL", date.fromisoformat(sessions[i]["date"])) for i in (16, 17)]
    first, second = capture.compare(claims, reports.load_input(_raw(raw)))["comparisons"]
    assert first["status"] == "unverified"
    assert first["conditions"]["cnn"]["reason"] == "no_same_session_fixing"
    assert first["conditions"]["vix"]["status"] == "not_matched"
    assert second["reason"] == "session_not_completed_at_cutoff"
    # Moving the cutoff beyond the later release still cannot use the original
    # day's value after its allowed next-close publication window.
    raw["as_of"] = sessions[18]["opens_at"]
    first = capture.compare(claims, reports.load_input(_raw(raw)))["comparisons"][0]
    assert first["conditions"]["cnn"]["reason"] == "publication_after_window"


@pytest.mark.parametrize("row", [
    {"symbol": "NQ=F", "date": "2024-11-05"},
    {"symbol": "SOXL", "date": "20241105"},
    {"symbol": "SOXL", "date": "2024-11-05T10:00:00Z"},
    {"symbol": "SOXL", "date": "2024-11-05", "note": "winner"},
    {"symbol": "SOXL", "date": "2024-11-05", "raw": "text"},
])
def test_only_normalized_capture_fields_are_accepted(row):
    with pytest.raises(ValueError, match=r"records\[0\]"):
        capture.load_captures(_raw({"schema_version": 1, "records": [row]}))


@pytest.mark.parametrize("note", ["observation_complete", "not_entered"])
def test_capture_observation_labels_do_not_become_a_verified_outcome(note):
    rows = [{"symbol": "SOXL", "date": "2024-11-05", "note": note}]
    claims = capture.load_captures(_raw({"schema_version": 1, "records": rows}))
    row, = capture.compare(claims)["comparisons"]
    assert row["capture_note"] == note and row["status"] == "unverified"


def test_pinned_replay_cli_joins_both_etfs_and_keeps_strategy_scope(tmp_path):
    raw = _synthetic()
    raw["cnn"][17]["value"] = 10  # adjacent match in the same episode
    raw["cnn"].pop(18)  # unverifiable capture row
    first, grouped, missing = [raw["sessions"][i]["date"] for i in (16, 17, 18)]
    dataset_raw = _raw(raw)
    digest = hashlib.sha256(dataset_raw).hexdigest()
    capture_raw = _raw({"schema_version": 1, "records": [
        {"symbol": "SOXL", "date": first},
        {"symbol": "SOXL", "date": grouped},
        {"symbol": "SOXL", "date": missing},
        {"symbol": "KORU", "date": first},
        {"symbol": "KORU", "date": "2009-11-05"},
    ]})
    dataset_file = tmp_path / "dataset.json"
    dataset_file.write_bytes(dataset_raw)
    captures_file = tmp_path / "captures.json"
    captures_file.write_bytes(capture_raw)
    cmd = [sys.executable, "-m", "desk.extreme_fear_capture", str(captures_file),
           "--dataset", str(dataset_file), "--replay", digest]

    def run():
        return subprocess.run(cmd, cwd=FIXTURE.parents[2], capture_output=True, encoding="utf-8", check=False)

    result = run()
    assert result.returncode == 0 and not result.stderr
    assert run().stdout == result.stdout
    output = json.loads(result.stdout)
    assert output["dataset"]["kind"] == "synthetic"
    assert output["dataset"]["sha256"] == digest
    assert output["dataset"]["sources"]["cnn"]["version"] == "fixture"
    assert output["rules_sha256"] == reports._rules_hash()
    assert output["replay"]["capture_sha256"] == hashlib.sha256(capture_raw).hexdigest()
    rows = output["comparisons"]
    assert rows[1]["episode"] == {"status": "grouped", "start_date": first}
    assert rows[2]["reason"] == "condition_evidence_missing"
    assert rows[4]["reason"] == "before_inception"
    for symbol, joined in output["replay"]["symbols"].items():
        standalone = reports.build(dataset_raw, symbol)
        assert joined["strategies"] == standalone["strategies"]
        assert {"triple", "rsi_only", "buy_hold"} <= joined["strategies"].keys()
        assert joined["signal_history"] == standalone["signal_history"]
        signal, = joined["signal_history"]
        assert signal["signal_date"] == first
        assert signal["entry_date"] == grouped
        assert signal["outcomes"]["5"]["status"] == "complete"
        assert signal["outcomes"]["252"]["status"] == "immature"

    dataset_file.write_bytes(dataset_raw + b"\n")
    changed = run()
    assert changed.returncode == 2 and not changed.stdout
    assert "dataset SHA-256 does not match" in changed.stderr


def test_historical_capture_uses_full_strategy_overlap_rules(monkeypatch):
    raw = _synthetic()
    for i, bar in enumerate(raw["prices"]["SOXL"]):
        bar.update(open=100 - i, high=102 - i, low=99 - i, close=100 - i)
    for i in (18, 20):
        raw["cnn"][i]["value"] = 10
    day = raw["sessions"][18]["date"]
    dataset_raw = _raw(raw)
    monkeypatch.setattr(capture.research, "_HISTORY_LIMIT", 1)
    standalone = reports.build(dataset_raw, "SOXL")
    assert standalone["signal_history"][0]["signal_date"] > day
    captures = _raw({"schema_version": 1, "records": [{"symbol": "SOXL", "date": day}]})
    output = capture.replay(captures, dataset_raw, hashlib.sha256(dataset_raw).hexdigest())
    joined = output["replay"]["symbols"]["SOXL"]
    assert joined["strategies"] == standalone["strategies"]
    signal, = joined["signal_history"]
    assert signal["signal_date"] == day
    assert signal["outcomes"]["5"]["status"] == "overlap_skipped"


def test_capture_rejects_duplicate_session_date_keys():
    raw = b'{"schema_version":1,"records":[{"symbol":"SOXL","date":"2009-11-05","date":"2024-11-05"}]}'
    with pytest.raises(ValueError, match="duplicate JSON key"):
        capture.load_captures(raw)


def test_pinned_replay_skips_an_unfillable_open_without_occupying_the_horizon():
    raw = _synthetic()
    raw["cost_bps"] = 25
    sessions = raw["sessions"]
    for i, bar in enumerate(raw["prices"]["SOXL"]):
        price = 100 - i
        bar.update(open=price, high=price + 1, low=price - 1, close=price)
    raw["cnn"] = [{**raw["cnn"][i], "value": value} for i, value in ((16, 10), (18, 11), (19, 10))]
    raw["vix"] = [raw["vix"][i] for i in (16, 18, 19)]
    raw["prices"]["SOXL"][17]["open_fillable"] = False

    claims = _raw({"schema_version": 1, "records": [{"symbol": "SOXL", "date": sessions[i]["date"]} for i in (16, 19)]})
    body = _raw(raw)
    joined = capture.replay(claims, body, hashlib.sha256(body).hexdigest())["replay"]["symbols"]["SOXL"]
    later, first = joined["signal_history"]
    assert first["entry_date"] == sessions[17]["date"]
    assert first["scheduled_entry_at"] == reports._timestamp(sessions[17]["opens_at"]).isoformat()
    assert first["outcomes"]["5"]["status"] == "not_entered"
    assert first["outcomes"]["5"]["entry_reason"] == "opening_unfilled"
    assert first["outcomes"]["5"]["return_pct"] is None
    assert later["entry_date"] == sessions[20]["date"]
    outcome = later["outcomes"]["5"]
    assert outcome["status"] == "complete" and outcome["exit_date"] == sessions[24]["date"]
    assert outcome["return_pct"] == pytest.approx(100 * (76 * .9975 / (80 * 1.0025) - 1))

    strategies = joined["strategies"]
    triple = strategies["triple"]["horizons"]["5"]
    assert (triple["n"], triple["not_entered"], triple["unfilled"], triple["overlap_skipped"]) == (1, 1, 1, 0)
    assert strategies["rsi_only"]["horizons"]["5"]["unfilled"] == 1
    baseline = strategies["buy_hold"]["horizons"]["5"]
    assert (baseline["n"], baseline["unfilled"], baseline["overlap_skipped"]) == (1, 1, 1)
