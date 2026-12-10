"""#1357 a cold off-hours estimate of a Korean stock reads its sources together, not one after another."""

import asyncio
import time
from datetime import UTC, date, datetime

import httpx
import pytest

from desk import live_bars as lb
from desk import market_calendar
from desk.estimate import BinanceEstimator
from desk.hyperliquid import Hyperliquid

D = 0.2                                                         # each source's answer time
FRIDAY_POST = datetime(2026, 11, 6, 8, 0, tzinfo=UTC)           # 17:00 KST: closed at 15:30, NXT trading
FRIDAY_OPEN = datetime(2026, 11, 6, 1, 0, tzinfo=UTC)           # 10:00 KST: the regular session
NXT_AT = datetime(2026, 11, 6, 7, 55, 30, tzinfo=UTC)
CLOSE_MINUTE = int(datetime(2026, 11, 6, 6, 29, tzinfo=UTC).timestamp() * 1000)
NXT_MINUTE = int(datetime(2026, 11, 6, 7, 54, tzinfo=UTC).timestamp() * 1000)


class Sources:
    """Binance, Hyperliquid, Yahoo's closes and Naver's NXT trade, each answering after D; records when each began."""

    def __init__(self):
        self.t0 = time.monotonic()
        self.started: list[tuple[float, str]] = []
        self.closes_read: list[str] = []

    def mark(self, kind: str) -> None:
        self.started.append((time.monotonic() - self.t0, kind))

    def at(self, kind: str) -> list[float]:
        return [t for t, k in self.started if k == kind]

    async def binance(self, request: httpx.Request) -> httpx.Response:
        path, params = request.url.path, request.url.params
        if path == "/fapi/v1/markPriceKlines":
            start = int(params["startTime"])
            self.mark(f"klines {start}")
            await asyncio.sleep(D)
            if params.get("interval") == "1m" and params.get("limit") == "1":
                price = {NXT_MINUTE: "165.00"}.get(start, "164.00")
                return httpx.Response(200, json=[[start, price, price, price, price, "1"]])
            return httpx.Response(200, json=[[start + i * 300_000, "165", "166", "164", "165.5", "1"] for i in range(3)])
        self.mark(path)
        await asyncio.sleep(D)
        return httpx.Response(200, json=[{"symbol": "SAMSUNGUSDT", "markPrice": "166.65"}])

    async def hyperliquid(self, request: httpx.Request) -> httpx.Response:
        self.mark("hyperliquid")
        await asyncio.sleep(D)
        return httpx.Response(500)

    def closes(self, ticker: str) -> list[tuple[date, float]]:
        self.mark("closes")
        self.closes_read.append(ticker)
        time.sleep(D)
        return [(date(2026, 11, 5), 216000.0), (date(2026, 11, 6), 218000.0)]

    def nxt(self, code: str):
        self.mark("nxt")
        time.sleep(D)
        return 219000.0, NXT_AT, True


def _estimator(sources: Sources, now: datetime) -> BinanceEstimator:
    http = httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(sources.binance))
    hl = httpx.AsyncClient(base_url="https://hl.test", transport=httpx.MockTransport(sources.hyperliquid))
    return BinanceEstimator(http=http, daily_closes=sources.closes, now=lambda: now, after_hours=sources.nxt,
                            hl=Hyperliquid(hl))


def test_a_cold_off_hours_estimate_reads_its_sources_in_three_rounds():
    """Before #1357: Hyperliquid's listing, the beta's closes, the close's mark, the mark now, the NXT trade and the
    NXT trade's mark one after another (six answer times). Now: the closes beside the NXT trade, the close's mark,
    then the mark now beside the NXT trade's mark - and the later sources are not looked up."""
    market_calendar.hours("kr", date(2026, 11, 6))             # the holiday tables' first build is not a read
    sources = Sources()
    est = _estimator(sources, FRIDAY_POST)
    r = asyncio.run(est.estimate("005930.KS"))
    elapsed = time.monotonic() - sources.t0 - sources.started[0][0]    # from the first source asked
    assert (r.method, r.anchor_source, r.market_state, r.estimate) == ("binance_perp_mark", "nxt", "nxt", 219000.0)
    assert r.contract_price_at_close == 164.0 and r.contract_price == 166.65
    assert sources.at("hyperliquid") == [] and sources.closes_read == ["005930.KS"]   # no listing, no beta closes
    (closes,), (nxt,) = sources.at("closes"), sources.at("nxt")
    (close_mark,), (nxt_mark,), (now_mark,) = (sources.at(f"klines {CLOSE_MINUTE}"), sources.at(f"klines {NXT_MINUTE}"),
                                               sources.at("/fapi/v1/premiumIndex"))
    assert abs(nxt - closes) < D / 2                            # the NXT trade beside the closes
    assert close_mark >= closes + D * .9
    assert abs(nxt_mark - now_mark) < D / 2 and now_mark >= close_mark + D * .9
    assert elapsed < 4.5 * D, elapsed                           # three answer times; before #1357 six


def test_estimated_bars_read_the_nxt_trade_beside_the_closes():
    sources = Sources()
    out = asyncio.run(_estimator(sources, FRIDAY_POST).candles("005930.KS", "5m"))
    assert out["anchor_source"] == "nxt" and out["anchor_price"] == 219000.0
    assert sources.at("hyperliquid") == [] and sources.closes_read == ["005930.KS"]
    assert abs(sources.at("nxt")[0] - sources.at("closes")[0]) < D / 2


def test_inside_the_session_the_nxt_trade_is_not_read():
    """Inside the regular hours the closes decide: open (a bar for today) reads no NXT trade, as before."""
    sources = Sources()
    r = asyncio.run(_estimator(sources, FRIDAY_OPEN).estimate("005930.KS"))
    assert r.market_state == "open" and r.anchor_source == "close"
    assert sources.at("nxt") == []


def test_a_failing_first_source_hands_over_with_the_nxt_trade_read_once():
    """Binance's own contract down: Hyperliquid's takes over and anchors on the NXT trade read beside the closes."""
    sources = Sources()

    async def binance_down(request: httpx.Request) -> httpx.Response:
        sources.mark("binance")
        return httpx.Response(503)

    async def hyperliquid(request: httpx.Request) -> httpx.Response:
        import json
        body = json.loads(request.content)
        sources.mark(f"hyperliquid {body['type']}")
        if body["type"] == "metaAndAssetCtxs":
            return httpx.Response(200, json=[{"universe": [{"name": "xyz:SMSN"}]}, [{"markPx": "150.00"}]])
        start = body["req"]["startTime"]
        return httpx.Response(200, json=[{"t": start, "o": "147", "h": "147", "l": "147", "c": "147"}])

    est = BinanceEstimator(
        http=httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(binance_down)),
        daily_closes=sources.closes, now=lambda: FRIDAY_POST, after_hours=sources.nxt,
        hl=Hyperliquid(httpx.AsyncClient(base_url="https://hl.test", transport=httpx.MockTransport(hyperliquid))))
    r = asyncio.run(est.estimate("005930.KS"))
    assert (r.method, r.contract, r.anchor_source, r.estimate) == ("hyperliquid_perp_mark", "xyz:SMSN", "nxt", 219000.0)
    assert len(sources.at("nxt")) == 1                          # the second source took the first one's read


def test_failed_closes_raise_their_own_error_and_leave_no_task_behind():
    sources = Sources()

    def closes(ticker):
        sources.mark("closes")
        raise ValueError("no Yahoo bars")

    def nxt(code):
        time.sleep(D / 4)
        raise RuntimeError("Naver down")

    leaked = []

    async def main():
        asyncio.get_running_loop().set_exception_handler(lambda _loop, context: leaked.append(context))
        est = _estimator(sources, FRIDAY_POST)
        est._daily_closes, est._after_hours = closes, nxt
        with pytest.raises(ValueError, match="no Yahoo bars"):
            await est.estimate("005930.KS")
        await asyncio.sleep(D / 2)                                # the NXT read started beside the closes finishes

    asyncio.run(main())
    import gc
    gc.collect()
    assert leaked == []


class _SlowPrices:
    def __init__(self, sources):
        self.sources = sources

    async def candles(self, ticker, interval, count):
        self.sources.mark("bars")
        await asyncio.sleep(D)
        return {"bars": [{"at": "2026-11-06T06:29:00+00:00", "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0,
                          "volume": 1}], "source": "yahoo"}


def test_the_chart_live_bar_reads_the_estimate_beside_the_bars():
    """/api/candles/live: before #1357 the bars, then the estimate (its sources one after another)."""
    sources = Sources()
    est = _estimator(sources, FRIDAY_POST)

    async def session(ticker):
        return "post"

    chart = lb.LiveBars(_SlowPrices(sources), est, session, now=lambda: FRIDAY_POST)
    out = asyncio.run(chart.get("005930.KS", "1d"))
    assert out["source"] == "nxt" and out["price"] == 219000.0
    assert abs(sources.at("closes")[0] - sources.at("bars")[0]) < D / 2
