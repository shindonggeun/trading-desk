"""Offline coverage of the #929 watch's supply path for the additional markets."""

import asyncio
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from desk import line_signals
from desk import line_watch_bars as bars

DAY = "2026-11-20"
VENUES = [
    pytest.param("^KS11", "KRX", "00:00", "+09:00", 20, id="kospi"),
    pytest.param("005930.KS", "KRX", "00:00", "+09:00", 20, id="samsung"),
    pytest.param("000660.KS", "KRX", "00:00", "+09:00", 20, id="sk-hynix"),
    pytest.param("SOXL", "US", "14:30", "-05:00", 15, id="soxl"),
    pytest.param("KORU", "US", "14:30", "-05:00", 15, id="koru"),
]
# Source request, source minute width, and offset of the final regular-session bucket.
FRAMES = [
    ("5m", "5m", 400, 5, 385),
    ("10m", "5m", 800, 5, 380),
    ("15m", "15m", 400, 15, 375),
    ("30m", "30m", 400, 30, 360),
    ("60m", "60m", 500, 60, 360),
    ("120m", "60m", 820, 60, 360),
    ("240m", "60m", 1220, 60, 240),
    ("1d", "1d", 300, None, None),
    ("1w", "1d", 1250, None, None),
]


@pytest.fixture(autouse=True)
def _only_the_rules(monkeypatch):
    # #1284 NQ=F watched on its own: test_line_signals · test_line_watch_holdings (no holdings_source here)
    monkeypatch.setattr(line_signals, "auto_tickers", lambda cfg: [])


def _stamp(day, time):
    return datetime.fromisoformat(f"{day}T{time}:00+00:00")


def _row(at, index):
    return {"at": at.isoformat(), "open": 100 + index, "high": 101 + index,
            "low": 99 + index, "close": 100.5 + index, "volume": 1}


def _result(rows, at):
    return {"bars": rows, "source": "yahoo", "fetched_at": at.isoformat()}


def _watch(ticker, frame, clock):
    settings = {"enabled": True, "rules": [{"enabled": True, "ticker": ticker, "timeframes": [frame],
                                           "events": {"touch": True}, "side": "resistance"}]}
    watch = line_signals.LineWatch(None, clock=clock)
    watch.settings = Mock(return_value=settings)
    watch._scan_confirmed = Mock(return_value=[])
    return watch


@pytest.mark.parametrize("ticker,market,opening,local_offset,lag", VENUES)
@pytest.mark.parametrize("frame,source,count,step,start_offset", FRAMES, ids=[item[0] for item in FRAMES])
def test_additional_symbols_supply_the_exact_closed_bucket(ticker, market, opening, local_offset, lag,
                                                          frame, source, count, step, start_offset):
    opened = _stamp(DAY, opening)
    closed = opened + timedelta(minutes=390)
    now = closed + timedelta(minutes=lag, seconds=25)
    watch = _watch(ticker, frame, lambda: now)
    if step is not None:
        offsets = range(0, 390, step)
        rows = [_row(opened + timedelta(minutes=offset), i) for i, offset in enumerate(offsets)]
        first, last = start_offset // step, len(rows) - 1
        expected_at = opened + timedelta(minutes=start_offset)
        rows.append(_row(closed, 900))  # outside the regular session
    else:
        days = (9, 10, 11, 12, 13, 16, 17, 18, 19, 20)
        rows = [_row(datetime.fromisoformat(f"2026-11-{day:02}T00:00:00{local_offset}"), i)
                for i, day in enumerate(days)]
        last = len(rows) - 1
        first = last if frame == "1d" else 5
        expected_at = datetime.fromisoformat(rows[-1]["at"]) if frame == "1d" else _stamp("2026-11-16", opening)
    feed = SimpleNamespace(candles=AsyncMock(return_value=_result(rows, now)))

    assert asyncio.run(line_signals.run_pass(watch, feed, None)) == 0
    feed.candles.assert_awaited_once_with(ticker, source, count)
    watch._scan_confirmed.assert_called_once()
    symbol, timeframe, _, sample, ended, _ = watch._scan_confirmed.call_args.args
    assert (symbol, timeframe, ended) == (ticker, frame, closed)
    assert (sample.reason, sample.source, sample.fetched_at, sample.lag_minutes) == (None, "yahoo", now, lag)
    assert len(sample.bars) >= 2
    actual = sample.bars[-1]
    assert datetime.fromisoformat(actual["at"]) == expected_at
    assert {key: actual[key] for key in ("open", "high", "low", "close", "volume")} == {
        "open": 100 + first, "high": 101 + last, "low": 99 + first, "close": 100.5 + last,
        "volume": last - first + 1,
    }
    assert line_signals.allowed_support(ticker)[ticker]["market"] == market


def test_koru_half_day_needs_the_last_short_hour_before_the_four_hour_bar_is_ready():
    # Thanksgiving is closed. Friday's 09:30–13:00 ET session is one shortened four-hour bucket.
    wed = _stamp("2026-11-25", "18:30")
    fri = _stamp("2026-11-27", "14:30")
    closed = _stamp("2026-11-27", "18:00")
    due = closed + timedelta(minutes=15, seconds=20)
    now = due - timedelta(seconds=1)
    watch = _watch("KORU", "240m", lambda: now)
    previous = [_row(wed + timedelta(hours=i), i) for i in range(3)]
    current = [_row(fri + timedelta(hours=i), i + 3) for i in range(4)]
    feed = SimpleNamespace(candles=AsyncMock())

    assert asyncio.run(line_signals.run_pass(watch, feed, None)) == 0
    feed.candles.assert_not_awaited()
    assert watch._due["KORU", "240m"] == due

    now = due
    off_session = [_row(_stamp("2026-11-26", "14:30"), 900), _row(_stamp("2026-11-27", "18:30"), 901)]
    feed.candles.return_value = _result(previous + current[:-1] + off_session, now)
    assert asyncio.run(line_signals.run_pass(watch, feed, None)) == 0
    watch._scan_confirmed.assert_not_called()
    plan = bars.plan("US", "240m", now)
    assert bars.sample("US", "240m", plan, feed.candles.return_value, now).reason == "bar_missing"

    now = watch._due["KORU", "240m"]
    too_early = closed + timedelta(minutes=15, seconds=4)
    feed.candles.return_value = _result(previous + current + off_session, too_early)
    assert asyncio.run(line_signals.run_pass(watch, feed, None)) == 0
    watch._scan_confirmed.assert_not_called()
    assert bars.sample("US", "240m", plan, feed.candles.return_value, now).reason == "source_delayed"

    now = watch._due["KORU", "240m"]
    feed.candles.return_value = _result(previous + current + off_session, now)
    assert asyncio.run(line_signals.run_pass(watch, feed, None)) == 0
    watch._scan_confirmed.assert_called_once()
    sample, ended = watch._scan_confirmed.call_args.args[3:5]
    assert ended == closed
    assert [(r["at"], r["volume"], r["close"]) for r in sample.bars] == [
        (wed.isoformat(), 3, 102.5), (fri.isoformat(), 4, 106.5),
    ]


def _half_hours(opened, count, first=0):
    return [_row(opened + timedelta(minutes=30 * i), first + i) for i in range(count)]


def test_thirty_minutes_follow_each_session_grid():
    """#1429 30m buckets run from each session's open to its close: KRX 09:00-15:30 KST, a US half day to 13:00 ET;
    a CME session the app cannot verify (Thanksgiving) is not read."""
    krx = bars._windows(bars._session("KRX", date(2026, 11, 20)), "30m")
    assert (len(krx), krx[0].start, krx[-1].end) == (13, _stamp(DAY, "00:00"), _stamp(DAY, "06:30"))
    half_day = bars._windows(bars._session("US", date(2026, 11, 27)), "30m")
    assert (len(half_day), half_day[0].start, half_day[-1].end) == (7, _stamp("2026-11-27", "14:30"),
                                                                    _stamp("2026-11-27", "18:00"))

    closed = _stamp("2026-11-27", "18:00")
    now = closed + timedelta(minutes=15, seconds=20)
    watch = _watch("KORU", "30m", lambda: now)
    after_hours = _row(closed, 900)                     # 13:00 ET on: not the session's
    feed = SimpleNamespace(candles=AsyncMock(return_value=_result([*_half_hours(_stamp("2026-11-27", "14:30"), 7),
                                                                    after_hours], now)))
    assert asyncio.run(line_signals.run_pass(watch, feed, None)) == 0
    feed.candles.assert_awaited_once_with("KORU", "30m", 400)
    symbol, timeframe, _, sample, ended, _ = watch._scan_confirmed.call_args.args
    assert (symbol, timeframe, ended) == ("KORU", "30m", closed)
    assert sample.bars[-1] == _row(_stamp("2026-11-27", "17:30"), 6)

    thanksgiving = _stamp("2026-11-26", "15:00")        # 10:00 ET
    assert bars.plan("CME", "30m", thanksgiving).reason == "session_unverified"
    watch = _watch("NQ=F", "30m", lambda: thanksgiving)
    feed = SimpleNamespace(candles=AsyncMock())
    assert asyncio.run(line_signals.run_pass(watch, feed, None)) == 0
    feed.candles.assert_not_awaited()
    watch._scan_confirmed.assert_not_called()


def test_thirty_minutes_never_stand_in_for_a_missing_late_or_old_bar():
    """#1429 the exact due 30m bar or nothing: not with it (or the one before) missing, not from a copy fetched
    inside the source's delay, not past its freshness, not on a holiday - and a missing one is read again soon."""
    opened = _stamp(DAY, "00:00")                       # 09:00 KST
    ended = opened + timedelta(hours=3)                 # the 11:30-12:00 KST bar
    now = ended + timedelta(minutes=20, seconds=25)
    rows = _half_hours(opened, 6)
    plan = bars.plan("KRX", "30m", now)
    assert plan.expected == bars.Window(ended - timedelta(minutes=30), ended)
    assert bars.sample("KRX", "30m", plan, _result(rows, now), now).reason is None
    for missing in (rows[:-1], rows[:-2] + rows[-1:]):
        assert bars.sample("KRX", "30m", plan, _result(missing, now), now).reason == "bar_missing"
    early = now - timedelta(seconds=30)
    assert bars.sample("KRX", "30m", plan, _result(rows, early), now).reason == "source_delayed"
    late = now + timedelta(minutes=60)
    assert bars.sample("KRX", "30m", plan, _result(rows, late), late).reason == "stale_bar"
    assert bars.plan("KRX", "30m", _stamp(DAY, "06:30") + timedelta(minutes=20 + 61)).reason == "stale_bar"

    watch = _watch("005930.KS", "30m", lambda: now)
    feed = SimpleNamespace(candles=AsyncMock(return_value=_result(rows[:-1], now)))
    assert asyncio.run(line_signals.run_pass(watch, feed, None)) == 0
    feed.candles.assert_awaited_once_with("005930.KS", "30m", 400)
    watch._scan_confirmed.assert_not_called()
    assert watch._due["005930.KS", "30m"] == now + timedelta(seconds=line_signals.TICK_SEC)

    christmas = _stamp("2026-12-25", "03:00")           # KRX closed: the next read is Monday's first bar
    watch = _watch("005930.KS", "30m", lambda: christmas)
    feed = SimpleNamespace(candles=AsyncMock())
    assert asyncio.run(line_signals.run_pass(watch, feed, None)) == 0
    feed.candles.assert_not_awaited()
    assert watch._due["005930.KS", "30m"] == _stamp("2026-12-28", "00:30") + timedelta(minutes=20, seconds=20)


def test_unrecognized_market_is_listed_as_unsupported_and_does_not_read_the_feed():
    ticker = "BTC-USD"
    support = line_signals.allowed_support(ticker)[ticker]
    assert support == {"market": None, "supported": [],
                       "unsupported": {frame[0]: "unsupported_market" for frame in FRAMES}}
    watch = _watch(ticker, "1w", lambda: _stamp(DAY, "22:30"))
    feed = SimpleNamespace(candles=AsyncMock())
    assert asyncio.run(line_signals.run_pass(watch, feed, None)) == 0
    feed.candles.assert_not_awaited()
    watch._scan_confirmed.assert_not_called()
