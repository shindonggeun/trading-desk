"""The automatic report job saves and later submits Web Push using a frozen KST clock."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from desk import api, jobs, push, report_plan, reports
from desk.auth import Auth
from desk.db import report_deliveries
from desk.runner import make_fake_runner
from desk.settings import Settings


@pytest.mark.parametrize(("responses", "allow", "expected"), [
    ([429, 429], [True, True], "retry"),
    ([429, 503], [True, True], "unknown"),
    ([201, 429], [True, True], "accepted"),
    ([429], [True, False], "suppressed"),
])
def test_report_push_distinguishes_acceptance_retry_and_a_revoked_policy(responses, allow, expected):
    devices = [{"endpoint": f"https://fcm.googleapis.com/fcm/send/{n}"} for n in range(2)]
    store = SimpleNamespace(of_user=lambda _user: devices)
    seen = []
    attempts = iter(responses)
    permission = iter(allow)

    def transport(sub, _data):
        seen.append(sub)
        return next(attempts)

    pusher = push.Pusher(store, "fixture", "fixture", "fixture", send=transport)
    assert pusher.report_to_user(1, {"title": "fixture"}, lambda: next(permission)) == expected
    assert seen == devices[:len(responses)]


def test_late_weekend_slots_and_failed_push_recover_without_writing_again(db_url, monkeypatch):
    clock = datetime(2026, 11, 21, 10, 5, tzinfo=report_plan.market_calendar.KST)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.astimezone(tz) if tz else clock.replace(tzinfo=None)

    scheduled = {}

    def capture_job(_jobs, name, step, retry, failed=None):
        if name == "reports":
            scheduled[name] = step
        return asyncio.Event().wait()

    def no_model(_prompt):
        raise AssertionError("the fixture never calls a model")

    monkeypatch.setattr(jobs.Jobs, "run_forever", capture_job)
    monkeypatch.setattr(api, "datetime", Clock)
    monkeypatch.setattr(reports, "db_now", lambda: clock.astimezone(UTC))
    monkeypatch.setattr(reports, "yahoo_fetch", reports.fake_fetch)
    monkeypatch.setattr(reports, "model_call", lambda *_: no_model)
    monkeypatch.setattr(reports.Reports, "attach_charts", lambda self, report: report)
    generation_attempts = []
    data_ready = True

    def choose(_desk, kind):
        generation_attempts.append(kind)
        return {"kind": kind} if data_ready else None

    monkeypatch.setattr(reports.Reports, "choose", choose)
    saved_slots = []

    def finish(desk, plan, model, slot):
        assert model is no_model and plan["kind"] == slot.kind
        row = desk.save({"slot": slot.key, "kind": slot.kind, "title": slot.key, "summary": "fixture",
                         "source": "rules", "subject": {"symbol": "SOXL"}})
        saved_slots.append(slot.key)
        return row

    monkeypatch.setattr(reports.Reports, "finish", finish)
    attempts = []
    transport_result = 429

    def transport(sub, data, _private, _subject):
        payload = json.loads(data)
        rid = payload["url"].rsplit("/", 1)[1]
        stored = reports.Reports(store.engine).get(rid)
        assert stored is not None
        attempts.append((stored["slot"], sub["device"], payload["tag"]))
        return transport_result

    monkeypatch.setattr(push, "_webpush", transport)
    settings = Settings(database_url=db_url, role="all", fake_runs=False, fake_delay=0, broker="none",
                        report_every_days=1, vapid_public_key="fixture-public", vapid_private_key="fixture-private",
                        vapid_subject="mailto:fixture@example.test", telegram_bot_token="", telegram_chat_id="",
                        redis_url="", redis_sentinels=())

    def app():
        return api.create_app(settings, runner=make_fake_runner(0), protect_run_reads=False)

    first = app()
    store = first.state.pusher.store
    auth = Auth(store.engine, timedelta(hours=1), timedelta(hours=1))
    auth.create_user("fixture-owner", "fixture-password")
    auth.create_user("fixture-guest", "fixture-password")
    for user in ("fixture-owner", "fixture-guest"):
        user_id = auth.authenticate(user, "fixture-password").id
        store.subscribe(user_id, f"https://fcm.googleapis.com/fcm/send/{user}",
                        {"p256dh": "fixture", "auth": "fixture"}, user, {})

    with TestClient(first) as client:
        for _ in range(4):
            client.portal.call(scheduled["reports"])
        assert saved_slots == ["weekly:2026-11-21", "daily:2026-11-20"]
        assert [row[:2] for row in attempts] == [(slot, "fixture-owner") for slot in saved_slots]
        with store.engine.connect() as conn:
            assert conn.execute(select(report_deliveries.c.status, report_deliveries.c.attempts)).all() == [("retry", 1)] * 2

    transport_result = 201
    clock += timedelta(minutes=30)
    restarted = app()
    store = restarted.state.pusher.store
    with TestClient(restarted) as client:
        for _ in range(3):
            client.portal.call(scheduled["reports"])
        assert [row[0] for row in attempts] == [*saved_slots, *saved_slots]
        assert attempts[:2] == attempts[2:4]
        assert attempts[0][2] != attempts[1][2]
        assert len(reports.Reports(store.engine).list()["items"]) == 2
        with store.engine.connect() as conn:
            assert conn.execute(select(report_deliveries.c.status, report_deliveries.c.attempts)).all() == [("accepted", 2)] * 2
        # A late Sunday slot remains eligible on Monday morning. An early delivery tick
        # must not restart generation while that slot is backing off.
        clock = datetime(2026, 11, 23, 9, 7, tzinfo=clock.tzinfo)
        data_ready = False
        assert client.portal.call(scheduled["reports"]) == reports.RETRY_SEC
        data_ready = True
        clock += timedelta(minutes=5)
        assert client.portal.call(scheduled["reports"]) == reports.RETRY_SEC - 300
        assert generation_attempts == ["weekly", "daily", "next_week"]
        clock += timedelta(minutes=25)
        for _ in range(3):
            client.portal.call(scheduled["reports"])
        assert saved_slots == ["weekly:2026-11-21", "daily:2026-11-20", "next_week:2026-11-22"]
        assert len(attempts) == 5 and attempts[-1][:2] == (saved_slots[-1], "fixture-owner")
        assert generation_attempts == ["weekly", "daily", "next_week", "next_week"]
