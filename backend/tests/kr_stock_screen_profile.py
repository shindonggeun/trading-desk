"""Offline profile of the Korean stock screen's backend reads (#1272). From backend:
python -m tests.kr_stock_screen_profile [--samples 20] [--origin-ms 170] [--trace]

The screen ``#/chart/<code>.KS`` asks, when it opens, the chart's first reads (frontend chartPrefetch.ts and the
chart hooks: candles 1d x130 with RSI / Stochastic, levels, gaps, lines, oscillator, entry-now, the chart read,
the live bar), the head row's quote board row (``/api/estimates``) and - off hours - its estimate
(``/api/estimate``), and the investor tab (``/api/stock/investors``). The time tab (``/intraday``) on a click.

Every origin is synthetic and answers after ``--origin-ms``: Yahoo bars / quotes / daily closes (sync, as in
production: a worker thread), Binance (premiumIndex, markPriceKlines, exchangeInfo), Hyperliquid (/info), Naver
(the NXT trade, the KRX after-hours bars), KIS (the investor TRs; the shared KIS queue with its real gap and
gate). The broker is the mock (no quotes or bars: Yahoo answers, as with no Toss keys). Any other network call
fails the run. The session (pre / regular / post / closed) is the real clock's: say which in the report.

Cases, per ticker - 005930.KS (its own Binance contract) and 207940.KS (no contract: the index beta):
- ``cold``: every cache of the screen's sources emptied, then the bundle at once (``asyncio.gather``) - p50 / p95
  of the bundle and of each path inside it, and the origin calls one bundle made.
- ``warm``: the same bundle right after, nothing emptied.
Each path alone, cold, is measured too (``--solo``).
#1378 ``--trace``: the last cold bundle's Yahoo bar reads, each as interval x count and when it started (ms after the
bundle did; another ticker's - the chart read's lead peers - named) - a read that waited for a desk.pools.SOURCE
slot starts an origin delay late.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import secrets
import statistics
import threading
import time
from collections import Counter
from contextlib import AsyncExitStack, ExitStack
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from desk import (
    api,
    bottom_zone,
    chart_read,
    db,
    entry_now,
    estimate,
    gap_fill,
    hyperliquid,
    kis_stock_flow,
    kis_stock_investors,
    levels,
    live_bars,
    oscillator,
    sessions,
    shared_cache,
    sr,
)
from desk import prices as prices_module
from desk.auth import Auth
from desk.broker.base import Bar
from desk.broker.mock import MockBroker
from desk.prices import PriceSource
from tests.screen_cache_benchmark import _block_network, _isolated_app_state, _settings

USER = "kr-screen@example.test"
TICKERS = ("005930.KS", "207940.KS")
FIX = json.loads((Path(__file__).parent / "fixtures" / "kis_stock_investors.json").read_text(encoding="utf-8"))
STEP = {"1m": 60, "2m": 120, "5m": 300, "15m": 900, "30m": 1800, "60m": 3600, "90m": 5400, "240m": 14400,
        "1h": 3600, "1d": 86400, "1wk": 7 * 86400, "1w": 7 * 86400, "1mo": 30 * 86400, "1M": 30 * 86400,
        "1y": 365 * 86400, "3mo": 90 * 86400}


class Origins:
    """Counts every synthetic origin call by kind; each sleeps ``delay`` (sync ones block their worker thread)."""

    def __init__(self, delay: float):
        self.delay = delay
        self.counts: Counter[str] = Counter()
        self.lock = threading.Lock()
        self.trace: list[tuple[float, str, str, int]] | None = None   # #1378 (when, ticker, interval, count)

    def bar_read(self, ticker: str, interval: str, count: int) -> None:
        with self.lock:
            if self.trace is not None:
                self.trace.append((time.perf_counter(), ticker, interval, count))

    def hit(self, kind: str) -> None:
        with self.lock:
            self.counts[kind] += 1

    def sync(self, kind: str) -> None:
        self.hit(kind)
        time.sleep(self.delay)

    async def wait(self, kind: str) -> None:
        self.hit(kind)
        await asyncio.sleep(self.delay)


def _price(ticker: str) -> float:
    return 2_900.0 if ticker.startswith("^") else 70_000.0 if ticker.startswith("0059") else 900_000.0


def _bars(ticker: str, interval: str, count: int) -> list[Bar]:
    step = STEP.get(interval, 86400)
    end = datetime.now(UTC).replace(second=0, microsecond=0)
    if step >= 86400:
        end = end.replace(hour=6, minute=30)      # 15:30 KST, the KRX close
    base = _price(ticker)
    out = []
    for i in range(count):
        at = end - timedelta(seconds=step * (count - 1 - i))
        close = base * (1 + .03 * math.sin(i / 6) + .015 * math.sin(i / 17) + i * 1e-4)
        op = close * (1 + .004 * math.sin(i))
        out.append(Bar(at.isoformat(), op, max(op, close) * 1.006, min(op, close) * .994, close,
                       float(1_000_000 + 9_000 * (i % 31))))
    return out


def _closes(ticker: str, days: int) -> list[tuple[date, float]]:
    today = datetime.now(UTC).astimezone(sessions.KST).date()
    out, day = [], today
    while len(out) < days:
        if day.weekday() < 5:
            out.append(day)
        day -= timedelta(days=1)
    base = _price(ticker)
    return [(d, base * (1 + .02 * math.sin(i / 3))) for i, d in enumerate(reversed(out))]


def _binance(origins: Origins):
    async def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        await origins.wait(f"binance {path.rsplit('/', 1)[-1]}")
        now_ms = int(time.time() * 1000)
        if path.endswith("premiumIndex"):
            return httpx.Response(200, json=[{"symbol": s, "markPrice": "101.0", "time": now_ms}
                                             for s in estimate.KR_CONTRACTS.values()])
        if path.endswith("markPriceKlines"):
            start = int(request.url.params["startTime"])
            limit = int(request.url.params.get("limit", "1"))
            step = STEP.get(request.url.params.get("interval", "1m"), 60) * 1000
            rows = [[t, "100", "101", "99", "100.5", "0", t + step - 1] for t in range(start, now_ms, step)][:limit]
            return httpx.Response(200, json=rows or [[start, "100", "101", "99", "100.5", "0", start + 59_999]])
        if path.endswith("exchangeInfo"):
            return httpx.Response(200, json={"symbols": []})
        return httpx.Response(404, json={})
    return httpx.AsyncClient(transport=httpx.MockTransport(handle), base_url=estimate.BINANCE_URL)


def _hyperliquid(origins: Origins):
    names = [*hyperliquid.KR_CONTRACTS.values(), hyperliquid.KOSPI200_CONTRACT]

    async def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        await origins.wait(f"hyperliquid {body['type']}")
        if body["type"] == "metaAndAssetCtxs":
            return httpx.Response(200, json=[{"universe": [{"name": n} for n in names]},
                                             [{"markPx": "101.0"} for _ in names]])
        req = body["req"]
        step = STEP.get(req["interval"], 60) * 1000
        rows = [{"t": t, "o": "100", "h": "101", "l": "99", "c": "100.5"}
                for t in range(int(req["startTime"]), int(req["endTime"]) + 1, step)][:5000]
        return httpx.Response(200, json=rows)
    return httpx.AsyncClient(transport=httpx.MockTransport(handle), base_url=hyperliquid.HYPERLIQUID_URL)


class FakeKis:
    def __init__(self, origins: Origins):
        self.origins = origins
        self.answers = {"FHPTJ04160001": FIX["daily"], "HHPTJ04160200": FIX["intraday"]}

    async def get(self, path, tr_id, params):
        await self.origins.wait(f"kis {tr_id}")
        return self.answers[tr_id]


def build(origins: Origins):
    def yahoo_candles(ticker, interval, count):
        origins.bar_read(ticker, interval, count)
        origins.sync("yahoo candles")
        return _bars(ticker, interval, count)

    def yahoo_quote(ticker):
        origins.sync("yahoo quote")
        return _price(ticker), "KRW"

    def yahoo_rows(ticker, session, period="15d", repair=True):
        # desk.estimate._yahoo_rows: the network read under yahoo_daily_closes / yahoo_beta_closes (their caches stay)
        origins.sync(f"yahoo daily {period}")
        return _closes(ticker, 15 if period == "15d" else 260)

    def after_hours(code):
        origins.sync("naver nxt")
        return _price(code) * 1.001, datetime.now(UTC) - timedelta(minutes=1), True

    def overtime(code):
        origins.sync("naver overtime")

    prices = PriceSource(MockBroker(), yahoo_quote=yahoo_quote, yahoo_candles=yahoo_candles)
    estimator = estimate.BinanceEstimator(http=_binance(origins), after_hours=after_hours, overtime=overtime,
                                          hl=hyperliquid.Hyperliquid(http=_hyperliquid(origins)))
    flow = kis_stock_flow.KisStockFlow(FakeKis(origins))
    return prices, estimator, flow, yahoo_candles, yahoo_quote, yahoo_rows


def bundle(ticker: str) -> list[tuple[str, str, dict]]:
    """(label, path, params) the screen sends when it opens (entry preset, 1d, the investor tab)."""
    t = {"ticker": ticker}
    return [
        ("candles", "/api/candles", {**t, "interval": "1d", "count": 130, "indicators": "rsi,stoch"}),
        ("levels", "/api/levels", t),
        ("gaps", "/api/gaps", t),
        ("lines", "/api/lines", {**t, "tf": "1d"}),
        ("chart-read", "/api/chart-read", t),
        ("oscillator", "/api/oscillator", {**t, "interval": "1d"}),
        ("entry-now", "/api/entry-now", t),
        ("candles/live", "/api/candles/live", {**t, "interval": "1d"}),
        ("estimates", "/api/estimates", {"tickers": ticker}),
        ("estimate", "/api/estimate", t),
        ("investors", "/api/stock/investors", {**t, "days": 20}),
    ]


# the time tab (a click) and the estimated bars (the quote board chart); not the stock card (#295: not on this screen)
EXTRA = [("investors/intraday", "/api/stock/investors/intraday"), ("estimate/candles", "/api/estimate/candles")]


def reset(app, prices: PriceSource, estimator: estimate.BinanceEstimator, flow, investors_cache) -> None:
    prices._candles.clear()
    prices._quotes.clear()
    prices._asked.clear()
    prices._quiet.clear()
    prices._empty.clear()
    estimator._cache.clear()
    estimator._betas.clear()
    estimator._anchors.clear()
    estimator._nxt.clear()
    estimator._ot.clear()
    estimator._nxt_listed.clear()
    estimator._marks = (-math.inf, {})
    estimator._hl._listed.clear()
    estimator._hl._marks.clear()
    for cache in (estimate._CLOSES, estimate._CLOSES_FAILED, estimate._BETA_CLOSES, estimate._BETA_FAILED):
        cache.clear()
    flow._cache.clear()
    for investors in investors_cache:
        investors._cache.clear()
        investors._failed.clear()
    sr._CACHE.clear()
    oscillator._CACHE.clear()
    for module in (levels, chart_read, bottom_zone, entry_now, gap_fill):
        for name in dir(module):
            obj = getattr(module, name)
            if name.isupper() and "cache" in type(obj).__name__.lower() and hasattr(obj, "clear"):
                obj.clear()
    # the api's own per-route dictionaries (the levels' gaps, the learned KOSDAQ codes ...): emptied as at a restart
    for route in app.routes:
        endpoint = getattr(route, "endpoint", None)
        closure = getattr(endpoint, "__closure__", None) or ()
        for cell in closure:
            try:
                value = cell.cell_contents
            except ValueError:
                continue
            if isinstance(value, dict) and value and all(isinstance(k, (str, tuple)) for k in list(value)[:3]):
                value.clear()
            elif isinstance(value, live_bars.LiveBars):     # /api/candles/live keeps its answer TTL_SEC
                value._cache.clear()
                value._source_bars.clear()


async def _get(client, path, params) -> tuple[float, int]:
    start = time.perf_counter()
    r = await client.get(path, params=params)
    return (time.perf_counter() - start) * 1000, r.status_code


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * .95) - 1)]


async def _idle(prices) -> None:
    for _ in range(200):
        if not prices._inflight and not prices._queued:
            return
        await asyncio.sleep(.01)


async def profile(samples: int, origin_ms: float, solo: bool, trace: bool = False) -> dict:
    origins = Origins(origin_ms / 1000)
    prices, estimator, flow, yahoo_candles, yahoo_quote, yahoo_rows = build(origins)
    report: dict = {"origin_ms": origin_ms, "samples": samples, "now_utc": datetime.now(UTC).isoformat(timespec="seconds"),
                    "kr_clock": sessions.kr_clock(datetime.now(UTC)), "cases": []}
    with ExitStack() as patches:
        patches.enter_context(_block_network())
        patches.enter_context(_isolated_app_state())
        # modules that read Yahoo themselves (bottom_zone, risk_regime ...) import it when called
        patches.enter_context(patch.object(prices_module, "yahoo_candles", yahoo_candles))
        patches.enter_context(patch.object(prices_module, "yahoo_quote", yahoo_quote))
        patches.enter_context(patch.object(estimate, "_yahoo_rows", yahoo_rows))
        temp = patches.enter_context(TemporaryDirectory(prefix="desk-kr-screen-"))
        settings = _settings(Path(temp) / "desk.db")
        app = api.create_app(settings, prices=prices, estimator=estimator, stock_flow=flow)
        password = secrets.token_urlsafe(24)
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(app.router.lifespan_context(app))
            shared_cache.use(None, None)
            engine = db.make_engine(settings.database_url)
            try:
                Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(USER, password)
            finally:
                engine.dispose()
            client = await stack.enter_async_context(httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://bench.test", trust_env=False, timeout=120))
            (await client.post("/api/auth/login", json={"username": USER, "password": password})).raise_for_status()
            def investors_caches():
                found = []
                for route in app.routes:
                    if getattr(route, "path", "") == "/api/stock/investors":
                        for cell in route.endpoint.__closure__ or ():
                            inner = cell.cell_contents
                            if isinstance(inner, kis_stock_investors.KisStockInvestors):
                                found.append(inner)
                if not found:
                    raise RuntimeError("cannot reset /api/stock/investors: its reader moved")
                return found

            for ticker in TICKERS:
                requests = bundle(ticker)
                for state in ("cold", "warm"):
                    totals, per, calls, statuses = [], {label: [] for label, _, _ in requests}, Counter(), Counter()
                    reads: list[str] = []
                    for _ in range(samples):
                        await _idle(prices)
                        if state == "cold":
                            reset(app, prices, estimator, flow, investors_caches())
                        before = origins.counts.copy()
                        origins.trace = [] if trace and state == "cold" else None
                        start = time.perf_counter()
                        got = await asyncio.gather(*(_get(client, p, q) for _, p, q in requests))
                        totals.append((time.perf_counter() - start) * 1000)
                        if origins.trace is not None:
                            reads = [f"{interval} x{count}{'' if read == ticker else f' ({read})'} @{(at - start) * 1000:.0f}"
                                     for at, read, interval, count in sorted(origins.trace)]
                            origins.trace = None
                        calls += origins.counts - before
                        for (label, _, _), (ms, status) in zip(requests, got, strict=True):
                            per[label].append(ms)
                            statuses[f"{label} {status}"] += 1
                    report["cases"].append({
                        "ticker": ticker, "state": state, "bundle_p50": statistics.median(totals),
                        "bundle_p95": _p95(totals),
                        "paths": {k: {"p50": statistics.median(v), "p95": _p95(v)} for k, v in per.items()},
                        "origin_calls_per_bundle": {k: v / samples for k, v in sorted(calls.items())},
                        "statuses": dict(statuses), **({"yahoo_reads": reads} if reads else {})})
                if solo:
                    singles = [(label, p, q) for label, p, q in requests]
                    singles += [(label, p, {"ticker": ticker}) for label, p in EXTRA]
                    for label, path, params in singles:
                        for state in ("cold", "warm"):
                            values, calls, statuses = [], Counter(), Counter()
                            for _ in range(samples):
                                await _idle(prices)
                                if state == "cold":
                                    reset(app, prices, estimator, flow, investors_caches())
                                before = origins.counts.copy()
                                ms, status = await _get(client, path, params)
                                values.append(ms)
                                statuses[status] += 1
                                calls += origins.counts - before
                            report["cases"].append({
                                "ticker": ticker, "state": f"solo {state}", "path": label,
                                "p50": statistics.median(values), "p95": _p95(values),
                                "origin_calls": {k: v / samples for k, v in sorted(calls.items())},
                                "statuses": dict(statuses)})
            await _idle(prices)
    return report


def _table(report: dict) -> str:
    lines = [f"세션 {report['kr_clock']} ({report['now_utc']}), 원천 지연 {report['origin_ms']:.0f} ms, 표본 {report['samples']}",
             "", "| 종목 | 상태 | 묶음 p50 / p95 | 가장 느린 경로 p95 | 원천 호출(묶음 1회) |", "|---|---|---|---|---|"]
    for case in report["cases"]:
        if "bundle_p50" in case:
            slow = sorted(case["paths"].items(), key=lambda kv: -kv[1]["p95"])[:3]
            lines.append(f"| {case['ticker']} | {case['state']} | {case['bundle_p50']:,.0f} / {case['bundle_p95']:,.0f} ms | "
                         + ", ".join(f"{k} {v['p95']:,.0f}" for k, v in slow) + " | "
                         + ", ".join(f"{k} {v:g}" for k, v in case["origin_calls_per_bundle"].items()) + " |")
    for case in report["cases"]:
        if case.get("yahoo_reads"):
            lines.append(f"\n{case['ticker']} 냉간 묶음 마지막 회 Yahoo 봉 읽기(주기 x개수 @시작 ms): "
                         + ", ".join(case["yahoo_reads"]))
    solo = [c for c in report["cases"] if "path" in c]
    if solo:
        lines += ["", "| 종목 | 경로 | 상태 | p50 / p95 | 원천 호출 | 응답 |", "|---|---|---|---|---|---|"]
        for c in solo:
            lines.append(f"| {c['ticker']} | {c['path']} | {c['state']} | {c['p50']:,.0f} / {c['p95']:,.0f} ms | "
                         + ", ".join(f"{k} {v:g}" for k, v in c["origin_calls"].items()) + f" | {c['statuses']} |")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--origin-ms", type=float, default=170.0)
    parser.add_argument("--solo", action="store_true", help="each path alone too")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--trace", action="store_true", help="the last cold bundle's Yahoo bar reads")
    args = parser.parse_args()
    report = asyncio.run(profile(args.samples, args.origin_ms, args.solo, args.trace))
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    print(_table(report))


if __name__ == "__main__":
    main()
