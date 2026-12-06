"""#1262 the account paths' quotes (desk.account_quotes): "내 투자" and the holding watch read the holdings' quotes
from a source of their own and an owner-only collection - never the shared source's memory, the shared tier's
``quote`` keys, the demand marks or the market stream's shared state - and a round waits for the slowest of the
holdings, the rate and the quotes, not their sum.

Each "process" is its own source on one fake Redis server; desk.demand is per process, so a test configures it
for the role whose code runs next."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import fakeredis
import pytest

from desk import account_quotes, demand, market_bus, view
from desk import shared_cache as sc
from desk.account_quotes import QUOTES_NS, WANT_NS, AccountQuotes
from desk.broker import Holding, MockBroker
from desk.portfolio import HOLDINGS_TTL_SEC, Portfolio
from desk.prices import QUOTE_TTL_SEC, SHARED_NS, PriceSource, Quote

HELD = ("ZQXJ", "ZQXL")


class Book(MockBroker):
    """Two holdings; each call counted and, with ``delay``, slow - how many ran at once is kept."""

    name = "toss"

    def __init__(self, delay=0.0, held=HELD):
        self.delay, self.held = delay, list(held)
        self.calls = {"holdings": 0, "quote": 0, "quotes": [], "fx": 0}
        self.running = self.most = 0

    async def _slow(self):
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            await asyncio.sleep(self.delay)
        finally:
            self.running -= 1

    async def holdings(self):
        self.calls["holdings"] += 1
        await self._slow()
        return [Holding(t, t, t, "US", "USD", 3, 90.0, 100.0) for t in self.held]

    async def quote(self, symbol):
        self.calls["quote"] += 1
        return 101.5, "USD"

    async def quotes(self, symbols):
        self.calls["quotes"].append(list(symbols))
        await self._slow()
        return {s: (101.5, "USD") for s in symbols}

    async def usd_krw(self):
        self.calls["fx"] += 1
        await self._slow()
        return 1400.0


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _no_yahoo(*args):
    raise AssertionError(f"Yahoo asked for {args}")


@pytest.fixture(autouse=True)
def screen():
    token = demand.SCREEN.set(True)                  # these reads stand for a screen's (desk.demand.ScreenReads)
    yield
    demand.SCREEN.reset(token)
    demand.configure("")


@pytest.fixture
def redis():
    server = fakeredis.FakeServer()
    sync = fakeredis.FakeRedis(server=server, decode_responses=True)
    sc.use(sync, fakeredis.FakeAsyncRedis(server=server, decode_responses=True))
    yield sync
    sc.use(None, None)


def _account(broker, clock):
    return AccountQuotes(PriceSource(broker, yahoo_quote=_no_yahoo, clock=clock, shared=False), clock=clock)


def _book(broker, clock):
    account = _account(broker, clock)
    return Portfolio(broker, account, yahoo_fx=_no_yahoo, clock=clock), account


def test_the_account_source_must_not_share():
    with pytest.raises(ValueError):
        AccountQuotes(PriceSource(Book()))


def test_a_split_api_read_leaves_no_holding_on_the_shared_quote_keys_nor_the_demand_marks(redis):
    """The owner's "내 투자" in the api of split roles: the holdings' quotes in one broker call, nothing under the
    shared ``quote`` keys, no ``quote`` demand mark (the rate's stays: market data) - only the owner-only asked set."""
    demand.configure("api")
    broker, clock = Book(), Clock()
    book, _ = _book(broker, clock)
    snap = asyncio.run(book.snapshot())
    assert [row["price_source"] for row in snap["holdings"]] == ["toss", "toss"]
    assert broker.calls["quotes"] == [list(HELD)] and broker.calls["quote"] == 0
    for ticker in HELD:
        assert asyncio.run(sc.aget(SHARED_NS, ticker)) is None
    assert [ns for ns, _ in demand._seen] == ["fx"]
    asked = asyncio.run(sc.aget(WANT_NS, account_quotes.KEY))[0]
    assert asked["v"] == sorted(HELD) and len(json.dumps(asked, separators=(",", ":"))) % account_quotes.PAD_BYTES == 0
    assert all(not key.startswith("td:quote:") for key in redis.keys("*"))


def test_the_collector_keeps_the_asked_quotes_and_the_api_answers_from_them(redis):
    """Split warm: the collector reads the asked set into the owner-only value; the api's next round takes the
    quotes from it with no broker quote call. The collector never reads the holdings."""
    demand.configure("api")
    api_broker, clock = Book(), Clock()
    book, _ = _book(api_broker, clock)
    asyncio.run(book.snapshot())

    demand.configure("collector")
    collector_broker = Book()
    collector = _account(collector_broker, Clock())
    assert asyncio.run(collector.collect()) == 2
    assert collector_broker.calls["quotes"] == [sorted(HELD)] and collector_broker.calls["holdings"] == 0
    assert asyncio.run(collector.collect()) == 0                  # not due again before EVERY
    collector._clock = lambda: 1000.0 + account_quotes.EVERY + 0.5
    assert asyncio.run(collector.collect()) == 2                  # due: the broker again, never its memory
    assert len(collector_broker.calls["quotes"]) == 2

    demand.configure("api")
    clock.t += QUOTE_TTL_SEC + 1                                   # the api's own memory has run out
    calls = len(api_broker.calls["quotes"])
    snap = asyncio.run(book.snapshot())
    assert len(api_broker.calls["quotes"]) == calls               # every quote from the collection
    assert all(row["price_observed"] for row in snap["holdings"])


def test_a_collected_quote_too_old_or_for_another_ticker_is_not_taken(redis):
    demand.configure("api")
    broker, clock = Book(), Clock()
    account = _account(broker, clock)
    old = (datetime.now(UTC) - timedelta(seconds=40)).isoformat(timespec="seconds")
    now = datetime.now(UTC).isoformat(timespec="seconds")
    asyncio.run(sc.aput(QUOTES_NS, account_quotes.KEY, account_quotes._padded({
        HELD[0]: Quote(HELD[0], 1.0, "USD", "toss", old).to_dict(),
        HELD[1]: Quote("OTHER", 2.0, "USD", "toss", now).to_dict()}), 30))
    got = asyncio.run(account.quotes(list(HELD)))
    assert {t: q.price for t, q in got.items()} == {HELD[0]: 101.5, HELD[1]: 101.5}
    assert broker.calls["quotes"] == [list(HELD)]


def test_a_guest_read_neither_asks_nor_reads_the_collection(redis):
    """Fail closed: a read in a guest's view (an owner check that did not say yes) reads the account source only."""
    demand.configure("api")
    broker, clock = Book(), Clock()
    account = _account(broker, clock)
    now = datetime.now(UTC).isoformat(timespec="seconds")
    asyncio.run(sc.aput(QUOTES_NS, account_quotes.KEY,
                        account_quotes._padded({HELD[0]: Quote(HELD[0], 1.0, "USD", "toss", now).to_dict()}), 30))

    async def as_guest():
        view.GUEST.set(True)
        return await account.quotes([HELD[0]])

    got = asyncio.run(as_guest())
    assert got[HELD[0]].price == 101.5
    assert asyncio.run(sc.aget(WANT_NS, account_quotes.KEY)) is None


def test_outside_a_screen_or_split_roles_nothing_is_asked(redis):
    """The api's own background reads ask nothing; one process (``all``) neither asks nor reads Redis."""
    demand.configure("api")
    broker, clock = Book(), Clock()
    token = demand.SCREEN.set(False)
    try:
        asyncio.run(_account(broker, clock).quotes(list(HELD)))
    finally:
        demand.SCREEN.reset(token)
    demand.configure("all")
    asyncio.run(_account(broker, clock).quotes(list(HELD)))
    assert redis.keys("*") == []


def test_a_collection_that_fails_backs_off_never_falls_back_to_yahoo_and_a_malformed_ask_is_ignored(redis):
    """Toss down: the collection fails (no Yahoo read - _no_yahoo would raise AssertionError) and backs off; an asked
    set of another shape or with characters no ticker has is no ask."""
    demand.configure("collector")
    clock = Clock()

    class Down(Book):
        async def quotes(self, symbols):
            raise ConnectionError("429")

    collector = AccountQuotes(PriceSource(Down(), yahoo_quote=_no_yahoo, clock=clock, shared=False), clock=clock)
    asyncio.run(sc.aput(WANT_NS, account_quotes.KEY, account_quotes._padded(list(HELD)), 20))
    assert asyncio.run(collector.collect()) == 0 and collector.stats["failed"] == 1
    clock.t += account_quotes.EVERY
    assert asyncio.run(collector.collect()) == 0 and collector.stats["failed"] == 1    # still backed off (20 s)
    for bad in ({"not": "a list"}, ["ZQ XJ"], ["x" * 21]):
        asyncio.run(sc.aput(WANT_NS, account_quotes.KEY, account_quotes._padded(bad), 20))
        clock.t += 60
        assert asyncio.run(collector.collect()) == 0 and collector.stats["failed"] == 1
    assert asyncio.run(sc.aget(QUOTES_NS, account_quotes.KEY)) is None


def test_a_kis_trade_answers_first_and_is_never_asked_of_the_collector(redis):
    """A holding on the KIS feed keeps its live trade: not in the asked set, and a collected Toss value for it is not
    taken over the trade."""
    from desk.broker.kis_stream import Tick

    class Feed:
        def latest(self, ticker, max_age=60.0):
            return Tick(99.0, None, datetime.now(UTC).isoformat(timespec="seconds")) if ticker == HELD[0] else None

    demand.configure("api")
    broker, clock = Book(), Clock()
    account = AccountQuotes(PriceSource(broker, yahoo_quote=_no_yahoo, clock=clock, stream=Feed(), shared=False),
                            clock=clock)
    now = datetime.now(UTC).isoformat(timespec="seconds")
    asyncio.run(sc.aput(QUOTES_NS, account_quotes.KEY,
                        account_quotes._padded({HELD[0]: Quote(HELD[0], 1.0, "USD", "toss", now).to_dict()}), 30))
    got = asyncio.run(account.quotes(list(HELD)))
    assert (got[HELD[0]].source, got[HELD[0]].price) == ("kis", 99.0)
    assert asyncio.run(sc.aget(WANT_NS, account_quotes.KEY))[0]["v"] == [HELD[1]]
    assert broker.calls["quotes"] == [[HELD[1]]]


def test_the_asked_set_is_written_on_a_fixed_period_only(redis):
    """A change of the holdings waits for the period: an early write would say when the owner traded."""
    demand.configure("api")
    broker, clock = Book(), Clock()
    account = _account(broker, clock)
    asyncio.run(account.quotes([HELD[0]]))
    clock.t += 1
    asyncio.run(account.quotes(list(HELD)))
    assert asyncio.run(sc.aget(WANT_NS, account_quotes.KEY))[0]["v"] == [HELD[0]]
    clock.t += account_quotes.FLUSH_EVERY
    asyncio.run(account.quotes(list(HELD)))
    assert asyncio.run(sc.aget(WANT_NS, account_quotes.KEY))[0]["v"] == sorted(HELD)


def test_a_round_waits_for_the_slowest_of_holdings_rate_and_quotes_not_their_sum():
    """Once the holdings are known, the next round reads them, the rate and their quotes at once."""
    broker, clock = Book(delay=0.05), Clock()
    book, _ = _book(broker, clock)
    asyncio.run(book.snapshot())                                   # the first: holdings before their quotes
    clock.t += max(HOLDINGS_TTL_SEC, QUOTE_TTL_SEC) + 1
    broker.most = 0
    asyncio.run(book.snapshot())
    assert broker.most == 3                                        # holdings, rate and quotes in flight together
    assert broker.calls["quotes"][-1] == list(HELD)


def test_a_new_holding_is_read_once_the_holdings_are_known():
    broker, clock = Book(), Clock()
    book, _ = _book(broker, clock)
    asyncio.run(book.snapshot())
    broker.held = [*HELD, "ZQXN"]
    clock.t += max(HOLDINGS_TTL_SEC, QUOTE_TTL_SEC) + 1
    snap = asyncio.run(book.snapshot())
    assert broker.calls["quotes"][-2:] == [list(HELD), ["ZQXN"]]
    assert [row["yahoo_ticker"] for row in snap["holdings"]] == [*HELD, "ZQXN"]
    assert book.holding_tickers() == [*HELD, "ZQXN"]


def test_the_quotes_go_to_the_owners_streams_only_and_stay_nowhere_on_the_bus(monkeypatch):
    """The account path's quote reaches a stream that sees reads (the owner's) - once per read - and no other;
    the bus keeps no latest value, counts nothing and relays nothing."""
    bus = market_bus.Bus()
    monkeypatch.setattr(market_bus, "BUS", bus)

    async def run():
        bus.configure(SimpleNamespace(market_stream=True), "all")
        owner = bus.subscribe(("quote",), frozenset(HELD), True, reads=True)
        other = bus.subscribe(("quote",), frozenset(HELD), False)
        broker, clock = Book(), Clock()
        account = _account(broker, clock)
        await account.quotes(list(HELD))
        await account.quotes(list(HELD))                           # the same reads (memory): not again
        return owner, other

    owner, other = asyncio.run(run())
    assert bus.degraded(owner)[0] == []                           # its own quotes keep it fresh
    assert sorted(owner.queue.get_nowait()["key"] for _ in range(2)) == sorted(HELD) and owner.queue.empty()
    assert other.queue.empty()
    assert bus._latest == {} and bus.stats()["quote"] == 0 and bus.stats()["published_remote"] == 0
