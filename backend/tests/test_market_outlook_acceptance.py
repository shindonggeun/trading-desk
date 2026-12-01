import json

import pytest

from desk.market_outlook_acceptance import main

FRIDAY = "2026-11-27"
WEDNESDAY = "2026-11-25"
FIRST = f"{FRIDAY}T21:00:00Z"
REVISION = "2026-11-30T14:00:00Z"
COLLECTION = "2026-11-30T14:05:00Z"


def _fixture():
    breadth_release = {"session": FRIDAY, "observed_at": f"{FRIDAY}T13:00:00-05:00",
                       "published_at": f"{FRIDAY}T13:10:00-05:00", "fetched_at": FIRST}
    credit_release = {"session": WEDNESDAY, "observed_at": f"{WEDNESDAY}T21:00:00Z",
                      "published_at": f"{WEDNESDAY}T21:10:00Z", "fetched_at": f"{WEDNESDAY}T21:15:00Z"}
    correction = {**breadth_release, "revised_at": REVISION, "fetched_at": COLLECTION}
    withdrawal = {"session": FRIDAY, "observed_at": f"{FRIDAY}T18:00:00Z",
                  "published_at": f"{FRIDAY}T21:05:00Z", "fetched_at": COLLECTION}
    archive = {
        "version": 1,
        "breadth": {"source": "Synthetic breadth", "observations": [
            {**breadth_release, "value": 38, "direction": "negative"},
            {**correction, "value": 0, "direction": "negative"},
        ]},
        "credit_spread": {"source": "Synthetic credit", "observations": [
            {**credit_release, "value": 345, "direction": "neutral"},
            {**withdrawal, "value": None, "direction": None},
        ]},
    }
    original = {"source": "Synthetic breadth", "unit": "%", "value": 38, "direction": "negative",
                "status": "available", "reason": None, "release": {**breadth_release, "revised_at": None}}
    credit = {"source": "Synthetic credit", "unit": "bps", "value": 345, "direction": "neutral",
              "status": "available", "reason": None, "release": {**credit_release, "revised_at": None}}
    missing_credit = {**credit, "value": None, "direction": None, "status": "missing", "reason": "no_observation",
                      "release": {**withdrawal, "revised_at": None}}
    updated = {**original, "value": 0, "release": correction}
    reference = {"checkpoints": [
        {"as_of": f"{FRIDAY}T20:59:59Z", "breadth": {**original, "value": None, "direction": None,
         "status": "missing", "reason": "no_observation", "release": None}, "credit_spread": credit},
        {"as_of": REVISION, "breadth": original, "credit_spread": credit},
        {"as_of": COLLECTION, "breadth": updated, "credit_spread": missing_credit},
        {"as_of": "2026-12-02T22:00:00Z",
         "breadth": {**updated, "status": "stale", "reason": "publication_lag"}, "credit_spread": missing_credit},
    ]}
    return archive, reference


def _run(tmp_path, capsys, archive, reference):
    archive_path, reference_path = tmp_path / "archive.json", tmp_path / "reference.json"
    archive_path.write_text(json.dumps(archive), encoding="utf-8")
    reference_path.write_text(json.dumps(reference), encoding="utf-8")
    code = main(["--archive", str(archive_path), "--reference", str(reference_path)])
    return code, json.loads(capsys.readouterr().out)


def test_offline_acceptance_replays_both_measures_at_collection_boundaries(tmp_path, capsys):
    code, report = _run(tmp_path, capsys, *_fixture())
    assert (code, report["status"]) == (0, "matched")
    before, pending, collected, older = report["checkpoints"]
    assert before["measures"]["breadth"]["actual"]["release"] is None
    assert pending["measures"]["breadth"]["actual"]["release"]["published_at"] == f"{FRIDAY}T18:10:00+00:00"
    assert pending["measures"]["credit_spread"]["actual"]["release"]["session"] == WEDNESDAY
    assert collected["as_of"] == "2026-11-30T14:05:00+00:00"
    assert collected["measures"]["breadth"]["actual"]["value"] == 0
    missing = collected["measures"]["credit_spread"]["actual"]
    assert (missing["value"], missing["release"]["session"]) == (None, FRIDAY)
    assert older["measures"]["breadth"]["actual"]["status"] == "stale"


def test_offline_acceptance_identifies_unit_value_release_and_missing_mismatches(tmp_path, capsys):
    archive, reference = _fixture()
    reference["checkpoints"][1]["credit_spread"] = {**reference["checkpoints"][1]["credit_spread"],
                                                    "unit": "%", "value": 3.45}
    point = reference["checkpoints"][2]
    point["credit_spread"]["release"] = None
    point["breadth"]["release"] = {**point["breadth"]["release"], "published_at": FIRST}
    code, report = _run(tmp_path, capsys, archive, reference)
    assert (code, report["status"]) == (1, "mismatch")
    pending, collected = report["checkpoints"][1:3]
    assert pending["measures"]["credit_spread"]["differences"] == {
        "unit": {"expected": "%", "actual": "bps"}, "value": {"expected": 3.45, "actual": 345.0},
    }
    assert set(collected["measures"]["breadth"]["differences"]) == {"release"}
    assert set(collected["measures"]["credit_spread"]["differences"]) == {"release"}


@pytest.mark.parametrize("problem", ["holiday", "missing_offset", "empty_reference"])
def test_offline_acceptance_rejects_invalid_inputs(tmp_path, capsys, problem):
    archive, reference = _fixture()
    if problem == "holiday":
        archive["breadth"]["observations"][0]["session"] = "2026-11-26"
    elif problem == "missing_offset":
        reference["checkpoints"][0]["as_of"] = "2026-11-27T21:00:00"
    else:
        reference["checkpoints"] = []
    code, report = _run(tmp_path, capsys, archive, reference)
    assert (code, report) == (2, {"status": "invalid",
                                  "reason": "invalid_archive" if problem == "holiday" else "invalid_reference"})
