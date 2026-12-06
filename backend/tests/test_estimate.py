import asyncio
import threading
import time
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from desk.api import create_app
from desk.auth import Auth
from desk.db import make_engine
from desk.estimate import BinanceEstimator
from desk.runner import make_fake_runner
from desk.settings import Settings
from desk.ttl_cache import TTLCache
from tests.test_api import OWNER, PASSWORD

SATURDAY_KST_10AM = datetime(2026, 11, 7, 1, 0, tzinfo=UTC)
WEDNESDAY_KST_10AM = datetime(2026, 11, 4, 1, 0, tzinfo=UTC)

CLOSES = {
    "005930.KS": [(date(2026, 11, 5), 215000.0), (date(2026, 11, 6), 218000.0)],
    "NVDA": [(date(2026, 11, 5), 200.0), (date(2026, 11, 6), 204.2)],
    "BRK-B": [(date(2026, 11, 6), 480.0)],
}
EXCHANGE_INFO = {"symbols": [
    {"symbol": "NVDAUSDT", "baseAsset": "NVDA", "quoteAsset": "USDT", "status": "TRADING",
     "contractType": "TRADIFI_PERPETUAL", "underlyingType": "EQUITY"},
    {"symbol": "BRKBUSDT", "baseAsset": "BRKB", "quoteAsset": "USDT", "status": "TRADING",
     "contractType": "TRADIFI_PERPETUAL", "underlyingType": "EQUITY"},
    {"symbol": "BTCUSDT", "baseAsset": "BTC", "quoteAsset": "USDT", "status": "TRADING",
     "contractType": "PERPETUAL", "underlyingType": "COIN"},
]}
# Contract price at each anchor close (the 1m bar that ends there) and now.
ANCHOR = {("SAMSUNGUSDT", "2026-11-06T06:29:00+00:00"): "164.00",
          ("SAMSUNGUSDT", "2026-11-04T06:29:00+00:00"): "164.00",
          ("SAMSUNGUSDT", "2026-11-19T07:29:00+00:00"): "164.00",
          ("NVDAUSDT", "2026-11-27T17:59:00+00:00"): "205.00",
          ("SAMSUNGUSDT", "2026-11-03T06:29:00+00:00"): "160.00",
          ("NVDAUSDT", "2026-11-06T20:59:00+00:00"): "205.00",
          ("BRKBUSDT", "2026-11-06T20:59:00+00:00"): "481.00",
          ("SAMSUNGUSDT", "2026-11-06T10:59:00+00:00"): "166.00"}      # 20:00 KST, the NXT close (#204)
MARK = {"SAMSUNGUSDT": "167.28", "NVDAUSDT": "209.10", "BRKBUSDT": "481.00"}


class FakeBinance:
    def __init__(self, missing_anchor=False):
        self.calls = []
        self.missing_anchor = missing_anchor

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, params = request.url.path, request.url.params
        self.calls.append(path)
        if path == "/fapi/v1/exchangeInfo":
            return httpx.Response(200, json=EXCHANGE_INFO)
        if path == "/fapi/v1/markPriceKlines":
            assert params["interval"] == "1m" and params["limit"] == "1"
            start = int(params["startTime"])
            key = (params["symbol"], datetime.fromtimestamp(start / 1000, UTC).isoformat())
            if self.missing_anchor or key not in ANCHOR:
                return httpx.Response(200, json=[])
            price = ANCHOR[key]
            return httpx.Response(200, json=[[start, price, price, price, price, "10"]])
        if path == "/fapi/v1/premiumIndex":   # no symbol: every contract's mark in one list
            return httpx.Response(200, json=[{"symbol": k, "markPrice": v} for k, v in MARK.items()])
        return httpx.Response(404)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def _estimator(now, closes=CLOSES, binance=None, clock=None, after_hours=None):
    binance = binance or FakeBinance()
    http = httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(binance))
    return BinanceEstimator(http=http, daily_closes=lambda t: closes[t], now=lambda: now,
                            clock=clock or Clock(), after_hours=after_hours), binance


def test_saturday_samsung_moves_fridays_close_by_the_contract():
    est, _ = _estimator(SATURDAY_KST_10AM)
    result = asyncio.run(est.estimate("005930.KS"))
    assert result.contract == "SAMSUNGUSDT"
    assert result.last_close == 218000.0 and result.last_close_date == "2026-11-06"
    assert result.close_at == "2026-11-06T06:30:00+00:00"          # 15:30 KST
    assert result.contract_price_at_close == 164.0 and result.contract_price == 167.28
    assert result.estimate == 222360.0 and result.change_pct == 2.0
    assert result.market_state == "closed"


def test_us_anchor_is_the_new_york_close_after_daylight_saving_ends():
    est, _ = _estimator(SATURDAY_KST_10AM)
    result = asyncio.run(est.estimate("nvda"))
    assert result.close_at == "2026-11-06T21:00:00+00:00"          # 16:00 EST
    assert result.estimate == 208.28                                # 204.2 x 209.10 / 205
    assert result.change_pct == 2.0


def test_during_the_session_the_anchor_is_the_previous_day_and_the_market_is_open():
    closes = {"005930.KS": [(date(2026, 11, 3), 210000.0), (date(2026, 11, 4), 999999.0)]}
    est, _ = _estimator(WEDNESDAY_KST_10AM, closes)
    result = asyncio.run(est.estimate("005930.KS"))
    assert result.last_close_date == "2026-11-03" and result.market_state == "open"
    assert result.contract_price_at_close == 160.0


def test_a_weekday_holiday_has_no_bar_today_and_reads_closed():
    closes = {"005930.KS": [(date(2026, 11, 3), 210000.0)]}
    est, _ = _estimator(WEDNESDAY_KST_10AM, closes)
    assert asyncio.run(est.estimate("005930.KS")).market_state == "closed"


def test_contracts_cover_us_by_base_asset_and_korea_by_table():
    est, _ = _estimator(SATURDAY_KST_10AM)
    assert asyncio.run(est.contract_for("BRK-B")) == "BRKBUSDT"
    assert asyncio.run(est.contract_for("000660.KS")) == "SKHYNIXUSDT"
    assert asyncio.run(est.contract_for("BTC")) is None              # a coin, not a stock contract
    assert asyncio.run(est.contract_for("AAPL")) is None
    assert asyncio.run(est.estimate("247540.KQ")) is None


def test_estimates_are_cached_and_the_contract_list_is_read_once():
    clock = Clock()
    est, binance = _estimator(SATURDAY_KST_10AM, clock=clock)
    asyncio.run(est.estimate("NVDA"))
    asyncio.run(est.estimate("NVDA"))
    assert binance.calls.count("/fapi/v1/premiumIndex") == 1
    clock.t += 16
    asyncio.run(est.estimate("NVDA"))
    asyncio.run(est.estimate("BRK-B"))
    assert binance.calls.count("/fapi/v1/premiumIndex") == 2   # BRK-B shares the marks NVDA just read (#123)
    assert binance.calls.count("/fapi/v1/exchangeInfo") == 1
    assert binance.calls.count("/fapi/v1/markPriceKlines") == 2                # one anchor per contract and close


def test_no_bar_at_the_anchor_close_is_an_error_not_a_guess():
    est, _ = _estimator(SATURDAY_KST_10AM, binance=FakeBinance(missing_anchor=True))
    with pytest.raises(ValueError):
        asyncio.run(est.estimate("005930.KS"))


def _client(db_url, estimator):
    settings = Settings(database_url=db_url, fake_runs=True, fake_delay=0)
    client = TestClient(create_app(settings, runner=make_fake_runner(0), estimator=estimator),
                        base_url="https://testserver")
    engine = make_engine(db_url)
    Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(OWNER, PASSWORD)
    engine.dispose()
    return client


def test_estimate_endpoint(db_url):
    est, _ = _estimator(SATURDAY_KST_10AM)
    with _client(db_url, est) as client:
        assert client.get("/api/estimate?ticker=NVDA").status_code == 401
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        body = client.get("/api/estimate?ticker=005930.ks").json()
        assert body["supported"] is True and body["estimate"] == 222360.0
        assert body["method"] == "binance_perp_mark" and body["fetched_at"] and body["close_at"]
        assert client.get("/api/estimate?ticker=AAPL").json() == {"ticker": "AAPL", "supported": False}
        assert client.get("/api/estimate?ticker=NV%20DA").status_code == 422


def test_estimate_endpoint_is_503_when_the_anchor_is_missing(db_url):
    est, _ = _estimator(SATURDAY_KST_10AM, binance=FakeBinance(missing_anchor=True))
    with _client(db_url, est) as client:
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        assert client.get("/api/estimate?ticker=005930.KS").status_code == 503


def test_nan_close_rows_are_not_bars():
    closes = {"005930.KS": [(date(2026, 11, 5), 215000.0), (date(2026, 11, 6), float("nan"))]}
    est, _ = _estimator(SATURDAY_KST_10AM, closes, binance=FakeBinance())
    with pytest.raises(ValueError):            # 11-05 has no anchor in the fake: proves 11-06 was skipped
        asyncio.run(est.estimate("005930.KS"))
    ANCHOR[("SAMSUNGUSDT", "2026-11-05T06:29:00+00:00")] = "160.00"
    try:
        est, _ = _estimator(SATURDAY_KST_10AM, closes)
        result = asyncio.run(est.estimate("005930.KS"))
        assert result.last_close_date == "2026-11-05" and result.last_close == 215000.0
    finally:
        del ANCHOR[("SAMSUNGUSDT", "2026-11-05T06:29:00+00:00")]


def test_right_after_todays_close_the_anchor_is_today_and_the_market_is_closed():
    closes = {"005930.KS": [(date(2026, 11, 3), 210000.0), (date(2026, 11, 4), 218000.0)]}
    est, _ = _estimator(datetime(2026, 11, 4, 6, 45, tzinfo=UTC), closes)     # 15:45 KST
    result = asyncio.run(est.estimate("005930.KS"))
    assert result.last_close_date == "2026-11-04" and result.market_state == "closed"


def test_us_half_day_anchors_on_the_1pm_close():
    closes = {"NVDA": [(date(2026, 11, 27), 204.2)]}
    est, _ = _estimator(datetime(2026, 11, 28, 15, 0, tzinfo=UTC), closes)
    result = asyncio.run(est.estimate("NVDA"))
    assert result.close_at == "2026-11-27T18:00:00+00:00"          # 13:00 EST


def test_csat_day_opens_and_closes_an_hour_late():
    closes = {"005930.KS": [(date(2026, 11, 18), 210000.0), (date(2026, 11, 19), 218000.0)]}
    during = datetime(2026, 11, 19, 6, 45, tzinfo=UTC)                          # 15:45 KST, still trading
    ANCHOR[("SAMSUNGUSDT", "2026-11-18T06:29:00+00:00")] = "160.00"
    try:
        est, _ = _estimator(during, closes)
        result = asyncio.run(est.estimate("005930.KS"))
        assert result.market_state == "open" and result.last_close_date == "2026-11-18"
    finally:
        del ANCHOR[("SAMSUNGUSDT", "2026-11-18T06:29:00+00:00")]
    est, _ = _estimator(datetime(2026, 11, 19, 8, 0, tzinfo=UTC), closes)       # 17:00 KST
    result = asyncio.run(est.estimate("005930.KS"))
    assert result.close_at == "2026-11-19T07:30:00+00:00" and result.market_state == "closed"


def test_a_failure_is_remembered_for_the_cache_window():
    clock = Clock()
    binance = FakeBinance(missing_anchor=True)
    est, _ = _estimator(SATURDAY_KST_10AM, binance=binance, clock=clock)
    for _ in range(3):
        with pytest.raises(ValueError):
            asyncio.run(est.estimate("005930.KS"))
    assert binance.calls.count("/fapi/v1/markPriceKlines") == 1
    clock.t += 16
    with pytest.raises(ValueError):
        asyncio.run(est.estimate("005930.KS"))
    assert binance.calls.count("/fapi/v1/markPriceKlines") == 2


# --- #123: commodities, proxies, leveraged ETFs, estimated bars, the board ---

WIDE_INFO = {"symbols": EXCHANGE_INFO["symbols"] + [
    {"symbol": f"{b}USDT", "baseAsset": b, "quoteAsset": "USDT", "status": "TRADING",
     "contractType": "TRADIFI_PERPETUAL", "underlyingType": "EQUITY"} for b in ("QQQ", "SMH", "SOXL")]}
FRI_US_CLOSE = "2026-11-06T20:59:00+00:00"   # 16:00 New York (EST)
FRI_CME_CLOSE = "2026-11-06T21:59:00+00:00"  # 17:00 New York
WIDE_CLOSES = {**CLOSES, "CL=F": [(date(2026, 11, 6), 60.0)], "^NDX": [(date(2026, 11, 6), 21000.0)],
               "SOXS": [(date(2026, 11, 6), 10.0)], "SOXL": [(date(2026, 11, 6), 40.0)]}
WIDE_ANCHOR = {("CLUSDT", FRI_CME_CLOSE): "61.00", ("QQQUSDT", FRI_US_CLOSE): "500.00",
               ("SMHUSDT", FRI_US_CLOSE): "250.00", ("SOXLUSDT", FRI_US_CLOSE): "40.00"}
WIDE_MARK = {"CLUSDT": "62.22", "QQQUSDT": "505.00", "SMHUSDT": "255.00", "SOXLUSDT": "42.00"}


class WideBinance(FakeBinance):
    def __call__(self, request):
        path, params = request.url.path, request.url.params
        if path == "/fapi/v1/exchangeInfo":
            return httpx.Response(200, json=WIDE_INFO)
        if path == "/fapi/v1/markPriceKlines":
            start = int(params["startTime"])
            if params["interval"] == "1m":
                key = (params["symbol"], datetime.fromtimestamp(start / 1000, UTC).isoformat())
                if key in WIDE_ANCHOR:
                    p = WIDE_ANCHOR[key]
                    return httpx.Response(200, json=[[start, p, p, p, p, "1"]])
                return super().__call__(request)
            step = {"5m": 300_000, "1h": 3_600_000}[params["interval"]]
            # four bars from the anchor: 250, 255 (high 260, low 245), 252.5, 255 on SMH
            prices = [("250", "250", "250", "250"), ("250", "260", "245", "255"),
                      ("255", "255", "252.5", "252.5"), ("252.5", "255", "252.5", "255")]
            return httpx.Response(200, json=[[start + i * step, *p, "0"] for i, p in enumerate(prices)])
        if path == "/fapi/v1/premiumIndex":
            return httpx.Response(200, json=[{"symbol": k, "markPrice": v} for k, v in {**MARK, **WIDE_MARK}.items()])
        return super().__call__(request)


def _wide(now=SATURDAY_KST_10AM):
    return _estimator(now, closes=WIDE_CLOSES, binance=WideBinance())[0]


def test_oil_follows_its_commodity_contract_from_the_cme_close():
    e = asyncio.run(_wide().estimate("CL=F"))
    assert e.contract == "CLUSDT" and e.close_at == "2026-11-06T22:00:00+00:00"
    assert e.estimate == 61.2 and e.change_pct == 2.0 and e.market_state == "closed"


def test_weekend_nasdaq_moves_the_index_with_its_etf():
    e = asyncio.run(_wide().estimate("^NDX"))
    assert (e.method, e.basis, e.contract) == ("proxy", "QQQ", "QQQUSDT")
    assert e.estimate == 21210.0 and e.change_pct == 1.0


def test_an_unlisted_inverse_etf_is_its_base_times_the_multiple():
    e = asyncio.run(_wide().estimate("SOXS"))   # SOXX has no contract: SMH stands in, x -3
    assert (e.method, e.basis, e.multiple, e.contract) == ("leveraged", "SOXX", -3.0, "SMHUSDT")
    assert e.change_pct == -6.0 and e.estimate == 9.4
    listed = asyncio.run(_wide().estimate("SOXL"))   # SOXL has its own contract
    assert listed.method == "binance_perp_mark" and listed.estimate == 42.0


def test_estimated_bars_scale_the_contract_and_merge_ten_minutes():
    est = _wide()
    five = asyncio.run(est.candles("SOXS", "5m"))
    assert five["method"] == "leveraged" and len(five["bars"]) == 4 and all(b["estimated"] for b in five["bars"])
    b = five["bars"][1]   # SMH 250 -> 260 / 245 is +4% / -2%: SOXS x -3 -> 8.8 / 10.6 (high and low swap)
    assert (b["open"], b["high"], b["low"], b["close"]) == (10.0, 10.6, 8.8, 9.4)
    ten = asyncio.run(est.candles("SOXS", "10m"))
    assert len(ten["bars"]) == 2 and ten["bars"][0]["open"] == 10.0 and ten["bars"][0]["close"] == 9.4
    with pytest.raises(ValueError):
        asyncio.run(est.candles("SOXS", "2m"))
    assert asyncio.run(est.candles("AAPL", "5m")) is None


class _CountedWide(WideBinance):
    """WideBinance that also counts its anchor marks and bar pages (its own branches skip FakeBinance's count)."""

    def __call__(self, request):
        if request.url.path == "/fapi/v1/markPriceKlines":
            self.calls.append("anchor" if request.url.params["interval"] == "1m" else "bars")
        elif request.url.path == "/fapi/v1/premiumIndex":
            self.calls.append("marks")
        return super().__call__(request)


def test_estimated_bars_asked_again_within_the_minute_are_the_cached_ones():
    """#858: since #628 the cache holds the value itself, and candles() read it as (stamp, value): every
    ask inside the cache window raised KeyError 0 (production: "estimated candles for NQ=F failed: 0")."""
    clock, binance = Clock(), _CountedWide()
    est, _ = _estimator(SATURDAY_KST_10AM, closes=WIDE_CLOSES, binance=binance, clock=clock)
    first = asyncio.run(est.candles("SOXS", "5m"))
    assert asyncio.run(est.candles("SOXS", "5m")) == first
    clock.t += 30                     # past the estimate's 15 s, inside the bars' CANDLES_TTL_SEC
    assert asyncio.run(est.candles("SOXS", "5m")) == first
    assert binance.calls.count("bars") == 1
    clock.t += 31
    assert asyncio.run(est.candles("SOXS", "5m")) == first
    assert binance.calls.count("bars") == 2
    assert asyncio.run(est.candles("AAPL", "5m")) is None      # no contract: asked again, still None
    assert asyncio.run(est.candles("AAPL", "5m")) is None


def test_estimated_bars_failure_is_kept_briefly_not_for_the_minute():
    clock, binance = Clock(), FakeBinance(missing_anchor=True)
    est, _ = _estimator(SATURDAY_KST_10AM, binance=binance, clock=clock)
    for _ in range(2):
        with pytest.raises(ValueError, match="no SAMSUNGUSDT mark"):
            asyncio.run(est.candles("005930.KS", "5m"))
    assert binance.calls.count("/fapi/v1/markPriceKlines") == 1
    clock.t += 16                     # #628: a failure is kept briefly (the estimate's window)
    with pytest.raises(ValueError):
        asyncio.run(est.candles("005930.KS", "5m"))
    assert binance.calls.count("/fapi/v1/markPriceKlines") == 2


def test_the_board_and_the_bars_asking_one_ticker_at_once_share_its_reads():
    """#858: five estimates and three bar asks of one ticker at once - one estimate, one set of bars, one
    anchor mark and one daily-closes read (each asker used to compute its own)."""
    closes_read = []

    def closes(t):
        closes_read.append(t)
        time.sleep(0.05)                   # a Yahoo read in a worker thread
        return WIDE_CLOSES[t]

    binance = _CountedWide()
    http = httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(binance))
    est = BinanceEstimator(http=http, daily_closes=closes, now=lambda: SATURDAY_KST_10AM, clock=Clock(),
                           after_hours=None)

    async def main():
        return await asyncio.gather(*(est.estimate("SOXL") for _ in range(5)),
                                    *(est.candles("SOXL", "5m") for _ in range(3)))

    got = asyncio.run(main())
    assert len({id(g) for g in got[:5]}) == 1 and len({id(g) for g in got[5:]}) == 1
    assert got[0].estimate == 42.0
    assert binance.calls.count("anchor") == 1 and binance.calls.count("bars") == 1
    assert closes_read == ["SOXL", "SOXL"]          # the estimate's and the bars' (injected source: no lock)


def test_daily_closes_asked_from_several_threads_at_once_read_yahoo_once(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from desk import estimate

    yahoo, clock = _FlakyYahoo(CLOSES["NVDA"]), Clock()
    yahoo.install(monkeypatch, clock)
    real = estimate._yahoo_rows

    def slow(ticker, session):
        time.sleep(0.05)
        return real(ticker, session)

    monkeypatch.setattr(estimate, "_yahoo_rows", slow)
    with ThreadPoolExecutor(6) as pool:
        got = list(pool.map(estimate.yahoo_daily_closes, ["NVDA"] * 6))
    assert got == [CLOSES["NVDA"]] * 6 and yahoo.calls == 1


def test_estimated_bars_asked_twice_through_the_api_are_200_both_times(db_url):
    est = _wide()
    with _client(db_url, est) as client:
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        first = client.get("/api/estimate/candles?ticker=SOXS&interval=5m")
        again = client.get("/api/estimate/candles?ticker=SOXS&interval=5m")
        assert first.status_code == again.status_code == 200 and again.json() == first.json()
        items = client.get("/api/batch/estimate-candles?tickers=SOXS,AAPL&interval=5m").json()["items"]
        assert items["SOXS"] == first.json() and items["AAPL"] == {"ticker": "AAPL", "supported": False}


def test_futures_hours():
    from desk.estimate import futures_open

    assert not futures_open(SATURDAY_KST_10AM)
    assert futures_open(datetime(2026, 11, 4, 15, 0, tzinfo=UTC))         # Wednesday 10:00 NY
    assert not futures_open(datetime(2026, 11, 4, 22, 30, tzinfo=UTC))    # the 17:00 break
    assert futures_open(datetime(2026, 11, 8, 23, 30, tzinfo=UTC))        # Sunday 18:30 NY


def test_board_endpoint_mixes_estimates_and_unavailable(db_url):
    est = _wide()
    with _client(db_url, est) as client:
        assert client.get("/api/estimates?tickers=NVDA").status_code == 401
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        body = client.get("/api/estimates?tickers=CL=F,soxs,AAPL,soxs").json()["items"]
        assert [r["ticker"] for r in body] == ["CL=F", "SOXS", "AAPL"]
        oil, soxs, aapl = body
        assert oil["state"] == "estimate" and oil["price"] == 61.2 and oil["source"]["contract"] == "CLUSDT"
        assert soxs["source"] == {"kind": "leveraged", "contract": "SMHUSDT", "basis": "SOXX", "multiple": -3.0}
        assert aapl["state"] == "unavailable" and aapl["price"] is None
        assert client.get("/api/estimates?tickers=" + ",".join(f"T{i}" for i in range(31))).status_code == 422
        bars = client.get("/api/estimate/candles?ticker=SOXS&interval=10m").json()
        assert len(bars["bars"]) == 2 and bars["close"] == 10.0
        assert client.get("/api/estimate/candles?ticker=SOXS&interval=3m").status_code == 422
        assert client.get("/api/estimate/candles?ticker=AAPL").json() == {"ticker": "AAPL", "supported": False}


def test_off_hours_board_pipelines_closes_and_anchors_with_one_permit(db_url, monkeypatch):
    from desk import api
    from desk.prices import Quote

    # The Friday after Thanksgiving closes at 13:00 New York, 18:00 UTC.
    day = date(2026, 11, 27)
    now = datetime(2026, 11, 27, 18, 30, tzinfo=UTC)
    other_close_ready = threading.Event()
    overlap = []
    close_reads = []
    binance = FakeBinance()

    def closes(ticker):
        close_reads.append(ticker)
        if ticker == "BRK-B":
            other_close_ready.set()
        return [(day, 204.2 if ticker == "NVDA" else 480.0)]

    async def transport(request):
        if request.url.path.endswith("markPriceKlines"):
            assert int(request.url.params["startTime"]) == int(now.replace(hour=17, minute=59).timestamp() * 1000)
            if request.url.params["symbol"] == "NVDAUSDT":
                overlap.append(await asyncio.to_thread(other_close_ready.wait, 2))
        return binance(request)

    async def post(_calendar, _ticker):
        return "post"

    async def unchanged_quote(self, ticker):
        return Quote(ticker, 204.2 if ticker == "NVDA" else 480.0, "USD", "toss", now.isoformat())

    monkeypatch.setattr(api, "BOARD_PARALLEL", 1)
    monkeypatch.setattr(api.sessions, "session", post)
    monkeypatch.setattr("desk.prices.PriceSource.quote", unchanged_quote)
    http = httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(transport))
    est = BinanceEstimator(http=http, daily_closes=closes, now=lambda: now, clock=Clock(), after_hours=None)
    with _client(db_url, est) as client:
        assert client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD}).status_code == 204
        response = client.get("/api/estimates?tickers=NVDA,BRK-B,AAPL")
        assert response.status_code == 200
        nvda, brk, unsupported = response.json()["items"]

    assert overlap == [True] and sorted(close_reads) == ["BRK-B", "NVDA"]
    assert (nvda["state"], nvda["price"], nvda["close_date"], nvda["session"]) == ("estimate", 208.28, str(day), "post")
    assert (brk["state"], brk["error"], unsupported["state"], unsupported["error"]) == (
        "unavailable", "ValueError", "unavailable", None)
    assert sorted(binance.calls) == sorted(["/fapi/v1/exchangeInfo", "/fapi/v1/premiumIndex"]
                                          + ["/fapi/v1/markPriceKlines"] * 2)


def test_off_hours_board_prefers_the_live_quote_if_the_estimator_sees_the_open(db_url, monkeypatch):
    from desk import api
    from desk.prices import Quote

    now = datetime(2026, 11, 9, 15, tzinfo=UTC)
    closes = {**CLOSES, "NVDA": [*CLOSES["NVDA"], (now.date(), 300.0)]}
    est, _ = _estimator(now, closes=closes)

    async def before_open(_calendar, _ticker):
        return "pre"

    async def quote(self, ticker):
        return Quote(ticker, 206.0, "USD", "toss", now.isoformat())

    monkeypatch.setattr(api.sessions, "session", before_open)
    monkeypatch.setattr("desk.prices.PriceSource.quote", quote)
    with _client(db_url, est) as client:
        assert client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD}).status_code == 204
        row, = client.get("/api/estimates?tickers=NVDA").json()["items"]
    assert (row["state"], row["session"], row["quote_source"], row["price"], row["close_date"]) == (
        "live", "regular", "toss", 206.0, "2026-11-06")


def test_yahoo_gaps_are_filled_from_the_hourly_bars(monkeypatch):
    import sys
    import types

    import pandas as pd

    from desk import estimate

    ny = "America/New_York"
    daily = pd.DataFrame({"Close": [200.0, float("nan")]},
                         index=pd.DatetimeIndex(["2026-11-04", "2026-11-05"]).tz_localize(ny))
    hourly = pd.DataFrame({"Close": [183.1, 181.57, 182.4]},
                          index=pd.DatetimeIndex(["2026-11-05 14:30", "2026-11-05 15:30", "2026-11-05 16:30"]).tz_localize(ny))

    class Ticker:
        def __init__(self, t):
            pass

        def history(self, period, interval, auto_adjust):
            return daily if interval == "1d" else hourly

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=Ticker))
    estimate._CLOSES.clear()
    rows = estimate.yahoo_daily_closes("NVDA")
    assert rows == [(date(2026, 11, 4), 200.0), (date(2026, 11, 5), 181.57)]   # the 15:30 bar, not the after-hours one
    estimate._CLOSES.clear()


def test_futures_closes_all_come_from_the_hourly_bar_before_17h(monkeypatch):
    import sys
    import types

    import pandas as pd

    from desk import estimate

    ny = "America/New_York"
    daily = pd.DataFrame({"Close": [88.0, 91.5]},   # Yahoo's settlement-ish daily closes
                         index=pd.DatetimeIndex(["2026-11-04", "2026-11-05"]).tz_localize(ny))
    hourly = pd.DataFrame({"Close": [88.12, 90.0, 91.2, 91.3]},
                          index=pd.DatetimeIndex(["2026-11-04 16:00", "2026-11-05 15:00", "2026-11-05 16:00",
                                                  "2026-11-05 18:00"]).tz_localize(ny))

    class Ticker:
        def __init__(self, t):
            pass

        def history(self, period, interval, auto_adjust):
            return daily if interval == "1d" else hourly

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=Ticker))
    estimate._CLOSES.clear()
    assert estimate.yahoo_daily_closes("CL=F") == [(date(2026, 11, 4), 88.12), (date(2026, 11, 5), 91.2)]
    estimate._CLOSES.clear()


class _FlakyYahoo:
    """#391: Yahoo's daily bars, or an empty frame (what yfinance gives when Yahoo throttles)."""

    def __init__(self, closes):
        import pandas as pd

        self.pd, self.calls, self.empty = pd, 0, False
        self.hourly = None
        self.set(closes)

    def set(self, closes):
        days = [d.isoformat() for d, _ in closes]
        self.frame = self.pd.DataFrame({"Close": [c for _, c in closes]},
                                       index=self.pd.DatetimeIndex(days).tz_localize("America/New_York"))

    def set_hourly(self, closes):
        self.hourly = self.pd.DataFrame({"Close": [c for _, c in closes]}, index=self.pd.DatetimeIndex(
            [at for at, _ in closes]).tz_localize("America/New_York"))

    def install(self, monkeypatch, clock, wall=SATURDAY_KST_10AM):
        import sys
        import types

        from desk import estimate

        yahoo = self

        class Ticker:
            def __init__(self, t):
                pass

            def history(self, period, interval, auto_adjust):
                yahoo.calls += 1
                if isinstance(yahoo.empty, Exception):
                    raise yahoo.empty
                if yahoo.empty == "raise":
                    raise RuntimeError("Yahoo down")
                if not yahoo.empty and interval == "60m" and yahoo.hourly is not None:
                    return yahoo.hourly
                return yahoo.pd.DataFrame({"Close": []}) if yahoo.empty else yahoo.frame

        monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=Ticker))
        monkeypatch.setattr(estimate, "_clock", clock)
        self.wall = wall
        monkeypatch.setattr(estimate, "_wall", lambda: yahoo.wall)
        monkeypatch.setattr(estimate, "_CLOSES", TTLCache(estimate.CLOSES_MAX, estimate.CLOSES_STALE_MAX_SEC, clock=clock))
        monkeypatch.setattr(estimate, "_CLOSES_FAILED", TTLCache(estimate.CLOSES_MAX, estimate.CLOSES_RETRY_SEC, clock=clock))


def test_an_empty_yahoo_answer_keeps_the_last_good_closes_and_the_board_keeps_its_estimate(monkeypatch):
    from desk import estimate

    yahoo, clock = _FlakyYahoo(CLOSES["NVDA"]), Clock()
    yahoo.install(monkeypatch, clock)
    est = BinanceEstimator(http=httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(FakeBinance())),
                           daily_closes=estimate.yahoo_daily_closes, now=lambda: SATURDAY_KST_10AM, clock=clock)
    first = asyncio.run(est.estimate("NVDA"))
    clock.t += estimate.CLOSES_TTL_SEC + 1          # the cache is old; Yahoo now answers empty
    yahoo.empty = True
    again = asyncio.run(est.estimate("NVDA"))
    assert again is not None and again.estimate == first.estimate and again.last_close == 204.2
    assert yahoo.calls == 2                           # with good rows to fall back on: no instant retry
    clock.t += 10                                      # inside the retry window: Yahoo is not asked
    assert estimate.yahoo_daily_closes("NVDA") == CLOSES["NVDA"] and yahoo.calls == 2
    clock.t += estimate.CLOSES_RETRY_SEC                # Yahoo is back with a new bar
    yahoo.empty = False
    yahoo.set(CLOSES["NVDA"] + [(date(2026, 11, 9), 210.0)])
    assert estimate.yahoo_daily_closes("NVDA")[-1] == (date(2026, 11, 9), 210.0) and yahoo.calls == 3


def test_an_empty_yahoo_answer_without_good_closes_retries_once_then_backs_off_briefly(monkeypatch):
    from desk import estimate

    yahoo, clock = _FlakyYahoo(CLOSES["NVDA"]), Clock()
    yahoo.install(monkeypatch, clock)
    yahoo.empty = True
    with pytest.raises(estimate.YahooEmpty):
        estimate.yahoo_daily_closes("NVDA")
    assert yahoo.calls == 2                           # one quick retry
    clock.t += 10
    with pytest.raises(estimate.YahooEmpty):
        estimate.yahoo_daily_closes("NVDA")
    assert yahoo.calls == 2                           # the 15 s board poll does not hammer Yahoo
    clock.t += estimate.CLOSES_RETRY_SEC               # 30 s, not the 5-minute cache window
    yahoo.empty = False
    assert estimate.yahoo_daily_closes("NVDA") == CLOSES["NVDA"]


@pytest.mark.parametrize("has_cached_closes", [True, False])
def test_yahoo_rows_without_usable_prices_follow_the_empty_response_policy(monkeypatch, has_cached_closes):
    from desk import estimate

    good = CLOSES["NVDA"]
    yahoo, clock = _FlakyYahoo(good), Clock()
    yahoo.install(monkeypatch, clock)
    if has_cached_closes:
        assert estimate.yahoo_daily_closes("NVDA") == good
        clock.t += estimate.CLOSES_TTL_SEC

    yahoo.set([(good[0][0], float("nan")), (good[-1][0], 0.0)])

    def assert_no_usable_refresh():
        if has_cached_closes:
            assert estimate.yahoo_daily_closes("NVDA") == good
        else:
            with pytest.raises(estimate.YahooEmpty):
                estimate.yahoo_daily_closes("NVDA")

    assert_no_usable_refresh()
    attempts = yahoo.calls
    assert attempts == (3 if has_cached_closes else 4)  # one hourly fallback per daily read
    yahoo.set([(good[0][0], good[0][1]), (good[-1][0], 210.0)])
    clock.t += estimate.CLOSES_RETRY_SEC - 1
    assert_no_usable_refresh()
    assert yahoo.calls == attempts
    clock.t += 1
    assert estimate.yahoo_daily_closes("NVDA")[-1] == (good[-1][0], 210.0)
    assert yahoo.calls == attempts + 1


def test_yahoo_backoff_starts_after_a_slow_failed_read(monkeypatch):
    from desk import estimate

    yahoo, clock = _FlakyYahoo(CLOSES["NVDA"]), Clock()
    yahoo.install(monkeypatch, clock)
    read_rows = estimate._yahoo_rows
    yahoo.empty = True

    def slow_read(ticker, session):
        clock.t += 20
        return read_rows(ticker, session)

    monkeypatch.setattr(estimate, "_yahoo_rows", slow_read)
    with pytest.raises(estimate.YahooEmpty):
        estimate.yahoo_daily_closes("NVDA")
    assert yahoo.calls == 2

    yahoo.empty = False
    clock.t += estimate.CLOSES_RETRY_SEC - 1
    with pytest.raises(estimate.YahooEmpty):
        estimate.yahoo_daily_closes("NVDA")
    assert yahoo.calls == 2
    clock.t += 1
    assert estimate.yahoo_daily_closes("NVDA") == CLOSES["NVDA"]


@pytest.mark.parametrize("hourly", [[], [("2026-11-06 14:30", 190.0), ("2026-11-06 16:00", 230.0)]],
                         ids=["missing-hourly", "only-early-and-after-hours"])
def test_a_partial_yahoo_refresh_preserves_the_latest_completed_close_until_recovery(monkeypatch, hourly):
    from desk import estimate

    good = CLOSES["NVDA"]
    yahoo, clock = _FlakyYahoo(good), Clock()
    yahoo.install(monkeypatch, clock)
    estimator = BinanceEstimator(http=httpx.AsyncClient(base_url="https://fapi.test",
                                 transport=httpx.MockTransport(FakeBinance())),
                                 daily_closes=estimate.yahoo_daily_closes, now=lambda: yahoo.wall, clock=clock)
    assert estimate.yahoo_daily_closes("NVDA") == good

    clock.t += estimate.CLOSES_TTL_SEC
    yahoo.set([good[0], (good[-1][0], float("nan"))])
    yahoo.set_hourly(hourly)
    assert estimate.yahoo_daily_closes("NVDA") == good
    held = asyncio.run(estimator.estimate("NVDA"))
    assert held is not None and (held.last_close, held.market_state) == (good[-1][1], "closed")
    assert yahoo.calls == 3  # one daily and one hourly refresh, with a cached close to fall back on

    yahoo.set_hourly([("2026-11-06 14:30", 190.0), ("2026-11-06 15:30", 210.0), ("2026-11-06 16:00", 230.0)])
    clock.t += estimate.CLOSES_RETRY_SEC - 1
    assert estimate.yahoo_daily_closes("NVDA") == good and yahoo.calls == 3
    clock.t += 1
    assert estimate.yahoo_daily_closes("NVDA") == [good[0], (good[-1][0], 210.0)]
    recovered = asyncio.run(estimator.estimate("NVDA"))
    assert recovered is not None and (recovered.last_close, recovered.market_state) == (210.0, "closed")
    assert yahoo.calls == 5


def test_a_cold_yahoo_read_keeps_older_valid_rows_without_inventing_a_close(monkeypatch):
    from desk import estimate

    good = CLOSES["NVDA"]
    yahoo, clock = _FlakyYahoo([good[0], (good[-1][0], 0.0)]), Clock()
    yahoo.install(monkeypatch, clock)
    yahoo.set_hourly([("2026-11-06 14:30", 190.0)])

    assert estimate.yahoo_daily_closes("NVDA") == good[:1]


def test_an_earlier_hourly_bar_only_counts_as_intraday_evidence_until_close(monkeypatch):
    from desk import estimate

    good = CLOSES["NVDA"]
    monday = date(2026, 11, 9)
    during_monday = datetime(2026, 11, 9, 20, tzinfo=UTC)  # 15:00 New York
    yahoo, clock = _FlakyYahoo([*good, (monday, float("nan"))]), Clock()
    yahoo.install(monkeypatch, clock, wall=during_monday)
    yahoo.set_hourly([("2026-11-09 13:30", 201.0)])
    estimator = BinanceEstimator(http=httpx.AsyncClient(base_url="https://fapi.test",
                                 transport=httpx.MockTransport(FakeBinance())),
                                 daily_closes=estimate.yahoo_daily_closes, now=lambda: yahoo.wall, clock=clock)

    assert estimate.yahoo_daily_closes("NVDA") == [*good, (monday, 201.0)]
    during = asyncio.run(estimator.estimate("NVDA"))
    assert during is not None and (during.market_state, during.last_close) == ("open", good[-1][1])

    yahoo.wall = during_monday + timedelta(hours=1, minutes=1)
    clock.t += estimate.CLOSES_TTL_SEC
    assert estimate.yahoo_daily_closes("NVDA") == good
    after = asyncio.run(estimator.estimate("NVDA"))
    assert after is not None and (after.market_state, after.last_close) == ("closed", good[-1][1])


def test_a_valid_intraday_daily_row_does_not_hide_an_earlier_missing_close(monkeypatch):
    from desk import estimate

    older, friday = CLOSES["NVDA"]
    monday = (date(2026, 11, 9), 206.5)
    yahoo, clock = _FlakyYahoo([older, (friday[0], float("nan")), monday]), Clock()
    yahoo.install(monkeypatch, clock, wall=datetime(2026, 11, 9, 20, tzinfo=UTC))
    yahoo.set_hourly([("2026-11-06 15:30", friday[1]), ("2026-11-09 13:30", 201.0)])

    assert estimate.yahoo_daily_closes("NVDA") == [older, friday, monday]


def test_a_cached_close_and_separate_intraday_evidence_survive_a_partial_refresh(monkeypatch):
    from desk import estimate

    good = CLOSES["NVDA"]
    monday = (date(2026, 11, 9), 206.5)
    yahoo, clock = _FlakyYahoo(good), Clock()
    yahoo.install(monkeypatch, clock)
    estimator = BinanceEstimator(http=httpx.AsyncClient(base_url="https://fapi.test",
                                 transport=httpx.MockTransport(FakeBinance())),
                                 daily_closes=estimate.yahoo_daily_closes, now=lambda: yahoo.wall, clock=clock)
    assert estimate.yahoo_daily_closes("NVDA") == good

    yahoo.set([good[0], (good[-1][0], float("nan")), monday])
    yahoo.set_hourly([])
    yahoo.wall = datetime(2026, 11, 9, 20, 59, 50, tzinfo=UTC)  # ten seconds before the close
    clock.t += estimate.CLOSES_TTL_SEC
    assert estimate.yahoo_daily_closes("NVDA") == [*good, monday]
    during = asyncio.run(estimator.estimate("NVDA"))
    assert during is not None and (during.market_state, during.last_close) == ("open", good[-1][1])
    assert yahoo.calls == 3

    yahoo.wall += timedelta(seconds=11)
    clock.t += 11
    assert estimate.yahoo_daily_closes("NVDA") == good  # still in backoff, but Monday's partial value has expired
    after = asyncio.run(estimator.estimate("NVDA"))
    assert after is not None and (after.market_state, after.last_close) == ("closed", good[-1][1])
    assert yahoo.calls == 3


def test_a_bar_still_trading_when_read_never_stands_in_as_its_close(monkeypatch):
    from desk import estimate

    friday_1557_ny = datetime(2026, 11, 6, 20, 57, tzinfo=UTC)
    yahoo, clock = _FlakyYahoo(CLOSES["NVDA"][:1] + [(date(2026, 11, 6), 203.0)]), Clock()  # Friday's bar, intraday
    yahoo.install(monkeypatch, clock, wall=friday_1557_ny)
    assert estimate.yahoo_daily_closes("NVDA")[-1] == (date(2026, 11, 6), 203.0)
    yahoo.wall, clock.t = friday_1557_ny + timedelta(minutes=3, seconds=30), 210.0   # just after the close
    yahoo.empty = "raise"                               # a failed read counts as an empty one
    assert estimate.yahoo_daily_closes("NVDA") == CLOSES["NVDA"][:1]   # Thursday only, not 203 as Friday's close
    clock.t += estimate.CLOSES_TTL_SEC                   # and the same after the cache window
    assert estimate.yahoo_daily_closes("NVDA") == CLOSES["NVDA"][:1]


def test_closes_older_than_the_stale_limit_do_not_stand_in(monkeypatch):
    from desk import estimate

    yahoo, clock = _FlakyYahoo(CLOSES["NVDA"]), Clock()
    yahoo.install(monkeypatch, clock)
    assert estimate.yahoo_daily_closes("NVDA") == CLOSES["NVDA"]
    clock.t += estimate.CLOSES_STALE_MAX_SEC + 1
    yahoo.empty = True
    with pytest.raises(estimate.YahooEmpty):
        estimate.yahoo_daily_closes("NVDA")


def test_long_closes_page_past_the_bar_limit_and_leverage_never_goes_negative(monkeypatch):
    from desk import estimate

    monkeypatch.setattr(estimate, "CANDLE_LIMIT", 3)

    class Paged(WideBinance):
        def __call__(self, request):
            params = request.url.params
            if request.url.path == "/fapi/v1/markPriceKlines" and params["interval"] == "5m":
                start = int(params["startTime"])
                n = 3 if start < 1_800_000_000_000 and not hasattr(self, "_paged") else 1
                self._paged = True
                return httpx.Response(200, json=[[start + i * 300_000, "250", "250", "100", "250", "0"] for i in range(n)])
            return super().__call__(request)

    est, _ = _estimator(SATURDAY_KST_10AM, closes=WIDE_CLOSES, binance=Paged())
    bars = asyncio.run(est.candles("SOXS", "5m"))["bars"]
    assert len(bars) == 4                                  # 3 + the second page's 1
    assert all(b["low"] > 0 for b in bars)


def test_a_leveraged_estimate_floors_above_zero(monkeypatch):
    monkeypatch.setitem(WIDE_MARK, "SMHUSDT", "400.00")    # SMH +60% -> SOXS x -3 = -180%
    e = asyncio.run(_wide().estimate("SOXS"))
    assert e.change_pct == -180.0 and e.estimate == 0.1     # 1% of the 10.0 close, never negative


def test_board_live_path_and_one_failure(db_url, monkeypatch):
    from desk import live
    from desk.prices import Quote

    est = _wide()
    real, asked = est.estimate, []

    async def flaky(t, **kwargs):
        asked.append(t)
        if t in ("NVDA", "BRK-B"):
            raise RuntimeError("Binance down")
        return await real(t, **kwargs)

    monkeypatch.setattr(est, "estimate", flaky)

    async def is_open(_cal, ticker, now=None):
        return ticker in ("NVDA", "SOXL", "BRK-B")

    monkeypatch.setattr(live, "is_open", is_open)
    with _client(db_url, est) as client:
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        from desk import api as api_mod  # noqa: F401 - the app holds its own PriceSource

        async def quote(self, t):
            if t in ("SOXL", "BRK-B"):
                raise ConnectionError("Toss down")
            return Quote(t, 190.0, "USD", "toss", "2026-11-07T01:00:00+00:00")

        monkeypatch.setattr("desk.prices.PriceSource.quote", quote)
        rows = {r["ticker"]: r for r in client.get("/api/estimates?tickers=NVDA,SOXS,SOXL,BRK-B").json()["items"]}
    # #858 in the session the board reads the last close and the quote - not the estimate (its Binance marks):
    # the estimate failing no longer costs the live row its change
    nvda = rows["NVDA"]
    assert (nvda["state"], nvda["price"], nvda["close"], nvda["session"]) == ("live", 190.0, 204.2, "regular")
    assert nvda["change_pct"] == round((190.0 / 204.2 - 1) * 100, 2) and "NVDA" not in asked
    assert rows["SOXS"]["state"] == "estimate"
    # no quote in the session: the estimate stands in, and without one the row says why
    assert (rows["SOXL"]["state"], rows["SOXL"]["price"]) == ("estimate", 42.0)
    assert (rows["BRK-B"]["state"], rows["BRK-B"]["error"]) == ("unavailable", "RuntimeError")


def test_in_the_session_the_board_never_asks_binance(db_url, monkeypatch):
    """#858: the live quote is the price and the daily close its base - the contract's marks and anchor are
    not read (they were, for every ticker on every poll)."""
    from desk import live
    from desk.prices import Quote

    binance = _CountedWide()
    est, _ = _estimator(SATURDAY_KST_10AM, closes=WIDE_CLOSES, binance=binance)

    async def is_open(_cal, ticker, now=None):
        return True

    async def quote(self, t):
        return Quote(t, 41.0, "USD", "toss", "2026-11-07T01:00:00+00:00")

    monkeypatch.setattr(live, "is_open", is_open)
    monkeypatch.setattr("desk.prices.PriceSource.quote", quote)
    with _client(db_url, est) as client:
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        soxl, aapl = client.get("/api/estimates?tickers=SOXL,AAPL").json()["items"]
    assert (soxl["state"], soxl["price"], soxl["close"], soxl["close_date"], soxl["change_pct"]) ==         ("live", 41.0, 40.0, "2026-11-06", 2.5)
    assert soxl["source"] == {"kind": "binance_perp_mark", "contract": "SOXLUSDT", "basis": None, "multiple": 1.0}
    assert (aapl["state"], aapl["close"], aapl["source"]) == ("live", None, None)        # no contract: as before
    assert "anchor" not in binance.calls and "marks" not in binance.calls


# --- #204: the NXT after-market trade is the anchor when there was one after the close -------------

NXT_FRIDAY_20H = (221000.0, datetime(2026, 11, 6, 11, 0, 0, tzinfo=UTC), False)   # 20:00 KST, NXT closed


def test_a_korean_estimate_moves_the_nxt_after_market_close_not_the_krx_close():
    est, _ = _estimator(SATURDAY_KST_10AM, after_hours=lambda code: NXT_FRIDAY_20H if code == "005930" else None)
    r = asyncio.run(est.estimate("005930.KS"))
    assert r.anchor_source == "nxt" and r.anchor_price == 221000.0 and r.anchor_at == "2026-11-06T11:00:00+00:00"
    assert r.estimate == round(221000 * 167.28 / 166.0)                  # only the contract's move since 20:00
    assert r.contract_move_pct == round((167.28 / 166.0 - 1) * 100, 2)
    assert r.change_pct == round((r.estimate / 218000 - 1) * 100, 2)      # still against the KRX close
    assert r.last_close == 218000.0 and r.contract_price_at_close == 164.0


def test_no_nxt_trade_or_an_old_one_keeps_the_krx_close():
    for source in (lambda code: None,
                   lambda code: (219000.0, datetime(2026, 11, 5, 11, 0, tzinfo=UTC))):   # Thursday's: before the close
        est, _ = _estimator(SATURDAY_KST_10AM, after_hours=source)
        r = asyncio.run(est.estimate("005930.KS"))
        assert r.anchor_source == "close" and r.estimate == 222360.0 and r.change_pct == 2.0
        assert r.contract_move_pct == 2.0


def test_us_tickers_never_ask_for_an_nxt_trade():
    asked = []
    est, _ = _estimator(datetime(2026, 11, 7, 15, 0, tzinfo=UTC), after_hours=lambda code: asked.append(code))
    r = asyncio.run(est.estimate("NVDA"))
    assert r.anchor_source == "close" and asked == []


def test_naver_after_market_quote_is_read_and_anything_else_is_none(monkeypatch):
    from desk import estimate as mod

    def reply(body):
        return lambda url, **kw: httpx.Response(200, json=body, request=httpx.Request("GET", url))
    monkeypatch.setattr(mod.httpx, "get", reply({"overMarketPriceInfo": {
        "tradingSessionType": "AFTER_MARKET", "overPrice": "193,400", "localTradedAt": "2026-11-06T20:00:00+09:00"}}))
    assert mod.naver_after_hours("005930") == (193400.0, datetime(2026, 11, 6, 11, 0, tzinfo=UTC), False)
    monkeypatch.setattr(mod.httpx, "get", reply({"overMarketPriceInfo": {
        "tradingSessionType": "PRE_MARKET", "overMarketStatus": "OPEN", "overPrice": "190,000",
        "localTradedAt": "2026-11-09T08:10:00+09:00"}}))
    assert mod.naver_after_hours("005930") == (190000.0, datetime(2026, 11, 8, 23, 10, tzinfo=UTC), True)
    monkeypatch.setattr(mod.httpx, "get", reply({"overMarketPriceInfo": {"tradingSessionType": "REGULAR",
                                                                        "overPrice": "190,000"}}))
    assert mod.naver_after_hours("005930") is None
    monkeypatch.setattr(mod.httpx, "get", reply({}))
    assert mod.naver_after_hours("005930") is None

    def boom(url, **kw):
        raise httpx.ConnectError("down")
    monkeypatch.setattr(mod.httpx, "get", boom)
    assert mod.naver_after_hours("005930") is None


def test_estimated_bars_after_the_nxt_trade_move_from_its_price():
    close_ms = int(datetime(2026, 11, 6, 6, 30, tzinfo=UTC).timestamp() * 1000)
    nxt_ms = int(NXT_FRIDAY_20H[1].timestamp() * 1000)

    def binance(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        if request.url.path == "/fapi/v1/markPriceKlines" and params["interval"] == "1m":
            start = int(params["startTime"])
            price = {close_ms - 60_000: "164.00", nxt_ms - 60_000: "166.00"}.get(start)
            return httpx.Response(200, json=[[start, price, price, price, price, "1"]] if price else [])
        if request.url.path == "/fapi/v1/markPriceKlines":          # the 5-minute bars: one before, one after 20:00
            return httpx.Response(200, json=[[nxt_ms - 300_000, "165.0", "165.0", "165.0", "165.0", "1"],
                                             [nxt_ms, "167.0", "167.0", "167.0", "167.0", "1"]])
        return httpx.Response(404)

    est, _ = _estimator(SATURDAY_KST_10AM, binance=binance, after_hours=lambda code: NXT_FRIDAY_20H)
    got = asyncio.run(est.candles("005930.KS", "5m"))
    before, after = got["bars"]
    assert before["close"] == round(218000 * 165 / 164)               # still from the KRX close
    assert after["close"] == round(221000 * 167 / 166)                # from the NXT trade
    assert got["anchor_source"] == "nxt" and got["anchor_price"] == 221000.0


# --- #209: while NXT trades, its last trade is the price; after 20:00 the estimate takes over -------

def test_while_nxt_trades_the_price_is_its_last_trade_not_an_estimate():
    friday_17h = datetime(2026, 11, 6, 8, 0, tzinfo=UTC)                  # 17:00 KST, NXT after-market open
    trade = (220000.0, datetime(2026, 11, 6, 7, 59, 30, tzinfo=UTC), True)
    ANCHOR[("SAMSUNGUSDT", "2026-11-06T07:58:00+00:00")] = "165.00"
    try:
        est, _ = _estimator(friday_17h, after_hours=lambda code: trade)
        r = asyncio.run(est.estimate("005930.KS"))
    finally:
        del ANCHOR[("SAMSUNGUSDT", "2026-11-06T07:58:00+00:00")]
    assert r.market_state == "nxt" and r.estimate == 220000.0 and r.anchor_source == "nxt"
    assert r.change_pct == round((220000 / 218000 - 1) * 100, 2)


def test_after_20h_the_estimate_moves_the_nxt_close_and_the_state_is_closed():
    est, _ = _estimator(SATURDAY_KST_10AM, after_hours=lambda code: NXT_FRIDAY_20H)
    r = asyncio.run(est.estimate("005930.KS"))
    assert r.market_state == "closed" and r.estimate == round(221000 * 167.28 / 166.0)


def test_the_board_shows_an_open_nxt_trade_as_a_live_price(db_url):
    friday_17h = datetime(2026, 11, 6, 8, 0, tzinfo=UTC)
    ANCHOR[("SAMSUNGUSDT", "2026-11-06T07:58:00+00:00")] = "165.00"
    try:
        est, _ = _estimator(friday_17h, after_hours=lambda code: (
            220000.0, datetime(2026, 11, 6, 7, 59, 30, tzinfo=UTC), True))
        with _client(db_url, est) as client:
            client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
            row = client.get("/api/estimates?tickers=005930.KS").json()["items"][0]
    finally:
        del ANCHOR[("SAMSUNGUSDT", "2026-11-06T07:58:00+00:00")]
    assert row["state"] == "live" and row["quote_source"] == "nxt" and row["price"] == 220000.0
    # #1001 change_pct keeps its meaning (against the last regular close - today's, here) and the day's parts
    # come beside it: Thursday 215000 -> Friday 218000 (regular) -> NXT 220000
    assert row["change_pct"] == round((220000 / 218000 - 1) * 100, 2)
    split = row["change_split"]
    assert split["regular"] == {"pct": 1.4, "base": 215000.0, "base_date": "2026-11-05"}
    assert (split["extended"]["pct"], split["extended"]["base"], split["extended"]["source"]) == (0.92, 218000.0, "nxt")
    assert split["total"] == {"pct": 2.33, "base": 215000.0, "base_date": "2026-11-05"}


def test_the_board_leaves_us_rows_and_the_weekend_estimate_without_a_split(db_url):
    """#1001 only a KRX stock's row on the day of its close gets the parts: a US row never, Saturday's
    estimate of Friday's close neither (its change is the whole move since that close)."""
    est, _ = _estimator(SATURDAY_KST_10AM, after_hours=lambda code: NXT_FRIDAY_20H)
    with _client(db_url, est) as client:
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        rows = client.get("/api/estimates?tickers=005930.KS,SOXL").json()["items"]
    assert all("change_split" not in r for r in rows)


# --- #238: US pre / after market and the overnight session are real trades on KIS ----------------

class _FakeKis:
    """The KIS stream as the board sees it (#238/#257): trades by ticker with their age."""

    def __init__(self):
        self.connected = True
        self.trades: dict = {}            # ticker -> (price, age seconds)
        self.subs: set = set()
        self.on_want = None               # called with the ticker on its first want (a trade arriving)

    def want(self, ticker):
        if ticker not in self.subs:
            self.subs.add(ticker)
            if self.on_want:
                self.on_want(ticker)

    def subscribed(self, ticker):
        return ticker in self.subs

    def latest(self, ticker, max_age=60.0):
        from desk.broker.kis_stream import Tick
        hit = self.trades.get(ticker)
        if not hit or ticker not in self.subs or hit[1] > max_age:
            return None
        return Tick(hit[0], None, "2026-11-09T07:49:00+00:00")

    async def run(self):
        import asyncio
        await asyncio.Event().wait()

    async def aclose(self):
        pass

    def status(self):
        return {}


def test_off_hours_us_trades_from_kis_are_live_and_without_one_the_estimate_stays(db_url, monkeypatch):
    import threading

    from desk import live
    from desk.broker import kis_stream

    est = _wide()

    async def closed(_cal, ticker, now=None):
        return False

    monkeypatch.setattr(live, "is_open", closed)
    monkeypatch.setattr(kis_stream, "us_session", lambda now=None: "overnight")
    fake = _FakeKis()
    monkeypatch.setattr(kis_stream, "make", lambda _settings, _tokens: fake)
    # #257: the first trade of a new subscription arrives a moment after the board asks for it
    fake.on_want = lambda t: threading.Timer(0.3, lambda: fake.trades.setdefault(t, (12.0, 0))).start()         if t == "SOXS" else None
    with _client(db_url, est) as client:
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        rows = {r["ticker"]: r for r in client.get("/api/estimates?tickers=SOXS,CL=F").json()["items"]}
        soxs = rows["SOXS"]
        assert (soxs["state"], soxs["price"], soxs["quote_source"], soxs["session"]) == ("live", 12.0, "kis", "overnight")
        assert soxs["change_pct"] == round((12.0 / 10.0 - 1) * 100, 2)
        assert rows["CL=F"]["state"] == "estimate"            # not a US stock: no KIS stream
        fake.trades["SOXS"] = (12.5, 300)                     # a thin ETF: last trade 5 minutes ago
        assert client.get("/api/estimates?tickers=SOXS").json()["items"][0]["price"] == 12.5
        fake.trades["SOXS"] = (12.5, 900)                     # 15 minutes: the estimate again
        assert client.get("/api/estimates?tickers=SOXS").json()["items"][0]["state"] == "estimate"
        monkeypatch.setattr(kis_stream, "us_session", lambda now=None: None)      # weekend
        fake.trades["SOXS"] = (12.5, 0)
        assert client.get("/api/estimates?tickers=SOXS").json()["items"][0]["state"] == "estimate"


def test_a_quiet_subscription_does_not_hold_the_board(db_url, monkeypatch):
    import time

    from desk import live
    from desk.broker import kis_stream

    async def closed(_cal, ticker, now=None):
        return False

    monkeypatch.setattr(live, "is_open", closed)
    monkeypatch.setattr(kis_stream, "us_session", lambda now=None: "overnight")
    fake = _FakeKis()
    fake.subs.add("SOXS")                                     # subscribed already, no trade lately
    monkeypatch.setattr(kis_stream, "make", lambda _settings, _tokens: fake)
    with _client(db_url, _wide()) as client:
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        started = time.monotonic()
        row = client.get("/api/estimates?tickers=SOXS").json()["items"][0]
        assert row["state"] == "estimate" and time.monotonic() - started < 1.5


def test_a_ticker_that_never_subscribes_is_waited_for_once_not_every_poll(db_url, monkeypatch):
    """#257 review: a stream that is down (or a refused ticker) must not slow every board poll."""
    import time

    from desk import api as api_mod
    from desk import live
    from desk.broker import kis_stream

    monkeypatch.setattr(api_mod, "FIRST_TICK_WAIT_SEC", 2.0)   # #643 shortened it; the once-only rule is the point

    async def closed(_cal, ticker, now=None):
        return False

    monkeypatch.setattr(live, "is_open", closed)
    monkeypatch.setattr(kis_stream, "us_session", lambda now=None: "overnight")
    fake = _FakeKis()
    fake.connected = False
    fake.subscribed = lambda t: False                        # never gets on the socket
    monkeypatch.setattr(kis_stream, "make", lambda _settings, _tokens: fake)
    with _client(db_url, _wide()) as client:
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        started = time.monotonic()
        assert client.get("/api/estimates?tickers=SOXS").json()["items"][0]["state"] == "estimate"
        first = time.monotonic() - started
        started = time.monotonic()
        assert client.get("/api/estimates?tickers=SOXS").json()["items"][0]["state"] == "estimate"
        again = time.monotonic() - started
    assert first >= 1.5 and again < 1.0


def test_the_board_is_warmed_ahead_and_a_ticker_without_a_contract_is_left_alone(monkeypatch):
    """#536: the prewarm loop reads a board ticker's closes again before they expire; a page keeps the cache."""
    from desk import estimate

    yahoo, clock = _FlakyYahoo(CLOSES["NVDA"]), Clock()
    yahoo.install(monkeypatch, clock)
    est = BinanceEstimator(http=httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(FakeBinance())),
                           daily_closes=estimate.yahoo_daily_closes, now=lambda: SATURDAY_KST_10AM, clock=clock)

    def warm(names, ahead):
        return asyncio.run(est.warm(names, ahead=ahead, open_only=False))

    assert warm(["NVDA", "NOCONTRACT"], estimate.CLOSES_TTL_SEC) == 1
    assert yahoo.calls == 1                              # the ticker without a contract is not read
    clock.t += 100
    assert asyncio.run(est.estimate("NVDA")) is not None and yahoo.calls == 1    # a page: still in date
    assert warm(["NVDA"], 0) == 1 and yahoo.calls == 1    # nothing about to expire
    assert warm(["NVDA"], estimate.CLOSES_TTL_SEC - 50) == 1 and yahoo.calls == 2
    yahoo.empty = "raise"                                # a failure warms nothing and raises nothing
    clock.t += estimate.CLOSES_TTL_SEC
    assert isinstance(warm(["NVDA"], estimate.CLOSES_TTL_SEC), int)


def test_a_closed_market_is_never_warmed_and_an_open_one_once_a_pass(monkeypatch):
    """#536 review: Saturday, two passes ask Yahoo nothing; open, LIVE_AHEAD_SEC reads each ticker once a
    pass (an hour of 240 s passes = 15 asks a ticker) and a page between passes asks nothing."""
    from desk import estimate, prewarm

    yahoo, clock = _FlakyYahoo(CLOSES["NVDA"]), Clock()
    yahoo.install(monkeypatch, clock)
    est = BinanceEstimator(http=httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(FakeBinance())),
                           daily_closes=estimate.yahoo_daily_closes, now=lambda: SATURDAY_KST_10AM, clock=clock)
    for _ in range(2):
        assert asyncio.run(est.warm(["NVDA"], ahead=prewarm.LIVE_AHEAD_SEC)) == 0
        clock.t += prewarm.INTERVAL_SEC
    assert yahoo.calls == 0
    passes = int(3600 // prewarm.INTERVAL_SEC)
    for _ in range(passes):
        asyncio.run(est.warm(["NVDA"], ahead=prewarm.LIVE_AHEAD_SEC, open_only=False))
        clock.t += 10                                    # a page right after the pass: in date, no ask
        asyncio.run(est.estimate("NVDA"))
        clock.t += prewarm.INTERVAL_SEC - 10
    assert yahoo.calls == passes == 15
    # a value read by the last pass is stale for the next one, and still in date for the pages in between
    assert estimate.CLOSES_TTL_SEC - prewarm.LIVE_AHEAD_SEC <= prewarm.INTERVAL_SEC < estimate.CLOSES_TTL_SEC


@pytest.mark.parametrize(("ticker", "at", "soon"), [
    ("005930.KS", datetime(2026, 11, 18, 8, 40), True),    # KST: 20 minutes before the open
    ("005930.KS", datetime(2026, 11, 18, 15, 40), False),  # after the close
    ("005930.KS", datetime(2026, 11, 21, 10, 0), False),   # Saturday
    ("NVDA", datetime(2026, 11, 18, 23, 5), True),         # KST 23:05 = New York 09:05
    ("NVDA", datetime(2026, 11, 19, 7, 0), False),         # New York 17:00
    ("CL=F", datetime(2026, 11, 23, 7, 50), True),         # KST Monday 07:50 = New York Sunday 17:50, opens 18:00
])
def test_trading_soon_is_the_open_market_or_its_last_half_hour_before(ticker, at, soon):
    from zoneinfo import ZoneInfo

    from desk import estimate

    assert estimate.trading_soon(ticker, at.replace(tzinfo=ZoneInfo("Asia/Seoul"))) is soon


def test_a_guests_estimate_never_takes_the_owners_cached_or_shared_one(monkeypatch):
    """#1230 an estimate the owner's board computed (kept ESTIMATE_TTL_SEC, its fetched_at) or the collector shares
    (the shared tier: a ticker the owner's screens mark) would tell another account which tickers the owner reads
    off hours. A guest's request computes its own under its own key, never reads the shared tier nor marks; the
    owner's cached estimate stays the owner's."""
    from desk import demand, shared_cache, view

    est, _ = _estimator(SATURDAY_KST_10AM)
    computed: list[bool] = []
    compute = est._compute

    async def counted(*args, **kwargs):
        computed.append(view.guest())
        return await compute(*args, **kwargs)

    reads: list[str] = []

    async def aget(namespace, key):
        reads.append(key)

    monkeypatch.setattr(est, "_compute", counted)
    monkeypatch.setattr(demand, "enabled", lambda: True)
    monkeypatch.setattr(shared_cache, "aget", aget)
    marked: list[bool] = []
    real_want = demand.want
    monkeypatch.setattr(demand, "want", lambda namespace, key: marked.append(view.guest()) or real_want(namespace, key))

    async def as_guest(coro_fn):
        token = view.GUEST.set(True)
        try:
            return await coro_fn()
        finally:
            view.GUEST.reset(token)

    async def scenario():
        owner = await est.estimate("005930.KS")
        assert reads == ["005930.KS"]
        guest = await as_guest(lambda: est.estimate("005930.KS"))
        again = await as_guest(lambda: est.estimate("005930.KS"))     # its own cache, its own key
        assert await est.estimate("005930.KS") is owner                # the owner's stays the owner's
        return owner, guest, again

    owner, guest, again = asyncio.run(scenario())
    assert computed == [False, True] and guest is not owner and again is guest
    assert reads == ["005930.KS", "005930.KS"]                         # the owner's two reads only
    assert marked == [False, False]                                    # the owner's closed-market hits only


def test_board_close_reads_the_daily_closes_beside_a_cold_contract_list():
    """#858 the quote board's change base after a restart: the daily closes are read while Binance's contract list is
    still loading, not after it. A ticker without a contract still answers None (its closes read once, for nothing),
    and once the list is in memory a ticker's closes wait for its contract as before."""
    listing, closes_read = asyncio.Event(), []

    async def binance(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/fapi/v1/exchangeInfo":
            await asyncio.wait_for(listing.wait(), 5)       # held until a close has been read
        return FakeBinance()(request)

    rows = CLOSES | {"AAPL": [(date(2026, 11, 6), 270.0)]}

    def closes(ticker):
        closes_read.append(ticker)
        return rows[ticker]

    http = httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(binance))
    est = BinanceEstimator(http=http, daily_closes=closes, now=lambda: SATURDAY_KST_10AM, clock=Clock(),
                           after_hours=None)

    async def go():
        nvda = asyncio.ensure_future(est.last_close("NVDA"))
        aapl = asyncio.ensure_future(est.last_close("AAPL"))
        for _ in range(500):
            if len(closes_read) == 2:
                break
            await asyncio.sleep(0.01)
        assert sorted(closes_read) == ["AAPL", "NVDA"] and not nvda.done()     # read before the list came
        listing.set()
        got, none = await nvda, await aapl
        assert (got.last_close, got.contract) == (204.2, "NVDAUSDT") and none is None
        closes_read.clear()
        assert await est.last_close("AAPL") is None and closes_read == []       # list known: no contract, no read
    asyncio.run(go())


def test_board_close_of_a_table_answer_or_crypto_never_reads_closes_early():
    """#858 an index, FX or a crypto pair: Binance's list never gives it a contract, so the cold list is no reason to
    read its daily closes - none is read for a ticker that answers None."""
    read = []

    def closes(ticker):
        read.append(ticker)
        return CLOSES["NVDA"]

    http = httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(FakeBinance()))
    est = BinanceEstimator(http=http, daily_closes=closes, now=lambda: SATURDAY_KST_10AM, clock=Clock(),
                           after_hours=None)

    async def go():
        for ticker in ("KRW=X", "^VIX", "BTC-USD"):
            assert await est.last_close(ticker) is None
        await asyncio.sleep(0.05)
    asyncio.run(go())
    assert read == []
