"""#689 demand-driven collection: which shared values the api's screens read, for the collector to keep fresh.

The api answers screens from Redis when the collector has the value; the collector fetches only what a screen
read lately, so with no screen open neither of them calls Toss or KIS.

- **api** (``want``): every read of a demand-collected value (a quote past the KIS tick and the memory cache,
  the futures quote card) made for a screen marks its (namespace, key) - on every read, not only on a miss:
  while the collector keeps a value fresh the api never misses, and a "want on miss" would stop the collection
  it relies on. Only reads inside an HTTP request mark (``ScreenReads`` sets ``SCREEN`` per request): the api's
  own background reads (prewarm's playbooks every few minutes) must not keep the collector calling with no
  screen open. #1230 and only the owner's requests (desk.view): another account's reads go to a source of its
  own and mark nothing. ``flush`` (the ``demand_wants`` job, every few seconds) writes the keys read in the last
  ``KEEP_SEC`` as one sealed value under one name (``td:want:<HMAC>``, desk.shared_cache): the name carries no
  ticker (its length, and the ``quote`` keys' count, still tell roughly how many - docs/security.md §5.2).
  When the wanted set becomes empty, write that once. After a failure or shutdown the old value runs out in ``WANT_TTL``.
- **collector** (``serve``, the ``demand`` job): reads that value and calls a handler per namespace for each key
  due (``EVERY``), two at a time, each within ``HANDLER_SEC``, a pass starting none after ``PASS_SEC``. A handler fetches from the source without
  reading the shared tier (it would read its own value back) and writes the value for the api. A namespace
  with a batch handler (#994: ``quote``, one Toss call for every ticker) has all its due keys in one call per
  pass instead, under the same limits as one key's, which answers the keys that failed. The collector
  keeps no wanted set of its own - a restart picks up where Redis is.
- Off unless the process is the api with Redis on (or the collector, for ``serve``): one process (``all``) or no
  Redis answers as before, from its own fetches.

Only market data goes through here: tickers (quotes, #999 off-hours estimates, KRX 1-minute bars ``krx_1m``),
futures keys and the USD/KRW rate (``fx``), no user, session or holdings figures
(docs/security.md §5.2).
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Awaitable, Callable, Hashable
from contextvars import ContextVar
from typing import TypeVar

from . import shared_cache, view

log = logging.getLogger(__name__)

WANT_NS = "want"
WANT_KEY = "v1"
WANT_TTL = 20.0            # the wanted set runs out this soon after the api stops writing it
KEEP_SEC = 30.0            # a key read within this long is still wanted (a 15 s screen poll, twice)
FLUSH_EVERY = 10.0         # the api rewrites an unchanged wanted set this often (inside WANT_TTL)
MAX_KEYS = 80              # as desk.broker.kis_stream's subscription cap - past it, a key is not collected
MAX_KEY_CHARS = 40
# a key's collection period per namespace. #999 "estimate" (desk.estimate.collect): 9 s on the 5 s serve
# loop lands every ~10 s (10 would wait for the third pass, ~15 s)
EVERY = {"quote": 10.0, "futures_quote": 15.0, "estimate": 9.0, "fx": 30.0, "krx_1m": 30.0}
# #999 a stream's 50 off-hours tickers leave room for the quotes; #689 one account opening many KRX
# minute charts can't crowd the owner's quotes out (a chart is open on one ticker at a time)
NS_MAX = {"estimate": MAX_KEYS // 2, "krx_1m": 10}
PARALLEL = 2               # handlers running at once in a pass (a batch handler's call takes one place)
PASS_SEC = 10.0            # a pass stops starting handlers after this long
HANDLER_SEC = 20.0         # one fetch past this is a failure (a slow KIS page run must not hold the next pass)
BACKOFF_MAX_SEC = 60.0     # a key that failed waits twice as long each time, up to this

Handler = Callable[[str], Awaitable[None]]
# #994 a namespace's due keys in one call -> the keys that failed (raising, or past HANDLER_SEC: all of them)
Batch = Callable[[list[str]], Awaitable[set[str]]]

# True inside an HTTP request (ScreenReads): only a screen's reads are wanted
SCREEN: ContextVar[bool] = ContextVar("desk_demand_screen", default=False)
_PASS_READS: ContextVar[dict[Hashable, asyncio.Future] | None] = ContextVar("desk_demand_pass_reads", default=None)
_READ_DEADLINE: ContextVar[float | None] = ContextVar("desk_demand_read_deadline", default=None)
_T = TypeVar("_T")

_lock = threading.Lock()
_role = ""
_seen: dict[tuple[str, str], float] = {}           # api: (namespace, key) -> monotonic time it was last read
_sent: tuple[frozenset, float] = (frozenset(), 0.0)  # api: what the last flush wrote, and when
_due: dict[tuple[str, str], float] = {}            # collector: key -> monotonic time it is next due
_fails: dict[tuple[str, str], int] = {}
_stats = {"flushes": 0, "dropped": 0, "served": 0, "failed": 0}


def configure(role: str) -> None:
    """``role``: desk.roles' role of this process (api / collector / analyst / all)."""
    global _role, _sent
    with _lock:
        _role = role
        _sent = (frozenset(), 0.0)
        _seen.clear()
        _due.clear()
        _fails.clear()
        for k in _stats:
            _stats[k] = 0


def enabled() -> bool:
    """The api marks and accepts demand-collected values (older than its own fetches would be)."""
    return _role == "api" and shared_cache.enabled()


def serving() -> bool:
    return _role == "collector" and shared_cache.enabled()


def want(namespace: str, key: str) -> None:
    """Mark ``key`` of ``namespace`` as read now (no I/O - the ``demand_wants`` job writes the set). #1230 never for
    a request that is not the owner's (desk.view): which keys the collector keeps, and how fast an api read of them
    answers, would tell another account what it read - and its marks would crowd the owner's out of MAX_KEYS."""
    if (not enabled() or not SCREEN.get() or view.guest() or namespace not in EVERY or not isinstance(key, str)
            or not 0 < len(key) <= MAX_KEY_CHARS):
        return
    with _lock:
        if (namespace, key) not in _seen and (len(_seen) >= MAX_KEYS or (
                namespace in NS_MAX and sum(1 for ns, _ in _seen if ns == namespace) >= NS_MAX[namespace])):
            _stats["dropped"] += 1
            return
        _seen[(namespace, key)] = time.monotonic()


def _current(now: float) -> dict[str, list[str]]:
    with _lock:
        for k in [k for k, at in _seen.items() if now - at > KEEP_SEC]:
            del _seen[k]
        out: dict[str, list[str]] = {}
        for ns, key in sorted(_seen):
            out.setdefault(ns, []).append(key)
        return out


async def flush() -> None:
    """api: write the keys read lately - when the set changed, or FLUSH_EVERY after the last write."""
    global _sent
    if not enabled():
        return
    now = time.monotonic()
    wanted = _current(now)
    keys = frozenset((ns, k) for ns, ks in wanted.items() for k in ks)
    if keys == _sent[0] and (not keys or now - _sent[1] < FLUSH_EVERY):
        return
    if not await shared_cache.aput(WANT_NS, WANT_KEY, wanted, WANT_TTL):
        return                                     # not written (down, late, too big): again on the next flush
    _sent = (keys, now)
    _stats["flushes"] += 1


def _valid(value: object) -> dict[str, list[str]]:
    if not isinstance(value, dict):
        return {}
    out: dict[str, list[str]] = {}
    total = 0
    unsupported = 0
    for ns, keys in value.items():
        # Adding a namespace to the wanted set must not stop older readers of that set.
        if ns not in EVERY:
            unsupported += 1
            continue
        if not isinstance(keys, list):
            return {}
        total += len(keys)
        if total > MAX_KEYS or any(not isinstance(k, str) or not 0 < len(k) <= MAX_KEY_CHARS for k in keys):
            return {}
        out[ns] = list(dict.fromkeys(keys))
    if unsupported:
        log.info("demand: skipped %d unsupported namespaces", unsupported)
    return out


async def read() -> dict[str, list[str]]:
    """collector: the wanted keys in supported namespaces. Malformed supported entries invalidate the set."""
    wanted, _ = await _read_lease()
    return wanted


async def _read_lease() -> tuple[dict[str, list[str]], float]:
    hit = await shared_cache.aget(WANT_NS, WANT_KEY)
    return (_valid(hit[0]), hit[2]) if hit else ({}, 0.0)


def in_pass() -> bool:
    return _PASS_READS.get() is not None


async def once_per_pass(key: Hashable, fetch: Callable[[], Awaitable[_T]]) -> _T:
    """Share one origin read, including its failure, through the end of the current collector pass."""
    reads = _PASS_READS.get()
    if reads is None:
        return await fetch()

    async def bounded() -> _T:
        # Shield individual waiters, but stop their common request at the same lease deadline.
        async with asyncio.timeout_at(_READ_DEADLINE.get()):
            return await fetch()

    if key not in reads:
        reads[key] = asyncio.create_task(bounded())
    return await asyncio.shield(reads[key])


def _settle(ns: str, key: str, ok: bool, *, started: float, whole: bool) -> None:
    """#994 a batch call's key ended. Under ``_lock``. Served: due again a period after its pass ``started``
    (not after the call ended - a 4 s pass must not stretch a 10 s period to 14). Failed: backed off as one
    key's failure is - but ``whole`` (the call failed as a whole: one brief fault fails every key in it) the
    first time waits one period only (inside desk.prices.DEMAND_TTL_SEC: the shared value outlives the next
    try); from the second on, as a key's."""
    if ok:
        _fails.pop((ns, key), None)
        _due[(ns, key)] = started + EVERY[ns]
        _stats["served"] += 1
        return
    n = _fails[(ns, key)] = _fails.get((ns, key), 0) + 1
    wait = EVERY[ns] if whole and n == 1 else min(BACKOFF_MAX_SEC, EVERY[ns] * 2 ** n)
    _due[(ns, key)] = time.monotonic() + wait
    _stats["failed"] += 1


async def serve(handlers: dict[str, Handler], *, batch: dict[str, Batch] | None = None) -> int:
    """collector: one pass - every wanted key due calls its namespace's handler; a namespace in ``batch`` (#994)
    has its due keys in one call of its batch handler instead (its own handler, if any, is not called).
    Returns the keys served."""
    if not serving():
        return 0
    batch = batch or {}
    loop = asyncio.get_running_loop()
    lease_read_at = loop.time()
    wanted, lease_left = await _read_lease()
    # Use the TTL observed by this pass. Starting at the Redis read is conservative across round trips.
    estimate_deadline = lease_read_at + lease_left
    now = time.monotonic()
    with _lock:
        live = {(ns, k) for ns, ks in wanted.items() for k in ks}
        for k in [k for k in _due if k not in live]:       # no longer wanted: forget its timing
            _due.pop(k, None)
            _fails.pop(k, None)
        due = sorted((k for k in live if (k[0] in handlers or k[0] in batch) and _due.get(k, 0.0) <= now),
                     key=lambda k: _due.get(k, 0.0))
    if not due:
        return 0
    started = time.monotonic()
    gate = asyncio.Semaphore(PARALLEL)
    served = 0

    async def one(ns: str, key: str) -> None:
        nonlocal served
        async with gate:
            if time.monotonic() - started > PASS_SEC:
                return                                     # the next pass takes it (still due)
            deadline = estimate_deadline if ns == "estimate" else None
            if deadline is not None and loop.time() >= deadline:
                return
            token = _READ_DEADLINE.set(deadline)
            try:
                async with asyncio.timeout_at(deadline):
                    await asyncio.wait_for(handlers[ns](key), HANDLER_SEC)
            except Exception as exc:  # noqa: BLE001 - one key failing leaves the others; the api falls back
                if deadline is not None and loop.time() >= deadline:
                    return                                 # expired demand is not a failure of the source
                with _lock:
                    n = _fails[(ns, key)] = _fails.get((ns, key), 0) + 1
                    _due[(ns, key)] = time.monotonic() + min(BACKOFF_MAX_SEC, EVERY[ns] * 2 ** n)
                    _stats["failed"] += 1
                log.info("demand: %s fetch failed: %s", ns, type(exc).__name__)
                return
            finally:
                _READ_DEADLINE.reset(token)
            with _lock:
                _fails.pop((ns, key), None)
                # #999 the period runs from the pass's start, not this fetch's end: a key served late in a long
                # pass is due with the others on the pass EVERY later, not one serve loop after that
                _due[(ns, key)] = started + EVERY[ns]
                _stats["served"] += 1
            served += 1

    async def group(ns: str, keys: list[str]) -> None:
        nonlocal served
        async with gate:                                   # one place of the gate for the whole call
            if time.monotonic() - started > PASS_SEC:
                return
            why, whole = "", False
            try:
                failed = set(await asyncio.wait_for(batch[ns](list(keys)), HANDLER_SEC) or ()) & set(keys)
            except Exception as exc:  # noqa: BLE001 - the call failing (or too slow) fails every key in it
                failed, why, whole = set(keys), f": {type(exc).__name__}", True
            with _lock:
                for key in keys:
                    _settle(ns, key, key not in failed, started=started, whole=whole)
            if failed:
                # counts only, no key (as one key's failure above)
                log.info("demand: %s fetch failed for %d of %d keys%s", ns, len(failed), len(keys), why)
            served += len(keys) - len(failed)

    keys_of: dict[str, list[str]] = {}
    for ns, key in due:
        if ns in batch:
            keys_of.setdefault(ns, []).append(key)
    # the batch calls first: the largest share of the pass, each in the first places of the gate
    reads: dict[Hashable, asyncio.Future] = {}
    token = _PASS_READS.set(reads)
    try:
        await asyncio.gather(*(group(ns, keys) for ns, keys in keys_of.items()),
                             *(one(ns, key) for ns, key in due if ns not in batch))
    finally:
        _PASS_READS.reset(token)
        for task in reads.values():
            if not task.done():
                task.cancel()
        if reads:
            await asyncio.gather(*reads.values(), return_exceptions=True)
    return served


def stats() -> dict:
    """For /api/status: counts only, no keys."""
    with _lock:
        return {"role": _role, "on": enabled() or serving(), "wanted": len(_seen), "collecting": len(_due), **_stats}


class ScreenReads:
    """ASGI middleware: an HTTP request's reads (and the tasks it starts) mark what they read; background jobs'
    do not. Each request runs in its own task, so the flag ends with it."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http":
            SCREEN.set(True)
        await self.app(scope, receive, send)
