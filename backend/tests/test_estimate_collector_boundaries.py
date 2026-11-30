import asyncio
from types import SimpleNamespace

import httpx
import pytest

from desk import demand, shared_cache
from desk.estimate import COLLECT_MARKS_SEC, SHARED_NS, BinanceEstimator
from tests.screen_cache_benchmark import _AsyncRedis, _RedisStore, _SyncRedis
from tests.test_estimate import CLOSES, SATURDAY_KST_10AM, Clock, FakeBinance


@pytest.fixture
def tier(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(demand, "time", SimpleNamespace(monotonic=clock))
    store = _RedisStore(0, clock=clock)
    sync, client = _SyncRedis(store), _AsyncRedis(store)
    shared_cache.use(sync, client)
    demand.configure("api")
    token = demand.SCREEN.set(True)
    try:
        yield clock, store, sync, client
    finally:
        demand.SCREEN.reset(token)
        demand.configure("")
        shared_cache.use(None, None)


def test_zero_wanted_stops_collection_on_the_next_pass(tier, monkeypatch):
    clock, store, _, _ = tier
    calls = []

    async def origin(key):
        calls.append(key)

    async def check():
        demand.want(SHARED_NS, "NVDA")
        clock.t = demand.KEEP_SEC
        await demand.flush()
        with monkeypatch.context() as role:
            role.setattr(demand, "_role", "collector")
            assert await demand.serve({SHARED_NS: origin}) == 1
        clock.t += demand.EVERY[SHARED_NS] + 1
        await demand.flush()
        writes = store.calls["async_set"]
        await demand.flush()
        assert store.calls["async_set"] == writes
        with monkeypatch.context() as role:
            role.setattr(demand, "_role", "collector")
            assert await demand.serve({SHARED_NS: origin}) == 0
        assert calls == ["NVDA"]

    asyncio.run(check())


def test_failed_empty_want_write_leaves_expiry_as_a_fallback(tier, monkeypatch):
    clock, _, sync, client = tier
    writes = []

    async def unavailable(*args, **kwargs):
        writes.append(1)
        raise ConnectionError("synthetic Redis disconnect")

    async def check():
        demand.want(SHARED_NS, "NVDA")
        clock.t = demand.KEEP_SEC
        await demand.flush()
        clock.t += 1
        with monkeypatch.context() as failure:
            failure.setattr(client, "set", unavailable)
            await demand.flush()
        assert writes == [1]
        assert demand._sent[0] == {(SHARED_NS, "NVDA")}
        shared_cache.use(sync, client)
        clock.t += demand.WANT_TTL
        with monkeypatch.context() as role:
            role.setattr(demand, "_role", "collector")
            assert await demand.read() == {}

    asyncio.run(check())


@pytest.mark.parametrize("failure", [None, "anchor", "marks"])
def test_each_estimate_pass_shares_contract_reads_even_after_a_slow_or_failed_row(tier, monkeypatch, failure):
    clock, _, _, _ = tier
    monkeypatch.setattr(demand, "PARALLEL", 1)
    binance = FakeBinance(missing_anchor=failure == "anchor")

    def origin(request):
        if failure == "marks" and request.url.path.endswith("/premiumIndex"):
            binance.calls.append(request.url.path)
            return httpx.Response(503)
        return binance(request)

    async def check():
        async with httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(origin)) as http:
            estimator = BinanceEstimator(http=http, daily_closes=lambda _: CLOSES["BRK-B"],
                                         now=lambda: SATURDAY_KST_10AM, clock=clock, after_hours=None)

            async def collect(ticker):
                try:
                    await estimator.collect(ticker)
                finally:
                    if clock.t == 0:
                        clock.t = COLLECT_MARKS_SEC + 0.5

            for ticker in ("BRK-B", "BRK.B"):
                demand.want(SHARED_NS, ticker)
            await demand.flush()
            monkeypatch.setattr(demand, "_role", "collector")
            assert await demand.serve({SHARED_NS: collect}) == (2 if failure is None else 0)
            assert binance.calls.count("/fapi/v1/markPriceKlines") == 1
            assert binance.calls.count("/fapi/v1/premiumIndex") == (failure != "anchor")
            if failure is None:
                for ticker in ("BRK-B", "BRK.B"):
                    entry = await shared_cache.aget(SHARED_NS, ticker)
                    assert entry and entry[0]["contract"] == "BRKBUSDT"
                clock.t = demand.EVERY[SHARED_NS]
                assert await demand.serve({SHARED_NS: collect}) == 2
                assert binance.calls.count("/fapi/v1/premiumIndex") == 2
                assert binance.calls.count("/fapi/v1/markPriceKlines") == 1

    asyncio.run(check())


def test_cancelling_the_collector_cancels_pending_marks_without_publishing(tier, monkeypatch):
    clock, _, _, _ = tier
    binance = FakeBinance()

    async def check():
        entered, cancelled = asyncio.Event(), asyncio.Event()

        async def origin(request):
            if request.url.path.endswith("/premiumIndex"):
                entered.set()
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()
            return binance(request)

        async with httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(origin)) as http:
            estimator = BinanceEstimator(http=http, daily_closes=lambda _: CLOSES["NVDA"],
                                         now=lambda: SATURDAY_KST_10AM, clock=clock, after_hours=None)
            demand.want(SHARED_NS, "NVDA")
            await demand.flush()
            monkeypatch.setattr(demand, "_role", "collector")
            task = asyncio.create_task(demand.serve({SHARED_NS: estimator.collect}))
            try:
                await asyncio.wait_for(entered.wait(), 3)
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            assert cancelled.is_set()
            assert await shared_cache.aget(SHARED_NS, "NVDA") is None

    asyncio.run(check())
