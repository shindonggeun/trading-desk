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
  other way round) and a reconnecting stream gets the latest of both.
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

from . import market_calendar, shared_cache
from .live import calendar_market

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
# Replayed estimates live no longer than the shared estimate (desk.estimate.SHARED_KEEP_SEC).
ESTIMATE_REPLAY_SEC = 27.0


def _slot(event: dict) -> str:
    """A quote event's limit and latest-value slot: the ticker, or (#999) the ticker's estimate."""
    return event["key"] + ESTIMATE_SLOT if event.get("source") == ESTIMATE_SOURCE else event["key"]


def _current_estimate(event: dict, now: datetime, max_age: float) -> bool:
    """A retained estimate must still belong to the same side of the exchange session boundaries."""
    try:
        # Relay time can be later than calculation time. A legacy event has only observation time.
        calculated = datetime.fromisoformat(event["payload"].get("fetched_at", event["observed_at"]))
    except (TypeError, ValueError):
        return False
    if calculated.tzinfo is None or not now - timedelta(seconds=max_age) <= calculated <= now:
        return False
    market = calendar_market(event["key"])
    if market is None:
        return True
    market = market.lower()
    days = {market_calendar.local_today(market, at) for at in (calculated, now)}
    return not any(
        calculated < boundary <= now
        for day in days if market_calendar.is_open(market, day)
        for boundary in market_calendar.session_bounds(market, day)
    )


def _observation_time(value: object) -> float | None:
    if isinstance(value, str):
        with contextlib.suppress(ValueError):
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo is not None:
                return stamp.timestamp()
    return None


class Subscription:
    """One open stream: what it asked for and its queue (filled on the loop thread)."""

    def __init__(self, channels: tuple[str, ...], tickers: frozenset[str], owner: bool, *,
                 replay_quotes: bool = True) -> None:
        self.channels, self.tickers, self.owner = frozenset(channels), tickers, owner
        self.quote_after = None if replay_quotes else datetime.now(UTC).timestamp()
        self.quote_sent: dict[str, tuple[float, dict]] = {}
        self.queue: asyncio.Queue = asyncio.Queue(QUEUE_MAX)
        self.overflowed = False

    def wants(self, event: dict) -> bool:
        kind = event["kind"]
        if kind not in self.channels:
            return False
        if kind == "quote":
            return event["key"] in self.tickers
        if kind == "alert" and event["key"] in OWNER_ONLY:
            return self.owner
        return True

    def offer(self, event: dict, delivered_at: float, quote_at: float | None) -> None:
        if self.overflowed or not self.wants(event):
            return
        live_quote_only = self.quote_after is not None and event["kind"] == "quote"
        if live_quote_only and (quote_at is None or quote_at <= self.quote_after):
            return     # A provider read, a coalesced quote or a delayed relay can predate this subscription.
        try:
            self.queue.put_nowait(event)
        except asyncio.QueueFull:
            self.overflowed = True
        else:
            if live_quote_only:
                self.quote_sent[_slot(event)] = (delivered_at, event)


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
        self._quote_sent: dict[str, float] = {}
        self._quote_pending: dict[str, tuple[dict, bool]] = {}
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
    def publish(self, kind: str, key: str, payload: dict, source: str, source_at: str | None = None) -> None:
        """Hand one event out (from any thread). A no-op while off."""
        if not self.on or self._loop is None or kind not in KINDS:
            return
        now = datetime.now(UTC)
        event = {"v": VERSION, "kind": kind, "key": str(key),
                 "event_id": uuid.uuid4().hex,
                 "source": source, "source_at": source_at,
                 "observed_at": now.isoformat(timespec="milliseconds"), "payload": payload}
        if _on_loop(self._loop):
            self._admit(event)
        else:
            with contextlib.suppress(RuntimeError):     # the loop is closing
                self._loop.call_soon_threadsafe(self._admit, event)

    def _admit(self, event: dict, relay: bool = True) -> None:
        if event["kind"] != "quote":
            self._emit(event, relay)
            return
        if not relay and event.get("source") == ESTIMATE_SOURCE and not _current_estimate(
                event, self._wall(), ESTIMATE_REPLAY_SEC):
            self._counts["dropped"] += 1
            return
        key, now = _slot(event), self._clock()
        latest = self._latest.get(("quote", key))
        if latest is not None and event["observed_at"] < latest["observed_at"]:
            return
        pending = self._quote_pending.get(key)
        if pending is not None:
            if event["observed_at"] >= pending[0]["observed_at"]:
                self._quote_pending[key] = event, relay
            return
        wait = QUOTE_GAP_SEC - (now - self._quote_sent.get(key, -math.inf))
        if wait <= 0:
            self._quote_sent[key] = now
            self._emit(event, relay)
            return
        self._quote_pending[key] = event, relay
        self._loop.call_later(wait, self._flush_quote, key)

    def _flush_quote(self, key: str) -> None:
        pending = self._quote_pending.pop(key, None)
        if pending is not None and self.on:
            event, relay = pending
            if event.get("source") == ESTIMATE_SOURCE and not _current_estimate(event, self._wall(), ESTIMATE_REPLAY_SEC):
                self._counts["dropped"] += 1
                return
            self._quote_sent[key] = self._clock()
            self._emit(event, relay)

    def _emit(self, event: dict, relay: bool) -> None:
        self._deliver(event)
        if relay and self.mode == "redis":
            self._spawn(self._publish_remote(event))

    def _deliver(self, event: dict) -> None:
        kind = event["kind"]
        self._counts[kind] += 1
        delivered_at = self._clock()
        self._last_at[kind] = delivered_at
        if kind != "alert":
            self._latest[(kind, _slot(event) if kind == "quote" else event["key"])] = event
            if len(self._latest) > 2000:                  # never unbounded: drop the oldest quote
                oldest = next((k for k in self._latest if k[0] == "quote"), None)
                if oldest is not None:
                    del self._latest[oldest]
        observed = _observation_time(event["observed_at"])
        if observed is not None:
            self._lag[kind].append(max(0.0, time.time() - observed))
            # #690 how old the source's own stamp was when the desk saw it (only sources that stamp it; #999 not an
            # estimate's - the age of the Binance mark it used is not a quote source's delay)
            with contextlib.suppress(ValueError, TypeError):
                if event.get("source_at") and event.get("source") != ESTIMATE_SOURCE:
                    source = datetime.fromisoformat(event["source_at"])
                    source = source if source.tzinfo else source.replace(tzinfo=UTC)
                    self._source_lag[kind].append(max(0.0, observed - source.timestamp()))
        quote_at = None
        if kind == "quote":
            # Provider reads can wait on shared-cache writes before this event is published.
            fetched = _observation_time(event["payload"].get("fetched_at"))
            quote_at = min(observed, fetched) if observed is not None and fetched is not None else None
        for sub in list(self._subs):
            before = sub.overflowed
            sub.offer(event, delivered_at, quote_at)
            if sub.overflowed and not before:
                self._counts["overflows"] += 1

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
                or not isinstance(event.get("observed_at"), str)):
            self._counts["dropped"] += 1
            return
        if event.pop("origin", None) == self._origin:      # our own, already delivered
            return
        self._counts["received_remote"] += 1
        self._admit(event, relay=False)

    # -- streams ---------------------------------------------------------------------------------------
    def subscribe(self, channels: tuple[str, ...], tickers: frozenset[str], owner: bool, *,
                  replay_quotes: bool = True) -> Subscription:
        sub = Subscription(channels, tickers, owner, replay_quotes=replay_quotes)
        self._subs.add(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        self._subs.discard(sub)

    def snapshot(self, sub: Subscription) -> list[dict]:
        """The latest event of every key the stream asked for (alerts are not replayed: REST timeline; #999 an
        estimate only within ESTIMATE_REPLAY_SEC and before the next regular session boundary)."""
        now = self._wall()
        oldest = (datetime.now(UTC) - timedelta(seconds=ESTIMATE_REPLAY_SEC)).isoformat(timespec="milliseconds")
        latest = list(self._latest.items())

        def replayed(kind: str, key: str, event: dict) -> bool:
            if kind == "alert" or not sub.wants(event):
                return False
            if kind == "quote" and sub.quote_after is not None:
                return False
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
        if sub is not None and "quote" in sub.channels and self._quotes_stale(sub, now):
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

    def _quotes_stale(self, sub: Subscription, now: float) -> bool:
        wall_now = self._wall()

        def quote_stale(ticker: str) -> bool:
            slot = ticker + ESTIMATE_SLOT
            if sub.quote_after is None:
                live_at = self._quote_sent.get(ticker, -math.inf)
                estimate_at = self._quote_sent.get(slot, -math.inf)
                estimate = self._latest.get(("quote", slot))
            else:
                live_at, _ = sub.quote_sent.get(ticker, (-math.inf, None))
                estimate_at, estimate = sub.quote_sent.get(slot, (-math.inf, None))

            if now - live_at <= QUOTE_STALE_SEC:
                return False
            return (estimate is None or now - estimate_at > QUOTE_STALE_SEC
                    or not _current_estimate(estimate, wall_now, QUOTE_STALE_SEC))

        return any(quote_stale(ticker) for ticker in sub.tickers)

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


def publish(kind: str, key: str, payload: dict, source: str, source_at: str | None = None) -> None:
    """The process's bus (desk.market_bus.BUS); a no-op until the app configures it."""
    BUS.publish(kind, key, payload, source, source_at)
