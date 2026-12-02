"""#1230 desk.view: which view of the desk's shared market state the work in hand runs with - a request starts as a
guest, the session check makes the owner's request the owner's, background work is the owner's - and
desk.prices.ViewPrices, which hands each the price source of its view when called."""

import asyncio
import json
from datetime import timedelta

import pytest
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from desk import api as api_module
from desk import live, view
from desk.api import create_app
from desk.auth import Auth
from desk.broker import MockBroker
from desk.broker.kis_stream import Tick
from desk.db import make_engine
from desk.prices import PriceSource, ViewPrices
from desk.runner import make_fake_runner
from desk.settings import Settings
from tests.test_api import OWNER, PASSWORD

OTHER = "view-other"


def test_outside_a_request_the_view_is_the_owners_and_keys_stay_as_they_were():
    assert view.guest() is False
    assert view.scoped(("NVDA", "1d")) == ("NVDA", "1d")


def test_a_guest_keeps_its_own_keys_and_as_owner_turns_the_view_for_a_while():
    async def go():
        view.GUEST.set(True)
        scoped = view.scoped(("NVDA", "1d"))
        with view.as_owner():
            inside = view.guest(), view.scoped(("NVDA", "1d"))
        return scoped, inside, view.guest()

    assert asyncio.run(go()) == (("guest", "NVDA", "1d"), (False, ("NVDA", "1d")), True)
    assert view.guest() is False                    # asyncio.run's own context: never this test's


def test_the_middleware_starts_every_request_as_a_guest_but_not_the_lifespan():
    seen = []

    async def app(scope, receive, send):
        seen.append((scope["type"], view.guest()))

    middleware = view.Requests(app)

    async def go():
        for kind in ("lifespan", "http", "websocket"):
            await asyncio.create_task(middleware({"type": kind}, None, None))   # each in its own task, as served
        return view.guest()

    assert asyncio.run(go()) is False
    assert seen == [("lifespan", False), ("http", True), ("websocket", True)]


def test_a_task_and_a_thread_a_request_starts_carry_its_view_and_no_other_work_does():
    async def read():
        return view.guest()

    async def request():
        view.GUEST.set(True)
        return await asyncio.create_task(read()), await asyncio.to_thread(view.guest)

    async def go():
        inside = await asyncio.create_task(request())
        return inside, await asyncio.create_task(read()), await asyncio.to_thread(view.guest)

    assert asyncio.run(go()) == ((True, True), False, False)


class _Broker(MockBroker):
    name = "toss"

    def __init__(self):
        self.calls = 0

    async def quote(self, symbol):
        self.calls += 1
        return 100.0 + self.calls, "USD"


class _Feed:
    """A KIS feed with every ticker subscribed and trading."""

    def __init__(self):
        self.wanted = []

    def want(self, ticker):
        self.wanted.append(ticker)

    def subscribed(self, ticker):
        return True

    def latest(self, ticker, max_age=60.0):
        return Tick(250.0, None, "2026-12-02T00:00:00+00:00")


def test_view_prices_pick_the_source_of_the_callers_view_when_called():
    broker, feed = _Broker(), _Feed()
    prices = ViewPrices(PriceSource(broker, stream=feed), PriceSource(broker, shared=False))
    quote, candles = prices.quote, prices.candles          # taken outside a request, as desk.api takes some at start
    yahoo = prices._yahoo_candles                           # any other attribute: picked when called too

    async def as_guest():
        view.GUEST.set(True)
        return (await quote("NVDA"), prices.stream, prices.source(), live.watch(prices, "NVDA"),
                callable(yahoo), callable(candles))

    async def go():
        owner = await quote("NVDA")
        guest = await asyncio.create_task(as_guest())
        return owner, guest, prices.stream, live.watch(prices, "NVDA")

    owner, (guest, guest_stream, source, guest_watch, *_), owner_stream, owner_watch = asyncio.run(go())
    assert (owner.source, owner.price) == ("kis", 250.0)
    assert (guest.source, guest.price) == ("toss", 101.0) and broker.calls == 1
    assert guest_stream is None and source is prices.guest and guest_watch is False
    assert owner_stream is feed and owner_watch is True
    assert feed.wanted == ["NVDA"]                          # the owner's watch only
    assert prices.broker is broker


def test_the_guest_source_neither_shares_nor_streams():
    broker = _Broker()
    with pytest.raises(ValueError):
        ViewPrices(PriceSource(broker), PriceSource(broker))
    with pytest.raises(ValueError):
        ViewPrices(PriceSource(broker), PriceSource(broker, stream=_Feed(), shared=False))


def _views(db_url, monkeypatch):
    """The app (legacy: the first account is the owner) with probes that answer the view their handler, a thread,
    a task and a stream's frame run with - one probe on an open path."""
    monkeypatch.setattr(api_module, "OPEN_PATHS", api_module.OPEN_PATHS | {"/api/view-probe-open"})
    app = create_app(Settings(database_url=db_url, fake_runs=True, fake_delay=0), runner=make_fake_runner(0))

    async def read():
        return view.guest()

    async def probe():
        return {"handler": view.guest(), "thread": await asyncio.to_thread(view.guest),
                "task": await asyncio.create_task(read())}

    async def stream():
        async def frames():
            for _ in range(2):
                yield json.dumps({"frame": view.guest()}) + "\n"
                await asyncio.sleep(0)
        return StreamingResponse(frames(), media_type="text/event-stream")

    app.get("/api/view-probe")(probe)
    app.get("/api/view-probe-open")(probe)
    app.get("/api/view-probe-stream")(stream)
    engine = make_engine(db_url)
    auth = Auth(engine, timedelta(hours=1), timedelta(hours=1))
    auth.create_user(OWNER, PASSWORD)
    auth.create_user(OTHER, PASSWORD)
    engine.dispose()
    return TestClient(app, base_url="https://testserver")


def _login(client, username):
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={"username": username, "password": PASSWORD}).status_code == 204


def _seen(client):
    frames = [json.loads(line)["frame"] for line in client.get("/api/view-probe-stream").text.splitlines() if line]
    return client.get("/api/view-probe").json(), frames


def test_the_session_check_gives_the_owner_the_owners_view_and_every_other_request_a_guests(db_url, monkeypatch):
    owner = ({"handler": False, "thread": False, "task": False}, [False, False])
    guest = ({"handler": True, "thread": True, "task": True}, [True, True])
    with _views(db_url, monkeypatch) as client:
        _login(client, OWNER)
        first = _seen(client)
        _login(client, OTHER)
        second = _seen(client)
        opened = client.get("/api/view-probe-open").json()
        _login(client, OWNER)
        again = _seen(client)                     # nothing of the guest's request stayed behind
    assert (first, second, again) == (owner, guest, owner)
    assert opened == guest[0]                     # an open path has no session: a guest


def test_an_owner_check_that_fails_leaves_the_owners_request_a_guest(db_url, monkeypatch):
    def broken(self):
        raise RuntimeError("database gone")

    with _views(db_url, monkeypatch) as client:
        _login(client, OWNER)
        monkeypatch.setattr(Auth, "owner_id", broken)     # before any request of the owner's read it
        assert client.get("/api/view-probe").json() == {"handler": True, "thread": True, "task": True}
