"""Run the #675 examples through the existing offline readers using synthetic bars."""

import json
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from desk import line_alert_replay, trend_follow, trend_follow_replay
from tests.test_trend_follow import bars_of, base

CASES = json.loads(
    (Path(__file__).with_name("fixtures") / "drawing_cases_2026-11-24.json").read_text(encoding="utf-8")
)
WARMUP_CLOSES = base()


def _daily_bars(market, extra_closes, shapes=None):
    overrides = {len(WARMUP_CLOSES) + int(i) - 1: values for i, values in (shapes or {}).items()}
    return bars_of(WARMUP_CLOSES + extra_closes, market=market,
                   last=date.fromisoformat(CASES["daily_last_session"]), shapes=overrides)


@pytest.mark.parametrize(("case", "check"), [
    pytest.param(case, check, id=f"{case['id']}-{check['id']}")
    for case in CASES["daily"] for check in case["checks"]
])
def test_daily_example_at_each_observation(case, check):
    market = case.get("market", "us")
    count = len(WARMUP_CLOSES) + check["through"]
    as_of = datetime.fromisoformat(check["as_of"])
    bars = _daily_bars(market, case["extra_closes"], case.get("shapes"))[:count]
    peers = {
        ticker: [bar for bar in _daily_bars(market, closes) if trend_follow.final(ticker, bar, as_of)]
        for ticker, closes in case.get("peers", {}).items()
    }
    got = trend_follow.build(case["ticker"], {"bars": bars, "source": CASES["kind"]}, as_of, peers=peers)
    status = check.get("status", "confirmed")
    expected_bar = bars[-2 if status == "in_progress" else -1]
    assert got["status"] == status
    assert got["last_bar"]["at"] == expected_bar["at"]
    assert (got["stage"]["state"], got["stage"]["signal"]) == (check["state"], check["signal"])
    for key in ("hold", "break"):
        if key in check:
            assert got["key_prices"][key]["price"] == check[key]
    conditions = {condition["id"]: condition["met"] for condition in got["conditions"]}
    for name, expected in check.get("conditions", {}).items():
        assert conditions[name] is expected
    evidence = {item["kind"]: item for item in got["evidence"]}
    if "stochastic" in check:
        assert evidence["stochastic"]["status"] == check["stochastic"]
    if "fib" in check:
        assert evidence["fib_extension"]["prices"] == check["fib"]
        assert evidence["fib_extension"]["meta"]["scale"] == "linear"
    if "lead" in check:
        assert {item["ticker"]: item["state"] for item in got["lead"]["items"]} == check["lead"]


@pytest.mark.parametrize("case", [case for case in CASES["daily"] if "replay" in case], ids=lambda c: c["id"])
def test_daily_replay_keeps_failure_on_its_own_session(case):
    bars = _daily_bars(case.get("market", "us"), case["extra_closes"], case.get("shapes"))
    rows = trend_follow_replay.replay(case["ticker"], bars, hold=1)
    event = next(row for row in rows if row["day"] == case["replay"]["break_day"])
    assert event["signal"] == "close_above"
    assert event["failed_on"] == case["replay"]["failed_on"]


@pytest.mark.parametrize("check", CASES["hourly"]["checks"], ids=lambda c: c["id"])
def test_hourly_replay_keeps_open_bar_and_other_series_out(check):
    case = CASES["hourly"]
    start = datetime.fromisoformat(case["first_bar"])
    hour = timedelta(hours=1)
    bars = [
        line_alert_replay.Bar(i, start + i * hour, start + (i + 1) * hour, start + (i + 1) * hour,
                              low, high, close)
        for i, (_, high, low, close) in enumerate(case["bars_ohlc"])
    ]
    series = line_alert_replay.Series(**case["series"])
    alert = line_alert_replay.Alert("synthetic-perpetual", series, start,
                                  datetime.fromisoformat(case["observed_at"]), case["rule"],
                                  line_alert_replay.Levels(**case["levels"]))
    other_series = [
        line_alert_replay.Series("SOXX", "nasdaq_etf_usd", "1d"),
        line_alert_replay.Series("SOXL", "nyse_arca_etf_usd", "60m"),
        replace(series, timeframe="1d"),
    ]
    alerts = [alert, *(replace(alert, series=other, message_id=f"synthetic-mismatch-{i}")
                       for i, other in enumerate(other_series))]
    rows = line_alert_replay.compare(series, bars, alerts, [], [],
                                    as_of=datetime.fromisoformat(check["as_of"]), horizon=2)
    by_id = {row["message_id"]: row for row in rows}
    row = by_id.pop(alert.message_id)
    assert row["status"] == "matched"
    assert row["arms"]["external"]["status"] == check["outcome"]
    assert row["arms"]["external"]["bars"] == check["bars"]
    assert row["arms"]["desk"]["status"] == row["arms"]["baseline"]["status"] == "reference_unavailable_at_alert"
    assert len(by_id) == len(other_series)
    assert all(result["status"] == "unmatched" for result in by_id.values())
