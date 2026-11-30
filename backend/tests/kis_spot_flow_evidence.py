"""Reconcile an approved FHPTJ04030000 spot capture with a same-scope reference (#676)."""

from __future__ import annotations

import argparse
import json
import math
from datetime import datetime
from pathlib import Path

from desk import futures_flow, kis_spot_flow, market_calendar
from desk.broker import MockBroker
from desk.market_flow import MarketFlow

SCOPE = "krx_regular_stock"
UNITS = {"KRW": 1, "million_KRW": kis_spot_flow.MN}
_MAX_BYTES = 2 * 1024 * 1024


class EvidenceGap(ValueError):
    """The sample cannot establish a same-market comparison."""


def _at(raw: str) -> datetime:
    stamp = datetime.fromisoformat(raw)
    if stamp.utcoffset() is None:
        raise ValueError("timestamp lacks an offset")
    return stamp.astimezone(market_calendar.KST)


def _amounts(payload: dict, unit: str | None) -> dict[str, dict]:
    if unit not in UNITS:
        raise EvidenceGap("reference_unit_unconfirmed")
    result = {}
    for group in kis_spot_flow.CLASSES:
        if group not in payload:
            raise EvidenceGap("reference_investor_missing")
        item = payload[group]
        buy, sell = item.get("buy"), item.get("sell")
        if type(buy) is not int or type(sell) is not int or min(buy, sell) < 0:
            raise ValueError("invalid reference amount")
        buy, sell = buy * UNITS[unit], sell * UNITS[unit]
        result[group] = {"buy": buy, "sell": sell, "net": buy - sell}
    return result


def _capture(response: dict, today: str) -> tuple[dict | None, bool]:
    if response.get("rt_cd") != "0":
        raise EvidenceGap("provider_response_error")
    output = response.get("output")
    row = output[0] if isinstance(output, list) and output else output
    if not isinstance(row, dict):
        raise EvidenceGap("provider_row_missing")
    values = [futures_flow._num(row.get(f"{prefix}_{side}_tr_pbmn"))
              for prefix in kis_spot_flow.CLASSES.values() for side in ("shnu", "seln")]
    if any(value is None or not math.isfinite(value) or value < 0 for value in values):
        raise EvidenceGap("provider_amount_missing_or_invalid")
    return kis_spot_flow.record(output, today), not any(values)


def _totals(investors: dict) -> dict:
    return {side: sum(group[side] for group in investors.values()) for side in ("buy", "sell", "net")}


def _age(now: datetime, stamp: datetime | None) -> dict:
    if stamp is None:
        return {"at": None, "age_sec": None, "status": "unobserved"}
    age = (now - stamp).total_seconds()
    if age < 0:
        return {"at": stamp.isoformat(), "age_sec": None, "status": "future_timestamp"}
    status = "within_1_minute" if age <= 60 else "within_2_minutes" if age <= 120 else "over_2_minutes"
    return {"at": stamp.isoformat(), "age_sec": age, "status": status}


def reconcile(sample: dict) -> dict:
    market = sample["market"]
    reference = sample.get("reference")
    if reference is None:
        raise EvidenceGap("reference_missing")
    if market not in kis_spot_flow.CODES or reference.get("market") != market:
        raise EvidenceGap("reference_market_mismatch")
    if sample.get("scope") != SCOPE or reference.get("scope") != SCOPE:
        raise EvidenceGap("scope_unconfirmed_or_mismatch")
    expected = _amounts(reference.get("investors", {}), reference.get("unit"))
    snapshots = sample["captures"]
    if not isinstance(snapshots, list) or not snapshots:
        raise EvidenceGap("capture_missing")
    times = [_at(capture["received_at"]) for capture in snapshots]
    now = times[-1]
    date = now.date()
    if not market_calendar.is_open("kr", date):
        raise EvidenceGap("capture_outside_regular_session")
    opening, closure = market_calendar.session_bounds("kr", date)
    if any(not opening <= stamp < closure for stamp in times):
        raise EvidenceGap("capture_outside_regular_session")
    if sorted(set(times)) != times:
        raise EvidenceGap("capture_out_of_order")
    if _at(reference["captured_at"]).replace(second=0, microsecond=0) != now.replace(second=0, microsecond=0):
        raise EvidenceGap("reference_minute_mismatch")

    watcher = MarketFlow(MockBroker())
    for stamp, capture in zip(times, snapshots, strict=True):
        request = capture["request"]
        pair = request.get("FID_INPUT_ISCD"), request.get("FID_INPUT_ISCD_2")
        if request.get("tr_id") != futures_flow.INVESTOR_TR or pair != kis_spot_flow.CODES[market]:
            raise EvidenceGap("request_market_mismatch")
        record, explicit_zero = _capture(capture["response"], date.isoformat())
        # Reuse the card's conservative change time. An empty record does not refresh it.
        if record is not None:
            watcher._watch(market, record, stamp)
    changed = watcher._changed_at(market, "kis")
    source_at = reference.get("source_updated_at")
    source = _age(now, _at(source_at) if source_at is not None else None)
    observed = _age(now, _at(changed) if changed is not None else None)
    reference_totals = _totals(expected)
    actual = record["investors"] if record is not None else None
    mismatches = [group for group in expected if actual is not None and actual.get(group) != expected[group]]
    if actual is not None:
        amounts = "mismatch" if mismatches else "match"
    elif explicit_zero:
        amounts = "explicit_zero_no_record" if not any(reference_totals.values()) else "mismatch"
    else:
        amounts = "adapter_no_record"
    if amounts == "mismatch" or source["status"] == "over_2_minutes" or observed["status"] == "over_2_minutes":
        status = "mismatch"
    elif amounts == "match" and source["status"].startswith("within_") and observed["status"].startswith("within_"):
        status = "sample_matches"
    else:
        status = "incomplete"
    return {
        "status": status, "market": market, "scope": SCOPE,
        "amounts": amounts, "mismatched_investors": mismatches, "unit": "KRW",
        "adapter_totals": _totals(actual) if actual is not None else None, "reference_totals": reference_totals,
        "source_clock": source, "observed_change_clock": observed,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        with args.input.open("rb") as stream:
            raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError("capture exceeds size limit")
        report = reconcile(json.loads(raw))
    except EvidenceGap as exc:
        report = {"status": "incomplete", "reason": str(exc)}
    except (AttributeError, KeyError, OSError, OverflowError, RecursionError, TypeError, ValueError):
        print(json.dumps({"status": "invalid", "reason": "invalid_capture_file"}))
        return 2
    print(json.dumps(report, indent=2, allow_nan=False))
    return int(report["status"] != "sample_matches")


if __name__ == "__main__":
    raise SystemExit(main())
