"""승인된 로컬 파일의 시장 폭·신용 스프레드 관측을 시점별로 선택한다."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal

from . import market_calendar

Direction = Literal["positive", "negative", "neutral"]
Metric = Literal["breadth", "credit_spread"]


@dataclass(frozen=True)
class _Vintage:
    session: date
    observed_at: datetime
    published_at: datetime
    revised_at: datetime | None
    fetched_at: datetime
    value: float | None
    direction: Direction | None

    @property
    def released_at(self) -> datetime:
        return self.revised_at if self.revised_at is not None else self.published_at


@dataclass(frozen=True)
class ObservationSeries:
    source: str
    _vintages: tuple[_Vintage, ...]

    def latest(self, as_of: datetime) -> _Vintage | None:
        """그 시각에 수집된 최신 거래일·공표본을 고른다. 결측도 하나의 공표본이다."""
        if as_of.utcoffset() is None:
            raise ValueError("as_of must include a UTC offset")
        return next((row for row in self._vintages if row.fetched_at <= as_of), None)


@dataclass(frozen=True)
class ObservationArchive:
    breadth: ObservationSeries | None
    credit_spread: ObservationSeries | None

    @classmethod
    def load(cls, path: Path) -> ObservationArchive:
        with path.open(encoding="utf-8") as source:
            raw = json.load(source, object_pairs_hook=_unique_object)
        raw = _fields(raw, {"version"}, "breadth", "credit_spread")
        if type(raw["version"]) is not int or raw["version"] != 1:
            raise ValueError("observation archive version must be the integer 1")
        return cls(
            breadth=_series("breadth", raw["breadth"]) if "breadth" in raw else None,
            credit_spread=_series("credit_spread", raw["credit_spread"]) if "credit_spread" in raw else None,
        )


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key in observation archive")
    return result


def _fields(raw: object, required: set[str], *optional: str) -> dict:
    if not isinstance(raw, dict) or required - raw.keys() or raw.keys() - required - set(optional):
        raise ValueError("invalid observation archive fields")
    return raw


def _timestamp(value: object) -> datetime:
    if isinstance(value, str):
        stamp = datetime.fromisoformat(value)
        if stamp.utcoffset() is not None:
            return stamp.astimezone(UTC)
    raise ValueError("observation timestamps must be ISO 8601 with a UTC offset")


def _vintage(metric: Metric, raw: object) -> _Vintage:
    required = {"session", "observed_at", "published_at", "fetched_at", "value", "direction"}
    raw = _fields(raw, required, "revised_at")
    session_text = raw["session"]
    session = date.fromisoformat(session_text) if isinstance(session_text, str) else None
    if session is None or session.isoformat() != session_text or not market_calendar.is_open("us", session):
        raise ValueError("session must be a US trading date in YYYY-MM-DD form")

    observed_at = _timestamp(raw["observed_at"])
    published_at = _timestamp(raw["published_at"])
    fetched_at = _timestamp(raw["fetched_at"])
    revised_at = _timestamp(raw["revised_at"]) if raw.get("revised_at") is not None else None
    if (market_calendar.local_today("us", observed_at) != session
            or observed_at < market_calendar.session_close("us", session)
            or fetched_at < market_calendar.session_close("us", session, early_close=False)
            or (revised_at is not None and revised_at <= published_at)
            or not observed_at <= published_at <= (revised_at or published_at) <= fetched_at):
        raise ValueError("observation timestamps must follow the session close and publication order")

    value, direction = raw["value"], raw["direction"]
    if value is None:
        if direction is not None:
            raise ValueError("a missing observation must have null value and direction")
    else:
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError("observation value must be a finite number")
        if metric == "breadth" and not 0 <= value <= 100:
            raise ValueError("breadth must be between 0 and 100 percent")
        if direction not in ("positive", "negative", "neutral"):
            raise ValueError("invalid observation direction")
        value = float(value)
    return _Vintage(session, observed_at, published_at, revised_at, fetched_at, value, direction)


def _series(metric: Metric, raw: object) -> ObservationSeries:
    raw = _fields(raw, {"source", "observations"})
    source, rows = raw["source"], raw["observations"]
    if not isinstance(source, str) or not source.strip() or not isinstance(rows, list):
        raise ValueError(f"{metric} must include a source and an observations list")

    vintages = {}
    initial_releases = {}
    for number, row in enumerate(rows, 1):
        try:
            vintage = _vintage(metric, row)
        except (ValueError, OverflowError) as exc:
            raise ValueError(f"{metric} observation {number}: {exc}") from exc
        key = (vintage.session, vintage.released_at)
        if key in vintages:
            raise ValueError(f"{metric} observation {number}: duplicate publication for a session")
        if initial_releases.setdefault(vintage.session, vintage.published_at) != vintage.published_at:
            raise ValueError(f"{metric} observation {number}: inconsistent initial publication for a session")
        vintages[key] = vintage
    return ObservationSeries(source.strip(), tuple(vintages[key] for key in sorted(vintages, reverse=True)))
