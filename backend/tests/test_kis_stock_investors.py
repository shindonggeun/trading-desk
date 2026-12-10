"""#1270 KIS per-stock investor trend (desk.kis_stock_investors) and its two API routes."""

import asyncio
import json
from datetime import timedelta
from pathlib import Path

import pytest

from desk import kis_stock_flow as ksf
from desk import kis_stock_investors as ksi
from desk.futures_flow import KisError
from tests.test_favorites import _app, _login
from tests.test_kis_stock_flow import HYNIX, SEC, TUE, WED, Clock, Wall, kst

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


def _views(rest, at):
    """#1320 one service whose wall and monotonic clocks the test moves together."""
    wall, clock = Wall(at), Clock()
    flow = ksf.KisStockFlow(rest, clock=clock, now=wall, min_gap_sec=0)
    return ksi.KisStockInvestors(flow, clock=clock, now=wall), wall, clock


async def _as(guest: bool, read):
    from desk import view
    token = view.GUEST.set(guest)
    try:
        return await read()
    finally:
        view.GUEST.reset(token)


def test_the_owners_reads_are_not_a_guests_hits():
    """#1320 the issue's reproduction: a guest neither hits the owner's entries (their ``as_of`` is when the owner
    opened the stock) nor the owner the guest's, and each view's own entries still hit."""
    rest = Rest()
    svc, wall, clock = _views(rest, kst(TUE, 10))

    async def run():
        owner = [await _as(False, lambda: svc.daily(SEC, 5)), await _as(False, lambda: svc.intraday(SEC))]
        assert {o["as_of"] for o in owner} == {kst(TUE, 10).isoformat()} and len(rest.calls) == 2
        # within INTRADAY_TTL the owner's intraday entry is live, and still no guest hit
        wall.at, clock.t = kst(TUE, 10, 0) + timedelta(seconds=30), clock.t + 30
        slots = await _as(True, lambda: svc.intraday(SEC))
        assert slots["as_of"] == wall.at.isoformat() and len(rest.calls) == 3
        assert (await _as(False, lambda: svc.intraday(SEC)))["as_of"] == kst(TUE, 10).isoformat()
        assert len(rest.calls) == 3
        wall.at, clock.t = kst(TUE, 10, 4), clock.t + 240
        guest = [await _as(True, lambda: svc.daily(SEC, 5)), await _as(True, lambda: svc.intraday(SEC))]
        assert {g["as_of"] for g in guest} == {kst(TUE, 10, 4).isoformat()} and len(rest.calls) == 5
        again = await _as(True, lambda: svc.daily(SEC, 5))       # the guest's own entry hits
        mine = await _as(False, lambda: svc.daily(SEC, 5))       # and the owner's own entry is untouched
        assert again["as_of"] == kst(TUE, 10, 4).isoformat() and mine["as_of"] == kst(TUE, 10).isoformat()
        assert len(rest.calls) == 5
        # a confirmed (6 h) owner entry from the evening is no guest hit the next night either
        wall.at = kst(TUE, 20, 30)
        await _as(False, lambda: svc.daily(HYNIX, 5))
        wall.at, clock.t = kst(WED, 2), clock.t + 5.5 * 3600
        late = await _as(True, lambda: svc.daily(HYNIX, 5))
        assert late["as_of"] == kst(WED, 2).isoformat() and len(rest.calls) == 7
    asyncio.run(run())
    from desk import view
    assert all(key[0] in ("daily", "intraday", view.GUEST_KEY) for key in svc._cache)


def test_a_failure_is_kept_per_view():
    """#1320 the owner's failed read is not answered to a guest from the failure memo, nor a guest's to the owner."""
    rest = Rest(daily=KisError("FHPTJ04160001 HTTP 500"))
    svc, _, clock = _views(rest, kst(TUE, 10))

    async def run():
        with pytest.raises(ksi.SourceError):
            await _as(False, lambda: svc.daily(SEC, 5))
        rest.answers[ksi.DAILY_TR] = FIX["daily"]
        clock.t += 10
        assert (await _as(True, lambda: svc.daily(SEC, 5)))["days"]     # the guest asked KIS itself
        assert len(rest.calls) == 2
        with pytest.raises(ksi.SourceError):                             # the owner's memo still holds
            await _as(False, lambda: svc.daily(SEC, 5))
        assert len(rest.calls) == 2
        rest.answers[ksi.DAILY_TR] = KisError("FHPTJ04160001 HTTP 500")
        with pytest.raises(ksi.SourceError):
            await _as(True, lambda: svc.daily(HYNIX, 5))
        rest.answers[ksi.DAILY_TR] = FIX["daily"]
        assert (await _as(False, lambda: svc.daily(HYNIX, 5)))["days"]  # a guest's failure is not the owner's
        assert len(rest.calls) == 4
    asyncio.run(run())


def test_guest_kis_calls_leave_the_owner_a_slot():
    """#1320 guests' KIS calls are GUEST_PARALLEL at a time, below the shared KIS gate, so the owner's read
    starts while guests' reads are in flight."""
    assert ksi.GUEST_PARALLEL < ksf.KIS_PARALLEL

    class Slow(Rest):
        def __init__(self):
            super().__init__()
            self.open = self.peak_guests = 0
            self.release = asyncio.Event()

        async def get(self, path, tr_id, params):
            from desk import view
            guest = view.guest()
            self.open += guest
            self.peak_guests = max(self.peak_guests, self.open)
            self.calls.append((tr_id, dict(params), guest))
            if guest:
                await self.release.wait()
            self.open -= guest
            return self.answers[tr_id]

    rest = Slow()
    svc, _, _ = _views(rest, kst(TUE, 10))

    async def run():
        guests = [asyncio.ensure_future(_as(True, lambda code=code: svc.daily(code, 5)))
                  for code in (SEC, HYNIX, "005380", "035420")]
        for _ in range(20):
            await asyncio.sleep(0)
        assert rest.peak_guests == ksi.GUEST_PARALLEL
        owner = await asyncio.wait_for(_as(False, lambda: svc.daily(SEC, 5)), 1)    # not queued behind guests
        assert owner["days"]
        rest.release.set()
        await asyncio.gather(*guests)
        assert rest.peak_guests == ksi.GUEST_PARALLEL and len(rest.calls) == 5
    asyncio.run(run())


def test_guests_never_evict_the_owners_entries(monkeypatch):
    """#1320 the LRU bound is per view: a guest walking many stocks cannot push the owner's entries out."""
    monkeypatch.setattr(ksi, "CACHE_LIMIT", 2)
    rest = Rest()
    svc, _, _ = _views(rest, kst(TUE, 10))

    async def run():
        await _as(False, lambda: svc.daily(SEC, 5))
        for code in (HYNIX, "005380", "035420"):
            await _as(True, lambda code=code: svc.daily(code, 5))
        await _as(False, lambda: svc.daily(SEC, 5))
        assert len(rest.calls) == 4     # the owner's entry still hit
        assert sum(key[0] == "guest" for key in svc._cache) == 2
    asyncio.run(run())


def test_routes_keep_another_accounts_reads_apart_from_the_owners(db_url):
    """#1320 over HTTP: the request view reaches the cache, so another signed-in account's read asks KIS itself
    instead of answering the owner's ``as_of``, and the owner's second read still hits."""
    from tests.test_favorites import OTHER, OWNER, PASSWORD
    rest = Rest()
    app = _app(db_url, stock_flow=ksf.KisStockFlow(rest, min_gap_sec=0))
    params = {"ticker": "005930.KS", "days": 1}

    def switch(client, username):    # one client (one lifespan: the broker issuer lock), accounts in turn
        client.post("/api/auth/logout")
        assert client.post("/api/auth/login", json={"username": username, "password": PASSWORD}).status_code == 204

    with _login(app) as client:
        assert client.get("/api/stock/investors", params=params).json()["days"]
        switch(client, OTHER)
        assert client.get("/api/stock/investors", params=params).json()["days"]
        assert client.get("/api/stock/investors", params=params).json()["days"]
        switch(client, OWNER)
        assert client.get("/api/stock/investors", params=params).json()["days"]
    assert [call[0] for call in rest.calls] == [ksi.DAILY_TR, ksi.DAILY_TR]


def test_guest_entries_are_short_lived_and_guest_flights_are_bounded(monkeypatch):
    """#1320 the guests' shared key keeps a confirmed answer PENDING_TTL at most, and guest reads waiting for the
    guest gate are GUEST_FLIGHTS at most: beyond, a busy answer that is no failure memo and costs no KIS call."""
    svc, _, clock = _views(Rest(), kst(TUE, 20, 30))

    async def short():
        await _as(True, lambda: svc.daily(SEC, 5))
        await _as(False, lambda: svc.daily(SEC, 5))
        until = {key[0]: deadline - clock.t for key, (deadline, _) in svc._cache.items()}
        assert until == {"guest": ksi.PENDING_TTL, "daily": ksi.FINAL_TTL}
    asyncio.run(short())

    monkeypatch.setattr(ksi, "GUEST_FLIGHTS", 2)

    class Held(Rest):
        def __init__(self):
            super().__init__()
            self.release = asyncio.Event()

        async def get(self, path, tr_id, params):
            self.calls.append((tr_id, dict(params)))
            await self.release.wait()
            return self.answers[tr_id]

    rest = Held()
    svc, _, _ = _views(rest, kst(TUE, 10))

    async def bounded():
        held = [asyncio.ensure_future(_as(True, lambda code=code: svc.daily(code, 5))) for code in (SEC, HYNIX)]
        for _ in range(20):
            if len(svc._flights) == 2:
                break
            await asyncio.sleep(0)
        assert len(svc._flights) == 2
        with pytest.raises(ksi.SourceError, match="밀려"):
            await asyncio.wait_for(_as(True, lambda: svc.daily("005380", 5)), 1)
        assert not svc._failed
        rest.release.set()
        await asyncio.gather(*held)
        assert (await _as(True, lambda: svc.daily("005380", 5)))["days"]
        assert len(rest.calls) == 3
    asyncio.run(bounded())


def test_an_expired_guest_entry_is_no_fallback(monkeypatch):
    """#1320 past its TTL a guest entry is not served when the new read fails or guest reads are full: the shared
    guest key never shows another account's ``as_of`` older than PENDING_TTL."""
    rest = Rest()
    svc, _, clock = _views(rest, kst(TUE, 10))

    async def run():
        await _as(True, lambda: svc.daily(SEC, 5))
        clock.t += ksi.PENDING_TTL + 1
        rest.answers[ksi.DAILY_TR] = KisError("FHPTJ04160001 HTTP 500")
        with pytest.raises(ksi.SourceError, match="500"):
            await _as(True, lambda: svc.daily(SEC, 5))
        await _as(True, lambda: svc.intraday(SEC))
        clock.t += ksi.INTRADAY_TTL + 1
        monkeypatch.setattr(ksi, "GUEST_FLIGHTS", 0)
        with pytest.raises(ksi.SourceError, match="밀려"):
            await _as(True, lambda: svc.intraday(SEC))
        assert not any(key[0] == "guest" for key in svc._cache)
    asyncio.run(run())


def test_expired_failures_are_pruned():
    rest = Rest(daily=KisError("FHPTJ04160001 HTTP 500"))
    svc, _, clock = _views(rest, kst(TUE, 10))

    async def run():
        with pytest.raises(ksi.SourceError):
            await _as(False, lambda: svc.daily(SEC, 5))
        clock.t += ksi.FAILURE_TTL + 1
        with pytest.raises(ksi.SourceError):
            await _as(False, lambda: svc.daily(HYNIX, 5))
        assert [key[1] for key in svc._failed] == [HYNIX]
    asyncio.run(run())
