"""#903 FRED BAA10Y 신용 스프레드 어댑터. 녹화 픽스처는 2026-12-06 에 내려받은 공개 CSV(키 없음)다."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from desk import fred_credit
from desk.market_outlook import MarketOutlook

FIXTURE = (Path(__file__).parent / "fixtures" / "fred_baa10y_2026-12-06.csv").read_text(encoding="utf-8")
NOW = datetime(2026, 12, 6, 10, tzinfo=UTC)  # 일요일. 마지막 마감은 금요일 12-04, FRED 최신 행은 목요일 12-03.


class Clock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _recorded(calls: list | None = None, text: str = FIXTURE):
    async def fetch(start: date) -> str:
        if calls is not None:
            calls.append(start)
        return text
    return fetch


def _csv(*rows: tuple[str, str]) -> str:
    return "observation_date,BAA10Y\n" + "".join(f"{day},{value}\n" for day, value in rows)


def _credit(response: dict) -> dict:
    return next(row for row in response["regime"]["evidence"] if row["id"] == "credit_spread")


def test_recorded_csv_reports_source_session_and_bps_change():
    rows = fred_credit.parse_csv(FIXTURE)
    assert (date(2026, 11, 26), None) in rows          # 추수감사절 빈칸은 결측
    assert (date(2026, 10, 12), None) in rows          # 콜럼버스 데이: NYSE 는 열었지만 채권 시장은 쉬었다
    obs = fred_credit.observation(rows, NOW)
    assert obs.source == fred_credit.SOURCE and "BAA10Y" in obs.source
    assert obs.value == 152.0                          # 1.52% → bp
    assert obs.observed_at == datetime(2026, 12, 3, 21, tzinfo=UTC)   # 12-03 16:00 ET
    assert obs.fetched_at == NOW
    # 5개 앞 개장일 관측(11-25, 1.63%)보다 11bp 좁아졌다 → 개선
    assert obs.details == {"percent": 1.52, "change5_bps": -11.0}
    assert obs.direction == "positive"


def test_outlook_serves_fred_credit_with_provenance():
    clock = Clock()
    outlook = MarketOutlook(credit=fred_credit.Baa10y(fetch=_recorded(), clock=clock), clock=clock)
    credit = _credit(asyncio.run(outlook.read()))
    assert credit["status"] == "available" and credit["reason"] is None
    assert credit["source"] == fred_credit.SOURCE
    assert credit["observed_at"] == "2026-12-03T21:00:00+00:00"
    assert credit["fetched_at"] == NOW.isoformat(timespec="seconds")
    assert credit["unit"] == "bps" and credit["value"] == 152.0
    assert credit["direction"] == "positive"
    assert credit["details"] == {"percent": 1.52, "change5_bps": -11.0}


def test_old_sample_is_marked_stale_not_used():
    clock = Clock(NOW + timedelta(days=7))      # 같은 자료를 일주일 뒤에 읽으면 공표 지연을 넘었다
    reader = fred_credit.Baa10y(fetch=_recorded(), clock=clock)
    credit = _credit(asyncio.run(MarketOutlook(credit=reader, clock=clock).read()))
    assert credit["status"] == "stale" and credit["reason"] == "publication_lag"


@pytest.mark.parametrize(("last", "direction", "change"), [("1.62", "negative", 12.0), ("1.45", "neutral", -5.0),
                                                           ("1.59", "neutral", 9.0), ("1.40", "positive", -10.0)])
def test_direction_uses_five_session_change_threshold(last, direction, change):
    base = [("2026-11-24", "1.50"), ("2026-11-25", "1.50"), ("2026-11-27", "1.51"), ("2026-11-30", "1.52"),
            ("2026-12-01", "1.52")]
    rows = fred_credit.parse_csv(_csv(*base, ("2026-12-02", last)))
    obs = fred_credit.observation(rows, NOW)
    assert obs.details["change5_bps"] == change
    assert obs.direction == direction


def test_short_history_is_neutral_without_change():
    obs = fred_credit.observation(fred_credit.parse_csv(_csv(("2026-12-02", "1.55"), ("2026-12-03", "."))), NOW)
    assert obs.value == 155.0 and obs.direction == "neutral" and obs.details == {"percent": 1.55}


def test_bond_only_days_and_unfinished_sessions_are_skipped():
    text = _csv(("2026-12-03", "1.52"), ("2026-12-04", "1.70"))
    # 금요일 12-04 장 마감(21:00 UTC) 전에 받은 표본의 12-04 행은 미래 관측이다
    obs = fred_credit.observation(fred_credit.parse_csv(text), datetime(2026, 12, 4, 20, tzinfo=UTC))
    assert obs.observed_at == datetime(2026, 12, 3, 21, tzinfo=UTC)
    # 2027-03-26 성금요일: NYSE 휴장이라 채권 시장 값이 있어도 쓰지 않는다
    holiday = _csv(("2027-03-25", "1.40"), ("2027-03-26", "1.90"))
    obs = fred_credit.observation(fred_credit.parse_csv(holiday), datetime(2027, 3, 29, tzinfo=UTC))
    assert obs.value == 140.0
    assert fred_credit.observation(fred_credit.parse_csv(_csv(("2026-11-26", "1.6"))), NOW) is None


@pytest.mark.parametrize("text", ["DATE,BAMLH0A0HYM2\n2026-12-03,3.1\n", "<html>blocked</html>", ""])
def test_unexpected_payload_is_rejected(text):
    with pytest.raises(ValueError):
        fred_credit.parse_csv(text)


def test_legacy_header_is_accepted():
    assert fred_credit.parse_csv("﻿DATE,BAA10Y\n2026-12-03,1.52\n") == [(date(2026, 12, 3), 1.52)]


def test_one_download_per_hour_and_last_good_sample_survives_failures():
    calls: list[date] = []
    clock = Clock()
    state = {"fail": False}

    async def fetch(start: date) -> str:
        calls.append(start)
        if state["fail"]:
            raise httpx.ConnectError("blocked")
        return FIXTURE

    reader = fred_credit.Baa10y(fetch=fetch, clock=clock)

    async def scenario():
        first, second = await asyncio.gather(reader(), reader())
        assert first == second and len(calls) == 1
        assert calls[0] == date(2026, 10, 22)            # 45일 전부터
        clock.now += timedelta(minutes=30)
        await reader()
        assert len(calls) == 1                           # 한 시간 안에는 다시 받지 않는다
        clock.now += timedelta(minutes=31)
        state["fail"] = True
        kept = await reader()                            # 실패해도 마지막 성공 표본(수집 시각 그대로)
        assert len(calls) == 2 and kept.fetched_at == NOW and kept.value == 152.0
        await reader()
        assert len(calls) == 2                           # 실패 뒤 5분은 쉬었다가
        clock.now += timedelta(minutes=6)
        state["fail"] = False
        fresh = await reader()
        assert len(calls) == 3 and fresh.fetched_at == clock.now

    asyncio.run(scenario())


def test_unreachable_source_without_sample_is_an_error_and_others_still_answer():
    async def blocked(_start: date) -> str:
        raise httpx.HTTPStatusError("403", request=httpx.Request("GET", fred_credit.URL),
                                    response=httpx.Response(403))

    clock = Clock()
    outlook = MarketOutlook(credit=fred_credit.Baa10y(fetch=blocked, clock=clock), clock=clock,
                            views=lambda _today: [])
    response = asyncio.run(outlook.read())
    assert _credit(response)["status"] == "error" and _credit(response)["reason"] == "source_error"
    assert response["sources"]["views"]["status"] == "missing"
    # 쉬는 동안에도 같은 오류로 답한다(원천을 다시 두드리지 않는다)
    assert _credit(asyncio.run(outlook.read()))["status"] == "error"


def test_fetch_requests_the_public_csv_without_a_key(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text=FIXTURE)

    real = httpx.AsyncClient
    monkeypatch.setattr(fred_credit.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    assert asyncio.run(fred_credit.fetch_csv(date(2026, 10, 22))) == FIXTURE
    url = seen[0].url
    assert str(url).startswith(fred_credit.URL)
    assert dict(url.params) == {"id": "BAA10Y", "cosd": "2026-10-22"}
    assert "api_key" not in str(url)
