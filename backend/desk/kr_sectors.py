"""KRX sector indices: 1 · 5 · 20-day returns, the excess over KRX 300 and the traded value (#1451).

Read from ``krx_daily`` only (#601 stores KRX OPEN API's end-of-day ``krx_dd_trd`` rows; nothing here calls
KRX). The ways a number could lie are closed off (docs/krx.md):

- A day is a stored day with rows, and only days that follow each other trading day by trading day count
  (krx.consecutive_days). When a trading day was never collected, what lies behind it gives no value -
  never two days' move said as one. The closes must also have moved by KRX's own change over the session
  before (CMPPREVDD_IDX): when most did not, a session in between is not stored (KRX answered it empty for
  krx.EMPTY_AFTER_DAYS, or the calendar took it for a holiday), and it counts as never collected.
- A close or a traded value that is empty, "-", 0, NaN or absurdly large is no value, never a 0.
- An index is taken by its exact name, so another series' index of the same sector ("KRX 300 정보기술") is
  never read as the sector's own. When KRX renames an index its cells turn ``missing_row`` until the other
  name is added to SECTORS.

Every empty cell carries a reason: ``missing_row`` (this index has no row, or no value that
compares, on a day the cell needs), ``missing_day`` (a trading day before that was never collected, or came empty), ``short_history`` (nothing older is
stored), ``no_benchmark`` (the return is there, KRX 300's is not).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from itertools import pairwise
from typing import NamedTuple

from sqlalchemy import and_, select
from sqlalchemy.engine import Engine

from . import krx
from .db import krx_daily, krx_days

API = "krx_dd_trd"
BENCHMARK = "KRX 300"
HORIZONS = (1, 5, 20)            # trading days
SMALLEST, LARGEST = 0.001, 1e18  # a close (points) or a traded value (won) outside is no real one
CLOSE_TOLERANCE = 0.015          # points: KRX rounds a close and its change to 0.01 each
AVG_DAYS = 20                    # the average traded value: the days before the latest one, as playbook's vol_x

# The sectors in the order they are shown -> other names KRX gave the same index (a rename), written as KRX
# writes them. Only names seen in real rows belong here.
SECTORS: dict[str, tuple[str, ...]] = {name: () for name in (
    "자동차", "반도체", "헬스케어", "은행", "에너지화학", "철강", "방송통신", "건설", "증권", "기계장비", "보험",
    "운송", "경기소비재", "필수소비재", "K콘텐츠", "정보기술", "유틸리티")}


class Row(NamedTuple):
    index: str                   # IDX_NM as KRX wrote it
    close: float | None
    value: float | None          # traded value, won
    move: float | None = None    # |KRX's own change| over the session before; the sign it writes is not on record


def _bare(index_name: str) -> str:
    """IDX_NM without spaces and without one leading "KRX": whether KRX writes "KRX 반도체" or "반도체" for the
    sector index is not on record, so both read the same. "KRX 300 정보기술" stays "300정보기술"."""
    return "".join(index_name.split()).removeprefix("KRX")


def _positive(value: object) -> float | None:
    x = krx.num(value)
    return x if x is not None and SMALLEST <= x < LARGEST else None      # False for NaN too


def _by_name(rows: Iterable[tuple[date, str, dict]], sectors: Mapping[str, Sequence[str]],
             ) -> dict[str, dict[date, Row]]:
    """The benchmark's and each sector's row per day. A day with two rows for one name has none: which of
    them is the index is not known."""
    wanted = {_bare(n): name for name, others in {BENCHMARK: (), **sectors}.items() for n in (name, *others)}
    out: dict[str, dict[date, Row]] = {name: {} for name in wanted.values()}
    twice = set()
    for day, index, payload in rows:
        name = wanted.get(_bare(index))
        if name is None:
            continue
        if day in out[name]:
            twice.add((name, day))
        change = krx.num(payload.get("CMPPREVDD_IDX"))
        out[name][day] = Row(index, _positive(payload.get("CLSPRC_IDX")), _positive(payload.get("ACC_TRDVAL")),
                             abs(change) if change is not None and abs(change) < LARGEST else None)
    for name, day in twice:
        del out[name][day]
    return out


def _sound(days: list[date], closed: set[date], got: dict[str, dict[date, Row]]) -> tuple[list[date], dict[str, int]]:
    """``days`` (newest first) up to the first two with a session between them that is not stored, and per index
    how many of its closes can be compared. Between two stored days a close must have moved by what KRX wrote on
    the later one (Row.move). When at least half of the indices did not, a session is missing; when fewer, those
    have a correction or a new base of their own, and only their closes behind it are left out. Rows that cannot
    tell (no change, no index on both days) end the run only across a 0-row day - no value rather than a wrong one."""
    usable: dict[str, int] = {}
    for i, (day, prev) in enumerate(pairwise(days)):
        off, told = [], 0
        for name, rows in got.items():
            now, before = rows.get(day), rows.get(prev)
            if now is None or before is None or None in (now.close, now.move, before.close):
                continue
            told += 1
            if abs(abs(now.close - before.close) - now.move) > CLOSE_TOLERANCE:
                off.append(name)
        if (len(off) * 2 >= told) if told else any(prev < c < day for c in closed):
            return days[:i + 1], usable
        for name in off:
            usable.setdefault(name, i + 1)
    return days, usable


def _round(x: float) -> float:
    return round(x, 2) + 0.0     # + 0.0: a tiny fall is 0.0, not -0.0


def _change(closes: Sequence[float | None], n: int, short: str) -> tuple[float | None, str | None]:
    """(the return over n trading days in %, unrounded; why there is none). ``closes``: newest first, one per
    consecutive trading day; ``short``: why there are no more of them."""
    if closes[0] is None:
        return None, "missing_row"
    if len(closes) <= n:
        return None, short
    if closes[n] is None:
        return None, "missing_row"
    return (closes[0] / closes[n] - 1) * 100, None


def _excess(change: tuple[float | None, str | None], bench: float | None) -> dict:
    pct, why = change
    if pct is None:
        return {"pct": None, "excess_pct": None, "reason": why}
    if bench is None:
        return {"pct": _round(pct), "excess_pct": None, "reason": "no_benchmark"}
    return {"pct": _round(pct), "excess_pct": _round(pct - bench), "reason": None}


def _traded(values: Sequence[float | None], short: str) -> dict:
    """The latest day's traded value against the average of the AVG_DAYS trading days before it."""
    now, before = values[0], values[1:AVG_DAYS + 1]
    avg = why = None
    if len(before) < AVG_DAYS:
        why = short
    elif any(v is None for v in before):
        why = "missing_row"
    else:
        avg = sum(before) / AVG_DAYS
    if now is None:
        why = "missing_row"
    return {"krw": None if now is None else round(now), "avg20_krw": None if avg is None else round(avg),
            "ratio": None if now is None or avg is None else round(now / avg, 2), "reason": why}


def expected_day(at: datetime, closed: set[date]) -> date:
    """The newest trading day whose rows KRX has published by ``at``; ``closed``: the days stored with 0 rows."""
    day = krx.prev_trading_day(krx.kst_today(at), closed)
    while krx.ready_at(day) > at:
        day = krx.prev_trading_day(day, closed)
    return day


def stale_reason(settings, key_usable: bool, refusal: str | None) -> str:
    """Why the expected day is not stored. ``key_usable``: krx.Client.enabled; ``refusal``: the reason KRX
    refused API for lately (krx.Refused), None when it did not."""
    if off := krx.off_reason(settings):
        return off
    if not key_usable or refusal == "key":
        return "key_error"
    return {"service": "not_approved", "unknown": "refused"}.get(refusal, "not_collected")


def view(engine: Engine, at: datetime, sectors: Mapping[str, Sequence[str]] = SECTORS) -> dict:
    """GET /api/market/kr-sectors' body from the stored rows; ``reason`` is left None for the caller, which
    knows the collector's state (stale_reason)."""
    with engine.connect() as conn:
        days = krx.consecutive_days(conn, API, krx.kst_today(at), max(*HORIZONS, AVG_DAYS) + 1)
        closed = set(conn.execute(select(krx_days.c.bas_dd).where(
            and_(krx_days.c.api == API, krx_days.c.rows == 0))).scalars())
        older, rows = None, []
        if days:
            older = conn.execute(select(krx_days.c.bas_dd).where(and_(
                krx_days.c.api == API, krx_days.c.rows > 0, krx_days.c.bas_dd < days[-1])).limit(1)).first()
            rows = conn.execute(select(krx_daily.c.bas_dd, krx_daily.c.code, krx_daily.c.payload).where(
                and_(krx_daily.c.api == API, krx_daily.c.bas_dd.in_(days)))).all()
    expected = expected_day(at, closed)
    body = {"as_of": None, "expected": expected.isoformat(), "stale": True, "reason": None, "source": "krx",
            "benchmark": None, "items": []}
    if not days:
        return body
    got = _by_name(rows, sectors)
    sound, usable = _sound(days, closed, got)
    short = "missing_day" if older or len(sound) < len(days) else "short_history"
    days = sound
    absent = Row("", None, None)

    def changes(name: str) -> dict[int, tuple[float | None, str | None]]:
        upto = usable.get(name, len(days))
        closes = [got[name].get(d, absent).close if i < upto else None for i, d in enumerate(days)]
        return {n: _change(closes, n, short) for n in HORIZONS}

    bench = changes(BENCHMARK)
    items = []
    for name in sectors:
        latest = got[name].get(days[0])
        items.append({
            "name": name, "index": latest.index if latest else None,
            "returns": {f"{n}d": _excess(change, bench[n][0]) for n, change in changes(name).items()},
            "value": _traded([got[name].get(d, absent).value for d in days], short)})
    return {**body, "as_of": days[0].isoformat(), "stale": days[0] < expected,
            "benchmark": {"name": BENCHMARK, "returns": {
                f"{n}d": {"pct": None if pct is None else _round(pct), "reason": why}
                for n, (pct, why) in bench.items()}},
            "items": items}
