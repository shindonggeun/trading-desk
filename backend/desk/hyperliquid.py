"""Hyperliquid public market data for off-hours estimates (issue #1271).

Hyperliquid's builder-deployed perpetuals (HIP-3, e.g. dex ``xyz``) list stocks and indexes around the
clock under names ``<dex>:<NAME>`` (``xyz:SMSN`` = Samsung Electronics, ``xyz:KR200`` = KOSPI 200).
Key-less ``POST /info`` only; read the markets table in docs/estimate-sources.md.

- ``metaAndAssetCtxs`` (per dex) -> the listed contracts and each one's current mark price;
- ``candleSnapshot`` -> 1-minute and larger bars (trade prices, gap-filled with the last price).
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable
from datetime import datetime

import httpx

HYPERLIQUID_URL = "https://api.hyperliquid.xyz"
LISTING_TTL_SEC = 24 * 3600.0
MARKS_TTL_SEC = 5.0
CANDLE_LIMIT = 5000                 # candleSnapshot returns at most 5000 bars per call
INTERVALS = ("1m", "5m", "15m", "1h", "1d", "1w")
# KRX code -> HIP-3 contract. Dead entries are harmless: a contract counts only while the dex lists it.
KR_CONTRACTS = {
    "005930": "xyz:SMSN",       # 삼성전자
    "000660": "xyz:SKHX",       # SK하이닉스
    "005380": "xyz:HYUNDAI",    # 현대차
}
KOSPI200_CONTRACT = "xyz:KR200"  # the index contract, used as the index proxy of the beta estimate


def dex_of(contract: str) -> str:
    return contract.split(":", 1)[0] if ":" in contract else ""


def is_contract(contract: str) -> bool:
    """A Hyperliquid HIP-3 name (``dex:NAME``); Binance symbols never contain a colon."""
    return ":" in contract


class Hyperliquid:
    def __init__(self, http: httpx.AsyncClient | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self._http = http or httpx.AsyncClient(base_url=HYPERLIQUID_URL, timeout=10)
        self._clock = clock
        self._listed: dict[str, tuple[float, set[str]]] = {}
        self._marks: dict[str, tuple[float, dict[str, float]]] = {}
        self._lock = asyncio.Lock()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _info(self, body: dict):
        r = await self._http.post("/info", json=body)
        if r.status_code != 200:
            raise RuntimeError(f"Hyperliquid {body.get('type')} {r.status_code}")
        return r.json()

    async def _read(self, dex: str) -> tuple[set[str], dict[str, float]]:
        meta, ctxs = await self._info({"type": "metaAndAssetCtxs", "dex": dex})
        listed: set[str] = set()
        marks: dict[str, float] = {}
        for asset, ctx in zip(meta["universe"], ctxs, strict=False):
            if asset.get("isDelisted"):
                continue
            name = asset["name"]
            listed.add(name)
            try:
                mark = float(ctx["markPx"])
            except (KeyError, TypeError, ValueError):
                continue
            if math.isfinite(mark) and mark > 0:
                marks[name] = mark
        return listed, marks

    async def _load(self, dex: str, max_age: float, listing: bool = False) -> tuple[set[str], dict[str, float]]:
        """The dex's listing and marks, read again when the marks are ``max_age`` old - or, ``listing`` (#858), only
        when the listing is LISTING_TTL_SEC old: callers that queued on the lock behind a read take its answer
        instead of each reading again."""
        async with self._lock:
            now = self._clock()
            listed, marks = self._listed.get(dex), self._marks.get(dex)
            stale = (now - listed[0] >= LISTING_TTL_SEC) if listing and listed is not None \
                else marks is None or now - marks[0] >= max_age
            if listed is None or marks is None or stale:
                names, prices = await self._read(dex)
                listed, marks = (now, names), (now, prices)
                self._listed[dex], self._marks[dex] = listed, marks
            return listed[1], marks[1]

    async def listed(self, contract: str) -> bool:
        """Whether the dex lists ``contract`` now (read once a day)."""
        dex = dex_of(contract)
        hit = self._listed.get(dex)
        if hit is not None and self._clock() - hit[0] < LISTING_TTL_SEC:
            return contract in hit[1]
        return contract in (await self._load(dex, 0.0, listing=True))[0]

    def known(self, contract: str) -> bool:
        """From what is already read, no call."""
        hit = self._listed.get(dex_of(contract))
        return hit is not None and contract in hit[1]

    async def mark(self, contract: str, max_age: float = MARKS_TTL_SEC) -> float:
        marks = (await self._load(dex_of(contract), max_age))[1]
        if (mark := marks.get(contract)) is None:
            raise ValueError(f"Hyperliquid has no mark price for {contract}")
        return mark

    async def candles(self, contract: str, interval: str, start: datetime, end: datetime) -> list[list[float]]:
        """[[t_ms, open, high, low, close], ...] oldest first, from ``start`` to ``end``, paged."""
        if interval not in INTERVALS:
            raise ValueError(f"unsupported Hyperliquid interval {interval}")
        out: list[list[float]] = []
        start_ms, end_ms = int(start.timestamp() * 1000), int(end.timestamp() * 1000)
        for _ in range(4):
            rows = await self._info({"type": "candleSnapshot", "req": {
                "coin": contract, "interval": interval, "startTime": start_ms, "endTime": end_ms}})
            out += [[int(r["t"]), float(r["o"]), float(r["h"]), float(r["l"]), float(r["c"])] for r in rows]
            if len(rows) < CANDLE_LIMIT:
                break
            start_ms = int(rows[-1]["t"]) + 1
        return out

    async def mark_at(self, contract: str, moment: datetime) -> float:
        """Close of the 1-minute bar that ends at ``moment`` (the contract's price at the anchor)."""
        start_ms = int(moment.timestamp() * 1000) - 60_000
        rows = await self._info({"type": "candleSnapshot", "req": {
            "coin": contract, "interval": "1m", "startTime": start_ms, "endTime": start_ms + 59_999}})
        if not rows or int(rows[0]["t"]) != start_ms:
            raise ValueError(f"Hyperliquid has no {contract} price at {moment.isoformat()}")
        return float(rows[0]["c"])
