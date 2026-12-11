"""#1381 a screen process's sync ``def`` routes (anyio's worker threads) start no thread on the event loop: the
lifespan starts anyio's workers ahead (desk.pools.prestart_anyio) and keeps them (desk.pools.anyio_workers_kept),
and each request's view (desk.view, #1335 · #1354) still reaches the worker that runs its handler."""

import asyncio
import math
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import patch

import anyio.to_thread
from anyio._backends._asyncio import WorkerThread, _threadpool_idle_workers
from fastapi.testclient import TestClient

from desk import pools, view
from desk.api import COOKIE, create_app
from desk.auth import Auth
from desk.db import make_engine
from desk.runner import make_fake_runner
from desk.settings import Settings
from tests.test_api import OWNER, PASSWORD

OTHER = "anyio-other"
# the sync ``def`` routes a screen asks beside its async ones (tests/loop_profile.py SYNC_PATHS)
SYNC_PATHS = ("/api/auth/me", "/api/config", "/api/status", "/api/runs")


@contextmanager
def _starts(loop_tid: list[int]):
    """Every ``Thread.start`` meanwhile, as (on the loop thread ``loop_tid[0]``, the new thread's name)."""
    rows: list[tuple[bool, str]] = []
    original = threading.Thread.start

    def start(thread):
        rows.append((threading.get_ident() == loop_tid[0], thread.name))
        return original(thread)

    with patch.object(threading.Thread, "start", start):
        yield rows


def _age_idle_workers() -> int:
    """On the loop: anyio's idle workers as if idle an hour more (a screen opened after a pause longer than
    anyio's 10 s); how many there are."""
    idle = _threadpool_idle_workers.get()
    for worker in idle:
        worker.idle_since -= 3600
    return len(idle)


def _burst(n: int, aged: bool) -> list[tuple[bool, str]]:
    """``n`` sync calls at once after ``n`` workers were started and (``aged``) idled past their expiry: the
    threads started meanwhile."""
    async def go():
        loop_tid = [threading.get_ident()]
        gate = threading.Event()
        calls = [asyncio.ensure_future(anyio.to_thread.run_sync(gate.wait, 5)) for _ in range(n)]
        await asyncio.sleep(0.05)
        gate.set()
        await asyncio.gather(*calls)
        if aged:
            assert _age_idle_workers() == n
        with _starts(loop_tid) as rows:
            await asyncio.gather(*(anyio.to_thread.run_sync(gate.wait, 5) for _ in range(n)))
        return rows

    return asyncio.run(go())


def test_anyio_starts_workers_on_the_loop_after_a_pause_unless_they_are_kept():
    """anyio 은 유휴 기한이 지난 워커를 다음에 내줄 때 정리하고, 유휴 워커가 없으면 루프 위에서 새로 띄운다.
    anyio_workers_kept 안에서는 정리하지 않아 다시 띄우지 않는다(이 시험이 깨지면 anyio 내부 구조가 바뀐 것)."""
    assert _burst(4, aged=False) == []
    pruned = _burst(4, aged=True)
    assert pruned and all(on_loop and name == "AnyIO worker thread" for on_loop, name in pruned)
    with pools.anyio_workers_kept() as kept:
        assert kept and WorkerThread.MAX_IDLE_TIME == math.inf
        assert _burst(4, aged=True) == []
    assert WorkerThread.MAX_IDLE_TIME == 10


def test_without_anyios_worker_layout_nothing_is_kept_and_nothing_fails():
    with patch.dict(sys.modules, {"anyio._backends._asyncio": None}), pools.anyio_workers_kept() as kept:
        assert kept is False
    assert WorkerThread.MAX_IDLE_TIME == 10

def test_prestart_anyio_starts_as_many_workers_as_the_default_limiter_and_holds_none():
    async def go():
        limiter = anyio.to_thread.current_default_thread_limiter()
        started = await pools.prestart_anyio()
        idle = len(_threadpool_idle_workers.get())
        return started, int(limiter.total_tokens), idle, limiter.borrowed_tokens

    started, tokens, idle, borrowed = asyncio.run(go())
    assert started == tokens == idle          # every worker idle again: the gate opened once all were held
    assert borrowed == 0


def test_a_screen_burst_of_sync_routes_starts_no_thread_on_the_loop_and_keeps_each_requests_view(db_url):
    """기동 뒤 sync 경로 burst(유휴 기한이 지난 뒤)에서 루프 스레드의 Thread.start 0. 같은 미리 띄운 워커들이
    소유자 · 다른 계정 요청을 번갈아 맡아도 각 요청의 계정 뷰(desk.view)가 그 요청의 핸들러에만 간다."""
    app = create_app(Settings(database_url=db_url, fake_runs=True, fake_delay=0, role="api"),
                     runner=make_fake_runner(0))

    def probe():                                  # a sync route: anyio's worker thread
        return {"guest": view.guest(), "thread": threading.current_thread().name, "ident": threading.get_ident()}

    app.get("/api/anyio-view-probe")(probe)
    engine = make_engine(db_url)
    auth = Auth(engine, timedelta(hours=1), timedelta(hours=1))
    auth.create_user(OWNER, PASSWORD)              # legacy: the first account is the owner
    auth.create_user(OTHER, PASSWORD)
    engine.dispose()
    client = TestClient(app, base_url="https://testserver")
    with client:
        cookies = {}
        for name in (OWNER, OTHER):               # each account's session, sent as its own Cookie header below
            assert client.post("/api/auth/login", json={"username": name, "password": PASSWORD}).status_code == 204
            cookies[name] = {"Cookie": f"{COOKIE}={client.cookies.get(COOKIE)}"}
            client.cookies.clear()
        loop_tid = [client.portal.call(threading.get_ident)]
        assert WorkerThread.MAX_IDLE_TIME == math.inf
        limit = int(client.portal.call(lambda: anyio.to_thread.current_default_thread_limiter().total_tokens))
        assert client.portal.call(_age_idle_workers) >= limit     # started ahead, now as if idle past 10 s
        burst = [(OWNER, p) for p in SYNC_PATHS for _ in range(2)] + [(OTHER, p) for p in SYNC_PATHS]
        probes = [(OWNER, "/api/anyio-view-probe"), (OTHER, "/api/anyio-view-probe")] * 6
        jobs = burst + probes
        with _starts(loop_tid) as rows, ThreadPoolExecutor(len(jobs)) as senders:
            got = list(senders.map(lambda job: (*job, client.get(job[1], headers=cookies[job[0]])), jobs))
        assert [r for r in rows if r[0]] == []
        assert all(res.status_code == 200 for _, _, res in got), [(p, res.status_code) for _, p, res in got]
        seen = [(name, res.json()) for name, path, res in got if path == "/api/anyio-view-probe"]
        assert all(body["thread"] == "AnyIO worker thread" for _, body in seen)
        assert all(body["guest"] is (name == OTHER) for name, body in seen)
        mes = {name: res.json()["username"] for name, path, res in got if path == "/api/auth/me"}
        assert mes == {OWNER: OWNER, OTHER: OTHER}
        # one after another, the accounts in turn: anyio hands the last idle worker out first, so one worker
        # serves both - each still sees its own request's view
        served: dict[int, set[str]] = {}
        for name in (OWNER, OTHER) * 5:
            body = client.get("/api/anyio-view-probe", headers=cookies[name]).json()
            assert body["guest"] is (name == OTHER)
            served.setdefault(body["ident"], set()).add(name)
        assert any(names == {OWNER, OTHER} for names in served.values())
    assert WorkerThread.MAX_IDLE_TIME == 10        # anyio's own again once the app stops
