"""#775 every exit of the broker account in one table: the owner's holdings, fills, the runs that read them and
what is derived from those reach the owner and no other account - legacy (the deployed mode) and protected."""

import asyncio
import itertools
import json
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from secrets import randbits

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, insert, select

from desk import api as api_module
from desk import (
    jobs,
    live,
    market_bus,
    market_diagnosis,
    morning_brief,
    prewarm,
    privacy_admin,
    reports,
    run_queue,
    sessions,
)
from desk import prices as prices_module
from desk.account_owner import AccountOwnerStore
from desk.api import create_app
from desk.auth import Auth
from desk.broker import kis_stream
from desk.broker.base import Bar, Fill, Holding
from desk.broker.kis_stream import Tick
from desk.broker.mock import MockBroker
from desk.db import events, make_engine, market_alerts, migrate, now, run_submissions, runs, users
from desk.futures_flow import KST
from desk.holding_watch import KIND as HOLDING_ALERT
from desk.privacy import (
    ISOLATED,
    LEGACY,
    PROTECTED,
    OwnerResources,
    PolicyChanged,
    PolicyEpoch,
    PrivacyPolicyStore,
)
from desk.runner import make_fake_runner
from desk.settings import Settings
from tests.test_api import PASSWORD, _wait_done
from tests.test_playbook import _crash

OWNER, OTHER = "egress-owner", "egress-other"
HELD, QUANTITY, AVERAGE, FILL = "ZQXJ", 7919.25, 31337.42, "canary-fill"
SHARED = "AMD"                          # a run without the account
# what the account puts in a response: the raw numbers (JSON) and as the agents' prompt renders them
MARKS = (HELD, "31337.42", "31,337.42", "7919.25", "7,919", FILL)
TODAY = datetime.now(KST).date().isoformat()

# (method, path): every way out of the desk a second account can ask for; {run} = the owner's account run
EXITS = [
    ("GET", "/api/portfolio"),
    ("GET", "/api/portfolio/stream"),
    ("GET", "/api/review"),
    ("GET", "/api/review?days=180"),
    ("GET", "/api/runs"),
    ("GET", "/api/runs?size=100"),
    ("GET", "/api/runs/{run}"),
    ("GET", "/api/runs/{run}/events"),
    ("GET", "/api/runs/{run}/stream"),
    ("GET", "/api/runs/{run}/explain"),
    ("GET", f"/api/levels?ticker={HELD}&run={{run}}"),
    ("GET", f"/api/playbooks?ticker={HELD}&run={{run}}"),
    ("GET", f"/api/alerts/today?date={TODAY}"),
    ("GET", "/api/holding-watch"),
    ("GET", "/api/notify/channels"),
    ("GET", "/api/notify/line-watch"),
    ("GET", "/api/paper/summary"),
    ("GET", "/api/paper/trades"),
    ("GET", "/api/paper/equity"),
    ("GET", "/api/stats/plans"),
    ("GET", "/api/live/kis"),           # #1221 the KIS feed's subscriptions include the holdings' tickers
    ("CHAT", "recent_runs"),
    ("DELETE", "/api/runs/{run}"),      # last: the run must still be there for every row above
]
# the run-scoped exits answer exactly as for a run that does not exist
RUN_SCOPED = {"/api/runs/{run}", "/api/runs/{run}/events", "/api/runs/{run}/stream", "/api/runs/{run}/explain",
              f"/api/levels?ticker={HELD}&run={{run}}", f"/api/playbooks?ticker={HELD}&run={{run}}"}


class CanaryBroker(MockBroker):
    """The account: one holding and one fill no other part of the desk could make up."""

    async def holdings(self):
        return [Holding(HELD, HELD, "Canary holding", "US", "USD", QUANTITY, AVERAGE, AVERAGE * 1.01)]

    async def fills(self, start, end):
        day = date.today() - timedelta(days=3)
        fill = Fill(FILL, HELD, "BUY", QUANTITY, AVERAGE, 1.0, "USD", f"{day.isoformat()}T10:00:00+09:00")
        return [fill] if start <= day <= end else []

    async def quote(self, symbol):
        return AVERAGE * 1.01, "USD"

    async def usd_krw(self):
        return 1300.0


async def _chatter(_messages, tools, emit, *, model=None):
    """A scripted model that looks up the desk's recent runs and says what it found."""
    found = json.dumps(await tools["recent_runs"].run({}), ensure_ascii=False)
    emit({"type": "token", "text": found})
    return found, []


def _login(client, username):
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={"username": username, "password": PASSWORD}).status_code == 204


@pytest.fixture
def egress_db(db_url, monkeypatch):
    monkeypatch.setattr(run_queue, "LOCK_KEY", randbits(63))
    monkeypatch.setattr(api_module, "make_broker", lambda _settings, _tokens: CanaryBroker())
    migrate(db_url)
    engine = make_engine(db_url)
    try:
        auth = Auth(engine, timedelta(hours=1), timedelta(hours=1))
        auth.create_user(OWNER, PASSWORD)
        auth.create_user(OTHER, PASSWORD)
        with engine.connect() as conn:
            owner_id = conn.scalar(select(users.c.id).where(users.c.username == OWNER))
        yield engine, owner_id
    finally:
        engine.dispose()


def _owner_resources(engine, owner_id):
    owners = AccountOwnerStore(engine)
    bound = owners.bind_verified(verified_user_id=owner_id, expected_vacancy=owners.binding())
    assert bound is not None
    return OwnerResources(bound, broker=CanaryBroker())


@contextmanager
def _open_desk(db_url, mode, resources=None):
    app = create_app(Settings(database_url=db_url, fake_runs=True, fake_delay=0), runner=make_fake_runner(0),
                     chatter=_chatter, protect_run_reads=mode == PROTECTED, owner_resources=resources)
    with TestClient(app, base_url="https://testserver") as client:
        yield client


@pytest.fixture(params=[LEGACY, PROTECTED])
def desk(request, db_url, egress_db):
    """The app in either mode, the owner (the first account; bound in protected mode) and a second account."""
    mode = request.param
    engine, owner_id = egress_db
    resources = None
    if mode == PROTECTED:
        resources = _owner_resources(engine, owner_id)
        policy = PrivacyPolicyStore(engine)
        isolated = policy.transition(PolicyEpoch(LEGACY, 0), ISOLATED)
        assert isolated is not None and policy.transition(isolated, PROTECTED) is not None
    with _open_desk(db_url, mode, resources) as client:
        yield mode, client, engine


def _seed(mode, client, engine) -> str:
    """The owner reads the account: a portfolio run on the held ticker, the book, the fills, and a holding
    alert with its last lines (what the holding watch's pass leaves). And a run without the account, which every
    account reads - so the exits below answer with something, only not the account."""
    _login(client, OWNER)
    posted = client.post("/api/runs", json={"ticker": HELD, "use_portfolio": True})
    assert posted.status_code == 201, posted.text
    run_id = posted.json()["id"]
    shared = client.post("/api/runs", json={"ticker": SHARED}).json()["id"]
    assert _wait_done(client, run_id)["status"] == "done"
    assert _wait_done(client, shared)["status"] == "done"
    assert client.get("/api/portfolio").status_code == 200
    client.get("/api/review")
    if mode == "legacy":
        assert client.put("/api/holding-watch", json={"tickers": {HELD: {"max_loss_pct": 7}}}).status_code == 200
        # #1284 the line watch takes the holdings on its own: its last read of them shows to the owner only
        assert client.put("/api/notify/line-watch", json={"enabled": True}).status_code == 200
        client.app.state.line_watch._held = [HELD]
    client.app.state.holding_watch.last = {HELD: {"ticker": HELD, "average_price": AVERAGE, "stop": 29000.0}}
    alert_time = "10:00:00" if mode == LEGACY else "10:01:00"
    with engine.begin() as conn:
        conn.execute(insert(market_alerts).values(
            trade_date=TODAY, kind=HOLDING_ALERT, rule="stop", market="us", who="all", severity="strong",
            at=f"{TODAY}T{alert_time}+09:00", value=AVERAGE, prev=None, pushed=True, created_at=now(),
            text=f"{HELD} {QUANTITY:,.2f}주 평단 {AVERAGE:,.2f} 손절선 도달"))
    return run_id


def _walk(client, run_id, skip=()) -> dict[str, tuple[int, list[str], str]]:
    """Each exit's status, the account marks found in its body (SSE frames included) and the body."""
    seen = {}
    for method, path in EXITS:
        if f"{method} {path}" in skip:
            continue
        if method == "CHAT":
            thread = client.post("/api/chat/threads", json={})
            got = (thread if thread.status_code != 201 else
                   client.post(f"/api/chat/threads/{thread.json()['id']}/messages", json={"text": "최근 분석"}))
        else:
            got = client.request(method, path.format(run=run_id))
        seen[f"{method} {path}"] = (got.status_code, [mark for mark in MARKS if mark in got.text], got.text)
    return seen


def _assert_second_account_exits(mode, client, run_id):
    _login(client, OTHER)
    missing = {path: client.get(path.format(run="000000000000")) for path in RUN_SCOPED}

    seen = _walk(client, run_id)
    leaked = {exit_: marks for exit_, (_, marks, _) in seen.items() if marks}
    assert leaked == {}, f"{mode}: {leaked}"
    for path, absent in missing.items():
        status = seen[f"GET {path}"][0]
        assert (status, client.get(path.format(run=run_id)).json()) == (absent.status_code, absent.json()), path
    assert seen["DELETE /api/runs/{run}"][0] == 404
    listed = client.get("/api/runs").json()
    assert [item["ticker"] for item in listed["items"]] == [SHARED] and listed["total"] == 1
    # the lists answered - with the run that never read the account
    for exit_ in ("GET /api/runs", "GET /api/paper/trades") + (("CHAT recent_runs",) if mode == "legacy" else ()):
        assert seen[exit_][0] == 200 and SHARED in seen[exit_][2], exit_

    second_session = dict(client.cookies)
    client.cookies.clear()      # leave the second account's session open for the isolation rehearsal
    _login(client, OWNER)       # the second account's delete took nothing away
    assert client.get(f"/api/runs/{run_id}").status_code == 200
    return second_session


def test_a_second_account_gets_no_account_data_on_any_path(desk):
    mode, client, engine = desk
    # #1284 the line watch reads the holdings list in legacy only (as the holding watch); protected: never
    assert (client.app.state.line_watch.holdings_source is None) == (mode == PROTECTED)
    _assert_second_account_exits(mode, client, _seed(mode, client, engine))


# where the account must show for its owner, so the table above cannot pass by finding nothing anywhere
OWNER_SEES = {
    "legacy": {"GET /api/portfolio", "GET /api/review", "GET /api/review?days=180", "GET /api/runs",
               "GET /api/runs?size=100", "GET /api/runs/{run}", "GET /api/runs/{run}/events",
               "GET /api/runs/{run}/stream", f"GET /api/alerts/today?date={TODAY}", "GET /api/holding-watch",
               "GET /api/notify/line-watch", "CHAT recent_runs", "GET /api/paper/trades"},
    "protected": {"GET /api/portfolio", "GET /api/runs", "GET /api/runs?size=100", "GET /api/runs/{run}",
                  "GET /api/runs/{run}/events", "GET /api/runs/{run}/stream"},
}


def _assert_owner_exits(mode, client, run_id, *, preserve_run=False):
    events = json.dumps(client.get(f"/api/runs/{run_id}/events").json(), ensure_ascii=False)
    assert f"Current position in {HELD}: 7,919 units, average price 31,337.42" in events   # the agents read it
    # the owner's portfolio stream never ends while the session lives: GET /api/portfolio is its snapshot
    skipped = {"GET /api/portfolio/stream"}
    if preserve_run:
        skipped.add("DELETE /api/runs/{run}")
    seen = _walk(client, run_id, skip=skipped)
    marked = {exit_ for exit_, (_, marks, _) in seen.items() if marks}
    assert marked >= OWNER_SEES[mode], f"{mode}: {sorted(OWNER_SEES[mode] - marked)}"
    for path in RUN_SCOPED:
        assert seen[f"GET {path}"][0] != 404, path      # the guard lets the owner through
    if not preserve_run:
        assert seen["DELETE /api/runs/{run}"][0] == 204


def test_the_owner_still_gets_the_account_on_the_same_paths(desk):
    mode, client, engine = desk
    _assert_owner_exits(mode, client, _seed(mode, client, engine))


def test_only_the_owner_reads_the_us_breadth_made_from_the_accounts_toss_bars(desk, tmp_path, monkeypatch):
    """#1034 the unofficial US breadth comes from Toss' daily bars (its terms: the account owner's own use): a
    second account gets the unsupported state, the same as with no file."""
    from tests.test_market_diagnosis_us import NOW1, _published

    _mode, client, _engine = desk
    _published(tmp_path)
    read = market_diagnosis.Diagnosis.read
    monkeypatch.setattr(market_diagnosis.Diagnosis, "read", lambda _reader, index, span, **kw: read(
        market_diagnosis.Diagnosis(tmp_path / "kospi.json"), index, span, NOW1, **kw))
    answers = {}
    for account in (OWNER, OTHER):
        _login(client, account)
        answers[account] = client.get("/api/market/diagnosis", params={"index": "sp500"}).json()
    owner, other = answers[OWNER]["breadth"], answers[OTHER]["breadth"]
    assert owner["status"] == "ok" and owner["constituents"]["members"] == 3 and owner["latest"] is not None
    assert answers[OTHER]["as_of"] is None and other["status"] == "unsupported" and other["series"] == []
    assert other["constituents"] is None and other["latest"] is None


@pytest.fixture
def fresh_bus(monkeypatch):
    """A market bus of the test's own (the app configures it at start), every quote let through at once."""
    monkeypatch.setattr(market_bus, "BUS", market_bus.Bus())
    monkeypatch.setattr(market_bus, "QUOTE_GAP_SEC", 0.0)
    monkeypatch.setattr(market_bus, "FEED_GRACE_SEC", 0.0)
    monkeypatch.setattr(market_bus, "HEARTBEAT_SEC", 0.05)


def _frames(lines, last, beats=100):
    """(event, data) pairs up to the first ``last`` event, the stream's end, or ``beats`` heartbeats - a stream
    that never sends ``last`` fails the test instead of hanging it."""
    out, event = [], None
    for line in lines:
        if line.startswith("event: "):
            event = line[7:]
        elif line.startswith("data: "):
            out.append((event, json.loads(line[6:])))
            if event == last or sum(1 for e, _ in out if e == "heartbeat") >= beats:
                return out
    return out


def _market_frames(client, until, last="quote", beats=100, ticker=HELD):
    """The market stream's frames for ``ticker`` up to ``ready``, then (``until`` called in between) to ``last``
    (or ``beats`` heartbeats)."""
    with client.stream("GET", f"/api/stream/market?channels=quote&tickers={ticker}") as response:
        assert response.status_code == 200
        lines = response.iter_lines()
        first = _frames(lines, "ready")
        until()
        return first, _frames(lines, last, beats)


def test_a_second_accounts_market_stream_never_gets_a_quote_the_owner_read(fresh_bus, desk):
    """#1221 "내 투자" reads the held ticker's quote and the desk publishes it to the market stream: a second
    account asking for that ticker gets neither its replay nor the live event, so it cannot tell which tickers
    the owner holds. #1230 nor a trade: its request subscribes nothing, so a trade for that ticker would be
    another screen's subscription - it reads its quotes over REST (``degraded``). The owner's stream gets them."""
    mode, client, _engine = desk
    _login(client, OWNER)
    assert client.get("/api/portfolio").status_code == 200        # reads HELD's quote: the owner's streams only
    assert market_bus.BUS.stats()["quote"] == 0                   # #1262 nothing kept, counted or relayed

    def owner_reads_then_a_trade():
        market_bus.publish("quote", HELD, {"price": AVERAGE, "read": "owner"}, "toss")
        market_bus.publish("quote", HELD, {"price": AVERAGE, "read": "trade"}, "kis", feed=True)

    _login(client, OTHER)
    replay, live = _market_frames(client, owner_reads_then_a_trade, beats=5)
    assert [event for event, _ in replay] == ["ready"], mode
    assert replay[-1][1]["degraded"] == ["quote"], mode           # it reads its quotes over REST
    assert [event for event, _ in live if event == "quote"] == [], mode
    assert [event for event, _ in live if event == "heartbeat"] and all(
        data["degraded"] == ["quote"] for event, data in live if event == "heartbeat"), mode

    _login(client, OWNER)
    replay, live = _market_frames(client, owner_reads_then_a_trade)
    assert [event for event, _ in replay] == ["quote", "ready"], mode            # the latest, while fresh
    assert [data["payload"]["read"] for event, data in live if event == "quote"] == ["owner"], mode


def test_an_owner_who_is_no_longer_one_has_the_market_stream_closed(fresh_bus, desk, monkeypatch):
    """#1221 the owner's stream sees the quotes screens read: when the binding moves or the approval lapses
    (protected) or another account is the owner (legacy), the next heartbeat ends it - a reconnect is judged
    again."""
    mode, client, _engine = desk
    _login(client, OWNER)

    def no_longer_owner():
        if mode == PROTECTED:
            monkeypatch.setattr(OwnerResources, "current", lambda self, owners: False)
        else:
            monkeypatch.setattr(Auth, "owner_id", lambda self: -1)

    _, rest = _market_frames(client, no_longer_owner, last=None)
    assert sum(1 for event, _ in rest if event == "heartbeat") < 100, mode     # ended, not cut off by the test


# --- #1230 the desk's shared market state: the KIS feed's trades, the cached quotes, the feed's seats ----------------

CANARY, FREE = "ZQXK", "ZQXF"     # a ticker some screen of the owner's keeps on the KIS feed (trading); one nobody does
TRADE, P1, P2 = 82.75, 81.25, 80.5


class _Feed:
    """The KIS feed as the desk sees it: CANARY subscribed (some screen asked for it) and trading."""

    def __init__(self):
        self.connected, self.on_tick, self.wanted = True, None, []

    def want(self, ticker):
        self.wanted.append(ticker)

    def subscribed(self, ticker):
        return ticker == CANARY

    def latest(self, ticker, max_age=60.0):
        return Tick(TRADE, None, datetime.now(UTC).isoformat(timespec="seconds")) if ticker == CANARY else None

    def expected(self, market):
        return None

    def status(self):
        return {}

    async def keep_approval(self, ahead):
        return False

    async def run(self):
        await asyncio.Event().wait()

    async def aclose(self):
        pass


class _MarketBroker(CanaryBroker):
    """Quotes at a price the test moves, each read counted (one ticker's and a batch's), and bars the playbooks
    can be built on."""

    def __init__(self):
        super().__init__()
        self.price, self.reads, self.batches = P1, [], []

    async def quote(self, symbol):
        self.reads.append(symbol)
        return self.price, "USD"

    async def quotes(self, symbols):
        self.batches.append(list(symbols))
        return {symbol: (self.price, "USD") for symbol in symbols}

    async def candles(self, symbol, interval, count):
        return [Bar(**b) for b in _crash()[-count:]]


class _NoEstimates:
    """No contract for anything: the board, the chart and the playbooks take the live quote."""

    async def estimate(self, ticker, stages=None):
        return None

    async def last_close(self, ticker):
        return None

    async def resolve(self, ticker):
        return None

    async def warm(self, tickers, ahead=0.0, **_kwargs):
        return 0

    async def aclose(self):
        pass


async def _regular(_calendar, _ticker, now=None):
    return "regular"


async def _open(_calendar, _ticker, now=None):
    return True


@pytest.fixture(params=[LEGACY, PROTECTED])
def market(request, db_url, egress_db, monkeypatch):
    """The app in either mode with a KIS feed, a broker whose reads are counted, every session regular and no
    Yahoo but the playbooks' weekly bars: (mode, client, broker, feed)."""
    mode = request.param
    engine, owner_id = egress_db
    broker, feed = _MarketBroker(), _Feed()
    weekly = [Bar(**b) for b in _crash()[::5]]
    monkeypatch.setattr(api_module, "make_broker", lambda *_args, **_kwargs: broker)
    monkeypatch.setattr(kis_stream, "make", lambda _settings, _tokens: feed)
    monkeypatch.setattr(kis_stream, "us_session", lambda now=None: "regular")
    monkeypatch.setattr(sessions, "session", _regular)
    monkeypatch.setattr(live, "is_open", _open)
    monkeypatch.setattr(live, "TICK_SEC", 0.2)
    monkeypatch.setattr(live, "FAST_TICK_SEC", 0.02)
    monkeypatch.setattr(prices_module, "yahoo_candles", lambda _ticker, _interval, count: weekly[-count:])
    resources = None
    if mode == PROTECTED:
        resources = _owner_resources(engine, owner_id)
        policy = PrivacyPolicyStore(engine)
        isolated = policy.transition(PolicyEpoch(LEGACY, 0), ISOLATED)
        assert isolated is not None and policy.transition(isolated, PROTECTED) is not None
    app = create_app(Settings(database_url=db_url, fake_runs=True, fake_delay=0), runner=make_fake_runner(0),
                     estimator=_NoEstimates(), protect_run_reads=mode == PROTECTED, owner_resources=resources)
    with TestClient(app, base_url="https://testserver") as client:
        yield mode, client, broker, feed


def _live_frames(client, ticker):
    """The live chart stream's data frames, read as they come (the stream ends when the server ends it)."""
    with client.stream("GET", f"/api/live/stream?ticker={ticker}") as response:
        assert response.status_code == 200
        yield from (json.loads(line[6:]) for line in response.iter_lines() if line.startswith("data: "))


def _market_reads(client) -> dict:
    """Where each market read of CANARY took its price: the quote, the board (with FREE), the live chart's bar,
    the live playbooks and the live stream's first frame."""
    board = client.get(f"/api/estimates?tickers={CANARY},{FREE}").json()["items"]
    frames = _live_frames(client, CANARY)
    first = next(frames)
    frames.close()
    return {"quote": client.get(f"/api/quote?ticker={CANARY}").json()["source"],
            "board": {row["ticker"]: row["quote_source"] for row in board},
            "chart": client.get(f"/api/candles/live?ticker={CANARY}&interval=1d").json()["source"],
            "playbooks": client.get(f"/api/playbooks?ticker={CANARY}").json()["live"]["source"],
            "stream": first["quote"]["source"]}


def test_a_second_account_never_reads_the_kis_feed_nor_takes_a_seat_on_it(fresh_bus, market):
    """#1230 HIGH: a ticker on the KIS feed answers with its trade (``kis``) because some screen subscribed it -
    the owner's holdings among them. The owner's market reads take the trade; a second account's never do, on
    any of them, and its requests want nothing of the feed (MEDIUM 2: no seat to take, no subscription to probe).
    Its market stream gets no quote, the feed's trade included, and reads quotes over REST."""
    mode, client, broker, feed = market
    _login(client, OWNER)
    assert _market_reads(client) == {"quote": "kis", "board": {CANARY: "kis", FREE: broker.name}, "chart": "kis",
                                     "playbooks": "kis", "stream": "kis"}, mode
    assert CANARY in feed.wanted, mode               # the owner's board, chart and stream ride the feed

    def a_trade():
        market_bus.publish("quote", CANARY, {"price": TRADE, "read": "trade"}, "kis", feed=True)

    feed.wanted.clear()
    _login(client, OTHER)
    reads = _market_reads(client)
    replay, rest = _market_frames(client, a_trade, beats=5, ticker=CANARY)
    assert reads == {"quote": broker.name, "board": {CANARY: broker.name, FREE: broker.name},
                     "chart": broker.name, "playbooks": broker.name, "stream": broker.name}, mode
    assert feed.wanted == [], mode
    assert [event for event, _ in replay] == ["ready"] and replay[-1][1]["degraded"] == ["quote"], mode
    assert [event for event, _ in rest if event == "quote"] == [], mode

    _login(client, OWNER)
    replay, rest = _market_frames(client, a_trade, ticker=CANARY)
    assert [data["payload"]["read"] for event, data in rest if event == "quote"] == ["trade"], mode
    assert feed.wanted == [CANARY], mode             # the owner's stream subscribes it


def test_a_second_accounts_stars_never_take_the_owners_seats_on_the_kis_feed(market, monkeypatch):
    """#1230 the feed's wants are the owner's: the prewarm asks the KIS feed (off US hours) for the owner's starred
    tickers only. A second account's stars - however many - take no seat (MAX_WANTED, MAX_SUBS) and so cannot
    crowd the owner's screens off the feed nor tell, by what trades at once, what is subscribed. Its board polls.
    No market owner (an approval that lapsed): the prewarm wants nothing."""
    mode, client, _broker, feed = market
    _login(client, OTHER)
    theirs = [f"ZQO{chr(65 + i)}" for i in range(12)]
    for ticker in theirs:
        assert client.post("/api/favorites", json={"ticker": ticker}).status_code in (200, 201), mode
    _login(client, OWNER)
    assert client.post("/api/favorites", json={"ticker": "ZQXB"}).status_code in (200, 201), mode
    monkeypatch.setattr(kis_stream, "us_session", lambda now=None: "post")
    monkeypatch.setattr(kis_stream, "market_of", lambda ticker: "US")
    feed.wanted.clear()
    asyncio.run(client.app.state.prewarm_jobs()["board"]())
    assert feed.wanted == ["ZQXB"], mode

    if mode == PROTECTED:
        monkeypatch.setattr(OwnerResources, "current", lambda self, owners: False)
    else:
        monkeypatch.setattr(Auth, "owner_id", lambda self: None)
    feed.wanted.clear()
    asyncio.run(client.app.state.prewarm_jobs()["board"]())
    assert feed.wanted == [], mode


def test_the_account_paths_leave_no_holding_on_the_shared_market_state(fresh_bus, market):
    """#1262 "내 투자" and the holding watch read the holdings' quotes from a source of their own: the shared source's
    memory, the KIS feed's wants and the market stream's latest values and counts never learn HELD - the owner's
    open market stream gets its quote all the same, a second account's none. One broker call for the holdings'
    quotes."""
    mode, client, broker, feed = market
    state = client.app.state
    main = state.prices.main
    _login(client, OWNER)
    book = client.get("/api/portfolio").json()
    assert book["holdings"][0]["price_source"] == broker.name, mode
    assert broker.batches == [[HELD]] and broker.reads == [], mode
    assert HELD not in feed.wanted, mode         # the account path subscribes nothing (the stream below does)

    def the_next_read():                        # the same read again, as new (memory out, the last hand-out forgotten)
        state.account_quotes.source._quotes.clear()
        state.account_quotes._delivered.clear()
        client.portal.call(state.account_quotes.quotes, [HELD])

    _replay, live_ = _market_frames(client, the_next_read)
    assert [data["key"] for event, data in live_ if event == "quote"] == [HELD], mode
    if mode == "legacy":                       # the holding watch runs on the desk's owner (legacy only)
        assert client.put("/api/holding-watch", json={"enabled": True}).status_code == 200
        client.portal.call(state.holding_watch.run_pass, state.book, state.account_quotes.source, None,
                           lambda alerts: alerts)
        assert HELD in state.holding_watch.last, mode
    assert HELD not in main._quotes and not any(HELD in key for key in main._candles), mode
    assert not any(key[1] == HELD for key in market_bus.BUS._latest), mode
    assert market_bus.BUS.stats()["quote"] == 0, mode

    _login(client, OTHER)
    _replay, live_ = _market_frames(client, the_next_read, beats=3)
    assert [event for event, _ in live_ if event == "quote"] == [], mode


def test_the_holding_watch_job_reads_the_accounts_own_source(db_url, egress_db, monkeypatch):
    """#1442 the app's ``holding_watch`` job as it is wired (desk.api): the holdings' quotes and daily bars come from
    the account's own source - the desk's shared source never learns HELD. Every job is started but idle: no network."""
    steps = {}

    async def idle(_self, name, step, _retry, _failed=None):
        steps[name] = step
        await asyncio.Event().wait()

    async def no_prewarm(*_args, **_kwargs):
        return None

    broker, feed = _MarketBroker(), _Feed()
    monkeypatch.setattr(jobs.Jobs, "run_forever", idle)
    monkeypatch.setattr(prewarm, "run", no_prewarm)
    monkeypatch.setattr(api_module, "make_broker", lambda *_args, **_kwargs: broker)
    monkeypatch.setattr(kis_stream, "make", lambda _settings, _tokens: feed)
    monkeypatch.setattr(live, "is_open", _open)
    monkeypatch.setattr(prices_module, "yahoo_candles", lambda _t, _i, count: [Bar(**b) for b in _crash()[-count:]])
    app = create_app(Settings(database_url=db_url, fake_runs=False, fake_delay=0, macro_interval_sec=3600),
                     runner=make_fake_runner(0), estimator=_NoEstimates())
    with TestClient(app, base_url="https://testserver") as client:
        _login(client, OWNER)
        assert client.put("/api/holding-watch", json={"enabled": True}).status_code == 200
        client.portal.call(steps["holding_watch"])
        state = app.state
        assert HELD in state.holding_watch.last                         # read and judged
        own, main = state.account_quotes.source, state.prices.main
        assert HELD in own._quotes and any(HELD in key for key in own._candles)
        assert HELD not in main._quotes and not any(HELD in key for key in main._candles)
        assert broker.batches == [[HELD]] and broker.reads == [] and HELD not in feed.wanted


def test_a_second_account_reads_its_own_quotes_never_the_ones_the_owner_read(market):
    """#1230 the owner's read of a ticker is kept QUOTE_TTL_SEC (its price and read time): a second account asking
    within that time reads the broker itself, so it cannot tell that someone read that ticker lately; the owner's
    read stays the owner's. Its board reads its broker quotes in one call."""
    mode, client, broker, _feed = market
    _login(client, OWNER)
    first = client.get(f"/api/quote?ticker={FREE}").json()
    reads = len(broker.reads)
    broker.price = P2
    _login(client, OTHER)
    second = client.get(f"/api/quote?ticker={FREE}").json()
    assert len(broker.reads) == reads + 1, mode
    board = client.get(f"/api/estimates?tickers={CANARY},{FREE},ZQXA").json()["items"]
    _login(client, OWNER)
    third = client.get(f"/api/quote?ticker={FREE}").json()
    assert (first["price"], second["price"], third["price"]) == (P1, P2, P1), mode
    assert third["fetched_at"] == first["fetched_at"] and len(broker.reads) == reads + 1, mode
    assert broker.batches == [[CANARY, "ZQXA"]], mode         # FREE: its own read a moment ago
    assert {row["ticker"]: (row["quote_source"], row["price"]) for row in board} == {
        CANARY: (broker.name, P2), FREE: (broker.name, P2), "ZQXA": (broker.name, P2)}, mode


def test_an_owner_check_that_fails_leaves_the_owner_off_the_feed_too(market, monkeypatch):
    """#1230 fails closed: a request whose owner check raises reads as a guest - even the owner's."""
    mode, client, broker, feed = market
    _login(client, OWNER)

    def broken(*_args):
        raise RuntimeError("the owner check failed")

    if mode == PROTECTED:
        monkeypatch.setattr(OwnerResources, "current", broken)
    else:
        monkeypatch.setattr(Auth, "owner_id", broken)
    assert client.get(f"/api/quote?ticker={CANARY}").json()["source"] == broker.name, mode
    assert client.get(f"/api/estimates?tickers={CANARY}").json()["items"][0]["quote_source"] == broker.name, mode
    assert feed.wanted == [], mode


def test_the_owners_live_stream_ends_once_it_is_no_longer_the_owners(market, monkeypatch):
    """#1230 the live chart opened in the owner's view (the KIS trade, 1 s rounds) ends at its next session check
    once the binding moved or the approval lapsed (protected) or another account is the owner (legacy) - a
    reconnect is judged again."""
    mode, client, _broker, _feed = market
    _login(client, OWNER)
    frames = _live_frames(client, CANARY)
    assert next(frames)["quote"]["source"] == "kis", mode
    if mode == PROTECTED:
        monkeypatch.setattr(OwnerResources, "current", lambda self, owners: False)
    else:
        monkeypatch.setattr(Auth, "owner_id", lambda self: -1)
    rest = list(itertools.islice(frames, 500))
    assert len(rest) < 500, mode                     # ended, not cut off by the test


def _assert_isolated(client, run_id, second_session):
    assert client.get("/api/health").status_code == 503
    for session in (dict(client.cookies), second_session):
        client.cookies.clear()
        client.cookies.update(session)
        assert client.get("/api/auth/me").status_code == 503
        seen = _walk(client, run_id)
        assert {status for status, _, _ in seen.values()} == {503}
        assert not any(marks for _, marks, _ in seen.values())
    assert client.post("/api/auth/login", json={"username": OTHER, "password": PASSWORD}).status_code == 503


def _retained_rows(engine):
    with engine.connect() as conn:
        return tuple(conn.scalar(select(func.count()).select_from(table)) for table in (runs, events, market_alerts))


def test_account_egress_rehearsal_on_one_database(db_url, egress_db, monkeypatch, capsys):
    """CI runs the same egress matrix through both live epochs on isolated PostgreSQL 17."""
    engine, owner_id = egress_db
    policy = PrivacyPolicyStore(engine)
    with _open_desk(db_url, LEGACY) as client:
        legacy_run = _seed(LEGACY, client, engine)
        second_session = _assert_second_account_exits(LEGACY, client, legacy_run)
        _assert_owner_exits(LEGACY, client, legacy_run, preserve_run=True)
        legacy_rows = _retained_rows(engine)
        isolated = policy.transition(PolicyEpoch(LEGACY, 0), ISOLATED)
        assert isolated == PolicyEpoch(ISOLATED, 1)
        _assert_isolated(client, legacy_run, second_session)
        assert _retained_rows(engine) == legacy_rows
    resources = _owner_resources(engine, owner_id)
    assert policy.transition(isolated, PROTECTED) == PolicyEpoch(PROTECTED, 2)
    with _open_desk(db_url, PROTECTED, resources) as client:
        protected_run = _seed(PROTECTED, client, engine)
        assert client.get(f"/api/runs/{legacy_run}").status_code == 404
        second_session = _assert_second_account_exits(PROTECTED, client, protected_run)
        _assert_owner_exits(PROTECTED, client, protected_run, preserve_run=True)
        protected_rows = _retained_rows(engine)
        assert protected_rows[0] > legacy_rows[0]
        monkeypatch.setenv("DESK_DATABASE_URL", db_url)
        capsys.readouterr()
        assert privacy_admin.main(["rollback", "--epoch", "2", "--confirm"]) == 0
        assert json.loads(capsys.readouterr().out) == {"mode": ISOLATED, "epoch": 3}
        isolated = policy.current()
        assert isolated == PolicyEpoch(ISOLATED, 3)
        _assert_isolated(client, protected_run, second_session)
        assert _retained_rows(engine) == protected_rows
    assert policy.transition(isolated, LEGACY) is None
    for role in ("api", "collector", "analyst"):
        for protected in (False, True):
            with pytest.raises(PolicyChanged):
                create_app(Settings(database_url=db_url, role=role, fake_runs=True), protect_run_reads=protected)


def _post_run(client, ticker) -> str:
    posted = client.post("/api/runs", json={"ticker": ticker})
    assert posted.status_code == 201, posted.text
    run_id = posted.json()["id"]
    assert _wait_done(client, run_id)["status"] == "done"
    return run_id


def test_a_second_account_cannot_change_the_owners_runs_nor_the_desks_settings(desk):
    """#1304 the writes and the model spend on what every account reads: deleting the owner's (non-account)
    analysis, rewriting its explanation, the shared paper account's settings and the morning brief's manual
    quota are the owner's (a run: its submitter's too) - in legacy mode as in protected."""
    mode, client, engine = desk
    _login(client, OWNER)
    owners = _post_run(client, SHARED)
    paper = client.get("/api/paper/settings").json()
    _login(client, OTHER)
    theirs = _post_run(client, SHARED)

    listed = {r["id"]: r.get("can_delete") for r in client.get("/api/runs").json()["items"]}
    assert listed[owners] is False and listed[theirs] is True, (mode, listed)   # the delete button follows
    assert client.get(f"/api/runs/{owners}").status_code == 200, mode       # it reads the run ...
    assert client.delete(f"/api/runs/{owners}").status_code == 404, mode    # ... as one it cannot delete
    assert client.get(f"/api/runs/{owners}/explain?refresh=1").status_code == 403, mode
    fresh = client.get(f"/api/runs/{owners}/explain")
    assert fresh.status_code == 200, mode                              # a fresh one, not kept
    assert fresh.json()["can_refresh"] is False, mode                  # #1341 the rewrite button follows
    assert client.put("/api/paper/settings", json={"max_positions": 1}).status_code == 403, mode
    assert client.post("/api/briefs/morning/run").status_code == 403, mode
    assert client.get("/api/briefs/morning/list").json()["generating"] is False, mode
    assert client.post("/api/reports").status_code == 403, mode
    assert client.get("/api/reports").json()["generating"] is False, mode
    mine = client.get(f"/api/runs/{theirs}/explain?refresh=1")
    assert mine.status_code == 200 and mine.json()["can_refresh"] is True, mode   # its own analysis
    assert client.delete(f"/api/runs/{theirs}").status_code == 204, mode

    _login(client, OWNER)
    assert client.get(f"/api/runs/{owners}").status_code == 200, mode
    assert client.get("/api/paper/settings").json() == paper, mode
    with engine.connect() as conn:                                     # nor kept by its call
        kept = conn.scalar(select(func.count()).select_from(events)
                           .where(events.c.run_id == owners, events.c.type == "explain"))
    assert kept == 0, mode


def test_the_owner_still_changes_its_runs_and_the_desks_settings(desk, monkeypatch):
    mode, client, engine = desk
    _login(client, OWNER)
    owners = _post_run(client, SHARED)
    assert client.put("/api/paper/settings", json={"max_positions": 3}).status_code == 200, mode
    assert client.get("/api/paper/settings").json()["max_positions"] == 3, mode
    monkeypatch.setattr(morning_brief, "MANUAL_PER_DAY", 0)              # past the owner check: the day's quota
    assert client.post("/api/briefs/morning/run").status_code == 429, mode
    monkeypatch.setattr(reports, "MANUAL_GAP_SEC", 10**9)
    monkeypatch.setattr(reports.Reports, "last_at", lambda self: datetime.now(UTC))   # past the owner check
    assert client.post("/api/reports").status_code == 429, mode
    assert client.get(f"/api/runs/{owners}/explain?refresh=1").status_code == 200, mode
    kept = client.get(f"/api/runs/{owners}/explain").json()            # the kept one, for the owner
    assert kept["can_refresh"] is True, mode
    with engine.connect() as conn:                                     # #1341 the answer's, never the kept event's
        saved = conn.execute(select(events.c.data).where(events.c.run_id == owners, events.c.type == "explain")
                             .order_by(events.c.seq.desc())).scalars().first()
    saved = json.loads(saved) if isinstance(saved, str) else saved
    assert "can_refresh" not in saved, mode
    _login(client, OTHER)
    seen = client.get(f"/api/runs/{owners}/explain").json()           # the same kept text, not changeable here
    assert seen["can_refresh"] is False and {k: v for k, v in seen.items() if k != "can_refresh"} == saved, mode
    _login(client, OWNER)
    assert client.delete(f"/api/runs/{owners}").status_code == 204, mode


def test_a_second_accounts_plan_stats_leave_out_the_owners_account_runs(desk):
    """#1304 GET /api/stats/plans counts the runs GET /api/runs lists for the account asking."""
    mode, client, engine = desk
    _seed(mode, client, engine)
    owner = client.get("/api/stats/plans").json()
    _login(client, OTHER)
    other = client.get("/api/stats/plans").json()
    if mode == LEGACY:
        assert owner["total"]["plans"] == other["total"]["plans"] + 1, (owner["total"], other["total"])
    else:
        assert owner["total"] == other["total"]


def test_a_run_with_no_submission_recorded_is_changed_by_no_other_account(desk):
    """#1304 an older run (no run_submissions row) is the owner's in legacy mode: another account - even the
    one that asked for it - neither deletes nor rewrites it."""
    mode, client, engine = desk
    _login(client, OTHER)
    older = _post_run(client, SHARED)
    with engine.begin() as conn:
        conn.execute(delete(run_submissions).where(run_submissions.c.run_id == older))
    assert client.get(f"/api/runs/{older}").status_code == 200, mode
    assert client.get(f"/api/runs/{older}/explain?refresh=1").status_code == 403, mode
    assert client.delete(f"/api/runs/{older}").status_code == 404, mode
    if mode == LEGACY:
        _login(client, OWNER)
        assert client.delete(f"/api/runs/{older}").status_code == 204, mode
