"""Replay approved local NQ=F weekly bars under the #914 oversold rule."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from datetime import date, datetime, timedelta
from pathlib import Path

from . import nq_weekly_research as nq
from . import nq_weekly_signal as signal


def _inconsistent(row: dict) -> bool:
    """A bar whose close/open lies outside its own low-high range (e.g. Yahoo's quarterly settlement close)."""
    prices = [row.get(name) for name in ("open", "high", "low", "close")]
    if any(type(value) not in (int, float) or not math.isfinite(value) or value <= 0 for value in prices):
        return False                 # left for nq._closed to reject as a malformed bar
    opened, high, low, close = prices
    return not low <= min(opened, close) <= max(opened, close) <= high


def _mondays(rows: list) -> list[date]:
    mondays: list[date] = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("at"), str):
            raise TypeError("every weekly bar must have an ISO at label")
        monday = nq._monday(row["at"])
        if mondays and monday <= mondays[-1]:
            raise ValueError("weekly bars must be unique and in ascending order")
        mondays.append(monday)
    return mondays


def report(rows: list[dict], as_of: datetime, settings: dict, *, drop_inconsistent: bool = False) -> dict:
    """Replay independent contiguous runs and retain gaps in the coverage.

    ``drop_inconsistent`` removes bars whose OHLC contradict each other instead of failing: each removed
    week becomes a gap (its neighbours rewarm separately) and is listed in ``dropped_inconsistent_weeks``.
    Only confirmed weeks with positive finite prices are dropped; malformed, duplicate or misordered input still
    fails. ``input_weeks`` counts the dropped rows, while ``first_input_week``/``last_input_week`` and
    ``missing_ranges`` describe the kept rows.
    """
    if as_of.utcoffset() is None:
        raise ValueError("as_of must include a UTC offset")
    if not isinstance(rows, list):
        raise TypeError("input must be a JSON array of weekly OHLC records")
    rules = signal.validate_settings(settings)
    local_day = as_of.astimezone(nq.NY).date()
    latest = local_day - timedelta(days=local_day.weekday())
    if as_of < signal._confirmed_at(latest):
        latest -= nq.WEEK
    dropped: list[str] = []
    if drop_inconsistent:
        # Validate labels and order on the full input first so a drop never hides a duplicate or a misordered week.
        mondays = _mondays(rows)
        kept = []
        for row, monday in zip(rows, mondays):
            if monday <= latest and _inconsistent(row):   # forming weeks are not validated, so never dropped
                dropped.append(monday.isoformat())
            else:
                kept.append(row)
        rows = kept

    runs: list[list[dict]] = []
    gaps: list[dict] = []
    previous: date | None = None
    first: date | None = None
    ignored = 0
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("at"), str):
            raise TypeError("every weekly bar must have an ISO at label")
        monday = nq._monday(row["at"])
        if previous is not None and monday <= previous:
            raise ValueError("weekly bars must be unique and in ascending order")
        if first is None:
            first = monday
        if previous is None or monday - previous != nq.WEEK:
            runs.append([])
            if previous is not None:
                start = previous + nq.WEEK
                end = min(monday - nq.WEEK, latest)
                if start <= end:
                    gaps.append({"first_week": start.isoformat(), "last_week": end.isoformat(),
                                 "weeks": (end - start) // nq.WEEK + 1})
        runs[-1].append({**row, "at": monday.isoformat()})
        ignored += monday > latest
        previous = monday

    segments, edges, unconfirmed = [], [], []
    for run in runs:
        tail = date.fromisoformat(run[-1]["at"])
        if tail <= latest:
            unconfirmed.append(tail.isoformat())
        # Each counted week needs its own close and the adjacent next week's label.
        eligible = [bar for bar in run[:-1] if date.fromisoformat(bar["at"]) <= latest]
        if not eligible:
            continue
        bars = nq._closed(eligible, as_of)
        markers, study = signal._replay(
            signal._Weekly(None, bars, None, None), *signal._series(bars), rules, len(bars),
        )
        segments.append(study["coverage"])
        edges.extend(marker for marker in markers if marker["edge"])

    prior = [marker["prior_drawdown_pct"] for marker in edges if marker["prior_drawdown_pct"] is not None]
    return {
        "ticker": signal.TICKER,
        "method_version": signal.METHOD_VERSION,
        "as_of": as_of.isoformat(),
        "settings": rules,
        "coverage": {
            "input_weeks": len(rows) + len(dropped),
            "dropped_inconsistent_weeks": dropped,
            "first_input_week": first.isoformat() if first else None,
            "last_input_week": previous.isoformat() if previous else None,
            "first_confirmed_week": segments[0]["first_week"] if segments else None,
            "last_confirmed_week": segments[-1]["last_week"] if segments else None,
            "confirmed_weeks": sum(segment["confirmed_weeks"] for segment in segments),
            "missing_weeks": sum(gap["weeks"] for gap in gaps),
            "missing_ranges": gaps,
            "weeks_without_next_label": unconfirmed,
            "after_confirmation_cutoff_weeks": ignored,
            "unverified_signal_weeks": sum(segment["unverified_weeks"] for segment in segments),
            "edge_sample_count": len(edges),
            "segments": segments,
        },
        "prior_drawdown": {
            "threshold_pct": nq.SEVERE_PCT,
            "observed_count": len(prior),
            "unverified_count": len(edges) - len(prior),
            "severe_count": sum(value >= nq.SEVERE_PCT for value in prior),
        },
        "horizons": {f"{horizon}w": signal._outcomes(edges, horizon) for horizon in signal.HORIZONS},
        "edges": [{"week": marker["week"]["start"], "prior_drawdown_pct": marker["prior_drawdown_pct"],
                   "follow_up": marker["follow_up"]} for marker in edges],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bars", type=Path, help="approved local JSON array of NQ=F weekly OHLC records")
    parser.add_argument("--as-of", required=True, help="ISO timestamp with UTC offset")
    parser.add_argument("--settings", type=Path, help="optional local JSON file with the complete #914 settings")
    parser.add_argument("--drop-inconsistent", action="store_true",
                        help="treat bars with contradictory OHLC as missing weeks instead of failing")
    args = parser.parse_args()
    try:
        raw = args.bars.read_bytes()
        rules = json.loads(args.settings.read_bytes()) if args.settings else signal.DEFAULT_SETTINGS
        result = report(json.loads(raw), nq._aware(args.as_of), rules, drop_inconsistent=args.drop_inconsistent)
        result["input_sha256"] = hashlib.sha256(raw).hexdigest()
        print(json.dumps(result, allow_nan=False, indent=2))
    except (OSError, TypeError, ValueError, ArithmeticError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
