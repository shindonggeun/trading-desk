"""Synthetic last-candle evidence for #653, without external market data or wall-clock waits."""

import asyncio
import json
from datetime import datetime, timedelta

import pytest

from desk.live_bars import STEP_SEC, LiveBars
from tests.test_live_bars import Estimator, FuturesPrices, Prices, _bar, _et, _iso, _kst, _session


def _record(case, result, observed_at, reference=None):
    """Report the separate clocks. A fixture trade is the independent 5-second reference."""
    candle_at = datetime.fromisoformat(result["bar"]["at"])
    trade_at, trade_session, trade_price = reference or (None, None, None)
    trade_age = (observed_at - trade_at).total_seconds() if reference else None
    if result["estimated"]:
        decision = "estimate"
    elif result["source"] == "yahoo":
        decision = "delayed_source"
    elif not result["live"]:
        decision = "last_trade_only"
    elif result["state"] == "price_only":
        decision = "bar_preserved"
    elif trade_at is None:
        decision = "no_trade_reference"
    elif trade_session != result["session"]:
        decision = "different_session"
    elif trade_at < candle_at:
        decision = "previous_bucket"
    elif trade_at >= candle_at + timedelta(seconds=STEP_SEC[result["interval"]]):
        decision = "next_bucket"
    elif trade_price != result["price"] or trade_price != result["bar"]["close"]:
        decision = "price_mismatch"
    else:
        decision = "within_5s" if 0 <= trade_age <= 5 else "outside_5s"

    row = {
        "case": case, "ticker": result["ticker"], "session": result["session"],
        "reference_session": trade_session, "source": result["source"], "series_source": result["series_source"],
        "estimated": result["estimated"], "live": result["live"], "state": result["state"],
        "price": result["price"], "bar_close": result["bar"]["close"], "bar_at": result["bar"]["at"],
        "price_at": result["price_at"], "fetched_at": result["fetched_at"], "observed_at": _iso(observed_at),
        "reference_trade_at": _iso(trade_at) if reference else None, "reference_trade_price": trade_price,
        "reference_to_observation_sec": trade_age, "reported_delay_sec": result["delay_sec"], "decision": decision,
    }
    # Keep pytest's progress dot off the JSON line when capture is disabled.
    print("\n" + json.dumps(row))
    return decision


def _quote(ticker, source, last, trade_at, read_at, fetched_at):
    prices = Prices(source=source, bars=[last], series="toss")
    prices.q.traded_at = _iso(trade_at)
    prices.q.fetched_at = _iso(read_at)
    desk = LiveBars(prices, Estimator("open"), _session("regular"), now=lambda: fetched_at)
    result = asyncio.run(desk.get(ticker, "5m"))
    assert (result["price_at"], result["fetched_at"]) == (_iso(read_at), _iso(fetched_at))
    assert (result["source"], result["session"], result["live"], result["estimated"]) == (
        source, "regular", True, False,
    )
    return prices, result


@pytest.mark.parametrize(("ticker", "source", "local"), [
    ("SOXL", "kis", _et),
    ("KORU", "toss", _et),
    ("005930.KS", "kis", _kst),
])
def test_live_chart_tail_uses_an_independent_trade_reference_at_the_five_second_boundary(ticker, source, local):
    bucket = local("2026-11-23T10:00:00")
    trade_at = bucket + timedelta(seconds=60)
    read_at = trade_at + timedelta(seconds=1)
    fetched_at = trade_at + timedelta(seconds=2)
    base_bar = _bar(bucket)
    prices, result = _quote(ticker, source, base_bar, trade_at, read_at, fetched_at)
    assert result["state"] == "updated" and result["bar"]["at"] == _iso(bucket)
    assert result["price"] == result["bar"]["close"] == prices.q.price == 101.0
    assert result["delay_sec"] == 1 and base_bar["close"] == 100.5

    for age, expected in ((4, "within_5s"), (5, "within_5s"), (6, "outside_5s")):
        observation = trade_at + timedelta(seconds=age)
        assert _record("regular", result, observation, (trade_at, "regular", 101.0)) == expected
    assert _record("missing_trade_clock", result, fetched_at) == "no_trade_reference"
    assert _record("different_trade_price", result, fetched_at, (trade_at, "regular", 101.5)) == "price_mismatch"
    next_trade = bucket + timedelta(minutes=5)
    assert _record("old_bar_after_rollover", result, next_trade, (next_trade, "regular", 101.0)) == "next_bucket"


@pytest.mark.parametrize(("turn_at", "seconds_before_bucket", "trade_session", "expected"), [
    ("2026-11-23T10:05:00", 0, "regular", "within_5s"),
    ("2026-11-23T10:05:00", 1, "regular", "bar_preserved"),
    ("2026-11-23T09:30:00", 1, "pre", "bar_preserved"),
])
def test_chart_rollover_labels_the_reference_bucket_and_session_separately(
    turn_at, seconds_before_bucket, trade_session, expected,
):
    bucket = _et(turn_at)
    prior_bar = _bar(bucket - timedelta(minutes=5))
    trade_at = bucket - timedelta(seconds=seconds_before_bucket)
    read_at = bucket + timedelta(seconds=1)
    fetched_at = bucket + timedelta(seconds=2)
    prices, result = _quote("SOXL", "kis", prior_bar, trade_at, read_at, fetched_at)
    if expected == "within_5s":
        assert result["state"] == "appended" and result["bar"]["at"] == _iso(bucket)
        assert result["bar"]["close"] == prices.q.price
    else:
        assert result["state"] == "price_only" and result["bar"] == prior_bar
    assert prior_bar["close"] == 100.5 and result["price"] == prices.q.price
    assert _record("rollover", result, bucket + timedelta(seconds=4), (trade_at, trade_session, 101.0)) == expected


def test_samsung_nxt_trade_and_closed_last_price_are_distinct_from_an_estimate():
    bucket = _kst("2026-11-23T17:05:00")
    prior_bar = _bar(bucket)
    prices = Prices(bars=[prior_bar])
    nxt = Estimator("nxt")
    nxt.est.anchor_at = _iso(bucket)
    nxt.est.fetched_at = _iso(bucket + timedelta(seconds=2))
    desk = LiveBars(prices, nxt, _session("post"), now=lambda: bucket + timedelta(seconds=3))
    result = asyncio.run(desk.get("005930.KS", "5m"))
    assert (result["source"], result["session"], result["state"]) == ("nxt", "post", "updated")
    assert result["live"] and not result["estimated"] and result["bar"]["close"] == 105.0
    assert _record("nxt_trade", result, bucket + timedelta(seconds=4), (bucket, "post", 105.0)) == "within_5s"

    closed_at = _kst("2026-11-23T20:05:04")
    desk = LiveBars(prices, Estimator(None), _session("closed"), now=lambda: closed_at)
    result = asyncio.run(desk.get("005930.KS", "5m"))
    assert (result["source"], result["session"], result["state"]) == ("kis", "closed", "price_only")
    assert not result["live"] and not result["estimated"] and result["bar"] == prior_bar
    assert _record("closed_without_estimate", result, closed_at) == "last_trade_only"


@pytest.mark.parametrize(("ticker", "local", "closed_at"), [
    ("NQ=F", _et, "2026-11-23T17:05:04"),
    ("SOXL", _et, "2026-11-20T20:05:04"),
    ("KORU", _et, "2026-11-20T20:05:04"),
    ("005930.KS", _kst, "2026-11-23T20:05:04"),
])
def test_closed_chart_records_an_estimate_as_a_separate_bar(ticker, local, closed_at):
    fetched_at = local(closed_at)
    bucket = fetched_at - timedelta(seconds=4)
    prior_bar = _bar(bucket - timedelta(minutes=5))
    prices = FuturesPrices(**{"5m": [prior_bar]}) if ticker == "NQ=F" else Prices(bars=[prior_bar])
    estimator = Estimator("closed")
    estimator.est.fetched_at = _iso(fetched_at - timedelta(seconds=1))
    desk = LiveBars(prices, estimator, _session("closed"), now=lambda: fetched_at)

    result = asyncio.run(desk.get(ticker, "5m"))

    assert result["source"] == "binance-estimate" and result["session"] == "closed"
    assert result["state"] == "appended" and result["bar"]["at"] == _iso(bucket)
    assert result["estimated"] and result["bar"]["estimated"]
    assert result["price"] == result["bar"]["close"] == 105.0 and not prices.quoted
    assert prior_bar["close"] == 100.5 and "estimated" not in prior_bar
    assert result["price_at"] == estimator.est.fetched_at and result["fetched_at"] == _iso(fetched_at)
    assert _record("closed", result, fetched_at + timedelta(seconds=1)) == "estimate"


@pytest.mark.parametrize(("case", "local_at", "delay"), [
    ("globex_before_break", "2026-11-23T16:59:58", 718),
    ("globex_reopen", "2026-11-23T18:00:02", 4322),
])
def test_nq_open_or_reopened_uses_the_delayed_price_and_original_bar(case, local_at, delay):
    fetched_at = _et(local_at)
    delayed_bar = _bar(_et("2026-11-23T16:45:00"), c=100.5)
    delayed_minute = _bar(_et("2026-11-23T16:48:00"), c=100.8)
    prices = FuturesPrices(**{"5m": [delayed_bar], "1m": [delayed_minute]})
    estimator = Estimator()
    desk = LiveBars(prices, estimator, _session("closed"), now=lambda: fetched_at)

    result = asyncio.run(desk.get("NQ=F", "5m"))

    assert result["session"] == "regular" and not result["live"] and not result["estimated"]
    assert result["source"] == result["series_source"] == "yahoo"
    assert result["price"] == delayed_minute["close"] and result["price_at"] == delayed_minute["at"]
    assert result["bar"] == delayed_bar and result["delay_sec"] == delay
    assert not prices.quoted and not estimator.asked
    assert _record(case, result, fetched_at + timedelta(seconds=1)) == "delayed_source"
