"""#874 the app's own thread pools, one per kind of blocking work, so one kind waiting cannot hold up another.

asyncio's default executor (``asyncio.to_thread``: 20 threads at 16 CPUs) is what every page's small blocking
work runs on - DB reads, parsing, the levels' maths. In the dashboard's first-look burst the price sources'
blocking reads (Yahoo ~0.2-1 s each, dozens at once) took its threads and every other page queued behind them
(#858 gated the batch to keep them a few). Each kind now has its own fixed pool:

- ``SOURCE``: desk.prices' blocking reads (Yahoo's bars and quotes). Waiting on the network, not the CPU: what
  bounds it is how many reads Yahoo takes at once. The quote board's daily closes (desk.estimate) stay on the
  default executor: here they queued behind the burst's bars (the board's cold p95 0.92 -> 1.07 s, measured as
  below), there they are a few at a time (desk.api BOARD_PARALLEL) and the bars no longer crowd them.
- ``COMPUTE``: CPU work big enough to stall the event loop (a long chart's indicators, the lines screen's channels
  and trendlines - #1380, the watchboard's rows - #1306). One thread: under the GIL more would not run it faster, and two
  computing at once keep the GIL among themselves (with the sources' parsing) and starve the loop (#1380).
- ``PREWARM``: desk.prewarm's passes (#864) - a slow pass never takes the pages' threads.
- ``ADMISSION``: each request's policy and session checks (#858) - never behind a source read.
- ``WEEKLY``: desk.weekly_map's cold weekly bars for its few targets (#1306), side by side - a pool made once
  instead of one per call, and outside SOURCE so ten years of weekly bars never take the screens' bar reads'
  threads (SOURCE's 14 was measured without them). Its reads still hold YAHOO permits.

``run`` is ``asyncio.to_thread`` on one of them (the caller's context goes along, as to_thread's does).

``YAHOO`` bounds the Yahoo reads under way, whichever pool (or the default executor) runs them: the screens'
burst paths and the prewarm's (desk.prices, desk.estimate's daily closes, day_sectors, halving, the portfolio's
FX, kis_stream's exchange lookup). A few reads off those paths are not under it (positioning, the paper desk's
FX, earnings, related, the runner's levels). A read holds one permit (``yahoo_slot`` / ``yahoo``) for its own
work - the HTTP, its parse and a #861 retry's short wait - never while it waits on another lock. Nothing here may
import the app: every module that blocks imports this one.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import math
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any

import anyio.to_thread

# #874 the burst's bar reads: the batch bars (desk.api BATCH_PARALLEL_CANDLES, 12), the levels' two a ticker
# (BATCH_PARALLEL 4) and REFRESH_PARALLEL background reads. 14 = YAHOO_AT_ONCE less the quote board's daily closes
# (desk.api BOARD_PARALLEL, 6, on the default executor): with SOURCE full the board still finds its permits. With
# 20 the bars and the levels took all 20 and the board's cold p95 went 0.92 -> 1.07 s. Measured with
# tests/cold_burst_profile.py (170 ms origins, 20 samples a state, p95 cold / 150 s on - batch paths' slowest; the
# board): the dashboard's first look 0.93 / 0.74 s; 0.93 / 0.74 s (before #874: 1.11 / 1.08; 0.92 / 0.73), the
# 24-ticker stress bundle 1.13 / 1.14 s; 0.97 / 0.78 s (before: 1.66 / 1.66; 0.94 / 0.75). Yahoo reads at once,
# most: 20 and 18 (before: 20 and 14).
SOURCE_WORKERS = 14
# #1380 one: with two the lines screen's burst still left the event loop 40-50 ms gaps now and then (the two
# threads, and the sources' parsing, handing the GIL round while the loop waited for it). tests/loop_profile.py
# --scenario lines --samples 20 --slow-ms 5 (170 ms origins, 1 ms switch interval, 12 runs before / 17 after): a
# burst's longest gap p50 21 -> 18 ms, p90 28 -> 24 ms, bursts over 30 ms 12 / 240 -> 3 / 340; wall and CPU the
# same. A job queued behind a burst's lines waits about as long as with two (measured: 152-165 ms with one, 219-228
# with two, a 35 ms job behind 24 lines jobs); a short job right behind one long job now waits for it to finish.
COMPUTE_WORKERS = 1
PREWARM_WORKERS = 4      # #864
ADMISSION_WORKERS = 4    # #858
WEEKLY_WORKERS = 5       # #1306 desk.weekly_map.TARGETS

SOURCE = ThreadPoolExecutor(max_workers=SOURCE_WORKERS, thread_name_prefix="desk-source")
COMPUTE = ThreadPoolExecutor(max_workers=COMPUTE_WORKERS, thread_name_prefix="desk-compute")
PREWARM = ThreadPoolExecutor(max_workers=PREWARM_WORKERS, thread_name_prefix="desk-prewarm")
ADMISSION = ThreadPoolExecutor(max_workers=ADMISSION_WORKERS, thread_name_prefix="desk-admission")
WEEKLY = ThreadPoolExecutor(max_workers=WEEKLY_WORKERS, thread_name_prefix="desk-weekly")


# #1360 a pool adds a thread on submit while none of its threads is idle, until max_workers: on the event loop
# (asyncio.to_thread, run) Thread.start() then waits for the new thread to get the GIL and start - 26-53 ms at a
# time in a screen burst while other threads compute, again and again after each start until the pools are full.
# The screens' pools are filled at startup instead (desk.api's lifespan, before the GC freeze).
PRESTART_WAIT_SEC = 5.0


def prestart(pool: ThreadPoolExecutor, wait: float = PRESTART_WAIT_SEC) -> int:
    """Start all of ``pool``'s ``max_workers`` threads now; the number it has after. Called off the event loop.

    Each submit holds a thread on a closed gate, so the next finds none idle and starts one (Thread.start
    returns once the thread runs: started, not just asked for). The pool's idle count can run ahead of its idle
    threads (a thread counts itself idle each time it finds the queue empty), so a submit may start none:
    submitted until the pool is full, each held at most ``wait`` (the gate opens as soon as it is). A pool shut
    down (a process on its way out) is left as it is."""
    gate = threading.Event()
    limit = pool._max_workers
    try:
        for _ in range(limit * 4 + 64):    # bounded: a pool that will not grow (shut down) stops the loop
            if len(pool._threads) >= limit:
                break
            pool.submit(gate.wait, wait)
    except RuntimeError:                   # shut down: submit refuses
        pass
    finally:
        gate.set()
    return len(pool._threads)


# #1381 a sync ``def`` route (or dependency) runs on anyio's worker threads, not on the pools above. anyio starts one
# on the event loop whenever none is idle, and lets go of a worker idle ``MAX_IDLE_TIME`` (10 s) the next time it
# hands one out: a screen opened after a pause started 3-4 on the loop each burst (tests/loop_profile.py lines-mixed,
# 66-75 starts in 20 bursts, ~1.4 ms each, 5.7 at most). A screen process starts them at startup instead - as many
# as anyio's default limiter lets run at once, so a burst never finds none idle - and keeps them while it serves.
# That holds for calls on the default limiter (Starlette's run_in_threadpool): a call on a limiter of its own (a sync
# ``yield`` dependency's exit, abandon_on_cancel) can still find none idle in a full burst - the desk has none.


@contextmanager
def anyio_workers_kept() -> Iterator[bool]:
    """Inside: anyio lets go of no idle worker (its asyncio backend's ``WorkerThread.MAX_IDLE_TIME``, anyio 4's
    private layout); the previous value back on the way out. Yields whether it could: False when that layout is
    gone (a newer anyio) - workers then expire as before, nothing fails."""
    try:
        from anyio._backends._asyncio import WorkerThread
        before = WorkerThread.MAX_IDLE_TIME
    except (ImportError, AttributeError):
        yield False
        return
    WorkerThread.MAX_IDLE_TIME = math.inf
    try:
        yield True
    finally:
        WorkerThread.MAX_IDLE_TIME = before


async def prestart_anyio(count: int | None = None, wait: float = PRESTART_WAIT_SEC) -> int:
    """Start ``count`` of anyio's worker threads for this event loop now (None: as many as its default limiter lets
    run at once); the number of workers that held a call. Called on the loop before it serves (anyio starts its
    workers on the loop - here, while no request waits).

    ``count`` calls at once, each held on a closed gate, so none finds an idle worker and each starts one; the gate
    opens once all are held (or after ``wait``: a limiter with fewer free tokens)."""
    loop = asyncio.get_running_loop()
    if count is None:
        count = int(anyio.to_thread.current_default_thread_limiter().total_tokens)
    gate = threading.Event()
    held: set[int] = set()
    lock = threading.Lock()

    def hold() -> None:
        with lock:
            held.add(threading.get_ident())
        gate.wait(wait)

    calls = [asyncio.ensure_future(anyio.to_thread.run_sync(hold)) for _ in range(count)]
    deadline = loop.time() + wait
    try:
        while len(held) < count and loop.time() < deadline:
            await asyncio.sleep(0.005)
    finally:
        gate.set()
        await asyncio.gather(*calls, return_exceptions=True)
    return len(held)


async def run(pool: ThreadPoolExecutor, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    """``asyncio.to_thread`` on ``pool``: ``fn(*args, **kwargs)`` in one of its threads, in a copy of the
    caller's context."""
    ctx = contextvars.copy_context()
    return await asyncio.get_running_loop().run_in_executor(pool, functools.partial(ctx.run, fn, *args, **kwargs))


# #874 review: Yahoo reads under way at once in the process. Before #874 the default executor (20 threads at the
# server's 16 CPUs) ran the screens' Yahoo reads and so bounded them at 20 (the profile above saw 20 on the first
# look); with SOURCE beside it (the quote board's daily closes, the estimated bars' and the prewarm's reads still
# on other threads) up to ~34 could be. The same 20 again - more at once is what Yahoo answers with empty bars
# (#391 / #861)
YAHOO_AT_ONCE = 20
YAHOO = threading.BoundedSemaphore(YAHOO_AT_ONCE)
_holding = threading.local()


@contextmanager
def yahoo_slot() -> Iterator[None]:
    """One of YAHOO's permits for this thread's Yahoo read; a read inside another (desk.prices' daily bars and
    their hourly fix-up) takes no second one - nested permits could take them all and wait on each other."""
    if getattr(_holding, "depth", 0):
        _holding.depth += 1
        try:
            yield
        finally:
            _holding.depth -= 1
        return
    with YAHOO:
        _holding.depth = 1
        try:
            yield
        finally:
            _holding.depth = 0


def yahoo(fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    """``fn(*args, **kwargs)`` holding a Yahoo permit (for a thread: ``run(SOURCE, yahoo, read, ...)``)."""
    with yahoo_slot():
        return fn(*args, **kwargs)
