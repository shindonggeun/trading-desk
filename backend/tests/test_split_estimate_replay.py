"""Opt-in wall-clock replay of the off-hours estimate through separate backend roles and Redis."""

from __future__ import annotations

import asyncio
import json
import math
import os
import socket
import subprocess
import sys
import time
from collections import Counter
from contextlib import asynccontextmanager, contextmanager, suppress
from datetime import timedelta
from itertools import pairwise
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
import redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from desk import db
from desk.auth import Auth
from tests.test_split_process_smoke import BACKEND, LOOPBACK, START_TIMEOUT, _loopback_only, _ready

TICKERS = ("NVDA", "BRK-B")
SAMPLES_PER_TICKER = 7
GAP_LIMIT = 12
RELEASE_LIMIT = 60
MARKS = "/fapi/v1/premiumIndex"
OWNER = "split-estimates@example.test"
PASSWORD = "split-estimates-fixture-only"


@contextmanager
def _child(args, folder, name, **kwargs):
    with (folder / f"{name}.log").open("wb") as output:
        child = subprocess.Popen(args, cwd=folder, stdout=output, stderr=subprocess.STDOUT, **kwargs)
        try:
            yield child
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)


@contextmanager
def _redis(folder, command):
    if not isinstance(command, list) or not command or not all(isinstance(arg, str) and arg for arg in command):
        raise ValueError("DESK_ESTIMATE_REPLAY_REDIS must be a JSON array of command arguments")
    with socket.socket() as listener:
        listener.bind((LOOPBACK, 0))
        port = listener.getsockname()[1]
    password = uuid4().hex
    config = (f'bind {LOOPBACK}\nport {port}\nprotected-mode yes\nsave ""\n'
              f'appendonly no\nrequirepass {password}\n')

    with _child([*command, "-"], folder, "redis", stdin=subprocess.PIPE) as child:
        child.stdin.write(config.encode("ascii"))
        child.stdin.close()
        with redis.Redis(host=LOOPBACK, port=port, password=password, retry=Retry(NoBackoff(), 0),
                         socket_connect_timeout=0.3, socket_timeout=0.5) as probe:
            deadline = time.monotonic() + START_TIMEOUT
            while time.monotonic() < deadline and child.poll() is None:
                try:
                    if probe.ping():
                        break
                except (redis.ConnectionError, redis.TimeoutError):
                    time.sleep(0.1)
            else:
                pytest.fail(f"disposable Redis did not start; see {folder / 'redis.log'}")
            try:
                yield f"redis://{LOOPBACK}:{port}/0", password
            finally:
                with suppress(redis.RedisError):
                    probe.shutdown(nosave=True)


def _serve(role: str):
    """Run inside an isolated interpreter. Keep the production demand jobs and SSE route."""
    _loopback_only()
    import uvicorn

    from desk import api, demand, market_bus, roles, sessions
    from desk.estimate import SHARED_NS, BinanceEstimator
    from desk.settings import Settings
    from tests.test_estimate import CLOSES, SATURDAY_KST_10AM
    from tests.test_estimate_stream import StampedBinance

    fixture = StampedBinance()

    async def delayed_fixture(request):
        if request.url.path == MARKS:
            delay = (0.05, 0.15, 0.30)[fixture.calls.count(MARKS) % 3]
            await asyncio.sleep(delay)
        return fixture(request)

    http = httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(delayed_fixture))
    estimator = BinanceEstimator(http=http, daily_closes=CLOSES.__getitem__, now=lambda: SATURDAY_KST_10AM)
    run_pass = demand.serve

    def append_pass(row):
        with Path("collector.jsonl").open("a", encoding="utf-8") as log:
            print(json.dumps(row), file=log)

    async def record_pass(handlers, *, batch=None):
        started = time.monotonic()
        first_call = len(fixture.calls)
        completed = []

        async def estimate(ticker):
            await handlers[SHARED_NS](ticker)
            completed.append(time.monotonic())

        served = await run_pass({**handlers, SHARED_NS: estimate}, batch=batch)
        row = {"started": started, "completed": completed, "served": served,
               "requests": Counter(fixture.calls[first_call:])}
        await asyncio.to_thread(append_pass, row)
        return served

    runs = roles.runs
    trading_soon = api.trading_soon
    session = sessions.session
    settings = Settings(role=role, fake_runs=True, cookie_secure=False, market_stream=True, broker="mock")
    app = api.create_app(settings, estimator=estimator)
    lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def replay_lifespan(app):
        async with lifespan(app):
            if role == "api":
                # Off-hours SSE consults the contract list already read by the board.
                for ticker in TICKERS:
                    assert await estimator.resolve(ticker)
            yield

    app.router.lifespan_context = replay_lifespan
    with (
        patch.object(roles, "runs", lambda role, name: name in {"demand", "demand_wants"} and runs(role, name)),
        patch.object(api, "trading_soon", lambda ticker, _now, look: trading_soon(ticker, SATURDAY_KST_10AM, look)),
        patch.object(sessions, "session", lambda calendar, ticker: session(calendar, ticker, SATURDAY_KST_10AM)),
        patch.object(demand, "serve", record_pass),
        patch.object(market_bus, "BUS", market_bus.Bus(wall=lambda: SATURDAY_KST_10AM)),
        socket.socket() as listener,
    ):
        listener.bind((LOOPBACK, 0))
        Path(f"{role}.port").write_text(str(listener.getsockname()[1]), encoding="ascii")
        config = uvicorn.Config(app, host=LOOPBACK, access_log=False, log_level="warning", ws="none")
        uvicorn.Server(config).run(sockets=[listener])


def _wait_for_bus(client, base):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        status = client.get(base + "/api/status")
        status.raise_for_status()
        bus = status.json()["market_stream"]
        if bus["mode"] == "redis" and bus["subscribed"]:
            return
        time.sleep(0.1)
    pytest.fail("API never subscribed to the local Redis market stream")


def _samples(response):
    from desk.estimate import STREAM_SOURCE

    response.raise_for_status()
    assert response.headers["content-type"].startswith("text/event-stream")
    arrivals = {ticker: [] for ticker in TICKERS}
    ids = set()
    ready = False
    deadline = time.monotonic() + 100
    for line in response.iter_lines():
        arrival = time.monotonic()
        assert arrival < deadline, "timed out waiting for estimate SSE samples"
        if line == "event: ready":
            ready = True
        elif ready and line.startswith("data: "):
            event = json.loads(line[6:])
            if event.get("source") != STREAM_SOURCE:
                continue
            assert event["kind"] == "quote" and event["payload"]["state"] == "estimate"
            assert event["event_id"] not in ids
            ids.add(event["event_id"])
            values = arrivals[event["key"]]
            if len(values) < SAMPLES_PER_TICKER:
                values.append(arrival)
            if all(len(values) == SAMPLES_PER_TICKER for values in arrivals.values()):
                return arrivals
    pytest.fail("market SSE disconnected before enough estimate samples arrived")


def test_local_split_estimate_replay(tmp_path):
    raw = os.environ.get("DESK_ESTIMATE_REPLAY_REDIS")
    if not raw:
        pytest.skip("set DESK_ESTIMATE_REPLAY_REDIS to a disposable redis-server command")

    # Each role gets its own interpreter and only local fixture settings.
    url = f"sqlite:///{(tmp_path / 'desk.db').as_posix()}"
    db.migrate(url)
    engine = db.make_engine(url)
    try:
        Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(OWNER, PASSWORD)
    finally:
        engine.dispose()

    with _redis(tmp_path, json.loads(raw)) as (redis_url, password):
        env = {key: os.environ[key] for key in
               ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG", "LC_ALL") if key in os.environ}
        env.update(PYTHONPATH=str(BACKEND), DESK_DATABASE_URL=url, DESK_REDIS_URL=redis_url,
                   DESK_REDIS_PASSWORD=password, DESK_REDIS_CACHE_KEY=uuid4().hex,
                   OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1")
        command = [sys.executable, "-B", str(Path(__file__).resolve())]
        with (
            _child([*command, "api"], tmp_path, "api", env=env, stdin=subprocess.DEVNULL) as api,
            _child([*command, "collector"], tmp_path, "collector", env=env, stdin=subprocess.DEVNULL) as collector,
            httpx.Client(trust_env=False, timeout=20) as client,
        ):
            base = _ready((api, tmp_path / "api.port", tmp_path / "api.log"), client, "api")
            _ready((collector, tmp_path / "collector.port", tmp_path / "collector.log"), client, "collector")
            login = client.post(base + "/api/auth/login", json={"username": OWNER, "password": PASSWORD})
            login.raise_for_status()
            _wait_for_bus(client, base)
            with client.stream("GET", base + "/api/stream/market",
                               params={"channels": "quote", "tickers": ",".join(TICKERS)}) as response:
                arrivals = _samples(response)
            released = time.monotonic()
            time.sleep(RELEASE_LIMIT + 12)
            assert api.poll() is None and collector.poll() is None
            raw_passes = (tmp_path / "collector.jsonl").read_text(encoding="utf-8")

    gaps = sorted(b - a for times in arrivals.values() for a, b in pairwise(times))
    p95 = gaps[math.ceil(0.95 * len(gaps)) - 1]
    # Ignore only an unfinished final log line if it was being written during the snapshot.
    passes = [json.loads(line) for line in raw_passes.splitlines(keepends=True) if line.endswith("\n")]
    active = [row for row in passes if row["completed"]]
    last_collection = max(at for row in active for at in row["completed"])
    tail = max(0.0, last_collection - released)
    idle = [row for row in passes if row["started"] > released + RELEASE_LIMIT]
    print(json.dumps({"samples_per_ticker": SAMPLES_PER_TICKER, "gap_count": len(gaps),
                      "p95_gap_seconds": round(p95, 3), "last_collection_after_close_seconds": round(tail, 3),
                      "requests_by_collection_pass": [row["requests"] for row in active],
                      "idle_passes_after_deadline": len(idle)}, ensure_ascii=False))
    assert p95 <= GAP_LIMIT
    assert tail <= RELEASE_LIMIT
    assert idle and all(row["served"] == 0 and not row["requests"] for row in idle)
    assert len(active) >= SAMPLES_PER_TICKER and all(row["served"] == len(TICKERS) for row in active)
    assert all(row["requests"].get(MARKS, 0) <= 1 for row in passes)


if __name__ == "__main__":
    # Module-level cache paths in the application are resolved as it is imported.
    with patch.object(Path, "home", return_value=Path.cwd()):
        _serve(sys.argv[1])
