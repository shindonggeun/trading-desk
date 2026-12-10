"""Offline profile of the shared KIS queue (#1338). From backend: python -m tests.kis_queue_profile

A cold Korean flow board (``GET /api/market/flow-board/kr``: the Top 50 of a 950-stock KOSPI snapshot x three KIS
calls) and, ``--after`` seconds later, the stock screen's investor trend (``GET /api/stock/investors``: one KIS call)
share one ``KisStockFlow`` - its gate (``KIS_PARALLEL``) and pacing (``MIN_GAP_SEC``) as in production. KIS is
synthetic: every call answers after ``--origin-ms``. A fresh app on a temporary SQLite database (the issue's run
used PostgreSQL: the snapshot is read once a request, the wait under study is the KIS queue's), logged in over
httpx.ASGITransport (no socket); any other network call fails the run.

``--favorites N`` stars N KOSPI stocks for the account first: the board fetches them ahead of its Top 50.

Each sample empties the board's KIS cache (memory; the shared tier is off) and asks the investors for a stock not
asked before, so both are cold. Printed: the board's and the investors' latency (the target: investors 1 s or less
right after a cold board), the investors when the queue is idle, ``/api/health``'s worst latency meanwhile, how
long the board's fill took, its KIS calls, and the pacing and parallelism KIS saw (the closest call starts, the
most calls at once).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import statistics
import time
from contextlib import AsyncExitStack, ExitStack
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from sqlalchemy import insert

from desk import api, db, kis_stock_flow, kr_flow_board, kr_flow_data, shared_cache
from desk.auth import Auth
from tests.screen_cache_benchmark import _block_network, _isolated_app_state, _settings
from tests.test_kis_stock_flow import daily, investor, investor_row, price

USER = "kis-queue@example.test"
STOCKS = 950
API = kr_flow_data.STOCK_APIS["kospi"]
# The stock screen's tickers, none of them in the synthetic snapshot: each sample's read is cold
SCREEN = ("005930", "000660", "035420", "005380", "051910", "006400", "207940", "373220", "105560", "055550")


class FakeKis:
    """KIS answering every call after ``delay`` seconds; records each call's start, code and TR."""

    def __init__(self, delay: float):
        self.delay = delay
        self.calls: list[tuple[float, str, str]] = []
        self.active = self.peak = 0
        today = datetime.now(UTC).date()
        rows = [investor_row(today - timedelta(days=n)) for n in range(1, 4)]
        self.answers = {kis_stock_flow.INVESTOR_TR: investor(*rows), kis_stock_flow.PRICE_TR: price(),
                        kis_stock_flow.DAILY_TR: daily(*((today - timedelta(days=n), "50.00") for n in range(1, 4)))}

    async def get(self, path, tr_id, params):
        self.calls.append((time.monotonic(), params.get("FID_INPUT_ISCD", ""), tr_id))
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await asyncio.sleep(self.delay)
            return self.answers[tr_id]
        finally:
            self.active -= 1

    def since(self, start: float) -> list[tuple[float, str, str]]:
        return [call for call in self.calls if call[0] >= start]


def _snapshot(engine, days: list[date]) -> None:
    """``STOCKS`` stocks a session, every session of the board: a complete market publication."""
    fetched = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(insert(db.krx_days), [{"api": API, "bas_dd": day, "rows": STOCKS, "fetched_at": fetched}
                                           for day in days])
        for day in days:
            conn.execute(insert(db.krx_daily), [
                {"api": API, "bas_dd": day, "code": f"{200000 + i:06d}", "fetched_at": fetched,
                 "payload": {"BAS_DD": day.strftime("%Y%m%d"), "ISU_CD": f"{200000 + i:06d}", "ISU_NM": "합성 종목",
                             "MKT_NM": "KOSPI", "ACC_TRDVAL": str((STOCKS - i) * 1_000_000_000)}}
                for i in range(STOCKS)])


async def _timed(client: httpx.AsyncClient, path: str, params: dict) -> tuple[float, dict]:
    start = time.perf_counter()
    response = await client.get(path, params=params)
    elapsed = (time.perf_counter() - start) * 1000
    response.raise_for_status()
    return elapsed, response.json()


async def _health(client: httpx.AsyncClient, stop: asyncio.Event, worst: list[float]) -> None:
    while not stop.is_set():
        elapsed, _ = await _timed(client, "/api/health", {})
        worst.append(elapsed)
        await asyncio.sleep(0.05)


async def _drained(flow: kis_stock_flow.KisStockFlow) -> None:
    while flow._flights:
        await asyncio.gather(*list(flow._flights.values()), return_exceptions=True)


def _gaps(calls: list[tuple[float, str, str]]) -> float:
    starts = sorted(call[0] for call in calls)
    return min((b - a for a, b in pairwise(starts)), default=float("nan")) * 1000


async def profile(samples: int = 2, origin_ms: float = 170.0, after_sec: float = 0.5, favorites: int = 0) -> dict:
    kis = FakeKis(origin_ms / 1000)
    flow = kis_stock_flow.KisStockFlow(kis)
    report: dict = {"samples": [], "idle": [], "limits": {
        "KIS_PARALLEL": kis_stock_flow.KIS_PARALLEL, "MIN_GAP_SEC": kis_stock_flow.MIN_GAP_SEC,
        "BUDGET_SEC": kis_stock_flow.BUDGET_SEC, "origin_ms": origin_ms, "after_sec": after_sec, "stocks": STOCKS,
        "favorites": favorites}}
    with ExitStack() as patches:
        patches.enter_context(_block_network())
        patches.enter_context(_isolated_app_state())
        temp = patches.enter_context(TemporaryDirectory(prefix="desk-kis-queue-"))
        settings = _settings(Path(temp) / "desk.db")
        app = api.create_app(settings, stock_flow=flow)
        password = secrets.token_urlsafe(24)
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(app.router.lifespan_context(app))
            shared_cache.use(None, None)
            engine = db.make_engine(settings.database_url)
            try:
                Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(USER, password)
                _snapshot(engine, list(kr_flow_board.sessions(datetime.now(UTC))))
            finally:
                engine.dispose()
            client = await stack.enter_async_context(httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://bench.test", trust_env=False, timeout=120))
            (await client.post("/api/auth/login", json={"username": USER, "password": password})).raise_for_status()
            for i in range(favorites):     # KOSPI favorites outside the snapshot: each a cold KIS fetch, at the front
                (await client.post("/api/favorites", json={"ticker": f"{300000 + i:06d}.KS"})).raise_for_status()
            screen = iter(SCREEN)
            for _ in range(samples):
                await _drained(flow)
                flow._cache.clear()
                start = time.monotonic()
                stop, worst = asyncio.Event(), []
                probe = asyncio.create_task(_health(client, stop, worst))
                board = asyncio.create_task(_timed(client, "/api/market/flow-board/kr", {"market": "kospi"}))
                await asyncio.sleep(after_sec)
                code = next(screen)
                investors_ms, body = await _timed(client, "/api/stock/investors", {"ticker": code + ".KS"})
                if body.get("error"):
                    raise RuntimeError(f"investors failed: {body['error']}")
                board_ms, _ = await board
                await _drained(flow)
                fill_sec = max(call[0] for call in kis.since(start)) - start + origin_ms / 1000
                stop.set()
                await probe
                calls = kis.since(start)
                order = [c for _, c, _ in sorted(calls)]
                report["samples"].append({
                    "board_ms": board_ms, "investors_ms": investors_ms, "health_max_ms": max(worst),
                    "fill_sec": fill_sec, "kis_calls": len(calls),
                    "board_calls": sum(c != code for c in order), "investors_call_index": order.index(code),
                    "min_gap_ms": _gaps(calls)})
            # The same read with nothing queued
            for _ in range(2):
                code = next(screen)
                elapsed, _ = await _timed(client, "/api/stock/investors", {"ticker": code + ".KS"})
                report["idle"].append(elapsed)
            report["peak_parallel"] = kis.peak
    return report


def _table(report: dict) -> str:
    rows = report["samples"]
    lines = [f"관심종목 {report['limits']['favorites']}개", "", "| 상황 | 결과 |", "|---|---|"]
    lines.append("| 현황판 냉간 | " + " / ".join(f"{r['board_ms']:,.0f} ms" for r in rows)
                 + f" · KIS {rows[0]['board_calls']}회 · 채우기 "
                 + " / ".join(f"{r['fill_sec']:.1f} s" for r in rows) + " |")
    lines.append(f"| 냉간 현황판 {report['limits']['after_sec']}초 뒤 `/api/stock/investors` | "
                 + " / ".join(f"**{r['investors_ms']:,.0f} ms** ({r['investors_call_index'] + 1}번째 KIS 호출)"
                              for r in rows) + " |")
    lines.append("| 줄이 빈 뒤 같은 요청(다른 종목, 냉간) | " + " / ".join(f"{v:,.0f} ms" for v in report["idle"]) + " |")
    lines.append("| 그동안 `/api/health` 최대 | " + " / ".join(f"{r['health_max_ms']:,.0f} ms" for r in rows) + " |")
    lines.append("| KIS 호출 시작 최소 간격 · 최대 동시 | "
                 + " / ".join(f"{r['min_gap_ms']:.0f} ms" for r in rows) + f" · {report['peak_parallel']}개 |")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--samples", type=int, default=2)
    parser.add_argument("--origin-ms", type=float, default=170.0)
    parser.add_argument("--after", type=float, default=0.5, help="seconds between the board and the investors")
    parser.add_argument("--favorites", type=int, default=0, help="KOSPI favorites of the account (cold each sample)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    report = asyncio.run(profile(args.samples, args.origin_ms, args.after, args.favorites))
    if args.json:
        print(json.dumps(report, indent=2))
    print(_table(report))
    print("p50 investors:", f"{statistics.median(r['investors_ms'] for r in report['samples']):,.0f} ms")


if __name__ == "__main__":
    main()
