"""#483: well-known funds' 13F holdings - parsing, amendments, 13F-NT, the quarter-on-quarter changes,
the deadlines, the safety limits and the API."""

import asyncio
import json
import threading
import time
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from desk import fred_credit, jobs, prewarm
from desk import funds13f as f13
from desk.api import create_app
from desk.auth import Auth
from desk.db import make_engine
from desk.settings import Settings
from tests.test_api import OWNER, PASSWORD, _client

NS = "http://www.sec.gov/edgar/document/thirteenf/informationtable"
FIXTURES = Path(__file__).parent / "fixtures"


def _table(rows: list[tuple]) -> bytes:
    """rows: (issuer, class, cusip, value, shares, put_call | None[, share type[, other managers]])."""
    items = "".join(
        f"<ns1:infoTable><ns1:nameOfIssuer>{r[0]}</ns1:nameOfIssuer><ns1:titleOfClass>{r[1]}</ns1:titleOfClass>"
        f"<ns1:cusip>{r[2]}</ns1:cusip><ns1:value>{r[3]}</ns1:value><ns1:shrsOrPrnAmt><ns1:sshPrnamt>{r[4]}</ns1:sshPrnamt>"
        f"<ns1:sshPrnamtType>{r[6] if len(r) > 6 else 'SH'}</ns1:sshPrnamtType></ns1:shrsOrPrnAmt>"
        + (f"<ns1:putCall>{r[5]}</ns1:putCall>" if r[5] else "")
        + "<ns1:investmentDiscretion>SOLE</ns1:investmentDiscretion>"
        + (f"<ns1:otherManager>{r[7]}</ns1:otherManager>" if len(r) > 7 and r[7] else "")
        + "</ns1:infoTable>"
        for r in rows)
    return f'<?xml version="1.0"?><ns1:informationTable xmlns:ns1="{NS}">{items}</ns1:informationTable>'.encode()


Q2 = _table([("ALPHABET INC", "CAP STK CL C", "02079K107", 5_000_000_000, 20_000_000, None),
             ("HILTON WORLDWIDE HLDGS INC", "COM", "43300A203", 3_000_000_000, 12_000_000, None),
             ("CANADIAN PAC KANS CITY LTD", "COM", "13646K108", 2_000_000_000, 25_000_000, None),
             ("BROOKFIELD CORP", "CL A LTD VT SH", "11271J107", 14_000_000_000, 300_000_000, None)])
Q3 = _table([("ALPHABET INC", "CAP STK CL C", "02079K107", 6_000_000_000, 15_000_000, None),
             ("ALPHABET INC", "CAP STK CL C", "02079K107", 1_000_000_000, 2_500_000, None),   # another manager's lot
             ("HILTON WORLDWIDE HLDGS INC", "COM", "43300A203", 4_000_000_000, 14_000_000, None),
             ("UBER TECHNOLOGIES INC", "COM", "90353T100", 2_348_000_000, 34_268_279, None),
             ("UBER TECHNOLOGIES INC", "COM", "90353T100", 100_000_000, 1_000_000, "Call"),
             ("BROOKFIELD CORP", "CL A LTD VT SH", "11271J107", 15_852_000_000, 300_000_000, None)])
STOCKS_Q3 = 7_000_000_000 + 4_000_000_000 + 2_348_000_000 + 15_852_000_000


def _cover(other_cik: str | None | bool = "0002000001", amendment: str | None = None) -> bytes:
    other = ("<otherManagersInfo><otherManager>" + (f"<cik>{other_cik}</cik>" if other_cik else "")
             + "<form13FFileNumber>028-99999</form13FFileNumber><name>Pershing Square Holdco, L.P.</name>"
             "</otherManager></otherManagersInfo>") if other_cik is not False else ""
    amend = f"<amendmentInfo><amendmentType>{amendment}</amendmentType></amendmentInfo>" if amendment else ""
    return (f'<?xml version="1.0"?><edgarSubmission xmlns="http://www.sec.gov/edgar/thirteenffiler">'
            f"<formData><coverPage>{amend}{other}</coverPage></formData></edgarSubmission>").encode()


def _subs(rows: list[tuple]) -> dict:
    """rows: (form, accession, filed, period)."""
    return {"filings": {"recent": {"form": [r[0] for r in rows], "accessionNumber": [r[1] for r in rows],
                                   "filingDate": [r[2] for r in rows], "reportDate": [r[3] for r in rows],
                                   "primaryDocument": ["primary_doc.xml"] * len(rows)}}}


def _index(*names: str) -> bytes:
    return json.dumps({"directory": {"item": [{"name": "primary_doc.xml"}, *({"name": n} for n in names)]}}).encode()


class FakeEdgar:
    def __init__(self, pages: dict):
        self.pages, self.asked = pages, []

    def fetch(self, url: str) -> bytes:
        self.asked.append(url)
        got = self.pages.get(url)
        if got is None:
            raise f13.FundsUnavailable("SEC 에 그 문서가 없습니다")
        if isinstance(got, Exception):
            raise got
        return got

    def json(self, url: str) -> dict:
        return json.loads(self.fetch(url))


def _archive(cik: str, acc: str) -> str:
    return f13.ARCHIVE_URL.format(cik=int(cik), acc=acc.replace("-", ""))


SUBS = f13.SUBMISSIONS_URL.format
PSQ, HOLDCO = "0001336528", "0002000001"
Q2_ACC, Q3_NT, HOLD_Q3 = "0001172661-26-000002", "0001172661-26-000003", "0009999999-26-000003"


def _pershing_pages() -> dict:
    """Pershing: Q2 13F-HR of its own, Q3 a 13F-NT reported by a holdco (as in 2026)."""
    pages = {
        SUBS(cik=PSQ): json.dumps(_subs([("13F-NT", Q3_NT, "2026-11-16", "2026-09-30"),
                                         ("13F-HR", Q2_ACC, "2026-08-14", "2026-06-30")])).encode(),
        _archive(PSQ, Q3_NT) + "primary_doc.xml": _cover(),
        SUBS(cik=HOLDCO): json.dumps(_subs([("13F-HR", HOLD_Q3, "2026-11-16", "2026-09-30")])).encode(),
        _archive(HOLDCO, HOLD_Q3) + "index.json": _index("infotable.xml"),
        _archive(HOLDCO, HOLD_Q3) + "infotable.xml": Q3,
        _archive(PSQ, Q2_ACC) + "index.json": _index("form13fInfoTable.xml"),
        _archive(PSQ, Q2_ACC) + "form13fInfoTable.xml": Q2,
    }
    for fund in f13.FUNDS:
        if fund.id != "pershing":
            pages[SUBS(cik=fund.cik)] = json.dumps(_subs([])).encode()
    return pages


TICKERS = {"02079K107": "GOOG", "43300A203": "HLT", "90353T100": "UBER", "11271J107": "BN", "13646K108": "CP"}


def _funds(pages=None, tmp_path=None, figi=None, search=None, **kw) -> f13.Funds:
    return f13.Funds(FakeEdgar(pages or _pershing_pages()), cache_dir=tmp_path,
                     figi=figi or (lambda cusips: {c: TICKERS.get(c) for c in cusips}),
                     search=search or (lambda name: None), today=lambda: date(2026, 11, 17), **kw)


# ------------------------------------------------------------------ parsing

def test_the_table_is_read_with_its_namespace_options_units_and_bond_rows():
    rows = f13.parse_info_table(Q3)
    assert len(rows) == 6 and rows[3] == {"name": "UBER TECHNOLOGIES INC", "title": "COM", "cusip": "90353T100",
                                          "put_call": None, "shares": 34_268_279, "share_type": "SH", "value": 2_348_000_000}
    assert rows[4]["put_call"] == "CALL"
    old = f13.parse_info_table(_table([("X", "COM", "000000000", 1234, 10, None)]), dollars=False)
    assert old[0]["value"] == 1_234_000                              # filed before 2023-01-03: thousands
    bond = f13.parse_info_table(_table([("X CONV NOTE", "NOTE 2.5%", "000000001", 5_000_000, 5_000_000, None, "PRN")]))
    assert bond[0]["share_type"] == "PRN"


def test_a_document_with_a_dtd_is_refused_and_the_root_is_read_from_the_first_tag():
    bomb = b'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x "xxxx">]><informationTable>&x;</informationTable>'
    with pytest.raises(f13.FundsUnavailable, match="DTD"):
        f13.parse_info_table(bomb)
    with pytest.raises(f13.FundsUnavailable):
        f13.cover(bomb)
    assert f13.root_name(Q3) == "informationTable" and f13.root_name(_cover()) == "edgarSubmission"


def test_lots_of_one_issuer_add_up_but_options_stay_apart():
    rows = f13.merge(f13.parse_info_table(Q3))
    goog = [r for r in rows if r["cusip"] == "02079K107"]
    assert len(goog) == 1 and goog[0]["shares"] == 17_500_000 and goog[0]["value"] == 7_000_000_000
    assert len([r for r in rows if r["cusip"] == "90353T100"]) == 2


def test_a_cover_page_gives_the_amendment_type_and_a_well_formed_other_manager():
    assert f13.cover(_cover(amendment="NEW HOLDINGS"))["amendment_type"] == "NEW HOLDINGS"
    assert f13.cover(_cover())["other"] == {"cik": HOLDCO, "name": "Pershing Square Holdco, L.P."}
    assert f13.cover(_cover("../../x"))["other"]["cik"] is None          # not a CIK: never put in a URL


# ------------------------------------------------------------------ comparing and words

def test_the_quarter_on_quarter_changes_weighted_over_stocks():
    cur = f13.merge(f13.parse_info_table(Q3))
    prev = f13.merge(f13.parse_info_table(Q2))
    rows = {(h["cusip"], h["put_call"]): h for h in f13.compare(cur, prev)}
    uber = rows[("90353T100", None)]
    assert uber["change"] == "new" and uber["change_shares"] == 34_268_279 and uber["prev_shares"] == 0
    assert uber["weight"] == round(100 * 2_348_000_000 / STOCKS_Q3, 2)       # the call's notional is not in the base
    assert rows[("90353T100", "CALL")]["weight"] is None
    assert rows[("02079K107", None)]["change"] == "decrease" and rows[("02079K107", None)]["change_shares"] == -2_500_000
    assert rows[("43300A203", None)]["change"] == "increase" and rows[("43300A203", None)]["change_pct"] == 16.7
    sold = rows[("13646K108", None)]
    assert sold["change"] == "sold" and sold["shares"] == 0 and sold["prev_shares"] == 25_000_000
    order = f13.compare(cur, prev)
    assert order[0]["cusip"] == "11271J107" and order[-1]["change"] == "sold"
    assert [h["put_call"] for h in order if h["change"] != "sold"][-1] == "CALL"        # options after the stocks
    unknown = f13.compare(cur, None)
    assert {h["change"] for h in unknown} == {None} and all(h["change_shares"] is None for h in unknown)


def test_amounts_read_in_korean_units():
    assert f13.won_style(2_348_000_000) == "23억 4,800만 달러"
    assert f13.won_style(950_000_000) == "9억 5,000만 달러"
    assert f13.won_style(15_852_000_000) == "158억 5,200만 달러"
    assert f13.won_style(40_000_000) == "4,000만 달러" and f13.won_style(123_456) == "12만 달러"
    assert f13.won_style(4_000) == "4,000 달러" and f13.won_style(-950_000_000) == "-9억 5,000만 달러"


def test_bonds_and_options_stay_out_of_the_share_wording():
    fund = f13.BY_ID["oaktree"]
    holdings = f13.compare(f13.merge(f13.parse_info_table(_table([
        ("X CONV NOTE", "NOTE", "000000001", 5_000_000, 5_000_000, None, "PRN"),
        ("Y CORP", "COM", "000000002", 1_000_000, 10_000, None)]))), [])
    head, bullets = f13.summary(fund, "2026Q3", holdings)
    assert "Y Corp" in head and "X Conv" not in " ".join(bullets)


# ------------------------------------------------------------------ deadlines

def test_quarters_deadlines_and_how_often_to_ask():
    assert f13.quarter_of(date(2026, 9, 30)) == "2026Q3" and f13.period_of("2026Q4") == date(2026, 12, 31)
    assert f13.previous_quarter("2026Q1") == "2025Q4"
    for bad in ("2026Q5", "26Q1", "１９９９Q1", "0000Q1"):
        with pytest.raises(ValueError):
            f13.period_of(bad)
    assert f13.due_date(date(2026, 9, 30)) == date(2026, 11, 16)            # 11-14 is a Saturday
    assert f13.due_date(date(2026, 3, 31)) == date(2026, 5, 15)
    assert f13.next_due(date(2026, 11, 17)) == date(2027, 2, 15)             # 2027-02-14 is a Sunday
    assert f13.next_due(date(2026, 10, 20)) == date(2026, 11, 16)
    assert f13.next_due(date(2026, 1, 10)) == date(2026, 2, 16)              # year boundary: Q4's deadline
    assert f13.check_every(date(2026, 11, 30)) == f13.WINDOW_EVERY_SEC        # 14 days after the deadline
    assert f13.check_every(date(2026, 12, 1)) == f13.DAILY_SEC                # 15 days after
    assert f13.check_every(date(2027, 2, 1)) == f13.WINDOW_EVERY_SEC         # 14 days before 2/15
    assert f13.check_every(date(2026, 4, 1)) == f13.DAILY_SEC


def test_filings_are_kept_per_period_in_filing_order_with_checked_accessions():
    got = f13.filings(_subs([("13F-HR/A", "0000000001-26-000003", "2026-09-01", "2026-06-30"),
                             ("13F-HR", "0000000001-26-000002", "2026-08-14", "2026-06-30"),
                             ("13F-HR", "0000000001-26-000001", "2026-05-15", "2026-03-31"),
                             ("13F-HR", "../../etc", "2026-05-15", "2025-12-31"),
                             ("SC 13G", "0000000001-26-000009", "2026-05-01", "2026-03-31")]))
    assert [f["accession"] for f in got["2026-06-30"]] == ["0000000001-26-000002", "0000000001-26-000003"]
    assert set(got) == {"2026-06-30", "2026-03-31"}


# ------------------------------------------------------------------ the desk's view

def test_a_13f_nt_is_followed_to_the_manager_that_reports_and_summarised(tmp_path):
    funds = _funds(tmp_path=tmp_path)
    assert funds.refresh() == len(f13.FUNDS)
    v = funds.view("pershing")
    assert v["quarter"] == "2026Q3" and v["form"] == "13F-NT" and v["filed_at"] == "2026-11-16"   # its own filing
    assert v["reported_by"] == {"name": "Pershing Square Holdco, L.P.", "cik": HOLDCO, "own_rows": False, "scope": None}
    assert v["prev_quarter"] == "2026Q2" and v["quarters"] == ["2026Q3", "2026Q2"]
    assert v["count"] == 4 and v["total_value"] == STOCKS_Q3 and v["options_value"] == 100_000_000
    uber = next(h for h in v["holdings"] if h["ticker"] == "UBER" and not h["put_call"])
    assert uber["shares"] == 34_268_279 and uber["value"] == 2_348_000_000 and uber["change"] == "new"
    assert v["summary"] == "빌 애크먼 퍼싱스퀘어 3분기 포트폴리오 — UBER 23억 4,800만 달러 신규 매수"
    assert v["bullets"][0].startswith("신규: UBER 34,268,279주(23억 4,800만 달러") and "전량 매도: CP" in v["bullets"]
    listed = next(r for r in funds.list()["funds"] if r["id"] == "pershing")
    assert listed["latest"]["quarter"] == "2026Q3" and listed["latest"]["top_new"][0]["ticker"] == "UBER"
    assert listed["latest"]["count"] == 4 and listed["next_due"] == "2027-02-15" and listed["error"] is None
    assert funds.changes(["UBER", "NVDA"])["items"] == {"UBER": [{"fund": "pershing", "name": "퍼싱스퀘어", "quarter": "2026Q3",
                                                                  "change": "new", "change_shares": 34_268_279,
                                                                  "shares": 34_268_279, "weight": uber["weight"]}]}
    # the tables are cached by accession: a new desk reads them from disk, not from the Archives
    offline = {k: (f13.FundsUnavailable("offline") if "Archives" in k and "primary_doc" not in k else v)
               for k, v in _pershing_pages().items()}
    again = _funds(pages=offline, tmp_path=tmp_path)
    again.refresh()
    assert again.view("pershing")["count"] == 4 and again.errors["pershing"] is None


def _berkshire(amendment: str) -> dict:
    cik, base, amend, prev = "0001067983", "0000950123-26-000001", "0000950123-26-000002", "0000950123-26-000000"
    pages = {SUBS(cik=f.cik): json.dumps(_subs([])).encode() for f in f13.FUNDS}
    pages[SUBS(cik=cik)] = json.dumps(_subs([("13F-HR/A", amend, "2026-12-01", "2026-09-30"),
                                             ("13F-HR", base, "2026-11-14", "2026-09-30"),
                                             ("13F-HR", prev, "2026-08-14", "2026-06-30")])).encode()
    pages[_archive(cik, amend) + "primary_doc.xml"] = _cover(other_cik=False, amendment=amendment)
    for acc, rows in ((base, [("APPLE INC", "COM", "037833100", 60_000_000_000, 300_000_000, None)]),
                      (amend, [("CHUBB LIMITED", "COM", "H1467J104", 6_700_000_000, 26_000_000, None)]),
                      (prev, [("APPLE INC", "COM", "037833100", 80_000_000_000, 400_000_000, None),
                              ("CHUBB LIMITED", "COM", "H1467J104", 5_000_000_000, 20_000_000, None)])):
        pages[_archive(cik, acc) + "index.json"] = _index("summary.xml", "infotable.xml")
        pages[_archive(cik, acc) + "summary.xml"] = _cover(other_cik=False)            # not the table: skipped
        pages[_archive(cik, acc) + "infotable.xml"] = _table(rows)
    return pages


def test_a_new_holdings_amendment_is_added_and_a_restatement_replaces(tmp_path):
    funds = _funds(pages=_berkshire("NEW HOLDINGS"), tmp_path=tmp_path / "a")
    funds.refresh()
    v = funds.view("berkshire")
    rows = {h["name"]: h for h in v["holdings"]}
    assert v["count"] == 2 and rows["CHUBB LIMITED"]["change"] == "increase"           # not "sold", not the only row
    assert v["form"] == "13F-HR/A" and v["filed_at"] == "2026-12-01"
    funds = _funds(pages=_berkshire("RESTATEMENT"), tmp_path=tmp_path / "b")
    funds.refresh()
    rows = {h["name"]: h for h in funds.view("berkshire")["holdings"]}
    assert rows["APPLE INC"]["change"] == "sold" and rows["CHUBB LIMITED"]["shares"] == 26_000_000


def test_a_failed_previous_quarter_leaves_the_changes_unknown_and_retries_soon(tmp_path):
    pages = _pershing_pages()
    pages[_archive(PSQ, Q2_ACC) + "index.json"] = f13.FundsUnavailable("SEC 응답 오류(HTTP 500)")
    funds = _funds(pages=pages, tmp_path=tmp_path)
    funds.refresh()
    v = funds.view("pershing")
    assert v["prev_quarter"] is None and {h["change"] for h in v["holdings"]} == {None}
    assert funds.errors["pershing"] and funds.next_delay() == f13.RETRY_SEC
    assert funds.changes(["UBER"])["items"] == {}


def test_a_failed_pass_keeps_the_last_answer_and_says_why(tmp_path):
    funds = _funds(tmp_path=tmp_path)
    funds.refresh()
    refused = f13.FundsUnavailable("SEC 가 연락처 없는 User-Agent 를 거절했습니다 — SEC_EDGAR_USER_AGENT 를 설정하세요")
    funds.edgar = FakeEdgar({k: refused for k in _pershing_pages()})
    assert funds.refresh() == 0
    row = next(r for r in funds.list()["funds"] if r["id"] == "pershing")
    assert row["latest"]["quarter"] == "2026Q3" and "User-Agent" in row["error"]
    assert funds.next_delay() == f13.RETRY_SEC
    assert funds.view("pershing")["count"] == 4                                    # still answered from memory


def test_an_nt_without_the_reporting_managers_cik_says_so_without_hammering(tmp_path):
    pages = _pershing_pages()
    pages[_archive(PSQ, Q3_NT) + "primary_doc.xml"] = _cover(other_cik=None)
    funds = _funds(pages=pages, tmp_path=tmp_path)
    funds.refresh()
    assert "운용사를 찾지 못했습니다(Pershing Square Holdco" in funds.errors["pershing"]
    assert funds.next_delay() != f13.RETRY_SEC                                     # a retry will not fix it
    asked = len(funds.edgar.asked)
    with pytest.raises(f13.FundsUnavailable):
        funds.view("pershing")
    assert len(funds.edgar.asked) == asked                                         # the failure is remembered


def test_the_table_file_is_found_by_its_root_and_an_empty_one_is_not_kept(tmp_path):
    pages = _pershing_pages()
    pages[_archive(HOLDCO, HOLD_Q3) + "infotable.xml"] = _table([])
    funds = _funds(pages=pages, tmp_path=tmp_path)
    funds.refresh()
    assert "비어 있습니다" in funds.errors["pershing"]
    assert not list(tmp_path.glob(f"table-{HOLD_Q3}.json"))


def test_a_quarter_not_filed_a_fund_never_read_or_another_fetch_running(tmp_path):
    funds = _funds(tmp_path=tmp_path)
    with pytest.raises(f13.FundsUnavailable):
        funds.view("pershing")                                                     # nothing read yet
    funds.refresh()
    with pytest.raises(f13.NotFiled):
        funds.view("pershing", "2025Q1")
    with pytest.raises(KeyError):
        funds.view("nobody")
    funds._views.clear()
    funds._latest.clear()
    held = threading.Event()
    done = threading.Event()

    def hold():
        with funds._fetching(wait=True):
            held.set()
            done.wait(5)

    t = threading.Thread(target=hold)
    t.start()
    held.wait(5)
    try:
        with pytest.raises(f13.FundsBusy):
            funds.view("pershing")                                                 # never queues behind SEC
    finally:
        done.set()
        t.join()


def test_a_class_share_ticker_from_figi_matches_the_desks_spelling(tmp_path):
    funds = _funds(tmp_path=tmp_path, figi=lambda cusips: {c: ("UBER/B" if c == "90353T100" else None) for c in cusips})
    funds.refresh()
    assert list(funds.changes(["UBER-B"])["items"]) == ["UBER-B"]
    assert list(funds.changes(["UBER.B"])["items"]) == ["UBER.B"]                  # keyed as asked


def test_the_edgar_client_paces_requests_refuses_redirects_and_names_a_missing_contact():
    slept, now = [], [100.0]
    ok = httpx.Response(200, content=b"{}", request=httpx.Request("GET", "https://data.sec.gov/a"))
    edgar = f13.Edgar(get=lambda url, headers: ok, agent=lambda: "app contact", clock=lambda: now[0],
                      sleep=lambda s: slept.append(round(s, 2)))
    edgar.fetch("https://data.sec.gov/a")
    edgar.fetch("https://data.sec.gov/b")
    assert slept == [f13.MIN_GAP_SEC]
    blocked = httpx.Response(403, content=b"<title>Your Request Originates from an Undeclared Automated Tool</title>",
                             request=httpx.Request("GET", "https://www.sec.gov/x"))
    with pytest.raises(f13.FundsUnavailable, match="SEC_EDGAR_USER_AGENT"):
        f13.Edgar(get=lambda url, headers: blocked, agent=lambda: "app").fetch("https://www.sec.gov/x")
    moved = httpx.Response(301, headers={"location": "https://elsewhere.example/"},
                           request=httpx.Request("GET", "https://www.sec.gov/x"))
    with pytest.raises(f13.FundsUnavailable, match="다른 주소"):
        f13.Edgar(get=lambda url, headers: moved, agent=lambda: "app").fetch("https://www.sec.gov/x")


def test_an_error_for_the_page_never_carries_remote_text():
    assert f13._short(KeyError("reportDate")) == "공시를 받지 못했습니다(KeyError)"
    assert f13._short(f13.FundsUnavailable("SEC 에 그 문서가 없습니다")) == "SEC 에 그 문서가 없습니다"


# ------------------------------------------------------------------ the API

def test_the_funds_api(db_url, monkeypatch):
    view = {"id": "pershing", "quarter": "2026Q3", "holdings": []}
    seen = []

    def fake_view(self, fund_id, quarter=None, wait=False, map_budget=0):
        seen.append((fund_id, quarter))
        if quarter == "2025Q1":
            raise f13.NotFiled("2025Q1 공시가 없습니다")
        if quarter == "2025Q2":
            raise f13.FundsBusy("다른 요청이 SEC 에서 공시를 받는 중입니다")
        if quarter == "2025Q3":
            raise RuntimeError("remote said: secret detail")
        return view

    monkeypatch.setattr(f13.Funds, "view", fake_view)
    with _client(db_url) as client:
        listed = client.get("/api/funds").json()
        assert [r["id"] for r in listed["funds"]] == [f.id for f in f13.FUNDS] and listed["funds"][0]["latest"] is None
        assert client.get("/api/funds/pershing?quarter=2026Q3").json() == view and seen == [("pershing", "2026Q3")]
        assert client.get("/api/funds/nobody").status_code == 404
        assert client.get("/api/funds/pershing?quarter=2026Q9").status_code == 422
        assert client.get("/api/funds/pershing?quarter=2025Q1").status_code == 404
        busy = client.get("/api/funds/pershing?quarter=2025Q2")
        assert busy.status_code == 503 and "받는 중" in busy.json()["detail"]
        odd = client.get("/api/funds/pershing?quarter=2025Q3")
        assert odd.status_code == 503 and "secret" not in odd.text
        assert client.get("/api/funds/changes?tickers=UBER,005930").json() == {"items": {}}
        assert client.get("/api/funds/changes?tickers=").status_code == 422
        assert client.get("/api/funds/changes?tickers=" + ",".join(f"T{i}" for i in range(31))).status_code == 422


def test_the_funds_api_is_closed_without_a_session(db_url):
    with _client(db_url, login=False) as client:
        for path in ("/api/funds", "/api/funds/pershing", "/api/funds/changes?tickers=UBER"):
            assert client.get(path).status_code == 401


def _gzip_transport(status: int, body: bytes) -> httpx.MockTransport:
    import gzip

    packed = gzip.compress(body)
    return httpx.MockTransport(lambda request: httpx.Response(
        status, content=packed, headers={"Content-Encoding": "gzip", "Content-Length": str(len(packed)),
                                         "Content-Type": "application/json"}))


def test_a_gzip_answer_is_decoded_once():
    # #483 production: the rebuilt response kept Content-Encoding: gzip on the decoded body -> DecodingError
    body = json.dumps(_subs([("13F-HR", Q2_ACC, "2026-08-14", "2026-06-30")])).encode()
    r = f13._capped_get(SUBS(cik=PSQ), {"User-Agent": "app"}, transport=_gzip_transport(200, body))
    assert r.content == body and "content-encoding" not in r.headers and r.json()["filings"]
    edgar = f13.Edgar(get=lambda url, headers: f13._capped_get(url, headers, transport=_gzip_transport(200, body)),
                      agent=lambda: "app")
    assert f13.filings(edgar.json(SUBS(cik=PSQ)))["2026-06-30"][0]["accession"] == Q2_ACC


def test_seconds_gzip_refusal_reads_as_the_missing_contact():
    page = b"<html><title>SEC.gov | Your Request Originates from an Undeclared Automated Tool</title></html>"
    edgar = f13.Edgar(get=lambda url, headers: f13._capped_get(url, headers, transport=_gzip_transport(403, page)),
                      agent=lambda: "app")
    with pytest.raises(f13.FundsUnavailable, match="SEC_EDGAR_USER_AGENT"):
        edgar.fetch(SUBS(cik=PSQ))


def test_an_answer_over_the_cap_is_refused(monkeypatch):
    monkeypatch.setattr(f13, "MAX_BYTES", 1000)
    big = httpx.MockTransport(lambda request: httpx.Response(200, content=b"x" * 5000))
    with pytest.raises(f13.FundsUnavailable, match="너무 커서"):
        f13._capped_get("https://www.sec.gov/x", {}, transport=big)


# ------------------------------------------------------------------ #512 foreign issuers (CINS) by name

ALCON_SEARCH = [
    {"ticker": "ALC 11/15/24 C82.5", "name": "November 24 Calls on ALC", "securityType2": "Option"},
    {"ticker": "ALC", "name": "ALCON INC", "securityType2": "Common Stock"},
    {"ticker": "ACL", "name": "ALCON INC", "securityType2": "Option"},
]


def test_a_foreign_issuer_is_matched_to_its_one_us_listing_by_name():
    assert f13.core_name("ALCON AG") == f13.core_name("Alcon Inc.") == "ALCON"
    assert f13.pick_listing("ALCON AG", ALCON_SEARCH) == "ALC"
    two = ALCON_SEARCH + [{"ticker": "ALCX", "name": "ALCON LTD", "securityType2": "Depositary Receipt"}]
    assert f13.pick_listing("ALCON AG", two) is None                          # two listings: no guess
    assert f13.pick_listing("ALCON VISION AG", ALCON_SEARCH) is None          # another name: no ticker
    assert f13.pick_listing("AG", ALCON_SEARCH) is None


def _alcon(value=1_000_000, shares=10):
    return {"cusip": "H01301128", "name": "ALCON AG", "value": value, "shares": shares, "change_shares": shares}


def test_the_search_runs_once_per_cins_only_in_the_refresh_pass(tmp_path):
    asked = []

    def search(name):
        asked.append(name)
        return "ALC"
    funds = _funds(tmp_path=tmp_path, figi=lambda cusips: {c: None for c in cusips}, search=search, sleep=lambda s: None)
    us = {"cusip": "90353T100", "name": "UBER TECHNOLOGIES INC", "value": 5, "shares": 1, "change_shares": 0}
    funds._map([_alcon(), us], 20)                                            # a page request: no search
    assert asked == [] and funds._tickers["H01301128"] is None
    funds._map([_alcon(), us], 20, f13.SEARCH_PER_PASS)                      # the refresh pass
    assert asked == ["ALCON AG"] and funds._tickers["H01301128"] == "ALC"
    assert "90353T100" not in funds._searched                                # a US CUSIP is never searched
    again = _funds(tmp_path=tmp_path, figi=lambda cusips: {}, search=search, sleep=lambda s: None)
    again._map([_alcon()], 20, f13.SEARCH_PER_PASS)
    assert asked == ["ALCON AG"] and again._tickers["H01301128"] == "ALC"    # kept on disk, not searched again


def test_no_listing_keeps_no_ticker_and_searches_are_spaced(tmp_path):
    slept = []
    funds = _funds(tmp_path=tmp_path, figi=lambda cusips: {c: None for c in cusips}, search=lambda name: None,
                   sleep=slept.append, clock=lambda: 100.0)
    nestle = {"cusip": "H57312649", "name": "NESTLE SA", "value": 9, "shares": 1, "change_shares": 0}
    funds._map([_alcon(), nestle], 20, f13.SEARCH_PER_PASS)
    assert funds._tickers["H01301128"] is None and funds._searched == {"H01301128", "H57312649"}
    assert slept == [f13.SEARCH_GAP_SEC]


# ------------------------------------------------------------------ #599 a 13F-NT naming its reporter without a CIK

OAK, BROOK = "0000949509", "0001001085"
OAK_Q2, OAK_NT, BROOK_Q3 = "0000949509-26-000005", "0001193125-26-464327", "0001193125-26-464328"
OAK_NT_COVER = (FIXTURES / "oaktree_13f_nt_2026q3_cover.xml").read_bytes()        # EDGAR, signature block left out
BROOK_COVER = (FIXTURES / "brookfield_13f_hr_2026q3_cover.xml").read_bytes()
# Brookfield's combination report: Oaktree Capital Management is sequence 7, Oaktree Fund Advisors 8
BROOK_TABLE = _table([("BROOKFIELD ASSET MANAGEMENT LTD", "COMMON STOCK", "113004105", 50_000_000_000, 1_000_000_000, None),
                      ("BROOKFIELD ASSET MANAGEMENT LTD", "COMMON STOCK", "113004105", 2_900_000_000, 65_000_000, None,
                       "SH", "5"),
                      ("TORM PLC", "CL A", "G89479102", 300_000_000, 20_000_000, None, "SH", "7"),
                      ("TORM PLC", "CL A", "G89479102", 10_000_000, 500_000, None, "SH", "1,7"),
                      ("QVC GROUP INC", "COM", "74915M100", 99_080_000, 7_190_400, None, "SH", " 7 "),
                      ("WESTERN DIGITAL CORP", "COM", "958102105", 50_000_000, 100_000, "Put", "SH", "7"),
                      ("FUND ADVISORS PICK", "COM", "000000000", 5_000_000, 1_000, None, "SH", "8"),
                      ("PUBLIC SECURITIES PICK", "COM", "111111111", 7_000_000, 2_000, None, "SH", "1")])
OAK_Q2_TABLE = _table([("TORM PLC", "CL A", "G89479102", 700_000_000, 40_000_000, None, "SH", "1,2"),
                       ("BAUSCH LOMB CORP", "COM", "071705107", 60_000_000, 4_000_000, None, "SH", "1,2")])


def _oaktree_pages(brook_cover: bytes = BROOK_COVER) -> dict:
    """Oaktree: Q2 13F-HR of its own, Q3 a 13F-NT naming Brookfield Corp by name and file number only."""
    pages = {k: v for k, v in _pershing_pages().items() if k != SUBS(cik=OAK)}
    pages.update({
        SUBS(cik=OAK): json.dumps(_subs([("13F-NT", OAK_NT, "2026-11-17", "2026-09-30"),
                                         ("13F-HR", OAK_Q2, "2026-08-14", "2026-06-30")])).encode(),
        _archive(OAK, OAK_NT) + "primary_doc.xml": OAK_NT_COVER,
        SUBS(cik=BROOK): json.dumps(_subs([("13F-HR", BROOK_Q3, "2026-11-17", "2026-09-30")])).encode(),
        _archive(BROOK, BROOK_Q3) + "primary_doc.xml": brook_cover,
        _archive(BROOK, BROOK_Q3) + "index.json": _index("61004.xml"),
        _archive(BROOK, BROOK_Q3) + "61004.xml": BROOK_TABLE,
        _archive(OAK, OAK_Q2) + "index.json": _index("infotable.xml"),
        _archive(OAK, OAK_Q2) + "infotable.xml": OAK_Q2_TABLE,
    })
    return pages


def test_the_oaktree_notice_names_brookfield_only_by_name_and_file_number():
    page = f13.cover(OAK_NT_COVER)
    assert page["file_number"] == "028-05050"                                       # Oaktree's own
    assert page["other"] == {"cik": None, "name": "Brookfield Corp"}
    assert [o["file_number"] for o in page["others"]] == ["028-14349", "028-17598", "028-17875"]
    assert f13.reporter_of(page["others"], f13.BY_ID["oaktree"].reporters) == (BROOK, "Brookfield Corp", True)
    assert f13.reporter_of(page["others"], ()) is None                              # no CIK and not known: not followed
    # a sub-adviser named later is never taken for the reporter; a CIK on the cover still wins as before
    assert f13.reporter_of(page["others"][1:], f13.BY_ID["oaktree"].reporters) is None
    assert f13.reporter_of(f13.cover(_cover())["others"], ()) == (HOLDCO, "Pershing Square Holdco, L.P.", False)


def test_a_combination_report_lists_the_managers_its_rows_are_tagged_with():
    page = f13.cover(BROOK_COVER)
    assert page["file_number"] == "028-14349" and len(page["included"]) == 8
    assert page["included"][7]["file_number"] == "028-05050" and page["included"][7]["name"].startswith("Oaktree Capital")
    assert [o["file_number"] for o in page["others"]] == ["028-05050", "028-21340"]   # cover list, not the summary's
    rows = f13.parse_info_table(BROOK_TABLE, managers={7})
    assert [(r["name"], r["shares"]) for r in rows] == [("TORM PLC", 20_000_000), ("TORM PLC", 500_000),
                                                        ("QVC GROUP INC", 7_190_400), ("WESTERN DIGITAL CORP", 100_000)]
    assert len(f13.parse_info_table(BROOK_TABLE)) == 8                              # no filter: every row


def test_oaktree_is_read_from_its_own_rows_of_brookfields_report(tmp_path):
    funds = _funds(pages=_oaktree_pages(), tmp_path=tmp_path)
    assert funds.refresh() == len(f13.FUNDS) and funds.errors["oaktree"] is None
    v = funds.view("oaktree")
    assert v["quarter"] == "2026Q3" and v["form"] == "13F-NT"
    assert v["reported_by"] == {"name": "Brookfield Corp", "cik": BROOK, "own_rows": True,
                                "scope": f13.BY_ID["oaktree"].reporters[0].scope}
    assert "Oaktree Fund Advisors 는 빼서" in v["reported_by"]["scope"]                # seq 8 is not Oaktree's 13F
    by = {(h["name"], h["put_call"]): h for h in v["holdings"]}
    assert set(by) == {("TORM PLC", None), ("QVC GROUP INC", None), ("WESTERN DIGITAL CORP", "PUT"),
                       ("BAUSCH LOMB CORP", None)}                                  # no Brookfield or other adviser rows
    assert by[("TORM PLC", None)]["shares"] == 20_500_000 and by[("TORM PLC", None)]["change"] == "decrease"
    assert by[("QVC GROUP INC", None)]["change"] == "new" and by[("BAUSCH LOMB CORP", None)]["change"] == "sold"
    assert v["prev_quarter"] == "2026Q2" and v["count"] == 2 and v["total_value"] == 310_000_000 + 99_080_000
    assert (tmp_path / f"table-{BROOK_Q3}-for-{OAK}-r{f13.SHARE_RULE}.json").exists()   # apart from a whole table
    assert not (tmp_path / f"table-{BROOK_Q3}.json").exists()
    offline = {k: (f13.FundsUnavailable("offline") if "Archives" in k and "primary_doc" not in k else v)
               for k, v in _oaktree_pages().items()}
    again = _funds(pages=offline, tmp_path=tmp_path)
    again.refresh()
    assert again.view("oaktree")["count"] == 2 and again.errors["oaktree"] is None


def test_a_report_that_does_not_list_the_fund_is_not_shown_as_its_holdings(tmp_path):
    cover = BROOK_COVER.replace(b"<form13FFileNumber>028-05050</form13FFileNumber>",
                                b"<form13FFileNumber>028-00001</form13FFileNumber>")
    funds = _funds(pages=_oaktree_pages(cover), tmp_path=tmp_path)
    funds.refresh()
    assert "이 기관 몫을 가려낼 수 없습니다" in funds.errors["oaktree"]
    assert funds.next_delay() != f13.RETRY_SEC                                       # not retried every half hour
    assert not any("61004.xml" in u for u in funds.edgar.asked)                      # the whole table never read


def test_a_reporter_amendment_for_other_advisers_leaves_the_funds_rows_as_they_were(tmp_path):
    pages = _oaktree_pages()
    amend, other = "0001193125-26-500001", "0001193125-26-500002"
    pages[SUBS(cik=BROOK)] = json.dumps(_subs([("13F-HR/A", other, "2026-12-02", "2026-09-30"),
                                               ("13F-HR/A", amend, "2026-12-01", "2026-09-30"),
                                               ("13F-HR", BROOK_Q3, "2026-11-17", "2026-09-30")])).encode()
    new_holdings = BROOK_COVER.replace(b"<coverPage>", b"<coverPage><amendmentInfo><amendmentType>NEW HOLDINGS"
                                                       b"</amendmentType></amendmentInfo>", 1)
    # one lists Oaktree among its managers but has only another adviser's rows; one does not list Oaktree at all
    pages[_archive(BROOK, amend) + "primary_doc.xml"] = new_holdings
    pages[_archive(BROOK, amend) + "index.json"] = _index("t.xml")
    pages[_archive(BROOK, amend) + "t.xml"] = _table([("SECRET PICK", "COM", "222222222", 9_000_000, 1, None, "SH", "2")])
    pages[_archive(BROOK, other) + "primary_doc.xml"] = new_holdings.replace(b"028-05050", b"028-00001")
    funds = _funds(pages=pages, tmp_path=tmp_path)
    funds.refresh()
    assert funds.errors["oaktree"] is None
    v = funds.view("oaktree")
    assert v["count"] == 2 and v["total_value"] == 310_000_000 + 99_080_000 and v["form"] == "13F-NT"
    assert not any(h["name"] == "SECRET PICK" for h in v["holdings"])


def test_a_new_share_rule_reads_the_reporters_table_again(tmp_path, monkeypatch):
    funds = _funds(pages=_oaktree_pages(), tmp_path=tmp_path)
    funds.refresh()
    assert funds.view("oaktree")["count"] == 2
    monkeypatch.setattr(f13, "SHARE_RULE", f13.SHARE_RULE + 1)
    again = _funds(pages=_oaktree_pages(), tmp_path=tmp_path)
    again.refresh()
    assert again.view("oaktree")["count"] == 2
    assert any(u.endswith("61004.xml") for u in again.edgar.asked)                   # not the old rule's cache
    assert (tmp_path / f"table-{BROOK_Q3}-for-{OAK}-r{f13.SHARE_RULE}.json").exists()
    same = _funds(pages=_oaktree_pages(), tmp_path=tmp_path)
    same.refresh()
    assert not any(u.endswith("61004.xml") for u in same.edgar.asked)                # the same rule: from disk


# ------------------------------------------------------------------ #1422 collector -> api sync

ALL_TICKERS = {
    **TICKERS,
    "037833100": "AAPL",
    "H1467J104": "CB",
    "G89479102": "TRMD",
    "74915M100": "QVCGA",
    "958102105": "WDC",
    "071705107": "BLCO",
    "78462F103": "SPY",
    "594918104": "MSFT",
    "67066G104": "NVDA",
}


def _all_funds_pages() -> dict:
    """SEC pages for all 6 funds: Pershing & Oaktree (13F-NT), Berkshire (13F-HR/A), and 3 others."""
    pages = _oaktree_pages()
    pages.update({k: v for k, v in _berkshire("NEW HOLDINGS").items()
                  if "0001067983" in k or "/1067983/" in k})
    extra = (
        ("0001350694", "SPDR S AND P 500 ETF", "78462F103", 10_000_000, 12_000_000),
        ("0001423053", "MICROSOFT CORP", "594918104", 1_000_000, 1_500_000),
        ("0001536411", "NVIDIA CORP", "67066G104", 2_000_000, 3_000_000),
    )
    for cik, name, cusip, q2_shares, q3_shares in extra:
        q2_acc, q3_acc = f"{cik}-26-000002", f"{cik}-26-000003"
        pages[SUBS(cik=cik)] = json.dumps(_subs([
            ("13F-HR", q3_acc, "2026-11-16", "2026-09-30"),
            ("13F-HR", q2_acc, "2026-08-14", "2026-06-30"),
        ])).encode()
        for acc, shares in ((q2_acc, q2_shares), (q3_acc, q3_shares)):
            pages[_archive(cik, acc) + "index.json"] = _index("infotable.xml")
            pages[_archive(cik, acc) + "infotable.xml"] = _table(
                [(name, "COM", cusip, shares * 100, shares, None)]
            )
    return pages


def _run_only_funds(monkeypatch) -> None:
    real = jobs.Jobs.run_forever

    async def only(self, name, step, retry, failed=None):
        if name == "funds":
            await real(self, name, step, retry, failed)
            return
        self.get(name).enabled = self.get(name).looped = True
        await asyncio.Event().wait()

    async def no_prewarm(*_args, **_kwargs):
        return None

    monkeypatch.setattr(jobs.Jobs, "run_forever", only)
    monkeypatch.setattr(prewarm, "run", no_prewarm)


def _split_app(db_url: str, role: str, **overrides):
    return create_app(Settings(
        database_url=db_url, role=role, fake_runs=False, fake_delay=0, macro_interval_sec=3600,
        score_interval_sec=0, report_every_days=0, morning_brief_at="off", broker="none", **overrides,
    ))


def _wait_job_fresh(client: TestClient, name: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = next(j for j in client.get("/api/status").json()["jobs"] if j["name"] == name)
        if job["state"] == "fresh":
            return job
        if job["state"] == "error":
            raise AssertionError(f"job {name} failed: {job}")
        time.sleep(0.05)
    raise AssertionError(f"job {name} did not become fresh in {timeout}s")


def test_split_collector_and_api_share_13f_without_sec_calls(db_url, tmp_path, monkeypatch):
    """#1422: an already-running api and a restarted api both see collector's 13F state without calling SEC."""
    cache_dir = tmp_path / "funds13f"
    monkeypatch.setattr(f13, "CACHE_DIR", cache_dir)
    monkeypatch.setattr(f13, "FIGI_GAP_SEC", 0.0)
    monkeypatch.setattr(f13, "SEARCH_GAP_SEC", 0.0)
    _run_only_funds(monkeypatch)

    class ForbiddenBaa10y:
        async def __call__(self):
            return None

    monkeypatch.setattr(fred_credit, "Baa10y", ForbiddenBaa10y)

    sec_calls_by_api: list[str] = []
    figi_calls_by_api: list[list[str]] = []

    class ForbiddenEdgar:
        def fetch(self, url: str) -> bytes:
            sec_calls_by_api.append(url)
            raise AssertionError(f"api must not call SEC: {url}")

        def json(self, url: str) -> dict:
            return json.loads(self.fetch(url))

    def forbidden_figi(cusips: list[str]) -> dict[str, str | None]:
        figi_calls_by_api.append(cusips)
        raise AssertionError(f"api must not call OpenFIGI: {cusips}")

    def forbidden_search(name: str) -> str | None:
        raise AssertionError(f"api must not call OpenFIGI search: {name}")

    pages = _all_funds_pages()

    # 1. Start api FIRST before collector has written anything.
    with monkeypatch.context() as api_patch:
        api_patch.setattr(f13, "Edgar", ForbiddenEdgar)
        api_patch.setattr(f13, "_openfigi", forbidden_figi)
        api_patch.setattr(f13, "_openfigi_search", forbidden_search)
        api_app = _split_app(db_url, "api")

    engine = make_engine(db_url)
    Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(OWNER, PASSWORD)
    engine.dispose()

    with TestClient(api_app, base_url="https://testserver") as api_client:
        assert api_client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD}).status_code == 204

        initial = api_client.get("/api/funds").json()
        assert [r["id"] for r in initial["funds"]] == [f.id for f in f13.FUNDS]
        assert all(r["latest"] is None for r in initial["funds"])
        assert api_client.get("/api/funds/pershing").status_code == 503
        assert api_client.get("/api/funds/changes?tickers=UBER").json() == {"items": {}}

        # 2. Start collector while api is still running; let its real `funds` job complete 6/6 refresh.
        with monkeypatch.context() as col_patch:
            col_patch.setattr(f13, "Edgar", lambda: FakeEdgar(pages))
            col_patch.setattr(f13, "_openfigi", lambda cusips: {c: ALL_TICKERS.get(c) for c in cusips})
            col_patch.setattr(f13, "_openfigi_search", lambda _name: None)
            collector_app = _split_app(db_url, "collector")

        with TestClient(collector_app, base_url="https://testserver") as collector_client:
            assert collector_client.post(
                "/api/auth/login", json={"username": OWNER, "password": PASSWORD}
            ).status_code == 204
            _wait_job_fresh(collector_client, "funds")

        assert (cache_dir / f13.STATE_FILE).exists()

        # 3. The SAME already-running api now serves all 6 funds without calling SEC or OpenFIGI.
        listed = api_client.get("/api/funds").json()
        assert listed["checked_at"] is not None
        by_id = {r["id"]: r for r in listed["funds"]}
        assert all(by_id[f.id]["latest"] is not None and by_id[f.id]["error"] is None for f in f13.FUNDS)
        assert by_id["pershing"]["latest"]["quarter"] == "2026Q3"
        assert by_id["pershing"]["latest"]["top_new"][0]["ticker"] == "UBER"
        assert by_id["oaktree"]["latest"]["quarter"] == "2026Q3"
        assert by_id["oaktree"]["latest"]["count"] == 2

        pershing = api_client.get("/api/funds/pershing")
        assert pershing.status_code == 200
        assert pershing.json()["reported_by"]["cik"] == HOLDCO
        assert pershing.json()["count"] == 4

        oaktree = api_client.get("/api/funds/oaktree")
        assert oaktree.status_code == 200
        assert oaktree.json()["reported_by"]["own_rows"] is True
        assert "Oaktree Fund Advisors" in oaktree.json()["reported_by"]["scope"]

        changes = api_client.get("/api/funds/changes?tickers=UBER,NVDA")
        assert changes.status_code == 200
        assert changes.json()["items"]["UBER"][0]["fund"] == "pershing"
        assert changes.json()["items"]["NVDA"][0]["fund"] == "duquesne"

        # Historical quarter view reads table-*.json + cusip_tickers.json without SEC or OpenFIGI.
        pershing_q2 = api_client.get("/api/funds/pershing?quarter=2026Q2")
        assert pershing_q2.status_code == 200
        assert pershing_q2.json()["quarter"] == "2026Q2"
        assert {h["ticker"] for h in pershing_q2.json()["holdings"]} >= {"GOOG", "HLT", "CP", "BN"}

        outlook = api_client.get("/api/macro/market-outlook", params={"market": "us"})
        assert outlook.status_code == 200
        body = outlook.json()
        assert body["sources"]["filings"]["status"] == "available"
        assert body["filings"][0]["holdings_status"] == "available"
        assert body["filings"][0]["quarter"] == "2026Q3"

        assert sec_calls_by_api == [] and figi_calls_by_api == []

    # 4. A freshly started api process loads state.json during lifespan and answers at once.
    with monkeypatch.context() as api2_patch:
        api2_patch.setattr(f13, "Edgar", ForbiddenEdgar)
        api2_patch.setattr(f13, "_openfigi", forbidden_figi)
        api2_patch.setattr(f13, "_openfigi_search", forbidden_search)
        api2_app = _split_app(db_url, "api")

    with TestClient(api2_app, base_url="https://testserver") as api2_client:
        assert api2_client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD}).status_code == 204
        listed2 = api2_client.get("/api/funds").json()
        assert all(r["latest"] is not None for r in listed2["funds"])
        assert api2_client.get("/api/funds/oaktree").json()["reported_by"]["own_rows"] is True
        assert api2_client.get("/api/funds/changes?tickers=UBER").json()["items"]["UBER"][0]["fund"] == "pershing"
        assert sec_calls_by_api == [] and figi_calls_by_api == []


def test_fake_runs_api_isolates_funds_from_host_cache_dir(db_url, tmp_path, monkeypatch):
    """fake_runs=True must pass cache_dir=None so tests/dev are never affected by host state.json."""
    cache_dir = tmp_path / "funds13f"
    collector = _funds(pages=_all_funds_pages(), tmp_path=cache_dir, figi=lambda cs: {c: ALL_TICKERS.get(c) for c in cs})
    assert collector.refresh() == len(f13.FUNDS)
    assert (cache_dir / f13.STATE_FILE).exists()

    monkeypatch.setattr(f13, "CACHE_DIR", cache_dir)
    with _client(db_url) as client:
        listed = client.get("/api/funds").json()
        assert all(r["latest"] is None for r in listed["funds"])
        assert client.get("/api/funds/pershing").status_code == 503
        assert client.get("/api/funds/changes?tickers=UBER").json() == {"items": {}}


def test_state_sync_tracks_updates_preserves_failures_and_guards_corrupt_or_oversized(tmp_path, monkeypatch):
    class NeverEdgar:
        def fetch(self, url: str) -> bytes:
            raise AssertionError(f"api must not call SEC: {url}")

        def json(self, url: str) -> dict:
            raise AssertionError(f"api must not call SEC: {url}")

    def figi_all(cusips: list[str]) -> dict[str, str | None]:
        return {c: ALL_TICKERS.get(c) for c in cusips}

    pages = _pershing_pages()
    # Give Q2 a foreign CINS so we can verify later aux cusip_tickers.json sync on historical quarter.
    cins_q2 = _table([
        ("ALPHABET INC", "CAP STK CL C", "02079K107", 5_000_000_000, 20_000_000, None),
        ("ALCON AG", "COM", "H01301128", 1_000_000_000, 10_000_000, None),
    ])
    pages[_archive(PSQ, Q2_ACC) + "form13fInfoTable.xml"] = cins_q2

    collector = _funds(pages=pages, tmp_path=tmp_path, figi=figi_all)
    assert collector.refresh() == len(f13.FUNDS)

    api_funds = f13.Funds(
        edgar=NeverEdgar(),
        cache_dir=tmp_path,
        figi=lambda cs: (_ for _ in ()).throw(AssertionError(f"unexpected figi: {cs}")),
        search=lambda n: (_ for _ in ()).throw(AssertionError(f"unexpected search: {n}")),
        today=lambda: date(2026, 11, 17),
    )

    assert api_funds.sync() is True
    snap1 = api_funds.latest_snapshot("pershing")
    assert snap1["filing"]["accession"] == Q3_NT
    assert snap1["detail"]["count"] == 4
    assert api_funds.view("pershing")["count"] == 4

    # Stamp unchanged: sync() returns False with 0 disk reads.
    real_read_text = Path.read_text
    reads: list[Path] = []

    def spy_read_text(self, *args, **kwargs):
        reads.append(self)
        return real_read_text(self, *args, **kwargs)

    with monkeypatch.context() as read_patch:
        read_patch.setattr(Path, "read_text", spy_read_text)
        assert api_funds.sync() is False
        assert api_funds.list()["checked_at"] == collector.checked_at
        assert reads == []

    # Collector refreshes with a new filing (amendment on Q3): api sees it immediately.
    q3_amend = "0001172661-26-000009"
    pages[SUBS(cik=PSQ)] = json.dumps(_subs([
        ("13F-HR/A", q3_amend, "2026-12-01", "2026-09-30"),
        ("13F-NT", Q3_NT, "2026-11-16", "2026-09-30"),
        ("13F-HR", Q2_ACC, "2026-08-14", "2026-06-30"),
    ])).encode()
    pages[_archive(PSQ, q3_amend) + "primary_doc.xml"] = _cover(other_cik=False, amendment="RESTATEMENT")
    pages[_archive(PSQ, q3_amend) + "index.json"] = _index("infotable.xml")
    pages[_archive(PSQ, q3_amend) + "infotable.xml"] = _table([
        ("NVIDIA CORP", "COM", "67066G104", 9_000_000_000, 50_000_000, None),
    ])
    assert collector.refresh() == len(f13.FUNDS)

    assert api_funds.sync() is True
    snap2 = api_funds.latest_snapshot("pershing")
    assert snap2["filing"]["accession"] == q3_amend
    assert snap2["filing"]["form"] == "13F-HR/A"
    assert snap2["detail"]["count"] == 1
    assert api_funds.changes(["NVDA"])["items"]["NVDA"][0]["fund"] == "pershing"
    assert api_funds.view("pershing")["holdings"][0]["ticker"] == "NVDA"

    # Collector records a failure after restart (empty memory) -> api preserves previous periods/latest & shows error.
    refused = f13.FundsUnavailable("SEC 응답 오류(HTTP 503)")
    restarted_collector = _funds(pages={k: refused for k in pages}, tmp_path=tmp_path)
    assert restarted_collector.refresh() == 0
    assert api_funds.sync() is True
    snap_err = api_funds.latest_snapshot("pershing")
    assert snap_err["failed"] is True
    assert snap_err["filing"]["accession"] == q3_amend
    assert snap_err["detail"]["count"] == 1
    pershing_row = next(r for r in api_funds.list()["funds"] if r["id"] == "pershing")
    assert pershing_row["latest"]["quarter"] == "2026Q3" and "503" in pershing_row["error"]

    # Corrupt JSON / wrong schema / oversized state.json -> api preserves memory and ignores same broken stamp.
    state_path = tmp_path / f13.STATE_FILE
    valid_bytes = state_path.read_bytes()
    good_data = json.loads(valid_bytes.decode("utf-8"))

    bad_payloads = [
        b"{not json",
        b"\xff\xfe\xfd",
        json.dumps([1, 2, 3]).encode("utf-8"),
        json.dumps({**good_data, "version": 999}).encode("utf-8"),
        json.dumps({**good_data, "version": True}).encode("utf-8"),
        json.dumps({**good_data, "checked_at": "not-a-date"}).encode("utf-8"),
        json.dumps({**good_data, "periods": {"unknown": {}}}).encode("utf-8"),
        json.dumps({**good_data, "periods": {**good_data["periods"], "pershing": {"2026-09-30": []}}}).encode("utf-8"),
        json.dumps({
            **good_data,
            "periods": {
                **good_data["periods"],
                "pershing": {"2026-09-30": [{"form": "SC 13G", "accession": Q3_NT,
                                             "filed_at": "2026-11-16", "period": "2026-09-30"}]},
            },
        }).encode("utf-8"),
    ]
    for bad in bad_payloads:
        state_path.write_bytes(bad)
        assert api_funds.sync() is False
        # Stamp recorded: repeated sync() on the same broken file does not even re-read it.
        assert api_funds.sync() is False
        assert api_funds.latest_snapshot("pershing")["filing"]["accession"] == q3_amend
        assert api_funds.view("pershing")["count"] == 1

    # Invalid `latest` structure rejected.
    refreshed = _funds(pages=pages, tmp_path=tmp_path, figi=figi_all)
    refreshed.refresh()
    good_for_latest = json.loads(state_path.read_text(encoding="utf-8"))
    bad_latest = {
        **good_for_latest,
        "latest": {
            **good_for_latest["latest"],
            "pershing": {
                **good_for_latest["latest"]["pershing"],
                "view": {**good_for_latest["latest"]["pershing"]["view"], "count": True},
            },
        },
    }
    state_path.write_text(json.dumps(bad_latest), encoding="utf-8")
    assert api_funds.sync() is False
    assert api_funds.view("pershing")["count"] == 1

    # OSError during sync() does not cache the stamp so the next call retries and succeeds.
    state_path.write_bytes(valid_bytes)

    def fail_read(self, *args, **kwargs):
        if self == state_path:
            raise PermissionError("busy")
        return real_read_text(self, *args, **kwargs)

    with monkeypatch.context() as err_patch:
        err_patch.setattr(Path, "read_text", fail_read)
        assert api_funds.sync() is False
    assert api_funds.sync() is True

    # Oversized state.json refused before reading.
    with monkeypatch.context() as cap_patch:
        cap_patch.setattr(f13, "STATE_MAX_BYTES", 32)
        state_path.write_bytes(valid_bytes)
        assert api_funds.sync() is False
        assert api_funds.view("pershing")["count"] == 1

    # Aux cusip_tickers.json update reaches api on historical quarter view (?quarter=2026Q2).
    tickers_file = tmp_path / "cusip_tickers.json"
    tickers_map = json.loads(tickers_file.read_text(encoding="utf-8"))
    tickers_map["H01301128"] = "ALC"
    tickers_file.write_text(json.dumps(tickers_map), encoding="utf-8")
    # Ensure mtime/size changes reliably.
    q2_view = api_funds.view("pershing", "2026Q2")
    assert {h["cusip"]: h["ticker"] for h in q2_view["holdings"]}["H01301128"] == "ALC"


def test_sync_skips_own_rows_cached_latest_when_share_rule_changes(tmp_path, monkeypatch):
    collector = _funds(pages=_oaktree_pages(), tmp_path=tmp_path, figi=lambda cs: {c: ALL_TICKERS.get(c) for c in cs})
    assert collector.refresh() == len(f13.FUNDS)

    monkeypatch.setattr(f13, "SHARE_RULE", f13.SHARE_RULE + 1)
    api_funds = _funds(pages=_oaktree_pages(), tmp_path=tmp_path)
    assert api_funds.sync() is True
    # Pershing (own_rows=False) keeps its cached latest; Oaktree (own_rows=True) drops stale latest and re-reads.
    assert "pershing" in api_funds._latest
    assert "oaktree" not in api_funds._latest
    assert api_funds.view("oaktree")["count"] == 2
    assert any(u.endswith("61004.xml") for u in api_funds.edgar.asked)


def test_save_json_cleans_up_temp_file_on_replace_error(tmp_path, monkeypatch):
    funds = _funds(tmp_path=tmp_path)

    def fail_replace(self, target):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", fail_replace)
    funds._save_json("amendments.json", {"a": "RESTATEMENT"})
    assert list(tmp_path.glob("*.tmp")) == []


def test_sync_rejects_malformed_view_holdings_tz_and_pre1990_periods_without_500(db_url, tmp_path, monkeypatch):
    cache_dir = tmp_path / "funds13f"
    collector = _funds(pages=_oaktree_pages(), tmp_path=cache_dir, figi=lambda cs: {c: ALL_TICKERS.get(c) for c in cs})
    assert collector.refresh() == len(f13.FUNDS)

    state_path = cache_dir / f13.STATE_FILE
    good = json.loads(state_path.read_text(encoding="utf-8"))
    pershing_entry = good["latest"]["pershing"]
    pershing_view = pershing_entry["view"]
    oaktree_entry = good["latest"]["oaktree"]
    oaktree_view = oaktree_entry["view"]
    valid_holding = pershing_view["holdings"][0]

    bad_states = [
        # Missing required view fields (name / reported_by / invalid bullets)
        {
            **good,
            "latest": {**good["latest"], "pershing": {**pershing_entry, "view": {k: v for k, v in pershing_view.items() if k != "name"}}},
        },
        {
            **good,
            "latest": {**good["latest"], "pershing": {**pershing_entry, "view": {k: v for k, v in pershing_view.items() if k != "reported_by"}}},
        },
        {
            **good,
            "latest": {**good["latest"], "pershing": {**pershing_entry, "view": {**pershing_view, "bullets": [123]}}},
        },
        # Invalid reported_by
        {
            **good,
            "latest": {**good["latest"], "oaktree": {**oaktree_entry, "view": {**oaktree_view, "reported_by": {**oaktree_view["reported_by"], "cik": "bad"}}}},
        },
        # Invalid holdings elements: missing key, non-str ticker, NaN value
        {
            **good,
            "latest": {**good["latest"], "pershing": {**pershing_entry, "view": {**pershing_view, "holdings": [{k: v for k, v in valid_holding.items() if k != "cusip"}]}}},
        },
        {
            **good,
            "latest": {**good["latest"], "pershing": {**pershing_entry, "view": {**pershing_view, "holdings": [{**valid_holding, "ticker": 123}]}}},
        },
        {
            **good,
            "latest": {**good["latest"], "pershing": {**pershing_entry, "view": {**pershing_view, "holdings": [{**valid_holding, "value": float("nan")}]}}},
        },
        # Naive checked_at (without tzinfo)
        {**good, "checked_at": "2026-11-17T00:00:00"},
        # Pre-1990 period_key (1990-03-31 -> previous quarter 1989Q4 < 1990)
        {
            **good,
            "periods": {
                **good["periods"],
                "pershing": {
                    "1990-03-31": [{"form": "13F-HR", "accession": Q2_ACC, "filed_at": "1990-05-15", "period": "1990-03-31"}],
                },
            },
            "latest": {},
        },
    ]

    api_funds = _funds(tmp_path=cache_dir)
    assert api_funds.sync() is True
    assert api_funds.view("pershing")["count"] == 4

    for payload in bad_states:
        state_path.write_text(json.dumps(payload), encoding="utf-8")
        assert api_funds.sync() is False
        assert api_funds.view("pershing")["count"] == 4

    # API routes never 500 when state.json is malformed (both over empty state and existing state).
    monkeypatch.setattr(f13, "CACHE_DIR", cache_dir)
    _run_only_funds(monkeypatch)
    state_path.write_text(json.dumps(bad_states[6]), encoding="utf-8")
    app = _split_app(db_url, "api")
    engine = make_engine(db_url)
    Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(OWNER, PASSWORD)
    engine.dispose()
    with TestClient(app, base_url="https://testserver") as client:
        assert client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD}).status_code == 204
        listed = client.get("/api/funds")
        assert listed.status_code == 200 and all(r["latest"] is None for r in listed.json()["funds"])
        changes = client.get("/api/funds/changes?tickers=UBER")
        assert changes.status_code == 200 and changes.json() == {"items": {}}
        assert client.get("/api/funds/pershing").status_code == 503


def test_view_recovers_from_latest_after_keep_views_eviction_without_sec(tmp_path):
    collector = _funds(pages=_oaktree_pages(), tmp_path=tmp_path, figi=lambda cs: {c: ALL_TICKERS.get(c) for c in cs})
    assert collector.refresh() == len(f13.FUNDS)

    class ForbiddenEdgar:
        def fetch(self, url: str) -> bytes:
            raise AssertionError(f"api must not call SEC: {url}")

        def json(self, url: str) -> dict:
            raise AssertionError(f"api must not call SEC: {url}")

    api_funds = f13.Funds(edgar=ForbiddenEdgar(), cache_dir=tmp_path, today=lambda: date(2026, 11, 17))
    assert api_funds.sync() is True

    # Simulate KEEP_VIEWS eviction by filling _views with dummy historical entries beyond KEEP_VIEWS.
    for i in range(f13.KEEP_VIEWS + 2):
        api_funds._views[("dummy", f"2020-0{(i % 9) + 1}-30", (f"acc{i}",), ())] = {"prev_quarter": "2020Q1"}
        while len(api_funds._views) > f13.KEEP_VIEWS:
            api_funds._views.popitem(last=False)

    pershing_key = api_funds._latest["pershing"][0]
    oaktree_key = api_funds._latest["oaktree"][0]
    assert pershing_key not in api_funds._views and oaktree_key not in api_funds._views

    assert api_funds.view("pershing")["count"] == 4
    assert api_funds.view("oaktree")["count"] == 2
    assert pershing_key in api_funds._views and oaktree_key in api_funds._views
    assert len(api_funds._views) <= f13.KEEP_VIEWS


def test_corrupt_or_oversized_table_cache_is_rejected_and_refetched(tmp_path, monkeypatch):
    pages = _pershing_pages()
    funds = _funds(pages=pages, tmp_path=tmp_path)
    assert funds.refresh() == len(f13.FUNDS)

    table_path = tmp_path / f"table-{Q2_ACC}.json"
    assert table_path.exists()

    for bad in ("{}", json.dumps({"rows": [{"name": "MISSING_KEYS"}]}), json.dumps({"rows": "not-a-list"})):
        table_path.write_text(bad, encoding="utf-8")
        reader = _funds(pages=pages, tmp_path=tmp_path)
        reader.periods = dict(funds.periods)
        asked_before = len(reader.edgar.asked)
        v = reader.view("pershing", "2026Q2")
        assert v["count"] == 4
        assert len(reader.edgar.asked) > asked_before
        assert json.loads(table_path.read_text(encoding="utf-8"))["rows"]

    # Oversized table cache (> STATE_MAX_BYTES) is skipped unread and safely refetched.
    with monkeypatch.context() as cap_patch:
        cap_patch.setattr(f13, "STATE_MAX_BYTES", 32)
        reader2 = _funds(pages=pages, tmp_path=tmp_path)
        reader2.periods = dict(funds.periods)
        v2 = reader2.view("pershing", "2026Q2")
        assert v2["count"] == 4
        assert any(Q2_ACC.replace("-", "") in url for url in reader2.edgar.asked)


def test_save_state_failure_sets_saved_false_and_marks_funds_job_error(db_url, tmp_path, monkeypatch):
    cache_dir = tmp_path / "funds13f"
    cache_dir.mkdir(parents=True)
    # Blocking state.json path with a directory makes replace() raise OSError.
    (cache_dir / f13.STATE_FILE).mkdir()

    funds = _funds(pages=_all_funds_pages(), tmp_path=cache_dir, figi=lambda cs: {c: ALL_TICKERS.get(c) for c in cs})
    assert funds.refresh() == len(f13.FUNDS)
    assert funds.saved is False

    none_funds = _funds(pages=_all_funds_pages(), tmp_path=None)
    assert none_funds.refresh() == len(f13.FUNDS)
    assert none_funds.saved is True

    monkeypatch.setattr(f13, "CACHE_DIR", cache_dir)
    monkeypatch.setattr(f13, "FIGI_GAP_SEC", 0.0)
    monkeypatch.setattr(f13, "SEARCH_GAP_SEC", 0.0)
    _run_only_funds(monkeypatch)

    with monkeypatch.context() as col_patch:
        col_patch.setattr(f13, "Edgar", lambda: FakeEdgar(_all_funds_pages()))
        col_patch.setattr(f13, "_openfigi", lambda cusips: {c: ALL_TICKERS.get(c) for c in cusips})
        col_patch.setattr(f13, "_openfigi_search", lambda _name: None)
        api_app = _split_app(db_url, "api")
        collector_app = _split_app(db_url, "collector")

    engine = make_engine(db_url)
    Auth(engine, timedelta(hours=1), timedelta(hours=1)).create_user(OWNER, PASSWORD)
    engine.dispose()

    with TestClient(api_app, base_url="https://testserver"), \
            TestClient(collector_app, base_url="https://testserver") as collector_client:
        assert collector_client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD}).status_code == 204
        deadline = time.monotonic() + 15.0
        job = None
        while time.monotonic() < deadline:
            job = next(j for j in collector_client.get("/api/status").json()["jobs"] if j["name"] == "funds")
            if job["runs"] >= 1 and job["state"] == "error":
                break
            time.sleep(0.05)
        assert job is not None and job["state"] == "error"
        assert job["last_error"] == "snapshot not saved"
