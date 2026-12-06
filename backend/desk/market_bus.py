"""#690 Market data pushed to the browser: quotes, flows, futures and alerts as they are seen, for
``GET /api/stream/market`` (docs/market-stream.md is the contract).

One process (``DESK_ROLE=all``, or no Redis): ``publish`` hands each event straight to this process's open
streams. Split (#688) with the shared Redis (#689): the process that saw it also publishes it, sealed, on a
pub/sub channel (``desk.shared_cache.channel``), and the api process subscribes and hands it on. Kafka is not
used: these are latest values and alerts - nothing to replay; a stream that missed something reconnects to
the latest values (``snapshot``) and the REST alert timeline.

- ``publish`` is safe from any thread (the alert dispatchers run in worker threads): it hops onto the loop.
- One ticker's quote goes out at most once a second (the newest wins); KIS ticks and polled quotes share it.
  #999 the collector's off-hours estimates (source ``binance-estimate``) ride the quote channel in a slot of
  their own: their own limit and latest value, so a live tick never swallows or replaces an estimate (nor the
  other way round) and a reconnecting stream gets the latest of both (each only while fresh: #1012 · #999).
- #1262 the account paths' quotes ("내 투자", the holding watch) never come through ``publish``: ``deliver_private``
  hands them to this process's owner streams and keeps, counts and relays nothing.
- #1221 a quote a screen read (``prices``) exists because
  someone read that ticker: only a stream that ``reads`` (the account's owner) gets it. #1230 every other stream
  gets no quote event at all - not the ``feed`` events (KIS trades, off-hours estimates) either: its request
  subscribes and marks nothing (desk.view), so a feed event for its ticker would be another screen's. Its
  ``degraded`` names ``quote`` (its own staleness, ``seen``, stays empty) and the page reads quotes over REST
  (docs/security.md §3). The feed lane - its own gate, ``since``, ``estimates``, FEED_GRACE_SEC - is kept for now.
- A stream's queue is bounded; one that falls behind is told ``reset`` and closed, never slows the others.
- ``degraded()`` names the channels a page should poll again: the subscription is down (``bus_down``), or a
  channel expected to move (a session is open) has been quiet for ``STALE_SEC`` (``stale``).
- Nothing here blocks: a Redis publish runs in the background with the cache's short timeout; a failure is
  counted and logged once, and this process's own streams are served regardless.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
import uuid
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from . import shared_cache
from .estimate import current_estimate

log = logging.getLogger(__name__)

VERSION = 1
KINDS = ("quote", "flow", "futures", "alert")
DEFAULT_CHANNELS = ("flow", "futures", "alert")
REMOTE_KINDS = ("flow", "futures", "alert")   # what an api process only learns over Redis when split
QUOTE_GAP_SEC = 1.0          # one ticker's quote at most this often
QUOTE_STALE_SEC = 30.0       # keep polling when a requested ticker has stopped moving
STALE_SEC = 180.0            # a channel expected to move that has been quiet this long is degraded
HEARTBEAT_SEC = 15.0
LISTEN_POLL_SEC = 1.0        # one wait for a message on the subscription (then a ping when quiet)
QUEUE_MAX = 500              # events waiting for one stream; past this it is reset
RECONNECT_MAX_SEC = 30.0
LAG_KEEP = 500
ESTIMATE_SOURCE = "binance-estimate"   # desk.estimate.STREAM_SOURCE: a quote event that is an estimate
ESTIMATE_SLOT = "|estimate"            # its slot: the ticker and this (no ticker has a "|")
# a reconnecting stream gets an estimate only this fresh (desk.estimate.SHARED_KEEP_SEC): one kept longer would tell
# any account that some screen read that ticker off hours, and when (docs/security.md §5.2)
ESTIMATE_REPLAY_SEC = 27.0
# #1012 the same for a live quote: a reconnecting stream gets one only this fresh. One kept longer would tell any
# account that asks for that ticker that some screen read it, and when (docs/security.md §3); the page reads it over
# REST. Not past QUOTE_STALE_SEC: an open stream already learns that much from live events and ``degraded``
QUOTE_REPLAY_SEC = 30.0
# #1221 a flow key other than these is collected only while a screen reads it (a 1w/1mo/1y tab): replayed only
# within FLOW_REPLAY_SEC, or it would tell any account that some screen opened that tab, and when
FLOW_ALWAYS = frozenset({"1d"})
FLOW_REPLAY_SEC = QUOTE_REPLAY_SEC
FEED = "feed"      # #1221 the field marking a quote event its stream's own subscription makes (KIS trade, estimate)
LANES = ("all", "feed")
# #1221 a stream that does not see reads takes feed events observed this long after it opened: a ticker another
# screen already subscribed trades at once, a new one waits for its subscription (a second or two) - the same wait
FEED_GRACE_SEC = 3.0


def _slot(event: dict) -> str:
    """A quote event's limit and latest-value slot: the ticker, or (#999) the ticker's estimate."""
    return event["key"] + ESTIMATE_SLOT if event.get("source") == ESTIMATE_SOURCE else event["key"]


def _current_estimate(event: dict, now: datetime, max_age: float) -> bool:
    """A retained estimate must still belong to the same side of the exchange session boundaries."""
    # Relay time can be later than calculation time. A legacy event has only observation time.
    fetched_at = event["payload"].get("fetched_at", event["observed_at"])
    return current_estimate(event["key"], fetched_at, now, max_age)


class Subscription:
    """One open stream: what it asked for and its queue (filled on the loop thread)."""

    def __init__(self, channels: tuple[str, ...], tickers: frozenset[str], owner: bool, *,
                 reads: bool = False) -> None:
        self.channels, self.tickers, self.owner = frozenset(channels), tickers, owner
        # #1221 whether it sees the quotes screens read (the owner); else feed events observed from now on only
        self.reads = reads
        self.since = (datetime.now(UTC) + timedelta(seconds=0 if reads else FEED_GRACE_SEC)).isoformat(
            timespec="milliseconds")
        self.estimates: frozenset[str] = frozenset()       # the tickers its own stream marked for estimates
        self.seen: dict[str, tuple[float, dict]] = {}     # a non-reading stream's quote slots: when, and the last
        self.queue: asyncio.Queue = asyncio.Queue(QUEUE_MAX)
        self.overflowed = False
        # #1262 a reading stream's quote slots handed to it alone (Bus.deliver_private): when - its own freshness
        self.private_at: dict[str, float] = {}

    def wants(self, event: dict) -> bool:
        kind = event["kind"]
        if kind not in self.channels:
            return False
        if kind == "quote":
            # #1230 no quote at all to a stream that does not see reads: its own request subscribes and marks
            # nothing (desk.view - its wants would take the owner's KIS seats and demand keys), so a feed event for
            # its ticker would exist only because another screen subscribed or collected it. It reads its quotes
            # over REST (``degraded``); the feed lane (since, estimates, seen, FEED_GRACE_SEC) stays for a cleanup
            return self.reads and event["key"] in self.tickers
        if kind == "flow" and not self.reads:
            # #1221 a 1w/1mo/1y flow moves only while some screen has that tab open
            return event["key"].rpartition(":")[2] in FLOW_ALWAYS
        if kind == "alert" and event["key"] in OWNER_ONLY:
            return self.owner
        return True

    def offer(self, event: dict, at: float) -> None:
        if self.overflowed or not self.wants(event):
            return
        try:
            self.queue.put_nowait(event)
        except asyncio.QueueFull:
            self.overflowed = True
            return
        if event["kind"] == "quote" and not self.reads:
            self.seen[_slot(event)] = at, event


OWNER_ONLY = frozenset({"holding_alert"})   # desk.market_alerts.OWNER_ONLY: a holding's alert is the owner's


class Bus:
    def __init__(self, clock: Callable[[], float] = time.monotonic, *,
                 wall: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.on = False
        self.mode = "local"            # local | redis
        self.subscribe_remote = False
        self._remote_required = False
        self._clock = clock
        self._wall = wall
        self._loop: asyncio.AbstractEventLoop | None = None
        self._origin = uuid.uuid4().hex[:12]
        self._subs: set[Subscription] = set()
        self._latest: dict[tuple[str, str], dict] = {}
        self._last_at: dict[str, float] = {}
        self._started = clock()
        self._expect: dict[str, Callable[[], bool]] = {}
        self._bus_down = False
        # one quote gate per lane (#1221): "all" for the streams that see reads, "feed" for the others
        self._quote_sent: dict[str, dict[str, float]] = {lane: {} for lane in LANES}
        self._quote_pending: dict[str, dict[str, tuple[dict, bool]]] = {lane: {} for lane in LANES}
        self._feed_latest: dict[str, str] = {}             # the feed gate's newest observed_at per slot
        self._tasks: set[asyncio.Task] = set()
        self._listener = None
        self._counts = {k: 0 for k in KINDS} | {"published_remote": 0, "received_remote": 0, "dropped": 0,
                                                "publish_errors": 0, "reconnects": 0, "overflows": 0}
        self._lag: dict[str, deque] = {k: deque(maxlen=LAG_KEEP) for k in KINDS}
        self._source_lag: dict[str, deque] = {k: deque(maxlen=LAG_KEEP) for k in KINDS}
        self._warned = False

    # -- setup -----------------------------------------------------------------------------------------
    def configure(self, settings, role: str) -> None:
        """At start, on the event loop. Off when ``DESK_MARKET_STREAM=off``; Redis only when the backend is
        split (``role`` other than all) and the shared cache is on."""
        self.on = bool(getattr(settings, "market_stream", True))
        self._loop = asyncio.get_running_loop()
        self._started = self._clock()
        remote = self.on and role != "all" and shared_cache.enabled()
        self.mode = "redis" if remote else "local"
        self.subscribe_remote = remote and role == "api"
        self._remote_required = role == "api"
        self._bus_down = self._remote_required
        if self.subscribe_remote:
            self._listener = shared_cache.listener(settings)
            self._spawn(self._listen())
        if self.on:
            log.info("market stream on (%s%s)", self.mode, ", subscribed" if self.subscribe_remote else "")

    def expect(self, kind: str, live: Callable[[], bool]) -> None:
        """While ``live()`` (its session is open) ``kind`` should move at least every STALE_SEC."""
        self._expect[kind] = live

    async def aclose(self) -> None:
        for sub in list(self._subs):
            sub.overflowed = True      # wakes nothing by itself: the stream sees it on its next heartbeat
        for task in list(self._tasks):
            task.cancel()
        for task in list(self._tasks):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if self._listener is not None:
            with contextlib.suppress(Exception):
                await self._listener.aclose()
            self._listener = None
        self.on = False

    # -- publish ---------------------------------------------------------------------------------------
    def publish(self, kind: str, key: str, payload: dict, source: str, source_at: str | None = None, *,
                feed: bool = False) -> None:
        """Hand one event out (from any thread). A no-op while off. ``feed`` (#1221, quotes only): the event
        exists because a stream's own subscription asked for it (a KIS trade, an off-hours estimate) - not because
        a screen read the ticker; only feed events reach the streams that do not see reads."""
        if not self.on or self._loop is None or kind not in KINDS:
            return
        now = datetime.now(UTC)
        event = {"v": VERSION, "kind": kind, "key": str(key),
                 "event_id": uuid.uuid4().hex,
                 "source": source, "source_at": source_at,
                 "observed_at": now.isoformat(timespec="milliseconds"), "payload": payload}
        if feed and kind == "quote":
            event[FEED] = True
        if _on_loop(self._loop):
            self._admit(event)
        else:
            with contextlib.suppress(RuntimeError):     # the loop is closing
                self._loop.call_soon_threadsafe(self._admit, event)

    def deliver_private(self, kind: str, key: str, payload: dict, source: str, source_at: str | None = None) -> None:
        """#1262 one event for the streams that see reads (the owner's) in this process only - from any thread.
        The account paths' quotes (desk.account_quotes): nothing of it stays here (no latest value to replay, no
        count, no lag sample, no quote gate) and nothing goes over Redis, so neither another account's stream, the
        process's diagnostics nor the shared Redis learns which tickers the owner holds."""
        if not self.on or self._loop is None or kind != "quote":
            return
        event = {"v": VERSION, "kind": kind, "key": str(key), "event_id": uuid.uuid4().hex,
                 "source": source, "source_at": source_at,
                 "observed_at": datetime.now(UTC).isoformat(timespec="milliseconds"), "payload": payload}

        def hand() -> None:
            at = self._clock()
            for sub in list(self._subs):
                if sub.reads and sub.wants(event):
                    sub.offer(event, at)
                    sub.private_at[_slot(event)] = at

        if _on_loop(self._loop):
            hand()
        else:
            with contextlib.suppress(RuntimeError):     # the loop is closing
                self._loop.call_soon_threadsafe(hand)

    def _admit(self, event: dict, relay: bool = True) -> None:
        if event["kind"] != "quote":
            self._emit(event, relay)
            return
        if not relay and event.get("source") == ESTIMATE_SOURCE and not _current_estimate(
                event, self._wall(), ESTIMATE_REPLAY_SEC):
            self._counts["dropped"] += 1
            return
        self._gate("all", event, relay)
        if event.get(FEED) is True:
            # #1221 the non-reading streams' own gate: a screen's read in the same second never swallows a trade
            # (nor delays it), so how often a feed event comes does not tell who else reads that ticker. Relayed
            # by the "all" gate only (a receiving process passes it through both gates again): a read in the same
            # second can take a trade's place there, so a process with both reads and feed events of one slot must
            # not be the one relaying them to streams elsewhere - today the KIS feed runs in the api, the one
            # process with streams, and the collector's estimate slots hold estimates only
            self._gate("feed", event, False)

    def _gate(self, lane: str, event: dict, relay: bool) -> None:
        """One ticker's quote at most once a QUOTE_GAP_SEC per lane, the newest wins."""
        key, now = _slot(event), self._clock()
        newest = (self._latest.get(("quote", key)) or {}).get("observed_at") if lane == "all" else \
            self._feed_latest.get(key)
        if newest is not None and event["observed_at"] < newest:
            return
        pending = self._quote_pending[lane].get(key)
        if pending is not None:
            if event["observed_at"] >= pending[0]["observed_at"]:
                self._quote_pending[lane][key] = event, relay
            return
        wait = QUOTE_GAP_SEC - (now - self._quote_sent[lane].get(key, -math.inf))
        if wait <= 0:
            self._quote_sent[lane][key] = now
            self._emit(event, relay, lane)
            return
        self._quote_pending[lane][key] = event, relay
        self._loop.call_later(wait, self._flush_quote, key, lane)

    def _flush_quote(self, key: str, lane: str = "all") -> None:
        pending = self._quote_pending[lane].pop(key, None)
        if pending is not None and self.on:
            event, relay = pending
            if event.get("source") == ESTIMATE_SOURCE and not _current_estimate(event, self._wall(), ESTIMATE_REPLAY_SEC):
                if lane == "all":                 # one estimate, counted once
                    self._counts["dropped"] += 1
                return
            self._quote_sent[lane][key] = self._clock()
            self._emit(event, relay, lane)

    def _emit(self, event: dict, relay: bool, lane: str = "all") -> None:
        if lane == "feed":
            slot = _slot(event)
            self._feed_latest.pop(slot, None)               # to the end: the first one is the longest quiet
            self._feed_latest[slot] = event["observed_at"]
            if len(self._feed_latest) > 2000:              # never unbounded: drop the longest quiet slot
                del self._feed_latest[next(iter(self._feed_latest))]
            at = self._clock()
            for sub in list(self._subs):
                if not sub.reads:
                    self._offer(sub, event, at)
            return
        self._deliver(event)
        if relay and self.mode == "redis":
            self._spawn(self._publish_remote(event))

    def _offer(self, sub: Subscription, event: dict, at: float) -> None:
        before = sub.overflowed
        sub.offer(event, at)
        if sub.overflowed and not before:
            self._counts["overflows"] += 1

    def _deliver(self, event: dict) -> None:
        kind = event["kind"]
        self._counts[kind] += 1
        self._last_at[kind] = self._clock()
        if kind != "alert":
            self._latest[(kind, _slot(event) if kind == "quote" else event["key"])] = event
            if len(self._latest) > 2000:                  # never unbounded: drop the oldest quote
                oldest = next((k for k in self._latest if k[0] == "quote"), None)
                if oldest is not None:
                    del self._latest[oldest]
        with contextlib.suppress(ValueError, TypeError):
            observed = datetime.fromisoformat(event["observed_at"]).timestamp()
            self._lag[kind].append(max(0.0, time.time() - observed))
            # #690 how old the source's own stamp was when the desk saw it (only sources that stamp it; #999 not an
            # estimate's - the age of the Binance mark it used is not a quote source's delay)
            if event.get("source_at") and event.get("source") != ESTIMATE_SOURCE:
                source = datetime.fromisoformat(event["source_at"])
                source = source if source.tzinfo else source.replace(tzinfo=UTC)
                self._source_lag[kind].append(max(0.0, observed - source.timestamp()))
        at = self._clock()
        for sub in list(self._subs):
            if kind != "quote" or sub.reads:      # a non-reading stream's quotes come through the feed gate
                self._offer(sub, event, at)

    # -- Redis -----------------------------------------------------------------------------------------
    async def _publish_remote(self, event: dict) -> None:
        client = shared_cache.publisher()
        if client is None:
            return
        try:
            message = shared_cache.seal({**event, "origin": self._origin})
            await asyncio.wait_for(client.publish(shared_cache.channel("market"), message),
                                   shared_cache.TIMEOUT_SEC * 4)
            self._counts["published_remote"] += 1
        except Exception as exc:  # noqa: BLE001 - this process's own streams are served regardless
            self._counts["publish_errors"] += 1
            if not self._warned:
                self._warned = True
                log.warning("market stream publish failed (%s) - local streams only until it works", type(exc).__name__)

    async def _listen(self) -> None:
        """The api's subscription, kept up for the life of the process (reconnect with backoff)."""
        pause = 1.0
        while True:
            pubsub = None
            try:
                pubsub = self._listener.pubsub(ignore_subscribe_messages=True)
                await pubsub.subscribe(shared_cache.channel("market"))
                if self._bus_down:
                    log.info("market stream subscription back")
                self._bus_down, pause = False, 1.0
                pinged = self._clock()
                while True:
                    message = await pubsub.get_message(timeout=LISTEN_POLL_SEC)
                    if message is not None:
                        self._receive(message.get("data"))
                    elif self._clock() - pinged >= HEARTBEAT_SEC:
                        pinged = self._clock()
                        await asyncio.wait_for(pubsub.ping(), 5)   # a dead socket fails here, not silently
                    else:
                        await asyncio.sleep(0)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if not self._bus_down:
                    log.warning("market stream subscription lost (%s) - pages poll until it is back", type(exc).__name__)
                self._bus_down = True
                self._counts["reconnects"] += 1
            finally:
                if pubsub is not None:
                    with contextlib.suppress(Exception):
                        await pubsub.aclose()
            await asyncio.sleep(pause)
            pause = min(pause * 2, RECONNECT_MAX_SEC)

    def _receive(self, raw) -> None:
        event = shared_cache.unseal(raw) if isinstance(raw, str) else None
        if (event is None or event.get("v") != VERSION or event.get("kind") not in KINDS
                or not isinstance(event.get("key"), str) or not isinstance(event.get("payload"), dict)
                or not isinstance(event.get("observed_at"), str)
                or event.get(FEED, True) is not True or (FEED in event and event["kind"] != "quote")):
            self._counts["dropped"] += 1
            return
        if event.pop("origin", None) == self._origin:      # our own, already delivered
            return
        self._counts["received_remote"] += 1
        self._admit(event, relay=False)

    # -- streams ---------------------------------------------------------------------------------------
    def subscribe(self, channels: tuple[str, ...], tickers: frozenset[str], owner: bool, *,
                  reads: bool = False) -> Subscription:
        sub = Subscription(channels, tickers, owner, reads=reads)
        self._subs.add(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        self._subs.discard(sub)

    def snapshot(self, sub: Subscription) -> list[dict]:
        """The latest event of every key the stream asked for (alerts are not replayed: REST timeline; #999 an
        estimate only within ESTIMATE_REPLAY_SEC and before the next regular session boundary; #1012 a live quote
        only within QUOTE_REPLAY_SEC; #1221 no quote to a stream that does not see reads - every quote kept here
        came before it opened - and a flow key outside FLOW_ALWAYS only within FLOW_REPLAY_SEC)."""
        now = self._wall()
        oldest = (datetime.now(UTC) - timedelta(seconds=ESTIMATE_REPLAY_SEC)).isoformat(timespec="milliseconds")
        # observed_at is a UTC ISO string: compare in the same form
        oldest_quote = (now.astimezone(UTC) - timedelta(seconds=QUOTE_REPLAY_SEC)).isoformat(timespec="milliseconds")
        oldest_flow = (now.astimezone(UTC) - timedelta(seconds=FLOW_REPLAY_SEC)).isoformat(timespec="milliseconds")
        latest = list(self._latest.items())

        def replayed(kind: str, key: str, event: dict) -> bool:
            if kind == "alert" or (kind == "quote" and not sub.reads) or not sub.wants(event):
                return False
            if kind == "flow" and key.rpartition(":")[2] not in FLOW_ALWAYS:
                return event["observed_at"] >= oldest_flow
            if kind == "quote" and not key.endswith(ESTIMATE_SLOT):
                return event["observed_at"] >= oldest_quote
            if not key.endswith(ESTIMATE_SLOT):
                return True
            # an estimate older than the ticker's live quote is over (the market opened): a page must not put it
            # on a live row - nor one kept past the shared estimate's life
            live = self._latest.get(("quote", event["key"]))
            return (event["observed_at"] >= oldest and (live is None or live["observed_at"] <= event["observed_at"])
                    and _current_estimate(event, now, ESTIMATE_REPLAY_SEC))

        return [e for (kind, key), e in latest if replayed(kind, key, e)]

    def degraded(self, sub: Subscription | None = None) -> tuple[list[str], str | None]:
        """The channels a page should poll again, and why (``bus_down`` before ``stale``)."""
        out, reason = [], None
        if self._remote_required and self._bus_down:
            out, reason = list(REMOTE_KINDS), "bus_down"
        now = self._clock()
        wall_now = self._wall()

        sent = self._quote_sent["all"]

        def last_sent(slot: str) -> tuple[float, dict | None]:
            # #1221 a stream that does not see reads goes by what it got itself: the bus's gate moves with the
            # quotes screens read, and a ticker fresh there would tell it that someone else reads that ticker
            if sub is not None and not sub.reads:
                return sub.seen.get(slot, (-math.inf, None))
            # #1262 a reading stream also goes by the account paths' quotes handed to it alone
            own = sub.private_at.get(slot, -math.inf) if sub is not None else -math.inf
            return max(sent.get(slot, -math.inf), own), self._latest.get(("quote", slot))

        def quote_stale(ticker: str) -> bool:
            if now - last_sent(ticker)[0] <= QUOTE_STALE_SEC:
                return False
            at, last = last_sent(ticker + ESTIMATE_SLOT)
            return (last is None or now - at > QUOTE_STALE_SEC
                    or not _current_estimate(last, wall_now, QUOTE_STALE_SEC))

        # a ticker's live quote or (#999) its estimate keeps it fresh: off hours the estimate is what moves
        if sub is not None and "quote" in sub.channels and any(quote_stale(ticker) for ticker in sub.tickers):
            out.append("quote")
            reason = reason or "stale"
        for kind, live in self._expect.items():
            if kind in out:
                continue
            try:
                expected = live()
            except Exception:  # noqa: BLE001 - a clock helper failing is "not expected"
                expected = False
            if expected and now - self._last_at.get(kind, self._started) > STALE_SEC:
                out.append(kind)
                reason = reason or "stale"
        return sorted(out), reason

    def stats(self) -> dict:
        """For /api/status: counts and, per kind, p50 · p95 in seconds of the last LAG_KEEP events' delivery lag
        (``lag_sec``: observed -> handed to this process's streams) and source lag (``source_lag_sec``:
        the source's stamp -> observed, only events whose source stamps one)."""
        degraded, reason = self.degraded() if self.on else ([], None)
        return {"on": self.on, "mode": self.mode, "subscribed": self.subscribe_remote and not self._bus_down,
                "streams": len(self._subs), "degraded": degraded, "reason": reason,
                "lag_sec": _summary(self._lag), "source_lag_sec": _summary(self._source_lag), **self._counts}

    def _spawn(self, coro) -> None:
        task = self._loop.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


def _on_loop(loop: asyncio.AbstractEventLoop) -> bool:
    try:
        return asyncio.get_running_loop() is loop
    except RuntimeError:
        return False


def _summary(lags: dict[str, deque]) -> dict:
    out = {}
    for kind, values in lags.items():
        if values:
            ordered = sorted(values)
            out[kind] = {"n": len(ordered), "p50": round(_pct(ordered, 0.5), 3), "p95": round(_pct(ordered, 0.95), 3)}
    return out


def _pct(ordered: list[float], q: float) -> float:
    return ordered[min(len(ordered) - 1, max(0, math.ceil(q * len(ordered)) - 1))]


BUS = Bus()


def publish(kind: str, key: str, payload: dict, source: str, source_at: str | None = None, *,
            feed: bool = False) -> None:
    """The process's bus (desk.market_bus.BUS); a no-op until the app configures it."""
    BUS.publish(kind, key, payload, source, source_at, feed=feed)


def deliver_private(kind: str, key: str, payload: dict, source: str, source_at: str | None = None) -> None:
    """#1262 Bus.deliver_private on the process's bus; a no-op until the app configures it."""
    BUS.deliver_private(kind, key, payload, source, source_at)
