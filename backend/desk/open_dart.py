"""Company disclosure list from Open DART's 공시검색 API (#934).

Open DART (https://opendart.fss.or.kr) serves the Financial Supervisory Service's disclosure index with an issued
key (``OPEN_DART_API_KEY``). The 공시검색 data is published under 공공누리 제1유형 (attribution); the desk shows the
report name, receipt number, receipt date and a link to the DART viewer, credited to 금융감독원 전자공시시스템, and
nothing else (no filer name, no document text). Without a key the source stays ``not_configured``.

The key goes only into the request's query string: it is never logged, cached or returned, and a failure keeps only
the desk's own reason. Open DART answers HTTP 200 with its own ``status`` code; those codes are mapped here.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from . import dart_rss, net
from .single_flight import Flights
from .ttl_cache import TTLCache

LIST_URL = "https://opendart.fss.or.kr/api/list.json"
KEY_ENV = "OPEN_DART_API_KEY"
KST = ZoneInfo("Asia/Seoul")
WINDOW_DAYS = 30            # one request covers the longest /api/stock-social window
PAGE_COUNT = 100            # Open DART's maximum per page; a longer list is reported as partial
MAX_BYTES = 256 * 1024
TIMEOUT_SEC = 4
CACHE_SEC = 600
ERROR_CACHE_SEC = 60
TITLE_MAX = 120
_RECEIPT = re.compile(r"[0-9]{14}")
_DAY = re.compile(r"[0-9]{8}")
# https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS001&apiId=2019001 메시지 설명
_STATUS_REASONS = {
    "010": "key_rejected", "011": "key_rejected", "901": "key_rejected",
    "012": "access_denied", "020": "rate_limited", "800": "source_maintenance",
}
_HTTP_REASONS = {403: "access_denied", 404: "not_found", 429: "rate_limited"}
_KEY_IN_URL = re.compile(r"(crtfc_key=)[^&\s\"']+")


class _RedactKey(logging.Filter):
    """httpx logs every request URL at INFO; Open DART only takes its key in the query string."""

    def filter(self, record: logging.LogRecord) -> bool:
        def clean(value):
            if isinstance(value, httpx.URL):
                value = str(value)
            return _KEY_IN_URL.sub(r"\1***", value) if isinstance(value, str) else value

        if isinstance(record.args, tuple):
            record.args = tuple(clean(arg) for arg in record.args)
        record.msg = clean(record.msg)
        return True


_REDACT = _RedactKey()
if not any(isinstance(f, _RedactKey) for f in logging.getLogger("httpx").filters):
    logging.getLogger("httpx").addFilter(_REDACT)


@dataclass(frozen=True)
class Filing:
    receipt: str
    filed_on: date
    report: str


@dataclass(frozen=True)
class Listing:
    filings: tuple[Filing, ...] = ()
    checked_at: datetime | None = None
    reason: str | None = None
    truncated: bool = False


def configured() -> bool:
    return bool(os.getenv(KEY_ENV, "").strip())


def _report(value: object) -> str:
    if not isinstance(value, str):
        return ""
    safe = "".join(" " if unicodedata.category(c) in {"Cc", "Cf", "Cs"} else c for c in value[:500])
    return " ".join(safe.split())[:TITLE_MAX]


def parse(payload: object, company: dart_rss.Company) -> tuple[tuple[Filing, ...], bool]:
    """``(filings, truncated)`` from a 000 answer, ``((), False)`` from 013 (nothing filed); anything else raises."""
    if not isinstance(payload, dict) or not isinstance(payload.get("status"), str):
        raise ValueError("Open DART answer has no status")  # noqa: TRY004 - a malformed answer is a source error
    status = payload["status"]
    if status == "013":
        return (), False
    if status != "000":
        raise OpenDartStatus(status)
    rows = payload.get("list")
    if not isinstance(rows, list) or len(rows) > PAGE_COUNT:
        raise ValueError("Open DART list is missing or too long")
    filings: dict[str, Filing] = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("corp_code") != company.code:
            raise ValueError("Open DART row does not belong to the requested company")
        receipt, day, report = row.get("rcept_no"), row.get("rcept_dt"), _report(row.get("report_nm"))
        if not (isinstance(receipt, str) and _RECEIPT.fullmatch(receipt)
                and isinstance(day, str) and _DAY.fullmatch(day) and report):
            raise ValueError("Open DART row is incomplete")
        filed_on = datetime.strptime(day, "%Y%m%d").date()
        if receipt[:8] != day:
            raise ValueError("Open DART receipt number and date disagree")
        filings.setdefault(receipt, Filing(receipt, filed_on, report))
    total_page = payload.get("total_page")
    truncated = type(total_page) is int and total_page > 1
    return tuple(filings.values()), truncated


class OpenDartStatus(ValueError):
    def __init__(self, status: str) -> None:
        super().__init__(f"Open DART status {status}")
        self.reason = _STATUS_REASONS.get(status, "source_error")


class OpenDart:
    def __init__(self, client: httpx.AsyncClient | None = None, clock=time.monotonic) -> None:
        self._client = client
        self._cache = TTLCache[tuple[str, str], Listing](len(dart_rss.COMPANIES) * 2, CACHE_SEC, clock)
        self._flights = Flights()

    async def read(self, ticker: str, now: datetime) -> Listing:
        company = dart_rss.COMPANIES.get(ticker)
        if company is None:
            return Listing(reason="unsupported_symbol")
        key = os.getenv(KEY_ENV, "").strip()
        if not key:
            return Listing(reason="not_configured")
        today = now.astimezone(KST).date()
        cache_key = (company.code, today.isoformat())
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached
        return await self._flights.run(cache_key, lambda: self._refresh(company, key, today, now))

    async def _refresh(self, company: dart_rss.Company, key: str, today: date, now: datetime) -> Listing:
        client = self._client or net.async_client(timeout=TIMEOUT_SEC)
        params = {"crtfc_key": key, "corp_code": company.code, "page_no": "1", "page_count": str(PAGE_COUNT),
                  "bgn_de": (today - timedelta(days=WINDOW_DAYS)).strftime("%Y%m%d"),
                  "end_de": today.strftime("%Y%m%d")}
        try:
            async with asyncio.timeout(TIMEOUT_SEC), client.stream(
                "GET", LIST_URL, params=params, follow_redirects=False,
                headers={"Accept": "application/json", "Accept-Encoding": "identity"},
            ) as response:
                response.raise_for_status()
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise ValueError("Open DART did not use identity encoding")
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=16_384):
                    if len(body) + len(chunk) > MAX_BYTES:
                        raise ValueError("Open DART answer exceeds its size limit")
                    body.extend(chunk)
                filings, truncated = parse(json.loads(body.decode("utf-8-sig")), company)
                listing = Listing(filings, checked_at=now.astimezone(UTC), truncated=truncated)
        except OpenDartStatus as exc:
            listing = Listing(reason=exc.reason)
        except httpx.HTTPStatusError as exc:
            listing = Listing(reason=_HTTP_REASONS.get(exc.response.status_code, "source_error"))
        except (TimeoutError, httpx.TimeoutException):
            listing = Listing(reason="source_timeout")
        except (httpx.HTTPError, ValueError, UnicodeError, RecursionError, OverflowError):
            listing = Listing(reason="source_error")
        finally:
            if self._client is None:
                await client.aclose()
        self._cache.put((company.code, today.isoformat()), listing,
                        ttl=ERROR_CACHE_SEC if listing.reason else CACHE_SEC)
        return listing


API = OpenDart()
