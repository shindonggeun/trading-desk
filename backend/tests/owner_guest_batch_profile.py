"""#1335 offline profile: the owner's lower-section batches alone and beside other accounts' (guests', desk.view).
From backend: python -m tests.owner_guest_batch_profile

A fresh app on a temporary SQLite database, the owner (the first account) and ``--guests`` other accounts logged
in over httpx.ASGITransport, the synthetic origins of tests/cold_burst_profile.py (Yahoo a blocking ``time.sleep`` of
``--origin-ms``, the broker async) and a ViewPrices as the server's: the owner's requests on the shared source, the
guests' on one that does not share. Each sample empties every cache, sets each guest reading its four batches
(levels, swing projection, playbooks, gaps for twelve tickers - the owner's or, ``--other-tickers``, twelve others)
over and over, and times the owner's same four at once. Prints the owner's p50 / max alone and beside the guests.
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import statistics
import time
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import AsyncExitStack, ExitStack, asynccontextmanager
from datetime import timedelta
from inspect import getclosurevars
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from desk import (
    api,
    db,
    estimate,
    gap_fill,
    oscillator,
    playbook_live,
    projection,
    sessions,
    shared_cache,
    sr,
)
from desk.auth import Auth
from desk.estimate import BinanceEstimator
from desk.hyperliquid import HYPERLIQUID_URL, Hyperliquid
from desk.prices import PriceSource, ViewPrices
from tests.cold_burst_profile import FAVORITES, _Broker, _Clock, _Origin, _regular
from tests.screen_cache_benchmark import _block_network, _isolated_app_state, _settings

OWNER_TICKERS = ",".join(FAVORITES[:12])
OTHER_TICKERS = ",".join(FAVORITES[12:24])
KINDS = {"levels": {}, "projection": {"horizon": "swing"}, "playbooks": {}, "gaps": {}}


async def lower_section(client: httpx.AsyncClient, tickers: str) -> tuple[float, int]:
    """The four batches at once: (seconds, items answered with an error)."""
    async def one(kind: str, extra: dict) -> int:
        response = await client.get(f"/api/batch/{kind}", params={"tickers": tickers, **extra})
        response.raise_for_status()
        return sum(1 for v in response.json()["items"].values() if isinstance(v, dict) and v.get("error"))

    start = time.perf_counter()
    errors = await asyncio.gather(*(one(kind, extra) for kind, extra in KINDS.items()))
    return time.perf_counter() - start, sum(errors)


@asynccontextmanager
async def desk(origin: _Origin, guests: int, guest_yahoo: Callable | None = None) -> AsyncIterator[tuple]:
    """The app with the owner's and ``guests`` guests' clients and a ``reset`` that empties every cache.
    ``guest_yahoo``: the guests' price source's Yahoo bars (the origin's by default)."""
    clock = _Clock()
    broker = _Broker(origin)
    guest_candles = guest_yahoo or origin.yahoo_candles

    def main_source() -> None:
        main.__init__(broker, yahoo_quote=origin.yahoo_quote, yahoo_candles=origin.yahoo_candles, clock=clock)

    def guest_source() -> None:
        guest.__init__(broker, yahoo_quote=origin.yahoo_quote, yahoo_candles=guest_candles, clock=clock,
                       shared=False)

    main = PriceSource(broker, yahoo_quote=origin.yahoo_quote, yahoo_candles=origin.yahoo_candles, clock=clock)
    guest = PriceSource(broker, yahoo_quote=origin.yahoo_quote, yahoo_candles=guest_candles, clock=clock,
                        shared=False)
    binance = httpx.AsyncClient(transport=httpx.MockTransport(origin.binance), base_url=estimate.BINANCE_URL)
    hl = httpx.AsyncClient(transport=httpx.MockTransport(origin.hyperliquid), base_url=HYPERLIQUID_URL)
    estimator = BinanceEstimator(http=binance, clock=clock, after_hours=None, hl=Hyperliquid(http=hl, clock=clock))
    built: list[projection.Projections] = []

    class _Projections(projection.Projections):
        def __init__(self, note_fn=None, clock=clock) -> None:
            super().__init__(note_fn, clock)
            built.append(self)

    with ExitStack() as patches:
        patches.enter_context(_block_network())
        patches.enter_context(_isolated_app_state())
        patches.enter_context(patch.object(sessions, "session", _regular))
        patches.enter_context(patch.object(estimate, "_yahoo_rows", origin.yahoo_closes))
        patches.enter_context(patch.object(projection, "Projections", _Projections))
        patches.enter_context(patch.object(playbook_live, "_clock", clock))
        temp = patches.enter_context(TemporaryDirectory(prefix="desk-owner-guest-"))
        settings = _settings(Path(temp) / "desk.db")
        app = api.create_app(settings, prices=ViewPrices(main, guest), estimator=estimator)
        endpoint = next(r.endpoint for r in app.routes if getattr(r, "path", None) == "/api/levels")
        gap_cache = getclosurevars(endpoint).nonlocals["gap_cache"]
        stack = AsyncExitStack()
        try:
            await stack.enter_async_context(app.router.lifespan_context(app))
            shared_cache.use(None, None)
            password = secrets.token_urlsafe(24)
            engine = db.make_engine(settings.database_url)
            try:
                auth = Auth(engine, timedelta(hours=1), timedelta(hours=1))
                auth.create_user("owner@example.test", password)          # the first account: the owner
                for i in range(guests):
                    auth.create_user(f"guest{i}@example.test", password)
            finally:
                engine.dispose()

            async def client(user: str) -> httpx.AsyncClient:
                c = await stack.enter_async_context(httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="https://bench.test", trust_env=False,
                    timeout=120))
                (await c.post("/api/auth/login", json={"username": user, "password": password})).raise_for_status()
                return c

            owner = await client("owner@example.test")
            others = [await client(f"guest{i}@example.test") for i in range(guests)]

            def reset() -> None:
                main_source()
                guest_source()
                for cache in (sr._CACHE, oscillator._CACHE, gap_fill._CACHE, playbook_live._CACHE):
                    cache.clear()
                playbook_live._SINCE.clear()         # the live playbooks' state transitions, process-wide
                for one in built:
                    one._cache.clear()
                    one._guest.clear()
                gap_cache.clear()

            yield owner, others, reset
        finally:
            for cache in (sr._CACHE, oscillator._CACHE, gap_fill._CACHE, playbook_live._CACHE):
                cache.clear()                    # the synthetic reports never reach a later test
            playbook_live._SINCE.clear()         # nor their state transitions (a later test's state_since)
            for source in (main, guest):
                for task in [*source._inflight.values(), *source._queued]:
                    task.cancel()
            await stack.aclose()
            await binance.aclose()
            await hl.aclose()


async def profile(samples: int = 10, origin_ms: float = 170.0, guests: int = 2, same: bool = True) -> dict:
    # the server's default executor (min(32, CPUs + 4): 20 at 16 CPUs), not this machine's
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=20, thread_name_prefix="asyncio"))
    report: dict = {}
    async with desk(_Origin(origin_ms), guests) as (owner, others, reset):
        reset()
        await lower_section(owner, OWNER_TICKERS)            # the runtime's own first use
        for mode in ("alone", "beside_guests"):
            walls, errors, guest_runs = [], 0, []
            for _ in range(samples):
                reset()
                stop = asyncio.Event()

                async def guest_loop(client: httpx.AsyncClient, stop: asyncio.Event = stop,
                                     runs: list = guest_runs) -> None:
                    while not stop.is_set():
                        runs.append(await lower_section(client, OWNER_TICKERS if same else OTHER_TICKERS))

                loops = [asyncio.ensure_future(guest_loop(c)) for c in others] if mode != "alone" else []
                if loops:
                    await asyncio.sleep(0.05)                # the guests' batches under way first
                took, failed = await lower_section(owner, OWNER_TICKERS)
                walls.append(took)
                errors += failed
                stop.set()
                await asyncio.gather(*loops)
            report[mode] = {"owner_p50_s": round(statistics.median(walls), 2), "owner_max_s": round(max(walls), 2),
                            "owner_errors": errors}
            if guest_runs:
                report[mode]["guest_p50_s"] = round(statistics.median(t for t, _ in guest_runs), 2)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--samples", type=int, default=10)
    parser.add_argument("--origin-ms", type=float, default=170.0)
    parser.add_argument("--guests", type=int, default=2)
    parser.add_argument("--other-tickers", action="store_true", help="the guests read twelve other tickers")
    args = parser.parse_args()
    report = asyncio.run(profile(args.samples, args.origin_ms, args.guests, not args.other_tickers))
    for mode, row in report.items():
        print(f"{mode:<14} " + "  ".join(f"{k} {v}" for k, v in row.items()))


if __name__ == "__main__":
    main()

