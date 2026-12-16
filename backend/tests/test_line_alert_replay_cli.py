import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from desk.line_alert_replay_cli import build_report

FIXTURE = Path(__file__).with_name("fixtures") / "line_alert_replay_input.json"


@pytest.fixture
def document():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _run(path):
    return subprocess.run(
        [sys.executable, "-m", "desk.line_alert_replay_cli", str(path)],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )


def test_cli_report_keeps_exact_series_and_point_in_time_evidence():
    command = _run(FIXTURE)
    assert command.returncode == 0 and command.stderr == ""
    report = json.loads(command.stdout)
    assert report["schema_version"] == 1 and report["horizon"] == 2
    assert report["as_of"] == "2026-11-18T22:00:00+00:00"
    rows = {row["message_id"]: row for row in report["table"]}
    assert set(rows) == {"sample-a", "sample-early", "sample-no-levels", "sample-missing-bar", "sample-mixed"}
    first = rows["sample-a"]
    assert first["status"] == "matched"
    assert first["bar_at"] == "2026-11-15T23:00:00+00:00"
    assert first["observed_at"] == "2026-11-16T22:03:00+00:00"
    assert first["sources"] == {
        "alert": "fixture-alerts", "anchor_bar": "fixture-chart", "desk": "fixture-desk-snapshot",
        "baseline": "fixture-baseline-late",
    }
    assert first["arms"] == {
        "external": {"status": "target_first", "bars": 1, "bar_at": "2026-11-16T23:00:00+00:00",
                     "bar_source": "fixture-chart"},
        "desk": {"status": "incomplete", "bars": 1},
        "baseline": {"status": "reference_unavailable_at_alert"},
    }
    assert rows["sample-early"]["status"] == "unavailable_at_alert"
    assert rows["sample-mixed"]["status"] == rows["sample-missing-bar"]["status"] == "unmatched"
    assert rows["sample-mixed"]["sources"] == {"alert": "fixture-other-alerts"}
    assert rows["sample-no-levels"]["arms"]["external"] == {"status": "levels_missing"}
    assert report["validation"] == [
        {"input": "bars[3]", "code": "series_mismatch"},
        {"input": "baseline[1]", "code": "series_mismatch"},
        {"input": "alerts", "code": "duplicate_alert_rows", "count": 1},
        {"message_id": "sample-a", "arm": "desk", "code": "incomplete"},
        {"message_id": "sample-a", "arm": "baseline", "code": "reference_unavailable_at_alert"},
        {"message_id": "sample-early", "code": "unavailable_at_alert"},
        {"message_id": "sample-missing-bar", "code": "anchor_bar_missing"},
        {"message_id": "sample-mixed", "code": "series_mismatch"},
        {"message_id": "sample-no-levels", "arm": "external", "code": "levels_missing"},
        {"message_id": "sample-no-levels", "arm": "desk", "code": "reference_missing"},
        {"message_id": "sample-no-levels", "arm": "baseline", "code": "reference_missing"},
    ]


def test_later_cutoff_uses_new_bar_without_backfilling_late_reference(document):
    document["as_of"] = document["bars"][2]["available_at"]
    first = build_report(document)["table"][0]
    assert first["arms"]["desk"]["status"] == "ambiguous"
    assert first["arms"]["desk"]["bars"] == 2
    assert first["arms"]["baseline"]["status"] == "reference_unavailable_at_alert"


def test_cli_rejects_submicrosecond_reference_that_would_match_the_alert(document, tmp_path):
    path = tmp_path / "replay.json"
    reference = document["baseline"][0]
    reference["available_at"] = "2026-11-16T22:03:00.000000001Z"
    path.write_text(json.dumps(document), encoding="utf-8")

    rejected = _run(path)
    assert rejected.returncode == 2 and rejected.stdout == ""
    assert "baseline[0].available_at" in rejected.stderr
    assert "microsecond" in rejected.stderr

    # Extra trailing zeros are exact, and a reference available at the alert is allowed.
    reference["available_at"] = "2026-11-17T07:03:00.000000000+09:00"
    path.write_text(json.dumps(document), encoding="utf-8")
    accepted = _run(path)
    assert accepted.returncode == 0 and accepted.stderr == ""
    assert json.loads(accepted.stdout)["table"][0]["arms"]["baseline"]["status"] == "target_first"


def test_late_bar_capture_cannot_mark_an_alert_stale_before_the_cutoff(document):
    alert = next(row for row in document["alerts"] if row["message_id"] == "sample-a")
    anchor, following = document["bars"][:2]
    alert["observed_at"] = following["end"]
    document.update(alerts=[alert], bars=[anchor], as_of=following["end"])
    without_late_capture = build_report(document)["table"][0]
    assert without_late_capture["status"] == "matched"

    wrong_frame = {**following, "available_at": following["end"],
                   "series": {**document["series"], "timeframe": "60m"}}
    document["bars"].extend([wrong_frame, following])
    report = build_report(document)
    assert report["table"][0] == without_late_capture
    assert {"input": "bars[1]", "code": "series_mismatch"} in report["validation"]

    document["as_of"] = following["available_at"]
    assert build_report(document)["table"][0]["status"] == "stale_alert"


def test_delayed_overlapping_bar_does_not_block_the_first_full_post_alert_bar(document):
    alert = next(row for row in document["alerts"] if row["message_id"] == "sample-a")
    alert["observed_at"] = "2026-11-17T00:00:00Z"
    anchor, overlap, following = document["bars"][:3]
    overlap["available_at"] = "2026-11-19T22:02:00Z"
    following.update(low=98, high=106)
    document.update(alerts=[alert], bars=[anchor, overlap, following], as_of=following["available_at"], horizon=1)

    result = build_report(document)["table"][0]
    assert result["status"] == "matched"
    assert result["arms"]["external"] == {
        "status": "target_first", "bars": 1,
        "bar_at": datetime.fromisoformat(following["at"]),
        "bar_source": following["source"],
    }


def test_duplicate_message_and_event_rows_are_reported(document):
    document["alerts"].insert(0, document["alerts"][1].copy())
    report = build_report(document)
    assert report["table"][0]["message_id"] == "sample-a"
    assert {"input": "alerts", "code": "duplicate_alert_rows", "count": 2} in report["validation"]


def test_empty_alerts_are_reported_without_a_performance_result(document):
    document["alerts"] = []
    report = build_report(document)
    assert report["table"] == []
    assert {"input": "alerts", "code": "no_alerts"} in report["validation"]


@pytest.mark.parametrize(("field", "value", "error"), [
    ("as_of", "2026-11-18T22:00:00", "UTC offset"),
    ("schema_version", 9, "schema_version"),
    ("horizon", True, "horizon"),
    ("desk", {}, "desk: expected an array"),
])
def test_invalid_document_header(document, field, value, error):
    document[field] = value
    with pytest.raises(ValueError, match=error):
        build_report(document)


@pytest.mark.parametrize(("key", "field", "value", "error"), [
    ("bars", "low", 101, "invalid finalized bar"),
    ("bars", "available_at", "2026-11-16T21:59:00Z", "invalid finalized bar"),
    ("bars", "close", True, r"bars\[0\].close"),
    ("bars", "close", 10 ** 400, r"bars\[0\].close"),
    ("desk", "rule", "typo", r"desk\[0\].rule"),
    ("baseline", "source", "", r"baseline\[0\].source"),
    ("alerts", "levels", {"target": 100}, r"alerts\[0\].levels"),
    ("alerts", "series", {"symbol": "NQ1!", "product": "fixture-cme-continuous", "timeframe": "2h"},
     r"alerts\[0\].series.timeframe"),
])
def test_invalid_record(document, key, field, value, error):
    document[key][0][field] = value
    with pytest.raises(ValueError, match=error):
        build_report(document)


def test_conflicting_ids_and_reference_provenance_are_rejected(document):
    alert = document["alerts"][1]
    document["alerts"].append({**alert, "rule": "break_up"})
    with pytest.raises(ValueError, match="conflicting alert message ID"):
        build_report(document)
    document["alerts"].pop()
    document["desk"].append({**document["desk"][0], "source": "other-snapshot"})
    with pytest.raises(ValueError, match="conflicting source for the same reference"):
        build_report(document)


@pytest.mark.parametrize("contents", [
    '{"schema_version":1,"schema_version":1}',
    '{"schema_version":NaN}',
    '{"raw_message":"sensitive fixture"}',
])
def test_cli_invalid_json_exits_without_a_report_or_input_values(tmp_path, contents):
    path = tmp_path / "invalid.json"
    path.write_text(contents, encoding="utf-8")
    command = _run(path)
    assert command.returncode == 2 and command.stdout == ""
    assert command.stderr.startswith("replay input: ")
    assert "sensitive fixture" not in command.stderr
