"""Exercise the real collector job across a holiday and restarts with a fixed KRX transport."""

from datetime import date, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from desk import day_call_krx, krx
from desk.api import create_app
from desk.db import krx_daily, krx_days, make_engine
from desk.runner import make_fake_runner
from desk.settings import Settings
from tests.test_krx import KEY, Krx, _count, _fixture
from tests.test_split_followups import _accounts, _first_pass, _login, _run_only, _status

THURSDAY = date(2026, 10, 8)
HOLIDAY = date(2026, 10, 9)
MONDAY = date(2026, 10, 12)
TUESDAY = date(2026, 10, 13)
SERVICES = {"kospi_dd_trd": "코스피", "kosdaq_dd_trd": "코스닥"}


def _rows(code: str, day: date, close: str = "4,012.35") -> dict:
    raw = _fixture("kospi_dd_trd")["OutBlock_1"][0]
    return {"OutBlock_1": [{**raw, "IDX_NM": code, "BAS_DD": day.strftime("%Y%m%d"), "CLSPRC_IDX": close}]}


@pytest.mark.parametrize("failure", ["refused", "stale_date"])
def test_collector_first_pass_survives_partial_response_and_resumes_from_the_persisted_day(
    db_url, tmp_path, monkeypatch, failure,
):
    _accounts(db_url)
    _run_only(monkeypatch, "krx")
    client_class, collector_class = krx.Client, krx.KrxDaily
    engine = make_engine(db_url)
    clock = datetime(2026, 10, 9, 8, 30, tzinfo=krx.KST)
    fake = Krx()
    for api, code in SERVICES.items():
        fake.answers[(api, THURSDAY.strftime("%Y%m%d"))] = _rows(code, THURSDAY)
        fake.answers[(api, MONDAY.strftime("%Y%m%d"))] = _rows(code, MONDAY, "4,019.00")
    failed_call = ("kosdaq_dd_trd", THURSDAY.strftime("%Y%m%d"))
    thursday_kosdaq = fake.answers[failed_call]
    fake.answers[failed_call] = (
        _fixture("refused") if failure == "refused" else _rows("코스닥", THURSDAY - timedelta(days=1), "3,999.00")
    )

    def offline(*_args, **_kwargs):
        raise AssertionError("only the mock KRX transport is allowed")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", offline)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", offline)

    def fake_client(key):
        assert key == KEY
        return client_class(KEY, transport=httpx.MockTransport(fake), clock=lambda: clock, sleep=lambda _: None)

    def timed_collector(engine, client, *, approval_until):
        return collector_class(engine, client, clock=lambda: clock, apis=tuple(SERVICES),
                               approval_until=approval_until)

    monkeypatch.setattr(krx, "Client", fake_client)
    monkeypatch.setattr(krx, "KrxDaily", timed_collector)

    def boot(day, minute=30, *, key=KEY, state="fresh"):
        nonlocal clock
        clock = datetime(day.year, day.month, day.day, 8, minute, tzinfo=krx.KST)
        settings = Settings(
            database_url=db_url, role="collector", broker="mock", fake_runs=False, krx_api_key=key,
            macro_interval_sec=3600, redis_url="", redis_sentinels=(), kis_app_key="", kis_app_secret="",
            report_every_days=0,
        )
        with TestClient(create_app(settings, runner=make_fake_runner(0)), base_url="https://testserver") as client:
            assert client.get("/api/health").status_code == 200
            _login(client)
            job = _status(client)["krx"] if not key else _first_pass(client, "krx")
            assert job["state"] == state
        routes = [(req.url.path.rsplit("/", 1)[-1].removesuffix(".json"), req.url.params["basDd"])
                  for req in fake.calls]
        fake.calls.clear()
        return routes

    def stored_thursday(api):
        with engine.connect() as conn:
            return conn.execute(select(krx_daily.c.payload, krx_daily.c.fetched_at).where(
                krx_daily.c.api == api, krx_daily.c.bas_dd == THURSDAY,
            )).one()

    try:
        # Begin with the archive caught up through Wednesday.
        seed = collector_class(engine, fake_client(KEY), clock=lambda: clock)
        for day in krx.open_days(THURSDAY - timedelta(days=krx.CATCH_UP_DAYS), THURSDAY - timedelta(days=1)):
            for api, code in SERVICES.items():
                seed.store(api, day, _rows(code, day)["OutBlock_1"], clock)

        assert boot(HOLIDAY) == []
        assert boot(MONDAY, 29) == []
        assert boot(MONDAY, key="", state="off") == []
        assert _count(engine, krx_days, bas_dd=THURSDAY) == 0

        assert boot(MONDAY, state="error" if failure == "refused" else "fresh") == [
            ("kospi_dd_trd", "20261008"), ("kosdaq_dd_trd", "20261008"),
        ]
        assert _count(engine, krx_days, api="kospi_dd_trd", bas_dd=THURSDAY, rows=1) == 1
        assert _count(engine, krx_days, api="kosdaq_dd_trd", bas_dd=THURSDAY) == 0
        assert _count(engine, krx_daily, api="kosdaq_dd_trd", bas_dd=THURSDAY) == 0
        assert _count(engine, krx_daily, bas_dd=MONDAY) == 0
        kospi_before = stored_thursday("kospi_dd_trd")

        fake.answers[failed_call] = thursday_kosdaq
        assert boot(MONDAY, 45) == [("kosdaq_dd_trd", "20261008")]
        assert _count(engine, krx_days, bas_dd=THURSDAY, rows=1) == 2
        assert stored_thursday("kospi_dd_trd") == kospi_before
        kosdaq_after = stored_thursday("kosdaq_dd_trd")
        assert kosdaq_after.payload == thursday_kosdaq["OutBlock_1"][0]
        assert kosdaq_after.fetched_at - kospi_before.fetched_at == timedelta(minutes=15)
        assert boot(MONDAY, 59) == []
        assert boot(TUESDAY) == [("kospi_dd_trd", "20261012"), ("kosdaq_dd_trd", "20261012")]
        for day in (THURSDAY, MONDAY):
            assert _count(engine, krx_days, bas_dd=day, rows=1) == 2
            assert _count(engine, krx_daily, bas_dd=day) == 2
        assert _count(engine, krx_days, bas_dd=HOLIDAY) == 0
        assert _count(engine, krx_daily, bas_dd=TUESDAY) == 0

        export = tmp_path / "krx_kospi.json"
        day_call_krx.export(engine, export)
        rows = day_call_krx.load_file(export)
        assert sorted(rows)[-2:] == [THURSDAY, MONDAY]
        assert [bar.close for bar in day_call_krx.bars(rows)[-2:]] == [4012.35, 4019.0]
    finally:
        engine.dispose()
