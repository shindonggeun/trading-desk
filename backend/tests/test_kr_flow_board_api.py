from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from desk import kis_stock_flow, kr_flow_data, kr_flow_import
from desk.db import make_engine
from desk.kr_flow_board import ForeignFlow, Turnover
from desk.krx import KrxDaily
from tests.test_favorites import OTHER, _app, _login
from tests.test_kis_stock_flow import (
    HYNIX,
    MON,
    SEC,
    TUE,
    WED,
    FakeKis,
    daily,
    investor,
    investor_row,
    kst,
    price,
    service,
)

URL = "/api/market/flow-board/kr"
NOW = datetime(2026, 11, 24, 10, tzinfo=UTC)
DAY = date(2026, 11, 24)


def test_flow_board_auth_and_per_account_favorites_with_a_shared_ranking(db_url, monkeypatch):
    app = _app(db_url)
    read = kr_flow_data.read

    async def read_at(engine, market, days, favorites, now, **options):
        return await read(engine, market, days, favorites, NOW, **options)

    monkeypatch.setattr(kr_flow_data, "read", read_at)
    engine = make_engine(db_url)
    try:
        source = {"OutBlock_1": [
            {"BAS_DD": "20261124", "ISU_CD": code, "ISU_NM": name, "MKT_NM": "KOSPI", "ACC_TRDVAL": amount}
            for code, name, amount in (("005930", "삼성전자", "1000"), ("000660", "SK하이닉스", "2000"))
        ]}
        assert kr_flow_import.save(engine, "kospi", DAY, source, NOW) == 2
    finally:
        engine.dispose()

    with closing(TestClient(app, base_url="https://testserver")) as anonymous:
        assert anonymous.get(URL).status_code == 401
    with _login(app) as owner, closing(_login(app, OTHER)) as other:
        assert owner.post("/api/favorites", json={"ticker": "005930.KS"}).status_code in (200, 201, 204)
        assert other.post("/api/favorites", json={"ticker": "000660.KS"}).status_code in (200, 201, 204)
        assert other.post("/api/favorites", json={"ticker": "247540.KQ"}).status_code in (200, 201, 204)
        first = owner.get(URL)
        second = other.get(URL)
        assert first.status_code == second.status_code == 200
        assert first.headers["cache-control"] == second.headers["cache-control"] == "private, no-store"
        one, two = first.json(), second.json()
        assert len(one["sessions"]) == 22
        assert one["ranking"] == two["ranking"]
        assert one["ranking"]["as_of"] == DAY.isoformat()
        assert [r["ticker"] for r in one["ranking"]["items"]] == ["000660.KS", "005930.KS"]
        assert [r["ticker"] for r in one["favorites"]["items"]] == ["005930.KS"]
        assert [r["ticker"] for r in two["favorites"]["items"]] == ["000660.KS"]
        assert {r["participation_pct"] for r in one["favorites"]["items"][0]["history"]} == {None}
        assert one["sources"]["foreign_flow"]["status"] == "source_unavailable"
        assert one["sources"]["ownership"]["status"] == "source_unavailable"
        kosdaq = other.get(URL, params={"market": "kosdaq", "days": 1}).json()
        assert len(kosdaq["sessions"]) == 1
        assert [r["ticker"] for r in kosdaq["favorites"]["items"]] == ["247540.KQ"]
        assert other.get(URL, params={"market": "nxt"}).status_code == 422
        assert other.get(URL, params={"days": 23}).status_code == 422


def test_flow_board_index_change_follows_completed_kst_sessions(db_url, monkeypatch):
    app = _app(db_url)
    read = kr_flow_data.read
    now = datetime(2026, 10, 8, 6, 29, tzinfo=UTC)  # 15:29 KST
    wednesday = date(2026, 10, 7)
    thursday = date(2026, 10, 8)
    holiday = date(2026, 10, 9)

    async def read_at(engine, market, days, favorites, _now, **options):
        return await read(engine, market, days, favorites, now, **options)

    monkeypatch.setattr(kr_flow_data, "read", read_at)
    engine = make_engine(db_url)
    try:
        store = KrxDaily(engine, client=None)

        def row(day, name, close, change):
            return {"BAS_DD": day.strftime("%Y%m%d"), "IDX_NM": name, "CLSPRC_IDX": close,
                    "FLUC_RT": change, "OPNPRC_IDX": "600"}

        store.store("kospi_dd_trd", wednesday, [row(wednesday, "코스피", "3000", "0.75")])
        store.store("kospi_dd_trd", thursday, [row(thursday, "코스피", "3000", "0.00")])
        store.store("kospi_dd_trd", holiday, [row(holiday, "코스피", "9999", "233.30")])
        store.store("kosdaq_dd_trd", thursday, [row(thursday, "코스닥", "850", "-1.25")])
    finally:
        engine.dispose()

    def check(client, market, latest, close, change, *, as_of=None):
        response = client.get(URL, params={"market": market})
        assert response.status_code == 200
        body = response.json()
        assert body["latest_session"] == latest.isoformat()
        assert body["market_summary"]["index"] == {
            "as_of": (as_of or latest).isoformat(), "source": "krx_open_api", "published_at": None,
            "unit": "index_points", "value": close, "change_pct": change,
        }

    with _login(app) as client:
        check(client, "kospi", wednesday, 3000, 0.75)
        now = datetime(2026, 10, 8, 6, 30, tzinfo=UTC)  # 15:30 KST
        check(client, "kospi", thursday, 3000, 0)
        check(client, "kosdaq", thursday, 850, -1.25)
        now = datetime(2026, 10, 8, 15, 1, tzinfo=UTC)  # 00:01 KST on Hangul Day
        check(client, "kospi", thursday, 3000, 0)
        now = datetime(2026, 10, 11, 3, tzinfo=UTC)  # Sunday in Korea
        check(client, "kospi", thursday, 3000, 0)
        now = datetime(2026, 10, 12, 7, tzinfo=UTC)  # Monday's close is not yet published
        check(client, "kospi", date(2026, 10, 12), 3000, 0, as_of=thursday)


class FakeStockFlow:
    """Stands in for desk.kis_stock_flow: KIS rows for Samsung only, recording what each request asked."""

    def __init__(self):
        self.asked = []
        self.closed = False

    async def collect(self, codes, market, latest_session, *, budget_sec=2.0, front=()):
        self.asked.append((list(codes), market, latest_session))
        if "005930" not in codes:
            return [], [], []
        turnover = Turnover("005930.KS", market, latest_session, "kis", 1_000_000, trade_scope="all_sessions")
        flow = ForeignFlow("005930.KS", market, latest_session, "kis", 120_000, 80_000, venue="krx", unit="KRW",
                           trade_scope="all_sessions")
        return [turnover], [flow], []

    async def aclose(self):
        self.closed = True


def test_flow_board_shows_kis_participation_for_the_accounts_own_favorite(db_url, monkeypatch):
    stock_flow = FakeStockFlow()
    app = _app(db_url, stock_flow=stock_flow)
    read = kr_flow_data.read

    async def read_at(engine, market, days, favorites, now, **options):
        return await read(engine, market, days, favorites, NOW, **options)

    monkeypatch.setattr(kr_flow_data, "read", read_at)
    engine = make_engine(db_url)
    try:
        source = {"OutBlock_1": [
            {"BAS_DD": "20261124", "ISU_CD": code, "ISU_NM": name, "MKT_NM": "KOSPI", "ACC_TRDVAL": amount}
            for code, name, amount in (("005930", "삼성전자", "1000"), ("000660", "SK하이닉스", "2000"))
        ]}
        assert kr_flow_import.save(engine, "kospi", DAY, source, NOW) == 2
    finally:
        engine.dispose()

    with _login(app) as owner, closing(_login(app, OTHER)) as other:
        assert owner.post("/api/favorites", json={"ticker": "005930.KS"}).status_code in (200, 201, 204)
        assert other.post("/api/favorites", json={"ticker": "000660.KS"}).status_code in (200, 201, 204)
        one, two = owner.get(URL).json(), other.get(URL).json()
        # Favorites first, then the ranking (turnover desc); each code once
        assert [asked[0] for asked in stock_flow.asked] == [["005930", "000660"], ["000660", "005930"]]
        assert {asked[1:] for asked in stock_flow.asked} == {("kospi", DAY)}
        latest = one["favorites"]["items"][0]["history"][-1]
        assert latest["date"] == DAY.isoformat()
        assert latest["foreign_flow"]["status"] == "available"
        assert (latest["turnover"]["source"], latest["turnover"]["value_krw"]) == ("kis", 1_000_000)
        assert latest["participation_pct"] == pytest.approx(10.0)
        assert latest["buy_sell_imbalance"] == pytest.approx(0.2)
        assert one["sources"]["foreign_flow"]["status"] == "available"
        assert one["sources"]["ownership"]["status"] == "no_data"
        assert [item["ticker"] for item in two["favorites"]["items"]] == ["000660.KS"]
        assert {p["participation_pct"] for p in two["favorites"]["items"][0]["history"]} == {None}
    assert stock_flow.closed


@pytest.mark.parametrize("minute, final", [(9, False), (10, True)], ids=["before-cutoff", "at-cutoff"])
def test_flow_board_keeps_the_trade_cutoff_and_ownership_date_independent(db_url, monkeypatch, minute, final):
    at = kst(TUE, 20, minute)
    kis = FakeKis()
    kis.per_code[kis_stock_flow.INVESTOR_TR, SEC] = investor(
        investor_row(TUE, buy_vol=0, buy=0, sell_vol=0, sell=0)
    )
    kis.per_code[kis_stock_flow.PRICE_TR, HYNIX] = price(held=300_000_000, exhaustion="30.00")
    app = _app(db_url, stock_flow=service(kis, at))
    read, publication = kr_flow_data.read, kr_flow_data.publication

    async def read_at(engine, market, days, favorites, now, **options):
        return await read(engine, market, days, favorites, at, **options)

    def with_nxt_turnover(engine, market, dates, codes):
        sources = publication(engine, market, dates, codes)
        # A competing venue with the same trade-scope label must still be rejected.
        nxt = Turnover(f"{HYNIX}.KS", "kospi", TUE, "fixture_nxt", 90_000_000_000,
                       venue="nxt", published_at=kst(TUE, 20, 8), trade_scope="all_sessions")
        return replace(sources, turnover=[*(sources.turnover or ()), nxt])

    monkeypatch.setattr(kr_flow_data, "read", read_at)
    monkeypatch.setattr(kr_flow_data, "publication", with_nxt_turnover)
    with _login(app) as owner:
        for code in (SEC, HYNIX):
            assert owner.post("/api/favorites", json={"ticker": f"{code}.KS"}).status_code in (200, 201, 204)
        response = owner.get(URL, params={"market": "kospi", "days": 2})
        assert response.status_code == 200

    board = response.json()
    assert board["ranking"]["status"] == "source_unavailable"
    assert board["ranking"]["items"] == []
    assert board["sessions"] == [MON.isoformat(), TUE.isoformat()]
    investor_requests = [params for _, tr, params in kis.calls if tr == kis_stock_flow.INVESTOR_TR]
    assert {(p["FID_INPUT_ISCD"], p["FID_COND_MRKT_DIV_CODE"]) for p in investor_requests} == {
        (SEC, "J"), (HYNIX, "J"),
    }
    items = {item["ticker"]: item for item in board["favorites"]["items"]}
    for code, ratio in ((SEC, 50.0), (HYNIX, 30.0)):
        item = items[f"{code}.KS"]
        ownership = item["latest_ownership"]
        assert ownership == item["history"][0]["ownership"]
        assert (ownership["status"], ownership["as_of"], ownership["ratio_pct"]) == ("available", MON.isoformat(), ratio)
        today = item["history"][1]
        assert today["date"] == TUE.isoformat()
        assert today["ownership"]["ratio_pct"] is None
        assert today["ownership"]["as_of"] is None

    samsung, hynix = (items[f"{code}.KS"]["history"][1] for code in (SEC, HYNIX))
    for today, expected in ((samsung, (0, 0, 0)), (hynix, (12_000_000_000, 9_000_000_000, 3_000_000_000))):
        flow = today["foreign_flow"]
        assert (flow["as_of"], flow["source"], flow["venue"], flow["unit"]) == (TUE.isoformat(), "kis", "krx", "KRW")
        assert flow["status"] == ("available" if final else "not_published")
        assert (flow["buy_krw"], flow["sell_krw"], flow["net_krw"]) == (expected if final else (None, None, None))

    if final:
        assert samsung["participation_pct"] == 0
        assert samsung["participation_status"] == "available"
        assert (hynix["turnover"]["source"], hynix["turnover"]["venue"]) == ("kis", "krx")
        assert hynix["participation_pct"] == pytest.approx(17.5)
    else:
        assert samsung["participation_pct"] is None
        assert samsung["participation_status"] == "not_published"
        assert (hynix["turnover"]["venue"], hynix["turnover"]["status"]) == ("nxt", "scope_mismatch")
        assert hynix["turnover"]["value_krw"] is None
        assert hynix["participation_status"] == "scope_mismatch"
        assert hynix["participation_pct"] is None


@pytest.mark.parametrize(("at", "ownership_day"), [
    (kst(TUE, 23, 59), MON),
    (kst(WED, 0, 1), MON),
    (kst(WED, 9), TUE),
], ids=["before-midnight", "after-midnight", "next-open"])
def test_flow_board_bounds_ownership_to_the_started_session(db_url, monkeypatch, at, ownership_day):
    kis = FakeKis()
    kis.answers[kis_stock_flow.DAILY_TR] = daily((WED, "70.00"), (TUE, "50.00"))
    read = kr_flow_data.read

    async def read_at(engine, market, days, favorites, now, **options):
        return await read(engine, market, days, favorites, at, **options)

    monkeypatch.setattr(kr_flow_data, "read", read_at)
    with _login(_app(db_url, stock_flow=service(kis, at))) as owner:
        assert owner.post("/api/favorites", json={"ticker": f"{SEC}.KS"}).status_code in (200, 201, 204)
        response = owner.get(URL, params={"market": "kospi", "days": 2})
        assert response.status_code == 200

    board = response.json()
    assert board["latest_session"] == TUE.isoformat()
    item, = board["favorites"]["items"]
    current = item["history"][-1]
    assert current["turnover"]["as_of"] == TUE.isoformat() and current["turnover"]["status"] == "available"
    if ownership_day == TUE:
        assert current["ownership"] == item["latest_ownership"]
    else:
        assert current["ownership"]["ratio_pct"] is None
        assert current["ownership"]["as_of"] is None
    assert item["latest_ownership"]["as_of"] == ownership_day.isoformat()
    assert item["latest_ownership"]["ratio_pct"] == 50.0


def test_flow_board_keeps_another_accounts_kis_reads_apart_from_the_owners(db_url, monkeypatch):
    """#1334 over HTTP: the request view reaches KisStockFlow, so another account's board with the owner's starred
    stock asks KIS itself instead of hitting what the owner's board read, and the owner's second board still hits."""
    from tests.test_favorites import OWNER, PASSWORD
    at, code = kst(TUE, 21), "005380"
    kis = FakeKis()
    app = _app(db_url, stock_flow=service(kis, at))
    read = kr_flow_data.read

    async def read_at(engine, market, days, favorites, now, **options):
        return await read(engine, market, days, favorites, at, **options)

    monkeypatch.setattr(kr_flow_data, "read", read_at)

    def switch(client, username):    # one client (one lifespan: the broker issuer lock), accounts in turn
        client.post("/api/auth/logout")
        assert client.post("/api/auth/login", json={"username": username, "password": PASSWORD}).status_code == 204

    def board(client):
        response = client.get(URL, params={"market": "kospi", "days": 2})
        assert response.status_code == 200
        return {item["ticker"]: item for item in response.json()["favorites"]["items"]}

    def asked():
        return sum(params["FID_INPUT_ISCD"] == code for _, _, params in kis.calls)

    with _login(app) as client:
        assert client.post("/api/favorites", json={"ticker": f"{code}.KS"}).status_code in (200, 201, 204)
        assert board(client)[f"{code}.KS"]["latest_ownership"]["status"] == "available"
        assert asked() == 3
        switch(client, OTHER)
        assert client.post("/api/favorites", json={"ticker": f"{code}.KS"}).status_code in (200, 201, 204)
        assert board(client)[f"{code}.KS"]["latest_ownership"]["status"] == "available"
        assert asked() == 6                     # no hit on the owner's read
        switch(client, OWNER)
        board(client)
        assert asked() == 6                     # the owner's own entry still hits
