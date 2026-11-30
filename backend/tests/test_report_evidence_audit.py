import json
import subprocess
import sys
from pathlib import Path

import pytest

from desk.report_evidence_audit import audit

FIXTURE = Path(__file__).with_name("fixtures") / "report_evidence_audit.json"


@pytest.fixture
def document():
    return json.loads(FIXTURE.read_bytes())


def _run(path):
    return subprocess.run(
        [sys.executable, "-m", "desk.report_evidence_audit", str(path)], cwd=Path(__file__).resolve().parents[1],
        capture_output=True, encoding="utf-8", check=False,
    )


def test_offline_report_reconciles_slots_generation_device_receipts_and_retries():
    result = _run(FIXTURE)
    assert result.returncode == 0 and result.stderr == ""
    report = json.loads(result.stdout)
    assert report["kind"] == "synthetic"
    assert report["dates_without_slots"] == ["2026-11-23"]
    friday, sat_daily, sat_weekly, sunday, tuesday, wednesday = report["slots"]
    assert friday["slot"] == "daily:2026-11-19"
    assert friday["due_kst"] == "2026-11-20T06:40:00+09:00"
    assert friday["generation"]["status"] == "single" and len(friday["generation"]["records"]) == 1
    assert friday["attempts"]["status"] == "retried"
    assert [r["outcome"] for r in friday["attempts"]["records"]] == ["busy", "made"]
    assert friday["receipts"][0]["status"] == "single"
    assert sat_daily["due_date_kst"] == sat_weekly["due_date_kst"] == "2026-11-21"
    assert (sat_daily["kind"], sat_weekly["kind"], sunday["kind"]) == ("daily", "weekly", "next_week")
    assert sat_daily["generation"]["status"] == sat_weekly["generation"]["status"] == "single"
    assert sat_weekly["receipts"][0]["status"] == "duplicate"
    assert len(sat_weekly["receipts"][0]["records"]) == 2
    assert sunday["generation"]["status"] == "duplicate"
    assert [receipt["status"] for receipt in sunday["receipts"]] == ["single", "single"]
    assert sunday["receipts"][1]["records"][0]["received_date_kst"] == "2026-11-23"
    assert tuesday["generation"]["status"] == "single"
    assert tuesday["receipts"][0]["status"] == "missing_at_cutoff"
    assert wednesday["generation"]["status"] == "missing"
    assert wednesday["receipts"] == [] and wednesday["attempts"]["status"] == "retried"
    assert sorted(item["code"] for item in report["diagnostics"]) == [
        "duplicate_evidence_row", "duplicate_evidence_row", "manual_report",
        "receipt_before_generation", "receipt_for_excluded_report", "receipt_unknown_report",
    ]


def test_partial_sources_prove_observation_but_not_exact_counts_or_absence(document):
    document["coverage"] = dict.fromkeys(document["coverage"], False)
    friday, _, saturday, sunday, tuesday, wednesday = audit(document)["slots"]
    assert friday["generation"]["status"] == friday["receipts"][0]["status"] == "observed"
    assert friday["attempts"]["status"] == "retried"
    assert saturday["receipts"][0]["status"] == sunday["generation"]["status"] == "duplicate"
    assert tuesday["receipts"][0]["status"] == wednesday["generation"]["status"] == "unverified"


@pytest.mark.parametrize(("as_of", "status"), [
    ("2026-11-22T17:59:59+09:00", "not_due"),
    ("2026-11-23T14:00:00+09:00", "pending"),
    ("2026-11-23T14:00:01+09:00", "missing"),
])
def test_absence_uses_scheduler_window_not_wall_clock_midnight(document, as_of, status):
    document.update(start_date_kst="2026-11-22", end_date_kst="2026-11-22", as_of=as_of,
                    generation=[], receipts=[], attempts=[])
    row, = audit(document)["slots"]
    assert row["generation"]["status"] == status and row["receipts"] == []


def test_wrong_slot_kind_early_generation_and_late_completion_stay_distinct(document):
    document["generation"] += [
        {"report_id": "early", "slot": "weekly:2026-11-21", "kind": "weekly", "at": "2026-11-21T09:59:00+09:00"},
        {"report_id": "mismatch", "slot": "weekly:2026-11-21", "kind": "daily", "at": "2026-11-21T10:03:00+09:00"},
        {"report_id": "late", "slot": "daily:2026-11-24", "kind": "daily", "at": "2026-11-26T02:41:00+09:00"},
    ]
    result = audit(document)
    assert {"before_slot_due", "report_kind_mismatch"} <= {item["code"] for item in result["diagnostics"]}
    assert result["slots"][2]["generation"]["status"] == "single"
    late, = result["slots"][-1]["generation"]["records"]
    assert late["created_after_retry_window"] and late["created_date_kst"] == "2026-11-26"


def test_two_made_records_are_multiple_attempts_without_retry_evidence(document):
    document["attempts"][0]["outcome"] = "made"
    assert audit(document)["slots"][0]["attempts"]["status"] == "multiple_attempts"


@pytest.mark.parametrize(("key", "value", "match"), [
    ("as_of", "2026-11-25T01:30:00", "UTC offset"),
    ("as_of", "2026-11-20T07:40:00+09:00", "evidence is after as_of"),
    ("start_date_kst", "2026-11-26", "must not follow"),
    ("coverage", {"generation": True, "receipts": "true", "attempts": False}, "booleans"),
])
def test_invalid_cutoff_and_coverage_are_rejected(document, key, value, match):
    document[key] = value
    with pytest.raises(ValueError, match=match):
        audit(document)


def test_conflicting_report_id_cannot_be_merged(document):
    document["generation"][1]["at"] = "2026-11-20T07:51:00+09:00"
    with pytest.raises(ValueError, match="conflicting records"):
        audit(document)


def test_duplicate_json_key_exits_without_report(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('{"schema_version":1,"schema_version":1}', encoding="utf-8")
    result = _run(path)
    assert result.returncode == 2 and result.stdout == ""
    assert "duplicate JSON field" in result.stderr
