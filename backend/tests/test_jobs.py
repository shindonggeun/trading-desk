"""#623 the background loops' runner (desk.jobs) and GET /api/status."""

import asyncio
import logging
import re
from datetime import UTC, datetime, timedelta

import pytest

from desk import jobs as jobs_mod
from desk.jobs import Jobs


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(Jobs, "min_delay", 0.0)


async def _until(cond, limit=2.0):
    end = asyncio.get_running_loop().time() + limit
    while not cond():
        assert asyncio.get_running_loop().time() < end, "timed out"
        await asyncio.sleep(0.005)


def test_a_failing_pass_is_logged_and_the_next_one_runs(caplog):
    at = datetime(2026, 11, 18, tzinfo=UTC)
    calls = []

    async def step() -> float:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("secret-looking https://example.invalid?key=abc")
        return 0.0

    async def main():
        jobs = Jobs(clock=lambda: at)
        jobs.add("demo", "데모", "test")
        task = jobs.spawn("demo", jobs.run_forever("demo", step, retry=0.0, failed="demo failed"))
        await _until(lambda: len(calls) >= 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return jobs

    with caplog.at_level(logging.ERROR):
        jobs = asyncio.run(main())
    j = jobs.get("demo")
    assert j.runs >= 3 and j.errors == 1 and j.last_ok == j.last_error_at == at
    # the status keeps the type name only, never the message (it could hold a URL or a key)
    assert j.last_error == "RuntimeError" and "example.invalid" not in str(jobs.status())
    assert jobs.status()[0]["state"] == "fresh"           # the last pass succeeded
    assert "demo failed" in caplog.text
    assert j.ended == "cancelled"                         # cancellation is not "stopped"


@pytest.mark.parametrize(("outcomes", "states"), [
    (("failure", "success"), ("error", "fresh")),
    (("success", "failure"), ("fresh", "error")),
])
def test_part_state_follows_outcome_order_at_the_same_time(outcomes, states):
    at = datetime(2026, 11, 18, tzinfo=UTC)
    jobs = Jobs(clock=lambda: at)
    jobs.add("part", "Part", "test", parent="demo")
    previous_state = "starting"

    for outcome, state in zip(outcomes, states, strict=True):
        with jobs.part("part", "part failed"):
            # Starting another pass does not erase the previous result.
            assert jobs.status()[0]["state"] == previous_state
            if outcome == "failure":
                jobs.mark_error("part", TimeoutError("internal details"))
        assert jobs.status()[0]["state"] == state
        previous_state = state

    row = jobs.status()[0]
    assert row["last_ok"] == row["last_error_at"] == at.isoformat()
    assert (row["runs"], row["errors"], row["last_error"]) == (2, 1, "TimeoutError")


def test_one_failing_source_marks_only_its_line():
    async def main():
        jobs = Jobs()
        jobs.add("news", "뉴스", "x")
        jobs.add("macro_news", "거시", "GDELT", "news")
        jobs.add("sector_news", "섹터", "GDELT", "news")
        seen = []

        async def step() -> float:
            with jobs.part("macro_news", "macro failed"):
                raise TimeoutError
            with jobs.part("sector_news", "sector failed"):
                seen.append("sector")
            return 60.0

        task = jobs.spawn("news", jobs.run_forever("news", step, retry=60.0))
        await _until(lambda: seen)
        await asyncio.sleep(0.01)
        task.cancel()
        return jobs, seen

    jobs, seen = asyncio.run(main())
    by = {s["name"]: s for s in jobs.status()}
    assert seen == ["sector"]                             # the failed source did not stop the next one
    assert by["macro_news"]["state"] == "error" and by["macro_news"]["last_error"] == "TimeoutError"
    assert by["sector_news"]["state"] == "fresh" and by["news"]["state"] == "fresh"
    assert by["sector_news"]["next_due"] == by["news"]["next_due"] and by["news"]["interval_sec"] == 60


def test_part_can_keep_or_clear_its_deadline_independently_of_the_parent(monkeypatch):
    now = datetime(2026, 11, 18, tzinfo=UTC)
    jobs = Jobs(clock=lambda: now)
    jobs.add("parent", "Parent", "test")
    jobs.add("explicit", "Explicit", "test", parent="parent")
    jobs.add("inherited", "Inherited", "test", parent="parent")
    observations = []

    async def step():
        due = now + timedelta(minutes=30) if not observations else None
        jobs.set_part_schedule("explicit", due)
        return 60

    async def observe_sleep(delay):
        assert delay == 60
        observations.append({row["name"]: (row["next_due"], row["interval_sec"]) for row in jobs.status()})
        if len(observations) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(jobs_mod.asyncio, "sleep", observe_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(jobs.run_forever("parent", step, retry=60))

    parent_schedule = ((now + timedelta(minutes=1)).isoformat(), 60)
    assert observations == [
        {"parent": parent_schedule, "explicit": ((now + timedelta(minutes=30)).isoformat(), 1800),
         "inherited": parent_schedule},
        {"parent": parent_schedule, "explicit": (None, None), "inherited": parent_schedule},
    ]


def test_a_pass_overdue_past_its_grace_is_stale_and_unstarted_jobs_are_off():
    now = [datetime(2026, 11, 18, 0, 0, tzinfo=UTC)]
    jobs = Jobs(clock=lambda: now[0])
    j = jobs.add("krx", "KRX", "KRX OPEN API")
    jobs.add("funds", "13F", "SEC")
    j.enabled, j.looped, j.last_ok, j.interval = True, True, now[0], 900.0
    j.next_due = now[0] + timedelta(seconds=900)
    assert jobs.state(j, now[0] + timedelta(seconds=900 + 449)) == "fresh"      # grace = half the interval
    assert jobs.state(j, now[0] + timedelta(seconds=900 + 451)) == "stale"
    assert {s["name"]: s["state"] for s in jobs.status()}["funds"] == "off"
    jobs.mark_error("krx", "stopped: quota")
    assert jobs.state(j, now[0]) == "error" and j.last_error == "stopped: quota"


def test_a_task_that_ends_on_its_own_is_logged_and_shown_stopped(caplog):
    async def boom():
        raise ValueError("x")

    async def main():
        jobs = Jobs()
        jobs.add("kis_stream", "스트림", "KIS")
        task = jobs.spawn("kis_stream", boom())
        with pytest.raises(ValueError):
            await task
        await asyncio.sleep(0)
        return jobs

    with caplog.at_level(logging.ERROR, logger=jobs_mod.__name__):
        jobs = asyncio.run(main())
    assert jobs.status()[0]["state"] == "stopped"
    assert "background job kis_stream ended: ValueError" in caplog.text


def test_status_needs_a_session_and_lists_the_jobs(db_url):
    from tests.test_api import OWNER, PASSWORD, _client

    with _client(db_url, login=False) as client:
        assert client.get("/api/status").status_code == 401
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        body = client.get("/api/status").json()
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}\+00:00", body["now"])   # ms: #690 browser clock skew
    names = {j["name"]: j for j in body["jobs"]}
    assert {"listing", "news", "macro_news", "krx", "funds", "scoring", "purge"} <= set(names)
    assert names["news"]["state"] == "off" and names["macro_news"]["parent"] == "news"   # tests: feeds off
    assert names["listing"]["state"] in ("starting", "fresh", "error")                  # always started
    cool = {c["name"]: c for c in body["cooldowns"]}
    assert cool["chatgpt"]["until"] is None and cool["gdelt"]["left_sec"] == 0


def test_a_task_with_its_own_loop_shows_running_while_alive():
    async def main():
        jobs = Jobs()
        jobs.add("prewarm", "미리 읽기", "x")
        task = jobs.spawn("prewarm", asyncio.sleep(10))
        await asyncio.sleep(0)
        state = jobs.status()[0]["state"]
        task.cancel()
        return state

    assert asyncio.run(main()) == "running"


def test_krx_cooldowns_name_the_quota_and_a_refused_service():
    from desk import krx

    desk = krx.KrxDaily.__new__(krx.KrxDaily)
    desk.client = krx.Client("")
    at = datetime(2026, 11, 18, 3, 0, tzinfo=UTC)                  # 12:00 KST
    desk._refused = {"opt_bydd_trd": (at - timedelta(hours=1), "service")}
    assert [n for n, _, _ in desk.cooldowns(at)] == ["krx_refused_opt_bydd_trd"]
    desk.client._quota_day = krx.kst_today(at)
    got = {n: u for n, _, u in desk.cooldowns(at)}
    assert got["krx_quota"] == datetime(2026, 11, 19, 0, 0, tzinfo=krx.KST)
    assert got["krx_refused_opt_bydd_trd"] == at + timedelta(hours=5)


def test_a_pass_that_returns_no_wait_keeps_the_loop_on_the_retry_interval(caplog):
    """#628: a step returning None (or nan, or text) used to end its loop at float(None)."""
    answers = [None, float("nan"), "soon", None, 0.0]
    calls = []

    async def step():
        calls.append(1)
        return answers[min(len(calls) - 1, len(answers) - 1)]

    async def main():
        jobs = Jobs()
        jobs.add("odd", "이상한 대기", "test")
        task = jobs.spawn("odd", jobs.run_forever("odd", step, retry=0.0))
        await _until(lambda: len(calls) >= 6)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return jobs

    with caplog.at_level(logging.WARNING):
        jobs = asyncio.run(main())
    j = jobs.get("odd")
    assert j.runs >= 6 and j.errors == 0 and j.ended == "cancelled"
    assert caplog.text.count("odd: a pass returned no wait") == 1          # warned once, not every pass


# --- #1307 a pass's time limit

def test_a_pass_past_its_limit_is_cut_recorded_and_the_next_one_runs(caplog):
    at = datetime(2026, 12, 10, tzinfo=UTC)
    calls, cancelled = [], []

    async def step() -> float:
        calls.append(1)
        if len(calls) == 1:
            try:
                await asyncio.sleep(3600)          # stuck
            except asyncio.CancelledError:
                cancelled.append(1)
                raise
        return 0.0

    async def main():
        jobs = Jobs(clock=lambda: at)
        jobs.add("demo", "데모", "test")
        task = jobs.spawn("demo", jobs.run_forever("demo", step, retry=0.0, limit=jobs_mod.Limit(0.05)))
        await _until(lambda: len(calls) >= 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return jobs

    with caplog.at_level(logging.ERROR):
        jobs = asyncio.run(main())
    j = jobs.get("demo")
    assert cancelled == [1] and j.errors == 1 and j.last_error == "timed out after 0s"
    assert "past its 0s limit - cancelled" in caplog.text
    assert jobs.status()[0]["state"] == "fresh"           # the passes after it succeeded


def test_a_pass_not_safe_to_cancel_is_left_to_finish_and_recorded(monkeypatch):
    at = datetime(2026, 12, 10, tzinfo=UTC)
    release, waits = [], []
    real_sleep = asyncio.sleep

    async def step() -> float:
        while not release:
            await real_sleep(0.005)
        return 7.0

    async def loop_sleep(delay):                   # the loop's wait after the pass: seen, then the loop ends
        waits.append(delay)
        raise asyncio.CancelledError

    async def main(jobs):
        jobs.add("watch", "데모", "test")
        task = asyncio.ensure_future(jobs.run_forever("watch", step, retry=99.0,
                                                      limit=jobs_mod.Limit(0.05, cancel=False)))
        j = jobs.get("watch")
        await _until(lambda: j.errors == 1)
        assert j.running and j.last_error == "timed out after 0s"
        assert jobs.state(j, at + timedelta(seconds=1)) == "stale"      # still running past its limit
        monkeypatch.setattr(jobs_mod.asyncio, "sleep", loop_sleep)
        release.append(1)
        with pytest.raises(asyncio.CancelledError):
            await task

    jobs = Jobs(clock=lambda: at)
    asyncio.run(main(jobs))
    j = jobs.get("watch")
    assert waits == [7.0]                          # the pass ended on its own: its own wait, not the retry
    assert j.runs == 1 and j.errors == 1 and j.last_ok is None and not j.running


def test_a_pass_running_past_its_limit_shows_stale_and_so_do_its_parts():
    now = datetime(2026, 12, 10, tzinfo=UTC)
    jobs = Jobs(clock=lambda: now)
    p = jobs.add("calendar", "일정", "x")
    c = jobs.add("earnings", "실적", "x", parent="calendar")
    for j in (p, c):
        j.enabled, j.last_ok, j.interval = True, now, 3600.0
        j.next_due = now + timedelta(hours=1)
    p.looped, p.limit, p.running, p.last_run = True, 600.0, True, now
    assert jobs.state(p, now + timedelta(seconds=599)) == "fresh"
    assert jobs.state(p, now + timedelta(seconds=601)) == "stale"
    assert jobs.state(c, now + timedelta(seconds=601)) == "stale"
    p.fail(now, "timed out after 600s")                      # recorded at the limit: still stale while it runs
    assert jobs.state(p, now + timedelta(seconds=601)) == "stale"
    p.running = False
    assert jobs.state(p, now + timedelta(seconds=601)) == "error"


def test_a_normal_pass_is_untouched_by_its_limit():
    async def step() -> float:
        raise TimeoutError                         # a timeout of the pass's own is an ordinary failure

    async def main():
        jobs = Jobs()
        jobs.add("demo", "데모", "test")
        task = jobs.spawn("demo", jobs.run_forever("demo", step, retry=0.0, limit=jobs_mod.Limit(60)))
        await _until(lambda: jobs.get("demo").errors >= 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return jobs.get("demo")

    j = asyncio.run(main())
    assert j.last_error == "TimeoutError" and j.limit == 60


def test_every_looped_job_has_a_limit():
    from desk import roles
    own_loops = {"prewarm", "kis_stream", "run_events"}       # spawned with loops of their own
    looped = {name for name, _l, _s, parent, _r in roles.JOBS if parent is None and name not in own_loops}
    assert looped == set(jobs_mod.LIMITS)
    assert all(60 <= limit.sec <= 3600 for limit in jobs_mod.LIMITS.values())


def test_a_pass_left_to_finish_that_then_fails_counts_once_and_keeps_the_timeout():
    async def step() -> float:
        await asyncio.sleep(0.1)
        raise RuntimeError("late")

    async def main():
        jobs = Jobs()
        jobs.add("watch", "데모", "test")
        task = jobs.spawn("watch", jobs.run_forever("watch", step, retry=60.0,
                                                    limit=jobs_mod.Limit(0.02, cancel=False)))
        j = jobs.get("watch")
        await _until(lambda: not j.running and j.next_due is not None)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return j

    j = asyncio.run(main())
    assert j.errors == 1 and j.last_error == "timed out after 0s"


def test_a_cut_inside_a_part_marks_the_part_and_its_parent():
    async def main():
        jobs = Jobs()
        jobs.add("calendar", "일정", "x")
        jobs.add("earnings", "실적", "x", parent="calendar")

        async def step() -> float:
            with jobs.part("earnings", "earnings failed"):
                await asyncio.sleep(3600)
            return 60.0

        task = jobs.spawn("calendar", jobs.run_forever("calendar", step, retry=60.0, limit=jobs_mod.Limit(0.02)))
        await _until(lambda: jobs.get("calendar").next_due is not None)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return {s["name"]: s for s in jobs.status()}

    rows = asyncio.run(main())
    assert rows["calendar"]["state"] == rows["earnings"]["state"] == "error"
    assert rows["calendar"]["last_error"] == "timed out after 0s" and rows["earnings"]["last_error"] == "cancelled"


def test_shutdown_during_a_timed_pass_waits_for_it_to_end():
    cleaned = []

    async def step() -> float:
        try:
            await asyncio.sleep(3600)
        finally:
            await asyncio.sleep(0.02)              # its own cleanup, after the cancel
            cleaned.append(1)
        return 0.0

    async def main():
        jobs = Jobs()
        jobs.add("demo", "데모", "test")
        task = jobs.spawn("demo", jobs.run_forever("demo", step, retry=0.0, limit=jobs_mod.Limit(60)))
        await _until(lambda: jobs.get("demo").running)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cleaned == [1]                      # the loop ended only once the pass had

    asyncio.run(main())


def test_a_job_takes_its_limit_from_the_table_by_name():
    async def step() -> float:
        return 0.0

    async def main():
        jobs = Jobs()
        jobs.add("krx", "KRX", "x")
        task = jobs.spawn("krx", jobs.run_forever("krx", step, retry=0.0))
        await _until(lambda: jobs.get("krx").runs >= 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return jobs.get("krx").limit

    assert asyncio.run(main()) == jobs_mod.LIMITS["krx"].sec
