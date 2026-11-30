"""#653: a gap in refreshed source candles must not demote a confirmed daily bar."""

import asyncio
from datetime import timedelta

import pytest

from desk import live_bars as lb
from tests.test_api import OWNER, PASSWORD
from tests.test_estimate import _client, _estimator
from tests.test_live_bars import Estimator, Prices, _bar, _et, _iso, _session


@pytest.mark.parametrize("gap_source", ["yahoo", "toss"])
def test_live_candles_keeps_a_confirmed_slot_when_source_temporarily_omits_it(db_url, monkeypatch, gap_source):
    chart_time = _et("2026-11-23T17:00:00")
    now, clock = [chart_time], [0.0]
    previous = _bar(_et("2026-11-20T00:00:00"))
    confirmed = _bar(_et("2026-11-23T00:00:00"), o=102, h=109, lo=101, c=107, volume=1000)
    prices = Prices(bars=[previous, confirmed], series="yahoo")
    estimates = Estimator(price=123.0)
    estimates.est.fetched_at = _iso(chart_time - timedelta(seconds=5))
    chart = lb.LiveBars(prices, estimates, _session("post"), clock=lambda: clock[0], now=lambda: now[0])
    monkeypatch.setattr(lb, "LiveBars", lambda *_args, **_kwargs: chart)
    backing_estimator, _ = _estimator(chart_time)

    with _client(db_url, backing_estimator) as client:
        login = client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        assert login.status_code == 204

        def read():
            response = client.get("/api/candles/live", params={"ticker": "NVDA", "interval": "1d"})
            assert response.status_code == 200
            return response.json()

        assert read()["bar"] == confirmed

        clock[0] += lb.TTL_SEC + 1
        now[0] += timedelta(seconds=lb.TTL_SEC + 1)
        prices.series = gap_source
        # Toss uses UTC midnight for the trading date, while Yahoo uses exchange midnight.
        prices.bars = [previous if gap_source == "yahoo" else {**previous, "at": "2026-11-20T00:00:00+00:00"}]
        late = read()
        assert late["bar"] == confirmed and late["state"] == "price_only"
        assert (late["series_source"], late["source"], late["price"]) == ("yahoo", "binance-estimate", 123.0)

        clock[0] += lb.TTL_SEC + 1
        corrected = {**confirmed, "close": 106.0, "volume": 1001}
        prices.series = "yahoo"
        prices.bars = [previous, corrected]
        assert read()["bar"] == corrected

        clock[0] += lb.TTL_SEC + 1
        now[0] = chart_time + timedelta(days=1)
        estimates.est.fetched_at = _iso(now[0])
        next_slot = read()
        assert next_slot["state"] == "appended"
        assert next_slot["bar"] == _bar(_et("2026-11-24T00:00:00"), o=123, h=123, lo=123, c=123,
                                        volume=0, estimated=True)


def test_malformed_provider_bar_is_not_retained_as_a_confirmed_slot():
    now = _et("2026-11-23T17:00:00")
    clock = [0.0]
    previous = _bar(_et("2026-11-20T00:00:00"))
    slot = _et("2026-11-23T00:00:00")
    prices = Prices(bars=[previous, _bar(slot, c=float("inf"))], series="yahoo")
    chart = lb.LiveBars(prices, Estimator(price=123.0), _session("post"), clock=lambda: clock[0], now=lambda: now)

    async def get_estimate():
        await chart.get("NVDA", "1d")
        clock[0] += lb.TTL_SEC + 1
        prices.bars = [previous]
        return await chart.get("NVDA", "1d")

    got = asyncio.run(get_estimate())
    assert got["state"] == "appended"
    assert got["bar"] == _bar(slot, o=123, h=123, lo=123, c=123, volume=0, estimated=True)
