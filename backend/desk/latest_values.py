"""#689 the collector's latest public market observations for the api, with one time contract.

The NQ=F alarm jobs (``nq_watch``: Yahoo's 5-minute bars, ``nq_fast``: QQQ live · the Binance contract) run in
the collector (desk.roles). What each pass judged on - its job ``note`` in ``GET /api/status`` - lived only in
that process, so in a split deployment the api's status showed nothing for them. Here a pass's note is kept as
one structured value, written to the shared tier (desk.shared_cache) and read back by the api - never by calling
the source again.

The contract (``observation``), the same for every kind:

- ``source``     - which feed the value came from (a fixed word per kind: ``SOURCES``);
- ``source_at``  - 원천 시각: when the source's value was true (the bar's end, the live trade's time);
- ``checked_at`` - 확인 시각: when the collector read and judged it;
- ``delay_sec``  - ``checked_at - source_at`` in whole seconds (never negative);
- ``alerts``     - how many alarms the pass raised (``nq_fast`` only).

The old note keys ``at`` (= ``checked_at``) and ``price_at`` (= ``source_at``) stay alongside, so a reader of the
note keeps working. A value read from Redis also says ``shared: true``.

Only public market data with a fixed key goes through here (``KINDS``, docs/security.md §5.2): no account,
holding or per-user figure. A user's chart-line signals (desk.line_signals: their own rules and history) are not
a kind and never will be - they stay in the owner's DB rows.

Redis off (or down): ``publish`` keeps the value in this process and ``read`` answers from it - the process that
runs the job (``all``) shows its own note exactly as before. Redis on: the api's ``read`` takes this process's
own value first, then a short memory copy (``LOCAL_SEC``) of the shared one, so a status poll does not ask
Redis each time.
"""

from __future__ import annotations

import asyncio
import logging
import math
import threading
from datetime import UTC, datetime

from . import shared_cache
from .ttl_cache import TTLCache

log = logging.getLogger(__name__)

NAMESPACE = "latest"
# kind -> the sources its pass may name (desk.nq_watch: "yahoo"; desk.nq_fast: "qqq" · "binance")
SOURCES: dict[str, frozenset[str]] = {
    "nq_watch": frozenset({"yahoo"}),
    "nq_fast": frozenset({"qqq", "binance"}),
}
KINDS = frozenset(SOURCES)
# how long a shared value stays readable: past a long CME break the last pass's times still tell how old it is
# (a reader judges freshness by checked_at), but not across a weekend into the next week's first passes
TTL_SEC = 12 * 3600.0
LOCAL_SEC = 5.0              # the api's memory copy of a shared value
MAX_DELAY_SEC = 7 * 86400    # a source older than this at the check is not a reading of it
MAX_ALERTS = 1000

_lock = threading.Lock()
_own: dict[str, dict] = {}                     # this process's own passes, kind -> observation
_copies: TTLCache = TTLCache(8, LOCAL_SEC)       # kind -> (observation | None) read from Redis
_rejected: set[str] = set()                   # kinds whose bad note was logged once


def _when(text) -> datetime | None:
    if not isinstance(text, str) or len(text) > 40:
        return None
    try:
        at = datetime.fromisoformat(text)
        return at.astimezone(UTC) if at.tzinfo is not None else None
    except (ValueError, OverflowError):      # e.g. year 1 at +14:00: a miss, never an error on a page
        return None


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="seconds")


def observation(kind: str, note: dict | None) -> dict | None:
    """A pass's note (``{at, source, price_at, delay_sec[, alerts]}``) as the contract, or None when it is not one:
    an unknown kind or source, a missing or naive time, a source after its check, a nonsense count."""
    if kind not in KINDS or not isinstance(note, dict):
        return None
    source = note.get("source")
    checked, source_at = _when(note.get("checked_at", note.get("at"))), _when(note.get("source_at", note.get("price_at")))
    if not isinstance(source, str) or source not in SOURCES[kind] or checked is None or source_at is None:
        return None
    delay = (checked - source_at).total_seconds()
    if not -shared_cache.SKEW_SEC <= delay <= MAX_DELAY_SEC:
        return None
    out = {"source": source, "source_at": _iso(source_at), "checked_at": _iso(checked),
           "delay_sec": max(0, round(delay)), "at": _iso(checked), "price_at": _iso(source_at)}
    if kind == "nq_fast":
        alerts = note.get("alerts", 0)
        if isinstance(alerts, bool) or not isinstance(alerts, int) or not 0 <= alerts <= MAX_ALERTS:
            return None
        out["alerts"] = alerts
    return out


def _rank(value) -> float | None:
    """``aput_newer``'s order: the check time. A stored check ahead of this clock past the skew (written before NTP
    set a fast clock back) ranks as nothing, so the next real pass replaces it instead of waiting it out."""
    checked = _when(value.get("checked_at")) if isinstance(value, dict) else None
    if checked is None or (checked - datetime.now(UTC)).total_seconds() > shared_cache.SKEW_SEC:
        return None
    return checked.timestamp()


async def publish(kind: str, note: dict | None, checked_at: datetime | None = None) -> dict | None:
    """Keep a pass's note as this process's latest ``kind`` and share it (a newer check is never replaced by an
    older one: two collectors after a restart). ``checked_at``: when the source was really read and judged (the
    note's ``at`` is the pass start, before its source calls); the note's own ``at`` without it. Returns the
    observation kept, None when the note is not one - or is the same pass already kept (a closed market's
    passes keep the last note), or older than the shared lifetime (not written again with a fresh TTL)."""
    if checked_at is not None and isinstance(note, dict):
        note = {**note, "checked_at": checked_at.astimezone(UTC).isoformat(timespec="seconds")}
    value = observation(kind, note)
    if value is None:
        if kind not in KINDS:
            log.warning("latest value %r is not a shared kind - not kept", kind)
        elif kind not in _rejected:
            _rejected.add(kind)
            log.warning("latest value %s: a note outside the contract - not kept", kind)
        return None
    checked = _when(value["checked_at"])
    age = (datetime.now(UTC) - checked).total_seconds() if checked is not None else None
    if age is None or age < -shared_cache.SKEW_SEC or age > TTL_SEC:
        return None                          # a clock run ahead, or a pass too old to share again
    with _lock:
        if _own.get(kind) == value:
            return None
        _own[kind] = value
    if shared_cache.enabled():
        await shared_cache.aput_newer(NAMESPACE, kind, value, TTL_SEC, rank=_rank)
    return value


def _shared(kind: str, now: datetime) -> dict | None:
    hit = shared_cache.get(NAMESPACE, kind)                # None with Redis off or down
    if hit is None:
        return None
    raw, age, _left = hit
    value = observation(kind, raw if isinstance(raw, dict) else None)
    if value is None or not (isinstance(age, (int, float)) and math.isfinite(age)):
        return None
    checked = _when(value["checked_at"])
    # a value checked "later" than now past the clock skew, or one older than its lifetime: not a reading
    if checked is None or (checked - now).total_seconds() > shared_cache.SKEW_SEC:
        return None
    if (now - checked).total_seconds() > TTL_SEC + shared_cache.SKEW_SEC:
        return None
    return {**value, "shared": True}


def _on_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def read(kind: str, now: datetime | None = None) -> dict | None:
    """The latest ``kind``: this process's own pass first, else the shared one. Call from a worker thread: on the
    event loop's thread the shared tier is skipped (and that miss is not remembered). A miss while Redis is down
    is remembered for ``LOCAL_SEC`` like any other. None when neither has one."""
    if kind not in KINDS:
        return None
    with _lock:
        own = _own.get(kind)
    if own is not None:
        return dict(own)
    hit = _copies.get(kind)
    if hit is not None:
        return dict(hit[0]) if hit[0] is not None else None
    if not shared_cache.enabled() or _on_loop():
        return None
    value = _shared(kind, now or datetime.now(UTC))
    _copies.put(kind, (value,))
    return dict(value) if value is not None else None


def fill(rows: list[dict]) -> list[dict]:
    """``GET /api/status``'s job rows: a kind's row takes this process's own observation when it ran the job
    (the same shape in every role), else the latest shared one (the job runs in another process). A row whose
    note is not a kept observation keeps its note."""
    for row in rows:
        kind = row.get("name")
        if kind not in KINDS:
            continue
        if row.get("note") is not None:              # this process ran the job: never another process's value
            with _lock:
                own = _own.get(kind)
            if own is not None:
                row["note"] = dict(own)
            continue
        try:
            row["note"] = read(kind)
        except Exception:  # noqa: BLE001 - the shared tier never breaks the status page
            log.warning("latest value %s unreadable", kind)
    return rows


def reset() -> None:
    """Tests: forget this process's values."""
    with _lock:
        _own.clear()
    _copies.clear()
    _rejected.clear()
