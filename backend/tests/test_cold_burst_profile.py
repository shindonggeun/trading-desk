import asyncio
from contextlib import asynccontextmanager
from datetime import date, timedelta

import httpx
from fastapi import routing

from desk import api, pools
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

    # #1318 12 anchors (15 days) + the beta's own 6 months for the 7 stocks priced by it + the index's once
    assert calls["yahoo_closes"] == 20 and calls["broker_quote"] == 12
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


def test_candles_batch_sends_only_close_when_asked_and_keeps_the_cached_bars_whole(db_url):
    """#1404 ``fields=close``: each bar as {at, close} (the sparks draw nothing else); the answer without it and the
    chart's own path keep every field - the cut is a copy, not the cached bars."""
    origin = _Origin(0)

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
            ask = {"tickers": "NVDA,FAIL", "interval": "5m", "count": 78}
            full = (await client.get("/api/batch/candles", params=ask)).json()
            slim = await client.get("/api/batch/candles", params={**ask, "fields": "close"})
            again = (await client.get("/api/batch/candles", params=ask)).json()
            chart = (await client.get("/api/candles", params={"ticker": "NVDA", "interval": "5m", "count": 78})).json()

            assert slim.status_code == 200 and slim.headers["content-type"] == "application/json"
            items = slim.json()["items"]
            bars = full["items"]["NVDA"]["bars"]
            assert len(bars) > 2 and set(bars[0]) >= {"at", "open", "high", "low", "close", "volume"}
            assert items["NVDA"]["bars"] == [{"at": b["at"], "close": b["close"]} for b in bars]
            assert {k: v for k, v in items["NVDA"].items() if k != "bars"} == {
                k: v for k, v in full["items"]["NVDA"].items() if k != "bars"}
            assert items["FAIL"] == full["items"]["FAIL"] == {"error": 503, "detail": "no candles for FAIL"}
            assert again == full and chart["bars"] == bars          # the cached answer is still whole
            for bad in ({**ask, "fields": "open"}, {**ask, "fields": ""}):
                assert (await client.get("/api/batch/candles", params=bad)).status_code == 422
            assert (await client.get("/api/batch/levels", params={"tickers": "NVDA", "fields": "close"})).status_code == 422
            assert (await client.get("/api/batch/nope", params={"tickers": "NVDA", "fields": "close"})).status_code == 404

    asyncio.run(check())


BOARD = "NQ=F,ES=F,^KS11,^KQ11,^SOX,GC=F,KRW=X,BTC-USD,ETH-USD,XRP-USD,SOL-USD"   # frontend markets.ts DEFAULT_MARKETS


def test_levels_batch_board_view_sends_the_boards_line_alone_and_keeps_the_cached_levels_whole(db_url):
    """#1405 ``view=board``: each item as the market board's line reads it (levels' price · basis, trendlines'
    kind · state · price_now · slope, reference_price, as_of) - at most half the bytes on the 11 default tiles; the
    answer without it is byte for byte the same before and after, and the single path's levels stay whole."""
    origin = _Origin(0)

    async def check():
        prices = PriceSource(_Broker(origin), yahoo_quote=origin.yahoo_quote, yahoo_candles=origin.yahoo_candles)
        app = api.create_app(Settings(database_url=db_url, fake_runs=True), prices=prices)
        engine = make_engine(db_url)
        try:
            Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(OWNER, PASSWORD)
        finally:
            engine.dispose()

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://testserver") as client:
            assert (await client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})).status_code == 204
            ask = {"tickers": f"{BOARD},<bad>"}
            full = await client.get("/api/batch/levels", params=ask)
            board = await client.get("/api/batch/levels", params={**ask, "view": "board"})
            again = await client.get("/api/batch/levels", params=ask)
            single = (await client.get("/api/levels", params={"ticker": "NQ=F"})).json()

            assert board.status_code == 200 and board.headers["content-type"] == "application/json"
            assert again.content == full.content                    # the default answer is untouched
            whole, items = full.json()["items"], board.json()["items"]
            assert single["levels"] == whole["NQ=F"]["levels"]       # the cached answer is still whole
            assert set(single) > {"reference_price", "as_of", "levels", "trendlines", "fibonacci"}
            assert items["<bad>"] == whole["<bad>"] and "error" in whole["<bad>"]
            lines = 0
            for t in BOARD.split(","):
                src, got = whole[t], items[t]
                assert set(got) <= {"reference_price", "as_of", "levels", "trendlines"}
                assert got["reference_price"] == src["reference_price"] and got["as_of"] == src["as_of"]
                assert got["levels"] == [{"price": lv["price"], "basis": lv["basis"]} for lv in src["levels"]]
                trend = ("kind", "state", "price_now", "slope_pct_per_bar")
                assert got.get("trendlines") == (None if src.get("trendlines") is None
                                                 else [{k: tl[k] for k in trend} for tl in src["trendlines"]])
                lines += len(got.get("trendlines") or [])
            assert lines and all(items[t]["levels"] for t in BOARD.split(","))
            print(f"#1405 levels batch, 11 tiles: {len(full.content)} B -> {len(board.content)} B")
            assert len(board.content) * 2 <= len(full.content)
            for bad in ({**ask, "view": "full"}, {**ask, "view": ""}):
                assert (await client.get("/api/batch/levels", params=bad)).status_code == 422
            assert (await client.get("/api/batch/candles", params={"tickers": "NQ=F", "view": "board"})).status_code == 422

    asyncio.run(check())


def test_the_dashboard_reads_no_more_from_the_sources_in_any_state():
    """#858 the batch read-ahead only moves reads earlier: the whole first look asks each source as often as before
    when cold, after the TTLs (cached levels, playbooks and projections read nothing ahead) and warm."""
    report = asyncio.run(profile(samples=1, origin_ms=20, bundle="dashboard"))
    calls = {state: got["origin_calls_per_bundle"] for state, got in report["states"].items()}
    assert calls == {
        "cold": {"binance": 1, "broker_candles": 12, "broker_quote": 24, "yahoo_candles": 69, "yahoo_closes": 24},
        "expired": {"broker_quote": 24, "yahoo_candles": 46},
        "warm": {},
    }


@asynccontextmanager
async def _logged_in(app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://testserver") as client:
        login = await client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        assert login.status_code == 204
        yield client


def _app(db_url, origin: _Origin):
    prices = PriceSource(_Broker(origin), yahoo_quote=origin.yahoo_quote, yahoo_candles=origin.yahoo_candles)
    app = api.create_app(Settings(database_url=db_url, fake_runs=True), prices=prices)
    engine = make_engine(db_url)
    try:
        Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(OWNER, PASSWORD)
    finally:
        engine.dispose()
    return app


BOARD8 = ("NQ=F", "ES=F", "^KS11", "^KQ11", "^SOX", "GC=F", "KRW=X", "BTC-USD")


def test_a_levels_batch_asks_every_tickers_bars_at_once_whatever_its_gate(db_url, monkeypatch):
    """#858 the levels' items work one at a time here (BATCH_PARALLEL 1), but their daily and weekly bars are all
    asked as the request arrives: as many Yahoo reads under way together as SOURCE has threads, not two."""
    monkeypatch.setattr(api, "BATCH_PARALLEL", 1)
    origin = _Origin(150)

    async def check():
        async with _logged_in(_app(db_url, origin)) as client:
            got = await client.get("/api/batch/levels", params={"tickers": ",".join(BOARD8)})
            assert got.status_code == 200
            assert all("error" not in item for item in got.json()["items"].values())
            peak, reads = origin.yahoo_peak, origin.calls["yahoo_candles"]
            origin.yahoo_peak = 0
            again = await client.get("/api/batch/levels", params={"tickers": ",".join(BOARD8)})
            assert again.json() == got.json() and origin.calls["yahoo_candles"] == reads   # held: nothing read
            return peak, reads

    peak, reads = asyncio.run(check())
    assert reads == 16 and peak == min(16, pools.SOURCE_WORKERS)


def test_a_candles_batch_of_yahoo_bars_waits_for_the_sources_not_its_gate(db_url, monkeypatch):
    """#858 bars read from Yahoo alone (US 5-minute sparks) are not held 12 at a time by the candles kind's gate -
    SOURCE's threads and the Yahoo permits bound them; a broker-lane read still takes the gate."""
    monkeypatch.setattr(api, "BATCH_PARALLEL_CANDLES", 1)
    origin = _Origin(150)
    favorites = ("AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "AVGO")

    async def check():
        async with _logged_in(_app(db_url, origin)) as client:
            got = await client.get("/api/batch/candles", params={"tickers": ",".join(favorites), "interval": "5m",
                                                                 "count": 78})
            assert all(len(item["bars"]) == 78 for item in got.json()["items"].values())
            yahoo = origin.yahoo_peak
            origin.broker_candles_peak = 0
            minutes = await client.get("/api/batch/candles", params={"tickers": "AAPL,MSFT,NVDA", "interval": "1m",
                                                                     "count": 60})
            assert all(len(item["bars"]) == 60 for item in minutes.json()["items"].values())
            return yahoo, origin.broker_candles_peak

    yahoo, broker = asyncio.run(check())
    assert yahoo == len(favorites) and broker == 1


def test_a_batch_answer_is_plain_json_and_one_that_is_not_takes_fastapis_encoding(db_url, monkeypatch):
    """#858 the levels' batch body is rendered as it is (not walked by jsonable_encoder), each item as its own path
    answers; an answer FastAPI would have to convert (a date) still goes through its encoding."""
    encoded = []
    encode = routing.jsonable_encoder

    def record(value, *args, **kwargs):
        if isinstance(value, dict) and value.get("kind") in ("levels", "playbooks"):
            encoded.append(value["kind"])
        return encode(value, *args, **kwargs)

    monkeypatch.setattr(routing, "jsonable_encoder", record)
    origin = _Origin(0)

    async def check():
        async with _logged_in(_app(db_url, origin)) as client:
            one = await client.get("/api/levels", params={"ticker": "^KS11"})
            bad = await client.get("/api/levels", params={"ticker": "!"})
            got = await client.get("/api/batch/levels", params={"tickers": "^KS11,!"})
            assert got.status_code == 200 and got.headers["content-type"] == "application/json"
            assert bad.status_code == 422
            assert got.json() == {"kind": "levels", "items": {
                "^KS11": one.json(), "!": {"error": 422, "detail": bad.json()["detail"]}}}
            assert encoded == []

            async def dated(*_args, **_kwargs):
                return {"as_of": date(2026, 12, 10)}

            monkeypatch.setattr(api.playbook_live, "current", dated)
            pb = await client.get("/api/batch/playbooks", params={"tickers": "AAPL"})
            assert pb.status_code == 200 and pb.json()["items"]["AAPL"] == {"as_of": "2026-12-10"}
            assert encoded == ["playbooks"]

    asyncio.run(check())


def test_the_caches_say_whether_they_would_answer_without_reading():
    """#858 the read-ahead's checks: a value within its stale window or a remembered failure is held; an old or
    absent one is not. None of them reads anything."""
    from desk import horizons, playbook_live, projection, sr

    now = [1000.0]
    h = horizons.get(None)
    old_clock = playbook_live._clock
    playbook_live._clock = lambda: now[0]
    try:
        playbook_live._CACHE.clear()
        assert not playbook_live.held("AAPL")
        playbook_live._CACHE[playbook_live._key("AAPL", h, None)] = (now[0], {"long": {}})
        now[0] += h.sr_ttl_sec * (1 + playbook_live.STALE_TTLS) - 1
        assert playbook_live.held("AAPL")
        now[0] += 2
        assert not playbook_live.held("AAPL")
        playbook_live._CACHE[playbook_live._key("MSFT", h, None)] = (now[0], ValueError("no bars"))
        assert playbook_live.held("MSFT")
        now[0] += playbook_live.FAIL_TTL_SEC
        assert not playbook_live.held("MSFT")
    finally:
        playbook_live._clock = old_clock
        playbook_live._CACHE.clear()

    clock = [0.0]
    built = projection.Projections(clock=lambda: clock[0])
    assert not built.held("AAPL", h.id, 300.0)
    built._cache.put(("AAPL", h.id), {"paths": []}, 300.0 * (1 + projection.STALE_TTLS))
    clock[0] = 300.0 * (1 + projection.STALE_TTLS) - 1
    assert built.held("AAPL", h.id, 300.0)
    assert not built.held("AAPL", h.id, 100.0)          # past this ask's own stale window

    sr._CACHE.clear()
    assert not sr.held("^KS11")
    sr._CACHE.local.put(("^KS11", None, h.id), {"levels": []}, 60.0)
    assert sr.held("^KS11") and not sr.held("^KS11", horizon="intraday")
    sr._CACHE.clear()


def test_a_failing_source_is_asked_once_a_family_even_with_the_read_ahead(db_url, monkeypatch):
    """#858 review: Yahoo raising for every read - the read-ahead's failed read answers the item that asks after it
    (desk.prices.FAILED_READS) instead of a second read: 16 reads for 8 tickers' daily and weekly bars, as before."""
    monkeypatch.setattr(api, "BATCH_PARALLEL", 1)
    origin = _Origin(30)

    def failing(ticker, interval, count):
        origin.yahoo_candles(ticker, interval, count)        # counted
        raise RuntimeError("fake Yahoo down")

    async def check():
        prices = PriceSource(_Broker(origin), yahoo_quote=origin.yahoo_quote, yahoo_candles=failing)
        app = api.create_app(Settings(database_url=db_url, fake_runs=True), prices=prices)
        engine = make_engine(db_url)
        try:
            Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(OWNER, PASSWORD)
        finally:
            engine.dispose()
        async with _logged_in(app) as client:
            got = await client.get("/api/batch/levels", params={"tickers": ",".join(BOARD8)})
            assert {item["error"] for item in got.json()["items"].values()} == {503}

    asyncio.run(check())
    assert origin.calls["yahoo_candles"] == 2 * len(BOARD8)


def test_the_playbooks_read_ahead_takes_the_toss_daily_gate(db_url, monkeypatch):
    """#858 review: the read-ahead's broker-lane daily bars wait for the batch's Toss daily gate: with it and the
    playbooks' own gate at one, Toss reads at most two at once (an item's own read and one read ahead), never four."""
    monkeypatch.setattr(api, "BATCH_PARALLEL_TOSS_DAILY", 1)
    monkeypatch.setattr(api, "BATCH_PARALLEL", 1)
    origin = _Origin(30)

    async def check():
        async with _logged_in(_app(db_url, origin)) as client:
            got = await client.get("/api/batch/playbooks", params={"tickers": "AAPL,MSFT,NVDA,AMZN"})
            assert got.status_code == 200

    asyncio.run(check())
    assert origin.calls["broker_candles"] == 4 and origin.broker_candles_peak <= 2
