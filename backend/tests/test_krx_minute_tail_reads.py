"""#1372 a KRX minute chart's three reads - Yahoo's minutes, the closing buckets' Yahoo daily bars (_close_krx) and the
late tail's 1-minute bars (_fill_krx) - go out at once, and its timeframes asked together read the daily bars once:
the chart read (/api/chart-read: 5m, 15m, 60m, 240m) waited three source round trips in a row, and read the same
ticker's daily bars once per timeframe."""

import asyncio
import threading
import time

import pytest

from desk.broker import MockBroker
from desk.prices import BROKER_MAX_COUNT, KRX_CLOSE_DAILY, PriceSource
from tests.test_prices import _day, _min

KRX = "005930.KS"
DELAY = 0.15
MINUTES = [_min("2026-11-13 09:00", 214, 10), _min("2026-11-13 14:45", 207.5, 10)]
DAILY = [_day("2026-11-13", 206, 50)]


class Toss(MockBroker):
    """Toss: no minute bars but the 1-minute ones (those after DELAY), each call recorded."""

    name = "toss"

    def __init__(self, recent=None, fail: bool = False):
        self.calls: list[tuple[str, int, float]] = []
        # by default the session's first minutes: never the 15:00 bucket (none would read Yahoo's 1m after DELAY)
        self.recent, self.fail = recent if recent is not None else [_min("2026-11-13 09:00", 214, 1)], fail

    async def candles(self, symbol, interval, count):
        self.calls.append((interval, count, time.monotonic()))
        if interval != "1m":
            raise NotImplementedError("Yahoo's")
        await asyncio.sleep(DELAY)
        if self.fail:
            raise OSError("toss down")
        return self.recent[-count:]


class Yahoo:
    """Yahoo's blocking reads (on a worker thread, as in production), each after DELAY, recorded."""

    def __init__(self, minutes=MINUTES, daily=DAILY, fail: tuple[str, ...] = ()):
        self.calls: list[tuple[str, int, float]] = []
        self.lock = threading.Lock()
        self.minutes, self.daily, self.fail = minutes, daily, fail

    def __call__(self, ticker, interval, count):
        with self.lock:
            self.calls.append((interval, count, time.monotonic()))
        time.sleep(DELAY)
        if interval in self.fail:
            raise OSError(f"yahoo {interval} down")
        return list(self.daily if interval == "1d" else self.minutes)


def _run(coro):
    """``coro`` on a new loop; also every error the loop reported (a task's failure nobody retrieved)."""
    reported = []

    async def main():
        asyncio.get_running_loop().set_exception_handler(lambda loop, context: reported.append(context))
        try:
            return await coro
        finally:
            await asyncio.sleep(DELAY * 2)          # the reads nobody waits for end inside this loop

    out = asyncio.run(main())
    return out, reported


def test_a_krx_minute_chart_reads_its_minutes_daily_bars_and_tail_at_once():
    """Before: minutes -> daily -> 1-minute, three DELAYs; now one (and the chart read's four timeframes)."""
    yahoo, toss = Yahoo(), Toss()
    source = PriceSource(toss, yahoo_candles=yahoo)
    tfs = ("5m", "15m", "60m", "240m")

    async def read():
        start = time.monotonic()
        # past BROKER_MAX_COUNT, as the chart read asks: straight to Yahoo (no broker try first)
        got = await asyncio.gather(*(source.candles(KRX, tf, BROKER_MAX_COUNT + 100) for tf in tfs))
        return start, time.monotonic() - start, got

    (start, took, got), reported = _run(read())
    assert took < DELAY * 2, f"{took:.3f}s: the reads waited for one another"
    assert reported == []
    daily = [c for c in yahoo.calls if c[0] == "1d"]
    assert [(c[0], c[1]) for c in daily] == [("1d", KRX_CLOSE_DAILY)]       # one read for the four timeframes
    assert sorted(c[0] for c in yahoo.calls if c[0] != "1d") == sorted(tfs)
    assert [(c[0], c[1]) for c in toss.calls if c[0] == "1m"] == [("1m", BROKER_MAX_COUNT)]
    assert max(c[2] for c in [*yahoo.calls, *toss.calls]) - start < DELAY / 2   # all started before any came back
    assert all(answer["bars"] and answer["source"] == "yahoo+toss" for answer in got)   # the tail folded in


def test_the_late_tail_still_comes_from_the_broker_minutes():
    recent = [_min(f"2026-11-13 14:{m:02d}", 300 + m) for m in range(50, 60)]
    out, reported = _run(PriceSource(Toss(recent), yahoo_candles=Yahoo()).candles(KRX, "5m", 30))
    assert out["source"] == "yahoo+toss" and reported == []
    assert any(b["close"] == 359 for b in out["bars"])     # the broker's last minute folded into its 5m bucket


def test_the_closing_bucket_comes_from_the_daily_bars_read_beside_the_minutes():
    """The broker's minutes end at 09:00 (as with no 1-minute bars reaching the session): the 15:00 KST bucket is the
    daily close, as before."""
    out, reported = _run(PriceSource(Toss([_min("2026-11-12 19:00", 205)]), yahoo_candles=Yahoo())
                         .candles(KRX, "15m", 30))
    assert out["bars"][-1]["at"] == "2026-11-13T06:00:00+00:00" and out["bars"][-1]["close"] == 206
    assert reported == []


def test_the_daily_or_tail_failing_leaves_the_minutes():
    out, reported = _run(PriceSource(Toss(fail=True), yahoo_candles=Yahoo(fail=("1d",))).candles(KRX, "15m", 30))
    assert out["source"] == "yahoo" and [b["close"] for b in out["bars"]] == [214, 207.5]
    assert reported == []


def test_failing_minutes_fail_the_read_and_leave_no_unretrieved_read():
    yahoo = Yahoo(fail=("5m",))
    source = PriceSource(Toss(), yahoo_candles=yahoo)

    async def read():
        with pytest.raises(OSError, match="yahoo 5m down"):
            await source.candles(KRX, "5m", 30)

    _, reported = _run(read())
    assert reported == []


def test_no_minutes_no_closing_bucket():
    out, reported = _run(PriceSource(Toss(recent=[]), yahoo_candles=Yahoo(minutes=[])).candles(KRX, "5m", 30))
    assert out["bars"] == [] and reported == []
