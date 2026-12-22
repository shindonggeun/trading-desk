"""#1428 a line alert's title names its ticker: "금 선물(GC=F) 4시간봉", or the ticker alone when no name is known."""

import json
import logging
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert

from desk import line_signals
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
    "000660.KS": ("break_down", "🔻 하향 이탈 · 참고 | SK하이닉스(000660.KS) 4시간봉 — "),   # held
}


class _Feed:
    """Two 4-hour bars a ticker; the first has just ended and carries the signal it sets off."""

    clock = START + timedelta(hours=4, minutes=1)

    async def candles(self, ticker, interval, count):
        assert interval == "240m"
        bar = {"open": 100.0, "high": 102.0, "low": 99.0, "close": 101.0, "volume": 1.0, "rule": EXPECTED[ticker][0]}
        return {"bars": [{**bar, "at": (START + timedelta(hours=h)).isoformat()} for h in (0, 4)],
                "fetched_at": self.clock.isoformat()}


def _detect(bars, tf, now=None, *, confirmed=False):
    rule = bars[-2]["rule"]
    return [{"event": rule.split("_")[0], "rule": rule, "role": "channel_break", "line": "하락 채널 상단",
             "line_id": f"line-{rule}", "at": bars[-2]["at"], "price": 101.0, "line_price": 100.0}]


async def _held():
    return ["000660.KS"]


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


def _sent(requests):
    """{ticker its chart link opens: (title, body lines)} of the Telegram messages."""
    out = {}
    for request in requests:
        title, *body, link = json.loads(request.content)["text"].splitlines()
        query = parse_qs(link.removeprefix(f"{CHART_BASE}/#/charts?"))
        assert query["iv"] == ["240m"] and body[-1] == line_signals.NO_ADVICE
        out[query["t"][0]] = (title, body)
    return out


def test_registered_and_auto_watched_tickers_are_named_alike(desk):
    watch, feed, requests, client = desk
    assert _run(watch, feed) == len(EXPECTED)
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
