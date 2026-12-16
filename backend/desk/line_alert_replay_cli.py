"""Validate and replay normalized line alerts from a single local JSON file."""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path

from . import line_alert_replay as replay
from .line_watch_bars import TIMEFRAMES

SCHEMA_VERSION = 1
ARM_GAPS = {"levels_missing", "levels_outside_direction", "reference_unavailable_at_alert", "incomplete"}
_SUBMICROSECOND = re.compile(r"[.,][0-9]{6}[0-9]*[1-9]")


def _object(value, path: str, fields: str) -> dict:
    expected = set(fields.split())
    if not isinstance(value, dict) or value.keys() != expected:
        raise ValueError(f"{path}: expected fields {', '.join(sorted(expected))}")
    return value


def _text(value, path: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or not value.isprintable():
        raise ValueError(f"{path}: expected nonempty printable text without surrounding whitespace")
    return value


def _integer(value, path: str, minimum: int) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{path}: expected integer >= {minimum}")
    return value


def _price(value, path: str) -> float:
    if type(value) in (int, float):
        try:
            price = float(value)
            if isfinite(price) and price > 0:
                return price
        except OverflowError:
            pass
    raise ValueError(f"{path}: expected a finite positive number")


def _parse_iso_timestamp(value: str) -> datetime:
    # fromisoformat silently truncates fractions past six digits.
    if _SUBMICROSECOND.search(value):
        raise ValueError("timestamp exceeds microsecond precision")
    return datetime.fromisoformat(value)


def _timestamp(value, path: str) -> datetime:
    value = _text(value, path)
    try:
        stamp = _parse_iso_timestamp(value)
        if stamp.utcoffset() is not None:
            return stamp.astimezone(UTC)
    except (ValueError, OverflowError):
        pass
    raise ValueError(f"{path}: expected an ISO timestamp with a UTC offset and microsecond precision or coarser")


def _series(value, path: str) -> replay.Series:
    row = _object(value, path, "symbol product timeframe")
    symbol = _text(row["symbol"], f"{path}.symbol")
    product = _text(row["product"], f"{path}.product")
    timeframe = _text(row["timeframe"], f"{path}.timeframe")
    if timeframe not in TIMEFRAMES:
        raise ValueError(f"{path}.timeframe: expected one of {', '.join(TIMEFRAMES)}")
    return replay.Series(symbol, product, timeframe)


def _levels(value, path: str) -> replay.Levels:
    row = _object(value, path, "target invalidation")
    return replay.Levels(_price(row["target"], f"{path}.target"), _price(row["invalidation"], f"{path}.invalidation"))


def _rule(value, path: str) -> str:
    rule = _text(value, path)
    if rule not in replay._UP | replay._DOWN:
        raise ValueError(f"{path}: unknown alert rule")
    return rule


def _records(document, key: str, fields: str):
    rows = document[key]
    if not isinstance(rows, list):
        raise ValueError(f"{key}: expected an array")  # noqa: TRY004 - a malformed input document
    for i, value in enumerate(rows):
        path = f"{key}[{i}]"
        row = _object(value, path, f"series source {fields}")
        yield path, row, _series(row["series"], f"{path}.series"), _text(row["source"], f"{path}.source")


def _bars(document, series, validation):
    bars, sources = [], {}
    for path, row, row_series, source in _records(document, "bars", "index at end available_at low high close"):
        bar = replay.Bar(
            _integer(row["index"], f"{path}.index", 0),
            _timestamp(row["at"], f"{path}.at"),
            _timestamp(row["end"], f"{path}.end"),
            _timestamp(row["available_at"], f"{path}.available_at"),
            _price(row["low"], f"{path}.low"),
            _price(row["high"], f"{path}.high"),
            _price(row["close"], f"{path}.close"),
        )
        if row_series != series:
            validation.append({"input": path, "code": "series_mismatch"})
        else:
            bars.append(bar)
            sources[bar.at] = source
    return bars, sources


def _alerts(document):
    alerts, sources = [], {}
    for path, row, series, source in _records(document, "alerts", "message_id bar_at observed_at rule levels"):
        message_id = _text(row["message_id"], f"{path}.message_id")
        alert = replay.Alert(
            message_id, series, _timestamp(row["bar_at"], f"{path}.bar_at"),
            _timestamp(row["observed_at"], f"{path}.observed_at"), _rule(row["rule"], f"{path}.rule"),
            None if row["levels"] is None else _levels(row["levels"], f"{path}.levels"),
        )
        if sources.setdefault(message_id, source) != source:
            raise ValueError(f"{path}.source: conflicting source for the same message ID")
        alerts.append(alert)
    return alerts, sources


def _references(document, arm, series, validation):
    references, sources = [], {}
    for path, row, row_series, source in _records(document, arm, "bar_at available_at rule levels"):
        ref = replay.Reference(
            row_series, _timestamp(row["bar_at"], f"{path}.bar_at"), _rule(row["rule"], f"{path}.rule"),
            _timestamp(row["available_at"], f"{path}.available_at"), _levels(row["levels"], f"{path}.levels"),
        )
        if row_series != series:
            validation.append({"input": path, "code": "series_mismatch"})
            continue
        key = (ref.bar_at, ref.rule)
        if sources.setdefault(key, source) != source:
            raise ValueError(f"{path}.source: conflicting source for the same reference")
        references.append(ref)
    return references, sources


def _result_rows(results, series, alerts, alert_sources, bar_sources, reference_sources, validation):
    by_id = {alert.message_id: alert for alert in alerts}
    for row in results:
        message_id = row["message_id"]
        alert = by_id[message_id]
        matches_series = alert.series == series
        sources = {"alert": alert_sources[message_id]}
        if matches_series and (anchor_source := bar_sources.get(row["bar_at"])):
            sources["anchor_bar"] = anchor_source
        if row["status"] != "matched":
            code = row["status"]
            if code == "unmatched":
                code = "anchor_bar_missing" if matches_series else "series_mismatch"
            validation.append({"message_id": message_id, "code": code})
        for arm, outcome in row.get("arms", {}).items():
            source = reference_sources.get(arm, {}).get((row["bar_at"], row["rule"]))
            if source is not None:
                sources[arm] = source
            status = outcome["status"]
            if status in ARM_GAPS:
                code = "reference_missing" if status == "reference_unavailable_at_alert" and source is None else status
                validation.append({"message_id": message_id, "arm": arm, "code": code})
            if "bar_at" in outcome:
                outcome["bar_source"] = bar_sources[outcome["bar_at"]]
        yield {**row, "series": asdict(alert.series), "observed_at": alert.observed_at, "sources": sources}


def build_report(value, *, session_ends: dict[datetime, int] | None = None) -> dict:
    """Return the case table and input or evidence gaps without evaluating performance."""
    document = _object(value, "input", "schema_version series as_of horizon bars alerts desk baseline")
    if _integer(document["schema_version"], "schema_version", 1) != SCHEMA_VERSION:
        raise ValueError("schema_version: expected 1")
    series = _series(document["series"], "series")
    as_of = _timestamp(document["as_of"], "as_of")
    horizon = _integer(document["horizon"], "horizon", 1)
    validation = []
    bars, bar_sources = _bars(document, series, validation)
    alerts, alert_sources = _alerts(document)
    desk, desk_sources = _references(document, "desk", series, validation)
    baseline, baseline_sources = _references(document, "baseline", series, validation)
    results = replay.compare(
        series, bars, alerts, desk, baseline, as_of=as_of, horizon=horizon, session_ends=session_ends,
    )
    if not alerts:
        validation.append({"input": "alerts", "code": "no_alerts"})
    if duplicates := len(alerts) - len(results):
        validation.append({"input": "alerts", "code": "duplicate_alert_rows", "count": duplicates})
    table = list(_result_rows(results, series, alerts, alert_sources, bar_sources,
                              {"desk": desk_sources, "baseline": baseline_sources}, validation))
    return {"schema_version": SCHEMA_VERSION, "series": asdict(series), "as_of": as_of,
            "horizon": horizon, "table": table, "validation": validation}


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("JSON contains a duplicate object key")
        obj[key] = value
    return obj


def _invalid_constant(_value):
    raise ValueError("JSON contains a non-finite number")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="normalized UTF-8 JSON file")
    args = parser.parse_args()
    try:
        with args.input.open(encoding="utf-8") as file:
            raw = json.load(file, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
        report = build_report(raw)
    except (OSError, UnicodeError, RecursionError):
        print("replay input: unreadable or invalid UTF-8 JSON file", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"replay input: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, default=datetime.isoformat))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
