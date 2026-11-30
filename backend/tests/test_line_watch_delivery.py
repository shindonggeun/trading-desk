"""#929 regression from a fixed candle feed to a Telegram request in memory."""

import asyncio
import json
import logging
from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import parse_qs

import httpx
import pytest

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


@pytest.mark.parametrize(("ticker", "frame", "source_tf", "source_minutes", "count", "lag", "label"), [
    ("NQ=F", "10m", "5m", 5, 800, 10, "10분봉"),
    ("000660.KS", "10m", "5m", 5, 800, 20, "10분봉"),
    ("SOXL", "120m", "60m", 60, 820, 15, "2시간봉"),
])
def test_symbol_resistance_reaches_telegram_once_per_event(
    db_url, caplog, ticker, frame, source_tf, source_minutes, count, lag, label,
):
    feed = _FixedFeed(ticker, source_tf, source_minutes)
    requests = []

    def receive(request):
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    settings = Settings(database_url=db_url, fake_runs=True, fake_delay=0,
                        public_url="", telegram_bot_token="", telegram_chat_id="")
    with httpx.Client(transport=httpx.MockTransport(receive)) as client:
        telegram = notify_channels.Telegram("fixture-token", CHAT, CHART_BASE, client)

        def open_watch():
            # Use the real owner-aware dispatcher without starting the app lifespan.
            app = create_app(settings, runner=make_fake_runner(0), protect_run_reads=False)
            watch = app.state.line_watch
            watch.clock = lambda: feed.clock
            notify.install([telegram], app.state.notify_store)
            return watch, app.state.notify_store

        watch, channels = open_watch()
        try:
            Auth(watch.engine, timedelta(hours=1), timedelta(hours=1)).create_user("fixture-owner", "fixture-password")
            channels.set_prefs(telegram.name, True, {"line_signal": True, "tone_neutral": True})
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

            watch, _ = open_watch()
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
                assert title.startswith(f"🔵 저항 · 참고 | {ticker} {label}")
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
            notify.install([], None)
            watch.engine.dispose()
