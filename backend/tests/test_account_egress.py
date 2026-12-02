"""#775 every exit of the broker account in one table: the owner's holdings, fills, the runs that read them and
what is derived from those reach the owner and no other account - legacy (the deployed mode) and protected."""

import json
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from secrets import randbits

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, insert, select

from desk import api as api_module
from desk import market_bus, privacy_admin, run_queue
from desk.account_owner import AccountOwnerStore
from desk.api import create_app
from desk.auth import Auth
from desk.broker.base import Fill, Holding
from desk.broker.mock import MockBroker
from desk.db import events, make_engine, market_alerts, migrate, now, runs, users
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
    _assert_second_account_exits(mode, client, _seed(mode, client, engine))


# where the account must show for its owner, so the table above cannot pass by finding nothing anywhere
OWNER_SEES = {
    "legacy": {"GET /api/portfolio", "GET /api/review", "GET /api/review?days=180", "GET /api/runs",
               "GET /api/runs?size=100", "GET /api/runs/{run}", "GET /api/runs/{run}/events",
               "GET /api/runs/{run}/stream", f"GET /api/alerts/today?date={TODAY}", "GET /api/holding-watch",
               "CHAT recent_runs", "GET /api/paper/trades"},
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


def _market_frames(client, until, last="quote"):
    """The market stream's frames for the held ticker up to ``ready``, then (``until`` called in between) to
    ``last``."""
    with client.stream("GET", f"/api/stream/market?channels=quote&tickers={HELD}") as response:
        assert response.status_code == 200
        lines = response.iter_lines()
        first = _frames(lines, "ready")
        until()
        return first, _frames(lines, last)


def test_a_second_accounts_market_stream_never_gets_a_quote_the_owner_read(fresh_bus, desk):
    """#1221 "내 투자" reads the held ticker's quote and the desk publishes it to the market stream: a second
    account asking for that ticker gets neither its replay nor the live event - only the trades its own
    subscription makes - so it cannot tell which tickers the owner holds. The owner's stream gets them."""
    mode, client, _engine = desk
    _login(client, OWNER)
    assert client.get("/api/portfolio").status_code == 200        # reads HELD's quote: published as a read
    assert market_bus.BUS.stats()["quote"] >= 1

    def owner_reads_then_a_trade():
        market_bus.publish("quote", HELD, {"price": AVERAGE, "read": "owner"}, "toss")
        market_bus.publish("quote", HELD, {"price": AVERAGE, "read": "trade"}, "kis", feed=True)

    _login(client, OTHER)
    replay, live = _market_frames(client, owner_reads_then_a_trade)
    assert [event for event, _ in replay] == ["ready"], mode
    assert replay[-1][1]["degraded"] == ["quote"], mode           # nothing of its own yet: it reads over REST
    assert [data["payload"]["read"] for event, data in live if event == "quote"] == ["trade"], mode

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
