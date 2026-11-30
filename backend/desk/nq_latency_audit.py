"""Audit the NQ alert's two-minute delivery criterion from normalized local evidence."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import nq_fast, nq_watch

ACCEPTANCE = timedelta(seconds=120)
CLOCKS = ("movement_at", "source_at", "observed_at", "judged_at", "received_at")


@dataclass(frozen=True)
class BarEvidence:
    start_at: datetime
    confirmed_at: datetime | None


@dataclass(frozen=True)
class Attempt:
    event_id: str
    source: str
    movement_at: datetime | None
    source_at: datetime | None
    observed_at: datetime | None
    judged_at: datetime | None
    received_at: datetime | None
    bar: BarEvidence | None


def _object(value, fields: set[str], path: str) -> dict:
    if not isinstance(value, dict) or value.keys() != fields:
        raise ValueError(f"{path}: expected fields {', '.join(sorted(fields))}")
    return value


def _utc(value, path: str) -> datetime | None:
    if value is None:
        return None
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.utcoffset() is not None:
            return stamp.astimezone(UTC)
    except (TypeError, ValueError, OverflowError):
        pass
    raise ValueError(f"{path}: expected an ISO timestamp with a UTC offset or null")


def _attempt(value, path: str) -> Attempt:
    row = _object(value, {"event_id", "source", "bar", *CLOCKS}, path)
    event_id, source = row["event_id"], row["source"]
    if (not isinstance(event_id, str) or not event_id or event_id != event_id.strip()
            or not event_id.isprintable() or not isinstance(source, str) or source not in nq_watch.SOURCE_NAMES):
        raise ValueError(f"{path}: a normalized event ID and known source are required")
    stamps = {key: _utc(row[key], f"{path}.{key}") for key in CLOCKS}
    bar = None
    if row["bar"] is not None:
        item = _object(row["bar"], {"start_at", "confirmed_at"}, f"{path}.bar")
        start = _utc(item["start_at"], f"{path}.bar.start_at")
        if start is None:
            raise ValueError(f"{path}.bar.start_at: a bar start is required")
        bar = BarEvidence(start, _utc(item["confirmed_at"], f"{path}.bar.confirmed_at"))
    return Attempt(event_id=event_id, source=source, bar=bar, **stamps)


def _bar_details(attempt: Attempt) -> tuple[datetime | None, bool]:
    if attempt.bar is None:
        return None, False
    start = attempt.bar.start_at
    span = nq_watch.BAR if attempt.source == "yahoo" else nq_fast.STEP
    session = nq_watch._session_start(start)
    first = nq_watch.cme_open(start) and session == start and session.weekday() == 6
    return start + span, first


def _evidence_problem(attempt: Attempt, bar_end: datetime | None) -> dict | None:
    needed = [key for key in CLOCKS[:-1] if getattr(attempt, key) is None]
    if attempt.source == "yahoo" and attempt.bar is None:
        needed.append("bar")
    if needed:
        return {"status": "missing_evidence", "fields": needed}
    movement, source = attempt.movement_at, attempt.source_at
    observed, judged, received = attempt.observed_at, attempt.judged_at, attempt.received_at
    if bar_end is not None:
        confirmed = attempt.bar.confirmed_at
        if confirmed is None or not bar_end <= confirmed <= observed:
            return {"status": "unconfirmed_bar"}
        if source != bar_end:
            return {"status": "bar_source_time_mismatch"}
    if not source <= observed <= judged or movement > judged or (received is not None and received < judged):
        return {"status": "invalid_timeline"}
    source_start = attempt.bar.start_at if attempt.bar is not None else source
    source_last = source if bar_end is None else bar_end - timedelta(microseconds=1)
    if not all(nq_watch.cme_open(at) for at in (movement, source_start, source_last)):
        return {"status": "outside_cme_session"}
    stale = nq_watch.STALE_SEC if attempt.source == "yahoo" else nq_fast.FRESH_SEC
    if judged - source > timedelta(seconds=stale):
        return {"status": "stale_source", "source_age_seconds": (judged - source).total_seconds()}
    if received is None:
        return {"status": "missing_evidence", "fields": ["received_at"]}
    return None


def _audit_attempt(attempt: Attempt) -> dict:
    end, first = _bar_details(attempt)
    row = {"event_id": attempt.event_id, "source": attempt.source,
           **{key: getattr(attempt, key) for key in CLOCKS},
           "bar_start_at": attempt.bar.start_at if attempt.bar is not None else None,
           "bar_confirmed_at": attempt.bar.confirmed_at if attempt.bar is not None else None,
           "bar_end": end, "weekend_reopen_first_bar": first}
    problem = _evidence_problem(attempt, end)
    if problem is not None:
        return {**row, **problem}
    elapsed = attempt.received_at - attempt.movement_at
    return {**row, "status": "within_window" if elapsed <= ACCEPTANCE else "late",
            "seconds": {
                "movement_to_receipt": elapsed.total_seconds(),
                "source_to_observation": (attempt.observed_at - attempt.source_at).total_seconds(),
                "observation_to_judgment": (attempt.judged_at - attempt.observed_at).total_seconds(),
                "judgment_to_receipt": (attempt.received_at - attempt.judged_at).total_seconds(),
            }}


def audit(value) -> dict:
    document = _object(value, {"schema_version", "kind", "evidence", "events"}, "input")
    if type(document["schema_version"]) is not int or document["schema_version"] != 1:
        raise ValueError("schema_version: expected 1")
    kind, evidence, raw = document["kind"], document["evidence"], document["events"]
    if (kind not in ("synthetic", "approved") or not isinstance(evidence, str) or not evidence.strip()
            or not isinstance(raw, list)):
        raise ValueError("input: expected kind, evidence ID and events array")
    attempts = [_attempt(value, f"events[{i}]") for i, value in enumerate(raw)]
    movements = {}
    for attempt in attempts:
        movement = attempt.movement_at
        if movement is not None and movements.setdefault(attempt.event_id, movement) != movement:
            raise ValueError("conflicting movement timestamps for one event ID")

    rows = [_audit_attempt(attempt) for attempt in attempts]
    observed_receipts = sorted(
        (i for i, row in enumerate(rows) if row["status"] in ("within_window", "late")),
        key=lambda i: rows[i]["received_at"],
    )
    first_by_event = {}
    for i in observed_receipts:
        row = rows[i]
        first = first_by_event.setdefault(row["event_id"], i)
        if first != i:
            row.update(status="duplicate_receipt", first_receipt_row=first + 1)
    return {"schema_version": 1, "kind": kind, "evidence": evidence,
            "criterion_seconds": int(ACCEPTANCE.total_seconds()), "attempts": rows}


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON field")
        value[key] = item
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="normalized UTF-8 JSON file")
    args = parser.parse_args()
    try:
        with args.input.open(encoding="utf-8") as file:
            result = audit(json.load(file, object_pairs_hook=_unique_object))
        print(json.dumps(result, indent=2, allow_nan=False, default=datetime.isoformat))
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
