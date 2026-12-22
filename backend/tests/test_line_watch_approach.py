"""#1427 a holding's price coming within 1 ATR of a resistance (short of the touch band) goes out as an approach."""

import asyncio
import json
import math
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import pytest
from fastapi.testclient import TestClient

from desk import channels, line_signals, line_watch_bars
from desk.auth import Auth
from tests.test_channels import FIVE, HOURLY
from tests.test_line_signals import _mirror, _row, _sig
from tests.test_line_watch_delivery import CHART_BASE, CHAT, _mock_delivery, _run
from tests.test_line_watch_holdings import CLOSE, Book, _judged, _us_sessions

URL = "/api/notify/line-watch"
ONE = CLOSE - timedelta(minutes=15)          # Friday 16:00:25 ET: the bar before the close's is due on every frame
SAY = "가격이 저항 구간({line})에 가까워지고 있어요 → 닿기 전이에요, 상승이 막히는지 지켜볼 자리"
RATE = "과거 맞은 비율: 접근은 따로 재지 않았어요"
TF_KO = {"15m": "15분봉", "30m": "30분봉", "60m": "1시간봉"}
NEVER = ("수량", "평단", "수익", "계좌")       # #694 a holding's alert: the line and the market's price only

# ticker -> (its wave, the approach bar in it, its price level, its frame, the line approached, its name, the
# approach bar's end in KST). The next bar of each wave touches a resistance; SOXL's and RAM's also come within
# reach of another line - an approach of a bar that touched, never sent.
PRODUCTS = {
    "SOXL": (HOURLY, 59, 45.0, "30m", "하락 채널 상단", "Direxion Daily Semiconductor Bull 3X", "2026-11-21 05:30"),
    "KORU": (_mirror(FIVE), 84, 23.5, "15m", "하락 채널 상단", None, "2026-11-21 05:45"),
    "GDXU": (FIVE, 53, 81.0, "60m", "상승 채널 상단", "MicroSectors Gold Miners 3X", "2026-11-21 05:30"),
    "RAM": (HOURLY, 82, 1350.0, "30m", "하락 추세선", None, "2026-11-21 05:30"),
}


@pytest.fixture
def watch(db_url):
    from desk.db import make_engine, migrate

    migrate(db_url)
    engine = make_engine(db_url)
    yield line_signals.LineWatch(engine)
    engine.dispose()


def _capture(monkeypatch):
    sent = []
    monkeypatch.setattr(line_signals.notify, "send", lambda pusher, *kinds, payload: sent.append(payload) or 0)
    return sent


def _scaled(bars, level):
    """``bars`` moved to another price level (the last close at ``level``)."""
    k = level / bars[-1]["close"]
    return [{**b, **{f: b[f] * k for f in ("open", "high", "low", "close")}} for b in bars]


def _fmt(price):
    return f"{price:,.0f}" if price >= 1000 else f"{price:,.2f}"


class Holding:
    """A holding's source bars on its own frame: its wave to the bar after the approach, at its own level, laid on
    the US session grid so that the approach bar ends at 15:30 ET (15:45 on 15m) and the next at Friday's close.
    The source serves every bar at once; the watch reads a bar once its delay has passed - at ONE the approach bar,
    at CLOSE the next. ``drop``: bars left out."""

    def __init__(self, ticker):
        wave, a, level, frame, *_ = PRODUCTS[ticker]
        self.ticker, self.frame, self.a = ticker, frame, a
        rows = _scaled(wave[:a + 2], level)
        minutes = line_watch_bars.MINUTES[frame]
        per_day = math.ceil(390 / minutes)
        grid = _us_sessions(minutes, count=math.ceil(len(rows) / per_day) + 1)[-len(rows):]
        self.rows = [{**row, "at": start.isoformat()} for row, (start, _end) in zip(rows, grid, strict=True)]
        self.clock, self.drop = ONE, set()

    async def candles(self, ticker, interval, count):
        mine = (ticker, (interval, count)) == (self.ticker, line_watch_bars.source_request(self.frame))
        rows = [row for i, row in enumerate(self.rows) if i not in self.drop] if mine else []
        return {"bars": rows, "source": "yahoo", "fetched_at": self.clock.isoformat()}


def _resistance(bars, frame, line_id):
    """The resistance ``line_id`` names on ``bars`` as /api/lines draws it (desk.channels: a channel's upper line or
    an unbroken falling trendline) and one ATR as a log distance."""
    a = channels.atr(bars)
    unit = a / bars[-1]["close"]
    found_channels, found_lines = channels.pick(bars, frame, unit, a, swing_k=line_signals._SWING_K[frame])
    lines = {f"{frame}-channel-{bars[ch.i]['at']}-{bars[ch.j]['at']}": ch.upper for ch in found_channels}
    lines |= {f"{frame}-trend-resistance-{bars[t.i]['at']}-{bars[t.j]['at']}": t.at
              for t in found_lines if t.kind == "resistance" and t.broken_at is None}
    return lines[line_id], unit


def _in_reach(bars, f, unit):
    """#1427 the rule itself: the last high within APPROACH_ATR of the line, short of the touch band; the bar before
    further off."""
    c, hi = len(bars) - 1, [math.log(b["high"]) for b in bars]
    near, touch = line_signals.APPROACH_ATR * unit, channels.TOUCH_ATR * unit
    return f(c) - near <= hi[c] < f(c) - touch and hi[c - 1] < f(c - 1) - near


@pytest.mark.parametrize("ticker", list(PRODUCTS))
def test_a_holdings_approach_reaches_telegram_once_then_its_touch(db_url, ticker):
    """The real app's watch, a Telegram in memory: each holding, on its own frame and price level, sends one approach
    to a resistance of its own bars - and the next bar's touch as before; the owner sees both, another account none."""
    _wave, a, level, frame, line, name, stamp = PRODUCTS[ticker]
    feed = Holding(ticker)
    with _mock_delivery(db_url, feed) as (open_app, requests):
        app = open_app()
        watch = app.state.line_watch
        client = TestClient(app, base_url="https://testserver")
        try:
            auth = Auth(watch.engine, timedelta(hours=1), timedelta(hours=1))
            auth.create_user("fixture-owner", "fixture-password")
            auth.create_user("fixture-other", "fixture-password")
            login = client.post("/api/auth/login", json={"username": "fixture-owner", "password": "fixture-password"})
            assert login.status_code == 204
            app.state.notify_store.set_prefs("telegram", True, {"line_signal": True, "tone_neutral": True})
            watch.holdings_source = Book(ticker)
            watch.name_of = {ticker: name}.get
            assert client.put(URL, json={"enabled": True, "rules": []}).status_code == 200
            owner = watch.owner_snapshot()
            # the setting's contract is as it was: an approach follows touch, with no switch of its own
            assert client.put(URL, json={"events": {"approach": False}}).status_code == 422
            shown = client.get(URL).json()
            assert (shown["limits"]["approach_daily_max"], shown["limits"]["approach_per_ticker_max"]) == (4, 2)
            assert shown["allowed"]["events"] == list(shown["events"]) == ["touch", "break", "retest", "long"]

            assert _run(watch, feed) == 1 and len(requests) == 1
            approach, = watch.recent(owner=owner)
            seen = feed.rows[:a + 1]                                   # the bars the watch had at ONE
            assert (approach["ticker"], approach["timeframe"]) == (ticker, frame)
            assert (approach["event"], approach["rule"]) == ("approach", "approach_resistance")
            assert approach["at"] == seen[-1]["at"] and approach["price"] == seen[-1]["close"]
            # the resistance is a line of this holding's own bars, at its own level
            f, unit = _resistance(seen, frame, approach["line_id"])
            assert _in_reach(seen, f, unit)
            assert approach["line_price"] == pytest.approx(math.exp(f(len(seen) - 1)))
            assert level * 0.9 < approach["line_price"] < level * 1.1

            payload = json.loads(requests[0].content)
            assert payload["chat_id"] == CHAT
            text = payload["text"]
            title, *body, link = text.splitlines()
            assert title == f"🔵 저항 접근 · 참고 | {line_signals.label(ticker, name)} {TF_KO[frame]} — {SAY.format(line=line)}"
            ahead = (approach["line_price"] / approach["price"] - 1) * 100
            assert ahead > 0
            closed = datetime.fromisoformat(seen[-1]["at"]) + timedelta(minutes=line_watch_bars.MINUTES[frame])
            assert body == [
                f"저항 {_fmt(approach['line_price'])} · 관측가 {_fmt(approach['price'])} (저항까지 {ahead:+.2f}%)",
                RATE,
                f"기준 시각 {stamp} KST(봉 마감)",
                f"⚠️ {TF_KO[frame]}은 짧은 봉이라 신호가 자주 틀릴 수 있어요",
                f"확정 봉 마감 {closed.isoformat()} · 원천 yahoo · 지연 여유 15분",
                f"마감 이후 확인 {ONE.isoformat()}",
                *(["차트는 30분봉으로 열려요"] if frame == "30m" else []),
                line_signals.NO_ADVICE]
            assert all(word not in text for word in NEVER)
            assert approach["text"] == "\n".join([title, *body])[:600]
            query = parse_qs(link.removeprefix(f"{CHART_BASE}/#/charts?"))
            assert query["t"] == [ticker] and query["iv"] == [frame]

            watch._due.clear()
            assert _run(watch, feed) == 0 and len(requests) == 1            # the same bar again: nothing

            feed.clock = CLOSE                                             # the next bar reaches the line
            assert _run(watch, feed) == 1 and len(requests) == 2            # its other line's approach stays out
            touch, again = watch.recent(owner=owner)
            assert again == approach
            assert (touch["event"], touch["rule"], touch["timeframe"]) == ("touch", "touch_resistance", frame)
            assert touch["at"] == feed.rows[a + 1]["at"] and touch["trade_date"] == approach["trade_date"]
            assert touch["line_id"] == approach["line_id"]                 # the line approached, reached
            touched = json.loads(requests[1].content)["text"].splitlines()[0]
            assert touched.startswith(f"🔵 저항 · 참고 | {line_signals.label(ticker, name)} {TF_KO[frame]} — ")
            assert "닿았어요" in touched

            mine = client.get(URL).json()["recent"]
            assert [(r["event"], r["rule"]) for r in mine] == [("touch", "touch_resistance"),
                                                                ("approach", "approach_resistance")]
            client.post("/api/auth/logout")
            other = client.post("/api/auth/login", json={"username": "fixture-other", "password": "fixture-password"})
            assert other.status_code == 204
            assert client.get(URL).json()["recent"] == []
        finally:
            client.close()
            watch.engine.dispose()


def test_an_approach_is_the_first_bar_within_one_atr_of_a_resistance():
    bars = HOURLY[:60]
    assert line_signals.detect(bars, "60m", confirmed=True) == []                  # not asked for: none
    got = line_signals.detect(bars, "60m", confirmed=True, approach=True)
    approach, = got
    assert (approach["event"], approach["rule"], approach["role"]) == ("approach", "approach_resistance", "approach")
    assert approach["line"] == "하락 채널 상단" and approach["at"] == bars[-1]["at"]
    f, unit = _resistance(bars, "60m", approach["line_id"])
    assert _in_reach(bars, f, unit) and approach["line_price"] == pytest.approx(math.exp(f(len(bars) - 1)))
    assert approach["line_price"] > bars[-1]["high"]
    assert approach["line_id"] in {s["line_id"] for s in line_signals.detect(HOURLY[:61], "60m", confirmed=True)
                                   if s["rule"] == "touch_resistance"}                # the next bar touches it


def test_a_price_already_in_reach_is_no_new_approach():
    """The rising side of the mirrored wave: in reach on one bar, the next still in reach - an arrival, not a stay."""
    wave = _mirror(HOURLY)
    first = line_signals.detect(wave[:47], "60m", confirmed=True, approach=True)
    assert [s["rule"] for s in first] == ["approach_resistance"]
    bars = wave[:48]
    f, unit = _resistance(bars, "60m", first[0]["line_id"])
    c, hi = len(bars) - 1, [math.log(b["high"]) for b in bars]
    assert f(c) - unit <= hi[c] < f(c) - channels.TOUCH_ATR * unit                    # in reach still
    assert f(c - 1) - unit <= hi[c - 1]                                               # and on the bar before
    assert line_signals.detect(bars, "60m", confirmed=True, approach=True) == []


def _admitted(found, tf):
    """The rules of one bar's signals that go out, approaches last, each kept as it goes (LineWatch._deliver)."""
    today = []
    for sig in sorted(found, key=lambda s: s["event"] == "approach"):
        if line_signals.admit(sig, "SOXL", tf, today):
            today.append({**sig, "ticker": "SOXL", "timeframe": tf})
    return [r["rule"] for r in today]


def test_a_bar_that_touched_or_broke_through_says_that_alone():
    """At the touch the line approached is touched, not approached; another line's approach of that bar is held back
    once the touch has gone out - a touch's bar and a breakout's alike."""
    touch_bar = line_signals.detect(HOURLY[:61], "60m", confirmed=True, approach=True)
    touched = {s["line_id"] for s in touch_bar if s["rule"] == "touch_resistance"}
    approached = {s["line_id"] for s in touch_bar if s["rule"] == "approach_resistance"}
    assert touched and approached and not touched & approached
    assert _admitted(touch_bar, "60m") == ["touch_resistance"]
    breakout = line_signals.detect(_mirror(FIVE)[:196], "5m", confirmed=True, approach=True)
    broken = {s["line_id"] for s in breakout if s["rule"] == "break_up"}
    assert broken and any(s["event"] == "approach" and s["line_id"] not in broken for s in breakout)
    assert set(_admitted(breakout, "5m")) == {"break_up"}


def test_a_bar_jumping_through_the_line_is_a_break_not_an_approach():
    """From more than 1 ATR below straight through the channel's upper line: within reach and beyond it - the break."""
    bars = [dict(b) for b in HOURLY[:60]]
    approach, = line_signals.detect(bars, "60m", confirmed=True, approach=True)
    f, unit = _resistance(bars, "60m", approach["line_id"])
    c = len(bars) - 1
    bars[c].update(open=bars[c - 1]["close"], high=math.exp(f(c) + 0.8 * unit), close=math.exp(f(c) + 0.5 * unit))
    got = line_signals.detect(bars, "60m", confirmed=True, approach=True)
    assert ("break_up", approach["line_id"]) in {(s["rule"], s["line_id"]) for s in got}
    assert [s for s in got if s["event"] == "approach"] == []


def test_an_approach_is_held_back_by_a_resistance_hit_sent_for_its_bar_only():
    at = "2026-11-18T04:00:00+00:00"
    approach = _sig("approach_resistance", "a", at=at)
    for rule in ("touch_resistance", "break_up", "long_resistance", "long_break_up"):
        assert not line_signals.admit(approach, "SOXL", "30m", [_row("SOXL", "30m", rule, "b", at=at)])
        for other in ({"at": "2026-11-18T03:30:00+00:00"}, {"ticker": "KORU"}, {"timeframe": "15m"}):   # not this bar
            assert line_signals.admit(approach, "SOXL", "30m", [{**_row("SOXL", "30m", rule, "b", at=at), **other}])
    for rule in ("touch_support", "break_down", "retest_up", "retest_down", "long_support", "long_break_down"):
        assert line_signals.admit(approach, "SOXL", "30m", [_row("SOXL", "30m", rule, "b", at=at)])


def test_the_scan_path_sends_a_listed_holdings_approach_only(watch, monkeypatch):
    """Common mode lists SOXL and KORU on 1 hour (the scan path, as NQ=F on its own): the approach goes out for a holding
    only - not with the holdings off, not on an old bar, not for KORU unheld nor NQ=F, not for SOXL once sold."""
    sent = _capture(monkeypatch)
    levels = {"SOXL": 45.0, "KORU": 23.5, "NQ=F": HOURLY[59]["close"]}
    upto, now, asked = [60], [None], []

    def bars(ticker, count):                             # HOURLY at the ticker's level (bar 59's close at it)
        k = levels[ticker] / HOURLY[59]["close"]
        return [{**b, **{f: b[f] * k for f in ("open", "high", "low", "close")}} for b in HOURLY[:count]]

    def at(index):                                       # just after the bar's end
        return datetime.fromisoformat(HOURLY[index]["at"]) + timedelta(hours=1, seconds=30)

    class Feed:
        async def candles(self, ticker, interval, count):
            asked.append((ticker, interval, count))
            mine = (interval, count) == ("60m", channels.BARS["60m"])
            return {"bars": bars(ticker, upto[0]) if mine else [], "source": "yahoo", "fetched_at": now[0].isoformat()}

    book = Book("SOXL")
    watch.holdings_source, watch.clock = book, lambda: now[0]
    watch.save({"enabled": True, "tickers": ["SOXL", "KORU"], "timeframes": ["60m"], "holdings": False})
    for ticker in levels:                                # bar 59 is an approach on each, were it held
        assert [s["event"] for s in line_signals.detect(bars(ticker, 60), "60m", confirmed=True, approach=True)] == ["approach"]

    now[0] = at(59)
    assert _pass(watch, Feed()) == 0                                             # the holdings off
    assert {("SOXL", "60m", 500), ("KORU", "60m", 500), ("NQ=F", "60m", 500)} <= set(asked)
    watch.save({"holdings": True})
    now[0] = at(59) + timedelta(hours=3)                                          # an old bar: not news
    assert _pass(watch, Feed()) == 0 and watch.held_now() == ["SOXL"]
    now[0] = at(59)
    watch._due.clear()
    assert _pass(watch, Feed()) == 1
    payload, = sent
    assert payload["title"] == f"🔵 저항 접근 · 참고 | SOXL 1시간봉 — {SAY.format(line='하락 채널 상단')}"
    first, rate, stamp, *rest = payload["body"].split("\n")
    assert first.startswith("저항 ") and " · 지금 " in first and "(저항까지 +" in first   # no closed bar: "지금"
    assert rate == RATE and stamp == "기준 시각 2026-11-12 21:00 KST(봉 마감)"       # the bar's end, 12:00 UTC
    assert rest == ["⚠️ 1시간봉은 짧은 봉이라 신호가 자주 틀릴 수 있어요", line_signals.NO_ADVICE]
    assert [(r["ticker"], r["event"]) for r in watch.recent()] == [("SOXL", "approach")]

    # SOXL sold, KORU bought: the next approach (bar 82, a falling trendline) is KORU's alone
    book.tickers, upto[0] = ["KORU"], 83
    for ticker in levels:
        assert "approach" in [s["event"] for s in line_signals.detect(bars(ticker, 83), "60m", confirmed=True, approach=True)]
    now[0] = at(82)
    watch._due.clear()
    assert _pass(watch, Feed()) == 1 and watch.held_now() == ["KORU"]
    assert sent[-1]["title"].startswith("🔵 저항 접근 · 참고 | KORU 1시간봉 — ") and "하락 추세선" in sent[-1]["title"]
    assert [(r["ticker"], r["event"]) for r in watch.recent()] == [("KORU", "approach"), ("SOXL", "approach")]


def _pass(watch, prices):
    return asyncio.run(line_signals.run_pass(watch, prices, None))


SOXL_RULE = {"ticker": "SOXL", "enabled": True, "timeframes": ["30m"]}
SWITCHES = [
    pytest.param({"rules": []}, ("SOXL",), True, id="held-no-rule"),
    pytest.param({"tickers": [], "timeframes": ["60m"]}, ("SOXL",), True, id="held-common"),
    pytest.param({"rules": [SOXL_RULE]}, ("SOXL",), True, id="held-and-listed"),
    pytest.param({"rules": [{**SOXL_RULE, "enabled": False}]}, ("SOXL",), False, id="rule-off"),
    pytest.param({"rules": [{**SOXL_RULE, "timeframes": ["1d"], "events": {"touch": False, "break": True}}]},
                 ("SOXL",), False, id="rule-touch-off"),
    pytest.param({"tickers": [], "timeframes": ["60m"], "events": {"touch": False}}, ("SOXL",), False,
                 id="common-touch-off"),
    pytest.param({"rules": [{**SOXL_RULE, "timeframes": ["1d"], "side": "support"}]}, ("SOXL",), False,
                 id="support-side"),
    pytest.param({"rules": [SOXL_RULE], "holdings": False}, ("SOXL",), False, id="holdings-off"),
    pytest.param({"rules": [SOXL_RULE]}, (), False, id="listed-not-held"),
]


@pytest.mark.parametrize("setting,held,goes", SWITCHES)
def test_an_approach_follows_the_touch_switch_the_side_and_the_holdings(watch, monkeypatch, setting, held, goes):
    """SOXL's 30m approach bar due at ONE (closed bars): it goes for a holding whose way asks for touches on the
    resistance side. A ticker listed but not held, or with the holdings off, is judged and sends none."""
    sent = _capture(monkeypatch)
    feed = Holding("SOXL")
    watch.holdings_source, watch.clock = Book(*held), lambda: ONE
    watch.save({"enabled": True, **setting})
    judged = _judged(watch)
    _pass(watch, feed)
    assert (("SOXL", "30m") in judged) is (setting != {"rules": [{**SOXL_RULE, "enabled": False}]})
    approaches = [p for p in sent if p["title"].startswith("🔵 저항 접근 · 참고 | SOXL 30분봉 — ")]
    assert len(approaches) == (1 if goes else 0) and len(sent) == len(approaches)
    assert [r["event"] for r in watch.recent()] == (["approach"] if goes else [])


def test_a_sold_holding_keeps_its_listed_frame_without_an_approach(watch, monkeypatch):
    sent = _capture(monkeypatch)
    feed = Holding("SOXL")
    book, now = Book("SOXL"), [ONE - timedelta(seconds=line_signals.HELD_REFRESH_SEC)]
    watch.holdings_source, watch.clock = book, lambda: now[0]
    cfg = watch.save({"enabled": True, "rules": [SOXL_RULE]})
    assert asyncio.run(watch.held(cfg)) == ["SOXL"]
    book.tickers = []                                                     # sold: gone on the next read
    now[0], feed.clock = ONE, ONE
    judged = _judged(watch)
    assert _pass(watch, feed) == 0 and not sent
    assert watch.held_now() == [] and ("SOXL", "30m") in judged          # the listed frame is still judged


def test_an_old_or_missing_bar_sends_no_approach(watch, monkeypatch):
    """Closed bars only: the approach bar or the one before it missing from the source, or read too late - none; the
    whole bars on time - the approach."""
    sent = _capture(monkeypatch)
    feed = Holding("SOXL")
    now = [ONE]
    watch.holdings_source, watch.clock = Book("SOXL"), lambda: now[0]
    watch.save({"enabled": True, "rules": []})
    for drop in ({feed.a}, {feed.a - 1}):                               # the due bar, the bar before it
        feed.drop, feed.clock = drop, ONE
        judged = _judged(watch)
        watch._due.clear()
        assert _pass(watch, feed) == 0 and ("SOXL", "30m") not in judged
    feed.drop = set()
    now[0] = feed.clock = ONE + timedelta(hours=2)                    # the server was down: stale
    watch._due.clear()
    assert _pass(watch, feed) == 0 and not sent and watch.recent() == []
    now[0] = feed.clock = ONE
    watch._due.clear()
    assert _pass(watch, feed) == 1 and sent[0]["title"].startswith("🔵 저항 접근 · 참고 | SOXL 30분봉 — ")


def test_approaches_go_last_nearest_first_and_after_the_selection(watch, monkeypatch):
    """Picked after the events and the side: a bar's approaches after its other signals, the nearest resistance first
    (the cooldown holds back the second); a holding's only; a resistance break not asked for leaves them."""
    sent = _capture(monkeypatch)
    bar_at = "2026-11-20T20:30:00+00:00"
    found, asked = [], []

    def sig(rule, line, line_price):
        return {"event": rule.split("_")[0], "rule": rule, "role": "approach" if rule.startswith("approach") else
                "channel_lower", "line": "채널", "line_id": line, "at": bar_at, "price": 100.0, "line_price": line_price}

    def detect(bars, tf, now=None, *, confirmed=False, approach=False):
        asked.append(approach)
        return [s for s in found if approach or s["event"] != "approach"]

    monkeypatch.setattr(line_signals, "detect", detect)
    sample = line_watch_bars.Sample([{"at": bar_at}], None, "yahoo", CLOSE, 15)
    cfg = watch.save({"enabled": True, "rules": []})
    both = {"events": dict.fromkeys(line_signals.EVENTS, True), "side": "both"}
    no_break = {**both, "events": {**both["events"], "break": False}}

    def judge(ticker, rules):
        got = watch._scan_confirmed(ticker, "30m", rules, sample, datetime(2026, 11, 20, 21, tzinfo=UTC), None,
                                    expected_settings=cfg)
        return [(s["rule"], s["line_id"]) for s in got]

    watch._held = ["SOXL", "GDXU", "RAM"]
    found[:] = [sig("approach_resistance", "far", 105.0), sig("touch_support", "low", 99.0),
                sig("approach_resistance", "near", 103.0)]
    assert judge("SOXL", both) == [("touch_support", "low"), ("approach_resistance", "near")]
    assert judge("KORU", both) == [("touch_support", "low")] and asked == [True, False]   # not held
    assert sent[1]["title"].startswith("🔵 저항 접근")
    found[:] = [sig("break_up", "up", 101.0), sig("approach_resistance", "next", 104.0)]
    assert judge("GDXU", no_break) == [("approach_resistance", "next")]       # the break is not asked for
    assert judge("RAM", both) == [("break_up", "up")]


def test_the_gates_of_an_approach():
    admit = line_signals.admit
    sig = _sig("approach_resistance", "L1", at="2026-11-17T15:05:00+00:00")             # 00:05 KST, Nov 18
    assert line_signals.kst_day(sig["at"]) == "2026-11-18"
    assert admit(sig, "SOXL", "30m", [])
    # a line approached (touched, broken through) the day before - the same US session - is not approached again
    late = _row("SOXL", "30m", "approach_resistance", "L1", at="2026-11-17T13:30:00+00:00")   # 22:30 KST, past cooling
    assert not admit(sig, "SOXL", "30m", [], [late])
    for rule in ("touch_resistance", "break_up"):
        assert not admit(sig, "SOXL", "30m", [], [{**late, "rule": rule, "event": rule.split("_")[0]}])
        assert not admit(sig, "SOXL", "30m", [_row("SOXL", "30m", rule, "L1", at="2026-11-17T15:00:00+00:00")])
    for other in ({"line_id": "L2"}, {"ticker": "KORU"}, {"timeframe": "15m"}):
        assert admit(sig, "SOXL", "30m", [], [{**late, **other}])
    for rule in ("touch_support", "break_down"):                                         # the channel's lower line
        assert admit(sig, "SOXL", "30m", [_row("SOXL", "30m", rule, "L1", at="2026-11-17T15:00:00+00:00")])

    # at most APPROACH_MAX a day, APPROACH_PER_TICKER a ticker
    four = [_row(t, "60m", "approach_resistance", f"A{i}", at="2026-11-17T16:00:00+00:00")
            for i, t in enumerate(("KORU", "GDXU", "RAM", "TQQQ"))]
    assert len(four) == line_signals.APPROACH_MAX
    assert not admit(sig, "SOXL", "30m", four) and admit(sig, "SOXL", "30m", four[:-1])
    two = [_row("SOXL", tf, "approach_resistance", f"S{tf}", at="2026-11-17T16:00:00+00:00") for tf in ("15m", "60m")]
    assert len(two) == line_signals.APPROACH_PER_TICKER
    assert not admit(sig, "SOXL", "30m", two) and admit(sig, "KORU", "30m", two)
    touch = _sig("touch_resistance", "T", at="2026-11-17T15:05:00+00:00")
    assert admit(touch, "SOXL", "30m", four + two)                                       # not a touch's cap

    # an approach does not cool down the touch or the break after it, nor the line's repeat rule hold them back
    approached = [_row("SOXL", "30m", "approach_resistance", "L1", at="2026-11-17T15:00:00+00:00")]
    for rule in ("touch_resistance", "break_up"):
        assert admit(_sig(rule, "L1", at="2026-11-17T15:30:00+00:00"), "SOXL", "30m", approached)
    assert not admit(_sig("approach_resistance", "L2", at="2026-11-17T15:30:00+00:00"), "SOXL", "30m", approached)

    # beside the day's caps, not of them: the approaches take no room from the others, nor the others from them
    auto_max = line_signals.DAILY_MAX - line_signals.AUTO_RESERVE
    others = [_row(f"U{i}", "60m", "touch_support", f"M{i}", at="2026-11-17T16:00:00+00:00")
              for i in range(line_signals.DAILY_MAX)]
    assert admit(touch, "SOXL", "30m", four + others[:auto_max - 1], auto=True)
    assert not admit(touch, "SOXL", "30m", others[:auto_max], auto=True) and admit(touch, "SOXL", "30m", others[:auto_max])
    assert admit(touch, "SOXL", "30m", four + others[:-1]) and not admit(touch, "SOXL", "30m", others)
    assert admit(sig, "SOXL", "30m", others, auto=True)
    # and in a ticker's: a holding's frames still leave PER_TICKER_RESERVE to the frames the setting lists for it
    cap = line_signals.PER_TICKER_MAX - line_signals.PER_TICKER_RESERVE
    mine = [_row("SOXL", "60m", "touch_support", f"P{i}", at="2026-11-17T16:00:00+00:00") for i in range(cap)]
    reserved = {"auto": True, "kept": line_signals.PER_TICKER_RESERVE}
    assert admit(touch, "SOXL", "30m", two + mine[:-1], **reserved) and not admit(touch, "SOXL", "30m", mine, **reserved)


def _bar_of(watch, cfg, found, start, tf="30m", ticker="SOXL"):
    """One closed bar judged through the database: ``found`` [(rule, line, line price)] at ``start`` -> what went out."""
    at = datetime.fromisoformat(start)
    end = at + timedelta(minutes=line_watch_bars.MINUTES[tf])
    signals = [{"event": rule.split("_")[0], "rule": rule, "role": "approach" if rule.startswith("approach") else
                "channel_upper", "line": "채널", "line_id": line, "at": at.isoformat(), "price": 100.0, "line_price": price}
               for rule, line, price in found]
    way = {"events": dict.fromkeys(line_signals.EVENTS, True), "side": "both"}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(line_signals, "detect", lambda bars, tf, now=None, *, confirmed=False, approach=False: [
            s for s in signals if approach or s["event"] != "approach"])
        got = watch._scan_confirmed(ticker, tf, way, line_watch_bars.Sample([{"at": start}], None, "yahoo", end, 15), end,
                                    None, expected_settings=cfg)
    return [(s["rule"], s["line_id"]) for s in got]


def test_a_touch_held_back_leaves_the_bars_approach_to_another_line(watch, monkeypatch):
    """A's touch went out; a later bar touches A again (held back: once a day) and first comes within reach of B."""
    _capture(monkeypatch)
    cfg = watch.save({"enabled": True, "rules": []})
    watch._held = ["SOXL"]
    both = [("touch_resistance", "A", 101.0), ("approach_resistance", "B", 101.8)]
    assert _bar_of(watch, cfg, both, "2026-11-20T15:00:00+00:00") == [("touch_resistance", "A")]
    assert _bar_of(watch, cfg, both, "2026-11-20T15:00:00+00:00") == []       # the same bar read again: still its touch
    assert _bar_of(watch, cfg, both, "2026-11-20T17:00:00+00:00") == [("approach_resistance", "B")]


def test_approaches_take_no_room_from_the_touches_after_them(watch, monkeypatch):
    """The auto frames' last place of the day and a listed holding's reserve: an approach leaves both as they were."""
    _capture(monkeypatch)
    cfg = watch.save({"enabled": True, "rules": []})
    watch._held = ["SOXL"]
    watch.auto = {("SOXL", "30m"), *((f"U{i}", "30m") for i in range(8))}
    for i in range(line_signals.DAILY_MAX - line_signals.AUTO_RESERVE - 1):
        assert _bar_of(watch, cfg, [("touch_support", "low", 99.0)], "2026-11-20T15:00:00+00:00", ticker=f"U{i}")
    line = "2026-11-20T19:00:00+00:00", "2026-11-20T19:30:00+00:00"
    assert _bar_of(watch, cfg, [("approach_resistance", "A", 101.0)], line[0]) == [("approach_resistance", "A")]
    assert _bar_of(watch, cfg, [("touch_resistance", "A", 101.0)], line[1]) == [("touch_resistance", "A")]
    assert _bar_of(watch, cfg, [("break_up", "A", 101.0)], "2026-11-20T20:00:00+00:00") == []        # the auto ones' cap

    # #1429 KORU listed on 1 hour: its approach there does not use up the two places its auto frames leave to it
    watch.save({"rules": [{"ticker": "KORU", "enabled": True, "timeframes": ["60m"]}]})
    cfg = watch.settings()
    watch._held, watch.auto, watch.listed = ["KORU"], {("KORU", "30m")}, {"KORU"}
    day = "2026-11-24"                                                          # another day: the caps start over
    assert _bar_of(watch, cfg, [("approach_resistance", "B", 101.0)], f"{day}T01:00:00+00:00", "60m", "KORU")
    for i in range(line_signals.PER_TICKER_MAX - line_signals.PER_TICKER_RESERVE):
        assert _bar_of(watch, cfg, [("touch_support", f"L{i}", 99.0)], f"{day}T{2 + 2 * i:02}:00:00+00:00", ticker="KORU")
    assert _bar_of(watch, cfg, [("break_up", "C", 101.0)], f"{day}T11:00:00+00:00", ticker="KORU") == []


def test_a_line_is_not_approached_again_in_the_session_over_midnight(watch, monkeypatch):
    """Through the database: 22:30 KST, then 00:30 KST of the same US session, then two days on."""
    _capture(monkeypatch)
    cfg = watch.save({"enabled": True, "rules": []})
    watch._held = ["SOXL"]
    approach = [("approach_resistance", "A", 101.0)]
    assert _bar_of(watch, cfg, approach, "2026-11-17T13:30:00+00:00") == [("approach_resistance", "A")]
    assert _bar_of(watch, cfg, approach, "2026-11-17T15:30:00+00:00") == []
    assert [r["trade_date"] for r in watch.recent()] == ["2026-11-17"]
    assert _bar_of(watch, cfg, approach, "2026-11-19T01:00:00+00:00") == [("approach_resistance", "A")]


def test_the_text_of_an_approach():
    confirmed = {"event": "approach", "rule": "approach_resistance", "role": "approach", "line": "하락 채널 상단",
                 "line_id": "x", "at": "2026-11-20T20:00:00+00:00", "price": 44.2, "line_price": 45.08,
                 "closed_at": "2026-11-20T20:30:00+00:00", "source": "yahoo", "fetched_at": "2026-11-20T20:45:25+00:00",
                 "lag_minutes": 15}
    title, body = line_signals.text(confirmed, "SOXL", "30m", {}, "반도체 3배")
    assert title == f"🔵 저항 접근 · 참고 | 반도체 3배(SOXL) 30분봉 — {SAY.format(line='하락 채널 상단')}"
    assert body.split("\n") == [
        "저항 45.08 · 관측가 44.20 (저항까지 +1.99%)", RATE, "기준 시각 2026-11-21 05:30 KST(봉 마감)",
        "⚠️ 30분봉은 짧은 봉이라 신호가 자주 틀릴 수 있어요",
        "확정 봉 마감 2026-11-20T20:30:00+00:00 · 원천 yahoo · 지연 여유 15분",
        "마감 이후 확인 2026-11-20T20:45:25+00:00", "차트는 30분봉으로 열려요", line_signals.NO_ADVICE]
    scanned = {key: confirmed[key] for key in ("event", "rule", "role", "line", "line_id", "at")}
    scanned |= {"price": 1336.4, "line_price": 1352.9, "bar_end": "2026-11-12T12:00:00+00:00"}
    _title, body = line_signals.text(scanned, "RAM", "240m", {})
    assert body.split("\n") == ["저항 1,353 · 지금 1,336 (저항까지 +1.23%)", RATE,
                                "기준 시각 2026-11-12 21:00 KST(봉 마감)", line_signals.NO_ADVICE]
    assert all(word not in title + body for word in NEVER)


def test_the_longest_name_leaves_an_approachs_kept_text_whole():
    """As tests.test_line_watch_names: the kept text is cut at 600 characters - an approach's must still be whole."""
    stamp = "2026-11-18T01:00:00.123456+00:00"
    for tf in line_signals.TIMEFRAMES:
        for extra in ({"closed_at": stamp, "fetched_at": stamp, "source": "yahoo+toss", "lag_minutes": 20},
                      {"bar_end": stamp}):
            sig = {"event": "approach", "rule": "approach_resistance", "role": "approach", "line": "횡보 채널 상단",
                   "price": 1234567.0, "line_price": 1246913.0, **extra}
            title, body = line_signals.text(sig, "005930.KS", tf, {}, "가" * 200)
            assert "…(005930.KS)" in title and len(f"{title}\n{body}") <= 600
