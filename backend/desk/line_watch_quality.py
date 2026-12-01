"""Summarize timeframes from local normalized line-watch evidence (#929)."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from . import line_alert_replay_cli as replay
from .line_watch_bars import TIMEFRAMES

_MAX_BYTES = 16 * 1024 * 1024


def _session_ends(rows) -> dict[datetime, int]:
    if not isinstance(rows, list):
        raise TypeError("session_ends must be an array")
    ends = {}
    for i, item in enumerate(rows):
        path = f"session_ends[{i}]"
        row = replay._object(item, path, "bar_at last_index")
        anchor = replay._timestamp(row["bar_at"], f"{path}.bar_at")
        index = replay._integer(row["last_index"], f"{path}.last_index", 0)
        if anchor in ends:
            raise ValueError("session_ends contains a duplicate anchor")
        ends[anchor] = index
    return ends


def build_report(value) -> dict:
    document = replay._object(value, "input", "schema_version as_of horizon frames")
    if replay._integer(document["schema_version"], "schema_version", 1) != 1:
        raise ValueError("schema_version must be 1")
    as_of = replay._timestamp(document["as_of"], "as_of")
    horizon = replay._integer(document["horizon"], "horizon", 1)
    if not isinstance(document["frames"], list) or not document["frames"]:
        raise ValueError("frames must be a nonempty array")

    product = None
    results = {}
    for i, item in enumerate(document["frames"]):
        path = f"frames[{i}]"
        frame = replay._object(item, path, "series bars alerts session_ends")
        series = replay._series(frame["series"], f"{path}.series")
        identity = (series.symbol, series.product)
        if product is None:
            product = identity
        if identity != product or series.timeframe in results:
            raise ValueError("frames require one product and distinct timeframes")
        evidence = {key: frame[key] for key in ("series", "bars", "alerts")}
        evidence.update(schema_version=1, as_of=as_of.isoformat(), horizon=horizon, desk=[], baseline=[])
        report = replay.build_report(evidence, session_ends=_session_ends(frame["session_ends"]))

        table = report["table"]
        raw_count = len(frame["alerts"])
        duplicate_count = raw_count - len(table)
        reactions = Counter(row["arms"]["external"]["status"] for row in table if "arms" in row)
        windows = Counter(row["window"]["status"] for row in table if "window" in row)
        signals = Counter(row["status"] for row in table)
        signal_validation = [
            entry for entry in report["validation"] if entry.get("arm") not in ("desk", "baseline")
        ]
        results[series.timeframe] = {
            "input_signals": raw_count,
            "unique_signals": len(table),
            "duplicate_signals": duplicate_count,
            "duplicate_rate": duplicate_count / raw_count if raw_count else None,
            "signal_status": signals,
            "reaction": reactions,
            "window_coverage": windows,
            "validation": signal_validation,
        }

    return {"schema_version": 1, "as_of": as_of, "horizon": horizon,
            "symbol": product[0], "product": product[1],
            "frames": {tf: results[tf] for tf in TIMEFRAMES if tf in results},
            "not_provided_timeframes": [tf for tf in TIMEFRAMES if tf not in results]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="normalized local quality evidence JSON")
    args = parser.parse_args()
    try:
        with args.input.open("rb") as stream:
            raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError("file too large")
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=replay._unique_object,
                          parse_constant=replay._invalid_constant)
        report = build_report(data)
    except (OSError, TypeError, ValueError, RecursionError) as exc:
        print(f"line watch quality input: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, default=datetime.isoformat, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
