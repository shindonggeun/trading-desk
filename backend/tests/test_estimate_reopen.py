"""Offline collector-to-API estimate replay at the regular session boundary."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from desk import market_bus, shared_cache


class _Redis:
    def __init__(self):
        self.messages = asyncio.Queue()

    async def publish(self, channel, wire):
        assert channel == shared_cache.channel("market")
        await self.messages.put(wire)


@pytest.mark.parametrize("ticker,opens", [
    ("NVDA", datetime(2026, 11, 23, 14, 30, tzinfo=UTC)),
    ("005930.KS", datetime(2026, 11, 23, 0, 0, tzinfo=UTC)),
])
@pytest.mark.parametrize("observed_offset", [-8, 2], ids=["reconnect", "late-observation"])
def test_redis_estimate_does_not_keep_the_quote_channel_fresh_after_open(monkeypatch, ticker, opens, observed_offset):
    class Clock(datetime):
        wall = opens + timedelta(seconds=observed_offset)

        @classmethod
        def now(cls, tz=None):
            return cls.wall.astimezone(tz) if tz else cls.wall.replace(tzinfo=None)

    monkeypatch.setattr(market_bus, "datetime", Clock)
    monkeypatch.setattr(shared_cache, "_box", Fernet(Fernet.generate_key()))

    async def check():
        redis = _Redis()
        monkeypatch.setattr(shared_cache, "publisher", lambda: redis)

        def monotonic():
            return (Clock.wall - opens).total_seconds()

        collector, api = market_bus.Bus(monotonic), market_bus.Bus(monotonic)
        settings = SimpleNamespace(market_stream=True)
        collector.configure(settings, "all")
        api.configure(settings, "all")
        collector.mode = "redis"
        names = frozenset({ticker})
        original = api.subscribe(("quote",), names, owner=False, reads=True)
        api.unsubscribe(original)
        try:
            waiting = api.subscribe(("quote",), names, owner=False, reads=True) if observed_offset >= 0 else None
            fetched_at = (opens - timedelta(seconds=10)).isoformat(timespec="seconds")
            collector.publish("quote", ticker, {"ticker": ticker, "price": 100, "state": "estimate",
                              "session": "pre", "fetched_at": fetched_at}, market_bus.ESTIMATE_SOURCE, fetched_at)
            # Seal and publish on the collector side, then run the API's Redis consumer on the wire payload.
            api._receive(await asyncio.wait_for(redis.messages.get(), 3))
            assert api.stats()["received_remote"] == 1
            if waiting is not None:
                assert waiting.queue.empty()
                assert api.degraded(waiting) == (["quote"], "stale")
                api.unsubscribe(waiting)
            if observed_offset < 0:
                before = api.subscribe(("quote",), names, owner=False, reads=True)
                assert [e["payload"]["fetched_at"] for e in api.snapshot(before)] == [fetched_at]
                assert api.degraded(before) == ([], None)
                api.unsubscribe(before)
            Clock.wall = opens + timedelta(seconds=4)
            reopened = api.subscribe(("quote",), names, owner=False, reads=True)
            assert api.snapshot(reopened) == []
            assert api.degraded(reopened) == (["quote"], "stale")

            collector.publish("quote", ticker, {"ticker": ticker, "price": 102}, "kis")
            api._receive(await asyncio.wait_for(redis.messages.get(), 3))
            assert [e["source"] for e in api.snapshot(reopened)] == ["kis"]
            assert api.degraded(reopened) == ([], None)
        finally:
            await collector.aclose()
            await api.aclose()

    asyncio.run(check())
