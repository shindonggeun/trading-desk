"""#1034 the Nasdaq-100's and the S&P 500's 52-week highs and lows from free sources (docs/market-diagnosis.md
"비공식 구성 이력 기준 (미국)").

- Constituents: unliftedq/index-constitution (MIT, from Wikipedia) at one pinned commit (``REVISION``). The three
  CSVs are downloaded, kept only when their SHA-256 is the pinned one, and stored in the data folder - never in
  the repository. An ``index_deletion`` code is never asked for (another company may use it now): its members
  count as missing.
- Daily bars: Toss' adjusted daily candles only, a small file per symbol (``us-bars/<SYMBOL>.json``: date, high,
  low), replaced atomically - a restart carries on where it was and the api reads what the collector made.
- The computation is desk.market_diagnosis's (``_build`` / ``_observe_breadth``: 252 sessions, ties not records,
  the weekly mean of the days), with a day left without a value when fewer than 90% of its members were judged.
- The snapshot is ``<index>.unofficial.json`` beside the approved files and apart from them; the api shows it to
  the account owner only (Toss' terms, desk.market_diagnosis.Diagnosis.read).

The collector (``Collector.step``, the ``market_breadth_us`` job) reads one symbol after another, at least
MIN_GAP_SEC apart, at most STEP_CALLS calls a step and PASS_CALLS a day, never while the US regular session is
open, and only the sessions closed SETTLE ago. A failure every next symbol would meet (the token, 401 · 403 ·
429, 5xx, the network - or BREAKER symbols failing in a row) ends the step and keeps the last snapshot; a
symbol's own (a 4xx) leaves it missing that day. A member without the day's bar is asked again LATE_GAP later,
LATE_RETRIES times at most.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import logging
import math
import os
import re
import tempfile
import time
from array import array
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx

from . import market_calendar
from .broker.toss import _MALFORMED_RESPONSE, CANDLE_PAGE, TossError
from .market_diagnosis import (
    LOOKBACK,
    UNOFFICIAL_SETTLE,
    Constituents,
    DailyInput,
    Index,
    InputHeader,
    PriceWindow,
    UnofficialSnapshot,
    _build,
    _load,
    _monday,
    _range_start,
    _replace_snapshot,
    _sessions,
    unofficial_path,
)

log = logging.getLogger(__name__)

# the pinned constituent history: its commit, the day it knows the indexes up to, and each file's SHA-256
REVISION = "d001634798d547be7b51a260dc46fd2562cc9e97"
REVISION_AS_OF = date(2026, 12, 21)
RAW_URL = "https://raw.githubusercontent.com/unliftedq/index-constitution/{revision}/{path}"
FILES: dict[str, tuple[str, str]] = {      # our name -> (its path in the repository, SHA-256)
    "nasdaq100": ("history/nasdaq100.csv", "e2f19b8180450b49c93cfe250b0fbed2e8dad8fc1395a769da812d5a9f7184a8"),
    "sp500": ("history/sp500.csv", "b61609749bed2c1c85fd52c0ecff9f0eb76f76c7c31ae23732a4cb7ee96b66bf"),
    "events": ("event/us.csv", "5a9de7da2474f169be27939f232c6a4162f340d62e139e4d8d5f66c0b6614c3f"),
}
INDEXES: tuple[Index, ...] = ("nasdaq100", "sp500")
LABEL = "비공식 구성 이력 기준"
SOURCE = "unliftedq/index-constitution (MIT) · Wikipedia (CC BY-SA 4.0)"
BREADTH_SOURCE = "비공식 구성 이력 기준 · 토스증권 일봉"
MIN_COVERAGE_PCT = 90           # a day with fewer of its members judged has no value
WARMUP_MARGIN = 5               # sessions read before the first one a 252-session window needs
CSV_BYTES = 1024 * 1024         # each file is tens of kB
DOWNLOAD_TIMEOUT = 30.0
BAR_FILE_BYTES = 1024 * 1024    # a symbol's file: about four years of (date, high, low)
MAX_PAGES = 8                   # pages of one symbol's full read (about 1,000 sessions are needed: 6)
STEP_CALLS = 120                # Toss calls a step
PASS_CALLS = 5000               # ... and a target day (the first full read is about 3,600)
MIN_GAP_SEC = 0.5               # between two calls: two a second at most
STEP_REST_SEC = 30.0            # between two steps of one pass
RETRY_SEC = 900.0               # after a failure every symbol would meet, or no verified constituents
MAX_WAIT_SEC = 6 * 3600.0
SETTLE = UNOFFICIAL_SETTLE      # a session's bars are read this long after its regular close
LATE_RETRIES = 3                # a member read without the day's bar is asked again this many times ...
LATE_GAP = timedelta(minutes=30)  # ... this far apart, the same day (Toss may give a bar late)
BREAKER = 10                    # symbols failing alone in a row: taken as a failure every symbol would meet
_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.\-]{0,19}")   # BRK.B; also a file name, so nothing that leaves the folder


def valid_symbol(symbol: object) -> bool:
    return isinstance(symbol, str) and _SYMBOL.fullmatch(symbol) is not None


def _third_friday(year: int, month: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(4 - first.weekday()) % 7 + 14)


def next_reconstitution(after: date) -> date:
    """The first quarterly change day after ``after``: the Monday after the third Friday of March, June,
    September and December, when the indexes' scheduled changes take effect."""
    year, month = after.year, after.month
    while True:
        if month % 3 == 0 and (monday := _third_friday(year, month) + timedelta(days=3)) > after:
            return monday
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


VALID_BEFORE = next_reconstitution(REVISION_AS_OF)


# ------------------------------------------------------------------ constituents


@dataclass(frozen=True)
class Membership:
    symbol: str
    opt_in: date
    opt_out: date | None        # None: still a member when the history was taken

    def on(self, day: date) -> bool:
        return self.opt_in <= day and (self.opt_out is None or day < self.opt_out)

    def overlaps(self, first: date, last: date) -> bool:
        return self.opt_in <= last and (self.opt_out is None or first < self.opt_out)


@dataclass(frozen=True)
class Constitution:
    revision: str
    as_of: date
    valid_before: date
    history: Mapping[str, tuple[Membership, ...]]     # index -> its membership intervals
    deleted: frozenset[str]                           # ``index_deletion`` codes: never asked for

    def members(self, index: str, day: date) -> set[str]:
        return {m.symbol for m in self.history[index] if m.on(day)}

    def symbols(self, first: date, last: date) -> list[str]:
        """Every symbol to read: a member of either index at some time in [first, last], but no unusable code."""
        wanted = {m.symbol for rows in self.history.values() for m in rows if m.overlaps(first, last)}
        return sorted(wanted - self.deleted)


def parse_history(text: str) -> tuple[Membership, ...]:
    rows = csv.reader(io.StringIO(text, newline=""))
    if next(rows, None) != ["entity_id", "symbol", "opt_in", "opt_out"]:
        raise ValueError("unexpected constituent history header")
    out = []
    for row in rows:
        if not row:
            continue
        if len(row) != 4 or not valid_symbol(row[1]):
            raise ValueError("unexpected constituent history row")
        opt_in = date.fromisoformat(row[2])
        opt_out = date.fromisoformat(row[3]) if row[3] else None
        if opt_out is not None and opt_out <= opt_in:
            raise ValueError("a membership must end after it starts")
        out.append(Membership(row[1], opt_in, opt_out))
    return tuple(out)


def parse_deleted(text: str) -> frozenset[str]:
    """The ``index_deletion`` events' old symbols: codes no longer usable (no successor in the dataset)."""
    rows = csv.DictReader(io.StringIO(text, newline=""))
    if not {"event_date", "event_type", "old_symbol", "new_symbol"} <= set(rows.fieldnames or ()):
        raise ValueError("unexpected constituent event header")
    return frozenset(row["old_symbol"].strip() for row in rows
                     if row["event_type"] == "index_deletion" and (row["old_symbol"] or "").strip())


def verified(raw: bytes, digest: str) -> bool:
    return len(raw) <= CSV_BYTES and hashlib.sha256(raw).hexdigest() == digest


async def download(url: str, transport: httpx.AsyncBaseTransport | None = None) -> bytes:
    """A public file of at most CSV_BYTES (no redirect, no credentials). ``transport``: the tests'."""
    body = bytearray()
    async with (httpx.AsyncClient(timeout=DOWNLOAD_TIMEOUT, follow_redirects=False, transport=transport,
                                  headers={"User-Agent": "trading-desk"}) as client,
                client.stream("GET", url) as response):
        response.raise_for_status()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > CSV_BYTES:
                raise ValueError("constituent file too large")
    return bytes(body)


# ------------------------------------------------------------------ the windows of dates


def target_day(now: datetime, valid_before: date) -> date:
    """The last US session closed SETTLE ago or more, before ``valid_before`` (later ones are not computed)."""
    day = market_calendar.local_today("us", now)
    if not (market_calendar.is_open("us", day) and now >= market_calendar.session_close("us", day) + SETTLE):
        day = market_calendar.previous_open("us", day)
    while day >= valid_before:
        day = market_calendar.previous_open("us", day)
    return day


def quiet_until(now: datetime) -> datetime | None:
    """While the US regular session is open - and SETTLE after it closes - no bar is read: until when."""
    day = market_calendar.local_today("us", now)
    if not market_calendar.is_open("us", day):
        return None
    opens, closes = market_calendar.session_bounds("us", day)
    return closes + SETTLE if opens <= now < closes + SETTLE else None


def next_ready(day: date) -> datetime:
    """When the session after ``day`` can be read."""
    following = market_calendar.next_open("us", day)
    return market_calendar.session_close("us", following) + SETTLE


def span(day: date) -> tuple[date, date]:
    """(the first session read, the first day shown) for a snapshot of ``day``: three years shown, and before
    them the 251 sessions the first one's window needs plus WARMUP_MARGIN."""
    shown = _range_start(day, "3y")
    before = _sessions("us", shown - timedelta(days=2 * LOOKBACK), shown - timedelta(days=1))
    return before[-(LOOKBACK - 1 + WARMUP_MARGIN)], shown


# ------------------------------------------------------------------ a symbol's bars on disk


Bars = dict[date, tuple[float, float]]


@dataclass
class Stored:
    """A symbol's file. ``start``: the first day its bars are complete from (or the listing - Toss had no older
    page); None when its last full read stopped short. ``through``: the last session it was read for (a member
    read without that session's bar: only once asked again LATE_RETRIES times). ``failed_for``: the session its
    read failed on alone (not asked again for it)."""
    start: date | None = None
    through: date | None = None
    failed_for: date | None = None
    bars: Bars = field(default_factory=dict)


def bars_path(folder: Path, symbol: str) -> Path:
    if not valid_symbol(symbol):
        raise ValueError("invalid symbol")
    return folder / f"{symbol}.json"


def _day_or_none(value) -> date | None:
    return None if value is None else date.fromisoformat(value)


def load_bars(folder: Path, symbol: str) -> Stored | None:
    """The symbol's file, or None (none yet, or one not readable - read again in full)."""
    try:
        with bars_path(folder, symbol).open("rb") as stream:
            raw = stream.read(BAR_FILE_BYTES + 1)
        if len(raw) > BAR_FILE_BYTES:
            raise ValueError("bar file too large")
        data = json.loads(raw.decode("utf-8"))
        if data.get("version") != 1 or data.get("symbol") != symbol:
            raise ValueError("another file")
        bars: Bars = {}
        for day, high, low in data["bars"]:
            high, low = float(high), float(low)
            if not (math.isfinite(high) and 0 < low <= high):
                raise ValueError("invalid bar")
            bars[date.fromisoformat(day)] = (high, low)
        return Stored(_day_or_none(data["start"]), _day_or_none(data["through"]), _day_or_none(data["failed_for"]),
                      bars)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError) as exc:
        log.warning("US breadth bars of %s unreadable: %s", symbol, type(exc).__name__)
        return None


def save_bars(folder: Path, symbol: str, stored: Stored) -> None:
    payload = json.dumps({
        "version": 1, "symbol": symbol,
        "start": stored.start and stored.start.isoformat(),
        "through": stored.through and stored.through.isoformat(),
        "failed_for": stored.failed_for and stored.failed_for.isoformat(),
        "bars": [[day.isoformat(), high, low] for day, (high, low) in sorted(stored.bars.items())],
    }, separators=(",", ":")).encode("utf-8")
    _replace(bars_path(folder, symbol), payload)


def _replace(path: Path, payload: bytes) -> None:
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


def _bar_date(bar) -> date | None:
    """A daily bar's trading day as the broker wrote it (desk.broker.base.Broker.daily_page: YYYY-MM-DD) - never
    moved to another zone, which could shift it a day."""
    try:
        return date.fromisoformat(bar.at[:10])
    except (AttributeError, TypeError, ValueError):
        return None


def clean(bars, day: date) -> Bars:
    """A page's finished sessions up to ``day``: today's bar in progress, a non-session and an invalid range are
    left out."""
    out: Bars = {}
    for bar in bars:
        when = _bar_date(bar)
        try:
            high, low = float(bar.high), float(bar.low)
        except (AttributeError, TypeError, ValueError):
            continue
        if when is None or when > day or not market_calendar.is_open("us", when):
            continue
        if math.isfinite(high) and math.isfinite(low) and 0 < low <= high:
            out[when] = (high, low)
    return out


def _same(saved: Bars, fresh: Bars) -> bool:
    """The overlap of two reads agrees: some days in both but the saved last one, and each the same high and low
    (a split or another adjustment re-prices every older day). The saved last day is left out: its bar may have
    changed since (an after-hours fix), and the new read replaces it."""
    both = (saved.keys() & fresh.keys()) - {max(saved, default=None)}
    return bool(both) and all(math.isclose(saved[d][0], fresh[d][0], rel_tol=1e-9)
                              and math.isclose(saved[d][1], fresh[d][1], rel_tol=1e-9) for d in both)


# ------------------------------------------------------------------ the snapshot


def build(index: Index, constitution: Constitution, day: date,
          read: Callable[[str], Bars | None]) -> UnofficialSnapshot:
    """The unofficial snapshot of ``index`` as of ``day`` with desk.market_diagnosis's own computation: every
    session from the first one read, each day's members from the history and every symbol's bars (also before
    it entered: the window needs them), a day with fewer than MIN_COVERAGE_PCT of its members judged left
    without a value. ``read(symbol)`` gives a symbol's bars (None: none)."""
    first, shown = span(day)
    sessions = _sessions("us", first, _monday(day) + timedelta(days=6))
    where = {d: i for i, d in enumerate(sessions)}
    history = constitution.history[index]
    wanted = sorted({m.symbol for m in history if m.overlaps(first, day)} - constitution.deleted)
    highs: dict[str, array] = {}
    lows: dict[str, array] = {}
    for symbol in wanted:           # one file at a time, kept as two arrays: hundreds of symbols, ~1,000 days
        bars = read(symbol)
        if not bars:
            continue
        high, low = array("d", [math.nan]) * len(sessions), array("d", [math.nan]) * len(sessions)
        for when, (h, lo) in bars.items():
            if (i := where.get(when)) is not None and when <= day:
                high[i], low[i] = h, lo
        highs[symbol], lows[symbol] = high, low

    def rows() -> Iterator[DailyInput]:
        for i, when in enumerate(sessions):
            if when > day:
                return
            bars = {s: (h[i], lows[s][i]) for s, h in highs.items() if not math.isnan(h[i])}
            yield DailyInput.model_construct(date=when, members={m.symbol for m in history if m.on(when)},
                                             bars=bars, pbr=None)

    header = InputHeader(index=index, version=1, as_of=day, baseline_start=shown, sessions=sessions,
                         breadth_source=BREADTH_SOURCE, pbr_source=None)
    windows: dict[str, PriceWindow] = {}
    snapshot = _build(header, rows(), min_coverage_pct=MIN_COVERAGE_PCT, windows=windows)
    last = where[day]
    members = constitution.members(index, day)
    judged = missing = short = 0
    for symbol in members:          # as _observe_breadth judged them on the day
        window = windows.get(symbol)
        if window is None or window.last != last:
            missing += 1
        elif window.length >= LOOKBACK:
            judged += 1
        else:
            short += 1
    info = Constituents(basis="unofficial", label=LABEL, source=SOURCE, revision=constitution.revision,
                        as_of=constitution.as_of, valid_before=constitution.valid_before, members=len(members),
                        judged=judged, missing=missing, short_history=short,
                        coverage_pct=round(judged / len(members) * 100, 1) if members else 0.0,
                        min_coverage_pct=MIN_COVERAGE_PCT, day=day)
    return UnofficialSnapshot.model_validate({
        **snapshot.model_dump(), "constituents": info.model_dump(),
        "breadth": [w.model_dump() for w in snapshot.breadth if w.week >= _monday(shown)],
    })


# ------------------------------------------------------------------ the collector


class _Stop(Exception):
    """A read failed the way every next symbol's would."""


def stops(broker, exc: Exception) -> bool:
    """A failure that is not one symbol's: the token, 401 · 403 · 429 (the broker's ``_stops_quotes``), a 5xx,
    or no status at all (the network, a timeout). The symbol's own: a 4xx past those, or an answer about it not
    understood (desk.broker.toss: a parse error, or its redacted form) - else one odd answer would hold every
    step back for good."""
    if broker._stops_quotes(exc):
        return True
    if isinstance(exc, (ValueError, KeyError, TypeError, AttributeError)) or (
            isinstance(exc, TossError) and str(exc) == _MALFORMED_RESPONSE):
        return False
    status = getattr(exc, "status", None)
    return not isinstance(status, int) or not 400 <= status < 500


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Collector:
    """The ``market_breadth_us`` job: each ``step`` reads the next symbols' daily bars and, once every symbol is
    read for the last closed session, writes both indexes' unofficial snapshots. Every state is on disk under
    ``folder`` (desk.market_diagnosis.DEFAULT_PATH's folder): the constituents, ``us-bars/`` and the snapshots."""

    def __init__(self, broker, folder: Path, *, clock: Callable[[], datetime] = _utcnow,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 monotonic: Callable[[], float] = time.monotonic,
                 fetch: Callable[[str], Awaitable[bytes]] = download,
                 revision: str = REVISION, as_of: date = REVISION_AS_OF,
                 files: Mapping[str, tuple[str, str]] = FILES,
                 report: Callable[[str], None] | None = None) -> None:
        self.broker = broker
        self.folder = folder
        self.bars = folder / "us-bars"
        self.clock, self.sleep, self.monotonic, self.fetch = clock, sleep, monotonic, fetch
        self.revision, self.as_of, self.files = revision, as_of, files
        self.report = report                             # a step that did not do its work (desk.api: /api/status)
        self.valid_before = next_reconstitution(as_of)
        self.constitution: Constitution | None = None
        self.calls = 0                                   # this step's
        self.pass_day: date | None = None
        self.pass_calls = 0                              # this target day's
        self._last_call: float | None = None
        self._seen: dict[str, Stored] = {}               # symbol -> its file's dates and last bar (_brief)
        self._late: dict[str, tuple[int, datetime]] = {}   # member without the day's bar -> (asked again, when next)
        self._failing: dict[str, Stored] = {}            # the symbols failing alone in a row, not saved yet
        self._expired_logged = False

    # --- the constituents

    async def _constituents(self) -> Constitution:
        if self.constitution is None:
            folder = self.folder / "us-constitution" / self.revision
            texts = {}
            for name, (path, digest) in self.files.items():
                local = folder / f"{name}.csv"
                raw = await asyncio.to_thread(_read_small, local)
                if raw is None or not verified(raw, digest):
                    raw = await self.fetch(RAW_URL.format(revision=self.revision, path=path))
                    if not verified(raw, digest):
                        raise ValueError("constituent file does not match its pinned SHA-256")
                    await asyncio.to_thread(_replace, local, raw)
                texts[name] = raw.decode("utf-8")
            self.constitution = Constitution(
                self.revision, self.as_of, self.valid_before,
                {index: parse_history(texts[index]) for index in INDEXES}, parse_deleted(texts["events"]))
        return self.constitution

    # --- one step

    async def step(self) -> float:
        now = self.clock()
        if (quiet := quiet_until(now)) is not None:
            return _wait(now, quiet)
        try:
            constitution = await self._constituents()
        except Exception as exc:  # noqa: BLE001 - nothing is read until they download and verify
            return self._halt(f"constituent history not available ({type(exc).__name__})")
        day = target_day(now, constitution.valid_before)
        rest = next_ready(day)
        if target_day(now, date.max) >= constitution.valid_before:      # the pinned history ends before today
            rest = now + timedelta(seconds=MAX_WAIT_SEC)
            self._trouble(f"the constituent history is valid before {constitution.valid_before} only: "
                          "pin a newer revision", quiet=self._expired_logged)    # logged once
            self._expired_logged = True
        first, _shown = span(day)
        symbols = constitution.symbols(first, day)
        members = set().union(*(constitution.members(index, day) for index in INDEXES))
        if self.pass_day != day:
            self.pass_day, self.pass_calls = day, 0
            self._late.clear()
            self._failing.clear()
        self.calls = 0
        await asyncio.to_thread(self._scan, symbols)
        for symbol in symbols:
            seen, late = self._seen.get(symbol), self._late.get(symbol)
            if seen is not None and (seen.failed_for == day or (seen.through is not None and seen.through >= day)):
                continue
            if symbol in self._failing or (late is not None and late[1] > self.clock()):
                continue
            if self.pass_calls + MAX_PAGES + 1 > PASS_CALLS:
                self._trouble(f"the day's {PASS_CALLS} calls are spent; the rest wait for the next session")
                return _wait(now, rest)
            if self.calls + MAX_PAGES + 1 > STEP_CALLS:
                return STEP_REST_SEC
            if (quiet := quiet_until(self.clock())) is not None:   # the session opened during the step
                return _wait(self.clock(), quiet)
            stored = await asyncio.to_thread(load_bars, self.bars, symbol) if seen is not None else None
            try:
                result = await self._read(symbol, day, first, stored)
            except _Stop as stop:
                # the bars saved so far stay; no snapshot from a collection cut short
                self._failing.clear()
                return self._halt(f"Toss reads stopped ({type(stop.__cause__).__name__})")
            if result.failed_for == day:       # the symbol's own failure - unless the next ones fail too
                self._late.pop(symbol, None)
                self._failing[symbol] = result
                if len(self._failing) >= BREAKER:
                    self._failing.clear()      # none of them is left missing for the day: asked again later
                    return self._halt(f"{BREAKER} symbols failed in a row")
                continue
            await self._confirm()
            if symbol in members and day not in result.bars:
                result = self._hold(symbol, result, stored)
            else:
                self._late.pop(symbol, None)
            await asyncio.to_thread(save_bars, self.bars, symbol, result)
            self._seen[symbol] = _brief(result)
        await self._confirm()
        await asyncio.to_thread(self.publish, constitution, day)
        return _wait(self.clock(), min([rest, *(due for _asked, due in self._late.values())]))

    def _trouble(self, what: str, *, quiet: bool = False) -> None:
        """A step that did not do its work: logged (unless ``quiet``) and shown on /api/status."""
        if not quiet:
            log.warning("US breadth: %s", what)
        if self.report is not None:
            self.report(what)

    def _halt(self, what: str) -> float:
        self._trouble(what)
        return RETRY_SEC

    async def _confirm(self) -> None:
        """The failures before a read that worked were the symbols' own: each saved, missing for the day."""
        for symbol, result in self._failing.items():
            await asyncio.to_thread(save_bars, self.bars, symbol, result)
            self._seen[symbol] = _brief(result)
        self._failing.clear()

    def _hold(self, symbol: str, result: Stored, stored: Stored | None) -> Stored:
        """A member read without the day's bar (Toss may give it later): not taken as read for the day until it is
        asked again LATE_GAP later, LATE_RETRIES times."""
        asked = self._late.pop(symbol, (0, None))[0]
        if asked >= LATE_RETRIES:
            return result
        self._late[symbol] = (asked + 1, self.clock() + LATE_GAP)
        return replace(result, through=stored.through if stored is not None else None)

    def _scan(self, symbols: list[str]) -> None:
        """Each symbol's file dates, once a process (a restart carries on from them)."""
        for symbol in symbols:
            if symbol not in self._seen:
                stored = load_bars(self.bars, symbol)
                if stored is not None:
                    self._seen[symbol] = _brief(stored)

    async def _page(self, symbol: str, before: str | None):
        """One call, MIN_GAP_SEC after the last: (bars, next before), or None when it failed for this symbol."""
        if self._last_call is not None and (wait := self._last_call + MIN_GAP_SEC - self.monotonic()) > 0:
            await self.sleep(wait)
        self.calls += 1
        self.pass_calls += 1
        try:
            return await self.broker.daily_page(symbol, before)
        except Exception as exc:          # sorted: the symbol's alone, or every symbol's
            if stops(self.broker, exc):
                raise _Stop from exc
            log.info("US breadth: %s not read this session (%s)", symbol, type(exc).__name__)
            return None
        finally:
            self._last_call = self.monotonic()

    async def _read(self, symbol: str, day: date, first: date, stored: Stored | None) -> Stored:
        """The symbol's bars for ``day``: one page on top of a complete file whose overlap agrees, else all of
        them again (a split re-prices the past, and a page that does not reach the file leaves a gap)."""
        latest = None
        if stored is not None and stored.bars and stored.start is not None and stored.start <= first:
            latest = await self._page(symbol, None)
            if latest is None:
                return _failed(stored, day)
            fresh = clean(latest[0], day)
            if _same(stored.bars, fresh):
                bars = {d: v for d, v in {**stored.bars, **fresh}.items() if d >= first}
                return Stored(stored.start, day, None, bars)
        return await self._full(symbol, day, first, stored, latest)

    async def _full(self, symbol: str, day: date, first: date, stored: Stored | None, latest=None) -> Stored:
        """Page after page back to ``first`` (``latest``: the newest page, already read), at most MAX_PAGES, and
        never past a page that does not go further back than the one before it."""
        bars: Bars = {}
        before: str | None = None
        asked: set[str] = set()
        oldest: date | None = None
        complete = False
        for _ in range(MAX_PAGES):
            got = latest if before is None and latest is not None else await self._page(symbol, before)
            if got is None:
                return _failed(stored, day)
            page, following = got
            days = [d for d in map(_bar_date, page) if d is not None]
            if not days:
                complete = True                     # nothing older
                break
            if oldest is not None and min(days) >= oldest:
                break                               # the pages do not go back: stop, short
            oldest = min(days)
            bars.update(clean(page, day))
            if oldest <= first:
                complete = True
                break
            if following is None:                   # a full page without a cursor may not be the oldest
                complete = len(page) < CANDLE_PAGE
                break
            if following in asked:
                break
            asked.add(following)
            before = following
        if not bars:
            return _failed(stored, day)             # Toss has no bars of it
        return Stored(first if complete else None, day, None, {d: v for d, v in bars.items() if d >= first})

    # --- the snapshots

    def publish(self, constitution: Constitution, day: date) -> None:
        """Each index's snapshot of ``day``: not yet while fewer than MIN_COVERAGE_PCT of its members have the
        day's bar and some are still to be asked again, and again once more of them have it (a late bar)."""
        for index in INDEXES:
            members = constitution.members(index, day)
            have = sum(1 for s in members if (seen := self._seen.get(s)) is not None and day in seen.bars)
            if have * 100 < MIN_COVERAGE_PCT * len(members) and any(s in self._late for s in members):
                continue
            path = unofficial_path(self.folder, index)
            current = _load(path, index, UnofficialSnapshot).snapshot
            if (isinstance(current, UnofficialSnapshot) and current.as_of == day
                    and current.constituents.revision == constitution.revision
                    and current.constituents.members - current.constituents.missing == have):
                continue
            snapshot = build(index, constitution, day, lambda symbol: _bars_of(self.bars, symbol))
            _replace_snapshot(snapshot, path)
            info = snapshot.constituents
            log.info("US breadth %s %s: %d/%d members judged", index, day, info.judged, info.members)


def _bars_of(folder: Path, symbol: str) -> Bars | None:
    stored = load_bars(folder, symbol)
    return stored.bars if stored is not None else None


def _brief(stored: Stored) -> Stored:
    """What a step keeps of a symbol's file: its dates and its last bar (whether it has the day's)."""
    last = max(stored.bars, default=None)
    return Stored(stored.start, stored.through, stored.failed_for, {} if last is None else {last: stored.bars[last]})


def _failed(stored: Stored | None, day: date) -> Stored:
    """A read that failed for the symbol alone: its bars kept, missing for ``day`` and not asked again for it."""
    if stored is None:
        return Stored(None, None, day, {})
    return Stored(stored.start, stored.through, day, stored.bars)


def _read_small(path: Path) -> bytes | None:
    try:
        with path.open("rb") as stream:
            return stream.read(CSV_BYTES + 1)
    except FileNotFoundError:
        return None


def _wait(now: datetime, until: datetime) -> float:
    return min(max((until - now).total_seconds(), STEP_REST_SEC), MAX_WAIT_SEC)
