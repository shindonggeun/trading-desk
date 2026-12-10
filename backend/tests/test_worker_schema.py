"""Role-specific startup uses the same schema head in SQLite and PostgreSQL."""

import asyncio
import gc
import sys
import threading
import traceback
import weakref
from concurrent.futures import ThreadPoolExecutor

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from desk import api, db
from desk.runner import make_fake_runner
from desk.settings import Settings


def _app(url, role):
    return api.create_app(Settings(database_url=url, role=role, fake_runs=True, macro_interval_sec=0),
                          runner=make_fake_runner(0))


@pytest.mark.parametrize("role", ["collector", "analyst"])
def test_a_worker_waits_for_api_to_prepare_the_database(db_url, role, monkeypatch):
    with pytest.raises(RuntimeError, match="DB 스키마"):
        _app(db_url, role)

    with TestClient(_app(db_url, "api")) as client:
        assert client.get("/api/health").status_code == 200

    def no_upgrade(_url):
        pytest.fail("worker must never run upgrade")

    monkeypatch.setattr(api, "migrate", no_upgrade)
    monkeypatch.setattr(command, "upgrade", lambda *_: pytest.fail("worker must never call Alembic upgrade"))
    with TestClient(_app(db_url, role)) as client:
        assert client.get("/api/health").status_code == 200


@pytest.mark.parametrize("role", ["all", "api"])
def test_api_and_all_still_upgrade_on_startup(db_url, role):
    with TestClient(_app(db_url, role)) as client:
        assert client.get("/api/health").status_code == 200
    engine = db.make_engine(db_url)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    finally:
        engine.dispose()


class _Cycle:
    pass


@pytest.mark.parametrize("role", ["all", "api", "collector", "analyst"])
def test_startup_heap_is_frozen_once_every_role_has_started(db_url, role):
    # #1337 what startup left alive leaves the GC (a full collection then skips it); what is made after is
    # collected as before, and leaving the lifespan gives the frozen objects back to the GC
    if role in ("collector", "analyst"):
        with TestClient(_app(db_url, "api")):
            pass                                    # the api prepares the schema a worker only checks
    before = gc.get_freeze_count()
    with TestClient(_app(db_url, role)) as client:
        frozen = gc.get_freeze_count()
        assert frozen > before
        young = {id(o) for o in gc.get_objects()}         # what the GC still walks
        manager = client.app.state.manager                   # built at startup
        preloaded = vars(sys.modules["yfinance"])            # imported by the lifespan ahead of the freeze
        assert id(manager) not in young and id(preloaded) not in young
        assert client.get("/api/health").status_code == 200
        cycle = _Cycle()
        cycle.me = cycle
        dead = weakref.ref(cycle)
        del cycle
        gc.collect()
        assert dead() is None
    assert gc.get_freeze_count() < frozen
    assert any(o is manager for o in gc.get_objects())


def test_a_lazy_import_that_fails_never_stops_startup(db_url, monkeypatch, caplog):
    monkeypatch.setattr(api, "FREEZE_PRELOAD", ("desk.no_such_module_1337",))
    with TestClient(_app(db_url, "api")) as client:
        assert client.get("/api/health").status_code == 200
    assert "desk.no_such_module_1337 not imported ahead of the GC freeze" in caplog.text


def test_worker_start_does_not_create_a_missing_sqlite_file(tmp_path):
    path = tmp_path / "not-created" / "desk.db"
    with pytest.raises(RuntimeError, match="DB 스키마"):
        _app(f"sqlite:///{path.as_posix()}", "analyst")
    assert not path.parent.exists()


@pytest.mark.parametrize("state", ["behind", "ahead", "extra_head"])
def test_worker_rejects_mismatched_schema_without_changing_it(db_url, state):
    if state == "behind":
        command.upgrade(db.alembic_config(db_url), "0001")
    else:
        db.migrate(db_url)
    engine = db.make_engine(db_url)
    versions = text("SELECT version_num FROM alembic_version ORDER BY version_num")
    try:
        with engine.begin() as conn:
            if state == "ahead":
                conn.execute(text("UPDATE alembic_version SET version_num = 'future_test'"))
            elif state == "extra_head":
                conn.execute(text("INSERT INTO alembic_version (version_num) VALUES ('unexpected_test')"))
            previous = conn.execute(versions).scalars().all()
        with pytest.raises(RuntimeError, match="DB 스키마가 이미지와 일치하지"):
            _app(db_url, "collector")
        with engine.connect() as conn:
            assert conn.execute(versions).scalars().all() == previous
    finally:
        engine.dispose()


def test_connection_error_does_not_render_the_db_url_or_driver_message(monkeypatch):
    def unavailable(*_args, **_kwargs):
        raise OperationalError(None, None, RuntimeError("driver-detail-test"))

    monkeypatch.setattr(db, "create_engine", unavailable)
    fixture_url = "postgresql+psycopg://tester:password-test@db.example.test/fixture"
    with pytest.raises(RuntimeError, match="DB 스키마를 읽을 수 없습니다") as caught:
        db.require_schema_at_head(fixture_url)
    rendered = "".join(traceback.format_exception(caught.value))
    assert "password-test" not in rendered
    assert "driver-detail-test" not in rendered


def test_only_the_processes_that_make_runs_import_the_analysis_graph_ahead(db_url, monkeypatch):
    # #1337 all and analyst run the analyses (the graph is theirs to import); api only queues them, the
    # collector never sees one, and scripted runs never touch the graph
    asked: list[tuple[str, ...]] = []
    monkeypatch.setattr(api, "_preload", asked.append)
    for role, fake in (("api", False), ("collector", False), ("analyst", False), ("all", False), ("all", True)):
        settings = Settings(database_url=db_url, role=role, fake_runs=fake, macro_interval_sec=0)
        with TestClient(api.create_app(settings, runner=make_fake_runner(0))) as client:
            assert client.get("/api/health").status_code == 200
        names = asked.pop()
        assert set(api.FREEZE_PRELOAD) <= set(names)
        assert (set(api.FREEZE_PRELOAD_RUNS) <= set(names)) is (role in ("all", "analyst") and not fake), role


@pytest.mark.parametrize("role", ["all", "api", "collector", "analyst"])
def test_only_the_screen_roles_start_their_pools_full(db_url, role, monkeypatch):
    # #1360 api · all fill the screens' pools at startup (no request then starts a thread on the event loop);
    # the collector and the analyst serve no screens and start none ahead
    if role in ("collector", "analyst"):
        with TestClient(_app(db_url, "api")):
            pass                                    # the api prepares the schema a worker only checks
    filled = []
    real = api.pools.prestart
    monkeypatch.setattr(api.pools, "prestart", lambda pool: filled.append(pool) or real(pool))
    with TestClient(_app(db_url, role)) as client:
        default = client.portal.call(lambda: asyncio.get_running_loop()._default_executor)
        screens = (default, api.pools.SOURCE, api.pools.COMPUTE, api.pools.ADMISSION, api.day_sectors.SCREEN_WORKER)
        if role in ("collector", "analyst"):
            assert filled == []
            return
        assert filled == list(screens)
        full = [len(pool._threads) for pool in screens]
        assert full == [pool._max_workers for pool in screens]
        for _ in range(3):
            assert client.get("/api/health").status_code == 200
            assert client.get("/api/runs").status_code in (200, 401)
        assert [len(pool._threads) for pool in screens] == full


def test_the_executor_to_thread_runs_on_is_full_under_uvloop(db_url):
    # #1360 production's loop (uvicorn[standard] picks uvloop) keeps its default executor out of sight: the one
    # the lifespan sets is the one to_thread uses, and it is full
    uvloop = pytest.importorskip("uvloop")
    with TestClient(_app(db_url, "api")):
        pass                                        # the schema, as the other roles' tests prepare it

    async def go():
        app = _app(db_url, "api")
        async with app.router.lifespan_context(app):
            name = await asyncio.to_thread(lambda: threading.current_thread().name)
            started = [t.name for t in threading.enumerate() if t.name.startswith("asyncio_")]
        return name, started

    name, started = uvloop.run(go())
    assert name.startswith("asyncio_")
    assert len(started) == ThreadPoolExecutor()._max_workers


@pytest.mark.parametrize("role", ["all", "api", "collector", "analyst"])
def test_only_the_screen_roles_shorten_the_gil_switch_interval_while_they_serve(db_url, role):
    # #1380 api · all let the event loop take the GIL back sooner from computing threads; the collector and the
    # analyst keep CPython's interval. The process's own value comes back when the app stops.
    if role in ("collector", "analyst"):
        with TestClient(_app(db_url, "api")):
            pass                                    # the api prepares the schema a worker only checks
    before = sys.getswitchinterval()
    assert before != api.SCREEN_SWITCH_SEC                  # else the screen roles' case would show nothing
    with TestClient(_app(db_url, role)) as client:
        assert client.get("/api/health").status_code == 200
        serving = sys.getswitchinterval()                   # the interpreter's, whichever thread reads it
    assert serving == (api.SCREEN_SWITCH_SEC if role in ("all", "api") else before)
    assert sys.getswitchinterval() == before


def test_the_switch_interval_comes_back_when_the_app_fails_while_serving():
    # #1380 an exception through the lifespan's yield still restores the process's interval
    before = sys.getswitchinterval()
    with pytest.raises(RuntimeError), api._switch_interval(api.SCREEN_SWITCH_SEC):
        assert sys.getswitchinterval() == api.SCREEN_SWITCH_SEC
        raise RuntimeError("serving failed")
    assert sys.getswitchinterval() == before
