import asyncio
import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from sqlalchemy import event, insert

from desk import kr_flow_data, kr_flow_import
from desk.db import krx_daily, krx_days, make_engine
from desk.kis_stock_flow import KisStockFlow
from desk.kr_flow_board import ForeignFlow, Ownership, Turnover, build_board
from desk.krx_etp import isin

MON = date(2026, 11, 23)
TUE = date(2026, 11, 24)
NOW = datetime(2026, 11, 24, 10, tzinfo=UTC)
API = kr_flow_data.STOCK_APIS["kospi"]
STOCK_FIXTURES = Path(__file__).parent / "fixtures" / "krx"


@pytest.fixture
def engine(db_url):
    engine = make_engine(db_url)
    krx_days.create(engine)
    krx_daily.create(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def _stock(day, code, amount, market="KOSPI"):
    return {"api": API, "bas_dd": day, "code": code, "fetched_at": NOW,
            "payload": {"BAS_DD": day.strftime("%Y%m%d"), "ISU_CD": code, "ISU_NM": "합성 종목",
                        "MKT_NM": market, "ACC_TRDVAL": amount}}


def test_rank_comes_from_one_complete_market_publication_and_history_is_batched(engine):
    rows = [_stock(MON, isin("005930"), "2,000"), _stock(MON, "000660", "0"),
            _stock(TUE, "005930", "100"), _stock(TUE, "000660", "200", market="NXT")]
    with engine.begin() as conn:
        conn.execute(insert(krx_days), [{"api": API, "bas_dd": day, "rows": 2, "fetched_at": NOW}
                                       for day in (MON, TUE)])
        conn.execute(insert(krx_daily), rows)

    statements = []

    @event.listens_for(engine, "before_cursor_execute")
    def count(_conn, _cursor, statement, *_):
        statements.append(statement)

    observed = kr_flow_data.publication(engine, "kospi", (MON, TUE), ["005930", "000660"])
    assert [(r.as_of, r.source) for r in observed.rankings] == [(MON, "krx_open_api")]
    assert {(r.as_of, r.ticker): r.value_krw for r in observed.turnover} == {
        (MON, "005930"): 2000, (MON, "000660"): 0, (TUE, "005930"): 100,
    }
    assert len(statements) == 4
    absent = kr_flow_data.publication(engine, "kosdaq", (MON, TUE), ["005930"])
    assert absent.turnover is None and absent.rankings is None


def test_incomplete_count_and_invalid_value_cannot_rank(engine):
    with engine.begin() as conn:
        conn.execute(insert(krx_days), {"api": API, "bas_dd": TUE, "rows": 2, "fetched_at": NOW})
        conn.execute(insert(krx_daily), _stock(TUE, "005930", "-"))
    result = kr_flow_data.publication(engine, "kospi", (TUE,), ["005930"])
    assert result.rankings == []
    assert result.turnover[0].value_krw is None
    rank = build_board("kospi", (TUE,), publication=result, now=NOW)["ranking"]
    assert rank["status"] == "no_data" and rank["items"] == []


def test_older_verified_day_survives_two_invalid_markers(engine):
    fri = date(2026, 11, 20)
    markers = [
        {"api": "stk_bydd_trd", "bas_dd": TUE, "rows": 1, "fetched_at": NOW},
        {"api": API, "bas_dd": TUE, "rows": 0, "fetched_at": NOW},
        {"api": API, "bas_dd": MON, "rows": 2, "fetched_at": NOW},
        {"api": API, "bas_dd": fri, "rows": 1, "fetched_at": NOW},
    ]
    with engine.begin() as conn:
        conn.execute(insert(krx_days), markers)
        conn.execute(insert(krx_daily), _stock(fri, "005930", "200"))
    observed = kr_flow_data.publication(engine, "kospi", (fri, MON, TUE), [])
    assert [r.as_of for r in observed.rankings] == [fri]


def test_import_rejects_dropped_or_duplicate_rows_and_keeps_the_last_good_publication(engine):
    original = _stock(TUE, "005930", "1200")["payload"]
    assert kr_flow_import.save(engine, "kospi", TUE, {"OutBlock_1": [original]}, NOW) == 1
    for bad in (
        {**original, "ISU_CD": None},
        {**original, "ISU_CD": "A12345", "ACC_TRDVAL": "9000"},
        {**original, "ACC_TRDVAL": "-"},
        {**original, "BAS_DD": "20261123"},
        {**original, "MKT_NM": "NXT"},
        {**original, "ISU_CD": isin("005930")},
    ):
        with pytest.raises(ValueError, match="row 2"):
            kr_flow_import.save(engine, "kospi", TUE, {"OutBlock_1": [original, bad]}, NOW)
    observed = kr_flow_data.publication(engine, "kospi", (TUE,), [])
    assert [r.value_krw for r in observed.turnover] == [1200]
    assert [r.as_of for r in observed.rankings] == [TUE]
    assert kr_flow_import.save(engine, "kospi", TUE, {"OutBlock_1": [{**original, "ACC_TRDVAL": "0"}]}, NOW) == 1
    assert kr_flow_data.publication(engine, "kospi", (TUE,), []).turnover[0].value_krw == 0


def test_import_cli_defaults_to_validation_without_a_database(tmp_path, monkeypatch, capsys):
    def unexpected_engine(*_args):
        raise AssertionError("validation mode must not connect to a database")

    monkeypatch.setattr(kr_flow_import, "make_engine", unexpected_engine)
    path = tmp_path / "approved.json"
    path.write_text(json.dumps({"OutBlock_1": [_stock(MON, "005930", "0")["payload"]]}), encoding="utf-8")
    assert kr_flow_import.main(["--market", "kospi", "--date", MON.isoformat(), "--input", str(path)]) == 0
    assert capsys.readouterr().out.strip() == "validated kospi 2026-11-23: 1 rows; coverage_unverified"


@pytest.mark.parametrize(
    ("market", "day", "source", "expected", "status", "reason"),
    [
        ("kospi", TUE, "missing.json", "4", 1, "source_unavailable"),
        ("kosdaq", TUE, "stock_ranking_sample.json", "4", 1, "wrong_market at row 1"),
        ("kospi", MON, "stock_ranking_sample.json", "4", 1, "wrong_trade_date at row 1"),
        ("kospi", TUE, "stock_ranking_sample.json", "5", 1, "row_count_mismatch: got 4, expected 5"),
        ("kospi", TUE, "stock_ranking_sample.json", "3", 1, "row_count_mismatch: got 4, expected 3"),
        ("kospi", TUE, "stock_ranking_sample.json", "4", 0,
         "zero_turnover_rows=1; tied_turnover_groups=1; top=000660.KS,005930.KS,035720.KS,035420.KS"),
    ],
)
def test_snapshot_preflight_distinguishes_input_failures_and_replays_board_order(
    market, day, source, expected, status, reason, monkeypatch, capsys,
):
    def unexpected_engine(*_args):
        raise AssertionError("preflight must not connect to a database")

    monkeypatch.setattr(kr_flow_import, "make_engine", unexpected_engine)
    path = STOCK_FIXTURES / source
    assert kr_flow_import.main([
        "--market", market, "--date", day.isoformat(), "--input", str(path), "--expected-rows", expected,
    ]) == status
    output = capsys.readouterr().out
    assert reason in output
    if status:
        assert "top=" not in output


@pytest.mark.parametrize("coverage", [[], ["--expected-rows", "5"]])
def test_import_cli_checks_coverage_before_opening_a_database(coverage, monkeypatch, capsys):
    def unexpected_engine(*_args):
        raise AssertionError("incomplete input must not connect to a database")

    monkeypatch.setattr(kr_flow_import, "make_engine", unexpected_engine)
    path = STOCK_FIXTURES / "stock_ranking_sample.json"
    assert kr_flow_import.main([
        "--market", "kospi", "--date", TUE.isoformat(), "--input", str(path), "--apply", *coverage,
    ]) == 1
    output = capsys.readouterr().out
    assert ("coverage_unverified" if not coverage else "row_count_mismatch") in output


def test_snapshot_preflight_fixture_follows_the_stored_ranking_contract(engine):
    def rank(market):
        publication = kr_flow_data.publication(engine, market, (TUE,), [])
        return build_board(market, (TUE,), publication=publication, now=NOW)["ranking"]

    path = STOCK_FIXTURES / "stock_ranking_sample.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    empty = rank("kospi")
    assert empty["status"] == "source_unavailable" and empty["items"] == []
    with pytest.raises(ValueError, match="row_count_mismatch"):
        kr_flow_import.save(engine, "kospi", TUE, {"OutBlock_1": data["OutBlock_1"][:-1]}, NOW, expected_rows=4)
    assert rank("kospi")["status"] == "source_unavailable"
    assert kr_flow_import.save(engine, "kospi", TUE, data, NOW, expected_rows=4) == 4
    assert rank("kosdaq")["status"] == "source_unavailable"
    result = rank("kospi")
    assert result["status"] == "available" and result["as_of"] == TUE.isoformat()
    assert [item["ticker"] for item in result["items"]] == ["000660.KS", "005930.KS", "035720.KS", "035420.KS"]
    assert [item["latest"]["turnover"]["value_krw"] for item in result["items"]] == [1200, 1200, 100, 0]


def test_index_snapshot_reads_only_the_requested_krx_series_and_dates(engine):
    def index(day, code, value):
        return {"api": "kospi_dd_trd", "bas_dd": day, "code": code, "fetched_at": NOW,
                "payload": {"CLSPRC_IDX": value}}

    with engine.begin() as conn:
        conn.execute(insert(krx_daily), [index(MON, "코스피", "2,300.25"),
                                         index(TUE, "코스피 200", "300")])
    assert kr_flow_data.index_snapshot(engine, "kospi", (MON, TUE)) == {
        "as_of": MON.isoformat(), "source": "krx_open_api", "published_at": None,
        "unit": "index_points", "value": 2300.25, "change_pct": None,
    }
    assert kr_flow_data.index_snapshot(engine, "kosdaq", (MON, TUE)) is None


@pytest.mark.parametrize(("raw", "basis", "expected"), [
    ("0.00", "20261124", 0),
    ("-0.53", "2026-11-24", -0.53),
    ("+1.25", "20261124", 1.25),
    (None, "20261124", None),
    ("-", "20261124", None),
    ("NaN", "20261124", None),
    ("inf", "20261124", None),
    ("1,25", "20261124", None),
    ("1_0", "20261124", None),
    ("1e2", "20261124", None),
    (True, "20261124", None),
    ("1.25", "20261123", None),
    ("1.25", None, None),
])
def test_index_change_uses_published_percent_only_on_the_matching_basis(engine, raw, basis, expected):
    payload = {"CLSPRC_IDX": "2,300.25", "OPNPRC_IDX": "2,280", "CMPPREVDD_IDX": "25.25"}
    if raw is not None:
        payload["FLUC_RT"] = raw
    if basis is not None:
        payload["BAS_DD"] = basis
    with engine.begin() as conn:
        conn.execute(insert(krx_daily).values(api="kosdaq_dd_trd", bas_dd=TUE, code="코스닥",
                                             payload=payload, fetched_at=NOW))
    result = kr_flow_data.index_snapshot(engine, "kosdaq", (MON, TUE))
    assert result["value"] == 2300.25
    assert result["as_of"] == TUE.isoformat()
    assert result["change_pct"] == expected


def test_market_summary_reuses_sealed_page_and_skips_provisional_records(monkeypatch):
    def flow(day, provisional):
        return {"date": day.isoformat(), "updated_at": None, "in_progress": provisional,
                "provisional": provisional, "investors": {"foreigner": {"buy": 10, "sell": 2, "net": 8}},
                "institution_breakdown": {}}

    async def get(namespace, key):
        assert (namespace, key) == ("market_flow", ("KOSPI", "1d"))
        return ({"value": {"market": "KOSPI", "interval": "1d", "source": "toss", "error": None,
                           "supported": True, "index": None, "fetched_at": NOW.isoformat(),
                           "records": [flow(TUE, True), flow(MON, False)]}, "ttl": 30.0}, 90.0, 90.0)

    monkeypatch.setattr(kr_flow_data.shared_cache, "aget", get)
    result = asyncio.run(kr_flow_data.market_summary("kospi", (MON, TUE), NOW, index=None))
    assert result == {"scope": "market", "status": "partial", "index": None,
                      "flow": {"as_of": MON.isoformat(), "source": "toss", "published_at": None, "unit": "KRW",
                               "investors": {"foreigner": {"buy": 10, "sell": 2, "net": 8}}}}


class FakeStockFlow:
    def __init__(self):
        self.asked = []
        self.front = []

    async def collect(self, codes, market, latest_session, *, budget_sec=2.0, front=()):
        self.asked.append((list(codes), market, latest_session))
        self.front.append(set(front))
        ticker = "005930.KS"
        return ([Turnover(ticker, market, latest_session, "kis", 1_000, trade_scope="all_sessions")],
                [ForeignFlow(ticker, market, latest_session, "kis", 100, 50, venue="krx", unit="KRW",
                             trade_scope="all_sessions")],
                [Ownership(ticker, market, MON, "kis", 50.0, denominator="listed_shares")])


def test_read_asks_kis_for_the_favorites_first_then_the_ranking_and_merges_its_rows(engine):
    rows = [_stock(TUE, "035420", "300"), _stock(TUE, "000660", "200"), _stock(TUE, "005930", "100")]
    with engine.begin() as conn:
        conn.execute(insert(krx_days), [{"api": API, "bas_dd": TUE, "rows": 3, "fetched_at": NOW}])
        conn.execute(insert(krx_daily), rows)
    favorites = [{"ticker": "005930.KS"}, {"ticker": "247540.KQ"}, {"ticker": "000270.KS"}, {"ticker": "NVDA"}]
    stock_flow = FakeStockFlow()
    result = asyncio.run(kr_flow_data.read(engine, "kospi", 2, favorites, NOW, stock_flow=stock_flow))
    assert stock_flow.asked == [(["005930", "000270", "035420", "000660"], "kospi", TUE)]
    assert stock_flow.front == [{"005930", "000270"}]    # #1338 only the favorites take the KIS queue's front turn
    assert [item["ticker"] for item in result["ranking"]["items"]] == ["035420.KS", "000660.KS", "005930.KS"]
    samsung = result["favorites"]["items"][0]
    assert samsung["history"][-1]["participation_pct"] == 7.5        # (100 + 50) / (2 x 1,000)
    assert samsung["latest_ownership"]["ratio_pct"] == 50.0
    assert result["sources"] == {"turnover": {"status": "available"}, "foreign_flow": {"status": "available"},
                                 "ownership": {"status": "available"}}

    for off in (None, KisStockFlow(None)):          # no KIS client (fake runs, no keys): the sources say so
        result = asyncio.run(kr_flow_data.read(engine, "kospi", 2, favorites, NOW, stock_flow=off))
        assert result["sources"]["foreign_flow"] == result["sources"]["ownership"] == {"status": "source_unavailable"}
        assert [item["ticker"] for item in result["ranking"]["items"]] == ["035420.KS", "000660.KS", "005930.KS"]
