"""Compare normalized capture dates with point-in-time extreme-fear conditions offline."""

from __future__ import annotations

import argparse
import hashlib
import json
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from . import extreme_fear as research
from . import extreme_fear_reports as reports

NOTES = ("before_listing", "holding_period_not_elapsed", "observation_complete", "not_entered")


@dataclass(frozen=True)
class Capture:
    symbol: str | None
    day: date | None
    note: str | None = None


def load_captures(raw: bytes) -> list[Capture]:
    document = json.loads(raw, object_pairs_hook=reports._unique_object)
    if (not isinstance(document, dict) or document.keys() != {"schema_version", "records"}
            or type(document["schema_version"]) is not int or document["schema_version"] != 1
            or not isinstance(document["records"], list)):
        raise ValueError("captures require schema_version 1 and a records array")
    captures = []
    for i, row in enumerate(document["records"]):
        if (not isinstance(row, dict) or not {"symbol", "date"} <= row.keys() <= {"symbol", "date", "note"}
                or row["symbol"] not in (*research.SYMBOLS, None) or row.get("note") not in (*NOTES, None)):
            raise ValueError(f"records[{i}]: expected SOXL, KORU or null symbol, date and an optional note code")
        value = row["date"]
        try:
            day = None if value is None else date.fromisoformat(value)
            if day is not None and day.isoformat() != value:
                raise ValueError("noncanonical date")
        except (ValueError, TypeError) as exc:
            raise ValueError(f"records[{i}].date: expected a New York session date (YYYY-MM-DD) or null") from exc
        captures.append(Capture(row["symbol"], day, row.get("note")))
    return captures


def _evidence(data: reports.ResearchInput, symbols: set[str]) -> dict:
    sessions = data.sessions
    completed = bisect_right([session.closes_at for session in sessions], data.as_of)
    closes = {session.day: session.closes_at for session in sessions}
    cnn = research._fixing_conditions("cnn", data.cnn, sessions, completed, data.as_of)
    vix = research._fixing_conditions("vix", data.vix, sessions, completed, data.as_of)
    macro = {i for i, pair in enumerate(zip(cnn, vix, strict=True))
             if all(item.status in research._VERIFIED for item in pair)}
    scope = range(min(macro), completed) if macro else range(0)
    out = {}
    for symbol in sorted(symbols):
        grid = research._bar_grid(symbol, data.bars.get(symbol, []), closes)
        rsi = research._rsi_conditions(symbol, grid, sessions, completed, data.as_of)
        signals, *_ = research._signals(symbol, "triple", sessions, scope, macro, rsi, cnn, vix)
        episode_days = [signal.day for signal in signals]
        out[symbol] = ({session.day: conditions for session, conditions in
                        zip(sessions[:completed], zip(rsi, cnn, vix, strict=True), strict=True)}, episode_days)
    return out


def _unavailable(capture: Capture, data: reports.ResearchInput | None, sessions: set[date], evidence: dict) -> str | None:
    if capture.symbol is None:
        return "capture_symbol_unknown"
    if capture.day is None:
        return "capture_date_unknown"
    if capture.day < research.INCEPTION[capture.symbol]:
        return "before_inception"
    if data is None:
        return "approved_point_in_time_data_unavailable"
    if capture.day not in sessions:
        return "session_not_in_dataset"
    if capture.day not in evidence[capture.symbol][0]:
        return "session_not_completed_at_cutoff"
    return None


def compare(captures: list[Capture], data: reports.ResearchInput | None = None) -> dict:
    """Classify capture claims and group matching dates using the research episode selection."""
    symbols = {capture.symbol for capture in captures if capture.symbol is not None}
    evidence = _evidence(data, symbols) if data is not None else {}
    sessions = {session.day for session in data.sessions} if data is not None else set()
    rows = []
    for capture in captures:
        day = capture.day
        row = {"symbol": capture.symbol, "date": day.isoformat() if day is not None else None,
               "capture_note": capture.note, "status": "unverified", "reason": None,
               "conditions": {}, "episode": None}
        if reason := _unavailable(capture, data, sessions, evidence):
            rows.append({**row, "reason": reason})
            continue
        by_day, episode_days = evidence[capture.symbol]
        conditions = by_day[day]
        row["conditions"] = {
            key: {"status": item.status, "reason": item.reason, "available_at": research._iso(item.available_at)}
            for key, item in zip(("rsi", "cnn", "vix"), conditions, strict=True)
        }
        if any(item.status not in research._VERIFIED for item in conditions):
            rows.append({**row, "reason": "condition_evidence_missing"})
            continue
        verdict = research._verdict(conditions)
        if verdict == "matched":
            first = episode_days[bisect_right(episode_days, day) - 1]
            row["episode"] = {"status": "first" if first == day else "grouped", "start_date": first.isoformat()}
        rows.append({**row, "status": verdict})
    return {"schema_version": 1, "as_of": research._iso(data.as_of) if data is not None else None,
            "dataset": data.metadata if data is not None else None,
            "rules_sha256": reports._rules_hash(), "comparisons": rows}


def replay(capture_raw: bytes, dataset_raw: bytes, expected_sha256: str) -> dict:
    """Join capture evidence and strategy outcomes from one pinned offline input."""
    if hashlib.sha256(dataset_raw).hexdigest() != expected_sha256:
        raise ValueError("dataset SHA-256 does not match the pinned digest")
    captures = load_captures(capture_raw)
    data = reports.load_input(dataset_raw)
    result = compare(captures, data)
    symbols: dict[str, set[date]] = {capture.symbol: set() for capture in captures if capture.symbol is not None}
    for capture, row in zip(captures, result["comparisons"], strict=True):
        if row["episode"] and row["episode"]["status"] == "first":
            symbols[capture.symbol].add(capture.day)

    by_symbol = {}
    for symbol, signal_dates in sorted(symbols.items()):
        report = research.evaluate(symbol, data.sessions, data.bars, data.cnn, data.vix, as_of=data.as_of,
                                   cost_bps=data.cost_bps, signal_dates=signal_dates)
        by_symbol[symbol] = {
            key: report[key] for key in ("status", "cost_bps", "coverage", "signal_history", "strategies")
        }
    return {**result, "replay": {"capture_sha256": hashlib.sha256(capture_raw).hexdigest(), "symbols": by_symbol}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", type=Path)
    parser.add_argument("--dataset", type=Path, help="existing offline research dataset (approved or synthetic)")
    parser.add_argument("--replay", metavar="DATASET_SHA256",
                        help="include fixed holding outcomes and strategy results for a pinned dataset")
    args = parser.parse_args()
    if args.replay is not None and args.dataset is None:
        parser.error("--replay requires --dataset")
    try:
        capture_raw = args.captures.read_bytes()
        if args.replay is not None:
            result = replay(capture_raw, args.dataset.read_bytes(), args.replay)
        else:
            data = reports.load_input(args.dataset.read_bytes()) if args.dataset else None
            result = compare(load_captures(capture_raw), data)
        print(json.dumps(result, indent=2, allow_nan=False))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
