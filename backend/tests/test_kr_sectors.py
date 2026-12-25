"""#1451 the KRX sector indices, read from krx_daily (#601). Every number and every index name that is not a
sector's is made up (KRX's documented field shape, no real call); the expected values are worked out by hand."""

from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from desk import api, kr_sectors, krx
from desk.db import make_engine, migrate
from desk.settings import Settings

AT = datetime(2026, 12, 23, 0, 0, tzinfo=UTC)              # 09:00 KST: 12/22 is published
LAST = date(2026, 12, 22)
D1, D5, D20 = date(2026, 12, 21), date(2026, 12, 15), date(2026, 11, 24)     # 1 · 5 · 20 trading days before LAST
NAMES = ["자동차", "반도체", "헬스케어", "은행", "에너지화학", "철강", "방송통신", "건설", "증권", "기계장비", "보험",
         "운송", "경기소비재", "필수소비재", "K콘텐츠", "정보기술", "유틸리티"]


@pytest.fixture
def engine(db_url):
    migrate(db_url)
    eng = make_engine(db_url)
    yield eng
    eng.dispose()


def row(name: str, close: str = "500.00", value: str = "1,000", change: str = "") -> dict:
    # FLUC_RT is a decoy: the returns come from the closes
    return {"CMPPREVDD_IDX": change, "IDX_CLSS": "KRX", "IDX_NM": name, "CLSPRC_IDX": close, "FLUC_RT": "9.99", "ACC_TRDVAL": value}


def _store(engine, day: date, *rows: dict) -> None:
    krx.KrxDaily(engine, client=None).store(kr_sectors.API, day, rows, AT)


def _days(last: date = LAST, n: int = 21) -> list[date]:
    """The n calendar trading days up to last, newest first."""
    return krx.open_days(last - timedelta(days=60), last)[::-1][:n]


def _item(body: dict, name: str = "반도체") -> dict:
    return next(i for i in body["items"] if i["name"] == name)


def _cells(item: dict) -> dict:
    return {k: tuple(v.values()) for k, v in item["returns"].items()}


NO_ROW = {"1d": (None, None, "missing_row"), "5d": (None, None, "missing_row"), "20d": (None, None, "missing_row")}


def _full(engine, prefix: str = "KRX ", *extra: dict) -> None:
    """21 trading days up to LAST of one sector and the benchmark."""
    chips = {LAST: "1,100.00", D1: "1,000.00", D5: "880.00", D20: "800.00"}
    bench = {LAST: "2,040.00", D1: "2,000.00", D5: "1,700.00", D20: "1,600.00"}
    for i, d in enumerate(_days()):
        value = "3,300,000,000,000" if i == 0 else "1,000,000,000,000" if i <= 10 else "2,000,000,000,000"
        _store(engine, d, row(f"{prefix}반도체", chips.get(d, "777.00"), value),
               row(f"{prefix}300", bench.get(d, "1,234.00")), *extra)


# --- the numbers -----------------------------------------------------------------------------------

@pytest.mark.parametrize("prefix", ["KRX ", "", "KRX"])                # how KRX writes the names is not on record
def test_twenty_one_trading_days_give_the_values_worked_out_by_hand(engine, prefix):
    assert (_days()[0], _days()[1], _days()[5], _days()[20]) == (LAST, D1, D5, D20)
    _full(engine, prefix)
    got = kr_sectors.view(engine, AT)
    assert {k: got[k] for k in ("as_of", "expected", "stale", "reason", "source")} == {
        "as_of": "2026-12-22", "expected": "2026-12-22", "stale": False, "reason": None, "source": "krx"}
    assert got["benchmark"] == {"name": "KRX 300", "returns": {
        "1d": {"pct": 2.0, "reason": None},                            # 2,040 / 2,000
        "5d": {"pct": 20.0, "reason": None},                           # 2,040 / 1,700
        "20d": {"pct": 27.5, "reason": None}}}                         # 2,040 / 1,600
    assert _item(got) == {
        "name": "반도체", "index": f"{prefix}반도체",
        "returns": {"1d": {"pct": 10.0, "excess_pct": 8.0, "reason": None},          # 1,100 / 1,000
                    "5d": {"pct": 25.0, "excess_pct": 5.0, "reason": None},          # 1,100 / 880
                    "20d": {"pct": 37.5, "excess_pct": 10.0, "reason": None}},       # 1,100 / 800
        # 3.3 trillion against ten days of 1 and ten of 2 trillion: the latest day is not in its own average
        "value": {"krw": 3_300_000_000_000, "avg20_krw": 1_500_000_000_000, "ratio": 2.2, "reason": None}}
    assert [i["name"] for i in got["items"]] == NAMES                  # always all of them, in this order
    others = [i for i in got["items"] if i["name"] != "반도체"]
    assert all(i["index"] is None and _cells(i) == NO_ROW for i in others)
    assert all(i["value"] == {"krw": None, "avg20_krw": None, "ratio": None, "reason": "missing_row"} for i in others)


def test_the_excess_is_taken_before_rounding(engine):
    _store(engine, D1, row("KRX 철강", "1,000.00"), row("KRX 300", "2,000.00"))
    _store(engine, LAST, row("KRX 철강", "1,010.04"), row("KRX 300", "2,009.92"))
    got = kr_sectors.view(engine, AT)
    assert got["benchmark"]["returns"]["1d"]["pct"] == 0.5                            # 0.496
    assert _cells(_item(got, "철강"))["1d"] == (1.0, 0.51, None)                       # 1.004, 0.508 - not 0.50


def test_a_return_needs_only_the_rows_of_its_two_ends(engine):
    _full(engine)
    _store(engine, date(2026, 12, 17), row("KRX 300"))                 # between LAST and D5: no sector row
    item = _item(kr_sectors.view(engine, AT))
    assert _cells(item)["5d"] == (25.0, 5.0, None)
    assert item["value"] == {"krw": 3_300_000_000_000, "avg20_krw": None, "ratio": None, "reason": "missing_row"}


# --- closed days and days never collected ----------------------------------------------------------

def test_closed_days_are_stepped_over(engine):
    at = datetime(2026, 12, 29, 0, 0, tzinfo=UTC)
    _store(engine, date(2026, 12, 22), row("KRX 반도체", "400.00"), row("KRX 300", "100.00"))
    _store(engine, date(2026, 12, 23))                                 # an unplanned closing: stored with 0 rows
    _store(engine, date(2026, 12, 24), row("KRX 반도체", "800.00", change="400.00"),
           row("KRX 300", "100.00", change="0.00"))
    # 12/25 is a holiday in the calendar, 12/26-27 a weekend
    _store(engine, date(2026, 12, 28), row("KRX 반도체", "1,000.00"), row("KRX 300", "100.00"))
    got = kr_sectors.view(engine, at)
    assert got["as_of"] == got["expected"] == "2026-12-28" and got["stale"] is False
    assert _cells(_item(got))["1d"] == (25.0, 25.0, None)              # against 12/24, across the holiday
    _store(engine, date(2026, 12, 28))                                 # had 12/28 been closed as well
    got = kr_sectors.view(engine, at)
    assert got["as_of"] == got["expected"] == "2026-12-24" and got["stale"] is False
    assert _cells(_item(got))["1d"] == (100.0, 100.0, None)            # against 12/22, across the 0-row day


@pytest.mark.parametrize("chips, bench", [
    ("+30.00", "0.00"),                                                # 12/23 closed at 770, not 12/22's 400
    ("-1,000.00", ""),
    ("", ""), ("-", "-"),                                              # the rows cannot tell
])
def test_an_empty_answer_for_a_day_that_traded_is_no_closed_day(engine, chips, bench):
    """KRX answered 12/23 empty for over a week, so it is stored with 0 rows like a closing (krx.collect)."""
    _store(engine, date(2026, 12, 22), row("KRX 반도체", "400.00"), row("KRX 300", "100.00"))
    _store(engine, date(2026, 12, 23))
    _store(engine, date(2026, 12, 24), row("KRX 반도체", "800.00", change=chips), row("KRX 300", "100.00", change=bench))
    _store(engine, date(2026, 12, 28), row("KRX 반도체", "1,000.00"), row("KRX 300", "100.00"))
    item = _item(kr_sectors.view(engine, datetime(2026, 12, 29, 0, 0, tzinfo=UTC)))
    assert _cells(item)["1d"] == (25.0, 25.0, None)                    # 12/24 → 12/28 is one trading day
    assert _cells(item)["5d"] == (None, None, "missing_day") and item["value"]["reason"] == "missing_day"
    _store(engine, date(2026, 12, 28))                                 # as of 12/24
    got = kr_sectors.view(engine, datetime(2026, 12, 29, 0, 0, tzinfo=UTC))
    assert got["as_of"] == "2026-12-24" and _cells(_item(got))["1d"] == (None, None, "missing_day")    # not 100 %


def test_a_session_on_a_day_the_calendar_calls_a_holiday_is_a_gap(engine):
    """12/25 is never asked for, so it leaves no 0-row day either: only KRX's change tells it traded."""
    _store(engine, date(2026, 12, 24), row("KRX 반도체", "400.00"), row("KRX 300", "100.00"))
    _store(engine, date(2026, 12, 28), row("KRX 반도체", "1,000.00", change="200.00"), row("KRX 300", "100.00", change="5.00"))
    item = _item(kr_sectors.view(engine, datetime(2026, 12, 29, 0, 0, tzinfo=UTC)))
    assert _cells(item)["1d"] == (None, None, "missing_day")           # KRX: 25 % over 800, not 150 % over 400


@pytest.mark.parametrize("bank, chips, bench, chips_1d, bank_1d", [
    ("0.00", "100.01", "0.00", (25.0, 25.0, None), (0.0, 0.0, None)),                            # rounding only
    ("0.00", "100.02", "0.00", (None, None, "missing_row"), (0.0, 0.0, None)),                   # one of three off
    ("0.00", "-100.00", "0.00", (25.0, 25.0, None), (0.0, 0.0, None)),                           # the sign is not used
    ("0.00", "100.00", "7.00", (25.0, None, "no_benchmark"), (0.0, None, "no_benchmark")),
    ("9.99", "100.02", "0.00", (None, None, "missing_day"), (None, None, "missing_day")),        # two of three
])
def test_one_index_off_is_its_own_matter_and_most_of_them_a_gap(engine, bank, chips, bench, chips_1d, bank_1d):
    _store(engine, date(2026, 12, 22), row("KRX 반도체", "400.00"), row("KRX 은행", "100.00"), row("KRX 300", "100.00"))
    _store(engine, date(2026, 12, 23))
    _store(engine, date(2026, 12, 24), row("KRX 반도체", "500.00", change=chips), row("KRX 은행", "100.00", change=bank),
           row("KRX 300", "100.00", change=bench))
    got = kr_sectors.view(engine, datetime(2026, 12, 25, 0, 0, tzinfo=UTC))
    assert _cells(_item(got))["1d"] == chips_1d and _cells(_item(got, "은행"))["1d"] == bank_1d


def test_a_new_base_hides_only_the_returns_across_it(engine):
    for d in _days():
        old = d < date(2026, 12, 18)                                   # 은행 rebased 1,000 → 100 on 12/18
        _store(engine, d, row("KRX 반도체", change="0.00"), row("KRX 300", change="0.00"),
               row("KRX 은행", "1,000.00" if old else "100.00", change="0.00"))
    got = kr_sectors.view(engine, AT)
    assert _cells(_item(got)) == {k: (0.0, 0.0, None) for k in ("1d", "5d", "20d")}
    bank = _item(got, "은행")
    assert _cells(bank) == {"1d": (0.0, 0.0, None), "5d": (None, None, "missing_row"), "20d": (None, None, "missing_row")}
    assert bank["value"] == {"krw": 1000, "avg20_krw": 1000, "ratio": 1.0, "reason": None}


def test_the_rounding_of_a_close_and_its_change_is_no_gap(engine):
    for change, known in (("100.01", True), ("100.02", False)):
        _store(engine, date(2026, 12, 23))
        _store(engine, date(2026, 12, 22), row("KRX 반도체", "400.00"))
        _store(engine, date(2026, 12, 24), row("KRX 반도체", "500.00", change=change))
        cell = _item(kr_sectors.view(engine, datetime(2026, 12, 25, 0, 0, tzinfo=UTC)))["returns"]["1d"]
        assert (cell["pct"], cell["reason"]) == ((25.0, "no_benchmark") if known else (None, "missing_day"))


def test_the_service_is_asked_among_the_index_ones():
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, json={"OutBlock_1": []})

    krx.Client("test-key-not-real", transport=httpx.MockTransport(answer)).fetch(kr_sectors.API, LAST)
    assert asked == ["/svc/apis/idx/krx_dd_trd.json"]


def test_a_trading_day_never_collected_gives_no_value_and_no_two_day_move(engine):
    for d in _days():
        if d != D1:
            _store(engine, d, row("KRX 반도체", "1,100.00" if d == LAST else "1,000.00"), row("KRX 300"))
    got = kr_sectors.view(engine, AT)
    assert got["as_of"] == "2026-12-22" and got["stale"] is False
    gap = (None, None, "missing_day")
    assert _cells(_item(got)) == {"1d": gap, "5d": gap, "20d": gap}    # not 10 % since 12/18
    assert _item(got)["value"] == {"krw": 1000, "avg20_krw": None, "ratio": None, "reason": "missing_day"}
    assert got["benchmark"]["returns"]["1d"] == {"pct": None, "reason": "missing_day"}
    _store(engine, D1, row("KRX 반도체", "1,000.00"), row("KRX 300"))     # collected later: every cell is back
    assert _cells(_item(kr_sectors.view(engine, AT))) == {k: (10.0, 10.0, None) for k in ("1d", "5d", "20d")}


def test_a_gap_further_back_leaves_the_shorter_returns(engine):
    for d in _days():
        if d != date(2026, 12, 10):                                    # 8 trading days before LAST
            _store(engine, d, row("KRX 반도체"), row("KRX 300"))
    item = _item(kr_sectors.view(engine, AT))
    assert _cells(item) == {"1d": (0.0, 0.0, None), "5d": (0.0, 0.0, None), "20d": (None, None, "missing_day")}
    assert item["value"]["reason"] == "missing_day" and item["value"]["avg20_krw"] is None


def test_a_history_that_only_began_is_short_not_broken(engine):
    for d in _days(n=20):                                              # one day less than the 20-day cells need
        _store(engine, d, row("KRX 반도체"), row("KRX 300"))
    item = _item(kr_sectors.view(engine, AT))
    assert _cells(item) == {"1d": (0.0, 0.0, None), "5d": (0.0, 0.0, None), "20d": (None, None, "short_history")}
    assert item["value"] == {"krw": 1000, "avg20_krw": None, "ratio": None, "reason": "short_history"}
    _store(engine, D20, row("KRX 반도체"), row("KRX 300"))
    item = _item(kr_sectors.view(engine, AT))
    assert _cells(item)["20d"] == (0.0, 0.0, None) and item["value"]["ratio"] == 1.0


# --- which rows are the sector ---------------------------------------------------------------------

def test_a_renamed_index_is_missing_until_its_other_name_is_added(engine):
    for d in _days():
        _store(engine, d, row("KRX 새이름" if d >= D1 else "KRX 건설", "550.00" if d == LAST else "500.00"),
               row("KRX 300"))
    got = _item(kr_sectors.view(engine, AT), "건설")
    assert got["index"] is None and _cells(got) == NO_ROW and got["value"]["reason"] == "missing_row"
    got = _item(kr_sectors.view(engine, AT, {**kr_sectors.SECTORS, "건설": ("KRX 새이름",)}), "건설")
    assert got["index"] == "KRX 새이름"
    assert _cells(got) == {k: (10.0, 10.0, None) for k in ("1d", "5d", "20d")} and got["value"]["ratio"] == 1.0


@pytest.mark.parametrize("prefix", ["KRX ", ""])
def test_other_series_of_the_same_sector_are_not_read_as_the_sector(engine, prefix):
    others = [row(f"{prefix}{name}", "9,999.00", "9,999") for name in (
        "300 정보기술", "300 반도체", "TMI", "TMI 반도체", "K-샤프 반도체", "반도체 TOP 15", "300 TR", "삼성전자")]
    _full(engine, prefix, *others)
    got = kr_sectors.view(engine, AT)
    assert _cells(_item(got)) == {"1d": (10.0, 8.0, None), "5d": (25.0, 5.0, None), "20d": (37.5, 10.0, None)}
    assert _item(got)["value"]["krw"] == 3_300_000_000_000
    assert _item(got, "정보기술")["index"] is None and _cells(_item(got, "정보기술")) == NO_ROW


def test_two_rows_for_one_sector_on_a_day_are_no_value(engine):
    _store(engine, D1, row("KRX 반도체"), row("KRX 은행"), row("KRX 300"))
    _store(engine, LAST, row("KRX 반도체", "600.00"), row("반도체", "700.00"), row("KRX 은행"), row("KRX 300"))
    got = kr_sectors.view(engine, AT)
    assert _item(got)["index"] is None and _cells(_item(got))["1d"] == (None, None, "missing_row")
    assert _item(got)["value"]["krw"] is None
    assert _cells(_item(got, "은행"))["1d"] == (0.0, 0.0, None)


# --- values that are none --------------------------------------------------------------------------

@pytest.mark.parametrize("bad", ["0", "0.00", "-", "", "NaN", "inf", "-500.00", "n/a", "1e300", "1e-300", 10**400])
def test_a_value_that_is_no_number_or_zero_is_missing_on_either_end(engine, bad):
    good = row("KRX 300")
    _store(engine, D1, row("KRX 반도체", bad, bad), row("KRX 은행"), good)
    _store(engine, LAST, row("KRX 반도체"), row("KRX 은행", bad, bad), good)
    got = kr_sectors.view(engine, AT)
    chips, bank = _item(got), _item(got, "은행")
    assert _cells(chips)["1d"] == _cells(bank)["1d"] == (None, None, "missing_row")
    assert chips["value"]["krw"] == 1000
    assert bank["index"] == "KRX 은행"                                  # the row is there, its values are not
    assert bank["value"] == {"krw": None, "avg20_krw": None, "ratio": None, "reason": "missing_row"}


def test_without_the_benchmark_only_the_excess_is_missing(engine):
    _full(engine)
    _store(engine, D5, row("KRX 반도체", "880.00", "1,000,000,000,000"))    # no KRX 300 row on this day
    got = kr_sectors.view(engine, AT)
    assert got["benchmark"]["returns"] == {"1d": {"pct": 2.0, "reason": None},
                                           "5d": {"pct": None, "reason": "missing_row"},
                                           "20d": {"pct": 27.5, "reason": None}}
    assert _cells(_item(got)) == {"1d": (10.0, 8.0, None), "5d": (25.0, None, "no_benchmark"),
                                  "20d": (37.5, 10.0, None)}


# --- the day it should have, and why it does not ---------------------------------------------------

@pytest.mark.parametrize("at, expected", [
    (datetime(2026, 12, 22, 23, 29, tzinfo=UTC), "2026-12-21"),        # 12/23 08:29 KST
    (datetime(2026, 12, 22, 23, 30, tzinfo=UTC), "2026-12-22"),        # 08:30: 12/22 is out
    (datetime(2026, 12, 27, 3, 0, tzinfo=UTC), "2026-12-23"),          # a Sunday: 12/24 comes on Monday 12/28
    (datetime(2026, 12, 27, 23, 30, tzinfo=UTC), "2026-12-24"),        # Monday 08:30, past the 12/25 holiday
])
def test_the_expected_day_is_the_newest_published_one(engine, at, expected):
    got = kr_sectors.view(engine, at)
    assert got == {"as_of": None, "expected": expected, "stale": True, "reason": None, "source": "krx",
                   "benchmark": None, "items": []}
    assert kr_sectors.expected_day(at, {date.fromisoformat(expected)}) < date.fromisoformat(expected)


def test_a_missing_latest_day_is_stale_and_keeps_the_stored_values(engine):
    _store(engine, date(2026, 12, 18), row("KRX 반도체", "400.00"), row("KRX 300"))
    _store(engine, D1, row("KRX 반도체", "500.00"), row("KRX 300"))
    got = kr_sectors.view(engine, AT)
    assert (got["as_of"], got["expected"], got["stale"]) == ("2026-12-21", "2026-12-22", True)
    assert _cells(_item(got))["1d"] == (25.0, 25.0, None)              # 12/21 against 12/18, under its own date


@pytest.mark.parametrize("settings, usable, refusal, reason", [
    ({"krx_api_key": ""}, False, None, "no_key"),
    ({"fake_runs": True}, False, None, "fake_runs"),
    ({"macro_interval_sec": 0}, False, None, "feeds_off"),
    ({}, False, None, "key_error"),                                    # a key no header can carry
    ({}, True, "key", "key_error"),
    ({}, True, "service", "not_approved"),
    ({}, True, "unknown", "refused"),
    ({}, True, None, "not_collected"),
])
def test_the_reason_a_day_is_not_there(settings, usable, refusal, reason):
    made = Settings(**{"krx_api_key": "test-key-not-real", "fake_runs": False, "macro_interval_sec": 3600, **settings})
    assert kr_sectors.stale_reason(made, usable, refusal) == reason


# --- the route -------------------------------------------------------------------------------------

PATH = "/api/market/kr-sectors"


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return AT.astimezone(tz) if tz else AT.replace(tzinfo=None)


@pytest.fixture
def desks(monkeypatch):
    """The app's KRX collectors, and proof at the end that none of them sent a request: a call is recorded
    here (krx.Client turns the transport's own error into a KrxError)."""
    made, asked = [], []

    def never(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        raise AssertionError("KRX was called")

    class Daily(krx.KrxDaily):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            if self.client is not None:                                # not _store's
                made.append(self)

    real = krx.Client
    monkeypatch.setattr(krx, "Client", lambda key: real(key, transport=httpx.MockTransport(never)))
    monkeypatch.setattr(krx, "KrxDaily", Daily)
    yield made
    assert asked == []


def _app(db_url, monkeypatch, **kw):
    from fastapi.testclient import TestClient

    from tests.test_krx import _desk_app

    return TestClient(_desk_app(db_url, monkeypatch, **kw), base_url="https://testserver")


def _get(client, monkeypatch) -> dict:
    with monkeypatch.context() as m:
        m.setattr(api, "datetime", Clock)
        res = client.get(PATH)
    assert res.status_code == 200, res.text
    return res.json()


def test_the_route_needs_a_session_and_works_without_a_key(engine, db_url, monkeypatch, desks):
    from tests.test_api import OWNER, PASSWORD, _client

    with _client(db_url, login=False, krx_api_key="") as client:
        assert client.get(PATH).status_code == 401
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        empty = _get(client, monkeypatch)
        assert empty == {"as_of": None, "expected": "2026-12-22", "stale": True, "reason": "no_key", "source": "krx",
                         "benchmark": None, "items": []}
        _full(engine)                                                  # stored while there was a key
        got = _get(client, monkeypatch)
        assert (got["as_of"], got["stale"], got["reason"]) == ("2026-12-22", False, None)
        assert _item(got)["returns"]["1d"] == {"pct": 10.0, "excess_pct": 8.0, "reason": None}
        assert len(got["items"]) == 17
    assert desks == []


def test_the_collectors_own_refusal_names_the_reason_and_the_old_rows_stay(engine, db_url, monkeypatch, desks):
    from tests.test_split_followups import _login

    with _app(db_url, monkeypatch) as client:
        assert client.get(PATH).status_code == 401
        _login(client)
        assert (_get(client, monkeypatch)["reason"], _get(client, monkeypatch)["items"]) == ("not_collected", [])
        _store(engine, D1, row("KRX 반도체"), row("KRX 300"))
        for refused, reason in (
            ({}, "not_collected"),
            ({"krx_dd_trd": (AT, "key")}, "key_error"),
            ({"krx_dd_trd": (AT, "service")}, "not_approved"),
            ({"krx_dd_trd": (AT, "unknown")}, "refused"),
            ({"krx_dd_trd": (AT - krx.REFUSED_FOR + timedelta(seconds=1), "service")}, "not_approved"),
            ({"krx_dd_trd": (AT - krx.REFUSED_FOR, "service")}, "not_collected"),     # due to be asked again
            ({"kospi_dd_trd": (AT, "service")}, "not_collected"),                     # another service's
        ):
            desks[0]._refused = refused
            got = _get(client, monkeypatch)
            assert (got["as_of"], got["stale"], got["reason"]) == ("2026-12-21", True, reason), refused
            assert len(got["items"]) == 17 and _item(got)["value"]["krw"] == 1000
        _store(engine, LAST, row("KRX 반도체"), row("KRX 300"))
        desks[0]._refused = {"krx_dd_trd": (AT, "key")}
        got = _get(client, monkeypatch)
        assert (got["as_of"], got["stale"], got["reason"]) == ("2026-12-22", False, None)     # nothing is missing


def test_a_key_no_header_can_carry_is_a_key_error(db_url, monkeypatch, desks):
    from tests.test_split_followups import _login

    with _app(db_url, monkeypatch, krx_api_key="잘못 붙인 값") as client:
        _login(client)
        got = _get(client, monkeypatch)
        assert (got["reason"], got["items"]) == ("key_error", [])


def test_a_split_api_reads_the_collectors_refusal_from_the_shared_cache(db_url, monkeypatch, desks):
    import fakeredis

    from desk import shared_cache
    from tests.test_split_followups import _login

    server = fakeredis.FakeServer()
    monkeypatch.setattr(shared_cache, "configure", lambda _settings=None: shared_cache.use(
        fakeredis.FakeStrictRedis(server=server, decode_responses=True),
        fakeredis.FakeAsyncRedis(server=server, decode_responses=True), "one-secret"))
    monkeypatch.setattr(shared_cache, "listener",
                        lambda settings: fakeredis.FakeAsyncRedis(server=server, decode_responses=True))
    try:
        with _app(db_url, monkeypatch, role="api") as client:
            _login(client)
            assert _get(client, monkeypatch)["reason"] == "not_collected"
            for when, refusal, reason in ((AT, "service", "not_approved"), (AT, "key", "key_error"),
                                          (AT, "unknown", "refused"), (AT - krx.REFUSED_FOR, "key", "not_collected")):
                shared_cache.put(krx.SHARED_NS, "all", {"krx_dd_trd": [when.isoformat(), refusal]}, 600)
                assert _get(client, monkeypatch)["reason"] == reason
            shared_cache.put(krx.SHARED_NS, "all", {"krx_dd_trd": [AT.isoformat(), "service"]}, 600)
            desks[0]._refused = {"krx_dd_trd": (AT, "key")}            # not the process that collects
            assert _get(client, monkeypatch)["reason"] == "not_approved"
            shared_cache.use(None, None)                               # no Redis: not known, not an error
            assert _get(client, monkeypatch)["reason"] == "not_collected"
    finally:
        shared_cache.use(None, None)
