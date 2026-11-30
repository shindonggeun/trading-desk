from copy import deepcopy

import pytest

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
