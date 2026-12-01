"""Compare approved sector prewarm timings without reading runtime logs or calling the API."""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

LIMIT_MS = 2_000
PHASES = ("restart_first", "steady", "unknown")
STAGES = ("lock_ms", "bars_ms", "view_ms", "origin_max_ms")
COUNTS = ("bar_hits", "recent_calls", "full_calls", "restored",
          "origin_errors", "origin_empty", "reused_failures")
_MAX_BYTES = 1024 * 1024


def _milliseconds(value: object) -> int | float:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("invalid duration")
    return value


def _stage_rows(rows: list[dict]) -> dict[str, dict]:
    stages: dict[str, dict] = {}
    for row in rows:
        market = row["market"]
        if market not in ("kr", "us") or market in stages:
            raise ValueError("invalid or duplicate market")
        values = {key: _milliseconds(row[key]) for key in STAGES if key in row}
        for key in COUNTS:
            if key in row:
                count = row[key]
                if type(count) is not int or count < 0:
                    raise ValueError("invalid counter")
                values[key] = count
        if "complete" in row:
            if type(row["complete"]) is not bool:
                raise ValueError("invalid completeness flag")
            values["complete"] = row["complete"]
        stages[market] = values
    return stages


def _timing(sector_job: str | None, queue_ms: float | None, failed_ms: float | None) -> dict:
    if sector_job is not None and (not isinstance(sector_job, str) or not sector_job):
        raise ValueError("invalid sectors job")
    match = re.fullmatch(r"([0-9]+)ms", sector_job or "")
    if failed_ms is not None and (match or not sector_job):
        raise ValueError("failure duration requires a failed sectors job")
    total = int(match[1]) if match else failed_ms
    if total is not None and queue_ms is not None and queue_ms > total:
        raise ValueError("sectors queue exceeds job duration")
    elapsed = None if total is None or queue_ms is None else total - queue_ms
    if not match:
        result = {"timing": "job_error" if sector_job else "unobserved", "sector_ms": None,
                  "queue_ms": queue_ms, "worker_elapsed_ms": elapsed, "threshold_attribution": "unobserved"}
        if total is not None:
            result["failure_elapsed_ms"] = total
        return result
    if total <= LIMIT_MS:
        timing, attribution = "within_limit", "within_limit"
    elif elapsed is None:
        timing, attribution = "over_limit", "queue_unobserved"
    elif elapsed > LIMIT_MS:
        timing, attribution = "over_limit", "worker_elapsed_over_limit"
    else:
        timing, attribution = "over_limit", "queue_crossed_limit"
    return {"timing": timing, "sector_ms": total, "queue_ms": queue_ms, "worker_elapsed_ms": elapsed,
            "threshold_attribution": attribution}


def review(bundle: dict) -> dict:
    build = bundle["build"]
    if not re.fullmatch(r"[0-9a-f]{7,40}", build):
        raise ValueError("expected the observed build fingerprint")
    passes = bundle["passes"]
    if not isinstance(passes, list) or not passes:
        raise ValueError("expected a nonempty pass list")
    seen = set()
    reports = []
    counts = {phase: Counter() for phase in PHASES}
    for sample in passes:
        phase = sample["phase"]
        prewarm = sample["prewarm"]
        at = datetime.fromisoformat(prewarm["at"])
        if phase not in PHASES or at.utcoffset() is None or at in seen:
            raise ValueError("invalid phase, timestamp or duplicate pass")
        seen.add(at)
        queued = prewarm.get("queued", {}).get("sectors")
        queue_ms = None if queued is None else _milliseconds(queued)
        capture_complete = sample.get("rebuild_capture_complete", False)
        rows = sample.get("rebuilds", [])
        if type(capture_complete) is not bool or not isinstance(rows, list):
            raise ValueError("invalid rebuild capture")
        stages = _stage_rows(rows)
        complete_capture = capture_complete and all(
            all(key in values for key in (*STAGES, "complete")) for values in stages.values()
        )
        failure = prewarm.get("failed_ms", {}).get("sectors")
        failed_ms = None if failure is None else _milliseconds(failure)
        timing = _timing(prewarm.get("jobs", {}).get("sectors"), queue_ms, failed_ms)
        counts[phase][timing["timing"]] += 1
        reports.append({"at": at.astimezone(UTC).isoformat(), "phase": phase, **timing,
                        "stage_coverage": "complete" if complete_capture else "partial", "stages": stages})
    return {"build": build, "limit_ms": LIMIT_MS, "by_phase": counts, "passes": reports}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        with args.input.open("rb") as stream:
            raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError("evidence file exceeds size limit")
        result = review(json.loads(raw))
    except (AttributeError, KeyError, OSError, OverflowError, RecursionError, TypeError, ValueError):
        print("invalid prewarm evidence")
        return 2
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
