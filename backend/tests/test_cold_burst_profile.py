import asyncio
from datetime import timedelta

import httpx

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
