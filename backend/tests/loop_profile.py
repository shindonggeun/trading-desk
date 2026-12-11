"""What holds the event loop thread during the screens' cold bursts (#1337's remaining gap, #1359 · #1360).
From backend: python -m tests.loop_profile [--scenario chart-read dashboard lines lines-mixed weekly flow-board]

gc_profile's app (role api, temporary SQLite, cold_burst_profile's synthetic origins ``--origin-ms`` late, every
other network call refused, the heavy imports preloaded and frozen as an all / analyst process does). Each
scenario sends a cold burst (tickers never read before) ``--samples`` times, beside a 2 ms heartbeat (the loop's
longest gap) and /api/health.

Instruments:

- every callback the loop runs (``asyncio.events.Handle._run``) timed by the wall clock and by the loop thread's
  own CPU time (``time.thread_time``): a callback whose wall time is far above its CPU time waited (for the GIL:
  other threads' work, or a lock), one whose CPU time is near its wall time computed on the loop;
- a sampler thread reading every thread's stack each ``--sample-ms`` (``sys._current_frames``): the loop thread's
  place (``module.py:line function``, the innermost frame of this package and the innermost frame under it, as
  desk.loop_lag names them) and the other threads that were running Python then (a guess from their innermost
  frame). Each sample is weighted by the time to the next one;
- ``gc.callbacks``: each collection's start and length;
- the loop thread's run-queue wait (Linux schedstat: runnable, no CPU) and the process's CPU time per burst;
- every ``Thread.start`` during a burst (``thread_starts``): on the loop thread or not, how long, which class.

``lines-mixed`` adds the sync ``def`` routes (``SYNC_PATHS``, anyio's worker threads) to the lines burst;
``--anyio-idle`` pauses before each burst with anyio's idle-worker expiry shortened to half the pause - a screen
process keeps its anyio workers while it serves (#1381: desk.api._anyio_workers_ahead), so the pause expires none;
``--no-anyio-ahead`` leaves anyio's workers as they were before #1381 (none started ahead, the expiry as patched).

Per scenario: the heartbeat's longest gap, /api/health, the burst's wall time, the callbacks over ``--slow-ms``
and the functions inside them, what filled the heartbeat gaps over 20 ms (``gap_functions``: the loop's place;
``worst_gaps``: the five longest with their samples and the GC time inside them) and the thread count after each
sample. After the bursts: the GC-tracked heap (``heap``: count, a full collection's time, types) and which route
caches and price-source tables keep it (``heap_owners``: tracked objects reachable through plain containers).
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import json
import os
import platform
import re
import secrets
import statistics
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import AsyncExitStack, ExitStack
from datetime import timedelta
from inspect import getclosurevars
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Self
from unittest.mock import patch

import httpx

from desk import api, db, estimate, sessions, shared_cache, weekly_map
from desk.auth import Auth
from desk.estimate import BinanceEstimator
from desk.hyperliquid import HYPERLIQUID_URL, Hyperliquid
from desk.prices import PriceSource
from tests.cold_burst_profile import BOARD, FAVORITES, NOW, _Broker, _Clock, _regular
from tests.gc_profile import _LeanOrigin
from tests.screen_cache_benchmark import _block_network, _isolated_app_state, _settings

USER = "loop-profile@example.test"
# sync ``def`` routes a screen asks beside its async ones (run on anyio's worker threads)
SYNC_PATHS = ("/api/auth/me", "/api/config", "/api/status", "/api/runs")
_PACKAGE = os.path.dirname(os.path.abspath(api.__file__))


def _requests(scenario: str, n: int, burst: int) -> list[tuple[str, dict]]:
    """One cold burst of ``scenario``: tickers never asked before (``n`` the sample)."""
    tickers = [f"L{n:02d}{i:02d}" for i in range(burst)]
    if scenario == "chart-read":
        return [("/api/chart-read", {"ticker": t}) for t in tickers]
    if scenario == "lines":
        return [("/api/lines", {"ticker": t, "tf": tf}) for t in tickers for tf in ("5m", "1d")]
    if scenario == "lines-mixed":
        # #1360 follow-up: the lines screen's burst beside the sync ``def`` routes a screen also asks (anyio's
        # worker threads, not this package's pools)
        lines = [("/api/lines", {"ticker": t, "tf": tf}) for t in tickers for tf in ("5m", "1d")]
        return lines + [(p, {}) for p in SYNC_PATHS for _ in range(2)]
    if scenario == "weekly":
        return [("/api/market/weekly", {"symbol": t}) for t in tickers]
    if scenario == "flow-board":
        return [("/api/market/flow-board/kr", {"market": m}) for m in ("kospi", "kosdaq")] * (burst // 2)
    if scenario == "dashboard":
        # the dashboard's first look (cold_burst_profile's first-look), on a fresh set of favorites each time
        favs = ",".join(f"{t}{i}" for t in tickers[:3] for i in range(8))
        board = ",".join(BOARD)
        return [("/api/batch/candles", {"tickers": board, "interval": "1d", "count": 63}),
                ("/api/batch/candles", {"tickers": board, "interval": "5m", "count": 78}),
                ("/api/batch/levels", {"tickers": board}),
                ("/api/batch/candles", {"tickers": favs, "interval": "5m", "count": 78}),
                ("/api/estimates", {"tickers": ",".join(FAVORITES)})]
    raise ValueError(scenario)


async def _heartbeat(stop: asyncio.Event, gaps: list[float], spans: list[tuple[float, float]]) -> None:
    """gc_profile's 2 ms heartbeat, each gap also kept as (start, end) on perf_counter."""
    last = time.perf_counter()
    while not stop.is_set():
        await asyncio.sleep(0.002)
        now = time.perf_counter()
        gaps.append((now - last) * 1000)
        spans.append((last, now))
        last = now


def _sched(tid: int) -> tuple[float, float]:
    """A thread's (ms on a CPU, ms runnable but waiting for one) from Linux schedstat; zeros elsewhere."""
    try:
        with open(f"/proc/self/task/{tid}/schedstat") as f:
            run, wait, _n = f.read().split()
        return int(run) / 1e6, int(wait) / 1e6
    except (OSError, ValueError):
        return 0.0, 0.0


def _site(frame) -> str:
    """desk.loop_lag.site_of: the innermost frame of this package, and the innermost frame under it."""
    first = None
    f = frame
    while f is not None:
        code = f.f_code
        here = f"{os.path.basename(code.co_filename)}:{f.f_lineno} {code.co_name}"
        if os.path.dirname(os.path.abspath(code.co_filename)).startswith(_PACKAGE):
            return here if first is None else f"{here} < {first}"
        first = first or here
        f = f.f_back
    return first or "?"


def _desk_path(frame, depth: int = 3, inner: int = 4) -> str:
    """The call path (innermost first): the ``inner`` innermost frames whatever their module, then up to
    ``depth`` frames of this package."""
    out, mine = [], 0
    f = frame
    while f is not None and mine < depth:
        code = f.f_code
        here = f"{os.path.basename(code.co_filename)}:{f.f_lineno} {code.co_name}"
        if os.path.dirname(os.path.abspath(code.co_filename)).startswith(_PACKAGE):
            out.append(here)
            mine += 1
        elif len(out) < inner:
            out.append(here)
        f = f.f_back
    return " < ".join(out) or "-"


# a thread whose innermost frame is one of these waits outside the GIL (a lock, a sleep, a socket, an idle worker)
_IDLE = {"wait", "sleep", "_worker", "acquire", "select", "recv", "recv_into", "read", "readinto", "get",
         "_wait_for_tstate_lock", "join", "poll", "accept", "_yahoo", "__enter__"}


def _busy(frame) -> bool:
    """Whether a thread runs Python (wants the GIL) rather than waits outside it - a guess from its innermost
    frame's function."""
    return frame.f_code.co_name not in _IDLE


class _Sampler:
    """The loop thread's stack every ``every`` seconds, kept with the time it was read."""

    def __init__(self, tid: int, every: float) -> None:
        self.tid, self.every = tid, every
        self.samples: list[tuple[float, str, str, list[str]]] = []   # (when, loop's place, its path, busy)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="loop-sampler", daemon=True)

    def _run(self) -> None:
        me = threading.get_ident()
        while not self._stop.wait(self.every):
            frames = sys._current_frames()
            frame = frames.get(self.tid)
            if frame is not None:
                busy = [_site(f) for t, f in frames.items() if t not in (me, self.tid) and _busy(f)]
                self.samples.append((time.perf_counter(), _site(frame), _desk_path(frame), busy))
            del frame, frames

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._stop.set()
        self._thread.join()


_THREAD_NUMBER = re.compile(r"(-\d+)?(_\d+)?$")    # a pool thread's numbers: desk-compute_0, ThreadPoolExecutor-2_1


class _Starts:
    """Every ``Thread.start`` while a burst runs: which thread started it (the loop's or another), how long the
    call held its caller, and the new thread's class and name prefix."""

    def __init__(self) -> None:
        self.rows: list[tuple[bool, float, str]] = []    # (on the loop thread, ms, "Class name-prefix")
        self.loop_tid = 0
        self.on = False

    def install(self, stack: ExitStack) -> None:
        original = threading.Thread.start
        me = self

        def start(thread):
            if not me.on:
                return original(thread)
            at = time.perf_counter()
            try:
                return original(thread)
            finally:
                kind = f"{type(thread).__name__} {_THREAD_NUMBER.sub('', thread.name.split(' (')[0])}"
                me.rows.append((threading.get_ident() == me.loop_tid, (time.perf_counter() - at) * 1000, kind))

        stack.enter_context(patch.object(threading.Thread, "start", start))

    def report(self) -> dict:
        by: dict[tuple[bool, str], list[float]] = defaultdict(list)
        for on_loop, ms, kind in self.rows:
            by[(on_loop, kind)].append(ms)
        return {"on_loop": sum(1 for r in self.rows if r[0]),
                "on_loop_ms": round(sum(r[1] for r in self.rows if r[0]), 1),
                "by_kind": [{"loop": k[0], "kind": k[1], "count": len(v), "max_ms": round(max(v), 2),
                             "total_ms": round(sum(v), 1)} for k, v in sorted(by.items(), key=lambda kv: -sum(kv[1]))]}


starts = _Starts()


class _GcSpans:
    """gc.callbacks: each collection's (start, ms)."""

    def __init__(self) -> None:
        self.spans: list[tuple[float, float]] = []
        self._start = 0.0

    def __call__(self, phase: str, _info: dict) -> None:
        if phase == "start":
            self._start = time.perf_counter()
        else:
            self.spans.append((self._start, (time.perf_counter() - self._start) * 1000))


gcs = _GcSpans()


class _Callbacks:
    """Every Handle._run on the loop thread: wall and CPU ms, and what it ran."""

    def __init__(self, slow_ms: float) -> None:
        self.slow_ms = slow_ms
        self.slow: list[tuple[float, float, float, str]] = []     # (start, wall ms, cpu ms, name)
        self.all: list[tuple[float, float, float]] = []           # every callback: (start, wall ms, cpu ms)
        self.on = False

    def install(self, stack: ExitStack) -> None:
        original = asyncio.events.Handle._run
        me = self

        def _run(handle):
            if not me.on:
                return original(handle)
            start, cpu = time.perf_counter(), time.thread_time()
            try:
                return original(handle)
            finally:
                wall = (time.perf_counter() - start) * 1000
                me.all.append((start, wall, (time.thread_time() - cpu) * 1000))
                if wall >= me.slow_ms:
                    me.slow.append((start, wall, (time.thread_time() - cpu) * 1000, _name(handle)))

        stack.enter_context(patch.object(asyncio.events.Handle, "_run", _run))


def _name(handle) -> str:
    cb = handle._callback
    task = getattr(cb, "__self__", None)
    if isinstance(task, asyncio.Task):
        coro = task.get_coro()
        return getattr(coro, "__qualname__", repr(coro))
    return getattr(cb, "__qualname__", repr(cb))


def _attribute(slow: list, samples: list) -> dict:
    """The samples inside each slow callback, each weighted by the time to the next sample (capped)."""
    by_site: dict[str, list[float]] = defaultdict(list)
    paths: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    workers: dict[str, float] = defaultdict(float)
    busy_counts: list[int] = []
    for start, wall, _cpu, _name_ in slow:
        end = start + wall / 1000
        inside = [s for s in samples if start <= s[0] <= end]
        per: dict[str, float] = defaultdict(float)
        for i, (at, site, path, busy) in enumerate(inside):
            nxt = inside[i + 1][0] if i + 1 < len(inside) else end
            ms = min(nxt - at, 0.02) * 1000
            per[site] += ms
            paths[site][path] += ms
            busy_counts.append(len(busy))
            for w in busy:
                workers[w] += ms
        for site, ms in per.items():
            by_site[site].append(ms)
    rows = [{"site": site, "callbacks": len(v), "max_ms": round(max(v), 1), "total_ms": round(sum(v), 1),
             "path": max(paths[site].items(), key=lambda kv: kv[1])[0]}
            for site, v in by_site.items()]
    return {"loop": sorted(rows, key=lambda r: -r["total_ms"]),
            "busy_threads_avg": round(statistics.mean(busy_counts), 1) if busy_counts else 0,
            "busy_threads_max": max(busy_counts, default=0),
            "workers": [{"site": k, "ms": round(v, 1)} for k, v in sorted(workers.items(), key=lambda kv: -kv[1])[:12]]}


async def _run_scenario(client, scenario: str, samples: int, burst: int, slow_ms: float, sample_every: float,
                        callbacks: _Callbacks, gap_ms: float = 20.0, anyio_idle: float | None = None) -> dict:
    loop_max, health, walls, threads = [], [], [], []
    runq: list[float] = []          # the loop thread's run-queue wait in each burst (ms)
    proc_cpu: list[float] = []      # the process's CPU time in each burst (ms)
    native = threading.get_native_id()
    spans: list[tuple[float, float]] = []
    callbacks.slow.clear()
    callbacks.all.clear()
    starts.rows.clear()
    starts.loop_tid = threading.get_ident()
    gcs.spans.clear()
    gc.callbacks.append(gcs)
    with _Sampler(threading.get_ident(), sample_every) as sampler:
        for n in range(samples):
            reqs = _requests(scenario, n, burst)
            gaps: list[float] = []
            stop = asyncio.Event()
            beat = asyncio.ensure_future(_heartbeat(stop, gaps, spans))
            await asyncio.sleep(0.01)
            if anyio_idle is not None:
                await asyncio.sleep(anyio_idle)     # anyio's idle workers expire (a screen opened after a pause)
            callbacks.on = starts.on = True
            sched0, cpu0 = _sched(native), time.process_time()
            start = time.perf_counter()

            async def get(path: str, params: dict) -> None:
                got = await client.get(path, params=params)
                if got.status_code >= 500 and scenario not in ("weekly", "flow-board"):
                    got.raise_for_status()

            async def ping() -> float:
                await asyncio.sleep(0.05)
                at = time.perf_counter()
                (await client.get("/api/health")).raise_for_status()
                return (time.perf_counter() - at) * 1000

            *_, health_ms = await asyncio.gather(*(get(p, q) for p, q in reqs), ping())
            walls.append((time.perf_counter() - start) * 1000)
            runq.append(_sched(native)[1] - sched0[1])
            proc_cpu.append((time.process_time() - cpu0) * 1000)
            callbacks.on = starts.on = False
            stop.set()
            await beat
            loop_max.append(max(gaps))
            health.append(health_ms)
            threads.append(threading.active_count())
        gc.callbacks.remove(gcs)
        slow = list(callbacks.slow)
        rows = _attribute(slow, list(sampler.samples))
        long_gaps = [(a, (b - a) * 1000, 0.0, "gap") for a, b in spans if (b - a) * 1000 >= gap_ms]
        gap_rows = _attribute(long_gaps, list(sampler.samples))
        worst = []
        for a, ms, _c, _n in sorted(long_gaps, key=lambda g: -g[1])[:5]:
            b = a + ms / 1000
            seq = []
            for at, site, _p, busy in sampler.samples:
                if a <= at <= b:
                    seq.append(f"{(at - a) * 1000:.0f}ms {site} | busy {len(busy)}: {'; '.join(sorted(set(busy))[:4])}")
            cb = [(round((st - a) * 1000), round(w, 1), round(c, 1)) for st, w, c in callbacks.all if a <= st <= b and w >= 1]
            worst.append({"gap_ms": round(ms, 1), "loop_samples": seq, "callbacks_over_1ms": cb,
                          "gc_ms": round(sum(d for st, d in gcs.spans if a <= st <= b), 1)})
        cbs = sorted(callbacks.all)
        in_cb = []
        for a, b in spans:
            if (b - a) * 1000 < gap_ms:
                continue
            inside = [(w, c) for st, w, c in cbs if a <= st <= b]
            in_cb.append(((b - a) * 1000, sum(w for w, _ in inside), sum(c for _, c in inside), len(inside)))
    by_name: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for _start, wall, cpu, name in slow:
        by_name[name].append((wall, cpu))
    return {
        "loop_max_gap_ms": {"p50": round(statistics.median(loop_max), 1), "max": round(max(loop_max), 1),
                            "per_sample": [round(v) for v in loop_max]},
        "threads_after_sample": threads,
        "switch_ms_in_burst": round(sys.getswitchinterval() * 1000, 3),   # as the lifespan left it
        "thread_starts": starts.report(),
        "loop_runqueue_ms": {"p50": round(statistics.median(runq), 1), "max": round(max(runq), 1)},
        "process_cpu_ms": {"p50": round(statistics.median(proc_cpu)), "max": round(max(proc_cpu))},
        "health_ms": {"p50": round(statistics.median(health)), "max": round(max(health))},
        "burst_wall_ms": {"p50": round(statistics.median(walls)), "p95": round(sorted(walls)[int(0.95 * (len(walls) - 1))]),
                          "max": round(max(walls))},
        "slow_callbacks": {"count": len(slow), "max_ms": round(max((w for _s, w, _c, _n in slow), default=0), 1),
                           "total_ms": round(sum(w for _s, w, _c, _n in slow), 1),
                           "cpu_share": round(sum(c for *_x, c, _n in slow) / max(1e-9, sum(w for _s, w, _c, _n in slow)), 2)},
        "slow_by_callback": sorted(({"callback": k, "count": len(v), "max_ms": round(max(w for w, _ in v), 1),
                                     "total_ms": round(sum(w for w, _ in v), 1),
                                     "cpu_ms": round(sum(c for _, c in v), 1)} for k, v in by_name.items()),
                                   key=lambda r: -r["total_ms"])[:10],
        "gaps_over": {"ms": gap_ms, "count": len(in_cb),
                      "gap_ms": round(sum(g for g, *_ in in_cb), 1),
                      "in_callbacks_ms": round(sum(w for _, w, _c, _n in in_cb), 1),
                      "callbacks_cpu_ms": round(sum(c for *_x, c, _n in in_cb), 1),
                      "callbacks": sum(n for *_x, n in in_cb)},
        "gap_functions": gap_rows["loop"][:12],
        "worst_gaps": worst,
        "gap_busy_threads": {"avg": gap_rows["busy_threads_avg"], "max": gap_rows["busy_threads_max"]},
        "gap_worker_functions": gap_rows["workers"],
        "functions": rows["loop"][:15],
        "busy_threads_in_slow": {"avg": rows["busy_threads_avg"], "max": rows["busy_threads_max"]},
        "worker_functions_in_slow": rows["workers"],
    }


async def profile(scenarios: list[str], samples: int = 20, burst: int = 8, origin_ms: float = 170.0,
                  slow_ms: float = 20.0, sample_ms: float = 1.0, default_workers: int = 20,
                  anyio_idle: float | None = None, screen_switch_ms: float | None = None,
                  anyio_ahead: bool = True) -> dict:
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
    callbacks = _Callbacks(slow_ms)
    report: dict = {"python": platform.python_version(), "switch_ms": sys.getswitchinterval() * 1000,
                    "default_workers": default_workers, "samples": samples, "burst": burst,
                    "origin_ms": origin_ms, "slow_ms": slow_ms, "sample_ms": sample_ms, "anyio_idle": anyio_idle,
                    "anyio_ahead": anyio_ahead, "scenarios": {}}
    with ExitStack() as patches:
        patches.enter_context(_block_network())
        patches.enter_context(_isolated_app_state())
        patches.enter_context(patch.object(sessions, "session", _regular))
        patches.enter_context(patch.object(estimate, "_yahoo_rows", origin.yahoo_closes))
        patches.enter_context(patch.object(estimate, "_clock", clock))
        if hasattr(api, "FREEZE_PRELOAD_RUNS"):
            patches.enter_context(patch.object(api, "FREEZE_PRELOAD", api.FREEZE_PRELOAD + api.FREEZE_PRELOAD_RUNS))
        callbacks.install(patches)
        starts.install(patches)
        if screen_switch_ms is not None:
            # the interval the lifespan sets for a screen role (this app's api) instead of desk.api's: 5 reproduces
            # CPython's default, the state before #1380
            patches.enter_context(patch.object(api, "SCREEN_SWITCH_SEC", screen_switch_ms / 1000))
        if anyio_idle is not None:
            # anyio prunes a worker idle this long when the next one is handed out (anyio's own 10 s otherwise):
            # each sample's burst then meets the cold anyio pool a screen opened after a pause meets
            from anyio._backends._asyncio import WorkerThread
            patches.enter_context(patch.object(WorkerThread, "MAX_IDLE_TIME", anyio_idle / 2))
        if not anyio_ahead and hasattr(api, "_anyio_workers_ahead"):
            # #1381's state before: no anyio worker started ahead or kept, whatever the role
            ahead = api._anyio_workers_ahead
            patches.enter_context(patch.object(api, "_anyio_workers_ahead", lambda _screens: ahead(False)))
        temp = patches.enter_context(TemporaryDirectory(prefix="desk-loop-profile-"))
        settings = _settings(Path(temp) / "desk.db")
        app = api.create_app(settings, prices=source, estimator=estimator,
                             weekly=weekly_map.Maps(candles=origin.yahoo_candles, clock=clock))
        password = secrets.token_urlsafe(24)
        stack = AsyncExitStack()
        try:
            await stack.enter_async_context(app.router.lifespan_context(app))
            report["freeze_count"] = gc.get_freeze_count()
            shared_cache.use(None, None)
            engine = db.make_engine(settings.database_url)
            try:
                Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(USER, password)
            finally:
                engine.dispose()
            client = await stack.enter_async_context(httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://bench.test", trust_env=False, timeout=60))
            (await client.post("/api/auth/login", json={"username": USER, "password": password})).raise_for_status()
            for path, params in {p: q for s in scenarios for p, q in _requests(s, 99, 2)}.items():
                await client.get(path, params=params)          # first use of each route
            for scenario in scenarios:
                report["scenarios"][scenario] = await _run_scenario(
                    client, scenario, samples, burst, slow_ms, sample_ms / 1000, callbacks, anyio_idle=anyio_idle)
            report["heap"] = _heap()
            report["heap_owners"] = _owners(app, source)
        finally:
            for task in [*source._inflight.values(), *source._queued]:
                task.cancel()
            await stack.aclose()
            await binance.aclose()
            await hl.aclose()
            gc.unfreeze()
    return report


def _heap() -> dict:
    """What the GC tracks after the bursts (the frozen startup heap aside): its count, a full collection's
    time and the commonest types."""
    objs = gc.get_objects()
    types = Counter(type(o).__name__ for o in objs)
    start = time.perf_counter()
    gc.collect()
    took = (time.perf_counter() - start) * 1000
    del objs
    return {"tracked": sum(types.values()), "collect_ms": round(took, 1), "types": types.most_common(12)}


def _owners(app, source) -> list:
    """GC-tracked objects (outside the frozen heap) reachable from each route's closure variables and from
    the price source's attributes: who keeps the post-startup heap."""
    tracked = {id(o) for o in gc.get_objects()}
    roots = {}
    for r in app.routes:
        ep = getattr(r, "endpoint", None)
        if ep is None or not getattr(ep, "__closure__", None):
            continue
        for name, val in getclosurevars(ep).nonlocals.items():
            if isinstance(val, (dict, list, set)):
                roots.setdefault(f"api.{name}", val)
    for name, val in vars(source).items():
        if isinstance(val, (dict, list, set)) or hasattr(val, "_data"):
            roots[f"PriceSource.{name}"] = getattr(val, "_data", val)
    out = []
    for name, root in roots.items():
        seen, stack, n = set(), [root], 0
        while stack and n < 500_000:
            o = stack.pop()
            if id(o) in seen:
                continue
            seen.add(id(o))
            if id(o) in tracked:
                n += 1
            if isinstance(o, (dict, list, tuple, set, frozenset)) or type(o).__name__ in ("deque", "OrderedDict"):
                stack.extend(gc.get_referents(o))
        out.append((name, n))
    return sorted(out, key=lambda kv: -kv[1])[:15]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scenario", nargs="*", default=["chart-read", "dashboard", "lines", "weekly", "flow-board"])
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--burst", type=int, default=8)
    parser.add_argument("--origin-ms", type=float, default=170.0)
    parser.add_argument("--slow-ms", type=float, default=20.0, help="a callback this long is reported")
    parser.add_argument("--sample-ms", type=float, default=1.0, help="the loop thread's stack every this long")
    parser.add_argument("--default-workers", type=int, default=20)
    parser.add_argument("--anyio-idle", type=float, default=None,
                        help="sleep this many seconds before each burst, with anyio's idle-worker expiry at half of it")
    parser.add_argument("--screen-switch-ms", type=float, default=None,
                        help="the GIL switch interval the lifespan sets while serving (default desk.api.SCREEN_SWITCH_SEC)")
    parser.add_argument("--switch-ms", type=float, default=None,
                        help="sys.setswitchinterval for this run (role api: the lifespan sets desk.api.SCREEN_SWITCH_SEC while serving)")
    parser.add_argument("--no-anyio-ahead", action="store_true",
                        help="no anyio worker started ahead or kept while serving (#1381's state before)")
    args = parser.parse_args()
    if args.switch_ms is not None:
        sys.setswitchinterval(args.switch_ms / 1000)
    print(json.dumps(asyncio.run(profile(args.scenario, args.samples, args.burst, args.origin_ms, args.slow_ms,
                                         args.sample_ms, args.default_workers, args.anyio_idle,
                                         args.screen_switch_ms, not args.no_anyio_ahead)), indent=2))


if __name__ == "__main__":
    main()
