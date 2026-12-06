"""#1284 the line watch takes the owner's holdings and NQ=F on its own; NQ=F's resistance says to be careful."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from desk import channels, line_signals

START = datetime(2026, 12, 1, 1, tzinfo=UTC)
RATES = {}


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
    def __init__(self):
        self.asked = []

    async def candles(self, ticker, tf, count):
        self.asked.append((ticker, tf))
        return {"bars": [], "fetched_at": START.isoformat()}


def _pass(watch, prices):
    return asyncio.run(line_signals.run_pass(watch, prices, None))


def test_the_watched_tickers_are_the_setting_nq_and_the_holdings():
    cfg = line_signals.clean({"tickers": ["SOXL"], "timeframes": ["60m"]})
    assert cfg["holdings"] is True                                      # on unless the owner turns it off
    assert line_signals.auto_tickers(cfg, ["KORU", "SOXL"]) == ["NQ=F", "KORU"]   # SOXL keeps the setting's way
    listed = line_signals.clean({"tickers": ["NQ=F"], "timeframes": ["60m"]})
    assert line_signals.auto_tickers(listed, []) == []
    ruled = line_signals.clean({"rules": [{"ticker": "NQ=F", "enabled": False, "timeframes": ["60m"]}]})
    assert line_signals.auto_tickers(ruled, ["KORU"]) == ["KORU"]      # a rule turned off stays off
    work = list(line_signals._auto_work({**cfg, "timeframes": ["60m", "1w"]}, ["KORU"]))
    assert [(t, tf, verified) for t, tf, _rule, verified in work] == [("KORU", "60m", False), ("KORU", "1w", True)]
    assert all(rule["side"] == "both" and rule["events"] == cfg["events"] for *_x, rule, _v in work)
    # under per-ticker rules the common frames are hidden: 1-hour touches, whatever was kept from common mode
    kept = {**ruled, "timeframes": list(channels.TIMEFRAMES), "events": {e: True for e in line_signals.EVENTS}}
    ruled_work = list(line_signals._auto_work(kept, ["KORU"]))
    assert [(t, tf) for t, tf, *_ in ruled_work] == [("KORU", "60m")]
    assert ruled_work[0][2]["events"] == {"touch": True, "break": False, "retest": False, "long": False}


def test_a_holding_bought_is_watched_and_one_sold_leaves_on_the_next_read(watch):
    book, now = Book("SOXL"), [START]
    watch.holdings_source, watch.clock = book, lambda: now[0]
    watch.save({"enabled": True, "tickers": ["005930.KS"], "timeframes": ["60m"]})
    prices = Prices()
    _pass(watch, prices)
    assert prices.asked == [("005930.KS", "60m"), ("NQ=F", "60m"), ("SOXL", "60m")]
    assert watch.held_now() == ["SOXL"] and book.calls == 1 and watch.auto == {"NQ=F", "SOXL"}

    book.tickers = ["KORU"]                       # SOXL sold, KORU bought
    now[0] += timedelta(seconds=line_signals.HELD_REFRESH_SEC - 1)
    asyncio.run(watch.held(watch.settings()))
    assert book.calls == 1 and watch.held_now() == ["SOXL"]               # not read again before its time
    now[0] += timedelta(seconds=1)
    prices.asked.clear()
    watch._due.clear()
    _pass(watch, prices)
    assert book.calls == 2 and watch.held_now() == ["KORU"]
    assert ("KORU", "60m") in prices.asked and all(t != "SOXL" for t, _ in prices.asked)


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
    title, body = line_signals.text(touch, "SOXL", "120m", RATES)
    assert title == "🔵 저항 · 참고 | SOXL 2시간봉 — 가격이 저항 구간(하락 채널 상단)에 닿았어요 → 상승이 막히는지 지켜볼 자리"
    assert body.split("\n")[2:] == ["⚠️ 2시간봉은 짧은 봉이라 신호가 자주 틀릴 수 있어요", "※ 매수 · 매도 추천이 아닙니다"]
    # no quantity, average or return: only the line and the price the market shows
    assert "평단" not in body and "수량" not in body and "수익" not in body
    title, _ = line_signals.text(touch, "NQ=F", "60m", RATES)
    assert title == ("🔵 저항 · 참고 | NQ=F 1시간봉 — 가격이 저항 구간(하락 채널 상단)에 닿았어요 "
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
        got = client.put("/api/notify/line-watch", json={"enabled": True, "tickers": ["SOXL"], "holdings": False}).json()
        assert got["holdings"] is False and got["enabled"] is True and got["auto"]["always"] == ["NQ=F"]
        assert client.put("/api/notify/line-watch", json={"events": {"retest": False}}).json()["holdings"] is False
        assert client.put("/api/notify/line-watch", json={"holdings": True}).json()["holdings"] is True
        watch._held = ["ZQXJ"]
        assert client.get("/api/notify/line-watch").json()["auto"]["held"] == ["ZQXJ"]
        watch.save({"holdings": False})
        assert client.get("/api/notify/line-watch").json()["auto"]["held"] == []
        watch.save({"holdings": True})

        engine = make_engine(db_url)
        Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user("other@example.com", PASSWORD)
        engine.dispose()
        client.post("/api/auth/logout")
        client.post("/api/auth/login", json={"username": "other@example.com", "password": PASSWORD})
        other = client.get("/api/notify/line-watch")
        assert other.json()["auto"]["held"] == [] and "ZQXJ" not in other.text
        assert client.put("/api/notify/line-watch", json={"holdings": False}).status_code == 403
        client.post("/api/auth/logout")
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        assert client.get("/api/notify/line-watch").json()["holdings"] is True


def test_pass_max_still_bounds_a_pass_with_the_holdings(watch):
    """The holdings come in on the same frames and the same gates: PASS_MAX still bounds a pass."""
    watch.holdings_source = Book(*[f"H{chr(65 + i)}" for i in range(line_signals.MAX_HELD + 5)])
    watch.clock = lambda: START
    watch.save({"enabled": True, "tickers": ["SOXL"], "timeframes": list(channels.TIMEFRAMES)})
    prices = Prices()
    _pass(watch, prices)
    assert len(prices.asked) == line_signals.PASS_MAX
    assert len(watch.held_now()) == line_signals.MAX_HELD


def test_the_auto_tickers_leave_room_for_the_owners_own():
    sig = {"event": "touch", "rule": "touch_support", "line_id": "new", "at": "2026-11-18T10:00:00+00:00"}
    full = [{"ticker": f"A{i}", "timeframe": "60m", "event": "touch", "rule": "touch_support", "line_id": f"L{i}",
             "at": f"2026-11-18T0{i % 10}:00:00+00:00"} for i in range(line_signals.DAILY_MAX - line_signals.AUTO_RESERVE)]
    assert not line_signals.admit(sig, "SOXL", "60m", full, auto=True)    # the auto ones stop here
    assert line_signals.admit(sig, "SOXL", "60m", full)                   # the owner's own still go


def test_a_held_ticker_and_nq_reach_the_owner_with_the_line_texts(watch, monkeypatch):
    """Synthetic bars through run_pass -> _deliver -> the notice: a holding the setting does not list goes out
    once, as any line signal; NQ=F's resistance carries the caution."""
    from tests.test_line_signals import _break_bars

    bars = _break_bars()
    sent = []
    monkeypatch.setattr(line_signals.notify, "send", lambda pusher, *kinds, payload: sent.append(payload) or 0)
    now = datetime.fromisoformat(bars[-1]["at"]) + timedelta(minutes=5, seconds=30)
    watch.clock = lambda: now
    watch.holdings_source = Book("SOXL")
    watch.save({"enabled": True, "tickers": ["005930.KS"], "timeframes": ["5m"]})

    class Feed:
        async def candles(self, ticker, tf, count):
            return {"bars": bars if ticker == "SOXL" else [], "fetched_at": now.isoformat()}

    assert _pass(watch, Feed()) == 1
    assert sent[0]["title"].startswith("🔻 하향 이탈 · 참고 | SOXL 5분봉") and "평단" not in sent[0]["body"]
    assert [r["ticker"] for r in watch.recent()] == ["SOXL"]
    watch._due.clear()
    assert _pass(watch, Feed()) == 0 and len(sent) == 1                     # the same line, the same bar: once

    touch = {"event": "touch", "rule": "touch_resistance", "role": "channel_upper", "line": "하락 채널 상단",
             "line_id": "nq-up", "at": bars[-1]["at"], "price": bars[-1]["close"], "line_price": bars[-1]["close"]}
    monkeypatch.setattr(line_signals, "detect", lambda b, tf, now=None, **_: [touch] if b else [])

    class Nq:
        async def candles(self, ticker, tf, count):
            return {"bars": bars if ticker == "NQ=F" else [], "fetched_at": now.isoformat()}

    watch._due.clear()
    assert _pass(watch, Nq()) == 1
    assert sent[-1]["title"].endswith("상승이 막히는지 지켜볼 자리 · 추격 매수 조심") and "NQ=F" in sent[-1]["title"]
