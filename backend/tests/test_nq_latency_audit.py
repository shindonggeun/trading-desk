import json
import subprocess
import sys
from pathlib import Path

import pytest

from desk.nq_latency_audit import audit

FIXTURE = Path(__file__).with_name("fixtures") / "nq_latency_audit.json"


@pytest.fixture
def document():
    return json.loads(FIXTURE.read_bytes())


def _run(path):
    return subprocess.run(
        [sys.executable, "-m", "desk.nq_latency_audit", str(path)],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True, encoding="utf-8", check=False,
    )


def test_local_report_measures_original_move_to_first_eligible_receipt():
    command = _run(FIXTURE)
    assert command.returncode == 0 and command.stderr == ""
    result = json.loads(command.stdout)
    assert result["kind"] == "synthetic" and result["criterion_seconds"] == 120
    duplicate, boundary, over, delayed, stale, early, first, proxy, missing_receipt = result["attempts"]
    assert duplicate["status"] == "duplicate_receipt" and duplicate["first_receipt_row"] == 2
    assert duplicate["seconds"] == delayed["seconds"]
    assert boundary["status"] == "within_window"
    assert boundary["movement_at"] == "2026-11-17T15:00:05+00:00"
    assert boundary["seconds"] == {
        "movement_to_receipt": 120.0, "source_to_observation": 5.0,
        "observation_to_judgment": 15.0, "judgment_to_receipt": 85.0,
    }
    assert over["status"] == delayed["status"] == "late"
    assert over["seconds"]["movement_to_receipt"] == 120.000001
    assert delayed["seconds"]["source_to_observation"] == 600.0
    assert stale["status"] == "stale_source" and "seconds" not in stale
    assert not stale["weekend_reopen_first_bar"]  # Sunday's fetch does not relabel Friday's bar
    assert early["weekend_reopen_first_bar"] and early["status"] == "unconfirmed_bar"
    assert first["weekend_reopen_first_bar"] and first["status"] == "within_window"
    assert first["bar_confirmed_at"] == "2026-11-22T23:01:06+00:00"
    assert first["seconds"]["movement_to_receipt"] == 119.0
    assert proxy["status"] == missing_receipt["status"] == "missing_evidence"
    assert proxy["fields"] == ["movement_at"] and missing_receipt["fields"] == ["received_at"]


@pytest.mark.parametrize(("key", "value", "status"), [
    ("source_at", None, "missing_evidence"),
    ("judged_at", None, "missing_evidence"),
    ("observed_at", "2026-11-17T14:59:59Z", "invalid_timeline"),
    ("received_at", "2026-11-17T15:00:39Z", "invalid_timeline"),
    ("movement_at", "2026-11-17T15:00:41Z", "invalid_timeline"),
    ("movement_at", "2026-11-14T15:00:05Z", "outside_cme_session"),
    ("source_at", "2026-11-17T14:59:09.999999Z", "stale_source"),
    ("source_at", "2026-11-17T14:59:10Z", "within_window"),
])
def test_bad_or_stale_evidence_does_not_model_delivery(document, key, value, status):
    row = {**document["events"][1], key: value}
    result, = audit({**document, "events": [row]})["attempts"]
    assert result["status"] == status
    if status != "within_window":
        assert "seconds" not in result


def test_claiming_completion_early_or_using_the_wrong_bar_end_is_not_evidence(document):
    event = document["events"][6]
    early = {**event, "bar": {**event["bar"], "confirmed_at": "2026-11-22T23:00:59Z"}}
    wrong = {**event, "source_at": "2026-11-22T23:00:59Z"}
    rows = audit({**document, "events": [early, wrong, event]})["attempts"]
    assert [row["status"] for row in rows] == ["unconfirmed_bar", "bar_source_time_mismatch", "within_window"]


def test_conflicting_event_anchor_cannot_be_a_duplicate(document):
    document["events"][0]["movement_at"] = "2026-11-17T15:00:06Z"
    with pytest.raises(ValueError, match="conflicting movement"):
        audit(document)


@pytest.mark.parametrize("invalid", [
    '{"schema_version":1,"schema_version":1}',
    '{"schema_version":1,"kind":"operating","evidence":"fixture","events":[]}',
])
def test_invalid_inputs_have_no_report(tmp_path, invalid):
    path = tmp_path / "invalid.json"
    path.write_text(invalid, encoding="utf-8")
    command = _run(path)
    assert command.returncode == 2 and command.stdout == ""
    assert "error:" in command.stderr
