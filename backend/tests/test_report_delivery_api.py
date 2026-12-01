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


@pytest.mark.parametrize("overlap", [False, True], ids=["late-weekend", "delivery-during-generation-backoff"])
def test_late_weekend_slots_and_failed_push_recover_without_writing_again(db_url, monkeypatch, overlap):
    kst = report_plan.market_calendar.KST
    clock = datetime(2026, 11, 21, 6, 41, tzinfo=kst) if overlap else datetime(2026, 11, 21, 10, 5, tzinfo=kst)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.astimezone(tz) if tz else clock.replace(tzinfo=None)

    scheduled = {}
    registry = None
    scheduler_name = None
    run_forever = jobs.Jobs.run_forever

    def capture_job(_jobs, name, step, retry, failed=None):
        nonlocal registry, scheduler_name
        if name in ("reports", "report_scheduler"):
            scheduled["reports"] = step
            registry = _jobs
            scheduler_name = name
            registry.clock = lambda: clock.astimezone(UTC)
        return asyncio.Event().wait()

    async def one_pass():
        delay = None

        async def step():
            nonlocal delay
            if delay is not None:
                raise asyncio.CancelledError
            delay = await scheduled["reports"]()
            return delay

        with pytest.raises(asyncio.CancelledError):
            await run_forever(registry, scheduler_name, step, 0)
        return delay

    def read_status(client):
        response = client.get("/api/status")
        assert response.status_code == 200
        return {job["name"]: job for job in response.json()["jobs"]}

    def login(client):
        assert client.post("/api/auth/login", json={
            "username": "fixture-owner", "password": "fixture-password",
        }).status_code == 204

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
        if overlap:
            monkeypatch.setattr(registry, "_wait", lambda *_args: 0)
            data_ready = False
            assert client.portal.call(one_pass) == reports.RETRY_SEC
            assert registry.get("reports").note == {"slot": "daily:2026-11-20", "outcome": "none"}
            assert saved_slots == [] and attempts == []
            clock += timedelta(minutes=30)
            data_ready = True
            client.portal.call(one_pass)
            assert saved_slots == ["daily:2026-11-20"]
            assert [row[0] for row in attempts] == saved_slots
        else:
            for _ in range(4):
                client.portal.call(scheduled["reports"])
            assert saved_slots == ["weekly:2026-11-21", "daily:2026-11-20"]
            assert [row[:2] for row in attempts] == [(slot, "fixture-owner") for slot in saved_slots]
            with store.engine.connect() as conn:
                assert conn.execute(select(report_deliveries.c.status, report_deliveries.c.attempts)).all() == [("retry", 1)] * 2

    if overlap:
        clock = datetime(2026, 11, 21, 10, 5, tzinfo=kst)
        data_ready = False
        restarted = app()
        store = restarted.state.pusher.store
        with TestClient(restarted, base_url="https://testserver") as client:
            login(client)
            monkeypatch.setattr(registry, "_wait", lambda *_args: 0)
            client.portal.call(one_pass)
            first_status = read_status(client)
            assert first_status["reports"]["state"] == "error"
            assert first_status["report_delivery"]["note"]["status"] == "retry"
            assert first_status["report_delivery"]["note"]["attempts"] == 2
            assert first_status["report_delivery"]["note"]["retry_at"] == "2026-11-21T02:05:00+00:00"
            clock += timedelta(minutes=30)
            client.portal.call(one_pass)
            failed = read_status(client)["reports"]
            assert failed["note"] == {"slot": "weekly:2026-11-21", "outcome": "none"}
            assert failed["next_due"] == "2026-11-21T02:35:00+00:00"
            transport_result = 201
            clock += timedelta(minutes=30)
            client.portal.call(one_pass)
            delivered = read_status(client)
            assert delivered["reports"] == failed
            assert delivered["report_delivery"]["state"] == "fresh"
            assert delivered["report_delivery"]["note"]["status"] == "accepted"
            assert delivered["report_delivery"]["note"]["attempts"] == 3
            assert delivered["report_delivery"]["last_ok"] == "2026-11-21T02:05:00+00:00"
            assert delivered["report_delivery"]["next_due"] is None
            assert generation_attempts == ["daily", "daily", "weekly", "weekly"]
            assert [row[0] for row in attempts] == ["daily:2026-11-20"] * 3
        clock += timedelta(minutes=1)
        final_app = app()
        store = final_app.state.pusher.store
        with TestClient(final_app, base_url="https://testserver") as client:
            login(client)
            monkeypatch.setattr(registry, "_wait", lambda *_args: 0)
            client.portal.call(one_pass)
            restored = read_status(client)
            assert restored["reports"]["state"] == "error"
            assert restored["report_delivery"]["note"] == delivered["report_delivery"]["note"]
            assert restored["report_delivery"]["last_ok"] == delivered["report_delivery"]["last_ok"]
            clock += timedelta(minutes=30)
            data_ready = True
            client.portal.call(one_pass)
            final = read_status(client)
            assert final["reports"]["state"] == "fresh"
            assert final["reports"]["note"] == {"slot": "weekly:2026-11-21", "outcome": "made"}
            assert [row[0] for row in attempts] == ["daily:2026-11-20"] * 3 + ["weekly:2026-11-21"]
        return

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
        monkeypatch.setattr(registry, "_wait", lambda *_args: 0)
        assert client.portal.call(one_pass) == reports.RETRY_SEC
        assert registry.get("reports").last_error == "report none"
        data_ready = True
        clock += timedelta(minutes=5)
        assert client.portal.call(one_pass) == reports.RETRY_SEC - 300
        assert registry.state(registry.get("reports"), registry.clock()) == "error"
        assert generation_attempts == ["weekly", "daily", "next_week"]
        clock += timedelta(minutes=25)
        for _ in range(3):
            client.portal.call(scheduled["reports"])
        assert saved_slots == ["weekly:2026-11-21", "daily:2026-11-20", "next_week:2026-11-22"]
        assert len(attempts) == 5 and attempts[-1][:2] == (saved_slots[-1], "fixture-owner")
        assert generation_attempts == ["weekly", "daily", "next_week", "next_week"]
