"""#1262 the account paths' quotes ("내 투자" - GET /api/portfolio and its stream - and the holding watch), kept off
the desk's shared market state.

The holdings are the owner's: which tickers those are must not warm the shared source (desk.prices.ViewPrices'
``main``: its memory, the shared tier ``td:quote:*``, the demand marks ``td:want:*``, the market stream's latest
values, relay and counters). So the account paths read their quotes from a source of their own (``shared=False``:
no demand mark, no shared tier, no market stream publish; a KIS trade is only read, never subscribed) - and, to
keep their speed in split roles, from a collection of their own:

- **api** (``quotes``, a screen's read - desk.demand.SCREEN, the owner's view): a KIS trade at hand answers first
  (never asked of the collector: it would be read from Toss, older and slower). The other tickers read in the last
  ``KEEP_SEC`` are written, sealed, as one value under one name (``WANT_NS``, desk.shared_cache) every
  ``FLUSH_EVERY`` - a fixed period, so a change of the holdings is not seen as an early write; it runs out
  ``WANT_TTL`` after the api stops. The quotes the collector keeps (``QUOTES_NS``: one sealed value, ticker ->
  Quote) answer next, each up to desk.prices.DEMAND_TTL_SEC after its read; the rest come from this source in one
  broker call (desk.prices.PriceSource.quotes).
- **collector** (``collect``, in the ``demand`` job): reads the asked set and, every ``EVERY``, reads those quotes
  from the broker in one call (PriceSource.refresh_quotes: never its memory, never Yahoo - a failure backs off and
  the api reads them itself) into ``QUOTES_NS``. It never reads the holdings: the api's list is the only one it
  takes, so it needs no account access.

Neither name carries a ticker nor says what it is for; both values are padded to ``PAD_BYTES`` steps before the
seal. Outside the seal Redis shows that the two keys exist (the panel is open), when they are written (a fixed
period) and their length in PAD_BYTES steps - what the ``fx`` key and the ``td:quote:*`` key count told before,
more coarsely, and without adding to the shared counts (docs/security.md §5.2).

The quotes this path reads go to the owner's open market streams only (desk.market_bus.Bus.deliver_private: no
latest value kept, no count, no relay), so the owner's board still moves on a holding the KIS feed does not carry.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from datetime import UTC, datetime

from . import demand, market_bus, shared_cache, view
from .prices import DEMAND_TTL_SEC, PriceSource, Quote, _shared_quote, kis_quote

log = logging.getLogger(__name__)

# neutral names: the key's kind is the one part of it Redis shows in the clear (td:<kind>:<HMAC>)
WANT_NS = "w2"
QUOTES_NS = "q2"
KEY = "v1"
WANT_TTL = demand.WANT_TTL      # the asked set runs out this soon after the api stops writing it
KEEP_SEC = demand.KEEP_SEC      # a ticker read within this long is still asked (a sold holding drops after it)
FLUSH_EVERY = demand.FLUSH_EVERY
EVERY = 10.0                    # the collector's period, as desk.demand.EVERY["quote"]
BACKOFF_MAX_SEC = demand.BACKOFF_MAX_SEC
MAX_TICKERS = 100               # desk.holding_watch.MAX_TICKERS; past it a ticker is read by the api itself
MAX_TICKER_CHARS = 20          # desk.api.resolve_ticker's cap
TICKER = re.compile(r"^[A-Z0-9.\-^=]{1,20}$")   # desk.api.resolve_ticker's characters
PAD_BYTES = 4096               # both values are padded to this step before the seal (their length tells little)


def _padded(value) -> dict:
    """``value`` with filler, so its JSON is a whole number of PAD_BYTES."""
    size = len(json.dumps({"v": value, "p": ""}, separators=(",", ":")))
    return {"v": value, "p": "." * (-size % PAD_BYTES)}


def _unpadded(raw):
    return raw.get("v") if isinstance(raw, dict) else None


def _valid_tickers(value: object) -> list[str]:
    """The asked set only when it is one: a list of short strings, at most MAX_TICKERS - else nothing."""
    if not isinstance(value, list) or len(value) > MAX_TICKERS:
        return []
    if any(not isinstance(t, str) or not TICKER.match(t) for t in value):
        return []
    return list(dict.fromkeys(value))


def _age(quote: Quote) -> float | None:
    try:
        at = datetime.fromisoformat(quote.fetched_at)
    except (TypeError, ValueError):
        return None
    if at.utcoffset() is None:
        return None
    age = (datetime.now(UTC) - at).total_seconds()
    return age if math.isfinite(age) else None


class AccountQuotes:
    """The account paths' quotes: ``quotes`` (the api, and the collector's own holding watch) and ``collect``
    (the collector). ``source`` must not share (``shared=False``)."""

    def __init__(self, source: PriceSource, clock=time.monotonic) -> None:
        if getattr(source, "shared", False):
            raise ValueError("the account source must not share")
        self.source = source
        self._clock = clock
        self._seen: dict[str, float] = {}             # api: ticker -> when a screen last read it
        self._sent: tuple[frozenset[str], float] = (frozenset(), -math.inf)   # api: the last asked set written
        self._delivered: dict[str, str] = {}          # ticker -> the fetched_at last handed to the owner's streams
        self._next = 0.0                              # collector: when the next collection is due
        self._fails = 0
        self.stats = {"collected": 0, "hits": 0, "misses": 0, "failed": 0}   # counts only, never a ticker

    # -- api ---------------------------------------------------------------------------------------------
    async def quotes(self, tickers: list[str]) -> dict[str, Quote | BaseException]:
        """ticker -> its Quote, or its own failure. Never touches the shared source's state."""
        names = list(dict.fromkeys(tickers))
        if not names:
            return {}
        out: dict[str, Quote | BaseException] = {}
        stream = getattr(self.source, "stream", None)
        for ticker in names:                          # a KIS trade wins, as PriceSource.quote's
            tick = stream.latest(ticker) if stream is not None else None
            if tick is not None:
                out[ticker] = kis_quote(ticker, tick)
        polled = [t for t in names if t not in out]
        if polled and self._asking():
            self._mark(polled)
            _, collected = await asyncio.gather(self._flush(), self._collected())
            hits = {t: collected[t] for t in polled if t in collected}
            out.update(hits)
            self.stats["hits"] += len(hits)
            self.stats["misses"] += len(polled) - len(hits)
        rest = [t for t in names if t not in out]
        if rest:
            out.update(await self._read(rest))
        self._deliver(out)
        return out

    async def _read(self, tickers: list[str]) -> dict[str, Quote | BaseException]:
        many = getattr(self.source, "quotes", None)
        if many is not None:
            return await many(tickers)
        got = await asyncio.gather(*(self.source.quote(t) for t in tickers), return_exceptions=True)
        return dict(zip(tickers, got, strict=True))

    def _asking(self) -> bool:
        """A screen's read of the owner, in the api of split roles: only that asks the collector and reads what
        it kept. A guest's read (an owner check that did not say yes) reads this source only - fail closed."""
        return demand.enabled() and demand.SCREEN.get() and not view.guest()

    def _mark(self, names: list[str]) -> None:
        now = self._clock()
        for ticker in names:
            if TICKER.match(ticker):
                self._seen[ticker] = now
        for ticker in [t for t, at in self._seen.items() if now - at > KEEP_SEC]:
            del self._seen[ticker]

    async def _flush(self) -> None:
        now = self._clock()
        asked = frozenset(sorted(self._seen)[:MAX_TICKERS])
        # a fixed period only (the first write at once): an early write would say when the holdings changed
        if now - self._sent[1] < FLUSH_EVERY:
            return
        if await shared_cache.aput(WANT_NS, KEY, _padded(sorted(asked)), WANT_TTL):
            self._sent = (asked, now)

    async def _collected(self) -> dict[str, Quote]:
        hit = await shared_cache.aget(QUOTES_NS, KEY)
        value = _unpadded(hit[0]) if hit is not None else None
        if not isinstance(value, dict) or hit[1] > DEMAND_TTL_SEC:
            return {}
        out = {}
        for ticker, raw in value.items():
            quote = _shared_quote(ticker, raw) if isinstance(ticker, str) else None
            age = _age(quote) if quote is not None else None
            if quote is not None and age is not None and -shared_cache.SKEW_SEC <= age <= DEMAND_TTL_SEC:
                out[ticker] = quote
        return out

    def _deliver(self, got: dict[str, Quote | BaseException]) -> None:
        """A quote read since the last one handed out, to the owner's open streams only. Not a KIS trade (the
        feed publishes those itself), never in a guest's view."""
        if view.guest():
            return
        for ticker, quote in got.items():
            if isinstance(quote, BaseException) or quote.source == "kis":
                continue
            if self._delivered.get(ticker) == quote.fetched_at:
                continue
            self._delivered[ticker] = quote.fetched_at
            market_bus.deliver_private("quote", ticker, quote.to_dict(), quote.source, quote.traded_at)
        if len(self._delivered) > MAX_TICKERS * 2:
            self._delivered.clear()

    # -- collector ---------------------------------------------------------------------------------------
    async def collect(self) -> int:
        """collector: the asked quotes into ``QUOTES_NS``, every EVERY while the api asks. A failure backs off
        (twice as long each time, up to BACKOFF_MAX_SEC) and the api reads them itself. How many were kept."""
        if not demand.serving():
            return 0
        started = self._clock()
        if started < self._next:
            return 0
        hit = await shared_cache.aget(WANT_NS, KEY)
        tickers = _valid_tickers(_unpadded(hit[0])) if hit is not None else []
        if not tickers:
            self._next = started + EVERY / 2       # look again on a later pass: nothing asked
            return 0
        try:
            # the broker only, never this source's memory nor Yahoo (a Toss outage backs off, as desk.demand's)
            failed = await asyncio.wait_for(self.source.refresh_quotes(tickers), demand.HANDLER_SEC)
            kept = {t: self.source._quotes.get(t) for t in tickers if t not in failed}
            value = {t: entry[1].to_dict() for t, entry in kept.items() if entry is not None}
            if not value:
                raise LookupError("no quote read")
            if not await shared_cache.aput(QUOTES_NS, KEY, _padded(value), DEMAND_TTL_SEC):
                raise ConnectionError("not shared")
        except Exception as exc:  # noqa: BLE001 - the api reads them itself meanwhile
            self._fails += 1
            self._next = self._clock() + min(BACKOFF_MAX_SEC, EVERY * 2 ** self._fails)
            self.stats["failed"] += 1
            log.info("account quotes: collection failed: %s", type(exc).__name__)   # the type only, no ticker
            return 0
        self._fails = 0
        self._next = started + EVERY
        self.stats["collected"] += len(value)
        return len(value)
