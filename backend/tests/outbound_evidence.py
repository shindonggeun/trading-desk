"""Reconcile approved KIS/Toss aggregate counts from one API measurement window (#689)."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

from desk import market_calendar, outbound

PROVIDERS = ("toss", "kis")
_MAX_BYTES = 1024 * 1024


class EvidenceGap(ValueError):
    """The capture cannot support a conclusion for the requested window."""


def _at(value: str) -> datetime:
    at = datetime.fromisoformat(value)
    if at.utcoffset() is None:
        raise ValueError("timestamp lacks an offset")
    return at.astimezone(UTC)


def _count(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("expected a nonnegative counter")
    return value


def _delta(start: int, end: int) -> int:
    if end < start:
        raise EvidenceGap("counter_decreased")
    return end - start


def _window(raw: dict) -> tuple[datetime, datetime]:
    return _at(raw["from"]), _at(raw["to"])


def _same_capture(
    capture: dict, name: str, bounds: tuple[datetime, datetime], instance: str,
) -> None:
    if capture.get("role") != "api":
        raise EvidenceGap(f"{name}:role_mismatch")
    if capture.get("instance") != instance:
        raise EvidenceGap(f"{name}:instance_mismatch")
    if _window(capture) != bounds:
        raise EvidenceGap(f"{name}:window_mismatch")


def _kinds(raw: dict, provider: str) -> dict[str, int]:
    result = {}
    for label, count in raw.items():
        if outbound._label(provider, label) != label:
            raise ValueError("unknown outbound kind label")
        result[label] = _count(count)
    return result


def _process_deltas(start: dict, end: dict, bounds: tuple[datetime, datetime]) -> tuple[str, dict, dict]:
    instance = start["instance"]
    if not isinstance(instance, str) or not instance or end["instance"] != instance:
        raise EvidenceGap("status:instance_mismatch")
    a, b = start["status"], end["status"]
    if a.get("role") != "api" or b.get("role") != "api":
        raise EvidenceGap("status:role_mismatch")
    if (_at(a["now"]), _at(b["now"])) != bounds:
        raise EvidenceGap("status:window_mismatch")
    if any(key not in status for status in (a, b) for key in ("outbound", "outbound_by_kind", "shared_cache")):
        raise EvidenceGap("status:diagnostics_missing")
    since_a, since_b = (_at(status["outbound"]["since"]) for status in (a, b))
    if since_a != since_b or since_a > bounds[0]:
        raise EvidenceGap("status:counter_epoch_changed")

    calls = {}
    for provider in PROVIDERS:
        before, after = (_kinds(status["outbound_by_kind"].get(provider, {}), provider) for status in (a, b))
        totals = [_count(status["outbound"].get(provider, 0)) for status in (a, b)]
        if [sum(before.values()), sum(after.values())] != totals:
            raise EvidenceGap("status:kind_totals_mismatch")
        change = {kind: _delta(before.get(kind, 0), after.get(kind, 0)) for kind in sorted(before.keys() | after)}
        calls[provider] = {"total": _delta(*totals), "by_kind": {kind: n for kind, n in change.items() if n}}
    caches = [status["shared_cache"] for status in (a, b)]
    cache = {"enabled": all(item.get("on") is True for item in caches)}
    for metric in ("hits", "misses"):
        cache[metric] = _delta(*(_count(item[metric]) for item in caches))
    return instance, calls, cache


def _approved_fallback(raw: dict | None, bounds: tuple[datetime, datetime], instance: str, calls: dict) -> dict:
    if raw is None:
        return {}
    _same_capture(raw, "fallback", bounds, instance)
    if not isinstance(raw.get("approval_reference"), str) or not raw["approval_reference"].strip():
        raise EvidenceGap("fallback:approval_missing")
    approved = raw["by_kind"]
    if set(approved) - set(PROVIDERS):
        raise ValueError("unknown fallback provider")
    allowed = {provider: _kinds(approved.get(provider, {}), provider) for provider in PROVIDERS}
    for provider, kinds in allowed.items():
        if any(kind == outbound.OTHER or n > calls[provider]["by_kind"].get(kind, 0) for kind, n in kinds.items()):
            raise EvidenceGap("fallback:count_not_supported")
    return allowed


def reconcile(bundle: dict) -> dict:
    bounds = _window(bundle["window"])
    start, end = bounds
    day = start.astimezone(market_calendar.KST).date()
    if not market_calendar.is_open("kr", day):
        raise EvidenceGap("window:not_in_kr_session")
    opening, closure = market_calendar.session_bounds("kr", day)
    if not opening <= start < end <= closure:
        raise EvidenceGap("window:not_in_kr_session")
    instance, calls, cache = _process_deltas(bundle["before"], bundle["after"], bounds)
    reasons = []
    requests = None
    for key in ("screen", "log"):
        record = bundle.get(key)
        if record is None or record.get("complete") is not True:
            reasons.append(f"{key}:missing_or_incomplete")
            continue
        try:
            _same_capture(record, key, bounds, instance)
        except EvidenceGap as exc:
            reasons.append(str(exc))
            continue
        if key == "screen":
            if record.get("requests") is None:
                reasons.append("screen:request_total_missing")
            else:
                requests = _count(record["requests"])
                if not requests:
                    reasons.append("screen:no_requests")
            if record.get("isolated") is not True:
                reasons.append("screen:workload_not_isolated")
        else:
            totals = record.get("counts")
            if not isinstance(totals, dict) or any(provider not in totals for provider in PROVIDERS):
                reasons.append("log:provider_totals_missing")
            elif any(_count(totals[p]) != calls[p]["total"] for p in PROVIDERS):
                reasons.append("log:counter_mismatch")
    if not cache["enabled"]:
        reasons.append("cache:not_enabled")

    try:
        allowed = _approved_fallback(bundle.get("allowed_fallback"), bounds, instance, calls)
    except EvidenceGap as exc:
        allowed = {}
        reasons.append(str(exc))
    for provider, counter in calls.items():
        approved = allowed.get(provider, {})
        counter["approved_fallback_by_kind"] = approved
        counter["unexplained"] = counter["total"] - sum(approved.values())
    if reasons:
        status = "incomplete"
    elif any(entry["unexplained"] for entry in calls.values()):
        status = "unexplained_calls"
    elif any(entry["total"] for entry in calls.values()):
        status = "approved_fallback_only"
    else:
        status = "observed_zero"
    return {"status": status, "reasons": reasons, "window": {"from": start.isoformat(), "to": end.isoformat()},
            "screen_requests": requests, "api_cache": cache, "api_calls": calls}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        with args.input.open("rb") as stream:
            raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError("evidence exceeds size limit")
        report = reconcile(json.loads(raw))
    except EvidenceGap as exc:
        report = {"status": "incomplete", "reasons": [str(exc)]}
    except (AttributeError, KeyError, OSError, OverflowError, RecursionError, TypeError, ValueError):
        print(json.dumps({"status": "invalid", "reasons": ["invalid_evidence_file"]}))
        return 2
    print(json.dumps(report, indent=2))
    return int(report["status"] in {"incomplete", "unexplained_calls"})


if __name__ == "__main__":
    raise SystemExit(main())
