"""Check normalized #859 request counts for the first 24h after a deployment."""

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

LEGACY_ROUTES = (
    "GET /api/candles",
    "GET /api/notify/line-watch",
    "GET /api/paper/summary",
    "GET /api/calendar",
)
ROUTES = LEGACY_ROUTES + (
    "GET /api/longshort",
    "GET /api/market/flow/intraday",
    "GET /api/health",
)
COUNTS = ("requests", "over_1000ms", "indeterminate")
WINDOW = timedelta(hours=24)


def _stamp(value):
    if not isinstance(value, str):
        raise TypeError("timestamps must be strings")
    try:
        at = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("timestamps must use ISO 8601") from None
    if at.utcoffset() is None:
        raise ValueError("timestamps must include a UTC offset")
    return at.astimezone(UTC)


def _coverage(raw, start, end, deployment, version):
    if not isinstance(raw, list):
        raise TypeError("coverage must be an array of intervals")
    spans = []
    fields = {"start", "end", "deployment"}
    if version == 2:
        fields.update(("process", "routes"))
    for part in raw:
        if not isinstance(part, dict) or set(part) != fields:
            raise ValueError("coverage interval fields do not match the schema")
        if version == 2:
            if not isinstance(part["process"], str) or not part["process"].strip():
                raise ValueError("coverage interval needs a process ID")
            if not isinstance(part["routes"], dict):
                raise TypeError("interval routes must be a mapping of route IDs to counts")
        lo, hi = _stamp(part["start"]), _stamp(part["end"])
        revision = part["deployment"]
        if not isinstance(revision, str) or not revision.strip() or not start <= lo < hi <= end:
            raise ValueError("coverage interval must be inside the target window with a deployment ID")
        spans.append((lo, hi, revision))

    cursor = start
    gap = changed = False
    for lo, hi, revision in sorted(spans):
        if lo < cursor:
            raise ValueError("coverage intervals overlap")
        gap |= lo > cursor
        changed |= revision != deployment
        cursor = hi
    if changed:
        return "deployment_changed"
    return "partial" if gap or cursor != end else "complete"


def _route(raw):
    if raw is None:
        return {"status": "missing"}
    _validate_counts(raw, COUNTS)
    return {**raw, "status": _route_status(raw)}


def _validate_counts(raw, fields):
    if not isinstance(raw, dict) or set(raw) != set(fields):
        raise ValueError("route counts do not match the schema")
    if any(type(n) is not int or n < 0 for n in raw.values()):
        raise ValueError("route counts must be non-negative integers")
    measured = raw.get("measured", raw["requests"])
    if not raw["over_1000ms"] + raw["indeterminate"] <= measured <= raw["requests"]:
        raise ValueError("route counts must fit the measured and total request counts")


def _route_status(counts, missing_interval=False):
    if counts["over_1000ms"]:
        return "over_limit"
    if missing_interval:
        return "missing"
    if counts.get("measured", counts["requests"]) < counts["requests"]:
        return "missing_samples"
    if not counts["requests"]:
        return "no_samples"
    if counts["indeterminate"]:
        return "indeterminate"
    return "within_limit"


def _summarize(route, coverage):
    fields = (*COUNTS, "measured")
    counts = dict.fromkeys(fields, 0)
    missing_intervals = 0
    for part in coverage:
        routes = part["routes"]
        if route not in routes:
            missing_intervals += 1
            continue
        row = routes[route]
        _validate_counts(row, fields)
        for field in fields:
            counts[field] += row[field]
    return {
        **counts,
        "missing_intervals": missing_intervals,
        "status": _route_status(counts, missing_interval=not coverage or missing_intervals > 0),
    }


def audit(document):
    if not isinstance(document, dict):
        raise TypeError("expected a normalized aggregate")
    version = document.get("schema_version")
    if type(version) is not int or version not in (1, 2):
        raise ValueError("expected schema_version 1 or 2")
    fields = {"schema_version", "kind", "evidence", "deployment", "deployed_at", "coverage"}
    if version == 1:
        fields.add("routes")
    if set(document) != fields:
        raise ValueError("aggregate fields do not match the schema")
    kind, evidence, deployment = (document[name] for name in ("kind", "evidence", "deployment"))
    if kind not in ("synthetic", "approved") or not all(isinstance(s, str) and s.strip() for s in (evidence, deployment)):
        raise ValueError("expected kind, evidence ID and deployment ID")
    coverage = document["coverage"]
    start = _stamp(document["deployed_at"])
    end = start + WINDOW
    window_status = _coverage(coverage, start, end, deployment, version)
    if version == 1:
        routes = document["routes"]
        if not isinstance(routes, dict):
            raise TypeError("routes must be a mapping of route IDs to counts")
        findings = {route: _route(routes.get(route)) for route in LEGACY_ROUTES}
    else:
        findings = {route: _summarize(route, coverage) for route in ROUTES}
    statuses = {row["status"] for row in findings.values()}
    if window_status != "complete":
        status = "unverified"
    elif "over_limit" in statuses:
        status = "over_limit"
    else:
        status = "pass" if version == 2 and statuses == {"within_limit"} else "unverified"
    return {
        "schema_version": version, "kind": kind, "evidence": evidence, "deployment": deployment,
        "start_utc": start.isoformat(), "end_utc": end.isoformat(),
        "window_status": window_status, "status": status,
        "operational_status": status if kind == "approved" else "synthetic_only", "routes": findings,
    }


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="approved or synthetic aggregate JSON, without raw logs")
    args = parser.parse_args()
    try:
        with args.input.open(encoding="utf-8") as file:
            result = audit(json.load(file, object_pairs_hook=_unique_fields))
    except (OSError, TypeError, ValueError, OverflowError, RecursionError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
