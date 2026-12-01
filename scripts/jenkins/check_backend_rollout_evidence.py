#!/usr/bin/env python3
"""Compare an approved, redacted backend rollout summary entirely offline."""

import argparse
import json
import re
from datetime import datetime
from pathlib import Path

ROLES = ("api", "collector", "analyst")  # backend-handoff.groovy: rolesFor
ROLE_LABELS = {"backend-" + role: role for role in ROLES}
DECISION = re.compile(r"백엔드 배포 판정: SERVICES=([a-z,]+) reason=([a-z-]+) PR=(.+)")
STAMP = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?Z", re.ASCII)


class MissingEvidence(ValueError):
    """A required value is absent, malformed or unconfirmed."""


def required(row, key, kind, path):
    value = row.get(key) if isinstance(row, dict) else None
    if not isinstance(value, kind) or (kind is str and not value.strip()):
        raise MissingEvidence(f"{path}.{key}")
    return value


def timestamp(row, key, path):
    match = STAMP.fullmatch(required(row, key, str, path))
    if match:
        try:
            # Retain Docker's nanosecond precision when comparing timestamps.
            return datetime.fromisoformat(match[1]), int((match[2] or "").ljust(9, "0"))
        except ValueError:
            pass
    raise MissingEvidence(f"{path}.{key}")


def canonical_roles(roles):
    return bool(roles) and roles == [role for role in ROLES if role in roles]


def decision(line):
    """Read the bounded decision format emitted by backend-deploy-targets.sh."""
    match = DECISION.fullmatch(line)
    if not match:
        raise MissingEvidence("parent.decision")
    services, reason, prs = match.groups()
    if services == "all":
        selected = list(ROLES)
    elif services == "none":
        selected = []
    else:
        selected = services.split(",")
        if not canonical_roles(selected) or len(selected) == len(ROLES):
            raise MissingEvidence("parent.decision.services")

    numbers, labelled_roles = set(), set()
    for item in prs.split(" ") if prs != "-" else ():
        pr = re.fullmatch(r"#([1-9][0-9]*):([a-z,-]+)", item)
        if not pr or pr[1] in numbers:
            raise MissingEvidence("parent.decision.pr")
        numbers.add(pr[1])
        if pr[2] == "-":
            continue
        labels = pr[2].split(",")
        if any(label not in ROLE_LABELS for label in labels) or labels != sorted(set(labels)):
            raise MissingEvidence("parent.decision.pr")
        labelled_roles.update(ROLE_LABELS[label] for label in labels)
    return selected, reason, labelled_roles


def snapshot(data, name):
    row = required(data, name, dict, "summary")
    captured = timestamp(row, "captured_at", name)
    services = required(row, "services", dict, name)
    if set(services) != set(ROLES):
        raise MissingEvidence(f"{name}.services")

    state = {}
    for role in ROLES:
        path = f"{name}.services.{role}"
        entry = required(services, role, dict, f"{name}.services")
        state[role] = (
            required(entry, "id", str, path),
            required(entry, "image", str, path),
            timestamp(entry, "started_at", path),
            required(entry, "revision", str, path),
        )
    return captured, state


def evaluate(data):
    parent = required(data, "parent", dict, "summary")
    parent_keys = ("id", "revision", "image")
    identity = tuple(required(parent, key, str, "parent") for key in parent_keys)
    _, revision, image = identity
    mode = required(parent, "mode", str, "parent")
    outcome = required(parent, "result", str, "parent")
    start = timestamp(parent, "started_at", "parent")
    end = timestamp(parent, "finished_at", "parent")
    selected, actual_reason, labelled_roles = decision(required(parent, "decision", str, "parent"))

    expectation = required(data, "expectation", dict, "summary")
    reason = required(expectation, "reason", str, "expectation")
    if reason == "merged-pr-labels":
        expected = required(expectation, "roles", list, "expectation")
        if not canonical_roles(expected):
            raise MissingEvidence("expectation.roles")
    elif reason in {"shared-path", "migration"}:
        expected = list(ROLES)
    else:
        raise MissingEvidence("expectation.reason")
    for field in ("selection_basis_confirmed", "exclusive_window_confirmed"):
        if expectation.get(field) is not True:
            raise MissingEvidence(f"expectation.{field}")

    before_at, before = snapshot(data, "before")
    after_at, after = snapshot(data, "after")
    if not before_at <= start < end <= after_at:
        raise MissingEvidence("observation_window")
    for captured, name, state in ((before_at, "before", before), (after_at, "after", after)):
        if any(entry[2] > captured for entry in state.values()):
            raise MissingEvidence(f"{name}.captured_at")

    children = required(data, "children", list, "summary")
    roles, problems = [], []
    for index, child in enumerate(children):
        path = f"children[{index}]"
        role = required(child, "role", str, path)
        roles.append(role)
        child_keys = ("parent_id", "revision", "image")
        if tuple(required(child, key, str, path) for key in child_keys) != identity:
            problems.append(f"{path}.release")
        if required(child, "result", str, path) != "success":
            problems.append(f"{path}.result")

    if mode != "auto" or outcome != "success":
        problems.append("parent.mode_or_result")
    if actual_reason != reason or selected != expected:
        problems.append("parent.decision")
    if reason == "merged-pr-labels" and not set(expected) <= labelled_roles:
        problems.append("parent.decision.pr")
    if roles != expected:
        problems.append("children.roles")
    for name, state in (("before", before), ("after", after)):
        if len({entry[0] for entry in state.values()}) != len(ROLES):
            problems.append(f"{name}.services.ids")

    for role in ROLES:
        old, new = before[role], after[role]
        if role not in expected:
            if old != new:
                problems.append(f"{role}.unexpected_change")
            continue
        old_id, old_image, old_start, _ = old
        new_id, new_image, new_start, new_revision = new
        if (old_id == new_id or old_image == image or new_image != image or new_revision != revision
                or not (old_start < new_start and start <= new_start <= end)):
            problems.append(f"{role}.replacement")

    return {"result": "mismatch" if problems else "match", "expected": expected,
            "selected": selected, "pr_label_roles": [role for role in ROLES if role in labelled_roles],
            "issues": problems}


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON field")
    return fields


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summary", type=Path, help="approved redacted JSON summary")
    args = parser.parse_args()
    try:
        data = json.loads(args.summary.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    except (OSError, ValueError):
        report = {"result": "missing", "issues": ["summary.file"]}
    else:
        try:
            report = evaluate(data)
        except MissingEvidence as error:
            report = {"result": "missing", "issues": [str(error)]}
    print(json.dumps(report))
    return {"match": 0, "mismatch": 1, "missing": 2}[report["result"]]


if __name__ == "__main__":
    raise SystemExit(main())
