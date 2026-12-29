"""#1452 one KOSPI stock's futures, read from krx_daily (#601). The rows are hand-made in the shape of KRX's
stock futures service (docs/krx.md) - no KRX call, no key, no broker; the expected values are worked out by hand."""

import asyncio
import json
import logging
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import func, insert, select

from desk import api, krx, market_calendar, stock_futures
from desk.broker.base import Bar
from desk.db import futures_oi_daily, instruments, make_engine, migrate
from desk.universe import name_key

AT = datetime(2026, 12, 23, 0, 0, tzinfo=UTC)              # 09:00 KST: 12/22 is published
MON, TUE = date(2026, 12, 21), date(2026, 12, 22)
SAMSUNG, HYNIX, SHINHAN = "005930.KS", "000660.KS", "055550.KS"
LISTED = [(SAMSUNG, "삼성전자"), (HYNIX, "SK하이닉스"), (SHINHAN, "신한지주")]


@pytest.fixture
def engine(db_url):
    migrate(db_url)
    eng = make_engine(db_url)
    yield eng
    eng.dispose()


def fut(name: str, month: str, oi: object, settle: object = "111,300", spot: object = "111,000", vol: object = "10",
        mult: str = "10", code: str | None = None, **more) -> dict:
    """One contract's row. How KRX ends ISU_NM (the multiplier) is not on record: "삼성전자 F 202701 (  10)"."""
    return {"PROD_NM": f"{name} 선물", "MKT_NM": "정규", "ISU_CD": code or f"KR4{name}{month}",
            "ISU_NM": f"{name} F {month} (  {mult})", "TDD_CLSPRC": "-", "CMPPREVDD_PRC": "-", "SPOT_PRC": spot,
            "SETL_PRC": settle, "ACC_TRDVOL": vol, "ACC_TRDVAL": "0", "ACC_OPNINT_QTY": oi, **more}


def _list(engine, *listed: tuple[str, str]) -> None:
    with engine.begin() as conn:
        conn.execute(insert(instruments), [
            {"symbol": t[:6], "yahoo": t, "name": name, "name_key": name_key(name),
             "market": "KOSPI" if t.endswith(".KS") else "KOSDAQ", "security_type": "STOCK", "updated_at": AT}
            for t, name in listed])


def _store(engine, day: date, *rows: dict) -> None:
    krx.KrxDaily(engine, client=None).store(stock_futures.API, day, rows, AT)


def view(engine, ticker: str = SAMSUNG, closes: dict | None = None, days: int = 60, at: datetime = AT) -> dict:
    return stock_futures.check(stock_futures.read(engine, ticker, days, at, lambda: "not_collected"), closes)


def _changes(body: dict) -> list[tuple]:
    return [(i["date"][5:], i["oi"], i["oi_change"], i["change_reason"]) for i in body["items"]]


# --- the link and the numbers ------------------------------------------------------------------------

def test_the_two_big_names_link_to_their_own_codes_with_the_values_worked_out_by_hand(engine):
    _list(engine, *LISTED, ("005935.KS", "삼성전자우"), ("229200.KS", "KODEX 삼성전자"))
    _store(engine, MON,
           fut("삼성전자", "202701", "100,000", "108,700", "108,500", "12,000"),
           fut("삼성전자", "202702", "30,000", "109,000", "108,500", "500"),
           fut("SK하이닉스", "202701", "7,000", "600,000", "601,000", "900"))
    _store(engine, TUE,
           fut("삼성전자", "202702", "29,500", "111,700", "111,000", "700"),
           fut("삼성전자", "202701", "104,000", "111,300", "111,000", "15,000"),
           fut("삼성전자", "202703", "50", "112,000", "111,000", "50"),
           fut("SK하이닉스", "202701", "6,400", "598,500", "600,000", "1,000"))
    assert view(engine, SAMSUNG, {MON: 108500.0, TUE: 111000.0}) == {
        "ticker": "005930.KS", "name": "삼성전자", "status": "ok", "reason": None, "source": "krx",
        "product": "삼성전자 선물", "verified": True, "as_of": "2026-12-22", "expected": "2026-12-22", "stale": False,
        "stale_reason": None,
        "items": [
            {"date": "2026-12-22", "spot": 111000.0,
             "oi": 133550,                                 # 104,000 + 29,500 + 50
             "oi_change": 3500, "change_reason": None,     # +4,000 - 500; the month listed today is not in it
             "adjusted": False, "volume": 15750, "contracts": 3, "expiry": "2027-01-14", "settle": 111300.0,
             "basis": 300.0, "basis_pct": 0.27, "rolling": False},                # 300 / 111,000
            {"date": "2026-12-21", "spot": 108500.0, "oi": 130000, "oi_change": None, "change_reason": "missing_day",
             "adjusted": False, "volume": 12500, "contracts": 2, "expiry": "2027-01-14", "settle": 108700.0,
             "basis": 200.0, "basis_pct": 0.18, "rolling": False}]}               # 200 / 108,500
    chips = view(engine, HYNIX, {TUE: 600000.0})
    assert (chips["name"], chips["product"], chips["status"], chips["verified"]) == ("SK하이닉스", "SK하이닉스 선물", "ok", True)
    assert _changes(chips) == [("12-22", 6400, -600, None), ("12-21", 7000, None, "missing_day")]
    assert (chips["items"][0]["basis"], chips["items"][0]["basis_pct"]) == (-1500.0, -0.25)
    # names that only contain the product's, and a stock without one: no futures, with or without closes
    for ticker in ("005935.KS", "229200.KS", SHINHAN):
        for closes in (None, {MON: 108500.0, TUE: 111000.0}):
            got = view(engine, ticker, closes)
            assert (got["status"], got["reason"], got["product"], got["items"]) == ("no_futures", None, None, [])
            assert (got["as_of"], got["verified"]) == ("2026-12-22", False)


@pytest.mark.parametrize("product, key", [
    ("삼성전자 선물", "삼성전자"), ("  LG 에너지솔루션  선물 ", "lg에너지솔루션"), ("KODEX 200선물인버스 선물", "kodex200선물인버스"),
    ("국채선물 선물", "국채선물"), ("삼성전자", None), ("삼성전자 선물 스프레드", None), ("선물", ""), ("", None)])
def test_only_the_last_word_of_the_product_name_is_taken_off(product, key):
    assert stock_futures.product_key(product) == key


def test_an_etfs_futures_link_by_the_same_rule_and_spaces_do_not_matter(engine):
    _list(engine, ("102780.KS", "KODEX 삼성그룹"), *LISTED)
    _store(engine, MON, fut("KODEX  삼성그룹", "202701", "10", PROD_NM="KODEX  삼성그룹  선물"), fut("삼성전자", "202701", "1"))
    _store(engine, TUE, fut("KODEX 삼성그룹", "202701", "12", code="KR4KODEX  삼성그룹202701"), fut("삼성전자", "202701", "1"))
    got = view(engine, "102780.KS")
    assert (got["product"], _changes(got)) == ("KODEX 삼성그룹 선물", [("12-22", 12, 2, None), ("12-21", 10, None, "missing_day")])


def test_days_limits_the_rows_and_the_oldest_still_has_its_change(engine):
    _list(engine, *LISTED)
    days = krx.open_days(date(2026, 12, 14), TUE)                  # seven trading days
    for n, day in enumerate(days):
        _store(engine, day, fut("삼성전자", "202701", str(1000 + n * n)))
    assert _changes(view(engine, days=2)) == [("12-22", 1036, 11, None), ("12-21", 1025, 9, None)]
    assert _changes(view(engine, days=1)) == [("12-22", 1036, 11, None)]
    assert len(view(engine, days=120)["items"]) == 7


def test_the_oldest_of_many_days_still_has_its_change(engine):
    _list(engine, *LISTED)
    for n, day in enumerate(krx.open_days(date(2026, 12, 7), TUE)):       # twelve trading days, past CHECK_SPAN
        _store(engine, day, fut("삼성전자", "202701", str(1000 + n)))
    got = _changes(view(engine, days=11))
    assert len(got) == 11 and got[-1] == ("12-08", 1001, 1, None)


def test_a_day_dated_after_today_is_not_read(engine):
    _list(engine, *LISTED)
    _store(engine, TUE, fut("삼성전자", "202701", "100"))
    _store(engine, date(2026, 12, 28), fut("삼성전자", "202701", "900"))
    assert view(engine)["as_of"] == "2026-12-22"


def test_the_same_name_before_a_gap_is_not_this_stocks_history(engine):
    """A company renamed, its old name taken by one listed later: the old rows are the other company's."""
    _list(engine, *LISTED)
    for day, spot in ((date(2026, 12, 15), "119,000"), (date(2026, 12, 16), "119,000")):
        _store(engine, day, fut("삼성전자", "202701", "90,000", spot=spot))
    _store(engine, date(2026, 12, 17), fut("SK하이닉스", "202701", "1"))
    for day in (date(2026, 12, 18), MON, TUE):
        _store(engine, day, fut("삼성전자", "202701", "1,200"))
    got = view(engine, closes={TUE: 111000.0})
    assert got["verified"] is True
    assert _changes(got) == [("12-22", 1200, 0, None), ("12-21", 1200, 0, None), ("12-18", 1200, None, "new_listing")]
    assert view(engine, closes={date(2026, 12, 16): 119000.0})["verified"] is False        # nor is it compared


# --- expiry, holidays, missing days -------------------------------------------------------------------

def test_the_day_after_an_expiry_is_no_fall(engine):
    wed, thu, fri = date(2026, 12, 9), date(2026, 12, 10), date(2026, 12, 11)       # 12/10: the second Thursday
    _list(engine, *LISTED)
    _store(engine, wed, fut("삼성전자", "202612", "80,000", "108,100", "108,000"), fut("삼성전자", "202701", "40,000", "108,600", "108,000"))
    _store(engine, thu, fut("삼성전자", "202612", "30,000", "109,000", "109,000"), fut("삼성전자", "202701", "85,000", "109,500", "109,000"))
    _store(engine, fri, fut("삼성전자", "202701", "88,000", "110,400", "110,000"), fut("삼성전자", "202702", "500", "110,900", "110,000"))
    got = view(engine, at=datetime(2026, 12, 14, 0, 0, tzinfo=UTC))
    assert _changes(got) == [("12-11", 88500, 3000, None),          # not 88,500 - 115,000 = -26,500
                             ("12-10", 115000, -5000, None),        # -50,000 + 45,000: the expiry day counts both
                             ("12-09", 120000, None, "missing_day")]
    assert [(i["expiry"], i["basis"], i["rolling"]) for i in got["items"]] == [
        ("2027-01-14", 400.0, False), ("2026-12-10", 0.0, True), ("2026-12-10", 100.0, True)]


@pytest.mark.parametrize("same", [True, False])
def test_across_days_not_stored_a_contract_in_common_ties_the_history(engine, same):
    """Nothing says whose the name was before the gap when every contract is another one."""
    _list(engine, *LISTED)
    for day in (date(2026, 12, 15), date(2026, 12, 16)):
        _store(engine, day, fut("삼성전자", "202701", "90,000", code=None if same else "KR4OLD"))
    _store(engine, TUE, fut("삼성전자", "202701", "1,200"), fut("삼성전자", "202702", "1"))
    assert [i["date"][5:] for i in view(engine)["items"]] == ["12-22", *(["12-16", "12-15"] if same else [])]


def test_rolling_starts_five_trading_days_before_the_expiry(engine):
    _list(engine, *LISTED)
    for day in (date(2026, 12, 2), date(2026, 12, 3)):                    # 6 and 5 trading days before 12/10
        _store(engine, day, fut("삼성전자", "202612", "1"))
    got = view(engine, at=datetime(2026, 12, 4, 0, 0, tzinfo=UTC))
    assert [(i["date"], i["rolling"]) for i in got["items"]] == [("2026-12-03", True), ("2026-12-02", False)]


def test_closed_days_are_stepped_over(engine):
    thu, mon = date(2026, 12, 24), date(2026, 12, 28)               # 12/25 and a weekend between them
    assert not market_calendar.is_open("kr", date(2026, 12, 25))
    _list(engine, *LISTED)
    _store(engine, thu, fut("삼성전자", "202701", "100"))
    _store(engine, mon, fut("삼성전자", "202701", "130"))
    got = view(engine, at=datetime(2026, 12, 29, 0, 0, tzinfo=UTC))
    assert _changes(got)[0] == ("12-28", 130, 30, None)
    assert (got["as_of"], got["stale"]) == ("2026-12-28", False)


@pytest.mark.parametrize("empty", [False, True])                   # never stored; a trading day stored with 0 rows
def test_no_two_day_difference_is_shown_as_one(engine, empty):
    _list(engine, *LISTED)
    _store(engine, date(2026, 12, 18), fut("삼성전자", "202701", "100"))
    if empty:
        _store(engine, MON)
    _store(engine, TUE, fut("삼성전자", "202701", "900"))
    assert _changes(view(engine)) == [("12-22", 900, None, "missing_day"), ("12-18", 100, None, "missing_day")]


def test_a_product_listed_today_has_no_change(engine):
    _list(engine, *LISTED)
    _store(engine, MON, fut("삼성전자", "202701", "100"))
    _store(engine, TUE, fut("삼성전자", "202701", "100"), fut("SK하이닉스", "202701", "40"))
    assert _changes(view(engine, HYNIX)) == [("12-22", 40, None, "new_listing")]
    # the same product with no month in common: nothing to compare either
    _store(engine, MON, fut("SK하이닉스", "202612", "7"), fut("삼성전자", "202701", "100"))
    assert _changes(view(engine, HYNIX))[0] == ("12-22", 40, None, "new_listing")


# --- contracts without a trade, odd rows and odd numbers -----------------------------------------------

def test_a_month_that_did_not_trade_still_counts_and_an_empty_settlement_is_no_value(engine):
    _list(engine, *LISTED)
    _store(engine, MON, fut("삼성전자", "202701", "0", "111,400", vol="0"))
    _store(engine, TUE, fut("삼성전자", "202701", "0", "", vol="0"), fut("삼성전자", "202702", "5", "112,000", vol="0"))
    tue, mon = view(engine)["items"]
    assert (mon["oi"], mon["volume"], mon["basis"], mon["basis_pct"]) == (0, 0, 400.0, 0.36)
    # the front month stays the front month: the next one's price is not passed off as its own
    assert (tue["oi"], tue["oi_change"], tue["volume"]) == (5, 0, 0)
    assert (tue["expiry"], tue["settle"], tue["basis"], tue["basis_pct"], tue["spot"]) == ("2027-01-14", None, None, None, 111000.0)
    _store(engine, TUE, fut("삼성전자", "202701", "0", "111,400", spot="-"))
    assert [view(engine)["items"][0][k] for k in ("spot", "settle", "basis", "basis_pct")] == [None, 111400.0, None, None]


def test_night_rows_and_spreads_are_no_contracts(engine):
    _list(engine, *LISTED)
    _store(engine, TUE, fut("삼성전자", "202701", "100"),
           fut("삼성전자", "202701", "777", MKT_NM="야간"),
           fut("삼성전자", "202701", "9", code="SP1", ISU_NM="삼성전자 SP 202701-202702"),
           fut("SK하이닉스", "202701", "5", MKT_NM="야간"))
    got = view(engine)["items"][0]
    assert (got["oi"], got["volume"], got["contracts"]) == (100, 10, 1)
    assert view(engine, HYNIX)["status"] == "no_futures"


@pytest.mark.parametrize("name", ["삼성전자   SP 2701-2702 ", "삼성전자   SP 2701-2712 ", "ETF SPDR   SP 2701-2703 ",
                                  "삼성전자 SP 202701-202702"])
def test_the_spreads_krx_lists_beside_the_months_do_not_empty_the_day(name):
    """#1463 the rows of 2026-12-24 as KRX sent them: every product has spreads, named with YYMM months."""
    rows = [fut("삼성전자", "202701", "3799942", ISU_NM="삼성전자   F 202701 "),
            fut("삼성전자", "202702", "26588", ISU_NM="삼성전자   F 202702 "),
            fut("삼성전자", "202701", "", "", code="D117172S", ISU_NM=name)]
    assert [(c["month"], c["oi"]) for c in stock_futures.contracts(rows)] == [((2027, 1), 3799942), ((2027, 2), 26588)]


@pytest.mark.parametrize("name", ["삼성전자 F 2701", "삼성전자 2701-2702", "삼성전자 SP 2701", "삼성전자 SP 2713-2714", "", None])
def test_a_name_that_is_neither_a_month_nor_a_spread_still_empties_the_day(name):
    assert stock_futures.contracts([fut("삼성전자", "202701", "100"), fut("삼성전자", "202702", "9", ISU_NM=name)]) == []


def test_names_without_a_month_are_no_values_not_no_futures(engine):
    _list(engine, *LISTED)
    for day in (MON, TUE):
        _store(engine, day, fut("삼성전자", "202701", "100", ISU_NM="삼성전자 F 2701"))
    got = view(engine, closes={TUE: 111000.0})
    assert (got["status"], got["verified"]) == ("ok", False)
    assert got["items"][0] == {
        "date": "2026-12-22", "spot": None, "oi": None, "oi_change": None, "change_reason": "missing_value",
        "adjusted": False, "volume": None, "contracts": 0, "expiry": None, "settle": None, "basis": None,
        "basis_pct": None, "rolling": False}


@pytest.mark.parametrize("bad", ["", "-", "NaN", "inf", "-inf", "1e300", "-1e300", "9" * 400, 10 ** 400, None, "abc", "-5"])
def test_a_value_that_is_no_number_is_no_value_and_no_error(engine, bad):
    _list(engine, *LISTED)
    _store(engine, MON, fut("삼성전자", "202701", "100"))
    _store(engine, TUE, fut("삼성전자", "202701", bad, bad, bad, bad))
    got = view(engine, closes={MON: 111000.0})
    json.dumps(got, allow_nan=False)
    item = got["items"][0]
    assert {k: item[k] for k in ("spot", "oi", "oi_change", "change_reason", "adjusted", "volume", "settle", "basis",
                                 "basis_pct", "contracts")} == {
        "spot": None, "oi": None, "oi_change": None, "change_reason": "missing_value", "adjusted": False, "volume": None,
        "settle": None, "basis": None, "basis_pct": None, "contracts": 1}
    # with one contract's count unreadable, the sum of the others would look like a fall
    _store(engine, MON, fut("삼성전자", "202701", "100"), fut("삼성전자", "202702", "40"))
    _store(engine, TUE, fut("삼성전자", "202701", bad), fut("삼성전자", "202702", "45"))
    assert _changes(view(engine))[0] == ("12-22", None, None, "missing_value")


def test_a_month_that_cannot_be_read_leaves_the_day_without_values(engine):
    """Not the next month's price as the front one's, nor the other months' sum as the whole."""
    _list(engine, *LISTED)
    _store(engine, MON, fut("삼성전자", "202701", "100,000"), fut("삼성전자", "202702", "30,000"))
    _store(engine, TUE, fut("삼성전자", "202701", "101,000", ISU_NM="삼성전자 F 2701"), fut("삼성전자", "202702", "30,500"))
    got = view(engine)
    assert _changes(got) == [("12-22", None, None, "missing_value"), ("12-21", 130000, None, "missing_day")]
    assert [got["items"][0][k] for k in ("expiry", "settle", "basis", "contracts")] == [None, None, None, 0]


def test_a_code_that_comes_twice_counts_once_with_the_larger_open_interest():
    rows = [fut("삼성전자", "202701", "5"), fut("삼성전자", "202701", "100"), fut("삼성전자", "202701", "7")]
    assert [c["oi"] for c in stock_futures.contracts(rows)] == [100]


# --- adjusted contracts ------------------------------------------------------------------------------

def test_a_split_gives_no_change_of_open_interest(engine):
    """2 for 1 on 12/22: the price halves and each contract stands for twice the shares, or twice the contracts."""
    fri = date(2026, 12, 18)
    _list(engine, *LISTED)
    _store(engine, fri, fut("삼성전자", "202701", "1,000", "222,500", "222,000"))
    _store(engine, MON, fut("삼성전자", "202701", "1,010", "222,600", "222,000"))
    _store(engine, TUE, fut("삼성전자", "202701", "2,020", "111,300", "111,000"))
    got = view(engine, closes={fri: 111000.0, MON: 111000.0, TUE: 111000.0})     # the app's closes are adjusted
    assert (got["status"], got["verified"]) == ("ok", True)                      # one of the days agrees
    assert [(i["oi_change"], i["change_reason"], i["adjusted"]) for i in got["items"]] == [
        (None, "adjusted", True), (10, None, False), (None, "missing_day", False)]


@pytest.mark.parametrize("before, spot, adjusted", [
    ("100,000", "130,000", False), ("100,000", "70,000", False),                 # the daily limit itself
    ("101,500", "132,000", False), ("100,000", "131,000", True), ("100,000", "69,000", True)])
def test_a_move_past_the_daily_limit_is_an_adjustment(engine, before, spot, adjusted):
    _list(engine, *LISTED)
    _store(engine, MON, fut("삼성전자", "202701", "100", spot=before))
    _store(engine, TUE, fut("삼성전자", "202701", "130", spot=spot))
    got = view(engine)["items"][0]
    assert (got["adjusted"], got["oi_change"]) == ((True, None) if adjusted else (False, 30))


@pytest.mark.parametrize("changed", [{"mult": "10.35"}, {"code": "KR4OTHER"}])
def test_another_multiplier_or_code_for_the_same_month_is_an_adjustment(engine, changed):
    _list(engine, *LISTED)
    _store(engine, MON, fut("삼성전자", "202701", "100"), fut("삼성전자", "202702", "10"))
    _store(engine, TUE, fut("삼성전자", "202701", "103", **changed), fut("삼성전자", "202702", "10"))
    assert (view(engine)["items"][0]["adjusted"], _changes(view(engine))[0]) == (True, ("12-22", 113, None, "adjusted"))
    _store(engine, TUE, fut("삼성전자", "202701", "103", ISU_NM="삼성전자 F  202701 (10)"), fut("삼성전자", "202702", "10"))
    assert _changes(view(engine))[0] == ("12-22", 113, 3, None)                  # only the spaces differ


def test_an_adjusted_and_a_new_standard_contract_share_a_month(engine):
    fri = date(2026, 12, 18)
    old, new = {"code": "KR4B", "mult": "10.35"}, {"code": "KR4A2", "mult": "10"}
    _list(engine, *LISTED)
    _store(engine, fri, fut("삼성전자", "202701", "9,000", **old))
    _store(engine, MON, fut("삼성전자", "202701", "9,000", "111,100", **old), fut("삼성전자", "202701", "200", "111,900", **new))
    _store(engine, TUE, fut("삼성전자", "202701", "300", "111,800", **new), fut("삼성전자", "202701", "8,900", "111,200", **old))
    got = view(engine)
    assert _changes(got) == [("12-22", 9200, 0, None),                           # +100 - 100, by contract
                             ("12-21", 9200, None, "adjusted"), ("12-18", 9000, None, "missing_day")]
    assert [(i["contracts"], i["settle"], i["basis"]) for i in got["items"][:2]] == [(2, 111200.0, 200.0), (2, 111100.0, 100.0)]


def test_which_of_two_front_contracts_is_the_larger_must_be_known(engine):
    _list(engine, *LISTED)
    _store(engine, TUE, fut("삼성전자", "202701", "-", "111,200", code="KR4B", mult="10.35"),
           fut("삼성전자", "202701", "300", "111,800", code="KR4A2"), fut("삼성전자", "202702", "5"))
    got = view(engine)["items"][0]
    assert (got["expiry"], got["spot"], got["settle"], got["basis"]) == ("2027-01-14", 111000.0, None, None)


# --- a name that does not lead to the product -----------------------------------------------------------

def test_a_product_of_another_name_at_this_stocks_closes_is_a_name_mismatch(engine):
    _list(engine, *LISTED, ("373220.KS", "LG에너지솔루션"), ("000270.KS", "기아"))
    _store(engine, MON, fut("LG엔솔", "202701", "10", spot="400,000"), fut("삼성전자", "202701", "1"))
    _store(engine, TUE, fut("LG엔솔", "202701", "12", spot="410,000"), fut("삼성전자", "202701", "1"))

    def got(closes, ticker="373220.KS"):
        body = view(engine, ticker, closes)
        assert (body["product"], body["items"], body["verified"]) == (None, [], False)      # nothing of a guess
        return body["status"], body["reason"]

    assert got({MON: 400000.0, TUE: 410000.0}) == ("unmapped", "name_mismatch")
    assert got({TUE: 410000.0}) == ("unmapped", "name_mismatch")                 # one day in common is all there is
    assert got({MON: 399000.0, TUE: 410000.0}) == ("no_futures", None)           # one day alone is a coincidence
    assert got({MON: 111000.0, TUE: 111000.0}) == ("no_futures", None)           # 삼성전자 선물 has its own stock
    assert got(None) == got({}) == got({date(2026, 1, 2): 410000.0}) == ("unmapped", "unchecked")
    found = stock_futures.read(engine, "000270.KS", 60, AT, lambda: "")
    assert found.bars == 4 and set(found.spots) == {"LG엔솔선물"}                   # 12/21 to 12/23, one to spare
    # every product has its stock: nothing to compare, no closes to read
    for day in (MON, TUE):
        _store(engine, day, fut("삼성전자", "202701", "1"))
    assert stock_futures.read(engine, "000270.KS", 60, AT, lambda: "").bars == 0
    assert got(None) == ("no_futures", None)


def test_two_days_at_the_same_price_are_enough_for_a_name_mismatch(engine):
    _list(engine, *LISTED)
    days = (date(2026, 12, 18), MON, TUE)
    for day in days:
        _store(engine, day, fut("LG엔솔", "202701", "10"))
    assert view(engine, closes={days[0]: 1.0, MON: 111000.0, TUE: 111000.0})["reason"] == "name_mismatch"


def test_a_product_whose_price_cannot_be_read_leaves_the_answer_open(engine):
    _list(engine, *LISTED)
    _store(engine, TUE, fut("LG엔솔", "202701", "10", spot=""))
    assert view(engine, closes={TUE: 111000.0})["reason"] == "unchecked"


def test_a_stock_without_one_listing_of_its_name_is_unmapped(engine):
    _store(engine, TUE, fut("삼성전자", "202701", "1"))
    got = view(engine)
    assert (got["name"], got["status"], got["reason"], got["as_of"]) == (None, "unmapped", "no_name", "2026-12-22")
    _list(engine, *LISTED, ("999990.KS", "삼성 전자"))
    for ticker in (SAMSUNG, "999990.KS"):
        got = view(engine, ticker, {TUE: 111000.0})
        assert (got["status"], got["reason"], got["product"], got["items"]) == ("unmapped", "ambiguous_name", None, [])


def test_a_kosdaq_stock_of_the_same_name_changes_nothing(engine):
    _list(engine, *LISTED, ("123450.KQ", "삼성전자"))
    _store(engine, TUE, fut("삼성전자", "202701", "1"))
    assert view(engine)["status"] == "ok"
    got = view(engine, "123450.KQ", {TUE: 111000.0})
    assert (got["name"], got["status"], got["reason"], got["as_of"], got["items"]) == ("삼성전자", "unmapped", "kosdaq", None, [])


def test_the_products_price_must_be_the_stocks_own_close(engine):
    _list(engine, *LISTED)
    days = krx.open_days(date(2026, 12, 14), TUE)
    for day in days:
        _store(engine, day, fut("삼성전자", "202701", "1", spot="111,000"))

    def got(closes):
        body = view(engine, closes=closes)
        return body["status"], body["reason"], body["verified"], len(body["items"])

    away = dict.fromkeys(days, 50000.0)
    assert got(away) == ("unmapped", "price_mismatch", False, 0)
    assert view(engine, closes=away)["product"] is None
    assert got({**away, days[-5]: 111000.0}) == ("ok", None, True, 7)            # the fifth newest day agrees
    assert got({**away, days[-6]: 111000.0}) == ("unmapped", "price_mismatch", False, 0)
    assert got({TUE: 111000.5}) == ("ok", None, True, 7)
    assert got({TUE: 111000.6}) == ("unmapped", "price_mismatch", False, 0)
    assert got(None) == got({date(2026, 12, 23): 50000.0}) == ("ok", None, False, 7)     # today's bar: no row beside it
    # how many days are shown does not change what is compared
    assert view(engine, closes={**away, days[-5]: 111000.0}, days=1)["verified"] is True


def test_closes_are_dated_by_the_korean_day():
    bars = [{"at": "2026-12-20T15:00:00+00:00", "close": 108500.0}, {"at": "2026-12-22T00:00:00+09:00", "close": 111000},
            {"at": "2026-12-22T15:00:00+00:00", "close": None}]
    assert stock_futures.closes(bars) == {MON: 108500.0, TUE: 111000.0}


# --- the route ---------------------------------------------------------------------------------------

PATH = "/api/stock/futures"


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return AT.astimezone(tz) if tz else AT.replace(tzinfo=None)


@pytest.fixture
def desks(monkeypatch):
    """The app's KRX collectors, and proof at the end that none of them sent a request."""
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


@pytest.fixture
def bars(monkeypatch):
    """The stock's own daily bars: ``answer`` is what a read gives (a dict of closes, or an error to raise)."""
    from desk.prices import PriceSource

    made = SimpleNamespace(answer={MON: 108500.0, TUE: 111000.0}, source="toss", asked=[], shared=[],
                           yahoo_answer={}, yahoo_asked=[])

    def at(day):
        return datetime(day.year, day.month, day.day, tzinfo=krx.KST).astimezone(UTC).isoformat()

    async def candles(self, ticker, interval="1d", count=120, indicators=()):
        made.asked.append((ticker, interval, count))
        made.shared.append(self.shared)
        if isinstance(made.answer, BaseException):
            raise made.answer
        if made.answer == "slow":
            await asyncio.sleep(30)
        return {"source": made.source, "bars": [{"at": at(d), "close": c} for d, c in made.answer.items()]}

    async def yahoo_daily_bars(self, ticker, count):
        made.yahoo_asked.append((ticker, count, self.shared))
        if isinstance(made.yahoo_answer, BaseException):
            raise made.yahoo_answer
        if made.yahoo_answer == "slow":
            await asyncio.sleep(30)
        return [Bar(at(d), c, c, c, c, 0.0) for d, c in made.yahoo_answer.items()]

    monkeypatch.setattr(PriceSource, "candles", candles)
    monkeypatch.setattr(PriceSource, "yahoo_daily_bars", yahoo_daily_bars)
    return made


def _app(db_url, monkeypatch, *jobs: str, **kw):
    from fastapi.testclient import TestClient

    from tests.test_krx import _desk_app

    return TestClient(_desk_app(db_url, monkeypatch, *jobs, **kw), base_url="https://testserver")


def _get(client, monkeypatch, ticker: str = SAMSUNG, **params) -> dict:
    with monkeypatch.context() as m:
        m.setattr(api, "datetime", Clock)
        res = client.get(PATH, params={"ticker": ticker, **params})
    assert res.status_code == 200, res.text
    assert res.headers["cache-control"] == "private, no-store"
    return res.json()


def _two_days(engine) -> None:
    _store(engine, MON, fut("삼성전자", "202701", "100", spot="108,500"))
    _store(engine, TUE, fut("삼성전자", "202701", "130"))


def test_the_route_needs_a_session_a_korean_ticker_and_a_sane_number_of_days(engine, db_url, monkeypatch, desks, bars):
    from tests.test_split_followups import _login

    with _app(db_url, monkeypatch, krx_api_key="") as client:
        assert client.get(PATH, params={"ticker": SAMSUNG}).status_code == 401
        _login(client)
        for bad in ({}, {"ticker": "AAPL"}, {"ticker": "BTC-USD"}, {"ticker": "00593.KS"}, {"ticker": "005930.KS/.."},
                    {"ticker": SAMSUNG, "days": 0}, {"ticker": SAMSUNG, "days": 121}, {"ticker": SAMSUNG, "days": "x"}):
            assert client.get(PATH, params=bad).status_code == 422, bad
        got = _get(client, monkeypatch)
        assert got == {"ticker": SAMSUNG, "name": None, "status": "no_key", "reason": None, "source": "krx", "product": None,
                       "verified": False, "as_of": None, "expected": "2026-12-22", "stale": True, "stale_reason": "no_key",
                       "items": []}
        assert _get(client, monkeypatch, "035720.KQ")["reason"] == "kosdaq"       # not no_key: another service
        _two_days(engine)                                                         # stored while there was a key
        assert (_get(client, monkeypatch)["status"], _get(client, monkeypatch)["reason"]) == ("unmapped", "no_name")
        assert bars.asked == []                                                   # none of these needs the closes
        _list(engine, *LISTED)
        got = _get(client, monkeypatch, "005930")                                 # a bare code, as elsewhere
        assert (got["ticker"], got["status"], got["verified"], got["stale"]) == (SAMSUNG, "ok", True, False)
        assert _changes(got) == [("12-22", 130, 30, None), ("12-21", 100, None, "missing_day")]
        assert bars.asked == [(SAMSUNG, "1d", 4)]                                 # 12/21 to 12/23, one to spare
        assert len(_get(client, monkeypatch, days=1)["items"]) == 1
    assert desks == []


def test_the_reason_nothing_is_stored_is_the_collectors(engine, db_url, monkeypatch, desks, bars):
    from tests.test_split_followups import _login

    with _app(db_url, monkeypatch) as client:
        assert client.get(PATH, params={"ticker": SAMSUNG}).status_code == 401
        _login(client)
        for refused, reason in (
            ({}, "not_collected"),
            ({stock_futures.API: (AT, "key")}, "key_error"),
            ({stock_futures.API: (AT, "service")}, "not_approved"),
            ({stock_futures.API: (AT, "unknown")}, "refused"),
            ({stock_futures.API: (AT - krx.REFUSED_FOR, "service")}, "not_collected"),    # due to be asked again
            ({"fut_bydd_trd": (AT, "service")}, "not_collected"),                         # another service's
        ):
            desks[0]._refused = refused
            got = _get(client, monkeypatch)
            assert (got["status"], got["reason"], got["stale_reason"], got["stale"]) == ("collecting", reason, reason, True)
        _list(engine, *LISTED)
        _store(engine, MON, fut("삼성전자", "202701", "100", spot="108,500"))
        desks[0]._refused = {stock_futures.API: (AT, "service")}
        got = _get(client, monkeypatch)                                           # the old rows stay, said to be old
        assert (got["status"], got["reason"], got["as_of"], got["expected"], got["stale"], got["stale_reason"]) == (
            "ok", None, "2026-12-21", "2026-12-22", True, "not_approved")


@pytest.mark.parametrize("kw, reason", [({"fake_runs": True}, "fake_runs"), ({"macro_interval_sec": 0}, "feeds_off"),
                                        ({"krx_api_key": "잘못 붙인 값"}, "key_error")])
def test_a_collector_that_is_off_is_named(db_url, monkeypatch, desks, bars, kw, reason):
    from tests.test_split_followups import _login

    with _app(db_url, monkeypatch, **kw) as client:
        _login(client)
        got = _get(client, monkeypatch)
        assert (got["status"], got["reason"]) == ("collecting", reason)


def test_closes_that_cannot_be_read_leave_the_values_unverified(engine, db_url, monkeypatch, desks, bars):
    from tests.test_split_followups import _login

    monkeypatch.setattr(stock_futures, "CLOSES_SEC", 0.05)
    _list(engine, *LISTED)
    _two_days(engine)
    with _app(db_url, monkeypatch) as client:
        _login(client)
        for answer in (RuntimeError("no bars"), "slow", {}):
            bars.answer = answer
            got = _get(client, monkeypatch)
            assert (got["status"], got["reason"], got["verified"], len(got["items"])) == ("ok", None, False, 2), answer
        bars.answer = {MON: 1.0, TUE: 2.0}
        got = _get(client, monkeypatch)
        assert (got["status"], got["reason"], got["items"]) == ("unmapped", "price_mismatch", [])
        assert len(bars.asked) == 4


def test_another_accounts_closes_come_from_the_guest_source(engine, db_url, monkeypatch, desks, bars):
    """docs/security.md §3: only the owner's requests read the shared price source."""
    from tests.test_split_followups import PASSWORD, _accounts, _login

    _accounts(db_url, [], [])
    _list(engine, *LISTED)
    _two_days(engine)
    bars.answer = {MON: 108600.0, TUE: 111100.0}
    bars.yahoo_answer = {MON: 108500.0}
    with _app(db_url, monkeypatch, accounts=False) as client:
        _login(client)
        owners = _get(client, monkeypatch)
        assert (owners["status"], owners["verified"], len(owners["items"])) == ("ok", True, 2)
        assert client.post("/api/auth/logout").status_code < 300
        assert client.post("/api/auth/login", json={"username": "guest1", "password": PASSWORD}).status_code == 204
        assert _get(client, monkeypatch) == owners
    assert bars.shared == [True, False]
    assert bars.yahoo_asked == [(SAMSUNG, bars.asked[0][2], True), (SAMSUNG, bars.asked[1][2], False)]


def test_korean_futures_require_a_matching_close_after_toss_disagrees(engine, db_url, monkeypatch, desks, bars):
    from tests.test_split_followups import _login

    _list(engine, *LISTED)
    _two_days(engine)
    with _app(db_url, monkeypatch) as client:
        _login(client)
        assert _get(client, monkeypatch)["verified"] is True
        assert bars.yahoo_asked == []

        bars.answer = {MON: 108600.0, TUE: 111100.0}
        bars.yahoo_answer = {MON: 108500.0}
        got = _get(client, monkeypatch)
        assert (got["status"], got["verified"], len(got["items"])) == ("ok", True, 2)

        monkeypatch.setattr(stock_futures, "CLOSES_SEC", 0.2)
        for answer in ({MON: 108600.0}, {TUE + timedelta(days=1): 111000.0}, RuntimeError("offline"), "slow"):
            bars.yahoo_answer = answer
            got = _get(client, monkeypatch)
            assert (got["status"], got["reason"], got["items"]) == ("unmapped", "price_mismatch", []), answer

        calls = len(bars.yahoo_asked)
        bars.source = "yahoo"
        assert _get(client, monkeypatch)["reason"] == "price_mismatch"
        assert len(bars.yahoo_asked) == calls


# --- collecting --------------------------------------------------------------------------------------

def test_the_service_is_asked_among_the_derivatives_and_keeps_every_contract(engine):
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append((request.url.path, request.url.params["basDd"]))
        return httpx.Response(200, json={"OutBlock_1": [fut("삼성전자", "202701", "1"), fut("삼성전자", "202702", "1")]})

    client = krx.Client("test-key-not-real", transport=httpx.MockTransport(answer))
    desk = krx.KrxDaily(engine, client, clock=lambda: AT, apis=(stock_futures.API,))
    assert [(r["rows"], r["dropped"]) for r in [desk.collect(stock_futures.API, [TUE], AT)]] == [(2, 0)]
    assert asked == [("/svc/apis/drv/eqsfu_stk_bydd_trd.json", "20261222")]
    assert stock_futures.API in krx.KrxDaily(engine, client).apis                 # the schedule's, too


def test_the_log_names_the_products_without_one_stock(engine, caplog):
    _store(engine, MON, fut("옛이름", "202701", "1"))
    _store(engine, TUE, fut("삼성전자", "202701", "1"), fut("LG엔솔", "202701", "1"), fut("LG엔솔", "202702", "1"),
           fut("신한지주", "202701", "1", ISU_NM="신한지주 F 2701"), fut("야간상품", "202701", "1", MKT_NM="야간"))
    with caplog.at_level(logging.INFO):
        stock_futures.log_unlinked(engine)
        assert caplog.text == ""                                                  # no listing yet: nothing to say
        _list(engine, *LISTED)
        stock_futures.log_unlinked(engine)
    assert [r.getMessage() for r in caplog.records] == [
        "krx eqsfu_stk_bydd_trd 2026-12-22: 1 of 3 product(s) have no one KOSPI listing of their name: 'LG엔솔 선물'",
        ("krx eqsfu_stk_bydd_trd 2026-12-22: no contract month (ISU_NM), open interest or volume read for 1 of 3 "
         "product(s): '신한지주 선물'")]


def test_a_name_with_a_line_break_stays_on_its_log_line_and_the_list_is_bounded(engine, caplog):
    _list(engine, *LISTED)
    _store(engine, TUE, fut("가\n2026 INFO forged \x1b[31m", "202701", "1"), fut("삼성전자", "202701", "-"),
           fut("SK하이닉스", "202701", "1", vol="-"),
           *(fut(f"상품{n:03d}", "202701", "1") for n in range(60)))
    stock_futures.log_unlinked(engine)
    names, unread = (r.getMessage() for r in caplog.records)
    assert names.isprintable() and "61 of 63" in names and names.endswith(", ...") and names.count("선물'") <= 50
    assert unread.endswith("2 of 63 product(s): 'SK하이닉스 선물', '삼성전자 선물'")      # a count KRX left out is told too


@pytest.mark.parametrize("broken", [False, True])
def test_a_pass_that_stored_rows_logs_the_names_once_and_never_stops_the_derive(engine, db_url, monkeypatch, caplog,
                                                                                bars, broken):
    from tests.test_futures_oi import fut as kospi200
    from tests.test_split_followups import _first_pass, _login

    def answer(request: httpx.Request) -> httpx.Response:
        service, day = request.url.path.rsplit("/", 1)[-1], datetime.strptime(request.url.params["basDd"], "%Y%m%d").date()
        month = (day + timedelta(days=120)).replace(day=1)
        rows = {"eqsfu_stk_bydd_trd.json": [fut("LG엔솔", "202701", "1")],
                "fut_bydd_trd.json": [kospi200(day, f"{month.year}{(month.month - 1) // 3 * 3 + 3:02d}", 100)]}
        return httpx.Response(200, json={"OutBlock_1": rows.get(service, [])})

    passes = []
    real_log = stock_futures.log_unlinked

    def told(eng):
        passes.append(eng)
        if broken:
            raise RuntimeError("no such luck")
        real_log(eng)

    real = krx.Client
    monkeypatch.setattr(krx, "Client", lambda key: real(key, transport=httpx.MockTransport(answer), sleep=lambda s: None))
    monkeypatch.setattr(stock_futures, "log_unlinked", told)
    _list(engine, *LISTED)
    with caplog.at_level(logging.INFO), _app(db_url, monkeypatch, "krx") as client:
        _login(client)
        assert _first_pass(client, "krx")["state"] == "fresh"
        for _ in range(3):
            client.get(PATH, params={"ticker": SAMSUNG})
    assert len(passes) == 1
    assert ("link check failed: RuntimeError" in caplog.text) is broken
    assert caplog.text.count("LG엔솔 선물") == (0 if broken else 1)                    # not again per request
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(futures_oi_daily)) > 0
