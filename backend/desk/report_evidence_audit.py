"""Audit scheduled desk report generation and device receipts using local evidence."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from . import market_calendar, report_plan

KST = market_calendar.KST
STREAMS = {"generation", "receipts", "attempts"}
ATTEMPT_OUTCOMES = {"made", "failed", "busy", "none"}


def _object(value, fields: set[str], path: str) -> dict:
    if not isinstance(value, dict) or value.keys() != fields:
        raise ValueError(f"{path}: expected fields {', '.join(sorted(fields))}")
    return value


def _label(value, path: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or not value.isprintable():
        raise ValueError(f"{path}: expected a nonempty printable identifier")
    return value


def _date(value, path: str) -> date:
    try:
        day = date.fromisoformat(value)
        if day.isoformat() == value:
            return day
    except (TypeError, ValueError):
        pass
    raise ValueError(f"{path}: expected a KST date (YYYY-MM-DD)")


def _timestamp(value, path: str) -> datetime:
    try:
        at = datetime.fromisoformat(value)
        if at.utcoffset() is not None:
            return at.astimezone(UTC)
    except (TypeError, ValueError, OverflowError):
        pass
    raise ValueError(f"{path}: expected an ISO timestamp with a UTC offset")


def _records(data, key: str, fields: set[str], identity: str, as_of: datetime, diagnostics: list[dict]) -> list[dict]:
    raw = data[key]
    if not isinstance(raw, list):
        raise ValueError(f"{key}: expected an array")  # noqa: TRY004 - a malformed input document
    seen = {}
    for i, value in enumerate(raw):
        path = f"{key}[{i}]"
        row = _object(value, fields, path)
        parsed = {"at": _timestamp(row["at"], f"{path}.at")}
        for field in fields - {"at"}:
            optional = key == "generation" and field == "slot"
            parsed[field] = None if optional and row[field] is None else _label(row[field], f"{path}.{field}")
        if parsed["at"] > as_of:
            raise ValueError(f"{path}.at: evidence is after as_of")
        if key == "generation" and parsed["kind"] not in report_plan.KIND_KO:
            raise ValueError(f"{path}.kind: expected daily, weekly or next_week")
        if key == "attempts" and parsed["outcome"] not in ATTEMPT_OUTCOMES:
            raise ValueError(f"{path}.outcome: expected made, failed, busy or none")
        identifier = parsed[identity]
        if identifier in seen:
            if seen[identifier] != parsed:
                raise ValueError(f"{path}: conflicting records for the same ID")
            diagnostics.append({"input": path, "code": "duplicate_evidence_row"})
        else:
            seen[identifier] = parsed
    return sorted(seen.values(), key=lambda row: (row["at"], row[identity]))


def _slots(first: date, last: date) -> dict[str, report_plan.Slot]:
    base = datetime.combine(first, time(), KST)
    # The previous US session can have its due time on the first KST date.
    possible = report_plan.slots(base, back_days=1, ahead_days=(last - first).days)
    return {slot.key: slot for slot in possible if first <= slot.due.astimezone(KST).date() <= last}


def _by_slot(records, slots, diagnostics, stream: str) -> dict[str, list[dict]]:
    output = defaultdict(list)
    for record in records:
        key = record["slot"]
        slot = slots.get(key)
        issue = None
        if key is None:
            issue = "manual_report"
        elif slot is None:
            issue = "slot_not_in_scope"
        elif record["at"] < slot.due:
            issue = "before_slot_due"
        elif stream == "generation" and record["kind"] != slot.kind:
            issue = "report_kind_mismatch"
        if issue:
            identity = "report_id" if stream == "generation" else "attempt_id"
            diagnostics.append({"stream": stream, identity: record[identity], "code": issue})
        else:
            output[key].append(record)
    return output


def _by_report(receipts, accepted, known, diagnostics) -> dict[str, list[dict]]:
    output = defaultdict(list)
    for receipt in receipts:
        report_id = receipt["report_id"]
        report = accepted.get(report_id)
        if report is None:
            issue = "receipt_for_excluded_report" if report_id in known else "receipt_unknown_report"
        elif receipt["at"] < report["at"]:
            issue = "receipt_before_generation"
        else:
            output[report_id].append(receipt)
            continue
        diagnostics.append({"receipt_id": receipt["receipt_id"], "code": issue})
    return output


def _count_status(count: int, complete: bool, absent: str) -> str:
    if count > 1:
        return "duplicate"
    if count:
        return "single" if complete else "observed"
    return absent if complete else "unverified"


def _slot_row(slot, generation, attempts, receipts, coverage, as_of) -> dict:
    due_day = slot.due.astimezone(KST).date()
    if as_of < slot.due:
        generation_status = "not_due"
    else:
        absent = "pending" if as_of <= slot.due + report_plan.STALE else "missing"
        generation_status = _count_status(len(generation), coverage["generation"], absent)
    delivery = []
    for report in generation:
        records = receipts.get(report["report_id"], [])
        delivery.append({"report_id": report["report_id"],
                         "status": _count_status(len(records), coverage["receipts"], "missing_at_cutoff"),
                         "records": [{**record, "received_date_kst": record["at"].astimezone(KST).date().isoformat()}
                                     for record in records]})
    retried = any(record["outcome"] != "made" and record["at"] < attempts[-1]["at"] for record in attempts)
    attempt_status = ("retried" if retried else "multiple_attempts" if len(attempts) > 1 else "observed" if attempts else
                      "not_observed" if coverage["attempts"] else "unverified")
    return {"slot": slot.key, "kind": slot.kind, "due_kst": slot.due.astimezone(KST),
            "due_date_kst": due_day.isoformat(),
            "generation": {"status": generation_status, "records": [
                {**record, "created_date_kst": record["at"].astimezone(KST).date().isoformat(),
                 "created_after_retry_window": record["at"] > slot.due + report_plan.STALE}
                for record in generation
            ]},
            "receipts": delivery,
            "attempts": {"status": attempt_status, "records": attempts}}


def audit(value) -> dict:
    data = _object(value, {"schema_version", "kind", "evidence", "recipient_scope", "start_date_kst",
                           "end_date_kst", "as_of", "coverage", *STREAMS}, "input")
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise ValueError("schema_version: expected 1")
    if data["kind"] not in ("approved", "synthetic"):
        raise ValueError("kind: expected approved or synthetic")
    evidence = _label(data["evidence"], "evidence")
    recipient = _label(data["recipient_scope"], "recipient_scope")
    first = _date(data["start_date_kst"], "start_date_kst")
    last = _date(data["end_date_kst"], "end_date_kst")
    if first > last:
        raise ValueError("start_date_kst must not follow end_date_kst")
    as_of = _timestamp(data["as_of"], "as_of")
    coverage = _object(data["coverage"], STREAMS, "coverage")
    if any(type(value) is not bool for value in coverage.values()):
        raise ValueError("coverage values must be booleans")
    diagnostics = []
    generation = _records(data, "generation", {"report_id", "slot", "kind", "at"}, "report_id", as_of, diagnostics)
    attempts = _records(data, "attempts", {"attempt_id", "slot", "outcome", "at"}, "attempt_id", as_of, diagnostics)
    receipts = _records(data, "receipts", {"receipt_id", "report_id", "at"}, "receipt_id", as_of, diagnostics)
    slots = _slots(first, last)
    generated = _by_slot(generation, slots, diagnostics, "generation")
    tried = _by_slot(attempts, slots, diagnostics, "attempts")
    known = {report["report_id"] for report in generation}
    accepted = {record["report_id"]: record for rows in generated.values() for record in rows}
    received = _by_report(receipts, accepted, known, diagnostics)
    rows = [_slot_row(slot, generated.get(key, []), tried.get(key, []), received, coverage, as_of)
            for key, slot in slots.items()]
    scheduled = {row["due_date_kst"] for row in rows}
    days = [(first + timedelta(days=offset)).isoformat() for offset in range((last - first).days + 1)]
    return {"schema_version": 1, "kind": data["kind"], "evidence": evidence, "recipient_scope": recipient,
            "as_of": as_of, "coverage": coverage, "dates_without_slots": [day for day in days if day not in scheduled],
            "slots": rows, "diagnostics": diagnostics}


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
