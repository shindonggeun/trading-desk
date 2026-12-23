"""The "내 투자" panel: holdings valued at live prices and the live USD/KRW rate, in both
currencies, for GET /api/portfolio and its SSE stream.

Prices come from desk.account_quotes in the app (#1262: a source of the account's own and the collector's owner-only
collection - never the shared quote state; Toss in one batch, else Yahoo, cached ~10 s); the rate from the broker
(Toss /api/v1/exchange-rate, the mid rate) else Yahoo ``KRW=X``, cached the same way. The holdings, the rate and the
quotes of the holdings read last are read at once. One Portfolio object serves every open tab, so N streams cost
the same Toss calls as one.

#689 The rate is market data, so it goes through the shared tier (desk.shared_cache, ``fx``):
in split roles the collector's demand job (``refresh_fx``) keeps it fresh while a screen reads it, and a
process's own read shares it too. The holdings are account data and stay each process's own call.

When a price, the rate or the holdings call fails, the last good value stays and the
snapshot carries ``error`` - the panel keeps its numbers and says why they stopped moving.

Cost is converted at today's rate too: Toss reports no purchase-time rate, so the KRW
P/L of a US holding is the USD P/L at today's rate (the rate's own move is not in it), and
the P/L rate is the same in both currencies.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime

from . import demand, pools, shared_cache
from .broker.base import Broker, Holding
from .prices import PriceSource

log = logging.getLogger(__name__)

FX_TTL_SEC = 10.0
# #689 desk.demand · desk.shared_cache: the rate as an FxRate dict under one key, and how long every process shares
# a rate it read (twice the collector's period demand.EVERY["fx"], 30 s; Toss itself renews it once a minute) - one
# lifetime for every writer, so no write cuts another's short. The api of split roles takes a rate this old, any
# other process one up to FX_TTL_SEC, as its own would be
FX_SHARED_NS = "fx"
FX_SHARED_KEY = "usd_krw"
FX_SHARED_TTL_SEC = 60.0
HOLDINGS_TTL_SEC = 10.0
SNAPSHOT_TTL_SEC = 1.0     # concurrent streams in the same second share one snapshot
YAHOO_FX_TICKER = "KRW=X"  # KRW per 1 USD


@dataclass(frozen=True)
class FxRate:
    usd_krw: float
    source: str        # toss | yahoo
    at: str            # when the desk read it (UTC)

    def to_dict(self) -> dict:
        return asdict(self)


def yahoo_usd_krw() -> float:
    import yfinance as yf

    with pools.yahoo_slot():                  # #874 the process's Yahoo reads at once (desk.pools.YAHOO)
        info = yf.Ticker(YAHOO_FX_TICKER).fast_info
        rate = info.get("lastPrice") or info.get("last_price")
    if not rate:
        raise ValueError("Yahoo has no USD/KRW rate")
    return float(rate)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _valid_rate(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and value > 0 and math.isfinite(value)


def _confirmed_fx(value: float, source: str) -> FxRate:
    if not _valid_rate(value) or (rate := round(value, 4)) <= 0:
        raise ValueError("invalid USD/KRW rate")
    return FxRate(rate, source, _now())


def _shared_fx(raw) -> FxRate | None:
    """#689 a shared rate only when it is one - a real number, a source and when it was read - a miss otherwise."""
    try:
        fx = FxRate(**raw)
        ok = _valid_rate(fx.usd_krw) and isinstance(fx.source, str) and _fx_rank(raw) is not None
    except (TypeError, ValueError, OverflowError):   # not a dict, another shape, or an int past any float
        return None
    return fx if ok else None


async def _share(fx: FxRate) -> None:
    """#689 a rate this process read, for the others: the same lifetime from every writer (the api's own read on a
    miss, the collector's demand job and its holding watch), and never over a rate read later - a slow read landing
    after the collector's newer one leaves that one, and its lifetime, in place."""
    await shared_cache.aput_newer(FX_SHARED_NS, FX_SHARED_KEY, fx.to_dict(), FX_SHARED_TTL_SEC, rank=_fx_rank)


def _fx_rank(value) -> float | None:
    """#689 the order of shared rates - when each was read: an older read never replaces a newer one
    (shared_cache.aput_newer), whichever process writes last."""
    try:
        at = datetime.fromisoformat(value["at"])
    except (TypeError, KeyError, ValueError):
        return None
    return at.timestamp() if at.tzinfo is not None else None


def _krw(value: float) -> float:
    return float(round(value))


def _usd(value: float) -> float:
    return round(value, 2)


def _rate(pnl: float | None, cost: float | None) -> float | None:
    if pnl is None or not cost:
        return None
    return round(pnl / cost * 100, 2)


def value_row(holding: Holding, price: float | None, usd_krw: float | None) -> dict:
    """One holding in both currencies. Amounts are rounded per row (whole won, cents) so
    the totals are exactly the sum of what the panel shows."""
    native_value = price * holding.quantity if price is not None else None
    native_cost = holding.average_price * holding.quantity if holding.average_price is not None else None
    usd_native = holding.currency.upper() == "USD"

    def both(amount: float | None) -> dict:
        if amount is None:
            return {"krw": None, "usd": None}
        if usd_native:
            return {"krw": _krw(amount * usd_krw) if usd_krw else None, "usd": _usd(amount)}
        return {"krw": _krw(amount), "usd": _usd(amount / usd_krw) if usd_krw else None}

    value, cost = both(native_value), both(native_cost)
    pnl = {k: (round(value[k] - cost[k], 2) if value[k] is not None and cost[k] is not None else None)
           for k in ("krw", "usd")}
    native_pnl = native_value - native_cost if native_value is not None and native_cost is not None else None
    return {
        **holding.to_dict(),
        "last_price": price,
        "profit_rate": _rate(native_pnl, native_cost),
        "value": value,
        "cost": cost,
        "pnl": pnl,
        "pnl_rate": _rate(native_pnl, native_cost),
    }


def totals(rows: list[dict]) -> dict:
    def total(field: str, currency: str) -> float | None:
        parts = [row[field][currency] for row in rows]
        if any(part is None for part in parts):
            return None
        amount = sum(parts)
        return _krw(amount) if currency == "krw" else _usd(amount)

    out = {"krw": total("value", "krw"), "usd": total("value", "usd"),
           "pnl_krw": total("pnl", "krw"), "pnl_usd": total("pnl", "usd")}
    cost_krw, cost_usd = total("cost", "krw"), total("cost", "usd")
    out["pnl_rate"] = _rate(out["pnl_krw"], cost_krw) if cost_krw is not None else _rate(out["pnl_usd"], cost_usd)
    return out


class Portfolio:
    def __init__(self, broker: Broker, prices: PriceSource, yahoo_fx=yahoo_usd_krw,
                 clock=time.monotonic) -> None:
        self.broker = broker
        self.prices = prices
        self._yahoo_fx = yahoo_fx
        self._clock = clock
        self._lock = asyncio.Lock()
        self._fx: tuple[float, FxRate] | None = None
        self._holdings: tuple[float, list[Holding]] | None = None
        self._last_price: dict[str, tuple[float, str, str]] = {}   # ticker -> (price, source, at)
        self._snapshot: tuple[float, dict] | None = None

    async def usd_krw(self) -> FxRate:
        if self._fx and self._clock() - self._fx[0] < FX_TTL_SEC:
            return self._fx[1]
        # #689 a rate another process read (its ``at`` says when): in the api of split roles up to FX_SHARED_TTL_SEC
        # old - marked on every read past memory, a hit too, so the collector keeps it fresh - else FX_TTL_SEC
        demand.want(FX_SHARED_NS, FX_SHARED_KEY)
        hit = await shared_cache.aget(FX_SHARED_NS, FX_SHARED_KEY)
        if hit is not None:
            fx = _shared_fx(hit[0])
            if fx is not None and hit[1] <= (FX_SHARED_TTL_SEC if demand.enabled() else FX_TTL_SEC):
                # kept until FX_TTL_SEC after its read (or the shared value's end), at least a second
                life = max(1.0, min(FX_TTL_SEC - hit[1], hit[2]))
                self._fx = (self._clock() - (FX_TTL_SEC - life), fx)
                return fx
        fx = await self._read_fx()
        self._fx = (self._clock(), fx)
        await _share(fx)
        return fx

    async def refresh_fx(self, key: str) -> None:
        """#689 the collector's ``demand`` job (desk.demand.serve) for FX_SHARED_NS: the rate read now, the same way
        the api would (the broker, else Yahoo), shared for FX_SHARED_TTL_SEC. Never reads the shared tier (it would
        read its own value back); a failure propagates - demand.serve backs it off and the api reads it itself."""
        if key != FX_SHARED_KEY:
            raise ValueError("not a rate this desk reads")
        fx = await self._read_fx()
        self._fx = (self._clock(), fx)
        await _share(fx)

    async def _read_fx(self) -> FxRate:
        try:
            return _confirmed_fx(await self.broker.usd_krw(), self.broker.name)
        except Exception as exc:  # noqa: BLE001 - any broker miss falls back to Yahoo
            if not isinstance(exc, NotImplementedError):   # the type only: a provider's message can carry its reply
                log.info("broker USD/KRW failed, using Yahoo: %s", type(exc).__name__)
            return _confirmed_fx(await asyncio.to_thread(self._yahoo_fx), "yahoo")

    async def snapshot(self) -> dict:
        async with self._lock:
            if self._snapshot and self._clock() - self._snapshot[0] < SNAPSHOT_TTL_SEC:
                return self._snapshot[1]
            snap = await self._build()
            self._snapshot = (self._clock(), snap)
            return snap

    def holding_tickers(self) -> list[str]:
        """#1262 the tickers of the holdings this book read last (its memory only: no broker call, never shared) -
        for owner-only work that follows the holdings (#1284). Empty before the first read."""
        return list(dict.fromkeys(h.yahoo_ticker for h in self._holdings[1])) if self._holdings else []

    async def _read_holdings(self, errors: list[str]) -> list[Holding]:
        # The holdings are always this process's own call to the broker, never the shared tier (#689): quantities,
        # averages and the account are account data, and the shared Redis is a server other projects use on the same
        # password - docs/security.md §5.2 keeps only market data there (the rate, not these). #1262 their quotes
        # stay out of the shared ``quote`` keys and ``want``: the owner-only sealed values of desk.account_quotes only.
        if self._holdings and self._clock() - self._holdings[0] < HOLDINGS_TTL_SEC:
            return self._holdings[1]
        try:
            holdings = await self.broker.holdings()
            self._holdings = (self._clock(), holdings)
            return holdings
        except Exception as exc:  # noqa: BLE001 - an outage shows in the panel, not as a 500
            errors.append(f"holdings: {type(exc).__name__}: {exc}")
            return self._holdings[1] if self._holdings else []

    async def _rate_or_last(self, errors: list[str]) -> FxRate | None:
        try:
            return await self.usd_krw()
        except Exception as exc:  # noqa: BLE001
            errors.append(f"fx: {type(exc).__name__}: {exc}")
            return self._fx[1] if self._fx else None

    async def _quotes(self, tickers: list[str]) -> dict[str, object]:
        """ticker -> its Quote or its own failure: in one call when the source reads many (#1262
        desk.account_quotes), else each one's."""
        if not tickers:
            return {}
        many = getattr(self.prices, "quotes", None)
        if many is not None:
            try:
                return await many(tickers)
            except Exception as exc:  # noqa: BLE001 - the call failing as a whole is each ticker's failure
                return dict.fromkeys(tickers, exc)
        got = await asyncio.gather(*(self.prices.quote(t) for t in tickers), return_exceptions=True)
        return dict(zip(tickers, got, strict=True))

    async def _build(self) -> dict:
        holding_errors: list[str] = []
        fx_errors: list[str] = []
        # #1262 the holdings, the rate and the quotes of the holdings read last at once: a round waits for the
        # slowest of them, not their sum. A ticker new to the holdings is read once they are known.
        known = self.holding_tickers()
        holdings, fx, early = await asyncio.gather(
            self._read_holdings(holding_errors), self._rate_or_last(fx_errors), self._quotes(known))
        tickers = list(dict.fromkeys(h.yahoo_ticker for h in holdings))
        found = {t: early[t] for t in tickers if t in early}
        found.update(await self._quotes([t for t in tickers if t not in found]))
        errors = holding_errors + fx_errors
        quotes = [found.get(h.yahoo_ticker) or LookupError("no quote") for h in holdings]
        rows, groups = [], {}
        for holding, quote in zip(holdings, quotes, strict=True):
            if isinstance(quote, BaseException):
                errors.append(f"price {holding.yahoo_ticker}: {type(quote).__name__}: {quote}")
                last = self._last_price.get(holding.yahoo_ticker)
                price, source, at = last if last else (holding.last_price, self.broker.name, None)
            else:
                price, source, at = quote.price, quote.source, quote.fetched_at
                self._last_price[holding.yahoo_ticker] = (price, source, at)
            row = value_row(replace(holding, last_price=price), price, fx.usd_krw if fx else None)
            row["price_source"], row["price_at"] = source, at
            row["price_observed"] = not isinstance(quote, BaseException)
            rows.append(row)
            groups.setdefault(holding.market or "ETC", []).append(row)

        return {
            "broker": self.broker.name,
            "fx": fx.to_dict() if fx else None,
            "total": totals(rows),
            "groups": groups,
            "holdings": rows,      # flat list, the shape the panel read before groups existed
            "updated_at": _now(),
            "error": "; ".join(errors) or None,
        }
