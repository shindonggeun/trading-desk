"""Cboe delayed option quotes as the #887 option-detail source.

Owner decision (2026-12-01): Cboe's public delayed quotes are the source, for this one-person,
non-commercial desk. One JSON per underlying (www-api.cboe.com/delayed_quote/api/v2/options/<T>,
the endpoint behind www.cboe.com/data/quotes/<T>/options) carries every listed contract with its
volume and open interest, the underlying price and the snapshot time. Quotes are 15 minutes delayed.

Terms-minded use (the response and the screen say "지연 견적 · 원천 Cboe"):

- one download per underlying serves both the expiry catalog and every expiry's chain;
- a parsed snapshot is kept CACHE_SEC (a refetch inside the delay window shows nothing new), a failure
  FAIL_SEC, and at most MAX_TICKERS underlyings are held;
- concurrent askers share one download (single flight), and downloads start at least MIN_INTERVAL_SEC
  apart, so a burst over many tickers does not hammer the CDN;
- nothing is stored or redistributed: the desk shows aggregates to its one owner.
- #1355 a request that is not the owner's (desk.view) has its own snapshots, GUEST_TTL_SEC at most, and at most
  GUEST_FLIGHTS downloads under way; the spacing above still holds the CDN rate for every asker.

Field meaning:

- Contract symbols are OSI without padding: ROOT + YYMMDD + C/P + strike x 1000. A root other than the
  ticker's own (an adjusted series after a split or a deal: "NVDA1", "B1VDA") is passed on as a
  non-standard contract, so it is counted as excluded instead of mixed into the ratios.
- ``volume`` is the day's volume as of the snapshot ``timestamp`` (UTC). Its trade date is that
  timestamp's date in New York (``America/New_York``) and its delay the declared 15 minutes.
- ``open_interest`` is OCC's start-of-day figure. Cboe does not stamp it, so its date and time stay
  unknown (None) rather than guessed.
- A 404 or a 400 with ``{"success": false, "error": "No options for this symbol"}`` means no listed
  options. Any other refusal (Cloudflare's 403 for an unregistered client, other 400s, a 5xx) is a
  failure, never "not listed".
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime

import httpx

from . import positioning, view
from .options_detail import ET, MetricTime, OptionCatalog, OptionChain, OptionContract, Underlying
from .shared_cache import GUEST_MAX, GUEST_TTL_SEC
from .single_flight import Flights
from .ttl_cache import TTLCache

log = logging.getLogger(__name__)

SOURCE = "cboe"
LABEL = "지연 견적 · 원천 Cboe"
DELAY_SEC = 15 * 60
CACHE_SEC = 10 * 60
FAIL_SEC = 3 * 60
MIN_INTERVAL_SEC = 2.0
MAX_TICKERS = 8
# #1355 a guest's downloads under way (or queued for their turn) at most: a request that gave up leaves its shielded
# download queued, so without a bound a guest could stack turns ahead of the owner's next download
GUEST_FLIGHTS = 2

_SYMBOL = re.compile(r"(?P<root>[A-Z0-9]{1,8})(?P<expiry>[0-9]{6})(?P<side>[CP])(?P<strike>[0-9]{8})")

Fetch = Callable[[str], Awaitable[tuple[int, bytes]]]


@dataclass(frozen=True)
class Snapshot:
    """One parsed Cboe download: standard expiries and every contract grouped by expiry."""

    expirations: tuple[date, ...]
    contracts: dict[date, tuple[OptionContract, ...]]
    volume: MetricTime
    oi: MetricTime
    spot: Underlying


_NOT_LISTED = "not_listed"   # Cboe has no option file for the underlying
_FAILED = "failed"           # the last download failed; asked again after FAIL_SEC


def _timestamp(value: object) -> datetime | None:
    """Cboe's ``timestamp`` ("2026-12-17 00:25:02", UTC) or an ISO string, as an aware datetime."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def _root(ticker: str) -> str:
    return ticker.upper().replace(".", "").replace("-", "")


def parse(raw: bytes | str | dict, ticker: str) -> Snapshot:
    """A Snapshot from one Cboe delayed-quote file; raises ValueError/TypeError on a body that is not one."""
    payload = json.loads(raw) if isinstance(raw, bytes | str) else raw
    if isinstance(payload, dict) and payload.get("success") is False:
        raise ValueError("Cboe reported an unsuccessful payload")
    data = payload.get("data") if isinstance(payload, dict) else None
    rows = data.get("options") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise TypeError("not a Cboe delayed-quote file")
    root = _root(ticker)
    contracts: dict[date, list[OptionContract]] = {}
    standard: set[date] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        match = _SYMBOL.fullmatch(str(row.get("option") or ""))
        if not match:
            continue
        try:
            expiry = datetime.strptime(match["expiry"], "%y%m%d").date()
        except ValueError:
            continue
        own = match["root"] == root
        if own:
            standard.add(expiry)
        contracts.setdefault(expiry, []).append(OptionContract(
            symbol=match[0], side="call" if match["side"] == "C" else "put", strike=int(match["strike"]) / 1000,
            volume=row.get("volume"), oi=row.get("open_interest"), standard=own))
    stamp = _timestamp(payload.get("timestamp"))
    trade_date = stamp.astimezone(ET).date() if stamp else None
    price = data.get("current_price")
    return Snapshot(
        expirations=tuple(sorted(standard)),
        contracts={day: tuple(rows) for day, rows in contracts.items()},
        volume=MetricTime(trade_date, stamp, DELAY_SEC),
        oi=MetricTime(),
        spot=Underlying(price if isinstance(price, int | float) and not isinstance(price, bool) else None,
                        stamp, DELAY_SEC),
    )


async def _download(url: str) -> tuple[int, bytes]:
    return await positioning._fetch(None, url, positioning.CBOE_MAX_BYTES)


class CboeOptions:
    """``OptionSource`` over Cboe's delayed quotes, with its own cache and request spacing.

    #1355 the cache and flights are kept per request view (desk.view): a snapshot the owner's view downloaded is
    never another account's hit, which would tell by its speed that the owner read the ticker within CACHE_SEC. A
    guest's snapshots (and failures) live GUEST_TTL_SEC at most in a cache of their own. The spacing is shared: it
    keeps the CDN's request rate, whoever asks."""

    def __init__(self, fetch: Fetch = _download, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self._fetch = fetch
        self._clock = clock
        self._sleep = sleep
        self._cache: TTLCache[str, Snapshot | str] = TTLCache(MAX_TICKERS, CACHE_SEC, clock)
        self._guest_cache: TTLCache[str, Snapshot | str] = TTLCache(
            min(MAX_TICKERS, GUEST_MAX), min(CACHE_SEC, GUEST_TTL_SEC), clock)
        self._flights = Flights()
        self._guest_flights: set[tuple] = set()   # guest flight keys under way (#1355)
        self._spacing = asyncio.Lock()
        self._last_start: float | None = None

    async def _wait_turn(self) -> None:
        async with self._spacing:
            if self._last_start is not None:
                wait = self._last_start + MIN_INTERVAL_SEC - self._clock()
                if wait > 0:
                    await self._sleep(wait)
            self._last_start = self._clock()

    def _view_cache(self) -> TTLCache[str, Snapshot | str]:
        return self._guest_cache if view.guest() else self._cache

    async def _load(self, ticker: str, cache: TTLCache[str, Snapshot | str]) -> Snapshot | str:
        await self._wait_turn()
        failed_status: int | None = None
        try:
            status, body = await self._fetch(positioning.cboe_url(ticker))
            if positioning.is_cboe_no_options(status, body):
                cache.put(ticker, _NOT_LISTED)
                return _NOT_LISTED
            if status != 200:
                failed_status = status
                raise httpx.HTTPError(f"Cboe answered {status}")
            snapshot = await asyncio.to_thread(parse, body, ticker)
        except Exception as exc:  # noqa: BLE001 - kept briefly, then asked again
            if failed_status is not None:
                log.info("cboe option detail for %s failed (%s, status=%s)", ticker, type(exc).__name__, failed_status)
            else:
                log.info("cboe option detail for %s failed (%s)", ticker, type(exc).__name__)
            # a marker, not the exception: its traceback would hold the partial body for FAIL_SEC
            cache.put(ticker, _FAILED, ttl=min(FAIL_SEC, cache.ttl))
            return _FAILED
        cache.put(ticker, snapshot)
        return snapshot

    async def _guest_load(self, key: tuple, ticker: str, cache: TTLCache[str, Snapshot | str]) -> Snapshot | str:
        try:
            return await self._load(ticker, cache)
        finally:
            self._guest_flights.discard(key)

    async def snapshot(self, ticker: str) -> Snapshot | None:
        """The parsed file, None when the underlying has no listed options; raises on a failure."""
        if not positioning.is_us_ticker(ticker):
            raise ValueError("Cboe options need a US ticker")
        cache = self._view_cache()
        got = cache.get(ticker)
        if got is None:
            key = view.scoped((ticker,))
            if view.guest():
                if key not in self._guest_flights and len(self._guest_flights) >= GUEST_FLIGHTS:
                    raise RuntimeError("too many guest Cboe downloads under way")   # not held: asked again next time
                self._guest_flights.add(key)
                got = await self._flights.run(key, lambda: self._guest_load(key, ticker, cache))
            else:
                got = await self._flights.run(key, lambda: self._load(ticker, cache))
        if got == _NOT_LISTED:
            return None
        if got == _FAILED:
            raise RuntimeError("Cboe option file unavailable")
        return got

    async def catalog(self, ticker: str) -> OptionCatalog:
        snapshot = await self.snapshot(ticker)
        return OptionCatalog(SOURCE, snapshot.expirations if snapshot else (), LABEL)

    async def chain(self, ticker: str, expiration: date) -> OptionChain:
        snapshot = await self.snapshot(ticker)
        if snapshot is None or expiration not in snapshot.expirations:
            raise LookupError("expiration not in the current Cboe file")
        return OptionChain(expiration, snapshot.contracts[expiration], snapshot.volume, snapshot.oi, snapshot.spot)
