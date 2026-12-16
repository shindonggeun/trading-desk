import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from desk import line_alert_telegram_import as importer

FIXTURE = Path(__file__).with_name("fixtures") / "line_alert_replay_input.json"
TEXT = "🔵 지지 | nq1! 일봉\n봉 시작: 2026-11-16T08:00:00+09:00\n목표: 105\n무효화: 95"


def _template():
    return {**json.loads(FIXTURE.read_bytes()), "alerts": []}


def _message(identifier, **changes):
    return {"type": "message", "id": identifier, "date": "2026-11-17T07:03:00",
            "text": TEXT, "from": "PRIVATE_SENDER", "from_id": "PRIVATE_ACCOUNT", **changes}


def test_single_chat_cli_converts_entities_and_joins_the_existing_three_arm_replay(tmp_path):
    epoch = str(int(datetime.fromisoformat("2026-11-16T22:03:00+00:00").timestamp()))
    first = _message(99811, text=[{"type": "bold", "text": "🔵 지지"}, TEXT[len("🔵 지지"):],
                                 "\n", {"type": "text_link", "text": "private-link-label", "href": "PRIVATE_URL"}],
                     date_unixtime=epoch)
    rows = [
        first, _message(99811, date="2026-11-16T22:03:00Z"),
        _message(99812, date="2026-11-16T22:05:00Z"),
        _message(99813, text=TEXT.replace("nq1!", "PRIVATE_UNKNOWN")),
        _message(99814, text=TEXT.replace("일봉", "2시간봉")),
        _message(99815, text=[{"type": "spoiler", "text": TEXT}]),
        _message(99816, text=TEXT.replace("봉 시작", "가려진 필드")),
        _message(99817, date="2026-11-17T07:04:00+09:00", date_unixtime=epoch),
        _message(99818, edited="2026-11-18T20:00:00"),
        {"type": "service", "id": 99819, "actor": "PRIVATE_SENDER"},
        _message(99820, text_entities=[{"type": "spoiler", "text": "PRIVATE_FRAGMENT"}]),
    ]
    archive, template = tmp_path / "export.json", tmp_path / "template.json"
    archive.write_text(json.dumps({"name": "PRIVATE_CHAT", "messages": rows}), encoding="utf-8")
    comparison = _template()
    comparison["baseline"][0].update(available_at="2026-11-16T22:02:00Z",
                                      levels={"target": 115, "invalidation": 99})
    template.write_text(json.dumps(comparison), encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, "-m", "desk.line_alert_telegram_import", str(archive), str(template),
         "--timezone", "Asia/Seoul"],
        cwd=FIXTURE.parents[2], capture_output=True, encoding="utf-8", check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stderr == ""
    assert all(private not in completed.stdout for private in
               ("PRIVATE_", "99811", "private-link-label", "가려진 필드"))
    result = json.loads(completed.stdout)
    assert len(result["alerts"]) == 2
    assert result["alerts"][0]["observed_at"] == "2026-11-16T22:03:00+00:00"
    assert result["alerts"][0]["bar_at"] == "2026-11-15T23:00:00+00:00"
    [case] = result["replay"]["table"]
    assert case["message_id"] == "export-row-1"
    assert case["status"] == "matched" and set(case["arms"]) == {"external", "desk", "baseline"}
    assert {arm: value["status"] for arm, value in case["arms"].items()} == {
        "external": "target_first", "desk": "incomplete", "baseline": "invalidation_first",
    }
    assert {"input": "alerts", "code": "duplicate_alert_rows", "count": 1} in result["replay"]["validation"]
    assert [row["code"] for row in result["import_validation"]] == [
        "duplicate_message_id", "unknown_symbol", "unknown_or_other_timeframe", "hidden_text",
        "missing_bar_at", "invalid_observed_at", "edited_message", "non_message", "hidden_text",
    ]


def test_conflicting_id_quarantines_every_copy_and_missing_levels_stay_unknown():
    rows = [
        _message(1, date="2026-11-16T22:03:00Z"),
        _message(1, date="2026-11-16T22:04:00Z"),
        _message(2, date="2026-11-16T22:03:00Z", text=TEXT.split("\n목표")[0]),
        _message(3, date="2026-11-16T22:03:00Z", text=TEXT.rsplit("\n", 1)[0]),
    ]
    result = importer.build_report({"messages": rows}, _template())
    assert [row["message_id"] for row in result["alerts"]] == ["export-row-3"]
    assert result["alerts"][0]["levels"] is None
    assert result["replay"]["table"][0]["arms"]["external"]["status"] == "levels_missing"
    assert [item["code"] for item in result["import_validation"]] == [
        "conflicting_message_id", "conflicting_message_id", "invalid_levels",
    ]


def test_naive_dst_gap_and_fold_need_unambiguous_evidence():
    zone = ZoneInfo("America/New_York")
    rows = [_message(1, date="2026-11-01T01:30:00"),
            _message(2, date="2026-03-08T02:30:00")]
    result = importer.build_report({"messages": rows}, _template(), zone)
    assert [row["code"] for row in result["import_validation"]] == ["invalid_observed_at"] * 2
    assert result["alerts"] == []


def test_submicrosecond_telegram_times_are_not_rounded_into_another_event():
    rows = [
        _message(1, date="2026-11-16T22:03:00.000000001Z"),
        _message(2, date="2026-11-17T07:03:00,000000001"),
        _message(3, date="2026-11-17T07:03:00.000000000",
                 text=TEXT.replace("08:00:00+09:00", "08:00:00.000000001+09:00")),
        _message(4, date="2026-11-17T07:03:00.000001000"),
    ]
    result = importer.build_report({"messages": rows}, _template(), ZoneInfo("Asia/Seoul"))
    assert result["import_validation"] == [
        {"row": 1, "code": "invalid_observed_at"},
        {"row": 2, "code": "invalid_observed_at"},
        {"row": 3, "code": "invalid_bar_at"},
    ]
    [alert] = result["alerts"]
    assert alert["observed_at"] == "2026-11-16T22:03:00.000001+00:00"
    assert result["replay"]["table"][0]["status"] == "matched"


def test_bad_export_cli_rejects_duplicate_json_keys_without_echoing_input(tmp_path):
    archive, template = tmp_path / "export.json", tmp_path / "template.json"
    archive.write_text('{"PRIVATE_KEY": 1, "PRIVATE_KEY": 2, "messages": []}', encoding="utf-8")
    template.write_text(json.dumps(_template()), encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, "-m", "desk.line_alert_telegram_import", str(archive), str(template)],
        cwd=FIXTURE.parents[2], capture_output=True, encoding="utf-8", check=False,
    )
    assert completed.returncode == 2 and completed.stdout == ""
    assert "PRIVATE_KEY" not in completed.stderr
