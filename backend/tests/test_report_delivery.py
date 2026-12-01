"""The automatic report outbox survives a restart without replaying uncertain sends."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from desk import report_delivery as delivery
from desk.db import make_engine, migrate, report_deliveries, reports, users

NOW = datetime(2026, 11, 21, 1, 5, tzinfo=UTC)


@pytest.fixture
def engine(db_url):
    migrate(db_url)
    engine = make_engine(db_url)
    with engine.begin() as conn:
        conn.execute(users.insert().values(id=7, username="outbox", password_hash="fixture",
                                           created_at=NOW, password_changed_at=NOW))
    try:
        yield engine
    finally:
        engine.dispose()


def _report(conn, report_id, at=NOW):
    conn.execute(reports.insert().values(id=report_id, created_at=at, symbol="SOXL", title="Fixture",
                                         source="rules", body={}))


def _row(engine, report_id):
    with engine.connect() as conn:
        return conn.execute(select(report_deliveries).where(report_deliveries.c.report_id == report_id)).mappings().one()


def test_enqueue_and_report_rollback_together(engine):
    with pytest.raises(RuntimeError, match="rollback"), engine.begin() as conn:
        _report(conn, "rolled")
        delivery.enqueue(conn, "rolled", 7, NOW)
        raise RuntimeError("rollback")

    queue = delivery.ReportDelivery(engine)
    assert queue.next_due(NOW) is None and queue.claim(NOW) is None
    with engine.connect() as conn:
        assert conn.scalar(select(reports.c.id)) is None


def test_retry_survives_restart_and_preserves_attempt_count(engine):
    with engine.begin() as conn:
        _report(conn, "daily")
        delivery.enqueue(conn, "daily", 7, NOW)

    queue = delivery.ReportDelivery(engine)
    queue.release("daily", NOW)
    first = queue.claim(NOW)
    assert first == delivery.Attempt("daily", 7, 1)
    assert queue.finish(first, "retry", NOW) == "retry"
    restarted = delivery.ReportDelivery(engine)
    second_at = NOW + timedelta(minutes=30)
    restarted.release("daily", NOW + timedelta(minutes=5))
    assert restarted.next_due(NOW) == second_at
    assert restarted.claim(second_at - timedelta(seconds=1)) is None
    second = restarted.claim(second_at)
    assert second == delivery.Attempt("daily", 7, 2)
    assert restarted.finish(first, "accepted", second_at) is None
    assert _row(engine, "daily")["status"] == "sending"
    assert restarted.finish(second, "accepted", second_at) == "accepted"
    assert _row(engine, "daily")["status"] == "accepted"
    assert restarted.next_due(second_at) is None and restarted.claim(second_at) is None


def test_status_snapshot_prioritizes_the_earliest_retry_and_omits_report_identity(engine):
    queue = delivery.ReportDelivery(engine)
    assert queue.status_snapshot() is None

    def finish(report_id, outcome, at):
        with engine.begin() as conn:
            _report(conn, report_id, at)
            delivery.enqueue(conn, report_id, 7, at)
        queue.release(report_id, at)
        assert queue.finish(queue.claim(at), outcome, at) == outcome

    finish("earliest-retry", "retry", NOW)
    finish("later-retry", "retry", NOW + timedelta(minutes=5))
    finish("latest-accepted", "accepted", NOW + timedelta(minutes=10))
    restarted = delivery.ReportDelivery(engine)
    assert restarted.status_snapshot() == {
        "status": "retry", "attempts": 1, "updated_at": NOW.isoformat(),
        "retry_at": (NOW + timedelta(minutes=30)).isoformat(),
    }

    settled = NOW + timedelta(minutes=35)
    for outcome in ("accepted", "failed"):
        attempt = restarted.claim(settled)
        assert restarted.finish(attempt, outcome, settled) == outcome
    assert restarted.status_snapshot() == {
        "status": "accepted", "attempts": 2, "updated_at": settled.isoformat(), "retry_at": None,
    }


def test_claim_is_exclusive_and_uncertain_send_is_not_replayed(engine):
    with engine.begin() as conn:
        _report(conn, "weekly")
        delivery.enqueue(conn, "weekly", 7, NOW)

    queue = delivery.ReportDelivery(engine)
    assert queue.claim(NOW) is None
    first_at = NOW + timedelta(minutes=5)
    assert queue.next_due(NOW) == first_at
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda _index: queue.claim(first_at), range(2)))
    assert claims.count(delivery.Attempt("weekly", 7, 1)) == 1 and claims.count(None) == 1
    expiry = first_at + timedelta(minutes=5)
    restarted = delivery.ReportDelivery(engine)
    assert restarted.next_due(NOW) == expiry
    assert restarted.claim(expiry) is None
    row = _row(engine, "weekly")
    assert row["status"] == "unknown" and row["attempts"] == 1
    assert restarted.finish(delivery.Attempt("weekly", 7, 1), "accepted", expiry) is None
    assert _row(engine, "weekly")["status"] == "unknown"


def test_retries_are_bounded_and_old_reports_are_not_backfilled(engine):
    old = NOW - timedelta(hours=20)
    with engine.begin() as conn:
        _report(conn, "old", old)
        delivery.enqueue(conn, "old", 7, old)
        _report(conn, "manual")
        _report(conn, "next_week")
        delivery.enqueue(conn, "next_week", 7, NOW)

    queue = delivery.ReportDelivery(engine)
    queue.release("next_week", NOW)
    for count, at in enumerate((NOW, NOW + timedelta(minutes=30), NOW + timedelta(minutes=90)), 1):
        attempt = queue.claim(at)
        assert attempt == delivery.Attempt("next_week", 7, count)
        queue.finish(attempt, "retry", at)
    assert _row(engine, "old")["status"] == "expired"
    assert _row(engine, "next_week")["status"] == "failed"
    assert queue.next_due(NOW) is None


@pytest.mark.parametrize("outcome", ["no_target", "suppressed", "failed", "unknown"])
def test_terminal_outcomes_do_not_become_due_again(engine, outcome):
    with engine.begin() as conn:
        _report(conn, "report")
        delivery.enqueue(conn, "report", 7, NOW)
    queue = delivery.ReportDelivery(engine)
    queue.release("report", NOW)
    assert queue.finish(queue.claim(NOW), outcome, NOW) == outcome
    assert _row(engine, "report")["status"] == outcome
    assert queue.claim(NOW) is None and queue.next_due(NOW) is None
