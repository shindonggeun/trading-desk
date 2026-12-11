"""#1378 a ticker's Yahoo daily bars asked at once are one read (desk.prices._DailyReads): the stock screen opening
asked one ticker's daily bars five ways at once - the lines' 300, the chart read's 501, the closing buckets' 527,
the oscillator's 800 and the gaps' 2,000 - five reads where one answers them all (a Yahoo read is one request
whatever its count). Each asker still gets what a read of its own count gets; nothing is kept after the read."""

import asyncio
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest

from desk import view
from desk.broker import MockBroker
from desk.broker.base import Bar
from desk.prices import BROKER_MAX_COUNT, KRX_CLOSE_DAILY, YAHOO_DAILY_WIDE, PriceSource, ViewPrices

KRX = "005930.KS"
DELAY = 0.15
END = datetime(2026, 12, 10, 6, 30, tzinfo=UTC)


def _daily(count: int) -> list[Bar]:
    """The last ``count`` daily bars, each by its own day: a wider read's last bars are a narrower read's."""
    out = []
    for back in range(count - 1, -1, -1):
        close = 1000.0 + back % 97
        at = (END - timedelta(days=back)).isoformat(timespec="seconds")
        out.append(Bar(at=at, open=close, high=close + 1, low=close - 1, close=close, volume=float(back)))
    return out


class Yahoo:
    """Yahoo's blocking reads (a worker thread), each after DELAY, recorded as (ticker, interval, count)."""

    def __init__(self, fail: bool = False):
        self.calls: list[tuple[str, str, int]] = []
        self.lock = threading.Lock()
        self.fail = fail

    def __call__(self, ticker, interval, count):
        with self.lock:
            self.calls.append((ticker, interval, count))
        time.sleep(DELAY)
        if self.fail:
            raise OSError("yahoo down")
        return _daily(count)

    def daily(self) -> list[int]:
        return [count for _, interval, count in self.calls if interval == "1d"]


async def _soon():
    """Let the asks started so far claim their reads (a task's first step, a thread's start)."""
    for _ in range(5):
        await asyncio.sleep(0.005)


def test_the_screens_daily_asks_of_one_ticker_are_one_read_and_each_gets_its_own_count():
    """The gaps' 2,000 (a worker thread) first: the lines' 300, the chart read's 501, a chart's closing buckets
    (527) and the oscillator's 800 join it - one read, not five - and each answer is a read of its own count."""
    yahoo = Yahoo()
    source = PriceSource(MockBroker(), yahoo_candles=yahoo)

    async def main():
        gaps = asyncio.ensure_future(asyncio.to_thread(source.yahoo_bars, KRX, "1d", 2000))
        await _soon()
        got = await asyncio.gather(
            source.candles(KRX, "1d", 300), source.candles(KRX, "1d", 501),
            source._daily.aget(KRX, KRX_CLOSE_DAILY["60m"]), asyncio.to_thread(source.yahoo_bars, KRX, "1d", 800))
        return await gaps, got

    gaps, (lines, chart, close, oscillator) = asyncio.run(main())
    assert yahoo.daily() == [2000]                        # they waited on the read under way, not a read of their own
    assert gaps == _daily(2000) and oscillator == _daily(800) and close == _daily(KRX_CLOSE_DAILY["60m"])
    assert [b["at"] for b in lines["bars"]] == [b.at for b in _daily(300)] and not lines["truncated"]
    assert len(chart["bars"]) == 501 and chart["source"] == "yahoo"
    assert len(source._daily) == 0                        # nothing kept after the read


def test_a_narrower_read_under_way_makes_the_next_long_ask_read_wide_enough_for_the_rest():
    """The lines' 300 first: the gaps' 2,000 cannot join it and reads YAHOO_DAILY_WIDE, so the chart read's 501 and
    the oscillator's 800 after it join that - two reads whatever the order, not five."""
    yahoo = Yahoo()
    source = PriceSource(MockBroker(), yahoo_candles=yahoo)

    async def main():
        lines = asyncio.ensure_future(source.candles(KRX, "1d", 300))
        await _soon()
        gaps = asyncio.ensure_future(asyncio.to_thread(source.yahoo_bars, KRX, "1d", 2000))
        await _soon()
        rest = await asyncio.gather(source.candles(KRX, "1d", 501), asyncio.to_thread(source.yahoo_bars, KRX, "1d", 800))
        return await lines, await gaps, rest

    lines, gaps, (chart, oscillator) = asyncio.run(main())
    assert yahoo.daily() == [300, YAHOO_DAILY_WIDE]
    assert len(lines["bars"]) == 300 and gaps == _daily(2000) and oscillator == _daily(800)
    assert [b["at"] for b in chart["bars"]] == [b.at for b in _daily(501)]


def test_the_chart_read_refreshing_alone_never_reads_wide():
    """Review: the chart read alone (no oscillator, gaps or lines) - its daily 501, then its minute charts' closing
    buckets (5m: 48, 60m: 527) a step later. The 48 joins the 501; the 527 reads by itself, never 2,060 wide; a
    worker thread's 300 asked meanwhile joins the loop's read."""
    yahoo = Yahoo()
    source = PriceSource(MockBroker(), yahoo_candles=yahoo)

    async def main():
        daily = asyncio.ensure_future(source.candles(KRX, "1d", 501))
        await _soon()
        await asyncio.gather(source.candles(KRX, "60m", 500), source.candles(KRX, "5m", 400),
                             asyncio.to_thread(source.yahoo_bars, KRX, "1d", 300), return_exceptions=True)
        return await daily

    asyncio.run(main())
    assert sorted(yahoo.daily()) == [501, KRX_CLOSE_DAILY["60m"]]


def test_an_ask_alone_reads_its_own_count():
    """No read of the ticker under way: as before (the market board's 300 a ticker is not read 2,060 wide), and
    another ticker's read is never joined."""
    yahoo = Yahoo()
    source = PriceSource(MockBroker(), yahoo_candles=yahoo)

    async def main():
        await source.candles(KRX, "1d", 300)
        await asyncio.gather(source.candles("000660.KS", "1d", 800), source.candles("035420.KS", "1d", 2000))

    asyncio.run(main())
    assert sorted(yahoo.calls) == [("000660.KS", "1d", 800), ("005930.KS", "1d", 300), ("035420.KS", "1d", 2000)]


def test_the_brokers_counts_still_go_to_the_broker():
    """A count the broker serves (Toss: up to BROKER_MAX_COUNT) is read there, never from a Yahoo read under way."""

    class Toss(MockBroker):
        name = "toss"

        def __init__(self):
            self.calls = []

        async def candles(self, symbol, interval, count):
            self.calls.append((interval, count))
            return _daily(count)

    yahoo, toss = Yahoo(), Toss()
    source = PriceSource(toss, yahoo_candles=yahoo)

    async def main():
        wide = asyncio.ensure_future(source.candles(KRX, "1d", 800))
        await _soon()
        narrow = await source.candles(KRX, "1d", BROKER_MAX_COUNT)
        return await wide, narrow

    wide, narrow = asyncio.run(main())
    assert yahoo.daily() == [800] and toss.calls == [("1d", BROKER_MAX_COUNT)]
    assert wide["source"] == "yahoo" and narrow["source"] == "toss"


def test_a_failed_read_fails_every_ask_that_joined_it_and_the_next_ask_reads_again():
    yahoo = Yahoo(fail=True)
    source = PriceSource(MockBroker(), yahoo_candles=yahoo)

    async def main():
        first = asyncio.ensure_future(asyncio.to_thread(source.yahoo_bars, KRX, "1d", 2000))
        await _soon()
        got = await asyncio.gather(source.candles(KRX, "1d", 300), source._daily.aget(KRX, 527),
                                   return_exceptions=True)
        with pytest.raises(OSError):
            await first
        return got

    got = asyncio.run(main())
    assert all(isinstance(e, OSError) for e in got) and yahoo.daily() == [2000]
    yahoo.fail = False
    assert asyncio.run(source._daily.aget(KRX, 300)) == _daily(300)        # nothing kept: read again
    assert yahoo.daily() == [2000, 300]


def test_an_ask_cut_while_waiting_leaves_the_read_to_the_others():
    yahoo = Yahoo()
    source = PriceSource(MockBroker(), yahoo_candles=yahoo)
    reported = []

    async def main():
        asyncio.get_running_loop().set_exception_handler(lambda loop, context: reported.append(context))
        first = asyncio.ensure_future(source._daily.aget(KRX, 800))      # starts the read
        await _soon()
        joined = asyncio.ensure_future(source._daily.aget(KRX, 300))
        await _soon()
        first.cancel()
        bars = await joined
        await asyncio.sleep(DELAY)
        return first.cancelled(), bars

    cancelled, bars = asyncio.run(main())
    assert cancelled and bars == _daily(300) and yahoo.daily() == [800] and reported == []


def test_a_guests_ask_never_joins_the_owners_read():
    """desk.view (#1230 · #1335): each source its own reads under way - a guest's daily ask reads by itself."""
    yahoo = Yahoo()
    main_source, guest_source = PriceSource(MockBroker(), yahoo_candles=yahoo), \
        PriceSource(MockBroker(), yahoo_candles=yahoo, shared=False)
    prices = ViewPrices(main_source, guest_source)

    async def as_guest(count):
        token = view.GUEST.set(True)
        try:
            return await prices.candles(KRX, "1d", count)
        finally:
            view.GUEST.reset(token)

    async def main():
        owner = asyncio.ensure_future(asyncio.to_thread(prices.yahoo_bars, KRX, "1d", 2000))
        await _soon()
        return await as_guest(300), await owner

    guest, owner = asyncio.run(main())
    assert sorted(yahoo.daily()) == [300, 2000] and len(guest["bars"]) == 300 and owner == _daily(2000)
