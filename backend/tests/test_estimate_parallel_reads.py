"""#1357 / #1399 a cold off-hours estimate of a Korean stock reads its sources together, not one after another."""

import asyncio
import time
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from desk import live_bars as lb
from desk import market_calendar, view
from desk.estimate import BinanceEstimator, EstimateStages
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


def test_a_cold_off_hours_estimate_reads_its_sources_in_two_rounds():
    """Before #1357: Hyperliquid's listing, the beta's closes, the close's mark, the mark now, the NXT trade and the
    NXT trade's mark one after another (six answer times); #1357: three rounds. #1399: the closes, the NXT trade and
    the guessed close's mark together, then the mark now beside the NXT trade's mark - and the later sources are not
    looked up."""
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
    assert max(nxt, close_mark) - closes < D / 2                # the first round: the three together
    assert min(nxt_mark, now_mark) >= close_mark + D * .9       # the second: once the close's mark is in
    assert abs(nxt_mark - now_mark) < D / 2
    assert elapsed < 3.5 * D, elapsed                           # two answer times; #1357 three, before it six
    assert r.to_dict() == _unhurried(FRIDAY_POST, "005930.KS")


def _unhurried(now: datetime, ticker: str, closes=None, binance=None) -> dict:
    """The same estimate read one round after another (the board's staged path reads nothing ahead, #1399)."""
    sources = Sources()
    est = _estimator(sources, now)
    if closes is not None:
        est._daily_closes = closes
    if binance is not None:
        est._http = httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(binance))

    async def main():
        stages = EstimateStages(asyncio.Semaphore(4), asyncio.Semaphore(4))
        return (await est.estimate(ticker, stages=stages)).to_dict()

    return asyncio.run(main())


def test_a_holiday_close_guessed_wrong_is_read_after_the_closes_with_the_same_estimate():
    """#1399 the close guessed ahead is the last trading day's; Yahoo may not have it (or the calendar may miss a
    closure). The anchor reads the real close's mark after the closes, as before, and the guess's failure (no mark
    there) is nobody's - nor does it read the mark now or the NXT trade's mark ahead."""
    sources = Sources()
    friday = int(datetime(2026, 11, 6, 6, 30, tzinfo=UTC).timestamp() * 1000) - 60_000
    thursday = int(datetime(2026, 11, 5, 6, 29, tzinfo=UTC).timestamp() * 1000)

    def closes(ticker):
        sources.mark("closes")
        time.sleep(D)
        return [(date(2026, 11, 4), 215000.0), (date(2026, 11, 5), 216000.0)]     # no Friday close

    async def binance(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("startTime") == str(friday):
            sources.mark("klines guess")
            await asyncio.sleep(D / 2)
            return httpx.Response(200, json=[])                 # no mark there: the guess fails
        return await sources.binance(request)

    leaked = []

    async def main():
        asyncio.get_running_loop().set_exception_handler(lambda _loop, context: leaked.append(context))
        est = _estimator(sources, FRIDAY_POST)
        est._http = httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(binance))
        est._daily_closes = closes
        out = await est.estimate("005930.KS")
        await asyncio.sleep(D)
        return out

    r = asyncio.run(main())
    import gc
    gc.collect()
    assert leaked == []
    assert r.last_close_date == "2026-11-05" and r.anchor_source == "nxt"
    assert len(sources.at("klines guess")) == 1
    assert sources.at(f"klines {thursday}")[0] >= sources.at("closes")[0] + D * .9   # after the closes, as before
    assert r.to_dict() == _unhurried(FRIDAY_POST, "005930.KS", closes)


def test_a_guest_estimate_reads_ahead_in_its_own_view():
    """#1335 / #1354: the NXT trade read ahead for a guest is the guest's - the owner's estimate reads its own."""
    sources = Sources()
    est = _estimator(sources, FRIDAY_POST)

    async def as_guest():
        view.GUEST.set(True)
        return await est.estimate("005930.KS")

    async def main():
        guest = await asyncio.create_task(as_guest())
        assert [k for k in est._nxt if not (isinstance(k, tuple) and k[0] == view.GUEST_KEY)] == []
        owner = await est.estimate("005930.KS")
        return guest, owner

    guest, owner = asyncio.run(main())
    assert guest.to_dict() == owner.to_dict()
    assert len(sources.at("nxt")) == 2                          # one read per view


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


def test_a_stock_without_its_own_contract_reads_the_nxt_trade_beside_the_beta_closes():
    """#1399 207940: the index beta's closes, then the marks - the NXT trade is read beside the beta's closes, not
    after them, so it too waits on its origins twice."""
    sources = Sources()
    days = [date(2026, 6, 1) + timedelta(days=i) for i in range(160)]
    days = [d for d in days if d.weekday() < 5 and d <= date(2026, 11, 6)]

    def closes(ticker):
        sources.mark("closes")
        time.sleep(D)
        scale = 1.3 if ticker == "207940.KS" else 1.0
        return [(d, 1000.0 * (1 + scale * .01 * ((i * 7) % 11))) for i, d in enumerate(days)]

    async def binance(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/fapi/v1/premiumIndex":
            sources.mark(request.url.path)
            await asyncio.sleep(D)
            return httpx.Response(200, json=[{"symbol": "KODEX200USDT", "markPrice": "166.65"}])
        return await sources.binance(request)

    est = _estimator(sources, FRIDAY_POST)
    est._daily_closes = closes
    est._http = httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(binance))
    r = asyncio.run(est.estimate("207940.KS"))
    elapsed = time.monotonic() - sources.t0 - sources.started[0][0]
    assert (r.method, r.anchor_source) == ("index_beta", "nxt")
    assert abs(sources.at("nxt")[0] - sources.at("closes")[0]) < D / 2
    assert elapsed < 2.8 * D, elapsed                           # two rounds; before #1399 the beta, then three
    assert r.to_dict() == _unhurried(FRIDAY_POST, "207940.KS", closes, binance)


def test_a_failing_close_mark_reads_no_other_mark_ahead():
    """#1399 the first source's close mark fails (Binance 5xx): as before, neither the mark now nor the NXT trade's
    mark is read for it - a rate-limited Binance is not asked more - and the next source takes over."""
    sources = Sources()

    async def binance(request: httpx.Request) -> httpx.Response:
        sources.mark(f"binance {request.url.path}")
        await asyncio.sleep(D / 4)
        return httpx.Response(503)

    async def hyperliquid(request: httpx.Request) -> httpx.Response:
        import json
        body = json.loads(request.content)
        if body["type"] == "metaAndAssetCtxs":
            return httpx.Response(200, json=[{"universe": [{"name": "xyz:SMSN"}]}, [{"markPx": "150.00"}]])
        start = body["req"]["startTime"]
        return httpx.Response(200, json=[{"t": start, "o": "147", "h": "147", "l": "147", "c": "147"}])

    leaked = []

    async def main():
        asyncio.get_running_loop().set_exception_handler(lambda _loop, context: leaked.append(context))
        est = BinanceEstimator(
            http=httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(binance)),
            daily_closes=sources.closes, now=lambda: FRIDAY_POST, after_hours=sources.nxt,
            hl=Hyperliquid(httpx.AsyncClient(base_url="https://hl.test", transport=httpx.MockTransport(hyperliquid))))
        out = await est.estimate("005930.KS")
        await asyncio.sleep(D)
        return out

    r = asyncio.run(main())
    assert r.contract == "xyz:SMSN"
    assert sources.at("binance /fapi/v1/markPriceKlines") and sources.at("binance /fapi/v1/premiumIndex") == []
    assert len(sources.at("binance /fapi/v1/markPriceKlines")) == 1          # the close's only, not the NXT minute's
    assert leaked == []


def test_failed_closes_start_nothing_more():
    """#1399 the closes fail: no mark now and no NXT trade's mark starts after the compute has failed."""
    sources = Sources()

    def closes(ticker):
        sources.mark("closes")
        time.sleep(D)
        raise ValueError("no Yahoo bars")

    async def main():
        est = _estimator(sources, FRIDAY_POST)
        est._daily_closes = closes
        with pytest.raises(ValueError, match="no Yahoo bars"):
            await est.estimate("005930.KS")
        await asyncio.sleep(2 * D)

    asyncio.run(main())
    assert sources.at("/fapi/v1/premiumIndex") == [] and sources.at(f"klines {NXT_MINUTE}") == []


def test_no_source_leaves_the_nxt_read_retrieved():
    """#1399 the NXT trade is read before the sources are looked up; a stock with none leaves no failure behind."""
    leaked = []

    def nxt(code):
        raise RuntimeError("Naver down")

    async def main():
        asyncio.get_running_loop().set_exception_handler(lambda _loop, context: leaked.append(context))
        sources = Sources()
        est = _estimator(sources, FRIDAY_POST)
        est._after_hours = nxt
        est._daily_closes = lambda ticker: []                    # no beta: no source at all
        assert await est.estimate("123456.KS") is None
        await asyncio.sleep(D / 2)

    asyncio.run(main())
    import gc
    gc.collect()
    assert leaked == []


def test_the_collector_reads_no_mark_ahead_and_keeps_its_stamp():
    """#999 / #1399 the collector's mark now goes through its pass (``stamps``): its Binance stamp comes back."""
    sources = Sources()
    night = datetime(2026, 11, 6, 12, 30, tzinfo=UTC)          # 21:30 KST: NXT closed, an estimate

    def nxt(code):
        return 219000.0, NXT_AT, False

    async def binance(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/fapi/v1/premiumIndex":
            sources.mark("premiumIndex")
            return httpx.Response(200, json=[{"symbol": "SAMSUNGUSDT", "markPrice": "166.65", "time": 1762432200000}])
        return await sources.binance(request)

    est = _estimator(sources, night)
    est._after_hours = nxt
    est._http = httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(binance))
    got = asyncio.run(est.collect("005930.KS"))
    assert got is not None and got[1] is not None
    assert len(sources.at("premiumIndex")) == 1
