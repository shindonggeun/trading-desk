"""Validate fixed KOSPI and Yahoo inputs and compare eligible samples before fitting (#604)."""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

from . import day_call as dc
from . import day_call_krx as krx
from . import day_call_train as train
from . import market_calendar
from .broker.base import Bar

_MAX_BYTES = 32 * 1024 * 1024
_INPUT_FROM = date(2014, 7, 4)
_HOLDOUT_FROM = date(2026, 8, 21)
_HOLDOUT_TO = date(2026, 11, 20)
_MIN_TRAIN_SAMPLES = 100  # enforced by day_call_train.fit_round
_KR = dc.MARKETS["kr"]


class InvalidInput(ValueError):
    """Invalid evidence with a safe diagnostic for the JSON report."""


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            try:
                session = date.fromisoformat(key).isoformat()
            except ValueError:
                raise InvalidInput("duplicate_json_key") from None
            raise InvalidInput(f"duplicate_json_date: {session}")
        result[key] = value
    return result


def _read(path: Path, name: str) -> dict:
    try:
        with path.open("rb") as stream:
            raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise InvalidInput("file_too_large")
        result = json.loads(raw, object_pairs_hook=_unique_object)
        if not isinstance(result, dict):
            raise InvalidInput("expected_json_object")
    except InvalidInput as exc:
        raise InvalidInput(f"{name}: {exc}") from None
    except OSError:
        raise InvalidInput(f"{name}: file_unavailable") from None
    except (ValueError, RecursionError):
        raise InvalidInput(f"{name}: invalid_json") from None
    return result


def _prices_ok(bar: Bar) -> bool:
    return (all(type(v) in (float, int) and math.isfinite(v) and v > 0 for v in
                (bar.open, bar.high, bar.low, bar.close))
            and bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high)


def _krx_prices_ok(day: date, row: object) -> bool:
    if not isinstance(row, dict) or any(isinstance(row.get(key), bool) for key in krx.FIELDS.values()):
        return False
    try:
        bar = krx.bar_of(day, row)
        return bar is not None and _prices_ok(bar)
    except (OverflowError, ValueError):
        return False


def _krx_rows(body: dict, findings: list[dict]) -> dict[date, dict]:
    raw = body.get("rows")
    if body.get("api") != krx.API or body.get("code") != krx.NAME or not isinstance(raw, dict):
        raise InvalidInput("krx: expected_kospi_export")
    rows = {}
    errors: dict[str, list] = {"invalid_ohlc": [], "non_session": [], "row_basis_mismatch": [], "invalid_date": []}
    for key, row in raw.items():
        try:
            day = date.fromisoformat(key)
        except ValueError:
            errors["invalid_date"].append(key)
            continue
        if day.isoformat() != key:
            errors["invalid_date"].append(key)
        elif not market_calendar.is_open("kr", day):
            errors["non_session"].append(key)
        elif isinstance(row, dict) and (
            row.get("BAS_DD", key) not in (key, day.strftime("%Y%m%d")) or row.get("IDX_NM", krx.NAME) != krx.NAME
        ):
            errors["row_basis_mismatch"].append(key)
        elif not _krx_prices_ok(day, row):
            errors["invalid_ohlc"].append(key)
        else:
            rows[day] = row
    findings.extend({"source": "krx", "reason": reason, "dates": dates} for reason, dates in errors.items() if dates)
    return rows


def _yahoo_bars(payload: dict, symbol: str, findings: list[dict]) -> list[Bar]:
    raw = payload.get(symbol)
    if not isinstance(raw, list) or not raw:
        findings.append({"source": symbol, "reason": "missing_series"})
        return []
    seen = {}
    problems = Counter()
    for entry in raw:
        try:
            bar = Bar(**entry)
            at = datetime.fromisoformat(bar.at)
            if at.utcoffset() is None or not _prices_ok(bar):
                raise ValueError
            key = at if symbol in dc.HOURLY else dc.session_day(symbol, bar)
        except (TypeError, ValueError, OverflowError):
            problems["invalid_bar"] += 1
            continue
        if symbol == _KR.target and not market_calendar.is_open("kr", key):
            problems["non_session"] += 1
        elif key in seen:
            problems["duplicate_bar"] += 1
        else:
            seen[key] = bar
    if list(seen) != sorted(seen):
        problems["unordered_bars"] = 1
    findings.extend({"source": symbol, "reason": reason, "count": n} for reason, n in problems.items())
    return [seen[key] for key in sorted(seen)]


def _span(keys: set) -> dict:
    return {"count": len(keys), "from": min(keys).isoformat() if keys else None,
            "to": max(keys).isoformat() if keys else None}


def _eligible(
    yahoo: dict, merged: dict, official: set[date], first: date, split: date, last: date, findings: list[dict],
) -> dict:
    now = dc.session_close("kr", last)
    official_cc = {day for day in official if dc.previous_session("kr", day) in official}
    report = {}
    for name, (kind, extras) in dc.CALLS.items():
        for turn in _KR.rounds:
            call = f"{name}:{turn}"
            try:
                base, actual = (
                    {r["day"] for r in train.rows("kr", turn, series, kind=kind, extras=extras, now=now)}
                    for series in (yahoo, merged)
                )
            except (ArithmeticError, ValueError):
                findings.append({"source": call, "reason": "feature_or_label_error"})
                continue
            official_for_call = official_cc if kind == "cc" else official
            report[call] = {}
            for phase, lo, hi in (("train", first, split), ("holdout", split, last + timedelta(days=1))):
                in_phase = {day for day in base | actual if lo <= day < hi}
                shared = base & actual & in_phase
                report[call][phase] = {
                    "yahoo": _span(base & in_phase), "merged": _span(actual & in_phase),
                    "common": _span(shared), "common_official_prices": _span(shared & official_for_call),
                }
    return report


def preflight(krx_body: dict, yahoo_body: dict, *, first: date, train_from: date, split: date, last: date) -> dict:
    if not first <= train_from < split <= last or not market_calendar.is_open("kr", last):
        raise InvalidInput("invalid_window")
    findings: list[dict] = []
    rows = _krx_rows(krx_body, findings)
    series = {symbol: _yahoo_bars(yahoo_body, symbol, findings) for symbol in (_KR.target, *_KR.peers, *dc.HOURLY)}
    target = series[_KR.target]
    yahoo_days = {dc.session_day(_KR.target, bar) for bar in target}
    expected = {day for i in range((last - first).days + 1)
                if market_calendar.is_open("kr", day := first + timedelta(days=i))}
    daily = {}
    for source, observed in (("krx", set(rows)), ("yahoo", yahoo_days)):
        missing = expected - observed
        if missing:
            findings.append({"source": source, "reason": "missing_sessions",
                             "dates": [day.isoformat() for day in sorted(missing)]})
        daily[source] = {"file": _span(observed), "in_window": _span(observed & expected)}
    common_days = set(rows) & yahoo_days & expected
    series[_KR.target] = [bar for bar in target if dc.session_day(_KR.target, bar) <= last]
    merged = dict(series)
    check = krx.apply(merged, {day: row for day, row in rows.items() if day <= last})
    price_differences = {day for item in check["diffs"] if (day := date.fromisoformat(item["day"])) in common_days}
    eligible = _eligible(series, merged, check["days"], train_from, split, last, findings)
    for call, phases in eligible.items():
        for phase, counts in phases.items():
            if counts["common_official_prices"]["count"] == 0:
                findings.append({"source": call, "reason": "no_common_official_samples", "phase": phase})
        for source in ("yahoo", "merged"):
            count = phases["train"][source]["count"]
            if count < _MIN_TRAIN_SAMPLES:
                findings.append({"source": call, "reason": "train_samples_below_minimum",
                                 "answers": source, "count": count, "minimum": _MIN_TRAIN_SAMPLES})
    return {
        "status": "incomplete" if findings else "ready_for_comparison", "findings": findings,
        "window": {"from": first.isoformat(), "train_from": train_from.isoformat(),
                   "holdout_from": split.isoformat(), "holdout_to": last.isoformat(),
                   "holdout_calendar_days": (last - split).days + 1},
        "daily": {**daily, "expected": _span(expected), "common": _span(common_days),
                  "common_holdout": _span({day for day in common_days if day >= split}),
                  "price_differences": {"threshold_pct": check["diff_pct"], **_span(price_differences)}},
        "hourly": {symbol: _span({datetime.fromisoformat(bar.at) for bar in series[symbol]}) for symbol in dc.HOURLY},
        "eligible": eligible,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--krx-file", type=Path, required=True)
    parser.add_argument("--yahoo-file", type=Path, required=True)
    parser.add_argument("--from", dest="first", type=date.fromisoformat, default=_INPUT_FROM)
    parser.add_argument("--train-from", type=date.fromisoformat, default=train.TRAIN_FROM)
    parser.add_argument("--holdout-from", type=date.fromisoformat, default=_HOLDOUT_FROM)
    parser.add_argument("--holdout-to", type=date.fromisoformat, default=_HOLDOUT_TO)
    args = parser.parse_args(argv)
    try:
        result = preflight(_read(args.krx_file, "krx"), _read(args.yahoo_file, "yahoo"), first=args.first,
                           train_from=args.train_from, split=args.holdout_from, last=args.holdout_to)
    except InvalidInput as exc:
        print(json.dumps({"status": "invalid", "reason": str(exc)}))
        return 2
    print(json.dumps(result, indent=2, allow_nan=False))
    return int(result["status"] == "incomplete")


if __name__ == "__main__":
    raise SystemExit(main())
