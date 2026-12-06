"""#1270 KIS per-stock investor trend (desk.kis_stock_investors) and its two API routes."""

import asyncio
import json
from pathlib import Path

import pytest

from desk import kis_stock_flow as ksf
from desk import kis_stock_investors as ksi
from desk.futures_flow import KisError
from tests.test_favorites import _app, _login
from tests.test_kis_stock_flow import SEC, TUE, WED, Clock, Wall, kst

FIX = json.loads((Path(__file__).parent / "fixtures" / "kis_stock_investors.json").read_text(encoding="utf-8"))


class Rest:
    def __init__(self, daily=None, intraday=None):
        self.answers = {ksi.DAILY_TR: daily or FIX["daily"], ksi.INTRADAY_TR: intraday or FIX["intraday"]}
        self.calls = []

    async def get(self, path, tr_id, params):
        self.calls.append((tr_id, dict(params)))
        answer = self.answers[tr_id]
        if isinstance(answer, Exception):
            raise answer
        return answer


def investors(rest, at):
    flow = ksf.KisStockFlow(rest, clock=Clock(), now=Wall(at), min_gap_sec=0)
    return ksi.KisStockInvestors(flow, clock=Clock(), now=Wall(at)), flow


def test_daily_signs_units_blanks_and_zero_rows_parse():
    rows = ksi.parse_daily(FIX["daily"], TUE)
    assert [r["date"] for r in rows] == ["2026-11-24", "2026-11-23"]   # the Sunday row is no session
    assert rows[0]["individual"] == {"qty": -150_000, "amount": -9_000_000_000}
    assert rows[0]["foreign"] == {"qty": 100_000, "amount": 6_000_000_000}
    # million won answer: the unit comes from the row's turnover, applied to the signed amounts
    assert rows[1]["foreign"] == {"qty": -30_000, "amount": -1_800_000_000}
    assert rows[1]["institution"] == {"qty": None, "amount": None}


def test_a_row_without_a_unit_keeps_quantities_and_nulls_amounts():
    body = {"output2": [{**FIX["daily"]["output2"][0], "acml_tr_pbmn": "6000000"}]}
    row, = ksi.parse_daily(body, TUE)
    assert row["foreign"] == {"qty": 100_000, "amount": None}


def test_bad_shapes_raise():
    with pytest.raises(TypeError):
        ksi.parse_daily({"output2": None}, TUE)
    with pytest.raises(TypeError):
        ksi.parse_intraday({})


def test_intraday_skips_unfilled_slots():
    assert ksi.parse_intraday(FIX["intraday"]) == [
        {"time": "09:30", "foreign": -12_000, "institution": 8_000},
        {"time": "10:00", "foreign": -20_000, "institution": 15_000}]


def test_confirmed_only_after_the_final_delay_and_cached_one_flight():
    rest = Rest()
    early, _ = investors(rest, kst(TUE, 18))
    out = asyncio.run(early.daily(SEC, 20))
    assert out["days"][0]["confirmed"] is False and out["unit"] == "KRW"
    late, _ = investors(Rest(), kst(TUE, 20, 30))
    assert asyncio.run(late.daily(SEC, 1))["days"][0]["confirmed"] is True

    async def twice():
        return await asyncio.gather(early.daily(SEC, 20), early.daily(SEC, 20), early.intraday(SEC))
    asyncio.run(twice())
    assert [tr for tr, _ in rest.calls].count(ksi.DAILY_TR) == 1


def test_intraday_is_provisional_and_before_the_open_names_the_last_session():
    svc, _ = investors(Rest(), kst(WED, 8))
    out = asyncio.run(svc.intraday(SEC))
    assert out["provisional"] is True and out["session"] == TUE.isoformat() and len(out["slots"]) == 2


def test_source_failure_is_said_without_hammering_and_no_keys_says_off():
    rest = Rest(daily=KisError("FHPTJ04160001 HTTP 500"))
    svc, _ = investors(rest, kst(TUE, 18))
    for _ in range(2):
        with pytest.raises(ksi.SourceError):
            asyncio.run(svc.daily(SEC, 5))
    assert len(rest.calls) == 1
    off = ksi.KisStockInvestors(ksf.KisStockFlow(None))
    with pytest.raises(ksi.SourceError):
        asyncio.run(off.intraday(SEC))


def test_routes_need_a_session_validate_tickers_and_answer(db_url):
    from contextlib import closing

    from fastapi.testclient import TestClient
    app = _app(db_url, stock_flow=ksf.KisStockFlow(Rest(), min_gap_sec=0))
    with closing(TestClient(app, base_url="https://testserver")) as anonymous:
        assert anonymous.get("/api/stock/investors", params={"ticker": "005930.KS"}).status_code == 401
        assert anonymous.get("/api/stock/investors/intraday", params={"ticker": "005930.KS"}).status_code == 401
    with _login(app) as client:
        assert client.get("/api/stock/investors", params={"ticker": "AAPL"}).status_code == 422
        assert client.get("/api/stock/investors", params={"ticker": "005930.KS", "days": 0}).status_code == 422
        assert client.get("/api/stock/investors/intraday", params={"ticker": "BTC-USD"}).status_code == 422
        daily = client.get("/api/stock/investors", params={"ticker": "005930.KS", "days": 1})
        assert daily.status_code == 200 and daily.headers["cache-control"] == "private, no-store"
        body = daily.json()
        assert body["ticker"] == "005930.KS" and body["source"] == "kis" and len(body["days"]) == 1
        assert set(body["days"][0]) == {"date", "individual", "foreign", "institution", "confirmed"}
        slots = client.get("/api/stock/investors/intraday", params={"ticker": "005930.KS"}).json()
        assert slots["provisional"] is True and slots["unit"] == "shares" and "as_of" in slots


def test_routes_say_the_reason_when_the_source_is_off(db_url):
    app = _app(db_url, stock_flow=ksf.KisStockFlow(None))
    with _login(app) as client:
        body = client.get("/api/stock/investors", params={"ticker": "005930.KS"}).json()
        assert body["days"] == [] and "KIS" in body["error"]
        body = client.get("/api/stock/investors/intraday", params={"ticker": "005930.KS"}).json()
        assert body["slots"] == [] and body["provisional"] is True and "error" in body
