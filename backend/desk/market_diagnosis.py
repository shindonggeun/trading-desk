"""Point-in-time index diagnosis. Build from an approved export; serve only the compact snapshot."""
from __future__ import annotations

import argparse
import json
import logging
import os
import tempfile
import threading
from collections import defaultdict, deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from statistics import fmean, pstdev
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from . import krx, market_calendar
from .ttl_cache import TTLCache

Index = Literal["kospi", "nasdaq100", "sp500"]
Range = Literal["1y", "3y", "max"]
MARKETS = {"kospi": "kr", "nasdaq100": "us", "sp500": "us"}
Status = Literal["ok", "stale", "missing", "unsupported"]
DEFAULT_PATH = Path.home() / ".tradingagents" / "market-diagnosis" / "kospi.json"
CACHE_SEC = 30
SNAPSHOT_BYTES = 16 * 1024 * 1024
LOOKBACK = 252
# #1034 the unofficial US breadth: read SETTLE after a session's close (desk.market_diagnosis_us), and expected for
# that session only UNOFFICIAL_GRACE later - a day's collection takes a while
UNOFFICIAL_SETTLE = timedelta(minutes=30)
UNOFFICIAL_GRACE = timedelta(minutes=60)
BREADTH_METHOD = "시점별 구성종목의 분할 조정 252거래일 신고가% - 신저가%의 거래일별 주간 산술평균"
PBR_METHOD = "공식 지수 일별 PBR의 주간 산술평균, 전체 기준 기간 완료 주의 모표준편차"
# #1034 docs/market-diagnosis.md "원천 확인" 표의 결론. 승인 스냅숏이 없을 때만 쓰인다.
UNSUPPORTED_REASONS: dict[str, str] = {
    "nasdaq100": "Nasdaq 지수 데이터(GIDS)의 장 마감 · 과거 데이터는 Nasdaq 과 직접 라이선스가 필요하고 공개 원천에 "
                 "공식 NDX 일별 PBR 이 없어 앱 표시 승인 전입니다.",
    "sp500": "S&P DJI 의 장 마감 · 과거 지수 데이터와 구성 · 지수 밸류에이션은 별도 라이선스 대상이고 공개 원천에 "
             "공식 S&P 500 일별 PBR 이력이 없어 앱 표시 승인 전입니다.",
}
log = logging.getLogger(__name__)


class InvalidExport(ValueError):
    """A structural error with a diagnostic safe to report."""


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise InvalidExport("duplicate_json_key")
        result[key] = value
    return result


def _decode_export_line(line: str) -> dict:
    result = json.loads(line, object_pairs_hook=_unique_object)
    if not isinstance(result, dict):
        raise InvalidExport("expected_json_object")
    return result


class FiniteModel(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)


class InputHeader(FiniteModel):
    index: Index
    version: Literal[1]
    as_of: date
    baseline_start: date
    sessions: list[date]
    breadth_source: str | None = None
    pbr_source: str | None = None


def _boolean_bar_as_missing(value: object) -> object:
    # Pydantic's float conversion would otherwise turn an invalid flag into a price of 0 or 1.
    if isinstance(value, (list, tuple)) and len(value) == 2 and any(isinstance(price, bool) for price in value):
        return None
    return value


AdjustedBar = Annotated[tuple[float, float] | None, BeforeValidator(_boolean_bar_as_missing)]


class DailyInput(FiniteModel):
    date: date
    members: set[str] | None = None
    bars: dict[str, AdjustedBar] = Field(default_factory=dict)
    pbr: float | None = None


class Coverage(FiniteModel):
    observed_days: int
    expected_days: int


class Week(FiniteModel):
    week: date
    as_of: date | None
    value: float | None
    partial: bool
    coverage: Coverage


class BreadthWeek(Week):
    high_pct: float | None
    low_pct: float | None
    sample_size: int
    eligible_members: int


class Baseline(FiniteModel):
    start: date | None = None
    end: date | None = None
    count: int = 0
    mean: float | None = None
    sd: float | None = None
    minus_1sd: float | None = None
    plus_1sd: float | None = None
    minus_2sd: float | None = None
    plus_2sd: float | None = None
    reason: Literal["insufficient_weeks"] | None = "insufficient_weeks"


class Snapshot(FiniteModel):
    index: Index
    version: Literal[1]
    as_of: date
    baseline_start: date
    breadth_source: str | None
    pbr_source: str | None
    breadth: list[BreadthWeek]
    pbr: list[Week]


    @model_validator(mode="after")
    def check_weeks(self) -> Snapshot:
        for series in (self.breadth, self.pbr):
            previous = date.min
            for point in series:
                if not previous < point.week <= _monday(self.as_of) or point.week.weekday() != 0:
                    raise ValueError("Snapshot weeks must be ordered Mondays within the as-of date")
                if (point.value is None) != (point.as_of is None):
                    raise ValueError("A weekly observation requires both value and date")
                if point.as_of is not None:
                    if point.as_of > self.as_of or _monday(point.as_of) != point.week:
                        raise ValueError("Observation must belong to its week and not exceed the snapshot date")
                    if MARKETS[self.index] == "us" and not market_calendar.is_open("us", point.as_of):
                        raise ValueError("US observation must be an exchange session")
                previous = point.week
        return self


class Constituents(FiniteModel):
    """#1034 which constituents an unofficial US breadth stands on, and how many of them its last day judged:
    ``members`` = ``judged`` + ``missing`` (no daily bar that day, unusable codes included) + ``short_history``
    (a bar, but fewer than 252 sessions in a row)."""
    basis: Literal["unofficial"]
    label: str
    source: str
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    as_of: date
    valid_before: date
    members: int = Field(ge=0)
    judged: int = Field(ge=0)
    missing: int = Field(ge=0)
    short_history: int = Field(ge=0)
    coverage_pct: float = Field(ge=0, le=100)
    min_coverage_pct: int = Field(ge=0, le=100)
    day: date | None

    @model_validator(mode="after")
    def check_counts(self) -> Constituents:
        if self.members != self.judged + self.missing + self.short_history:
            raise ValueError("Constituent counts must add up to the members")
        if not self.as_of < self.valid_before or (self.day is not None and self.day >= self.valid_before):
            raise ValueError("The constituent history is valid only before its next reconstitution")
        return self


class UnofficialSnapshot(Snapshot):
    """#1034 ``<index>.unofficial.json``: a US index's breadth from unofficial constituents and Toss daily bars
    (desk.market_diagnosis_us) - apart from the approved files, shown to the owner only (``Diagnosis.read``)."""
    constituents: Constituents

    @model_validator(mode="after")
    def check_unofficial(self) -> UnofficialSnapshot:
        if MARKETS[self.index] != "us" or self.pbr or self.pbr_source:
            raise ValueError("An unofficial snapshot is a US index's breadth only")
        if any(p.as_of is not None and p.as_of >= self.constituents.valid_before for p in self.breadth):
            raise ValueError("No observation on or after the constituents' next reconstitution")
        return self


@dataclass
class PriceWindow:
    last: int = -2
    length: int = 0
    highs: deque[tuple[int, float]] = field(default_factory=deque)
    lows: deque[tuple[int, float]] = field(default_factory=deque)

    def push(self, session: int, high: float, low: float) -> tuple[bool, bool] | None:
        if self.last != session - 1:
            self.length = 0
            self.highs.clear()
            self.lows.clear()
        self.last = session
        self.length += 1
        cutoff = session - LOOKBACK + 1
        for values in (self.highs, self.lows):
            if values and values[0][0] < cutoff:
                values.popleft()
        record = None
        if self.length >= LOOKBACK:
            record = (high > self.highs[0][1], low < self.lows[0][1])
        while self.highs and high >= self.highs[-1][1]:
            self.highs.pop()
        while self.lows and low <= self.lows[-1][1]:
            self.lows.pop()
        self.highs.append((session, high))
        self.lows.append((session, low))
        return record


@dataclass
class WeekCounts:
    expected: int = 0
    partial: bool = False
    high_pcts: list[float] = field(default_factory=list)
    low_pcts: list[float] = field(default_factory=list)
    breadth_at: date | None = None
    sample_size: int = 0
    eligible_members: int = 0
    pbrs: list[float] = field(default_factory=list)
    pbr_at: date | None = None

    def breadth(self, week: date) -> BreadthWeek:
        high_pct = fmean(self.high_pcts) if self.high_pcts else None
        low_pct = fmean(self.low_pcts) if self.low_pcts else None
        return BreadthWeek(week=week, as_of=self.breadth_at, partial=self.partial,
                           coverage=Coverage(observed_days=len(self.high_pcts), expected_days=self.expected),
                           value=high_pct - low_pct if high_pct is not None and low_pct is not None else None,
                           high_pct=high_pct, low_pct=low_pct, sample_size=self.sample_size,
                           eligible_members=self.eligible_members)

    def pbr(self, week: date) -> Week:
        return Week(week=week, as_of=self.pbr_at, partial=self.partial,
                    coverage=Coverage(observed_days=len(self.pbrs), expected_days=self.expected),
                    value=fmean(self.pbrs) if self.pbrs else None)


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _sessions(market: str, first: date, last: date) -> list[date]:
    return [day for i in range((last - first).days + 1)
            if market_calendar.is_open(market, day := first + timedelta(days=i))]


def _days(lines: Iterable[str], sessions: set[date], export_as_of: date) -> Iterator[DailyInput]:
    prior = date.min
    for line in lines:
        if not line.strip():
            continue
        row = DailyInput.model_validate(_decode_export_line(line))
        if row.date <= prior or row.date not in sessions:
            raise ValueError("Daily rows must be unique exchange sessions in ascending order")
        if row.date > export_as_of:
            raise ValueError("Daily row after export as-of date")
        prior = row.date
        yield row


def build(lines: Iterable[str], as_of: date | None = None) -> Snapshot:
    """Process the supplied exchange calendar and skip future observations, including in the baseline."""
    rows = iter(lines)
    header = InputHeader.model_validate(_decode_export_line(next(rows, "")))
    return _build(header, _days(rows, set(header.sessions), header.as_of), as_of)


def _build(header: InputHeader, daily: Iterator[DailyInput], as_of: date | None = None, *,
           min_coverage_pct: float = 0, windows: dict[str, PriceWindow] | None = None) -> Snapshot:
    """Aggregate ordered, validated daily rows on the declared exchange calendar. ``min_coverage_pct`` and
    ``windows`` (each symbol's price window, left as of ``as_of``) are for desk.market_diagnosis_us (#1034)."""
    if not header.sessions or header.sessions != sorted(set(header.sessions)):
        raise ValueError("Exchange sessions must be nonempty, unique, and in ascending order")
    as_of = header.as_of if as_of is None else as_of
    if as_of > header.as_of or header.baseline_start > as_of:
        raise ValueError("The as-of date must fall within the export and on or after the baseline start")

    # The date sequence, unlike observations, must be complete so the lookback cannot skip a missing day.
    market = MARKETS[header.index]
    first = header.sessions[0]
    last = _monday(header.as_of) + timedelta(days=6)
    if first > as_of or header.sessions != _sessions(market, first, last):
        raise ValueError(f"{market.upper()} calendar must include all open sessions through the export's week")

    row = next(daily, None)
    weeks: dict[date, WeekCounts] = defaultdict(WeekCounts)
    # The export may start midweek. Count preceding sessions as missing so that week cannot enter the baseline.
    first_week = _monday(first)
    weeks[first_week].expected = len(_sessions(market, first_week, first - timedelta(days=1)))
    windows = {} if windows is None else windows
    for number, day in enumerate(header.sessions):
        week = _monday(day)
        if week > _monday(as_of):
            break
        counts = weeks[week]
        if day > as_of:
            counts.partial = True
            continue
        counts.expected += 1
        if row is None or row.date != day:
            continue
        if header.breadth_source:
            _observe_breadth(counts, row, number, windows, min_coverage_pct)
        if header.pbr_source and row.pbr is not None and row.pbr > 0:
            counts.pbrs.append(row.pbr)
            counts.pbr_at = day
        row = next(daily, None)

    # Validate the rest of the export without using its observations for a historical replay.
    for _ in daily:
        pass
    return Snapshot(index=header.index, version=header.version, as_of=as_of, baseline_start=header.baseline_start,
                    breadth_source=header.breadth_source, pbr_source=header.pbr_source,
                    breadth=[c.breadth(w) for w, c in weeks.items() if c.expected and header.breadth_source],
                    pbr=[c.pbr(w) for w, c in weeks.items() if c.expected and header.pbr_source])


def _observe_breadth(counts: WeekCounts, row: DailyInput, number: int, windows: dict[str, PriceWindow],
                     min_coverage_pct: float = 0) -> None:
    """``min_coverage_pct``: a day whose judged members (``sample``) are fewer than this share of its members
    gives no observation (#1034 the unofficial US breadth: 90). The default keeps every day with a sample."""
    sample, highs, lows = 0, 0, 0
    for symbol, bar in row.bars.items():
        if bar is None or not 0 < bar[1] <= bar[0]:
            continue
        window = windows.get(symbol)
        if window is None:
            windows[symbol] = window = PriceWindow()
        record = window.push(number, *bar)
        if record is not None and row.members is not None and symbol in row.members:
            sample += 1
            highs += record[0]
            lows += record[1]
    eligible = len(row.members or ())
    if sample * 100 < min_coverage_pct * eligible:
        sample = highs = lows = 0           # too few members judged that day: no observation, nothing made up
    counts.eligible_members += eligible
    counts.sample_size += sample
    if sample:
        counts.high_pcts.append(highs / sample * 100)
        counts.low_pcts.append(lows / sample * 100)
        counts.breadth_at = row.date


def _baseline(snapshot: Snapshot) -> Baseline:
    weeks = [p for p in snapshot.pbr if p.week >= snapshot.baseline_start and p.value is not None
             and not p.partial and p.coverage.observed_days == p.coverage.expected_days]
    start, end = snapshot.baseline_start, weeks[-1].as_of if weeks else None
    if len(weeks) < 2:
        return Baseline(start=start, end=end, count=len(weeks))
    values = [p.value for p in weeks]
    mean, sd = fmean(values), pstdev(values)
    return Baseline(start=start, end=end, count=len(weeks), mean=mean, sd=sd, reason=None,
                    minus_1sd=mean - sd, plus_1sd=mean + sd, minus_2sd=mean - 2 * sd, plus_2sd=mean + 2 * sd)


def _interpret(latest: Week | None, baseline: Baseline | None) -> str | None:
    if latest is None or latest.value is None:
        return None
    if baseline is None:
        if latest.value > 0:
            return "신저가보다 신고가 종목 비율이 높습니다."
        if latest.value < 0:
            return "신고가보다 신저가 종목 비율이 높습니다."
        return "신고가와 신저가의 주간 평균 비율이 같습니다."
    if baseline.plus_1sd is None or baseline.minus_1sd is None:
        return None
    if latest.value > baseline.plus_1sd:
        return "PBR이 이 지수의 과거 평균보다 높습니다."
    if latest.value < baseline.minus_1sd:
        return "PBR이 이 지수의 과거 평균보다 낮습니다."
    return "PBR이 이 지수의 과거 평균 근처입니다."


def _range_start(as_of: date, span: Range) -> date:
    if span == "max":
        return date.min
    year = as_of.year - (1 if span == "1y" else 3)
    try:
        return as_of.replace(year=year)
    except ValueError:  # February 29 in a leap year
        return as_of.replace(year=year, day=28)


def _latest_point(series: list[Week] | list[BreadthWeek]) -> Week | None:
    return next((point for point in reversed(series) if point.as_of is not None), None)


def _metric(series: list[Week] | list[BreadthWeek], source: str | None, start: date, expected: date,
            supported: bool, baseline: Baseline | None = None, *, issue: str | None = None) -> dict:
    first_week = _monday(start)
    visible = [p for p in series if p.week >= first_week]
    last = _latest_point(series)
    latest = last if last is not None and last.week >= first_week else None
    status: Status
    if not supported:
        status, reason = "unsupported", issue or "이 지수의 앱 사용이 확인된 역사 데이터 원천이 없습니다."
    elif last is None:
        status, reason = "missing", issue or "이 기간에 승인된 원천의 유효 관측값이 없습니다."
    elif issue:
        status, reason = "stale", issue
    elif last.as_of is None or last.as_of < expected:
        status, reason = "stale", "갱신 예정 기준일보다 이전 관측값입니다."
    else:
        status, reason = "ok", None
    result = {
        "status": status, "reason": reason, "source": source,
        "unit": "x" if baseline is not None else "pp",
        "method": PBR_METHOD if baseline is not None else BREADTH_METHOD,
        "series": visible, "latest": latest, "interpretation": _interpret(latest, baseline),
        # #1290 the source is not connected yet (#1034): no snapshot file, or one without this metric's source -
        # not a damaged or unreadable file, which stays "missing" with its reason
        "pending": not supported or (last is None and (issue == _FILE_MISSING or (issue is None and source is None))),
    }
    if baseline is not None:
        result["baseline"] = baseline
    return result


_FILE_MISSING = "표시용 스냅숏 파일이 없습니다."


@dataclass(frozen=True)
class _Loaded:
    snapshot: Snapshot | None = None
    baseline: Baseline = field(default_factory=Baseline)
    issue: str | None = None

    def for_time(self, today: date, expected: date, market: str) -> _Loaded:
        snapshot = self.snapshot
        if snapshot is not None and (snapshot.as_of > today or (
            market == "us" and any(p.as_of and p.as_of > expected for p in (*snapshot.breadth, *snapshot.pbr))
        )):
            return _Loaded(issue="스냅숏에 아직 확정되지 않은 거래일 관측이 있습니다.")
        return self


def _load(path: Path, index: Index, model: type[Snapshot] = Snapshot) -> _Loaded:
    try:
        with path.open("rb") as stream:
            raw = stream.read(SNAPSHOT_BYTES + 1)
        if len(raw) > SNAPSHOT_BYTES:
            raise InvalidExport("input_too_large")
        snapshot = model.model_validate(_decode_export_line(raw.decode("utf-8")))
        if snapshot.index != index:
            raise InvalidExport("index_mismatch")
        return _Loaded(snapshot, _baseline(snapshot))
    except FileNotFoundError:
        return _Loaded(issue=_FILE_MISSING)
    except OSError as exc:
        log.warning("market diagnosis snapshot unavailable (%s): %s", index, type(exc).__name__)
        return _Loaded(issue="표시용 스냅숏을 읽을 수 없습니다.")
    except (ValueError, OverflowError, RecursionError) as exc:
        log.warning("market diagnosis snapshot invalid (%s): %s", index, type(exc).__name__)
        return _Loaded(issue="표시용 스냅숏 파일 검증에 실패했습니다.")


def _diagnosis_metric(name: str, current: _Loaded, recovery: _Loaded, start: date, expected: date,
                      supported: bool) -> dict:
    primary, backup = current.snapshot, recovery.snapshot
    chosen, issue = current, current.issue
    if primary is None and backup is not None:
        chosen = recovery
    elif primary is not None and backup is not None and backup.as_of <= primary.as_of:
        source = getattr(primary, f"{name}_source")
        if source and source == getattr(backup, f"{name}_source"):
            live_last = _latest_point(getattr(primary, name))
            saved_last = _latest_point(getattr(backup, name))
            if saved_last is not None and (live_last is None or saved_last.as_of > live_last.as_of):
                chosen = recovery
                issue = "부분 갱신에 최신 유효 관측이 없어 마지막 승인 값을 표시합니다."
    snapshot = chosen.snapshot
    source = getattr(snapshot, f"{name}_source") if snapshot else None
    series = getattr(snapshot, name) if source else []
    baseline = (chosen.baseline if source else Baseline()) if name == "pbr" else None
    return _metric(series, source, start, expected, supported, baseline, issue=issue)


UNOFFICIAL_STALE = ("고정한 구성 이력은 {valid_before} 정기 변경 전까지만 맞아 그날부터는 계산하지 않습니다. "
                    "구성 이력 갱신이 필요합니다.")
UNOFFICIAL_LOW_COVERAGE = ("마지막 계산일 {day}에 판정할 수 있는 구성 종목이 {coverage_pct:g}%로 기준 {min_pct}%에 "
                           "못 미쳐 그날 값은 내지 않았습니다.")


def _unofficial_view(index: Index, span: Range, loaded: _Loaded, start: date, today: date, now: datetime) -> dict:
    """#1034 the owner's view of a US index without an approved snapshot: the breadth from the unofficial
    constituents (``<index>.unofficial.json``), the PBR still unsupported. A session's value can be there from
    UNOFFICIAL_SETTLE after its close and is late only from UNOFFICIAL_GRACE after that."""
    closes = market_calendar.session_close("us", today) if market_calendar.is_open("us", today) else None
    previous = market_calendar.previous_open("us", today)
    final = today if closes is not None and now >= closes + UNOFFICIAL_SETTLE else previous
    expected = today if closes is not None and now >= closes + UNOFFICIAL_SETTLE + UNOFFICIAL_GRACE else previous
    loaded = loaded.for_time(today, final, "us")
    snapshot = loaded.snapshot
    info = snapshot.constituents if isinstance(snapshot, UnofficialSnapshot) else None
    issues = [loaded.issue] if loaded.issue else []
    if info is not None:
        if expected >= info.valid_before:
            issues.append(UNOFFICIAL_STALE.format(valid_before=info.valid_before))
        if info.members and info.judged * 100 < info.min_coverage_pct * info.members:
            issues.append(UNOFFICIAL_LOW_COVERAGE.format(day=info.day, coverage_pct=info.coverage_pct,
                                                         min_pct=info.min_coverage_pct))
    breadth = _metric(snapshot.breadth if snapshot else [], snapshot.breadth_source if snapshot else None, start,
                      expected, True, issue=" ".join(issues) or None)
    breadth["constituents"] = info
    return {
        "index": index,
        "range": span,
        "as_of": snapshot.as_of if snapshot is not None else None,
        "breadth": breadth,
        "pbr": _metric([], None, start, expected, False, Baseline(), issue=UNSUPPORTED_REASONS[index]),
    }


def unofficial_path(directory: Path, index: Index) -> Path:
    """#1034 a US index's unofficial snapshot, beside the approved files and apart from them."""
    return directory / f"{index}.unofficial.json"


class Diagnosis:
    def __init__(self, path: Path | None = None) -> None:
        self.path = DEFAULT_PATH if path is None else path
        self._lock = threading.Lock()
        self.cache: TTLCache[Index, tuple[_Loaded, _Loaded]] = TTLCache(max_items=len(MARKETS), ttl=CACHE_SEC)
        self.unofficial: TTLCache[Index, _Loaded] = TTLCache(max_items=len(MARKETS), ttl=CACHE_SEC)

    def _read(self, index: Index) -> tuple[_Loaded, _Loaded]:
        with self._lock:
            if (hit := self.cache.get(index)) is not None:
                return hit
            path = _snapshot_path(self.path, index)
            value = (_load(path, index), _load(recovery_path(path), index))
            self.cache.put(index, value)
            return value

    def _read_unofficial(self, index: Index) -> _Loaded:
        with self._lock:
            if (hit := self.unofficial.get(index)) is not None:
                return hit
            value = _load(unofficial_path(self.path.parent, index), index, UnofficialSnapshot)
            self.unofficial.put(index, value)
            return value

    def read(self, index: Index, span: Range, now: datetime | None = None, *, owner: bool = False) -> dict:
        """``owner``: the request is the account owner's (desk.api passes ``not desk.view.guest()``). Only then a
        US index without an approved snapshot shows its unofficial breadth (Toss' terms: the desk's owner's own
        use, docs/market-diagnosis.md); anyone else gets the unsupported state, whether that file exists or not."""
        now = datetime.now(UTC) if now is None else now
        market = MARKETS[index]
        today = market_calendar.local_today(market, now)
        primary, recovery = self._read(index)
        supported = index == "kospi" or primary.snapshot is not None or recovery.snapshot is not None
        expected = market_calendar.previous_open(market, today)
        if market == "kr" and krx.ready_at(expected) > now:
            expected = market_calendar.previous_open(market, expected)
        elif (market == "us" and market_calendar.is_open(market, today)
              and now >= market_calendar.session_close(market, today)):
            expected = today
        start = _range_start(today, span)
        if owner and not supported and primary.issue == recovery.issue == _FILE_MISSING:
            unofficial = self._read_unofficial(index)
            if unofficial.issue != _FILE_MISSING:
                return _unofficial_view(index, span, unofficial, start, today, now)
        primary = primary.for_time(today, expected, market)
        recovery = recovery.for_time(today, expected, market)
        snapshot = primary.snapshot or recovery.snapshot
        if not supported and primary.issue == recovery.issue == _FILE_MISSING:
            primary = _Loaded(issue=UNSUPPORTED_REASONS.get(index))  # why the index has no approved source yet
        elif snapshot is None and primary.issue == _FILE_MISSING:
            primary = recovery if recovery.issue != _FILE_MISSING else primary
        return {
            "index": index,
            "range": span,
            "as_of": snapshot.as_of if snapshot is not None else None,
            "breadth": {**_diagnosis_metric("breadth", primary, recovery, start, expected, supported),
                        "constituents": None},
            "pbr": _diagnosis_metric("pbr", primary, recovery, start, expected, supported),
        }


def publish(snapshot: Snapshot, path: Path) -> None:
    """Replace the previous complete result in one rename."""
    name = path.stem.lower()
    if path.suffix.lower() == ".json" and name in MARKETS and name != snapshot.index:
        raise ValueError("Snapshot cannot replace another index's file")
    _replace_snapshot(snapshot, path)


def recovery_path(path: Path) -> Path:
    return path.with_name(f"{path.name}.last-good")


def save_recovery(snapshot: Snapshot, path: Path) -> bool:
    """Keep the approved export recoverable across API restarts without API write access."""
    try:
        _replace_snapshot(snapshot, recovery_path(path))
    except OSError as exc:
        log.warning("market diagnosis recovery copy not saved (%s): %s", snapshot.index, type(exc).__name__)
        return False
    return True


def _replace_snapshot(snapshot: Snapshot, path: Path) -> None:
    payload = snapshot.model_dump_json().encode("utf-8")
    if len(payload) > SNAPSHOT_BYTES:
        raise InvalidExport("output_too_large")
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="wb", delete=False) as file:
            pending = Path(file.name)
            file.write(payload)
        os.replace(pending, path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def _snapshot_path(kospi_path: Path, index: Index) -> Path:
    return kospi_path if index == "kospi" else kospi_path.with_name(f"{index}.json")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--out", type=Path, help="Defaults to the file named for the input index")
    parser.add_argument("--as-of", type=date.fromisoformat)
    args = parser.parse_args()
    with args.input.open(encoding="utf-8") as source:
        snapshot = build(source, args.as_of)
    publish(snapshot, args.out or _snapshot_path(DEFAULT_PATH, snapshot.index))


if __name__ == "__main__":
    main()
