"""Trace synthetic NQ source observations through the real alert insert."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from desk import db, market_alerts, nq_fast, nq_watch

BAR_END = datetime(2026, 11, 18, 6, 0, tzinfo=UTC)


def _bars(step: timedelta, count: int) -> list[dict]:
    return [
        {
            "at": (BAR_END - steps * step).isoformat(),
            "close": 100.0 if steps > 1 else 99.6,
            "high": 100.0,
            "volume": 100.0,
        }
        for steps in range(count, 0, -1)
    ]


@pytest.fixture
def ledger(db_url, monkeypatch):
    engine = db.make_engine(db_url)
    db.market_alerts.create(engine)
    monkeypatch.setattr(market_alerts, "publish_market_event", lambda *_: None)
    try:
        yield market_alerts.MarketAlerts(engine, send_notice=lambda *_, **__: None)
    finally:
        engine.dispose()


def _stored(ledger) -> tuple[str, datetime, datetime]:
    table = db.market_alerts
    with ledger.engine.connect() as connection:
        rule, stamp, created_at = connection.execute(select(table.c.rule, table.c.at, table.c.created_at)).one()
    return rule, datetime.fromisoformat(stamp), db.aware(created_at)


def test_fast_completed_mark_reaches_storage_on_the_first_eligible_pass(ledger, monkeypatch):
    bars = _bars(nq_fast.STEP, 1150)
    assert not nq_fast.qqq_hours(BAR_END)
    mark_feed = SimpleNamespace(minute_marks=AsyncMock(return_value=bars[:-1]))
    watcher = nq_fast.NqFast(None, mark_feed, None, None)

    movement = BAR_END - timedelta(seconds=8)
    observed = BAR_END + timedelta(seconds=3)
    judged = BAR_END + timedelta(seconds=5)
    stored = BAR_END + timedelta(seconds=6)
    assert asyncio.run(watcher.run_pass(movement))[1] == []

    mark_feed.minute_marks.return_value = bars[-1:]
    source, alerts = asyncio.run(watcher.run_pass(judged))
    assert source == "binance"
    assert [(a["rule"], a["delay_sec"]) for a in alerts] == [("nq_drop", 5)]
    monkeypatch.setattr(market_alerts, "now", lambda: stored)
    ledger.dispatch(alerts)

    rule, stamp, created = _stored(ledger)
    assert (rule, stamp, created) == ("nq_drop", BAR_END, stored)
    assert (
        (BAR_END - movement).total_seconds(),
        (observed - BAR_END).total_seconds(),
        (judged - observed).total_seconds(),
        (created - judged).total_seconds(),
    ) == (8, 3, 2, 1)


@pytest.mark.parametrize("late_observation", [True, False], ids=["next-poll", "after-judgment"])
def test_same_yahoo_anchor_to_db_time_can_come_from_different_stages(ledger, monkeypatch, late_observation):
    # Ordinary volume blocks the 5-minute rule. The 15-minute comparison uses the
    # last three 5-minute intervals and first becomes eligible with the final close.
    bars = _bars(nq_watch.BAR, 2100)
    movement = BAR_END - timedelta(seconds=36)
    first_poll = BAR_END + timedelta(seconds=nq_watch.SETTLE_SEC)
    next_poll = first_poll + timedelta(seconds=nq_watch.seconds_to_next(first_poll))
    assert next_poll - first_poll == nq_watch.BAR
    assert ledger.nq_pass(bars, movement) == []  # the final bar still trades

    if late_observation:
        assert ledger.nq_pass(bars[:-1], first_poll) == []  # the provider has not supplied it
        observed = next_poll
    else:
        observed = first_poll

    # Keep the same stored timestamp, with a slow observation or an injected
    # wait after judgment. This clock substitution makes no claim about DB speed.
    monkeypatch.setattr(market_alerts, "now", lambda: next_poll)
    alerts = ledger.nq_pass(bars, observed)
    assert [(a["rule"], a["source"], a["delay_sec"]) for a in alerts] == [
        ("nq_drop15", "yahoo", 320 if late_observation else 20),
    ]

    rule, stamp, created = _stored(ledger)
    assert (rule, stamp) == ("nq_drop15", BAR_END)
    assert (created - stamp).total_seconds() == 320
    assert (stamp - movement).total_seconds() == 36
    expected_stages = (320, 0) if late_observation else (20, 300)
    assert ((observed - stamp).total_seconds(), (created - observed).total_seconds()) == expected_stages
