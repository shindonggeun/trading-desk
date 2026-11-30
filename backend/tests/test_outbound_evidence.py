import json
from pathlib import Path

import pytest

from tests.outbound_evidence import main

SAMPLE = Path(__file__).parent / "fixtures" / "outbound_evidence.json"


@pytest.fixture
def sample():
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


def _run(sample, tmp_path, capsys):
    path = tmp_path / "evidence.json"
    path.write_text(json.dumps(sample), encoding="utf-8")
    code = main(["--input", str(path)])
    return code, json.loads(capsys.readouterr().out)


def test_complete_window_can_prove_zero_with_screen_traffic_and_sparse_provider_keys(capsys):
    assert main(["--input", str(SAMPLE)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "observed_zero"
    assert report["screen_requests"] == 20 and report["api_cache"] == {"enabled": True, "hits": 27, "misses": 1}
    assert {provider: row["total"] for provider, row in report["api_calls"].items()} == {"toss": 0, "kis": 0}


def test_collector_snapshot_cannot_be_used_for_api(sample, tmp_path, capsys):
    sample["after"]["status"]["role"] = "collector"
    code, report = _run(sample, tmp_path, capsys)
    assert code == 1 and report == {"status": "incomplete", "reasons": ["status:role_mismatch"]}


@pytest.mark.parametrize(("section", "key", "value", "reason"), [
    ("screen", "to", "2026-11-30T10:04:59+09:00", "screen:window_mismatch"),
    ("screen", "isolated", False, "screen:workload_not_isolated"),
    ("screen", "requests", 0, "screen:no_requests"),
    ("screen", "requests", None, "screen:request_total_missing"),
    ("log", "role", "collector", "log:role_mismatch"),
    ("log", "instance", "different-api", "log:instance_mismatch"),
    ("log", "complete", False, "log:missing_or_incomplete"),
    ("log", "counts", {"toss": 0}, "log:provider_totals_missing"),
    ("log", "counts", None, "log:provider_totals_missing"),
    ("log", "counts", {"toss": 1, "kis": 0}, "log:counter_mismatch"),
])
def test_ambiguous_screen_or_log_evidence_is_not_observed_zero(sample, tmp_path, capsys, section, key, value, reason):
    sample[section][key] = value
    code, report = _run(sample, tmp_path, capsys)
    assert code == 1 and report["status"] == "incomplete" and report["reasons"] == [reason]
    assert report["api_calls"]["toss"]["total"] == 0


def test_counter_restart_and_kind_mismatch_are_rejected(sample, tmp_path, capsys):
    sample["after"]["status"]["outbound"]["since"] = "2026-11-30T01:01:00Z"
    assert _run(sample, tmp_path, capsys)[1]["reasons"] == ["status:counter_epoch_changed"]
    sample["after"]["status"]["outbound"]["since"] = sample["before"]["status"]["outbound"]["since"]
    sample["after"]["status"]["outbound_by_kind"] = {}
    assert _run(sample, tmp_path, capsys)[1]["reasons"] == ["status:kind_totals_mismatch"]


def test_fallback_needs_separate_window_specific_approval_and_preserves_total(sample, tmp_path, capsys):
    sample["after"]["status"]["outbound"]["toss"] = 6
    sample["after"]["status"]["outbound_by_kind"]["toss"]["holdings"] = 3
    sample["log"]["counts"]["toss"] = 3
    code, report = _run(sample, tmp_path, capsys)
    assert code == 1 and report["status"] == "unexplained_calls"
    sample["allowed_fallback"] = {**sample["window"], "role": "api", "instance": "sample-api",
                                  "approval_reference": "synthetic approval", "by_kind": {"toss": {"holdings": 3}}}
    code, report = _run(sample, tmp_path, capsys)
    assert code == 0 and report["status"] == "approved_fallback_only"
    assert report["api_calls"]["toss"] == {
        "total": 3, "by_kind": {"holdings": 3}, "approved_fallback_by_kind": {"holdings": 3}, "unexplained": 0,
    }
    sample["allowed_fallback"]["by_kind"]["toss"]["holdings"] = 2
    assert _run(sample, tmp_path, capsys)[1]["api_calls"]["toss"]["unexplained"] == 1
    sample["allowed_fallback"]["by_kind"]["toss"]["holdings"] = 3
    sample["after"]["status"]["outbound"]["kis"] = 1
    sample["after"]["status"]["outbound_by_kind"]["kis"] = {"FHKIF03020100": 1}
    sample["log"]["counts"]["kis"] = 1
    code, report = _run(sample, tmp_path, capsys)
    assert code == 1 and report["status"] == "unexplained_calls"
    assert report["api_calls"]["kis"]["unexplained"] == 1
    assert report["api_calls"]["toss"]["unexplained"] == 0
    sample["allowed_fallback"]["by_kind"]["toss"]["holdings"] = 4
    assert _run(sample, tmp_path, capsys)[1]["reasons"] == ["fallback:count_not_supported"]


def test_missing_log_file_metrics_are_never_inferred_from_a_zero_counter(sample, tmp_path, capsys):
    del sample["log"]
    assert _run(sample, tmp_path, capsys)[1]["reasons"] == ["log:missing_or_incomplete"]


def test_off_hours_window_cannot_count_as_regular_session_evidence(sample, tmp_path, capsys):
    sample["window"]["from"] = "2026-11-30T08:59:59+09:00"
    code, report = _run(sample, tmp_path, capsys)
    assert code == 1 and report["reasons"] == ["window:not_in_kr_session"]
