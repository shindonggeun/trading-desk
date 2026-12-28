"""One KOSPI stock's futures per day: open interest, its change, volume and the front month's basis (#1452).

Read from ``krx_daily`` only (#601 stores KRX OPEN API's end-of-day ``eqsfu_stk_bydd_trd`` rows; nothing here
calls KRX, nothing is derived or cached). The rows carry no stock code, only the product's name ("삼성전자 선물"),
so a wrong link is the way these numbers could lie (docs/krx.md):

- A product belongs to a stock when its name without the last "선물" is exactly the name of that one ``.KS``
  listing (desk.universe) - never a part of it, never the nearest. SPOT_PRC must also be the stock's own daily
  close on one of the newest days both have; ``check`` takes those closes from the caller.
- When no product has the stock's name, the products no listing has the name of are compared by price: one that
  trades at this stock's closes means the names differ (``name_mismatch``), not that there are no futures.
  Nothing is shown from a product that was only guessed.
- The history ends at the first stored day without the product, and at days not stored with no contract the same
  on both sides: the same name further back can have been another company's.
- Months, expiries and the front month are desk.futures_oi's; a sum with a value missing is no sum. ``oi_change`` counts the contracts listed on
  both days, so the day after an expiry is no fall; it is empty when the trading day before is not stored, and
  when the contracts were adjusted in between (a split: another multiplier or code, or a move no trading day can
  make), as the count is then in another unit.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from datetime import date, datetime
from functools import lru_cache
from typing import NamedTuple

from sqlalchemy import and_, func, select
from sqlalchemy.engine import Connection, Engine

from . import krx, market_calendar
from .db import instruments, krx_daily, krx_days
from .futures_oi import ROLL_DAYS, contract_month, days_left, expiry_of, front
from .universe import KR_SUFFIX, name_key

log = logging.getLogger(__name__)

API = "eqsfu_stk_bydd_trd"
MAX_DAYS = 120
CLOSES_SEC = 6.0                 # the route's wait for the stock's own daily closes
CHECK_SPAN = 10                  # stored days searched for days both sides have ...
LINK_DAYS = 5                    # ... one of the newest 5 must agree (closes are adjusted: those before a split differ)
MISMATCH_DAYS = 2                # ... and a product of another name must agree on each of the newest 2
CLOSE_TOLERANCE = 0.5            # won
BARS_MAX = 200                   # one page of the broker's daily bars
PRICE_LIMIT = 0.305              # KRX's daily limit is 30%; the rest is rounding
LARGEST = 1e18                   # a price or a count past this is no real one
# #1463 a spread as KRX names it ("삼성전자   SP 2701-2702 "), YYYYMM too: the word SP, then two months
SPREAD_RE = re.compile(r"\sSP\s+(?:20)?\d{2}(?:0[1-9]|1[0-2])\s*-\s*(?:20)?\d{2}(?:0[1-9]|1[0-2])(?!\d)")
LOG_NAMES = 50                   # names one log line holds at most

_PRODUCT = func.replace(krx_daily.c.payload["PROD_NM"].as_string(), " ", "")
_KOSPI = instruments.c.yahoo.like(f"%{KR_SUFFIX['KOSPI']}")
_expiry = lru_cache(maxsize=128)(expiry_of)


class Read(NamedTuple):
    body: dict                                 # the answer, before check()
    spots: dict[str, dict[date, set[float]]]   # the products to check -> SPOT_PRC per day
    bars: int                                  # daily bars check() needs; 0: none


def _number(value: object, least: float = 0.0) -> float | None:
    x = krx.num(value)
    return x if x is not None and least <= x < LARGEST else None      # False for NaN too


def _price(value: object) -> float | None:
    return _number(value, 0.001)


def _night(row: dict) -> bool:
    return krx.NIGHT in str(row.get("MKT_NM") or "")


def product_key(product: str) -> str | None:
    """The name a product's stock must have, as desk.universe compares names; None for no "... 선물"."""
    name = product.strip()
    return name_key(name.removesuffix("선물")) if name.endswith("선물") else None


def _total(values: Iterable[float | None]) -> float | None:
    """The sum; None when a value is missing - the sum of the rest would pass for all of it."""
    vals = list(values)
    return sum(vals) if vals and None not in vals else None


def contracts(rows: Iterable[dict]) -> list[dict]:
    """One day's contracts of one product, the nearest month first and the larger open interest first within a
    month (an adjusted contract and the new standard one share a month). A spread is no contract; any other name
    without its one month could be any of them, so the day has no contracts that can be read."""
    out: dict[str, dict] = {}
    for r in rows:
        name = str(r.get("ISU_NM") or "")
        if SPREAD_RE.search(name):
            continue
        month = contract_month(name)
        if month is None:
            return []
        code = str(r.get("ISU_CD") or "").strip()
        c = {"month": month, "expiry": _expiry(*month), "code": code,
             "name": "".join(name.split()),          # with the multiplier KRX may end it with
             "oi": _number(r.get("ACC_OPNINT_QTY")), "volume": _number(r.get("ACC_TRDVOL")),
             "settle": _price(r.get("SETL_PRC")), "spot": _price(r.get("SPOT_PRC"))}
        if code not in out or (c["oi"] or 0) > (out[code]["oi"] or 0):
            out[code] = c
    return sorted(out.values(), key=lambda c: (c["expiry"], -(c["oi"] or 0), c["code"]))


def _spot(listed: list[dict], day: date) -> float | None:
    f = front(listed, day)
    return f["spot"] if f else None


def _adjusted(now: list[dict], before: list[dict], spot: float | None, spot_before: float | None) -> bool:
    if spot is not None and spot_before is not None and abs(spot / spot_before - 1) > PRICE_LIMIT:
        return True

    def terms(listed: list[dict]) -> dict[tuple[int, int], set[tuple[str, str]]]:
        out: dict[tuple[int, int], set[tuple[str, str]]] = {}
        for c in listed:
            out.setdefault(c["month"], set()).add((c["code"], c["name"]))
        return out

    a, b = terms(now), terms(before)
    return any(a[month] != b[month] for month in a.keys() & b.keys())


def _change(by_day: dict[date, list[dict]], stored: set[date], day: date) -> tuple[int | None, str | None, bool]:
    """(the open interest's change over the trading day before, why there is none, whether the contracts were
    adjusted in between)."""
    prev = market_calendar.previous_open("kr", day)
    if prev not in stored:                 # not collected, or stored with 0 rows: which of the two is not known
        return None, "missing_day", False
    if prev not in by_day:
        return None, "new_listing", False
    now, before = by_day[day], by_day[prev]
    if not now or not before:              # rows, but no name with a month in it
        return None, "missing_value", False
    if _adjusted(now, before, _spot(now, day), _spot(before, prev)):
        return None, "adjusted", True
    was = {c["code"]: c["oi"] for c in before}
    both = [(c["oi"], was[c["code"]]) for c in now if c["code"] in was]
    if not both:
        return None, "new_listing", False
    diff = _total(None if a is None or b is None else a - b for a, b in both)
    return (None, "missing_value", False) if diff is None else (round(diff), None, False)


def _run(by_day: dict[date, list[dict]], stored: list[date]) -> list[date]:
    """The newest of the ``stored`` days (newest first) that are one product's."""
    out: list[date] = []
    for day in stored:
        if day not in by_day:
            break
        if out and market_calendar.previous_open("kr", out[-1]) != day:       # days between them are not stored
            now, before = ({c["code"] for c in by_day[d]} for d in (out[-1], day))
            if now and before and not now & before:
                break
        out.append(day)
    return out


def _item(by_day: dict[date, list[dict]], stored: set[date], day: date) -> dict:
    listed = by_day[day]
    f = front(listed, day)
    spot, settle = (f["spot"], f["settle"]) if f else (None, None)
    of_month = [c["oi"] for c in listed if f and c["month"] == f["month"]]
    if len(of_month) > 1 and None in of_month:             # which of the two is the larger one is not known
        settle = None
    oi, volume = _total(c["oi"] for c in listed), _total(c["volume"] for c in listed)
    change, why, adjusted = _change(by_day, stored, day)
    basis = None if spot is None or settle is None else settle - spot
    return {"date": day.isoformat(), "spot": spot,
            "oi": None if oi is None else round(oi), "oi_change": change, "change_reason": why, "adjusted": adjusted,
            "volume": None if volume is None else round(volume), "contracts": len(listed),
            "expiry": f["expiry"].isoformat() if f else None, "settle": settle,
            "basis": None if basis is None else round(basis, 2) + 0.0,       # + 0.0: never -0.0
            "basis_pct": None if basis is None else round(basis / spot * 100, 2) + 0.0,
            # the calendar days first: a month far off is not counted day by day
            "rolling": f is not None and (f["expiry"] - day).days <= 30 and days_left(day, f["expiry"]) <= ROLL_DAYS}


def _products(conn: Connection, day: date) -> dict[str, str]:
    """The day's products: the name without spaces (as _PRODUCT compares it) -> as KRX wrote it."""
    names = conn.execute(select(krx_daily.c.payload["PROD_NM"].as_string(), krx_daily.c.payload["MKT_NM"].as_string())
                         .where(and_(krx_daily.c.api == API, krx_daily.c.bas_dd == day)).distinct()).all()
    return {name.replace(" ", ""): name.strip() for name, market in sorted((n, m or "") for n, m in names if n)
            if krx.NIGHT not in market}


def _listings(conn: Connection, keys: Iterable[str | None]) -> dict[str, int]:
    """How many KOSPI listings have each of these names; a name none has is left out."""
    rows = conn.execute(select(instruments.c.name_key, func.count()).where(
        _KOSPI, instruments.c.name_key.in_(sorted({k for k in keys if k}))).group_by(instruments.c.name_key))
    return {key: n for key, n in rows}


def _rows(conn: Connection, products: Iterable[str], days: list[date]) -> dict[str, dict[date, list[dict]]]:
    """These products' rows on ``days`` (newest first): {product without spaces: {day: rows}}, no night rows."""
    out: dict[str, dict[date, list[dict]]] = {}
    for product, day, payload in conn.execute(
            select(_PRODUCT, krx_daily.c.bas_dd, krx_daily.c.payload).where(and_(
                krx_daily.c.api == API, krx_daily.c.bas_dd >= days[-1], krx_daily.c.bas_dd <= days[0],
                _PRODUCT.in_(sorted(products))))):
        if not _night(payload):
            out.setdefault(product, {}).setdefault(day, []).append(payload)
    return out


def _stored(conn: Connection, today: date, n: int) -> list[date]:
    return list(conn.execute(select(krx_days.c.bas_dd).where(and_(
        krx_days.c.api == API, krx_days.c.rows > 0, krx_days.c.bas_dd <= today))
        .order_by(krx_days.c.bas_dd.desc()).limit(n)).scalars())


def read(engine: Engine, ticker: str, days: int, at: datetime, stale_reason: Callable[[], str]) -> Read:
    """GET /api/stock/futures' body from the stored rows, and what check() still has to compare. ``ticker``: a
    ``.KS`` / ``.KQ`` one; ``stale_reason``: krx.stale_reason for API, asked only when the newest day is missing."""
    body = {"ticker": ticker, "name": None, "status": "collecting", "reason": None, "source": "krx", "product": None,
            "verified": False, "as_of": None, "expected": None, "stale": False, "stale_reason": None, "items": []}

    def unmapped(reason: str) -> Read:
        return Read({**body, "status": "unmapped", "reason": reason}, {}, 0)

    rows: dict[str, dict[date, list[dict]]] = {}           # the stock's product's, else those no listing has the name of
    same_name, mine = 0, []
    with engine.connect() as conn:
        stock = conn.execute(select(instruments.c.name, instruments.c.name_key)
                             .where(instruments.c.yahoo == ticker)).first()
        body["name"] = stock.name if stock else None
        if ticker.endswith(KR_SUFFIX["KOSDAQ"]):           # another KRX service, not collected
            return unmapped("kosdaq")
        stored = _stored(conn, krx.kst_today(at), max(days + 1, CHECK_SPAN))
        closed = set(conn.execute(select(krx_days.c.bas_dd).where(
            and_(krx_days.c.api == API, krx_days.c.rows == 0))).scalars())
        if stored and stock:
            products = _products(conn, stored[0])
            keys = {product: product_key(name) for product, name in products.items()}
            listed = _listings(conn, [stock.name_key, *keys.values()])
            same_name = listed.get(stock.name_key, 0)
            mine = [product for product, key in keys.items() if key == stock.name_key]
            if same_name == 1:
                rows = (_rows(conn, mine, stored) if mine else
                        _rows(conn, [p for p, key in keys.items() if key not in listed], stored[:CHECK_SPAN]))
    expected = krx.expected_day(at, closed)
    body.update(as_of=stored[0].isoformat() if stored else None, expected=expected.isoformat(),
                stale=not stored or stored[0] < expected)
    if body["stale"]:
        body["stale_reason"] = stale_reason()
    if not stored:
        no_key = body["stale_reason"] == "no_key"
        return Read({**body, "status": "no_key" if no_key else "collecting",
                     "reason": None if no_key else body["stale_reason"]}, {}, 0)
    if stock is None:
        return unmapped("no_name")
    if same_name != 1:
        return unmapped("ambiguous_name")
    if mine:
        by_day: dict[date, list[dict]] = {}
        for got in rows.values():
            for day, payloads in got.items():
                by_day.setdefault(day, []).extend(payloads)
        by_day = {day: contracts(payloads) for day, payloads in by_day.items()}
        run = _run(by_day, stored)
        body.update(status="ok", product=products[mine[0]],
                    items=[_item(by_day, set(stored), day) for day in run[:days]])
        spots = {mine[0]: {day: {spot} for day in run[:CHECK_SPAN]
                           if (spot := _spot(by_day.get(day, []), day)) is not None}}
    else:
        body["status"] = "no_futures"
        spots = {product: {day: prices for day, payloads in got.items()
                           if (prices := {p for r in payloads if (p := _price(r.get("SPOT_PRC"))) is not None})}
                 for product, got in rows.items()}
    first = min((day for prices in spots.values() for day in prices), default=None)
    bars = min(len(krx.open_days(first, krx.kst_today(at))) + 1, BARS_MAX) if first else 0
    return Read(body, spots, bars)


def closes(bars: Iterable[dict]) -> dict[date, float]:
    """A Korean stock's daily bars (desk.prices) as {the market's date: close}."""
    return {market_calendar.bar_day(b["at"], True): close for b in bars
            if (close := _price(b.get("close"))) is not None}


def check(found: Read, own: dict[date, float] | None) -> dict:
    """The answer once the products' SPOT_PRC is held against the stock's own closes; None or no day in common:
    could not be compared."""
    body, own = found.body, own or {}

    def agree(spots: dict[date, set[float]], n: int) -> list[bool]:
        return [any(abs(spot - own[day]) <= CLOSE_TOLERANCE for spot in spots[day])
                for day in sorted(spots.keys() & own.keys(), reverse=True)[:n]]

    if body["status"] == "ok":
        same = [ok for spots in found.spots.values() for ok in agree(spots, LINK_DAYS)]
        if same and not any(same):
            return {**body, "status": "unmapped", "reason": "price_mismatch", "product": None, "items": []}
        return {**body, "verified": any(same)}
    told = [agree(spots, MISMATCH_DAYS) for spots in found.spots.values()]
    if any(same and all(same) for same in told):
        return {**body, "status": "unmapped", "reason": "name_mismatch"}
    if not all(told):
        return {**body, "status": "unmapped", "reason": "unchecked"}
    return body


def log_unlinked(engine: Engine) -> None:
    """The newest stored day's products that have no one KOSPI listing of their name, and those with a row that
    cannot be read, for the log - once after a collecting pass, never per request."""
    with engine.connect() as conn:
        if not (stored := _stored(conn, date.max, 1)):
            return
        if conn.execute(select(instruments.c.symbol).where(_KOSPI).limit(1)).first() is None:
            return                                         # no listing yet: every product would be named
        products = _products(conn, stored[0])
        keys = {product: product_key(name) for product, name in products.items()}
        listed = _listings(conn, keys.values())
        rows = _rows(conn, products, stored)

    def told(names: list[str]) -> str:                     # KRX's text: quoted, so that it stays on its line
        return ", ".join(repr(products[p][:40]) for p in names[:LOG_NAMES]) + (", ..." if len(names) > LOG_NAMES else "")

    loose = [p for p, key in keys.items() if listed.get(key) != 1]
    if loose:
        log.warning("krx %s %s: %d of %d product(s) have no one KOSPI listing of their name: %s", API, stored[0],
                    len(loose), len(products), told(loose))
    by_product = {p: contracts(rows.get(p, {}).get(stored[0], [])) for p in products}
    unread = [p for p, got in by_product.items() if not got or any(c["oi"] is None or c["volume"] is None for c in got)]
    if unread:
        log.warning("krx %s %s: no contract month (ISU_NM), open interest or volume read for %d of %d product(s): %s", API, stored[0],
                    len(unread), len(products), told(unread))
