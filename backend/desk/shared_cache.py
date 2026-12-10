"""#689 A shared tier (Redis) behind some in-process caches - one value for the api, collector and analyst
processes (#688) instead of one fetch per process.

Redis is optional. With no ``DESK_REDIS_SENTINELS`` (or ``DESK_REDIS_URL``) nothing here talks to a server
and every cache stays the in-memory one it was. When Redis does not answer (timeout, refused, failover in
progress) the tier is skipped for ``DOWN_SEC`` and the caller goes on with its memory cache and its own
fetch - a cache must never make a page fail or wait.

- The homelab Redis is shared with other projects, on the same password: anyone holding it can read and write
  any key. So nothing readable is left there (docs/security.md 5.2), keyed by this app's own secret
  ``DESK_REDIS_CACHE_KEY`` (no key = the tier stays off):
  - key names are ``td:<namespace>:<HMAC of the key>`` - a ticker never appears in a name;
  - values are Fernet-sealed JSON ``{"k": namespace:key, "v": value, "at": written, "ttl": seconds}``. A read
    keeps a value only when it opens, names the key it was read under (no moving a value to another key) and
    is younger than its own ttl (no replaying an old value with a long expiry). Anything else is a miss.
- Every key is written with a TTL (the server has no ``maxmemory`` policy, so a key without one would stay
  forever). A value whose JSON round trip is not equal to it (a tuple, a datetime, a dataclass) is not
  shared - the caller keeps it in memory only.
- ``get``/``put`` are for code in worker threads (``asyncio.to_thread``); called on the event loop's thread
  they skip Redis (a blocking socket call there would stall every request). ``aget``/``aput`` are for
  coroutines.
- Every key name and sealed ``k`` carries this build's fingerprint (``BUILD``), so a deploy starts on fresh keys.
  #993 the ``*_versioned`` calls carry a hand-bumped ``v<version>`` instead, so a value outlives a deploy: only
  for raw source data whose shape that version fixes (``sector_bars``: public ETF closes), never for a view the
  code computes. Changing such a value's shape means bumping its version (docs/security.md 5.2).
- What is never put here: broker tokens (#688 keeps them in the DB), session data, anything per user - but
  the screens' wanted tickers (desk.demand, one sealed value: the same tickers the ``quote`` keys already hold)
  and #1262 the owner's account paths' asked tickers and their quotes (desk.account_quotes: one padded, sealed
  value each - what the ``want`` set and the ``quote`` keys held before, now apart from them).
  The password and the cache key come from Vault (``kv/trading-desk/backend/prod/env`` ``DESK_REDIS_PASSWORD`` ·
  ``DESK_REDIS_CACHE_KEY``) and are never logged.

``TieredCache`` wraps a ``desk.ttl_cache.TTLCache`` with the same calls, reading memory first, then Redis.
#1335 it keeps a guest request's values (desk.view) apart: a memory of their own, never Redis (see the class).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import math
import os
import threading
import time
from collections.abc import AsyncIterator, Callable, Hashable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from desk import view
from desk.ttl_cache import TTLCache

log = logging.getLogger(__name__)

PREFIX = "td:"
TIMEOUT_SEC = 0.25          # a LAN round trip is ~1 ms; past this the tier is treated as down
DOWN_SEC = 30.0             # how long to skip Redis after a failure
MAX_VALUE_BYTES = 512_000   # larger values stay in memory only
MAX_RAW_CHARS = MAX_VALUE_BYTES * 3 // 2 + 1024   # a sealed value (base64) of that size; longer = not ours
MAX_TTL_SEC = 7 * 86400     # no cache here lives longer (the closed-market waits run over a long weekend)
# #1335 a guest request's TieredCache values (desk.view): every non-owner account shares the one guest key, so an
# entry there tells another guest what was read - kept this long at most (not the owner's 5-30 min), this many
GUEST_TTL_SEC = 60.0
GUEST_MAX = 32
# #1335 guest computations of the derived views (levels, gap odds, oscillator) under way at once in the process,
# and under way or waiting, at most: each reads years of Yahoo bars, and the owner's screens share desk.pools.YAHOO
GUEST_PARALLEL = 2
GUEST_WAITING = 16
LATEST_KEEP_SEC = 90.0      # a latest value (flows) stays shared at least this long: the collector's snapshot
                            # jobs read every minute, while the card's own cache (and its "ttl") is 30-60 s
SKEW_SEC = 5.0              # clocks of the api · collector · analyst hosts
LATE_FACTOR = 2.0          # an async timeout woken past this many bounds: the loop was blocked, not Redis
LATE_STREAK = 3             # ...but this many in a row with no async call landing between: treated as down

_lock = threading.Lock()
_sync = None                # redis.Redis (or a test double)
_async = None               # redis.asyncio.Redis (or a test double)
_box: Fernet | None = None  # seals values
_name_key = b""             # HMAC key for key names
_down_until = 0.0
_late_streak = 0            # late async timeouts since the last async call that landed
_stats = {"hits": 0, "misses": 0, "writes": 0, "skipped": 0, "rejected": 0, "errors": 0, "late": 0}
_unshareable: set[str] = set()
_warned_rejected = False


def _derive(secret: str | bytes, what: str) -> bytes:
    raw = secret.encode() if isinstance(secret, str) else secret
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                info=f"trading-desk shared cache {what} v1".encode()).derive(raw)


def configure(settings) -> None:
    """Build the clients from settings (``redis_sentinels`` · ``redis_master`` · ``redis_password`` ·
    ``redis_url`` · ``redis_cache_key``). Nothing configured = off. The import is lazy: without Redis
    settings the package is never loaded."""
    sentinels = tuple(getattr(settings, "redis_sentinels", ()) or ())
    url = getattr(settings, "redis_url", "") or ""
    secret = getattr(settings, "redis_cache_key", "") or ""
    if not sentinels and not url:
        use(None, None)
        return
    if len(secret) < 16:
        # without it every value would be readable · writable by the server's other users
        log.warning("shared cache off: DESK_REDIS_CACHE_KEY is missing or short (docs/deploy.md 13)")
        use(None, None)
        return
    import redis
    import redis.asyncio
    from redis.asyncio.retry import Retry as AsyncRetry
    from redis.asyncio.sentinel import Sentinel as AsyncSentinel
    from redis.backoff import NoBackoff
    from redis.retry import Retry
    from redis.sentinel import Sentinel

    # no retries: a miss here costs one timeout, then the tier is skipped (the caller has its own fetch)
    side = {"socket_timeout": TIMEOUT_SEC, "socket_connect_timeout": TIMEOUT_SEC}
    opts = {**side, "decode_responses": True, "health_check_interval": 30,
            "password": getattr(settings, "redis_password", "") or None}
    sync_opts = {**opts, "retry": Retry(NoBackoff(), 0)}
    async_opts = {**opts, "retry": AsyncRetry(NoBackoff(), 0)}
    if sentinels:
        hosts = [_host_port(s) for s in sentinels]
        master = getattr(settings, "redis_master", "") or "master-redis"
        sync = Sentinel(hosts, sentinel_kwargs={**side, "retry": Retry(NoBackoff(), 0)}).master_for(master, **sync_opts)
        aio = AsyncSentinel(hosts, sentinel_kwargs={**side, "retry": AsyncRetry(NoBackoff(), 0)}).master_for(
            master, **async_opts)
        where = f"sentinel {master} via {len(hosts)} hosts"
    else:
        sync = redis.Redis.from_url(url, **sync_opts)
        aio = redis.asyncio.Redis.from_url(url, **async_opts)
        where = "url"
    use(sync, aio, secret)
    log.info("shared cache on (%s)", where)


def listener(settings):
    """#690 a redis.asyncio client for one long pub/sub subscription (desk.market_bus): the same server as the
    cache, but no read timeout (a quiet channel is not a failure) - None when the tier is off."""
    if not enabled():
        return None
    import redis.asyncio
    from redis.asyncio.sentinel import Sentinel as AsyncSentinel

    opts = {"socket_connect_timeout": 1.0, "decode_responses": True, "health_check_interval": 15,
            "password": getattr(settings, "redis_password", "") or None}
    sentinels = tuple(getattr(settings, "redis_sentinels", ()) or ())
    if sentinels:
        side = {"socket_timeout": 1.0, "socket_connect_timeout": 1.0}
        return AsyncSentinel([_host_port(s) for s in sentinels], sentinel_kwargs=side).master_for(
            getattr(settings, "redis_master", "") or "master-redis", **opts)
    return redis.asyncio.Redis.from_url(settings.redis_url, **opts)


def channel(name: str) -> str:
    """#690 a pub/sub channel name: ``td:bus:<HMAC>`` - this build and this key only (like the cache's keys)."""
    return PREFIX + "bus:" + hmac.new(_name_key, f"{BUILD}|bus:{name}".encode(), hashlib.sha256).hexdigest()[:32]


def seal(obj: dict) -> str:
    """#690 a pub/sub message sealed like a cached value (JSON inside, Fernet with this app's key)."""
    return _box.encrypt(json.dumps(obj, separators=(",", ":"), allow_nan=False).encode()).decode("ascii")


def unseal(raw: str) -> dict | None:
    """A message this app sealed, or None (another key or writer, too long, not JSON, not an object)."""
    try:
        if _box is None or len(raw) > MAX_RAW_CHARS:
            return None
        got = json.loads(_box.decrypt(raw.encode("ascii")), parse_constant=_reject_constant)
    except Exception:  # noqa: BLE001 - anything not ours is just not a message
        return None
    return got if isinstance(got, dict) else None


def publisher():
    """The cache's asyncio client (short timeouts) for PUBLISH, or None."""
    return _async


def _host_port(text: str) -> tuple[str, int]:
    host, _, port = text.strip().rpartition(":")
    if not host:
        return text.strip(), 26379
    return host, int(port)


def use(sync_client, async_client, secret: str | bytes | None = None) -> None:
    """Set the clients directly (tests pass fakeredis; ``None, None`` turns the tier off). ``secret`` is
    ``DESK_REDIS_CACHE_KEY``; None = a random one (this process only - what a test of one module needs)."""
    global _sync, _async, _down_until, _box, _name_key, _warned_rejected, _late_streak
    secret = os.urandom(32) if secret is None else secret
    with _lock:
        _sync, _async, _down_until, _late_streak = sync_client, async_client, 0.0, 0
        _box = Fernet(base64.urlsafe_b64encode(_derive(secret, "seal")))
        _name_key = _derive(secret, "name")
        for k in _stats:
            _stats[k] = 0
        _unshareable.clear()
        _warned_rejected = False


async def aclose() -> None:
    global _sync, _async
    aio, sync = _async, _sync
    _sync = _async = None
    # closing a dead connection is not worth an error: a debug line at most
    with suppress(Exception):
        if aio is not None:
            await aio.aclose()
    with suppress(Exception):
        if sync is not None:
            sync.close()


def enabled() -> bool:
    return _sync is not None or _async is not None


def stats() -> dict:
    """For /api/status: on/off, up/down, and hit counts in this process (no keys, no values)."""
    with _lock:
        down = max(0.0, _down_until - time.monotonic())
        return {"on": enabled(), "down_sec": round(down), **_stats}


def _up() -> bool:
    return time.monotonic() >= _down_until


def _failed(exc: BaseException) -> None:
    global _down_until
    with _lock:
        _stats["errors"] += 1
        first = time.monotonic() >= _down_until
        _down_until = time.monotonic() + DOWN_SEC
    if first:   # one line per outage, the exception type only (a message can carry a host or a reply)
        log.warning("shared cache unreachable (%s) - memory only for %ds", type(exc).__name__, int(DOWN_SEC))


def _async_failed(exc: BaseException, started: float) -> None:
    """An awaited call that failed. A timeout that woke well past its bound is this process's event loop having
    been blocked (a first holiday-calendar build, a GIL-heavy worker), not Redis: that read is a miss (``late``)
    and the tier stays up - marking it down would turn every path, the worker threads' too, to memory for
    DOWN_SEC right after a restart, when the shared values matter most (#993). ``LATE_STREAK`` late ones in a row,
    no awaited call landing between them, mark it down after all (a Redis that only answers late looks the same)."""
    global _late_streak
    late = isinstance(exc, TimeoutError) and time.monotonic() - started > TIMEOUT_SEC * LATE_FACTOR
    with _lock:
        if late:
            _stats["late"] += 1
            _late_streak += 1
            # a loop blocked again and again, or a Redis that only ever answers late: no excuse any more
            late = _late_streak < LATE_STREAK
        if not late:                        # down now: the next streak counts from nothing
            _late_streak = 0
    if not late:
        _failed(exc)


def _async_ok() -> None:
    """An awaited call landed: the late streak starts again."""
    global _late_streak
    with _lock:
        _late_streak = 0


def _count(name: str) -> None:
    with _lock:
        _stats[name] += 1


def _build_id() -> str:
    """A fingerprint of this package's code. Part of every key, so a value written by another build is never
    read: a deploy that changes a value's shape cannot serve the old shape (a page error) for a TTL. The api ·
    collector · analyst run one image, so they share it; a deploy simply starts on fresh keys."""
    digest = hashlib.sha256()
    root = Path(__file__).resolve().parent
    for path in sorted(root.rglob("*.py")):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


BUILD = _build_id()


def _plain(namespace: str, key: Hashable, head: str | None = None) -> str:
    """What a key's name is the HMAC of, and what its sealed value names: ``<head>|<namespace>:<key>``. The head
    is this build (``BUILD``, read now - tests change it) unless a versioned call gives ``v<version>``."""
    parts = key if isinstance(key, tuple) else (key,)
    return (BUILD if head is None else head) + "|" + namespace + ":" + ":".join(
        "" if p is None else str(p) for p in parts)


def _versioned(version: int) -> str:
    """#993 the head of a versioned key. A code constant, so a wrong one is a bug, not a miss. ``v`` is no hex digit:
    it never meets a ``BUILD`` head."""
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ValueError(f"a shared cache version is a positive int, not {version!r}")
    return f"v{version}"


def _key(namespace: str, key: Hashable, head: str | None = None) -> str:
    """``td:<namespace>:<HMAC>`` - the namespace stays readable (what kind of data, for whoever runs the
    server); the key itself (a ticker, a date) does not."""
    digest = hmac.new(_name_key, _plain(namespace, key, head).encode(), hashlib.sha256).hexdigest()[:32]
    return PREFIX + namespace + ":" + digest


def _reject_constant(name: str):
    raise ValueError(name)


def _encode(namespace: str, key: Hashable, value: Any, ttl: float, head: str | None = None) -> str | None:
    try:
        text = json.dumps({"k": _plain(namespace, key, head), "v": value, "at": time.time(), "ttl": float(ttl)},
                          separators=(",", ":"), allow_nan=False)
        same = json.loads(text)["v"] == value
    except (TypeError, ValueError):
        same, text = False, ""
    if not same or len(text) > MAX_VALUE_BYTES:
        if namespace not in _unshareable:   # once per namespace: it is a code fact, not an event
            _unshareable.add(namespace)
            log.info("shared cache: %s value does not round-trip through JSON - kept in memory only", namespace)
        _count("skipped")
        return None
    return _box.encrypt(text.encode()).decode("ascii")


def _decode(namespace: str, key: Hashable, raw: str | None, left_ms: int | None, head: str | None = None
            ) -> tuple[Any, float, float] | None:
    """Open and check a value read from the server; anything not sealed by this app for this very key, or
    older than its own ttl, is a miss (counted as ``rejected``)."""
    if raw is None:
        return None
    try:
        if len(raw) > MAX_RAW_CHARS:
            raise ValueError("too long")
        env = json.loads(_box.decrypt(raw.encode("ascii")), parse_constant=_reject_constant)
        if env["k"] != _plain(namespace, key, head):
            raise ValueError("another key's value")
        at, ttl = float(env["at"]), float(env["ttl"])
        if not (math.isfinite(at) and math.isfinite(ttl) and 0 < ttl <= MAX_TTL_SEC):
            raise ValueError("bad ttl")
        age = time.time() - at
        if age < -SKEW_SEC or age >= ttl:
            raise ValueError("expired")
        value = env["v"]
        left = min(ttl - max(0.0, age), int(left_ms or 0) / 1000.0)   # a PTTL reply that is no number: a miss
    except Exception:  # noqa: BLE001 - a bad token, bad JSON, deep nesting, a wrong shape: all just "no value"
        _rejected(namespace)
        return None
    if left <= 0:
        return None
    return value, max(0.0, age), left


def _rejected(namespace: str) -> None:
    global _warned_rejected
    _count("rejected")
    if not _warned_rejected:   # once per process: the key changed, or someone else writes under td:
        _warned_rejected = True
        log.warning("shared cache: a %s value failed its seal or checks - ignored (another key or writer?)",
                    namespace)


def _on_loop_thread() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def get(namespace: str, key: Hashable) -> tuple[Any, float, float] | None:
    """``(value, age_sec, ttl_left_sec)`` or None. Skips Redis on the event loop's thread."""
    return _get(namespace, key, None)


def _get(namespace: str, key: Hashable, head: str | None) -> tuple[Any, float, float] | None:
    if _sync is None or not _up() or _on_loop_thread():
        return None
    try:
        pipe = _sync.pipeline(transaction=False)
        pipe.get(_key(namespace, key, head))
        pipe.pttl(_key(namespace, key, head))
        raw, left = pipe.execute()
    except Exception as exc:  # noqa: BLE001 - any client error means "no shared value"
        _failed(exc)
        return None
    hit = _decode(namespace, key, raw, left, head)
    _count("hits" if hit else "misses")
    return hit


def _life(ttl: float) -> float:
    """The ttl a value is written with: none (0) for "do not keep" or a nonsense value; never past MAX_TTL_SEC."""
    ttl = float(ttl)
    return min(ttl, MAX_TTL_SEC) if math.isfinite(ttl) and ttl > 0 else 0.0


def put(namespace: str, key: Hashable, value: Any, ttl: float) -> None:
    _put(namespace, key, value, ttl, None)


def _put(namespace: str, key: Hashable, value: Any, ttl: float, head: str | None) -> None:
    ttl = _life(ttl)
    if _sync is None or ttl <= 0 or not _up() or _on_loop_thread():
        return
    text = _encode(namespace, key, value, ttl, head)
    if text is None:
        return
    try:
        _sync.set(_key(namespace, key, head), text, px=max(1, int(ttl * 1000)))
    except Exception as exc:  # noqa: BLE001
        _failed(exc)
        return
    _count("writes")


async def aget(namespace: str, key: Hashable) -> tuple[Any, float, float] | None:
    return await _aget(namespace, key, None)


async def _aget(namespace: str, key: Hashable, head: str | None) -> tuple[Any, float, float] | None:
    if _async is None or not _up():
        return None
    started = time.monotonic()
    try:
        pipe = _async.pipeline(transaction=False)
        pipe.get(_key(namespace, key, head))
        pipe.pttl(_key(namespace, key, head))
        # one bound for the whole call: Sentinel discovery tries each sentinel in turn (3 x the socket timeout)
        raw, left = await asyncio.wait_for(pipe.execute(), TIMEOUT_SEC)
    except Exception as exc:  # noqa: BLE001
        _async_failed(exc, started)
        return None
    _async_ok()
    hit = _decode(namespace, key, raw, left, head)
    _count("hits" if hit else "misses")
    return hit


async def aput(namespace: str, key: Hashable, value: Any, ttl: float) -> bool:
    """Whether the value was written: False when the tier is off or down, the value is not kept (``ttl <= 0``, not
    JSON, too big), or the write failed or woke late (desk.demand writes it again at once)."""
    return await _aput(namespace, key, value, ttl, None)


async def _aput(namespace: str, key: Hashable, value: Any, ttl: float, head: str | None) -> bool:
    ttl = _life(ttl)
    if _async is None or ttl <= 0 or not _up():
        return False
    text = _encode(namespace, key, value, ttl, head)
    if text is None:
        return False
    started = time.monotonic()
    try:
        await asyncio.wait_for(_async.set(_key(namespace, key, head), text, px=max(1, int(ttl * 1000))),
                               TIMEOUT_SEC)
    except Exception as exc:  # noqa: BLE001
        _async_failed(exc, started)
        return False
    _async_ok()
    _count("writes")
    return True


# -- #993 versioned keys: a value that outlives a deploy
#
# Every other key carries BUILD, so a deploy (most restarts are one) starts on empty keys: nothing a page reads
# can come back in an old shape. These calls name ``v<version>`` instead and keep every other rule (the HMAC
# name, the seal, the envelope's key · ttl · age checks, the size cap, the stats, skipping a down server).
# Only for raw source data whose shape a hand-bumped version constant fixes (desk.day_sectors' ETF closes) -
# never for a view code computes: a code change would serve the old view until its TTL. Change the shape (or
# what it means) = bump the version (docs/security.md 5.2).

def get_versioned(namespace: str, version: int, key: Hashable) -> tuple[Any, float, float] | None:
    """``get`` under ``v<version>`` instead of this build - for worker threads (skips Redis on the loop's)."""
    return _get(namespace, key, _versioned(version))


def put_versioned(namespace: str, version: int, key: Hashable, value: Any, ttl: float) -> None:
    """``put`` under ``v<version>`` instead of this build - for worker threads (skips Redis on the loop's)."""
    _put(namespace, key, value, ttl, _versioned(version))


async def aget_versioned(namespace: str, version: int, key: Hashable) -> tuple[Any, float, float] | None:
    """``aget`` under ``v<version>`` instead of this build - for coroutines."""
    return await _aget(namespace, key, _versioned(version))


async def aput_versioned(namespace: str, version: int, key: Hashable, value: Any, ttl: float) -> bool:
    """``aput`` under ``v<version>`` instead of this build - for coroutines. Whether it was written, as ``aput``."""
    return await _aput(namespace, key, value, ttl, _versioned(version))


async def aput_newer(
    namespace: str, key: Hashable, value: Any, ttl: float, *, rank: Callable[[Any], float | None],
) -> None:
    """Write a newer observation without letting a late publisher replace it."""
    ttl = _life(ttl)
    if _async is None or ttl <= 0 or not _up():
        return
    text = _encode(namespace, key, value, ttl)
    new_rank = rank(value)
    if text is None or new_rank is None:
        return

    from redis.exceptions import WatchError

    client = _async
    name = _key(namespace, key)
    started = time.monotonic()
    try:
        # Watch the sealed value itself. No observation or ordering metadata is stored in the clear.
        async with asyncio.timeout(TIMEOUT_SEC):
            for _ in range(3):
                try:
                    async with client.pipeline() as pipe:
                        await pipe.watch(name)
                        raw = await pipe.get(name)
                        old = _decode(namespace, key, raw, await pipe.pttl(name)) if raw is not None else None
                        old_rank = rank(old[0]) if old is not None else None
                        if old_rank is not None and old_rank >= new_rank:
                            _async_ok()
                            return
                        pipe.multi()
                        pipe.set(name, text, px=max(1, int(ttl * 1000)))
                        await pipe.execute()
                except WatchError:
                    continue
                _async_ok()
                _count("writes")
                return
            _async_ok()                     # three writers in between: it answered, someone else's value stands
    except Exception as exc:  # noqa: BLE001 - Redis remains an optional cache
        _async_failed(exc, started)


def latest(hit: tuple[Any, float, float] | None) -> tuple[dict, float, float] | None:
    """A latest-value entry ``{"value": {...}, "ttl": seconds}`` (market_flow · futures_flow) as
    ``(value, ttl, left)``, or None when its shape is not that - a miss, never an error on a page."""
    if hit is None:
        return None
    shared, _age, left = hit
    try:
        value, ttl = shared["value"], float(shared["ttl"])
    except (TypeError, KeyError, ValueError):
        return None
    if not isinstance(value, dict) or not (math.isfinite(ttl) and 0 < ttl <= MAX_TTL_SEC):
        return None
    return value, ttl, min(left, ttl)


class GuestBusy(RuntimeError):
    """#1335 too many guest computations are waiting already (``GuestSlots``): not read now."""


class GuestSlots:
    """#1335 a guest request's (desk.view) costly source work, ``parallel`` at a time and ``waiting`` under way
    or waiting at most (None: no bound) - beyond, ``GuestBusy``. A thread a cancelled holder started (wait_for)
    runs on outside the bound. The owner's view and the desk's own work pass straight
    through: a guest's reads never take the owner's whole share of a source. One gate per event loop (as
    desk.prices.PriceSource's broker gate): asyncio's primitives belong to the loop they were made on."""

    def __init__(self, parallel: int, waiting: int | None = None) -> None:
        self.parallel, self.waiting = parallel, waiting
        self._gate: asyncio.Semaphore | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queued = 0

    @asynccontextmanager
    async def hold(self) -> AsyncIterator[None]:
        if not view.guest():
            yield
            return
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._gate, self._loop, self._queued = asyncio.Semaphore(self.parallel), loop, 0
        if self.waiting is not None and self._queued >= self.waiting:
            raise GuestBusy("too many guest reads waiting")
        self._queued += 1
        try:
            async with self._gate:  # type: ignore[union-attr]
                yield
        finally:
            self._queued -= 1


# #1335 the derived views' guest computations (desk.sr, desk.gap_fill, desk.oscillator)
DERIVED = GuestSlots(GUEST_PARALLEL, GUEST_WAITING)


class TieredCache:
    """A ``TTLCache`` (memory, this process) in front of the shared tier, with the same calls.

    A memory miss asks Redis; a Redis hit is kept in memory for what is left of its TTL (and never longer
    than the memory cache's own TTL - ``local_max``), so most reads never leave the process. ``put`` writes
    both. ``ttl <= 0`` (the "do not keep" rule for failures) drops the memory entry and writes nothing - a
    shared copy written earlier stays until its own TTL (no caller writes a failure over a good value).
    ``entry``/``pop``/``values`` see memory only; an entry taken from Redis is stamped when it was taken.
    Async callers use ``aget``/``aput``; the sync calls skip Redis on the event loop thread.

    #1335 every call works in the view in hand (desk.view). The owner's requests and the desk's own work (the
    prewarm, the collector, the analyst) use ``local`` and Redis as before. A guest request's use ``guest``: a
    memory of its own under the guest key (``view.GUEST_KEY`` first), ``GUEST_MAX`` entries for at most ``GUEST_TTL_SEC``,
    and never Redis - an owner's value (memory or shared) would tell another account, by being there and by how
    fast it answers, which tickers the owner read lately; a guest's reads never evict the owner's either.
    ``clear`` empties both."""

    def __init__(self, namespace: str, local: TTLCache, local_max: float | None = None,
                 wall: Callable[[], float] = time.time) -> None:
        self.namespace, self.local = namespace, local
        self.local_max = local.ttl if local_max is None else local_max
        self._wall = wall
        self.guest = TTLCache(min(local.max_items, GUEST_MAX), min(local.ttl, GUEST_TTL_SEC),
                              clock=local._clock)   # the same clock as the owner's memory

    def _memory(self) -> TTLCache:
        return self.guest if view.guest() else self.local

    @staticmethod
    def _key(key):
        """The key in the view in hand: a guest's under view.GUEST_KEY, the owner's as it was."""
        return (view.GUEST_KEY, key) if view.guest() else key

    # -- memory-only calls kept as they were (each in the view's own memory)
    def entry(self, key, *, now: float | None = None):
        return self._memory().entry(self._key(key), now=now)

    def pop(self, key, default: Any = None):
        return self._memory().pop(self._key(key), default)

    def values(self, *, now: float | None = None):
        return self._memory().values(now=now)

    def clear(self) -> None:
        self.local.clear()
        self.guest.clear()

    def __len__(self) -> int:
        return len(self._memory())

    @property
    def ttl(self) -> float:
        return self.local.ttl

    # -- two tiers (the owner's view); a guest's stays in its own memory
    def _guest_put(self, key, value, ttl: float | None, now: float | None) -> None:
        life = self.guest.ttl if ttl is None else min(float(ttl), self.guest.ttl)
        self.guest.put(self._key(key), value, life, now=now)

    def _keep(self, key, hit, now: float | None) -> Any:
        value, _age, left = hit
        self.local.put(key, value, min(left, self.local_max), now=now)
        return value

    def get(self, key, default: Any = None, *, ahead: float = 0.0, now: float | None = None):
        if view.guest():
            return self.guest.get(self._key(key), default, ahead=ahead, now=now)
        mine = self.local.get(key, _MISS, ahead=ahead, now=now)
        if mine is not _MISS:
            return mine
        hit = get(self.namespace, key)
        if hit is None or hit[2] <= ahead:
            return default
        return self._keep(key, hit, now)

    def put(self, key, value, ttl: float | None = None, *, now: float | None = None) -> None:
        if view.guest():
            self._guest_put(key, value, ttl, now)
            return
        life = self.local.ttl if ttl is None else float(ttl)
        self.local.put(key, value, ttl, now=now)
        put(self.namespace, key, value, life)

    async def aget(self, key, default: Any = None, *, ahead: float = 0.0, now: float | None = None):
        if view.guest():
            return self.guest.get(self._key(key), default, ahead=ahead, now=now)
        mine = self.local.get(key, _MISS, ahead=ahead, now=now)
        if mine is not _MISS:
            return mine
        hit = await aget(self.namespace, key)
        if hit is None or hit[2] <= ahead:
            return default
        return self._keep(key, hit, now)

    async def aput(self, key, value, ttl: float | None = None, *, now: float | None = None) -> None:
        if view.guest():
            self._guest_put(key, value, ttl, now)
            return
        life = self.local.ttl if ttl is None else float(ttl)
        self.local.put(key, value, ttl, now=now)
        await aput(self.namespace, key, value, life)


_MISS = object()
