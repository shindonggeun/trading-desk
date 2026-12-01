"""Check a redacted Windows Codex team acceptance summary without opening a session."""

import argparse
import json
from datetime import datetime
from pathlib import Path

SOURCES = {"cli", "vscode"}
ACK_SEQUENCE = ["received", "started", "completed"]
MAX_SUMMARY_BYTES = 1024 * 1024


class Unverified(ValueError):
    """The supplied summary lacks a required observation."""


def field(row, key, kind, path):
    value = row.get(key) if isinstance(row, dict) else None
    if type(value) is not kind or (kind is str and not value.strip()):
        raise Unverified(f"{path}.{key}")
    return value


def timestamp(row, key, path):
    value = field(row, key, str, path)
    try:
        if "T" in value:
            stamp = datetime.fromisoformat(value)
            if stamp.utcoffset() is not None:
                return stamp
    except ValueError:
        pass
    raise Unverified(f"{path}.{key}")


def source(row, path):
    value = field(row, "source", str, path)
    if value not in SOURCES:
        raise Unverified(f"{path}.source")
    return value


def matching_id(row, name, other_names, path, issues):
    identifier = field(row, name, str, path)
    for key in other_names:
        if field(row, key, str, path) != identifier:
            issues.append(f"{path}.{key}")
    return identifier


def check_summary(data):
    kind = field(data, "kind", str, "summary")
    if kind not in ("synthetic", "observed"):
        raise Unverified("summary.kind")
    if field(data, "schema_version", int, "summary") != 1:
        raise Unverified("summary.schema_version")
    if field(data, "platform", str, "summary") != "windows":
        raise Unverified("summary.platform")
    for key in ("disposable_windows_confirmed", "isolated_state_confirmed"):
        if field(data, key, bool, "summary") is not True:
            raise Unverified(f"summary.{key}")

    supervisor = field(data, "supervisor", dict, "summary")
    owner = field(supervisor, "thread_id", str, "supervisor")
    turn = field(supervisor, "turn_id", str, "supervisor")
    start = timestamp(supervisor, "started_at", "supervisor")
    finish = timestamp(supervisor, "finished_at", "supervisor")
    observed_until = timestamp(supervisor, "observed_until", "supervisor")
    if not start < finish < observed_until:
        raise Unverified("supervisor.observation_window")

    issues = []
    for key in ("report_items_in_turn", "new_report_turns"):
        count = field(supervisor, key, int, "supervisor")
        if count < 0:
            raise Unverified(f"supervisor.{key}")
        if count:
            issues.append(f"supervisor.{key}")

    workers = field(data, "workers", list, "summary")
    reports = field(data, "reports", list, "summary")
    if len(workers) != 2 or len(reports) != 2:
        raise Unverified("summary.worker_or_report_count")
    threads, modes = set(), set()
    client_sources, observed_turns = {source(supervisor, "supervisor")}, {turn}
    message_ids = []
    for index, worker in enumerate(workers):
        path = f"workers[{index}]"
        thread_id = matching_id(worker, "thread_id", ("target_thread_id",), path, issues)
        if thread_id == owner or thread_id in threads:
            issues.append(f"{path}.thread_id")
        threads.add(thread_id)
        client_sources.add(source(worker, path))

        message_ids.append(matching_id(worker, "message_id", ("displayed_id", "inbox_id", "ack_id"), path, issues))
        mode = field(worker, "before_status", str, path)
        if mode not in ("idle", "active"):
            raise Unverified(f"{path}.before_status")
        modes.add(mode)
        receipt = field(worker, "receipt_turn_id", str, path)
        if receipt in observed_turns:
            issues.append(f"{path}.receipt_turn_id")
        observed_turns.add(receipt)
        if receipt != field(worker, "displayed_turn_id", str, path):
            issues.append(f"{path}.displayed_turn_id")
        if mode == "active" and receipt != field(worker, "prior_turn_id", str, path):
            issues.append(f"{path}.prior_turn_id")
        if field(worker, "transport", str, path) != "live_accepted":
            issues.append(f"{path}.transport")
        if field(worker, "ack_state", str, path) != "received":
            issues.append(f"{path}.ack_state")

    if modes != {"idle", "active"}:
        raise Unverified("workers.idle_and_active")
    if client_sources != SOURCES:
        raise Unverified("summary.cli_and_ide")

    senders, flags = set(), set()
    for index, report in enumerate(reports):
        path = f"reports[{index}]"
        sender = matching_id(report, "sender_thread_id", ("inbox_sender_thread_id",), path, issues)
        senders.add(sender)
        flags.add(field(report, "legacy_live", bool, path))
        sent = timestamp(report, "sent_at", path)
        if not start <= sent < finish or field(report, "active_turn_id_at_send", str, path) != turn:
            raise Unverified(f"{path}.active_turn")
        message_ids.append(matching_id(report, "message_id", ("inbox_id", "ack_id", "reopened_id"), path, issues))
        if field(report, "transport", str, path) != "inbox_only":
            issues.append(f"{path}.transport")
        if field(report, "inbox_state", str, path) != "pending":
            issues.append(f"{path}.inbox_state")
        if field(report, "ack_sequence", list, path) != ACK_SEQUENCE:
            issues.append(f"{path}.ack_sequence")
        if field(report, "reopened_state", str, path) != "completed":
            issues.append(f"{path}.reopened_state")

    if senders != threads:
        issues.append("reports.senders")
    if flags != {False, True}:
        raise Unverified("reports.plain_and_legacy_live")
    if len(set(message_ids)) != len(message_ids):
        issues.append("summary.duplicate_message_id")
    return {"result": "mismatch" if issues else "match", "kind": kind, "issues": issues}


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON field")
    return fields


def read_summary(path):
    with path.open("rb") as handle:
        raw = handle.read(MAX_SUMMARY_BYTES + 1)
    if len(raw) > MAX_SUMMARY_BYTES:
        raise ValueError("summary exceeds limit")
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_fields)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summary", type=Path, help="redacted Windows evidence JSON")
    args = parser.parse_args()
    try:
        data = read_summary(args.summary)
    except (OSError, ValueError, RecursionError):
        report = {"result": "unverified", "issues": ["summary.file"]}
    else:
        try:
            report = check_summary(data)
        except Unverified as error:
            report = {"result": "unverified", "issues": [str(error)]}
    print(json.dumps(report))
    return {"match": 0, "mismatch": 1, "unverified": 2}[report["result"]]


if __name__ == "__main__":
    raise SystemExit(main())
