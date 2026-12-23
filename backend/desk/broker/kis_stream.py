"""Real-time trade prices from Korea Investment & Securities (KIS Open API) over its websocket (#125).

Toss has no push feed, so the live page polls it every few seconds. With a KIS app key the desk
keeps one websocket to KIS and subscribes the tickers someone is watching:

- KRX stocks and ETFs (``005930.KS``): ``H0STCNT0`` (domestic trades), keyed by the 6-digit code.
- US stocks and ETFs (``NVDA``): ``HDFSCNT0`` keyed ``D`` + exchange (NAS / NYS / AMS) + symbol.
  During the US overnight session (20:00-04:00 New York, the Korean daytime: KIS' "주간거래") the
  key is ``R`` + the day market (BAQ / BAY / BAA) + symbol instead (#238); a subscription is
  re-keyed when the session changes. Pre- and after-market trades come on the ``D`` key.
  KIS gives US trades free with no delay (the docstring of its official sample ``delayed_ccnl``).
- Everything else (indices, FX, futures, crypto, symbols with ``.`` or ``-``) is not subscribed;
  those keep the polling path.
- #677 the hour before the KRX bell (08:00 ~ 09:00 on a KRX trading day, an hour later on a late-open
  day) holds a few **standing** subscriptions whoever watches: the KOSPI / KOSDAQ index expected trade
  (``H0UPANC0``, keyed by the 4-digit sector code) and the NXT expected trade of a few large caps
  (``H0NXANC0``, the 6-digit code). They take their seats off ``MAX_SUBS`` first (the pages' tickers get
  the rest) and are dropped at the bell; ``expected()`` serves the day's last values (the pre-open
  section of GET /api/market/flow). The fields read are KIS' own examples' (open-trading-api
  ``index_exp_ccnl`` / ``exp_ccnl_nxt``): the first ten of the index frame (an older sample reads 15
  fields, a newer 30 - the same up to the tenth) and the first six of the stock frame. The KOSDAQ code
  ``1001`` and the hours KIS serves them are to be checked on the first live morning.

Demand drives the subscriptions: ``want(ticker)`` marks a ticker as watched (the live stream and
the quote board call it every round), a ticker nobody asked for in ``WANT_SEC`` is unsubscribed,
and with nothing watched for ``IDLE_SEC`` the socket is closed - outside market hours the pages
stop asking, so nothing stays subscribed overnight; with nothing watched a failing connection is
not retried either. ``latest(ticker)`` answers only while the socket is up, the ticker subscribed
on it and its last trade younger than ``FRESH_SEC``; anything else is None and the caller polls.
#1230 only the owner's requests and the desk's own background work want or read it (desk.view): another
account's request polls, and never takes a seat.

Secrets: the app key and secret only go to KIS over HTTPS (``/oauth2/Approval``) for the websocket's
approval key. KIS serves real-time data on plain ``ws://`` only, so the approval key crosses the
network unencrypted. This app subscribes quotes with it, but the same key could also subscribe the
account's real-time fill notices (they need the HTS ID as well), and it stays valid at KIS for
about a day after its issue as far as known (#1448: unconfirmed) - an accepted risk (docs/security.md §5). It is never logged: errors are
logged by type and KIS' own short message, never with a request, and the websockets library's
frame logging is held above DEBUG.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import random
import re
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone

import httpx

from .. import market_calendar, pools, view
from ..token_store import Issued, TokenStore, TokenUnavailable

log = logging.getLogger(__name__)

WS_URL = "ws://ops.koreainvestment.com:21000/tryitout"      # mock trading: port 31000
REST_URL = "https://openapi.koreainvestment.com:9443"        # mock trading: openapivts ...:29443

MAX_SUBS = 40              # KIS allows 41 registrations per session; keep one spare
MAX_WANTED = 2 * MAX_SUBS  # tickers remembered as watched; more are ignored until some lapse
WANT_SEC = 30.0            # a ticker nobody asked for this long is unsubscribed
IDLE_SEC = 300.0           # nothing watched this long: close the socket
FRESH_SEC = 60.0           # an older last trade is not served (a halt, a silently dropped feed)
SILENT_SEC = 90.0          # no frame at all (KIS sends PINGPONG regularly): the socket is dead
RECONCILE_SEC = 1.0
LOOKUPS_PER_ROUND = 2      # US exchange lookups per reconcile round, so a burst cannot stall it
# 12 hours: no KIS document we could check says how long an approval key lives (a day is unconfirmed, #1448)
APPROVAL_TTL_SEC = 12 * 3600.0
APPROVAL_MIN_GAP_SEC = 60.0      # never ask KIS for approval keys in a loop
REJECT_SEC = 600.0               # a ticker KIS refused is not asked again for this long
EXCHANGE_RETRY_SEC = 3600.0
EXCHANGE_CACHE = 512
BACKOFF_START_SEC = 1.0
BACKOFF_MAX_SEC = 60.0

KR = "H0STCNT0"
US = "HDFSCNT0"
INDEX_EXP = "H0UPANC0"     # #677 domestic index expected trade (the pre-open auction's index)
NXT_EXP = "H0NXANC0"       # #677 NXT expected trade of a stock (its pre-market)
KST = timezone(timedelta(hours=9))
PREMARKET_LEAD = timedelta(hours=1)          # the standing subscriptions start this long before the bell
PREMARKET_INDEXES = {"0001": "kospi", "1001": "kosdaq"}          # sector code -> market
PREMARKET_STOCKS = {"005930": "삼성전자", "000660": "SK하이닉스"}   # NXT-traded KOSPI large caps
STANDING_REFUSED_SEC = 3600.0   # a standing one KIS refused (a wrong code): not again this pre-open hour
STANDING_POLL_SEC = 30.0   # how often a stream with no watcher looks whether the pre-open hour began

# Yahoo's exchange codes -> KIS' US market codes. NYSE Arca / Cboe ETFs (SOXL, TQQQ ...) are AMS on KIS.
_EXCHANGES = {
    "NMS": "NAS", "NGM": "NAS", "NCM": "NAS", "NAS": "NAS", "NASDAQ": "NAS", "NIM": "NAS",
    "NYQ": "NYS", "NYS": "NYS", "NYSE": "NYS",
    "PCX": "AMS", "ASE": "AMS", "AMEX": "AMS", "BTS": "AMS", "ARCA": "AMS", "NYSEARCA": "AMS",
}
# KIS' day-market (overnight session) codes of each US exchange
_DAY_MARKETS = {"NAS": "BAQ", "NYS": "BAY", "AMS": "BAA"}
_REGULAR_MARKETS = {v: k for k, v in _DAY_MARKETS.items()}
_US_SYMBOL = re.compile(r"[A-Z]{1,5}")
_KR_CODE = re.compile(r"[0-9A-Z]{6}")


@dataclass(frozen=True)
class Tick:
    price: float
    change_pct: float | None
    received_at: str           # when the desk got it (UTC ISO)
    seen: float = field(default=0.0, compare=False)   # the same moment on the stream's clock
    traded_at: str | None = None                     # exchange execution time, if the frame supplies it


def market_of(ticker: str) -> str | None:
    """KR / US when KIS can stream the ticker, else None."""
    t = ticker.upper()
    if t.endswith((".KS", ".KQ")):
        return "KR" if _KR_CODE.fullmatch(t[:-3]) else None
    return "US" if _US_SYMBOL.fullmatch(t) else None


def us_session(now: datetime | None = None) -> str | None:
    """The US equity session by the New York clock (desk.market_calendar.us_phase): regular, pre, post,
    overnight or None (weekend). Holidays are not known here: on one nothing trades and the stream simply
    gets no ticks."""
    return market_calendar.us_phase(now)


def us_key(exchange: str, symbol: str, now: datetime | None = None) -> str:
    """The HDFSCNT0 key of a US symbol now: the day market during the overnight session."""
    if us_session(now) == "overnight" and exchange in _DAY_MARKETS:
        return f"R{_DAY_MARKETS[exchange]}{symbol}"
    return f"D{exchange}{symbol}"


def yahoo_exchange(ticker: str) -> str | None:
    """The KIS market code of a US ticker from Yahoo's exchange (blocking; run it in a thread)."""
    import yfinance as yf

    with pools.yahoo_slot():                  # #874 the process's Yahoo reads at once (desk.pools.YAHOO)
        code = (yf.Ticker(ticker).fast_info.get("exchange") or "").upper()
    return _EXCHANGES.get(code)


def _num(raw: str) -> float | None:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def parse_frame(raw: str) -> list[tuple[str, str, float, float | None]]:
    """A data frame ``0|tr_id|count|f^f^...`` -> [(tr_id, code, price, change_pct)].
    ``code`` is the 6-digit KRX code or the US symbol. Encrypted frames (``1|``, order notices)
    and anything malformed give []."""
    return [(tr_id, code, price, rate) for tr_id, code, price, rate, _key, _at in _parse_trades(raw)]


def _trade_time(day: str, hour: str) -> str | None:
    if len(day) != 8 or len(hour) != 6 or not (day + hour).isdecimal():
        return None
    try:
        stamp = datetime.fromisoformat(day + "T" + hour).replace(tzinfo=KST)
    except ValueError:
        return None
    return stamp.astimezone(UTC).isoformat(timespec="seconds")


def _parse_trades(raw: str) -> list[tuple[str, str, float, float | None, str | None, str | None]]:
    parts = raw.split("|", 3)
    if len(parts) != 4 or parts[0] != "0" or parts[1] not in (KR, US):
        return []
    tr_id = parts[1]
    try:
        count = int(parts[2])
    except ValueError:
        return []
    fields = parts[3].split("^")
    if count < 1 or len(fields) % count:
        return []
    size = len(fields) // count
    out = []
    for i in range(count):
        f = fields[i * size:(i + 1) * size]
        stream_key = None
        if tr_id == KR:
            if size < 6:
                continue
            code, price, rate = f[0], _num(f[2]), _num(f[5])
            # BSOP_DATE and STCK_CNTG_HOUR are the KRX trade date and time.
            at = _trade_time(f[33], f[1]) if size > 33 else None
        else:
            # The optional RSYM ties a trade to a particular subscription key.
            has_rsym = size >= 2 and len(f[0]) > 4 and f[0][:1] in "DR" and _US_SYMBOL.fullmatch(f[1])
            off = int(bool(has_rsym))
            if size < off + 14:
                continue
            if has_rsym:
                if f[0][4:] != f[1]:
                    continue
                stream_key = f[0]
            code, price, rate = f[off], _num(f[off + 10]), _num(f[off + 13])
            if not _US_SYMBOL.fullmatch(code.strip().upper()):
                continue
            # HDFSCNT0 KYMD and KHMS report this execution in Korea time.
            at = _trade_time(f[off + 5], f[off + 6])
        if price and price > 0 and math.isfinite(price):
            out.append((tr_id, code.strip().upper(), price, rate, stream_key, at))
    return out


def _sign(sign: str, value: float | None) -> float | None:
    """KIS' 전일대비부호: 1 상한 · 2 상승 · 3 보합 · 4 하한 · 5 하락 - the change's own sign may be dropped."""
    if value is None:
        return None
    if sign in ("4", "5"):
        return -abs(value)
    if sign == "3":
        return 0.0
    return abs(value) if sign in ("1", "2") else value


def parse_expected(raw: str) -> list[dict]:
    """#677 an expected-trade frame (``H0UPANC0`` index · ``H0NXANC0`` NXT stock) -> [{tr_id, code, hhmmss,
    price, change, rate}]. Other frames and anything malformed give []."""
    parts = raw.split("|", 3)
    if len(parts) != 4 or parts[0] != "0" or parts[1] not in (INDEX_EXP, NXT_EXP):
        return []
    tr_id = parts[1]
    try:
        count = int(parts[2])
    except ValueError:
        return []
    fields = parts[3].split("^")
    if count < 1 or len(fields) % count:
        return []
    size = len(fields) // count
    out = []
    for i in range(count):
        f = fields[i * size:(i + 1) * size]
        if tr_id == INDEX_EXP:          # 0 code · 1 time · 2 index · 3 sign · 4 change · ... · 9 rate
            if size < 10:
                continue
            code, hhmmss, price, sign, change, rate = f[0], f[1], _num(f[2]), f[3], _num(f[4]), _num(f[9])
        else:                           # 0 code · 1 time · 2 price · 3 sign · 4 change · 5 rate
            if size < 6:
                continue
            code, hhmmss, price, sign, change, rate = f[0], f[1], _num(f[2]), f[3], _num(f[4]), _num(f[5])
        if price and price > 0:
            out.append({"tr_id": tr_id, "code": code.strip(), "hhmmss": hhmmss.strip(), "price": price,
                        "change": _sign(sign, change), "rate": _sign(sign, rate)})
    return out


def premarket_window(day, is_open=None) -> tuple[datetime, datetime] | None:
    """#677 the standing subscriptions' hour on ``day`` (KST): PREMARKET_LEAD before the KRX bell up to it;
    None on a weekend or KRX holiday."""
    if day.weekday() >= 5 or not (is_open or market_calendar.is_open)("kr", day):
        return None
    bell = datetime.combine(day, market_calendar.hours("kr", day)[0], KST)
    return bell - PREMARKET_LEAD, bell


def standing_targets(now: datetime, is_open=None) -> dict[str, tuple[str, str]]:
    """#677 name -> (tr_id, tr_key) to hold now: the pre-open hour's index and NXT expected trades, else {}."""
    local = now.astimezone(KST)
    window = premarket_window(local.date(), is_open)
    if window is None or not window[0] <= local < window[1]:
        return {}
    out = {f"index:{market}": (INDEX_EXP, code) for code, market in PREMARKET_INDEXES.items()}
    out.update({f"nxt:{code}": (NXT_EXP, code) for code in PREMARKET_STOCKS})
    return out


class ApprovalError(RuntimeError):
    pass


class ApprovalDue(ApprovalError):
    """The approval key reached APPROVAL_TTL_SEC: a planned reconnect, not a failure."""


class KisStream:
    """One KIS websocket shared by every page; see the module docstring."""

    def __init__(self, app_key: str, app_secret: str, *, ws_url: str = WS_URL, rest_url: str = REST_URL,
                 connect: Callable | None = None, http: httpx.AsyncClient | None = None,
                 exchange_of: Callable[[str], Awaitable[str | None]] | None = None,
                 clock: Callable[[], float] = time.monotonic, now: Callable[[], datetime] | None = None,
                 tokens: TokenStore | None = None,
                 standing: Callable[[datetime], dict[str, tuple[str, str]]] | None = None):
        self._key, self._secret = app_key, app_secret
        # #688 the approval key shared by the desk's processes (None: this object's own, as before)
        self._slot = tokens.slot("kis_approval", app_secret) if tokens is not None else None
        self._refused_value: str | None = None     # the key KIS just refused (never logged)
        self._now = now or (lambda: datetime.now(UTC))     # the wall clock for the US session
        self._ws_url, self._rest_url = ws_url, rest_url.rstrip("/")
        self._connect = connect
        self._http = http
        self._own_http = http is None
        self._exchange_of = exchange_of or (lambda t: asyncio.to_thread(yahoo_exchange, t))
        self._clock = clock
        self._wanted: dict[str, float] = {}           # ticker -> last asked (clock)
        self._demand = asyncio.Event()
        self._subs: dict[str, tuple[str, str]] = {}    # ticker -> (tr_id, tr_key) on this socket
        self._confirmed: set[str] = set()            # request acknowledged or a valid trade received
        self._codes: dict[tuple[str, str], str] = {}   # (tr_id, code) -> ticker
        self._ticks: dict[str, Tick] = {}
        self.on_tick: Callable[[str, Tick], None] | None = None   # #690 each trade, on the loop (desk.market_bus)
        self._rejected: dict[str, float] = {}          # ticker -> until (clock)
        self._exchanges: OrderedDict[str, tuple[float, str | None]] = OrderedDict()
        self._approval: tuple[float, str] | None = None
        self._approval_asked = -APPROVAL_MIN_GAP_SEC
        self._refused_key = False
        self.connected = False
        # #143: what GET /api/live/kis shows. Kept across reconnects; nothing here is a key.
        self._last_tick: dict[str, str | None] = {"KR": None, "US": None}   # wall-clock ISO when the last trade frame arrived
        self._connected_at: str | None = None
        self._last_drop: dict | None = None            # {at, error (exception type)}
        self._last_refusal: str | None = None          # when KIS last refused the approval key
        # #677 the pre-open hour's standing subscriptions (name -> (tr_id, tr_key)) and their last values
        self._standing = standing or standing_targets
        self._fixed: dict[str, tuple[str, str]] = {}
        self._fixed_refused: dict[str, float] = {}     # name -> until (clock)
        self._expected: dict[str, dict] = {}           # name -> {price, change, rate, time, at}

    # --- what the pages use ------------------------------------------------------------------
    # #1230 never for a request that is not the owner's (desk.view): whether a ticker trades here at once tells
    # which tickers other screens subscribed - the owner's among them - and its wants would take the owner's seats
    # (MAX_WANTED, MAX_SUBS). desk.prices.ViewPrices hands such a request no stream; this is the second line.

    def want(self, ticker: str) -> None:
        if view.guest() or market_of(ticker) is None:
            return
        t = ticker.upper()
        if t not in self._wanted:
            self._prune_wants()
            if len(self._wanted) >= MAX_WANTED:
                return                   # a flood of new symbols: those keep polling
        self._wanted[t] = self._clock()
        self._demand.set()

    def subscribed(self, ticker: str) -> bool:
        """Subscribed on the open socket now (a trade may not have come yet)."""
        return not view.guest() and self.connected and ticker.upper() in self._confirmed

    def latest(self, ticker: str, max_age: float = FRESH_SEC) -> Tick | None:
        """The last trade while the socket is up and the ticker subscribed, if no older than
        ``max_age`` seconds (#257: off hours a thin ETF trades minutes apart)."""
        if view.guest():
            return None
        t = ticker.upper()
        tick = self._ticks.get(t) if self.subscribed(t) else None
        return tick if tick is not None and self._clock() - tick.seen <= max_age else None

    def expected(self, market: str) -> dict | None:
        """#677 today's last pre-open expected trades for ``market`` (kospi | kosdaq): the index and, for KOSPI,
        the NXT large caps - {index: {price, change, rate, time, at} | None, stocks: [{code, name, ...}]}; None
        when nothing came today. Kept after the bell (the opening auction's last expected value)."""
        today = self._now().astimezone(KST).date().isoformat()
        fresh = {k: v for k, v in self._expected.items() if v["at"][:10] == today}
        index = fresh.get(f"index:{market}")
        stocks = [{"code": code, "name": name, **fresh[f"nxt:{code}"]} for code, name in PREMARKET_STOCKS.items()
                  if market == "kospi" and f"nxt:{code}" in fresh]
        return {"index": index, "stocks": stocks} if index or stocks else None

    def status(self) -> dict:
        """Connection health for the owner (GET /api/live/kis). Never the app key, secret or
        approval key: only counts, ticker symbols, times and exception type names."""
        # read-only (no pruning): call it on the loop thread, where the stream changes these dicts
        now = self._clock()
        return {"connected": self.connected, "subscribed": len(self._confirmed),
                "watched": sum(1 for at in self._wanted.values() if now - at <= WANT_SEC),
                "tickers": sorted(self._confirmed), "last_tick": dict(self._last_tick),
                "refused": sorted(t for t, until in self._rejected.items() if until > now),
                "approval_refused_at": self._last_refusal,
                "connected_at": self._connected_at if self.connected else None,
                "standing": sorted(self._fixed),
                "last_drop": dict(self._last_drop) if self._last_drop else None}

    # --- the connection ----------------------------------------------------------------------

    async def run(self) -> None:
        """Forever: wait for demand, connect, keep subscriptions in step, reconnect with backoff."""
        backoff = BACKOFF_START_SEC
        while True:
            await self._wait_demand()
            if not self._live_wants() and not self._standing_now():
                self._demand.clear()              # the watchers left while this waited
                continue
            failed = False
            try:
                key = await self._approval_key()
                connect = self._connect or _default_connect
                async with connect(self._ws_url) as ws:
                    self.connected = True
                    self._connected_at = _now_iso()
                    backoff = BACKOFF_START_SEC
                    log.info("kis stream connected")
                    await self._session(ws, key)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - logged by type only: messages may carry a request
                failed = True
                if not isinstance(exc, ApprovalDue):          # a planned key rotation is not a drop
                    self._last_drop = {"at": _now_iso(), "error": type(exc).__name__}
                log.warning("kis stream dropped: %s", type(exc).__name__)
            finally:
                self.connected = False
                self._subs.clear()
                self._confirmed.clear()
                self._codes.clear()
                self._ticks.clear()
                self._fixed.clear()
            if failed:
                if not self._live_wants() and not self._standing_now():
                    self._demand.clear()          # nobody watches: do not retry until someone does
                    continue
                await asyncio.sleep(backoff + random.uniform(0, backoff / 2))
                backoff = min(backoff * 2, BACKOFF_MAX_SEC)

    async def _wait_demand(self) -> None:
        """Until a page watches a ticker or the pre-open hour's standing subscriptions are due (#677)."""
        while not self._standing_now():
            try:
                await asyncio.wait_for(self._demand.wait(), STANDING_POLL_SEC)
                return
            except TimeoutError:
                continue

    def _standing_now(self) -> dict[str, tuple[str, str]]:
        now = self._clock()
        return {n: t for n, t in self._standing(self._now()).items() if self._fixed_refused.get(n, 0) <= now}

    async def aclose(self) -> None:
        if self._own_http and self._http is not None:
            await self._http.aclose()

    async def _approval_key(self) -> str:
        now = self._clock()
        if self._approval and now < self._approval[0]:
            return self._approval[1]
        if self._slot is not None:
            # #688 issued only by the minting process, on demand (each issue notifies the owner)
            try:
                key, expires = await self._slot.get(self._issue_approval, refused=self._refused_value,
                                                    gap=lambda _refusals: APPROVAL_MIN_GAP_SEC)
            except TokenUnavailable:
                raise ApprovalError("approval key: none available yet") from None
            self._refused_value = None
            self._approval = (now + min(APPROVAL_TTL_SEC, (expires - datetime.now(UTC)).total_seconds()), key)
            return key
        if now - self._approval_asked < APPROVAL_MIN_GAP_SEC:
            raise ApprovalError("waiting before asking KIS for another approval key")
        self._approval_asked = now
        got = await self._issue_approval()
        self._approval = (now + got.life_sec, got.value)
        return got.value

    async def _issue_approval(self) -> Issued:
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=10.0)
        res = await self._http.post(f"{self._rest_url}/oauth2/Approval", json={
            "grant_type": "client_credentials", "appkey": self._key, "secretkey": self._secret})
        if res.status_code != 200:
            raise ApprovalError(f"approval key: HTTP {res.status_code}")
        try:
            key = res.json().get("approval_key")
        except ValueError:
            key = None
        if not key or not isinstance(key, str):
            raise ApprovalError("approval key: no key in the answer")
        return Issued(key, APPROVAL_TTL_SEC)

    async def keep_approval(self, ahead: float) -> bool:
        """#688 the collector's ``tokens`` job: a key only when a streaming process asked for one."""
        if self._slot is None:
            return False
        got = await self._slot.keep(self._issue_approval, ahead=ahead, on_demand=True,
                                    gap=lambda _refusals: APPROVAL_MIN_GAP_SEC)
        return got is not None          # a connected socket keeps its key until it reconnects

    def _prune_wants(self) -> None:
        now = self._clock()
        for t in [t for t, at in self._wanted.items() if now - at > WANT_SEC]:
            del self._wanted[t]
        for t in [t for t, until in self._rejected.items() if until <= now]:
            del self._rejected[t]

    def _live_wants(self, standing_count: int = 0) -> list[str]:
        self._prune_wants()      # #677 the standing subscriptions take their seats first
        seats = max(0, MAX_SUBS - standing_count)
        return sorted(self._wanted, key=self._wanted.get, reverse=True)[:seats]

    def _drop(self, ticker: str) -> tuple[str, str] | None:
        target = self._subs.pop(ticker, None)
        self._confirmed.discard(ticker)
        self._ticks.pop(ticker, None)
        if target:
            self._codes.pop(_code_key(target), None)
        return target

    async def _session(self, ws, key: str) -> None:
        reader = asyncio.create_task(self._read(ws))
        started, idle_since = self._clock(), None
        try:
            while not reader.done():
                now = self._clock()
                if self._refused_key or now - started >= APPROVAL_TTL_SEC:
                    # KIS refused the approval key, or it is due: reconnect with a new one
                    refused, self._refused_key = self._refused_key, False
                    if refused and self._approval:
                        self._refused_value = self._approval[1]   # #688 the store must not hand it back
                    self._approval = None
                    raise ApprovalError("approval key refused") if refused else ApprovalDue("approval key due")
                standing = self._standing_now()
                wanted = self._live_wants(len(standing))
                for name in [n for n in self._fixed if n not in standing]:     # #677 the bell: let them go
                    tr_id, tr_key = self._fixed.pop(name)
                    await ws.send(json.dumps(_message(key, "2", tr_id, tr_key)))
                # Release displaced quote subscriptions before taking the newly reserved slots.
                for t in [t for t in self._subs if t not in wanted or self._stale_key(t)]:
                    tr_id, tr_key = self._drop(t)       # re-keyed ones subscribe again below
                    await ws.send(json.dumps(_message(key, "2", tr_id, tr_key)))
                for name, (tr_id, tr_key) in standing.items():
                    if name not in self._fixed:
                        self._fixed[name] = (tr_id, tr_key)
                        await ws.send(json.dumps(_message(key, "1", tr_id, tr_key)))
                if wanted or standing:
                    idle_since = None
                else:
                    idle_since = idle_since or now
                    if now - idle_since >= IDLE_SEC:
                        self._demand.clear()
                        log.info("kis stream idle: closing")
                        return
                lookups = 0
                for t in wanted:
                    if t in self._subs or self._rejected.get(t, 0) > now:
                        continue
                    if market_of(t) == "US" and t not in self._exchanges:
                        if lookups >= LOOKUPS_PER_ROUND:
                            continue                  # next round
                        lookups += 1
                    target = await self._target(t)
                    if target is None:
                        self._rejected[t] = now + REJECT_SEC
                        continue
                    if _code_key(target) in self._codes:
                        continue    # 005930.KS and 005930.KQ are one KIS code: the first one streams
                    self._subs[t] = target
                    self._codes[_code_key(target)] = t
                    await ws.send(json.dumps(_message(key, "1", *target)))
                await asyncio.sleep(RECONCILE_SEC)
            reader.result()               # the reader's error ends the session
        finally:
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await reader

    async def _target(self, ticker: str) -> tuple[str, str] | None:
        if market_of(ticker) == "KR":
            return KR, ticker[:-3]
        hit = self._exchanges.get(ticker)
        if hit is None or (hit[1] is None and self._clock() - hit[0] > EXCHANGE_RETRY_SEC):
            try:
                code = await asyncio.wait_for(self._exchange_of(ticker), 10.0)
            except Exception as exc:  # noqa: BLE001 - Yahoo down: keep polling this one
                log.info("kis stream: no exchange for %s (%s)", ticker, type(exc).__name__)
                code = None
            hit = (self._clock(), code)
            self._exchanges[ticker] = hit
            while len(self._exchanges) > EXCHANGE_CACHE:
                self._exchanges.popitem(last=False)
        self._exchanges.move_to_end(ticker)
        return (US, us_key(hit[1], ticker, self._now())) if hit[1] else None

    def _stale_key(self, ticker: str) -> bool:
        """A US subscription whose key belongs to another session (overnight vs the rest)."""
        tr_id, tr_key = self._subs[ticker]
        if tr_id != US or len(tr_key) < 5:
            return False
        market = tr_key[1:4]
        exchange = _REGULAR_MARKETS.get(market, market)
        return us_key(exchange, ticker, self._now()) != tr_key

    async def _read(self, ws) -> None:
        while True:
            raw = await asyncio.wait_for(ws.recv(), SILENT_SEC)
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", "replace")
            if raw[:1] in ("0", "1"):
                seen = self._clock()
                stamp = self._now().astimezone(UTC).isoformat(timespec="seconds")
                for e in parse_expected(raw):                  # #677 the pre-open hour's expected trades
                    name = (f"index:{PREMARKET_INDEXES.get(e['code'])}" if e["tr_id"] == INDEX_EXP
                            else f"nxt:{e['code']}")
                    if name in self._fixed:
                        self._expected[name] = {"price": e["price"], "change": e["change"], "rate": e["rate"],
                                                "time": e["hhmmss"],
                                                "at": self._now().astimezone(KST).isoformat(timespec="seconds")}
                for tr_id, code, price, rate, stream_key, traded_at in _parse_trades(raw):
                    ticker = self._codes.get((tr_id, code))
                    target = self._subs.get(ticker) if ticker else None
                    if ticker and target and (stream_key is None or target == (tr_id, stream_key)):
                        self._confirmed.add(ticker)
                        self._last_tick["KR" if tr_id == KR else "US"] = stamp
                        previous = self._ticks.get(ticker)
                        if previous and previous.traded_at and traded_at and traded_at < previous.traded_at:
                            continue  # receipt is still evidence, but the latest quote must not go back in trade time
                        self._ticks[ticker] = Tick(price, rate, stamp, seen, traded_at)
                        if self.on_tick is not None:
                            try:
                                self.on_tick(ticker, self._ticks[ticker])
                            except Exception as exc:  # noqa: BLE001 - a listener never stops the feed
                                log.debug("tick listener failed: %s", type(exc).__name__)
                continue
            self._control(raw)
            if '"PINGPONG"' in raw:
                await ws.pong(raw.encode("utf-8"))

    def _control(self, raw: str) -> None:
        """Subscription answers: a refused ticker (bad code, over the limit) is not asked again for
        a while; a refused approval key ends the session so the next one gets a new key."""
        try:
            msg = json.loads(raw)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        header, body = msg.get("header"), msg.get("body")
        if not isinstance(header, dict) or not isinstance(body, dict) or body.get("rt_cd") is None:
            return
        reason = str(body.get("msg1") or "").strip()
        tr_key = str(header.get("tr_key") or "")
        tr_id = str(header.get("tr_id") or "")
        acknowledged = body["rt_cd"] == "0" and reason == "SUBSCRIBE SUCCESS"
        if acknowledged or reason == "ALREADY IN SUBSCRIBE":
            ticker = self._codes.get(_code_key((tr_id, tr_key)))
            if header.get("tr_type") != "2" and ticker and self._subs.get(ticker) == (tr_id, tr_key):
                self._confirmed.add(ticker)
            return
        if body["rt_cd"] == "0":
            return
        if "approval" in reason.lower():
            log.warning("kis stream: approval key refused")
            self._refused_key = True
            self._last_refusal = _now_iso()               # kept: the flag above resets on reconnect
            return
        if header.get("tr_type") == "2":
            return
        standing = [name for name, (tr, key) in self._fixed.items() if key == tr_key and tr_id in ("", tr)]
        quotes = [ticker for ticker, (tr, key) in self._subs.items() if key == tr_key and tr_id in ("", tr)]
        # A key-only error can only identify a subscription when the two channels do not share it.
        if len(standing) + len(quotes) != 1:
            return
        if standing:
            name = standing[0]
            del self._fixed[name]
            self._fixed_refused[name] = self._clock() + STANDING_REFUSED_SEC
            log.warning("kis stream refused %s", name)
        else:
            ticker = quotes[0]
            self._drop(ticker)
            self._rejected[ticker] = self._clock() + REJECT_SEC
            log.warning("kis stream refused %s", ticker)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _code_key(target: tuple[str, str]) -> tuple[str, str]:
    """(tr_id, tr_key) -> (tr_id, the code a data frame carries)."""
    tr_id, tr_key = target
    return (tr_id, tr_key if tr_id == KR else tr_key[4:])


def _message(key: str, tr_type: str, tr_id: str, tr_key: str) -> dict:
    return {"header": {"approval_key": key, "custtype": "P", "tr_type": tr_type, "content-type": "utf-8"},
            "body": {"input": {"tr_id": tr_id, "tr_key": tr_key}}}


def _default_connect(url: str):
    import websockets

    # KIS sends its own PINGPONG; the library's pings are extra traffic it may not answer
    return websockets.connect(url, ping_interval=None, open_timeout=10, close_timeout=5, max_size=2**20)


def make(settings, tokens: TokenStore | None) -> KisStream | None:
    """The stream when both KIS keys are set, else None (the polling path stays)."""
    if not settings.kis_app_key or not settings.kis_app_secret:
        return None
    rest_url = settings.kis_rest_url or REST_URL
    ws_url = settings.kis_ws_url or WS_URL
    if not rest_url.startswith("https://") or not ws_url.startswith(("ws://", "wss://")):
        # the app key and secret never go out unencrypted
        log.warning("kis stream off: DESK_KIS_REST_URL must be https:// and DESK_KIS_WS_URL ws(s)://")
        return None
    # the websockets library logs every frame at DEBUG, the approval key included
    logging.getLogger("websockets").setLevel(logging.INFO)
    return KisStream(settings.kis_app_key, settings.kis_app_secret, ws_url=ws_url, rest_url=rest_url, tokens=tokens)
