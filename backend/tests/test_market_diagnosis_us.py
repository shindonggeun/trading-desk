"""#1034 the US indexes' unofficial 52-week highs and lows (desk.market_diagnosis_us): synthetic constituent CSVs and
a fake Toss only - no download, no Toss call, no real index data."""

import asyncio
import hashlib
import json
import logging
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from desk import market_calendar, market_diagnosis, roles
from desk import market_diagnosis_us as us
from desk.broker import toss as toss_module
from desk.broker.base import Bar
from desk.broker.toss import TossBroker, TossError
from tests.test_api import PASSWORD, _client
from tests.test_prices import _toss

D1 = date(2026, 12, 21)                                 # Monday
D2 = date(2026, 12, 22)                                 # Tuesday
NOW1 = datetime(2026, 12, 21, 22, tzinfo=UTC)           # 17:00 New York: D1 closed half an hour ago and more
NOW2 = datetime(2026, 12, 22, 22, tzinfo=UTC)
ROUTE = "/api/market/diagnosis"

FILLERS = [f"N{i:02d}" for i in range(1, 9)]        # long-listed members: the day's coverage passes 90%
NDX = """entity_id,symbol,opt_in,opt_out
us:aaa,AAA,2010-01-04,
us:bbb,BBB,2010-01-04,
us:gone,GONE,2010-01-04,2025-03-24
""" + "".join(f"us:{s.lower()},{s},2010-01-04,\n" for s in FILLERS) + """us:newco,NEWCO,2026-06-22,
"""
SPX = """entity_id,symbol,opt_in,opt_out
us:aaa,AAA,2010-01-04,
us:brk,BRK.B,2010-01-04,
us:ccc,CCC,2010-01-04,
us:left,LEFT,2010-01-04,2024-06-24
"""
EVENTS = """event_date,event_type,old_symbol,new_symbol,old_name,new_name,source_url,notes
2025-03-24,index_deletion,GONE,,Gone Inc.,,https://example.invalid/gone,synthetic
2020-01-02,ticker_change,OLDB,BBB,Old B,B Inc.,https://example.invalid/b,synthetic
"""
TEXTS = {"nasdaq100": NDX, "sp500": SPX, "events": EVENTS}
FILES = {name: (path, hashlib.sha256(TEXTS[name].encode()).hexdigest())
         for name, (path, _digest) in us.FILES.items()}
SERIES_START = date(2022, 6, 1)


def _sessions(first, last):
    return market_diagnosis._sessions("us", first, last)


def _flat(first=SERIES_START, last=date(2026, 12, 31), high=10.0, low=5.0):
    return {d: (high, low) for d in _sessions(first, last)}


def _stamp(day):
    # a daily bar's ``at`` as desk.broker.toss.TossBroker.daily_page gives it: the trading day as Toss wrote it
    return day.isoformat()


class FakeToss:
    """daily_page over each symbol's (high, low) by date, newest ``page`` first; ``nextBefore`` = the page's oldest
    date. ``today`` adds a bar in progress to the newest page."""
    name = "toss"
    _stops_quotes = TossBroker._stops_quotes

    def __init__(self, series, page=500, today=None):
        self.series, self.page, self.today = series, page, today
        self.asked: list[tuple[str, str | None]] = []
        self.fail: dict[str, Exception] = {}

    async def daily_page(self, symbol, before=None):
        self.asked.append((symbol, before))
        if symbol in self.fail:
            raise self.fail[symbol]
        bars = self.series.get(symbol, {})
        days = sorted(d for d in bars if before is None or d < date.fromisoformat(before))
        chunk = days[-self.page:]
        out = [Bar(_stamp(d), bars[d][1], bars[d][0], bars[d][1], bars[d][0], 1.0) for d in chunk]
        if before is None and self.today is not None and bars:
            out.append(Bar(_stamp(self.today), 1, 999, 1, 2, 1))
        return out, (chunk[0].isoformat() if len(days) > len(chunk) else None)

    def symbols(self):
        return [s for s, _ in self.asked]


class Clock:
    def __init__(self, now):
        self.now, self.tick, self.waits = now, 1000.0, []

    async def sleep(self, seconds):
        self.waits.append(seconds)
        self.tick += seconds


def _fetch(texts=TEXTS, calls=None):
    by_url = {us.RAW_URL.format(revision=us.REVISION, path=path): texts[name].encode()
              for name, (path, _digest) in us.FILES.items()}

    async def fetch(url):
        if calls is not None:
            calls.append(url)
        return by_url[url]
    return fetch


def _collector(tmp_path, broker, clock, **kw):
    kw.setdefault("fetch", _fetch())
    return us.Collector(broker, tmp_path, clock=lambda: clock.now, sleep=clock.sleep, monotonic=lambda: clock.tick,
                        files=FILES, **kw)


ALL = sorted(["AAA", "BBB", "BRK.B", "CCC", "LEFT", "NEWCO", *FILLERS])


def _series():
    return {s: _flat() for s in ("AAA", "BBB", "CCC", "BRK.B", "LEFT", *FILLERS)} | {
        "NEWCO": _flat(first=date(2026, 6, 22)), "GONE": _flat()}


def _run(coro):
    return asyncio.run(coro)


def _constitution(members, deleted=(), as_of=D1):
    return us.Constitution(us.REVISION, as_of, us.next_reconstitution(as_of),
                           {"nasdaq100": tuple(members), "sp500": ()}, frozenset(deleted))


# ------------------------------------------------------------------ constituents and dates


def test_membership_counts_from_opt_in_and_ends_before_opt_out():
    gone = us.Membership("GONE", date(2025, 1, 2), date(2025, 3, 24))
    stays = us.Membership("AAA", date(2025, 1, 2), None)
    assert not gone.on(date(2024, 12, 31)) and gone.on(date(2025, 1, 2)) and gone.on(date(2025, 3, 21))
    assert not gone.on(date(2025, 3, 24))
    assert stays.on(date(2099, 1, 1))
    history = us.parse_history(NDX)
    assert us.Membership("NEWCO", date(2026, 6, 22), None) in history
    constitution = _constitution(history, us.parse_deleted(EVENTS))
    assert constitution.members("nasdaq100", date(2025, 3, 21)) == {"AAA", "BBB", "GONE", *FILLERS}
    assert constitution.members("nasdaq100", date(2025, 3, 24)) == {"AAA", "BBB", *FILLERS}
    assert constitution.members("nasdaq100", date(2026, 6, 19)) == {"AAA", "BBB", *FILLERS}
    assert constitution.members("nasdaq100", date(2026, 6, 22)) == {"AAA", "BBB", "NEWCO", *FILLERS}
    assert us.parse_deleted(EVENTS) == {"GONE"}                       # a ticker change is not a deletion
    assert constitution.symbols(date(2024, 1, 2), D1) == sorted(["AAA", "BBB", "NEWCO", *FILLERS])   # never GONE


def test_history_and_file_names_refuse_symbols_that_could_leave_the_folder(tmp_path):
    with pytest.raises(ValueError):
        us.parse_history("entity_id,symbol,opt_in,opt_out\nus:x,../x,2020-01-02,\n")
    with pytest.raises(ValueError):
        us.parse_history("entity_id,symbol,opt_in,opt_out\nus:x,X,2020-01-02,2020-01-02\n")
    with pytest.raises(ValueError):
        us.parse_history("id,symbol,start,end\n")
    for bad in ("..", ".A", "A/B", "a", "", "A" * 21):
        with pytest.raises(ValueError):
            us.bars_path(tmp_path, bad)
    assert us.bars_path(tmp_path, "BRK.B") == tmp_path / "BRK.B.json"


@pytest.mark.parametrize("bar", ['["2026-12-18",1{zeros},1]', '["2026-12-18",1e999,1]', '["2026-12-18",2,"x"]'],
                         ids=["overflow", "infinite", "text"])
def test_a_damaged_bar_file_is_read_again_in_full(tmp_path, bar):
    (tmp_path / "AAA.json").write_text('{"version":1,"symbol":"AAA","start":null,"through":null,"failed_for":null,'
                                       f'"bars":[{bar.format(zeros="0" * 400)}]}}', encoding="utf-8")
    assert us.load_bars(tmp_path, "AAA") is None


def _answer(status, **kw):
    return lambda request: httpx.Response(status, **kw)


@pytest.mark.parametrize("answer", [
    _answer(302, headers={"Location": "https://example.invalid/elsewhere.csv"}), _answer(500),
    _answer(200, content=b"x" * (us.CSV_BYTES + 1)),
], ids=["redirect", "5xx", "too-large"])
def test_a_download_that_is_not_the_file_raises_and_saves_nothing(tmp_path, answer):
    asked = []
    transport = httpx.MockTransport(lambda request: asked.append(request.url.host) or answer(request))
    with pytest.raises((httpx.HTTPStatusError, ValueError)):
        _run(us.download("https://raw.githubusercontent.com/x/y.csv", transport))
    broker, clock = FakeToss(_series()), Clock(NOW1)
    collector = _collector(tmp_path, broker, clock, fetch=lambda url: us.download(url, transport))
    assert _run(collector.step()) == us.RETRY_SEC
    assert broker.asked == [] and not (tmp_path / "us-constitution").exists()
    assert asked == ["raw.githubusercontent.com"] * 2                    # a redirect is not followed


def test_a_download_asks_without_credentials():
    seen = []
    transport = httpx.MockTransport(lambda request: seen.append(request.headers) or httpx.Response(200, content=b"a,b"))
    assert _run(us.download("https://raw.githubusercontent.com/x/y.csv", transport)) == b"a,b"
    assert seen[0]["user-agent"] == "trading-desk" and "authorization" not in seen[0] and "cookie" not in seen[0]


@pytest.mark.parametrize(("after", "expected"), [
    (date(2026, 12, 21), date(2027, 3, 22)),   # the pinned revision's day: the next change is March's
    (date(2026, 12, 20), date(2026, 12, 21)),
    (date(2027, 3, 22), date(2027, 6, 21)),
    (date(2027, 6, 21), date(2027, 9, 20)),
    (date(2027, 9, 20), date(2027, 12, 20)),
])
def test_the_next_reconstitution_is_the_monday_after_the_third_friday_of_a_quarter(after, expected):
    assert us.next_reconstitution(after) == expected
    assert expected.weekday() == 0 and (expected - timedelta(days=3)).day in range(15, 22)


def test_the_pinned_history_is_used_only_before_the_next_reconstitution():
    assert us.VALID_BEFORE == date(2027, 3, 22)
    late = datetime(2027, 4, 6, 22, tzinfo=UTC)
    assert us.target_day(late, us.VALID_BEFORE) == date(2027, 3, 19)
    assert us.target_day(NOW1, us.VALID_BEFORE) == D1
    assert us.target_day(NOW1 - timedelta(minutes=31), us.VALID_BEFORE) == date(2026, 12, 18)   # D1 not settled


# ------------------------------------------------------------------ the computation


def _bars_for(symbols, day, last_day=None):
    first, _shown = us.span(day)
    out = {s: _flat(first, day) for s in symbols}
    for s, bar in (last_day or {}).items():
        if bar is None:
            out[s].pop(day)
        else:
            out[s][day] = bar
    return out


def test_ninety_percent_of_the_members_judged_is_enough_and_less_gives_no_value():
    members = [us.Membership(f"S{i}", date(2010, 1, 4), None) for i in range(10)]
    constitution = _constitution(members)
    # nine of ten judged on D1: exactly 90% - the day counts
    bars = _bars_for([f"S{i}" for i in range(10)], D1, {"S0": (11, 5), "S1": (10, 4), "S9": None})
    week = us.build("nasdaq100", constitution, D1, bars.get).breadth[-1]
    assert week.as_of == D1 and week.coverage.observed_days == 1
    assert (week.high_pct, week.low_pct) == pytest.approx((100 / 9, 100 / 9))
    # eight of ten: no value that day (nothing made up), the week keeps its earlier days only
    bars = _bars_for([f"S{i}" for i in range(10)], D1, {"S0": (11, 5), "S8": None, "S9": None})
    snapshot = us.build("nasdaq100", constitution, D1, bars.get)
    week = snapshot.breadth[-1]
    assert week.week == D1 and week.as_of is None and week.value is None
    assert week.coverage.model_dump() == {"observed_days": 0, "expected_days": 1}
    assert snapshot.breadth[-2].as_of == date(2026, 12, 18) and snapshot.breadth[-2].value == 0
    info = snapshot.constituents
    assert (info.members, info.judged, info.missing, info.short_history) == (10, 8, 2, 0)
    assert (info.coverage_pct, info.min_coverage_pct, info.day) == (80.0, 90, D1)


def test_the_members_split_into_judged_missing_and_short_history():
    members = [us.Membership(s, date(2010, 1, 4), None) for s in ("A", "B", "C", "GONE", "NOBARS")]
    members.append(us.Membership("NEW", date(2026, 11, 2), None))
    constitution = _constitution(members, deleted={"GONE"})
    bars = _bars_for(["A", "B", "C"], D1, {"A": (11, 5)})
    bars["NEW"] = _flat(date(2026, 6, 1), D1)                       # listed half a year ago
    bars["GONE"] = _flat(us.span(D1)[0], D1)                         # never used, even if handed in
    snapshot = us.build("nasdaq100", constitution, D1, bars.get)
    info = snapshot.constituents
    assert (info.members, info.judged, info.missing, info.short_history) == (6, 3, 2, 1)
    assert info.members == info.judged + info.missing + info.short_history
    assert info.coverage_pct == 50.0
    assert snapshot.breadth_source == us.BREADTH_SOURCE and snapshot.pbr == [] and snapshot.pbr_source is None
    assert (info.revision, info.as_of, info.valid_before) == (us.REVISION, D1, date(2027, 3, 22))
    # three years shown: the warm-up weeks before them are not in the snapshot
    assert snapshot.breadth[0].week == market_diagnosis._monday(us.span(D1)[1])


def test_the_unofficial_breadth_is_the_approved_files_computation():
    # the same bars and members through the approved export path give the same weeks (full coverage)
    members = [us.Membership(s, date(2010, 1, 4), None) for s in ("A", "B", "C")]
    first, shown = us.span(D1)
    sessions = _sessions(first, market_diagnosis._monday(D1) + timedelta(days=6))
    shapes = {"A": lambda i: (10 + i * 0.01, 5), "B": lambda i: (10, 5),
              "C": lambda i: (10 + i % 5, 5 - (i % 4) * 0.5)}
    bars = {s: {d: shape(i) for i, d in enumerate(sessions) if d <= D1} for s, shape in shapes.items()}
    ours = us.build("nasdaq100", _constitution(members), D1, bars.get)
    header = {"version": 1, "index": "nasdaq100", "as_of": D1.isoformat(), "baseline_start": shown.isoformat(),
              "sessions": [d.isoformat() for d in sessions], "breadth_source": "x", "pbr_source": None}
    rows = [{"date": d.isoformat(), "members": ["A", "B", "C"],
             "bars": {s: bars[s][d] for s in bars}} for d in sessions if d <= D1]
    approved = market_diagnosis.build([json.dumps(header), *map(json.dumps, rows)])
    expected = [w for w in approved.breadth if w.week >= market_diagnosis._monday(shown)]
    assert ours.breadth == expected
    assert any(w.value not in (None, 0) for w in ours.breadth)


# ------------------------------------------------------------------ Toss' daily pages


def test_toss_daily_page_asks_adjusted_daily_bars_and_passes_next_before_back_as_it_came():
    asked = []

    def handler(request):
        asked.append(dict(request.url.params))
        first = "before" not in request.url.params
        rows = [{"timestamp": "2026-12-18T00:00:00-05:00", "openPrice": "1,000", "highPrice": "1,010.5",
                 "lowPrice": "990", "closePrice": "1,005", "volume": "7"},
                {"timestamp": "2026-12-17", "openPrice": "1", "highPrice": "2", "lowPrice": "1", "closePrice": "2"}]
        return httpx.Response(200, json={"result": {
            "candles": rows if first else rows[1:],
            "nextBefore": "2026-12-17T00:00:00-05:00" if first else None}})

    toss = _toss(handler)

    async def go():
        page, following = await toss.daily_page("BRK.B")
        older, last = await toss.daily_page("BRK.B", following)
        return page, following, older, last
    page, following, older, last = asyncio.run(go())
    assert asked[0] == {"symbol": "BRK.B", "interval": "1d", "count": "200", "adjusted": "true"}
    assert asked[1] == {**asked[0], "before": "2026-12-17T00:00:00-05:00"}
    assert following == "2026-12-17T00:00:00-05:00" and last is None
    assert [b.at for b in page] == ["2026-12-17", "2026-12-18"]                           # oldest first
    assert (page[1].high, page[1].low) == (1010.5, 990)
    assert us.clean(page, D1) == {date(2026, 12, 17): (2, 1), date(2026, 12, 18): (1010.5, 990)}
    assert [b.at for b in older] == [page[0].at]


@pytest.mark.parametrize("written", ["{}T00:00:00+09:00", "{}T00:00:00-05:00", "{}T00:00:00Z",
                                     "{}T14:00:00+09:00", "{}"])
def test_a_daily_bar_is_the_day_toss_writes_whatever_the_offset(written):
    # Toss' spec: a 1d stamp is the trading day at a local midnight - which zone's is not said
    rows = [{"timestamp": written.format(day), "openPrice": "1", "highPrice": "2", "lowPrice": "1",
             "closePrice": "2"} for day in ("2026-12-18", "2026-12-21")]           # a Friday and a Monday
    toss = _toss(lambda request: httpx.Response(200, json={"result": {"candles": rows}}))
    page, following = asyncio.run(toss.daily_page("AAA"))
    assert us.clean(page, D1) == {date(2026, 12, 18): (2, 1), D1: (2, 1)}          # never a day earlier
    assert [b.at for b in page] == ["2026-12-18", "2026-12-21"] and following is None
    # the chart's candles are read as before (UTC)
    candles = asyncio.run(toss.candles("AAA", "1d", 2))
    assert [b.at for b in candles] == sorted(toss_module._iso(r["timestamp"]) for r in rows)


def test_a_cursor_given_as_a_number_is_passed_back_as_its_text():
    asked = []

    def handler(request):
        asked.append(request.url.params.get("before"))
        return httpx.Response(200, json={"result": {"candles": [], "nextBefore": 1734480000000}})

    toss = _toss(handler)

    async def go():
        _page, following = await toss.daily_page("AAA")
        await toss.daily_page("AAA", following)
        return following
    assert asyncio.run(go()) == "1734480000000" and asked == [None, "1734480000000"]


def test_a_broker_without_daily_pages_says_so():
    from desk.broker.mock import MockBroker

    with pytest.raises(NotImplementedError):
        asyncio.run(MockBroker().daily_page("AAA"))


# ------------------------------------------------------------------ the collector


def _unofficial(tmp_path, index):
    return market_diagnosis.unofficial_path(tmp_path, index)


def _snapshot(tmp_path, index):
    return market_diagnosis._load(_unofficial(tmp_path, index), index, market_diagnosis.UnofficialSnapshot).snapshot


def _up_to(day, series=None):
    return {s: {d: v for d, v in bars.items() if d <= day} for s, bars in (series or _series()).items()}


def test_first_pass_reads_every_member_back_to_the_window_and_writes_both_snapshots(tmp_path):
    broker, clock = FakeToss(_series()), Clock(NOW1)
    collector = _collector(tmp_path, broker, clock)
    wait = _run(collector.step())
    first, _shown = us.span(D1)
    assert "GONE" not in broker.symbols()                               # an unusable code is never asked
    assert sorted(set(broker.symbols())) == ALL
    assert all(w == pytest.approx(us.MIN_GAP_SEC) for w in clock.waits)  # two calls a second at most
    assert len(clock.waits) == len(broker.asked) - 1
    assert wait == min((us.next_ready(D1) - NOW1).total_seconds(), us.MAX_WAIT_SEC)
    saved = us.load_bars(tmp_path / "us-bars", "AAA")
    assert saved.start == first and saved.through == D1 and min(saved.bars) >= first and max(saved.bars) == D1
    ndx = market_diagnosis._load(_unofficial(tmp_path, "nasdaq100"), "nasdaq100",
                                 market_diagnosis.UnofficialSnapshot).snapshot
    info = ndx.constituents
    assert ndx.as_of == D1 and info.day == D1
    assert (info.members, info.judged, info.missing, info.short_history) == (11, 10, 0, 1)   # NEWCO: half a year
    assert ndx.breadth[-1].as_of == D1                                   # 10 of 11 judged: over 90%
    spx = market_diagnosis._load(_unofficial(tmp_path, "sp500"), "sp500",
                                 market_diagnosis.UnofficialSnapshot).snapshot
    assert spx.constituents.members == 3                                 # LEFT left in 2024
    assert not (tmp_path / "nasdaq100.json").exists() and not (tmp_path / "kospi.json").exists()
    # the same day again: nothing read, nothing written
    before = _unofficial(tmp_path, "nasdaq100").read_bytes()
    asked = len(broker.asked)
    _run(collector.step())
    assert len(broker.asked) == asked and _unofficial(tmp_path, "nasdaq100").read_bytes() == before


def test_deleted_codes_count_as_missing_while_they_were_members(tmp_path):
    broker, clock = FakeToss(_series()), Clock(datetime(2025, 3, 21, 22, tzinfo=UTC))
    _run(_collector(tmp_path, broker, clock, as_of=date(2025, 3, 21)).step())
    assert "GONE" not in broker.symbols()
    info = market_diagnosis._load(_unofficial(tmp_path, "nasdaq100"), "nasdaq100",
                                  market_diagnosis.UnofficialSnapshot).snapshot.constituents
    assert info.day == date(2025, 3, 21) and (info.members, info.judged, info.missing) == (11, 10, 1)


def test_later_sessions_read_one_page_and_a_reprice_reads_the_symbol_again(tmp_path):
    series = _series()
    broker, clock = FakeToss(series, page=300), Clock(NOW1)
    _run(_collector(tmp_path, broker, clock).step())
    full = sum(1 for s, _ in broker.asked if s == "AAA")
    assert full > 1
    # the next session: one page each
    broker.asked.clear()
    clock.now = NOW2
    _run(_collector(tmp_path, broker, clock).step())
    assert sorted(broker.symbols()) == ALL                               # one call each
    assert us.load_bars(tmp_path / "us-bars", "AAA").through == D2
    # a 2-for-1 split re-prices AAA's past: its overlap differs, so all of it is read again
    series["AAA"] = {d: (h / 2, lo / 2) for d, (h, lo) in series["AAA"].items()}
    broker.asked.clear()
    clock.now = datetime(2026, 12, 23, 22, tzinfo=UTC)
    _run(_collector(tmp_path, broker, clock).step())
    assert broker.symbols().count("AAA") == full and broker.symbols().count("BBB") == 1   # the new page reused
    saved = us.load_bars(tmp_path / "us-bars", "AAA")
    assert set(saved.bars.values()) == {(5.0, 2.5)}


def test_a_page_that_no_longer_reaches_the_saved_bars_reads_the_symbol_again(tmp_path):
    broker, clock = FakeToss({"AAA": _flat()}, page=300), Clock(NOW1)
    folder = tmp_path / "us-bars"
    first, _ = us.span(D1)
    old = {d: v for d, v in _flat(first, date(2024, 1, 2)).items()}
    us.save_bars(folder, "AAA", us.Stored(first, date(2024, 1, 2), None, old))
    collector = _collector(tmp_path, broker, clock)
    result = _run(collector._read("AAA", D1, first, us.load_bars(folder, "AAA")))
    assert len(broker.asked) > 1 and result.start == first and max(result.bars) == D1


def test_the_saved_last_session_is_replaced_and_only_older_days_must_agree(tmp_path):
    series = _series()
    broker, clock = FakeToss(series, page=300), Clock(NOW1)
    _run(_collector(tmp_path, broker, clock).step())
    series["AAA"] = {**series["AAA"], D1: (10.5, 5.0)}      # D1's bar fixed after it was read (after hours)
    broker.asked.clear()
    clock.now = NOW2
    _run(_collector(tmp_path, broker, clock).step())
    assert broker.symbols().count("AAA") == 1                # one page: not read again in full
    assert us.load_bars(tmp_path / "us-bars", "AAA").bars[D1] == (10.5, 5.0)
    # a page that meets the saved bars on their last day only: nothing to check them by, all read again
    first, _ = us.span(D2)
    short = FakeToss({"AAA": _flat(last=D2)}, page=2)
    got = _run(_collector(tmp_path, short, clock)._read("AAA", D2, first, us.Stored(first, D1, None, _flat(first, D1))))
    assert len(short.asked) > 1 and max(got.bars) == D2


def test_a_full_page_without_a_cursor_is_not_taken_as_the_oldest(tmp_path):
    class NoCursor(FakeToss):           # the cursor lost (outside "result", or in a shape not read)
        async def daily_page(self, symbol, before=None):
            return (await super().daily_page(symbol, before))[0], None
    broker, clock = NoCursor(_series(), page=200), Clock(NOW1)
    _run(_collector(tmp_path, broker, clock).step())
    aaa, newco = (us.load_bars(tmp_path / "us-bars", s) for s in ("AAA", "NEWCO"))
    assert aaa.start is None and aaa.through == D1           # 200 bars and no cursor: maybe more behind
    assert newco.start == us.span(D1)[0]                     # fewer than 200: the listing
    broker = FakeToss(_series(), page=200)                   # the next session: AAA read in full again
    clock.now = NOW2
    _run(_collector(tmp_path, broker, clock).step())
    assert broker.symbols().count("AAA") > 1 and us.load_bars(tmp_path / "us-bars", "AAA").start == us.span(D2)[0]
    assert broker.symbols().count("NEWCO") == 1


def test_pages_are_followed_with_next_before_and_stop_when_they_do_not_go_back(tmp_path):
    clock = Clock(NOW1)
    first, _ = us.span(D1)
    broker = FakeToss({"AAA": _flat()}, page=200)
    got = _run(_collector(tmp_path, broker, clock)._read("AAA", D1, first, None))
    befores = [b for _, b in broker.asked]
    assert befores[0] is None and all(b is not None for b in befores[1:])
    assert befores[1:] == sorted(befores[1:], reverse=True)
    assert got.start == first and min(got.bars) == first

    class Stuck(FakeToss):           # the same page and nextBefore again: not followed forever
        async def daily_page(self, symbol, before=None):
            self.asked.append((symbol, before))
            return [Bar(_stamp(d), 1, 2, 1, 2, 1) for d in _sessions(date(2026, 12, 1), D1)], "2026-12-01"
    stuck = Stuck({})
    got = _run(_collector(tmp_path, stuck, clock)._read("AAA", D1, first, None))
    assert len(stuck.asked) == 2 and got.start is None and got.through == D1

    class Drifting(FakeToss):        # a new nextBefore every time, but the pages do not go back
        async def daily_page(self, symbol, before=None):
            self.asked.append((symbol, before))
            days = _sessions(date(2026, 12, 1), D1)
            return [Bar(_stamp(d), 1, 2, 1, 2, 1) for d in days], f"cursor-{len(self.asked)}"
    drifting = Drifting({})
    got = _run(_collector(tmp_path, drifting, clock)._read("AAA", D1, first, None))
    assert len(drifting.asked) == 2 and got.start is None

    endless = FakeToss({"AAA": _flat(first=date(2020, 1, 2))}, page=20)   # far more pages than allowed
    got = _run(_collector(tmp_path, endless, clock)._read("AAA", D1, first, None))
    assert len(endless.asked) == us.MAX_PAGES and got.start is None


def test_members_without_the_days_bar_are_asked_again_and_the_snapshot_waits_for_them(tmp_path):
    broker, clock = FakeToss(_up_to(D1), page=300), Clock(NOW1)    # D2's bars never come
    reports = []
    collector = _collector(tmp_path, broker, clock, report=reports.append)
    _run(collector.step())
    written = _bytes(tmp_path)
    broker.asked.clear()
    clock.now = NOW2
    waits = [_run(collector.step())]
    assert sorted(broker.symbols()) == ALL
    assert _bytes(tmp_path) == written                                   # none has D2's bar yet: not written
    assert us.load_bars(tmp_path / "us-bars", "AAA").through == D1      # not taken as read for D2
    assert us.load_bars(tmp_path / "us-bars", "LEFT").through == D2     # no longer a member: not asked again
    for _ in range(us.LATE_RETRIES):
        clock.now += us.LATE_GAP
        waits.append(_run(collector.step()))
    assert waits[:-1] == [us.LATE_GAP.total_seconds()] * us.LATE_RETRIES and waits[-1] > us.LATE_GAP.total_seconds()
    assert broker.symbols().count("AAA") == 1 + us.LATE_RETRIES and broker.symbols().count("LEFT") == 1
    ndx = _snapshot(tmp_path, "nasdaq100")                              # the retries spent: written as it is
    assert ndx.as_of == D2 and (ndx.constituents.members, ndx.constituents.missing) == (11, 11)
    asked = len(broker.asked)
    clock.now += us.LATE_GAP
    _run(collector.step())
    assert len(broker.asked) == asked and reports == []


def test_a_day_over_ninety_percent_is_written_at_once_and_again_when_a_late_bar_comes(tmp_path):
    series = _series()
    broker, clock = FakeToss(series, page=300), Clock(NOW1)
    collector = _collector(tmp_path, broker, clock)
    _run(collector.step())
    complete = series["N08"]
    series["N08"] = _up_to(D1, {"N08": complete})["N08"]
    clock.now = NOW2
    assert _run(collector.step()) == us.LATE_GAP.total_seconds()
    ndx = _snapshot(tmp_path, "nasdaq100")
    assert ndx.as_of == D2 and ndx.constituents.missing == 1           # 10 of 11 have D2's bar: written
    assert ndx.breadth[-1].as_of == D1                                  # (9 judged: no value for D2 yet)
    sp500 = _unofficial(tmp_path, "sp500").read_bytes()
    series["N08"] = complete
    broker.asked.clear()
    clock.now += us.LATE_GAP
    _run(collector.step())
    assert broker.asked == [("N08", None)]
    ndx = _snapshot(tmp_path, "nasdaq100")                              # the same day, written again
    assert ndx.constituents.missing == 0 and ndx.breadth[-1].as_of == D2
    assert _unofficial(tmp_path, "sp500").read_bytes() == sp500


def test_ten_symbols_failing_alone_in_a_row_are_taken_as_a_failure_of_every_symbol(tmp_path, monkeypatch):
    series = _series()
    broker, clock = FakeToss(series, page=300), Clock(NOW1)
    reports = []
    collector = _collector(tmp_path, broker, clock, report=reports.append)
    _run(collector.step())
    written = _bytes(tmp_path)
    for i, symbol in enumerate(ALL):    # every answer is odd: half of them refused as malformed, half empty
        if i % 2:
            broker.fail[symbol] = TossError("Toss response is malformed")
        else:
            broker.series = {**broker.series, symbol: {}}
    monkeypatch.setattr(us, "STEP_CALLS", us.MAX_PAGES + 6)            # six symbols a step: the count goes on
    broker.asked.clear()
    clock.now = NOW2
    assert _run(collector.step()) == us.STEP_REST_SEC
    assert _run(collector.step()) == us.RETRY_SEC
    assert len(broker.asked) == us.BREAKER and reports == [f"{us.BREAKER} symbols failed in a row"]
    assert _bytes(tmp_path) == written
    assert all(us.load_bars(tmp_path / "us-bars", s).failed_for is None for s in ALL)   # none blamed
    broker.fail.clear()
    broker.series = series
    clock.now += timedelta(seconds=us.RETRY_SEC)
    while _run(collector.step()) == us.STEP_REST_SEC:
        pass
    assert _snapshot(tmp_path, "sp500").as_of == D2 and _snapshot(tmp_path, "nasdaq100").breadth[-1].as_of == D2


def test_a_read_that_works_between_failures_makes_them_the_symbols_own(tmp_path):
    broker, clock = FakeToss(_series(), page=300), Clock(NOW1)
    failing = [*ALL[:us.BREAKER - 1], *ALL[us.BREAKER:us.BREAKER + 2]]  # ALL[9] reads: the count starts again
    broker.fail = {s: TossError("Toss GET request failed 404", status=404) for s in failing}
    reports = []
    wait = _run(_collector(tmp_path, broker, clock, report=reports.append).step())
    assert wait > us.RETRY_SEC and reports == []
    assert [s for s in ALL if us.load_bars(tmp_path / "us-bars", s).failed_for == D1] == failing
    assert _snapshot(tmp_path, "sp500").as_of == D1


def test_a_day_keeps_to_its_call_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(us, "PASS_CALLS", 3 * (us.MAX_PAGES + 1))
    broker, clock = FakeToss(_series(), page=300), Clock(NOW1)
    reports = []
    collector = _collector(tmp_path, broker, clock, report=reports.append)
    while (wait := _run(collector.step())) == us.STEP_REST_SEC:
        pass
    assert len(broker.asked) <= us.PASS_CALLS and not _unofficial(tmp_path, "sp500").exists()
    assert wait == min((us.next_ready(D1) - NOW1).total_seconds(), us.MAX_WAIT_SEC)   # the rest: next session
    assert reports == [f"the day's {us.PASS_CALLS} calls are spent; the rest wait for the next session"]
    # with a history out of date the cap's wait is not until a session already past (no spinning)
    stale = _collector(tmp_path / "stale", FakeToss(_series(), page=300), Clock(NOW2), as_of=date(2026, 11, 20))
    assert [_run(stale.step()) for _ in range(3)] == [us.MAX_WAIT_SEC] * 3


def test_a_step_keeps_to_its_call_cap_and_a_restart_carries_on(tmp_path, monkeypatch):
    monkeypatch.setattr(us, "STEP_CALLS", us.MAX_PAGES + 5)          # two full reads of four pages, not a third
    broker, clock = FakeToss(_series(), page=300), Clock(NOW1)
    assert _run(_collector(tmp_path, broker, clock).step()) == us.STEP_REST_SEC
    assert len(broker.asked) <= us.STEP_CALLS
    done = sorted(set(broker.symbols()))
    assert done == ["AAA", "BBB"] and not _unofficial(tmp_path, "sp500").exists()
    later: list[str] = []
    broker.asked.clear()
    restarted = _collector(tmp_path, broker, clock)                     # a new process: the files say what is done
    while (wait := _run(restarted.step())) == us.STEP_REST_SEC:
        assert 0 < len(broker.asked) <= us.STEP_CALLS
        later += broker.symbols()
        broker.asked.clear()
    later += broker.symbols()
    assert sorted(set(later)) == [s for s in ALL if s not in done]       # carried on, nothing read twice
    assert _unofficial(tmp_path, "sp500").exists() and wait > us.STEP_REST_SEC


def test_nothing_is_read_while_the_us_session_is_open_nor_a_bar_in_progress(tmp_path):
    open_now = datetime(2026, 12, 22, 16, tzinfo=UTC)                   # 11:00 New York
    series = {s: {d: v for d, v in bars.items() if d <= D1} for s, bars in _series().items()}
    broker, clock = FakeToss(series, today=D2), Clock(open_now)
    wait = _run(_collector(tmp_path, broker, clock).step())
    assert broker.asked == [] and wait == pytest.approx(
        (market_calendar.session_close("us", D2) + us.SETTLE - open_now).total_seconds())
    clock.now = datetime(2026, 12, 22, 13, tzinfo=UTC)                   # 08:00 New York: D1 is the last closed one
    _run(_collector(tmp_path, broker, clock).step())
    assert broker.asked and max(us.load_bars(tmp_path / "us-bars", "AAA").bars) == D1


def test_a_step_stops_reading_when_the_session_opens(tmp_path):
    clock = Clock(datetime(2026, 12, 22, 14, 29, tzinfo=UTC))           # 09:29 New York

    class Opening(FakeToss):
        async def daily_page(self, symbol, before=None):
            clock.now = datetime(2026, 12, 22, 14, 30, tzinfo=UTC)       # the session opens meanwhile
            return await super().daily_page(symbol, before)
    broker = Opening(_series(), page=300)
    wait = _run(_collector(tmp_path, broker, clock).step())
    assert set(broker.symbols()) == {"AAA"} and not _unofficial(tmp_path, "nasdaq100").exists()
    assert wait == us.MAX_WAIT_SEC                                        # 21:30 UTC is seven hours away


def _bytes(tmp_path):
    return {index: _unofficial(tmp_path, index).read_bytes() for index in us.INDEXES}


@pytest.mark.parametrize("failure", [
    TossError("rate limited", status=429), TossError("refused", status=403), TossError("down", status=503),
    TossError("Toss token unavailable", token=True), TossError("Toss request failed"), httpx.ConnectError("x"),
], ids=["429", "403", "5xx", "token", "redacted-network", "network"])
def test_a_failure_every_symbol_would_meet_stops_the_step_and_keeps_the_last_snapshot(tmp_path, failure):
    broker, clock = FakeToss(_series(), page=300), Clock(NOW1)
    _run(_collector(tmp_path, broker, clock).step())
    published = _bytes(tmp_path)
    clock.now = NOW2
    broker.fail["BBB"] = failure
    broker.asked.clear()
    reports = []
    assert _run(_collector(tmp_path, broker, clock, report=reports.append).step()) == us.RETRY_SEC
    assert reports == [f"Toss reads stopped ({type(failure).__name__})"]
    assert broker.symbols() == ["AAA", "BBB"]                            # no symbol after it
    assert _bytes(tmp_path) == published                                 # no snapshot from a cut collection
    assert us.load_bars(tmp_path / "us-bars", "AAA").through == D2       # what was read stays
    bbb = us.load_bars(tmp_path / "us-bars", "BBB")
    assert bbb.failed_for is None and bbb.through == D1                  # not blamed on the symbol
    del broker.fail["BBB"]
    _run(_collector(tmp_path, broker, clock).step())
    assert market_diagnosis._load(_unofficial(tmp_path, "sp500"), "sp500",
                                  market_diagnosis.UnofficialSnapshot).snapshot.as_of == D2


@pytest.mark.parametrize("failure", [
    TossError("Toss GET request failed 404", status=404), TossError("Toss response is malformed"),
    ValueError("Invalid isoformat string"),
], ids=["404", "redacted-malformed", "malformed"])
def test_a_symbols_own_failure_leaves_it_missing_for_the_day_only(tmp_path, failure):
    broker, clock = FakeToss(_series(), page=300), Clock(NOW1)
    broker.fail["CCC"] = failure
    collector = _collector(tmp_path, broker, clock)
    _run(collector.step())
    info = market_diagnosis._load(_unofficial(tmp_path, "sp500"), "sp500",
                                  market_diagnosis.UnofficialSnapshot).snapshot.constituents
    assert (info.members, info.judged, info.missing) == (3, 2, 1)
    assert us.load_bars(tmp_path / "us-bars", "CCC").failed_for == D1
    broker.asked.clear()
    _run(collector.step())
    assert broker.asked == []                                            # not asked again that session
    del broker.fail["CCC"]
    clock.now = NOW2
    _run(_collector(tmp_path, broker, clock).step())
    assert "CCC" in broker.symbols()
    assert us.load_bars(tmp_path / "us-bars", "CCC").failed_for is None


def test_constituent_files_are_used_only_with_their_pinned_sha256(tmp_path):
    broker, clock = FakeToss(_series()), Clock(NOW1)
    tampered = {**TEXTS, "sp500": SPX + "us:evil,EVIL,2010-01-04,\n"}
    reports = []
    assert _run(_collector(tmp_path, broker, clock, fetch=_fetch(tampered), report=reports.append).step()) == us.RETRY_SEC
    assert reports == ["constituent history not available (ValueError)"]
    assert broker.asked == [] and not (tmp_path / "us-constitution" / us.REVISION / "sp500.csv").exists()
    calls = []
    _run(_collector(tmp_path, broker, clock, fetch=_fetch(calls=calls)).step())
    assert len(calls) == 2 and (tmp_path / "us-constitution" / us.REVISION / "events.csv").read_text() == EVENTS
    calls.clear()
    _run(_collector(tmp_path, broker, clock, fetch=_fetch(calls=calls)).step())
    assert calls == []                                                   # kept and verified: not downloaded again
    (tmp_path / "us-constitution" / us.REVISION / "nasdaq100.csv").write_text(NDX + "x\n")
    _run(_collector(tmp_path, broker, clock, fetch=_fetch(calls=calls)).step())
    assert len(calls) == 1 and (tmp_path / "us-constitution" / us.REVISION / "nasdaq100.csv").read_text() == NDX


def test_the_pinned_files_are_the_reviewed_ones():
    assert us.REVISION == "d001634798d547be7b51a260dc46fd2562cc9e97" and us.REVISION_AS_OF == date(2026, 12, 21)
    assert {name: digest for name, (_path, digest) in us.FILES.items()} == {
        "nasdaq100": "e2f19b8180450b49c93cfe250b0fbed2e8dad8fc1395a769da812d5a9f7184a8",
        "sp500": "b61609749bed2c1c85fd52c0ecff9f0eb76f76c7c31ae23732a4cb7ee96b66bf",
        "events": "5a9de7da2474f169be27939f232c6a4162f340d62e139e4d8d5f66c0b6614c3f",
    }
    assert us.RAW_URL.format(revision=us.REVISION, path="event/us.csv") == (
        "https://raw.githubusercontent.com/unliftedq/index-constitution/"
        "d001634798d547be7b51a260dc46fd2562cc9e97/event/us.csv")


def test_sessions_past_the_next_reconstitution_are_not_computed_and_the_view_asks_for_new_history(tmp_path,
                                                                                               caplog):
    # a history known to 2026-11-20 is good until 2026-12-21: D1 and later are not computed
    broker, clock = FakeToss(_series(), page=300), Clock(NOW2)
    reports = []
    collector = _collector(tmp_path, broker, clock, as_of=date(2026, 11, 20), report=reports.append)
    with caplog.at_level(logging.WARNING, logger=us.__name__):
        waits = [_run(collector.step())]
        broker.asked.clear()
        for clock.now in (NOW2 + timedelta(hours=1), datetime(2026, 12, 26, 15, tzinfo=UTC)):
            waits.append(_run(collector.step()))
    assert waits == [us.MAX_WAIT_SEC] * 3 and broker.asked == []         # no spinning on a history out of date
    assert len(caplog.records) == 1 and len(reports) == 3 and "pin a newer revision" in reports[0]
    snapshot = _snapshot(tmp_path, "nasdaq100")
    assert snapshot.as_of == date(2026, 12, 18) and snapshot.constituents.valid_before == D1
    assert max(us.load_bars(tmp_path / "us-bars", "AAA").bars) == date(2026, 12, 18)
    got = market_diagnosis.Diagnosis(tmp_path / "kospi.json").read("nasdaq100", "3y", NOW2, owner=True)
    assert got["breadth"]["status"] == "stale" and "구성 이력 갱신이 필요" in got["breadth"]["reason"]
    assert got["breadth"]["latest"].as_of == date(2026, 12, 18)


# ------------------------------------------------------------------ the reader


def _published(tmp_path, now=NOW1):
    broker, clock = FakeToss(_series(), page=300), Clock(now)
    _run(_collector(tmp_path, broker, clock).step())


def test_the_owner_reads_the_unofficial_breadth_and_the_pbr_stays_unsupported(tmp_path):
    _published(tmp_path)
    got = market_diagnosis.Diagnosis(tmp_path / "kospi.json").read("nasdaq100", "3y", NOW1, owner=True)
    breadth, pbr = got["breadth"], got["pbr"]
    assert got["as_of"] == D1 and breadth["status"] == "ok" and breadth["reason"] is None
    assert breadth["source"] == us.BREADTH_SOURCE and not breadth["pending"]
    assert breadth["latest"].as_of == D1 and breadth["constituents"].judged == 10
    assert pbr["status"] == "unsupported" and pbr["reason"] == market_diagnosis.UNSUPPORTED_REASONS["nasdaq100"]
    assert pbr["series"] == [] and pbr["latest"] is None and pbr["baseline"].count == 0
    # a guest's read of the same file: the unsupported state only, as without one
    guest = market_diagnosis.Diagnosis(tmp_path / "kospi.json").read("nasdaq100", "3y", NOW1)
    empty = market_diagnosis.Diagnosis(tmp_path / "none" / "kospi.json").read("nasdaq100", "3y", NOW1, owner=True)
    assert guest == empty
    assert guest["as_of"] is None and guest["breadth"]["status"] == "unsupported"
    assert guest["breadth"]["constituents"] is None and guest["breadth"]["series"] == []


def test_a_last_day_below_the_coverage_says_why(tmp_path):
    members = [us.Membership(f"S{i}", date(2010, 1, 4), None) for i in range(10)]
    bars = _bars_for([f"S{i}" for i in range(10)], D1, {"S8": None, "S9": None})
    snapshot = us.build("nasdaq100", _constitution(members), D1, bars.get)
    market_diagnosis._replace_snapshot(snapshot, _unofficial(tmp_path, "nasdaq100"))
    got = market_diagnosis.Diagnosis(tmp_path / "kospi.json").read("nasdaq100", "1y", NOW1, owner=True)
    assert got["breadth"]["status"] == "stale" and "80%로 기준 90%" in got["breadth"]["reason"]
    assert got["breadth"]["latest"].as_of == date(2026, 12, 18)
    assert got["breadth"]["constituents"].coverage_pct == 80.0


def test_the_owner_view_expects_a_session_an_hour_after_its_collection_may_end(tmp_path):
    _published(tmp_path)                                                 # D1's snapshot
    collecting = datetime(2026, 12, 22, 21, 45, tzinfo=UTC)             # 16:45 New York: D2 being read
    got = market_diagnosis.Diagnosis(tmp_path / "kospi.json").read("nasdaq100", "3y", collecting, owner=True)
    assert got["breadth"]["status"] == "ok" and got["breadth"]["latest"].as_of == D1
    due = datetime(2026, 12, 22, 22, 30, tzinfo=UTC)                    # 17:30: close + 30 + 60 minutes
    late = market_diagnosis.Diagnosis(tmp_path / "kospi.json").read("nasdaq100", "3y", due, owner=True)
    assert late["breadth"]["status"] == "stale" and late["breadth"]["reason"] == "갱신 예정 기준일보다 이전 관측값입니다."
    # D2 written before then: read as it is, not as a session not final yet
    _published(tmp_path, collecting)
    got = market_diagnosis.Diagnosis(tmp_path / "kospi.json").read("nasdaq100", "3y", collecting, owner=True)
    assert got["as_of"] == D2 and got["breadth"]["status"] == "ok" and got["breadth"]["latest"].as_of == D2


def test_an_approved_snapshot_comes_first_and_kospi_does_not_change(tmp_path):
    from tests.test_market_diagnosis import _pbr_export

    kospi = tmp_path / "kospi.json"
    market_diagnosis.publish(market_diagnosis.build(_pbr_export()), kospi)
    saved = kospi.read_bytes()
    reader = market_diagnosis.Diagnosis(kospi)
    before = {owner: reader.read("kospi", "3y", NOW1, owner=owner) for owner in (False, True)}
    _published(tmp_path)
    reader = market_diagnosis.Diagnosis(kospi)
    assert {owner: reader.read("kospi", "3y", NOW1, owner=owner) for owner in (False, True)} == before
    assert before[False] == before[True] and before[True]["pbr"]["latest"].value == 6
    assert before[True]["breadth"]["constituents"] is None and kospi.read_bytes() == saved
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "kospi.json", "nasdaq100.unofficial.json", "sp500.unofficial.json", "us-bars", "us-constitution"]
    # an approved nasdaq100.json (PBR only): read as before, the unofficial breadth not mixed in
    sessions = _sessions(date(2026, 12, 14), date(2026, 12, 25))
    header = {"version": 1, "index": "nasdaq100", "as_of": D1.isoformat(), "baseline_start": "2026-12-14",
              "sessions": [d.isoformat() for d in sessions], "pbr_source": "Approved NDX PBR fixture"}
    approved = market_diagnosis.build([json.dumps(header), json.dumps({"date": D1.isoformat(), "pbr": 3.0})])
    market_diagnosis.publish(approved, tmp_path / "nasdaq100.json")
    got = market_diagnosis.Diagnosis(kospi).read("nasdaq100", "3y", NOW1, owner=True)
    assert got["pbr"]["status"] == "ok" and got["pbr"]["latest"].value == 3
    assert got["breadth"]["status"] == "missing" and got["breadth"]["constituents"] is None
    assert got["breadth"]["source"] is None


def test_a_damaged_unofficial_file_is_a_fault_for_the_owner(tmp_path):
    _unofficial(tmp_path, "sp500").write_text("{broken", encoding="utf-8")
    got = market_diagnosis.Diagnosis(tmp_path / "kospi.json").read("sp500", "3y", NOW1, owner=True)
    assert got["breadth"]["status"] == "missing" and not got["breadth"]["pending"]
    assert got["breadth"]["reason"] == "표시용 스냅숏 파일 검증에 실패했습니다."
    assert got["pbr"]["status"] == "unsupported"


def test_through_the_api_only_the_owner_sees_the_unofficial_breadth(db_url, tmp_path, monkeypatch):
    from desk.auth import Auth
    from desk.db import make_engine

    _published(tmp_path)
    monkeypatch.setattr(market_diagnosis, "DEFAULT_PATH", tmp_path / "kospi.json")
    read = market_diagnosis.Diagnosis.read
    monkeypatch.setattr(market_diagnosis.Diagnosis, "read",
                        lambda reader, index, span, **kw: read(reader, index, span, NOW1, **kw))
    with _client(db_url) as client:
        owner = client.get(ROUTE, params={"index": "nasdaq100"}).json()
        engine = make_engine(db_url)
        Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user("second", PASSWORD)
        engine.dispose()
        client.cookies.clear()
        assert client.post("/api/auth/login", json={"username": "second", "password": PASSWORD}).status_code == 204
        guest = client.get(ROUTE, params={"index": "nasdaq100"})
        for index in us.INDEXES:
            _unofficial(tmp_path, index).unlink()
        guest_without = client.get(ROUTE, params={"index": "nasdaq100"}).json()
        status = client.get("/api/status").json()
    assert owner["as_of"] == D1.isoformat() and owner["breadth"]["status"] == "ok"
    assert owner["breadth"]["constituents"] == {
        "basis": "unofficial", "label": "비공식 구성 이력 기준",
        "source": "unliftedq/index-constitution (MIT) · Wikipedia (CC BY-SA 4.0)", "revision": us.REVISION,
        "as_of": "2026-12-21", "valid_before": "2027-03-22", "members": 11, "judged": 10, "missing": 0,
        "short_history": 1, "coverage_pct": 90.9, "min_coverage_pct": 90, "day": "2026-12-21"}
    assert owner["pbr"]["status"] == "unsupported"
    body = guest.json()
    assert guest.status_code == 200 and guest.headers["Cache-Control"] == "private, no-store"
    assert body == guest_without                                          # whether the file exists does not show
    assert body["as_of"] is None and body["breadth"]["series"] == [] and body["breadth"]["latest"] is None
    assert body["breadth"]["status"] == "unsupported" and body["breadth"]["constituents"] is None
    assert body["breadth"]["reason"] == market_diagnosis.UNSUPPORTED_REASONS["nasdaq100"]
    assert "2026-12-21" not in json.dumps(body)
    assert {j["name"]: j["state"] for j in status["jobs"]}["market_breadth_us"] == "off"    # scripted runs: off


def test_the_collector_job_runs_in_the_collector_with_toss_only():
    assert roles.runs("collector", "market_breadth_us") and not roles.runs("api", "market_breadth_us")
    assert roles.runs("all", "market_breadth_us") and not roles.runs("analyst", "market_breadth_us")
    from pathlib import Path

    from desk import api, jobs
    source = Path(api.__file__).read_text(encoding="utf-8")
    assert 'start("market_breadth_us", feeds_on and broker.name == "toss", us_breadth.step,' in source
    assert "owner=not request_view.guest()" in source
    assert 'report=lambda what: jobs.mark_error("market_breadth_us", what)' in source    # its trouble: /api/status
    assert jobs.LIMITS["market_breadth_us"].sec >= us.STEP_CALLS * us.MIN_GAP_SEC
