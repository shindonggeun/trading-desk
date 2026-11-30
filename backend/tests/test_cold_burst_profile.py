import asyncio

from desk.api import BOARD_OFF_HOURS_PARALLEL
from tests.cold_burst_profile import profile


def test_concurrent_off_hours_boards_share_origin_limits():
    report = asyncio.run(profile(samples=1, origin_ms=60, http=3, bundle="off-hours-three-boards", cold_only=True))
    cold = report["states"]["cold"]

    assert 1 < cold["yahoo_at_once_max"] <= BOARD_OFF_HOURS_PARALLEL
    assert 1 < cold["binance_at_once_max"] <= BOARD_OFF_HOURS_PARALLEL
    assert cold["origin_calls_per_bundle"] == {
        "binance_exchangeInfo": 1,
        "binance_markPriceKlines": 24,
        "binance_premiumIndex": 1,
        "broker_quote": 24,
        "yahoo_closes": 24,
    }
