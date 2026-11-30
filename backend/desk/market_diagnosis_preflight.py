"""Read-only coverage check for three approved normalized index exports (#1034)."""

from __future__ import annotations

import argparse
import json
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import TextIO

from . import market_calendar
from .market_diagnosis import LOOKBACK, MARKETS, DailyInput, InputHeader, _monday


class InvalidExport(ValueError):
    """A structural error with a diagnostic safe to report."""


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise InvalidExport("duplicate_json_key")
        result[key] = value
    return result


def _decode(line: str) -> dict:
    result = json.loads(line, object_pairs_hook=_unique_object)
    if not isinstance(result, dict):
        raise InvalidExport("expected_json_object")
    return result


@dataclass
class Feed:
    header: InputHeader
    days: set[date] = field(default_factory=set)
    ids: dict[date, set[str]] = field(default_factory=dict)


def _read(stream: TextIO, name: str, start: date, end: date) -> Feed:
    try:
        header = InputHeader.model_validate(_decode(next(stream, "")))
        if not header.sessions or header.sessions != sorted(set(header.sessions)):
            raise InvalidExport("calendar_not_unique_and_ordered")
        if header.baseline_start > header.as_of or header.sessions[0] > header.as_of:
            raise InvalidExport("source_as_of_precedes_declared_period")
    except InvalidExport as exc:
        raise InvalidExport(f"{name}: {exc}") from None
    except (ValueError, RecursionError):
        raise InvalidExport(f"{name}: invalid_header") from None
    result = Feed(header)
    sessions = set(header.sessions)
    prior = date.min
    for number, line in enumerate(stream, start=2):
        if not line.strip():
            continue
        try:
            payload = _decode(line)
            row = DailyInput.model_validate(payload)
            if row.date <= prior or row.date not in sessions:
                raise InvalidExport("daily_date_not_unique_and_ordered_or_missing_from_calendar")
            if row.date > header.as_of:
                raise InvalidExport("daily_date_after_source_as_of")
            prior = row.date
            symbols = set()
            if name == "members":
                symbols = row.members or set()
                if len(symbols) != len(payload.get("members") or ()):
                    raise InvalidExport("duplicate_member_id")
            elif name == "bars":
                symbols = set(row.bars)
            elif isinstance(payload.get("pbr"), bool):
                raise InvalidExport("invalid_pbr_value")
            if any(not symbol or symbol != symbol.strip() for symbol in symbols):
                raise InvalidExport("invalid_security_id")
        except InvalidExport as exc:
            raise InvalidExport(f"{name}:{number}: {exc}") from None
        except (TypeError, ValueError, RecursionError):
            raise InvalidExport(f"{name}:{number}: invalid_daily_row") from None
        if not start <= row.date <= end:
            continue
        if name == "bars":
            symbols = {symbol for symbol, pair in row.bars.items() if pair is not None and 0 < pair[1] <= pair[0]}
        if symbols:
            result.ids[row.date] = symbols
        if symbols or (name == "pbr" and row.pbr is not None and row.pbr > 0):
            result.days.add(row.date)
    return result


def _previous_window(market: str, start: date) -> date:
    first = start
    for _ in range(LOOKBACK - 1):
        first = market_calendar.previous_open(market, first)
    return first


def _span(days: set[date]) -> dict:
    return {"count": len(days), "from": min(days).isoformat() if days else None,
            "to": max(days).isoformat() if days else None}


def _sessions(market: str, first: date, last: date) -> list[date]:
    return [day for i in range((last - first).days + 1)
            if market_calendar.is_open(market, day := first + timedelta(days=i))]


def _history_gaps(
    calendar: list[date], start: date, members: dict[date, set[str]], bars: dict[date, set[str]],
) -> dict[str, dict[str, int]]:
    window: deque[set[str]] = deque()
    present: Counter[str] = Counter()
    gaps = {}
    for day in calendar:
        if len(window) == LOOKBACK:
            for symbol in window.popleft():
                present[symbol] -= 1
                if not present[symbol]:
                    del present[symbol]
        today = bars.get(day, set())
        window.append(today)
        present.update(today)
        if day >= start and (missing := {
            symbol: LOOKBACK - present[symbol] for symbol in sorted(members.get(day, ()))
            if present[symbol] < LOOKBACK
        }):
            gaps[day.isoformat()] = missing
    return gaps


def check(paths: dict[str, Path], index: str, start: date, as_of: date) -> dict:
    if start > as_of:
        raise InvalidExport("invalid_window")
    market = MARKETS[index]
    history_from = _previous_window(market, start)
    calendar = _sessions(market, history_from, as_of)
    calendar_days = set(calendar)
    expected = {day for day in calendar_days if day >= start}
    if not expected:
        raise InvalidExport("window_has_no_sessions")
    feeds = {}
    findings = []
    summaries = {}
    last = max(expected)
    for name, path in paths.items():
        try:
            with path.open(encoding="utf-8") as stream:
                feed = _read(stream, name, history_from if name == "bars" else start, as_of)
        except OSError:
            raise InvalidExport(f"{name}: file_unavailable") from None
        feeds[name] = feed
        header = feed.header
        if header.index != index:
            raise InvalidExport(f"{name}: index_mismatch")
        source = header.pbr_source if name == "pbr" else header.breadth_source
        if not source or not source.strip():
            findings.append({"source": name, "reason": "source_unconfirmed"})
        if header.as_of < last:
            findings.append({"source": name, "reason": "source_as_of_before_window_end"})
        declared = set(header.sessions)
        expected_calendar = set(_sessions(market, header.sessions[0], _monday(header.as_of) + timedelta(days=6)))
        if invalid := declared - expected_calendar:
            findings.append({"source": name, "reason": "sessions_outside_export_calendar",
                             "dates": [day.isoformat() for day in sorted(invalid)]})
        if omitted := expected_calendar - declared:
            findings.append({"source": name, "reason": "sessions_omitted_from_header",
                             "dates": [day.isoformat() for day in sorted(omitted)]})
        if missing := expected - feed.days:
            findings.append({"source": name, "reason": "missing_observations",
                             "dates": [day.isoformat() for day in sorted(missing)]})
        summaries[name] = {"as_of": header.as_of.isoformat(), "baseline_start": header.baseline_start.isoformat(),
                           "observations": _span(feed.days & expected)}
    members, bars = feeds["members"].ids, feeds["bars"].ids
    common = expected & feeds["members"].days & feeds["bars"].days & feeds["pbr"].days
    unmatched = {day.isoformat(): sorted(ids - bars.get(day, set())) for day, ids in members.items()
                 if ids - bars.get(day, set())}
    history = _history_gaps(calendar, start, members, bars)
    return {
        "status": "incomplete" if findings or history else "ready",
        "index": index, "as_of": as_of.isoformat(), "expected_sessions": _span(expected),
        "inputs": summaries, "common_sessions": _span(common), "price_history_from": history_from.isoformat(),
        "price_lookback_sessions": LOOKBACK, "member_ids_without_daily_bar": unmatched,
        "member_price_history_gaps": history, "findings": findings,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("members", "bars", "pbr"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--index", choices=tuple(MARKETS), required=True)
    parser.add_argument("--from", dest="start", type=date.fromisoformat, required=True)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    args = parser.parse_args(argv)
    try:
        result = check({"members": args.members, "bars": args.bars, "pbr": args.pbr},
                       args.index, args.start, args.as_of)
    except InvalidExport as exc:
        print(json.dumps({"status": "invalid", "reason": str(exc)}))
        return 2
    except (OverflowError, UnicodeError, ValueError):
        print(json.dumps({"status": "invalid", "reason": "invalid_export_or_window"}))
        return 2
    print(json.dumps(result, indent=2, allow_nan=False))
    return int(result["status"] == "incomplete")


if __name__ == "__main__":
    raise SystemExit(main())
