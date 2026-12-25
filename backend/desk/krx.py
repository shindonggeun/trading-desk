"""KRX OPEN API daily collector (#601): end-of-day index · derivatives · ETF · bond rows into krx_daily.

KRX (openapi.krx.co.kr) publishes the previous business day's closing values only - this is history,
validation and backfill, never a live source. One GET per (service, day):

    GET https://data-dbg.krx.co.kr/svc/apis/{category}/{api_id}.json?basDd=YYYYMMDD   header AUTH_KEY

An answer is HTTP 200 with {"OutBlock_1": [...]} (numbers as strings, possibly with commas), an empty
list on a closed day. A refusal is HTTP 401 with a respMsg that tells a wrong key from a service the key
is not approved for (real calls, #1450; each service needs its own approval, good for one year); the
public clients describe it as HTTP 200 with {"respCode": "401", "respMsg": ...}, so both are read. Over
the daily quota (10,000 calls per key, reset at midnight) the answer is HTTP 429. Data for day D appears
at about 08:00 KST on the next business day; we read it from 08:30 (docs/krx.md).

The key (DESK_KRX_API_KEY) rides only the request header: it is never logged, stored or put in a URL.
KRX's own texts are not kept either (one could echo the key): a refusal is told in our words.
Without a key nothing here runs. KRX's terms allow internal display only (no redistribution).
"""

from __future__ import annotations

import logging
import re
import threading
import time as _time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import and_, delete, insert, select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

from . import market_calendar, net
from .db import krx_daily, krx_days
from .db import now as db_now

log = logging.getLogger(__name__)

KST = ZoneInfo("Asia/Seoul")
BASE_URL = "https://data-dbg.krx.co.kr/svc/apis"
TIMEOUT_SEC = 20.0
READY_AT = time(8, 30)            # D's rows are read from this time on the next KR business day
DAILY_LIMIT = 10_000              # KRX's quota per key per day
DAILY_BUDGET = 9_000              # what this process allows itself, leaving room for a manual run
MIN_GAP_SEC = 0.3                 # between two calls
CATCH_UP_DAYS = 14                # the schedule fills missing days this far back (a server that was down)
EMPTY_AFTER_DAYS = 7              # an open day still empty this long after is taken as having no rows
REFUSED_FOR = timedelta(hours=6)  # a service the key may not use is not asked again for this long
LATER_EVERY = timedelta(hours=3)  # a recent open day that came back empty, or failed, is asked again after this
MAX_ERRORS = 3                    # failed days in a row that end a service's pass
TICK_SEC = 15 * 60
EARLIEST = date(2010, 1, 4)       # the first basDd KRX serves for these services
SHARED_NS = "krx_refused"         # #1450 refusals() for the process that serves the screens (desk.shared_cache)
APPROVAL_NOTICE_DAYS = 30         # the approval's end (DESK_KRX_APPROVAL_UNTIL) is told from this many days before


@dataclass(frozen=True)
class Api:
    category: str
    title: str
    code: tuple[str, ...]          # the fields that name a row within one day
    session_in_name: bool = False  # no MKT_NM: the session is only at the end of ISU_NM (name_session)


# The services the desk reads (docs/krx.md has their fields). The schedule collects all of them; a
# service the key was not approved for answers 401 and is skipped for REFUSED_FOR.
APIS: dict[str, Api] = {
    "kospi_dd_trd": Api("idx", "KOSPI 시리즈 일별시세정보", ("IDX_NM",)),
    "kosdaq_dd_trd": Api("idx", "KOSDAQ 시리즈 일별시세정보", ("IDX_NM",)),
    "krx_dd_trd": Api("idx", "KRX 시리즈 일별시세정보", ("IDX_NM",)),          # #1451 desk.kr_sectors
    "drvprod_dd_trd": Api("idx", "파생상품지수 시세정보", ("IDX_NM",)),
    # MKT_NM (the session, e.g. regular / night) can repeat an ISU_CD within a day
    "fut_bydd_trd": Api("drv", "선물 일별매매정보(주식선물 외)", ("ISU_CD", "MKT_NM")),
    "opt_bydd_trd": Api("drv", "옵션 일별매매정보(주식옵션 외)", ("ISU_CD",), session_in_name=True),
    "eqsfu_stk_bydd_trd": Api("drv", "주식선물(유가) 일별매매정보", ("ISU_CD", "MKT_NM")),   # #1452 desk.stock_futures
    "etf_bydd_trd": Api("etp", "ETF 일별매매정보", ("ISU_CD",)),
    "kts_bydd_trd": Api("bon", "국채전문유통시장 일별매매정보", ("ISU_CD", "MKT_NM")),
}


REGULAR, NIGHT = "정규", "야간"
SESSION_RE = re.compile(rf"\s*\(\s*({REGULAR}|{NIGHT})\s*\)\s*$")


class KrxError(RuntimeError):
    """A call that gave no rows we can keep. The message never holds the key."""


# #1450 KRX's two refusal texts as real calls returned them; only these exact texts name a reason
REFUSAL_TEXTS = {"Unauthorized Key": "key", "Unauthorized API Call": "service"}
REFUSAL_LOG = {"key": "wrong key - check DESK_KRX_API_KEY",
               "service": "service not approved - apply or renew on the portal",
               "unknown": "reason unknown - check the key and the service approval"}
REFUSAL_LABEL = {"key": "키 오류(인증키 확인)", "service": "서비스 미승인(포털에서 이용 신청 · 갱신)",
                 "unknown": "사유 알 수 없음(키 · 이용 신청 확인)"}


class Refused(KrxError):
    """HTTP 401/403, or HTTP 200 with respCode 401. ``reason``: ``key`` (a wrong key), ``service`` (a service
    the key is not approved for) or ``unknown``. The message holds our words, never KRX's."""

    def __init__(self, where: str, reason: str):
        super().__init__(f"{where} ({REFUSAL_LOG[reason]})")
        self.reason = reason


class QuotaExceeded(KrxError):
    """HTTP 429, or this process's DAILY_BUDGET spent: nothing more until midnight KST."""


def num(value: object) -> float | None:
    """KRX's number strings ("1,234.56", "-12", "", "-") as a float; None when there is no number."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            return float(value)
        except OverflowError:          # an integer past the float range
            return None
    text = str(value).strip().replace(",", "")
    if text in ("", "-", "--"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def refusal_reason(res: httpx.Response) -> str:
    """Why KRX refused, from the answer's respMsg; ``unknown`` for any other text or an unreadable body."""
    try:
        body = res.json()
    except (ValueError, RecursionError):      # not JSON, not text, or nested too deep
        return "unknown"
    text = body.get("respMsg") if isinstance(body, dict) else None
    return REFUSAL_TEXTS.get(text.strip(), "unknown") if isinstance(text, str) else "unknown"


def kst_today(at: datetime) -> date:
    return market_calendar.local_today("kr", at)


def approval_date(text: str) -> date | None:
    """DESK_KRX_APPROVAL_UNTIL (YYYY-MM-DD) as a date. None when empty (no notice), and with a warning when it is
    not such a date - without the value, which could be the key pasted into the wrong line."""
    text = text.strip()
    if not text:
        return None
    try:
        day = date.fromisoformat(text)
    except ValueError:
        day = None
    if day is None or day.isoformat() != text:         # fromisoformat also takes 20271222 and 2027-W51-3
        log.warning("DESK_KRX_APPROVAL_UNTIL is not a YYYY-MM-DD date - no notice before the approval ends")
        return None
    return day


def approval_notice(until: date | None, at: datetime) -> dict | None:
    """#1450 the days left of the services' approval, from APPROVAL_NOTICE_DAYS before its last day on: 0 on
    that day (still valid), negative after it. Korea's dates."""
    if until is None:
        return None
    left = (until - kst_today(at)).days
    return {"expires": until.isoformat(), "left_days": left} if left <= APPROVAL_NOTICE_DAYS else None


def read_refusals(value: object, at: datetime) -> dict[str, tuple[datetime, str]]:
    """#1450 KrxDaily.refusals() as another process shared it; whatever is not a service of ours, a reason of
    ours and a time up to now is left out."""
    out = {}
    for api, item in value.items() if isinstance(value, dict) else ():
        if api not in APIS or not isinstance(item, list) or len(item) != 2 or not all(isinstance(x, str) for x in item):
            continue
        try:
            when = datetime.fromisoformat(item[0])
        except ValueError:
            continue
        if when.tzinfo is not None and when <= at and item[1] in REFUSAL_LABEL:
            out[api] = (when, item[1])
    return out


def off_reason(settings) -> str | None:
    """#601 why the daily collector does not run: ``no_key`` (DESK_KRX_API_KEY unset - the desk starts and
    everything else works, nothing is asked), ``fake_runs``, ``feeds_off`` (DESK_MACRO_INTERVAL_SEC 0); None
    when it runs (the previous business day's rows from READY_AT on)."""
    if not settings.krx_api_key:
        return "no_key"
    if settings.fake_runs:
        return "fake_runs"
    if settings.macro_interval_sec <= 0:
        return "feeds_off"
    return None


def stale_reason(settings, key_usable: bool, refusal: str | None) -> str:
    """Why the expected day is not stored. ``key_usable``: Client.enabled; ``refusal``: the reason KRX
    refused the service for lately (Refused), None when it did not."""
    if off := off_reason(settings):
        return off
    if not key_usable or refusal == "key":
        return "key_error"
    return {"service": "not_approved", "unknown": "refused"}.get(refusal, "not_collected")


def ready_at(day: date) -> datetime:
    """When day's rows can be read: READY_AT on the next KR business day."""
    return datetime.combine(market_calendar.next_open("kr", day), READY_AT, KST)


def open_days(first: date, last: date) -> list[date]:
    out, d = [], first
    while d <= last:
        if market_calendar.is_open("kr", d):
            out.append(d)
        d += timedelta(days=1)
    return out


def prev_trading_day(day: date, closed: set[date]) -> date:
    """The KR trading day before ``day``, ``closed`` (the days stored with 0 rows) skipped as well."""
    d = day - timedelta(days=1)
    while not market_calendar.is_open("kr", d) or d in closed:
        d -= timedelta(days=1)
    return d


def expected_day(at: datetime, closed: set[date]) -> date:
    """The newest trading day whose rows KRX has published by ``at``; ``closed``: the days stored with 0 rows."""
    day = prev_trading_day(kst_today(at), closed)
    while ready_at(day) > at:
        day = prev_trading_day(day, closed)
    return day


def consecutive_days(conn: Connection, api: str, today: date, n: int) -> list[date]:
    """The newest of the last n stored days with rows, up to today, that follow each other trading day by
    trading day: a calendar day KRX answered empty for (stored with 0 rows) is a closed day, a trading day
    never stored ends the run."""
    days = list(conn.execute(
        select(krx_days.c.bas_dd).where(and_(krx_days.c.api == api, krx_days.c.rows > 0, krx_days.c.bas_dd <= today))
        .order_by(krx_days.c.bas_dd.desc()).limit(n)).scalars())
    if len(days) < 2:
        return days
    closed = set(conn.execute(select(krx_days.c.bas_dd).where(and_(
        krx_days.c.api == api, krx_days.c.rows == 0, krx_days.c.bas_dd >= days[-1], krx_days.c.bas_dd <= days[0]))).scalars())
    out = days[:1]
    for d in days[1:]:
        if d != prev_trading_day(out[-1], closed):
            break
        out.append(d)
    return out


def name_session(name: object) -> str:
    """The session an option's ISU_NM ends with ("... 550.0 (야간)"): REGULAR, NIGHT, or "" when unmarked."""
    m = SESSION_RE.search(str(name or ""))
    return m.group(1) if m else ""


def row_code(api: str, row: dict) -> str:
    """The row's name within its day; "" when the first code field (the id itself) is missing."""
    parts = [str(row.get(f) or "").strip() for f in APIS[api].code]
    if APIS[api].session_in_name and (session := name_session(row.get("ISU_NM"))):
        parts.append(session)
    return "|".join(parts)[:64] if parts[0] else ""


class Client:
    """One GET per (service, day) with the quota and pacing guards. Thread-safe enough for one loop."""

    def __init__(self, key: str, transport: httpx.BaseTransport | None = None,
                 clock: Callable[[], datetime] = db_now, sleep: Callable[[float], None] = _time.sleep,
                 budget: int = DAILY_BUDGET):
        key = key.strip()
        # a header value must be printable ASCII; anything else would fail inside httpx with an error that
        # quotes a character of the key, so such a key turns the collector off instead
        self._key = key if key.isascii() and key.isprintable() else ""
        if key and not self._key:
            log.warning("DESK_KRX_API_KEY is not printable ASCII - KRX collection off")
        self._transport = transport
        self._clock = clock
        self._sleep = sleep
        self.budget = budget
        self._spent: tuple[date, int] = (date.min, 0)
        self._last = 0.0
        self._quota_day: date | None = None

    @property
    def enabled(self) -> bool:
        return bool(self._key)

    def spent(self) -> int:
        day, n = self._spent
        return n if day == kst_today(self._clock()) else 0

    def fetch(self, api: str, day: date) -> list[dict]:
        """The day's rows ([] on a closed day). Raises Refused / QuotaExceeded / KrxError."""
        if api not in APIS:
            raise KrxError(f"unknown KRX service {api}")
        today = kst_today(self._clock())
        if self._quota_day == today or self.spent() >= self.budget:
            raise QuotaExceeded(f"KRX daily budget spent ({self.budget}); next calls after midnight KST")
        gap = MIN_GAP_SEC - (_time.monotonic() - self._last)
        if gap > 0:
            self._sleep(gap)
        a = APIS[api]
        url = f"{BASE_URL}/{a.category}/{api}.json"
        self._spent = (today, self.spent() + 1)
        self._last = _time.monotonic()
        try:
            with net.client(transport=self._transport, timeout=TIMEOUT_SEC, follow_redirects=False) as client:
                res = client.get(url, params={"basDd": day.strftime("%Y%m%d")},
                                 headers={"AUTH_KEY": self._key, "Accept": "application/json"})
        except Exception as exc:  # noqa: BLE001 - no chaining: the request object carries the header
            raise KrxError(f"KRX {api} {day}: {type(exc).__name__}") from None
        if res.status_code == 429:
            self._quota_day = today
            raise QuotaExceeded(f"KRX {api} {day}: HTTP 429 (daily quota)")
        if res.status_code in (401, 403):
            raise Refused(f"KRX {api} {day}: HTTP {res.status_code}", refusal_reason(res)) from None
        if res.status_code != 200:
            raise KrxError(f"KRX {api} {day}: HTTP {res.status_code}")
        return self._rows(api, day, res)

    def _rows(self, api: str, day: date, res: httpx.Response) -> list[dict]:
        try:
            body = res.json()
        except (ValueError, RecursionError):       # RecursionError: nested past the parser's depth
            raise KrxError(f"KRX {api} {day}: not JSON") from None
        if not isinstance(body, dict):
            raise KrxError(f"KRX {api} {day}: unexpected {type(body).__name__}")
        code = str(body.get("respCode") or "").strip()
        if code:                           # respMsg stays out: server text could echo the key in any form
            if code == "401":
                raise Refused(f"KRX {api} {day}: respCode 401", refusal_reason(res)) from None
            safe = code if code.isalnum() and len(code) <= 8 and code not in self._key else "?"
            raise KrxError(f"KRX {api} {day}: respCode {safe}")
        blocks = [v for k, v in body.items() if k.startswith("OutBlock_") and isinstance(v, list)]
        if len(blocks) != 1 or not all(isinstance(r, dict) for r in blocks[0]):
            raise KrxError(f"KRX {api} {day}: no single OutBlock list")
        rows = blocks[0]
        dates = (day.strftime("%Y%m%d"), day.isoformat())
        has_code = False
        for row in rows:
            if row_code(api, row):
                has_code = True
                if "BAS_DD" in row and row["BAS_DD"] not in dates:
                    raise KrxError(f"KRX {api} {day}: row date does not match the requested day")
        if rows and not has_code:
            raise KrxError(f"KRX {api} {day}: no rows with a code")
        return rows


class KrxDaily:
    """Stores what Client fetches: krx_daily (one row per api · day · code) and krx_days (one per api · day
    asked, the day's row count - 0 for a closed day), so a rerun asks only for the days it lacks."""

    def __init__(self, engine: Engine, client: Client, clock: Callable[[], datetime] = db_now,
                 apis: Sequence[str] = tuple(APIS), *, approval_until: date | None = None):
        self.engine = engine
        self.client = client
        self.clock = clock
        self.apis = tuple(apis)
        self.approval_until = approval_until
        self._approval_told: date | None = None    # the KST day of the last approval warning
        # api -> (when, reason): one dict, as the collector's thread writes it while a request's thread reads
        self._refused: dict[str, tuple[datetime, str]] = {}
        self._later: dict[tuple[str, date], datetime] = {}
        self._running = threading.Lock()   # a pass past the loop's timeout must not overlap the next one

    def done(self, api: str, first: date, last: date, with_rows_only: bool = False) -> set[date]:
        q = select(krx_days.c.bas_dd).where(and_(
            krx_days.c.api == api, krx_days.c.bas_dd >= first, krx_days.c.bas_dd <= last))
        if with_rows_only:
            q = q.where(krx_days.c.rows > 0)
        with self.engine.connect() as conn:
            return set(conn.execute(q).scalars())

    def missing(self, api: str, first: date, last: date, at: datetime, refetch_empty: bool = False) -> list[date]:
        """Open days in [first, last] not stored yet whose rows KRX has published by `at` (refetch_empty:
        also the open days stored with no rows)."""
        have = self.done(api, first, last, with_rows_only=refetch_empty)
        return [d for d in open_days(max(first, EARLIEST), last) if d not in have and ready_at(d) <= at]

    def night_only(self, api: str, first: date, last: date) -> list[date]:
        """#1449 the days stored before the option rows were told apart by session: the first row of each
        ISU_CD (the night one) was kept and the regular one dropped. Such a day has night rows and no code
        ending in REGULAR; a day fetched again since has, so a rerun does not list it."""
        if not APIS[api].session_in_name:
            return []
        of_day = and_(krx_daily.c.api == api, krx_daily.c.bas_dd == krx_days.c.bas_dd)
        with self.engine.connect() as conn:
            days = list(conn.execute(select(krx_days.c.bas_dd).where(and_(
                krx_days.c.api == api, krx_days.c.bas_dd >= first, krx_days.c.bas_dd <= last, krx_days.c.rows > 0,
                ~select(krx_daily.c.id).where(and_(of_day, krx_daily.c.code.like(f"%|{REGULAR}"))).exists(),
            )).order_by(krx_days.c.bas_dd)).scalars())
            out = []
            for d in days:
                payloads = conn.execute(select(krx_daily.c.payload).where(
                    and_(krx_daily.c.api == api, krx_daily.c.bas_dd == d))).scalars()
                if any(name_session(p.get("ISU_NM")) == NIGHT for p in payloads):
                    out.append(d)
        return out

    def store(self, api: str, day: date, rows: Iterable[dict], at: datetime | None = None) -> tuple[int, int]:
        """Replace the day's rows for api; returns (kept, dropped). A row without a code, or repeating one
        already kept, is dropped and logged - APIS names the fields that should make each row unique. An
        option without a session in its name comes twice as well: its second row is kept as "code|2" (which
        of the two is the regular session is not known - desk.futures_oi.options reads the pair)."""
        at = at or self.clock()
        seen: dict[str, dict] = {}
        dropped = 0
        for row in rows:
            code = row_code(api, row)
            if code in seen and APIS[api].session_in_name and not name_session(row.get("ISU_NM")):
                code = f"{code}|2"
            if code and code not in seen:
                seen[code] = row
            else:
                dropped += 1
        if dropped:
            log.warning("krx %s %s: %d row(s) without a code or with a repeated one dropped", api, day, dropped)
        with self.engine.begin() as conn:
            conn.execute(delete(krx_daily).where(and_(krx_daily.c.api == api, krx_daily.c.bas_dd == day)))
            conn.execute(delete(krx_days).where(and_(krx_days.c.api == api, krx_days.c.bas_dd == day)))
            if seen:
                conn.execute(insert(krx_daily), [
                    {"api": api, "bas_dd": day, "code": code, "payload": row, "fetched_at": at}
                    for code, row in seen.items()])
            conn.execute(insert(krx_days).values(api=api, bas_dd=day, rows=len(seen), fetched_at=at))
        return len(seen), dropped

    def collect(self, api: str, days: Iterable[date], at: datetime | None = None,
                max_calls: int | None = None) -> dict:
        """Fetch and store each day in turn. A refusal or the quota stops; a failed day is skipped (asked
        again after LATER_EVERY) and MAX_ERRORS in a row stop; an open day that comes back empty while
        still recent is left for later (KRX may not have published it yet)."""
        at = at or self.clock()
        out = {"api": api, "stored": 0, "rows": 0, "dropped": 0, "empty": 0, "later": 0, "failed": 0,
               "calls": 0, "stopped": None}
        errors = 0
        for day in days:
            if max_calls is not None and out["calls"] >= max_calls:
                out["stopped"] = "max_calls"
                break
            out["calls"] += 1
            try:
                rows = self.client.fetch(api, day)
            except Refused as exc:
                self._refused[api] = (at, exc.reason)
                out["stopped"] = "refused"
                log.warning("%s", exc)
                break
            except QuotaExceeded as exc:
                out["stopped"] = "quota"
                log.warning("%s", exc)
                break
            except KrxError as exc:
                log.warning("%s", exc)
                self._later[(api, day)] = at
                out["failed"] += 1
                errors += 1
                if errors >= MAX_ERRORS:
                    out["stopped"] = "error"
                    break
                continue
            errors = 0
            if not rows and (kst_today(at) - day).days < EMPTY_AFTER_DAYS:
                self._later[(api, day)] = at
                out["later"] += 1
                continue
            try:
                kept, dropped = self.store(api, day, rows, at)
            except IntegrityError:          # the same day stored at the same moment elsewhere (CLI + schedule)
                log.warning("krx %s %s: stored concurrently elsewhere", api, day)
                continue
            out["stored"] += 1
            out["rows"] += kept
            out["dropped"] += dropped
            out["empty"] += kept == 0
        return out

    def run(self, at: datetime | None = None) -> list[dict]:
        """The schedule's pass: every service's missing days of the last CATCH_UP_DAYS, once published."""
        at = at or self.clock()
        if not self.client.enabled or not self._running.acquire(blocking=False):
            return []
        try:
            self._tell_approval(at)
            return self._run(at)
        finally:
            self._running.release()

    def _tell_approval(self, at: datetime) -> None:
        """#1450 one warning per Korean day while the approval nears its end or is over (approval_notice)."""
        notice, today = approval_notice(self.approval_until, at), kst_today(at)
        if notice is None or self._approval_told == today:
            return
        self._approval_told = today
        left = notice["left_days"]
        when = (f"ends in {left} day(s)" if left > 0 else "ends today" if left == 0
                else f"ended {-left} day(s) ago")
        log.warning("KRX service approval %s (%s) - renew each service on the portal, then update "
                    "DESK_KRX_APPROVAL_UNTIL", when, notice["expires"])

    def _run(self, at: datetime) -> list[dict]:
        last = kst_today(at) - timedelta(days=1)
        first = last - timedelta(days=CATCH_UP_DAYS)
        results = []
        for api in self.apis:
            refused = self._refused.get(api)
            if refused and at - refused[0] < REFUSED_FOR:
                continue
            days = [d for d in self.missing(api, first, last, at)
                    if not (asked := self._later.get((api, d))) or at - asked >= LATER_EVERY]
            if not days:
                continue
            result = self.collect(api, days, at)
            results.append(result)
            if result["stopped"] == "quota":
                break
        self._later = {k: v for k, v in self._later.items() if at - v < timedelta(days=EMPTY_AFTER_DAYS)}
        return results

    def refusals(self, at: datetime) -> dict[str, list[str]]:
        """#1450 the services refused for now, as JSON for SHARED_NS: {api: [when, reason]} - our words only."""
        return {api: [when.isoformat(), reason] for api, (when, reason) in dict(self._refused).items()
                if at - when < REFUSED_FOR}

    def cooldowns(self, at: datetime, refused: dict[str, tuple[datetime, str]] | None = None,
                  ) -> list[tuple[str, str, datetime]]:
        """#623 what this collector waits out now: the daily quota (until midnight KST) and each service
        the key was refused for (REFUSED_FOR), with the reason in the label - (name, label, until).
        ``refused``: the refusals as the process that collects knows them (desk.api krx_refusals); None: this
        collector's own."""
        out = []
        today = kst_today(at)
        if self.client._quota_day == today or self.client.spent() >= self.client.budget:
            out.append(("krx_quota", "KRX 하루 한도", datetime.combine(today + timedelta(days=1), time(0), KST)))
        # a copy (one C call): the collector's thread adds to it
        refused_now = dict(self._refused if refused is None else refused)
        for api, (when, reason) in sorted(refused_now.items()):
            if at - when < REFUSED_FOR:
                out.append((f"krx_refused_{api}", f"KRX {api} 거절: {REFUSAL_LABEL[reason]}", when + REFUSED_FOR))
        return out

    def rows(self, api: str, day: date) -> list[dict]:
        with self.engine.connect() as conn:
            return [r.payload for r in conn.execute(
                select(krx_daily.c.payload).where(and_(krx_daily.c.api == api, krx_daily.c.bas_dd == day))
                .order_by(krx_daily.c.code))]
