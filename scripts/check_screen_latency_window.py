"""Check normalized #859 request counts for the first 24h after a deployment."""

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROUTES = (
    "GET /api/candles",
    "GET /api/notify/line-watch",
    "GET /api/paper/summary",
    "GET /api/calendar",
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


def _coverage(raw, start, end, deployment):
    if not isinstance(raw, list):
        raise TypeError("coverage must be an array of intervals")
    spans = []
    for part in raw:
        if not isinstance(part, dict) or set(part) != {"start", "end", "deployment"}:
            raise ValueError("coverage interval needs start, end and deployment")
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
    if not isinstance(raw, dict) or set(raw) != set(COUNTS):
        raise ValueError("route counts need requests, over_1000ms and indeterminate")
    requests, over, indeterminate = (raw[field] for field in COUNTS)
    if any(type(n) is not int or n < 0 for n in (requests, over, indeterminate)) or over + indeterminate > requests:
        raise ValueError("route counts must be non-negative and fit the request count")
    if over:
        status = "over_limit"
    elif not requests:
        status = "no_samples"
    elif indeterminate:
        status = "indeterminate"
    else:
        status = "within_limit"
    return {**raw, "status": status}


def audit(document):
    if (not isinstance(document, dict)
            or set(document) != {"schema_version", "kind", "evidence", "deployment", "deployed_at", "coverage", "routes"}):
        raise ValueError("expected a normalized aggregate")
    if type(document["schema_version"]) is not int or document["schema_version"] != 1:
        raise ValueError("expected schema_version 1")
    kind, evidence, deployment = (document[name] for name in ("kind", "evidence", "deployment"))
    if kind not in ("synthetic", "approved") or not all(isinstance(s, str) and s.strip() for s in (evidence, deployment)):
        raise ValueError("expected kind, evidence ID and deployment ID")
    routes = document["routes"]
    if not isinstance(routes, dict):
        raise TypeError("routes must be a mapping of route IDs to counts")

    start = _stamp(document["deployed_at"])
    end = start + WINDOW
    window_status = _coverage(document["coverage"], start, end, deployment)
    findings = {route: _route(routes.get(route)) for route in ROUTES}
    statuses = {row["status"] for row in findings.values()}
    if window_status != "complete":
        status = "unverified"
    elif "over_limit" in statuses:
        status = "over_limit"
    else:
        status = "pass" if statuses == {"within_limit"} else "unverified"
    return {
        "kind": kind, "evidence": evidence, "deployment": deployment,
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
