"""Runs and their event stream. The events table is the source of truth the SSE
endpoint replays from, so a reconnecting browser misses nothing.

All writes happen on the event loop thread (workers hand events over with
``call_soon_threadsafe``), so ``seq`` = max + 1 has a single writer per run; the
primary key on (run_id, seq) catches it if that ever stops being true."""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, literal, select, update
from sqlalchemy.engine import Engine, RowMapping
from sqlalchemy.sql import ColumnElement

from .db import account_owner_binding, aware, events, now, run_submissions, runs, users
from .plan import with_sides
from .privacy import PolicyChanged, ProcessPolicy
from .run_access import (
    LEGACY_WRITER,
    OWNER_VIEW,
    PROTECTED_WRITER,
    SUBMITTED_VIEW,
    VISIBILITY_WORKER,
    VISIBILITY_WRITER,
    legacy_submission,
    protected_submission,
    proven_public_run,
    shared_run_rows,
    visibility_for_new_run,
)
from .run_events import CHANNEL, shared

TERMINAL = ("done", "failed")


def iso(value: datetime | None) -> str | None:
    value = aware(value)
    return value.isoformat(timespec="seconds") if value else None


class AccountBindingChanged(Exception):
    """The confirmed account binding is no longer current."""


class Store:
    def __init__(self, engine: Engine, policy: ProcessPolicy | None = None) -> None:
        self.engine = engine
        self.policy = policy
        self._shared = shared(engine)    # #688 PostgreSQL: tell the other processes' streams (desk.run_events)

    @property
    def protected(self) -> bool:
        return self.policy is not None and self.policy.protected

    def policy_is_current(self) -> bool:
        return self.policy is None or self.policy.current()

    def _writer_scope(self):
        if self.policy is None:
            return literal(True)
        return protected_submission(runs.c.options) if self.protected else legacy_submission(runs.c.options)

    @contextmanager
    def _write(self):
        with self.engine.begin() as conn:
            if self.policy is not None:
                self.policy.lock(conn)
            yield conn

    def _announce(self, conn, run_id: str) -> None:
        """Inside the writing transaction: PostgreSQL delivers it at commit, after the row is visible."""
        if self._shared:
            conn.execute(select(func.pg_notify(CHANNEL, run_id)))

    # --- runs -----------------------------------------------------------------------

    def create_run(
        self, ticker: str, trade_date: str, options: dict, first_event: dict | None = None, *,
        guarded_writer: bool = False, authenticated_submitter_id: int | None = None,
        owner_generation: str | None = None, owner_view: bool = False,
    ) -> str:
        """Save a queued run, its first event, and any verified submission together.

        The caller must obtain the submitter ID from the authenticated session.
        The server's effective portfolio option determines the submission proof.
        ``owner_view`` (#1336): the submitting request read as the owner (desk.view) - kept in the options, private,
        so an analyst that claims the run can run it as its submitter would have; anything else is a guest's.
        """
        non_account_submission = None
        if authenticated_submitter_id is not None:
            if (
                type(authenticated_submitter_id) is not int or authenticated_submitter_id < 1
                or guarded_writer is not True
                or not isinstance(options, dict) or type(options.get("use_portfolio")) is not bool
                or not first_event or first_event.get("type") != "status"
                or first_event.get("agent") != "system" or first_event.get("content") != "queued"
            ):
                raise ValueError("submission provenance requires an authenticated queued run")
            non_account_submission = options["use_portfolio"] is False
        if owner_generation is not None and non_account_submission is not False:
            raise ValueError("account provenance requires a verified account submission")
        if isinstance(options, dict):
            options = _public_options(options)
            if guarded_writer is True:
                options[VISIBILITY_WRITER] = PROTECTED_WRITER if self.protected else LEGACY_WRITER
            if owner_view is True:
                options[SUBMITTED_VIEW] = OWNER_VIEW
        if self.protected and non_account_submission is None:
            raise ValueError("protected runs require authenticated submission provenance")
        run_id = uuid.uuid4().hex[:12]
        with self._write() as conn:
            conn.execute(runs.insert().values(
                id=run_id, ticker=ticker, trade_date=trade_date, status="queued",
                options=options, created_at=now(),
            ))
            if owner_generation is not None:
                # Lock the user before the binding, matching account deletion's FK update order.
                user = conn.scalar(select(users.c.id).where(
                    users.c.id == authenticated_submitter_id,
                ).with_for_update(read=True, key_share=True))
                if user is None:
                    raise AccountBindingChanged
                bound = conn.scalar(select(account_owner_binding.c.id).where(
                    account_owner_binding.c.id == 1,
                    account_owner_binding.c.user_id == user,
                    account_owner_binding.c.generation == owner_generation,
                ).with_for_update(read=True))
                if bound is None:
                    raise AccountBindingChanged
            if authenticated_submitter_id is not None:
                submission = run_submissions.insert().values(
                    run_id=run_id, submitted_by_user_id=authenticated_submitter_id,
                    non_account_submission=non_account_submission,
                )
                if owner_generation is not None:
                    submission = submission.values(owner_generation=owner_generation)
                conn.execute(submission)
            if first_event is not None:
                self._insert_event(conn, run_id, first_event)
        return run_id

    def account_run_is_current(self, run_id: str) -> bool | None:
        """None denotes a legacy run with no recorded binding generation."""
        with self.engine.connect() as conn:
            row = conn.execute(select(
                run_submissions.c.owner_generation, account_owner_binding.c.id,
            ).select_from(run_submissions.outerjoin(account_owner_binding, (
                (account_owner_binding.c.id == 1)
                & (account_owner_binding.c.user_id == run_submissions.c.submitted_by_user_id)
                & (account_owner_binding.c.generation == run_submissions.c.owner_generation)
                & run_submissions.c.non_account_submission.is_(False)
            ))).where(run_submissions.c.run_id == run_id)).one_or_none()
        return None if row is None or row.owner_generation is None else row.id is not None

    def _worker_options(self, conn, run_id: str, options: dict) -> None:
        conn.execute(update(runs).where(runs.c.id == run_id).values(
            options={**options, VISIBILITY_WORKER: PROTECTED_WRITER},
        ))

    def mark_running(self, run_id: str) -> None:
        with self._write() as conn:
            row = conn.execute(update(runs).where(runs.c.id == run_id, self._writer_scope())
                               .values(status="running", started_at=now()).returning(runs.c.options)).first()
            if row is None:
                raise PolicyChanged("run is outside the process privacy policy")
            if self.protected:
                self._worker_options(conn, run_id, row.options)

    def mark_done(
        self, run_id: str, plan: dict, report_path: str | None, *,
        executed_use_portfolio: bool | None = None, source_visibility: tuple[object, ...] | None = None,
    ) -> None:
        with self._write() as conn:
            is_shareable = None
            if type(executed_use_portfolio) is bool:
                options = conn.scalar(select(runs.c.options).where(runs.c.id == run_id))
                if (
                    isinstance(options, dict)
                    and options.get(VISIBILITY_WRITER) == (PROTECTED_WRITER if self.protected else LEGACY_WRITER)
                    and (not self.protected or options.get(VISIBILITY_WORKER) == PROTECTED_WRITER)
                    and options.get("use_portfolio") is executed_use_portfolio
                ):
                    is_shareable = visibility_for_new_run(executed_use_portfolio, source_visibility=source_visibility)
            # A completed result and its classification become visible together.
            conn.execute(update(runs).where(runs.c.id == run_id, self._writer_scope()).values(
                status="done", plan=plan, report_path=report_path, finished_at=now(), is_shareable=is_shareable,
            ))

    def mark_failed(self, run_id: str, error: str) -> None:
        self._update(run_id, status="failed", error=error, finished_at=now())

    def unfinished(self) -> list[dict]:
        """#431 queued / running runs, oldest first - what a backend restart would cut off."""
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(runs.c.id, runs.c.ticker, runs.c.status, runs.c.created_at, runs.c.started_at)
                .where(runs.c.status.in_(("queued", "running"))).order_by(runs.c.created_at)
            ).mappings().all()
        return [{"id": r["id"], "ticker": r["ticker"], "status": r["status"],
                 "created_at": iso(r["created_at"]), "started_at": iso(r["started_at"])} for r in rows]

    def fail_unfinished(self, reason: str, statuses: tuple[str, ...] = ("queued", "running"),
                        spare: set[str] | frozenset[str] = frozenset()) -> int:
        """Runs a previous process left mid-way cannot continue; say so instead of spinning forever.
        #688 the analyst fails only ``running`` (its own worker died with it) less those it runs itself
        (``spare``); ``queued`` waits to be claimed."""
        where = [runs.c.status.in_(statuses), self._writer_scope()]
        if spare:
            where.append(runs.c.id.not_in(list(spare)))
        with self._write() as conn:
            failed = conn.execute(
                update(runs).where(*where)
                .values(status="failed", error=reason, finished_at=now()).returning(runs.c.id)
            ).scalars().all()
            for run_id in failed:
                self._announce(conn, run_id)      # an open stream elsewhere closes now, not at its heartbeat
        return len(failed)

    def claim_queued(self) -> tuple[str, dict] | None:
        """#688 the oldest queued run, now ``running``, with its stored options (as stored) - or None. PostgreSQL skips a row
        another transaction holds (``FOR UPDATE SKIP LOCKED``), so two claims never take the same run; SQLite
        (one local process) has no row locks and the dialect leaves the clause out."""
        oldest = (select(runs.c.id).where(runs.c.status == "queued", self._writer_scope())
                  .order_by(runs.c.created_at, runs.c.id).limit(1)
                  .with_for_update(skip_locked=True).scalar_subquery())
        with self._write() as conn:
            row = conn.execute(
                update(runs).where(runs.c.id == oldest, runs.c.status == "queued")
                .values(status="running", started_at=now()).returning(runs.c.id, runs.c.options)
            ).first()
            if row is None:
                return None
            if self.protected:
                self._worker_options(conn, row.id, row.options)
            self._announce(conn, row.id)
        return row.id, row.options

    def requeue(self, run_id: str) -> None:
        """#688 a run claimed by an analyst that is shutting down goes back to the queue, untouched."""
        with self._write() as conn:
            conn.execute(update(runs).where(runs.c.id == run_id, runs.c.status == "running", self._writer_scope())
                         .values(status="queued", started_at=None))

    def purge_finished_before(self, cutoff: datetime) -> int:
        """Delete done/failed runs created before ``cutoff`` with their events. Queued and
        running runs stay whatever their age. Events are deleted explicitly rather than
        left to the FK cascade, so a SQLite connection without ``foreign_keys=ON`` cannot
        leave orphans behind."""
        old = select(runs.c.id).where(runs.c.created_at < cutoff, runs.c.status.in_(TERMINAL), self._writer_scope())
        with self._write() as conn:
            conn.execute(delete(events).where(events.c.run_id.in_(old)))
            return conn.execute(delete(runs).where(runs.c.id.in_(old))).rowcount

    def _update(self, run_id: str, **fields: Any) -> None:
        with self._write() as conn:
            conn.execute(update(runs).where(runs.c.id == run_id, self._writer_scope()).values(**fields))

    def get_run(self, run_id: str) -> dict | None:
        with self.engine.connect() as conn:
            row = conn.execute(select(runs).where(runs.c.id == run_id)).mappings().first()
        return _run(row) if row else None

    def run_status(self, run_id: str) -> str | None:
        with self.engine.connect() as conn:
            return conn.execute(select(runs.c.status).where(runs.c.id == run_id)).scalar()

    def delete_run(self, run_id: str, *, scope: ColumnElement[bool] | None = None) -> str:
        """Delete one finished run with its events. Returns ``deleted``, ``missing`` or
        ``active`` (queued/running stay: the worker still writes to them). The status
        condition sits on both deletes, so a run cannot slip from active to gone between
        a check and the delete; a finished run never becomes active again. Should a run
        finish between the two statements (PostgreSQL READ COMMITTED), its events go with
        the FK's ON DELETE CASCADE instead. Call it from the event loop thread: RunManager
        writes its last events right after mark_done() without yielding."""
        finished = select(runs.c.id).where(runs.c.id == run_id, runs.c.status.in_(TERMINAL))
        with self._write() as conn:
            if scope is None:
                conn.execute(delete(events).where(events.c.run_id.in_(finished)))
            else:
                # With a changing authorization scope, delete the parent once
                # and let its FK cascade remove events under the same decision.
                finished = finished.where(scope)
            if conn.execute(delete(runs).where(runs.c.id.in_(finished))).rowcount:
                self._announce(conn, run_id)    # an open stream sees the run is gone and closes
                return "deleted"
            query = select(runs.c.id).where(runs.c.id == run_id)
            exists = conn.execute(query if scope is None else query.where(scope)).first()
        return "active" if exists else "missing"

    def queue_view(self) -> tuple[list[str], int]:
        """#688 the queued runs in the order an analyst claims them (oldest first) and how many are running."""
        with self.engine.connect() as conn:
            queued = conn.execute(select(runs.c.id).where(runs.c.status == "queued")
                                  .order_by(runs.c.created_at, runs.c.id)).scalars().all()
            running = conn.execute(select(func.count()).select_from(runs)
                                   .where(runs.c.status == "running")).scalar_one()
        return list(queued), running

    def list_runs(self, limit: int = 50, offset: int = 0, *, public_only: bool = False,
                  scope: ColumnElement[bool] | None = None) -> list[dict]:
        """``scope`` (as delete_run's) is applied before the page, so a page never comes up short."""
        query = select(runs)
        if public_only:
            query = query.where(proven_public_run(runs))
        if scope is not None:
            query = query.where(scope)
        with self.engine.connect() as conn:
            rows = conn.execute(
                query.order_by(runs.c.created_at.desc(), runs.c.id).limit(limit).offset(offset)
            ).mappings().all()
        return [_light(_run(row)) for row in rows]

    def done_runs_for(self, tickers: list[str], since: str) -> list[dict]:
        """Finished runs of these tickers with trade_date >= since (YYYY-MM-DD), newest first —
        the plans the trade review compares executions against."""
        if not tickers:
            return []
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(runs).where(runs.c.status == "done", runs.c.ticker.in_(tickers),
                                   runs.c.trade_date >= since)
                .order_by(runs.c.trade_date.desc(), runs.c.created_at.desc())
            ).mappings().all()
        return [_light(_run(row)) for row in rows]

    def runs_to_score(self, limit: int) -> list[dict]:
        """Finished directional-or-not runs without a final outcome yet (desk.outcome.RETRY),
        newest first."""
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(runs).where(runs.c.status == "done", runs.c.plan.is_not(None), self._writer_scope(),
                                   runs.c.outcome_status.is_(None)
                                   | runs.c.outcome_status.in_(("waiting", "open", "error")))
                .order_by(runs.c.scored_at.asc().nulls_first(), runs.c.created_at.desc()).limit(limit)
            ).mappings().all()
        return [_run(row) for row in rows]

    def set_outcome(self, run_id: str, outcome: dict) -> None:
        # the sweep's key: a pending playbook (#116) keeps a run whose own plan is settled in the sweep
        self._update(run_id, outcome=outcome, outcome_status=outcome.get("sweep_status") or outcome.get("status"),
                     scored_at=now())

    def scored_since(self, since: datetime, *, public_only: bool = False,
                     scope: ColumnElement[bool] | None = None) -> list[dict]:
        """Finished runs created since ``since`` with their outcomes, for the statistics (``scope`` as list_runs')."""
        query = select(runs).where(runs.c.status == "done", runs.c.created_at >= since)
        if public_only:
            query = query.where(proven_public_run(runs))
        if scope is not None:
            query = query.where(scope)
        with self.engine.connect() as conn:
            rows = conn.execute(
                query
                .order_by(runs.c.created_at.desc())
            ).mappings().all()
        return [_run(row) for row in rows]

    def clear_outcomes(self, since: datetime | None = None) -> int:
        """Forget outcomes (rules changed) so the next sweep scores them again."""
        stmt = update(runs).values(outcome=None, outcome_status=None, scored_at=None)
        if since is not None:
            stmt = stmt.where(runs.c.created_at >= since)
        with self.engine.begin() as conn:
            return conn.execute(stmt).rowcount

    def count_runs(self, *, scope: ColumnElement[bool] | None = None) -> int:
        query = select(func.count()).select_from(runs)
        with self.engine.connect() as conn:
            return conn.execute(query if scope is None else query.where(scope)).scalar_one()

    def submitter_of(self, run_id: str) -> int | None:
        """#775 the account that asked for the run (run_submissions) - None when none was recorded (an older
        run) or that account is gone."""
        with self.engine.connect() as conn:
            return conn.scalar(select(run_submissions.c.submitted_by_user_id)
                               .where(run_submissions.c.run_id == run_id))

    def submitted_by(self, user_id: int, run_ids: list[str]) -> set[str]:
        """#1304 which of these runs ``user_id`` asked for (run_submissions)."""
        if not run_ids:
            return set()
        with self.engine.connect() as conn:
            return set(conn.scalars(select(run_submissions.c.run_id).where(
                run_submissions.c.run_id.in_(run_ids), run_submissions.c.submitted_by_user_id == user_id)))

    # --- events ---------------------------------------------------------------------

    def append_event(self, run_id: str, event: dict) -> dict:
        with self._write() as conn:
            scope = self._writer_scope() if self.policy is not None else None
            stored = self._insert_event(conn, run_id, event, scope=scope)
        if stored is None:
            raise PolicyChanged("run is outside the process privacy policy")
        return {**stored, "ts": iso(stored["ts"])}

    def append_scoped_event(self, run_id: str, event: dict, scope: ColumnElement[bool]) -> bool:
        with self._write() as conn:
            return self._insert_event(conn, run_id, event, scope=scope) is not None

    def _insert_event(self, conn, run_id: str, event: dict, *,
                      scope: ColumnElement[bool] | None = None) -> dict | None:
        seq = conn.execute(
            select(func.coalesce(func.max(events.c.seq), 0) + 1).where(events.c.run_id == run_id)
        ).scalar_one()
        stored = {
            "run_id": run_id,
            "seq": seq,
            "ts": now(),
            "type": event["type"],
            "agent": event.get("agent"),
            "content": event.get("content"),
            "data": event.get("data"),
        }
        if scope is None:
            conn.execute(events.insert().values(**stored))
        else:
            values = select(*(literal(value, type_=events.c[key].type) for key, value in stored.items())).where(
                runs.c.id == run_id, scope,
            )
            if not conn.execute(events.insert().from_select(list(stored), values)).rowcount:
                return None
        self._announce(conn, run_id)
        return stored

    def events_after(self, run_id: str, after: int = 0) -> list[dict]:
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(events).where(events.c.run_id == run_id, events.c.seq > after).order_by(events.c.seq)
            ).mappings().all()
        return [{**row, "ts": iso(row["ts"])} for row in rows]

    def last_event_data(self, run_id: str, kind: str) -> dict | None:
        """The ``data`` of the run's newest event of type ``kind`` (#437 the outlook), or None."""
        with self.engine.connect() as conn:
            return conn.execute(
                select(events.c.data).where(events.c.run_id == run_id, events.c.type == kind)
                .order_by(events.c.seq.desc()).limit(1)
            ).scalar()

    def recent_reports(self, ticker: str, trade_date: str, agents: list[str], since: datetime) -> list[dict]:
        """#171: these agents' messages in finished runs of this ticker and day, filed since ``since``,
        newest first, each with its run's options (horizon, language) for the caller to match."""
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(events.c.run_id, events.c.ts, events.c.agent, events.c.content, events.c.data,
                       runs.c.options, runs.c.is_shareable)
                .select_from(events.join(runs, events.c.run_id == runs.c.id))
                .where(runs.c.ticker == ticker, runs.c.trade_date == trade_date, runs.c.status == "done",
                       events.c.type == "message", events.c.agent.in_(agents), events.c.ts >= since,
                       proven_public_run(runs) if self.protected else shared_run_rows(runs.c.is_shareable))
                .order_by(events.c.ts.desc())
            ).mappings().all()
        return [{**row, "ts": aware(row["ts"])} for row in rows]


LIST_HEAVY = ("horizons", "horizon_fit")   # #696: about 10 KB a run - read on the run's own page only


def _light(run: dict) -> dict:
    """A run for a list: its plan without the four horizons' maps (GET /api/runs/{id} has them)."""
    plan = run.get("plan")
    if isinstance(plan, dict) and any(k in plan for k in LIST_HEAVY):
        run = {**run, "plan": {k: v for k, v in plan.items() if k not in LIST_HEAVY}}
    return run


def _public_options(options: dict) -> dict:
    return {key: value for key, value in options.items() if key not in (VISIBILITY_WRITER, VISIBILITY_WORKER, SUBMITTED_VIEW)}


def _run(row: RowMapping) -> dict:
    options = row["options"]
    if isinstance(options, dict):
        options = _public_options(options)
    return {
        "id": row["id"],
        "ticker": row["ticker"],
        "trade_date": row["trade_date"],
        "status": row["status"],
        "options": options,
        "plan": with_sides(row["plan"]),     # #311: worked out again on read, older runs included
        "error": row["error"],
        "report_path": row["report_path"],
        "created_at": iso(row["created_at"]),
        "started_at": iso(row["started_at"]),
        "finished_at": iso(row["finished_at"]),
        "outcome": row["outcome"],
        # the plan's own status for the page; the column is the sweep's key (a pending playbook
        # keeps a settled plan in the sweep, #116)
        "outcome_status": (row["outcome"] or {}).get("status") or row["outcome_status"],
        "scored_at": iso(row["scored_at"]),
    }
