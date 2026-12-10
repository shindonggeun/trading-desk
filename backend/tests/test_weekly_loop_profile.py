"""#1306 the weekly map / watchboard loop profile still runs (its numbers are in the PR, not asserted here)."""

import asyncio

from tests.weekly_loop_profile import SCENARIOS, profile


def test_the_weekly_loop_profile_runs_every_scenario():
    report = asyncio.run(profile(concurrent=2, rounds=1))
    assert set(report["scenarios"]) == set(SCENARIOS)
    assert all(r["health_samples"] > 0 for r in report["scenarios"].values())
