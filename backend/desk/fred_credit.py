"""#903 미국 신용 스프레드: FRED BAA10Y(Moody's Baa 회사채 수익률 − 10년 만기 국채 수익률, 일별).

- 원천은 키가 필요 없는 FRED 공개 CSV(``fredgraph.csv?id=BAA10Y``)다. ``FRED_API_KEY`` 는 쓰지 않는다.
- 값은 % 로 오고 장세 근거는 bp(×100)로 낸다. 빈칸 · ``.`` 은 FRED 의 결측 표기라 건너뛴다.
- 판정에는 미국 개장일의 관측만 쓴다. 채권 시장만 연 날(콜럼버스 데이 등)의 행은 NYSE 달력에 없으므로 버린다.
- CSV 에는 공표 시각이 없다. 관측 시각은 그 거래일의 보수적 정규 마감(16:00 ET), 수집 시각은 데스크가 실제로
  내려받은 시각이다. 마감 전 행(미래 관측)은 쓰지 않는다.
- 방향: 최근 값과 5개 앞선 개장일 관측의 차이. 10bp 이상 축소는 개선(positive), 10bp 이상 확대는 악화(negative).
- 한 시간 동안 같은 내려받기를 쓰고(single flight), 실패 뒤 5분은 다시 부르지 않는다. 실패해도 마지막 성공
  자료가 있으면 그 관측을 그대로 낸다 — 오래되면 장세 서비스가 기준일로 ``stale`` 을 붙인다.
"""

from __future__ import annotations

import csv
import io
import logging
import math
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta

import httpx

from . import market_calendar
from .market_outlook import Observation
from .market_outlook_observations import Direction
from .single_flight import Flights

log = logging.getLogger(__name__)

SERIES = "BAA10Y"
URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"
SOURCE = "FRED BAA10Y (Moody's Baa − 10Y Treasury)"
LOOKBACK_DAYS = 45
CHANGE_SESSIONS = 5
THRESHOLD_BPS = 10.0
TTL = timedelta(hours=1)
RETRY_AFTER = timedelta(minutes=5)
FETCH_TIMEOUT = 15.0

Fetch = Callable[[date], Awaitable[str]]


def parse_csv(text: str) -> list[tuple[date, float | None]]:
    """FRED 그래프 CSV(``observation_date,BAA10Y`` 또는 예전 ``DATE,BAA10Y``)의 행. 머리글이 다르면 ValueError."""
    rows = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
    if not rows or len(rows[0]) < 2 or rows[0][1].strip() != SERIES:
        raise ValueError("unexpected FRED CSV header")
    out = []
    for row in rows[1:]:
        if not row or not row[0].strip():
            continue
        day = date.fromisoformat(row[0].strip())
        raw = row[1].strip() if len(row) > 1 else ""
        value = None
        if raw not in ("", "."):
            number = float(raw)
            value = number if math.isfinite(number) else None
        out.append((day, value))
    return out


def observation(rows: list[tuple[date, float | None]], fetched_at: datetime) -> Observation | None:
    """수집 시각까지 마감한 미국 개장일 관측 가운데 가장 최근 값과 5개 앞 관측 대비 방향."""
    usable = sorted(
        (day, value) for day, value in rows
        if value is not None and market_calendar.is_open("us", day)
        and market_calendar.session_close("us", day, early_close=False) <= fetched_at
    )
    if not usable:
        return None
    day, percent = usable[-1]
    bps = round(percent * 100, 1)
    details = {"percent": percent}
    direction: Direction = "neutral"
    if len(usable) > CHANGE_SESSIONS:
        change = round((percent - usable[-1 - CHANGE_SESSIONS][1]) * 100, 1)
        details["change5_bps"] = change
        if change <= -THRESHOLD_BPS:
            direction = "positive"
        elif change >= THRESHOLD_BPS:
            direction = "negative"
    observed = market_calendar.session_close("us", day, early_close=False).astimezone(UTC)
    return Observation(bps, SOURCE, observed, direction, fetched_at, details)


async def fetch_csv(start: date) -> str:
    async with httpx.AsyncClient(timeout=FETCH_TIMEOUT, follow_redirects=True,
                                 headers={"User-Agent": "trading-desk"}) as client:
        response = await client.get(URL, params={"id": SERIES, "cosd": start.isoformat()})
        response.raise_for_status()
        return response.text


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Baa10y:
    """``MarketOutlook(credit=...)`` 자리에 들어가는 어댑터. 호출하면 최신 관측(없으면 None)을 돌려준다."""

    def __init__(self, fetch: Fetch = fetch_csv, clock: Callable[[], datetime] = _utcnow) -> None:
        self._fetch = fetch
        self._clock = clock
        self._flights = Flights()
        self._rows: list[tuple[date, float | None]] | None = None
        self._fetched_at: datetime | None = None
        self._failed_at: datetime | None = None

    async def _refresh(self) -> None:
        started = self._clock()
        try:
            text = await self._fetch((started - timedelta(days=LOOKBACK_DAYS)).date())
            rows = parse_csv(text)
        except (TimeoutError, httpx.HTTPError, ValueError) as exc:
            self._failed_at = started
            log.info("FRED %s refresh failed (%s)", SERIES, type(exc).__name__)
            raise
        self._rows, self._fetched_at, self._failed_at = rows, self._clock(), None

    async def __call__(self) -> Observation | None:
        now = self._clock()
        fresh = self._fetched_at is not None and now - self._fetched_at < TTL
        backing_off = self._failed_at is not None and now - self._failed_at < RETRY_AFTER
        if not fresh and not backing_off:
            try:
                await self._flights.run("refresh", self._refresh)
            except Exception:
                if self._rows is None:
                    raise
        elif self._rows is None:
            raise RuntimeError("FRED refresh backing off")
        return observation(self._rows, self._fetched_at)
