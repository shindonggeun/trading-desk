"""Offline profile of the event loop under the weekly market map and the watchboard (#1306).
From backend: python -m tests.weekly_loop_profile [--dump out.json]

A fresh app on a temporary SQLite database, logged in over httpx.ASGITransport (no socket), with synthetic
sources only: ten years of weekly bars for every weekly-map target (a seeded random walk with many breaks of the
lines, so the record has work to do) and 300 daily bars for every watchboard instrument, stamped at its market's
midnight. Every other network call is refused and fails the run.

Every path is asked once first (the caches are warm), then for each scenario ``--concurrent`` requests go at once
while ``/api/health`` is asked over and over, one at a time: how long the burst took, and the health check's
p50 / max meanwhile - how long the event loop was away. ``--dump`` writes the weekly paths' answers (the clock's
``generated_at`` left out) to compare one build of the app with another.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import secrets
import statistics
import time
import zlib
from contextlib import AsyncExitStack, ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import httpx

from desk import api, db, market_watchboard, shared_cache
from desk import weekly_map as wm
from desk.auth import Auth
from desk.broker.base import Bar
from desk.broker.mock import MockBroker
from desk.prices import PriceSource
from tests.screen_cache_benchmark import _block_network, _isolated_app_state, _settings

USER = "weekly-loop@example.test"
WEEKLY_START = datetime(2016, 12, 5, tzinfo=UTC)          # a Monday: 520 weeks run to late 2026
SCENARIOS = {    # name -> (route, params)
    "history_52": ("/api/market/weekly/{symbol}/history", {"weeks": 52}),
    "history_8": ("/api/market/weekly/{symbol}/history", {"weeks": 8}),
    "weekly_all": ("/api/market/weekly", {}),
    "watchboard": ("/api/market/watchboard", {"group": "semiconductors", "days": 90}),
}
HISTORY_SYMBOLS = ("NQ=F", "QQQ", "SOXX", "^GSPC", "^KS200")


def weekly_bars(symbol: str, weeks: int = wm.HISTORY_WEEKS) -> list[dict]:
    """A seeded weekly random walk with swings big enough to break the 20 / 60-week lines often."""
    rng = random.Random(zlib.crc32(symbol.encode()))
    close, out = 100.0, []
    for i in range(weeks):
        drift = 0.004 * math.sin(i / 23.0)
        move = drift + rng.gauss(0, 0.035)
        o = close
        close = max(1.0, close * (1 + move))
        hi = max(o, close) * (1 + abs(rng.gauss(0, 0.012)))
        lo = min(o, close) * (1 - abs(rng.gauss(0, 0.012)))
        out.append({"at": (WEEKLY_START + timedelta(weeks=i)).date().isoformat(), "open": round(o, 4),
                    "high": round(hi, 4), "low": round(lo, 4), "close": round(close, 4)})
    return out


def _weekly_candles(symbol: str, _interval: str, count: int) -> list[SimpleNamespace]:
    return [SimpleNamespace(**b) for b in weekly_bars(symbol)[-count:]]


def daily_bars(ticker: str, count: int, today: datetime) -> list[Bar]:
    """``count`` daily bars ending yesterday, each stamped at midnight in the instrument's market."""
    market = next((i.market for g in market_watchboard.GROUPS.values() for i in g if i.ticker == ticker), "us")
    zone = market_watchboard._ZONES[market]
    rng = random.Random(zlib.crc32(ticker.encode()))
    day = today.astimezone(zone).date()
    close, out = 100.0, []
    for back in range(count, 0, -1):
        d = day - timedelta(days=back)
        if market != "crypto" and d.weekday() > 4:
            continue
        o = close
        close = max(1.0, close * (1 + rng.gauss(0, 0.015)))
        stamp = datetime(d.year, d.month, d.day, tzinfo=zone).isoformat()
        out.append(Bar(stamp, o, max(o, close), min(o, close), close, 1000))
    return out[-count:]


async def _probe(client: httpx.AsyncClient, stop: asyncio.Event, took: list[float]) -> None:
    while not stop.is_set():
        start = time.perf_counter()
        (await client.get("/api/health")).raise_for_status()
        took.append((time.perf_counter() - start) * 1000)
        await asyncio.sleep(0.005)


def _p(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[max(math.ceil(len(ordered) * q) - 1, 0)]


def _request(name: str, n: int) -> tuple[str, dict]:
    route, params = SCENARIOS[name]
    return route.format(symbol=HISTORY_SYMBOLS[n % len(HISTORY_SYMBOLS)]), params


async def profile(concurrent: int = 10, rounds: int = 3, dump: Path | None = None) -> dict:
    today = datetime.now(UTC)
    maps = wm.Maps(candles=_weekly_candles)
    prices = PriceSource(MockBroker(), yahoo_candles=lambda t, _i, c: daily_bars(t, c, today))
    results: dict[str, dict] = {}
    with ExitStack() as patches:
        patches.enter_context(_block_network())
        patches.enter_context(_isolated_app_state())
        temp = patches.enter_context(TemporaryDirectory(prefix="desk-weekly-loop-"))
        settings = _settings(Path(temp) / "desk.db")
        app = api.create_app(settings, prices=prices, weekly=maps)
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
            answers: dict[str, object] = {}
            for name in SCENARIOS:                                      # warm every cache first
                for n in range(len(HISTORY_SYMBOLS)):
                    path, params = _request(name, n)
                    response = await client.get(path, params=params)
                    response.raise_for_status()
                    body = response.json()
                    if name != "watchboard":
                        body.pop("generated_at", None)
                        answers[f"{path}?{json.dumps(params, sort_keys=True)}"] = body
            if dump is not None:
                dump.write_text(json.dumps(answers, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
            for name in SCENARIOS:
                health: list[float] = []
                walls: list[float] = []
                for _ in range(rounds):
                    stop = asyncio.Event()
                    probe = asyncio.ensure_future(_probe(client, stop, health))
                    await asyncio.sleep(0.02)
                    start = time.perf_counter()
                    got = await asyncio.gather(*(client.get(p, params=q)
                                                 for p, q in (_request(name, n) for n in range(concurrent))))
                    walls.append((time.perf_counter() - start) * 1000)
                    stop.set()
                    await probe
                    for response in got:
                        response.raise_for_status()
                results[name] = {"burst_ms": round(statistics.median(walls)),
                                 "health_p50_ms": round(statistics.median(health), 1),
                                 "health_max_ms": round(max(health), 1), "health_samples": len(health)}
        finally:
            await stack.aclose()
    return {"concurrent": concurrent, "rounds": rounds, "scenarios": results}


def _table(report: dict) -> str:
    lines = [f"{report['concurrent']} requests at once, {report['rounds']} rounds (warm caches)",
             f"{'scenario':<12} {'burst ms':>9} {'health p50':>11} {'health max':>11}"]
    for name, r in report["scenarios"].items():
        lines.append(f"{name:<12} {r['burst_ms']:>9} {r['health_p50_ms']:>11} {r['health_max_ms']:>11}")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--concurrent", type=int, default=10)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--dump", type=Path, default=None)
    args = parser.parse_args()
    print(_table(asyncio.run(profile(args.concurrent, args.rounds, args.dump))))


if __name__ == "__main__":
    main()
