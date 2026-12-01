"""#391: recover an authenticated board estimate after a cold Yahoo daily-bar miss."""

import asyncio
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from desk import demand, estimate, sessions, shared_cache
from desk.prices import PriceSource, Quote
from tests.test_api import OWNER, PASSWORD
from tests.test_estimate import ANCHOR, EXCHANGE_INFO, MARK, Clock, FakeBinance, _client, _FlakyYahoo

FRIDAY_POST = datetime(2026, 11, 6, 21, 15, tzinfo=UTC)  # 16:15 New York
SATURDAY_CLOSED = datetime(2026, 11, 7, 15, 0, tzinfo=UTC)  # 10:00 New York


@pytest.mark.parametrize(("ticker", "wall", "phase", "poll_at"), [
    pytest.param("KORU", FRIDAY_POST, "post", 15, id="koru-friday"),
    pytest.param("NVDA", FRIDAY_POST, "post", 15, id="nvda-friday"),
    pytest.param("KORU", SATURDAY_CLOSED, "closed", 15, id="koru-weekend"),
    pytest.param("NVDA", SATURDAY_CLOSED, "closed", 15, id="nvda-weekend"),
    pytest.param("NVDA", FRIDAY_POST, "post", 29, id="nvda-just-before-yahoo-retry"),
])
def test_board_recovers_price_and_source_after_the_first_daily_read_is_empty(db_url, monkeypatch,
                                                                             ticker, wall, phase, poll_at):
    clock = Clock()
    close, recovered_price = (8.0, 8.8) if ticker == "KORU" else (204.2, 208.28)
    close_day = date(2026, 11, 6)
    yahoo = _FlakyYahoo([(close_day, close)])
    yahoo.install(monkeypatch, clock, wall=wall)
    yahoo.empty = True

    monkeypatch.setitem(EXCHANGE_INFO, "symbols", [*EXCHANGE_INFO["symbols"], {
        "symbol": "KORUUSDT", "baseAsset": "KORU", "quoteAsset": "USDT", "status": "TRADING",
        "contractType": "TRADIFI_PERPETUAL", "underlyingType": "EQUITY",
    }])
    monkeypatch.setitem(ANCHOR, ("KORUUSDT", "2026-11-06T20:59:00+00:00"), "10")
    monkeypatch.setitem(MARK, "KORUUSDT", "11")
    binance = FakeBinance()
    fake_http = httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(binance))
    estimator = estimate.BinanceEstimator(http=fake_http, daily_closes=estimate.yahoo_daily_closes,
                                          now=lambda: wall, clock=clock)
    session = sessions.session

    async def frozen_session(_calendar, symbol):
        return await session(None, symbol, wall)

    async def unchanged_broker_quote(prices, symbol):
        # The board may look ahead for a live after-hours trade on Friday. This is only the close.
        return Quote(symbol, close, "USD", prices.broker.name, wall.isoformat())

    monkeypatch.setattr(sessions, "session", frozen_session)
    monkeypatch.setattr(PriceSource, "quote", unchanged_broker_quote)
    monkeypatch.setenv("DESK_BROKER", "mock")

    with _client(db_url, estimator) as client:
        assert client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD}).status_code == 204

        def board_row():
            response = client.get("/api/estimates", params={"tickers": ticker})
            assert response.status_code == 200
            [row] = response.json()["items"]
            assert (row["ticker"], row["session"]) == (ticker, phase)
            return row

        unavailable = board_row()
        assert unavailable["state"] == "unavailable" and unavailable["error"] == "YahooEmpty"
        assert unavailable["price"] is None and unavailable["source"] is None and unavailable["quote_source"] is None
        assert yahoo.calls == 2  # first read and quick retry, neither cached as a valid close

        yahoo.empty = False
        clock.t = poll_at
        assert board_row() == unavailable and yahoo.calls == 2
        clock.t = estimate.CLOSES_RETRY_SEC
        recovered = board_row()
        if recovered["state"] == "unavailable" and poll_at + estimate.ESTIMATE_TTL_SEC > clock.t:
            # A poll just before Yahoo can retry may leave an estimate exception cached until its short TTL.
            assert recovered == unavailable and yahoo.calls == 2
            clock.t = poll_at + estimate.ESTIMATE_TTL_SEC
            recovered = board_row()

        assert recovered["state"] == "estimate" and "error" not in recovered
        assert recovered["price"] == recovered_price and recovered["quote_source"] == "binance-estimate"
        assert recovered["source"] == {"kind": "binance_perp_mark", "contract": f"{ticker}USDT",
                                       "basis": None, "multiple": 1.0}
        assert (recovered["close"], recovered["close_date"]) == (close, close_day.isoformat())
        assert recovered["fetched_at"] == wall.isoformat()
        assert yahoo.calls == 3 and binance.calls.count("/fapi/v1/premiumIndex") == 1


@pytest.mark.parametrize("cache", ["local", "shared"])
@pytest.mark.parametrize("failure", ["empty", "timeout"])
@pytest.mark.parametrize("weekend", [False, True], ids=["close", "weekend"])
def test_board_recomputes_the_quote_with_the_last_valid_close_then_recovers(
        db_url, monkeypatch, cache, failure, weekend):
    close_day, previous_day = date(2026, 11, 6), date(2026, 11, 5)
    friday = datetime(2026, 11, 6, 21, 0, tzinfo=UTC)
    start = SATURDAY_CLOSED if weekend else friday - timedelta(seconds=2)
    ticker, previous_close, recovered_close = "NVDA", 200.0, 204.2
    clock = Clock()
    yahoo = _FlakyYahoo([(previous_day, previous_close)])
    yahoo.install(monkeypatch, clock, wall=start)
    monkeypatch.setitem(ANCHOR, ("NVDAUSDT", "2026-11-05T20:59:00+00:00"), "200")
    fake_http = httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(FakeBinance()))
    estimator = estimate.BinanceEstimator(http=fake_http, now=lambda: yahoo.wall, clock=clock)
    snapshot = None
    quote_price = previous_close

    async def shared_get(namespace, key):
        return (snapshot, 0) if namespace == estimate.SHARED_NS and key == ticker and snapshot else None

    async def frozen_session(_calendar, _symbol):
        return "closed" if weekend else "post"

    async def unchanged_quote(prices, symbol):
        return Quote(symbol, quote_price, "USD", prices.broker.name, yahoo.wall.isoformat())

    monkeypatch.setattr(demand, "enabled", lambda: cache == "shared")
    monkeypatch.setattr(demand, "want", lambda *_args: None)
    monkeypatch.setattr(shared_cache, "aget", shared_get)
    monkeypatch.setattr(sessions, "session", frozen_session)
    monkeypatch.setattr(PriceSource, "quote", unchanged_quote)
    monkeypatch.setenv("DESK_BROKER", "mock")

    with _client(db_url, estimator) as client:
        assert client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD}).status_code == 204

        async def board_rows():
            # Favorites and board make distinct requests on the same application loop.
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app),
                                         base_url="https://testserver", cookies=dict(client.cookies)) as local:
                replies = await asyncio.gather(*(local.get("/api/estimates", params={"tickers": ticker})
                                                 for _ in range(2)))
            assert all(reply.status_code == 200 for reply in replies)
            return [reply.json()["items"][0] for reply in replies]

        original = client.portal.call(estimator.estimate, ticker)
        assert original.last_close_date == previous_day.isoformat() and yahoo.calls == 1
        if cache == "shared":
            snapshot = original.to_dict()
        yahoo.empty = True if failure == "empty" else TimeoutError("synthetic Yahoo timeout")
        clock.t = estimate.CLOSES_TTL_SEC + 1 if weekend else 3
        yahoo.wall = start + timedelta(seconds=clock.t)

        rows = client.portal.call(board_rows)
        assert rows[0] == rows[1]
        old = rows[0]
        assert (old["state"], old["quote_source"], old["source"]["kind"]) == (
            "estimate", "binance-estimate", "binance_perp_mark",
        )
        assert (old["close"], old["close_date"]) == (previous_close, previous_day.isoformat())
        assert old["fetched_at"] == yahoo.wall.isoformat()
        assert yahoo.calls == 2

        yahoo.empty = False
        yahoo.set([(previous_day, previous_close), (close_day, recovered_close)])
        quote_price = recovered_close
        clock.t += estimate.CLOSES_RETRY_SEC + 1
        yahoo.wall = start + timedelta(seconds=clock.t)
        rows = client.portal.call(board_rows)
        assert rows[0] == rows[1]
        new = rows[0]
        assert (new["state"], new["quote_source"], new["source"]) == ("estimate", "binance-estimate", old["source"])
        assert (new["close"], new["close_date"]) == (recovered_close, close_day.isoformat())
        assert new["price"] == 208.28 and "error" not in new
        assert yahoo.calls == 3
