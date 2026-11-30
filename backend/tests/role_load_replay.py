"""Matched local API observations with concurrent synthetic collector and analyst work (#688)."""

from __future__ import annotations

import asyncio
import json
import multiprocessing as mp
import os
import secrets
import time
from contextlib import ExitStack, suppress
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from desk import api, earnings, events_calendar, loop_lag, market_calendar
from desk.estimate import BinanceEstimator
from desk.runner import RunRequest, make_fake_runner
from tests.screen_cache_benchmark import _block_network, _isolated_app_state, _settings
from tests.secondary_api_latency_benchmark import (
    ROUTES,
    USER,
    _calendar_sources,
    _configure,
    _seed_rows,
    _window,
)
from tests.test_estimate import CLOSES, SATURDAY_KST_10AM, Clock, FakeBinance

WINDOW_SEC = 4.0
OFFSETS = (0.0, 0.55, 1.1, 1.65, 2.2)
API_OFFSET = 0.10
TIMEOUT_SEC = 45.0


async def _schedule(start, delay, operation):
    intervals = []
    for offset in OFFSETS:
        await asyncio.sleep(max(0.0, start + offset + delay - time.monotonic()))
        at = time.monotonic()
        await operation()
        intervals.append((at - start, time.monotonic() - start))
    return intervals


async def _collector(start):
    fake, clock = FakeBinance(), Clock()

    async def upstream(request):
        if request.url.path == "/fapi/v1/premiumIndex":
            await asyncio.sleep(0.18)  # bounded synthetic I/O overlapping each API bundle
        return fake(request)

    http = httpx.AsyncClient(base_url="https://fixture.test", transport=httpx.MockTransport(upstream))
    estimator = BinanceEstimator(http=http, daily_closes=CLOSES.__getitem__,
                                 now=lambda: SATURDAY_KST_10AM, clock=clock, after_hours=None)

    async def collect():
        clock.t += 10
        result = await estimator.collect("NVDA")
        if result is None or result[0].last_close_date != "2026-11-06":
            raise RuntimeError("collector did not produce the expected fixture")
    try:
        intervals = await _schedule(start, 0, collect)
        calls = fake.calls.count("/fapi/v1/premiumIndex")
        if calls != len(OFFSETS):
            raise RuntimeError("incomplete collector workload")
        return intervals
    finally:
        await estimator.aclose()


async def _analyst(start):
    runner = make_fake_runner(0.015)
    request = RunRequest(ticker="SPY", trade_date="2026-11-06")

    async def analyze():
        result = await asyncio.to_thread(runner, request, lambda _event: None, None)
        if not result.final_state.get("final_trade_decision"):
            raise RuntimeError("analyst did not produce the expected fixture")
    return await _schedule(start, 0, analyze)


async def _observe(app, client, role, month, start, scheduled):
    sampler = loop_lag.LoopLag()
    await asyncio.sleep(max(0.0, start - time.monotonic()))
    entered = time.monotonic()
    if entered >= start + API_OFFSET:
        raise RuntimeError(f"{role} missed the start of the observation window")
    app.state.timings.reset()
    heartbeat = asyncio.create_task(sampler.run())
    try:
        async with asyncio.timeout(max(0.0, start + WINDOW_SEC - time.monotonic())):
            async with asyncio.TaskGroup() as tasks:
                jobs = {key: tasks.create_task(fn(start)) for key, fn in scheduled.items()}
        await asyncio.sleep(max(0.0, start + WINDOW_SEC - time.monotonic()))
        lag = sampler.stats()
        finished = time.monotonic()
    finally:
        heartbeat.cancel()
        with suppress(asyncio.CancelledError):
            await heartbeat

    routes = {}
    if "api" in scheduled:
        response = await client.get("/api/perf/timings")
        response.raise_for_status()
        routes = {item["route"]: item for item in response.json()["routes"]}
        if {name: row["count"] for name, row in routes.items()} != dict.fromkeys(ROUTES, len(OFFSETS)):
            raise RuntimeError("incomplete API timing bundle")
    return {
        "role": role, "pid": os.getpid(), "start_offset_sec": entered - start,
        "finish_offset_sec": finished - start,
        "routes": routes, "work": {key: task.result() for key, task in jobs.items()},
        "loop_lag": {key: lag[key] for key in ("samples", "p95_ms", "max_ms")},
    }


async def _role(role, root, month, password, connection):
    os.chdir(root / role)
    events, reports = _calendar_sources(month)
    with (_block_network(), _isolated_app_state(), patch.object(events_calendar, "CACHE", events),
          patch.object(earnings, "CACHE", reports)):
        settings = replace(_settings(root / "desk.db"), role=role)
        app = api.create_app(settings)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                              base_url="https://fixture.test", trust_env=False) as client,
        ):
            if role in ("all", "api"):
                rates = _seed_rows(settings.database_url, password)
                app.state.paper.fetch_rates = lambda: rates
                await _configure(client, password)
                await _window(client, month, bundles=1)
            else:
                login = await client.post("/api/auth/login", json={"username": USER, "password": password})
                login.raise_for_status()
            status = await client.get("/api/status")
            status.raise_for_status()
            if status.json().get("role") != role:
                raise RuntimeError(f"{role} returned an unexpected role")
            connection.send(("ready", role))
            start = await asyncio.to_thread(connection.recv)

            async def screen(at):
                return await _schedule(at, API_OFFSET, lambda: _window(client, month, bundles=1))

            scheduled = {
                "all": {"api": screen, "collector": _collector, "analyst": _analyst},
                "api": {"api": screen},
                "collector": {"collector": _collector},
                "analyst": {"analyst": _analyst},
            }
            return await _observe(app, client, role, month, start, scheduled[role])


def _child(role, root, month, password, connection):
    with connection:
        try:
            payload = asyncio.run(_role(role, root, month, password, connection))
        except Exception as exc:  # noqa: BLE001 - transfer child failures to the controller
            connection.send(("failed", f"{role}: {type(exc).__name__}: {exc}"))
        else:
            connection.send(("ok", payload))


def _receive(connection, expected, deadline):
    if not connection.poll(max(0.0, deadline - time.monotonic())):
        raise TimeoutError(f"timeout waiting for {expected}")
    state, payload = connection.recv()
    if state != expected:
        raise RuntimeError(str(payload))
    return payload


def _stop(process):
    process.join(3)
    if process.is_alive():
        process.terminate()
        process.join(5)
    if process.is_alive():
        process.kill()
        process.join(5)
    if process.is_alive():
        raise RuntimeError(f"process {process.pid} did not stop")
    process.close()


def _assessment(observations):
    work = {key: intervals for item in observations for key, intervals in item["work"].items()}
    if set(work) != {"api", "collector", "analyst"}:
        raise RuntimeError("required workload is missing")
    for intervals in work.values():
        if len(intervals) != len(OFFSETS) or any(not 0 <= begin <= end <= WINDOW_SEC for begin, end in intervals):
            raise RuntimeError("work outside the observation window")
    for api_interval, collected, analyzed in zip(work["api"], work["collector"], work["analyst"], strict=True):
        three = (api_interval, collected, analyzed)
        if max(begin for begin, _ in three) >= min(end for _, end in three):
            raise RuntimeError("API, collector and analyst work did not overlap")
    for item in observations:
        lag = item["loop_lag"]
        if lag["samples"] == 0 or lag["p95_ms"] is None:
            return "unpublished"
    return "observed"


def _run(roles, root, month):
    context = mp.get_context("spawn")
    password = secrets.token_urlsafe(24)
    with ExitStack() as stack:
        processes = []
        channels = []
        for role in roles:
            (root / role).mkdir()
            parent, child = context.Pipe()
            with child:
                process = context.Process(target=_child, args=(role, root, month, password, child))
                process.start()
            stack.callback(_stop, process)
            stack.enter_context(parent)
            processes.append(process)
            channels.append(parent)
            _receive(parent, "ready", time.monotonic() + TIMEOUT_SEC)
        start = time.monotonic() + 0.40
        start_utc = datetime.fromtimestamp(time.time() + start - time.monotonic(), UTC).isoformat()
        for channel in channels:
            channel.send(start)
        observations = [_receive(channel, "ok", start + WINDOW_SEC + TIMEOUT_SEC) for channel in channels]
        for process in processes:
            process.join(5)
            if process.exitcode != 0:
                raise RuntimeError(f"{process.name} did not exit cleanly")
        if len({item["pid"] for item in observations}) != len(roles):
            raise RuntimeError("roles did not have distinct process IDs")
        return {"start_utc": start_utc, "roles": observations}


def main():
    month = datetime.now(market_calendar.KST).strftime("%Y-%m")
    output = {"kind": "synthetic", "window_sec": WINDOW_SEC, "work_offsets_sec": OFFSETS,
              "api_delay_sec": API_OFFSET, "topologies": {}}
    with TemporaryDirectory(prefix="desk-role-load-") as folder:
        for roles in (("all",), ("api", "collector", "analyst")):
            name = roles[0] if roles == ("all",) else "split"
            root = Path(folder) / name
            root.mkdir()
            topology = {}
            try:
                topology = _run(roles, root, month)
                topology["status"] = _assessment(topology["roles"])
            except (EOFError, OSError, RuntimeError) as exc:
                topology.update(status="failed", reason=str(exc) or type(exc).__name__)
            output["topologies"][name] = topology
    print(json.dumps(output, indent=2))
    if any(item["status"] != "observed" for item in output["topologies"].values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
