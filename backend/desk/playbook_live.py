"""Live playbooks (#128): desk.playbook recomputed on the bars and the quote now.

The analysis' checklist is a snapshot: a scalp's "in the zone / rejection bar / reclaim" is stale
within minutes. This recomputes it on demand from the same cached bars the levels use
(desk.sr.frame_bars, desk.prices) and remembers when each side's state last changed. Results are
cached per horizon (the levels' TTL) so several pages on one ticker cost one computation.

``state_since`` is when this process first saw the side in its state (at most a TTL late; reset
by a restart): an observation time, not an exchange timestamp. Tracking an analysis, ``invalid``
sticks - a stop once crossed does not come back as a fresh entry. The time stop is not tracked
here (the scoring in desk.outcome judges it on the bars).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from datetime import UTC, datetime

from . import (
    calibration,
    horizons,
    playbook,
    risk_regime,
    session_progress,
    setup_filter,
    summary,
    trigger,
    value_swing,
    view,
)
from .sr import frame_bars, support_resistance

log = logging.getLogger(__name__)

TIMEOUT_SEC = 25.0           # the whole computation, not each step
RISK_TIMEOUT_SEC = 6.0       # the market's selling score (#146), inside the whole
FAIL_TTL_SEC = 10.0         # a failure is remembered briefly so a poll does not pile up retries
# #858 a page (``stale_ok``) takes a value up to this many TTLs past its TTL at once and a background task computes
# the next one: the today strip's cards came back after the swing TTL (300 s) to a cold computation of 12 tickers
# four at a time (2.1 s in production on a dashboard's first look). The swing frame: 15 minutes old at most.
STALE_TTLS = 2.0
_CACHE: OrderedDict[tuple, tuple[float, dict | Exception]] = OrderedDict()
_SINCE: OrderedDict[tuple, tuple[str, str]] = OrderedDict()   # cache key plus side -> (state, since)
_LOCKS: dict[tuple, asyncio.Lock] = {}
_REFRESHING: dict[tuple, asyncio.Task] = {}   # the background computations a stale answer started, one a key
_clock = time.monotonic                        # the cache's clock when the caller passes none (tests move it)


def today(primary: list[dict], h: horizons.Horizon) -> dict | None:
    """The forming session from intraday bars, only when the window reaches back past its start."""
    if h.primary == "1d" or not primary:
        return None
    day = primary[-1]["at"][:10]
    first = next(i for i, b in enumerate(primary) if b["at"][:10] == day)
    if first == 0:
        return None
    session = primary[first:]
    return {"at": session[0]["at"], "open": session[0]["open"], "close": session[-1]["close"],
            "high": max(b["high"] for b in session), "low": min(b["low"] for b in session),
            "volume": sum(b.get("volume") or 0 for b in session)}


def _key(ticker: str, h: horizons.Horizon, run_id: str | None) -> tuple:
    key = (ticker, h.id, run_id)
    table = calibration.current_table()
    if table is not calibration.TABLE:
        key = (table, *key)  # A scoped playbook cannot reuse a legacy calibration result.
    # #1230 nor a guest's an owner's (desk.view): its ``live`` is the quote the owner's view read (a KIS trade)
    return view.scoped(key)


def usable(ticker: str, horizon: str | None = None, ahead: float = 0.0) -> bool:
    """#858 the prewarm: a page with ``stale_ok`` would answer this ticker's playbooks (this calibration table's)
    from the cache for ``ahead`` seconds more - a value, not a failure, within its stale window."""
    h = horizons.get(horizon)
    cached = _CACHE.get(_key(ticker, h, None))
    return (cached is not None and not isinstance(cached[1], Exception)
            and _clock() - cached[0] < h.sr_ttl_sec * (1 + STALE_TTLS) - ahead)


def held(ticker: str, horizon: str | None = None) -> bool:
    """#858 whether a page's ask (``current`` with ``stale_ok``, no run) would answer ``ticker`` from the cache now
    - a value within its stale window or a failure within FAIL_TTL_SEC - without computing (no bars read)."""
    h = horizons.get(horizon)
    cached = _CACHE.get(_key(ticker, h, None))
    if cached is None:
        return False
    age = _clock() - cached[0]
    if isinstance(cached[1], Exception):
        return age < FAIL_TTL_SEC
    return age < h.sr_ttl_sec * (1 + STALE_TTLS)


def _refresh_later(key: tuple, compute) -> None:
    """#858 one background ``compute()`` a key at a time (in the caller's context: its calibration table). Its
    failure is cached as any other and only logged here - the next page asking sees it."""
    running = _REFRESHING.get(key)
    if running is not None and not running.done():
        return

    async def refresh() -> None:
        try:
            await compute()
        except Exception as exc:  # noqa: BLE001 - kept in _CACHE by current(); a page asks again
            log.info("background playbooks %s failed: %s", key[-3], type(exc).__name__)
        finally:
            if _REFRESHING.get(key) is task:
                del _REFRESHING[key]

    task = asyncio.ensure_future(refresh())
    _REFRESHING[key] = task


def _trim(d: OrderedDict, limit: int) -> None:
    while len(d) > limit:
        d.popitem(last=False)          # the oldest first


async def _compute(prices, ticker: str, h: horizons.Horizon, run_pb: dict | None,
                   risk=None) -> tuple[dict, dict | None]:
    async def quote_now() -> dict | None:
        try:
            quote = await prices.quote(ticker)
            return {"price": quote.price, "source": quote.source, "fetched_at": quote.fetched_at}
        except Exception:  # noqa: BLE001 - the last close then, and the state is marked stale
            return None

    async def market_now() -> dict | None:
        if risk is None or run_pb:
            return None
        # #146: the market's selling score now (an analysis' playbooks were gated when it ran)
        # its own short limit: a slow Yahoo leaves the playbooks ungated, not the whole page a 503.
        # Fetched before the build: the direction score reads it too (#166)
        try:
            return await asyncio.wait_for(asyncio.to_thread(risk, ticker, None), RISK_TIMEOUT_SEC)
        except Exception as exc:  # noqa: BLE001 - incl. timeout; the playbooks ungated, not none
            log.warning("risk regime for %s failed: %s", ticker, exc)
            return None

    # #536: the quote, the horizon's bars and the market's score do not wait for each other. The bars land
    # in desk.prices' cache, which the levels then read (the same requests, desk.sr.frame_bars); a failure
    # there is left to the levels to raise, as before.
    market_task = asyncio.ensure_future(market_now())
    try:
        live, _bars = await asyncio.gather(quote_now(), frame_bars(prices, ticker, None, h), return_exceptions=True)
        live = live if isinstance(live, dict) else None
        sr = await support_resistance(prices, ticker, price=live["price"] if live else None, horizon=h.id)
        frame = horizons.get(None) if sr.get("fallback") else h
        primary, secondary, _c, _p, _s = await frame_bars(prices, ticker, None, frame)
        market = await market_task
    finally:
        market_task.cancel()                   # an error above: the score is not waited for
    daily = primary if frame.primary == "1d" else secondary
    fresh = await asyncio.to_thread(playbook.build, sr, daily, primary, frame, live=live,
                                    today=today(primary, frame), market=market)
    if fresh is None:
        raise ValueError(f"no playbooks for {ticker}: too few bars or no levels")
    fresh = risk_regime.apply(fresh, market)
    if not run_pb:
        # #167: the oversold swing buy on the bars now (an analysis keeps the long it was given)
        fresh = value_swing.apply(fresh, daily, secondary if frame.secondary == "1w" else None, frame.id, sr, market)
    # #285: the same setup filter and edge score as an analysis and the backtest
    fresh = setup_filter.apply(fresh, daily, secondary if frame.secondary == "1w" else None, market, frame.id,
                               elapsed=session_progress.elapsed(ticker, daily))   # #432: today's volume so far
    playbook.set_exits(fresh, ticker, frame)            # #239
    out = playbook.track(fresh, run_pb, primary, frame)
    await _triggers(prices, ticker, out, frame, live)
    try:
        out["summary"] = summary.build(None, out)      # #221: the card on the bars and the price now
    except Exception as exc:  # noqa: BLE001 - the playbooks stand without it
        log.warning("no live summary for %s: %s", ticker, exc)
    return out, live


async def _triggers(prices, ticker: str, out: dict, frame: horizons.Horizon, live: dict | None) -> None:
    """The lower-bar entry trigger (#149) on each side near or in its zone, as ``lower_trigger``;
    None otherwise, or when the lower bars cannot be had (the page keeps the zone state). Its own
    key: ``trigger`` is the playbook's planned entry (a breakdown short's) and stays as it is (#193)."""
    lower = trigger.LOWER.get(frame.primary)
    wanted = [s for s in ("long", "short")
              if (out.get(s) or {}).get("state") in ("near", "in_zone", "confirmed")]
    for s in ("long", "short"):
        if out.get(s) is not None:
            out[s]["lower_trigger"] = None
    atr = out["frame"].get("atr")
    if not lower or not wanted or not atr:
        return
    out["frame"] = {**out["frame"], "trigger_interval": lower}
    try:
        bars = (await prices.candles(ticker, lower, trigger.LOOKBACK[lower]))["bars"]
    except Exception:  # noqa: BLE001 - the trigger is an extra; the zone state still stands
        return
    price = live["price"] if live else None
    for s in wanted:
        # in the zone now: it was touched, perhaps before the window the lower bars cover
        touched = out[s]["state"] in ("in_zone", "confirmed")
        out[s]["lower_trigger"] = trigger.live(out[s], bars, s == "long", atr, price, touched=touched)


async def current(prices, ticker: str, horizon: str | None = None, run_id: str | None = None,
                  run_pb: dict | None = None, clock=None, risk=None, ahead: float = 0.0,
                  stale_ok: bool = False) -> dict:
    """Both playbooks now; with ``run_pb`` (an analysis' playbooks) its levels stay.

    #536 ``ahead`` (the prewarm loop): a value that would expire within that many seconds is computed again
    now. A page (``ahead`` 0) reads a fresh value without the lock, so it never waits for that refresh.
    #858 ``stale_ok`` (a page's poll): a value up to ``STALE_TTLS`` TTLs past its TTL comes back at once and one
    background task computes the next. A failure is never served stale; entries and alerts leave it off."""
    clock = clock or _clock
    h = horizons.get(horizon)
    key = _key(ticker, h, run_id)
    cached = _CACHE.get(key)
    if cached and ahead <= 0:
        at, value = cached
        if isinstance(value, Exception) and clock() - at < FAIL_TTL_SEC:
            raise value
        if not isinstance(value, Exception) and clock() - at < h.sr_ttl_sec:
            return value
        if stale_ok and not isinstance(value, Exception) and clock() - at < h.sr_ttl_sec * (1 + STALE_TTLS):
            # without stale_ok the refresh takes the lock and computes only if no one has meanwhile
            _refresh_later(key, lambda: current(prices, ticker, horizon, run_id, run_pb, clock, risk))
            return value
    if len(_LOCKS) > 512:              # forget locks of keys no longer cached
        for stale in [k for k in _LOCKS if k not in _CACHE and not _LOCKS[k].locked()]:
            del _LOCKS[stale]
    lock = _LOCKS.setdefault(key, asyncio.Lock())
    async with lock:                   # two pages on one ticker wait for one computation
        cached = _CACHE.get(key)
        if cached:
            at, value = cached
            if isinstance(value, Exception) and clock() - at < FAIL_TTL_SEC:
                raise value
            if not isinstance(value, Exception) and clock() - at < h.sr_ttl_sec - ahead:
                return value
        try:
            out, live = await asyncio.wait_for(_compute(prices, ticker, h, run_pb, risk), TIMEOUT_SEC)
        except Exception as exc:
            _CACHE[key] = (clock(), exc)
            _trim(_CACHE, 256)
            raise
        now = datetime.now(UTC).isoformat(timespec="seconds")
        for side in ("long", "short"):
            k = (*key, side)
            state = out[side].get("state")
            previous = _SINCE.get(k)
            if run_id and previous and previous[0] == "invalid":
                state = out[side]["state"] = "invalid"          # a crossed stop stays crossed
            if state is not None and live is not None and (previous is None or previous[0] != state):
                _SINCE[k] = (state, now)               # a fallback price never records a transition
                _SINCE.move_to_end(k)
            out[side]["state_since"] = _SINCE[k][1] if state is not None and k in _SINCE else None
            out[side]["stale"] = live is None
        out.update(ticker=ticker, horizon=h.id, run=run_id, as_of=now, live=live,
                   levels_from="run" if run_pb else "fresh")
        _trim(_SINCE, 1024)
        _CACHE[key] = (clock(), out)
        _CACHE.move_to_end(key)
        _trim(_CACHE, 256)
        return out
