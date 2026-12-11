"""Off-hours price estimates from Binance stock perpetuals (issue #27).

Binance lists perpetual futures on stocks that trade around the clock
(``contractType=TRADIFI_PERPETUAL``): about 200 US names and ETFs
(``underlyingType=EQUITY``, base asset = ticker) and a handful of Korean ones
(``KR_EQUITY``, named SAMSUNG, SKHYNIX ...). Like kospilab.com and korulive.com, the
estimate anchors on the last regular-session close and moves it by what the contract
has done since that close:

    estimate = last close x (mark price now / mark price at that close)

Both ends are the contract's mark price (the 1-minute mark-price bar that ends at the
close, and the current mark), so the ratio cancels the contract's basis to the stock
and the KRW/USD rate at the anchor; no FX feed is needed. Public endpoints only (no
key). Binance refuses US IPs; the homelab in Korea is fine.

Korean stocks keep trading on NXT (Nextrade) until 20:00 KST after the 15:30 KRX close (#204).
That is real trading, so when there was an NXT after-market trade after the close the anchor is
that trade (price and minute, from Naver's key-less mobile quote) and only the contract's move
since then is applied - anchoring on 15:30 and applying the whole evening's contract move put the
estimate ~2% off the sites that anchor on NXT whenever the stock and the contract parted in the
evening. ``change_pct`` stays against the KRX close (what the page labels); ``anchor_*`` and
``contract_move_pct`` say what was used.

Beyond the stock contracts (issue #123):

- Commodities (``underlyingType=COMMODITY``): Yahoo futures CL=F, GC=F ... map to CLUSDT,
  XAUUSDT ... and anchor on the CME session end (17:00 New York).
- Proxies: an index with no contract moves with an ETF that has one (^NDX / NQ=F with QQQ,
  ^GSPC / ES=F with SPY, SOXX with SMH, KOSPI 200 with KODEX 200) — the "weekend Nasdaq".
- Leveraged and inverse ETFs Binance does not list (SOXS, SQQQ ...) are the base's move times
  the daily multiple (desk.related.LEVERAGED). Over a long close (a weekend) that is an
  approximation: the fund resets daily, the estimate does not.

``candles`` turns the contract's mark-price bars since the anchor into estimated bars of the
ticker (5m / 10m / 15m / 1h / 1d / 1w), the same ratio bar by bar, so a chart can continue past
the last real bar.

Beyond Binance (issue #1271), a Korean stock with no Binance contract falls through ``candidates``:
Binance own contract -> Hyperliquid own contract (HIP-3, desk.hyperliquid) -> the KOSPI 200 contract (Binance
KODEX 200, else Hyperliquid xyz:KR200) times the stock's beta against KODEX 200 (``index_beta``: slope of the last
BETA_WINDOW daily returns, at least BETA_MIN_SAMPLES of them) -> none. ``method`` says which one moved the price;
a source that fails at read time hands over to the next one.

Limits: only tickers Binance lists; thin overnight books can make the mark jumpy; days
with unusual hours need an entry in SPECIAL_HOURS or the anchor lands on the wrong minute.
To add a Korean name: look for ``underlyingType=KR_EQUITY`` in /fapi/v1/exchangeInfo and add
its KRX code to KR_CONTRACTS.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import math
import re
import time
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock_time
from zoneinfo import ZoneInfo

import httpx

from . import demand, hyperliquid, market_calendar, pools, shared_cache, view
from .hyperliquid import Hyperliquid
from .single_flight import Flights, KeyLocks
from .ttl_cache import TTLCache

log = logging.getLogger(__name__)

BINANCE_URL = "https://fapi.binance.com"
# #999 under the collector's period (desk.demand.EVERY["estimate"]): one process (no collector) answers a 15 s
# board poll with a fresh estimate, not one up to 15 s old; a failure is kept as long
ESTIMATE_TTL_SEC = 8.0
CONTRACTS_TTL_SEC = 24 * 3600.0
CACHE_MAX = 256

# Korean contracts carry names, not KRX codes, so they are paired by hand. Check
# exchangeInfo (underlyingType=KR_EQUITY) when Binance lists more.
KR_CONTRACTS = {
    "005930": "SAMSUNGUSDT",        # 삼성전자
    "000660": "SKHYNIXUSDT",        # SK하이닉스
    "005380": "HYUNDAIUSDT",        # 현대차
    "009150": "SAMSUNGEMUSDT",      # 삼성전기
    "042700": "HANMIUSDT",          # 한미반도체
    "066570": "LGELECTRONICSUSDT",  # LG전자
    "035420": "NAVERUSDT",          # NAVER
    "069500": "KODEX200USDT",       # KODEX 200
}


# Yahoo futures -> Binance commodity perpetuals.
COMMODITY_CONTRACTS = {
    "CL=F": "CLUSDT", "BZ=F": "BZUSDT", "NG=F": "NATGASUSDT", "HG=F": "COPPERUSDT",
    "GC=F": "XAUUSDT", "SI=F": "XAGUSDT", "PL=F": "XPTUSDT", "PA=F": "XPDUSDT",
}
# No contract of its own: moves with this ticker's contract (an index with its ETF).
PROXIES = {
    "^NDX": "QQQ", "NQ=F": "QQQ", "^IXIC": "QQQ", "^GSPC": "SPY", "ES=F": "SPY", "^RUT": "IWM",
    "SOXX": "SMH", "^SOX": "SMH", "^KS200": "069500.KS", "^KS11": "069500.KS",
}
# #1271 index_beta: the KOSPI 200 ETF stands for the index (same closes as the stock's, same session)
BETA_INDEX = "069500.KS"
BETA_WINDOW = 60          # daily returns used
BETA_MIN_SAMPLES = 20
BETA_RANGE = (0.1, 3.0)   # a slope outside this is noise, not a beta: no estimate rather than a wild one
# #1318 the beta reads its own, longer daily bars: the anchor's 15 days hold ~10 returns, never BETA_MIN_SAMPLES.
# 6 months is ~120 sessions, room for BETA_WINDOW + 1 closes; read once a day (the beta itself lives a day).
BETA_PERIOD = "6mo"
BETA_CLOSES_TTL_SEC = 24 * 3600.0
CANDLE_INTERVALS = {"5m": "5m", "10m": "5m", "15m": "15m", "1h": "1h", "1d": "1d", "1w": "1w"}
CANDLES_TTL_SEC = 60.0
CANDLE_LIMIT = 1000
CANDLE_PAGES = 4         # 5-minute bars: 4 pages cover ~13 days of closed market
MINUTE_LIMIT = 1500      # #674 markPriceKlines' page at 1 minute
MINUTE_PAGES = 8         # eight days of minutes at the first read
MARKS_TTL_SEC = 5.0      # one premiumIndex call returns every contract's mark
MIN_FRACTION = 0.01      # a leveraged estimate floors at 1% of the close (the fund cannot go negative)
# #999 the collector's estimates (desk.demand, the "estimate" namespace): computed every period for the tickers
# a screen reads off hours, shared with the api through Redis and pushed on the market stream's quote channel
SHARED_NS = "estimate"
SHARED_KEEP_SEC = 3 * demand.EVERY[SHARED_NS]   # a shared estimate outlives two missed periods, not more
COLLECT_MARKS_SEC = 8.0  # age allowed when taking the collector pass's first mark snapshot
STREAM_SOURCE = "binance-estimate"   # the quote message's source (= /api/estimates quote_source)


@dataclass(frozen=True)
class Session:
    zone: ZoneInfo
    opens: clock_time
    closes: clock_time
    # Days that open or close at other times: date -> (opens, closes). Keep it current —
    # a missing early close anchors on minutes the stock never traded.
    special: dict[date, tuple[clock_time, clock_time]] = field(default_factory=dict)
    # CME Globex: Sunday 18:00 to Friday 17:00 New York, an hour's break each day at 17:00
    futures: bool = False
    # #625 desk.market_calendar's market ("kr" / "us"): its rules give the late opens and the early
    # closes (CSAT, the year's first KRX day, the NYSE half days); ``special`` still overrides a day
    market: str | None = None

    def hours(self, day: date) -> tuple[clock_time, clock_time]:
        if day in self.special:
            return self.special[day]
        if self.market:
            return market_calendar.hours(self.market, day)
        return self.opens, self.closes

    def close_moment(self, day: date) -> datetime:
        return datetime.combine(day, self.hours(day)[1], self.zone)


KRX = Session(market_calendar.KST, market_calendar.KR_OPEN, market_calendar.KR_CLOSE, market="kr")
US = Session(market_calendar.ET, market_calendar.US_OPEN, market_calendar.US_CLOSE, market="us")

# (session date, close) pairs, oldest first, from daily bars.
DailyCloses = Callable[[str], list[tuple[date, float]]]


CLOSES_TTL_SEC = 300.0
CLOSES_RETRY_SEC = 30.0            # #391: after an empty answer ask Yahoo again this soon, not in 5 minutes
CLOSES_STALE_MAX_SEC = 3 * 86400.0  # #391: the last good rows stand in for an empty answer this long
CLOSES_MAX = 256
# ticker → (rows, when read): an entry lives CLOSES_STALE_MAX_SEC as the fallback, fresh for CLOSES_TTL_SEC
_CLOSES: TTLCache[str, tuple[list[tuple[date, float]], datetime]] = TTLCache(CLOSES_MAX, CLOSES_STALE_MAX_SEC)
# A failed refresh may still provide evidence of trading today. It never refreshes the last good rows.
_CLOSES_FAILED: TTLCache[str, tuple[tuple[date, float], ...]] = TTLCache(CLOSES_MAX, CLOSES_RETRY_SEC)
_CLOSES_READS = KeyLocks()          # #858 one Yahoo read per ticker at a time
_clock = time.monotonic


def _wall() -> datetime:
    return datetime.now(UTC)


class YahooEmpty(ValueError):
    """#391: Yahoo gave no daily bars (it says "possibly delisted" when it throttles) - not a ticker
    without a finished bar."""


def yahoo_daily_closes(ticker: str, ahead: float = 0.0) -> list[tuple[date, float]]:
    """Daily closes, oldest first, cached a few minutes (a board polls every 15 s). #536 ``ahead`` (the
    prewarm loop): rows that would expire within that many seconds are read again now.

    Yahoo's daily bars have two gaps the anchor cannot live with: the newest US bar often
    carries a NaN close for hours after the bell, and a futures contract's newest bar keeps
    moving with the next session. A finished session needs an hourly bar that reaches its close.
    During a stock session, an in-session hourly bar can still show that trading is underway.

    #391: an empty answer (Yahoo throttling) is never cached. The last good rows stand in for it
    (up to CLOSES_STALE_MAX_SEC old) and Yahoo is asked again after CLOSES_RETRY_SEC; without good
    rows it is retried once at once, then YahooEmpty.

    #858: one read per ticker at a time - the quote board and the estimated bars asked together, and each
    read Yahoo; a second asker now waits for the first one's read. Fresh rows never wait behind a refresh."""
    session = session_of(ticker)
    if (fresh := _fresh_closes(ticker, session, ahead)) is not None:
        return fresh
    with _CLOSES_READS.hold(ticker):
        return _read_closes(ticker, session, ahead)


def _fresh_closes(ticker: str, session: Session, ahead: float) -> list[tuple[date, float]] | None:
    """The cached rows while fresh (``ahead``: rows expiring that soon are not), else None."""
    now = _wall()
    hit = _CLOSES.entry(ticker, now=_clock())      # (age, (rows, when read)), up to CLOSES_STALE_MAX_SEC old
    if hit and hit[0] < CLOSES_TTL_SEC - ahead:
        # rows read before today's close still hold an intraday price for today: read again
        today_close = session.close_moment(now.astimezone(session.zone).date())
        if not (hit[1][1] < today_close <= now):
            return hit[1][0]
    return None


def _read_closes(ticker: str, session: Session, ahead: float) -> list[tuple[date, float]]:
    if (fresh := _fresh_closes(ticker, session, ahead)) is not None:     # the read we waited for
        return fresh
    now = _wall()
    today = now.astimezone(session.zone).date()
    intraday_day = today if not session.futures and now < session.close_moment(today) else None
    mono = _clock()
    hit = _CLOSES.entry(ticker, now=mono)
    # only bars that had closed when they were read: a bar still trading then holds an intraday
    # price, and standing in after its close it would pass for that day's close
    usable = ([(d, c) for d, c in hit[1][0] if session.close_moment(d) <= hit[1][1]] or None) if hit else None
    if (failed := _CLOSES_FAILED.get(ticker, now=mono)) is not None:
        if usable is not None:
            return usable + [row for row in failed if row[0] == intraday_day]
        raise YahooEmpty(f"Yahoo gave no daily bars for {ticker} (asking again in {CLOSES_RETRY_SEC:.0f}s)")
    with pools.yahoo_slot():                       # #874 the process's Yahoo reads at once (desk.pools.YAHOO)
        rows = _yahoo_rows(ticker, session)
    if not rows and usable is None:
        with pools.yahoo_slot():
            rows = _yahoo_rows(ticker, session)    # one quick retry: nothing to fall back on
    # An older-only refresh is missing the anchor even if some of its rows are valid.
    missing_anchor = usable is not None and not any(
        d >= usable[-1][0] and session.close_moment(d) <= now for d, _ in rows
    )
    if not rows or missing_anchor:
        if intraday_day is not None and _wall() >= session.close_moment(intraday_day):
            intraday_day = None  # do not return a marker if the failed read ran past the close
        intraday = tuple(row for row in rows if row[0] == intraday_day)
        _CLOSES_FAILED.put(ticker, intraday, now=_clock())   # the backoff starts when the failed reads finish
        if usable is not None:
            log.warning("Yahoo missed the latest daily close for %s; keeping the rows read %.0fs ago", ticker, hit[0])
            return usable + list(intraday)
        raise YahooEmpty(f"Yahoo gave no daily bars for {ticker}")
    _CLOSES_FAILED.pop(ticker)
    _CLOSES.put(ticker, (rows, now), now=mono)
    return rows


_BETA_CLOSES: TTLCache[str, list[tuple[date, float]]] = TTLCache(CLOSES_MAX, BETA_CLOSES_TTL_SEC)
_BETA_FAILED: TTLCache[str, bool] = TTLCache(CLOSES_MAX, CLOSES_RETRY_SEC)   # an empty read: ask again after this
_BETA_READS = KeyLocks()            # one long read per ticker at a time (the index is every stock's second read)


def yahoo_beta_closes(ticker: str) -> list[tuple[date, float]]:
    """#1318 finished daily closes over BETA_PERIOD, oldest first, cached BETA_CLOSES_TTL_SEC - for ``index_beta``
    only. The anchor keeps ``yahoo_daily_closes`` (15 days, minutes-fresh: a cold board's read stays short, #858).
    A bar still trading when read is left out (an intraday price is not a close). An empty or failed read is
    not cached: YahooEmpty, and the caller has no beta this time; Yahoo is asked again after CLOSES_RETRY_SEC."""
    ticker = ticker.upper()
    if (hit := _BETA_CLOSES.get(ticker, now=_clock())) is not None:
        return hit
    with _BETA_READS.hold(ticker):
        if (hit := _BETA_CLOSES.get(ticker, now=_clock())) is not None:     # the read we waited for
            return hit
        if _BETA_FAILED.get(ticker, now=_clock()):
            raise YahooEmpty(f"Yahoo gave no {BETA_PERIOD} daily bars for {ticker} (asking again soon)")
        session = session_of(ticker)
        now = _wall()               # before the read: a bar that closes while Yahoo answers still held an intraday price
        with pools.yahoo_slot():                   # #874 counted with the process's other Yahoo reads
            # no hourly repair: it reaches back 5 days only, so a gap in the long read is dropped, not one more call
            rows = _yahoo_rows(ticker, session, period=BETA_PERIOD, repair=False)
        rows = [(d, c) for d, c in rows if session.close_moment(d) <= now]
        if not rows:
            _BETA_FAILED.put(ticker, True, now=_clock())
            raise YahooEmpty(f"Yahoo gave no {BETA_PERIOD} daily bars for {ticker}")
        _BETA_FAILED.pop(ticker)
        _BETA_CLOSES.put(ticker, rows, now=_clock())
        return rows


def _yahoo_close(value: object) -> float | None:
    try:
        close = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return close if math.isfinite(close) and close > 0 else None


def _yahoo_rows(ticker: str, session: Session, period: str = "15d", repair: bool = True) -> list[tuple[date, float]]:
    """One read of Yahoo's daily bars over ``period``, returning usable closes after hourly repair (``repair``)."""
    import yfinance as yf

    now = _wall().astimezone(session.zone)
    t = yf.Ticker(ticker)
    try:
        frame = t.history(period=period, interval="1d", auto_adjust=False)
    except Exception as exc:  # noqa: BLE001 - a failed read is an empty one (#391)
        log.info("Yahoo daily bars for %s failed: %s", ticker, exc)
        return []
    rows = [(index.date(), _yahoo_close(row.get("Close"))) for index, row in frame.iterrows()]
    if repair and rows and (session.futures or any(close is None for _, close in rows)):
        try:
            hourly = t.history(period="5d", interval="60m", auto_adjust=False)
            bars = [(index.to_pydatetime(), close) for index, row in hourly.iterrows()
                    if (close := _yahoo_close(row.get("Close"))) is not None]
        except Exception:  # noqa: BLE001 - keep the daily rows as they are
            bars = []
        fixed = []
        for day, close in rows:
            if session.futures or close is None:
                end = session.close_moment(day)
                start = end - timedelta(hours=1)
                if not session.futures and day == now.date() and now < end:
                    # Before the close, today's bar is evidence of trading, not a finished close.
                    start = datetime.combine(day, session.hours(day)[0], session.zone)
                if latest_bar := max((bar for bar in bars if start <= bar[0] < end and bar[0] <= now),
                                     key=lambda bar: bar[0], default=None):
                    close = latest_bar[1]
            fixed.append((day, close))
        rows = fixed
    return [(day, close) for day, close in rows if close is not None]


FUTURES = Session(market_calendar.ET, market_calendar.CME_OPENS, market_calendar.CME_CLOSES, futures=True)


def session_of(ticker: str) -> Session:
    t = ticker.upper()
    if t.endswith((".KS", ".KQ")) or t.startswith(("^KS", "^KQ")):
        return KRX
    return FUTURES if t.endswith("=F") else US


def current_estimate(ticker: str, fetched_at: object, now: datetime, max_age: float = SHARED_KEEP_SEC) -> bool:
    """An estimate cannot cross a regular equity session boundary, even inside its cache TTL."""
    if not isinstance(fetched_at, str):
        return False
    try:
        calculated = datetime.fromisoformat(fetched_at)
    except ValueError:
        return False
    if calculated.tzinfo is None or not now - timedelta(seconds=max_age) <= calculated <= now:
        return False
    market = session_of(ticker).market
    if market is None or ticker.upper().endswith(("-USD", "=X")):
        return True
    days = {market_calendar.local_today(market, at) for at in (calculated, now)}
    return not any(
        calculated < boundary <= now
        for day in days if market_calendar.is_open(market, day)
        for boundary in market_calendar.session_bounds(market, day)
    )


def futures_open(now: datetime) -> bool:
    ny = now.astimezone(FUTURES.zone)
    day, hour = ny.weekday(), ny.hour
    opens, closes = market_calendar.CME_OPENS.hour, market_calendar.CME_CLOSES.hour
    if day == 5 or (day == 6 and hour < opens) or (day == 4 and hour >= closes):
        return False
    return hour != closes                 # the daily break, 17:00-18:00 New York


WARM_LEAD = timedelta(minutes=30)     # #536: a market about to open is warmed this early


def trading_soon(ticker: str, now: datetime, lead: timedelta = WARM_LEAD) -> bool:
    """#536: the ticker's market is open now or opens within ``lead`` (weekdays and the special hours here;
    holidays are not known, so a holiday is warmed like a weekday). Closed, its daily closes do not change -
    the prewarm loop leaves them alone."""
    session = session_of(ticker)
    if session.futures:
        return futures_open(now) or futures_open(now + lead)
    local = now.astimezone(session.zone)
    if local.weekday() >= 5:
        return False
    opens, closes = session.hours(local.date())
    start = datetime.combine(local.date(), opens, session.zone) - lead
    return start <= local < datetime.combine(local.date(), closes, session.zone)


def _round(price: float) -> float:
    return float(round(price)) if price >= 1000 else round(price, 2)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")


AFTER_HOURS_TTL_SEC = 15.0   # the KRX's own after-hours trade (#283): an auction every 10 minutes at most
# #1010 an open NXT session is live trading: its trade is read this fresh (one call per code at a time). Naver's
# quote is itself ~5-7 s behind; at 15 s, stacked on the board's own poll, a price stayed up to a minute old
NXT_TTL_SEC = 5.0
# #1335 a guest request's Naver reads (the NXT and the KRX after-hours trades) at a time: the owner's board keeps the rest
NAVER_GUEST_PARALLEL = 1
NAVER_URL = "https://m.stock.naver.com/api/stock/{code}/basic"
NXT_SESSIONS = ("AFTER_MARKET", "PRE_MARKET")


def naver_after_hours(code: str) -> tuple[float, datetime, bool] | None:
    """The last NXT (Nextrade) trade outside the KRX session of a KRX code: (price, traded at UTC,
    NXT trading now), or None.

    #204: Korean stocks keep trading on NXT until 20:00 KST (and from 08:00 before the open). That
    is real trading, not the Binance contract's guess: the estimate anchors on it, and while NXT is
    open (#209) the page shows that trade itself, not an estimate. Naver's mobile quote (key-less)
    carries it as ``overMarketPriceInfo``; any failure means no NXT (the KRX close, as before)."""
    try:
        r = httpx.get(NAVER_URL.format(code=code), headers={"User-Agent": "Mozilla/5.0"}, timeout=5)
        info = (r.json() or {}).get("overMarketPriceInfo") or {}
        if info.get("tradingSessionType") not in NXT_SESSIONS or not info.get("overPrice"):
            return None
        price = float(str(info["overPrice"]).replace(",", ""))
        at = datetime.fromisoformat(info["localTradedAt"]).astimezone(UTC)
        return (price, at, info.get("overMarketStatus") == "OPEN") if price > 0 else None
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
        log.info("no NXT price for %s: %s", code, exc)
        return None


AfterHours = Callable[[str], "tuple[float, datetime, bool] | None"]

# #283: the KRX's own after-hours trading - closing-price trades 15:40-16:00 and the single-price
# auction 16:00-18:00 (KST). A stock that does not trade on NXT has only these after the close.
OVERTIME_URL = "https://api.stock.naver.com/chart/domestic/item/{code}/minute"
OVERTIME_FROM = (15, 40)
SINGLE_PRICE_FROM = (16, 0)
_KRX_CODE = re.compile(r"^[0-9A-Z]{6}$")
_KST = ZoneInfo("Asia/Seoul")


@dataclass(frozen=True)
class Overtime:
    price: float              # the last KRX after-hours trade today
    traded_at: datetime       # its minute, UTC
    close: float | None       # today's regular close (the 15:30 bar), the change's base
    kind: str                 # closing (15:40-16:00, at the close) | single (16:00-18:00 auction)


def overtime_bars(rows: list, day: date) -> Overtime | None:
    """Naver's minute bars of one KRX day -> its last after-hours trade (#283), or None before the
    first one. Bars carry "YYYYMMDDHHMMSS" (KST) and the minute's last price."""
    close, last = None, None
    for row in rows if isinstance(rows, list) else []:
        try:
            at = datetime.strptime(str(row["localDateTime"]), "%Y%m%d%H%M%S").replace(tzinfo=_KST)
            price = float(row["currentPrice"])
        except (KeyError, TypeError, ValueError):
            continue
        if at.date() != day or price <= 0:
            continue
        if (at.hour, at.minute) < OVERTIME_FROM:
            close = price                  # the regular session's last bar is the close (15:30 auction)
        elif last is None or at >= last[1]:
            last = (price, at)
    if last is None:
        return None
    kind = "single" if (last[1].hour, last[1].minute) >= SINGLE_PRICE_FROM else "closing"
    return Overtime(price=last[0], traded_at=last[1].astimezone(UTC), close=close, kind=kind)


def naver_overtime(code: str, now: datetime | None = None) -> Overtime | None:
    """Today's last KRX after-hours trade of a KRX code from Naver's minute chart (key-less), or None.
    Any failure means none: the board keeps the estimate or "unavailable", as before."""
    if not _KRX_CODE.fullmatch(code):
        return None
    day = (now or datetime.now(UTC)).astimezone(_KST).date()
    stamp = day.strftime("%Y%m%d")
    try:
        r = httpx.get(OVERTIME_URL.format(code=code), headers={"User-Agent": "Mozilla/5.0"}, timeout=5,
                      params={"startDateTime": f"{stamp}1520", "endDateTime": f"{stamp}2000"})
        r.raise_for_status()
        return overtime_bars(r.json(), day)
    except (httpx.HTTPError, ValueError) as exc:
        log.info("no KRX after-hours price for %s: %s", code, exc)
        return None


OvertimeReader = Callable[[str], "Overtime | None"]


@dataclass(frozen=True)
class Estimate:
    ticker: str
    estimate: float
    change_pct: float              # the estimate against the last regular close (last_close), %
    last_close: float
    last_close_date: str
    close_at: str                  # the anchor close, ISO UTC
    contract: str                  # Binance symbol
    contract_price: float          # mark price now
    contract_price_at_close: float # mark price at the anchor close
    market_state: str              # open | closed
    fetched_at: str
    supported: bool = True
    # binance_perp_mark | hyperliquid_perp_mark | index_beta | proxy | leveraged
    method: str = "binance_perp_mark"
    basis: str | None = None            # the ticker whose contract moved it (proxy / leveraged base / beta index)
    multiple: float = 1.0               # leveraged: the daily multiple; index_beta: the beta, applied to the move
    # #204: what the contract's move is applied to - the regular close, or (Korean stocks) the last
    # NXT after-market trade when there was one after it; contract_move_pct is the move since then
    anchor_source: str = "close"        # close | nxt
    anchor_price: float | None = None
    anchor_at: str | None = None
    contract_move_pct: float | None = None
    # #1271 index_beta only: how many daily returns the beta rests on and the days they span (first~last)
    beta_samples: int | None = None
    beta_window: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class LastClose:
    """#858 what the quote board takes from an estimate while the market trades: the last regular close (the
    change's base) and the contract it would follow - the live quote is the price then. Same names as Estimate."""
    ticker: str
    last_close: float
    last_close_date: str
    market_state: str              # open | closed
    contract: str
    method: str = "binance_perp_mark"
    basis: str | None = None
    multiple: float = 1.0


_ESTIMATE_FIELDS = {f.name: f for f in fields(Estimate)}
_NUMBERS = ("estimate", "change_pct", "last_close", "contract_price", "contract_price_at_close", "multiple")
_OPTIONAL_NUMBERS = ("anchor_price", "contract_move_pct", "beta_samples")
_METHODS = ("binance_perp_mark", "hyperliquid_perp_mark", "index_beta", "proxy", "leveraged")
_CONTRACT = re.compile(r"^(?:[a-z0-9]{1,15}:)?[A-Z0-9]{1,30}$")      # Binance symbol, or a Hyperliquid dex:NAME
_TICKER = re.compile(r"^[-A-Z0-9.^=]{1,20}$")     # desk.api.resolve_ticker's characters


def _finite(n: object) -> bool:
    return not isinstance(n, bool) and isinstance(n, int | float) and math.isfinite(n)


def shared_estimate(ticker: str, value: object) -> Estimate | None:
    """#999 the collector's shared estimate of ``ticker`` (Estimate.to_dict), or None when it is not one: another
    ticker's, a field missing or of the wrong kind, a figure not finite, or not a closed market's."""
    if not isinstance(value, dict) or set(value) != set(_ESTIMATE_FIELDS) or value.get("ticker") != ticker:
        return None
    if not all(_finite(value[k]) for k in _NUMBERS) or value["estimate"] <= 0 or not all(
            value[k] is None or _finite(value[k]) for k in _OPTIONAL_NUMBERS):
        return None
    if (value["market_state"] != "closed" or value["supported"] is not True or value["method"] not in _METHODS
            or value["anchor_source"] not in ("close", "nxt")
            or not isinstance(value["contract"], str) or not _CONTRACT.match(value["contract"])
            or not (value["basis"] is None or (isinstance(value["basis"], str) and _TICKER.match(value["basis"])))
            or not all(isinstance(value[k], str) and len(value[k]) <= 40
                       for k in ("last_close_date", "close_at", "fetched_at"))
            or not (value["anchor_at"] is None or (isinstance(value["anchor_at"], str)
                                                   and len(value["anchor_at"]) <= 40))
            or not (value["beta_window"] is None or (isinstance(value["beta_window"], str)
                                                     and len(value["beta_window"]) <= 40))):
        return None
    try:
        return Estimate(**value)
    except TypeError:
        return None


def index_beta(stock: list[tuple[date, float]], index: list[tuple[date, float]],
               window: int = BETA_WINDOW) -> tuple[float, int, str] | None:
    """#1271 (beta, samples, "first~last day") of the stock's daily returns against the index's: the OLS slope
    over the last ``window`` returns between consecutive days both traded. None with fewer than
    BETA_MIN_SAMPLES of them, a flat index, or a slope outside BETA_RANGE."""
    index_by_day = {d: c for d, c in index if math.isfinite(c) and c > 0}
    common = [(d, c, index_by_day[d]) for d, c in stock if math.isfinite(c) and c > 0 and d in index_by_day]
    common.sort()
    common = common[-(window + 1):]
    pairs = [(b[1] / a[1] - 1, b[2] / a[2] - 1) for a, b in itertools.pairwise(common)]
    n = len(pairs)
    if n < BETA_MIN_SAMPLES:
        return None
    mean_x = sum(x for _, x in pairs) / n
    mean_y = sum(y for y, _ in pairs) / n
    var = sum((x - mean_x) ** 2 for _, x in pairs)
    if var <= 0:
        return None
    beta = sum((x - mean_x) * (y - mean_y) for y, x in pairs) / var
    if not math.isfinite(beta) or not BETA_RANGE[0] <= beta <= BETA_RANGE[1]:
        return None
    return round(beta, 3), n, f"{common[1][0].isoformat()}~{common[-1][0].isoformat()}"


def _retrieved(task: asyncio.Future) -> None:
    """A task nobody awaits any more: its failure is read so asyncio does not report it as never retrieved."""
    if not task.cancelled():
        task.exception()


def _last_close(session: Session, now: datetime) -> datetime | None:
    """#1399 the close ``_anchor_close`` most likely anchors on while the market cannot be open: the last trading
    day's (``market_calendar``'s holidays; a weekday without a market) whose close has passed."""
    day = now.astimezone(session.zone).date()
    for _ in range(14):
        trades = market_calendar.is_open(session.market, day) if session.market else day.weekday() < 5
        if trades and (moment := session.close_moment(day)) <= now:
            return moment
        day -= timedelta(days=1)
    return None


class _Ahead(dict):
    """#1399 the marks read ahead (``BinanceEstimator._reads_ahead``) of ``contract``; ``closed`` once the compute
    failed or found another contract: nothing more starts."""

    closed = False
    contract: str | None = None


def _likely_contract(ticker: str) -> str:
    """#1399 the contract a Korean stock's best source most likely is (``candidates``, without its reads): its own
    Binance contract, else its own Hyperliquid one, else the index beta's."""
    code = ticker.upper()[:-3]
    return KR_CONTRACTS.get(code) or hyperliquid.KR_CONTRACTS.get(code) or KR_CONTRACTS[BETA_INDEX[:-3]]


def _korean(ticker: str) -> bool:
    """#1271 a Korean stock with sources beyond its first (Hyperliquid, the index beta) - not the beta's index."""
    return ticker.upper().endswith((".KS", ".KQ")) and ticker.upper() != BETA_INDEX


def _first_failure(got: list) -> list:
    """#1357 ``asyncio.gather(..., return_exceptions=True)``'s results, or its first failure (in the order asked)
    raised: reads made together fail as the first of them would have, read one after another."""
    for value in got:
        if isinstance(value, BaseException):
            raise value
    return got


def _guest_key(key) -> bool:
    return isinstance(key, tuple) and bool(key) and key[0] == view.GUEST_KEY


def _keep(store: dict | set, key, value=None) -> None:
    """#1335 ``key`` into ``store`` (a dict: with ``value``), CACHE_MAX per view: a full view starts over, the
    other view's entries stay - a guest's reads never evict the owner's."""
    guest = _guest_key(key)
    same = [k for k in store if _guest_key(k) == guest]
    if isinstance(store, set):
        if key not in store and len(same) >= CACHE_MAX:
            store.difference_update(same)
        store.add(key)
        return
    if key not in store and len(same) >= CACHE_MAX:
        for k in same:
            del store[k]
    store[key] = value


@dataclass(frozen=True)
class EstimateStages:
    closes: asyncio.Semaphore
    binance: asyncio.Semaphore


class BinanceEstimator:
    def __init__(self, http: httpx.AsyncClient | None = None, daily_closes: DailyCloses = yahoo_daily_closes,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC),
                 clock: Callable[[], float] = time.monotonic,
                 after_hours: AfterHours | None = naver_after_hours,
                 overtime: OvertimeReader | None = None, hl: Hyperliquid | None = None,
                 beta_closes: DailyCloses | None = None) -> None:
        self._http = http or httpx.AsyncClient(base_url=BINANCE_URL, timeout=10)
        self._hl = hl or Hyperliquid(clock=clock)
        self._betas: dict[str, tuple[float, tuple[float, int, str] | None]] = {}
        self._daily_closes = daily_closes
        # #1318 the beta's closes: Yahoo's longer daily bars by default; an injected ``daily_closes`` (tests, a
        # fake runner) answers for the beta too unless ``beta_closes`` is given
        self._beta_closes = beta_closes or (yahoo_beta_closes if daily_closes is yahoo_daily_closes else None)
        self._after_hours = after_hours
        # #1335 the NXT and the KRX after-hours trades, their codes seen on NXT and their reads are kept per view
        # (``_key``): an owner's cached trade (how fast it answers) or a code it found on NXT would tell another
        # account which KRX stocks the owner's board read off hours. Each view is bounded by CACHE_MAX on its own,
        # and a guest's Naver reads are NAVER_GUEST_PARALLEL at a time
        self._nxt: dict[object, tuple[float, object]] = {}
        self._overtime = overtime
        self._ot: dict[object, tuple[float, object]] = {}
        # #283: codes Naver has shown an NXT quote for - their minute chart is the combined KRX + NXT
        # feed, so a failed NXT read must not pass that off as the KRX after-hours auction
        self._nxt_listed: set[object] = set()
        self._naver_guest = shared_cache.GuestSlots(NAVER_GUEST_PARALLEL)
        self._now = now
        self._clock = clock
        self._us: dict[str, str] = {}
        self._us_loaded = -CONTRACTS_TTL_SEC
        # ticker (and "candles:<ticker>:<interval>") -> Estimate | bars | None for "no contract" | Exception for a
        # recent failure; an estimate lives ESTIMATE_TTL_SEC, bars CANDLES_TTL_SEC, a failure ESTIMATE_TTL_SEC
        self._cache: TTLCache[str, object] = TTLCache(CACHE_MAX, ESTIMATE_TTL_SEC, clock=lambda: self._clock())
        self._flights = Flights()          # #858 one computation per key at a time (the board and the bars ask together)
        self._anchors: dict[tuple[str, int], float] = {}
        self._marks: tuple[float, dict[str, float]] = (-math.inf, {})
        self._mark_times: dict[str, int] = {}
        self._marks_lock = asyncio.Lock()

    async def aclose(self) -> None:
        await self._http.aclose()
        await self._hl.aclose()

    async def _get(self, path: str, params: dict | None = None):
        r = await self._http.get(path, params=params)
        if r.status_code != 200:
            raise RuntimeError(f"Binance {path} {r.status_code}")
        return r.json()

    @staticmethod
    def _fixed_contract(ticker: str) -> str | None | bool:
        """A contract the tables name (Korean, commodity), None for none, True for a US name (Binance's list)."""
        if ticker.endswith((".KS", ".KQ")):
            return KR_CONTRACTS.get(ticker[:-3])
        if ticker in COMMODITY_CONTRACTS:
            return COMMODITY_CONTRACTS[ticker]
        if ticker.startswith("^") or "=" in ticker:
            return None
        return True

    def known_contract(self, ticker: str) -> bool:
        """#999 ``resolve`` from what is already read, no call: whether the ticker (or its proxy, or a leveraged
        ETF's base) has a contract by the tables and the contract list last read - none read yet, US names say no.
        For the market stream's loop, which must not wait on Binance between its session checks."""
        from .related import LEVERAGED

        def own(t: str) -> bool:
            if t.endswith((".KS", ".KQ")) and t != BETA_INDEX:       # #1271 Binance, Hyperliquid or the beta's
                hit = self._betas.get(t)
                return bool(KR_CONTRACTS.get(t[:-3]) or (hit is not None and hit[1] is not None)
                            or ((c := hyperliquid.KR_CONTRACTS.get(t[:-3])) is not None and self._hl.known(c)))
            fixed = self._fixed_contract(t)
            return t.replace("-", "").replace(".", "") in self._us if fixed is True else bool(fixed)

        ticker = ticker.upper()
        if own(ticker):
            return True
        if (proxy := PROXIES.get(ticker)) is not None:
            return own(proxy)
        if (lever := LEVERAGED.get(ticker)) is not None:
            base = lever[0]
            return own(base) or (base in PROXIES and own(PROXIES[base]))
        return False

    def _waits_for_list(self, ticker: str) -> bool:
        """#858 whether ``resolve`` waits on Binance's contract list for ``ticker`` and may find a contract there: a US
        name (its own, its proxy's or a leveraged ETF's base's). Not the tables' answers (Korean, commodity, an
        index or FX: no call), nor a crypto pair (``BTC-USD``: it waits, but the list's TradFi names never match)."""
        from .related import LEVERAGED

        def listed(t: str) -> bool:
            return self._fixed_contract(t) is True and not t.endswith("-USD")

        if listed(ticker):
            return True
        if (proxy := PROXIES.get(ticker)) is not None:
            return listed(proxy)
        if (lever := LEVERAGED.get(ticker)) is not None:
            base = lever[0]
            return listed(base) or (base in PROXIES and listed(PROXIES[base]))
        return False

    async def contract_for(self, ticker: str) -> str | None:
        """The Binance perpetual tracking this Yahoo ticker, or None."""
        ticker = ticker.upper()
        fixed = self._fixed_contract(ticker)
        if fixed is not True:
            return fixed or None
        if self._clock() - self._us_loaded >= CONTRACTS_TTL_SEC:
            # All callers share the same failure too, allowing their existing retry policy to run.
            await self._flights.run(("exchangeInfo",), self._load_contracts)
        # BRK-B (Yahoo) / BRK.B (Toss) is BRKB on Binance.
        return self._us.get(ticker.replace("-", "").replace(".", ""))

    async def _load_contracts(self) -> None:
        info = await self._get("/fapi/v1/exchangeInfo")
        self._us = {
            s["baseAsset"]: s["symbol"] for s in info.get("symbols", [])
            if s.get("contractType") == "TRADIFI_PERPETUAL" and s.get("underlyingType") == "EQUITY"
            and s.get("quoteAsset") == "USDT" and s.get("status") == "TRADING"
        }
        self._us_loaded = self._clock()

    def _anchor_close(self, ticker: str, session: Session, now: datetime) -> tuple[date, float, datetime, bool]:
        """(session date, close, close moment, open now) for the last session that has ended."""
        # Yahoo sometimes returns a row with a NaN close (KR listings especially): not a bar.
        bars = [(day, close) for day, close in self._daily_closes(ticker) if math.isfinite(close) and close > 0]
        finished = [(day, close) for day, close in bars if session.close_moment(day) <= now]
        if not finished:
            raise ValueError(f"no finished daily bar for {ticker}")
        day, close = finished[-1]
        if session.futures:
            return day, close, session.close_moment(day), futures_open(now)
        local = now.astimezone(session.zone)
        opens, closes = session.hours(local.date())
        # Open = a weekday inside today's hours with a bar for today (a holiday has none).
        is_open = (local.weekday() < 5 and opens <= local.time() < closes
                   and any(d == local.date() for d, _ in bars))
        return day, close, session.close_moment(day), is_open

    async def _read_marks(self, max_age: float) -> tuple[dict[str, float], dict[str, int]]:
        """Read all current marks and their source timestamps together."""
        async with self._marks_lock:
            if self._clock() - self._marks[0] >= max_age:
                rows = await self._get("/fapi/v1/premiumIndex")
                marks = {r["symbol"]: float(r["markPrice"]) for r in rows if "markPrice" in r}
                # #999 Binance's own stamp of each mark (ms), the stream message's source_at
                self._mark_times = {r["symbol"]: r["time"] for r in rows
                                    if isinstance(r.get("time"), int) and not isinstance(r.get("time"), bool)}
                self._marks = (self._clock(), marks)
            return self._marks[1], self._mark_times

    async def _mark_at(self, contract: str, moment: datetime) -> float:
        """Close of the 1-minute mark-price bar that ends at ``moment``."""
        key = (contract, int(moment.timestamp()))
        if (mark := self._anchors.get(key)) is not None:
            return mark
        if hyperliquid.is_contract(contract):
            return await self._flights.run(("anchor", key), lambda: self._read_hl_mark_at(key, contract, moment))
        if demand.in_pass():
            return await demand.once_per_pass((self, "anchor", key), lambda: self._read_mark_at(key, contract, moment))
        return await self._flights.run(("anchor", key), lambda: self._read_mark_at(key, contract, moment))

    async def _read_mark_at(self, key: tuple[str, int], contract: str, moment: datetime) -> float:
        start_ms = int(moment.timestamp() * 1000) - 60_000
        rows = await self._get("/fapi/v1/markPriceKlines", {"symbol": contract, "interval": "1m",
                                                            "startTime": start_ms, "limit": 1})
        if not rows or int(rows[0][0]) != start_ms:
            raise ValueError(f"Binance has no {contract} mark price at {_iso(moment)}")
        if len(self._anchors) >= CACHE_MAX:
            self._anchors.clear()
        self._anchors[key] = mark = float(rows[0][4])
        return mark

    async def _read_hl_mark_at(self, key: tuple[str, int], contract: str, moment: datetime) -> float:
        mark = await self._hl.mark_at(contract, moment)
        if len(self._anchors) >= CACHE_MAX:
            self._anchors.clear()
        self._anchors[key] = mark
        return mark

    async def _mark_now(self, contract: str, marks_age: float, stamps: dict[str, int] | None) -> float:
        """The contract's mark price now, from its own venue; Binance's stamp of it goes into ``stamps``."""
        if hyperliquid.is_contract(contract):
            return await self._hl.mark(contract, marks_age)
        marks, mark_times = await (self._read_marks(marks_age) if stamps is None else
                                   demand.once_per_pass((self, "marks"), lambda: self._read_marks(marks_age)))
        mark = marks.get(contract)
        if mark is None:
            raise ValueError(f"Binance has no mark price for {contract}")
        if stamps is not None and (stamp := mark_times.get(contract)) is not None:
            stamps[contract] = stamp
        return mark

    @staticmethod
    def _cached(hit: tuple[float, object] | None):
        """(found, value) of a cache entry; a remembered failure is raised again."""
        if hit is None:
            return False, None
        if isinstance(hit[1], Exception):
            raise hit[1]
        return True, hit[1]

    @staticmethod
    def _key(key):
        """#1230 a cache · flight key as the view in hand keeps it (desk.view): a guest's estimates apart from the
        owner's - an owner's cached one (its ``fetched_at``, how fast it answers) would tell another account which
        tickers the owner's board reads off hours, the ones the KIS feed subscribes. The owner's key as it was."""
        return (view.GUEST_KEY, key) if view.guest() else key

    def _estimate_entry(self, ticker: str) -> tuple[float, object] | None:
        hit = self._cache.entry(self._key(ticker))
        if hit is not None and isinstance(hit[1], Estimate) and not current_estimate(
                ticker, hit[1].fetched_at, self._now()):
            return None
        return hit

    async def estimate(self, ticker: str, *, stages: EstimateStages | None = None) -> Estimate | None:
        """None when Binance has no contract for the ticker. A failure is remembered for the
        cache window too, so a page polling a broken ticker does not hammer Binance/Yahoo.
        #858: askers of one ticker at once share one computation.
        #999 the api of split roles takes the collector's estimate (desk.demand) when there is one, and marks the
        ticker read on every call that gives a closed market's estimate - a hit too, so that the collector keeps
        computing it (no contract, or the market open: nothing for it to collect)."""
        ticker = ticker.upper()
        # #1230 a guest's request neither reads the shared tier (a hit there is a ticker the owner's screens mark)
        # nor marks (desk.demand.want): it computes its own, kept under its own key
        if demand.enabled() and not view.guest():
            hit = await shared_cache.aget(SHARED_NS, ticker)
            if (hit is not None and (shared := shared_estimate(ticker, hit[0])) is not None
                    and current_estimate(ticker, shared.fetched_at, self._now())):
                demand.want(SHARED_NS, ticker)
                return shared
        found, value = self._cached(self._estimate_entry(ticker))   # its value may be None: no contract
        if not found:
            value = await self._flights.run(self._key(ticker), lambda: self._estimate(ticker, stages))
        if value is not None and value.market_state == "closed" and not view.guest():   # #1230 the owner's marks only
            demand.want(SHARED_NS, ticker)
        return value  # type: ignore[return-value]

    async def last_close(self, ticker: str) -> LastClose | Estimate | None:
        """#858 the last regular close without the contract's marks (no Binance call): a cached estimate
        answers it, else the daily closes (cached, desk.estimate.yahoo_daily_closes). None without a contract."""
        ticker = ticker.upper()
        hit = self._estimate_entry(ticker)
        if hit is not None and not isinstance(hit[1], Exception):   # an estimate's failure may be Binance's
            return hit[1]  # type: ignore[return-value]
        early = None
        if self._waits_for_list(ticker) and self._clock() - self._us_loaded >= CONTRACTS_TTL_SEC:
            # #858 the contract list not read yet (a restart's first board): the close beside it, not after it.
            # Only a ticker whose answer waits on that list: a US name without a contract (known only from the
            # list) has its daily closes read for nothing while the list loads - the trade-off taken
            early = asyncio.ensure_future(
                asyncio.to_thread(self._anchor_close, ticker, session_of(ticker), self._now()))
        try:
            found = await self.resolve(ticker)
        except BaseException:
            if early is not None:
                early.add_done_callback(_retrieved)
            raise
        if found is None:
            if early is not None:
                early.add_done_callback(_retrieved)
            return None
        contract, method, basis, multiple = found
        day, close, _at, is_open = await (early if early is not None else asyncio.to_thread(
            self._anchor_close, ticker, session_of(ticker), self._now()))
        return LastClose(ticker=ticker, last_close=_round(close), last_close_date=day.isoformat(),
                         market_state="open" if is_open else "closed", contract=contract, method=method,
                         basis=basis, multiple=multiple)

    async def change_split(self, ticker: str, price: float, session: str, source: str, at: str | None,
                           close: float | None = None, close_date: str | None = None) -> dict | None:
        """#1001 :func:`change_split` for a KRX stock (``.KS`` · ``.KQ``) from its daily closes - cached
        (desk.estimate.yahoo_daily_closes), with or without a contract. ``close`` · ``close_date``: the row's base
        (the KRX after-hours auction knows today's close before Yahoo does). None for other tickers."""
        ticker = ticker.upper()
        if not ticker.endswith((".KS", ".KQ")):
            return None
        now = self._now()
        today = now.astimezone(KRX.zone).date()
        bars = await asyncio.to_thread(self._daily_closes, ticker)
        finished = [(d, c) for d, c in bars if KRX.close_moment(d) <= now]
        today_close = close if close_date == today.isoformat() else None
        return change_split(price, finished, today, session, source, at, today_close)

    async def collect(self, ticker: str) -> tuple[Estimate, str | None] | None:
        """#999 the collector's ``estimate`` handler (desk.demand.serve): the ticker's estimate computed now with
        one mark snapshot per pass, at most COLLECT_MARKS_SEC old when taken, shared for the
        api while it is a closed market's estimate. (estimate, Binance's stamp of the mark as ISO UTC) then, else
        None - no contract, the market open or NXT trading (the live quote or the NXT trade is the price). Never
        reads the shared tier (its own value back); a failure propagates and demand.serve backs the ticker off."""
        ticker = ticker.upper()
        if not _TICKER.match(ticker):
            return None                    # the wanted set is the api's, sealed - yet only a ticker is looked up
        used: dict[str, int] = {}

        async def compute():
            return await self._compute(ticker, marks_age=COLLECT_MARKS_SEC, stamps=used)

        # The pass already deduplicates tickers. Its timeout must cancel this ticker's work.
        result = await compute() if demand.in_pass() else await self._flights.run(("collect", ticker), compute)
        self._remember(ticker, result)
        if result is None or result.market_state != "closed":
            return None
        await shared_cache.aput(SHARED_NS, ticker, result.to_dict(), SHARED_KEEP_SEC)
        stamp = used.get(result.contract)       # the mark this estimate used (another pass may have read newer)
        return result, (_iso(datetime.fromtimestamp(stamp / 1000, UTC)) if stamp else None)

    async def _estimate(self, ticker: str, stages: EstimateStages | None = None) -> Estimate | None:
        try:
            result = await self._compute(ticker, stages=stages)
        except Exception as exc:
            self._remember(ticker, exc)
            raise
        self._remember(ticker, result)
        return result

    async def warm(self, tickers: list[str], ahead: float = 0.0, parallel: int = 4, open_only: bool = True) -> int:
        """#536 the quote board's first look, paid before a page asks: the contract list, each ticker's daily
        closes read again before they expire (``ahead``) and its close-time mark - only while its market is
        open or about to open (``open_only``; closed, nothing is asked). Tickers without a contract are left
        alone; one failing does not stop the others. How many were warmed."""
        gate = asyncio.Semaphore(parallel)

        async def one(ticker: str) -> bool:
            if open_only and not trading_soon(ticker, self._now()):
                return False
            async with gate:
                if await self.resolve(ticker) is None:
                    return False
                if self._daily_closes is yahoo_daily_closes:        # an injected source keeps its own cache
                    await asyncio.to_thread(yahoo_daily_closes, ticker.upper(), ahead)
                self._cache.pop(ticker.upper(), None)               # so the estimate below reads the new rows
                await self.estimate(ticker)
                return True

        got = await asyncio.gather(*(one(t) for t in tickers), return_exceptions=True)
        return sum(1 for g in got if g is True)

    def _remember(self, ticker: str, value: object) -> None:
        self._cache.put(self._key(ticker), value)

    async def _beta(self, ticker: str) -> tuple[float, int, str] | None:
        """#1271 the stock's beta against KODEX 200, cached for a day (the closes are daily)."""
        hit = self._betas.get(ticker)
        if hit is not None and self._clock() - hit[0] < CONTRACTS_TTL_SEC:
            return hit[1]

        try:
            # #858 the stock's and the index's closes side by side: two cold reads cost one round trip, not two
            # #1318 the beta's own longer bars (yahoo_beta_closes, a day's cache), not the anchor's 15 days
            closes = self._beta_closes or self._daily_closes
            reads = [asyncio.to_thread(closes, ticker), asyncio.to_thread(closes, BETA_INDEX)]
            if self._beta_closes is not None:
                # the anchor's 15 days alongside (the estimate reads them next): a cold estimate still waits on
                # Yahoo once, not the beta's reads and then the anchor's (#858). Its failure is the anchor's to meet.
                reads.append(asyncio.to_thread(self._daily_closes, ticker))
            stock, index, *_warm = await asyncio.gather(*reads, return_exceptions=True)
            for got in (stock, index):
                if isinstance(got, BaseException):
                    raise got
            beta = index_beta(stock, index)
        except Exception:       # no closes for the stock or the index: no beta, the next source decides
            log.warning("beta of %s against %s unavailable", ticker, BETA_INDEX, exc_info=True)
            return None
        if len(self._betas) >= CACHE_MAX:
            self._betas.clear()
        self._betas[ticker] = (self._clock(), beta)
        return beta

    async def candidates(self, ticker: str, *, first: bool = False) -> list[tuple[str, str, str | None, float]]:
        """#1271 every source that could price ``ticker``, best first, each (contract, method, basis, multiple).
        A Korean stock: its Binance contract, its Hyperliquid contract, then the KOSPI 200 contract (Binance,
        else Hyperliquid) times its beta. Anything else: ``resolve``'s one answer. The next one is used when
        a source fails at read time. #858 ``first``: only the best one (``resolve``) - the later sources are not
        looked up once one is found (a stock with its own contract reads neither Hyperliquid's listing nor its
        beta's closes)."""
        ticker = ticker.upper()
        if not ticker.endswith((".KS", ".KQ")) or ticker == BETA_INDEX:
            found = await self.resolve(ticker)
            return [found] if found else []
        out: list[tuple[str, str, str | None, float]] = []
        if own := KR_CONTRACTS.get(ticker[:-3]):
            out.append((own, "binance_perp_mark", None, 1.0))
            if first:
                return out
        hl_own = hyperliquid.KR_CONTRACTS.get(ticker[:-3])
        try:
            if hl_own and await self._hl.listed(hl_own):
                out.append((hl_own, "hyperliquid_perp_mark", None, 1.0))
                if first:
                    return out
        except Exception:
            log.warning("Hyperliquid listing unavailable", exc_info=True)
        if (beta := await self._beta(ticker)) is not None:
            out.append((KR_CONTRACTS[BETA_INDEX[:-3]], "index_beta", BETA_INDEX, beta[0]))
            if first:
                return out
            try:
                if await self._hl.listed(hyperliquid.KOSPI200_CONTRACT):
                    out.append((hyperliquid.KOSPI200_CONTRACT, "index_beta", BETA_INDEX, beta[0]))
            except Exception:
                log.warning("Hyperliquid listing unavailable", exc_info=True)
        return out

    async def resolve(self, ticker: str) -> tuple[str, str, str | None, float] | None:
        """(contract, method, basis ticker, multiple) for ``ticker``, or None: its own contract,
        else a proxy's, else (a leveraged ETF) its base's — own or proxy — with the multiple. A Korean
        stock goes through ``candidates`` (Binance, Hyperliquid, index beta) and gets the first."""
        from .related import LEVERAGED

        ticker = ticker.upper()
        if ticker.endswith((".KS", ".KQ")) and ticker != BETA_INDEX:
            found = await self.candidates(ticker, first=True)
            return found[0] if found else None
        own = await self.contract_for(ticker)
        if own:
            return own, "binance_perp_mark", None, 1.0
        proxy = PROXIES.get(ticker)
        if proxy:
            contract = await self.contract_for(proxy)
            return (contract, "proxy", proxy, 1.0) if contract else None
        lever = LEVERAGED.get(ticker)
        if lever:
            base, multiple = lever
            contract = await self.contract_for(base)
            if not contract and PROXIES.get(base):
                contract = await self.contract_for(PROXIES[base])
            return (contract, "leveraged", base, float(multiple)) if contract else None
        return None

    async def _compute(self, ticker: str, marks_age: float = MARKS_TTL_SEC,
                       stamps: dict[str, int] | None = None, stages: EstimateStages | None = None) -> Estimate | None:
        session = session_of(ticker)
        # #1399 a Korean stock's NXT trade (every source of one reads it off hours, _wants_nxt) beside its sources'
        # lookup too - the index beta's closes (Yahoo) for a stock with no contract of its own
        early = self._nxt_ahead(ticker, "index_beta", session, self._now()) if _korean(ticker) else None
        # #1399 and, for a screen's estimate, the marks the anchor reads next (_reads_ahead) - of the contract the
        # stock most likely reads (_likely_contract), so a stock with none of its own does not wait for its beta first
        reads_ahead = stages is None and stamps is None
        ahead = (self._reads_ahead(_likely_contract(ticker), session, self._now(), early, marks_age)
                 if early is not None and reads_ahead else _Ahead())
        # #1357 the best source only: the later ones (Hyperliquid's listing, the beta's closes) are looked up when it
        # fails at read time (_sources), not before every cold estimate
        try:
            async with stages.binance if stages else nullcontext():
                found = await self.candidates(ticker, first=True)
        except BaseException:
            ahead.closed = True
            if early is not None:
                early.add_done_callback(_retrieved)
            raise
        if not found:
            ahead.closed = True
            if early is not None:
                early.add_done_callback(_retrieved)
            return None
        now = self._now()
        # #1357 a market that cannot be open now: the NXT trade the anchor reads (Naver) beside the closes (Yahoo)
        if early is None:
            early = self._nxt_ahead(ticker, found[0][1], session, now)
        if ahead.contract != found[0][0]:       # guessed another contract (or none): its reads are not taken
            ahead.closed = True
            if early is not None and reads_ahead:
                ahead = self._reads_ahead(found[0][0], session, now, early, marks_age)
        # A board can fetch other tickers' closes while this ticker reads Binance. Each ticker
        # still derives the anchor minute from its own close and market clock exactly once.
        try:
            async with stages.closes if stages else nullcontext():
                day, close, close_at, is_open = await asyncio.to_thread(self._anchor_close, ticker, session, now)
        except BaseException:
            ahead.closed = True
            if early is not None:
                early.add_done_callback(_retrieved)
            raise
        first: Exception | None = None     # the best source's failure is the one a caller sees
        read = None
        i = 0
        while read is None:
            contract, method, basis, multiple = found[i]
            try:
                async with stages.binance if stages else nullcontext():
                    # #1357 the close's mark beside the NXT trade, then the mark now beside the NXT trade's mark
                    # (a missing close mark reads neither, as before)
                    anchor, nxt = await self._anchor_reads(ticker, contract, method, close_at, is_open,
                                                           nxt=early if i == 0 else None, ahead=ahead)
                    mark_now = ahead.get(("now", contract))
                    (anchor_price, anchor_at, at_anchor, source, nxt_open), mark = await self._anchor(
                        contract, close, close_at, anchor, nxt, now,
                        mark_now if mark_now is not None else self._mark_now(contract, marks_age, stamps), ahead=ahead)
                read = contract, method, basis, multiple
            except Exception as exc:
                first = first or exc
                ahead.closed = True                 # the first source's reads ahead: nothing more starts
                if i == 0 and _korean(ticker):
                    async with stages.binance if stages else nullcontext():
                        found = await self._sources(ticker, found[0])
                if i == len(found) - 1:
                    raise first
                log.warning("%s estimate from %s (%s) failed, trying the next source", ticker, contract, method,
                            exc_info=True)
                i += 1
        contract, method, basis, multiple = read  # type: ignore[misc]
        move = multiple * (mark / at_anchor - 1)
        # #209: while NXT trades (08:00-08:50, 15:40-20:00 KST) its last trade is the price - no
        # estimate on top; after 20:00 the contract's move since that trade is the estimate
        value = _round(anchor_price) if nxt_open else _round(anchor_price * max(1 + move, MIN_FRACTION))
        # against the regular close either way (the page says "종가 대비"); with the close as the
        # anchor this is the contract's move itself
        change = move if source == "close" else value / close - 1
        state = "open" if is_open else "nxt" if nxt_open else "closed"
        return Estimate(
            ticker=ticker, estimate=value, change_pct=round(change * 100, 2),
            last_close=_round(close), last_close_date=day.isoformat(), close_at=_iso(close_at),
            contract=contract, contract_price=mark, contract_price_at_close=anchor,
            market_state=state, fetched_at=_iso(now),
            method=method, basis=basis, multiple=multiple,
            anchor_source=source, anchor_price=_round(anchor_price), anchor_at=_iso(anchor_at),
            contract_move_pct=round(move * 100, 2),
            **(await self._beta_fields(ticker, method)),
        )

    async def _beta_fields(self, ticker: str, method: str) -> dict:
        if method != "index_beta":
            return {}
        beta = await self._beta(ticker)
        return {"beta_samples": beta[1], "beta_window": beta[2]} if beta else {}

    async def _sources(self, ticker: str, best: tuple[str, str, str | None, float]
                       ) -> list[tuple[str, str, str | None, float]]:
        """#1357 after the best source failed at read time: it, then every later one (``candidates``). A Korean stock's
        only (``_korean``): anything else has one source (``resolve``), and its failure is the caller's at once."""
        return [best, *(found for found in await self.candidates(ticker) if found != best)]

    @staticmethod
    def _wants_nxt(ticker: str, method: str, is_open: bool) -> bool:
        """Whether the anchor reads the NXT trade (#204): a Korean stock off hours, whatever its source."""
        return method in ("binance_perp_mark", "hyperliquid_perp_mark", "index_beta") and ticker.endswith(
            (".KS", ".KQ")) and not is_open

    def _nxt_ahead(self, ticker: str, method: str, session: Session, now: datetime) -> asyncio.Future | None:
        """#1357 the NXT trade's read, started before the closes are read when they cannot say the market is open
        (``_anchor_close``: a weekday inside the session's hours) - the anchor reads it then. None otherwise: inside
        the hours the closes decide (a holiday reads it after them, as before)."""
        if not self._wants_nxt(ticker, method, False) or session.futures:
            return None
        local = now.astimezone(session.zone)
        opens, closes = session.hours(local.date())
        if local.weekday() < 5 and opens <= local.time() < closes:
            return None
        return asyncio.ensure_future(self._nxt_trade(ticker[:-3]))

    async def _anchor_reads(self, ticker: str, contract: str, method: str, close_at: datetime, is_open: bool,
                            nxt: asyncio.Future | None = None, ahead: dict | None = None) -> tuple:
        """#1357 the contract's mark at the close and the NXT trade (when the anchor reads it, else None - ``nxt``:
        its read already started), read together: (mark at the close, NXT trade). The mark's failure is raised
        first, once both have finished."""
        reads: list[Awaitable] = [self._mark_ahead(ahead, contract, close_at)]
        wants = self._wants_nxt(ticker, method, is_open)
        if wants:
            reads.append(nxt if nxt is not None else self._nxt_trade(ticker[:-3]))
        elif nxt is not None:
            nxt.add_done_callback(_retrieved)        # the closes say the market is open after all: not used
        return tuple(_first_failure(await asyncio.gather(*reads, return_exceptions=True))) + ((None,) * (not wants))

    async def _anchor(self, contract: str, close: float, close_at: datetime, at_close: float, nxt, now: datetime,
                      *also: Awaitable, ahead: dict | None = None) -> tuple:
        """((price, moment, contract mark then, "close" | "nxt", NXT trading now), *also's results): the regular
        close, or for a Korean stock the NXT trade after it (#204, ``nxt`` from ``_anchor_reads``) - real trading
        since the close, so only the contract's move after that trade is a guess. #1357 ``also`` is read beside
        the NXT trade's mark; its failures are raised first."""
        # only a trade after this close and not in the future (Friday's NXT trade read on
        # Monday afternoon is older than Monday's close and is skipped)
        if nxt and close_at < nxt[1] <= now:
            price, at, *rest = nxt
            moment = at.replace(second=0, microsecond=0)    # the 1-minute mark bar ending there
            *got, at_nxt = _first_failure(await asyncio.gather(*also, self._mark_ahead(ahead, contract, moment),
                                                                return_exceptions=True))
            return ((price, moment, at_nxt, "nxt", bool(rest and rest[0])), *got)
        got = _first_failure(await asyncio.gather(*also, return_exceptions=True))
        return ((close, close_at, at_close, "close", False), *got)

    def _reads_ahead(self, contract: str, session: Session, now: datetime, early: asyncio.Future,
                     marks_age: float) -> _Ahead:
        """#1399 a market that cannot be open now (``early``: the NXT trade's read, already started): the contract's
        marks the anchor reads next, started before their inputs are known for sure - the mark at the close
        ``_last_close`` guesses beside the closes, then, once that mark is in, the mark now and (once the NXT trade
        is in too) the mark of its minute. Keyed (contract, moment) and ("now", contract); ``_mark_ahead`` takes one
        only for the very moment the anchor asks, so a guess that misses (Yahoo without today's close) is read after
        the closes as before. A missing close mark reads neither of the others, as before, and nothing starts once
        the compute has failed (``_Ahead.closed``). A cold estimate waits on its origins twice, not three times.
        Each is a ``_mark_at`` / ``_mark_now`` read as before (their caches, flights and views)."""
        ahead = _Ahead()
        ahead.contract = contract
        close_at = _last_close(session, now)
        if close_at is None:
            return ahead

        def start(key: tuple, read: Awaitable) -> asyncio.Future:
            task = asyncio.ensure_future(read)
            task.add_done_callback(_retrieved)          # a guess nobody takes: its failure is nobody's
            ahead[key] = task
            return task

        def ok(task: asyncio.Future) -> bool:
            return task.done() and not task.cancelled() and task.exception() is None

        def next_reads(_task: asyncio.Future) -> None:
            if ahead.closed or not ok(at_close):
                return
            if ("now", contract) not in ahead:
                start(("now", contract), self._mark_now(contract, marks_age, None))
            if not ok(early):
                return
            nxt = early.result()
            if not nxt or not close_at < nxt[1] <= now:      # as _anchor reads it
                return
            moment = nxt[1].replace(second=0, microsecond=0)
            if (contract, int(moment.timestamp())) not in ahead:
                start((contract, int(moment.timestamp())), self._mark_at(contract, moment))

        at_close = start((contract, int(close_at.timestamp())), self._mark_at(contract, close_at))
        at_close.add_done_callback(next_reads)
        early.add_done_callback(next_reads)
        return ahead

    def _mark_ahead(self, ahead: dict | None, contract: str, moment: datetime) -> Awaitable[float]:
        """#1399 the mark at ``moment`` read ahead (``_reads_ahead``), else read now."""
        started = (ahead or {}).get((contract, int(moment.timestamp())))
        return started if started is not None else self._mark_at(contract, moment)

    async def _nxt_trade(self, code: str) -> tuple[float, datetime, bool] | None:
        """The NXT trade, cached for NXT_TTL_SEC (a board polls every few seconds); askers of one code at once
        share one read (#1010)."""
        if self._after_hours is None:
            return None
        cached = self._nxt.get(self._key(code))
        if cached and self._clock() - cached[0] < NXT_TTL_SEC:
            return cached[1]  # type: ignore[return-value]
        return await self._flights.run(self._key(("nxt", code)), lambda: self._read_nxt(code))

    async def _read_nxt(self, code: str) -> tuple[float, datetime, bool] | None:
        key = self._key(code)
        async with self._naver_guest.hold():
            found = await asyncio.to_thread(self._after_hours, code)
        if found:
            _keep(self._nxt_listed, key)
        _keep(self._nxt, key, (self._clock(), found))
        return found

    async def _overtime_trade(self, code: str) -> Overtime | None:
        """#283: today's KRX after-hours trade, cached like the NXT trade. None for a stock seen on NXT."""
        key = self._key(code)
        if self._overtime is None or key in self._nxt_listed:
            return None
        cached = self._ot.get(key)
        if cached and self._clock() - cached[0] < AFTER_HOURS_TTL_SEC:
            return cached[1]  # type: ignore[return-value]
        async with self._naver_guest.hold():
            found = await asyncio.to_thread(self._overtime, code)
        _keep(self._ot, key, (self._clock(), found))
        return found

    async def minute_marks(self, ticker: str, since: datetime, pages: int = MINUTE_PAGES) -> list[dict]:
        """#674 the mark price of ``ticker``'s contract (its own or a proxy's) as 1-minute bars from
        ``since`` (oldest first, the last one still forming), in the contract's own price - for returns,
        not levels. Empty when there is no contract. Not cached: the caller keeps what it has read."""
        found = await self.resolve(ticker)
        if found is None:
            return []
        rows: list = []
        start = int(since.timestamp() * 1000)
        for _ in range(pages):
            page = await self._get("/fapi/v1/markPriceKlines", {
                "symbol": found[0], "interval": "1m", "startTime": start, "limit": MINUTE_LIMIT})
            rows += page
            if len(page) < MINUTE_LIMIT:
                break
            start = int(page[-1][0]) + 1
        return [{"at": _iso(datetime.fromtimestamp(int(r[0]) / 1000, UTC)), "open": float(r[1]),
                 "high": float(r[2]), "low": float(r[3]), "close": float(r[4])} for r in rows]

    async def candles(self, ticker: str, interval: str) -> dict | None:
        """Estimated bars of ``ticker`` since its last close: the contract's mark-price bars,
        each moved by the same anchor ratio (times the multiple for a leveraged ETF). None when
        there is no contract. 10-minute bars are two 5-minute ones."""
        if interval not in CANDLE_INTERVALS:
            raise ValueError(f"interval must be one of {', '.join(CANDLE_INTERVALS)}")
        ticker = ticker.upper()
        key = self._key(f"candles:{ticker}:{interval}")      # #1230 a guest's apart, as estimate's
        # #858: the cache holds the value (since #628), not (stamp, value) - reading it as a pair raised
        # KeyError 0 on every ask inside the window ("estimated candles for NQ=F failed: 0")
        found, value = self._cached(self._cache.entry(key))
        if found:
            return value  # type: ignore[return-value]
        return await self._flights.run(key, lambda: self._candles_kept(key, ticker, interval))

    async def _candles_kept(self, key, ticker: str, interval: str) -> dict | None:
        try:
            result = await self._candles(ticker, interval)
        except Exception as exc:
            self._cache.put(key, exc)               # #628 a failure briefly: the cache's own ESTIMATE_TTL_SEC
            raise
        self._cache.put(key, result, CANDLES_TTL_SEC)
        return result

    async def _bars(self, contract: str, interval: str, since: datetime, now: datetime) -> list:
        """The contract's mark-price (Hyperliquid: trade-price) bars since ``since``, as Binance klines rows
        ([t_ms, open, high, low, close, ...]), the latest stretch a chart needs."""
        if hyperliquid.is_contract(contract):
            if CANDLE_INTERVALS[interval] not in hyperliquid.INTERVALS:
                raise ValueError(f"Hyperliquid has no {interval} bars")
            rows = await self._hl.candles(contract, CANDLE_INTERVALS[interval], since, now)
            return rows[-CANDLE_LIMIT * 2:]
        rows = []
        start = int(since.timestamp() * 1000)
        for _ in range(CANDLE_PAGES):
            page = await self._get("/fapi/v1/markPriceKlines", {
                "symbol": contract, "interval": CANDLE_INTERVALS[interval], "startTime": start, "limit": CANDLE_LIMIT})
            rows += page
            if len(page) < CANDLE_LIMIT:
                break
            start = int(page[-1][0]) + 1
        return rows[-CANDLE_LIMIT * 2:]   # a chart needs the latest stretch, not all of a holiday week

    async def _candles(self, ticker: str, interval: str) -> dict | None:
        found = await self.candidates(ticker, first=True)      # #1357 the later sources when it fails, as _compute
        if not found:
            return None
        now = self._now()
        session = session_of(ticker)
        early = self._nxt_ahead(ticker, found[0][1], session, now)
        try:
            day, close, close_at, is_open = await asyncio.to_thread(self._anchor_close, ticker, session, now)
        except BaseException:
            if early is not None:
                early.add_done_callback(_retrieved)
            raise
        first = None
        i = 0
        while True:
            contract, method, basis, multiple = found[i]
            try:
                # #1357 the close's mark beside the NXT trade; the bars after (a missing anchor reads none)
                anchor, nxt = await self._anchor_reads(ticker, contract, method, close_at, is_open,
                                                       nxt=early if i == 0 else None)
                (nxt_price, nxt_at, at_nxt, source, _nxt_open), = await self._anchor(
                    contract, close, close_at, anchor, nxt, now)
                rows = await self._bars(contract, interval, close_at, now)
                break
            except Exception as exc:
                first = first or exc
                if i == 0 and _korean(ticker):
                    found = await self._sources(ticker, found[0])
                if i == len(found) - 1:
                    raise first
                log.warning("%s estimated bars from %s (%s) failed, trying the next source", ticker, contract,
                            method, exc_info=True)
                i += 1
        nxt_ms = int(nxt_at.timestamp() * 1000) if source == "nxt" else None

        def price(p: str, t: int) -> float:
            # after the NXT trade the bars move from its price (#204); before it, from the close
            if nxt_ms is not None and t >= nxt_ms:
                return nxt_price * max(1 + multiple * (float(p) / at_nxt - 1), MIN_FRACTION)
            return close * max(1 + multiple * (float(p) / anchor - 1), MIN_FRACTION)

        bars = []
        for r in rows:
            t = int(r[0])
            o, h, lo, c = price(r[1], t), price(r[2], t), price(r[3], t), price(r[4], t)
            bars.append({"t": int(r[0]), "open": o, "high": max(h, lo), "low": min(h, lo), "close": c})
        if interval == "10m":   # two 5-minute bars into one, on 10-minute boundaries
            merged: dict[int, dict] = {}
            for b in bars:
                k = b["t"] - b["t"] % 600_000
                m = merged.get(k)
                if m is None:
                    merged[k] = {**b, "t": k}
                else:
                    m.update(high=max(m["high"], b["high"]), low=min(m["low"], b["low"]), close=b["close"])
            bars = list(merged.values())
        out = [{"at": _iso(datetime.fromtimestamp(b["t"] / 1000, UTC)), "open": _round(b["open"]),
                "high": _round(b["high"]), "low": _round(b["low"]), "close": _round(b["close"]),
                "volume": 0, "estimated": True} for b in bars]
        return {"ticker": ticker, "interval": interval, "close": _round(close), "close_date": day.isoformat(),
                "close_at": _iso(close_at), "market_state": "open" if is_open else "closed",
                "contract": contract, "method": method, "basis": basis, "multiple": multiple,
                "anchor_source": source, "anchor_price": _round(nxt_price), "anchor_at": _iso(nxt_at),
                **(await self._beta_fields(ticker, method)), "bars": out}


# --- #1001: a Korean stock's day split after the KRX close - regular · off-hours · combined ------------------

def _pct(price: float, base: float) -> float:
    return round((price / base - 1) * 100, 2)


def change_split(price: float, finished: list[tuple[date, float]], today: date, session: str, source: str,
                 at: str | None, today_close: float | None = None) -> dict | None:
    """#1001 a KRX stock's change cut at today's regular close, for an off-hours price (NXT · the KRX's own
    after-hours auction · the estimate on top of them): ``change_pct`` stays against the last regular close, so
    once today's close is in it shows only the evening (a -10 % day read -0.2 % when NXT opened).

    ``finished``: the daily closes whose session has ended (oldest first); ``today_close`` stands in for today's
    close when Yahoo has not caught up yet. After today's close (``post`` · evening ``closed``):
    regular = today / previous close, extended = price / today's close, total = price / previous close.
    Before today's session (``pre``, NXT 08:00-08:50): no regular yet, extended = total = price / previous close.
    None when the bases are not known (no close, or after the close without today's)."""
    if not price or price <= 0 or not math.isfinite(price):
        return None
    done = [(d, c) for d, c in finished if d <= today and math.isfinite(c) and c > 0]
    if today_close and today_close > 0 and (not done or done[-1][0] < today):
        done.append((today, today_close))
    if not done:
        return None
    off = {"session": session, "source": source, "at": at}
    if done[-1][0] == today:
        if len(done) < 2:
            return None
        (d0, c0), (d1, c1) = done[-2], done[-1]
        return {"regular": {"pct": _pct(c1, c0), "base": _round(c0), "base_date": d0.isoformat()},
                "extended": {"pct": _pct(price, c1), "base": _round(c1), "base_date": d1.isoformat(), **off},
                "total": {"pct": _pct(price, c0), "base": _round(c0), "base_date": d0.isoformat()}}
    if session != "pre":
        return None                      # after the close without today's close: the bases are not known
    d0, c0 = done[-1]
    return {"regular": None,
            "extended": {"pct": _pct(price, c0), "base": _round(c0), "base_date": d0.isoformat(), **off},
            "total": {"pct": _pct(price, c0), "base": _round(c0), "base_date": d0.isoformat()}}


__all__ = ["COMMODITY_CONTRACTS", "FUTURES", "KRX", "KR_CONTRACTS", "PROXIES", "US", "BinanceEstimator", "Estimate",
           "LastClose", "change_split"]
