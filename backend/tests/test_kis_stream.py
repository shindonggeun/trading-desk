"""KIS websocket stream (#125) against an in-memory socket and a mocked approval endpoint."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import UTC, date, datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

from desk import live
from desk.broker import kis_stream
from desk.broker.kis_stream import (
    INDEX_EXP,
    KR,
    NXT_EXP,
    US,
    KisStream,
    market_of,
    parse_expected,
    parse_frame,
)
from desk.broker.mock import MockBroker
from desk.prices import PriceSource, kis_quote
from desk.settings import Settings

REGULAR_SESSION = datetime(2026, 11, 9, 15, 0, tzinfo=UTC)    # Monday 10:00 New York
APP_KEY, APP_SECRET, APPROVAL = "test-app-key-123", "test-app-secret-456", "approval-xyz-789"


def _kr(code="005930", price="71900", rate="1.27"):
    f = [""] * 46
    f[0], f[1], f[2], f[5] = code, "093354", price, rate
    return f


def _us(symbol="SOXL", price="31.25", rate="-2.10", rsym=False):
    f = [""] * 25
    f[0], f[10], f[13] = symbol, price, rate
    return ([f"DAMS{symbol}"] + f) if rsym else f


def _frame(tr_id, *records):
    return f"0|{tr_id}|{len(records):03d}|" + "^".join("^".join(r) for r in records)


def _ack(tr_id, key, message="SUBSCRIBE SUCCESS"):
    return json.dumps({"header": {"tr_id": tr_id, "tr_key": key}, "body": {"rt_cd": "0", "msg1": message}})


def test_parse_domestic_and_overseas_frames():
    assert parse_frame(_frame(KR, _kr())) == [(KR, "005930", 71900.0, 1.27)]
    two = parse_frame(_frame(KR, _kr(), _kr("000660", "180000", "-0.5")))
    assert [r[1:3] for r in two] == [("005930", 71900.0), ("000660", 180000.0)]
    assert parse_frame(_frame(US, _us())) == [(US, "SOXL", 31.25, -2.1)]
    assert parse_frame(_frame(US, _us(rsym=True))) == [(US, "SOXL", 31.25, -2.1)]


@pytest.mark.parametrize("rsym", [False, True])
def test_execution_timestamp_survives_the_us_stream_and_stays_out_of_public_quotes(rsym):
    from desk.live_bars import LiveBars
    from tests.test_live_bars import Estimator, _bar, _session

    frame = _us(rsym=rsym)
    off = int(rsym)
    frame[off + 5], frame[off + 6] = "20261124", "000459"  # 10:04:59 New York, previous 5m bucket
    now = datetime(2026, 11, 23, 15, 5, 4, tzinfo=UTC)
    received_at = now - timedelta(seconds=2)
    stream = KisStream("fake", "fake", now=lambda: received_at)
    stream._codes[(US, "SOXL")] = "SOXL"
    stream._subs["SOXL"] = (US, "DAMSSOXL")
    socket = FakeSocket()

    class ChartPrices:
        async def candles(self, *_args):
            return {"source": "yahoo", "bars": [last]}

        async def quote(self, ticker):
            return kis_quote(ticker, stream._ticks[ticker])

    last = _bar(now.replace(minute=0, second=0))

    async def go():
        await socket.inbox.put(_frame(US, frame))
        await socket.inbox.put(EOFError())
        with pytest.raises(EOFError):
            await stream._read(socket)
        quote = await ChartPrices().quote("SOXL")
        assert quote.traded_at == "2026-11-23T15:04:59+00:00"
        assert quote.fetched_at == "2026-11-23T15:05:02+00:00"
        assert "traded_at" not in quote.to_dict()
        chart = LiveBars(ChartPrices(), Estimator("open"), _session("regular"), now=lambda: now)
        return await chart.get("SOXL", "5m")

    got = asyncio.run(go())
    assert got["state"] == "price_only" and got["bar"] == last and got["price"] == 31.25


def test_trade_timestamp_requires_a_complete_valid_date_for_both_frame_formats():
    kr = _kr()
    kr[33] = "20261123"
    assert kis_stream._parse_trades(_frame(KR, kr))[0][-1] == "2026-11-23T00:33:54+00:00"
    kr[33] = ""
    assert kis_stream._parse_trades(_frame(KR, kr))[0][-1] is None
    us = _us()
    us[5], us[6] = "20260230", "120000"
    assert kis_stream._parse_trades(_frame(US, us))[0][-1] is None


@pytest.mark.parametrize("symbol", ["NVDA", "SOXL"])
def test_a_late_execution_updates_receipt_status_without_rolling_back_the_quote(symbol):
    received = datetime(2026, 11, 23, 15, 5, 2, tzinfo=UTC)
    now = [received]
    published = []
    stream = KisStream("fake", "fake", now=lambda: now[0])
    stream.on_tick = lambda ticker, tick: published.append((ticker, tick))
    stream._codes[(US, symbol)] = symbol
    stream._subs[symbol] = (US, f"{'DNAS' if symbol == 'NVDA' else 'DAMS'}{symbol}")

    async def receive(hour, price):
        row = _us(symbol, price=price)
        row[5:7] = ["20261124", hour]
        socket = FakeSocket()
        await socket.inbox.put(_frame(US, row))
        await socket.inbox.put(EOFError())
        with pytest.raises(EOFError):
            await stream._read(socket)

    async def scenario():
        await receive("000501", "40")
        now[0] += timedelta(seconds=1)
        await receive("000459", "39")
        assert len(published) == 1
        ticker, tick = published[0]
        quote = kis_quote(ticker, stream._ticks[symbol])
        assert quote.price == tick.price == 40
        assert quote.traded_at == "2026-11-23T15:05:01+00:00"
        assert quote.fetched_at == received.isoformat()
        assert stream.status()["last_tick"]["US"] == now[0].isoformat()

        now[0] += timedelta(seconds=1)
        await receive("000501", "41")  # A different print can share the exchange's whole second.
        assert len(published) == 2 and stream._ticks[symbol].price == 41

        now[0] += timedelta(seconds=1)
        await receive("", "42")
        assert len(published) == 3 and stream._ticks[symbol].price == 42
        assert stream._ticks[symbol].traded_at is None

    asyncio.run(scenario())


@pytest.mark.parametrize("raw", ["1|H0STCNT0|001|cipher", "0|H0STCNT0|abc|x", "0|H0STCNT0|002|a^b^c",
                                 "0|H0STASP0|001|x", "garbage", _frame(KR, _kr(price="0"))])
def test_parse_ignores_encrypted_malformed_and_zero(raw):
    assert parse_frame(raw) == []


def test_only_plain_krx_and_us_symbols_stream():
    assert market_of("005930.KS") == "KR" and market_of("0091C0.KQ") == "KR"
    assert market_of("NVDA") == "US" and market_of("soxl") == "US"
    for t in ("^KS11", "BTC-USD", "KRW=X", "NQ=F", "BRK-B", "12345.KS", "TOOLONG"):
        assert market_of(t) is None


def test_off_without_both_keys():
    assert kis_stream.make(Settings(kis_app_key="", kis_app_secret="x"), None) is None
    assert kis_stream.make(Settings(kis_app_key="k", kis_app_secret=""), None) is None
    assert isinstance(kis_stream.make(Settings(kis_app_key="k", kis_app_secret="s"), None), KisStream)


# --- the connection -------------------------------------------------------------------------


class FakeSocket:
    def __init__(self):
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.sent: list[dict] = []
        self.pongs: list[bytes] = []

    async def recv(self):
        item = await self.inbox.get()
        if isinstance(item, Exception):
            raise item
        return item

    async def send(self, text):
        self.sent.append(json.loads(text))

    async def pong(self, data):
        self.pongs.append(data)

    def subs(self, tr_type="1"):
        return [m["body"]["input"]["tr_key"] for m in self.sent if m["header"]["tr_type"] == tr_type]


class Harness:
    def __init__(self, exchange="AMS", standing=None, now=REGULAR_SESSION):
        self.sockets: list[FakeSocket] = []
        self.approvals: list[dict] = []
        self.now = [1000.0]

        def handler(request: httpx.Request):
            self.approvals.append(json.loads(request.content))
            return httpx.Response(200, json={"approval_key": APPROVAL})

        async def exchange_of(ticker):
            return exchange

        self.stream = KisStream(APP_KEY, APP_SECRET, connect=self.connect,
                                http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
                                exchange_of=exchange_of, clock=lambda: self.now[0],
                                now=lambda: now,          # #238: the D key, whatever the day
                                standing=standing)

    def connect(self, url):
        harness = self

        class _Ctx:
            async def __aenter__(self):
                sock = FakeSocket()
                harness.sockets.append(sock)
                return sock

            async def __aexit__(self, *exc):
                return False

        return _Ctx()


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(kis_stream, "RECONCILE_SEC", 0.01)
    monkeypatch.setattr(kis_stream, "BACKOFF_START_SEC", 0.01)


async def _until(cond, timeout=10.0):
    deadline = time.monotonic() + timeout          # #213: by the clock, not a count of short sleeps
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        await asyncio.sleep(0.01)


def test_subscribes_on_demand_streams_trades_and_unsubscribes():
    async def go():
        h = Harness()
        task = asyncio.create_task(h.stream.run())
        await asyncio.sleep(0.05)
        assert not h.sockets                     # no demand, no connection
        h.stream.want("005930.KS")
        h.stream.want("SOXL")
        h.stream.want("^KS11")                   # not streamable: ignored
        await _until(lambda: h.sockets and len(h.sockets[0].subs()) == 2)
        sock = h.sockets[0]
        assert sorted(sock.subs()) == ["005930", "DAMSSOXL"]
        assert all(m["header"]["approval_key"] == APPROVAL and m["header"]["custtype"] == "P" for m in sock.sent)
        assert h.approvals == [{"grant_type": "client_credentials", "appkey": APP_KEY, "secretkey": APP_SECRET}]

        assert h.stream.latest("005930.KS") is None          # subscribed, nothing traded yet
        await sock.inbox.put(_frame(KR, _kr()))
        await sock.inbox.put(_frame(US, _us()))
        await _until(lambda: h.stream.latest("SOXL") is not None)
        assert h.stream.latest("005930.KS").price == 71900.0

        prices = PriceSource(MockBroker(), stream=h.stream)
        q = await prices.quote("005930.KS")
        assert (q.price, q.source, q.currency) == (71900.0, "kis", "KRW")
        assert (await prices.quote("SOXL")).currency == "USD"

        h.now[0] += kis_stream.WANT_SEC - 5
        h.stream.want("SOXL")                    # still watched; the KR one lapses
        h.now[0] += 10
        await _until(lambda: sock.subs("2") == ["005930"])
        assert h.stream.latest("005930.KS") is None and h.stream.latest("SOXL") is not None
        task.cancel()

    asyncio.run(go())


def test_pingpong_is_answered_and_refusal_stops_asking():
    async def go():
        h = Harness()
        task = asyncio.create_task(h.stream.run())
        h.stream.want("NVDA")
        await _until(lambda: h.sockets and h.sockets[0].subs())
        sock = h.sockets[0]
        ping = json.dumps({"header": {"tr_id": "PINGPONG", "datetime": "20261106093000"}})
        await sock.inbox.put(ping)
        await _until(lambda: sock.pongs)
        assert sock.pongs == [ping.encode()]

        await sock.inbox.put(json.dumps({"header": {"tr_id": US, "tr_key": "DAMSNVDA"},
                                         "body": {"rt_cd": "1", "msg1": "MAX SUBSCRIBE OVER"}}))
        await asyncio.sleep(0.1)
        assert sock.subs() == ["DAMSNVDA"]       # not asked again while refused
        assert h.stream.status()["subscribed"] == 0
        task.cancel()

    asyncio.run(go())


def test_no_exchange_keeps_polling():
    async def go():
        h = Harness(exchange=None)
        task = asyncio.create_task(h.stream.run())
        h.stream.want("ABCD")
        await _until(lambda: h.sockets)
        await asyncio.sleep(0.05)
        assert h.sockets[0].sent == [] and h.stream.latest("ABCD") is None
        task.cancel()

    asyncio.run(go())


def test_reconnects_resubscribes_and_reuses_the_approval_key(caplog):
    async def go():
        h = Harness()
        task = asyncio.create_task(h.stream.run())
        h.stream.want("005930.KS")
        await _until(lambda: h.sockets and h.sockets[0].subs())
        await h.sockets[0].inbox.put(_frame(KR, _kr()))
        await _until(lambda: h.stream.latest("005930.KS") is not None)
        await h.sockets[0].inbox.put(ConnectionError(f"boom {APPROVAL}"))
        await _until(lambda: not h.stream.connected or len(h.sockets) > 1)
        assert h.stream.latest("005930.KS") is None          # a dead socket never answers
        h.stream.want("005930.KS")
        await _until(lambda: len(h.sockets) == 2 and h.sockets[1].subs())
        assert h.sockets[1].subs() == ["005930"]
        assert len(h.approvals) == 1
        task.cancel()

    with caplog.at_level(logging.DEBUG, logger="desk.broker.kis_stream"):
        asyncio.run(go())
    text = caplog.text
    assert "ConnectionError" in text
    for secret in (APP_KEY, APP_SECRET, APPROVAL):
        assert secret not in text


def test_us_regular_subscription_requires_evidence_and_recovers_quote_source(monkeypatch):
    exchanges = {"NVDA": "NMS", "SOXL": "PCX", "IBM": "NYQ"}
    monkeypatch.setattr("yfinance.Ticker", lambda ticker: SimpleNamespace(fast_info={"exchange": exchanges[ticker]}))

    async def no_shared_cache(*_args):
        return None

    monkeypatch.setattr("desk.prices.shared_cache.aget", no_shared_cache)
    monkeypatch.setattr("desk.prices.shared_cache.aput", no_shared_cache)

    class PollingBroker(MockBroker):
        async def quote(self, symbol):
            return 100.0, "USD"

    async def go():
        h = Harness()

        async def exchange_of(ticker):
            return kis_stream.yahoo_exchange(ticker)

        async def flush(socket):
            before = len(socket.pongs)
            await socket.inbox.put('{"header":{"tr_id":"PINGPONG"}}')
            await _until(lambda: len(socket.pongs) > before)

        h.stream._exchange_of = exchange_of
        assert kis_stream.yahoo_exchange("IBM") == "NYS"
        for ticker in ("NVDA", "SOXL"):
            h.stream.want(ticker)
        task = asyncio.create_task(h.stream.run())
        prices = PriceSource(PollingBroker(), stream=h.stream)
        try:
            await _until(lambda: h.sockets and len(h.sockets[0].subs()) == 2)
            first = h.sockets[0]
            assert sorted(first.subs()) == ["DAMSSOXL", "DNASNVDA"]
            assert h.stream.status()["subscribed"] == 0
            assert not h.stream.subscribed("NVDA")
            assert (await prices.quote("NVDA")).source == "mock"

            await first.inbox.put(_ack(US, "DNYSNVDA"))
            await first.inbox.put(_ack(US, "DAMSSOXL", "UNSUBSCRIBE SUCCESS"))
            await first.inbox.put(_frame(US, ["RBAQNVDA", *_us("NVDA", "99")]))
            await first.inbox.put(_frame(US, ["DNASNVDA", *_us("SOXL", "98")]))
            await flush(first)
            assert h.stream.status()["tickers"] == []
            assert h.stream.status()["last_tick"]["US"] is None

            await first.inbox.put(_ack(US, "DNASNVDA"))
            await flush(first)
            assert h.stream.status()["tickers"] == ["NVDA"]
            assert (await prices.quote("NVDA")).source == "mock"  # ACK without a price
            await first.inbox.put(_frame(US, ["DNASNVDA", *_us("NVDA", "101")]))
            await first.inbox.put(_frame(US, _us("SOXL", "31")))     # symbol-only provider frame
            await flush(first)
            assert h.stream.status()["tickers"] == ["NVDA", "SOXL"]
            assert ((await prices.quote("NVDA")).price, (await prices.quote("SOXL")).source) == (101, "kis")

            await first.inbox.put(ConnectionError("synthetic drop"))
            await _until(lambda: len(h.sockets) == 2 and len(h.sockets[1].subs()) == 2)
            second = h.sockets[1]
            assert sorted(second.subs()) == sorted(first.subs()) and len(h.approvals) == 1
            assert h.stream.status()["tickers"] == []
            assert [(await prices.quote(t)).source for t in ("NVDA", "SOXL")] == ["mock", "mock"]
            await second.inbox.put(json.dumps({"header": {"tr_id": US, "tr_key": "DAMSSOXL"},
                                                "body": {"rt_cd": "1", "msg1": "ALREADY IN SUBSCRIBE"}}))
            await flush(second)
            assert h.stream.status()["tickers"] == ["SOXL"] and h.stream.status()["refused"] == []
            await second.inbox.put(_frame(US, ["DNASNVDA", *_us("NVDA", "102")]))
            await second.inbox.put(_frame(US, ["DAMSSOXL", *_us("SOXL", "32")]))
            await flush(second)
            assert h.stream.status()["tickers"] == ["NVDA", "SOXL"]
            quotes = [await prices.quote(t) for t in ("NVDA", "SOXL")]
            assert [(quote.source, quote.price) for quote in quotes] == [("kis", 102), ("kis", 32)]
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await h.stream._http.aclose()

    asyncio.run(go())


def test_failed_approval_is_not_retried_in_a_loop(caplog):
    async def go():
        calls = []

        def handler(request):
            calls.append(1)
            return httpx.Response(403, json={"error_description": "bad key"})

        now = [0.0]
        stream = KisStream(APP_KEY, APP_SECRET, connect=lambda url: None,
                           http=httpx.AsyncClient(transport=httpx.MockTransport(handler)), clock=lambda: now[0])
        task = asyncio.create_task(stream.run())
        stream.want("NVDA")
        await asyncio.sleep(0.3)                 # several backoff rounds, clock frozen
        assert calls == [1] and not stream.connected
        task.cancel()

    with caplog.at_level(logging.DEBUG, logger="desk.broker.kis_stream"):
        asyncio.run(go())
    assert APP_SECRET not in caplog.text and APP_KEY not in caplog.text


def test_live_frame_fast_round_carries_the_quote_only():
    async def go():
        h = Harness()
        task = asyncio.create_task(h.stream.run())
        prices = PriceSource(MockBroker(), stream=h.stream)
        assert live.watch(prices, "005930.KS") is False      # asked, nothing yet
        await _until(lambda: h.sockets and h.sockets[0].subs())
        await h.sockets[0].inbox.put(_frame(KR, _kr(price="72000")))
        await _until(lambda: live.watch(prices, "005930.KS"))
        out = await live.frame(prices, "005930.KS", bars=False)
        assert out["quote"]["source"] == "kis" and out["quote"]["price"] == 72000.0 and "bars" not in out
        task.cancel()

    asyncio.run(go())
    assert live.watch(PriceSource(MockBroker()), "005930.KS") is False   # no stream: polling


def test_rsym_is_told_by_its_shape_not_the_record_size():
    extra = _us() + ["X"]                       # 26 columns, but no RSYM in front
    assert parse_frame(_frame(US, extra)) == [(US, "SOXL", 31.25, -2.1)]


def test_make_refuses_plain_http_for_the_keys_and_quiets_websockets_debug():
    assert kis_stream.make(Settings(kis_app_key="k", kis_app_secret="s", kis_rest_url="http://x:9443"), None) is None
    assert kis_stream.make(Settings(kis_app_key="k", kis_app_secret="s", kis_ws_url="https://x"), None) is None
    logging.getLogger("websockets").setLevel(logging.NOTSET)
    assert kis_stream.make(Settings(kis_app_key="k", kis_app_secret="s"), None) is not None
    assert logging.getLogger("websockets").level == logging.INFO
    assert "s-secret" not in repr(Settings(kis_app_key="k-secret", kis_app_secret="s-secret"))
    assert "k-secret" not in repr(Settings(kis_app_key="k-secret", kis_app_secret="s-secret"))


def test_a_stale_trade_is_not_served():
    async def go():
        h = Harness()
        task = asyncio.create_task(h.stream.run())
        h.stream.want("005930.KS")
        await _until(lambda: h.sockets and h.sockets[0].subs())
        await h.sockets[0].inbox.put(_frame(KR, _kr()))
        await _until(lambda: h.stream.latest("005930.KS") is not None)
        h.now[0] += kis_stream.FRESH_SEC + 1
        h.stream.want("005930.KS")
        assert h.stream.latest("005930.KS") is None          # the caller polls Toss instead
        task.cancel()

    asyncio.run(go())


def test_one_krx_code_is_subscribed_once():
    async def go():
        h = Harness()
        task = asyncio.create_task(h.stream.run())
        h.stream.want("005930.KS")
        h.stream.want("005930.KQ")
        await _until(lambda: h.sockets and h.sockets[0].subs())
        await asyncio.sleep(0.05)
        assert h.sockets[0].subs() == ["005930"]
        task.cancel()

    asyncio.run(go())


def test_idle_closes_the_socket_and_the_next_watch_reopens_it():
    async def go():
        h = Harness()
        task = asyncio.create_task(h.stream.run())
        h.stream.want("005930.KS")
        await _until(lambda: h.sockets and h.sockets[0].subs())
        h.now[0] += kis_stream.WANT_SEC + 1
        await _until(lambda: h.sockets[0].subs("2") == ["005930"])
        h.now[0] += kis_stream.IDLE_SEC + 1
        await _until(lambda: not h.stream.connected)
        assert not h.stream._demand.is_set() and len(h.sockets) == 1
        h.stream.want("005930.KS")
        await _until(lambda: len(h.sockets) == 2 and h.sockets[1].subs())
        assert len(h.approvals) == 1                          # the key is reused
        task.cancel()

    asyncio.run(go())


def test_a_refused_approval_key_reconnects_with_a_new_one():
    async def go():
        h = Harness()
        task = asyncio.create_task(h.stream.run())
        h.stream.want("NVDA")
        await _until(lambda: h.sockets and h.sockets[0].subs())
        await h.sockets[0].inbox.put(json.dumps({"header": {"tr_id": US, "tr_key": "DAMSNVDA"},
                                                 "body": {"rt_cd": "1", "msg1": "invalid approval : NOT FOUND"}}))
        await _until(lambda: not h.stream.connected)
        h.now[0] += kis_stream.APPROVAL_MIN_GAP_SEC + 1
        h.stream.want("NVDA")
        await _until(lambda: len(h.sockets) == 2 and h.sockets[1].subs())
        assert len(h.approvals) == 2 and h.sockets[1].subs() == ["DAMSNVDA"]
        task.cancel()

    asyncio.run(go())


def test_failures_stop_once_nobody_watches():
    async def go():
        calls = []

        def handler(request):
            calls.append(1)
            return httpx.Response(403, json={})

        now = [0.0]
        stream = KisStream(APP_KEY, APP_SECRET, connect=lambda url: None,
                           http=httpx.AsyncClient(transport=httpx.MockTransport(handler)), clock=lambda: now[0])
        task = asyncio.create_task(stream.run())
        stream.want("NVDA")
        await _until(lambda: calls)
        now[0] += kis_stream.WANT_SEC + kis_stream.APPROVAL_MIN_GAP_SEC + 1
        await _until(lambda: not stream._demand.is_set())
        await asyncio.sleep(0.1)
        assert calls == [1] and not stream._demand.is_set()
        task.cancel()

    asyncio.run(go())


# --- #143 status ----------------------------------------------------------------------------

def test_status_shows_last_trade_per_market_refusals_and_drops_but_no_keys():
    async def go():
        h = Harness()
        task = asyncio.create_task(h.stream.run())
        empty = h.stream.status()
        assert empty["last_tick"] == {"KR": None, "US": None} and empty["last_drop"] is None
        h.stream.want("005930.KS")
        h.stream.want("SOXL")
        h.stream.want("NVDA")
        await _until(lambda: h.sockets and len(h.sockets[0].subs()) == 3)
        sock = h.sockets[0]
        await sock.inbox.put(_frame(KR, _kr()))
        await _until(lambda: h.stream.status()["last_tick"]["KR"] is not None)
        assert h.stream.status()["last_tick"]["US"] is None              # US not traded yet
        await sock.inbox.put(_frame(US, _us()))
        await _until(lambda: h.stream.status()["last_tick"]["US"] is not None)
        await sock.inbox.put(json.dumps({"header": {"tr_id": US, "tr_key": "DAMSNVDA"},
                                         "body": {"rt_cd": "1", "msg1": "MAX SUBSCRIBE OVER"}}))
        await _until(lambda: h.stream.status()["refused"] == ["NVDA"])
        s = h.stream.status()
        assert s["connected"] and s["tickers"] == ["005930.KS", "SOXL"] and s["connected_at"]
        assert s["approval_refused_at"] is None

        await sock.inbox.put(ConnectionError(f"boom {APPROVAL}"))
        await _until(lambda: h.stream.status()["last_drop"] is not None)
        s = h.stream.status()
        assert s["last_drop"]["error"] == "ConnectionError" and s["last_tick"]["KR"]   # kept across the drop
        text = json.dumps(s)
        for secret in (APP_KEY, APP_SECRET, APPROVAL):
            assert secret not in text
        assert s["connected_at"] is None or h.stream.connected   # only for the live session

        # a refused approval key stays visible after the reconnect resets the flag
        h.stream.want("005930.KS")
        await _until(lambda: len(h.sockets) >= 2 and h.sockets[-1].subs())
        await h.sockets[-1].inbox.put(json.dumps({"header": {"tr_id": KR, "tr_key": "005930"},
                                                  "body": {"rt_cd": "1", "msg1": "invalid approval key"}}))
        await _until(lambda: h.stream.status()["approval_refused_at"] is not None)
        await _until(lambda: h.stream.status()["last_drop"]["error"] == "ApprovalError")
        task.cancel()

    asyncio.run(go())


def test_a_planned_key_rotation_is_not_recorded_as_a_drop():
    async def go():
        h = Harness()
        task = asyncio.create_task(h.stream.run())
        h.stream.want("005930.KS")
        await _until(lambda: h.sockets and h.sockets[0].subs())
        h.now[0] += kis_stream.APPROVAL_TTL_SEC + 1
        h.stream.want("005930.KS")
        await _until(lambda: len(h.sockets) >= 2)
        assert h.stream.status()["last_drop"] is None
        task.cancel()

    asyncio.run(go())


def test_status_api_needs_the_owners_session_and_never_returns_keys(db_url):
    from datetime import timedelta

    from fastapi.testclient import TestClient

    from desk.api import create_app
    from desk.auth import Auth
    from desk.db import make_engine
    from desk.runner import make_fake_runner

    def client_for(**keys):
        app = create_app(Settings(database_url=db_url, fake_runs=True, fake_delay=0, **keys), runner=make_fake_runner(0))
        return TestClient(app, base_url="https://testserver")

    first = client_for()                        # migrates the database
    engine = make_engine(db_url)
    auth = Auth(engine, timedelta(hours=1), timedelta(hours=1))
    auth.create_user("owner", "correct horse battery")
    auth.create_user("second", "correct horse battery")
    engine.dispose()
    with first as client:
        assert client.get("/api/live/kis").status_code == 401
        client.post("/api/auth/login", json={"username": "owner", "password": "correct horse battery"})
        assert client.get("/api/live/kis").json() == {"enabled": False}
    with client_for(kis_app_key=APP_KEY, kis_app_secret=APP_SECRET) as client:
        client.post("/api/auth/login", json={"username": "owner", "password": "correct horse battery"})
        body = client.get("/api/live/kis")
        assert body.status_code == 200 and body.json()["enabled"] is True and body.json()["connected"] is False
        assert APP_KEY not in body.text and APP_SECRET not in body.text and APPROVAL not in body.text
        # #1221 the subscribed tickers are every screen's reads, the owner's holdings among them
        client.post("/api/auth/logout")
        client.post("/api/auth/login", json={"username": "second", "password": "correct horse battery"})
        denied = client.get("/api/live/kis")
        assert denied.status_code == 403 and "tickers" not in denied.text
        assert denied.headers["cache-control"] == "private, no-store"


# --- #238: the US sessions and the overnight (KIS day market) key ----------------------------------

@pytest.mark.parametrize("utc,expected", [
    ("2026-11-09T07:49:00", "overnight"),   # Monday 16:49 KST = 02:49 New York
    ("2026-11-09T10:00:00", "pre"),         # 05:00 New York
    ("2026-11-09T15:00:00", "regular"),
    ("2026-11-09T22:00:00", "post"),        # 17:00 New York
    ("2026-11-10T02:00:00", "overnight"),   # Monday 21:00 New York
    ("2026-11-07T03:00:00", None),          # Friday 22:00 New York: no overnight into Saturday
    ("2026-11-08T12:00:00", None),          # Sunday 07:00 New York
    ("2026-11-09T01:30:00", "overnight"),   # Sunday 20:30 New York: the week opens
])
def test_us_session_by_the_new_york_clock(utc, expected):
    assert kis_stream.us_session(datetime.fromisoformat(utc).replace(tzinfo=UTC)) == expected


def test_the_overnight_session_subscribes_the_day_market_and_rekeys_when_it_ends():
    async def go():
        h = Harness(exchange="AMS")
        wall = [datetime(2026, 11, 9, 7, 49, tzinfo=UTC)]        # overnight
        h.stream._now = lambda: wall[0]
        task = asyncio.create_task(h.stream.run())
        h.stream.want("SOXL")
        await _until(lambda: h.sockets and h.sockets[0].subs() == ["RBAASOXL"])
        sock = h.sockets[0]
        await sock.inbox.put(_frame(US, _us()))
        await _until(lambda: h.stream.latest("SOXL") is not None)

        wall[0] = datetime(2026, 11, 9, 10, 0, tzinfo=UTC)       # pre-market: back on the D key
        h.stream.want("SOXL")
        await _until(lambda: sock.subs() == ["RBAASOXL", "DAMSSOXL"])
        assert sock.subs("2") == ["RBAASOXL"]
        task.cancel()

    asyncio.run(go())



# --- #677 the pre-open hour's standing subscriptions -------------------------------------------------

KST = timezone(timedelta(hours=9))


def _index(code="0001", hhmmss="084500", index="2650.12", sign="5", change="12.30", rate="0.46", size=30):
    f = [""] * size
    f[0], f[1], f[2], f[3], f[4], f[9] = code, hhmmss, index, sign, change, rate
    return f


def _nxt(code="005930", hhmmss="081500", price="72300", sign="2", change="400", rate="0.56"):
    f = [""] * 46
    f[0], f[1], f[2], f[3], f[4], f[5] = code, hhmmss, price, sign, change, rate
    return f


def test_expected_frames_read_the_first_fields_whatever_the_record_size():
    got = parse_expected(_frame(INDEX_EXP, _index(size=30), _index("1001", index="871.5", sign="2", size=30)))
    assert [(e["code"], e["price"], e["change"], e["rate"]) for e in got] == [
        ("0001", 2650.12, -12.3, -0.46), ("1001", 871.5, 12.3, 0.46)]      # 5 = down: the sign is KIS' own field
    assert parse_expected(_frame(INDEX_EXP, _index(size=15)))[0]["price"] == 2650.12   # the older 15-field sample
    nxt = parse_expected(_frame(NXT_EXP, _nxt()))
    assert nxt == [{"tr_id": NXT_EXP, "code": "005930", "hhmmss": "081500", "price": 72300.0, "change": 400.0,
                    "rate": 0.56}]
    assert parse_expected(_frame(KR, _kr())) == [] and parse_frame(_frame(NXT_EXP, _nxt())) == []
    assert parse_expected(_frame(INDEX_EXP, _index()[:8])) == [] and parse_expected("0|H0UPANC0|x|1^2") == []
    assert parse_expected(_frame(NXT_EXP, _nxt(sign="3", change="0", rate="0")))[0]["change"] == 0.0


def test_the_standing_hour_is_the_hour_before_a_krx_bell():
    thu = date(2026, 11, 12)
    at = lambda d, h, m: datetime(d.year, d.month, d.day, h, m, tzinfo=KST)
    assert kis_stream.standing_targets(at(thu, 7, 59)) == {}
    held = kis_stream.standing_targets(at(thu, 8, 0))
    assert held == {"index:kospi": (INDEX_EXP, "0001"), "index:kosdaq": (INDEX_EXP, "1001"),
                    "nxt:005930": (NXT_EXP, "005930"), "nxt:000660": (NXT_EXP, "000660")}
    assert kis_stream.standing_targets(at(thu, 8, 59)) == held and kis_stream.standing_targets(at(thu, 9, 0)) == {}
    assert kis_stream.standing_targets(at(date(2026, 11, 14), 8, 30)) == {}            # a Saturday
    csat = date(2026, 11, 19)                                                          # the bell at 10:00
    assert kis_stream.standing_targets(at(csat, 8, 30)) == {} and kis_stream.standing_targets(at(csat, 9, 30)) == held
    assert kis_stream.standing_targets(at(thu, 8, 30), is_open=lambda m, d: False) == {}   # a KRX holiday


def test_the_standing_ones_connect_without_a_watcher_take_their_seats_and_go_at_the_bell(monkeypatch):
    monkeypatch.setattr(kis_stream, "MAX_SUBS", 5)
    hour = [True]
    targets = kis_stream.standing_targets(datetime(2026, 11, 12, 8, 30, tzinfo=KST))

    async def go():
        h = Harness(standing=lambda now: targets if hour[0] else {}, now=datetime(2026, 11, 12, 8, 30, tzinfo=KST))
        task = asyncio.create_task(h.stream.run())
        await _until(lambda: h.sockets and len(h.sockets[0].subs()) == 4)        # nobody watches: still connects
        sock = h.sockets[0]
        assert sorted(sock.subs()) == ["0001", "000660", "005930", "1001"]
        assert {m["body"]["input"]["tr_id"] for m in sock.sent} == {INDEX_EXP, NXT_EXP}
        for t in ("005930.KS", "000660.KS", "SOXL"):
            h.stream.want(t)
        await _until(lambda: len(sock.subs()) == 5)
        quote = sock.sent[-1]["body"]["input"]
        await sock.inbox.put(_ack(quote["tr_id"], quote["tr_key"]))
        await _until(lambda: h.stream.status()["subscribed"] == 1)               # 5 seats - 4 standing
        assert h.stream.status()["standing"] == ["index:kosdaq", "index:kospi", "nxt:000660", "nxt:005930"]

        await sock.inbox.put(_frame(INDEX_EXP, _index(), _index("1001", index="871.5", sign="2")))
        await sock.inbox.put(_frame(NXT_EXP, _nxt(), _nxt("000660", price="181000", sign="5", change="1500",
                                                          rate="0.82")))
        await _until(lambda: (h.stream.expected("kospi") or {}).get("stocks") and len(h.stream.expected("kospi")["stocks"]) == 2)
        kospi = h.stream.expected("kospi")
        assert kospi["index"]["price"] == 2650.12 and kospi["index"]["rate"] == -0.46 and kospi["index"]["time"] == "084500"
        assert [(s["name"], s["price"], s["change"]) for s in kospi["stocks"]] == [
            ("삼성전자", 72300.0, 400.0), ("SK하이닉스", 181000.0, -1500.0)]
        assert h.stream.expected("kosdaq") == {"index": h.stream.expected("kosdaq")["index"], "stocks": []}
        assert h.stream.expected("kosdaq")["index"]["price"] == 871.5

        hour[0] = False                                                          # the bell
        await _until(lambda: sorted(sock.subs("2")) == ["0001", "000660", "005930", "1001"])
        await _until(lambda: len(sock.subs()) == 7)
        for request in (m["body"]["input"] for m in sock.sent[-2:]):
            await sock.inbox.put(_ack(request["tr_id"], request["tr_key"]))
        await _until(lambda: len(h.stream.status()["tickers"]) == 3)             # the seats go back to the pages
        assert h.stream.expected("kospi")["index"]["price"] == 2650.12           # the day's last value stays
        assert h.stream.status()["standing"] == []
        task.cancel()

    asyncio.run(go())


def test_entering_the_standing_hour_on_a_full_socket_releases_slots_first(monkeypatch):
    monkeypatch.setattr(kis_stream, "MAX_SUBS", 4)
    ts = datetime(2026, 11, 12, 8, 30, tzinfo=KST)
    targets = kis_stream.standing_targets(ts)

    async def go():
        hour = False
        h = Harness(standing=lambda now: targets if hour else {}, now=ts)
        for ticker in ("005930.KS", "000660.KS", "005380.KS", "035420.KS"):
            h.stream.want(ticker)
        task = asyncio.create_task(h.stream.run())
        try:
            await _until(lambda: h.sockets and len(h.sockets[0].subs()) == 4)
            sock = h.sockets[0]
            hour = True
            await _until(lambda: len(sock.sent) == 12)
            assert [m["header"]["tr_type"] for m in sock.sent] == ["1"] * 4 + ["2"] * 4 + ["1"] * 4
            assert {m["body"]["input"]["tr_id"] for m in sock.sent[-4:]} == {INDEX_EXP, NXT_EXP}
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(go())


@pytest.mark.parametrize(("tr_id", "has_standing", "refused_quote", "refused_standing"), [
    (None, True, False, False),
    (None, False, True, False),
    (KR, True, True, False),
    (NXT_EXP, True, False, True),
    (NXT_EXP, False, False, False),
])
def test_refusal_is_applied_only_to_the_identified_channel(tr_id, has_standing, refused_quote, refused_standing):
    ts = datetime(2026, 11, 12, 8, 30, tzinfo=KST)
    targets = {"nxt:005930": (NXT_EXP, "005930")} if has_standing else {}

    async def go():
        h = Harness(standing=lambda now: targets, now=ts)
        h.stream.want("005930.KS")
        task = asyncio.create_task(h.stream.run())
        try:
            await _until(lambda: h.sockets and len(h.sockets[0].subs()) == 1 + has_standing)
            sock = h.sockets[0]
            await sock.inbox.put(_ack(KR, "005930"))
            header = {"tr_key": "005930"}
            if tr_id is not None:
                header["tr_id"] = tr_id
            await sock.inbox.put(json.dumps({"header": header, "body": {"rt_cd": "1", "msg1": "INVALID tr_key"}}))
            await sock.inbox.put('{"header":{"tr_id":"PINGPONG"}}')
            await _until(lambda: sock.pongs)
            status = h.stream.status()
            assert status["refused"] == (["005930.KS"] if refused_quote else [])
            assert status["tickers"] == ([] if refused_quote else ["005930.KS"])
            assert status["standing"] == (["nxt:005930"] if has_standing and not refused_standing else [])
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(go())


def test_a_refused_standing_code_is_not_asked_again_this_hour_and_the_rest_stay():
    targets = kis_stream.standing_targets(datetime(2026, 11, 12, 8, 30, tzinfo=KST))

    async def go():
        h = Harness(standing=lambda now: targets, now=datetime(2026, 11, 12, 8, 30, tzinfo=KST))
        task = asyncio.create_task(h.stream.run())
        await _until(lambda: h.sockets and len(h.sockets[0].subs()) == 4)
        sock = h.sockets[0]
        await sock.inbox.put(json.dumps({"header": {"tr_id": INDEX_EXP, "tr_key": "1001"},
                                         "body": {"rt_cd": "1", "msg1": "INVALID tr_key"}}))
        await _until(lambda: "index:kosdaq" not in h.stream.status()["standing"])
        await asyncio.sleep(0.1)
        assert sock.subs().count("1001") == 1 and len(h.stream.status()["standing"]) == 3
        assert h.stream.connected
        task.cancel()

    asyncio.run(go())


def test_yesterdays_expected_values_are_not_served():
    async def go():
        day = [datetime(2026, 11, 12, 8, 30, tzinfo=KST)]
        targets = kis_stream.standing_targets(day[0])
        h = Harness(standing=lambda now: targets)
        h.stream._now = lambda: day[0]
        task = asyncio.create_task(h.stream.run())
        await _until(lambda: h.sockets and len(h.sockets[0].subs()) == 4)
        await h.sockets[0].inbox.put(_frame(INDEX_EXP, _index()))
        await _until(lambda: h.stream.expected("kospi") is not None)
        day[0] += timedelta(days=1)
        assert h.stream.expected("kospi") is None
        task.cancel()

    asyncio.run(go())


def test_a_guests_request_neither_wants_nor_reads_the_feed():
    """#1230 a request that is not the owner's (desk.view) takes no seat (MAX_WANTED, MAX_SUBS) and never learns
    which tickers trade here - another screen's subscriptions, the owner's among them. The owner's request and the
    desk's own work do as before."""
    from desk import view

    async def go():
        h = Harness()
        task = asyncio.create_task(h.stream.run())
        h.stream.want("005930.KS")
        await _until(lambda: h.sockets and h.sockets[0].subs())
        await h.sockets[0].inbox.put(_frame(KR, _kr()))
        await _until(lambda: h.stream.latest("005930.KS") is not None)

        async def guest():
            view.GUEST.set(True)
            h.stream.want("SOXL")
            return h.stream.latest("005930.KS"), h.stream.subscribed("005930.KS"), dict(h.stream._wanted)

        seen = await asyncio.create_task(guest())
        owner = h.stream.latest("005930.KS") is not None, h.stream.subscribed("005930.KS")
        task.cancel()
        return seen, owner

    (latest, subscribed, wanted), owner = asyncio.run(go())
    assert (latest, subscribed) == (None, False) and list(wanted) == ["005930.KS"]
    assert owner == (True, True)
