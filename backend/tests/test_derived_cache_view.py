"""#1335 the derived caches (support / resistance, gap odds, oscillator, the projection, the levels' line gaps) and
the off-hours estimator's NXT · KRX after-hours trades are kept per request view (desk.view): a value the owner's
view made is never another account's hit (its presence and how fast it answers would tell which tickers the owner
read lately), a guest's values never reach the shared tier (Redis), live a short while and never evict the owner's,
and a guest's source work runs a few at a time. The owner's view - and the desk's own work outside requests (the
prewarm, the collector) - keeps the memory and the shared tier as before."""

import asyncio
import threading
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime

import fakeredis
import pytest

from desk import gap_fill, oscillator, sr, view
from desk import shared_cache as sc
from desk.estimate import CACHE_MAX, BinanceEstimator, Overtime
from desk.projection import Projections
from desk.ttl_cache import TTLCache
from tests.test_gap_fill import series
from tests.test_sr import DAILY, WEEKLY, _source


@contextmanager
def _guest(guest: bool = True):
    token = view.GUEST.set(guest)
    try:
        yield
    finally:
        view.GUEST.reset(token)


async def _as(guest: bool, read):
    with _guest(guest):
        return await read()


@pytest.fixture
def redis():
    server = fakeredis.FakeServer()
    sync = fakeredis.FakeRedis(server=server, decode_responses=True)
    sc.use(sync, fakeredis.FakeAsyncRedis(server=server, decode_responses=True))
    yield sync
    sc.use(None, None)


# ------------------------------------------------------------------ TieredCache


def test_a_tiered_cache_keeps_the_owners_values_from_a_guest_and_a_guests_from_redis(redis):
    cache = sc.TieredCache("osc", TTLCache(8, 900))
    cache.put("NVDA", {"zone": "hot"})                          # the owner's view (outside a request)
    assert len(redis.keys("*")) == 1
    with _guest():
        assert cache.get("NVDA") is None and cache.entry("NVDA") is None       # not the owner's hit
        assert asyncio.run(cache.aget("NVDA")) is None
        cache.put("NVDA", {"zone": "guest"})
        asyncio.run(cache.aput("AMD", {"zone": "guest"}))
        assert cache.get("NVDA") == {"zone": "guest"} and len(cache) == 2
    assert len(redis.keys("*")) == 1                            # a guest's value never reaches the shared tier
    assert cache.get("NVDA") == {"zone": "hot"} and cache.get("AMD") is None   # nor the owner's memory
    assert cache.local.entry("NVDA") is not None and cache.guest.entry((view.GUEST_KEY, "NVDA")) is not None

    other = sc.TieredCache("osc", TTLCache(8, 900))             # another process: its memory is cold
    with _guest():
        assert other.get("NVDA") is None                        # the owner's shared value is no guest's hit
    assert other.get("NVDA") == {"zone": "hot"}                 # ...and still the owner's
    cache.clear()
    assert len(cache.local) == 0 and len(cache.guest) == 0


def test_a_guest_never_asks_the_shared_tier(monkeypatch):
    asked = []
    for name in ("get", "put", "aget", "aput"):
        monkeypatch.setattr(sc, name, lambda *a, _n=name, **k: asked.append(_n))
    cache = sc.TieredCache("sr", TTLCache(8, 300))
    with _guest():
        cache.get("X")
        cache.put("X", 1)
        cache.put("Y", 1, 0)            # "do not keep"
        asyncio.run(cache.aput("Z", 1))
        asyncio.run(cache.aget("W"))
        assert cache.get("X") == 1 and cache.get("Y") is None
    assert asked == []


def test_guest_entries_are_short_lived_bounded_and_never_evict_the_owners():
    clock = [0.0]
    cache = sc.TieredCache("gap_fill", TTLCache(128, 1800, clock=lambda: clock[0]))
    for i in range(128):
        cache.put(f"O{i}", i)
    with _guest():
        for i in range(sc.GUEST_MAX + 10):
            cache.put(f"G{i}", i, 1800)                         # asked for the owner's TTL: a minute at most
        assert len(cache) == sc.GUEST_MAX
    assert len(cache) == 128 and cache.get("O0") == 0           # every owner entry stays
    clock[0] = sc.GUEST_TTL_SEC
    with _guest():
        assert cache.get(f"G{sc.GUEST_MAX + 9}") is None        # gone after GUEST_TTL_SEC
    assert cache.get("O0") == 0


def test_guest_slots_bound_a_guests_work_and_let_the_owner_through():
    slots = sc.GuestSlots(2, 3)
    running, peak, busy = [0], [0], []

    async def work(guest: bool):
        async def body():
            try:
                async with slots.hold():
                    running[0] += 1
                    peak[0] = max(peak[0], running[0])
                    await asyncio.sleep(0.01)
                    running[0] -= 1
            except sc.GuestBusy:
                busy.append(guest)
        await _as(guest, body)

    async def run():
        await asyncio.gather(*(work(True) for _ in range(5)))
        guests = peak[0]
        peak[0] = 0
        async with slots.hold():                                 # the owner's view: no gate at all
            await asyncio.gather(*(work(False) for _ in range(5)))
        return guests

    assert asyncio.run(run()) == 2 and peak[0] == 5
    assert busy == [True, True]                                  # 3 waiting at most: the other 2 are told busy


# ------------------------------------------------------------------ the derived views


def test_support_resistance_the_owner_framed_is_no_guests_hit(redis):
    sr._CACHE.clear()
    source, _ = _source()
    frames = []
    real = sr._frame

    async def counted(*args, **kwargs):
        frames.append(view.guest())
        return await real(*args, **kwargs)

    async def run():
        owner = await _as(False, lambda: sr.support_resistance(source, "NVDA"))
        keys = len(redis.keys("*"))
        guest = await _as(True, lambda: sr.support_resistance(source, "NVDA"))
        again = await _as(True, lambda: sr.support_resistance(source, "NVDA"))
        mine = await _as(False, lambda: sr.support_resistance(source, "NVDA"))
        return owner, guest, again, mine, keys

    sr._frame = counted
    try:
        owner, guest, again, mine, keys = asyncio.run(run())
    finally:
        sr._frame = real
    assert frames == [False, True]                   # the guest framed its own; each view's second read hit
    assert mine is owner and again is guest and guest["levels"] == owner["levels"]   # the same answer
    assert keys == 1 and len(redis.keys("*")) == 1   # only the owner's levels are shared
    assert asyncio.run(_as(True, lambda: _held("NVDA")))
    sr._CACHE.guest.clear()
    assert sr.held("NVDA") and not asyncio.run(_as(True, lambda: _held("NVDA")))   # the owner's is no guest's
    sr._CACHE.clear()


async def _held(ticker):
    return sr.held(ticker)


def test_gap_odds_the_owner_read_are_no_guests_hit_and_its_failure_no_guests_either():
    gap_fill._CACHE.clear()
    fetched = []

    def fetch(ticker):
        fetched.append(view.guest())
        return series()

    owner = gap_fill.read(fetch, "QQQ")
    with _guest():
        assert gap_fill.cached("QQQ") is None
        guest = gap_fill.read(fetch, "QQQ")
        assert gap_fill.read(fetch, "QQQ") is guest
    assert gap_fill.read(fetch, "QQQ") is owner and gap_fill.cached("QQQ") is owner
    assert fetched == [False, True] and guest["open"] == owner["open"]

    def broken(ticker):
        raise RuntimeError("down")

    with pytest.raises(RuntimeError):
        gap_fill.read(broken, "SPY")                 # the owner's read failed a moment ago...
    with _guest():
        assert gap_fill.read(fetch, "SPY")["ticker"] == "SPY"    # ...which a guest's read does not tell
    gap_fill._CACHE.clear()
    gap_fill._failed.clear()


def test_a_guest_never_waits_on_the_owners_gap_read():
    gap_fill._CACHE.clear()
    started, release = threading.Event(), threading.Event()

    def slow(ticker):
        started.set()
        release.wait(5)
        return series()

    owner = threading.Thread(target=gap_fill.read, args=(slow, "IWM"))
    owner.start()
    assert started.wait(5)
    try:
        with _guest():
            assert gap_fill.read(lambda t: series(), "IWM")["ticker"] == "IWM"
        assert not release.is_set() and owner.is_alive()     # answered while the owner's read still held its lock
    finally:
        release.set()
        owner.join(5)
    gap_fill._CACHE.clear()


def test_an_oscillator_the_owner_read_is_no_guests_hit():
    oscillator._CACHE.clear()
    fetched = []

    def fetch(ticker, interval):
        fetched.append(view.guest())
        return DAILY

    owner = oscillator.read(fetch, "NVDA")
    with _guest():
        guest = oscillator.read(fetch, "NVDA")
        assert oscillator.read(fetch, "NVDA") is guest
    assert oscillator.read(fetch, "NVDA") is owner
    assert fetched == [False, True] and guest["zone"] == owner["zone"]
    oscillator._CACHE.clear()


def test_a_projection_the_owner_built_is_no_guests_hit():
    built = []
    projections = Projections()

    async def levels():
        built.append(view.guest())
        return sr.compute(DAILY, WEEKLY)

    async def bars_for(_levels):
        return DAILY, "1d"

    async def run():
        owner = await _as(False, lambda: projections.get("NVDA", "swing", 300.0, levels, bars_for))
        guest = await _as(True, lambda: projections.get("NVDA", "swing", 300.0, levels, bars_for))
        await _as(True, lambda: projections.get("NVDA", "swing", 300.0, levels, bars_for))
        await _as(False, lambda: projections.get("NVDA", "swing", 300.0, levels, bars_for))
        return owner, guest

    owner, guest = asyncio.run(run())
    assert built == [False, True] and owner["ticker"] == guest["ticker"] == "NVDA"
    assert projections.held("NVDA", "swing", 300.0)
    assert projections._cache.entry((view.GUEST_KEY, "NVDA", "swing")) is None    # not in the owner's memory
    assert projections._guest.entry((view.GUEST_KEY, "NVDA", "swing")) is not None
    assert projections._guest.ttl <= sc.GUEST_TTL_SEC


def test_guest_projections_never_evict_the_owners_nor_call_the_model():
    noted = []
    projections = Projections(note_fn=lambda prompt: noted.append(prompt) or None)

    async def levels():
        return sr.compute(DAILY, WEEKLY)

    async def bars_for(_levels):
        return DAILY, "1d"

    @asynccontextmanager
    async def slot():
        yield True

    async def run():
        await _as(False, lambda: projections.get("NVDA", "swing", 300.0, levels, bars_for))
        for i in range(300):
            await _as(True, lambda i=i: projections.get(f"T{i}", "swing", 300.0, levels, bars_for, slot=slot))
        await asyncio.gather(*projections._tasks)

    asyncio.run(run())
    assert projections.held("NVDA", "swing", 300.0) and len(projections._guest) == sc.GUEST_MAX
    assert noted == []


# ------------------------------------------------------------------ the NXT · KRX after-hours trades


def _estimator():
    at = datetime(2026, 11, 11, 7, 30, tzinfo=UTC)
    reads = []

    def after_hours(code):
        reads.append(("nxt", code, view.guest()))
        return (205000.0, at, True) if code == "005930" else None

    def overtime(code):
        reads.append(("ot", code, view.guest()))
        return Overtime(31900.0, at, 32000.0, "single")

    return BinanceEstimator(after_hours=after_hours, overtime=overtime), reads


def test_the_owners_nxt_and_after_hours_trades_are_no_guests_hits():
    est, reads = _estimator()

    async def run():
        owner = await _as(False, lambda: est._nxt_trade("005930"))
        ot = await _as(False, lambda: est._overtime_trade("035720"))
        guest = await _as(True, lambda: est._nxt_trade("005930"))
        guest_ot = await _as(True, lambda: est._overtime_trade("035720"))
        await _as(True, lambda: est._nxt_trade("005930"))           # the guest's own hit
        await _as(True, lambda: est._overtime_trade("035720"))
        await _as(False, lambda: est._nxt_trade("005930"))          # the owner's still a hit
        await _as(False, lambda: est._overtime_trade("035720"))
        await est.aclose()
        return owner, ot, guest, guest_ot

    owner, ot, guest, guest_ot = asyncio.run(run())
    assert owner == guest and ot == guest_ot
    assert reads == [("nxt", "005930", False), ("ot", "035720", False),
                     ("nxt", "005930", True), ("ot", "035720", True)]


def test_a_code_the_owner_found_on_nxt_is_not_what_a_guest_knows():
    """#283 a code seen on NXT skips the KRX after-hours read; the owner's sighting must not tell a guest that the
    owner read that code (a guest's after-hours read answers as if nobody had)."""
    est, reads = _estimator()

    async def run():
        await _as(False, lambda: est._nxt_trade("005930"))
        assert await _as(False, lambda: est._overtime_trade("005930")) is None     # the owner's: skipped
        found = await _as(True, lambda: est._overtime_trade("005930"))             # the guest's: read
        await est.aclose()
        return found

    assert asyncio.run(run()) is not None and reads[-1] == ("ot", "005930", True)


def test_a_guests_nxt_reads_never_evict_the_owners():
    est, _ = _estimator()

    async def run():
        await _as(False, lambda: est._nxt_trade("005930"))
        for i in range(CACHE_MAX + 5):
            await _as(True, lambda i=i: est._nxt_trade(f"{i:06d}"))
        await est.aclose()

    asyncio.run(run())
    assert "005930" in est._nxt and "005930" in est._nxt_listed
    assert sum(isinstance(k, tuple) for k in est._nxt) <= CACHE_MAX


def test_a_guests_naver_reads_are_one_at_a_time():
    at = datetime(2026, 11, 11, 7, 30, tzinfo=UTC)
    lock = threading.Lock()
    now, peak = [0], [0]

    def after_hours(code):
        with lock:
            now[0] += 1
            peak[0] = max(peak[0], now[0])
        threading.Event().wait(0.02)
        with lock:
            now[0] -= 1
        return (205000.0, at, True)

    est = BinanceEstimator(after_hours=after_hours)

    async def run():
        await asyncio.gather(*(_as(True, lambda i=i: est._nxt_trade(f"{i:06d}")) for i in range(4)))
        guests = peak[0]
        peak[0] = 0
        await asyncio.gather(*(_as(False, lambda i=i: est._nxt_trade(f"{i + 10:06d}")) for i in range(4)))
        await est.aclose()
        return guests

    assert asyncio.run(run()) == 1 and peak[0] > 1


# ------------------------------------------------------------------ over HTTP


def test_routes_keep_another_accounts_derived_reads_apart_from_the_owners(db_url):
    """The request view reaches the derived caches: another signed-in account's oscillator read asks the source
    itself, its levels sit in the guest memory, and the owner's second reads still hit. One client (one lifespan:
    the broker issuer lock), accounts in turn."""
    from tests.test_favorites import OTHER, OWNER, PASSWORD, _app, _login

    oscillator._CACHE.clear()
    sr._CACHE.clear()
    source, yahoo = _source()
    app = _app(db_url, prices=source)

    def switch(client, username):
        client.post("/api/auth/logout")
        assert client.post("/api/auth/login", json={"username": username, "password": PASSWORD}).status_code == 204

    def oscillator_reads():
        return sum(1 for interval, _ in yahoo if interval == "1d")

    with _login(app) as client:
        assert client.get("/api/oscillator", params={"ticker": "NVDA"}).status_code == 200
        assert client.get("/api/levels", params={"ticker": "NVDA"}).status_code == 200
        owner_reads = oscillator_reads()
        switch(client, OTHER)
        assert client.get("/api/oscillator", params={"ticker": "NVDA"}).status_code == 200
        assert oscillator_reads() == owner_reads + 1             # not the owner's hit
        assert client.get("/api/oscillator", params={"ticker": "NVDA"}).status_code == 200
        assert client.get("/api/levels", params={"ticker": "NVDA"}).status_code == 200
        switch(client, OWNER)
        assert client.get("/api/oscillator", params={"ticker": "NVDA"}).status_code == 200
        assert client.get("/api/levels", params={"ticker": "NVDA"}).status_code == 200
    assert oscillator_reads() == owner_reads + 1
    assert len(oscillator._CACHE.local) == 1 and len(oscillator._CACHE.guest) == 1
    assert len(sr._CACHE.local) == 1 and len(sr._CACHE.guest) == 1
    oscillator._CACHE.clear()
    sr._CACHE.clear()


def test_the_owners_batches_never_wait_behind_a_guests():
    """#1335 review: a guest's batch items wait for their own work (DERIVED, a source of their own) inside their
    gates - in the owner's gates they held the owner's lower section back (0.8 s alone, 2.9 s beside two guests').
    Here every Yahoo read of the guests' source hangs until the end, and the owner's four batches still answer."""
    import time

    from tests.cold_burst_profile import _Origin
    from tests.owner_guest_batch_profile import OWNER_TICKERS, desk, lower_section

    origin = _Origin(5)
    release = threading.Event()

    def hanging(ticker, interval, count):
        release.wait(60)
        return origin.yahoo_candles(ticker, interval, count)

    async def run():
        async with desk(origin, guests=1, guest_yahoo=hanging) as (owner, (guest,), reset):
            reset()
            stuck = asyncio.ensure_future(lower_section(guest, OWNER_TICKERS))
            try:
                await asyncio.sleep(0.2)                            # the guest's items in their gates
                assert not stuck.done()
                took, failed = await asyncio.wait_for(lower_section(owner, OWNER_TICKERS), 30)
                assert failed == 0
            finally:
                release.set()
            await asyncio.wait_for(stuck, 60)                        # the guest's answers come once read
            return took

    start = time.perf_counter()
    try:
        assert asyncio.run(run()) < 30
    finally:
        release.set()
    assert time.perf_counter() - start < 60


def test_a_guests_yahoo_only_batch_reads_as_many_at_once_as_its_yahoo_bound():
    """#1366 a guest's Yahoo-only candles items (the favourites' sparks) wait under its lane's Yahoo gate - as many
    as a guest's Yahoo reads may be under way (desk.prices.GUEST_YAHOO_PARALLEL), not half of them (a cold 24-ticker
    spark batch took 2.1 s, 1.0 s now) - and never more: the bound that keeps a guest off the owner's threads. The
    watch group's reads (the lane's candles gate) the same."""
    from desk import api, prices
    from tests.cold_burst_profile import FAVORITES, _Origin
    from tests.owner_guest_batch_profile import desk

    assert api.GUEST_YAHOO_BATCH == prices.GUEST_YAHOO_PARALLEL > api.GUEST_BATCH_PARALLEL
    origin = _Origin(5)
    lock, now, peak = threading.Lock(), [0], [0]
    release = threading.Event()

    def held(ticker, interval, count):
        with lock:
            now[0] += 1
            peak[0] = max(peak[0], now[0])
        try:
            release.wait(30)
        finally:
            with lock:
                now[0] -= 1
        return origin.yahoo_candles(ticker, interval, count)

    async def peak_of(guest, path: str, params: dict):
        peak[0] = 0
        release.clear()
        asked = asyncio.ensure_future(guest.get(path, params=params))
        try:
            for _ in range(200):
                if peak[0] >= prices.GUEST_YAHOO_PARALLEL:
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.2)                                 # a fifth would have started by now
            seen = peak[0]
        finally:
            release.set()
        return seen, await asyncio.wait_for(asked, 30)

    async def run():
        async with desk(origin, guests=1, guest_yahoo=held) as (_owner, (guest,), reset):
            reset()
            sparks = await peak_of(guest, "/api/batch/candles", {
                "tickers": ",".join(FAVORITES[:12]), "interval": "5m", "count": 78})
            reset()
            group = await peak_of(guest, "/api/market/watchboard", {"group": "semiconductors", "days": 30})
            return sparks, group

    try:
        (seen, response), (group_seen, group) = asyncio.run(run())
    finally:
        release.set()
    assert seen == prices.GUEST_YAHOO_PARALLEL
    items = response.json()["items"]
    assert response.status_code == 200 and len(items) == 12
    assert all(len(item["bars"]) == 78 for item in items.values())
    assert group_seen == prices.GUEST_YAHOO_PARALLEL and group.status_code == 200   # the candles gate: the watch group


def test_a_guests_playbooks_batch_reads_its_quotes_in_one_broker_call():
    """#1367 a guest's playbooks batch reads the quotes of the tickers it computes in one broker call
    (desk.prices.PriceSource.prime) - 12 calls queued PRIVATE_BROKER_PARALLEL at a time beside their daily reads
    took a cold 2.1 s - and its broker calls stay under that bound. The owner's reads as before (its source shares
    the collector's quotes: one each, no batch); a warm batch calls nothing."""
    from desk import prices
    from tests.cold_burst_profile import FAVORITES, _Origin
    from tests.owner_guest_batch_profile import desk

    tickers = ",".join(FAVORITES[:12])
    origin = _Origin(5)

    async def calls(client) -> dict:
        origin.calls.clear()
        origin.broker_peak = origin.broker_candles_peak = 0
        response = await client.get("/api/batch/playbooks", params={"tickers": tickers})
        items = response.json()["items"]
        assert response.status_code == 200 and len(items) == 12
        assert not [t for t, item in items.items() if "error" in item]
        return {k: v for k, v in origin.calls.items() if k.startswith("broker")}

    async def run():
        async with desk(origin, guests=1) as (owner, (guest,), reset):
            reset()
            seen = {"owner": await calls(owner), "owner_warm": await calls(owner)}
            reset()
            seen["guest"] = await calls(guest)
            seen["guest_peak"] = origin.broker_candles_peak
            seen["guest_warm"] = await calls(guest)
            return seen

    seen = asyncio.run(run())
    assert seen["owner"] == {"broker_quote": 12, "broker_candles": 12}
    assert seen["guest"] == {"broker_quotes": 1, "broker_candles": 12}
    assert 1 < seen["guest_peak"] <= prices.PRIVATE_BROKER_PARALLEL
    assert seen["owner_warm"] == seen["guest_warm"] == {}


def test_a_guests_primed_quotes_are_its_own_and_never_the_owners():
    """#1367 security review: the guest's read-ahead quotes (prime) go to the guest's own source - after the owner's
    batch held all twelve, the guest's still reads the broker itself, and a quote only the owner's source holds
    (marked here) is in no guest item. The owner's source gains nothing from the guest's batch, and the owner's
    batch primes nothing (its source shares the collector's quotes)."""
    from unittest.mock import patch

    from desk import prices
    from tests.cold_burst_profile import FAVORITES, _Origin
    from tests.owner_guest_batch_profile import desk

    tickers = FAVORITES[:12]
    origin = _Origin(5)
    primed: list[tuple[bool, tuple[str, ...]]] = []
    sources: dict[bool, prices.PriceSource] = {}
    quote, prime = prices.PriceSource.quote, prices.PriceSource.prime

    async def seen_quote(self, ticker):
        sources[self.shared] = self
        return await quote(self, ticker)

    async def seen_prime(self, names):
        primed.append((self.shared, tuple(names)))
        return await prime(self, names)

    async def batch(client) -> dict:
        response = await client.get("/api/batch/playbooks", params={"tickers": ",".join(tickers)})
        assert response.status_code == 200
        return response.json()["items"]

    async def run():
        async with desk(origin, guests=1) as (owner, (guest,), reset):
            reset()
            await batch(owner)
            main = sources[True]
            assert set(tickers) <= set(main._quotes)
            for ticker, (at, held) in list(main._quotes.items()):     # the owner's alone: a mark no guest may see
                main._quotes[ticker] = (at, prices.Quote(ticker, 1.0, held.currency, "owner-only", held.fetched_at))
            owner_held = dict(main._quotes)
            origin.calls.clear()
            items = await batch(guest)
            return items, owner_held, dict(main._quotes), dict(origin.calls)

    with patch.object(prices.PriceSource, "quote", seen_quote), \
            patch.object(prices.PriceSource, "prime", seen_prime):
        items, owner_before, owner_after, calls = asyncio.run(run())
    assert len(primed) == 1 and not primed[0][0]                        # the guest's alone: the owner's primed nothing
    assert sorted(primed[0][1]) == sorted(tickers)
    assert calls.get("broker_quotes") == 1 and "broker_quote" not in calls
    assert owner_after == owner_before                                   # the guest's quotes never land there
    assert not [t for t, item in items.items() if "error" in item]
    assert "owner-only" not in repr(items)
    lives = [item["live"] for item in items.values() if item.get("live")]
    assert lives and all(live["source"] != "owner-only" and live["price"] != 1.0 for live in lives)


@pytest.mark.parametrize("broken", ["fails", "hangs"])
def test_a_guests_playbooks_batch_answers_when_its_quotes_read_fails_or_hangs(broken, monkeypatch):
    """#1367 review: the guest's one-call quotes read (prime) failing or hanging (Toss' 429 retries, its timeout)
    holds the batch at most api.PRIME_WAIT_SEC - then every item reads its own quote, as before #1367 (a failed read
    already fell back to Yahoo for them), and answers."""
    import time

    from desk import api
    from tests.cold_burst_profile import FAVORITES, _Broker, _Origin
    from tests.owner_guest_batch_profile import desk

    async def quotes(self, symbols):
        self.origin.hit("broker_quotes")
        if broken == "fails":
            raise RuntimeError("rate limited")
        await asyncio.sleep(30)

    monkeypatch.setattr(_Broker, "quotes", quotes)
    monkeypatch.setattr(api, "PRIME_WAIT_SEC", 0.2)
    origin = _Origin(5)

    async def run():
        async with desk(origin, guests=1) as (_owner, (guest,), reset):
            reset()
            started = time.monotonic()
            response = await guest.get("/api/batch/playbooks", params={"tickers": ",".join(FAVORITES[:12])})
            return response, time.monotonic() - started, dict(origin.calls)

    response, took, calls = asyncio.run(run())
    items = response.json()["items"]
    assert response.status_code == 200 and len(items) == 12
    assert not [t for t, item in items.items() if "error" in item]
    assert calls["broker_quotes"] == 1
    if broken == "hangs":
        assert calls["broker_quote"] == 12             # each item read its own past the wait
    else:
        assert "broker_quote" not in calls             # the read's own Yahoo fallback answered them (PriceSource.quotes)
    assert took < 10


def test_a_guests_yahoo_reads_take_a_few_source_threads_and_the_owners_all_it_had():
    """#1335 security review: a guest's blocking Yahoo reads (any route: a single chart too) run on desk.pools.SOURCE
    beside the owner's - GUEST_YAHOO_PARALLEL at a time, so they never take its 14 threads; the owner's as before."""
    from desk import prices

    lock, now, peak = threading.Lock(), [0], [0]
    release = threading.Event()

    def read(_ticker):
        with lock:
            now[0] += 1
            peak[0] = max(peak[0], now[0])
        release.wait(10)
        with lock:
            now[0] -= 1
        return 1.0, "USD"

    async def run(guest: bool, n: int) -> int:
        peak[0] = 0
        release.clear()
        with _guest(guest):
            reads = [asyncio.ensure_future(prices._source_read(read, f"T{i}")) for i in range(n)]
        await asyncio.sleep(0.3)
        release.set()
        await asyncio.gather(*reads)
        return peak[0]

    assert asyncio.run(run(True, 12)) == prices.GUEST_YAHOO_PARALLEL
    assert asyncio.run(run(False, 8)) == 8


def test_a_held_oscillator_view_is_read_from_the_views_memory_alone():
    """#1335 review: /api/oscillator answers a guest's held view before waiting for DERIVED - ``cached_view`` reads
    the view's memory only, and only a view whose every reading is held."""
    oscillator._CACHE.clear()
    try:
        oscillator._CACHE.put(("NVDA", "1d"), {"zone": "hot"})       # the owner's
        with _guest():
            assert oscillator.cached_view("NVDA") is None              # not the owner's
            oscillator._CACHE.put(("NVDA", "1d"), {"zone": "guest"})
            assert oscillator.cached_view("nvda")["own"] == {"zone": "guest"}
            assert oscillator.cached_view("NVDL") is None              # its underlying's reading too, or nothing
        assert oscillator.cached_view("NVDA") == {"ticker": "NVDA", "interval": "1d", "own": {"zone": "hot"},
                                                  "underlying": None}
    finally:
        oscillator._CACHE.clear()
