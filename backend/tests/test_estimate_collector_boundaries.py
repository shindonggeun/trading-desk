import asyncio
from types import SimpleNamespace

import httpx
import pytest

from desk import demand, market_bus, shared_cache
from desk.api import DEMAND_SERVE_SEC, DEMAND_WANTS_SEC, create_app
from desk.auth import Auth
from desk.estimate import COLLECT_MARKS_SEC, SHARED_NS, BinanceEstimator
from desk.runner import make_fake_runner
from desk.settings import Settings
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


@pytest.mark.parametrize("empty_write_fails", [False, True], ids=["normal-release", "lease-expiry"])
def test_estimate_collection_stops_after_last_stream_even_with_slow_marks(tier, monkeypatch, db_url,
                                                                         empty_write_fails):
    clock, _, _, _ = tier
    binance = FakeBinance()
    marks = "/fapi/v1/premiumIndex"
    write = shared_cache.aput

    async def write_wants(namespace, key, value, ttl):
        if empty_write_fails and namespace == demand.WANT_NS and not value:
            return False  # The collector can still read the API's last successful lease.
        return await write(namespace, key, value, ttl)

    monkeypatch.setattr(shared_cache, "aput", write_wants)
    monkeypatch.setattr("desk.api.trading_soon", lambda *_: False)
    monkeypatch.setattr("desk.sessions.kr_clock", lambda _: "closed")
    bus = market_bus.Bus(clock)
    monkeypatch.setattr(market_bus, "BUS", bus)

    async def check():
        entered_slow_mark = asyncio.Event()
        slow_at = 55
        completed = []
        counts = []
        marks_started = []

        async def origin(request):
            if request.url.path == marks:
                marks_started.append(clock.t)
                if clock.t == slow_at:
                    entered_slow_mark.set()
                    await asyncio.sleep(16)
            return binance(request)

        async with httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(origin)) as http:
            estimator = BinanceEstimator(http=http, daily_closes=CLOSES.__getitem__, now=lambda: SATURDAY_KST_10AM,
                                         clock=clock, after_hours=None)
            estimator._us = {"NVDA": "NVDAUSDT"}
            settings = Settings(database_url=db_url, fake_runs=True, fake_delay=0)
            app = create_app(settings, runner=make_fake_runner(0), estimator=estimator)
            bus.configure(settings, "all")
            request = SimpleNamespace(cookies={}, state=SimpleNamespace(user=SimpleNamespace(id=1)))
            monkeypatch.setattr(app.state.market_alerts, "owner", lambda: None)
            # #1230 only the owner's stream marks estimates (a guest's polls REST): the screen is the owner's
            monkeypatch.setattr(Auth, "owner_id", lambda self: 1)
            route = next(route for route in app.routes if route.path == "/api/stream/market")

            async def collect(key):
                await estimator.collect(key)
                completed.append(clock.t)

            async def collection_pass():
                before = len(marks_started)
                with monkeypatch.context() as role:
                    role.setattr(demand, "_role", "collector")
                    served = await demand.serve({SHARED_NS: collect})
                counts.append(len(marks_started) - before)
                return served

            async def open_and_close_screen():
                stream = await route.endpoint(request, channels="quote", tickers="NVDA,005930.KS")
                try:
                    await anext(stream.body_iterator)
                    assert bus.stats()["streams"] == 1
                    await demand.flush()
                    assert await collection_pass() == 2
                finally:
                    await stream.body_iterator.aclose()
                assert bus.stats()["streams"] == 0

            monkeypatch.setattr(asyncio.get_running_loop(), "time", clock)
            assert bus.stats()["streams"] == await collection_pass() == 0
            await open_and_close_screen()
            released_at = 10
            clock.t = released_at
            await open_and_close_screen()

            # The collector's clock phase is offset from the flush loop. Its last lease can
            # survive to t=60 when clearing it fails; the t=55 marks request is still in flight.
            for tick in range(12, slow_at):
                clock.t = tick
                if tick % DEMAND_WANTS_SEC == 0:
                    await demand.flush()
                if tick >= 25 and tick % DEMAND_SERVE_SEC == 0:
                    await collection_pass()
            clock.t = slow_at
            if empty_write_fails:
                active = asyncio.create_task(collection_pass())
                mark_started = asyncio.create_task(entered_slow_mark.wait())
                try:
                    await asyncio.wait((active, mark_started), return_when=asyncio.FIRST_COMPLETED)
                    assert entered_slow_mark.is_set()
                finally:
                    mark_started.cancel()
                clock.t = 71
                served = await active
            else:
                assert await collection_pass() == 0
                served = 0
                clock.t = 71
            assert max(completed) - released_at <= 60
            assert served == 0 and demand.stats()["failed"] == 0
            assert counts[1:3] == [1, 1]
            assert all(count <= 1 for count in counts)
            assert await collection_pass() == 0
            assert counts[-1] == 0
            await bus.aclose()

    asyncio.run(check())


def test_lease_deadline_cancels_shared_estimate_read_while_other_collection_runs(tier, monkeypatch):
    clock, _, _, _ = tier

    async def check():
        entered, cancelled, finish_quote = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def origin():
            entered.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        async def estimate(_):
            await demand.once_per_pass("test-marks", origin)

        async def quote(_):
            await finish_quote.wait()

        monkeypatch.setattr(asyncio.get_running_loop(), "time", clock)
        demand.want(SHARED_NS, "NVDA")
        demand.want("quote", "NVDA")
        await demand.flush()
        monkeypatch.setattr(demand, "_role", "collector")
        clock.t = demand.WANT_TTL - 1
        active = asyncio.create_task(demand.serve({SHARED_NS: estimate, "quote": quote}))
        try:
            await entered.wait()
            clock.t = demand.WANT_TTL
            # Another callback scheduled after the lease timeout lets the cancellation run.
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            assert cancelled.is_set()
            assert not active.done()
        finally:
            finish_quote.set()
            assert await active == 1

    asyncio.run(check())
