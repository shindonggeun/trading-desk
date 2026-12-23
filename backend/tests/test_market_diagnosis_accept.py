import hashlib
import json
import subprocess
import sys
from datetime import datetime

import pytest

from desk import market_diagnosis
from desk.market_diagnosis import MARKETS, Diagnosis, Snapshot, recovery_path
from desk.market_diagnosis_accept import main
from tests.test_api import _client
from tests.test_market_diagnosis_preflight import FIRST, LAST, SOURCE_CUTOFF, _cli, _fixture


def _reference(index):
    return {
        "version": 1, "index": index, "as_of": LAST.isoformat(), "source": "synthetic independent fixture",
        "approval": {
            "record": "synthetic review only", "app_display": True,
            "breadth_source": "synthetic roster / synthetic adjusted prices", "pbr_source": "synthetic valuation",
        },
        "pbr_unit": "x", "baseline_start": FIRST.isoformat(), "baseline_weeks": 0,
        "days": [{"date": LAST.isoformat(), "eligible_members": 1, "sample_size": 1, "highs": 0, "lows": 0, "pbr": 1.0}],
    }


def _stage(tmp_path, capsys, index):
    snapshot = tmp_path / "review" / f"{index}.json"
    code, _ = _cli(_fixture(index), tmp_path, capsys, index=index, options=("--out", str(snapshot)))
    assert code == 0
    return snapshot


def _args(tmp_path, index, snapshot, reference, out):
    ref = tmp_path / "reference.json"
    ref.write_text(json.dumps(reference), encoding="utf-8")
    return ["--index", index, "--snapshot", str(snapshot), "--reference", str(ref), "--out", str(out)]


@pytest.mark.parametrize("index", list(MARKETS))
def test_exported_candidate_passes_official_cutoff_fixture_and_reads_in_diagnosis(tmp_path, capsys, index):
    candidate = _stage(tmp_path, capsys, index)
    out = tmp_path / "accepted" / f"{index}.json"
    args = _args(tmp_path, index, candidate, _reference(index), out)
    cli = subprocess.run([sys.executable, "-m", "desk.market_diagnosis_accept", *args],
                         capture_output=True, text=True, check=False)
    assert cli.returncode == 0
    result = json.loads(cli.stdout)
    assert result["display_allowed"] is True
    assert result["recovery_saved"] is True
    assert result["comparisons"] == {"breadth": "match", "pbr": "match", "pbr_baseline": "match"}
    assert result["reference_samples"] == {"eligible_members": 1, "breadth": 1, "pbr_days": 1, "baseline_weeks": 0}
    assert result["snapshot_sha256"] == hashlib.sha256(candidate.read_bytes()).hexdigest()
    assert Snapshot.model_validate_json(out.read_bytes()) == Snapshot.model_validate_json(candidate.read_bytes())
    assert recovery_path(out).read_bytes() == out.read_bytes()
    service = Diagnosis(path=out.with_name("kospi.json"))
    at = datetime.fromisoformat("2026-12-01T08:45:00+09:00")
    assert service.read(index, "max", now=at)["pbr"]["latest"].value == 1


@pytest.mark.parametrize(("change", "reason"), [
    ({"index": "sp500"}, "index_mismatch"),
    ({"as_of": "2026-11-27"}, "as_of_mismatch"),
    ({"pbr_unit": "percent"}, "pbr_unit_mismatch"),
    ({"days": []}, "reference_session_mismatch"),
    ({"source": ""}, "display_approval_missing"),
])
def test_unconfirmed_reference_leaves_the_market_unpublished(tmp_path, capsys, change, reason):
    candidate = _stage(tmp_path, capsys, "nasdaq100")
    out = tmp_path / "accepted" / "nasdaq100.json"
    args = _args(tmp_path, "nasdaq100", candidate, {**_reference("nasdaq100"), **change}, out)
    assert main(args) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["display_allowed"] is False
    assert report["reason"] == reason
    assert not out.exists()


@pytest.mark.parametrize(("field", "value", "metric", "reason"), [
    ("pbr", None, "pbr", "reference_observation_missing"),
    ("pbr", 1.1, "pbr", "value_mismatch"),
    ("highs", 1, "breadth", "value_mismatch"),
    ("eligible_members", 2, "breadth", "sample_count_mismatch"),
])
def test_mismatch_preserves_prior_export_and_reports_the_metric(tmp_path, capsys, field, value, metric, reason):
    candidate = _stage(tmp_path, capsys, "kospi")
    out = tmp_path / "kospi.json"
    out.write_bytes(b"previous export")
    reference = _reference("kospi")
    reference["days"][0][field] = value
    assert main(_args(tmp_path, "kospi", candidate, reference, out)) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["display_allowed"] is False
    assert report["comparisons"][metric] == reason
    assert out.read_bytes() == b"previous export"


def test_app_display_grant_must_be_explicit_and_tied_to_both_sources(tmp_path, capsys):
    candidate = _stage(tmp_path, capsys, "sp500")
    out = tmp_path / "sp500.json"
    reference = _reference("sp500")
    for approval, reason in (
        ({"app_display": False}, "display_approval_missing"),
        ({"pbr_source": "other source"}, "source_mismatch"),
    ):
        ref = {**reference, "approval": {**reference["approval"], **approval}}
        assert main(_args(tmp_path, "sp500", candidate, ref, out)) == 1
        assert json.loads(capsys.readouterr().out)["reason"] == reason
        assert not out.exists()


def test_baseline_count_and_invalid_transcriptions_block_export(tmp_path, capsys):
    candidate = _stage(tmp_path, capsys, "kospi")
    out = tmp_path / "kospi.json"
    reference = _reference("kospi")
    reference["baseline_weeks"] = 1
    assert main(_args(tmp_path, "kospi", candidate, reference, out)) == 1
    assert json.loads(capsys.readouterr().out)["comparisons"]["pbr_baseline"] == "baseline_sample_mismatch"
    reference["days"][0]["pbr"] = True
    assert main(_args(tmp_path, "kospi", candidate, reference, out)) == 2
    assert json.loads(capsys.readouterr().out)["display_allowed"] is False
    assert not out.exists()


def test_partial_week_compares_the_mean_of_all_reference_sessions(tmp_path, capsys):
    inputs = _fixture("kospi")
    inputs["members"][-1]["members"] = ["PRE_ENTRY"]
    for row in inputs["pbr"][1:]:
        if row["date"] == LAST:
            row["pbr"] = 0.8
        elif row["date"] == SOURCE_CUTOFF:
            row["pbr"] = 1.2
    candidate = tmp_path / "review" / "kospi.json"
    code, _ = _cli(inputs, tmp_path, capsys, as_of=SOURCE_CUTOFF, options=("--out", str(candidate)))
    assert code == 0
    reference = _reference("kospi")
    reference["as_of"] = SOURCE_CUTOFF.isoformat()
    monday = reference["days"][0]
    monday["pbr"] = 0.8
    reference["days"].append({**monday, "date": SOURCE_CUTOFF.isoformat(), "pbr": 1.2})
    out = tmp_path / "accepted" / "kospi.json"
    assert main(_args(tmp_path, "kospi", candidate, reference, out)) == 0
    assert json.loads(capsys.readouterr().out)["reference_samples"]["pbr_days"] == 2
    latest = Snapshot.model_validate_json(out.read_bytes()).pbr[-1]
    assert latest.partial and latest.value == pytest.approx(1.0)


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_latest_accepted_export_survives_damage_and_reader_restart(tmp_path, capsys, damage):
    index = "nasdaq100"
    candidate = _stage(tmp_path, capsys, index)
    out = tmp_path / "accepted" / f"{index}.json"
    reference = _reference(index)
    assert main(_args(tmp_path, index, candidate, reference, out)) == 0
    capsys.readouterr()
    reader = Diagnosis(out.with_name("kospi.json"))
    at = datetime.fromisoformat("2026-12-01T08:45:00+09:00")
    first = reader.read(index, "max", now=at)
    assert first["pbr"]["status"] == "ok" and first["pbr"]["latest"].value == 1

    updated = json.loads(candidate.read_bytes())
    updated["pbr"][-1]["value"] = 2.0
    candidate.write_text(json.dumps(updated), encoding="utf-8")
    reference["days"][0]["pbr"] = 2.0
    assert main(_args(tmp_path, index, candidate, reference, out)) == 0
    capsys.readouterr()
    assert reader.read(index, "max", now=at)["pbr"]["latest"].value == 1
    reader.cache.clear()
    assert reader.read(index, "max", now=at)["pbr"]["latest"].value == 2

    # A healthy file can age out without losing the last observation.
    late = datetime.fromisoformat("2026-12-02T08:45:00+09:00")
    expired = reader.read(index, "max", now=late)
    assert expired["pbr"]["status"] == "stale" and expired["pbr"]["latest"].value == 2
    if damage == "missing":
        out.unlink()
    else:
        out.write_text('{"pbr":', encoding="utf-8")
    restarted = Diagnosis(out.with_name("kospi.json")).read(index, "max", now=at)
    assert restarted["pbr"]["status"] == "stale"
    assert restarted["pbr"]["latest"].value == 2 and restarted["as_of"] == LAST
    assert ("없습니다" if damage == "missing" else "검증에 실패") in restarted["pbr"]["reason"]


def test_partial_refresh_retains_only_the_same_sources_last_good_metric(tmp_path, capsys):
    index = "sp500"
    candidate = _stage(tmp_path, capsys, index)
    out = tmp_path / "sp500.json"
    assert main(_args(tmp_path, index, candidate, _reference(index), out)) == 0
    capsys.readouterr()
    candidate = json.loads(out.read_bytes())
    at = datetime.fromisoformat("2026-12-01T08:45:00+09:00")
    reader = Diagnosis(out.with_name("kospi.json"))
    old = reader.read(index, "max", now=at)["pbr"]
    candidate["pbr"] = []
    out.write_text(json.dumps(candidate), encoding="utf-8")
    reader.cache.clear()
    partial = reader.read(index, "max", now=at)
    assert partial["breadth"]["status"] == "ok"
    assert partial["pbr"]["status"] == "stale" and "부분 갱신" in partial["pbr"]["reason"]
    assert partial["pbr"]["latest"] == old["latest"] and partial["pbr"]["baseline"] == old["baseline"]

    for source in (None, "different source"):
        candidate["pbr_source"] = source
        out.write_text(json.dumps(candidate), encoding="utf-8")
        reader.cache.clear()
        pbr = reader.read(index, "max", now=at)["pbr"]
        assert pbr["status"] == "missing" and pbr["source"] == source and pbr["latest"] is None

    candidate["pbr_source"] = "synthetic valuation"
    candidate["as_of"] = FIRST.isoformat()
    candidate["breadth"] = [point for point in candidate["breadth"] if point["week"] <= FIRST.isoformat()]
    out.write_text(json.dumps(candidate), encoding="utf-8")
    reader.cache.clear()
    historical = reader.read(index, "max", now=at)
    assert historical["as_of"] == FIRST and historical["pbr"]["latest"] is None


def test_route_returns_recovered_observations_and_allows_withdrawing_both_files(db_url, tmp_path, capsys, monkeypatch):
    index = "nasdaq100"
    candidate = _stage(tmp_path, capsys, index)
    out = tmp_path / "nasdaq100.json"
    assert main(_args(tmp_path, index, candidate, _reference(index), out)) == 0
    capsys.readouterr()
    out.unlink()
    monkeypatch.setattr(market_diagnosis, "DEFAULT_PATH", out.with_name("kospi.json"))
    ticks = [0.0]
    cache_type = market_diagnosis.TTLCache
    monkeypatch.setattr(market_diagnosis, "TTLCache", lambda **kwargs: cache_type(**kwargs, clock=lambda: ticks[0]))
    at = datetime.fromisoformat("2026-12-01T08:45:00+09:00")
    read = Diagnosis.read
    monkeypatch.setattr(Diagnosis, "read",
                        lambda reader, index, span, **kw: read(reader, index, span, at, **kw))
    with _client(db_url) as client:
        response = client.get("/api/market/diagnosis", params={"index": index, "range": "max"})
        assert response.status_code == 200 and response.headers["Cache-Control"] == "private, no-store"
        pbr = response.json()["pbr"]
        assert pbr["status"] == "stale" and pbr["latest"]["value"] == 1
        recovery_path(out).unlink()
        ticks[0] += market_diagnosis.CACHE_SEC
        pbr = client.get("/api/market/diagnosis", params={"index": index}).json()["pbr"]
        assert pbr["status"] == "unsupported" and pbr["latest"] is None


def test_recovery_file_cannot_expose_not_yet_closed_us_observations(tmp_path, capsys):
    index = "nasdaq100"
    candidate = _stage(tmp_path, capsys, index)
    out = tmp_path / "nasdaq100.json"
    assert main(_args(tmp_path, index, candidate, _reference(index), out)) == 0
    capsys.readouterr()
    out.unlink()
    at = datetime.fromisoformat("2026-11-30T15:30:00-05:00")
    pbr = Diagnosis(out.with_name("kospi.json")).read(index, "max", now=at)["pbr"]
    assert pbr["status"] == "missing" and pbr["latest"] is None and "확정되지 않은" in pbr["reason"]


def test_export_reports_backup_write_failure_without_hiding_valid_primary(tmp_path, capsys):
    index = "kospi"
    candidate = _stage(tmp_path, capsys, index)
    out = tmp_path / "kospi.json"
    recovery_path(out).mkdir()
    assert main(_args(tmp_path, index, candidate, _reference(index), out)) == 0
    assert json.loads(capsys.readouterr().out)["recovery_saved"] is False
    at = datetime.fromisoformat("2026-12-01T08:45:00+09:00")
    assert Diagnosis(out).read(index, "max", now=at)["pbr"]["status"] == "ok"
