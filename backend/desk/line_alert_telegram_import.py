"""Normalize a local single-chat Telegram Desktop JSON export and replay its line alerts."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import line_alert_replay_cli as replay
from .line_alert_replay import Series

_MAX_BYTES = 16 * 1024 * 1024
_HEADER = re.compile(
    r"(?:[🔵🔴🟢🟠]\s*)?(지지|저항)\s*\|\s*([A-Za-z0-9_^=!.:-]+)\s+(\S+)(?:\s.*)?",
)
_FRAMES = {
    "5분봉": "5m", "10분봉": "10m", "15분봉": "15m", "1시간봉": "60m", "60분봉": "60m",
    "2시간봉": "120m", "4시간봉": "240m", "일봉": "1d", "주봉": "1w",
}
_FIELDS = {"bar_at": "bar_at", "봉 시작": "bar_at", "target": "target", "목표": "target",
           "invalidation": "invalidation", "무효화": "invalidation"}
_HIDDEN = ("[redacted]", "[가림]", "██", "•••")


def _text(value) -> str:
    if isinstance(value, str):
        result = value
    elif isinstance(value, list) and value:
        parts = []
        for fragment in value:
            if isinstance(fragment, str):
                parts.append(fragment)
            elif isinstance(fragment, dict) and isinstance(fragment.get("text"), str):
                if fragment.get("type") == "spoiler":
                    raise ValueError("hidden_text")
                parts.append(fragment["text"])
            else:
                raise TypeError("invalid_text")
        result = "".join(parts)
    else:
        raise ValueError("missing_text")
    if any(marker in result.casefold() for marker in _HIDDEN):
        raise ValueError("hidden_text")
    return result


def _observed(row: dict, zone: ZoneInfo | None) -> datetime:
    epoch = row.get("date_unixtime")
    raw = row.get("date")
    try:
        at = None
        if "date_unixtime" in row:
            if type(epoch) is not int and (not isinstance(epoch, str) or not re.fullmatch(r"[0-9]{1,12}", epoch)):
                raise ValueError
            if not 0 <= int(epoch) <= 253402300799:
                raise ValueError
            at = datetime.fromtimestamp(int(epoch), UTC)
        if "date" in row:
            if not isinstance(raw, str) or "T" not in raw or not raw.isprintable():
                raise ValueError
            stamp = replay._parse_iso_timestamp(raw)
            if stamp.utcoffset() is not None:
                candidates = {stamp.astimezone(UTC)}
            elif zone is not None:
                candidates = {
                    utc for fold in (0, 1)
                    if (utc := stamp.replace(tzinfo=zone, fold=fold).astimezone(UTC))
                    .astimezone(zone).replace(tzinfo=None) == stamp
                }
            elif at is not None:
                return at
            else:
                raise ValueError
            if at is not None and at in candidates:
                return at
            if at is None and len(candidates) == 1:
                return candidates.pop()
            raise ValueError
        if at is not None:
            return at
    except (ValueError, OverflowError, OSError):
        pass
    raise ValueError("invalid_observed_at")


def _alert(row: dict, series: Series, zone: ZoneInfo | None) -> dict:
    if row.get("edited") or row.get("edited_unixtime"):
        raise ValueError("edited_message")
    entities = row.get("text_entities")
    if isinstance(entities, list) and any(
        isinstance(entity, dict) and entity.get("type") == "spoiler" for entity in entities
    ):
        raise ValueError("hidden_text")
    lines = _text(row.get("text")).strip().splitlines()
    header = _HEADER.fullmatch(lines[0].strip()) if lines else None
    if header is None:
        raise ValueError("unsupported_header")
    kind, symbol, interval = header.groups()
    if symbol.upper() != series.symbol.upper():
        raise ValueError("unknown_symbol")
    timeframe = _FRAMES.get(interval, interval)
    if timeframe not in replay.TIMEFRAMES or timeframe != series.timeframe:
        raise ValueError("unknown_or_other_timeframe")
    values: dict[str, str] = {}
    for line in lines[1:]:
        name, sep, value = line.partition(":")
        key = _FIELDS.get(name.strip())
        if sep and key:
            if key in values:
                raise ValueError("duplicate_body_field")
            values[key] = value.strip()
    if "bar_at" not in values:
        raise ValueError("missing_bar_at")
    try:
        anchor = replay._timestamp(values["bar_at"], "bar_at")
    except ValueError:
        raise ValueError("invalid_bar_at") from None
    observed = _observed(row, zone)
    if anchor >= observed:
        raise ValueError("invalid_timeline")
    levels = None
    if "target" in values or "invalidation" in values:
        try:
            levels = {key: replay._price(float(values[key]), key) for key in ("target", "invalidation")}
        except (KeyError, ValueError):
            raise ValueError("invalid_levels") from None
    return {"series": {"symbol": series.symbol, "product": series.product, "timeframe": series.timeframe},
            "source": "telegram-export", "bar_at": anchor.isoformat(), "observed_at": observed.isoformat(),
            "rule": "touch_support" if kind == "지지" else "touch_resistance", "levels": levels}


def build_report(export, template, zone: ZoneInfo | None = None) -> dict:
    if not isinstance(export, dict) or not isinstance(export.get("messages"), list):
        raise TypeError("expected single-chat messages")
    if not isinstance(template, dict) or template.get("alerts") != []:
        raise ValueError("replay template must have an empty alerts array")
    series = replay._series(template.get("series"), "series")
    grouped: dict[int, list[tuple[int, dict]]] = defaultdict(list)
    validation = []
    for index, row in enumerate(export["messages"], 1):
        if not isinstance(row, dict):
            validation.append({"row": index, "code": "invalid_message"})
        elif row.get("type") != "message":
            validation.append({"row": index, "code": "non_message"})
        elif type(row.get("id")) is not int or row["id"] < 1:
            validation.append({"row": index, "code": "invalid_message_id"})
        else:
            grouped[row["id"]].append((index, row))

    alerts = []
    for copies in grouped.values():
        normalized = []
        for index, row in copies:
            try:
                normalized.append(_alert(row, series, zone))
            except (TypeError, ValueError) as exc:
                validation.append({"row": index, "code": str(exc)})
        if len(copies) > 1 and (len(normalized) != len(copies) or any(a != normalized[0] for a in normalized)):
            validation.extend({"row": index, "code": "conflicting_message_id"} for index, _ in copies)
            continue
        if normalized:
            alerts.append({**normalized[0], "message_id": f"export-row-{copies[0][0]}"})
            validation.extend({"row": index, "code": "duplicate_message_id"} for index, _ in copies[1:])

    result = replay.build_report({**template, "alerts": alerts})
    return {"alerts": alerts, "import_validation": sorted(validation, key=lambda row: row["row"]),
            "replay": result}


def _load(path: Path):
    with path.open("rb") as stream:
        raw = stream.read(_MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES:
        raise ValueError("file too large")
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=replay._unique_object,
                      parse_constant=replay._invalid_constant)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path, help="local single-chat Telegram Desktop JSON")
    parser.add_argument("template", type=Path, help="existing replay input with an empty alerts array")
    parser.add_argument("--timezone", help="IANA zone for offsetless export dates")
    args = parser.parse_args()
    try:
        zone = ZoneInfo(args.timezone) if args.timezone else None
        result = build_report(_load(args.export), _load(args.template), zone)
    except (OSError, TypeError, ValueError, RecursionError, ZoneInfoNotFoundError):
        print("telegram replay input: invalid export, template, or timezone", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, default=datetime.isoformat, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
