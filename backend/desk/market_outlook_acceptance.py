"""Compare local market outlook observations against independently prepared checkpoints."""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from .market_outlook import MarketOutlook, Status
from .market_outlook_observations import Direction, ObservationArchive, _timestamp, _unique_object

Stamp = Annotated[datetime, BeforeValidator(_timestamp)]
Number = Annotated[float, Field(strict=True, allow_inf_nan=False)]


class _Schema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Release(_Schema):
    session: date
    observed_at: Stamp
    published_at: Stamp
    revised_at: Stamp | None
    fetched_at: Stamp


class _ExpectedEvidence(_Schema):
    source: str | None
    unit: Literal["%", "bps"]
    value: Number | None
    direction: Direction | None
    status: Status
    reason: str | None
    release: _Release | None


class _Checkpoint(_Schema):
    as_of: Stamp
    breadth: _ExpectedEvidence
    credit_spread: _ExpectedEvidence


class _Reference(_Schema):
    checkpoints: list[_Checkpoint] = Field(min_length=1)


async def _compare(archive: ObservationArchive, reference: _Reference) -> dict:
    checkpoints = []
    matched = True
    for checkpoint in reference.checkpoints:
        as_of = checkpoint.as_of
        # The same service as the API, with only the local archive supplied as a source.
        result = await MarketOutlook(observations=archive, clock=lambda as_of=as_of: as_of).read()
        evidence = {item["id"]: item for item in result["regime"]["evidence"]}
        measures = {}
        for metric in ("breadth", "credit_spread"):
            series = getattr(archive, metric)
            row = series.latest(as_of) if series is not None else None
            actual = {key: evidence[metric][key] for key in ("unit", "value", "direction", "status", "reason")}
            actual["source"] = series.source if series is not None else None
            actual["release"] = {key: getattr(row, key) for key in _Release.model_fields} if row else None
            expected = getattr(checkpoint, metric).model_dump()
            differences = {key: {"expected": expected[key], "actual": value} for key, value in actual.items()
                           if expected[key] != value}
            matched = matched and not differences
            measures[metric] = {"actual": actual, "differences": differences}
        checkpoints.append({"as_of": as_of, "measures": measures})
    return {"status": "matched" if matched else "mismatch", "checkpoints": checkpoints}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    args = parser.parse_args(argv)
    kind = "archive"
    try:
        archive = ObservationArchive.load(args.archive)
        kind = "reference"
        with args.reference.open(encoding="utf-8") as file:
            reference = _Reference.model_validate(json.load(file, object_pairs_hook=_unique_object))
        report = asyncio.run(_compare(archive, reference))
    except OSError:
        print(json.dumps({"status": "invalid", "reason": f"{kind}_unavailable"}))
        return 2
    except (ValueError, OverflowError, RecursionError):
        print(json.dumps({"status": "invalid", "reason": f"invalid_{kind}"}))
        return 2
    print(json.dumps(report, indent=2, allow_nan=False, default=lambda stamp: stamp.isoformat()))
    return int(report["status"] == "mismatch")


if __name__ == "__main__":
    raise SystemExit(main())
