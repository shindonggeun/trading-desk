"""#1270 One Korean stock's investor trend from KIS: daily net buying by individual / foreign / institution, and the
intraday (time-slot) foreign and institution estimates.

Read on demand only (the stock screen asks, nothing is polled), through ``KisStockFlow.call`` so the calls share its
gate and pacing with the board's (the collector's KIS budget). Market code ``J`` (KRX only).

- ``FHPTJ04160001`` 종목별 투자자매매동향(일별) ``output2``: per session ``prsn_`` / ``frgn_`` / ``orgn_`` ``ntby_qty``
  (shares) and ``ntby_tr_pbmn`` (amount), signed. KIS does not state the amount unit: it is taken from the same
  row's turnover (``won``) and applied to the net amounts. A row whose unit no scale explains has null amounts.
  The TR carries no 기타법인 column, so there is none here.
- ``HHPTJ04160200`` 종목별 외국인 · 기관 추정가집계 ``output2``: five slots a day (09:30 10:00 11:20 13:20 14:30),
  foreign and institution net shares - an estimate (``provisional``) KIS sums from member firms' reports, with no
  individual column. Quantities only. Outside the session it answers the last session's slots.

Final rule of the daily rows as the board's: fetched at or after the close + ``FINAL_DELAY`` (20:10 KST).

#1320 the caches (value, flight, failure) are kept per request view (``desk.view.scoped``, as the off-hours
estimator's): an answer carries the time KIS was read (``as_of``), so a shared hit would tell another account which
stock the owner opened and when, and a shared failure that the owner's read failed. A guest view's KIS calls are
capped as the guest price pool's broker calls are (``prices.PRIVATE_BROKER_PARALLEL``), but below the shared KIS
gate (``kis_stock_flow.KIS_PARALLEL``, 2): ``GUEST_PARALLEL`` 1, so guests' investor reads hold one slot of it at
most; #1334 ``KisStockFlow.call`` also takes its guest slot (one for the board's and these guest calls together),
and at most ``GUEST_FLIGHTS`` guest reads wait for it. Non-owner
accounts share the one guest key, so a guest entry lives ``PENDING_TTL`` at most (not the confirmed 6 h) and is
never served past its TTL, not even as the fallback of a failed or busy read. The LRU
bound is per view, so guests' reads cannot evict the owner's.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, date, datetime

from . import market_calendar, view
from .futures_flow import _short as kis_reason
from .kis_stock_flow import FINAL_DELAY, KIS_PARALLEL, SCALES, _kis_day, _uint, started_session, won

DAILY_PATH = "/uapi/domestic-stock/v1/quotations/investor-trade-by-stock-daily"
DAILY_TR = "FHPTJ04160001"
INTRADAY_PATH = "/uapi/domestic-stock/v1/quotations/investor-trend-estimate"
INTRADAY_TR = "HHPTJ04160200"
SOURCE = "kis"
# bsop_hour_gb -> the slot's clock time (KST), KIS' own table
SLOTS = {"1": "09:30", "2": "10:00", "3": "11:20", "4": "13:20", "5": "14:30"}
MAX_DAYS = 60
FINAL_TTL = 6 * 3600
PENDING_TTL = 5 * 60
INTRADAY_TTL = 60
FAILURE_TTL = 30
CACHE_LIMIT = 128     # per view (#1320)
GUEST_PARALLEL = max(1, KIS_PARALLEL - 1)   # #1320 a guest view's KIS calls at a time: a slot left for the owner
GUEST_FLIGHTS = 16      # #1320 guest reads in flight (waiting for GUEST_PARALLEL) at most; beyond, said busy
GUEST_BUSY = "투자자 동향 읽기가 밀려 있습니다. 잠시 뒤 다시 시도하세요"
_CODE = re.compile(r"[0-9][0-9A-Z]{5}")
_INT = re.compile(r"-?[0-9]{1,18}")
_WHO = (("individual", "prsn"), ("foreign", "frgn"), ("institution", "orgn"))

log = logging.getLogger(__name__)


class SourceError(Exception):
    """The source failed with nothing cached; ``str`` is the reason shown to the screen (codes only)."""


def _int(value) -> int | None:
    text = str(value if value is not None else "").strip()
    return int(text) if _INT.fullmatch(text) else None


def parse_daily(body: dict, session: date) -> list[dict]:
    """``output2`` -> newest first, one dict per trading day up to ``session``: net shares / won per investor."""
    rows = body.get("output2")
    if not isinstance(rows, list):
        raise TypeError("KIS investor trend: no output2 list")
    seen: dict[date, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        day = _kis_day(row.get("stck_bsop_date"))
        if day is None or day > session or day in seen or not market_calendar.is_open("kr", day):
            continue
        turnover = _uint(row.get("acml_tr_pbmn"))
        scale = None
        if turnover:
            exact = won(turnover, _uint(row.get("acml_vol")), _uint(row.get("stck_lwpr")), _uint(row.get("stck_hgpr")))
            scale = exact // turnover if exact and exact % turnover == 0 and exact // turnover in SCALES else None
        item: dict = {"date": day.isoformat()}
        for who, prefix in _WHO:
            amount = _int(row.get(f"{prefix}_ntby_tr_pbmn"))
            item[who] = {"qty": _int(row.get(f"{prefix}_ntby_qty")),
                         "amount": amount * scale if amount is not None and scale else None}
        seen[day] = item
    return sorted(seen.values(), key=lambda r: r["date"], reverse=True)


def parse_intraday(body: dict) -> list[dict]:
    """``output2`` -> the known slots in time order: foreign and institution net shares (None when unreadable)."""
    rows = body.get("output2")
    if not isinstance(rows, list):
        raise TypeError("KIS investor estimate: no output2 list")
    slots: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        slot = str(row.get("bsop_hour_gb") or "").strip()
        if slot not in SLOTS or slot in slots:
            continue
        foreign, institution = _int(row.get("frgn_fake_ntby_qty")), _int(row.get("orgn_fake_ntby_qty"))
        if foreign is None and institution is None:
            continue    # a slot KIS has not filled yet answers blanks
        slots[slot] = {"time": SLOTS[slot], "foreign": foreign, "institution": institution}
    return [slots[k] for k in sorted(slots)]


def _guest_key(key: tuple) -> bool:
    return bool(key) and key[0] == view.GUEST_KEY


def _final(day: date, fetched_at: datetime) -> bool:
    return market_calendar.is_open("kr", day) and fetched_at >= market_calendar.session_close("kr", day) + FINAL_DELAY


class KisStockInvestors:
    """Per-stock investor trend; without a KIS client every read says the source is off."""

    def __init__(self, flow, *, clock: Callable[[], float] = time.monotonic,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self._flow = flow       # a KisStockFlow (its ``call`` paces); None = no keys
        self._clock = clock
        self._now = now
        self._cache: OrderedDict[tuple, tuple[float, dict]] = OrderedDict()
        self._flights: dict[tuple, asyncio.Task] = {}
        self._failed: dict[tuple, tuple[float, str]] = {}
        self._guest_gate: asyncio.Semaphore | None = None      # per loop, as prices.PriceSource._broker_gate
        self._guest_loop: asyncio.AbstractEventLoop | None = None

    @property
    def on(self) -> bool:
        return self._flow is not None and getattr(self._flow, "_rest", None) is not None

    async def daily(self, code: str, days: int) -> dict:
        at = self._now()
        session = started_session(at)
        data = await self._read(view.scoped(("daily", code, session.isoformat())),
                                lambda: self._fetch_daily(code, session))
        rows = data["rows"][:days]
        final_at = datetime.fromisoformat(data["fetched_at"])
        return {"ticker": data["ticker"], "source": SOURCE, "unit": "KRW", "as_of": data["fetched_at"],
                "days": [{**row, "confirmed": _final(date.fromisoformat(row["date"]), final_at)} for row in rows]}

    async def intraday(self, code: str) -> dict:
        at = self._now()
        session = started_session(at)
        data = await self._read(view.scoped(("intraday", code, session.isoformat())),
                                lambda: self._fetch_intraday(code, session))
        return {"ticker": data["ticker"], "source": SOURCE, "provisional": True, "session": session.isoformat(),
                "as_of": data["fetched_at"], "unit": "shares", "slots": data["slots"]}

    async def _read(self, key: tuple, fetch) -> dict:
        """``key`` is already the view's (``view.scoped``): a guest's never meets the owner's."""
        if not self.on:
            raise SourceError("KIS 키가 없어 투자자 동향을 읽지 않습니다")
        now = self._clock()
        hit = self._cache.get(key)
        if hit is not None and hit[0] > now:
            self._cache.move_to_end(key)
            return hit[1]
        if hit is not None and _guest_key(key):
            del self._cache[key]    # #1320 a guest entry is never served past its TTL (busy, failure)
            hit = None
        failed = self._failed.get(key)
        if failed is not None and failed[0] > now:
            if hit is not None:
                return hit[1]
            raise SourceError(failed[1])
        task = self._flights.get(key)
        if task is None:
            if view.guest():
                if sum(_guest_key(k) for k in self._flights) >= GUEST_FLIGHTS:
                    raise SourceError(GUEST_BUSY)   # not remembered as a failure: the next read may go
                fetch = self._gated(fetch)
            task = self._flights[key] = asyncio.ensure_future(self._store(key, fetch))
            task.add_done_callback(lambda done, key=key: self._flights.pop(key, None) if self._flights.get(key) is done else None)
        try:
            return await asyncio.shield(task)
        except Exception as exc:    # noqa: BLE001 - served from the last good value, else said
            reason = kis_reason(exc)
            log.warning("KIS stock investors %s failed: %s", key[:-1], reason)
            now = self._clock()
            for stale in [k for k, (until, _) in self._failed.items() if until <= now]:
                del self._failed[stale]     # bounded by what failed in the last FAILURE_TTL
            self._failed[key] = (now + FAILURE_TTL, reason)
            if hit is not None:
                return hit[1]
            raise SourceError(reason) from None

    async def _store(self, key: tuple, fetch) -> dict:
        data, ttl = await fetch()
        if _guest_key(key):
            ttl = min(ttl, PENDING_TTL)     # the guests' shared key: no 6 h window on another account's as_of
        self._failed.pop(key, None)
        self._cache[key] = (self._clock() + ttl, data)
        self._cache.move_to_end(key)
        same = [k for k in self._cache if _guest_key(k) == _guest_key(key)]
        for old in same[:max(0, len(same) - CACHE_LIMIT)]:
            del self._cache[old]    # CACHE_LIMIT per view, oldest first: a guest's reads never evict the owner's
        return data

    def _gated(self, fetch):
        """#1320 a guest view's KIS call: GUEST_PARALLEL at a time (per loop)."""
        async def gated():
            loop = asyncio.get_running_loop()
            if self._guest_loop is not loop:
                self._guest_gate, self._guest_loop = asyncio.Semaphore(GUEST_PARALLEL), loop
            async with self._guest_gate:
                return await fetch()
        return gated

    async def _fetch_daily(self, code: str, session: date) -> tuple[dict, float]:
        params = {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code,
                  "FID_INPUT_DATE_1": session.strftime("%Y%m%d"), "FID_ORG_ADJ_PRC": "", "FID_ETC_CLS_CODE": ""}
        body, at = await self._flow.call(DAILY_PATH, DAILY_TR, params)
        rows = parse_daily(body, session)
        final = bool(rows) and rows[0]["date"] == session.isoformat() and _final(session, at)
        return {"ticker": code, "rows": rows, "fetched_at": at.isoformat()}, FINAL_TTL if final else PENDING_TTL

    async def _fetch_intraday(self, code: str, session: date) -> tuple[dict, float]:
        params = {"MKSC_SHRN_ISCD": code}
        body, at = await self._flow.call(INTRADAY_PATH, INTRADAY_TR, params)
        return {"ticker": code, "slots": parse_intraday(body), "fetched_at": at.isoformat()}, INTRADAY_TTL
