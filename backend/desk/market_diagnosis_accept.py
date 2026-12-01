"""Check a staged market diagnosis snapshot against an approved same-session reference."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

from pydantic import Field, StrictBool, StrictFloat, StrictInt, StrictStr

from .market_diagnosis import (
    MARKETS,
    SNAPSHOT_BYTES,
    BreadthWeek,
    FiniteModel,
    Index,
    InvalidExport,
    Snapshot,
    Week,
    WeekCounts,
    _baseline,
    _decode_export_line,
    _monday,
    _sessions,
    publish,
    recovery_path,
    save_recovery,
)

_REFERENCE_BYTES = 64 * 1024
_DISPLAY_TOLERANCE = 0.005000000001


class Approval(FiniteModel):
    record: StrictStr
    app_display: StrictBool
    breadth_source: StrictStr
    pbr_source: StrictStr


class ReferenceDay(FiniteModel):
    date: date
    eligible_members: StrictInt = Field(ge=0)
    sample_size: StrictInt = Field(ge=0)
    highs: StrictInt = Field(ge=0)
    lows: StrictInt = Field(ge=0)
    pbr: StrictFloat | None = None


class Reference(FiniteModel):
    version: Literal[1]
    index: Index
    as_of: date
    source: StrictStr
    approval: Approval
    pbr_unit: StrictStr
    baseline_start: date
    baseline_weeks: StrictInt = Field(ge=0)
    days: list[ReferenceDay] = Field(max_length=7)


def _read(path: Path, limit: int) -> bytes:
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise InvalidExport("input_too_large")
    return raw


def _reference_weeks(reference: Reference, days: list[date], week: date) -> tuple[BreadthWeek, Week]:
    future = _sessions(MARKETS[reference.index], reference.as_of + timedelta(days=1), week + timedelta(days=6))
    counts = WeekCounts(expected=len(days), partial=bool(future))
    for row in reference.days:
        counts.eligible_members += row.eligible_members
        counts.sample_size += row.sample_size
        if not 0 <= max(row.highs, row.lows) <= row.sample_size <= row.eligible_members:
            raise InvalidExport("invalid_reference_counts")
        if row.sample_size:
            counts.high_pcts.append(row.highs / row.sample_size * 100)
            counts.low_pcts.append(row.lows / row.sample_size * 100)
            counts.breadth_at = row.date
        if row.pbr is not None and row.pbr > 0:
            counts.pbrs.append(row.pbr)
            counts.pbr_at = row.date
    return counts.breadth(week), counts.pbr(week)


def _compare_week(candidate: Week | None, expected: Week, as_of: date) -> str:
    if candidate is None or candidate.value is None or candidate.as_of != as_of:
        return "snapshot_observation_missing"
    if expected.value is None or expected.coverage.observed_days != expected.coverage.expected_days:
        return "reference_observation_missing"
    if (candidate.week, candidate.partial, candidate.coverage) != (expected.week, expected.partial, expected.coverage):
        return "coverage_mismatch"
    if isinstance(candidate, BreadthWeek) and isinstance(expected, BreadthWeek):
        if (candidate.sample_size, candidate.eligible_members) != (expected.sample_size, expected.eligible_members):
            return "sample_count_mismatch"
        if any(actual is None or abs(actual - target) > _DISPLAY_TOLERANCE
               for actual, target in ((candidate.high_pct, expected.high_pct), (candidate.low_pct, expected.low_pct))):
            return "value_mismatch"
    return "match" if math.isclose(candidate.value, expected.value, rel_tol=0, abs_tol=_DISPLAY_TOLERANCE) else (
        "value_mismatch"
    )


def decide(snapshot: Snapshot, reference: Reference, index: Index) -> dict:
    """Select a single index only after both current-week metrics pass."""
    report = {"index": index, "as_of": snapshot.as_of.isoformat(), "display_allowed": False}
    if snapshot.index != index or reference.index != index:
        return {**report, "reason": "index_mismatch"}
    if snapshot.as_of != reference.as_of:
        return {**report, "reason": "as_of_mismatch"}
    approval = reference.approval
    if not approval.app_display or not approval.record.strip() or not reference.source.strip():
        return {**report, "reason": "display_approval_missing"}
    if (not approval.breadth_source.strip() or not approval.pbr_source.strip()
            or (snapshot.breadth_source, snapshot.pbr_source) != (approval.breadth_source, approval.pbr_source)):
        return {**report, "reason": "source_mismatch"}
    if reference.pbr_unit != "x":
        return {**report, "reason": "pbr_unit_mismatch"}

    week = _monday(reference.as_of)
    days = _sessions(MARKETS[index], week, reference.as_of)
    if not days or days[-1] != reference.as_of or [row.date for row in reference.days] != days:
        return {**report, "reason": "reference_session_mismatch"}
    breadth, pbr = _reference_weeks(reference, days, week)
    results = {}
    for label, series, expected in (("breadth", snapshot.breadth, breadth), ("pbr", snapshot.pbr, pbr)):
        point = series[-1] if series else None
        results[label] = _compare_week(point, expected, reference.as_of)
    baseline = _baseline(snapshot)
    results["pbr_baseline"] = ("match" if (baseline.start, baseline.count) ==
                               (reference.baseline_start, reference.baseline_weeks) else "baseline_sample_mismatch")
    allowed = all(result == "match" for result in results.values())
    return {**report, "display_allowed": allowed, "approval_ref": approval.record,
            "reference_source": reference.source, "comparisons": results,
            "reference_samples": {"eligible_members": breadth.eligible_members, "breadth": breadth.sample_size,
                                  "pbr_days": pbr.coverage.observed_days, "baseline_weeks": reference.baseline_weeks}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", choices=tuple(MARKETS), required=True)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--out", type=Path, help="Write an accepted snapshot to this explicit local path")
    args = parser.parse_args(argv)
    try:
        if args.out is not None:
            targets = {args.out.resolve(), recovery_path(args.out).resolve()}
            if targets & {args.snapshot.resolve(), args.reference.resolve()}:
                raise InvalidExport("output_overlaps_input")
        raw = _read(args.snapshot, SNAPSHOT_BYTES)
        snapshot = Snapshot.model_validate(_decode_export_line(raw.decode("utf-8")))
        ref = _read(args.reference, _REFERENCE_BYTES)
        reference = Reference.model_validate(_decode_export_line(ref.decode("utf-8")))
        result = decide(snapshot, reference, args.index)
        result["snapshot_sha256"] = hashlib.sha256(raw).hexdigest()
        result["reference_sha256"] = hashlib.sha256(ref).hexdigest()
        if result["display_allowed"] and args.out is not None:
            publish(snapshot, args.out)
            result["recovery_saved"] = save_recovery(snapshot, args.out)
    except InvalidExport as exc:
        print(json.dumps({"display_allowed": False, "reason": str(exc)}))
        return 2
    except (OSError, OverflowError, RecursionError, RuntimeError, TypeError, ValueError):
        print(json.dumps({"display_allowed": False, "reason": "invalid_input_or_output"}))
        return 2
    print(json.dumps(result, indent=2, allow_nan=False))
    return int(not result["display_allowed"])


if __name__ == "__main__":
    raise SystemExit(main())
