import json
from pathlib import Path

import pytest

from tests.sector_prewarm_evidence import main, review

SAMPLE = Path(__file__).parent / "fixtures" / "sector_prewarm_evidence.json"


def test_replay_separates_restart_and_steady_timings_from_attribution(capsys):
    assert main(["--input", str(SAMPLE)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["by_phase"] == {
        "restart_first": {"over_limit": 1},
        "steady": {"within_limit": 1, "over_limit": 2},
        "unknown": {"job_error": 1, "unobserved": 1},
    }
    restart, boundary, queued, partial, failed, missing = report["passes"]
    assert restart["at"] == "2026-11-30T00:00:00+00:00"
    assert restart["worker_elapsed_ms"] == 3900
    assert restart["threshold_attribution"] == "worker_elapsed_over_limit"
    assert restart["stage_coverage"] == "complete" and restart["stages"]["kr"]["complete"] is False
    assert restart["stages"]["kr"]["origin_max_ms"] == 3200
    assert restart["stages"]["us"]["view_ms"] == 100
    assert boundary["sector_ms"] == 2000 and boundary["timing"] == "within_limit"
    assert queued["worker_elapsed_ms"] == 2000 and queued["threshold_attribution"] == "queue_crossed_limit"
    assert partial["queue_ms"] is None and partial["worker_elapsed_ms"] is None
    assert partial["threshold_attribution"] == "queue_unobserved" and partial["stage_coverage"] == "partial"
    assert failed["sector_ms"] is None and failed["timing"] == "job_error"
    assert missing["sector_ms"] is None and missing["timing"] == "unobserved"


@pytest.mark.parametrize("queue", [-1, True, float("inf"), 2001])
def test_invalid_queue_cannot_create_a_timing_conclusion(queue):
    sample = json.loads(SAMPLE.read_text(encoding="utf-8"))
    sample["passes"][1]["prewarm"]["queued"]["sectors"] = queue
    with pytest.raises(ValueError, match="duration"):
        review(sample)


def test_duplicate_pass_with_different_offsets_is_rejected():
    sample = json.loads(SAMPLE.read_text(encoding="utf-8"))
    sample["passes"][1]["prewarm"]["at"] = "2026-11-30T00:00:00Z"
    with pytest.raises(ValueError, match="duplicate pass"):
        review(sample)


def test_only_confirmed_complete_capture_counts_all_observed_stage_rows():
    sample = json.loads(SAMPLE.read_text(encoding="utf-8"))
    sample["passes"][1]["rebuilds"][0].pop("view_ms")
    sample["passes"][2].update(rebuild_capture_complete=True, rebuilds=[])
    report = review(sample)
    assert report["passes"][1]["stage_coverage"] == "partial"
    assert report["passes"][2]["stage_coverage"] == "complete"


def test_failure_keeps_worker_elapsed_and_cache_evidence_without_passing():
    sample = json.loads(SAMPLE.read_text(encoding="utf-8"))
    failure = sample["passes"][4]
    failure["prewarm"]["failed_ms"] = {"sectors": 450}
    failure["rebuilds"] = [{"market": "kr", "bar_hits": 9, "recent_calls": 3, "full_calls": 0, "restored": 2}]
    report = review(sample)
    failed = report["passes"][4]
    assert failed["timing"] == "job_error"
    assert failed["threshold_attribution"] == "unobserved"
    assert failed["sector_ms"] is None
    assert failed["failure_elapsed_ms"] == 450
    assert failed["worker_elapsed_ms"] == 350
    assert failed["stages"]["kr"] == {"bar_hits": 9, "recent_calls": 3, "full_calls": 0, "restored": 2}
    assert report["by_phase"]["unknown"] == {"job_error": 1, "unobserved": 1}

    failure["prewarm"].pop("queued")
    unknown_queue = review(sample)["passes"][4]
    assert unknown_queue["failure_elapsed_ms"] == 450
    assert unknown_queue["worker_elapsed_ms"] is None


@pytest.mark.parametrize(("index", "duration"), [(4, 99), (4, -1), (4, True), (1, 2200), (5, 100)])
def test_inconsistent_failure_duration_is_rejected(index, duration):
    sample = json.loads(SAMPLE.read_text(encoding="utf-8"))
    sample["passes"][index]["prewarm"]["failed_ms"] = {"sectors": duration}
    with pytest.raises(ValueError, match="duration"):
        review(sample)
