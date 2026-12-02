import asyncio
import json
from datetime import timedelta

import httpx
from fastapi.testclient import TestClient

from desk.api import create_app
from desk.auth import COOKIE, Auth
from desk.broker import Holding, MockBroker
from desk.broker.kis_stream import Tick
from desk.db import make_engine
from desk.portfolio import FX_TTL_SEC, HOLDINGS_TTL_SEC, SNAPSHOT_TTL_SEC, Portfolio, totals, value_row
from desk.prices import QUOTE_TTL_SEC, PriceSource, Quote
from desk.runner import make_fake_runner
from desk.settings import Settings
from tests.test_api import OWNER, PASSWORD
from tests.test_prices import Clock, _toss

NVDA = Holding("NVDA", "NVDA", "NVIDIA", "US", "USD", 12, 168.4, 181.2)
SAMSUNG = Holding("005930", "005930.KS", "삼성전자", "KR", "KRW", 40, 71200, 74800)


class Book(MockBroker):
    """Mock holdings plus switchable live prices and rate."""

    name = "toss"

    def __init__(self, prices=None, fx=1400.0):
        self.prices = dict(prices or {"NVDA": 190.0, "005930": 75000.0})
        self.fx, self.fail_holdings, self.calls = fx, False, {"holdings": 0, "fx": 0}

    async def holdings(self):
        self.calls["holdings"] += 1
        if self.fail_holdings:
            raise ConnectionError("403 not an allowed IP")
        return [NVDA, SAMSUNG]

    async def quote(self, symbol):
        price = self.prices.get(symbol)
        if price is None:
            raise ConnectionError(f"no price for {symbol}")
        return price, None

    async def usd_krw(self):
        self.calls["fx"] += 1
        if self.fx is None:
            raise ConnectionError("rate down")
        return self.fx


def _no_yahoo(*_):
    raise ConnectionError("yahoo down")


def _book(broker, clock=None, yahoo_fx=_no_yahoo):
    clock = clock or Clock()
    prices = PriceSource(broker, yahoo_quote=_no_yahoo, clock=clock)
    return Portfolio(broker, prices, yahoo_fx=yahoo_fx, clock=clock), clock


def test_us_holding_converts_at_the_rate_in_the_response():
    row = value_row(NVDA, 190.0, 1400.0)
    assert row["value"] == {"krw": 3_192_000.0, "usd": 2280.0}             # 12 x 190 x 1400
    assert row["cost"] == {"krw": round(12 * 168.4 * 1400), "usd": 2020.8}
    assert row["pnl"]["usd"] == 259.2 and row["pnl_rate"] == 12.83
    kr = value_row(SAMSUNG, 75000.0, 1400.0)
    assert kr["value"] == {"krw": 3_000_000.0, "usd": round(3_000_000 / 1400, 2)}
    assert kr["pnl"]["krw"] == 152_000.0 and kr["pnl_rate"] == 5.34


def test_totals_are_the_sum_of_the_rows():
    snap = asyncio.run(_book(Book())[0].snapshot())
    rows = snap["holdings"]
    total = snap["total"]
    assert total["krw"] == sum(r["value"]["krw"] for r in rows)
    assert total["usd"] == round(sum(r["value"]["usd"] for r in rows), 2)
    assert total["pnl_krw"] == sum(r["pnl"]["krw"] for r in rows)
    cost_krw = sum(r["cost"]["krw"] for r in rows)
    assert total["pnl_rate"] == round(total["pnl_krw"] / cost_krw * 100, 2)
    assert snap["fx"]["usd_krw"] == 1400.0 and snap["fx"]["source"] == "toss"
    assert [r["symbol"] for r in snap["groups"]["US"]] == ["NVDA"]
    assert [r["symbol"] for r in snap["groups"]["KR"]] == ["005930"]
    nvda = snap["groups"]["US"][0]
    assert nvda["last_price"] == 190.0 and nvda["price_source"] == "toss"   # live price, not Holding.last_price
    assert nvda["value"]["krw"] == round(nvda["value"]["usd"] * snap["fx"]["usd_krw"])
    assert snap["error"] is None


def test_without_any_rate_krw_totals_are_left_empty():
    assert totals([value_row(NVDA, 190.0, None), value_row(SAMSUNG, 75000.0, None)])["krw"] is None


def test_failed_price_and_rate_keep_the_last_values_and_say_so():
    broker = Book()
    book, clock = _book(broker)
    first = asyncio.run(book.snapshot())
    broker.prices.pop("NVDA")
    broker.fx = None
    clock.t += max(QUOTE_TTL_SEC, FX_TTL_SEC) + 1
    second = asyncio.run(book.snapshot())
    assert second["fx"] == first["fx"]
    assert second["groups"]["US"][0]["last_price"] == 190.0
    assert second["total"]["krw"] == first["total"]["krw"]
    assert "price NVDA" in second["error"] and "fx" in second["error"]


def test_rate_falls_back_to_yahoo():
    broker = Book(fx=None)
    book, _ = _book(broker, yahoo_fx=lambda: 1390.25)
    snap = asyncio.run(book.snapshot())
    assert snap["fx"]["usd_krw"] == 1390.25 and snap["fx"]["source"] == "yahoo" and snap["error"] is None


def test_holdings_outage_keeps_the_last_book():
    broker = Book()
    book, clock = _book(broker)
    first = asyncio.run(book.snapshot())
    broker.fail_holdings = True
    clock.t += HOLDINGS_TTL_SEC + 1
    second = asyncio.run(book.snapshot())
    assert len(second["holdings"]) == 2 and second["total"]["krw"] == first["total"]["krw"]
    assert second["error"].startswith("holdings:")


def test_streams_share_cached_calls():
    broker = Book()
    book, clock = _book(broker)

    async def many():
        await asyncio.gather(*(book.snapshot() for _ in range(5)))
    asyncio.run(many())
    assert broker.calls == {"holdings": 1, "fx": 1}
    clock.t += SNAPSHOT_TTL_SEC + 0.1      # new snapshot, but holdings and rate are still fresh
    asyncio.run(book.snapshot())
    assert broker.calls == {"holdings": 1, "fx": 1}


def test_toss_rate_uses_the_mid_rate():
    def handler(request):
        assert request.url.path == "/api/v1/exchange-rate"
        assert dict(request.url.params) == {"baseCurrency": "USD", "quoteCurrency": "KRW"}
        return httpx.Response(200, json={"result": {
            "baseCurrency": "USD", "quoteCurrency": "KRW", "rate": "1380.5", "midRate": "1375",
            "basisPoint": "40", "rateChangeType": "UP",
            "validFrom": "2026-03-25T09:30:00+09:00", "validUntil": "2026-03-25T09:31:00+09:00"}})
    assert asyncio.run(_toss(handler).usd_krw()) == 1375.0


# --- #1230 the account's own price source: the holdings' quotes in one read ------------------------------------------

TRADED_AT = "2026-12-02T00:00:00+00:00"


class BatchBook(Book):
    """Book whose broker reads many quotes in one call (Toss' GET /api/v1/prices), leaving out a symbol it has no
    price for (as Toss leaves out one it could not read); every call counted."""

    def __init__(self, prices=None, fx=1400.0):
        super().__init__(prices, fx)
        self.batches, self.singles, self.batch_fail = [], [], False

    async def quote(self, symbol):
        self.singles.append(symbol)
        return await super().quote(symbol)

    async def quotes(self, symbols):
        self.batches.append(list(symbols))
        if self.batch_fail:
            raise ConnectionError("429 too many requests")
        return {s: (self.prices[s], None) for s in symbols if self.prices.get(s) is not None}


class _Trading:
    """The KIS feed with one ticker trading."""

    def __init__(self, ticker, price):
        self.ticker, self.price = ticker, price

    def latest(self, ticker, max_age=60.0):
        return Tick(self.price, None, TRADED_AT) if ticker == self.ticker else None


def _own_book(broker, stream=None):
    """desk.api's account book: a Portfolio on a price source of its own (``shared=False``)."""
    clock = Clock()
    prices = PriceSource(broker, yahoo_quote=_no_yahoo, clock=clock, stream=stream, shared=False)
    return Portfolio(broker, prices, yahoo_fx=_no_yahoo, clock=clock), clock


def _rows(snap):
    return {row["yahoo_ticker"]: row for row in snap["holdings"]}


def test_the_accounts_own_source_reads_every_holding_in_one_broker_call():
    """#1230 a KIS trade still wins; the other holdings in one broker call, never one each. Snapshots in the same
    second share one build; the quotes are kept QUOTE_TTL_SEC, then read again in one call."""
    broker = BatchBook()
    book, clock = _own_book(broker, stream=_Trading("005930.KS", 75100.0))

    async def many():
        return await asyncio.gather(*(book.snapshot() for _ in range(5)))

    snaps = asyncio.run(many())
    assert all(snap is snaps[0] for snap in snaps)
    rows = _rows(snaps[0])
    nvda, samsung = rows["NVDA"], rows["005930.KS"]
    assert (nvda["last_price"], nvda["price_source"], nvda["price_observed"]) == (190.0, "toss", True)
    assert (samsung["last_price"], samsung["price_source"], samsung["price_at"]) == (75100.0, "kis", TRADED_AT)
    assert nvda["price_at"] and samsung["price_observed"] is True and snaps[0]["error"] is None
    assert broker.batches == [["NVDA"]] and broker.singles == []
    assert snaps[0]["total"]["krw"] == sum(row["value"]["krw"] for row in rows.values())

    clock.t += SNAPSHOT_TTL_SEC + 0.1            # a new build: the quotes are still kept
    assert _rows(asyncio.run(book.snapshot()))["NVDA"]["price_at"] == nvda["price_at"]
    assert broker.batches == [["NVDA"]]
    clock.t += QUOTE_TTL_SEC
    asyncio.run(book.snapshot())
    assert broker.batches == [["NVDA"], ["NVDA"]] and broker.singles == []


def test_the_accounts_own_source_keeps_each_failure_with_its_holding():
    """#1230 a holding the broker leaves out (and Yahoo cannot read either) fails alone, as before: its row keeps
    the last price and when it was read, says it was not observed, and the error names it - the other rows move.
    A broker call failing as a whole is each holding's failure (Yahoo for each), each keeping its last price."""
    broker = BatchBook()
    book, clock = _own_book(broker)
    first = _rows(asyncio.run(book.snapshot()))
    broker.prices.pop("NVDA")
    broker.prices["005930"] = 76000.0
    clock.t += QUOTE_TTL_SEC + 1
    second = asyncio.run(book.snapshot())
    nvda, samsung = _rows(second)["NVDA"], _rows(second)["005930.KS"]
    assert (nvda["last_price"], nvda["price_source"], nvda["price_at"], nvda["price_observed"]) == (
        190.0, "toss", first["NVDA"]["price_at"], False)
    assert (samsung["last_price"], samsung["price_observed"]) == (76000.0, True)
    assert second["error"] == "price NVDA: ConnectionError: yahoo down"
    assert broker.batches[-1] == ["NVDA", "005930"] and broker.singles == []

    broker.batch_fail = True
    clock.t += QUOTE_TTL_SEC + 1
    third = asyncio.run(book.snapshot())
    assert third["error"] == "price NVDA: ConnectionError: yahoo down; price 005930.KS: ConnectionError: yahoo down"
    assert [(r["last_price"], r["price_observed"]) for r in third["holdings"]] == [(190.0, False), (76000.0, False)]
    assert len(broker.batches) == 3 and broker.singles == []


def test_prices_without_a_batch_read_are_read_one_by_one_and_a_failed_batch_fails_each_holding():
    """#1230 a price source without ``quotes`` (a test's) is read one quote() per holding, as before; a ``quotes``
    that fails as a whole, or leaves a holding out, is that holding's failure - its last price stays, the error
    names it and the snapshot is still answered."""

    class OneByOne:
        def __init__(self):
            self.asked = []

        async def quote(self, ticker):
            self.asked.append(ticker)
            if ticker == "NVDA":
                raise ConnectionError("403 not an allowed IP")
            return Quote(ticker, 75000.0, "KRW", "toss", TRADED_AT)

    class Broken(OneByOne):
        async def quotes(self, tickers):
            raise RuntimeError("source down")

    class Partial(OneByOne):
        async def quotes(self, tickers):
            return {"005930.KS": await self.quote("005930.KS")}

    prices = OneByOne()
    snap = asyncio.run(Portfolio(Book(), prices, yahoo_fx=_no_yahoo, clock=Clock()).snapshot())
    assert prices.asked == ["NVDA", "005930.KS"]
    assert snap["error"] == "price NVDA: ConnectionError: 403 not an allowed IP"
    assert [(r["last_price"], r["price_observed"]) for r in snap["holdings"]] == [(181.2, False), (75000.0, True)]

    broken = asyncio.run(Portfolio(Book(), Broken(), yahoo_fx=_no_yahoo, clock=Clock()).snapshot())
    assert broken["error"] == "price NVDA: RuntimeError: source down; price 005930.KS: RuntimeError: source down"
    assert [(r["last_price"], r["price_source"], r["price_at"], r["price_observed"]) for r in broken["holdings"]] == [
        (181.2, "toss", None, False), (74800, "toss", None, False)]       # the holdings' own prices: none read yet

    partial = asyncio.run(Portfolio(Book(), Partial(), yahoo_fx=_no_yahoo, clock=Clock()).snapshot())
    assert partial["error"] == "price NVDA: LookupError: no quote read"
    assert [r["price_observed"] for r in partial["holdings"]] == [False, True]


# --- API ------------------------------------------------------------------------------

def _client(db_url, broker, **overrides) -> TestClient:
    settings = Settings(database_url=db_url, fake_runs=True, fake_delay=0, **overrides)
    book, _ = _book(broker)
    client = TestClient(create_app(settings, runner=make_fake_runner(0), book=book),
                        base_url="https://testserver")
    engine = make_engine(db_url)
    Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(OWNER, PASSWORD)
    engine.dispose()
    return client


def test_portfolio_needs_a_session(db_url):
    with _client(db_url, Book()) as client:
        assert client.get("/api/portfolio").status_code == 401
        assert client.get("/api/portfolio/stream").status_code == 401
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        body = client.get("/api/portfolio").json()
        assert set(body) >= {"broker", "fx", "total", "groups", "holdings", "error"}
        assert body["total"]["krw"] > 0


def test_portfolio_stream_sends_snapshots_until_the_session_ends(db_url, monkeypatch):
    with _client(db_url, Book(), portfolio_stream_sec=0) as client:
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        token = client.cookies.get(COOKIE)
        rounds = 0
        real_sleep = asyncio.sleep

        async def sleep(_seconds):
            nonlocal rounds
            rounds += 1
            if rounds == 2:     # sign out from elsewhere after the second snapshot
                engine = make_engine(db_url)
                Auth(engine, timedelta(hours=1), timedelta(hours=1)).close_session(token)
                engine.dispose()
            await real_sleep(0)
        monkeypatch.setattr("desk.api.asyncio.sleep", sleep)

        with client.stream("GET", "/api/portfolio/stream") as response:
            assert response.headers["content-type"].startswith("text/event-stream")
            lines = list(response.iter_lines())
        snapshots = [json.loads(line[6:]) for line in lines if line.startswith("data: ")]
        assert len(snapshots) == 2      # the stream closed by itself once the session was gone
        assert lines[0] == "retry: 2000"   # 0 s in settings is clamped to 2 s
        assert snapshots[0]["fx"]["usd_krw"] == 1400.0
        assert client.get("/api/portfolio/stream").status_code == 401

        other = "portfolio-viewer@example.com"
        engine = make_engine(db_url)
        Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(other, PASSWORD)
        engine.dispose()
        assert client.post("/api/auth/login", json={"username": other, "password": PASSWORD}).status_code == 204
        denied = client.get("/api/portfolio/stream")
        assert denied.status_code == 403
        assert denied.json() == {"detail": "only the desk's owner sees the account"}

        assert client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD}).status_code == 204
        token = client.cookies.get(COOKIE)
        rounds = 0
        with client.stream("GET", "/api/portfolio/stream") as response:
            assert response.status_code == 200
            assert len([line for line in response.iter_lines() if line.startswith("data: ")]) == 2


def test_an_open_portfolio_stream_does_not_keep_the_session_from_going_idle(db_url, monkeypatch):
    """#753: the stream's re-check is not activity - a tab left open still goes idle (12 h by default)."""
    from desk import auth as auth_module
    from desk.db import now as real_now
    from desk.db import sessions

    clock = [real_now()]
    monkeypatch.setattr(auth_module, "now", lambda: clock[0])
    with _client(db_url, Book(), portfolio_stream_sec=0) as client:
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        rounds = 0
        real_sleep = asyncio.sleep

        async def sleep(_seconds):
            nonlocal rounds
            rounds += 1
            # 5 hours between rounds; past round 6 the 72-hour cap ends any stream (so a regression cannot hang)
            clock[0] += timedelta(hours=100 if rounds >= 6 else 5)
            await real_sleep(0)
        monkeypatch.setattr("desk.api.asyncio.sleep", sleep)

        with client.stream("GET", "/api/portfolio/stream") as response:
            lines = list(response.iter_lines())
        snapshots = [line for line in lines if line.startswith("data: ")]
        # rounds at 0, 5 and 10 hours after the last request; at 15 hours the session is idle and the stream ends
        assert len(snapshots) == 3
        engine = make_engine(db_url)
        with engine.connect() as conn:
            assert conn.execute(sessions.select()).first() is None    # expired and removed, not kept alive
        engine.dispose()
        assert client.get("/api/portfolio").status_code == 401


def test_a_slow_portfolio_stream_still_re_checks_the_session_within_15_seconds(db_url, monkeypatch):
    """#762: with DESK_PORTFOLIO_STREAM_SEC at 60 the stream waits in steps of at most 15 s, re-checking the
    session after each - a sign-out ends it before the next snapshot (docs/security.md: within 15 s)."""
    with _client(db_url, Book(), portfolio_stream_sec=60) as client:
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        token = client.cookies.get(COOKIE)
        steps: list[float] = []
        real_sleep = asyncio.sleep

        async def sleep(seconds):
            steps.append(seconds)
            if len(steps) == 2:     # sign out from elsewhere 30 s into the minute
                engine = make_engine(db_url)
                Auth(engine, timedelta(hours=1), timedelta(hours=1)).close_session(token)
                engine.dispose()
            await real_sleep(0)
        monkeypatch.setattr("desk.api.asyncio.sleep", sleep)

        with client.stream("GET", "/api/portfolio/stream") as response:
            lines = list(response.iter_lines())
        assert lines[0] == "retry: 60000"
        assert len([line for line in lines if line.startswith("data: ")]) == 1
        assert steps == [15.0, 15.0]        # ended at the re-check after the second step, not a minute later
