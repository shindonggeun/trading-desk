"""Durable Web Push attempts for scheduled reports (#681)."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import case, func, select, update
from sqlalchemy.engine import Connection, Engine

from .db import report_deliveries as table

WINDOW = timedelta(hours=20)
PREPARE_GRACE = timedelta(minutes=5)
CLAIM_TIMEOUT = timedelta(minutes=5)
RETRY_DELAY = timedelta(minutes=30)
MAX_ATTEMPTS = 3
WAITING = ("pending", "retry")
ACTIVE = (*WAITING, "sending")
Outcome = Literal["accepted", "no_target", "suppressed", "failed", "unknown", "retry"]


def _utc(stamp: datetime) -> datetime:
    return stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp.astimezone(UTC)


@dataclass(frozen=True)
class Attempt:
    report_id: str
    owner_id: int
    attempts: int


def enqueue(conn: Connection, report_id: str, owner_id: int, at: datetime) -> None:
    """Insert in the same transaction as the report so a rollback leaves neither row."""
    conn.execute(table.insert().values(report_id=report_id, owner_id=owner_id, status="pending", attempts=0,
                                       due_at=at + PREPARE_GRACE, expires_at=at + WINDOW, updated_at=at))


class ReportDelivery:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def release(self, report_id: str, now: datetime) -> None:
        """Make a new report eligible once its charts and pictures have been attempted."""
        with self.engine.begin() as conn:
            conn.execute(update(table).where(table.c.report_id == report_id, table.c.status == "pending",
                                             table.c.due_at > now).values(due_at=now))

    def claim(self, now: datetime) -> Attempt | None:
        """Claim the oldest ready notification. An abandoned send has an unknown outcome."""
        eligible = (table.c.status.in_(WAITING), table.c.due_at <= now, table.c.expires_at > now)
        oldest = select(table.c.report_id).where(*eligible).order_by(table.c.due_at, table.c.report_id).limit(1)
        with self.engine.begin() as conn:
            conn.execute(update(table).where(table.c.status == "sending", table.c.due_at <= now)
                         .values(status="unknown", due_at=None, updated_at=now))
            conn.execute(update(table).where(table.c.status.in_(WAITING), table.c.expires_at <= now)
                         .values(status="expired", due_at=None, updated_at=now))
            row = conn.execute(
                update(table).where(table.c.report_id == oldest.scalar_subquery(), *eligible)
                .values(status="sending", due_at=now + CLAIM_TIMEOUT, attempts=table.c.attempts + 1, updated_at=now)
                .returning(table.c.report_id, table.c.owner_id, table.c.attempts)
            ).one_or_none()
            return Attempt(*row) if row else None

    def finish(self, attempt: Attempt, outcome: Outcome, now: datetime) -> Outcome | None:
        """Record only this claim's result. Retry requires an explicit transient rejection."""
        where = (table.c.report_id == attempt.report_id, table.c.owner_id == attempt.owner_id,
                 table.c.status == "sending", table.c.attempts == attempt.attempts)
        due = None
        with self.engine.begin() as conn:
            status = outcome
            if outcome == "retry":
                expires = conn.scalar(select(table.c.expires_at).where(*where))
                candidate = now + RETRY_DELAY * (2 ** (attempt.attempts - 1))
                if expires is not None and attempt.attempts < MAX_ATTEMPTS and candidate < _utc(expires):
                    due = candidate
                else:
                    status = "failed"
            saved = conn.execute(update(table).where(*where).values(status=status, due_at=due, updated_at=now))
            return status if saved.rowcount == 1 else None

    def next_due(self, now: datetime) -> datetime | None:
        """Wake for a pending attempt or to reconcile an unfinished claim."""
        with self.engine.connect() as conn:
            due = conn.scalar(select(func.min(table.c.due_at)).where(table.c.status.in_(ACTIVE)))
        return max(_utc(due), now) if due is not None else None

    def status_snapshot(self) -> dict | None:
        """Expose the earliest retry, or the latest delivery state, without report or owner IDs."""
        retrying = table.c.status == "retry"
        with self.engine.connect() as conn:
            row = conn.execute(
                select(table.c.status, table.c.attempts, table.c.updated_at, table.c.due_at)
                .order_by(retrying.desc(), case((retrying, table.c.due_at)),
                          case((~retrying, table.c.updated_at)).desc(), table.c.report_id)
                .limit(1)
            ).one_or_none()
        if row is None:
            return None
        return {
            "status": row.status, "attempts": row.attempts, "updated_at": _utc(row.updated_at).isoformat(),
            "retry_at": _utc(row.due_at).isoformat() if row.status == "retry" and row.due_at is not None else None,
        }
