"""#1396 offline profile: how many SQL statements and how much DB time each screen API spends per request.
From backend: python -m tests.screen_sql_profile [--runs 20,200] [--protected] [--explain] [--show PATH]

A fresh app on a temporary SQLite database (or ``DESK_TEST_DATABASE_URL``, a PostgreSQL database this script
empties) with ``--runs`` finished runs (plans, scores, events, submissions split between the owner and a guest),
the owner (the first account) and a guest logged in over httpx.ASGITransport. Each screen route is asked twice by
each account: cold (the first request after start) and warm (the same request again). A ``before_cursor_execute``
listener on every Engine counts the statements and DB time of the request it runs under (a ContextVar the ASGI
wrapper sets, carried into the worker threads), so background passes are not counted. Printed per size: route,
account, cold / warm statement count and DB ms. A count that grows with ``--runs`` is an N+1.

``--explain`` (PostgreSQL): each distinct statement is run under ``EXPLAIN`` with ``enable_seqscan = off``; a plan
that still holds a ``Seq Scan`` has no index to use. ``--show PATH`` prints that route's statements.
Measurement only - nothing here is imported by the app.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import time
from collections import Counter
from contextlib import AsyncExitStack, ExitStack, contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from sqlalchemy import event, text
from sqlalchemy.engine import Engine

from desk import api, db
from desk.auth import Auth
from desk.settings import Settings
from tests.screen_cache_benchmark import _block_network, _isolated_app_state

OWNER, GUEST = "owner@example.test", "guest@example.test"
KR = ("005930.KS", "000660.KS", "035420.KS", "005380.KS", "051910.KS", "035720.KS", "068270.KS", "105560.KS")
# The routes the pages read on open: the dashboard (runs, favorites, sectors, stats), a run's page, the review,
# backtest, paper account, line watch and notification settings, status and the session.
ROUTES = (
    "/api/auth/me", "/api/status", "/api/config", "/api/runs?page=1&size=20", "/api/runs/{run}",
    "/api/runs/{run}/events", "/api/favorites", "/api/sectors", "/api/stats/plans?days=90",
    "/api/review?days=90", "/api/backtest/reports", "/api/paper/settings", "/api/paper/summary",
    "/api/paper/equity", "/api/paper/trades", "/api/notify/channels", "/api/notify/line-watch",
    "/api/holding-watch", "/api/alerts/today", "/api/chat/threads", "/api/reports", "/api/briefs/morning/list",
    "/api/day-call/history",
)

_CURRENT: ContextVar[list | None] = ContextVar("screen_sql_profile", default=None)


def _before(conn, cursor, statement, parameters, context, executemany):
    calls = _CURRENT.get()
    if calls is not None:
        context._profile_start = time.perf_counter()


def _after(conn, cursor, statement, parameters, context, executemany):
    calls = _CURRENT.get()
    if calls is not None:
        start = getattr(context, "_profile_start", None)
        calls.append((statement, parameters, time.perf_counter() - start if start else 0.0))


class _Counted:
    """The ASGI app with each HTTP request's statements gathered under its own ContextVar list."""

    def __init__(self, app) -> None:
        self.app = app
        self.last: list = []

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        calls: list = []
        token = _CURRENT.set(calls)
        try:
            await self.app(scope, receive, send)
        finally:
            _CURRENT.reset(token)
            self.last = calls


@contextmanager
def _offline():
    """No socket leaves the process; the routes that would reach out (the review's daily bars) answer from their
    fallbacks, so the blocked attempts are reported, not raised."""
    try:
        with _block_network():
            yield
    except RuntimeError as exc:
        print(f"note: {exc}")


def _settings(url: str) -> Settings:
    with patch.dict(os.environ, clear=True):
        return Settings(database_url=url, role="api", fake_runs=True, market_stream=False, macro_interval_sec=0,
                        report_every_days=0, score_interval_sec=0, retention_days=0, morning_brief_at="",
                        futures_snapshot_min=0)


def _empty(url: str) -> None:
    engine = db.make_engine(url)
    try:
        with engine.begin() as conn:
            db.metadata.drop_all(conn)
            conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
    finally:
        engine.dispose()


def seed(url: str, n: int, owner_id: int, guest_id: int, *, events_per_run: int = 30, listing: int = 12_000,
         tickers: int = 0) -> str:
    """A ``listing`` of instruments and ``n`` finished, scored Korean runs (one in four the guest's), ``events_per_run`` events each.
    ``tickers`` (#1397): that many distinct listed tickers instead of the eight in ``KR``. The newest id."""
    engine = db.make_engine(url)
    now = datetime.now(UTC)
    newest = ""
    try:
        with engine.begin() as conn:
            # the broker's listing (rebuilt daily in production, about this size): names for the runs' tickers
            conn.execute(db.instruments.insert(), [
                {"symbol": f"{k:06d}", "yahoo": f"{k:06d}.KS", "name": f"listed {k}", "name_key": f"listed{k}",
                 "market": "KOSPI", "security_type": "STOCK", "updated_at": now} for k in range(listing)
            ])
            for i in range(n):
                rid = f"r{i:06d}"
                at = now - timedelta(hours=i * 3 + 1)
                ticker = f"{i % tickers:06d}.KS" if tickers else KR[i % len(KR)]
                entry = 10_000 + i
                win = i % 3 != 0
                outcome = {"status": "target" if win else "stop", "plan_at": at.isoformat(), "r": 2.0 if win else -1.0,
                           "filled_at": (at + timedelta(hours=1)).isoformat(),
                           "exited_at": (at + timedelta(days=2)).isoformat()}
                conn.execute(db.runs.insert().values(
                    id=rid, ticker=ticker, trade_date=at.date().isoformat(), status="done",
                    options={"name": None, "horizon": "swing", "use_portfolio": False,
                             "_run_visibility_writer": "2", "_run_visibility_worker": "2"},
                    plan={"bias": "long", "entry_price": entry, "stop_loss": entry * 0.95,
                          "price_target": entry * 1.1, "rating": "Buy", "horizon": "swing",
                          "live_price": {"fetched_at": at.isoformat()}, "final_trade_decision": "x" * 2000},
                    outcome=outcome, outcome_status=outcome["status"], scored_at=now, created_at=at,
                    started_at=at, finished_at=at + timedelta(minutes=10), is_shareable=True,
                ))
                conn.execute(db.run_submissions.insert().values(
                    run_id=rid, submitted_by_user_id=guest_id if i % 4 == 3 else owner_id, non_account_submission=True,
                ))
                conn.execute(db.events.insert(), [
                    {"run_id": rid, "seq": s + 1, "ts": at + timedelta(seconds=s),
                     "type": "message" if 0 < s < events_per_run - 1 else ("status" if s == 0 else "done"),
                     "agent": "market", "content": "y" * 400, "data": None}
                    for s in range(events_per_run)
                ])
                if i == 0:
                    newest = rid
    finally:
        engine.dispose()
    return newest


def _explain(url: str, statements: dict[str, tuple]) -> dict[str, str]:
    """Each statement's plan with sequential scans priced out: the text of any ``Seq Scan`` left."""
    engine = db.make_engine(url)
    found = {}
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("SET enable_seqscan = off")
            for sql, params in statements.values():
                if not sql.lstrip().upper().startswith("SELECT"):
                    continue
                try:
                    rows = conn.exec_driver_sql("EXPLAIN " + sql, params).scalars().all()
                except Exception as exc:       # noqa: BLE001 - a statement EXPLAIN cannot take is reported, not fatal
                    conn.rollback()
                    conn.exec_driver_sql("SET enable_seqscan = off")
                    found[sql] = f"(EXPLAIN failed: {type(exc).__name__})"
                    continue
                scans = [r.strip() for r in rows if "Seq Scan" in r]
                if scans:
                    found[sql] = "\n".join(rows)
    finally:
        engine.dispose()
    return found


async def profile(url: str, n: int, *, protected: bool, explain: bool, show: str | None, events_per_run: int = 30,
                  tickers: int = 0) -> tuple[list, dict]:
    """One fresh app on ``url`` with ``n`` runs: rows (route, account, phase, status, count, db_ms, ms) and the
    responses (route, account) -> body of the warm request."""
    rows, bodies, statements = [], {}, {}
    _empty(url) if not url.startswith("sqlite") else None
    settings = _settings(url)
    password = secrets.token_urlsafe(24)
    app = api.create_app(settings, protect_run_reads=protected or None)
    counted = _Counted(app)
    stack = AsyncExitStack()
    try:
        await stack.enter_async_context(app.router.lifespan_context(app))
        engine = db.make_engine(url)
        try:
            auth = Auth(engine, timedelta(hours=1), timedelta(hours=1))
            auth.create_user(OWNER, password)
            auth.create_user(GUEST, password)
            with engine.connect() as conn:
                ids = dict(conn.execute(text("SELECT username, id FROM users")).all())
        finally:
            engine.dispose()
        newest = seed(url, n, ids[OWNER], ids[GUEST], events_per_run=events_per_run, tickers=tickers)
        clients = {}
        for name, user in (("owner", OWNER), ("guest", GUEST)):
            client = await stack.enter_async_context(httpx.AsyncClient(
                transport=httpx.ASGITransport(app=counted), base_url="https://bench.test", trust_env=False, timeout=60))
            (await client.post("/api/auth/login", json={"username": user, "password": password})).raise_for_status()
            clients[name] = client
        for route in ROUTES:
            path = route.format(run=newest)
            for who, client in clients.items():
                for phase in ("cold", "warm"):
                    start = time.perf_counter()
                    response = await client.get(path)
                    ms = (time.perf_counter() - start) * 1000
                    calls = counted.last
                    rows.append((route, who, phase, response.status_code, len(calls),
                                 sum(c[2] for c in calls) * 1000, ms))
                    if phase == "warm":
                        bodies[(route, who)] = _stable(response)
                    for sql, params, _ in calls:
                        statements.setdefault(sql, (sql, params))
                    if show and route == show:
                        print(f"--- {route} {who} {phase}: {len(calls)} statements")
                        for sql, count in Counter(c[0] for c in calls).most_common():
                            print(f"  x{count} {' '.join(sql.split())[:240]}")
    finally:
        await stack.aclose()
    if explain and url.startswith("postgresql"):
        for sql, plan in _explain(url, statements).items():
            print("=== Seq Scan with enable_seqscan=off:", " ".join(sql.split())[:300])
            print(plan)
    return rows, bodies


def _stable(response: httpx.Response):
    """The body with the clock fields (now, ages) left out, for a before / after comparison."""
    try:
        body = response.json()
    except ValueError:
        return response.text
    if isinstance(body, dict):
        body = {k: v for k, v in body.items() if k not in ("now", "jobs", "cooldowns", "computed_at", "elapsed_ms")}
    return body


def _print(n: int, rows: list) -> None:
    print(f"\n## runs = {n}")
    print(f"{'route':42} {'who':6} {'st':>3} {'cold n':>6} {'cold db ms':>10} {'warm n':>6} {'warm db ms':>10}")
    by = {}
    for route, who, phase, st, count, db_ms, _ms in rows:
        by.setdefault((route, who), {})[phase] = (st, count, db_ms)
    for (route, who), p in by.items():
        st = p["warm"][0]
        print(f"{route:42} {who:6} {st:>3} {p['cold'][1]:>6} {p['cold'][2]:>10.1f} {p['warm'][1]:>6} "
              f"{p['warm'][2]:>10.1f}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", default="20,200", help="comma-separated run counts, one fresh app each")
    parser.add_argument("--protected", action="store_true", help="protected run reads (desk.run_read)")
    parser.add_argument("--explain", action="store_true", help="PostgreSQL: report statements with a Seq Scan")
    parser.add_argument("--show", help="print the statements of this route (as listed in ROUTES)")
    parser.add_argument("--events", type=int, default=30, help="events per run")
    parser.add_argument("--tickers", type=int, default=0, help="distinct listed tickers the runs rotate (default: the 8 in KR)")
    parser.add_argument("--dump", help="write the warm responses of the last size to this JSON file")
    args = parser.parse_args()
    pg = os.getenv("DESK_TEST_DATABASE_URL")
    event.listen(Engine, "before_cursor_execute", _before)
    event.listen(Engine, "after_cursor_execute", _after)
    with ExitStack() as stack:
        stack.enter_context(_offline())
        stack.enter_context(_isolated_app_state())
        temp = stack.enter_context(TemporaryDirectory(prefix="desk-sql-profile-"))
        bodies = {}
        print(f"database: {'postgresql' if pg else 'sqlite'}, protected run reads: {args.protected}")
        for i, n in enumerate(int(v) for v in args.runs.split(",")):
            url = pg or f"sqlite:///{(Path(temp) / f'desk{i}.db').as_posix()}"
            rows, bodies = asyncio.run(profile(url, n, protected=args.protected, explain=args.explain,
                                               show=args.show, events_per_run=args.events, tickers=args.tickers))
            _print(n, rows)
        if args.dump:
            Path(args.dump).write_text(json.dumps({f"{r} {w}": b for (r, w), b in bodies.items()}, sort_keys=True,
                                                  ensure_ascii=False, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
