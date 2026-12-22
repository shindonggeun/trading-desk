"""#929 regression from a fixed candle feed to a Telegram request in memory."""

import asyncio
import json
import logging
from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient

from desk import line_signals, market_calendar, notify, notify_channels
from desk.api import create_app
from desk.auth import Auth
from desk.runner import make_fake_runner
from desk.settings import Settings
from tests.test_channels import HOURLY

FIRST_TOUCH, SUPPORT_TOUCH, NEXT_TOUCH = 60, 72, 84
CHART_BASE = "https://desk.test"
CHAT = "fixture-chat"


def _equity_sessions(first, days, open_at, zone):
    for i in range(days):
        day = first + timedelta(days=i)
        if day.weekday() < 5:
            yield datetime.combine(day, open_at, zone).astimezone(UTC)


@pytest.fixture(autouse=True)
def _only_the_rules(monkeypatch):
    # #1284 NQ=F and #1429 the holdings (the mock broker's) watched on their own: test_line_signals ·
    # test_line_watch_holdings
    monkeypatch.setattr(line_signals, "auto_tickers", lambda cfg: [])
    monkeypatch.setattr(line_signals, "HELD_TIMEFRAMES", ())


def _windows(ticker):
    """Fixed session fixtures independent of the watcher calendar and clock."""
    if ticker == "NQ=F":
        start = datetime(2026, 11, 17, 3, tzinfo=UTC)
        step = timedelta(minutes=10)
        return [(start + i * step, start + (i + 1) * step) for i in range(NEXT_TOUCH + 2)]
    if ticker == "SOXL":
        opens = _equity_sessions(date(2026, 10, 19), 30, time(9, 30), market_calendar.ET)
        offsets = [(0, 120), (120, 240), (240, 360), (360, 390)]
    else:
        opens = _equity_sessions(date(2026, 11, 16), 3, time(9), market_calendar.KST)
        offsets = [(minute, minute + 10) for minute in range(0, 390, 10)]
    return [(start + timedelta(minutes=lo), start + timedelta(minutes=hi))
            for start in opens for lo, hi in offsets][:NEXT_TOUCH + 2]


class _FixedFeed:
    def __init__(self, ticker, interval, minutes):
        self.ticker, self.interval = ticker, interval
        self.windows = _windows(ticker)
        self.step = timedelta(minutes=minutes)
        self.index = FIRST_TOUCH
        self.clock = self.windows[self.index][1]
        self.fetch_age = timedelta()
        self.missing_member = False
        self.calls = []

    def move(self, index, lag):
        self.index = index
        self.clock = self.windows[index][1] + timedelta(minutes=lag, seconds=25)

    def _rows(self):
        # A full aggregate uses two consecutive source rows. The truncated US
        # session-close bucket has one. Preserve the fixed wave's aggregate OHLC.
        for candle, (start, end) in zip(HOURLY[:self.index + 2], self.windows[:self.index + 2], strict=True):
            middle = start + self.step
            if middle >= end:
                yield {**candle, "at": start.isoformat()}
                continue
            c = (candle["open"] + candle["close"]) / 2
            volume = candle["volume"] / 2
            yield {**candle, "at": start.isoformat(), "close": c, "volume": volume}
            if self.missing_member and start == self.windows[self.index][0]:
                continue
            yield {"at": middle.isoformat(), "open": c, "high": max(c, candle["close"]),
                   "low": min(c, candle["close"]), "close": candle["close"], "volume": volume}

    async def candles(self, ticker, interval, count):
        self.calls.append((ticker, interval, count))
        assert (ticker, interval) == (self.ticker, self.interval)
        return {"bars": list(self._rows()), "source": "yahoo",
                "fetched_at": (self.clock - self.fetch_age).isoformat()}


def _run(watch, prices):
    sent = asyncio.run(line_signals.run_pass(watch, prices, None))
    notify.drain()
    return sent


@contextmanager
def _mock_delivery(db_url, feed, *, status=200):
    requests = []

    def receive(request):
        requests.append(request)
        return httpx.Response(status, json={"ok": status == 200})

    settings = Settings(database_url=db_url, fake_runs=True, fake_delay=0,
                        public_url="", telegram_bot_token="", telegram_chat_id="")
    with httpx.Client(transport=httpx.MockTransport(receive)) as client:
        telegram = notify_channels.Telegram("fixture-token", CHAT, CHART_BASE, client)

        def open_app():
            # Use the real owner-aware dispatcher without starting the app lifespan.
            app = create_app(settings, runner=make_fake_runner(0), protect_run_reads=False)
            watch = app.state.line_watch
            watch.clock = lambda: feed.clock
            notify.install([telegram], app.state.notify_store)
            return app

        try:
            yield open_app, requests
        finally:
            notify.install([], None)


@pytest.mark.parametrize("old_rule_mode", [False, True], ids=["common-60m", "symbol-10m"])
def test_rule_change_during_fetch_cannot_send_a_stale_support_signal(db_url, monkeypatch, old_rule_mode):
    feed = _FixedFeed("NQ=F", "5m", 5)
    feed.move(SUPPORT_TOUCH, 10)
    ticker = feed.ticker
    rule = {"ticker": ticker, "timeframes": ["10m"], "side": "resistance", "enabled": True}

    def detect(bars, tf, now=None, *, confirmed=False, approach=False):
        resistance = feed.index == NEXT_TOUCH
        return [{"event": "touch", "rule": "touch_resistance" if resistance else "touch_support",
                 "role": "channel_upper" if resistance else "channel_lower", "line": "합성 채널",
                 "line_id": "fixture", "at": bars[-1]["at"], "price": 101.0, "line_price": 100.0}]

    monkeypatch.setattr(line_signals, "detect", detect)
    with _mock_delivery(db_url, feed) as (open_app, requests):
        app = open_app()
        watch, channels = app.state.line_watch, app.state.notify_store
        try:
            Auth(watch.engine, timedelta(hours=1), timedelta(hours=1)).create_user("fixture-owner", "fixture-password")
            channels.set_prefs("telegram", True, {"line_signal": True, "tone_neutral": True})
            old_rules = [{**rule, "side": "both"}] if old_rule_mode else None
            watch.save({"enabled": True, "tickers": [ticker], "timeframes": ["60m"], "rules": old_rules})
            # The API and analyst can use distinct watcher instances over the same persisted row.
            editor = line_signals.LineWatch(watch.engine)

            class SwitchingFeed:
                async def candles(self, symbol, interval, count):
                    editor.save({"rules": [rule]})
                    if interval == "60m":
                        stamp = feed.clock - timedelta(minutes=70)
                        return {"bars": [{**HOURLY[0], "at": stamp.isoformat()}], "fetched_at": feed.clock.isoformat()}
                    return await feed.candles(symbol, interval, count)

            assert _run(watch, SwitchingFeed()) == 0
            assert not requests and watch.recent() == []
            assert watch.settings()["timeframes"] == ["60m"]  # retained for an explicit return to common mode
            assert _run(watch, feed) == 0  # the new rule rejects the same support candidate

            feed.move(NEXT_TOUCH, 10)
            assert _run(watch, feed) == 1
            assert len(requests) == 1
            assert [(s["timeframe"], s["rule"]) for s in watch.recent()] == [("10m", "touch_resistance")]
        finally:
            watch.engine.dispose()


@pytest.mark.parametrize(("ticker", "titled", "frame", "source_tf", "source_minutes", "count", "lag", "label"), [
    ("NQ=F", "나스닥100 선물(NQ=F)", "10m", "5m", 5, 800, 10, "10분봉"),
    ("000660.KS", "000660.KS", "10m", "5m", 5, 800, 20, "10분봉"),
    ("SOXL", "SOXL", "120m", "60m", 60, 820, 15, "2시간봉"),
])
def test_symbol_resistance_reaches_telegram_once_per_event(
    db_url, caplog, ticker, titled, frame, source_tf, source_minutes, count, lag, label,
):
    feed = _FixedFeed(ticker, source_tf, source_minutes)
    with _mock_delivery(db_url, feed) as (open_app, requests):
        app = open_app()
        watch, channels = app.state.line_watch, app.state.notify_store
        try:
            Auth(watch.engine, timedelta(hours=1), timedelta(hours=1)).create_user("fixture-owner", "fixture-password")
            channels.set_prefs("telegram", True, {"line_signal": True, "tone_neutral": True})
            watch.save({"enabled": True, "rules": [
                {"ticker": ticker, "timeframes": [frame], "side": "resistance", "enabled": True},
                {"ticker": "KORU", "timeframes": ["1w"], "enabled": False},
            ]})
            owner = watch.owner_snapshot()
            assert owner is not None
            feed.move(FIRST_TOUCH, lag)
            first_start, first_end = feed.windows[FIRST_TOUCH]

            # Same expected bar, but the cache predates the source delay and
            # the next read lacks its final member. Neither may fall back.
            with caplog.at_level(logging.DEBUG, logger="desk.line_signals"):
                feed.fetch_age = timedelta(seconds=30)
                assert _run(watch, feed) == 0
                feed.fetch_age = timedelta()
                feed.missing_member = True
                feed.clock += timedelta(seconds=line_signals.TICK_SEC)
                assert _run(watch, feed) == 0
            diagnostics = [r.getMessage() for r in caplog.records if r.name == "desk.line_signals"]
            assert [entry.rsplit(": ", 1)[-1] for entry in diagnostics] == ["source_delayed", "bar_missing"]
            assert requests == [] and watch.recent(owner=owner) == []

            feed.missing_member = False
            feed.clock += timedelta(seconds=line_signals.TICK_SEC)
            assert _run(watch, feed) == 1
            first_checked = feed.clock
            first, = watch.recent(owner=owner)
            assert first["at"] == first_start.isoformat() and first["rule"] == "touch_resistance"
            assert len(requests) == 1
            watch.engine.dispose()

            watch = open_app().state.line_watch
            assert watch.owner_snapshot() == owner
            assert _run(watch, feed) == 0  # fresh scheduler, same DB and same event
            assert len(requests) == 1 and watch.recent(owner=owner) == [first]

            feed.move(SUPPORT_TOUCH, lag)
            assert any(s["rule"] == "touch_support"
                       for s in line_signals.detect(HOURLY[:SUPPORT_TOUCH + 1], frame, confirmed=True))
            assert _run(watch, feed) == 0  # real channel-lower touch, resistance-only symbol rule
            assert len(requests) == 1 and watch.recent(owner=owner) == [first]

            feed.move(NEXT_TOUCH, lag)
            next_start, next_end = feed.windows[NEXT_TOUCH]
            assert _run(watch, feed) == 1
            second, persisted_first = watch.recent(owner=owner)
            assert persisted_first == first and second["line_id"] == first["line_id"]
            assert second["at"] == next_start.isoformat() and second["rule"] == first["rule"]
            assert second["trade_date"] != first["trade_date"]
            assert feed.calls == [(ticker, source_tf, count)] * 6

            assert len(requests) == 2
            stamps = ((first_end, first_checked), (next_end, feed.clock))
            for req, saved, (closed, checked) in zip(requests, (first, second), stamps, strict=True):
                assert req.method == "POST" and req.url.path.endswith("/sendMessage")
                payload = json.loads(req.content)
                assert payload["chat_id"] == CHAT and payload["disable_web_page_preview"] is True
                title, *body, link = payload["text"].splitlines()
                assert title.startswith(f"🔵 저항 · 참고 | {titled} {label}")
                assert "닿았어요 → 상승이 막히는지 지켜볼 자리" in title and "넘었어요" not in title
                assert body[0].startswith(f"선 {saved['line_price']:,.0f} · 관측가 {saved['price']:,.0f} (")
                assert f"⚠️ {label}은 짧은 봉이라 신호가 자주 틀릴 수 있어요" in body
                assert f"확정 봉 마감 {closed.isoformat()} · 원천 yahoo · 지연 여유 {lag}분" in body
                assert f"마감 이후 확인 {checked.isoformat()}" in body
                assert body[-1] == "※ 매수 · 매도 추천이 아닙니다"
                prefix = f"{CHART_BASE}/#/charts?"
                assert link.startswith(prefix)
                assert parse_qs(link.removeprefix(prefix)) == {
                    "t": [ticker], "iv": [frame], "signal_tf": [frame], "signal_id": [str(saved["signal_id"])],
                }
                assert saved["text"] == "\n".join([title, *body])[:600]
        finally:
            watch.engine.dispose()


def test_complete_bar_is_recorded_when_the_channel_rejects_delivery(db_url, caplog):
    feed = _FixedFeed("NQ=F", "5m", 5)
    url = "/api/notify/line-watch"
    with _mock_delivery(db_url, feed, status=403) as (open_app, requests):
        app = open_app()
        watch = app.state.line_watch
        client = TestClient(app, base_url="https://testserver")
        try:
            Auth(watch.engine, timedelta(hours=1), timedelta(hours=1)).create_user("fixture-owner", "fixture-password")
            login = client.post("/api/auth/login", json={"username": "fixture-owner", "password": "fixture-password"})
            assert login.status_code == 204
            app.state.notify_store.set_prefs("telegram", True, {"line_signal": True, "tone_neutral": True})
            saved = client.put(url, json={"enabled": True, "rules": [
                {"ticker": "NQ=F", "timeframes": ["10m"], "side": "resistance", "enabled": True},
            ]})
            assert saved.status_code == 200
            assert saved.json()["recent"] == []

            feed.move(FIRST_TOUCH, 10)
            feed.missing_member = True
            assert _run(watch, feed) == 0
            assert client.get(url).json()["recent"] == [] and not requests

            feed.missing_member = False
            feed.clock += timedelta(seconds=line_signals.TICK_SEC)
            assert _run(watch, feed) == 1  # persisted signal count, regardless of the channel outcome
            assert len(requests) == 1
            assert any(record.name == "desk.notify" and record.getMessage().endswith("failed: telegram 403")
                       for record in caplog.records)

            recorded, = client.get(url).json()["recent"]
            start, end = feed.windows[FIRST_TOUCH]
            assert recorded["rule"] == "touch_resistance" and recorded["at"] == start.isoformat()
            assert f"확정 봉 마감 {end.isoformat()} · 원천 yahoo" in recorded["text"]
            exact = client.get(url, params={"signal_id": recorded["signal_id"]})
            assert exact.json()["signal"] == {
                key: recorded[key] for key in ("ticker", "timeframe", "line_price", "at")
            }
        finally:
            client.close()
            watch.engine.dispose()


def test_nq_hourly_touch_before_break_and_confirmed_breakout_after_reopen(db_url):
    class Feed:
        clock = datetime(2026, 11, 17, 22, 10, 19, tzinfo=UTC)
        fetch_age = timedelta()
        calls = 0

        def __init__(self):
            # CME 18:00–17:00 ET in November, with no 22:00 UTC candle.
            previous_opens = [datetime(2026, 11, day, 23, tzinfo=UTC) for day in (12, 15, 16)]
            history = [start + timedelta(hours=i) for start in previous_opens for i in range(23)]
            reopened = datetime(2026, 11, 17, 23, tzinfo=UTC)
            stamps = [*history[-(FIRST_TOUCH + 1):], reopened]
            self.rows = [{**candle, "at": stamp.isoformat()}
                         for candle, stamp in zip(HOURLY[:len(stamps)], stamps, strict=True)]
            touch_close = self.rows[-2]["close"]
            self.rows[-1].update(open=touch_close, high=27_080, low=26_500, close=27_050)

        async def candles(self, ticker, interval, count):
            assert (ticker, interval, count) == ("NQ=F", "60m", 500)
            self.calls += 1
            return {"bars": self.rows, "source": "yahoo", "fetched_at": (self.clock - self.fetch_age).isoformat()}

    feed = Feed()
    with _mock_delivery(db_url, feed) as (open_app, requests):
        app = open_app()
        watch, channels = app.state.line_watch, app.state.notify_store
        try:
            Auth(watch.engine, timedelta(hours=1), timedelta(hours=1)).create_user("fixture-owner", "fixture-password")
            channels.set_prefs("telegram", True, {"line_signal": True, "tone_neutral": True})
            watch.save({"enabled": True, "rules": [
                {"ticker": "NQ=F", "timeframes": ["60m"], "side": "resistance", "enabled": True},
            ]})
            owner = watch.owner_snapshot()
            assert owner is not None
            assert _run(watch, feed) == 0 and feed.calls == 0
            feed.clock += timedelta(seconds=1)
            assert _run(watch, feed) == 1
            touch_check = feed.clock

            for at in ("2026-11-17T22:30:00+00:00", "2026-11-17T23:00:00+00:00",
                       "2026-11-18T00:00:00+00:00", "2026-11-18T00:10:19+00:00"):
                feed.clock = datetime.fromisoformat(at)
                assert _run(watch, feed) == 0
            assert len(requests) == feed.calls == 1

            feed.clock += timedelta(seconds=1)
            feed.fetch_age = timedelta(seconds=21)
            assert _run(watch, feed) == 0 and len(requests) == 1 and feed.calls == 2
            feed.fetch_age = timedelta()
            feed.clock += timedelta(seconds=line_signals.TICK_SEC)
            assert _run(watch, feed) == 1 and len(requests) == 2 and feed.calls == 3

            breakout, touch = watch.recent(owner=owner)
            assert (touch["rule"], breakout["rule"]) == ("touch_resistance", "break_up")
            for row, saved, request, checked, verb in zip(
                feed.rows[-2:], (touch, breakout), requests, (touch_check, feed.clock), ("닿았어요", "넘었어요"),
                strict=True,
            ):
                assert saved["at"] == row["at"] and saved["price"] == row["close"]
                closed = datetime.fromisoformat(row["at"]) + timedelta(hours=1)
                title, *body, link = json.loads(request.content)["text"].splitlines()
                assert "| 나스닥100 선물(NQ=F) 1시간봉 — " in title and verb in title
                assert f"관측가 {row['close']:,.0f}" in body[0]
                assert f"확정 봉 마감 {closed.isoformat()} · 원천 yahoo · 지연 여유 10분" in body
                assert f"마감 이후 확인 {checked.isoformat()}" in body
                prefix = f"{CHART_BASE}/#/charts?"
                assert link.startswith(prefix)
                # 60m has a native chart and does not need the synthetic-frame selector.
                assert parse_qs(link.removeprefix(prefix)) == {"t": ["NQ=F"], "iv": ["60m"]}
        finally:
            watch.engine.dispose()
