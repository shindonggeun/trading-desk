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
