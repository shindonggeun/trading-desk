"""Check three approved normalized index exports and optionally build a local snapshot (#1034)."""

from __future__ import annotations

import argparse
import json
from collections import Counter, deque
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import TextIO

from . import market_calendar
from .market_diagnosis import (
    LOOKBACK,
    MARKETS,
    DailyInput,
    InputHeader,
    InvalidExport,
    Snapshot,
    _baseline,
    _build,
    _decode_export_line,
    _metric,
    _monday,
    _sessions,
    publish,
)


@dataclass
class Feed:
    header: InputHeader
    days: set[date] = field(default_factory=set)
    ids: dict[date, set[str]] = field(default_factory=dict)
    rows: dict[date, DailyInput] = field(default_factory=dict)


def _read(stream: TextIO, name: str, start: date, end: date, *, collect: bool) -> Feed:
    try:
        header = InputHeader.model_validate(_decode_export_line(next(stream, "")))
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
            payload = _decode_export_line(line)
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
        if collect:
            result.rows[row.date] = row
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
    return _inspect(paths, index, start, as_of, collect=False)[0]


def _inspect(
    paths: dict[str, Path], index: str, start: date, as_of: date, *, collect: bool,
) -> tuple[dict, dict[str, Feed]]:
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
                feed = _read(stream, name, history_from if name == "bars" else start, as_of, collect=collect)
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
    }, feeds


def _prepare_snapshot(feeds: dict[str, Feed], start: date, as_of: date, history_from: date) -> Snapshot:
    roster, prices, valuation = (feeds[name] for name in ("members", "bars", "pbr"))
    baseline_start = max(start, valuation.header.baseline_start)
    if baseline_start > as_of:
        raise InvalidExport("pbr_baseline_after_requested_as_of")
    market = MARKETS[roster.header.index]
    sessions = _sessions(market, history_from, _monday(as_of) + timedelta(days=6))
    # Preserve individual source names and feed only the field owned by each export.
    header = InputHeader(index=roster.header.index, version=1, as_of=as_of, baseline_start=baseline_start,
                         sessions=sessions, pbr_source=valuation.header.pbr_source,
                         breadth_source=f"{roster.header.breadth_source} / {prices.header.breadth_source}")
    days = sorted(roster.rows.keys() | prices.rows.keys() | valuation.rows.keys())

    def daily() -> Iterator[DailyInput]:
        for day in days:
            members, bars, pbr = roster.rows.get(day), prices.rows.get(day), valuation.rows.get(day)
            yield DailyInput(date=day, members=members.members if members else None,
                             bars=bars.bars if bars else {}, pbr=pbr.pbr if pbr else None)

    snapshot = _build(header, daily())
    first_week = _monday(start)
    return snapshot.model_copy(update={
        "breadth": [point for point in snapshot.breadth if point.week >= first_week],
        "pbr": [point for point in snapshot.pbr if point.week >= first_week],
    })


def _handoff(snapshot: Snapshot, start: date, expected: date) -> dict:
    baseline = _baseline(snapshot)
    result = {"as_of": snapshot.as_of.isoformat(), "expected_session": expected.isoformat(),
              "pbr_baseline": baseline.model_dump(mode="json")}
    for name, series, source in (("breadth", snapshot.breadth, snapshot.breadth_source),
                                 ("pbr", snapshot.pbr, snapshot.pbr_source)):
        metric = _metric(series, source, start, expected, True, baseline if name == "pbr" else None)
        latest = metric["latest"]
        result[name] = {"source": source, "status": metric["status"], "reason": metric["reason"],
                        "latest": latest.model_dump(mode="json") if latest is not None else None,
                        "last_week": series[-1].model_dump(mode="json")}
    return result


def _import_snapshot(
    paths: dict[str, Path], index: str, start: date, as_of: date, out: Path, *, allow_incomplete: bool,
) -> tuple[dict, int]:
    try:
        overlaps_input = out.resolve() in {path.resolve() for path in paths.values()}
    except (OSError, RuntimeError):
        raise InvalidExport("snapshot_path_unavailable") from None
    if overlaps_input:
        raise InvalidExport("snapshot_overlaps_input")
    report, feeds = _inspect(paths, index, start, as_of, collect=True)
    report["snapshot"] = None
    blocked = any(finding["reason"] != "missing_observations" for finding in report["findings"])
    if blocked or (report["status"] == "incomplete" and not allow_incomplete):
        return report, 1

    snapshot = _prepare_snapshot(feeds, start, as_of, date.fromisoformat(report["price_history_from"]))
    report["snapshot"] = _handoff(snapshot, start, date.fromisoformat(report["expected_sessions"]["to"]))
    try:
        publish(snapshot, out)
    except OSError:
        raise InvalidExport("snapshot_write_failed") from None
    except ValueError:
        raise InvalidExport("snapshot_output_index_mismatch") from None
    return report, 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("members", "bars", "pbr"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--index", choices=tuple(MARKETS), required=True)
    parser.add_argument("--from", dest="start", type=date.fromisoformat, required=True)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--out", type=Path, help="Write a snapshot to this explicit local path")
    parser.add_argument("--allow-incomplete", action="store_true", help="Allow observation gaps when writing")
    args = parser.parse_args(argv)
    if args.allow_incomplete and args.out is None:
        parser.error("--allow-incomplete requires --out")
    paths = {"members": args.members, "bars": args.bars, "pbr": args.pbr}
    try:
        if args.out is None:
            result = check(paths, args.index, args.start, args.as_of)
            code = int(result["status"] == "incomplete")
        else:
            result, code = _import_snapshot(paths, args.index, args.start, args.as_of, args.out,
                                            allow_incomplete=args.allow_incomplete)
    except InvalidExport as exc:
        print(json.dumps({"status": "invalid", "reason": str(exc)}))
        return 2
    except (OverflowError, ValueError):
        print(json.dumps({"status": "invalid", "reason": "invalid_export_or_window"}))
        return 2
    print(json.dumps(result, indent=2, allow_nan=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
