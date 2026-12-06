"""#689 the collector's NQ=F pass notes as one source / check time contract (desk.latest_values): a split api's
``GET /api/status`` shows them from Redis without running the pass, and with Redis off a process shows its own."""

import asyncio
from datetime import UTC, datetime, timedelta

import fakeredis
import pytest

from desk import latest_values as lv
from desk import nq_fast, nq_watch
from desk import shared_cache as sc
from desk.auth import Auth
from desk.db import make_engine
from tests.test_api import OWNER, PASSWORD, _client
from tests.test_nq_fast import _minutes, _watch

OTHER = "latest-other@example.com"

NOW = datetime(2026, 12, 4, 15, 0, 20, tzinfo=UTC)


def _iso(at: datetime) -> str:
    return at.isoformat(timespec="seconds")


def _fast_note(checked: datetime = NOW, delay: int = 40, source: str = "binance", alerts: int = 1) -> dict:
    # desk.nq_fast.NqFast._judged's note
    return {"at": _iso(checked), "source": source, "price_at": _iso(checked - timedelta(seconds=delay)),
            "delay_sec": delay, "alerts": alerts}


def _watch_note(checked: datetime = NOW) -> dict:
    # desk.api watch_nq's note: the 5-minute bar's end
    end = checked - timedelta(minutes=10, seconds=20)
    return {"at": _iso(checked), "source": "yahoo", "price_at": _iso(end), "delay_sec": 620}


class _Down:
    """A Redis client whose server refuses every call."""

    def pipeline(self, transaction=False):
        raise ConnectionError("refused")

    def set(self, *args, **kwargs):
        raise ConnectionError("refused")


@pytest.fixture(autouse=True)
def clean():
    lv.reset()
    yield
    lv.reset()
    sc.use(None, None)


@pytest.fixture
def redis():
    server = fakeredis.FakeServer()
    sync = fakeredis.FakeRedis(server=server, decode_responses=True)
    sc.use(sync, fakeredis.FakeAsyncRedis(server=server, decode_responses=True))
    yield sync
    sync.close()


def test_a_pass_note_becomes_the_contract_and_keeps_its_old_keys():
    got = lv.observation("nq_fast", _fast_note())
    assert got == {"source": "binance", "source_at": "2026-12-04T14:59:40+00:00",
                   "checked_at": "2026-12-04T15:00:20+00:00", "delay_sec": 40,
                   "at": "2026-12-04T15:00:20+00:00", "price_at": "2026-12-04T14:59:40+00:00", "alerts": 1}
    watch = lv.observation("nq_watch", _watch_note())
    assert watch["source_at"] == watch["price_at"] == "2026-12-04T14:50:00+00:00"
    assert watch["delay_sec"] == 620 and "alerts" not in watch
    # the delay is computed from the two times, not taken from the note
    assert lv.observation("nq_fast", {**_fast_note(), "delay_sec": 99999})["delay_sec"] == 40


@pytest.mark.parametrize("kind,note", [
    ("line_signals", _fast_note()),                                 # a user's chart lines: never a shared kind
    ("holdings", _fast_note()),
    ("nq_fast", {**_fast_note(), "source": "yahoo"}),               # not this kind's source
    ("nq_watch", {**_watch_note(), "source": "binance"}),
    ("nq_fast", {**_fast_note(), "price_at": "2026-12-04T14:59:40"}),  # naive time
    ("nq_fast", {**_fast_note(), "at": None}),
    ("nq_fast", _fast_note(delay=-60)),                             # the source after its check
    ("nq_fast", {**_fast_note(), "alerts": -1}),
    ("nq_fast", {**_fast_note(), "alerts": True}),
    ("nq_fast", None),
])
def test_what_is_not_a_public_nq_reading_is_neither_kept_nor_shared(redis, kind, note):
    assert asyncio.run(lv.publish(kind, note)) is None
    assert lv.read(kind) is None
    assert redis.dbsize() == 0


def test_with_redis_off_a_process_reads_its_own_pass():
    assert not sc.enabled()
    now = datetime.now(UTC).replace(microsecond=0)
    asyncio.run(lv.publish("nq_watch", _watch_note(now)))
    got = lv.read("nq_watch")
    assert got["source"] == "yahoo" and got["checked_at"] == _iso(now) and "shared" not in got
    rows = lv.fill([{"name": "nq_watch", "note": None}, {"name": "nq_fast", "note": None},
                    {"name": "line_signals", "note": None}])
    assert rows[0]["note"] == got and rows[1]["note"] is None and rows[2]["note"] is None


def test_with_redis_down_the_pass_is_still_kept_in_the_process():
    sc.use(_Down(), _Down())
    assert asyncio.run(lv.publish("nq_fast", _fast_note(datetime.now(UTC)))) is not None
    assert lv.read("nq_fast")["source"] == "binance"


def test_another_process_reads_the_shared_pass_and_an_older_one_never_replaces_it(redis):
    now = datetime.now(UTC).replace(microsecond=0)
    asyncio.run(lv.publish("nq_fast", _fast_note(now, source="qqq", alerts=2)))
    asyncio.run(lv.publish("nq_fast", _fast_note(now - timedelta(minutes=1))))   # a late, older writer
    lv.reset()                                                                   # the api: no pass of its own
    got = lv.read("nq_fast")
    assert got["shared"] is True and got["source"] == "qqq" and got["alerts"] == 2
    assert got["checked_at"] == _iso(now) and got["delay_sec"] == 40
    # a row that has its own note keeps it
    mine = {"at": "x"}
    assert lv.fill([{"name": "nq_fast", "note": mine}])[0]["note"] is mine


def test_a_shared_value_that_breaks_the_contract_is_a_miss(redis):
    now = datetime.now(UTC).replace(microsecond=0)
    sc.put("latest", "nq_fast", {**lv.observation("nq_fast", _fast_note(now)), "source": "toss"}, 60)
    assert lv.read("nq_fast") is None
    lv.reset()
    future = now + timedelta(minutes=5)                     # checked "later" than now past the clock skew
    sc.put("latest", "nq_fast", lv.observation("nq_fast", _fast_note(future)), 60)
    assert lv.read("nq_fast") is None


def test_a_split_api_shows_the_collectors_nq_passes_without_running_them(db_url, monkeypatch):
    now = datetime.now(UTC).replace(microsecond=0)

    async def no_source(*args, **kwargs):
        raise AssertionError("the api ran an NQ pass")

    def no_judge(*args, **kwargs):
        raise AssertionError("the api judged NQ bars")

    with _client(db_url, login=False, role="api") as client:
        engine = make_engine(db_url)
        Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(OTHER, PASSWORD)   # not the owner
        engine.dispose()
        server = fakeredis.FakeServer()
        sync = fakeredis.FakeRedis(server=server, decode_responses=True)
        sc.use(sync, fakeredis.FakeAsyncRedis(server=server, decode_responses=True))
        try:
            assert client.portal is not None
            # the collector's passes (another process: its values are not this process's own)
            client.portal.call(lv.publish, "nq_fast", _fast_note(now, source="qqq", alerts=0))
            client.portal.call(lv.publish, "nq_watch", _watch_note(now))
            lv.reset()
            monkeypatch.setattr(nq_fast.NqFast, "run_pass", no_source)
            monkeypatch.setattr(nq_watch, "judge", no_judge)
            assert client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD}).status_code == 204
            rows = {row["name"]: row for row in client.get("/api/status").json()["jobs"]}
            fast, watch = rows["nq_fast"], rows["nq_watch"]
            assert fast["runs"] == watch["runs"] == 0                  # not run here
            assert fast["note"]["source"] == "qqq" and fast["note"]["shared"] is True
            assert fast["note"]["source_at"] == _iso(now - timedelta(seconds=40))
            assert fast["note"]["checked_at"] == _iso(now)
            assert watch["note"]["source"] == "yahoo" and watch["note"]["delay_sec"] == 620
            assert "note" in rows["line_signals"] and rows["line_signals"]["note"] is None
            # another account's status: the same public fields, nothing more
            client.post("/api/auth/logout")
            assert client.post("/api/auth/login", json={"username": OTHER, "password": PASSWORD}).status_code == 204
            other = {row["name"]: row for row in client.get("/api/status").json()["jobs"]}
            assert set(other["nq_fast"]["note"]) == {"source", "source_at", "checked_at", "delay_sec", "at", "price_at",
                                                     "alerts", "shared"}
            assert set(other["nq_watch"]["note"]) == {"source", "source_at", "checked_at", "delay_sec", "at",
                                                      "price_at", "shared"}
        finally:
            sync.close()


def test_an_extreme_offset_is_a_miss_not_an_error(redis):
    poison = {**_fast_note(), "price_at": "0001-01-01T00:00:00+14:00"}
    assert lv.observation("nq_fast", poison) is None
    sc.put("latest", "nq_fast", {**lv.observation("nq_fast", _fast_note(datetime.now(UTC).replace(microsecond=0))),
                                 "checked_at": "0001-01-01T00:00:00+14:00"}, 60)
    assert lv.read("nq_fast") is None
    assert lv.fill([{"name": "nq_fast", "note": None}])[0]["note"] is None


def test_a_check_from_a_clock_run_ahead_is_not_kept(redis):
    ahead = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=1)
    assert asyncio.run(lv.publish("nq_fast", _fast_note(ahead))) is None
    assert redis.dbsize() == 0


def test_the_real_nq_fast_notes_fit_the_contract(monkeypatch):
    # desk.nq_fast.NqFast.last as a pass leaves it, from both sources (a new source name would blank a split api)
    now = datetime(2026, 11, 17, 15, 0, 10, tzinfo=UTC)
    fresh = {"price": 600.0, "at": (now - timedelta(seconds=4)).isoformat(), "live": True, "estimated": False}
    marks = _minutes(301, start=datetime(2026, 11, 17, 10, 0, tzinfo=UTC))
    for live, regular in ((fresh, True), (RuntimeError("down"), True)):
        w, _seen = _watch(monkeypatch, now, live, regular, marks)
        source, _ = asyncio.run(w.run_pass())
        got = lv.observation("nq_fast", {**w.last, "checked_at": _iso(now + timedelta(seconds=2))})
        assert got is not None and got["source"] == source
        assert got["checked_at"] == _iso(now + timedelta(seconds=2))


def test_the_check_time_is_the_read_not_the_pass_start(redis):
    start = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=30)
    read_at = start + timedelta(seconds=25)                       # a slow Yahoo call between them
    got = asyncio.run(lv.publish("nq_watch", _watch_note(start), checked_at=read_at))
    assert got["checked_at"] == _iso(read_at) and got["at"] == _iso(read_at)
    assert got["delay_sec"] == 620 + 25


def test_the_same_or_a_too_old_pass_is_not_written_again(redis):
    now = datetime.now(UTC).replace(microsecond=0)
    assert asyncio.run(lv.publish("nq_fast", _fast_note(now))) is not None
    assert asyncio.run(lv.publish("nq_fast", _fast_note(now))) is None           # a closed market's repeated note
    redis.flushall()
    old = now - timedelta(seconds=lv.TTL_SEC + 60)
    assert asyncio.run(lv.publish("nq_fast", _fast_note(old))) is None
    assert redis.dbsize() == 0


def test_a_stored_check_from_a_fast_clock_is_replaced_by_the_next_pass(redis):
    now = datetime.now(UTC).replace(microsecond=0)
    ahead = lv.observation("nq_fast", _fast_note(now + timedelta(minutes=10), source="qqq"))
    sc.put("latest", "nq_fast", ahead, 600)                      # written before NTP set the clock back
    asyncio.run(lv.publish("nq_fast", _fast_note(now)))
    lv.reset()
    got = lv.read("nq_fast")
    assert got is not None and got["source"] == "binance" and got["checked_at"] == _iso(now)


def test_every_role_shows_the_same_note_shape(redis):
    now = datetime.now(UTC).replace(microsecond=0)
    note = _fast_note(now)
    asyncio.run(lv.publish("nq_fast", note))
    row = lv.fill([{"name": "nq_fast", "note": note}])[0]        # role=all: the job's own legacy note
    assert row["note"]["checked_at"] == _iso(now) and row["note"]["source_at"] == note["price_at"]


def test_the_shared_copy_lives_a_few_seconds_and_a_loop_thread_miss_is_not_kept(redis, monkeypatch):
    now = datetime.now(UTC).replace(microsecond=0)

    async def on_loop():
        return lv.read("nq_fast")

    assert asyncio.run(on_loop()) is None                        # the loop's thread: Redis skipped, nothing kept
    asyncio.run(lv.publish("nq_fast", _fast_note(now)))
    lv.reset()
    asked = []
    real = sc.get
    monkeypatch.setattr(sc, "get", lambda *a: asked.append(a) or real(*a))
    assert lv.read("nq_fast")["shared"] is True and lv.read("nq_fast")["shared"] is True
    assert len(asked) == 1                                       # the second read: the memory copy
    lv._copies.clear()                                           # past LOCAL_SEC
    assert lv.read("nq_fast") is not None and len(asked) == 2
