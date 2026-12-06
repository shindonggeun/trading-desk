"""#1268 Bitcoin futures liquidations from the exchanges' public websockets (no key), summed over 1 · 4 · 12 · 24 h.

Sources (docs/crypto-liquidations.md has the table): Binance USDⓈ-M ``!forceOrder@arr``, Bybit v5
``allLiquidation.BTCUSDT`` and OKX ``liquidation-orders`` (SWAP). Not every exchange: the response names the ones
summed (``sources``) and Binance sends at most one liquidation per symbol a second, so it undercounts.

Direction is the liquidated *position*: a long is closed by a forced sell, a short by a forced buy.

The collector keeps the sockets (reconnect with backoff), counts into minute buckets in memory and flushes them to
``crypto_liq_minutes`` (7 days kept). ``crypto_liq_alive`` records the minutes a socket was connected, so a hole
shows as a gap (coverage), not as a quiet market. The api reads the database (or the shared cache the collector
fills), so a dead socket never blocks an answer.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.engine import Engine

from . import shared_cache
from .db import crypto_liq_alive, crypto_liq_minutes

log = logging.getLogger(__name__)

SYMBOL = "BTC"
WINDOWS = {"1h": 1, "4h": 4, "12h": 12, "24h": 24}
RETENTION_DAYS = 7
FLUSH_SEC = 10
CACHE = "btc-liquidations-v1"
CACHE_TTL_SEC = 45
CACHE_MAX_AGE_SEC = 30
MAX_MESSAGE_USD = 5e9          # one liquidation above this is a bad message, not a market event

# id -> (name, note) in the response's ``sources``
SOURCES = {
    "binance": ("바이낸스", "USDⓈ-M BTCUSDT · BTCUSDC. 심볼당 1초에 마지막 1건만 보내 실제보다 적게 잡힐 수 있음"),
    "bybit": ("바이비트", "v5 선형 BTCUSDT 전체 청산"),
    "okx": ("OKX", "SWAP BTC-USDT · BTC-USD(계약 수 × 계약 단위)"),
}
# OKX sends contracts. USD value of one contract: linear = ctVal BTC x price, inverse = 100 USD.
_OKX_CT_BTC = {"BTC-USDT-SWAP": 0.01}
_OKX_CT_USD = {"BTC-USD-SWAP": 100.0}
_BINANCE_SYMBOLS = {"BTCUSDT", "BTCUSDC"}

LONG, SHORT = "long", "short"


def _num(value) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) and out > 0 else None


def parse_binance(raw: str | bytes) -> list[tuple[int, str, float]]:
    """``(ms, side, usd)`` from a forceOrder frame (also inside a ``{"stream","data"}`` wrapper). SELL = long closed."""
    try:
        msg = json.loads(raw)
    except ValueError:
        return []
    if isinstance(msg, dict) and isinstance(msg.get("data"), dict):
        msg = msg["data"]
    order = msg.get("o") if isinstance(msg, dict) and msg.get("e") == "forceOrder" else None
    if not isinstance(order, dict) or order.get("s") not in _BINANCE_SYMBOLS:
        return []
    side = {"SELL": LONG, "BUY": SHORT}.get(order.get("S"))
    qty = _num(order.get("z")) or _num(order.get("q"))
    price = _num(order.get("ap")) or _num(order.get("p"))
    ms = order.get("T") or msg.get("E")
    if side is None or qty is None or price is None or not isinstance(ms, int):
        return []
    return [(ms, side, qty * price)]


def parse_bybit(raw: str | bytes) -> list[tuple[int, str, float]]:
    """``allLiquidation`` rows: ``S`` = Buy means a long was liquidated; ``v`` BTC at ``p``."""
    try:
        msg = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(msg, dict) or msg.get("topic") != "allLiquidation.BTCUSDT" or not isinstance(msg.get("data"), list):
        return []
    out = []
    for row in msg["data"]:
        if not isinstance(row, dict) or row.get("s") != "BTCUSDT":
            continue
        side = {"Buy": LONG, "Sell": SHORT}.get(row.get("S"))
        qty, price, ms = _num(row.get("v")), _num(row.get("p")), row.get("T")
        if side and qty and price and isinstance(ms, int):
            out.append((ms, side, qty * price))
    return out


def parse_okx(raw: str | bytes) -> list[tuple[int, str, float]]:
    """``liquidation-orders`` details: ``posSide`` long/short is the liquidated position (``net`` mode: sell = long)."""
    try:
        msg = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(msg, dict) or (msg.get("arg") or {}).get("channel") != "liquidation-orders":
        return []
    out = []
    for item in msg.get("data") or []:
        inst = item.get("instId") if isinstance(item, dict) else None
        if inst not in _OKX_CT_BTC and inst not in _OKX_CT_USD:
            continue
        for d in item.get("details") or []:
            if not isinstance(d, dict):
                continue
            pos = d.get("posSide")
            side = {"long": LONG, "short": SHORT}.get(pos) or (
                {"sell": LONG, "buy": SHORT}.get(d.get("side")) if pos == "net" else None)
            size, px, ts = _num(d.get("sz")), _num(d.get("bkPx")), _num(d.get("ts"))
            if side is None or size is None or ts is None:
                continue
            if inst in _OKX_CT_BTC:
                if px is None:
                    continue
                usd = size * _OKX_CT_BTC[inst] * px
            else:
                usd = size * _OKX_CT_USD[inst]
            out.append((int(ts), side, usd))
    return out


PARSERS: dict[str, Callable[[str | bytes], list[tuple[int, str, float]]]] = {
    "binance": parse_binance, "bybit": parse_bybit, "okx": parse_okx,
}
_URLS = {
    "binance": "wss://fstream.binance.com/ws/!forceOrder@arr",
    "bybit": "wss://stream.bybit.com/v5/public/linear",
    "okx": "wss://ws.okx.com:8443/ws/v5/public",
}
_SUBSCRIBE = {
    "binance": None,
    "bybit": {"op": "subscribe", "args": ["allLiquidation.BTCUSDT"]},
    "okx": {"op": "subscribe", "args": [{"channel": "liquidation-orders", "instType": "SWAP"}]},
}
_PING = {"bybit": '{"op":"ping"}', "okx": "ping"}   # Binance answers the library's protocol pings itself


def minute_of(ms: int) -> datetime:
    return datetime.fromtimestamp(ms // 60000 * 60, UTC)


class Collector:
    """The sockets and the buckets. ``feed`` and ``mark_alive`` are plain methods so tests drive them directly."""

    def __init__(self, engine: Engine, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
                 connect: Callable | None = None) -> None:
        self.engine, self.clock, self._connect = engine, clock, connect
        self._deltas: dict[tuple[datetime, str, str], list[float]] = defaultdict(lambda: [0.0, 0])
        self._alive: set[tuple[datetime, str]] = set()
        self.connected: dict[str, bool] = dict.fromkeys(PARSERS, False)
        self._tasks: list[asyncio.Task] = []
        self._last_purge: float | None = None
        self._lock = threading.Lock()      # feed runs on the loop thread, flush in a worker

    def feed(self, exchange: str, raw: str | bytes) -> int:
        """Count one frame; returns how many liquidations it held. A frame that fails to parse counts as nothing."""
        n = 0
        rows = PARSERS[exchange](raw)
        with self._lock:
            for ms, side, usd in rows:
                if usd > MAX_MESSAGE_USD:
                    continue
                cell = self._deltas[(minute_of(ms), exchange, side)]
                cell[0] += usd
                cell[1] += 1
                n += 1
        return n

    def mark_alive(self) -> None:
        minute = minute_of(int(self.clock().timestamp() * 1000))
        with self._lock:
            self._alive.update((minute, ex) for ex, up in self.connected.items() if up)

    def flush(self) -> None:
        """Write the pending buckets; on a database error they stay for the next flush."""
        self.mark_alive()
        with self._lock:
            deltas = {k: list(v) for k, v in self._deltas.items()}
            alive = set(self._alive)
        if not deltas and not alive:
            return
        with self.engine.begin() as conn:
            for (minute, exchange, side), (usd, n) in deltas.items():
                where = (crypto_liq_minutes.c.symbol == SYMBOL, crypto_liq_minutes.c.minute == minute,
                         crypto_liq_minutes.c.exchange == exchange, crypto_liq_minutes.c.side == side)
                got = conn.execute(update(crypto_liq_minutes).where(*where).values(
                    usd=crypto_liq_minutes.c.usd + usd, n=crypto_liq_minutes.c.n + int(n)))
                if got.rowcount == 0:
                    conn.execute(insert(crypto_liq_minutes).values(
                        symbol=SYMBOL, minute=minute, exchange=exchange, side=side, usd=usd, n=int(n)))
            for minute, exchange in alive:
                seen = conn.execute(select(crypto_liq_alive.c.minute).where(
                    crypto_liq_alive.c.symbol == SYMBOL, crypto_liq_alive.c.minute == minute,
                    crypto_liq_alive.c.exchange == exchange)).first()
                if seen is None:
                    conn.execute(insert(crypto_liq_alive).values(symbol=SYMBOL, minute=minute, exchange=exchange))
            if self._last_purge is None or time.monotonic() - self._last_purge > 3600:
                cut = self.clock() - timedelta(days=RETENTION_DAYS)
                conn.execute(delete(crypto_liq_minutes).where(crypto_liq_minutes.c.minute < cut))
                conn.execute(delete(crypto_liq_alive).where(crypto_liq_alive.c.minute < cut))
                self._last_purge = time.monotonic()
        with self._lock:                # subtract only what was written; frames that arrived meanwhile stay
            for key, (usd, n) in deltas.items():
                cell = self._deltas[key]
                cell[0] -= usd
                cell[1] -= n
                if cell[1] <= 0:
                    del self._deltas[key]
            self._alive -= alive

    async def _listen(self, exchange: str) -> None:
        """One exchange's socket for good: a failure is logged by type and retried with backoff + jitter."""
        wait = 1.0
        while True:
            started = time.monotonic()
            try:
                connect = self._connect or _default_connect
                async with connect(_URLS[exchange]) as ws:
                    first = _SUBSCRIBE[exchange]
                    if first is not None:
                        await ws.send(json.dumps(first))
                    self.connected[exchange] = True
                    ping = asyncio.create_task(_ping(ws, _PING.get(exchange)))
                    try:
                        async for raw in ws:
                            self.feed(exchange, raw)
                    finally:
                        ping.cancel()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the type only: a message may carry a request
                log.warning("liquidation socket %s dropped: %s", exchange, type(exc).__name__)
            finally:
                self.connected[exchange] = False
            wait = 1.0 if time.monotonic() - started > 60 else min(wait * 2, 60.0)
            await asyncio.sleep(wait * (0.75 + random.random() * 0.5))

    async def step(self) -> float:
        """The job's pass: the first one starts the sockets, each flushes and refreshes the shared cache."""
        if not self._tasks:
            self._tasks = [asyncio.create_task(self._listen(ex)) for ex in PARSERS]
        await asyncio.to_thread(self.flush)
        await asyncio.to_thread(self.publish)
        return FLUSH_SEC

    def publish(self) -> None:
        """All four windows into the shared cache, for an api process that reads that instead of the database."""
        now = self.clock()
        shared_cache.put(CACHE, SYMBOL, {w: summarize(self.engine, w, now) for w in WINDOWS}, CACHE_TTL_SEC)

    async def aclose(self) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._tasks = []


def _default_connect(url: str):
    import websockets
    logging.getLogger("websockets").setLevel(logging.INFO)
    return websockets.connect(url, ping_interval=20, open_timeout=10, close_timeout=5, max_size=2**20)


async def _ping(ws, text: str | None) -> None:
    if text is None:
        return
    while True:
        await asyncio.sleep(20)
        await ws.send(text)


def _pct(part: float, total: float) -> float | None:
    return round(part / total * 100, 1) if total > 0 else None


def summarize(engine: Engine, window: str, now: datetime) -> dict:
    """The response for one window ending at ``now`` (minute buckets: the newest, still open minute included)."""
    minutes = WINDOWS[window] * 60
    end = now.astimezone(UTC).replace(second=0, microsecond=0)
    start = end - timedelta(minutes=minutes - 1)
    with engine.connect() as conn:
        sums = conn.execute(
            select(crypto_liq_minutes.c.exchange, crypto_liq_minutes.c.side,
                   func.sum(crypto_liq_minutes.c.usd), func.sum(crypto_liq_minutes.c.n))
            .where(crypto_liq_minutes.c.symbol == SYMBOL, crypto_liq_minutes.c.minute >= start,
                   crypto_liq_minutes.c.minute <= end)
            .group_by(crypto_liq_minutes.c.exchange, crypto_liq_minutes.c.side)).all()
        alive = dict(conn.execute(
            select(crypto_liq_alive.c.exchange, func.count())
            .where(crypto_liq_alive.c.symbol == SYMBOL, crypto_liq_alive.c.minute >= start,
                   crypto_liq_alive.c.minute <= end)
            .group_by(crypto_liq_alive.c.exchange)).all())
    per = {ex: {LONG: 0.0, SHORT: 0.0, "count": 0} for ex in SOURCES}
    for ex, side, usd, n in sums:
        if ex in per and side in (LONG, SHORT):
            per[ex][side] += float(usd or 0)
            per[ex]["count"] += int(n or 0)
    long_usd = sum(p[LONG] for p in per.values())
    short_usd = sum(p[SHORT] for p in per.values())
    total = long_usd + short_usd
    gaps = {ex: max(0, minutes - int(alive.get(ex, 0))) for ex in SOURCES}
    return {
        "symbol": SYMBOL,
        "window": window,
        "as_of": end.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "total_usd": round(total, 2),
        "long_usd": round(long_usd, 2),
        "short_usd": round(short_usd, 2),
        "long_pct": _pct(long_usd, total),
        "short_pct": _pct(short_usd, total),
        "count": sum(p["count"] for p in per.values()),
        "by_exchange": [{"exchange": ex, "name": SOURCES[ex][0], "total_usd": round(p[LONG] + p[SHORT], 2),
                         "long_usd": round(p[LONG], 2), "short_usd": round(p[SHORT], 2), "count": p["count"],
                         "gap_minutes": gaps[ex]} for ex, p in per.items()],
        "sources": [{"exchange": ex, "name": name, "note": note} for ex, (name, note) in SOURCES.items()],
        "coverage": {"window_minutes": minutes, "gap_minutes": max(gaps.values()),
                     "gap_minutes_by_exchange": gaps},
    }


def read(engine: Engine, window: str, now: datetime | None = None) -> dict:
    """Blocking: what the api serves. The collector's shared-cache copy when it is fresh, else the database."""
    hit = shared_cache.get(CACHE, SYMBOL) if now is None else None
    if hit is not None and hit[1] <= CACHE_MAX_AGE_SEC and window in hit[0]:
        return hit[0][window]
    return summarize(engine, window, now or datetime.now(UTC))

