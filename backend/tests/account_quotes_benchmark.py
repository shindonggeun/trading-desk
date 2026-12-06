"""#1262 "내 투자" speed before and after the account-only quotes, on a fake Toss and a fake Redis.

Run from backend: python -m tests.account_quotes_benchmark --samples 15

A fake Toss answers every call (holdings, one quote, a batch of quotes, the rate) in ``--toss-ms``. 15 holdings,
5 of them on the KIS feed (a trade at hand). Each "process" is its own source on one fake Redis server; desk.demand
is configured for the role whose code runs next, as in tests/test_prices_demand.py.

- first: a fresh Portfolio (an api that just started, or a book just bound) with the collector's values warm.
- round: the same book DESK_PORTFOLIO_STREAM_SEC x 2 later (its holdings and quotes past their TTL).
- api quote calls: the api's own Toss quote calls (one and batch) over the first display and a minute of 5-second
  rounds. ``all`` runs without Redis (one process).

The medians it prints are what the PR's table reports; production is measured separately.
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import time
from datetime import UTC, datetime

import fakeredis

from desk import demand
from desk import shared_cache as sc
from desk.account_quotes import AccountQuotes
from desk.broker import Holding, MockBroker
from desk.broker.kis_stream import Tick
from desk.portfolio import Portfolio
from desk.prices import PriceSource

HELD = [f"ZQ{chr(65 + i)}{chr(65 + i)}" for i in range(15)]
ON_KIS = set(HELD[:5])


class Toss(MockBroker):
    name = "toss"

    def __init__(self, delay: float) -> None:
        self.delay, self.quote_calls = delay, 0

    async def holdings(self):
        await asyncio.sleep(self.delay)
        return [Holding(t, t, t, "US", "USD", 3, 90.0, 100.0) for t in HELD]

    async def quote(self, symbol):
        self.quote_calls += 1
        await asyncio.sleep(self.delay)
        return 101.5, "USD"

    async def quotes(self, symbols):
        self.quote_calls += 1
        await asyncio.sleep(self.delay)
        return {s: (101.5, "USD") for s in symbols}

    def batching(self) -> bool:
        return True

    async def usd_krw(self):
        await asyncio.sleep(self.delay)
        return 1400.0


class Feed:
    """The KIS feed: a fresh trade for the holdings it carries."""

    def latest(self, ticker, max_age=60.0):
        if ticker not in ON_KIS:
            return None
        return Tick(101.0, None, datetime.now(UTC).isoformat(timespec="seconds"))


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _no_yahoo(*args):
    raise AssertionError(f"Yahoo asked for {args}")


async def _timed(book: Portfolio) -> float:
    started = time.perf_counter()
    snap = await book.snapshot()
    assert all(row["price_observed"] for row in snap["holdings"]), snap["error"]
    assert {row["yahoo_ticker"] for row in snap["holdings"] if row["price_source"] == "kis"} == ON_KIS
    return (time.perf_counter() - started) * 1000


async def _warm_old(delay: float) -> None:
    """The collector before #1262: the holdings' quotes and the rate in the shared tier (td:quote, fx)."""
    demand.configure("collector")
    source = PriceSource(Toss(delay), yahoo_quote=_no_yahoo, shared=True)
    await source.refresh_quotes([t for t in HELD if t not in ON_KIS])
    await Portfolio(Toss(delay), source, yahoo_fx=_no_yahoo).refresh_fx("usd_krw")


async def _warm_new(delay: float, asked_by: Portfolio) -> None:
    """The collector after #1262: the rate as before, the holdings' quotes in the owner-only value."""
    await asked_by.snapshot()                      # the api asks (acct_want)
    demand.configure("collector")
    collector = AccountQuotes(PriceSource(Toss(delay), yahoo_quote=_no_yahoo, shared=False))
    await Portfolio(Toss(delay), collector, yahoo_fx=_no_yahoo).refresh_fx("usd_krw")
    assert await collector.collect() == len(HELD) - len(ON_KIS)   # a KIS trade is never asked


def _book(kind: str, broker: Toss, clock: Clock) -> Portfolio:
    if kind == "old":
        prices = PriceSource(broker, yahoo_quote=_no_yahoo, clock=clock, stream=Feed(), shared=True)
    else:
        prices = AccountQuotes(PriceSource(broker, yahoo_quote=_no_yahoo, clock=clock, stream=Feed(), shared=False),
                               clock=clock)
    return Portfolio(broker, prices, yahoo_fx=_no_yahoo, clock=clock)


async def _sample(kind: str, role: str, delay: float) -> tuple[float, float, int]:
    if role == "split":                            # one process (all) runs without the shared Redis
        server = fakeredis.FakeServer()
        sc.use(fakeredis.FakeRedis(server=server, decode_responses=True),
               fakeredis.FakeAsyncRedis(server=server, decode_responses=True))
    try:
        if role == "split":
            if kind == "old":
                await _warm_old(delay)
            else:
                demand.configure("api")
                await _warm_new(delay, _book(kind, Toss(delay), Clock()))
        demand.configure("api" if role == "split" else "all")
        broker, clock = Toss(delay), Clock()
        book = _book(kind, broker, clock)
        first = await _timed(book)
        rounds = []
        for _ in range(12):                        # a minute of 5-second stream rounds
            clock.t += 5.0
            rounds.append(await _timed(book))
        # the rounds that read the holdings again (every 10 s) are the slow ones: the 10-second round's latency
        return first, statistics.median(sorted(rounds)[len(rounds) // 2:]), broker.quote_calls
    finally:
        sc.use(None, None)
        demand.configure("")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--samples", type=int, default=15)
    parser.add_argument("--toss-ms", type=float, default=150.0)
    args = parser.parse_args()
    token = demand.SCREEN.set(True)
    try:
        print("| 형태 | 방식 | 첫 표시 | 10초 라운드 | api 시세 호출(분당) |")
        print("|---|---|---|---|---|")
        for role in ("split", "all"):
            for kind in ("old", "new"):
                got = [asyncio.run(_sample(kind, role, args.toss_ms / 1000)) for _ in range(args.samples)]
                first = statistics.median(g[0] for g in got)
                round_ = statistics.median(g[1] for g in got)
                calls = statistics.median(g[2] for g in got)
                label = {"old": "기존(공유 풀)", "new": "계정 전용 풀 + 수집 + 병렬"}[kind]
                print(f"| {role} + Redis warm | {label} | {first:.0f}ms | {round_:.0f}ms | {calls:.0f} |"
                      if role == "split" else f"| all | {label} | {first:.0f}ms | {round_:.0f}ms | {calls:.0f} |")
    finally:
        demand.SCREEN.reset(token)


if __name__ == "__main__":
    main()
