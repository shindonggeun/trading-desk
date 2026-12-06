import asyncio
from datetime import timedelta

import httpx
from fastapi import routing

from desk import api
from desk.auth import Auth
from desk.db import make_engine
from desk.prices import PriceSource
from desk.settings import Settings
from tests.cold_burst_profile import _Broker, _Origin, profile
from tests.test_api import OWNER, PASSWORD


def test_concurrent_off_hours_boards_share_origin_limits():
    report = asyncio.run(profile(samples=1, origin_ms=60, http=3, bundle="off-hours-three-boards", cold_only=True))
    cold = report["states"]["cold"]

    assert 1 < cold["yahoo_at_once_max"] <= api.BOARD_OFF_HOURS_PARALLEL
    assert 1 < cold["binance_at_once_max"] <= api.BOARD_OFF_HOURS_PARALLEL
    assert cold["origin_calls_per_bundle"] == {
        "binance_exchangeInfo": 1,
        "binance_markPriceKlines": 24,
        "binance_premiumIndex": 1,
        "broker_quote": 24,
        "yahoo_closes": 24,
    }


def test_korean_board_change_bases_never_ask_hyperliquid():
    """#858 (#1271) the Korean board in its session: each stock's change base reads its daily closes once, and the
    source it resolves to is the first one found - its own contract or the index times its beta - so Hyperliquid's
    listing (a later source for all twelve) is never read."""
    report = asyncio.run(profile(samples=1, origin_ms=20, http=3, bundle="kr-board", cold_only=True))
    calls = report["states"]["cold"]["origin_calls_per_bundle"]

    assert calls["yahoo_closes"] == 12 and calls["broker_quote"] == 12
    assert "hyperliquid_metaAndAssetCtxs" not in calls


def test_short_toss_daily_batch_does_not_hold_the_yahoo_slot(db_url, monkeypatch):
    monkeypatch.setattr(api, "BATCH_PARALLEL_CANDLES", 1)
    origin = _Origin(0)

    async def check():
        started, release = asyncio.Event(), asyncio.Event()

        class SlowToss(_Broker):
            async def candles(self, symbol, interval, count):
                started.set()
                await release.wait()
                return await super().candles(symbol, interval, count)

        prices = PriceSource(SlowToss(origin), yahoo_quote=origin.yahoo_quote, yahoo_candles=origin.yahoo_candles)
        app = api.create_app(Settings(database_url=db_url, fake_runs=True), prices=prices)
        engine = make_engine(db_url)
        try:
            Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(OWNER, PASSWORD)
        finally:
            engine.dispose()

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://testserver") as client:
            assert (await client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})).status_code == 204
            path = "/api/batch/candles"
            short = asyncio.create_task(client.get(path, params={"tickers": "NVDA", "count": 120}))
            try:
                await asyncio.wait_for(started.wait(), 3)
                wide = await asyncio.wait_for(client.get(path, params={"tickers": "NVDA", "count": 240}), 3)
                assert wide.json()["items"]["NVDA"]["source"] == "yahoo" and not short.done()
            finally:
                release.set()
                finished = await short
            assert finished.json()["items"]["NVDA"]["source"] == "toss"

    asyncio.run(check())


def test_candles_batch_keeps_plain_json_items_and_partial_errors(db_url, monkeypatch):
    origin = _Origin(0)
    encoded_batches = []
    encode = routing.jsonable_encoder

    def record_encoding(value, *args, **kwargs):
        if isinstance(value, dict) and value.get("kind") == "candles":
            encoded_batches.append(value)
        return encode(value, *args, **kwargs)

    monkeypatch.setattr(routing, "jsonable_encoder", record_encoding)

    async def check():
        def yahoo_candles(ticker, interval, count):
            if ticker == "FAIL":
                raise RuntimeError("fake Yahoo failure")
            return origin.yahoo_candles(ticker, interval, count)

        prices = PriceSource(_Broker(origin), yahoo_quote=origin.yahoo_quote, yahoo_candles=yahoo_candles)
        app = api.create_app(Settings(database_url=db_url, fake_runs=True), prices=prices)
        engine = make_engine(db_url)
        try:
            Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(OWNER, PASSWORD)
        finally:
            engine.dispose()

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://testserver") as client:
            assert (await client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})).status_code == 204
            good = await client.get("/api/candles", params={"ticker": "NVDA", "count": 240})
            bad = await client.get("/api/candles", params={"ticker": "!", "count": 240})
            unavailable = await client.get("/api/candles", params={"ticker": "FAIL", "count": 240})
            batch = await client.get("/api/batch/candles", params={"tickers": "NVDA,!,FAIL", "count": 240})
            assert good.status_code == batch.status_code == 200
            assert bad.status_code == 422
            assert unavailable.status_code == 503
            assert batch.headers["content-type"] == "application/json"
            assert batch.headers["server-timing"].startswith("app;dur=")
            assert batch.json() == {"kind": "candles", "items": {
                "NVDA": good.json(),
                "!": {"error": 422, "detail": bad.json()["detail"]},
                "FAIL": {"error": 503, "detail": unavailable.json()["detail"]},
            }}
            assert not encoded_batches

    asyncio.run(check())
