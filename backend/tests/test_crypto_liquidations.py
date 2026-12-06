"""#1268 liquidation frames -> minute buckets -> window sums, direction, units and coverage."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from desk import crypto_liquidations as cl
from desk.api import create_app
from desk.auth import Auth
from desk.db import make_engine, migrate
from desk.runner import make_fake_runner
from desk.settings import Settings
from tests.test_api import OWNER, PASSWORD

NOW = datetime(2026, 12, 6, 12, 30, 20, tzinfo=UTC)
MS = int(NOW.timestamp() * 1000)


def binance(side="SELL", sym="BTCUSDT", qty="0.5", price="100000", ms=MS, wrap=False):
    msg = {"e": "forceOrder", "E": ms, "o": {"s": sym, "S": side, "q": qty, "p": price, "ap": price, "z": qty,
                                                 "X": "FILLED", "T": ms}}
    return json.dumps({"stream": "!forceOrder@arr", "data": msg} if wrap else msg)


def bybit(side="Buy", qty="0.2", price="100000", ms=MS):
    return json.dumps({"topic": "allLiquidation.BTCUSDT", "type": "snapshot", "ts": ms,
                       "data": [{"T": ms, "s": "BTCUSDT", "S": side, "v": qty, "p": price}]})


def okx(pos="long", sz="100", px="100000", inst="BTC-USDT-SWAP", ms=MS, side="sell"):
    return json.dumps({"arg": {"channel": "liquidation-orders", "instType": "SWAP"}, "data": [{
        "instId": inst, "instType": "SWAP", "details": [{"posSide": pos, "side": side, "sz": sz, "bkPx": px,
                                                          "ts": str(ms)}]}]})


@pytest.fixture
def engine(db_url):
    migrate(db_url)
    eng = make_engine(db_url)
    yield eng
    eng.dispose()


def test_binance_sell_is_a_long_and_buy_a_short_in_usd():
    assert cl.parse_binance(binance("SELL")) == [(MS, "long", 50000.0)]
    assert cl.parse_binance(binance("BUY", wrap=True)) == [(MS, "short", 50000.0)]
    assert cl.parse_binance(binance(sym="ETHUSDT")) == []
    assert cl.parse_binance("not json") == [] and cl.parse_binance(binance(qty="0")) == []


def test_bybit_buy_is_a_long_liquidated():
    assert cl.parse_bybit(bybit("Buy")) == [(MS, "long", 20000.0)]
    assert cl.parse_bybit(bybit("Sell")) == [(MS, "short", 20000.0)]
    assert cl.parse_bybit(json.dumps({"op": "pong"})) == []


def test_okx_contracts_become_usd_with_the_contract_value():
    assert cl.parse_okx(okx("long", sz="100")) == [(MS, "long", 100 * 0.01 * 100000)]
    assert cl.parse_okx(okx("short", inst="BTC-USD-SWAP", sz="50"))[0][1:] == ("short", 5000.0)   # inverse: 100 USD each
    assert cl.parse_okx(okx("net", side="sell"))[0][1] == "long"
    assert cl.parse_okx(okx(inst="ETH-USDT-SWAP")) == []


def _gather(engine, alive_minutes=0):
    col = cl.Collector(engine, clock=lambda: NOW)
    col.feed("binance", binance("SELL"))
    col.feed("bybit", bybit("Sell"))
    col.feed("okx", okx("long", sz="100"))
    col.feed("binance", binance("SELL", ms=MS - 3 * 3600_000))          # 3 h ago: inside 4h, outside 1h
    col.feed("binance", binance("SELL", ms=MS - 5 * 3600_000))          # 5 h ago: outside 4h
    return col


def test_window_sums_shares_and_boundaries(engine):
    col = _gather(engine)
    col.flush()
    h4 = cl.summarize(engine, "4h", NOW)
    assert h4["long_usd"] == 50000 + 100000 + 50000 and h4["short_usd"] == 20000
    assert h4["total_usd"] == 220000 and h4["long_pct"] == 90.9 and h4["short_pct"] == 9.1
    assert h4["count"] == 4
    by = {r["exchange"]: r for r in h4["by_exchange"]}
    assert by["binance"]["long_usd"] == 100000 and by["bybit"]["short_usd"] == 20000
    assert {s["exchange"] for s in h4["sources"]} == {"binance", "bybit", "okx"}
    h1 = cl.summarize(engine, "1h", NOW)
    assert h1["long_usd"] == 150000 and h1["count"] == 3
    assert cl.summarize(engine, "24h", NOW)["count"] == 5


def test_flush_adds_to_the_same_minute_and_keeps_what_arrived_meanwhile(engine):
    col = cl.Collector(engine, clock=lambda: NOW)
    col.feed("binance", binance())
    col.flush()
    col.feed("binance", binance())
    col.flush()
    assert cl.summarize(engine, "1h", NOW)["long_usd"] == 100000
    col.flush()                                                          # nothing pending: no double count
    assert cl.summarize(engine, "1h", NOW)["long_usd"] == 100000


def test_empty_window_has_no_share_and_everything_is_a_gap(engine):
    out = cl.summarize(engine, "1h", NOW)
    assert out["total_usd"] == 0 and out["long_pct"] is None and out["short_pct"] is None
    assert out["coverage"]["gap_minutes"] == 60 and out["coverage"]["window_minutes"] == 60


def test_gap_minutes_count_the_minutes_a_socket_was_not_connected(engine):
    clock = {"t": NOW - timedelta(minutes=10)}
    col = cl.Collector(engine, clock=lambda: clock["t"])
    for minute in range(11):                                              # binance up for 11 minutes, others never
        col.connected["binance"] = minute != 4                            # ... except a hole at minute 4
        clock["t"] = NOW - timedelta(minutes=10 - minute)
        col.flush()
    out = cl.summarize(engine, "1h", NOW)
    gaps = out["coverage"]["gap_minutes_by_exchange"]
    assert gaps["binance"] == 60 - 10 and gaps["okx"] == 60
    assert out["coverage"]["gap_minutes"] == 60


def test_one_dead_source_does_not_stop_the_others(engine):
    col = cl.Collector(engine, clock=lambda: NOW)
    col.connected.update(binance=True, bybit=False, okx=True)
    col.feed("binance", binance())
    col.feed("okx", okx("short", sz="10"))
    col.flush()
    out = cl.summarize(engine, "1h", NOW)
    assert out["total_usd"] == 50000 + 10 * 0.01 * 100000
    assert out["coverage"]["gap_minutes_by_exchange"]["bybit"] == 60


def test_oversized_and_bad_frames_count_nothing(engine):
    col = cl.Collector(engine, clock=lambda: NOW)
    assert col.feed("binance", binance(qty="1000000")) == 0
    assert col.feed("okx", "pong") == 0 and col.feed("bybit", "{") == 0


def test_old_buckets_are_purged_after_seven_days(engine):
    col = cl.Collector(engine, clock=lambda: NOW)
    col.feed("binance", binance(ms=MS - 8 * 86400_000))
    col.feed("binance", binance())
    col.flush()
    with engine.connect() as conn:
        left = conn.execute(cl.select(cl.func.count()).select_from(cl.crypto_liq_minutes)).scalar()
    assert left == 1


class _Socket:
    def __init__(self, frames):
        self.frames, self.sent = frames, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def send(self, text):
        self.sent.append(text)

    def __aiter__(self):
        async def gen():
            for f in self.frames:
                yield f
        return gen()


def test_listener_subscribes_counts_and_marks_the_socket_down_when_it_ends(engine):
    sock = _Socket([bybit("Buy")])
    col = cl.Collector(engine, clock=lambda: NOW, connect=lambda url: sock)

    async def run():
        task = asyncio.create_task(col._listen("bybit"))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert json.loads(sock.sent[0])["args"] == ["allLiquidation.BTCUSDT"]
    assert col._deltas and col.connected["bybit"] is False


def test_api_requires_a_session_and_validates_the_window(db_url):
    app = create_app(Settings(database_url=db_url, fake_delay=0, fake_runs=True), runner=make_fake_runner(0))
    eng = make_engine(db_url)
    try:
        Auth(eng, timedelta(hours=1), timedelta(hours=1)).create_user(OWNER, PASSWORD)
    finally:
        eng.dispose()
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get("/api/crypto/liquidations").status_code == 401
        assert client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD}).status_code == 204
        assert client.get("/api/crypto/liquidations?window=2h").status_code == 422
        assert client.get("/api/crypto/liquidations?symbol=ETH").status_code == 422
        body = client.get("/api/crypto/liquidations").json()
        assert body["window"] == "4h" and body["symbol"] == "BTC" and body["long_pct"] is None
        assert body["coverage"]["window_minutes"] == 240 and len(body["sources"]) == 3
