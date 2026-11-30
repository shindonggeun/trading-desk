import json
from datetime import UTC, date, datetime, time, timedelta

import pytest

from desk import day_call as dc
from desk import day_call_krx as krx
from desk import day_call_krx_preflight as checks
from desk import market_calendar

FIRST = date(2026, 3, 2)
TRAIN = date(2026, 6, 1)
SPLIT = date(2026, 11, 16)
LAST = date(2026, 11, 20)


def _bar(day, index, hour=0):
    at = datetime.combine(day, time(hour), dc.KST).astimezone(UTC)
    level = 100 + index
    return {"at": at.isoformat(), "open": level, "high": level + 2,
            "low": level - 2, "close": level + 1, "volume": 0}


@pytest.fixture
def samples():
    keys = [FIRST + timedelta(days=i) for i in range((LAST - FIRST).days + 1)]
    days = [day for day in keys if market_calendar.is_open("kr", day)]
    daily = [_bar(day, i) for i, day in enumerate(days)]
    official = {"api": krx.API, "code": krx.NAME, "rows": {
        day.isoformat(): {field: str(bar[name]) for name, field in krx.FIELDS.items()}
        for day, bar in zip(days, daily, strict=True)
    }}
    yahoo = {symbol: [dict(bar) for bar in daily] for symbol in (krx.SYMBOL, *dc.MARKETS["kr"].peers)}
    for symbol in dc.HOURLY:
        yahoo[symbol] = [_bar(day, i, hour) for i, day in enumerate(days) for hour in (6, 14)]
    return official, yahoo


def _run(samples):
    return checks.preflight(*samples, first=FIRST, train_from=TRAIN, split=SPLIT, last=LAST)


def _cli(tmp_path, samples):
    args = []
    for feed, data in zip(("krx", "yahoo"), samples, strict=True):
        path = tmp_path / f"{feed}.json"
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
        args += [f"--{feed}-file", str(path)]
    return checks.main([*args, "--from", FIRST.isoformat(), "--train-from", TRAIN.isoformat(),
                        "--holdout-from", SPLIT.isoformat(), "--holdout-to", LAST.isoformat()])


def test_complete_files_report_actual_eligible_samples_without_fitting(samples, tmp_path, capsys, monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("preflight must not fetch or fit")

    for operation in ("fetch", "backtest", "fit"):
        monkeypatch.setattr(checks.train, operation, unexpected)
    assert _cli(tmp_path, samples) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "ready_for_comparison"
    assert report["daily"]["common_holdout"] == {"count": 5, "from": SPLIT.isoformat(), "to": LAST.isoformat()}
    assert report["window"]["holdout_calendar_days"] == 5
    assert report["eligible"]["prev_close:1"]["holdout"]["common_official_prices"]["count"] == 5
    # CSAT day opens late, so round 2 cannot use the same five sessions.
    assert report["eligible"]["open:2"]["holdout"]["common"]["count"] == 4


def test_hole_leaves_yahoo_fallback_but_removes_both_previous_close_targets(samples):
    del samples[0]["rows"]["2026-11-17"]
    samples[0]["rows"]["2026-11-18"]["CLSPRC_IDX"] = samples[0]["rows"]["2026-11-18"]["OPNPRC_IDX"]
    report = _run(samples)
    assert report["status"] == "incomplete"
    assert {"source": "krx", "reason": "missing_sessions", "dates": ["2026-11-17"]} in report["findings"]
    assert report["daily"]["price_differences"] == {
        "threshold_pct": 0.1, "count": 1, "from": "2026-11-18", "to": "2026-11-18",
    }
    plain = report["eligible"]["prev_close_plain:1"]["holdout"]
    assert plain["common"]["count"] == 5 and plain["common_official_prices"]["count"] == 3
    assert report["eligible"]["open:1"]["holdout"]["common_official_prices"]["count"] == 4


def test_reports_non_session_invalid_ohlc_duplicate_hour_and_missing_end(samples, tmp_path, capsys):
    official, yahoo = samples
    official["rows"]["2026-11-21"] = official["rows"][LAST.isoformat()]
    official["rows"][LAST.isoformat()]["CLSPRC_IDX"] = "NaN"
    yahoo[krx.SYMBOL].pop()
    yahoo[dc.HOURLY[0]].append(yahoo[dc.HOURLY[0]][-1])
    assert _cli(tmp_path, samples) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["daily"]["common_holdout"]["to"] == "2026-11-19"
    assert {(item["source"], item["reason"]) for item in report["findings"]} >= {
        ("krx", "non_session"), ("krx", "invalid_ohlc"), ("krx", "missing_sessions"),
        ("yahoo", "missing_sessions"), (dc.HOURLY[0], "duplicate_bar"),
    }


def test_missing_futures_are_excluded_from_comparable_rows(samples):
    del samples[1][dc.HOURLY[0]]
    report = _run(samples)
    assert report["status"] == "incomplete"
    assert report["eligible"]["prev_close:1"]["holdout"]["common"]["count"] == 0
    assert report["eligible"]["prev_close_plain:1"]["holdout"]["common"]["count"] == 5
    assert {"source": "prev_close:1", "reason": "no_common_official_samples", "phase": "holdout"} in report["findings"]


def test_reports_when_existing_fit_cannot_use_the_training_window(samples):
    report = checks.preflight(*samples, first=FIRST, train_from=date(2026, 11, 13), split=SPLIT, last=LAST)
    assert report["status"] == "incomplete"
    assert {"source": "open:1", "reason": "train_samples_below_minimum",
            "answers": "merged", "count": 1, "minimum": 100} in report["findings"]


def test_duplicate_export_date_is_detected_before_json_can_drop_it(samples, tmp_path, capsys):
    duplicate = '{"rows":{"2026-11-20":{},"2026-11-20":{}}}'
    assert _cli(tmp_path, (duplicate, samples[1])) == 2
    assert json.loads(capsys.readouterr().out) == {
        "status": "invalid", "reason": "krx: duplicate_json_date: 2026-11-20",
    }
