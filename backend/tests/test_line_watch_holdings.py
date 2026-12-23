"""#1284 the line watch takes the owner's holdings and NQ=F on its own; NQ=F's resistance says to be careful.
#1429 a holding is watched on its own five frames (15m-4h, closed bars, no daily), whatever the setting lists."""

import asyncio
import json
import math
from datetime import UTC, date, datetime, time, timedelta
from itertools import pairwise
from urllib.parse import parse_qs

import pytest
from fastapi.testclient import TestClient

from desk import channels, line_signals, line_watch_bars, market_calendar
from tests.test_channels import HOURLY

START = datetime(2026, 12, 1, 1, tzinfo=UTC)
# A US Friday's 16:00 ET close past the source's delay: every intraday frame's bar (and the day's) is due
CLOSE = datetime(2026, 11, 20, 21, 15, 25, tzinfo=UTC)
HELD = line_signals.HELD_TIMEFRAMES
RATES = {}
URL = "/api/notify/line-watch"
SOXL_NAME = "Direxion Daily Semiconductor Bull 3X"     # #1428 a title names its ticker


@pytest.fixture
def watch(db_url):
    from desk.db import make_engine, migrate

    migrate(db_url)
    engine = make_engine(db_url)
    yield line_signals.LineWatch(engine)
    engine.dispose()


class Book:
    """The holdings list only: tickers, as desk.api's held_tickers gives them."""

    def __init__(self, *tickers):
        self.tickers, self.calls, self.fail = list(tickers), 0, False

    async def __call__(self):
        self.calls += 1
        if self.fail:
            raise RuntimeError("broker down: secret reply")
        return list(self.tickers)


class Prices:
    def __init__(self, at=START):
        self.asked, self.at = [], at

    async def candles(self, ticker, tf, count):
        self.asked.append((ticker, tf))
        return {"bars": [], "fetched_at": self.at.isoformat()}


def _bar(at):
    return {"at": at.isoformat(), "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5, "volume": 1}


def _us_sessions(minutes, last=date(2026, 11, 20), count=2):
    """``count`` regular US sessions (09:30-16:00 ET) to ``last``, cut every ``minutes`` (a short last piece at the
    close): (start, end) pairs, independent of desk.line_watch_bars - weekdays only (no holiday in the weeks used)."""
    days = [last - timedelta(days=i) for i in range(3 * count)]
    days = sorted(day for day in days if day.weekday() < 5)[-count:]
    out = []
    for day in days:
        opened = datetime.combine(day, time(9, 30), market_calendar.ET).astimezone(UTC)
        out += [(opened + timedelta(minutes=lo), opened + timedelta(minutes=min(lo + minutes, 390)))
                for lo in range(0, 390, minutes)]
    return out


class Session:
    """Complete US source bars of Nov 19-20 2026 at the interval asked (none for NQ=F): every frame's bar due at
    CLOSE is there, with the one before."""

    def __init__(self, at=CLOSE):
        self.asked, self.at = [], at

    async def candles(self, ticker, interval, count):
        self.asked.append((ticker, interval))
        if ticker == "NQ=F":
            rows = []
        elif interval == "1d":
            rows = [_bar(datetime(2026, 11, day, tzinfo=market_calendar.ET)) for day in (19, 20)]
        else:
            rows = [_bar(start) for start, _end in _us_sessions(int(interval.removesuffix("m")))]
        return {"bars": rows, "source": "yahoo", "fetched_at": self.at.isoformat()}


def _reads(ticker, frames=HELD):
    """What a holding's frames ask the price source for (120m and 240m fold 60m bars)."""
    return [(ticker, line_watch_bars.source_request(tf)[0]) for tf in frames]


def _judged(watch):
    """The (ticker, timeframe)s whose closed bar was judged, in order."""
    judged, scan = [], watch._scan_confirmed

    def recorded(ticker, tf, *args, **kwargs):
        judged.append((ticker, tf))
        return scan(ticker, tf, *args, **kwargs)

    watch._scan_confirmed = recorded
    return judged


def _pass(watch, prices):
    return asyncio.run(line_signals.run_pass(watch, prices, None))


def test_the_watched_tickers_are_the_setting_nq_and_the_holdings():
    cfg = line_signals.clean({"tickers": ["SOXL"], "timeframes": ["60m"]})
    assert cfg["holdings"] is True                                      # on unless the owner turns it off
    assert line_signals.auto_tickers(cfg) == ["NQ=F"]                   # #1429 the holdings have their own frames
    listed = line_signals.clean({"tickers": ["NQ=F"], "timeframes": ["60m"]})
    assert line_signals.auto_tickers(listed) == []
    ruled = line_signals.clean({"rules": [{"ticker": "NQ=F", "enabled": False, "timeframes": ["60m"]}]})
    assert line_signals.auto_tickers(ruled) == []                       # a rule turned off stays off
    work = list(line_signals._auto_work({**cfg, "timeframes": ["60m", "1w"]}, ["NQ=F"]))
    assert [(t, tf, verified) for t, tf, _rule, verified in work] == [("NQ=F", "60m", False), ("NQ=F", "1w", True)]
    assert all(rule["side"] == "both" and rule["events"] == cfg["events"] for *_x, rule, _v in work)
    # under per-ticker rules the common frames are hidden: 1-hour touches, whatever was kept from common mode
    kept = {**ruled, "timeframes": list(channels.TIMEFRAMES), "events": {e: True for e in line_signals.EVENTS}}
    ruled_work = list(line_signals._auto_work(kept, ["NQ=F"]))
    assert [(t, tf) for t, tf, *_ in ruled_work] == [("NQ=F", "60m")]
    assert ruled_work[0][2]["events"] == {"touch": True, "break": False, "retest": False, "long": False}

    # #1429 a holding: its own five frames on closed bars - none daily - after the setting's and NQ=F's; a frame
    # the setting lists is the setting's alone
    plan = line_signals._plan({**cfg, "timeframes": ["60m", "1d"]}, ["KORU", "SOXL"])
    assert [(t, tf, verified, auto) for t, tf, _rule, verified, auto in plan] == [
        ("SOXL", "60m", False, False), ("SOXL", "1d", False, False), ("NQ=F", "60m", False, True),
        ("NQ=F", "1d", False, True), *(("KORU", tf, True, True) for tf in HELD),
        *(("SOXL", tf, True, True) for tf in HELD if tf != "60m")]


def test_a_holdings_own_way():
    """#1429 held_rule: the common events in common mode; under per-ticker rules the holding's own rule (its
    events and side - none when it is turned off) or, with no rule, touches and breaks."""
    common = line_signals.clean({"tickers": ["SOXL"], "timeframes": ["60m"], "events": {"retest": False}})
    assert line_signals.held_rule(common, "KORU") == {"events": common["events"], "side": "both"}
    assert line_signals.held_rule(common, "SOXL") == {"events": common["events"], "side": "both"}
    own = {"touch": True, "break": False, "retest": True, "long": True}
    ruled = line_signals.clean({"rules": [
        {"ticker": "SOXL", "enabled": True, "timeframes": ["1d"], "events": own, "side": "resistance"},
        {"ticker": "KORU", "enabled": False, "timeframes": ["30m"]},
        {"ticker": "GDXU", "enabled": True, "timeframes": ["60m"], "events": dict.fromkeys(line_signals.EVENTS, False)},
    ]})
    assert line_signals.held_rule(ruled, "SOXL") == {"events": own, "side": "resistance"}
    assert line_signals.held_rule(ruled, "KORU") is None and line_signals.held_rule(ruled, "GDXU") is None
    assert line_signals.held_rule(ruled, "RAM") == {
        "events": {"touch": True, "break": True, "retest": False, "long": False}, "side": "both"}
    work = list(line_signals._held_work(ruled, ["SOXL", "KORU", "GDXU", "RAM"]))
    assert [(t, tf) for t, tf, *_ in work] == [(t, tf) for t in ("SOXL", "RAM") for tf in HELD]
    # a long line is the daily bars' only: with nothing else on, no frame of a holding has a signal to read for
    daily_only = {"touch": False, "break": False, "retest": False, "long": True}
    assert line_signals.held_rule({**common, "events": daily_only}, "KORU") is None
    ruled["rules"][0]["events"] = daily_only
    assert line_signals.held_rule(ruled, "SOXL") is None


@pytest.mark.parametrize("alone", [{"rules": []}, {"tickers": [], "timeframes": ["60m", "1d"]}],
                         ids=["no-rules", "no-tickers"])
def test_a_holding_alone_is_judged_on_its_five_frames_and_never_daily(watch, alone):
    """#1429 with no list of its own, a holding is read and judged on 15m-4h - not on the day, even when the common
    frames ask NQ=F for it."""
    watch.holdings_source, watch.clock = Book("KORU"), lambda: CLOSE
    cfg = watch.save({"enabled": True, **alone})
    judged = _judged(watch)
    prices = Session()
    _pass(watch, prices)
    assert judged == [("KORU", tf) for tf in HELD]
    assert [asked for asked in prices.asked if asked[0] == "KORU"] == _reads("KORU")
    assert watch.auto == {*(("NQ=F", tf) for tf in line_signals.auto_rule(cfg)["timeframes"]),
                          *(("KORU", tf) for tf in HELD)}


def test_a_frame_the_setting_lists_is_read_kept_and_sent_once_its_way(watch, monkeypatch):
    """#1429 SOXL's own rule asks 30m and the day: those are its, read and sent once on the owner's budget; the
    holding's other four frames follow the rule's side and events."""
    sent = []
    monkeypatch.setattr(line_signals.notify, "send", lambda pusher, *kinds, payload: sent.append(payload) or 0)
    found = [{"event": "touch", "rule": "touch_support", "role": "channel_lower", "line": "채널 하단",
              "line_id": "low", "price": 101.0, "line_price": 100.0},
             {"event": "touch", "rule": "touch_resistance", "role": "channel_upper", "line": "채널 상단",
              "line_id": "high", "price": 101.0, "line_price": 102.0},
             {"event": "break", "rule": "break_up", "role": "trend_break", "line": "하락 추세선",
              "line_id": "down", "price": 101.0, "line_price": 100.0}]
    monkeypatch.setattr(line_signals, "detect", lambda bars, tf, now=None, **_: [
        {**signal, "at": bars[-1]["at"]} for signal in found] if bars else [])
    watch.holdings_source, watch.clock = Book("SOXL"), lambda: CLOSE
    watch.save({"enabled": True, "rules": [{"ticker": "SOXL", "enabled": True, "timeframes": ["30m", "1d"],
                                            "side": "resistance", "events": {"touch": True, "break": False}}]})
    judged = _judged(watch)
    prices = Session()
    assert _pass(watch, prices) == 6
    own, held = [("SOXL", "30m"), ("SOXL", "1d")], [("SOXL", tf) for tf in HELD if tf != "30m"]
    assert judged == own + held
    assert [asked for asked in prices.asked if asked[0] == "SOXL"] == own + _reads("SOXL", [tf for _t, tf in held])
    assert not set(own) & watch.auto and set(held) <= watch.auto
    kept = watch.recent()
    assert sorted((r["timeframe"], r["rule"]) for r in kept) == sorted(
        (tf, "touch_resistance") for _t, tf in own + held)
    assert len(sent) == len(kept) == 6

    watch._due.clear()
    assert _pass(watch, prices) == 0 and len(sent) == 6                    # the same bars again: nothing


def test_a_rule_turned_off_and_the_holdings_switch_are_kept(watch):
    watch.holdings_source, watch.clock = Book("SOXL", "KORU"), lambda: CLOSE
    watch.save({"enabled": True, "rules": [{"ticker": "SOXL", "enabled": False, "timeframes": ["30m"]}]})
    prices = Prices(CLOSE)
    _pass(watch, prices)
    assert prices.asked == [("NQ=F", "60m"), *_reads("KORU")]              # SOXL turned off: on no frame at all
    assert watch.auto == {("NQ=F", "60m"), *(("KORU", tf) for tf in HELD)}
    watch.save({"holdings": False})
    prices.asked.clear()
    _pass(watch, prices)
    assert prices.asked == [("NQ=F", "60m")] and watch.auto == {("NQ=F", "60m")} and watch.held_now() == []


def test_a_holding_bought_is_watched_and_one_sold_leaves_on_the_next_read(watch):
    book, now = Book("SOXL"), [CLOSE]
    watch.holdings_source, watch.clock = book, lambda: now[0]
    watch.save({"enabled": True, "tickers": ["005930.KS"], "timeframes": ["60m"]})
    prices = Prices(CLOSE)
    _pass(watch, prices)
    # #1429 the holding on its own five frames after the setting's and NQ=F's
    assert prices.asked == [("005930.KS", "60m"), ("NQ=F", "60m"), *_reads("SOXL")]
    assert watch.held_now() == ["SOXL"] and book.calls == 1
    assert watch.auto == {("NQ=F", "60m"), *(("SOXL", tf) for tf in HELD)}

    book.tickers = ["KORU"]                       # SOXL sold, KORU bought
    now[0] += timedelta(seconds=line_signals.HELD_REFRESH_SEC - 1)
    asyncio.run(watch.held(watch.settings()))
    assert book.calls == 1 and watch.held_now() == ["SOXL"]               # not read again before its time
    now[0] += timedelta(seconds=1)
    prices.asked.clear()
    watch._due.clear()
    _pass(watch, prices)
    assert book.calls == 2 and watch.held_now() == ["KORU"]
    assert prices.asked == [("005930.KS", "60m"), ("NQ=F", "60m"), *_reads("KORU")]
    assert watch.auto == {("NQ=F", "60m"), *(("KORU", tf) for tf in HELD)}


def test_a_sale_leaves_the_frames_the_setting_lists(watch):
    """#1429 SOXL listed on 30m and the day and held: sold, it keeps those two; all sold, the setting's only."""
    book, now = Book("SOXL", "KORU"), [CLOSE]
    watch.holdings_source, watch.clock = book, lambda: now[0]
    watch.save({"enabled": True, "tickers": ["SOXL"], "timeframes": ["30m", "1d"]})
    prices = Prices(CLOSE)
    _pass(watch, prices)
    own = [("SOXL", "30m"), ("SOXL", "1d"), ("NQ=F", "30m"), ("NQ=F", "1d")]
    assert prices.asked == [*own, *_reads("KORU"), *_reads("SOXL", [tf for tf in HELD if tf != "30m"])]

    for held in (["KORU"], []):                                           # SOXL sold, then KORU too
        book.tickers = held
        now[0] += timedelta(seconds=line_signals.HELD_REFRESH_SEC)
        prices.asked.clear()
        watch._due.clear()
        _pass(watch, prices)
        assert watch.held_now() == held
        assert prices.asked == [*own, *(_reads("KORU") if held else [])]
        assert watch.auto == {("NQ=F", "30m"), ("NQ=F", "1d"), *(("KORU", tf) for tf in HELD if held)}


def test_the_holdings_switch_and_a_failed_read(watch, caplog):
    book, now = Book("SOXL"), [START]
    watch.holdings_source, watch.clock = book, lambda: now[0]
    watch.save({"enabled": True, "tickers": ["NQ=F"], "timeframes": ["60m"], "holdings": False})
    prices = Prices()
    _pass(watch, prices)
    assert book.calls == 0 and prices.asked == [("NQ=F", "60m")] and watch.held_now() == []

    watch.save({"holdings": True})
    _pass(watch, prices)
    assert watch.held_now() == ["SOXL"]
    book.fail = True
    now[0] += timedelta(seconds=line_signals.HELD_REFRESH_SEC)
    assert asyncio.run(watch.held(watch.settings())) == ["SOXL"]          # a failed read keeps the last list
    assert "secret reply" not in caplog.text                              # the type only
    now[0] += timedelta(seconds=line_signals.IDLE_SEC - 1)
    asyncio.run(watch.held(watch.settings()))
    assert book.calls == 2                                                # tried again after IDLE_SEC
    now[0] += timedelta(seconds=1)
    asyncio.run(watch.held(watch.settings()))
    assert book.calls == 3

    now[0] += timedelta(seconds=line_signals.HELD_STALE_SEC)               # failing for an hour: a sale may hide
    asyncio.run(watch.held(watch.settings()))
    assert watch.held_now() == []

    book.fail = False
    now[0] += timedelta(seconds=line_signals.IDLE_SEC)
    asyncio.run(watch.held(watch.settings()))
    assert watch.held_now() == ["SOXL"]
    watch.save({"enabled": False})
    _pass(watch, prices)
    assert watch.held_now() == []                                          # off: nothing kept


def test_only_a_market_the_watch_reads_is_taken(watch):
    watch.holdings_source, watch.clock = Book("SOXL", "005930.KS", "BTC-USD", "", None), lambda: START
    assert asyncio.run(watch.held({"holdings": True})) == ["005930.KS", "SOXL"]


def test_without_a_holdings_source_no_holding_is_watched(watch):
    watch.save({"enabled": True, "tickers": ["SOXL"], "timeframes": ["60m"]})
    prices = Prices()
    _pass(watch, prices)
    assert prices.asked == [("SOXL", "60m"), ("NQ=F", "60m")]


def test_the_texts():
    touch = {"event": "touch", "rule": "touch_resistance", "role": "channel_upper", "line": "하락 채널 상단",
             "line_id": "x", "at": "2026-11-18T04:00:00+00:00", "price": 182.5, "line_price": 182.0}
    title, body = line_signals.text(touch, "SOXL", "120m", RATES, SOXL_NAME)
    assert title == (f"🔵 저항 · 참고 | {SOXL_NAME}(SOXL) 2시간봉 — 가격이 저항 구간(하락 채널 상단)에 닿았어요 "
                     "→ 상승이 막히는지 지켜볼 자리")
    assert line_signals.text(touch, "SOXL", "120m", RATES)[0] == title.replace(f"{SOXL_NAME}(SOXL)", "SOXL")   # no name
    assert body.split("\n")[2:] == ["⚠️ 2시간봉은 짧은 봉이라 신호가 자주 틀릴 수 있어요", "※ 매수 · 매도 추천이 아닙니다"]
    # no quantity, average or return: only the line and the price the market shows
    assert "평단" not in body and "수량" not in body and "수익" not in body
    title, _ = line_signals.text(touch, "NQ=F", "60m", RATES, line_signals.MARKET_NAMES["NQ=F"])
    assert title == ("🔵 저항 · 참고 | 나스닥100 선물(NQ=F) 1시간봉 — 가격이 저항 구간(하락 채널 상단)에 닿았어요 "
                     "→ 상승이 막히는지 지켜볼 자리 · 추격 매수 조심")
    long = {**touch, "event": "long", "rule": "long_resistance", "role": "long_resistance", "line": "장기 하락 저항선"}
    assert line_signals.text(long, "NQ=F", "1d", RATES)[0].endswith("막히는지 지켜볼 자리 · 추격 매수 조심")
    support = {**touch, "rule": "touch_support", "role": "channel_lower", "line": "상승 채널 하단"}
    assert line_signals.text(support, "NQ=F", "60m", RATES)[0].endswith("하락이 멈추는지 지켜볼 자리")
    brk = {**touch, "event": "break", "rule": "break_up", "role": "trend_break", "line": "하락 추세선"}
    assert "조심" not in line_signals.text(brk, "NQ=F", "60m", RATES)[0]


def test_api_shows_the_holdings_to_the_owner_only(db_url):
    from desk.auth import Auth
    from desk.db import make_engine
    from tests.test_api import OWNER, PASSWORD, _client

    with _client(db_url) as client:
        watch = client.app.state.line_watch
        assert watch.holdings_source is not None                          # legacy: the broker's holdings list
        held = asyncio.run(watch.holdings_source())
        assert held and all(isinstance(t, str) for t in held)             # tickers only
        body = client.get("/api/notify/line-watch").json()
        assert body["holdings"] is True and body["auto"]["held"] == [] and body["auto"]["holdings_available"] is True
        assert body["auto"]["always"] == []                               # NQ=F is the default setting's own
        assert body["auto"]["held_elsewhere"] is False                    # #1446 role=all watches in this process
        got = client.put("/api/notify/line-watch", json={"enabled": True, "tickers": ["SOXL"], "holdings": False}).json()
        assert got["holdings"] is False and got["enabled"] is True and got["auto"]["always"] == ["NQ=F"]
        assert client.put("/api/notify/line-watch", json={"events": {"retest": False}}).json()["holdings"] is False
        assert client.put("/api/notify/line-watch", json={"holdings": True}).json()["holdings"] is True
        watch._held = ["ZQXJ"]
        auto = client.get("/api/notify/line-watch").json()["auto"]
        assert auto["held"] == ["ZQXJ"] and auto["held_timeframes"] == list(HELD)       # #1429 its own frames
        # common mode: the common events - long is the day's alone, never a holding's frame
        assert auto["held_events"] == {"touch": True, "break": True, "retest": False, "long": False}
        watch.save({"rules": [{"ticker": "ZQXJ", "enabled": False, "timeframes": ["30m"]}]})
        assert client.get("/api/notify/line-watch").json()["auto"]["held"] == []    # its rule turned it off
        watch.save({"rules": []})
        auto = client.get("/api/notify/line-watch").json()["auto"]
        assert auto["held"] == ["ZQXJ"] and auto["held_events"] == line_signals.HELD_EVENTS
        watch.save({"rules": None, "holdings": False})
        auto = client.get("/api/notify/line-watch").json()["auto"]
        assert auto["held"] == [] and auto["held_timeframes"] == list(HELD)
        watch.save({"holdings": True})

        engine = make_engine(db_url)
        Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user("other@example.com", PASSWORD)
        engine.dispose()
        client.post("/api/auth/logout")
        assert client.get("/api/notify/line-watch").status_code == 401
        client.post("/api/auth/login", json={"username": "other@example.com", "password": PASSWORD})
        other = client.get("/api/notify/line-watch")
        assert other.json()["auto"]["held"] == [] and "ZQXJ" not in other.text
        assert other.json()["auto"]["held_timeframes"] == [] and other.json()["auto"]["held_events"] == {}
        assert client.put("/api/notify/line-watch", json={"holdings": False}).status_code == 403
        client.post("/api/auth/logout")
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        assert client.get("/api/notify/line-watch").json()["holdings"] is True


def test_an_api_only_process_tells_the_owner_the_holdings_are_watched_elsewhere(db_url):
    """#1446 the collector runs the line watch in a split desk: the api's own list stays empty while it watches."""
    from desk.auth import Auth
    from desk.db import make_engine
    from tests.test_api import PASSWORD, _client

    with _client(db_url, role="api") as client:
        got = client.put("/api/notify/line-watch", json={"enabled": True, "holdings": True}).json()
        assert got["enabled"] is True and got["holdings"] is True
        for auto in (got["auto"], client.get("/api/notify/line-watch").json()["auto"]):
            assert auto["held_elsewhere"] is True and auto["held"] == [] and auto["holdings_available"] is True

        engine = make_engine(db_url)
        Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user("other@example.com", PASSWORD)
        engine.dispose()
        client.post("/api/auth/logout")
        client.post("/api/auth/login", json={"username": "other@example.com", "password": PASSWORD})
        other = client.get("/api/notify/line-watch").json()
        assert other["can_edit"] is False and other["auto"]["held_elsewhere"] is False     # not how the desk is deployed


def test_a_protected_api_reads_no_holdings_so_none_are_watched_elsewhere(db_url):
    """#1446 protected mode reads no holdings in any process: the view says that, not that another one has them."""
    from sqlalchemy import select

    from desk.account_owner import AccountOwnerStore
    from desk.api import create_app
    from desk.auth import Auth
    from desk.db import make_engine, migrate, users
    from desk.privacy import ISOLATED, LEGACY, PROTECTED, OwnerResources, PolicyEpoch, PrivacyPolicyStore
    from desk.runner import make_fake_runner
    from desk.settings import Settings
    from tests.test_api import OWNER, PASSWORD

    migrate(db_url)
    engine = make_engine(db_url)
    Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(OWNER, PASSWORD)
    with engine.connect() as conn:
        owner_id = conn.scalar(select(users.c.id).where(users.c.username == OWNER))
    owners, policy = AccountOwnerStore(engine), PrivacyPolicyStore(engine)
    bound = owners.bind_verified(verified_user_id=owner_id, expected_vacancy=owners.binding())
    policy.transition(policy.transition(PolicyEpoch(LEGACY, 0), ISOLATED), PROTECTED)
    engine.dispose()
    app = create_app(Settings(database_url=db_url, role="api", fake_runs=True, fake_delay=0), runner=make_fake_runner(0),
                     protect_run_reads=True, owner_resources=OwnerResources(bound))
    with TestClient(app, base_url="https://testserver") as client:
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        body = client.get(URL).json()
        assert body["can_edit"] is True
        assert body["auto"]["holdings_available"] is False and body["auto"]["held_elsewhere"] is False


def test_pass_max_still_bounds_a_pass_with_the_holdings(watch):
    """The holdings come in on their own frames through the same gates: PASS_MAX still bounds a pass."""
    watch.holdings_source = Book(*[f"H{chr(65 + i)}" for i in range(line_signals.MAX_HELD + 5)])
    watch.clock = lambda: CLOSE
    watch.save({"enabled": True, "tickers": ["SOXL"], "timeframes": list(channels.TIMEFRAMES)})
    prices = Prices(CLOSE)
    _pass(watch, prices)
    assert len(prices.asked) == line_signals.PASS_MAX
    assert len(watch.held_now()) == line_signals.MAX_HELD


def _missing(now):
    """A source whose bar is never there (read again each TICK_SEC): the (ticker, timeframe) asked, by request."""
    frame = {line_watch_bars.source_request(tf): tf for tf in HELD}

    class Missing:
        def __init__(self):
            self.read = []

        async def candles(self, ticker, interval, count):
            self.read.append((ticker, frame[interval, count]))
            return {"bars": [], "source": "yahoo", "fetched_at": now[0].isoformat()}

    return Missing()


def test_a_bar_missing_on_every_pass_cannot_starve_the_holdings(watch):
    """#1429 the frames due longest are read first: twenty of the owner's frames missing their bar on every pass
    once kept every frame after them from a read; now each frame is read at least every other pass."""
    now = [CLOSE]
    watch.holdings_source, watch.clock = Book("GDXU", "RAM"), lambda: now[0]
    mine = ("SOXL", "KORU", "TQQQ", "SPXL")
    watch.save({"enabled": True, "rules": [{"ticker": t, "enabled": True, "timeframes": list(HELD)} for t in mine]})
    own = {(t, tf) for t in mine for tf in HELD}
    held = {(t, tf) for t in ("GDXU", "RAM") for tf in HELD}
    assert len(own) >= line_signals.PASS_MAX
    passes = []
    for _ in range(4):
        prices = _missing(now)
        _pass(watch, prices)
        assert len(prices.read) == line_signals.PASS_MAX
        passes.append(set(prices.read))
        now[0] += timedelta(seconds=line_signals.TICK_SEC)
    assert passes[0] == own                                       # the setting's first, as listed
    assert held | {("NQ=F", "60m")} <= passes[1]                  # then those never read, before any again
    for one, other in pairwise(passes):
        assert own | held <= one | other


def test_a_bar_missing_on_every_pass_cannot_starve_the_settings_own(watch):
    """#1429 and the other way: twenty-five holding frames missing their bar leave the owner's read every pass."""
    now = [CLOSE]
    holdings = ("GDXU", "RAM", "SOXS", "TQQQ", "SPXL")
    watch.holdings_source, watch.clock = Book(*holdings), lambda: now[0]
    watch.save({"enabled": True, "rules": [{"ticker": "SOXL", "enabled": True, "timeframes": ["30m", "240m"]}]})
    held = {(t, tf) for t in holdings for tf in HELD}
    assert len(held) >= line_signals.PASS_MAX
    passes = []
    for _ in range(4):
        prices = _missing(now)
        _pass(watch, prices)
        passes.append(set(prices.read))
        now[0] += timedelta(seconds=line_signals.TICK_SEC)
    assert all({("SOXL", "30m"), ("SOXL", "240m")} <= read for read in passes)
    for one, other in pairwise(passes[1:]):
        assert held <= one | other


def test_the_daily_budget_is_kept_by_ticker_and_timeframe(watch, monkeypatch):
    """#1429 SOXL's 60m its rule asks spends the owner's budget; SOXL's 30m (the holding's own) the auto one."""
    monkeypatch.setattr(line_signals.notify, "send", lambda pusher, *kinds, payload: 0)
    watch.holdings_source, watch.clock = Book("SOXL"), lambda: CLOSE
    watch.save({"enabled": True, "rules": [{"ticker": "SOXL", "enabled": True, "timeframes": ["60m"]}]})
    _pass(watch, Prices(CLOSE))
    assert ("SOXL", "30m") in watch.auto and ("SOXL", "60m") not in watch.auto

    def touch(line):
        return {"event": "touch", "rule": "touch_support", "role": "channel_lower", "line": "채널 하단",
                "line_id": line, "at": "2026-11-20T20:30:00+00:00", "price": 101.0, "line_price": 100.0}

    for i in range(line_signals.DAILY_MAX - line_signals.AUTO_RESERVE):
        assert len(watch._deliver(f"A{i}", "60m", [touch(f"L{i}")], None)) == 1
    assert watch._deliver("SOXL", "30m", [touch("auto")], None) == []       # the auto ones stop here
    assert len(watch._deliver("SOXL", "60m", [touch("own")], None)) == 1   # the same ticker's own frame still goes


def test_a_holdings_own_frames_leave_room_for_the_ticker_s_listed_one(watch, monkeypatch):
    """#1429 SOXL's rule asks the day only: its five auto frames may not spend the ticker's whole day before the
    daily bar closes. A holding the setting does not list keeps the whole of PER_TICKER_MAX."""
    monkeypatch.setattr(line_signals.notify, "send", lambda pusher, *kinds, payload: 0)
    watch.holdings_source, watch.clock = Book("SOXL", "KORU"), lambda: CLOSE
    watch.save({"enabled": True, "rules": [{"ticker": "SOXL", "enabled": True, "timeframes": ["1d"]}]})
    _pass(watch, Prices(CLOSE))

    def sent(ticker, tf, event):
        rule = {"touch": "touch_support", "break": "break_down"}[event]
        return len(watch._deliver(ticker, tf, [
            {"event": event, "rule": rule, "role": "channel_lower", "line": "채널 하단", "line_id": f"{tf}-{event}",
             "at": "2026-11-20T20:30:00+00:00", "price": 101.0, "line_price": 100.0}], None))

    monkeypatch.setattr(line_signals, "DAILY_MAX", 100)                    # the ticker's cap alone
    auto = [(tf, event) for tf in HELD for event in ("touch", "break")]
    assert sum(sent("SOXL", tf, event) for tf, event in auto) == line_signals.PER_TICKER_MAX - line_signals.PER_TICKER_RESERVE
    assert sent("SOXL", "1d", "break") == 1
    assert sum(sent("KORU", tf, event) for tf, event in auto) == line_signals.PER_TICKER_MAX


def test_the_auto_tickers_leave_room_for_the_owners_own():
    sig = {"event": "touch", "rule": "touch_support", "line_id": "new", "at": "2026-11-18T10:00:00+00:00"}
    full = [{"ticker": f"A{i}", "timeframe": "60m", "event": "touch", "rule": "touch_support", "line_id": f"L{i}",
             "at": f"2026-11-18T0{i % 10}:00:00+00:00"} for i in range(line_signals.DAILY_MAX - line_signals.AUTO_RESERVE)]
    assert not line_signals.admit(sig, "SOXL", "60m", full, auto=True)    # the auto ones stop here
    assert line_signals.admit(sig, "SOXL", "60m", full)                   # the owner's own still go


def test_a_held_ticker_and_nq_reach_the_owner_with_the_line_texts(watch, monkeypatch):
    """Synthetic bars through run_pass -> _deliver -> the notice: a holding the setting does not list goes out
    once on its own frame (#1429 30m, closed bars), as any line signal; NQ=F's resistance carries the caution."""
    from tests.test_line_signals import _break_bars

    bars = _break_bars()
    # the same wave laid on SOXL's 30m session grid: its break is the bar due at CLOSE
    grid = _us_sessions(30, count=math.ceil(len(bars) / 13))[-len(bars):]
    half_hours = [{**bar, "at": start.isoformat()} for bar, (start, _end) in zip(bars, grid, strict=True)]
    sent = []
    monkeypatch.setattr(line_signals.notify, "send", lambda pusher, *kinds, payload: sent.append(payload) or 0)
    now = CLOSE
    watch.clock = lambda: now
    watch.holdings_source, watch.name_of = Book("SOXL"), {"SOXL": SOXL_NAME}.get
    watch.save({"enabled": True, "tickers": ["005930.KS"], "timeframes": ["5m"]})

    class Feed:
        async def candles(self, ticker, interval, count):
            rows = half_hours if (ticker, interval) == ("SOXL", "30m") else []
            return {"bars": rows, "source": "yahoo", "fetched_at": now.isoformat()}

    assert _pass(watch, Feed()) == 1
    assert sent[0]["title"].startswith(f"🔻 하향 이탈 · 참고 | {SOXL_NAME}(SOXL) 30분봉 — ")
    assert "평단" not in sent[0]["body"]
    assert [(r["ticker"], r["timeframe"]) for r in watch.recent()] == [("SOXL", "30m")]
    watch._due.clear()
    assert _pass(watch, Feed()) == 0 and len(sent) == 1                     # the same line, the same bar: once

    touch = {"event": "touch", "rule": "touch_resistance", "role": "channel_upper", "line": "하락 채널 상단",
             "line_id": "nq-up", "at": bars[-1]["at"], "price": bars[-1]["close"], "line_price": bars[-1]["close"]}
    monkeypatch.setattr(line_signals, "detect", lambda b, tf, now=None, **_: [touch] if b else [])

    class Nq:
        async def candles(self, ticker, tf, count):
            return {"bars": bars if ticker == "NQ=F" else [], "fetched_at": now.isoformat()}

    now = datetime.fromisoformat(bars[-1]["at"]) + timedelta(minutes=5, seconds=30)   # the 5m wave's own day
    watch._due.clear()
    assert _pass(watch, Nq()) == 1
    assert sent[-1]["title"].startswith("🔵 저항 · 참고 | 나스닥100 선물(NQ=F) 5분봉 — ")
    assert sent[-1]["title"].endswith("상승이 막히는지 지켜볼 자리 · 추격 매수 조심")


TOUCH = 60          # HOURLY's resistance touch (tests.test_line_watch_delivery FIRST_TOUCH)
# the bar after it closing through the channel's upper line (tests.test_line_watch_delivery's NQ breakout)
BREAKOUT = {"high": 27_080, "low": 26_500, "close": 27_050}
# HOURLY as it is (a resistance touch, then a close above) or upside down (a support touch, then a close below)
WAVES = [pytest.param(False, ("touch_resistance", "break_up"), id="resistance-breakout"),
         pytest.param(True, ("touch_support", "break_down"), id="support-breakdown")]


class HeldFeed:
    """SOXL's 30m and 60m source bars: the wave laid on each session grid so that both frames' bar due at CLOSE is
    its touch (nothing else: SOXL's other frames and NQ=F miss their bar). ``gap`` leaves the due 30m bar out, as
    a source not filled yet; ``breakout()`` adds the next session's first 30m bar, closing through the line."""

    def __init__(self, flip):
        from tests.test_line_signals import _mirror

        self.flip = _mirror if flip else list
        self.clock, self.gap = CLOSE, False
        wave = self.flip(HOURLY[:TOUCH + 1])
        self.rows = {}
        for interval in ("30m", "60m"):
            grid = _us_sessions(int(interval.removesuffix("m")), count=10)[-(TOUCH + 1):]
            self.rows[interval] = [{**candle, "at": start.isoformat()}
                                   for candle, (start, _end) in zip(wave, grid, strict=True)]

    def breakout(self, at):
        row = {**HOURLY[TOUCH + 1], **BREAKOUT, "open": HOURLY[TOUCH]["close"]}
        self.rows["30m"].append({**self.flip([row])[0], "at": at.isoformat()})

    async def candles(self, ticker, interval, count):
        mine = ticker == "SOXL" and (interval, count) in map(line_watch_bars.source_request, ("30m", "60m"))
        rows = self.rows[interval] if mine else []
        if self.gap and interval == "30m":
            rows = rows[:-1]
        return {"bars": list(rows), "source": "yahoo", "fetched_at": self.clock.isoformat()}


@pytest.mark.parametrize("flip,rules", WAVES)
def test_a_holdings_thirty_minute_touch_and_break_reach_telegram_with_their_chart(db_url, monkeypatch, flip, rules):
    """#1429 a holding's own 30m frame end to end, the setting listing nothing (per-ticker mode, no rule): its bar
    missing from the source sends nothing while SOXL's 1-hour touch goes out; filled, the 30m touch goes out, then a
    close through the line on the next session's first bar - each once to Telegram, its link opening the 30m alert
    chart whose bar is the one judged."""
    from desk.auth import Auth
    from desk.prices import PriceSource
    from tests.test_line_watch_delivery import CHART_BASE, CHAT, _mock_delivery, _run

    feed = HeldFeed(flip)
    touch_rule, break_rule = rules

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return feed.clock

    async def chart_source(self, ticker, interval, count, indicators=()):
        return await feed.candles(ticker, interval, count)

    monkeypatch.setattr(PriceSource, "candles", chart_source)
    monkeypatch.setattr(line_watch_bars, "datetime", Clock)
    with _mock_delivery(db_url, feed) as (open_app, requests):
        app = open_app()
        watch = app.state.line_watch
        client = TestClient(app, base_url="https://testserver")
        try:
            Auth(watch.engine, timedelta(hours=1), timedelta(hours=1)).create_user("fixture-owner", "fixture-password")
            login = client.post("/api/auth/login", json={"username": "fixture-owner", "password": "fixture-password"})
            assert login.status_code == 204
            app.state.notify_store.set_prefs("telegram", True, {"line_signal": True, "tone_neutral": True})
            watch.holdings_source = Book("SOXL")
            assert client.put(URL, json={"enabled": True, "rules": []}).status_code == 200
            owner = watch.owner_snapshot()

            feed.gap = True
            assert _run(watch, feed) == 1
            hourly, = watch.recent(owner=owner)
            assert (hourly["timeframe"], hourly["rule"]) == ("60m", touch_rule)
            assert hourly["at"] == feed.rows["60m"][-1]["at"] and len(requests) == 1

            feed.gap = False
            feed.clock += timedelta(seconds=line_signals.TICK_SEC)
            touch_checked = feed.clock
            assert _run(watch, feed) == 1
            touch, _hourly = watch.recent(owner=owner)
            assert (touch["timeframe"], touch["rule"], touch["at"]) == ("30m", touch_rule, feed.rows["30m"][-1]["at"])

            monday = datetime.combine(date(2026, 11, 23), time(9, 30), market_calendar.ET).astimezone(UTC)
            feed.breakout(monday)
            feed.clock = monday + timedelta(minutes=30 + 15, seconds=25)
            assert _run(watch, feed) == 1
            breakout, touched, _hourly = watch.recent(owner=owner)
            assert touched == touch and (breakout["timeframe"], breakout["rule"]) == ("30m", break_rule)
            assert breakout["at"] == monday.isoformat() and breakout["price"] == feed.rows["30m"][-1]["close"]
            assert len(requests) == 3

            friday = datetime(2026, 11, 20, 21, tzinfo=UTC)
            closes = (friday, friday, monday + timedelta(minutes=30))
            for request, saved, closed, checked in zip(requests, (hourly, touch, breakout), closes,
                                                       (CLOSE, touch_checked, feed.clock), strict=True):
                payload = json.loads(request.content)
                assert payload["chat_id"] == CHAT
                title, *body, link = payload["text"].splitlines()
                assert f"| SOXL {'30분봉' if saved['timeframe'] == '30m' else '1시간봉'} — " in title   # listed nowhere here
                assert saved["text"] == "\n".join([title, *body])[:600]
                assert body[0].startswith(f"선 {saved['line_price']:,.0f} · 관측가 {saved['price']:,.0f} (")
                assert f"확정 봉 마감 {closed.isoformat()} · 원천 yahoo · 지연 여유 15분" in body
                assert f"마감 이후 확인 {checked.isoformat()}" in body
                expected = {"t": ["SOXL"], "iv": [saved["timeframe"]]}
                if saved["timeframe"] == "30m":
                    assert "⚠️ 30분봉은 짧은 봉이라 신호가 자주 틀릴 수 있어요" in body
                    assert "차트는 30분봉으로 열려요" in body
                    expected |= {"signal_tf": ["30m"], "signal_id": [str(saved["signal_id"])]}
                else:
                    assert "signal_id" not in saved                     # 1 hour: the chart's own bars
                assert parse_qs(link.removeprefix(f"{CHART_BASE}/#/charts?")) == expected

            chart = client.get("/api/candles", params={"ticker": "SOXL", "interval": "30m", "line_alert": "true",
                                                       "count": 3})
            assert chart.status_code == 200, chart.text
            assert chart.json()["source"] == "yahoo" and chart.json()["delay_sec"] == 900
            shown = {bar["at"]: bar for bar in chart.json()["bars"]}
            for saved in (touch, breakout):
                row = next(r for r in feed.rows["30m"] if r["at"] == saved["at"])
                assert {key: shown[saved["at"]][key] for key in ("open", "high", "low", "close")} == {
                    key: row[key] for key in ("open", "high", "low", "close")}
                assert row["close"] == saved["price"]
                exact = client.get(URL, params={"signal_id": saved["signal_id"]}).json()["signal"]
                assert exact == {key: saved[key] for key in ("ticker", "timeframe", "line_price", "at")}
        finally:
            client.close()
            watch.engine.dispose()
