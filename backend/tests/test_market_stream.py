"""#690 the market stream (desk.market_bus, GET /api/stream/market): events in this process, the same over
Redis pub/sub between processes (fakeredis), and the SSE contract of docs/market-stream.md."""

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta

import fakeredis
import pytest

from desk import market_alerts, market_bus
from desk import shared_cache as sc
from desk.market_bus import Bus
from desk.settings import Settings


def _settings(**kw):
    return Settings(database_url="sqlite://", **kw)


def _run(coro):
    return asyncio.run(coro)


def _local(clock=None) -> Bus:
    bus = Bus(clock=clock) if clock else Bus()
    bus.configure(_settings(), "all")
    return bus


def test_owner_only_kinds_match_the_alerts():
    assert market_bus.OWNER_ONLY == frozenset(market_alerts.OWNER_ONLY)


def test_events_reach_the_streams_that_asked_for_them():
    async def go():
        bus = _local()
        flows = bus.subscribe(("flow",), frozenset(), owner=False, reads=True)
        quotes = bus.subscribe(("quote", "alert"), frozenset({"AAPL"}), owner=False, reads=True)
        owner = bus.subscribe(("alert",), frozenset(), owner=True, reads=True)
        bus.publish("flow", "KOSPI:1d", {"records": []}, "toss_investors")
        bus.publish("quote", "AAPL", {"price": 1.0}, "toss")
        bus.publish("quote", "MSFT", {"price": 2.0}, "toss")              # not asked for
        bus.publish("alert", "holding_alert", {"text": "손절"}, "desk")    # the owner's only
        bus.publish("alert", "flow_shift", {"text": "수급"}, "desk")
        got = {name: [e["key"] for e in _drain(sub)] for name, sub in
               (("flows", flows), ("quotes", quotes), ("owner", owner))}
        event = bus.snapshot(flows)[0]
        await bus.aclose()
        return got, event

    got, event = _run(go())
    assert got == {"flows": ["KOSPI:1d"], "quotes": ["AAPL", "flow_shift"], "owner": ["holding_alert", "flow_shift"]}
    assert set(event) == {"v", "kind", "key", "event_id", "source", "source_at", "observed_at", "payload"}
    assert event["v"] == 1 and event["observed_at"].endswith("+00:00")


def test_a_reconnect_replays_a_live_quote_only_while_it_is_shared_anyway():
    """#1012 a quote kept past the shared quote's life would tell any account asking for that ticker that some
    screen read it, and when: the snapshot drops it (the page reads it over REST); flows and futures are kept."""
    # no longer than an open stream learns anyway (live events, a quote's ``degraded`` staleness)
    assert market_bus.QUOTE_REPLAY_SEC <= market_bus.QUOTE_STALE_SEC

    async def go():
        wall = [datetime.now(UTC)]
        bus = Bus(wall=lambda: wall[0])
        bus.configure(_settings(), "all")
        sub = bus.subscribe(("quote", "flow", "futures"), frozenset({"AAPL"}), owner=False, reads=True)
        bus.publish("quote", "AAPL", {"price": 1.0}, "toss")
        bus.publish("flow", "KOSPI:1d", {"records": []}, "toss_investors")
        bus.publish("futures", "view", {"price": 2.0}, "kis_futures")
        observed = datetime.fromisoformat(bus.snapshot(sub)[0]["observed_at"])
        wall[0] = observed + timedelta(seconds=market_bus.QUOTE_REPLAY_SEC - 1)
        fresh = sorted(e["key"] for e in bus.snapshot(sub))
        wall[0] = observed + timedelta(seconds=market_bus.QUOTE_REPLAY_SEC + 1)
        stale = sorted(e["key"] for e in bus.snapshot(sub))
        await bus.aclose()
        return fresh, stale

    fresh, stale = _run(go())
    assert fresh == ["AAPL", "KOSPI:1d", "view"]
    assert stale == ["KOSPI:1d", "view"]


def test_a_stream_that_does_not_see_reads_gets_no_quote_not_even_a_feed_event(monkeypatch):
    """#1221 a quote a screen read (the owner's "내 투자", a holding watch) would tell another account that some
    screen reads - holds - that ticker. #1230 so would a feed event (a KIS trade): that stream's own request
    subscribes nothing, so a trade for its ticker is another screen's subscription. A stream that does not see
    reads gets no quote at all - no replay, no read, no trade - and reads them over REST. The owner's stream gets
    everything as before."""
    monkeypatch.setattr(market_bus, "FEED_GRACE_SEC", 0.0)

    async def go():
        bus = _local()
        bus.publish("quote", "HELD", {"price": 1.0}, "kis", feed=True)          # a trade before it opened
        owner = bus.subscribe(("quote",), frozenset({"HELD", "FREE"}), owner=False, reads=True)
        other = bus.subscribe(("quote",), frozenset({"HELD", "FREE"}), owner=False, reads=False)
        replays = [e["key"] for e in bus.snapshot(owner)], bus.snapshot(other)
        await asyncio.sleep(market_bus.QUOTE_GAP_SEC + 0.1)
        bus.publish("quote", "HELD", {"price": 2.0}, "toss")                    # the owner's portfolio read it
        bus.publish("quote", "HELD", {"price": 3.0}, "kis", feed=True)          # a trade in the same second
        bus.publish("quote", "FREE", {"price": 4.0}, "kis", feed=True)
        mine, theirs = _drain(owner), _drain(other)
        at_once = [e["payload"]["price"] for e in mine], [e["payload"]["price"] for e in theirs]
        flags = [e.get("feed") for e in mine], [e.get("feed") for e in theirs]
        await asyncio.sleep(market_bus.QUOTE_GAP_SEC + 0.2)
        later = ([e["payload"]["price"] for e in _drain(owner)], [e["payload"]["price"] for e in _drain(other)])
        await bus.aclose()
        return replays, at_once, flags, later

    replays, at_once, flags, later = _run(go())
    assert replays == (["HELD"], [])
    # the owner's read went out at once and held the trade a second; the other stream got nothing
    assert at_once == ([2.0, 4.0], [])
    assert later == ([3.0], [])
    assert flags == ([None, True], [])                  # the field marks a feed event, a read has none


def test_a_feed_event_never_reaches_a_stream_that_does_not_see_reads_whenever_it_was_observed(monkeypatch):
    """#1221 a trade held in the feed gate from before a stream opened is what some other stream's subscription
    made (a ticker already subscribed - held). #1230 so is one observed after it opened: the stream's own request
    subscribes nothing. Neither reaches it."""
    monkeypatch.setattr(market_bus, "FEED_GRACE_SEC", 0.0)

    async def go():
        bus = _local()
        bus.publish("quote", "HELD", {"price": 1.0}, "kis", feed=True)
        bus.publish("quote", "HELD", {"price": 2.0}, "kis", feed=True)        # held in the gate
        await asyncio.sleep(0.01)
        other = bus.subscribe(("quote",), frozenset({"HELD"}), owner=False, reads=False)
        await asyncio.sleep(market_bus.QUOTE_GAP_SEC + 0.2)                  # the gate lets it out
        held = _drain(other)
        bus.publish("quote", "HELD", {"price": 3.0}, "kis", feed=True)
        await asyncio.sleep(market_bus.QUOTE_GAP_SEC + 0.2)                  # behind the one the gate let out
        after = [e["payload"]["price"] for e in _drain(other)]
        await bus.aclose()
        return held, after

    assert _run(go()) == ([], [])


def test_a_stream_that_does_not_see_reads_stays_stale_on_quotes_and_polls_them(monkeypatch):
    """#1221 the bus's own staleness moves with the quotes screens read: a ticker fresh there would tell a stream
    that does not see reads that someone else reads it. Its staleness is its own events' - #1230 and it gets none,
    a feed event included: its ``degraded`` names ``quote`` (the page polls REST) whatever the bus sees."""
    monkeypatch.setattr(market_bus, "FEED_GRACE_SEC", 0.0)

    async def go():
        bus = _local()
        owner = bus.subscribe(("quote",), frozenset({"HELD"}), owner=False, reads=True)
        other = bus.subscribe(("quote",), frozenset({"HELD"}), owner=False, reads=False)
        bus.publish("quote", "HELD", {"price": 2.0}, "toss")                    # a read: the owner's only
        read = bus.degraded(owner)[0], bus.degraded(other)[0]
        bus.publish("quote", "HELD", {"price": 3.0}, "kis", feed=True)
        fed = bus.degraded(other)[0]
        await bus.aclose()
        return read, fed

    (owner_after_read, other_after_read), other_after_feed = _run(go())
    assert owner_after_read == [] and other_after_read == ["quote"]
    assert other_after_feed == ["quote"]


def test_a_flow_key_collected_only_while_a_screen_reads_it_is_the_owners_and_replayed_only_while_fresh():
    """#1221 a 1w/1mo/1y flow is read only while some screen has that tab open: it would tell any account that
    someone opened it, and when - a stream that does not see reads gets the 1d flow (always collected) only, and
    the owner's a replay of the others within FLOW_REPLAY_SEC."""
    async def go():
        wall = [datetime.now(UTC)]
        bus = Bus(wall=lambda: wall[0])
        bus.configure(_settings(), "all")
        owner = bus.subscribe(("flow",), frozenset(), owner=False, reads=True)
        other = bus.subscribe(("flow",), frozenset(), owner=False)
        for interval in ("1d", "1w", "1mo", "1y"):
            bus.publish("flow", f"KOSPI:{interval}", {"records": []}, "toss_investors")
        live = [e["key"] for e in _drain(other)]
        observed = datetime.fromisoformat(bus.snapshot(owner)[0]["observed_at"])
        wall[0] = observed + timedelta(seconds=market_bus.FLOW_REPLAY_SEC - 1)
        fresh = sorted(e["key"] for e in bus.snapshot(owner)), sorted(e["key"] for e in bus.snapshot(other))
        wall[0] = observed + timedelta(seconds=market_bus.FLOW_REPLAY_SEC + 1)
        stale = sorted(e["key"] for e in bus.snapshot(owner))
        await bus.aclose()
        return live, fresh, stale

    live, fresh, stale = _run(go())
    assert live == ["KOSPI:1d"]
    assert fresh == (["KOSPI:1d", "KOSPI:1mo", "KOSPI:1w", "KOSPI:1y"], ["KOSPI:1d"])
    assert stale == ["KOSPI:1d"]


def test_a_stream_that_does_not_see_reads_gets_no_trade_and_no_estimate_past_the_feed_grace():
    """#1221 a ticker another screen subscribed already trades at once, a new one after its subscription: the
    first FEED_GRACE_SEC was dropped so both look the same, and an estimate came only for a ticker its own stream
    marked. #1230 its request subscribes and marks nothing (desk.view): past the grace, and marked or not, no
    trade and no estimate reach it."""
    async def go():
        bus = _local()
        other = bus.subscribe(("quote",), frozenset({"HELD", "FREE"}), owner=False)
        bus.publish("quote", "HELD", {"price": 1.0}, "kis", feed=True)        # within the grace
        early = _drain(other)
        other.since = "1970-01-01T00:00:00.000+00:00"                          # the grace is over
        bus.publish("quote", "HELD", {"price": 2.0}, market_bus.ESTIMATE_SOURCE, feed=True)
        unmarked = _drain(other)
        other.estimates = frozenset({"FREE"})
        bus.publish("quote", "FREE", {"price": 3.0}, market_bus.ESTIMATE_SOURCE, feed=True)
        marked = [e["payload"]["price"] for e in _drain(other)]
        await bus.aclose()
        return early, unmarked, marked

    assert _run(go()) == ([], [], [])


def _drain(sub):
    out = []
    while not sub.queue.empty():
        out.append(sub.queue.get_nowait())
    return out


def test_one_tickers_quote_goes_out_at_most_once_a_second_newest_first():
    async def go():
        bus = _local()
        sub = bus.subscribe(("quote",), frozenset({"AAPL"}), owner=False, reads=True)
        for price in (1.0, 2.0, 3.0):
            bus.publish("quote", "AAPL", {"price": price}, "kis")
        first = [e["payload"]["price"] for e in _drain(sub)]
        await asyncio.sleep(market_bus.QUOTE_GAP_SEC + 0.2)
        later = [e["payload"]["price"] for e in _drain(sub)]
        await bus.aclose()
        return first, later

    assert _run(go()) == ([1.0], [3.0])


def test_distinct_alerts_observed_in_the_same_millisecond_have_distinct_ids(monkeypatch):
    from datetime import UTC, datetime

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 20, 1, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(market_bus, "datetime", FixedDatetime)

    async def go():
        bus = _local()
        sub = bus.subscribe(("alert",), frozenset(), owner=False, reads=True)
        bus.publish("alert", "flow_shift", {"market": "KOSPI"}, "desk")
        bus.publish("alert", "flow_shift", {"market": "KOSDAQ"}, "desk")
        first, second = _drain(sub)
        await bus.aclose()
        assert first["observed_at"] == second["observed_at"]
        assert first["event_id"] != second["event_id"]

    _run(go())


def test_quote_fallback_depends_on_the_tickers_the_stream_requested():
    async def go():
        clock = [0.0]
        bus = _local(lambda: clock[0])
        sub = bus.subscribe(("quote",), frozenset({"AAPL", "NVDA"}), owner=False, reads=True)
        bus.publish("quote", "AAPL", {"price": 1}, "kis")
        assert bus.degraded(sub) == (["quote"], "stale")
        bus.publish("quote", "NVDA", {"price": 2}, "kis")
        assert bus.degraded(sub) == ([], None)
        clock[0] += market_bus.QUOTE_STALE_SEC + 1
        bus.publish("quote", "AAPL", {"price": 3}, "kis")
        assert bus.degraded(sub) == (["quote"], "stale")
        await bus.aclose()

    _run(go())


def test_a_stream_that_falls_behind_is_marked_for_reset(monkeypatch):
    monkeypatch.setattr(market_bus, "QUEUE_MAX", 2)

    async def go():
        bus = _local()
        slow = bus.subscribe(("flow",), frozenset(), owner=False, reads=True)
        for i in range(5):
            bus.publish("flow", f"K{i}:1d", {}, "toss_investors")
        stats = bus.stats()
        await bus.aclose()
        return slow.overflowed, stats["overflows"]

    assert _run(go()) == (True, 1)


def test_status_reports_source_lag_only_for_events_the_source_stamped():
    """#690 /api/status: source_lag_sec is the source's stamp -> observed, per kind, from stamped events only."""
    async def go():
        bus = _local()
        stamped = (datetime.now(UTC) - timedelta(seconds=30)).isoformat()
        naive = (datetime.now(UTC) - timedelta(seconds=10)).replace(tzinfo=None).isoformat()   # read as UTC
        bus.publish("flow", "KOSPI:1d", {}, "toss_investors", stamped)
        bus.publish("flow", "KOSDAQ:1d", {}, "toss_investors", naive)
        bus.publish("futures", "view", {}, "kis_futures")
        stats = bus.stats()
        await bus.aclose()
        return stats

    stats = _run(go())
    assert set(stats["source_lag_sec"]) == {"flow"} and stats["source_lag_sec"]["flow"]["n"] == 2
    assert 9 <= stats["source_lag_sec"]["flow"]["p50"] <= 11 and 29 <= stats["source_lag_sec"]["flow"]["p95"] <= 31
    assert set(stats["lag_sec"]) == {"flow", "futures"}


def test_a_channel_quiet_while_its_session_is_open_is_degraded():
    clock = [1000.0]

    async def go():
        bus = _local(clock=lambda: clock[0])
        live = [True]
        bus.expect("flow", lambda: live[0])
        out = [bus.degraded()]
        clock[0] += market_bus.STALE_SEC + 1
        out.append(bus.degraded())
        bus.publish("flow", "KOSPI:1d", {}, "toss_investors")
        out.append(bus.degraded())
        clock[0] += market_bus.STALE_SEC + 1
        live[0] = False                                   # closed: quiet is normal
        out.append(bus.degraded())
        await bus.aclose()
        return out

    assert _run(go()) == [([], None), (["flow"], "stale"), ([], None), ([], None)]


def test_off_publishes_nothing():
    async def go():
        bus = Bus()
        bus.configure(_settings(market_stream=False), "all")
        sub = bus.subscribe(("flow",), frozenset(), owner=False, reads=True)
        bus.publish("flow", "KOSPI:1d", {}, "toss_investors")
        return bus.on, sub.queue.qsize()

    assert _run(go()) == (False, 0)
    assert Settings(database_url="sqlite://").market_stream is True


def test_a_publish_from_a_worker_thread_reaches_the_loop():
    async def go():
        bus = _local()
        sub = bus.subscribe(("alert",), frozenset(), owner=False, reads=True)
        await asyncio.to_thread(bus.publish, "alert", "flow_shift", {"text": "x"}, "desk")
        event = await asyncio.wait_for(sub.queue.get(), 1)
        await bus.aclose()
        return event["key"]

    assert _run(go()) == "flow_shift"


# -- split processes over Redis pub/sub -----------------------------------------------------------


@pytest.fixture
def redis_pair(monkeypatch):
    server = fakeredis.FakeServer()
    sc.use(fakeredis.FakeRedis(server=server, decode_responses=True),
           fakeredis.FakeAsyncRedis(server=server, decode_responses=True), "bus-test-key-0123456789")
    monkeypatch.setattr(sc, "listener", lambda settings: fakeredis.FakeAsyncRedis(server=server, decode_responses=True))
    monkeypatch.setattr(market_bus, "LISTEN_POLL_SEC", 0.01)   # fakeredis waits for a message without yielding
    yield server
    sc.use(None, None)


async def _wait(predicate, seconds=3.0):
    for _ in range(int(seconds / 0.02)):
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return False


def test_the_collectors_events_reach_the_api_over_redis_sealed(redis_pair):
    async def go():
        api, collector = Bus(), Bus()
        api.configure(_settings(), "api")
        collector.configure(_settings(), "collector")
        assert (api.mode, api.subscribe_remote, collector.mode, collector.subscribe_remote) == \
            ("redis", True, "redis", False)
        sub = api.subscribe(("flow", "alert"), frozenset(), owner=True, reads=True)
        await _wait(lambda: api.stats()["subscribed"])
        await asyncio.sleep(0.1)
        spy = fakeredis.FakeAsyncRedis(server=redis_pair, decode_responses=True).pubsub()
        await spy.subscribe(sc.channel("market"))
        collector.publish("flow", "KOSPI:1d", {"records": [{"date": "2026-11-20"}]}, "toss_investors")
        collector.publish("alert", "holding_alert", {"text": "005930 손절"}, "desk")
        assert await _wait(lambda: sub.queue.qsize() == 2)
        got = _drain(sub)
        raw = [m async for m in _messages(spy, 2)]
        stats = api.stats()
        await api.aclose()
        await collector.aclose()
        return got, raw, stats

    got, raw, stats = _run(go())
    assert [e["key"] for e in got] == ["KOSPI:1d", "holding_alert"] and "origin" not in got[0]
    assert got[0]["payload"] == {"records": [{"date": "2026-11-20"}]}
    assert raw and all("005930" not in r and "손절" not in r for r in raw)       # sealed on the shared server
    assert sc.channel("market").startswith("td:bus:") and "market" not in sc.channel("market")
    assert stats["received_remote"] == 2 and stats["lag_sec"]["flow"]["n"] == 1


async def _messages(pubsub, n):
    seen = 0
    for _ in range(100):
        message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.05)
        if message:
            seen += 1
            yield message["data"]
            if seen == n:
                return


def test_the_api_ignores_its_own_echo_and_anything_not_sealed_by_this_app(redis_pair):
    async def go():
        api = Bus()
        api.configure(_settings(), "api")
        sub = api.subscribe(("flow", "quote"), frozenset({"AAPL"}), owner=False, reads=True)
        await _wait(lambda: api.stats()["subscribed"])
        await asyncio.sleep(0.1)
        api.publish("quote", "AAPL", {"price": 1.0}, "kis")            # local delivery once, echo dropped
        writer = fakeredis.FakeAsyncRedis(server=redis_pair, decode_responses=True)
        fake = {"v": 1, "kind": "flow", "key": "KOSPI:1d", "event_id": "x", "source": "toss_investors",
                "source_at": None, "observed_at": "2026-11-20T00:00:00+00:00", "payload": {"records": []}}
        await writer.publish(sc.channel("market"), json.dumps(fake))           # plain JSON from someone else
        await writer.publish(sc.channel("market"), sc.seal({**fake, "v": 9}))  # sealed, unknown version
        assert await _wait(lambda: api.stats()["dropped"] == 2)
        await asyncio.sleep(0.1)
        keys = [e["key"] for e in _drain(sub)]
        await api.aclose()
        return keys

    assert _run(go()) == ["AAPL"]


def test_redis_and_local_quotes_share_the_same_limit_without_relaying_received_quotes(redis_pair):
    async def go():
        clock = [0.0]
        api, collector = Bus(clock=lambda: clock[0]), Bus()
        api.configure(_settings(), "api")
        collector.configure(_settings(), "collector")
        sub = api.subscribe(("quote",), frozenset({"AAPL"}), owner=False, reads=True)
        try:
            assert await _wait(lambda: api.stats()["subscribed"])
            api.publish("quote", "AAPL", {"price": 1}, "kis")
            collector.publish("quote", "AAPL", {"price": 2}, "toss")
            assert await _wait(lambda: api.stats()["received_remote"] == 1)
            assert [e["payload"]["price"] for e in _drain(sub)] == [1]
            event = await asyncio.wait_for(sub.queue.get(), 3)
            assert event["payload"]["price"] == 2
            assert api.stats()["published_remote"] == 1
            clock[0] += market_bus.QUOTE_GAP_SEC + 1
            delayed = {**event, "observed_at": "2000-01-01T00:00:00.000+00:00", "payload": {"price": 0.5}}
            await sc.publisher().publish(sc.channel("market"), sc.seal(delayed))
            assert await _wait(lambda: api.stats()["received_remote"] == 2)
            assert sub.queue.empty()
            assert api.snapshot(sub) == [event]
        finally:
            await api.aclose()
            await collector.aclose()

    _run(go())


def test_a_feed_event_keeps_its_mark_over_redis_and_a_malformed_mark_is_dropped(redis_pair, monkeypatch):
    """#1221 the collector's feed events (estimates) keep their mark over Redis; a mark that is not exactly true,
    or on anything but a quote, is not this app's event. #1230 they reach the api's reading stream only."""
    monkeypatch.setattr(market_bus, "FEED_GRACE_SEC", 0.0)

    async def go():
        api, collector = Bus(), Bus()
        api.configure(_settings(), "api")
        collector.configure(_settings(), "collector")
        owner = api.subscribe(("quote", "flow"), frozenset({"NVDA"}), owner=False, reads=True)
        other = api.subscribe(("quote", "flow"), frozenset({"NVDA"}), owner=False, reads=False)
        try:
            assert await _wait(lambda: api.stats()["subscribed"])
            collector.publish("quote", "NVDA", {"price": 1}, "kis", feed=True)
            event = await asyncio.wait_for(owner.queue.get(), 3)
            dropped = api.stats()["dropped"]
            for bad in ({**event, "event_id": "a", "feed": "yes"},
                        {**event, "event_id": "b", "kind": "flow", "key": "KOSPI:1d"}):
                await sc.publisher().publish(sc.channel("market"), sc.seal(bad))
            assert await _wait(lambda: api.stats()["dropped"] == dropped + 2)
            assert owner.queue.empty() and other.queue.empty()
            return event
        finally:
            await api.aclose()
            await collector.aclose()

    event = _run(go())
    assert event["feed"] is True and event["payload"] == {"price": 1}


def test_a_split_api_without_redis_keeps_the_remote_channels_in_fallback():
    async def go():
        api = Bus()
        api.configure(_settings(), "api")
        try:
            assert api.mode == "local"
            assert api.degraded() == (["alert", "flow", "futures"], "bus_down")
        finally:
            await api.aclose()

    _run(go())


def test_a_lost_subscription_degrades_the_remote_channels_and_comes_back(redis_pair, monkeypatch):
    class Down:
        def pubsub(self, **_):
            raise ConnectionError("refused")

        async def aclose(self):
            pass

    monkeypatch.setattr(sc, "listener", lambda settings: Down())
    monkeypatch.setattr(market_bus, "RECONNECT_MAX_SEC", 0.05)

    async def go():
        api = Bus()
        api.configure(_settings(), "api")
        assert await _wait(lambda: api.stats()["reconnects"] >= 1)
        degraded = api.degraded()
        await api.aclose()
        return degraded

    assert _run(go()) == (["alert", "flow", "futures"], "bus_down")


def test_one_process_never_touches_redis_even_when_it_is_configured(redis_pair):
    async def go():
        bus = Bus()
        bus.configure(_settings(), "all")
        return bus.mode, bus.subscribe_remote

    assert _run(go()) == ("local", False)


# -- the SSE route -----------------------------------------------------------------------------------


def _frames(lines, until):
    """(event, data) pairs up to and including the first ``until`` event (``lines``: one response's iterator)."""
    out, event = [], None
    for line in lines:
        if line.startswith("event: "):
            event = line[7:]
        elif line.startswith("data: "):
            out.append((event, json.loads(line[6:])))
            if event == until:
                return out
    return out


def test_the_route_needs_a_session_and_checks_its_query(db_url):
    from tests.test_api import OWNER, PASSWORD
    from tests.test_live import Prices
    from tests.test_prices import _client

    with _client(db_url, Prices(), fake_runs=True) as client:
        assert client.get("/api/stream/market").status_code == 401
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        assert client.get("/api/stream/market?channels=quote,trades").status_code == 422
        assert client.get("/api/stream/market?channels=quote&tickers=NV%20DA").status_code == 422


def test_the_route_is_503_when_the_stream_is_off(db_url):
    from tests.test_api import OWNER, PASSWORD
    from tests.test_live import Prices
    from tests.test_prices import _client

    with _client(db_url, Prices(), fake_runs=True, market_stream=False) as client:
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        assert client.get("/api/stream/market").status_code == 503


def test_concurrent_market_streams_share_the_session_limit(db_url, monkeypatch):
    from threading import Barrier
    from types import SimpleNamespace

    from fastapi import HTTPException, Request
    from starlette.responses import StreamingResponse

    from desk.auth import COOKIE
    from tests.test_live import Prices
    from tests.test_prices import _client

    with _client(db_url, Prices(), fake_runs=True) as client:
        owner_checks = Barrier(2, timeout=5)
        monkeypatch.setattr(client.app.state.market_alerts, "owner", lambda: owner_checks.wait() + 10)
        monkeypatch.setattr("desk.api.MARKET_STREAMS_PER_SESSION", 1)
        endpoint = next(route.endpoint for route in client.app.routes if route.path == "/api/stream/market")

        async def open_stream():
            request = Request({"type": "http", "headers": [(b"cookie", f"{COOKIE}=same-session".encode())]})
            request.state.user = SimpleNamespace(id=1)
            return await endpoint(request, channels="alert")

        async def go():
            results = await asyncio.gather(open_stream(), open_stream(), return_exceptions=True)
            responses = [result for result in results if isinstance(result, StreamingResponse)]
            try:
                assert len(responses) == 1
                assert [r.status_code for r in results if isinstance(r, HTTPException)] == [429]
            finally:
                for response in responses:
                    await anext(response.body_iterator)
                    await response.body_iterator.aclose()

        client.portal.call(go)


def test_the_route_sends_the_latest_values_then_ready_then_events(db_url, monkeypatch):
    from tests.test_api import OWNER, PASSWORD
    from tests.test_live import Prices
    from tests.test_prices import _client

    monkeypatch.setattr(market_bus, "BUS", Bus())
    monkeypatch.setattr(market_bus, "HEARTBEAT_SEC", 0.05)
    with _client(db_url, Prices(), fake_runs=True) as client:
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        market_bus.publish("futures", "view", {"price": 400.5}, "kis_futures")
        market_bus.publish("quote", "NVDA", {"price": 200.0}, "kis")
        market_bus.publish("quote", "AAPL", {"price": 100.0}, "kis")
        assert _wait_sync(lambda: market_bus.BUS.stats()["quote"] == 2)
        with client.stream("GET", "/api/stream/market?channels=futures,quote,alert&tickers=NVDA") as response:
            assert response.headers["content-type"].startswith("text/event-stream")
            assert response.headers["x-accel-buffering"] == "no"
            assert response.headers["cache-control"] == "no-cache"       # legacy (protected: private, no-store)
            lines = response.iter_lines()
            first = _frames(lines, "ready")
            market_bus.publish("alert", "flow_shift", {"text": "외국인 순매도 전환"}, "desk")
            after = _frames(lines, "alert")
            assert _frames(lines, "heartbeat")[-1][0] == "heartbeat"
        status = client.get("/api/status").json()["market_stream"]
        monkeypatch.setattr("desk.api.MARKET_STREAMS_PER_SESSION", 0)
        assert client.get("/api/stream/market").status_code == 429
    kinds = [e for e, _ in first]
    assert sorted(kinds[:-1]) == ["futures", "quote"] and kinds[-1] == "ready"     # AAPL was not asked for
    ready = first[-1][1]
    assert ready["v"] == 1 and ready["channels"] == ["futures", "quote", "alert"] and ready["bus"] == "local"
    assert after[-1][1]["payload"] == {"text": "외국인 순매도 전환"} and after[-1][1]["kind"] == "alert"
    assert status["on"] is True and status["mode"] == "local" and status["alert"] == 1


PROTECTED_PATH = "/api/stream/market?channels=quote,futures,alert&tickers=NVDA"


def test_protected_quote_history_is_private_to_the_approved_owner(db_url, monkeypatch):
    """#1012 the approved owner's stream replays the live quote and the estimate and is never cached; #1230 another
    account's gets no quote, replayed or live. No protected stream gets a holding alert (no verified owner)."""
    from fastapi.testclient import TestClient

    from tests.test_api import OWNER
    from tests.test_status_access import OTHER, _app, _login

    bus = Bus()
    monkeypatch.setattr(market_bus, "BUS", bus)
    monkeypatch.setattr(market_bus, "HEARTBEAT_SEC", 0.05)
    monkeypatch.setattr(market_bus, "QUOTE_GAP_SEC", 0)
    monkeypatch.setattr(market_bus, "_current_estimate", lambda *_: True)      # whatever session it is now
    with TestClient(_app(db_url, protected=True), base_url="https://testserver") as client:
        quote, estimate, futures = {"price": 200.0}, {"price": 201.0, "state": "estimate"}, {"price": 400.5}

        def publish_quotes():
            bus.publish("quote", "NVDA", quote, "toss")
            bus.publish("quote", "NVDA", estimate, market_bus.ESTIMATE_SOURCE, feed=True)
            bus.publish("quote", "AAPL", {"price": 100.0}, "kis", feed=True)

        def publish_alerts():
            bus.publish("alert", "holding_alert", {"text": "synthetic holding"}, "desk")
            bus.publish("alert", "flow_shift", {"text": "public flow"}, "desk")

        publish_quotes()
        bus.publish("futures", "view", futures, "kis_futures")
        assert _wait_sync(lambda: bus.stats()["quote"] == 3 and bus.stats()["futures"] == 1)

        _login(client, OWNER)
        with client.stream("GET", PROTECTED_PATH) as response:
            lines = response.iter_lines()
            first = _frames(lines, "ready")
            assert response.headers["cache-control"] == "private, no-store"
            assert [event["payload"] for kind, event in first if kind == "quote"] == [quote, estimate]
            assert "quote" not in first[-1][1]["degraded"]
            publish_alerts()
            assert [event["key"] for kind, event in _frames(lines, "alert") if kind == "alert"] == ["flow_shift"]

        _login(client, OTHER)
        with client.stream("GET", PROTECTED_PATH) as response:
            lines = response.iter_lines()
            first = _frames(lines, "ready")
            assert response.headers["cache-control"] == "private, no-store"
            assert [kind for kind, _ in first] == ["futures", "ready"]
            assert first[0][1]["payload"] == futures and first[-1][1]["degraded"] == ["quote"]
            publish_quotes()
            publish_alerts()
            after = _frames(lines, "alert")
            assert [event["key"] for kind, event in after if kind in market_bus.KINDS] == ["flow_shift"]


def _lose(client, monkeypatch, protected: bool, lost: str) -> None:
    """The open stream's account stops being the owner (approval), or its session ends."""
    from desk.auth import Auth
    from desk.privacy import OwnerResources

    if lost == "session":
        assert client.post("/api/auth/logout").status_code == 204
    elif protected:
        monkeypatch.setattr(OwnerResources, "current", lambda *_: False)
    else:
        monkeypatch.setattr(Auth, "owner_id", lambda _self: -1)


@pytest.mark.parametrize("lost", ["approval", "session"])
@pytest.mark.parametrize("protected", [False, True], ids=["legacy", "protected"])
def test_the_owners_stream_checks_access_before_the_next_quote(db_url, monkeypatch, protected, lost):
    """#1012 a quote right after the owner's access ended is not sent: the check does not wait for the heartbeat."""
    from fastapi.testclient import TestClient

    from tests.test_api import OWNER
    from tests.test_status_access import OTHER, _app, _login

    bus = Bus()
    monkeypatch.setattr(market_bus, "BUS", bus)
    monkeypatch.setattr(market_bus, "HEARTBEAT_SEC", 30)            # no heartbeat within the test
    monkeypatch.setattr(market_bus, "QUOTE_GAP_SEC", 0)
    with TestClient(_app(db_url, protected=protected), base_url="https://testserver") as client:
        _login(client, OWNER if protected else OTHER)                # legacy: the first account is the owner
        with client.stream("GET", "/api/stream/market?channels=quote&tickers=NVDA") as response:
            lines = response.iter_lines()
            assert [kind for kind, _ in _frames(lines, "ready")] == ["ready"]
            bus.publish("quote", "NVDA", {"price": 200.0}, "toss")
            sent = _frames(lines, "degraded")                       # the quote, then that quotes are fresh again
            assert [kind for kind, _ in sent] == ["quote", "degraded"] and sent[0][1]["payload"] == {"price": 200.0}
            _lose(client, monkeypatch, protected, lost)
            lost_at = time.monotonic()
            bus.deliver_private("quote", "NVDA", {"price": 201.0}, "toss")      # #1262 an account path's quote as well
            assert _frames(lines, "quote") == []
            assert time.monotonic() - lost_at < 15                   # the quote ended it, not the heartbeat
        assert _wait_sync(lambda: bus.stats()["streams"] == 0)


@pytest.mark.parametrize("held", [("quote", "NVDA"), ("flow", "KOSPI:1w"), None], ids=["quote", "opened-tab", "nothing"])
def test_access_lost_while_the_stream_opens_ends_it_before_the_replay(db_url, monkeypatch, held):
    """#1012 no kept quote, no flow of a tab only a screen opened (#1221), nor ``ready`` (whose ``degraded`` tells of
    the quotes) goes to an owner no more."""
    from fastapi.testclient import TestClient

    from tests.test_api import OWNER
    from tests.test_status_access import _app, _login

    bus = Bus()
    monkeypatch.setattr(market_bus, "BUS", bus)
    monkeypatch.setattr(market_bus, "HEARTBEAT_SEC", 30)
    with TestClient(_app(db_url, protected=True), base_url="https://testserver") as client:
        _login(client, OWNER)
        if held:
            bus.publish(*held, {"synthetic": 1}, "toss")
            assert _wait_sync(lambda: bus.stats()[held[0]] == 1)
        snapshot = bus.snapshot

        def lose_then_replay(sub):
            _lose(client, monkeypatch, True, "approval")
            return snapshot(sub)

        monkeypatch.setattr(bus, "snapshot", lose_then_replay)
        with client.stream("GET", "/api/stream/market?channels=quote,flow&tickers=NVDA") as response:
            assert response.status_code == 200 and _frames(response.iter_lines(), "ready") == []


def test_another_accounts_stream_still_ends_at_the_heartbeat_after_its_logout(db_url, monkeypatch):
    """The owner's check before each event leaves the other streams' session check at the heartbeat as it was."""
    from fastapi.testclient import TestClient

    from tests.test_status_access import OTHER, _app, _login

    monkeypatch.setattr(market_bus, "BUS", Bus())
    monkeypatch.setattr(market_bus, "HEARTBEAT_SEC", 0.05)
    with TestClient(_app(db_url, protected=True), base_url="https://testserver") as client:
        _login(client, OTHER)
        with client.stream("GET", "/api/stream/market?channels=quote,futures&tickers=NVDA") as response:
            lines = response.iter_lines()
            assert _frames(lines, "heartbeat")[-1][0] == "heartbeat"
            assert client.post("/api/auth/logout").status_code == 204
            beats = 0
            for line in lines:                      # until the server ends it - not a hang if it never does
                beats += line == "event: heartbeat"
                assert beats < 400


def _wait_sync(predicate, seconds=3.0):
    for _ in range(int(seconds / 0.02)):
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_a_market_alert_is_pushed_after_it_is_recorded(db_url):
    from datetime import UTC, datetime

    from desk.db import make_engine, metadata

    engine = make_engine(db_url)
    metadata.create_all(engine)

    async def go():
        bus = market_bus.BUS
        bus.configure(_settings(), "all")
        sub = bus.subscribe(("alert",), frozenset(), owner=False, reads=True)
        alerts = market_alerts.MarketAlerts(engine, None)
        alert = {"kind": "nq_alert", "rule": "nq_drop", "market": "nq", "who": "all", "severity": "caution",
                 "t": datetime(2026, 11, 20, 1, 0, tzinfo=UTC).isoformat(), "value": -0.5, "prev": -0.3}
        await asyncio.to_thread(alerts.dispatch, [alert])
        await asyncio.to_thread(alerts.dispatch, [alert])            # refused the second time: not pushed again
        await asyncio.sleep(0.05)
        got = _drain(sub)
        await bus.aclose()
        return got

    got = _run(go())
    engine.dispose()
    assert len(got) == 1 and got[0]["key"] == "nq_alert"
    assert set(got[0]["payload"]) == set(market_alerts.STREAM_FIELDS) and got[0]["payload"]["text"]


@pytest.mark.parametrize("source", ["yahoo", "qqq", "binance"])
def test_nq_alerts_keep_source_and_observation_times_across_split_redis(db_url, redis_pair, monkeypatch, source):
    from desk.db import make_engine, metadata
    from tests.test_nq_watch import _after, _bars

    engine = make_engine(db_url)
    metadata.create_all(engine)
    alerts = market_alerts.MarketAlerts(engine, None, send_notice=lambda *args, **kwargs: None)
    bars = _bars(last_ret=-0.004, last_volume=400)
    bar_end = _after(bars)
    alert_time = bar_end.astimezone(market_alerts.KST).isoformat()

    async def go():
        api, collector = Bus(), Bus()
        api.configure(_settings(), "api")
        collector.configure(_settings(), "collector")
        monkeypatch.setattr(market_alerts, "publish_market_event", collector.publish)
        sub = api.subscribe(("alert",), frozenset(), owner=False, reads=True)
        try:
            assert await _wait(lambda: api.stats()["subscribed"])
            before = datetime.now(UTC)
            if source == "yahoo":
                written = await asyncio.to_thread(alerts.nq_pass, bars, bar_end + timedelta(minutes=10))
            else:
                alert = {"kind": "nq_alert", "rule": "nq_drop", "market": "nq", "who": "all",
                         "severity": "caution", "t": alert_time, "value": -0.5, "prev": -0.3,
                         "source": source, "delay_sec": 7}
                written = await asyncio.to_thread(alerts.dispatch, [alert])
            event = await asyncio.wait_for(sub.queue.get(), 3)
            observed = datetime.fromisoformat(event["observed_at"])
            assert before - timedelta(milliseconds=1) <= observed <= datetime.now(UTC)
            assert event["source"] == source
            assert event["source_at"] == (alert_time if source == "yahoo" else None)
            assert event["payload"]["t"] == alert_time
            assert event["payload"] == {k: written[0].get(k) for k in market_alerts.STREAM_FIELDS}
            assert api.snapshot(sub) == []
            timeline = await asyncio.to_thread(alerts.list, written[0]["trade_date"])
            assert timeline[0]["t"] == alert_time
        finally:
            await api.aclose()
            await collector.aclose()

    try:
        _run(go())
    finally:
        engine.dispose()


# -- where events come from ---------------------------------------------------------------------------


def test_a_fresh_flow_futures_and_quote_read_are_published_a_failed_one_is_not(monkeypatch):
    from datetime import UTC, datetime

    from desk import futures_flow as ff
    from desk.market_flow import MarketFlow
    from desk.prices import PriceSource
    from tests.test_futures_flow import _rest
    from tests.test_market_flow import CountingBroker
    from tests.test_shared_cache import NOW, _QuoteBroker

    async def go():
        bus = _local()
        monkeypatch.setattr(market_bus, "BUS", bus)
        sub = bus.subscribe(("flow", "futures", "quote"), frozenset({"AAPL"}), owner=False, reads=True)
        await MarketFlow(CountingBroker(), now=lambda: NOW).get("KOSPI", "1d", 1, fresh=True)
        await MarketFlow(CountingBroker(fail=True), now=lambda: NOW).get("KOSDAQ", "1d", 1, fresh=True)
        now = lambda: datetime(2026, 11, 6, 2, 0, tzinfo=UTC)
        await ff.FuturesFlow(_rest([]), None, now=now).get(fresh=True)
        await PriceSource(_QuoteBroker()).quote("AAPL")
        got = _drain(sub)
        await bus.aclose()
        return got

    got = _run(go())
    assert [(e["kind"], e["key"]) for e in got] == [("flow", "KOSPI:1d"), ("futures", "view"), ("quote", "AAPL")]
    flow = got[0]
    assert flow["source"] == "toss_investors" and "freshness" in flow["payload"] and "premarket" not in flow["payload"]
    assert len(flow["payload"]["records"]) <= 20
    assert got[2]["payload"]["price"] == 101.5 and got[2]["source"] == "mock"


def test_a_kis_socket_trade_reaches_the_quote_callback():
    from desk.prices import kis_quote
    from tests.test_kis_stream import KR, Harness, _frame, _kr, _until

    async def go():
        harness = Harness()
        stream = harness.stream
        seen = []
        stream.on_tick = lambda ticker, tick: seen.append(kis_quote(ticker, tick).to_dict())
        task = asyncio.create_task(stream.run())
        try:
            stream.want("005930.KS")
            await _until(lambda: harness.sockets and harness.sockets[0].subs())
            socket = harness.sockets[0]
            await socket.inbox.put(_frame(KR, _kr(price="71000"), _kr("000660")))
            await _until(lambda: stream.latest("005930.KS") is not None)
            tick = stream.latest("005930.KS")
            assert seen == [{"ticker": "005930.KS", "price": 71000.0, "currency": "KRW", "source": "kis",
                             "fetched_at": tick.received_at}]
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    _run(go())


def test_a_holding_alert_goes_to_the_owner_only_without_its_figures(db_url):
    from desk import holding_watch
    from desk.db import make_engine, metadata
    from tests.test_holding_watch import NOW, _lines, _range

    engine = make_engine(db_url)
    metadata.create_all(engine)
    _, lines = _lines(_range(), average=97.0)
    candidates = holding_watch.judge("AAA", lines["stop"] * 0.99, 97.0, lines, NOW)
    assert [alert["rule"] for alert in candidates] == ["hold_stop"]
    assert candidates[0]["value"] is not None and candidates[0]["prev"] is not None

    async def go():
        bus = market_bus.BUS
        bus.configure(_settings(), "all")
        owner = bus.subscribe(("alert",), frozenset(), owner=True, reads=True)
        other = bus.subscribe(("alert",), frozenset(), owner=False, reads=True)
        alerts = market_alerts.MarketAlerts(engine, None)
        await asyncio.to_thread(alerts.dispatch, candidates)
        await asyncio.sleep(0.05)
        got = _drain(owner), _drain(other)
        await bus.aclose()
        return got

    mine, theirs = _run(go())
    engine.dispose()
    assert [e["key"] for e in mine] == ["holding_alert"] and theirs == []
    assert mine[0]["payload"]["value"] is None and mine[0]["payload"]["prev"] is None
