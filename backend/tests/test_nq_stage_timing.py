"""Trace synthetic NQ source observations through the real alert insert."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select

from desk import db, market_alerts, notify, notify_channels, nq_fast, nq_watch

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


def _signal_logs(caplog) -> list[dict[str, str]]:
    return [
        dict(field.split("=", 1) for field in message.split()[1:])
        for message in caplog.messages if message.startswith("nq_signal_timing ")
    ]


def _set_storage_clock(monkeypatch, *times):
    stamps = iter(times)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return next(stamps)

    monkeypatch.setattr(market_alerts, "datetime", Clock)


def test_fast_completed_mark_reaches_storage_on_the_first_eligible_pass(ledger, monkeypatch, caplog):
    caplog.set_level("INFO", logger="desk.market_alerts")
    bars = _bars(nq_fast.STEP, 1150)
    assert not nq_fast.qqq_hours(BAR_END)
    mark_feed = SimpleNamespace(minute_marks=AsyncMock(return_value=bars[:-1]))

    movement = BAR_END - timedelta(seconds=8)
    observed = BAR_END + timedelta(seconds=3)
    judged = BAR_END + timedelta(seconds=5)
    stored = BAR_END + timedelta(seconds=6)
    committed = stored + timedelta(milliseconds=100)
    clock = iter((movement, observed, judged))
    watcher = nq_fast.NqFast(None, mark_feed, None, None, now=lambda: next(clock))
    assert asyncio.run(watcher.run_pass(movement))[1] == []

    mark_feed.minute_marks.return_value = bars[-1:]
    source, alerts = asyncio.run(watcher.run_pass(judged))
    assert source == "binance"
    assert [(a["rule"], a["delay_sec"]) for a in alerts] == [("nq_drop", 5)]
    monkeypatch.setattr(market_alerts, "now", lambda: stored)
    _set_storage_clock(monkeypatch, committed)
    accepted = committed + timedelta(seconds=4)

    class TelegramClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return accepted

    monkeypatch.setattr(notify_channels, "datetime", TelegramClock)
    caplog.set_level("INFO", logger="desk.notify_channels")
    replies = iter((httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 1}}),
                    httpx.Response(200, json={"ok": True})))
    delays = []
    with httpx.Client(transport=httpx.MockTransport(lambda _request: next(replies))) as client:
        telegram = notify_channels.Telegram("fixture-token", "fixture-chat", client=client, sleep=delays.append)
        notify.install([telegram], SimpleNamespace(wants=lambda *_: True))
        ledger.send_notice = notify.send
        try:
            row, = ledger.dispatch(alerts)
            notify.drain()
        finally:
            notify.shutdown()
    logged = [line for line in caplog.messages if line.startswith("nq_telegram_accepted ")]
    assert logged == [
        f"nq_telegram_accepted rule=nq_drop alert_at={row['t']} accepted_at={accepted.isoformat()}",
    ]
    assert delays == [1.0]
    assert 'fixture-token' not in caplog.text and 'fixture-chat' not in caplog.text
    assert "_nq_timing" not in row
    assert ledger.dispatch(alerts) == []  # a duplicate emits no second timing line

    rule, stamp, created = _stored(ledger)
    assert (rule, stamp, created) == ("nq_drop", BAR_END, stored)
    assert (
        (BAR_END - movement).total_seconds(),
        (observed - BAR_END).total_seconds(),
        (judged - observed).total_seconds(),
        (created - judged).total_seconds(),
    ) == (8, 3, 2, 1)
    assert _signal_logs(caplog) == [{
        "rule": "nq_drop",
        "source": "binance",
        "alert_at": stamp.astimezone(nq_watch.KST).isoformat(),
        "bar_end_at": BAR_END.isoformat(),
        "provider_confirmed_at": "unknown",
        "observed_at": observed.isoformat(),
        "judged_at": judged.isoformat(),
        "stored_at": committed.isoformat(),
    }]


def test_fast_forming_mark_does_not_supply_a_completed_bar_clock(ledger, caplog, monkeypatch):
    caplog.set_level("INFO", logger="desk.market_alerts")
    bars = _bars(nq_fast.STEP, 1150)
    mark_feed = SimpleNamespace(minute_marks=AsyncMock(return_value=bars))
    when = BAR_END - timedelta(seconds=8)
    _set_storage_clock(monkeypatch, when)
    watcher = nq_fast.NqFast(None, mark_feed, None, None, now=lambda: when)
    _, alerts = asyncio.run(watcher.run_pass())
    ledger.dispatch(alerts)
    trace, = _signal_logs(caplog)
    assert trace["bar_end_at"] == trace["provider_confirmed_at"] == "unknown"
    assert trace["observed_at"] == when.isoformat()


@pytest.mark.parametrize("late_observation", [True, False], ids=["next-poll", "after-judgment"])
def test_same_yahoo_anchor_to_db_time_can_come_from_different_stages(ledger, monkeypatch, late_observation, caplog):
    caplog.set_level("INFO", logger="desk.market_alerts")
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
    committed = next_poll + timedelta(milliseconds=100)
    _set_storage_clock(monkeypatch, observed, committed)
    alerts = ledger.nq_pass(bars, observed, observed_at=observed)
    assert [(a["rule"], a["source"], a["delay_sec"]) for a in alerts] == [
        ("nq_drop15", "yahoo", 320 if late_observation else 20),
    ]

    rule, stamp, created = _stored(ledger)
    assert (rule, stamp) == ("nq_drop15", BAR_END)
    assert (created - stamp).total_seconds() == 320
    assert (stamp - movement).total_seconds() == 36
    expected_stages = (320, 0) if late_observation else (20, 300)
    assert ((observed - stamp).total_seconds(), (created - observed).total_seconds()) == expected_stages
    assert _signal_logs(caplog) == [{
        "rule": "nq_drop15",
        "source": "yahoo",
        "alert_at": stamp.isoformat(),
        "bar_end_at": BAR_END.isoformat(),
        "provider_confirmed_at": "unknown",
        "observed_at": observed.isoformat(),
        "judged_at": observed.isoformat(),
        "stored_at": committed.isoformat(),
    }]


def test_yahoo_without_a_captured_lookup_clock_keeps_it_unknown(ledger, caplog, monkeypatch):
    caplog.set_level("INFO", logger="desk.market_alerts")
    _set_storage_clock(monkeypatch, BAR_END, BAR_END)
    assert ledger.nq_pass(_bars(nq_watch.BAR, 2100), BAR_END)
    trace, = _signal_logs(caplog)
    assert trace["observed_at"] == trace["provider_confirmed_at"] == "unknown"
