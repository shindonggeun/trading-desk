"""#1271 off-hours estimates beyond Binance: Hyperliquid's own contract and the KOSPI 200 times a beta."""

import asyncio
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from desk import hyperliquid
from desk.estimate import BETA_MIN_SAMPLES, BinanceEstimator, index_beta, shared_estimate
from desk.hyperliquid import Hyperliquid

SATURDAY = datetime(2026, 11, 7, 1, 0, tzinfo=UTC)
CLOSE_MINUTE = int(datetime(2026, 11, 6, 6, 29, tzinfo=UTC).timestamp() * 1000)     # the bar ending 15:30 KST


def _days(n: int, end: date = date(2026, 11, 6)) -> list[date]:
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def _series(moves: list[float], last: float) -> list[tuple[date, float]]:
    """closes ending at ``last`` whose daily returns are ``moves`` (oldest first)."""
    closes = [last]
    for m in reversed(moves):
        closes.append(closes[-1] / (1 + m))
    closes.reverse()
    return list(zip(_days(len(closes)), closes, strict=True))


MOVES = [0.01, -0.02, 0.015, -0.005, 0.02, -0.01, 0.007, -0.012, 0.03, -0.015] * 3      # 30 returns
INDEX = _series(MOVES, 400.0)
BETA_STOCK = _series([1.5 * m for m in MOVES], 10000.0)


class FakeBinance:
    """KODEX 200's contract only (Samsung's is configurable); marks 2% above its close-minute price."""
    def __init__(self, samsung_down=False):
        self.samsung_down = samsung_down

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, params = request.url.path, request.url.params
        if path == "/fapi/v1/markPriceKlines":
            if params["symbol"] == "SAMSUNGUSDT" and self.samsung_down:
                return httpx.Response(503)
            start = int(params["startTime"])
            if start != CLOSE_MINUTE:
                return httpx.Response(200, json=[])
            price = {"KODEX200USDT": "50.00", "SAMSUNGUSDT": "164.00"}[params["symbol"]]
            return httpx.Response(200, json=[[start, price, price, price, price, "1"]])
        if path == "/fapi/v1/premiumIndex":
            return httpx.Response(200, json=[{"symbol": "KODEX200USDT", "markPrice": "51.00"},
                                             {"symbol": "SAMSUNGUSDT", "markPrice": "167.28"}])
        return httpx.Response(404)


class FakeHyperliquid:
    """Recorded response shapes of /info (metaAndAssetCtxs, candleSnapshot)."""
    def __init__(self, listed=("xyz:SMSN", "xyz:KR200", "xyz:TEST"), down=False):
        self.listed, self.down, self.bodies = listed, down, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        import json
        body = json.loads(request.content)
        self.bodies.append(body)
        if self.down:
            return httpx.Response(500)
        if body["type"] == "metaAndAssetCtxs":
            universe = [{"name": n, "szDecimals": 2, "maxLeverage": 10} for n in self.listed]
            universe.append({"name": "xyz:KRW", "isDelisted": True})
            ctxs = [{"markPx": "812.50" if n == "xyz:KR200" else "150.00", "dayNtlVlm": "1.0"} for n in self.listed]
            ctxs.append({"markPx": "1.0"})
            return httpx.Response(200, json=[{"universe": universe}, ctxs])
        req = body["req"]
        assert body["type"] == "candleSnapshot"
        start = req["startTime"]
        if req["interval"] == "1m" and start == CLOSE_MINUTE:
            c = "800.00" if req["coin"] == "xyz:KR200" else "147.00"
            return httpx.Response(200, json=[{"t": start, "T": start + 59_999, "s": req["coin"], "i": "1m",
                                              "o": c, "c": c, "h": c, "l": c, "v": "1.0", "n": 3}])
        if req["interval"] == "1m":
            return httpx.Response(200, json=[])
        rows = [{"t": start + i * 300_000, "o": "148.0", "h": "151.0", "l": "147.0", "c": "150.0",
                 "v": "1", "n": 1} for i in range(3)]
        return httpx.Response(200, json=rows)


def _estimator(closes, binance=None, hl=None, now=SATURDAY):
    http = httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(binance or FakeBinance()))
    hl_http = httpx.AsyncClient(base_url="https://hl.test", transport=httpx.MockTransport(hl or FakeHyperliquid()))
    return BinanceEstimator(http=http, daily_closes=lambda t: closes[t], now=lambda: now, clock=lambda: 0.0,
                            after_hours=None, hl=Hyperliquid(hl_http, clock=lambda: 0.0))


CLOSES = {"069500.KS": INDEX, "035720.KS": BETA_STOCK, "005930.KS": [(date(2026, 11, 6), 218000.0)],
          "123456.KS": [(date(2026, 11, 6), 1000.0)]}


def test_beta_is_the_slope_of_daily_returns_with_samples_and_window():
    beta, n, window = index_beta(BETA_STOCK, INDEX)
    assert beta == pytest.approx(1.5, abs=0.01) and n == 30
    assert window.endswith("~2026-11-06")


def test_beta_needs_enough_samples_and_a_sane_slope():
    assert index_beta(BETA_STOCK[-BETA_MIN_SAMPLES:], INDEX) is None           # 19 returns
    flat = [(d, 100.0) for d, _ in INDEX]
    assert index_beta(BETA_STOCK, flat) is None                                # a flat index has no slope
    wild = _series([5 * m for m in MOVES], 10000.0)
    assert index_beta(wild, INDEX) is None                                     # beyond BETA_RANGE


def test_hyperliquid_parsing_skips_delisted_and_reads_mark_and_anchor_bar():
    hl = Hyperliquid(httpx.AsyncClient(base_url="https://hl.test", transport=httpx.MockTransport(FakeHyperliquid())),
                     clock=lambda: 0.0)

    async def go():
        assert await hl.listed("xyz:SMSN") and not await hl.listed("xyz:KRW") and not await hl.listed("xyz:NOPE")
        assert await hl.mark("xyz:SMSN") == 150.0
        with pytest.raises(ValueError):
            await hl.mark("xyz:NOPE")
        assert await hl.mark_at("xyz:SMSN", datetime(2026, 11, 6, 6, 30, tzinfo=UTC)) == 147.0
        with pytest.raises(ValueError):
            await hl.mark_at("xyz:SMSN", datetime(2026, 11, 6, 6, 31, tzinfo=UTC))
    asyncio.run(go())


def test_a_stock_without_binance_contract_but_on_hyperliquid_uses_it(monkeypatch):
    monkeypatch.setitem(hyperliquid.KR_CONTRACTS, "123456", "xyz:TEST")
    est = _estimator(CLOSES)
    r = asyncio.run(est.estimate("123456.KS"))
    assert (r.method, r.contract, r.basis, r.multiple) == ("hyperliquid_perp_mark", "xyz:TEST", None, 1.0)
    assert r.contract_price_at_close == 147.0 and r.contract_price == 150.0
    assert r.estimate == 1020.0
    assert r.beta_samples is None and shared_estimate("123456.KS", r.to_dict() | {"market_state": "closed"}) is not None


def test_a_stock_on_neither_exchange_moves_by_the_index_times_its_beta():
    est = _estimator(CLOSES)
    r = asyncio.run(est.estimate("035720.KS"))
    assert r.method == "index_beta" and r.contract == "KODEX200USDT" and r.basis == "069500.KS"
    assert r.multiple == pytest.approx(1.5, abs=0.01) and r.beta_samples == 30 and r.beta_window.endswith("2026-11-06")
    assert r.contract_move_pct == pytest.approx(r.multiple * 2.0, abs=0.01)           # 50.00 -> 51.00 is +2%
    assert r.estimate == pytest.approx(10000 * (1 + r.multiple * 0.02), abs=0.5)
    assert r.change_pct == pytest.approx(r.contract_move_pct, abs=0.01)


def test_binance_contract_wins_over_hyperliquid_and_beta():
    r = asyncio.run(_estimator(CLOSES).estimate("005930.KS"))
    assert (r.method, r.contract) == ("binance_perp_mark", "SAMSUNGUSDT")


def test_a_failing_source_hands_over_to_the_next_one():
    est = _estimator(CLOSES, binance=FakeBinance(samsung_down=True))
    r = asyncio.run(est.estimate("005930.KS"))
    assert (r.method, r.contract) == ("hyperliquid_perp_mark", "xyz:SMSN")
    assert r.estimate == 222449.0


def test_hyperliquid_down_too_falls_back_to_the_index_beta_then_raises_the_first_failure():
    closes = CLOSES | {"005930.KS": BETA_STOCK}
    est = _estimator(closes, binance=FakeBinance(samsung_down=True), hl=FakeHyperliquid(down=True))
    r = asyncio.run(est.estimate("005930.KS"))
    assert r.method == "index_beta" and r.contract == "KODEX200USDT"
    with pytest.raises(RuntimeError, match="Binance"):          # every source down: the first one's failure
        asyncio.run(_estimator(CLOSES, binance=FakeBinance(samsung_down=True),
                               hl=FakeHyperliquid(down=True)).estimate("005930.KS"))


def test_no_contract_and_no_beta_is_no_estimate():
    closes = CLOSES | {"035720.KS": BETA_STOCK[-5:]}
    assert asyncio.run(_estimator(closes).estimate("035720.KS")) is None


def test_holiday_anchor_is_the_last_trading_day():
    holiday = datetime(2026, 11, 7, 3, 0, tzinfo=UTC)          # a closed Saturday reads Friday's close
    r = asyncio.run(_estimator(CLOSES, now=holiday).estimate("035720.KS"))
    assert r.last_close_date == "2026-11-06" and r.market_state == "closed"


def test_estimated_bars_come_from_hyperliquid_when_that_is_the_source(monkeypatch):
    monkeypatch.setitem(hyperliquid.KR_CONTRACTS, "123456", "xyz:TEST")
    out = asyncio.run(_estimator(CLOSES).candles("123456.KS", "5m"))
    assert out["method"] == "hyperliquid_perp_mark" and out["contract"] == "xyz:TEST"
    assert len(out["bars"]) == 3 and out["bars"][0]["estimated"] is True
    assert out["bars"][0]["close"] == 1020.0


def test_estimated_bars_by_index_beta_carry_the_sample_count():
    out = asyncio.run(_estimator(CLOSES, hl=FakeHyperliquid(listed=())).candles("035720.KS", "5m"))
    assert out["method"] == "index_beta" and out["beta_samples"] == 30


def test_resolve_stops_at_the_first_source_without_reading_the_later_ones():
    """#858 the quote board's change base (last_close -> resolve): a stock with its own Binance contract reads neither
    Hyperliquid's listing nor its beta's closes; one on Hyperliquid not its beta's - candidates() still lists all."""
    hl, read = FakeHyperliquid(), []

    def closes(ticker):
        read.append(ticker)
        return (CLOSES | {"005930.KS": BETA_STOCK})[ticker]

    est = _estimator({}, hl=hl)
    est._daily_closes = closes

    async def go():
        assert await est.resolve("005930.KS") == ("SAMSUNGUSDT", "binance_perp_mark", None, 1.0)
        assert hl.bodies == [] and read == []
        assert [m for _c, m, _b, _x in await est.candidates("005930.KS")] == [
            "binance_perp_mark", "hyperliquid_perp_mark", "index_beta", "index_beta"]
    asyncio.run(go())


def test_resolve_on_hyperliquid_skips_the_beta(monkeypatch):
    monkeypatch.setitem(hyperliquid.KR_CONTRACTS, "123456", "xyz:TEST")
    read = []
    est = _estimator(CLOSES)
    est._daily_closes = lambda t: read.append(t) or CLOSES[t]
    assert asyncio.run(est.resolve("123456.KS")) == ("xyz:TEST", "hyperliquid_perp_mark", None, 1.0)
    assert read == []


def test_a_board_of_stocks_reads_hyperliquid_listing_once():
    """#858 callers that queued on the listing's lock take the read ahead of them, not one read each."""
    hl = FakeHyperliquid()
    client = Hyperliquid(httpx.AsyncClient(base_url="https://hl.test", transport=httpx.MockTransport(hl)),
                         clock=lambda: 0.0)

    async def go():
        got = await asyncio.gather(*(client.listed(c) for c in ("xyz:SMSN", "xyz:KR200", "xyz:NOPE", "xyz:SMSN")))
        assert got == [True, True, False, True]
        assert [b["type"] for b in hl.bodies] == ["metaAndAssetCtxs"]
        assert await client.mark("xyz:SMSN", max_age=0.0) == 150.0      # the marks keep their own age
        assert len(hl.bodies) == 2
    asyncio.run(go())


class _PeriodYahoo:
    """#1318 yfinance as it answers: weekday daily bars over the asked ``period`` (``15d`` · ``6mo``) ending on
    Friday 2026-11-06 - the index moves by MOVES, the stock by 1.2x that."""
    def __init__(self):
        self.asked: list[tuple[str, str]] = []

    def __call__(self, ticker):
        outer = self

        class Ticker:
            def history(self, period, interval, auto_adjust):
                import pandas as pd
                outer.asked.append((ticker, period))
                assert interval == "1d"
                span = int(period[:-2]) * 31 if period.endswith("mo") else int(period[:-1])
                end = date(2026, 11, 6)
                days = [d for d in (end - timedelta(days=i) for i in range(span)) if d.weekday() < 5][::-1]
                moves = [MOVES[i % len(MOVES)] for i in range(len(days) - 1)]
                if ticker != "069500.KS":
                    moves = [1.2 * m for m in moves]
                closes = [c for _d, c in _series(moves, 400.0 if ticker == "069500.KS" else 25000.0)]
                return pd.DataFrame({"Close": closes},
                                    index=pd.DatetimeIndex([str(d) for d in days]).tz_localize("Asia/Seoul"))
        return Ticker()


def test_default_daily_closes_give_a_beta_from_the_longer_bars(monkeypatch):
    """#1318 the production path (no injected closes): the anchor's 15 days hold ~10 returns - no beta - so the
    beta reads its own 6 months, once a day; the anchor still reads 15 days."""
    import sys
    import types

    from desk import estimate

    yahoo = _PeriodYahoo()
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=yahoo))
    for cache in (estimate._CLOSES, estimate._CLOSES_FAILED, estimate._BETA_CLOSES, estimate._BETA_FAILED):
        cache.clear()
    try:
        short = estimate.yahoo_daily_closes("010950.KS"), estimate.yahoo_daily_closes("069500.KS")
        assert len(short[0]) < BETA_MIN_SAMPLES + 1 and index_beta(*short) is None      # the bug: 15 days only

        http = httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(FakeBinance()))
        hl = Hyperliquid(httpx.AsyncClient(base_url="https://hl.test", transport=httpx.MockTransport(
            FakeHyperliquid())), clock=lambda: 0.0)
        est = BinanceEstimator(http=http, now=lambda: SATURDAY, clock=lambda: 0.0, after_hours=None, hl=hl)
        r = asyncio.run(est.estimate("010950.KS"))
        assert r.method == "index_beta" and r.basis == "069500.KS"
        assert r.multiple == pytest.approx(1.2, abs=0.01) and r.beta_samples == estimate.BETA_WINDOW
        assert r.beta_window.endswith("~2026-11-06") and r.last_close_date == "2026-11-06"

        again = BinanceEstimator(http=http, now=lambda: SATURDAY, clock=lambda: 0.0, after_hours=None, hl=hl)
        asyncio.run(again.estimate("010950.KS"))                    # another estimator: the day's bars, no read
        long_reads = [t for t, p in yahoo.asked if p == estimate.BETA_PERIOD]
        assert sorted(long_reads) == ["010950.KS", "069500.KS"]
        assert {p for _t, p in yahoo.asked} == {"15d", estimate.BETA_PERIOD}
    finally:
        for cache in (estimate._CLOSES, estimate._CLOSES_FAILED, estimate._BETA_CLOSES, estimate._BETA_FAILED):
            cache.clear()


def test_beta_closes_leave_out_an_empty_read_and_a_bar_still_trading(monkeypatch):
    """#1318 an empty long read is not cached (asked again after the short backoff) and today's unfinished bar
    is no close."""
    import sys
    import types

    from desk import estimate

    yahoo = _PeriodYahoo()
    empty = types.SimpleNamespace(history=lambda **_k: __import__("pandas").DataFrame({"Close": []}))
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=lambda t: empty))
    estimate._BETA_CLOSES.clear()
    estimate._BETA_FAILED.clear()
    try:
        with pytest.raises(estimate.YahooEmpty):
            estimate.yahoo_beta_closes("010950.KS")
        monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=yahoo))
        with pytest.raises(estimate.YahooEmpty, match="again soon"):     # within the backoff: no read
            estimate.yahoo_beta_closes("010950.KS")
        assert yahoo.asked == []
        estimate._BETA_FAILED.clear()                                   # the backoff over
        friday_noon = datetime(2026, 11, 6, 3, 0, tzinfo=UTC)          # 12:00 KST, the session still open
        monkeypatch.setattr(estimate, "_wall", lambda: friday_noon)
        rows = estimate.yahoo_beta_closes("010950.KS")
        assert rows[-1][0] == date(2026, 11, 5) and len(rows) > estimate.BETA_WINDOW
    finally:
        estimate._BETA_CLOSES.clear()
        estimate._BETA_FAILED.clear()


def test_a_failed_index_read_gives_no_beta_and_is_asked_again(monkeypatch):
    """#1318 the stock's long bars came, the index's did not: no beta this time, none remembered for the day."""
    from desk import estimate

    def long_closes(ticker):
        if ticker == "069500.KS":
            raise estimate.YahooEmpty("throttled")
        return BETA_STOCK

    est = _estimator(CLOSES)
    est._beta_closes = long_closes
    assert asyncio.run(est._beta("035720.KS")) is None and "035720.KS" not in est._betas
    est._beta_closes = lambda t: CLOSES[t]
    assert asyncio.run(est._beta("035720.KS"))[1] == 30
