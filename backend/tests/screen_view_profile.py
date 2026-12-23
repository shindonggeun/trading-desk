"""Offline p95 of the screens' API paths in the owner's and a guest's view (desk.view). From backend:
python -m tests.screen_view_profile

A fresh app on a temporary SQLite database, the owner (the first account) and one guest logged in over
httpx.ASGITransport, the synthetic origins of tests/cold_burst_profile.py (Yahoo a blocking ``time.sleep`` of
``--origin-ms``, the broker and Binance async) and a ViewPrices as the server's: the owner's requests on the shared
source, the guest's on one that does not share. The fear gauges' CNN / crypto pages answer after the same delay; the
weekly map reads the same Yahoo. Every other network call is refused; there is no KIS here, so the market flow and
the Korean flow board time their database path only.

Each path, ``--samples`` times, from empty caches:

- owner_cold: the owner's request on empty caches;     owner_warm: the owner's again at once;
- guest_cold: the guest's request after the owner's warmed it (a guest never reads the owner's price or derived
  caches; the fear gauges, the weekly map and the sector movers are fixed public lists, shared);
- guest_warm: the guest's again at once.

Then ``burst8``: eight cold heavy requests at once (the dashboard's batches, the weekly map, the watch group) in the
owner's or the guest's view, or (``both``, #1403) the guest's and the owner's own at once - the owner's timed -
and meanwhile the owner's light requests (health, auth/me, sector tabs, analyses list): how long a light request
takes beside them - beside the guest's, the owner's own cold favourites' sparks too.

``burst8`` is a stress, not a screen: the dashboard never asks the watch group, asks the bottom zones and gaps too, and
asks the levels, playbooks and projections 2.5 s later. ``screen`` (#1403) sends what Dashboard.tsx does on a desktop
(SCREEN, recorded from the build with 24 favourites): the owner's as it is, the guest's all at once (``guest_whole``,
before #1403) and with its bottom zones in parts (``guest_split``, frontend/src/guestView.ts), and the owner's 20 ms
after either. Per path: ``request`` is a request's own time, ``filled`` the time from the section asking to its last
answer (``_first``: to its first part's).
Prints p50 / p95 ms and the origin calls per path and state.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import secrets
import statistics
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import AsyncExitStack, ExitStack
from datetime import timedelta
from inspect import getclosurevars
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from desk import (
    api,
    bottom_zone,
    db,
    estimate,
    fear,
    gap_fill,
    oscillator,
    playbook_live,
    projection,
    sessions,
    shared_cache,
    sr,
    weekly_map,
)
from desk.auth import Auth
from desk.estimate import BinanceEstimator
from desk.hyperliquid import HYPERLIQUID_URL, Hyperliquid
from desk.prices import PriceSource, ViewPrices
from tests.cold_burst_profile import BOARD, FAVORITES, _Broker, _Clock, _Origin, _regular
from tests.screen_cache_benchmark import _block_network, _isolated_app_state, _settings

OWNER, GUEST = "owner@example.test", "guest@example.test"
FAVS = ",".join(FAVORITES)
PATHS = {   # name -> (route, params); "{run}" is the view's own analysis
    "board_1d_63": ("/api/batch/candles", {"tickers": ",".join(BOARD), "interval": "1d", "count": 63}),
    "board_levels": ("/api/batch/levels", {"tickers": ",".join(BOARD)}),
    "favs_5m_78": ("/api/batch/candles", {"tickers": FAVS, "interval": "5m", "count": 78}),
    "estimates": ("/api/estimates", {"tickers": FAVS}),
    "playbooks": ("/api/batch/playbooks", {"tickers": ",".join(FAVORITES[:12])}),
    "projection": ("/api/batch/projection", {"tickers": ",".join(FAVORITES[:12]), "horizon": "swing"}),
    "mobile_summary": ("/api/batch/candles", {"tickers": "^KS11,^KQ11,NQ=F", "interval": "1d", "count": 5}),
    "fear": ("/api/market/fear", {}),
    "liquidations": ("/api/crypto/liquidations", {"window": "4h"}),
    "market_flow": ("/api/market/flow", {"market": "KOSPI"}),
    "flow_board_kr": ("/api/market/flow-board/kr", {"market": "kospi"}),
    "weekly_map": ("/api/market/weekly", {}),
    "watch_group": ("/api/market/watchboard", {"group": "semiconductors", "days": 30}),
    "chart_candles": ("/api/candles", {"ticker": "AAPL", "interval": "1d", "count": 300}),
    "line_watch": ("/api/notify/line-watch", {}),
    "paper_summary": ("/api/paper/summary", {}),
    "sectors": ("/api/sectors", {}),
    "sector_movers": ("/api/sectors/movers", {"sector": "sox"}),
    "runs": ("/api/runs", {}),
    "run_body": ("/api/runs/{run}", {}),
}
HEAVY = ("board_1d_63", "board_levels", "favs_5m_78", "estimates", "playbooks", "projection", "weekly_map",
         "watch_group")
# #1403 the desktop dashboard's first look: (seconds after it opens, name, route, params).
# Left out: estimate-candles (Binance only, no Yahoo read) and the sections that read no source per ticker
SCREEN = (
    (0.0, "estimates", *PATHS["estimates"]),
    (0.0, "weekly_map", *PATHS["weekly_map"]),
    (0.0, "gaps", "/api/batch/gaps", {"tickers": "NQ=F,ES=F,GC=F"}),
    (0.0, "bottom_zone", "/api/batch/bottom-zone", {"tickers": "^KS11,^NDX,^SOX," + FAVS}),
    (0.0, "board_1d_63", "/api/batch/candles", {**PATHS["board_1d_63"][1], "fields": "close"}),
    (0.0, "favs_5m_78", "/api/batch/candles",
     {"tickers": ",".join(FAVORITES[:8]), "interval": "5m", "count": 78, "fields": "close"}),
    (2.5, "playbooks", "/api/batch/playbooks", {"tickers": ",".join(FAVORITES[:10])}),
    (2.5, "projection", "/api/batch/projection", {"tickers": ",".join(FAVORITES[:10]), "horizon": "swing"}),
    (2.5, "board_levels", "/api/batch/levels", {"tickers": ",".join(BOARD), "view": "board"}),
)
# frontend/src/guestView.ts guestParts: a guest's bottom zones - the indices first, then the favourites a part at a time
GUEST_FIRST, GUEST_PART = 3, 8
LIGHT = {"health": ("/api/health", {}), "auth_me": ("/api/auth/me", {}), "sectors": PATHS["sectors"],
         "runs": PATHS["runs"]}
STATES = ("owner_cold", "owner_warm", "guest_cold", "guest_warm")


def _p(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[max(math.ceil(len(ordered) * q) - 1, 0)]


def _cell(endpoint, name: str):
    return endpoint.__closure__[endpoint.__code__.co_freevars.index(name)]


async def profile(samples: int = 20, origin_ms: float = 170.0, only: list[str] | None = None,
                  burst: bool = True, screens: bool = True) -> dict:
    # the server's default executor (min(32, CPUs + 4): 20 at 16 CPUs), not this machine's
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=20, thread_name_prefix="asyncio"))
    origin = _Origin(origin_ms)
    clock = _Clock()
    broker = _Broker(origin)
    main = PriceSource(broker, yahoo_quote=origin.yahoo_quote, yahoo_candles=origin.yahoo_candles, clock=clock)
    guest = PriceSource(broker, yahoo_quote=origin.yahoo_quote, yahoo_candles=origin.yahoo_candles, clock=clock,
                        shared=False)
    binance = httpx.AsyncClient(transport=httpx.MockTransport(origin.binance), base_url=estimate.BINANCE_URL)
    hl = httpx.AsyncClient(transport=httpx.MockTransport(origin.hyperliquid), base_url=HYPERLIQUID_URL)

    def fresh_estimator(into: BinanceEstimator | None = None) -> BinanceEstimator:
        kwargs = {"http": binance, "clock": clock, "after_hours": None, "hl": Hyperliquid(http=hl, clock=clock)}
        if into is None:
            return BinanceEstimator(**kwargs)
        into.__init__(**kwargs)
        return into

    estimator = fresh_estimator()

    def page_get(url: str, **_params) -> httpx.Response:     # CNN / alternative.me: blocking, as httpx.get
        origin._yahoo("fear_page")
        return httpx.Response(503, request=httpx.Request("GET", url))

    gauges = fear.Fear(candles=origin.yahoo_candles, get=page_get, clock=clock)
    weekly = weekly_map.Maps(candles=origin.yahoo_candles, clock=clock)
    built: list[projection.Projections] = []

    class _Projections(projection.Projections):
        def __init__(self, note_fn=None, clock=clock) -> None:
            super().__init__(note_fn, clock)
            built.append(self)

    zones = bottom_zone.Zones(candles=origin.yahoo_candles, clock=clock)
    report: dict = {"paths": {}, "burst8": {}, "screen": {}}
    with ExitStack() as patches:
        patches.enter_context(_block_network())
        patches.enter_context(_isolated_app_state())
        patches.enter_context(patch.object(sessions, "session", _regular))
        patches.enter_context(patch.object(estimate, "_yahoo_rows", origin.yahoo_closes))
        patches.enter_context(patch.object(estimate, "_clock", clock))
        patches.enter_context(patch.object(projection, "Projections", _Projections))
        patches.enter_context(patch.object(playbook_live, "_clock", clock))
        temp = patches.enter_context(TemporaryDirectory(prefix="desk-screen-view-"))
        settings = _settings(Path(temp) / "desk.db")
        app = api.create_app(settings, prices=ViewPrices(main, guest), estimator=estimator, weekly=weekly,
                             bottoms=zones)
        routes = {r.path: r.endpoint for r in app.routes if hasattr(r, "endpoint")}
        _cell(routes["/api/market/fear"], "fear_gauges").cell_contents = gauges   # fake runs leave it None
        gap_cache = getclosurevars(routes["/api/levels"]).nonlocals["gap_cache"]
        movers_cache = getclosurevars(routes["/api/sectors/movers"]).nonlocals["movers_cache"]
        stack = AsyncExitStack()
        try:
            await stack.enter_async_context(app.router.lifespan_context(app))
            shared_cache.use(None, None)
            password = secrets.token_urlsafe(24)
            engine = db.make_engine(settings.database_url)
            try:
                auth = Auth(engine, timedelta(hours=1), timedelta(hours=1))
                auth.create_user(OWNER, password)          # the first account: the owner
                auth.create_user(GUEST, password)
            finally:
                engine.dispose()

            async def client(user: str) -> httpx.AsyncClient:
                c = await stack.enter_async_context(httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="https://bench.test", trust_env=False,
                    timeout=120))
                (await c.post("/api/auth/login", json={"username": user, "password": password})).raise_for_status()
                return c

            clients = {"owner": await client(OWNER), "guest": await client(GUEST)}
            runs: dict[str, str] = {}
            for who, c in clients.items():         # each view's own analysis (the fake runner's script)
                (await c.post("/api/favorites", json={"ticker": "AAPL"})).raise_for_status()
                got = await c.post("/api/runs", json={"ticker": "AAPL"})
                got.raise_for_status()
                runs[who] = got.json()["id"]
            for _ in range(600):
                done = [(await c.get(f"/api/runs/{runs[w]}")).json()["status"] for w, c in clients.items()]
                if all(s in ("done", "failed", "cancelled") for s in done):
                    break
                await asyncio.sleep(0.1)

            def reset() -> None:
                for source, shared in ((main, True), (guest, False)):
                    source.__init__(broker, yahoo_quote=origin.yahoo_quote, yahoo_candles=origin.yahoo_candles,
                                    clock=clock, shared=shared)
                fresh_estimator(estimator)
                for name in ("_CLOSES", "_CLOSES_FAILED", "_BETA_CLOSES", "_BETA_FAILED"):
                    getattr(estimate, name, {}).clear()
                for cache in (sr._CACHE, oscillator._CACHE, gap_fill._CACHE, playbook_live._CACHE):
                    cache.clear()
                playbook_live._SINCE.clear()
                for one in built:
                    one._cache.clear()
                    getattr(one, "_guest", {}).clear()
                gap_cache.clear()
                movers_cache.clear()
                gauges._cache.clear()
                weekly._rows.clear()
                weekly._maps.clear()
                zones.__init__(candles=origin.yahoo_candles, clock=clock)

            async def settle() -> None:
                for _ in range(100):
                    pending = [t for s in (main, guest) for t in (*s._inflight.values(), *s._queued)]
                    if not pending:
                        return
                    await asyncio.gather(*pending, return_exceptions=True)

            async def ask(who: str, name: str, table: dict = PATHS) -> float:
                path, params = table[name]
                start = time.perf_counter()
                response = await clients[who].get(path.replace("{run}", runs[who]), params=params)
                took = (time.perf_counter() - start) * 1000
                if response.status_code != 200:
                    raise RuntimeError(f"{who} {name}: {response.status_code} {response.text[:200]}")
                return took

            async def screen(who: str, split: bool) -> tuple[dict[str, list[float]], dict[str, float]]:
                """The dashboard's first look: each request's ms by path, and each path's ms until it was filled."""
                times: dict[str, list[float]] = {}
                filled: dict[str, float] = {}

                async def section(at: float, name: str, path: str, params: dict) -> None:
                    await asyncio.sleep(at)
                    start = time.perf_counter()
                    parts = [params]
                    if split and name == "bottom_zone":
                        names = params["tickers"].split(",")
                        parts = [{"tickers": ",".join(part)} for part in (names[:GUEST_FIRST], *(
                            names[i:i + GUEST_PART] for i in range(GUEST_FIRST, len(names), GUEST_PART)))]
                    for part in parts:                   # one after another, as BottomZoneBrief.tsx asks them
                        sent = time.perf_counter()
                        response = await clients[who].get(path, params=part)
                        response.raise_for_status()
                        times.setdefault(name, []).append((time.perf_counter() - sent) * 1000)
                        bad = [t for t, v in response.json()["items"].items() if set(v) <= {"error", "detail"}] \
                            if path.startswith("/api/batch/") else []
                        if bad:
                            raise RuntimeError(f"{who} {name}: no answer for {bad}")
                        filled.setdefault(f"{name}_first", (time.perf_counter() - start) * 1000)
                    filled[name] = (time.perf_counter() - start) * 1000
                    if len(parts) == 1:
                        del filled[f"{name}_first"]

                await asyncio.gather(*(section(*row) for row in SCREEN))
                return times, filled

            reset()
            for name in PATHS:                       # the runtime's own first use, outside every state
                await ask("owner", name)
                await ask("guest", name)
            await settle()
            for name in only or PATHS:
                took: dict[str, list[float]] = {s: [] for s in STATES}
                calls: dict[str, Counter] = {s: Counter() for s in STATES}

                async def timed(state: str, who: str, name: str = name, took=took, calls=calls) -> None:
                    before = origin.calls.copy()
                    took[state].append(await ask(who, name))
                    await settle()
                    calls[state] += origin.calls - before

                for _ in range(samples):
                    reset()
                    await timed("owner_cold", "owner")
                    await timed("owner_warm", "owner")
                    reset()
                    await ask("owner", name)          # the owner's caches warm; the guest's never read them
                    await settle()
                    await timed("guest_cold", "guest")
                    await timed("guest_warm", "guest")
                report["paths"][name] = {s: {"p50": round(statistics.median(v)), "p95": round(_p(v, 0.95)),
                                             "calls": round(sum(calls[s].values()) / samples, 1),
                                             "by_kind": {k: round(n / samples, 1) for k, n in calls[s].items()}}
                                         for s, v in took.items()}
                row = report["paths"][name]
                print(f"{name:<15}" + "".join(f"  {s} {row[s]['p50']:>5}/{row[s]['p95']:>5} ({row[s]['calls']})"
                                              for s in STATES), flush=True)
            if burst:
                for who in ("owner", "guest", "both"):
                    light: dict[str, list[float]] = {n: [] for n in (*LIGHT, *(("owner_favs_5m_78",)
                                                                               if who == "guest" else ()))}
                    heavy: list[float] = []
                    # "both" (#1403): the guest's burst and, 20 ms on, the owner's own - each path the owner's
                    asked = [("guest" if who == "guest" else "owner", n) for n in HEAVY]
                    by_path: dict[str, list[float]] = {n: [] for n in HEAVY}
                    burst_calls: Counter = Counter()
                    for _ in range(samples):
                        reset()
                        before = Counter(origin.calls)
                        beside = [asyncio.ensure_future(ask("guest", n)) for n in HEAVY] if who == "both" else []
                        if beside:
                            await asyncio.sleep(0.02)
                        heavy_tasks = [asyncio.ensure_future(ask(w, n)) for w, n in asked]
                        await asyncio.sleep(0.02)
                        for n in LIGHT:
                            light[n].append(await ask("owner", n, LIGHT))
                        if who == "guest":           # the owner's own cold sparks beside the guest's burst
                            light["owner_favs_5m_78"].append(await ask("owner", "favs_5m_78"))
                        took_heavy = await asyncio.gather(*heavy_tasks)
                        await asyncio.gather(*beside)
                        heavy += took_heavy
                        for n, ms in zip(HEAVY, took_heavy, strict=True):
                            by_path[n].append(ms)
                        await settle()
                        burst_calls += Counter(origin.calls) - before
                    report["burst8"][who] = {**{n: round(_p(v, 0.95)) for n, v in light.items()},
                                             "heavy_p95": round(_p(heavy, 0.95)),
                                             # #1403 each heavy path's p50 / p95 in the burst, the origin calls a burst
                                             "heavy_by_path": {n: [round(statistics.median(v)), round(_p(v, 0.95))]
                                                               for n, v in by_path.items()},
                                             "calls": {k: round(c / samples, 1) for k, c in burst_calls.items()}}
                    print(f"burst8 {who}: light p95 " + json.dumps(report["burst8"][who]), flush=True)
            if screens:
                def spread(v: list[float]) -> list[int]:
                    return [round(statistics.median(v)), round(_p(v, 0.95))]

                for state, who, split, beside in (("owner", "owner", False, None),
                                                  ("guest_whole", "guest", False, None),
                                                  ("guest_split", "guest", True, None),
                                                  ("owner_by_guest_whole", "owner", False, False),
                                                  ("owner_by_guest_split", "owner", False, True)):
                    requests: dict[str, list[float]] = {}
                    fills: dict[str, list[float]] = {}
                    screen_calls: Counter = Counter()
                    for _ in range(samples):
                        reset()
                        before = Counter(origin.calls)
                        other = asyncio.ensure_future(screen("guest", beside)) if beside is not None else None
                        if other is not None:
                            await asyncio.sleep(0.02)
                        times, filled = await screen(who, split)
                        if other is not None:
                            await other
                        for n, v in times.items():
                            requests.setdefault(n, []).extend(v)
                        for n, ms in filled.items():
                            fills.setdefault(n, []).append(ms)
                        await settle()
                        screen_calls += Counter(origin.calls) - before
                    report["screen"][state] = {
                        "request_p95": round(_p([ms for v in requests.values() for ms in v], 0.95)),
                        "request": {n: spread(v) for n, v in requests.items()},
                        "filled": {n: spread(v) for n, v in fills.items()},
                        "calls": {k: round(c / samples, 1) for k, c in screen_calls.items()}}
                    print(f"screen {state}: " + json.dumps(report["screen"][state]), flush=True)
        finally:
            for cache in (sr._CACHE, oscillator._CACHE, gap_fill._CACHE, playbook_live._CACHE):
                cache.clear()
            playbook_live._SINCE.clear()
            for source in (main, guest):
                for task in [*source._inflight.values(), *source._queued]:
                    task.cancel()
            await stack.aclose()
            await binance.aclose()
            await hl.aclose()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--origin-ms", type=float, default=170.0)
    parser.add_argument("--paths", help="comma-separated path names (default: all)")
    parser.add_argument("--no-burst", action="store_true")
    parser.add_argument("--no-screen", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    report = asyncio.run(profile(args.samples, args.origin_ms, args.paths.split(",") if args.paths else None,
                                 not args.no_burst, not args.no_screen))
    if args.json:
        print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
