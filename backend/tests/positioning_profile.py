"""Offline profile of the sector tab's short and options reads (#1339). From backend: python -m tests.positioning_profile

A fresh app on a temporary SQLite database, logged in over httpx.ASGITransport (no socket). The quotes come from
``tests.cold_burst_profile``'s synthetic broker; every other httpx call (FINRA's day files, Cboe's chains) is
answered by a fake transport after ``--origin-ms``: a FINRA file of ~11,000 rows (or ``--finra-status``, 503 by
default for the outage case) and a Cboe chain of 8 expiries x 150 strikes x call/put. yfinance (the short interest,
and the options' Yahoo fallback) fails after the same delay. Each sample starts from empty caches:

- single_first: /api/positioning for one ticker (it reads FINRA's ~24 day files);
- single_next: then 12 other tickers one after another (the day files are known, or not);
- single_burst8: 8 tickers at once, the per-ticker caches empty (FINRA's day files as the singles left them);
- batch16_cold: /api/positioning/batch for 16 tickers (the sector tab), the same way - the issue's "cold";
- batch16_cached: the same batch again;
- batch16_all_cold: the batch with FINRA's day files (and the failures it remembers) empty too.

Prints each path's p50 / p95 and the FINRA / Cboe / quote calls a sample made.
``--parallel`` tries another batch gate than desk.api.POSITIONING_PARALLEL. ``--cboe-expiries`` and ``--cboe-full`` (the
quote, greeks and theo fields Cboe sends beside each contract) make the chains a real large ticker's size (~3-6 MB);
the process' peak RSS is printed to weigh a gate against #154's memory.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import secrets
import statistics
import threading
import time
from collections import Counter
from contextlib import AsyncExitStack, ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

try:
    import resource  # Unix only: the peak RSS is left out elsewhere
except ImportError:
    resource = None

from desk import api, db, positioning, shared_cache
from desk.auth import Auth
from desk.prices import PriceSource
from tests.cold_burst_profile import _Broker, _Clock, _Origin
from tests.screen_cache_benchmark import _block_network, _isolated_app_state, _settings

USER = "positioning-profile@example.test"
TICKERS = ("AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "AVGO", "AMD", "NFLX", "COST", "ADBE",
           "INTC", "QCOM", "MU", "ORCL", "CRM", "PLTR", "COIN", "MSTR", "UBER", "SHOP", "ARM", "SMCI")
PATHS = ("single_first", "single_next", "single_burst8", "batch16_cold", "batch16_cached", "batch16_all_cold")


def _finra_body() -> bytes:
    rows = ["Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market"]
    names = list(TICKERS) + [f"Z{i:05d}" for i in range(11_000)]
    rows += [f"20261201|{name}|{4000 + i % 900}|12|{10000 + i % 3000}|B,Q,N" for i, name in enumerate(names)]
    return ("\n".join(rows) + "\n").encode()


def _cboe_body(ticker: str, expiries: int = 8, full: bool = False) -> bytes:
    today = datetime.now(UTC).date()
    spot = 200.0
    options = []
    for e in range(expiries):
        day = today + timedelta(days=3 + e * (5 if e < 8 else 30))
        for s in range(150):
            strike = round(spot * 0.6 + s * spot * 0.8 / 150, 1)
            for side in "CP":
                row = {"option": f"{ticker}{day:%y%m%d}{side}{int(strike * 1000):08d}",
                       "open_interest": 100 + (s * 37 + e * 11) % 900, "volume": (s * 13) % 400,
                       "iv": 0.3 + 0.001 * abs(75 - s)}
                if full:
                    row.update({k: round(0.01 * (s + e + i), 4) for i, k in enumerate(
                        ("bid", "bid_size", "ask", "ask_size", "delta", "gamma", "theta", "vega", "rho", "theo",
                         "change", "open", "high", "low", "last_trade_price", "percent_change", "prev_day_close"))})
                    row["last_trade_time"] = f"{today}T15:59:59"
                options.append(row)
    return json.dumps({"data": {"current_price": spot, "iv30": 31.5, "options": options}}).encode()


class _Sources:
    """FINRA and Cboe behind httpx's async transport, yfinance behind a failing Ticker."""

    def __init__(self, delay_ms: float, finra_status: int, cboe_expiries: int = 8, cboe_full: bool = False) -> None:
        self.delay = delay_ms / 1000
        self.finra_status = finra_status
        self.cboe_shape = (cboe_expiries, cboe_full)
        self.calls: Counter[str] = Counter()
        self.lock = threading.Lock()
        self.finra = _finra_body()
        self.cboe: dict[str, bytes] = {}

    def hit(self, kind: str) -> None:
        with self.lock:
            self.calls[kind] += 1

    async def handle(self, _transport, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        await asyncio.sleep(self.delay)
        if host == "cdn.finra.org":
            self.hit("finra")
            if self.finra_status != 200:
                return httpx.Response(self.finra_status, content=b"", request=request)
            return httpx.Response(200, content=self.finra, request=request)
        if host == "cdn.cboe.com":
            self.hit("cboe")
            ticker = request.url.path.rsplit("/", 1)[-1].removesuffix(".json")
            if ticker not in self.cboe:
                self.cboe[ticker] = _cboe_body(ticker, *self.cboe_shape)
            return httpx.Response(200, content=self.cboe[ticker], request=request)
        raise RuntimeError(f"profile refused {request.url}")

    def ticker(self, symbol: str, *_args, **_kwargs):
        sources = self

        class _Ticker:
            def _fail(self, what: str):
                sources.hit(f"yahoo_{what}")
                time.sleep(sources.delay)
                raise RuntimeError("yahoo is offline in this profile")

            @property
            def info(self):
                return self._fail("info")

            @property
            def options(self):
                return self._fail("options")

        return _Ticker()


def _p(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[max(math.ceil(len(ordered) * q) - 1, 0)]


async def profile(samples: int = 5, origin_ms: float = 170.0, finra_status: int = 200,
                  parallel: int | None = None, cboe_expiries: int = 8, cboe_full: bool = False) -> dict:
    origin = _Origin(origin_ms)
    clock = _Clock()
    broker = _Broker(origin)
    sources = _Sources(origin_ms, finra_status, cboe_expiries, cboe_full)
    source = PriceSource(broker, yahoo_quote=origin.yahoo_quote, yahoo_candles=origin.yahoo_candles, clock=clock)
    took: dict[str, list[float]] = {p: [] for p in PATHS}
    calls: dict[str, Counter[str]] = {p: Counter() for p in PATHS}
    with ExitStack() as patches:
        patches.enter_context(_block_network())
        patches.enter_context(_isolated_app_state())
        patches.enter_context(patch.object(httpx.AsyncHTTPTransport, "handle_async_request",
                                           lambda transport, request: sources.handle(transport, request)))
        import yfinance
        patches.enter_context(patch.object(yfinance, "Ticker", sources.ticker))
        if parallel is not None:
            patches.enter_context(patch.object(api, "POSITIONING_PARALLEL", parallel))
        temp = patches.enter_context(TemporaryDirectory(prefix="desk-positioning-"))
        settings = _settings(Path(temp) / "desk.db")
        app = api.create_app(settings, prices=source)
        password = secrets.token_urlsafe(24)
        stack = AsyncExitStack()
        try:
            await stack.enter_async_context(app.router.lifespan_context(app))
            shared_cache.use(None, None)
            engine = db.make_engine(settings.database_url)
            try:
                Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(USER, password)
            finally:
                engine.dispose()
            client = await stack.enter_async_context(httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://bench.test", trust_env=False, timeout=120))
            (await client.post("/api/auth/login", json={"username": USER, "password": password})).raise_for_status()

            def reset(keep_days: bool = False) -> None:
                # keep_days: the per-ticker caches empty, FINRA's day files (and remembered failures) kept
                days = positioning.POSITIONING.short_volume if keep_days else None
                patches.enter_context(patch.object(positioning, "POSITIONING", positioning.Positioning(days)))
                source.__init__(broker, yahoo_quote=origin.yahoo_quote, yahoo_candles=origin.yahoo_candles,
                                clock=clock)

            async def get(path: str, params: dict) -> tuple[float, dict]:
                start = time.perf_counter()
                response = await client.get(path, params=params)
                ms = (time.perf_counter() - start) * 1000
                response.raise_for_status()
                return ms, response.json()

            def check(body: dict) -> None:
                if set(body) != set(positioning.blank("X")) or not body.get("options"):
                    raise RuntimeError(f"unexpected answer for {body.get('ticker')}: {body.get('errors')}")
                if finra_status == 200 and not body.get("short"):
                    raise RuntimeError(f"no short volume for {body['ticker']}: {body.get('errors')}")

            async def measured(name: str, run) -> None:
                before = sources.calls.copy()
                before_quotes = origin.calls["broker_quote"]
                await run()
                calls[name] += sources.calls - before
                calls[name]["quote"] += origin.calls["broker_quote"] - before_quotes

            reset()
            await get("/api/positioning", {"ticker": "AAPL"})        # the runtime's first use, outside the samples
            for _ in range(samples):
                reset()

                async def first() -> None:
                    ms, body = await get("/api/positioning", {"ticker": TICKERS[0]})
                    check(body)
                    took["single_first"].append(ms)

                async def nxt() -> None:
                    for ticker in TICKERS[1:13]:
                        ms, body = await get("/api/positioning", {"ticker": ticker})
                        check(body)
                        took["single_next"].append(ms)

                async def burst() -> None:
                    got = await asyncio.gather(*(get("/api/positioning", {"ticker": t}) for t in TICKERS[12:20]))
                    for ms, body in got:
                        check(body)
                        took["single_burst8"].append(ms)

                async def batch(name: str) -> None:
                    ms, body = await get("/api/positioning/batch", {"tickers": ",".join(TICKERS[:16])})
                    for item in body["items"]:
                        check(item)
                    took[name].append(ms)

                await measured("single_first", first)
                await measured("single_next", nxt)
                reset(keep_days=True)
                await measured("single_burst8", burst)
                reset(keep_days=True)
                await measured("batch16_cold", lambda: batch("batch16_cold"))
                await measured("batch16_cached", lambda: batch("batch16_cached"))
                reset()
                await measured("batch16_all_cold", lambda: batch("batch16_all_cold"))
        finally:
            await stack.aclose()
    return {"origin_ms": origin_ms, "finra_status": finra_status, "samples": samples,
            "parallel": parallel if parallel is not None else api.POSITIONING_PARALLEL,
            "cboe_mb": round(statistics.fmean(len(b) for b in sources.cboe.values()) / 1e6, 1),
            "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024) if resource else None,
            "paths": {p: {"p50_ms": round(statistics.median(v)), "p95_ms": round(_p(v, 0.95))}
                      for p, v in took.items()},
            "calls_per_sample": {p: {k: round(v / samples, 1) for k, v in sorted(c.items())}
                                 for p, c in calls.items()}}


def _table(report: dict) -> str:
    lines = [(f"origin {report['origin_ms']:.0f} ms, FINRA {report['finra_status']}, "
              f"batch gate {report['parallel']}, {report['samples']} samples, Cboe {report['cboe_mb']} MB a chain, "
              f"peak RSS {report['peak_rss_mb']} MB"),
             f"{'path':<16}{'p50 ms':>8}{'p95 ms':>8}  calls a sample"]
    for name in PATHS:
        got = report["paths"][name]
        lines.append(f"{name:<16}{got['p50_ms']:>8}{got['p95_ms']:>8}  {report['calls_per_sample'][name]}")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--origin-ms", type=float, default=170.0)
    parser.add_argument("--finra-status", type=int, default=200, help="200, or the outage's status (503)")
    parser.add_argument("--parallel", type=int, help="desk.api.POSITIONING_PARALLEL (default: the app's)")
    parser.add_argument("--cboe-expiries", type=int, default=8, help="expiries in each synthetic Cboe chain")
    parser.add_argument("--cboe-full", action="store_true", help="Cboe's other per-contract fields too")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    report = asyncio.run(profile(args.samples, args.origin_ms, args.finra_status, args.parallel, args.cboe_expiries,
                                 args.cboe_full))
    print(json.dumps(report, indent=2) if args.json else _table(report))


if __name__ == "__main__":
    main()
