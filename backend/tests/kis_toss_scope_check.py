"""Compare approved KIS and Toss KOSPI amounts only on a common basis (#711)."""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from pathlib import Path

from desk import futures_flow, kis_spot_flow, market_calendar

SCOPE = "krx_regular_stock"
TOLERANCE_PCT = 10
_MAX_BYTES = 2 * 1024 * 1024


class NotComparable(ValueError):
    """A missing value or different basis prevents a candidate comparison."""


def _source_at(sample: dict) -> datetime:
    raw = sample.get("source_at")
    if raw is None:
        raise NotComparable("source_time_unconfirmed")
    stamp = datetime.fromisoformat(raw)
    if stamp.utcoffset() is None:
        raise NotComparable("source_time_unconfirmed")
    return stamp.astimezone(market_calendar.KST)


def _cumulative_start(sample: dict) -> datetime:
    raw = sample.get("cumulative_from")
    if not isinstance(raw, str):
        raise NotComparable("cumulative_start_unconfirmed")
    try:
        stamp = datetime.fromisoformat(raw)
    except ValueError:
        raise NotComparable("cumulative_start_unconfirmed") from None
    if stamp.utcoffset() is None:
        raise NotComparable("cumulative_start_unconfirmed")
    return stamp


def _toss_sides(toss: dict, group: str, day: str) -> dict:
    row = toss.get("record")
    if row is None:
        raise NotComparable("toss_value_missing")
    if row.get("date") != day:
        raise NotComparable("toss_record_date_mismatch")
    item = row.get("investors", {}).get(group)
    if item is None or any(item.get(side) is None for side in ("buy", "sell", "net")):
        raise NotComparable("toss_value_missing")
    buy, sell, net = (item[side] for side in ("buy", "sell", "net"))
    if any(type(n) is not int for n in (buy, sell, net)) or min(buy, sell) < 0 or net != buy - sell:
        raise NotComparable("toss_amount_invalid")
    return item


def compare(sample: dict) -> dict:
    kis, toss = sample.get("kis"), sample.get("toss")
    if kis is None or toss is None:
        raise NotComparable("kis_source_missing" if kis is None else "toss_source_missing")
    if kis.get("market") != "KOSPI" or toss.get("market") != "KOSPI":
        raise NotComparable("market_mismatch")
    if kis.get("exchange_scope") != SCOPE or toss.get("exchange_scope") != SCOPE:
        raise NotComparable("exchange_scope_unconfirmed_or_mismatch")
    group = kis.get("investor_scope")
    if group not in kis_spot_flow.CLASSES or toss.get("investor_scope") != group:
        raise NotComparable("investor_scope_unconfirmed_or_mismatch")
    if kis.get("unit") != "million_KRW" or toss.get("unit") != "KRW":
        raise NotComparable("unit_unconfirmed_or_mismatch")
    stamp = _source_at(kis)
    if stamp != _source_at(toss):
        raise NotComparable("source_time_mismatch")
    day = stamp.date()
    if not market_calendar.is_open("kr", day):
        raise NotComparable("outside_krx_regular_session")
    opening, closure = market_calendar.session_bounds("kr", day)
    if not opening <= stamp < closure:
        raise NotComparable("outside_krx_regular_session")
    if (_cumulative_start(kis), _cumulative_start(toss)) != (opening, opening):
        raise NotComparable("cumulative_window_mismatch")

    request = kis["request"]
    market_code, sector = request.get("FID_INPUT_ISCD"), request.get("FID_INPUT_ISCD_2")
    if (request.get("tr_id") != futures_flow.INVESTOR_TR or market_code != kis_spot_flow.CODES["KOSPI"][0]
            or not isinstance(sector, str) or not re.fullmatch(r"[0-9]{4}", sector)):
        raise NotComparable("kis_candidate_code_unconfirmed")
    answer = kis.get("response")
    if not answer or answer.get("rt_cd") != "0":
        raise NotComparable("kis_value_missing")
    record = kis_spot_flow.record(answer.get("output"), day.isoformat())
    if record is None or group not in record["investors"]:
        raise NotComparable("kis_value_missing")
    metric = sample["metric"]
    if metric not in ("buy", "sell", "net"):
        raise ValueError("unknown metric")
    sides = record["investors"][group]
    if min(sides["buy"], sides["sell"]) < 0:
        raise NotComparable("kis_amount_invalid")
    candidate = sides[metric]
    reference = _toss_sides(toss, group, day.isoformat())[metric]
    difference = candidate - reference
    if reference == 0:
        status = "both_zero" if candidate == 0 else "zero_reference"
    elif candidate and (candidate < 0) != (reference < 0):
        status = "sign_mismatch"
    elif abs(difference) * 100 <= abs(reference) * TOLERANCE_PCT:
        status = "within_tolerance"
    else:
        status = "outside_tolerance"
    return {"status": status, "candidate_code": f"{market_code}/{sector}", "market": "KOSPI",
            "investor_scope": group, "metric": metric, "source_at": stamp.isoformat(),
            "kis_krw": candidate, "toss_krw": reference, "difference_krw": difference,
            "tolerance_pct": TOLERANCE_PCT}


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate capture key")
        result[key] = value
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        with args.input.open("rb") as stream:
            raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError("sample exceeds size limit")
        report = compare(json.loads(raw, object_pairs_hook=_unique_object))
    except NotComparable as exc:
        report = {"status": "not_comparable", "reason": str(exc)}
    except (AttributeError, KeyError, OSError, OverflowError, RecursionError, TypeError, ValueError):
        print(json.dumps({"status": "invalid", "reason": "invalid_capture_file"}))
        return 2
    print(json.dumps(report, indent=2))
    return int(report["status"] != "within_tolerance")


if __name__ == "__main__":
    raise SystemExit(main())
