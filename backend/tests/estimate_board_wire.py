"""Run the split estimate wire fixture against a built product board on loopback only."""

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from contextlib import ExitStack, asynccontextmanager, contextmanager, suppress
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import httpx
import redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from desk import db
from desk.auth import Auth
from tests.test_split_process_smoke import BACKEND, LOOPBACK, START_TIMEOUT, _loopback_only, _ready

TICKERS = ("NVDA", "005930.KS")
OWNER, PASSWORD = "wire-fixture@example.test", "wire-fixture-only"
MARK_FILE = Path("marks.json")
INITIAL = {"stage": "initial", "at": "2026-11-07T15:00:00+00:00",
           "marks": {"NVDAUSDT": "205", "SAMSUNGUSDT": "164"}}


def _mark_state():
    return json.loads(MARK_FILE.read_text(encoding="utf-8"))


def _wall():
    return datetime.fromisoformat(_mark_state()["at"])


def _clock():
    return time.monotonic() + (_wall() - datetime.fromisoformat(INITIAL["at"])).total_seconds()


def _worker(role):
    _loopback_only()
    import uvicorn

    from desk import api, demand, estimate, market_bus, roles, sessions
    from desk.settings import Settings
    from tests.test_estimate import CLOSES, FakeBinance

    fixture = FakeBinance()

    def binance(request):
        if request.url.path != "/fapi/v1/premiumIndex":
            return fixture(request)
        state = _mark_state()
        stamp = int(datetime.fromisoformat(state["at"]).timestamp() * 1000) - 2_000
        return httpx.Response(200, json=[{"symbol": name, "markPrice": value, "time": stamp}
                                         for name, value in state["marks"].items()])

    estimator = estimate.BinanceEstimator(
        http=httpx.AsyncClient(base_url="https://fapi.test", transport=httpx.MockTransport(binance)),
        daily_closes=CLOSES.__getitem__, now=_wall, clock=_clock, after_hours=None,
    )
    app = api.create_app(Settings(role=role, fake_runs=True, broker="mock", cookie_secure=True, market_stream=True),
                         estimator=estimator)
    lifespan = app.router.lifespan_context
    stop = Path(f"{role}.stop")

    class FixtureServer(uvicorn.Server):
        async def on_tick(self, counter):
            return stop.exists() or await super().on_tick(counter)

    @asynccontextmanager
    async def fixture_lifespan(app):
        async with lifespan(app):
            if role == "api":
                for ticker in TICKERS:
                    if not await estimator.resolve(ticker):
                        raise ValueError("fixture contract missing")
            yield

    serve, runs, session, trading_soon = demand.serve, roles.runs, sessions.session, api.trading_soon
    kr_clock = sessions.kr_clock

    async def collect_stage(handlers, *, batch=None):
        # Drive one collection stage using real demand and its Redis pub/sub route.
        return await serve(handlers, batch=batch) if _mark_state()["stage"] == "sse" else 0

    app.router.lifespan_context = fixture_lifespan
    with (
        patch.object(roles, "runs", lambda r, name: name in {"demand", "demand_wants"} and runs(r, name)),
        patch.object(sessions, "session", lambda _calendar, ticker: session(None, ticker, _wall())),
        patch.object(sessions, "kr_clock", lambda _now: kr_clock(_wall())),
        patch.object(api, "trading_soon", lambda ticker, _now, look: trading_soon(ticker, _wall(), look)),
        patch.object(demand, "serve", collect_stage),
        patch.object(estimate, "SHARED_KEEP_SEC", 2),
        patch.object(market_bus, "BUS", market_bus.Bus(wall=_wall)),
        socket.socket() as listener,
    ):
        listener.bind((LOOPBACK, 0))
        Path(f"{role}.port").write_text(str(listener.getsockname()[1]), encoding="ascii")
        config = uvicorn.Config(app, host=LOOPBACK, access_log=False, log_level="warning", ws="none",
                                timeout_graceful_shutdown=3)
        FixtureServer(config).run(sockets=[listener])


def _free_port():
    with socket.socket() as listener:
        listener.bind((LOOPBACK, 0))
        return listener.getsockname()[1]


def _verify_closed(ports):
    deadline = time.monotonic() + 10
    pending = list(ports)
    while pending and time.monotonic() < deadline:
        open_ports = []
        for port in pending:
            with socket.socket() as probe:
                probe.settimeout(0.5)
                if probe.connect_ex((LOOPBACK, port)) == 0:
                    open_ports.append(port)
        pending = open_ports
        if pending:
            time.sleep(0.1)  # Windows may briefly retain a WSL port forward after Redis exits.
    if pending:
        raise RuntimeError(f"fixture listeners still open: {pending}")


@contextmanager
def _child(args, folder, name, *, stop=None, **options):
    log = folder / f"{name}.log"
    with log.open("wb") as output:
        child = subprocess.Popen(args, cwd=folder, stdout=output, stderr=subprocess.STDOUT, **options)
        try:
            yield child
        except BaseException:
            print(log.read_text(encoding="utf-8", errors="replace")[-3000:], file=sys.stderr)
            raise
        finally:
            if stop is not None and child.poll() is None:
                stop.touch()
                with suppress(subprocess.TimeoutExpired):
                    child.wait(timeout=8)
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
        raise ValueError("DESK_ESTIMATE_WIRE_REDIS must be a JSON argv array")
    port, password = _free_port(), uuid4().hex
    config = f'bind {LOOPBACK}\nport {port}\nprotected-mode yes\nsave ""\nappendonly no\nrequirepass {password}\n'
    with _child([*command, "-"], folder, "redis", stdin=subprocess.PIPE) as child:
        child.stdin.write(config.encode("ascii"))
        child.stdin.close()
        with redis.Redis(host=LOOPBACK, port=port, password=password, retry=Retry(NoBackoff(), 0),
                         socket_connect_timeout=0.5, socket_timeout=0.5) as probe:
            deadline = time.monotonic() + START_TIMEOUT
            while child.poll() is None and time.monotonic() < deadline:
                try:
                    if probe.ping():
                        break
                except (redis.ConnectionError, redis.TimeoutError):
                    time.sleep(0.1)
            else:
                raise RuntimeError("disposable Redis did not start")
            try:
                yield port, password
            finally:
                with suppress(redis.RedisError):
                    probe.shutdown(nosave=True)
                with suppress(subprocess.TimeoutExpired):
                    child.wait(timeout=5)


def _run(playwright, command):
    frontend = BACKEND.parent / "frontend"
    with TemporaryDirectory(prefix="desk-estimate-wire-") as temp, ExitStack() as stack:
        folder = Path(temp)
        url = f"sqlite:///{(folder / 'fixture.db').as_posix()}"
        (folder / MARK_FILE).write_text(json.dumps(INITIAL), encoding="utf-8")
        db.migrate(url)
        engine = db.make_engine(url)
        try:
            Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(OWNER, PASSWORD)
        finally:
            engine.dispose()
        redis_port, password = stack.enter_context(_redis(folder, command))
        env = {name: os.environ[name] for name in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP") if name in os.environ}
        env.update(PYTHONPATH=str(BACKEND), DESK_DATABASE_URL=url,
                   DESK_REDIS_URL=f"redis://{LOOPBACK}:{redis_port}/0",
                   DESK_REDIS_PASSWORD=password, DESK_REDIS_CACHE_KEY=uuid4().hex,
                   OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1")
        client = stack.enter_context(httpx.Client(trust_env=False))
        workers = {}
        for role in ("api", "collector"):
            args = [sys.executable, "-B", str(Path(__file__).resolve()), "--worker", role]
            workers[role] = stack.enter_context(
                _child(args, folder, role, stop=folder / f"{role}.stop", env=env, stdin=subprocess.DEVNULL))
        origins = {role: _ready((child, folder / f"{role}.port", folder / f"{role}.log"), client, role)
                   for role, child in workers.items()}
        frontend_port = _free_port()
        subprocess.run(["node", str(frontend / "tests/estimate-board-wire.mjs"), str(playwright),
                        origins["api"], str(folder / MARK_FILE), str(frontend_port)],
                       cwd=frontend, check=True, timeout=90)
    ports = [redis_port, frontend_port, *(int(url.rsplit(":", 1)[1]) for url in origins.values())]
    _verify_closed(ports)
    print(f"closed loopback listeners: {ports}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("playwright", type=Path, nargs="?")
    parser.add_argument("--worker", choices=("api", "collector"))
    args = parser.parse_args()
    if args.worker:
        with patch.object(Path, "home", return_value=Path.cwd()):
            _worker(args.worker)
    else:
        raw = os.environ.get("DESK_ESTIMATE_WIRE_REDIS")
        if not raw or args.playwright is None:
            parser.error("supply Playwright index.mjs and DESK_ESTIMATE_WIRE_REDIS")
        _run(args.playwright.resolve(), json.loads(raw))


if __name__ == "__main__":
    main()
