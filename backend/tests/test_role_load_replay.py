import json
from copy import deepcopy

import pytest

from tests import role_load_replay
from tests.role_load_replay import API_OFFSET, OFFSETS, _assessment


def _observation():
    return {
        "work": {
            "api": [(at + API_OFFSET, at + 0.12) for at in OFFSETS],
            "collector": [(at, at + 0.18) for at in OFFSETS],
            "analyst": [(at, at + 0.24) for at in OFFSETS],
        },
        "loop_lag": {"samples": 5, "p95_ms": 0.0},
    }


def test_same_window_zero_lag_is_observed_but_absent_lag_is_unpublished():
    role = _observation()
    assert _assessment([role]) == "observed"
    absent = deepcopy(role)
    absent["loop_lag"] = {"samples": 0, "p95_ms": None}
    assert _assessment([absent]) == "unpublished"


def test_missing_or_nonoverlapping_work_is_a_failure_even_if_lag_is_unpublished():
    role = _observation()
    role["loop_lag"] = {"samples": 0, "p95_ms": None}
    role["work"]["collector"].pop()
    with pytest.raises(RuntimeError, match="observation window"):
        _assessment([role])
    role["work"]["collector"] = [(at, at + 0.05) for at in OFFSETS]
    with pytest.raises(RuntimeError, match="did not overlap"):
        _assessment([role])


def test_failed_overlap_keeps_the_collected_role_diagnostics(monkeypatch, capsys):
    all_roles = _observation()
    split = [
        {"role": name, "pid": pid, "work": {name: intervals}, "loop_lag": all_roles["loop_lag"]}
        for pid, (name, intervals) in enumerate(all_roles["work"].items(), start=1)
    ]
    split[0]["routes"] = {"GET /api/health": {"count": 5, "p95_ms": 2.5}}
    split[1]["work"]["collector"] = [(at, at + 0.05) for at in OFFSETS]

    def finished(roles, _root, _month):
        return {"start_utc": "2026-11-18T00:00:00+00:00", "roles": [all_roles] if roles == ("all",) else split}

    monkeypatch.setattr(role_load_replay, "_run", finished)
    with pytest.raises(SystemExit) as exited:
        role_load_replay.main()

    assert exited.value.code == 1
    output = json.loads(capsys.readouterr().out)["topologies"]
    assert output["all"]["status"] == "observed"
    assert output["split"]["status"] == "failed"
    assert "did not overlap" in output["split"]["reason"]
    assert output["split"]["start_utc"] == "2026-11-18T00:00:00+00:00"
    assert [(item["role"], item["loop_lag"]["samples"]) for item in output["split"]["roles"]] == [
        ("api", 5), ("collector", 5), ("analyst", 5),
    ]
    assert output["split"]["roles"][0]["routes"] == split[0]["routes"]
