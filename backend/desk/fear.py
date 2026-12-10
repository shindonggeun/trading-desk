"""Fear gauges in one place (#462): the VIX, CNN's Fear & Greed, the VKOSPI and the crypto Fear & Greed.

Each item gives its value, a band (extreme fear .. extreme greed), the value a day and a week before,
where it came from and when. Sources need no key; each is cached on its own and one that fails comes
back as that item's ``error`` (the others are still served).

- VIX: Yahoo ``^VIX`` daily closes (as desk.risk_regime reads it). High is fear, so its band runs the
  other way from the 0-100 indexes.
- CNN Fear & Greed: the public graph data behind cnn.com/markets/fear-and-greed (0-100).
- VKOSPI (#486): the KIS Open API domestic index daily price (the KIS keys desk.futures_flow already
  uses) for KRX index code 0503 "VKOSPI" (KIS' index master idxcode.mst: ``0`` + ``0503`` + name;
  KOSPI200 is 2001 there, matching KIS' own samples). Yahoo has no ^VKOSPI. Without KIS keys it stays
  ``value: null`` with the reason when no fallback is available.
  When KIS is missing or fails, an estimate stands in (#486): KOSPI200's 20-session realised volatility
  (annualised %, read on KODEX 200 069500.KS - Yahoo keeps no ^KS200 history) times ESTIMATE_SCALE,
  named "VKOSPI(추정)" with the method as its source and ``estimated`` listing the estimated fields.
  A KIS answer missing the day or week before gets those two from the estimate, listed the same way.
  #602 the real history comes first: KRX's derivative indexes (``drvprod_dd_trd``, collected by desk.krx
  into krx_daily) carry the VKOSPI's close for every past session. KIS still gives today's value; the
  day and week before KIS lacks come from KRX before the estimate; without KIS (no keys, or failing) the
  last KRX close stands in, dated its session. The estimate is left for when neither has a value.
  ``origin`` says where each of value · prev_day · prev_week came from (kis · krx · estimate) and
  ``relative`` compares each period only with confirmed closes, with a reason when it cannot. #1323 a KRX
  close is confirmed when KRX publishes it (krx.ready_at, the next session's 08:30), a KIS close once the
  session's derivatives close plus KIS_SETTLE has passed; today's value while the session trades is ranked
  against the confirmed closes as ``provisional``.
- Crypto Fear & Greed: alternative.me (0-100, daily).
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import and_, select
from sqlalchemy.engine import Engine

from . import krx, market_calendar

log = logging.getLogger(__name__)
KST = ZoneInfo("Asia/Seoul")

CNN_URL = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
CRYPTO_URL = "https://api.alternative.me/fng/"
# CNN answers a bare client with 418; a browser-like agent is enough (no account, no key)
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/120.0 Safari/537.36", "Accept": "application/json"}
TIMEOUT_SEC = 15.0
TTL_SEC = {"vix": 15 * 60, "cnn": 30 * 60, "vkospi": 15 * 60, "crypto": 60 * 60}
# #486 KIS domestic index daily price (FHPUP02120000): output1 = the index now, output2 = daily closes, newest first
KIS_INDEX_DAILY_PATH = "/uapi/domestic-stock/v1/quotations/inquire-index-daily-price"
KIS_INDEX_DAILY_TR = "FHPUP02120000"
VKOSPI_CODE = "0503"
NO_SOURCE = "한국투자증권 키가 없어 VKOSPI 를 받지 않음(야후에는 ^VKOSPI 가 없음)"
FAIL_TTL_SEC = 120.0
# #486 the stand-in when KIS gives no VKOSPI: KOSPI200's realised volatility. KODEX 200 tracks KOSPI200
# (Yahoo's ^KS200 has one bar, no history). ESTIMATE_SCALE: the VKOSPI KIS gave in production on
# 2026-11-17 / the day before / a week before (53.81 · 52.64 · 58.19) over this estimate on those days
# (58.22 · 58.57 · 65.67) is 0.92 · 0.90 · 0.89. That is a stormy market; in a calm one the implied
# volatility usually sits above the realised, so the estimate then reads low - it is named an estimate.
# The closes are unadjusted (desk.prices): KODEX 200's distribution days (end of Jan · Apr · Jul · Oct)
# drop the price by the payout, a return that is not volatility and lifts a calm month's estimate.
# KIS is asked first and the estimate only after it fails; asking both at once would shorten that wait.
ESTIMATE_SYMBOL = "069500.KS"
ESTIMATE_DAYS = 20
ESTIMATE_SCALE = 0.9
ESTIMATE_NAME = "VKOSPI(추정)"
ESTIMATE_SOURCE = f"추정: KODEX 200 {ESTIMATE_DAYS}거래일 실현 변동성(연율 %) × {ESTIMATE_SCALE}"

# #602 the VKOSPI's real daily closes: KRX's derivative indexes (desk.krx, krx_daily). The row's code is
# its IDX_NM, "코스피 200 변동성지수"; public clients also match it without the spaces, so it is compared
# with every space taken out (SQL narrows to the names holding KRX_LIKE first).
KRX_API = "drvprod_dd_trd"
KRX_NAME = "코스피200변동성지수"
KRX_LIKE = "%변동성%"
KRX_SOURCE = "KRX 파생상품지수 종가(코스피 200 변동성지수)"
HISTORY_DAYS = 400                 # calendar days read: a year of sessions and then some
HISTORY_TTL_SEC = 60 * 60          # end-of-day rows, collected once a morning
KRX_STALE_DAYS = 10                # a last KRX close older than this does not stand in for KIS
PCT_WINDOW = 252                   # exchange sessions in the percentile, including the observation
PCT_MIN = 200                      # fewer past closes than this: no percentile
ORIGIN_KO = {"kis": "한국투자증권", "krx": "KRX", "estimate": "추정"}
# #1267 without a KRX key the year of closes is paged back from KIS' index daily price (about 30 sessions a page):
# one pass a KIS_HISTORY_TTL_SEC, a pause between pages and EGW00201 (calls a second, #1223) asked again
KIS_HISTORY_TTL_SEC = 6 * 60 * 60
KIS_PAGE_GAP_SEC = 0.6
KIS_MAX_PAGES = 14
KIS_RATE_CODE = "EGW00201"
KIS_RATE_TRIES = 4
KIS_RATE_RETRY_SEC = 1.0
# #1323 a KIS daily close is final once the session's derivatives (the VKOSPI's options) close and this has passed
KIS_SETTLE = timedelta(minutes=15)

BANDS = ("extreme_fear", "fear", "neutral", "greed", "extreme_greed")
BAND_KO = {"extreme_fear": "극단적 공포", "fear": "공포", "neutral": "중립", "greed": "탐욕",
           "extreme_greed": "극단적 탐욕"}
INDEX_EDGES = (25.0, 45.0, 56.0, 76.0)    # 0-100 indexes (CNN's own cut points): below 25 extreme fear ...
VIX_EDGES = (30.0, 22.0, 17.0, 12.0)      # VIX: above 30 extreme fear, above 22 fear, above 17 neutral ...


def band_of(key: str, value: float | None) -> str | None:
    if value is None or key == "vkospi":
        return None
    if key == "vix":                       # volatility: higher = more fear
        for band, edge in zip(BANDS, VIX_EDGES, strict=False):
            if value > edge:
                return band
        return BANDS[-1]
    for band, edge in zip(BANDS, INDEX_EDGES, strict=False):
        if value < edge:
            return band
    return BANDS[-1]


def _item(key: str, name: str, source: str, value=None, prev_day=None, prev_week=None, as_of=None,
          error: str | None = None) -> dict:
    r = (lambda v: None if v is None else round(float(v), 2))
    band = band_of(key, None if value is None else float(value))
    out = {"key": key, "name": name, "value": r(value), "band": band, "band_ko": BAND_KO.get(band or ""),
           "prev_day": r(prev_day), "prev_week": r(prev_week), "source": source, "as_of": as_of}
    if error:
        out["error"] = error
    return out


def vix(candles: Callable) -> dict:
    """``candles(symbol, interval, count)`` -> bars with ``at`` and ``close`` (desk.prices)."""
    bars = [b for b in candles("^VIX", "1d", 10) if b.close]
    if not bars:
        raise ValueError("no ^VIX bars")
    closes = [b.close for b in bars]
    return _item("vix", "VIX", "Yahoo ^VIX", closes[-1], closes[-2] if len(closes) > 1 else None,
                 closes[-6] if len(closes) > 5 else None, bars[-1].at)


def parse_cnn(payload: dict) -> dict:
    fg = (payload or {}).get("fear_and_greed") or {}
    if fg.get("score") is None:
        raise ValueError("no fear_and_greed score")
    return _item("cnn", "CNN 공포탐욕", "CNN Fear & Greed", fg["score"], fg.get("previous_close"),
                 fg.get("previous_1_week"), fg.get("timestamp"))


def parse_crypto(payload: dict) -> dict:
    data = (payload or {}).get("data") or []
    if not data:
        raise ValueError("no data")
    def at(i):
        return float(data[i]["value"]) if len(data) > i else None
    stamp = datetime.fromtimestamp(int(data[0]["timestamp"]), UTC).isoformat()
    return _item("crypto", "암호화폐 공포탐욕", "alternative.me Crypto Fear & Greed", at(0), at(1), at(7), stamp)


def _no_vkospi(source: str, why: str) -> dict:
    """The VKOSPI item without a value: ``origin`` and ``percentile_1y`` are there all the same (#602)."""
    return {**_item("vkospi", "VKOSPI", source, error=why), "origin": {}, "percentile_1y": None}


def vkospi() -> dict:
    """No KIS: the item with the reason (the card shows "출처 없음")."""
    return _no_vkospi("없음", NO_SOURCE)


def _num(v) -> float | None:
    try:
        x = float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) and x > 0 else None


def _previous_sessions(day: date, count: int) -> list[date]:
    sessions = []
    for _ in range(count):
        day = market_calendar.previous_open("kr", day)
        sessions.append(day)
    return sessions


def _field_days(day: date) -> dict[str, date]:
    previous = _previous_sessions(day, 5)
    return {"value": day, "prev_day": previous[0], "prev_week": previous[4]}


def parse_vkospi(body: dict, through: date | None = None) -> dict:
    """KIS FHPUP02120000 for code 0503: the index now (output1, the last close after the bell or on a
    holiday) and the daily closes (output2) - the day before and five sessions before."""
    now = _num(((body or {}).get("output1") or {}).get("bstp_nmix_prpr"))
    closes: dict[date, float] = {}
    for row in (body or {}).get("output2") or []:
        d, close = str(row.get("stck_bsop_date") or ""), _num(row.get("bstp_nmix_prpr"))
        if len(d) != 8 or not d.isdigit() or close is None:
            continue
        try:
            day = date.fromisoformat(d)
        except ValueError:
            continue
        if (through is None or day <= through) and market_calendar.is_open("kr", day):
            closes[day] = close
    latest = max(closes, default=None)
    if now is None and latest is not None:
        now = closes[latest]
    if now is None:
        raise ValueError("no VKOSPI value")
    field_days = _field_days(latest) if latest is not None else {}
    item = _item("vkospi", "VKOSPI", "한국투자증권 지수 일별 시세(0503)", now,
                 closes.get(field_days.get("prev_day")), closes.get(field_days.get("prev_week")),
                 latest.isoformat() if latest else None)
    if latest is not None and now != closes[latest]:
        item["_undated_current"] = True  # output1 alone does not establish a session for this value
    return item


async def vkospi_kis(rest, today: str | None = None) -> dict:
    """``rest`` is desk.futures_flow.KisRest (keys never leave it; its errors carry codes only)."""
    today = today or datetime.now(UTC).astimezone(KST).strftime("%Y%m%d")
    body = await rest.get(KIS_INDEX_DAILY_PATH, KIS_INDEX_DAILY_TR, {
        "FID_PERIOD_DIV_CODE": "D", "FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": VKOSPI_CODE,
        "FID_INPUT_DATE_1": today})
    return parse_vkospi(body, date.fromisoformat(today))


def _realised(closes: list[float], end: int) -> float | None:
    """Annualised % volatility of the ESTIMATE_DAYS daily log returns ending at ``closes[end]``."""
    if end < ESTIMATE_DAYS or end >= len(closes):
        return None
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(end - ESTIMATE_DAYS + 1, end + 1)]
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var * 252) * 100 * ESTIMATE_SCALE


def vkospi_estimate(candles: Callable, why: str | None = None) -> dict:
    """The stand-in VKOSPI (#486) from ``candles`` (desk.prices): now, the session before and five
    before, like the KIS item; ``why`` (the reason KIS gave none) rides along as ``fallback_reason``."""
    bars = [b for b in candles(ESTIMATE_SYMBOL, "1d", ESTIMATE_DAYS + 20) if b.close and b.close > 0]
    closes = [b.close for b in bars]
    last = len(closes) - 1
    now = _realised(closes, last)
    if now is None:
        raise ValueError(f"too few {ESTIMATE_SYMBOL} bars for an estimate ({len(closes)})")
    dates = {key: datetime.fromisoformat(bars[last - back].at).astimezone(KST).date().isoformat()
             for key, back in zip(FIELDS, (0, 1, 5), strict=True) if last - back >= ESTIMATE_DAYS}
    item = _item("vkospi", ESTIMATE_NAME, ESTIMATE_SOURCE, now, _realised(closes, last - 1),
                 _realised(closes, last - 5), dates["value"])
    item["_estimate_dates"] = dates
    item["estimated"] = ["value", "prev_day", "prev_week"]
    item["origin"] = _origin(item, "estimate")
    item["percentile_1y"] = None
    if why:
        item["fallback_reason"] = why
    return item


_PREV_KO = {"prev_day": "어제", "prev_week": "지난주"}
FIELDS = ("value", "prev_day", "prev_week")


def _daily_closes(body: dict) -> dict[date, float]:
    out: dict[date, float] = {}
    for row in (body or {}).get("output2") or []:
        text, close = str(row.get("stck_bsop_date") or ""), _num(row.get("bstp_nmix_prpr"))
        if len(text) != 8 or not text.isdigit() or close is None:
            continue
        try:
            out[date.fromisoformat(text)] = close
        except ValueError:
            continue
    return out


async def kis_history(rest, today: date, want: int = PCT_WINDOW + 5, sleep=asyncio.sleep
                      ) -> tuple[list[tuple[str, float]], bool]:
    """#1267 the VKOSPI's daily closes (ISO day, close, oldest first) paged back from ``today`` through KIS
    FHPUP02120000 until ``want`` days are in, a page brings nothing older, or KIS_MAX_PAGES. A page refused for
    the calls-a-second limit is asked again after a pause; any other failure after the first page keeps what
    was read (the first page failing raises). With the closes, whether the paging ran to its end (#1319):
    False when a later page failed and only part of the year is in."""
    from .futures_flow import KisError

    closes: dict[date, float] = {}
    upto = today
    for page in range(KIS_MAX_PAGES):
        if page:
            await sleep(KIS_PAGE_GAP_SEC)
        body = None
        for attempt in range(KIS_RATE_TRIES):
            try:
                body = await rest.get(KIS_INDEX_DAILY_PATH, KIS_INDEX_DAILY_TR, {
                    "FID_PERIOD_DIV_CODE": "D", "FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": VKOSPI_CODE,
                    "FID_INPUT_DATE_1": upto.strftime("%Y%m%d")})
                break
            except Exception as exc:  # #1319 a timeout after the first page keeps what was read too
                if isinstance(exc, KisError) and KIS_RATE_CODE in str(exc) and attempt + 1 < KIS_RATE_TRIES:
                    await sleep(KIS_RATE_RETRY_SEC * (attempt + 1))
                    continue
                if not closes:
                    raise
                return sorted((d.isoformat(), c) for d, c in closes.items()), False
        got = _daily_closes(body)
        oldest = min(got, default=None)
        if oldest is None or (closes and oldest >= min(closes)):
            break                                   # nothing older than what is in
        closes.update(got)
        if len(closes) >= want:
            break
        upto = oldest - timedelta(days=1)
    return sorted((d.isoformat(), c) for d, c in closes.items()), True


def merge_history(krx_rows: list[tuple[str, float]], kis_rows: list[tuple[str, float]]
                  ) -> tuple[list[tuple[str, float]], str | None]:
    """#1267 the two sources' closes by day, KRX's value where both have the day; with which source it came from
    (``krx`` · ``kis`` · ``mixed``, None for no rows)."""
    by_day = {**dict(kis_rows), **dict(krx_rows)}
    kinds = {"krx" if d in dict(krx_rows) else "kis" for d in by_day}
    origin = None if not kinds else kinds.pop() if len(kinds) == 1 else "mixed"
    return sorted(by_day.items()), origin


def _norm(name: str) -> str:
    return "".join(str(name).split())


def krx_history(engine: Engine, today: date | None = None, days: int = HISTORY_DAYS) -> list[tuple[str, float]]:
    """#602 the VKOSPI's KRX closes (ISO day, close) of the last ``days`` calendar days, oldest first."""
    from .db import krx_daily

    today = today or datetime.now(UTC).astimezone(KST).date()
    q = (select(krx_daily.c.bas_dd, krx_daily.c.code, krx_daily.c.payload)
         .where(and_(krx_daily.c.api == KRX_API, krx_daily.c.bas_dd >= today - timedelta(days=days),
                     krx_daily.c.bas_dd <= today, krx_daily.c.code.like(KRX_LIKE)))
         .order_by(krx_daily.c.bas_dd))
    out: dict[str, float] = {}
    with engine.connect() as conn:
        for day, code, payload in conn.execute(q):
            close = _num((payload or {}).get("CLSPRC_IDX"))
            if _norm(code) == KRX_NAME and close is not None:
                out[day.isoformat()] = close
    return sorted(out.items())


def percentile(value: float, past: list[float]) -> int | None:
    """Where ``value`` sits among the last PCT_WINDOW closes with it (the share at or below it, 0-100)."""
    window = [*past[-(PCT_WINDOW - 1):], value]
    if len(window) - 1 < PCT_MIN:
        return None
    return round(100 * sum(1 for c in window if c <= value) / len(window))


def _origin(item: dict, kind: str) -> dict:
    return {k: kind for k in FIELDS if item.get(k) is not None}


def with_history(item: dict, history: dict[date, float]) -> dict:
    """Fill KIS gaps only with KRX closes for the requested exchange sessions."""
    origin = _origin(item, "kis")
    filled = {}
    if item.get("as_of"):
        field_days = _field_days(date.fromisoformat(item["as_of"]))
        for key in ("prev_day", "prev_week"):
            if item.get(key) is None and field_days[key] in history:
                filled[key] = round(history[field_days[key]], 2)
                origin[key] = "krx"
    out = {**item, **filled, "origin": origin}
    if filled:
        said = " · ".join(_PREV_KO[k] for k in filled)
        out["source"] = f"{item['source']} · {said} 값은 {KRX_SOURCE}"
    return out


def vkospi_krx(history: dict[date, float], today: date, why: str | None = None) -> dict | None:
    """#602 without KIS: the last KRX close, dated its session, or None when there is none this recent."""
    if not history:
        return None
    last_day = max(history)
    if (today - last_day).days > KRX_STALE_DAYS:
        return None
    field_days = _field_days(last_day)
    item = _item("vkospi", "VKOSPI", KRX_SOURCE, history[last_day], history.get(field_days["prev_day"]),
                 history.get(field_days["prev_week"]), last_day.isoformat())
    item["origin"] = _origin(item, "krx")
    if why:
        item["fallback_reason"] = why
    return item


def fill_missing(item: dict, estimate: dict) -> dict:
    """A KIS item missing the day or week before takes them from the estimate, listed in ``estimated``
    and said in ``source`` (the gauge's tooltip): those values are another measure."""
    missing = [k for k in ("prev_day", "prev_week") if item.get(k) is None and estimate.get(k) is not None]
    if not missing:
        return item
    said = " · ".join(_PREV_KO[k] for k in missing)
    return {**item, **{k: estimate[k] for k in missing}, "estimated": missing,
            "origin": {**item.get("origin", {}), **{k: "estimate" for k in missing}},
            "_estimate_dates": {k: estimate["_estimate_dates"][k] for k in missing},
            "source": f"{item['source']} · {said} 값은 {ESTIMATE_SOURCE}"}


def _published_close(now: datetime) -> date:
    """The last session KRX has published (krx.ready_at): what a KRX close is confirmed through."""
    previous = _previous_sessions(now.astimezone(KST).date(), 1)[0]
    return previous if now >= krx.ready_at(previous) else _previous_sessions(previous, 1)[0]


def _settled_close(now: datetime) -> date:
    """#1323 the last session whose derivatives close plus KIS_SETTLE has passed: what a KIS daily close is
    confirmed through. A Friday close stays settled through the weekend and the next session's morning."""
    today = now.astimezone(KST).date()
    if market_calendar.is_open("kr", today) and now >= market_calendar.kr_derivatives_bounds(today)[1] + KIS_SETTLE:
        return today
    return _previous_sessions(today, 1)[0]


def _published_history(rows: list[tuple[str, float]], published: date) -> dict[date, float]:
    history = {}
    for day_text, raw in rows:
        try:
            day = date.fromisoformat(day_text)
        except (ValueError, TypeError):
            continue
        close = _num(raw)
        if close is not None and day <= published and market_calendar.is_open("kr", day):
            history[day] = close
    return history


def _relative_point(item: dict, key: str, day: date | None, history: dict[date, float], published: date,
                    no_key: bool = False, partial: bool = False, settled: date | None = None) -> dict:
    """``published``: the last session the history's source has confirmed. ``settled`` (#1323): the last session
    that has closed - a value dated later is the trading session's and is ranked as ``provisional``."""
    origin = (item.get("origin") or {}).get(key)
    value = item.get(key)
    point = {"as_of": day.isoformat() if day else None, "status": "missing_value", "percentile": None,
             "samples": 0, "baseline_from": None, "baseline_to": None}
    if value is None:
        return point
    if origin == "estimate":
        point["as_of"] = item["_estimate_dates"][key]
        point["status"] = "estimate"
        return point
    live = key == "value" and day is not None and settled is not None and day > settled
    if day is None or (day > published and not live):
        point["status"] = "unconfirmed_source"
        return point

    official = value if live else history.get(day)
    prior_days = _previous_sessions(day, PCT_WINDOW - 1)
    observations = [d for d in reversed(prior_days) if d in history]
    point.update(samples=len(observations),
                 baseline_from=observations[0].isoformat() if observations else None,
                 baseline_to=observations[-1].isoformat() if observations else None)
    # #1267 no key and KIS' year not enough: say so; #1319 KIS' paging cut short is said as that, not as the key
    short = "kis_history_partial" if partial else "no_krx_key" if no_key else "insufficient_history"
    if key == "value" and day < published:
        point["status"] = "stale"
    elif official is None or prior_days[0] not in history:
        point["status"] = "history_delayed" if history else short
    elif not live and round(official, 2) != value:
        point["status"] = "unconfirmed_source"
    else:
        result = percentile(official, [history[d] for d in observations])
        point.update(status=("provisional" if live else "available") if result is not None else short,
                     percentile=result)
    return point


def _with_relative(item: dict, history: dict[date, float], published: date, origin: str | None = None,
                   no_key: bool = False, partial: bool = False, settled: date | None = None) -> dict:
    as_of = item.get("as_of")
    field_days = _field_days(date.fromisoformat(as_of)) if as_of else {}
    if item.get("_undated_current"):
        field_days.pop("value", None)
    points = {k: _relative_point(item, k, field_days.get(k), history, published, no_key, partial, settled)
              for k in FIELDS}
    out = {k: v for k, v in item.items() if k not in {"_estimate_dates", "_undated_current"}}
    current = points["value"]
    return {**out, "percentile_1y": current["percentile"] if current["status"] == "available" else None,
            "relative": {"window_sessions": PCT_WINDOW, "min_history": PCT_MIN, "history_origin": origin,
                         "points": points}}


def _get_json(url: str, get: Callable[..., httpx.Response], **params) -> dict:
    response = get(url, params=params or None, headers=HEADERS, timeout=TIMEOUT_SEC)
    response.raise_for_status()
    return response.json()


def _rank(item: dict) -> int:
    """A failed item ranks lowest, then a value that is only an estimate (#486), then KRX's last close
    standing in for KIS (#602), then a live value: a better one still in date is kept over a worse one."""
    if item.get("error"):
        return 0
    return {"estimate": 1, "krx": 2}.get((item.get("origin") or {}).get("value"), 3)


ORDER = ("vix", "cnn", "vkospi", "crypto")
NAMES = {"vix": ("VIX", "Yahoo ^VIX"), "cnn": ("CNN 공포탐욕", "CNN Fear & Greed"),
         "vkospi": ("VKOSPI", "없음"), "crypto": ("암호화폐 공포탐욕", "alternative.me Crypto Fear & Greed")}


class Fear:
    """Cached per source; ``get()`` answers every item, a failed one with its ``error``."""

    def __init__(self, candles: Callable | None = None, get: Callable[..., httpx.Response] = httpx.get,
                 clock: Callable[[], float] = time.monotonic, kis: Callable[[], object | None] | None = None,
                 history: Callable[[], list[tuple[str, float]]] | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC), krx_no_key: bool = False,
                 sleep=asyncio.sleep) -> None:
        if candles is None:
            from .prices import yahoo_candles as candles
        self._fetch: dict[str, Callable[[], dict]] = {
            "vix": lambda: vix(candles),
            "cnn": lambda: parse_cnn(_get_json(CNN_URL, get)),
            "vkospi": vkospi,
            "crypto": lambda: parse_crypto(_get_json(CRYPTO_URL, get, limit=8)),
        }
        self._candles = candles
        self._clock = clock
        self._now = now
        self._kis = kis or (lambda: None)        # #486 desk.futures_flow.KisRest, read when asked
        self._history = history                  # #602 the VKOSPI's KRX closes (krx_history), cached
        self._history_cache: tuple[float, list[tuple[str, float]]] | None = None
        self._krx_no_key = krx_no_key            # #1267 the KRX collector is off for want of a key
        self._sleep = sleep
        self._kis_cache: tuple[float, list[tuple[str, float]], bool, date] | None = None
        self._cache: dict[str, tuple[float, dict]] = {}
        self._lock = asyncio.Lock()

    def us_observations(self) -> tuple[dict, ...]:
        """Expose fresh cached US observations without fetching or promoting them to published closes."""
        now = self._clock()
        return tuple(row[1].copy() for key in ("cnn", "vix")
                     if (row := self._cache.get(key)) is not None and row[0] > now and row[1].get("value") is not None)

    def _one(self, key: str) -> tuple[dict, float]:
        try:
            return self._fetch[key](), TTL_SEC[key]
        except Exception as exc:  # noqa: BLE001 - one source down leaves the others
            log.info("fear: %s failed: %s", key, exc)
            name, source = NAMES[key]
            return _item(key, name, source, error=f"{type(exc).__name__}: {str(exc)[:80]}"), FAIL_TTL_SEC

    async def _estimate(self, why: str | None = None) -> dict | None:
        try:
            return await asyncio.to_thread(vkospi_estimate, self._candles, why)
        except Exception as exc:  # noqa: BLE001 - no estimate either: the item says why KIS gave none
            log.info("fear: vkospi estimate failed: %s", type(exc).__name__)
            return None

    async def _krx(self) -> list[tuple[str, float]]:
        """The KRX history (#602), read at most once per HISTORY_TTL_SEC (FAIL_TTL_SEC after a failure)."""
        if self._history is None:
            return []
        now = self._clock()
        if self._history_cache and self._history_cache[0] > now:
            return self._history_cache[1]
        try:
            got, ttl = await asyncio.to_thread(self._history), HISTORY_TTL_SEC
        except Exception as exc:  # noqa: BLE001 - no history: KIS and the estimate as before
            log.info("fear: vkospi krx history failed: %s", type(exc).__name__)
            got, ttl = [], FAIL_TTL_SEC
        self._history_cache = (now + ttl, got)
        return got

    async def _kis_closes(self, today: date, settled: date) -> tuple[list[tuple[str, float]], bool]:
        """#1267 the KIS-paged closes, one pass a KIS_HISTORY_TTL_SEC (FAIL_TTL_SEC after a failure). #1319 paging
        cut short is kept only for FAIL_TTL_SEC too - the part read is used meanwhile - and said as partial.
        #1323 paged again once another session has settled: a page read while it traded holds its intraday value."""
        rest = self._kis()
        if rest is None:
            return [], False
        now = self._clock()
        if self._kis_cache and self._kis_cache[0] > now and self._kis_cache[3] == settled:
            return self._kis_cache[1], self._kis_cache[2]
        try:
            got, complete = await kis_history(rest, today, sleep=self._sleep)
            partial, ttl = not complete, KIS_HISTORY_TTL_SEC if complete else FAIL_TTL_SEC
            if partial:
                log.info("fear: vkospi kis history cut short at %d closes", len(got))
        except Exception as exc:  # noqa: BLE001 - no KIS history: the card says why
            log.info("fear: vkospi kis history failed: %s", type(exc).__name__)
            got, partial, ttl = [], False, FAIL_TTL_SEC
        self._kis_cache = (now + ttl, got, partial, settled)
        return got, partial

    async def _vkospi(self) -> tuple[dict, float]:
        now = self._now()
        today = now.astimezone(KST).date()
        published, settled = _published_close(now), _settled_close(now)
        krx_rows = await self._krx()
        history = _published_history(krx_rows, published)
        merged, origin, partial, confirmed = history, "krx" if history else None, False, published
        if len(history) <= PCT_MIN:                   # #1267 KRX has not a year (or no key): KIS fills, KRX first
            kis_rows, partial = await self._kis_closes(today, settled)
            # #1323 a KIS close is confirmed once its session settled, not when KRX publishes it
            kis_closes = _published_history(kis_rows, settled)
            rows, origin = merge_history([(d.isoformat(), c) for d, c in history.items()],
                                         [(d.isoformat(), c) for d, c in kis_closes.items()])
            merged = _published_history(rows, settled)
            if origin != "krx":                       # kis · mixed, or KIS paged nothing: KRX was not the source
                confirmed = settled
        item, ttl = await self._vkospi_value(history, today)
        return _with_relative(item, merged, confirmed, origin, self._krx_no_key, partial, settled), ttl

    async def _vkospi_value(self, history: dict[date, float], today: date) -> tuple[dict, float]:
        """KIS first, the day and week before it lacks from KRX (#602); without KIS keys, or when KIS
        fails, KRX's last close, then the estimate (#486) - after a failure only for FAIL_TTL_SEC, so KIS
        is asked again soon. Without either, the reason."""
        rest = self._kis()
        if rest is None:
            got = vkospi_krx(history, today, why=NO_SOURCE) or await self._estimate(NO_SOURCE)
            return (got, TTL_SEC["vkospi"]) if got else (vkospi(), TTL_SEC["vkospi"])
        try:
            item = await vkospi_kis(rest, today.strftime("%Y%m%d"))
        except Exception as exc:  # noqa: BLE001 - KIS down leaves the other gauges; KisError carries codes only
            log.info("fear: vkospi failed: %s", type(exc).__name__)
            from .futures_flow import KisError

            # KisError carries tr_id · HTTP · KIS code only; anything else shows its class name only
            why = f"KisError: {str(exc)[:80]}" if isinstance(exc, KisError) else type(exc).__name__
            said = f"한국투자증권 VKOSPI 를 받지 못함({why})"
            got = vkospi_krx(history, today, why=said) or await self._estimate(said)
            return (got or _no_vkospi("한국투자증권", why)), FAIL_TTL_SEC
        item = with_history(item, history)
        if item["prev_day"] is None or item["prev_week"] is None:
            est = await self._estimate()
            if est:
                item = fill_missing(item, est)
        return item, TTL_SEC["vkospi"]

    async def get(self, ahead: float = 0.0) -> dict:
        """``ahead`` (#536, the prewarm loop): refetch the sources that expire within that many seconds.
        When every source is fresh the answer is read without the lock - a page never waits behind it."""
        now = self._clock()
        if all(k in self._cache and self._cache[k][0] > now + ahead for k in ORDER):
            return {"items": [self._cache[k][1] for k in ORDER]}
        async with self._lock:
            now = self._clock()
            stale = [k for k in ORDER if k not in self._cache or self._cache[k][0] <= now + ahead]
            if stale:
                got = await asyncio.gather(*(self._vkospi() if k == "vkospi" else asyncio.to_thread(self._one, k)
                                             for k in stale))
                for k, (item, ttl) in zip(stale, got, strict=True):
                    old = self._cache.get(k)
                    if old and old[0] > now and _rank(item) < _rank(old[1]):
                        continue                 # #536: a failed refetch-ahead keeps the gauge still in date
                    self._cache[k] = (now + ttl, item)
            return {"items": [self._cache[k][1] for k in ORDER]}
