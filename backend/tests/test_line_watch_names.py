"""#1428 a line alert's title names its ticker: "금 선물(GC=F) 4시간봉", or the ticker alone when no name is known."""

import json
import logging
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert

from desk import line_signals, line_watch_bars
from desk.auth import Auth
from desk.db import instruments, now
from tests.test_line_watch_delivery import CHART_BASE, _mock_delivery, _run

URL = "/api/notify/line-watch"
START = datetime(2026, 11, 18, 1, tzinfo=UTC)
LISTED = {"005930.KS": "삼성전자", "000660.KS": "SK하이닉스", "069500.KS": "KODEX 200"}
# ticker -> (the signal its bars set off, the title's start)
EXPECTED = {
    "GC=F": ("break_up", "🔺 상향 이탈 · 참고 | 금 선물(GC=F) 4시간봉 — "),
    "005930.KS": ("touch_support", "🟢 지지 · 참고 | 삼성전자(005930.KS) 4시간봉 — "),
    "069500.KS": ("touch_resistance", "🔵 저항 · 참고 | KODEX 200(069500.KS) 4시간봉 — "),
    "ZQXJ": ("break_down", "🔻 하향 이탈 · 참고 | ZQXJ 4시간봉 — "),               # listed nowhere
    "NQ=F": ("touch_resistance", "🔵 저항 · 참고 | 나스닥100 선물(NQ=F) 4시간봉 — "),   # watched on its own (#1284)
    "000660.KS": ("break_down", "🔻 하향 이탈 · 참고 | SK하이닉스(000660.KS) 30분봉 — "),   # held (#1429: its own frames)
}
HELD = "000660.KS"
FRAMES = {**dict.fromkeys(EXPECTED, "240m"), HELD: "30m"}      # the frame each one's signal comes from


class _Feed:
    """Two 4-hour bars a ticker; the first has just ended and carries the signal it sets off. The holding's closed
    bars (#1429) are the KRX sessions of Nov 17-18 at the source intervals in ``held``, none at the others."""

    clock = START + timedelta(hours=4, minutes=1)
    held = ("30m",)

    def __init__(self):
        self.asked = set()             # checked after the pass (_asked): a pass swallows what a read raises

    async def candles(self, ticker, interval, count):
        self.asked.add((ticker, interval))
        if ticker == HELD:
            step = timedelta(minutes=int(interval.removesuffix("m")))
            opens = [datetime(2026, 11, day, tzinfo=UTC) for day in (17, 18)] if interval in self.held else []   # 09:00 KST
            bars = [{"open": 100.0, "high": 102.0, "low": 99.0, "close": 101.0, "volume": 1.0,
                     "at": (opened + i * step).isoformat()}
                    for opened in opens for i in range(-(-timedelta(hours=6, minutes=30) // step))]
            return {"bars": bars, "source": "yahoo", "fetched_at": self.clock.isoformat()}
        bar = {"open": 100.0, "high": 102.0, "low": 99.0, "close": 101.0, "volume": 1.0, "rule": EXPECTED[ticker][0]}
        return {"bars": [{**bar, "at": (START + timedelta(hours=h)).isoformat()} for h in (0, 4)],
                "fetched_at": self.clock.isoformat()}


def _detect(bars, tf, now=None, *, confirmed=False, approach=False):
    bar = bars[-1] if confirmed else bars[-2]              # confirmed: the holding's, its last bar is the closed one
    rule = EXPECTED[HELD][0] if confirmed else bar["rule"]
    return [{"event": rule.split("_")[0], "rule": rule, "role": "channel_break", "line": "하락 채널 상단",
             "line_id": f"line-{rule}", "at": bar["at"], "price": 101.0, "line_price": 100.0}]


async def _held():
    return [HELD]


@pytest.fixture
def desk(db_url, monkeypatch):
    """The real app's watch (its own name lookup) sending to a Telegram in memory."""
    monkeypatch.setattr(line_signals, "detect", _detect)
    feed = _Feed()
    with _mock_delivery(db_url, feed) as (open_app, requests):
        app = open_app()
        watch = app.state.line_watch
        watch.holdings_source = _held
        Auth(watch.engine, timedelta(hours=1), timedelta(hours=1)).create_user("fixture-owner", "fixture-password")
        app.state.notify_store.set_prefs("telegram", True, {"line_signal": True, "tone_neutral": True})
        with watch.engine.begin() as conn:
            conn.execute(insert(instruments), [
                {"symbol": t.split(".")[0], "yahoo": t, "name": name, "name_key": name.replace(" ", "").lower(),
                 "market": "KOSPI", "security_type": "ETF" if t == "069500.KS" else "STOCK", "updated_at": now()}
                for t, name in LISTED.items()])
        watch.save({"enabled": True, "tickers": ["GC=F", "005930.KS", "069500.KS", "ZQXJ"], "timeframes": ["240m"]})
        client = TestClient(app, base_url="https://testserver")
        login = client.post("/api/auth/login", json={"username": "fixture-owner", "password": "fixture-password"})
        assert login.status_code == 204
        try:
            yield watch, feed, requests, client
        finally:
            client.close()
            watch.engine.dispose()


def _asked(*common):
    """What a pass reads: the common 4-hour frame of each, and the holding's own source frames - never daily bars."""
    return {(ticker, "240m") for ticker in common} | {
        (HELD, line_watch_bars.source_request(tf)[0]) for tf in line_signals.HELD_TIMEFRAMES}


def _sent(requests):
    """{ticker its chart link opens: (title, body lines)} of the Telegram messages."""
    out = {}
    for request in requests:
        title, *body, link = json.loads(request.content)["text"].splitlines()
        query = parse_qs(link.removeprefix(f"{CHART_BASE}/#/charts?"))
        assert query["iv"] == [FRAMES[query["t"][0]]] and body[-1] == line_signals.NO_ADVICE
        out[query["t"][0]] = (title, body)
    return out


def test_registered_and_auto_watched_tickers_are_named_alike(desk):
    watch, feed, requests, client = desk
    assert _run(watch, feed) == len(EXPECTED)
    assert feed.asked == _asked(*(EXPECTED.keys() - {HELD}))
    sent = _sent(requests)
    assert set(sent) == set(EXPECTED) and len(requests) == len(EXPECTED)
    for ticker, (_rule, start) in EXPECTED.items():
        assert sent[ticker][0].startswith(start)

    recent = client.get(URL).json()["recent"]
    assert {r["ticker"]: r["text"] for r in recent} == {t: "\n".join([title, *body]) for t, (title, body) in sent.items()}

    # a name that changed since is not another signal: the gates go by the ticker
    watch._due.clear()
    watch.name_of = lambda ticker: "바뀐 이름"
    assert _run(watch, feed) == 0 and len(requests) == len(EXPECTED)


def test_a_holding_is_named_on_each_of_its_own_frames(desk):
    """#1429 a holding the setting does not list goes out from 15 minutes to 4 hours, named as any ticker (#1428)."""
    watch, feed, requests, client = desk
    watch.save({"tickers": ["ZQXJ"]})
    feed.held = ("15m", "30m", "60m")                                     # 2 and 4 hours fold the 60m bars
    assert _run(watch, feed) == 2 + len(line_signals.HELD_TIMEFRAMES)     # ZQXJ, NQ=F, then the holding's
    assert feed.asked == _asked("ZQXJ", "NQ=F")
    titles = [json.loads(request.content)["text"].splitlines()[0] for request in requests]
    held = [title for title in titles if HELD in title]
    assert len(held) == 5
    for title, frame in zip(held, ("15분봉", "30분봉", "1시간봉", "2시간봉", "4시간봉"), strict=True):
        assert title.startswith(f"🔻 하향 이탈 · 참고 | SK하이닉스(000660.KS) {frame} — ")
    recent = [r for r in client.get(URL).json()["recent"] if r["ticker"] == HELD]
    assert {r["timeframe"]: r["text"].split("\n")[0] for r in recent} == dict(
        zip(line_signals.HELD_TIMEFRAMES, held, strict=True))

    watch._due.clear()
    assert _run(watch, feed) == 0                                         # the same bars again: nothing more


def test_a_failed_name_lookup_still_records_and_sends(desk, caplog):
    watch, feed, requests, client = desk

    def broken(ticker):
        raise RuntimeError("lookup down: secret detail")

    watch.name_of = broken
    with caplog.at_level(logging.INFO, logger="desk.line_signals"):
        assert _run(watch, feed) == len(EXPECTED)
    sent = _sent(requests)
    assert sent["005930.KS"][0].startswith("🟢 지지 · 참고 | 005930.KS 4시간봉 — ")
    assert sent["069500.KS"][0].startswith("🔵 저항 · 참고 | 069500.KS 4시간봉 — ")
    assert sent[HELD][0].startswith("🔻 하향 이탈 · 참고 | 000660.KS 30분봉 — ")
    assert sent["GC=F"][0].startswith(EXPECTED["GC=F"][1])                 # a market's name needs no lookup
    assert len(client.get(URL).json()["recent"]) == len(EXPECTED)
    assert "name lookup failed: RuntimeError" in caplog.text and "secret detail" not in caplog.text


@pytest.mark.parametrize(("ticker", "name", "shown"), [
    ("005930.KS", "삼성전자", "삼성전자(005930.KS)"),
    ("005930.KS", None, "005930.KS"),
    ("005930.KS", " \n ", "005930.KS"),
    ("SOXL", "soxl", "SOXL"),                                              # its name is the ticker: said once
    ("SOXL", "반도체\n3배  ETF", "반도체 3배 ETF(SOXL)"),                    # the title stays one line
])
def test_label(ticker, name, shown):
    assert line_signals.label(ticker, name) == shown


def test_the_longest_name_leaves_the_kept_text_whole():
    """The kept text is cut at 600 characters: a 200-character listing name must not push the body out of it."""
    stamp = "2026-11-18T01:00:00.123456+00:00"
    rates = {"channel": {"upper": {"n": 12345, "bounce_rate": 0.352, "break_rate": 0.57, "baseline_bounce_rate": 0.36,
                                   "horizon_bars": 12}}}
    for rule, role, line in (("touch_resistance", "channel_upper", "하락 채널 상단"),
                             ("long_resistance", "long_resistance", "12월 31일부터의 장기 하락 저항선")):
        for tf in line_signals.TIMEFRAMES:
            sig = {"event": rule.split("_")[0], "rule": rule, "role": role, "line": line, "price": 1234567.0,
                   "line_price": 1234567.0, "closed_at": stamp, "fetched_at": stamp, "source": "yahoo", "lag_minutes": 20}
            title, body = line_signals.text(sig, "005930.KS", tf, rates, "가" * 200)
            assert "…(005930.KS)" in title and len(f"{title}\n{body}") <= 600
