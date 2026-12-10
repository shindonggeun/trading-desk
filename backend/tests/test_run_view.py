"""#1336 a run runs with the view of the request that submitted it (desk.view), in either deployment.

``all`` (direct) runs a submitted run in the request's own task: it inherits the request's view. The split queues it
for the analyst, whose background work is the owner's by default - so the view the submitting request had is stored
with the run (private options key) and the analyst runs the claimed run as a guest unless that view was the owner's
and its submitter is still the market owner. No stored view (an older run), no owner check or a failing one: a guest.
"""

import asyncio
import time
from datetime import timedelta

from sqlalchemy import select

from desk import run_queue, view
from desk.auth import Auth
from desk.broker.mock import MockBroker
from desk.consensus import fake_summariser
from desk.db import make_engine, migrate, runs, users
from desk.run_access import OWNER_VIEW, SUBMITTED_VIEW
from desk.runner import Hub, RunManager, RunRequest, make_fake_runner
from desk.store import Store
from tests.test_api import OWNER, PASSWORD, _client

OTHER = "run-view-other"
_DATE = "2026-11-20"


def _recording(seen: dict):
    """The fake runner, noting the view its worker thread runs with (the run's view: to_thread copies it)."""
    fake = make_fake_runner(0)

    def run(request, emit, portfolio):
        seen[request.ticker] = view.guest()
        return fake(request, emit, portfolio)

    return run


def _manager(store, seen, *, market_owner=None, direct=False):
    # no model call: the scripted consensus, no translation (as a fake_runs app)
    return RunManager(store, Hub(), _recording(seen), MockBroker(), max_concurrent=4, direct=direct,
                      summariser=fake_summariser, translator=None, market_owner=market_owner)


def _stored(engine, run_id):
    with engine.connect() as conn:
        return conn.scalar(select(runs.c.options).where(runs.c.id == run_id))


def _user_id(engine, username):
    with engine.connect() as conn:
        return conn.scalar(select(users.c.id).where(users.c.username == username))


async def _drain(store, run_ids, timeout=30.0):
    deadline = time.monotonic() + timeout
    while {store.get_run(r)["status"] for r in run_ids} - {"done", "failed"}:
        assert time.monotonic() < deadline, "runs did not finish"
        await asyncio.sleep(0.02)


def _claim_all(engine, store, manager, run_ids):
    queue = run_queue.RunQueue(store, manager, run_queue.Holder(engine))

    async def go():
        try:
            while await queue.take():
                pass
            await _drain(store, run_ids)
        finally:
            await queue.close()

    asyncio.run(go())


def test_the_analyst_runs_each_queued_run_with_its_submitters_view(db_url):
    # one HTTP client (the api role queues; the analyst below is no second app on the database)
    client = _client(db_url, role="api")
    engine = make_engine(db_url)
    try:
        with client as api:
            Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(OTHER, PASSWORD)
            owned = api.post("/api/runs", json={"ticker": "NVDA", "trade_date": _DATE}).json()
            # the app hands its RunManager the market owner check (the analyst's is the same create_app)
            assert api.app.state.manager.market_owner() == _user_id(engine, OWNER)
            api.post("/api/auth/logout")
            assert api.post("/api/auth/login", json={"username": OTHER, "password": PASSWORD}).status_code == 204
            other = api.post("/api/runs", json={"ticker": "AAPL", "trade_date": _DATE}).json()
        store = Store(engine)
        owner_id = _user_id(engine, OWNER)
        # an older run: queued before #1336, no stored view - though its submitter is the owner
        older = store.create_run("MSFT", _DATE, {"ticker": "MSFT", "trade_date": _DATE, "use_portfolio": False},
                                 first_event={"type": "status", "agent": "system", "content": "queued"},
                                 guarded_writer=True, authenticated_submitter_id=owner_id)
        assert _stored(engine, owned["id"])[SUBMITTED_VIEW] == OWNER_VIEW
        assert SUBMITTED_VIEW not in _stored(engine, other["id"])
        assert SUBMITTED_VIEW not in owned["options"] and SUBMITTED_VIEW not in store.get_run(owned["id"])["options"]

        seen: dict[str, bool] = {}
        _claim_all(engine, store, _manager(store, seen, market_owner=lambda: owner_id),
                   [owned["id"], other["id"], older])
        assert seen == {"NVDA": False, "AAPL": True, "MSFT": True}
        assert {store.get_run(r)["status"] for r in (owned["id"], other["id"], older)} == {"done"}
    finally:
        engine.dispose()


def _owner_run(db_url):
    migrate(db_url)
    engine = make_engine(db_url)
    Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(OWNER, PASSWORD)
    store = Store(engine)
    owner_id = _user_id(engine, OWNER)
    run_id = store.create_run("NVDA", _DATE, {"ticker": "NVDA", "trade_date": _DATE, "use_portfolio": False},
                              first_event={"type": "status", "agent": "system", "content": "queued"},
                              guarded_writer=True, authenticated_submitter_id=owner_id, owner_view=True)
    return engine, store, owner_id, run_id


def test_an_owner_run_whose_owner_check_changed_before_it_runs_is_a_guests(db_url):
    engine, store, owner_id, run_id = _owner_run(db_url)

    def broken():
        raise RuntimeError("database gone")

    try:
        for market_owner in (lambda: None,              # the approval lapsed: no market owner
                             lambda: owner_id + 1,      # the binding moved to another account
                             broken,                    # the check failed
                             None):                     # no owner check at all
            with engine.begin() as conn:
                conn.execute(runs.update().where(runs.c.id == run_id).values(status="queued", started_at=None))
            seen: dict[str, bool] = {}
            _claim_all(engine, store, _manager(store, seen, market_owner=market_owner), [run_id])
            assert seen == {"NVDA": True}
        with engine.begin() as conn:                    # and still the owner: the owner's view
            conn.execute(runs.update().where(runs.c.id == run_id).values(status="queued", started_at=None))
        seen = {}
        _claim_all(engine, store, _manager(store, seen, market_owner=lambda: owner_id), [run_id])
        assert seen == {"NVDA": False}
    finally:
        engine.dispose()


def test_a_caller_cannot_write_the_stored_view_into_the_options(db_url):
    migrate(db_url)
    engine = make_engine(db_url)
    store = Store(engine)
    try:
        run_id = store.create_run("NVDA", _DATE, {"ticker": "NVDA", "trade_date": _DATE, SUBMITTED_VIEW: OWNER_VIEW})
        assert SUBMITTED_VIEW not in _stored(engine, run_id)
    finally:
        engine.dispose()


def test_a_non_direct_start_without_a_stored_view_is_a_guests(db_url):
    engine, store, owner_id, run_id = _owner_run(db_url)
    seen: dict[str, bool] = {}
    manager = _manager(store, seen, market_owner=lambda: owner_id)

    async def go():
        manager.start(run_id, RunRequest("NVDA", _DATE))      # no submitted_view: never the background's view
        await _drain(store, [run_id])

    try:
        store.claim_queued()
        asyncio.run(go())
        assert seen == {"NVDA": True}
    finally:
        engine.dispose()


def test_all_still_runs_a_submitted_run_with_the_requests_own_view(db_url):
    migrate(db_url)
    engine = make_engine(db_url)
    store = Store(engine)
    seen: dict[str, bool] = {}
    # the stored view and the owner check are the split's: direct follows the submitting request only
    manager = _manager(store, seen, market_owner=lambda: None, direct=True)

    async def go():
        owner = manager.submit(RunRequest("NVDA", _DATE), owner_view=False)    # outside a request: the owner's
        view.GUEST.set(True)                                                   # a guest's request
        guest = manager.submit(RunRequest("AAPL", _DATE), owner_view=True)
        await _drain(store, [owner, guest])

    try:
        asyncio.run(go())
        assert seen == {"NVDA": False, "AAPL": True}
    finally:
        engine.dispose()
