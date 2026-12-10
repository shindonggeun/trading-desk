"""Offline profile of the full (generation 2) GC after startup (#1337). From backend: python -m tests.gc_profile

A fresh app (role api, temporary SQLite) through its lifespan, with cold_burst_profile's synthetic origins (a
broker, blocking Yahoo reads and Binance, each ``--origin-ms``) and every other network call refused. The fake
origin keeps no bars of its own, so the heap counted is the app's (and its imports').

Measured:

- right after startup: how many objects the GC tracks (``len(gc.get_objects())``), whether the app froze them
  (``gc.get_freeze_count()``) and how long a full ``gc.collect()`` takes;
- a cold burst: ``--burst`` /api/chart-read for tickers never read before, all at once, ``--samples`` times. A
  heartbeat every 2 ms on the event loop gives the longest gap the loop went without running it, /api/health
  sent beside each burst its time, and ``gc.callbacks`` each collection's duration by generation;
- the same full ``gc.collect()`` after the burst (the caches hold the bursts' answers then).

``--unfreeze`` undoes the app's ``gc.freeze()`` right after startup: the state before #1337, on the same code.

Production imports its heaviest libraries on first use (yfinance and pandas on the first Yahoo read, the LLM
clients on the first model call, the analysis graph on the first run), which this offline app never does.
``--import-after MODULE ...`` imports them right after startup, the way the first minutes of a process would:
the production-like steady state. ``--as-runner`` makes the app preload as an all / analyst process does
(api.FREEZE_PRELOAD_RUNS too; the profile's app is an api with scripted runs).
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import importlib
import json
import math
import platform
import secrets
import statistics
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import AsyncExitStack, ExitStack
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from desk import api, db, estimate, sessions, shared_cache
from desk.auth import Auth
from desk.broker.base import Bar
from desk.estimate import BinanceEstimator
from desk.hyperliquid import HYPERLIQUID_URL, Hyperliquid
from desk.prices import PriceSource
from tests.cold_burst_profile import _STEP, NOW, _Broker, _Clock, _Origin, _regular
from tests.screen_cache_benchmark import _block_network, _isolated_app_state, _settings

USER = "gc-profile@example.test"


class _LeanOrigin(_Origin):
    """The same bars as cold_burst_profile's origin, built per call and not kept."""

    def bars(self, ticker: str, interval: str, count: int) -> list[Bar]:
        base = 50.0 + zlib.crc32(ticker.encode()) % 500
        step = _STEP.get(interval, timedelta(days=1))
        end = NOW.replace(hour=0, minute=0) if interval == "1d" else NOW
        rows = []
        for i in range(600 - count, 600):
            close = base * (1 + 0.03 * math.sin(i / 7) + 0.0002 * i)
            at = (end - step * (599 - i)).isoformat(timespec="seconds")
            rows.append(Bar(at, close * 0.998, close * 1.004, close * 0.995, close, 1000.0 + i))
        return rows


class _GcTimes:
    """gc.callbacks: each collection's duration, by generation."""

    def __init__(self) -> None:
        self.by_gen: dict[int, list[float]] = {0: [], 1: [], 2: []}
        self._start = 0.0

    def __call__(self, phase: str, info: dict) -> None:
        if phase == "start":
            self._start = time.perf_counter()
        else:
            self.by_gen[info["generation"]].append((time.perf_counter() - self._start) * 1000)

    def clear(self) -> None:
        for times in self.by_gen.values():
            times.clear()


def _full_collect(runs: int = 3) -> list[float]:
    took = []
    for _ in range(runs):
        start = time.perf_counter()
        gc.collect()
        took.append(round((time.perf_counter() - start) * 1000, 1))
    return took


async def _heartbeat(stop: asyncio.Event, gaps: list[float]) -> None:
    last = time.perf_counter()
    while not stop.is_set():
        await asyncio.sleep(0.002)
        now = time.perf_counter()
        gaps.append((now - last) * 1000)
        last = now


PRODUCTION_IMPORTS = ("yfinance", "tradingagents.llm_clients.openai_client", "tradingagents.graph.trading_graph")


async def profile(samples: int = 20, burst: int = 8, origin_ms: float = 170.0, unfreeze: bool = False,
                  default_workers: int = 20, import_after: tuple[str, ...] = (), as_runner: bool = False) -> dict:
    asyncio.get_running_loop().set_default_executor(
        ThreadPoolExecutor(max_workers=default_workers, thread_name_prefix="asyncio"))
    origin = _LeanOrigin(origin_ms)
    clock = _Clock()
    broker = _Broker(origin)
    source = PriceSource(broker, yahoo_quote=origin.yahoo_quote, yahoo_candles=origin.yahoo_candles, clock=clock)
    binance = httpx.AsyncClient(transport=httpx.MockTransport(origin.binance), base_url=estimate.BINANCE_URL)
    hl = httpx.AsyncClient(transport=httpx.MockTransport(origin.hyperliquid), base_url=HYPERLIQUID_URL)
    estimator = BinanceEstimator(http=binance, now=lambda: NOW, clock=clock, after_hours=None,
                                 hl=Hyperliquid(http=hl, clock=clock))
    times = _GcTimes()
    report: dict = {"python": platform.python_version(), "samples": samples, "burst": burst,
                    "origin_ms": origin_ms, "unfreeze": unfreeze, "threshold": gc.get_threshold(),
                    "import_after": list(import_after), "as_runner": as_runner}
    with ExitStack() as patches:
        patches.enter_context(_block_network())
        patches.enter_context(_isolated_app_state())
        patches.enter_context(patch.object(sessions, "session", _regular))
        patches.enter_context(patch.object(estimate, "_yahoo_rows", origin.yahoo_closes))
        patches.enter_context(patch.object(estimate, "_clock", clock))
        if as_runner and hasattr(api, "FREEZE_PRELOAD_RUNS"):
            patches.enter_context(patch.object(api, "FREEZE_PRELOAD", api.FREEZE_PRELOAD + api.FREEZE_PRELOAD_RUNS))
        temp = patches.enter_context(TemporaryDirectory(prefix="desk-gc-profile-"))
        settings = _settings(Path(temp) / "desk.db")
        app = api.create_app(settings, prices=source, estimator=estimator)
        password = secrets.token_urlsafe(24)
        stack = AsyncExitStack()
        try:
            await stack.enter_async_context(app.router.lifespan_context(app))
            report["freeze_count_after_startup"] = gc.get_freeze_count()
            if unfreeze:
                gc.unfreeze()
            report["tracked_after_startup"] = len(gc.get_objects())
            report["collect_after_startup_ms"] = _full_collect()
            if import_after:
                for name in import_after:
                    importlib.import_module(name)
                report["tracked_after_imports"] = len(gc.get_objects())
                report["collect_after_imports_ms"] = _full_collect()
            shared_cache.use(None, None)
            engine = db.make_engine(settings.database_url)
            try:
                Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(USER, password)
            finally:
                engine.dispose()
            client = await stack.enter_async_context(httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://bench.test", trust_env=False, timeout=60))
            (await client.post("/api/auth/login", json={"username": USER, "password": password})).raise_for_status()
            (await client.get("/api/chart-read", params={"ticker": "WARM"})).raise_for_status()  # first use
            gc.callbacks.append(times)
            loop_max, health, walls = [], [], []
            try:
                for n in range(samples):
                    tickers = [f"G{n:02d}{i:02d}" for i in range(burst)]     # never read before: cold
                    gaps: list[float] = []
                    stop = asyncio.Event()
                    beat = asyncio.ensure_future(_heartbeat(stop, gaps))
                    await asyncio.sleep(0.01)
                    start = time.perf_counter()

                    async def read(ticker: str) -> None:
                        got = await client.get("/api/chart-read", params={"ticker": ticker})
                        got.raise_for_status()

                    async def ping() -> float:
                        await asyncio.sleep(0.05)               # once the burst is under way
                        at = time.perf_counter()
                        (await client.get("/api/health")).raise_for_status()
                        return (time.perf_counter() - at) * 1000

                    *_, health_ms = await asyncio.gather(*(read(t) for t in tickers), ping())
                    walls.append((time.perf_counter() - start) * 1000)
                    stop.set()
                    await beat
                    loop_max.append(max(gaps))
                    health.append(health_ms)
            finally:
                gc.callbacks.remove(times)
            report["tracked_after_burst"] = len(gc.get_objects())
            report["collect_after_burst_ms"] = _full_collect()
            report["burst_wall_ms"] = {"p50": round(statistics.median(walls)), "max": round(max(walls))}
            report["loop_max_gap_ms"] = {"p50": round(statistics.median(loop_max), 1), "max": round(max(loop_max), 1),
                                         "per_sample": [round(v) for v in loop_max]}
            report["health_ms"] = {"p50": round(statistics.median(health)), "max": round(max(health)),
                                   "over_200": sum(v > 200 for v in health),
                                   "per_sample": [round(v) for v in health]}
            report["gc_during_burst"] = {
                f"gen{g}": {"count": len(v), "max_ms": round(max(v), 1) if v else 0.0,
                            "total_ms": round(sum(v), 1)} for g, v in times.by_gen.items()}
        finally:
            for task in [*source._inflight.values(), *source._queued]:
                task.cancel()
            await stack.aclose()
            await binance.aclose()
            await hl.aclose()
            gc.unfreeze()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--burst", type=int, default=8, help="cold /api/chart-read at once")
    parser.add_argument("--origin-ms", type=float, default=170.0)
    parser.add_argument("--unfreeze", action="store_true", help="undo the app's gc.freeze() (before #1337)")
    parser.add_argument("--default-workers", type=int, default=20)
    parser.add_argument("--import-after", nargs="*", metavar="MODULE",
                        help=f"import these after startup (none given: {' '.join(PRODUCTION_IMPORTS)})")
    parser.add_argument("--as-runner", action="store_true", help="preload as an all / analyst process does")
    args = parser.parse_args()
    after = () if args.import_after is None else tuple(args.import_after) or PRODUCTION_IMPORTS
    print(json.dumps(asyncio.run(profile(args.samples, args.burst, args.origin_ms, args.unfreeze,
                                         args.default_workers, after, args.as_runner)), indent=2))


if __name__ == "__main__":
    main()
