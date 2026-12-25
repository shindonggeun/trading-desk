"""#601 KRX OPEN API collector. The fixtures are hand-made in KRX's documented shape (no real call, no key)."""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select

from desk import cli, krx
from desk.db import krx_daily, krx_days, make_engine, migrate

FIX = Path(__file__).parent / "fixtures" / "krx"
KEY = "test-key-not-real"
TUE = date(2026, 11, 17)                                   # a KRX business day
WED_0900 = datetime(2026, 11, 18, 0, 0, tzinfo=UTC)        # 09:00 KST the next day: TUE is published


def _fixture(name: str) -> dict:
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


class Krx:
    """A fake KRX: answers per (api, basDd) from `answers` (default: the api's fixture), records calls."""

    def __init__(self, answers=None, status=200):
        self.answers = answers or {}
        self.status = status
        self.calls: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.status != 200:
            return httpx.Response(self.status, json={})
        api = request.url.path.rsplit("/", 1)[-1].removesuffix(".json")
        day = request.url.params["basDd"]
        body = self.answers.get((api, day), self.answers.get(api))
        if body is None:
            body = _fixture(api) if (FIX / f"{api}.json").exists() else _fixture("closed_day")
            # Default fixtures replay the requested day; explicit answers retain their own dates.
            for row in body.get("OutBlock_1", ()):
                if "BAS_DD" in row:
                    row["BAS_DD"] = day
        return httpx.Response(200, json=body)


def _client(fake: Krx, clock=lambda: WED_0900, **kw) -> krx.Client:
    return krx.Client(KEY, transport=httpx.MockTransport(fake), clock=clock, sleep=lambda s: None, **kw)


@pytest.fixture
def engine(db_url):
    migrate(db_url)
    eng = make_engine(db_url)
    yield eng
    eng.dispose()


def _count(engine, table, **where) -> int:
    q = select(func.count()).select_from(table)
    for k, v in where.items():
        q = q.where(table.c[k] == v)
    with engine.connect() as conn:
        return conn.execute(q).scalar_one()


def test_numbers_come_as_strings_with_commas_and_dashes():
    assert krx.num("4,012.35") == 4012.35
    assert krx.num("-21.40") == -21.4
    assert krx.num("512,334,120") == 512334120
    assert krx.num("-") is None and krx.num("") is None and krx.num(None) is None and krx.num("N/A") is None


def test_a_call_carries_the_key_in_the_header_only_and_reads_the_outblock():
    fake = Krx()
    rows = _client(fake).fetch("kospi_dd_trd", TUE)
    req = fake.calls[0]
    assert str(req.url) == "https://data-dbg.krx.co.kr/svc/apis/idx/kospi_dd_trd.json?basDd=20261117"
    assert req.headers["AUTH_KEY"] == KEY and KEY not in str(req.url)
    assert [r["IDX_NM"] for r in rows][:2] == ["코스피", "코스피 200"]


def test_only_wrong_dated_rows_with_a_code_reject_the_response():
    good = {"IDX_NM": "코스피", "BAS_DD": TUE.isoformat()}
    stale = {"IDX_NM": "코스피 200", "BAS_DD": "20261116"}
    rows = [good, stale]
    client = _client(Krx({"kospi_dd_trd": {"OutBlock_1": rows}}))
    with pytest.raises(krx.KrxError, match="row date does not match the requested day"):
        client.fetch("kospi_dd_trd", TUE)

    rows[1] = {"BAS_DD": stale["BAS_DD"]}  # This row is already dropped by the store.
    assert client.fetch("kospi_dd_trd", TUE) == rows


def test_stored_rows_keep_krx_strings_and_one_row_per_code(engine):
    desk = krx.KrxDaily(engine, _client(Krx()), clock=lambda: WED_0900)
    out = desk.collect("kospi_dd_trd", [TUE])
    assert out["stored"] == 1 and out["rows"] == 3            # the duplicated 코스피 200 row kept once
    rows = desk.rows("kospi_dd_trd", TUE)
    kospi = next(r for r in rows if r["IDX_NM"] == "코스피")
    assert kospi["CLSPRC_IDX"] == "4,012.35" and krx.num(kospi["CLSPRC_IDX"]) == 4012.35
    opt = krx.KrxDaily(engine, _client(Krx())).collect("opt_bydd_trd", [TUE])
    assert opt["rows"] == 2
    put = next(r for r in desk.rows("opt_bydd_trd", TUE) if r["RGHT_TP_NM"] == "PUT")
    assert krx.num(put["IMP_VOLT"]) == 22.81 and krx.num(put["ACC_OPNINT_QTY"]) == 41002


def test_a_rerun_asks_only_for_the_days_it_lacks(engine):
    fake = Krx()
    desk = krx.KrxDaily(engine, _client(fake), clock=lambda: WED_0900)
    first, last = date(2026, 11, 9), TUE                     # Mon .. Tue: 7 business days, a weekend between
    days = desk.missing("kospi_dd_trd", first, last, WED_0900)
    assert days == [date(2026, 11, d) for d in (9, 10, 11, 12, 13, 16, 17)]   # Sat/Sun never asked
    desk.collect("kospi_dd_trd", days)
    assert len(fake.calls) == 7
    assert desk.missing("kospi_dd_trd", first, last, WED_0900) == []
    desk.collect("kospi_dd_trd", [TUE])                      # forced again: replaced, not doubled
    assert _count(engine, krx_daily, api="kospi_dd_trd", bas_dd=TUE) == 3
    assert _count(engine, krx_days, api="kospi_dd_trd") == 7


def test_a_day_is_not_asked_before_krx_publishes_it(engine):
    desk = krx.KrxDaily(engine, _client(Krx()))
    kst = krx.KST
    assert desk.missing("kospi_dd_trd", TUE, TUE, datetime(2026, 11, 18, 8, 0, tzinfo=kst)) == []
    assert desk.missing("kospi_dd_trd", TUE, TUE, datetime(2026, 11, 18, 8, 30, tzinfo=kst)) == [TUE]
    fri = date(2026, 11, 13)                                 # Friday's rows: Monday 08:30, not Saturday
    assert krx.ready_at(fri) == datetime(2026, 11, 16, 8, 30, tzinfo=kst)


def test_an_empty_answer_is_a_closed_day_only_once_it_is_old(engine):
    empty = {"kospi_dd_trd": _fixture("closed_day")}
    fake = Krx(empty)
    clock = [WED_0900]
    desk = krx.KrxDaily(engine, _client(fake, clock=lambda: clock[0]), clock=lambda: clock[0],
                        apis=("kospi_dd_trd",))
    out = desk.run()                                         # the last two weeks: all empty
    assert out[0]["later"] == 4 and out[0]["empty"] == 7     # the last 4 business days still recent
    n = len(fake.calls)
    clock[0] = WED_0900 + timedelta(hours=1)
    assert desk.run() == [] and len(fake.calls) == n         # the recent ones wait LATER_EVERY
    fake.answers = {}
    clock[0] = WED_0900 + krx.LATER_EVERY
    assert desk.run()[0]["rows"] == 12                       # published late: 3 rows a day
    assert _count(engine, krx_days, api="kospi_dd_trd", rows=0) == 7


def test_a_refused_service_is_skipped_for_hours_and_the_key_never_shows(engine, caplog):
    refused = {"respCode": "401", "respMsg": f"Unauthorized key {KEY}"}
    fake = Krx({"fut_bydd_trd": refused})
    desk = krx.KrxDaily(engine, _client(fake), clock=lambda: WED_0900, apis=("fut_bydd_trd", "kospi_dd_trd"))
    with pytest.raises(krx.Refused) as exc:
        desk.client.fetch("fut_bydd_trd", TUE)
    assert KEY not in str(exc.value)
    results = desk.run()
    assert results[0]["stopped"] == "refused" and results[1]["stopped"] is None
    assert KEY not in caplog.text
    asked = len([c for c in fake.calls if "fut_bydd_trd" in c.url.path])
    desk.run(WED_0900 + timedelta(hours=1))
    assert len([c for c in fake.calls if "fut_bydd_trd" in c.url.path]) == asked
    desk.run(WED_0900 + krx.REFUSED_FOR)
    assert len([c for c in fake.calls if "fut_bydd_trd" in c.url.path]) == asked + 1


def test_the_daily_quota_stops_every_service_until_midnight(engine):
    fake = Krx(status=429)
    desk = krx.KrxDaily(engine, _client(fake), clock=lambda: WED_0900)
    results = desk.run()
    assert len(results) == 1 and results[0]["stopped"] == "quota" and len(fake.calls) == 1
    with pytest.raises(krx.QuotaExceeded):
        desk.client.fetch("kospi_dd_trd", TUE)
    assert len(fake.calls) == 1                              # not even asked
    budget = _client(Krx(), budget=2)
    budget.fetch("kospi_dd_trd", TUE)
    budget.fetch("kospi_dd_trd", TUE)
    with pytest.raises(krx.QuotaExceeded):
        budget.fetch("kospi_dd_trd", TUE)


def test_without_a_key_nothing_is_asked(engine, monkeypatch, db_url, capsys):
    fake = Krx()
    desk = krx.KrxDaily(engine, krx.Client("", transport=httpx.MockTransport(fake)), clock=lambda: WED_0900)
    assert desk.run() == [] and fake.calls == []
    monkeypatch.setenv("DESK_DATABASE_URL", db_url)
    monkeypatch.delenv("DESK_KRX_API_KEY", raising=False)
    assert cli.main(["krx", "backfill", "--api", "kospi_dd_trd"]) == 2
    assert "DESK_KRX_API_KEY" in capsys.readouterr().err
    assert cli.main(["krx", "backfill", "--api", "nope"]) == 2
    assert cli.main(["krx", "status"]) == 0


def test_the_collector_runs_only_with_a_key_and_the_feeds_on():
    from desk.settings import Settings

    def s(**kw):
        return Settings(**{"krx_api_key": "", "fake_runs": False, "macro_interval_sec": 3600, **kw})

    assert krx.off_reason(s()) == "no_key"
    assert krx.off_reason(s(krx_api_key=KEY, fake_runs=True)) == "fake_runs"
    assert krx.off_reason(s(krx_api_key=KEY, macro_interval_sec=0)) == "feeds_off"
    assert krx.off_reason(s(krx_api_key=KEY)) is None
    assert KEY not in repr(s(krx_api_key=KEY))                                   # the key never shows


def test_without_a_key_the_desk_starts_and_says_why_krx_is_empty(db_url):
    from tests.test_api import OWNER, PASSWORD, _client

    with _client(db_url, login=False, krx_api_key="") as client:
        assert client.get("/api/health").status_code == 200
        client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD})
        jobs = {j["name"]: j for j in client.get("/api/status").json()["jobs"]}
        assert jobs["krx"]["state"] == "off" and jobs["listing"]["state"] in ("starting", "fresh", "error")
        empty = client.get("/api/market/futures/oi-history").json()
        assert empty["items"] == [] and empty["reason"] == "no_key"
        assert client.get("/api/market/flow?market=KOSPI&interval=1d").status_code == 200   # the rest as before


def test_backfill_from_the_cli_is_rerun_safe(engine, monkeypatch, db_url, capsys):
    fake = Krx()
    real = krx.Client

    def client(key, **kw):
        return real(key, transport=httpx.MockTransport(fake), sleep=lambda s: None)

    monkeypatch.setattr(krx, "Client", client)
    monkeypatch.setenv("DESK_DATABASE_URL", db_url)
    monkeypatch.setenv("DESK_KRX_API_KEY", KEY)
    args = ["krx", "backfill", "--api", "kospi_dd_trd", "--from", "2026-11-09", "--to", "2026-11-13"]
    assert cli.main(args) == 0
    assert len(fake.calls) == 5
    assert cli.main(args) == 0
    assert len(fake.calls) == 5                              # nothing left to ask
    assert cli.main(["krx", "backfill", "--api", "kospi_dd_trd", "--from", "2026-11-09", "--to",
                     "2026-11-17", "--max-calls", "1"]) == 0
    assert len(fake.calls) == 6
    assert KEY not in capsys.readouterr().out


def test_krx_error_text_and_odd_keys_stay_out_of_the_logs(engine, caplog):
    echo = {"respCode": "500", "respMsg": f"bad request {KEY.upper()} {KEY[:8]}"}
    with pytest.raises(krx.KrxError) as exc:
        _client(Krx({"kospi_dd_trd": echo})).fetch("kospi_dd_trd", TUE)
    assert str(exc.value).endswith("respCode 500") and KEY[:8] not in str(exc.value)
    fake = Krx()
    odd = krx.Client("키-not-ascii", transport=httpx.MockTransport(fake))
    assert not odd.enabled
    assert krx.KrxDaily(engine, odd).run(WED_0900) == [] and fake.calls == []
    assert "키" not in caplog.text


def test_a_pass_still_running_is_not_started_twice(engine):
    desk = krx.KrxDaily(engine, _client(Krx()), clock=lambda: WED_0900)
    with desk._running:                                      # the previous pass, past its timeout
        assert desk.run() == []
    assert desk.run()                                        # free again


def test_futures_rows_of_two_sessions_both_stay_and_true_repeats_are_counted(engine):
    row = {"BAS_DD": "20261117", "ISU_CD": "KR4101WC0006", "ISU_NM": "코스피200 F 202612", "TDD_CLSPRC": "553.10",
           "ACC_OPNINT_QTY": "251,330"}
    body = {"OutBlock_1": [{**row, "MKT_NM": "정규"}, {**row, "MKT_NM": "야간", "TDD_CLSPRC": "551.95"},
                           {**row, "MKT_NM": "정규"}, {"ISU_NM": "코드 없음"}]}
    desk = krx.KrxDaily(engine, _client(Krx({"fut_bydd_trd": body})), clock=lambda: WED_0900)
    out = desk.collect("fut_bydd_trd", [TUE])
    assert out["rows"] == 2 and out["dropped"] == 2
    assert sorted(r["MKT_NM"] for r in desk.rows("fut_bydd_trd", TUE)) == ["야간", "정규"]


def test_a_day_that_fails_is_skipped_not_a_wall(engine):
    bad = {("kospi_dd_trd", "20261112"): {"OutBlock_1": [], "OutBlock_2": []}}   # two blocks: an error
    fake = Krx(bad)
    desk = krx.KrxDaily(engine, _client(fake), clock=lambda: WED_0900, apis=("kospi_dd_trd",))
    out = desk.run()[0]
    assert out["failed"] == 1 and out["stopped"] is None and out["stored"] == 10
    n = len(fake.calls)
    assert desk.run(WED_0900 + timedelta(hours=1)) == [] and len(fake.calls) == n   # waits LATER_EVERY
    fake.answers = {}
    assert desk.run(WED_0900 + krx.LATER_EVERY)[0]["stored"] == 1
    down = Krx(status=503)
    stop = krx.KrxDaily(engine, _client(down), apis=("kosdaq_dd_trd",)).collect(
        "kosdaq_dd_trd", [date(2026, 11, d) for d in (9, 10, 11, 12, 13)], WED_0900)
    assert stop["stopped"] == "error" and stop["failed"] == krx.MAX_ERRORS and len(down.calls) == krx.MAX_ERRORS


def test_nonempty_answers_without_codes_are_retried_at_any_age(engine):
    api = "kospi_dd_trd"
    days = ("20261109", "20261117")
    fake = Krx({(api, day): {"OutBlock_1": [{"CLSPRC_IDX": "4,012.35"}]} for day in days})
    desk = krx.KrxDaily(engine, _client(fake), apis=(api,))

    failed = desk.run(WED_0900)[0]
    assert failed["failed"] == 2 and failed["empty"] == 0
    assert _count(engine, krx_days, api=api, rows=0) == 0
    assert desk.missing(api, date(2026, 11, 9), TUE, WED_0900) == [date(2026, 11, 9), TUE]

    fake.answers.clear()
    fake.calls.clear()
    assert desk.run(WED_0900 + timedelta(hours=1)) == []
    assert fake.calls == []
    recovered_at = WED_0900 + krx.LATER_EVERY
    assert desk.run(recovered_at)[0]["stored"] == 2
    assert [request.url.params["basDd"] for request in fake.calls] == list(days)
    assert desk.run(recovered_at) == []


def test_http_403_is_a_refusal_and_the_quota_comes_back_after_midnight_kst():
    with pytest.raises(krx.Refused):
        _client(Krx(status=403)).fetch("kospi_dd_trd", TUE)
    clock = [WED_0900]
    fake = Krx(status=429)
    client = _client(fake, clock=lambda: clock[0])
    with pytest.raises(krx.QuotaExceeded):
        client.fetch("kospi_dd_trd", TUE)
    clock[0] = datetime(2026, 11, 18, 14, 59, tzinfo=UTC)               # 23:59 KST: still spent
    with pytest.raises(krx.QuotaExceeded):
        client.fetch("kospi_dd_trd", TUE)
    assert len(fake.calls) == 1
    fake.status = 200
    clock[0] = datetime(2026, 11, 18, 15, 0, tzinfo=UTC)                # 00:00 KST
    assert client.fetch("kospi_dd_trd", TUE) and client.spent() == 1


def test_an_empty_open_day_turns_closed_after_seven_days_and_can_be_asked_again(engine, monkeypatch, db_url, capsys):
    desk = krx.KrxDaily(engine, _client(Krx({"kospi_dd_trd": _fixture("closed_day")})), clock=lambda: WED_0900)
    out = desk.collect("kospi_dd_trd", [date(2026, 11, 11), date(2026, 11, 12)])       # 7 and 6 days back
    assert out["empty"] == 1 and out["later"] == 1
    assert desk.missing("kospi_dd_trd", date(2026, 11, 11), date(2026, 11, 11), WED_0900) == []
    assert desk.missing("kospi_dd_trd", date(2026, 11, 11), date(2026, 11, 11), WED_0900,
                        refetch_empty=True) == [date(2026, 11, 11)]
    monkeypatch.setenv("DESK_DATABASE_URL", db_url)
    assert cli.main(["krx", "status"]) == 0
    assert "1 open day(s) with no rows" in capsys.readouterr().out


def test_the_cli_says_so_when_a_service_is_refused(engine, monkeypatch, db_url):
    fake = Krx({"kospi_dd_trd": _fixture("refused")})
    real = krx.Client
    monkeypatch.setattr(krx, "Client", lambda key, **kw: real(key, transport=httpx.MockTransport(fake),
                                                             sleep=lambda s: None))
    monkeypatch.setenv("DESK_DATABASE_URL", db_url)
    monkeypatch.setenv("DESK_KRX_API_KEY", KEY)
    assert cli.main(["krx", "backfill", "--api", "kospi_dd_trd", "--from", "2026-11-09", "--to", "2026-11-13"]) == 1
    assert len(fake.calls) == 1


def test_the_vkospi_row_of_the_derivatives_indices(engine):
    desk = krx.KrxDaily(engine, _client(Krx()), clock=lambda: WED_0900)
    assert desk.collect("drvprod_dd_trd", [TUE])["rows"] == 2
    vkospi = [r for r in desk.rows("drvprod_dd_trd", TUE) if r["IDX_NM"].replace(" ", "") == "코스피200변동성지수"]
    assert len(vkospi) == 1 and krx.num(vkospi[0]["CLSPRC_IDX"]) == 24.18


# --- #1450 why a call was refused, and the approval's last days -------------------------------------

REASONS = [("Unauthorized Key", "key"), ("Unauthorized API Call", "service"), ("Service suspended", "unknown")]
LABELS = {"key": "키 오류(인증키 확인)", "service": "서비스 미승인(포털에서 이용 신청 · 갱신)",
          "unknown": "사유 알 수 없음(키 · 이용 신청 확인)"}


def _answering(status: int, body) -> krx.Client:
    """A client whose every call gets this one answer (bytes as they are, anything else as JSON)."""
    content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return krx.Client(KEY, transport=httpx.MockTransport(lambda _req: httpx.Response(status, content=content)),
                      clock=lambda: WED_0900, sleep=lambda s: None)


def _refusal(status: int, body) -> krx.Refused:
    with pytest.raises(krx.Refused) as exc:
        _answering(status, body).fetch("fut_bydd_trd", TUE)
    assert exc.value.__cause__ is None and exc.value.__context__ is None    # a JSON error would hold the body
    assert KEY not in str(exc.value) and "nauthorized" not in str(exc.value)
    return exc.value


@pytest.mark.parametrize("status", [401, 403, 200])            # 200: the refusal is only in the body's respCode
@pytest.mark.parametrize("text, reason", [
    *REASONS,
    (" Unauthorized Key\n", "key"),
    ("unauthorized key", "unknown"),                           # only the two exact texts name a reason
    (f"Unauthorized Key {KEY}", "unknown"),
    ("", "unknown"),
    (None, "unknown"),
    (401, "unknown"),
    (["Unauthorized Key"], "unknown"),
    ({"Unauthorized Key": "Unauthorized Key"}, "unknown"),
])
def test_a_refusal_says_whether_the_key_or_the_service_was_refused(status, text, reason):
    assert _refusal(status, {"respCode": "401", "respMsg": text}).reason == reason


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("body", [
    b"", b"<html>Unauthorized Key</html>", b'{"respMsg": "Unauthorized Key"', b"\xff\xfe\x00\xd8", b"[" * 200_000,
    b'"Unauthorized Key"', b"[]", b"null", b"{}",
])
def test_a_refusal_with_an_unreadable_body_is_still_a_refusal(status, body):
    assert _refusal(status, body).reason == "unknown"


@pytest.mark.parametrize("status", [401, 200])
@pytest.mark.parametrize("text, reason", [*REASONS, (f"Unauthorized Key {KEY}", "unknown")])
def test_the_log_and_the_cooldown_name_the_reason_and_never_krx_text(engine, caplog, status, text, reason):
    desk = krx.KrxDaily(engine, _answering(status, {"respCode": "401", "respMsg": text}), clock=lambda: WED_0900,
                        apis=("fut_bydd_trd",))
    assert desk.run()[0]["stopped"] == "refused"
    assert desk.cooldowns(WED_0900) == [
        ("krx_refused_fut_bydd_trd", f"KRX fut_bydd_trd 거절: {LABELS[reason]}", WED_0900 + krx.REFUSED_FOR)]
    assert desk.cooldowns(WED_0900 + krx.REFUSED_FOR) == []
    said = {"key": "wrong key", "service": "service not approved", "unknown": "reason unknown"}
    assert [name for name, words in said.items() if words in caplog.text] == [reason]
    assert KEY not in caplog.text and text not in caplog.text


def _desk_app(db_url, monkeypatch, *jobs: str, role: str = "collector", accounts: bool = True, **settings):
    """The app with the KRX collector on, running only ``jobs`` (none: every job idles)."""
    from desk.api import create_app
    from desk.runner import make_fake_runner
    from desk.settings import Settings
    from tests.test_split_followups import _accounts, _run_only

    if accounts:                              # False: another app on a database that has them
        _accounts(db_url)
    _run_only(monkeypatch, *jobs)
    return create_app(Settings(**{
        "database_url": db_url, "role": role, "broker": "mock", "fake_runs": False, "krx_api_key": KEY,
        "krx_approval_until": "", "macro_interval_sec": 3600, "redis_url": "", "redis_sentinels": (),
        "report_every_days": 0, **settings}), runner=make_fake_runner(0))


def test_the_status_page_names_each_services_reason(db_url, monkeypatch, caplog):
    from fastapi.testclient import TestClient

    from tests.test_split_followups import _first_pass, _login

    texts = {"kospi_dd_trd": "Unauthorized Key", "fut_bydd_trd": "Unauthorized API Call"}

    def refuse(request: httpx.Request) -> httpx.Response:
        api = request.url.path.rsplit("/", 1)[-1].removesuffix(".json")
        return httpx.Response(401, json={"respCode": "401", "respMsg": texts.get(api, f"Unauthorized Key {KEY}")})

    real = krx.Client
    monkeypatch.setattr(krx, "Client", lambda key: real(key, transport=httpx.MockTransport(refuse),
                                                        sleep=lambda s: None))
    with TestClient(_desk_app(db_url, monkeypatch, "krx"), base_url="https://testserver") as client:
        assert client.get("/api/status").status_code == 401                      # still behind the login
        _login(client)
        assert _first_pass(client, "krx")["state"] == "error"
        answer = client.get("/api/status")
    labels = {c["name"]: c["label"] for c in answer.json()["cooldowns"] if c["name"].startswith("krx_")}
    reasons = {"kospi_dd_trd": "key", "fut_bydd_trd": "service"}
    assert labels == {f"krx_refused_{api}": f"KRX {api} 거절: {LABELS[reasons.get(api, 'unknown')]}"
                      for api in krx.APIS}
    assert "krx_approval" not in answer.json()                                   # no expiry date set
    for text in (answer.text, caplog.text):
        assert KEY not in text and "Unauthorized Key" not in text and "Unauthorized API Call" not in text


def test_a_split_api_shows_the_collectors_refusals_through_the_shared_cache(db_url, monkeypatch):
    """#688: the collector's memory holds the refusals, the api answers /api/status."""
    import time

    import fakeredis
    from fastapi.testclient import TestClient

    from desk import shared_cache
    from tests.test_split_followups import _login

    texts = {"kospi_dd_trd": "Unauthorized Key", "fut_bydd_trd": "Unauthorized API Call"}
    approved = {"now": False}

    def refuse(request: httpx.Request) -> httpx.Response:
        if approved["now"]:
            return httpx.Response(200, json=_fixture("closed_day"))
        api = request.url.path.rsplit("/", 1)[-1].removesuffix(".json")
        return httpx.Response(401, json={"respMsg": texts.get(api, f"Unauthorized Key {KEY}")})

    real, server = krx.Client, fakeredis.FakeServer()
    monkeypatch.setattr(krx, "Client", lambda key: real(key, transport=httpx.MockTransport(refuse),
                                                        sleep=lambda s: None))

    def fake_redis(_settings=None):              # each app closes its clients at the end: new ones per app
        shared_cache.use(fakeredis.FakeStrictRedis(server=server, decode_responses=True),
                         fakeredis.FakeAsyncRedis(server=server, decode_responses=True), "one-secret")

    monkeypatch.setattr(shared_cache, "configure", fake_redis)
    monkeypatch.setattr(shared_cache, "listener",
                        lambda settings: fakeredis.FakeAsyncRedis(server=server, decode_responses=True))

    def refused(client) -> dict:
        return {c["name"]: c["label"] for c in client.get("/api/status").json()["cooldowns"]
                if c["name"].startswith("krx_")}

    def app(m, *jobs, **kw):
        return TestClient(_desk_app(db_url, m, *jobs, **kw), base_url="https://testserver")

    def shared_when(ready) -> None:
        deadline = time.monotonic() + 30
        while not ready(shared_cache.get(krx.SHARED_NS, "all")):
            assert time.monotonic() < deadline, "the collector shared nothing"
            time.sleep(0.05)

    try:
        with monkeypatch.context() as m, app(m, "krx") as client:
            _login(client)
            shared_when(lambda hit: hit is not None)
            collectors = refused(client)
        with monkeypatch.context() as m, app(m, role="api", accounts=False) as client:
            _login(client)
            assert refused(client) == collectors
            assert len(collectors) == len(krx.APIS)
            assert collectors["krx_refused_kospi_dd_trd"].endswith(LABELS["key"])
            shared_cache.use(None, None)                                         # no Redis: nothing to show, no error
            assert refused(client) == {}
        approved["now"] = True                                                   # approved, the collector restarted
        with monkeypatch.context() as m, app(m, "krx", accounts=False):
            shared_when(lambda hit: hit is not None and hit[0] == {})
        with monkeypatch.context() as m, app(m, role="api", accounts=False) as client:
            _login(client)
            assert refused(client) == {}                                         # not the old ones for six hours
    finally:
        shared_cache.use(None, None)


def test_only_refusals_of_our_own_shape_are_read_back(engine):
    desk = krx.KrxDaily(engine, _answering(401, {"respMsg": "Unauthorized Key"}), clock=lambda: WED_0900,
                        apis=("fut_bydd_trd",))
    desk.run()
    shared = json.loads(json.dumps(desk.refusals(WED_0900)))
    assert krx.read_refusals(shared, WED_0900) == {"fut_bydd_trd": (WED_0900, "key")}
    assert desk.refusals(WED_0900 + krx.REFUSED_FOR) == {}
    now = WED_0900.isoformat()
    for bad in (None, [], "x", {"other": [now, "key"]}, {"fut_bydd_trd": [now, "Unauthorized Key"]},
                {"fut_bydd_trd": ["soon", "key"]}, {"fut_bydd_trd": ["2026-11-18T00:00:00", "key"]},
                {"fut_bydd_trd": [now]}, {"fut_bydd_trd": [now, ["key"]]}, {"fut_bydd_trd": now},
                {"fut_bydd_trd": [(WED_0900 + timedelta(seconds=1)).isoformat(), "key"]}):
        assert krx.read_refusals(bad, WED_0900) == {}


def test_a_body_nested_past_the_parser_is_one_failed_day_not_a_broken_pass(engine):
    client = krx.Client(KEY, transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"[" * 200_000)),
                        clock=lambda: WED_0900, sleep=lambda s: None)
    results = krx.KrxDaily(engine, client, clock=lambda: WED_0900, apis=("kospi_dd_trd", "fut_bydd_trd")).run()
    assert [r["stopped"] for r in results] == ["error", "error"]


UNTIL = date(2027, 12, 22)


@pytest.mark.parametrize("at, left", [
    (datetime(2027, 11, 21, 3, 0, tzinfo=UTC), None),                            # 31 days before
    (datetime(2027, 11, 21, 14, 59, 59, tzinfo=UTC), None),                      # 23:59:59 KST, still 31
    (datetime(2027, 11, 21, 15, 0, tzinfo=UTC), 30),                             # 00:00 KST; UTC says the 21st
    (datetime(2027, 12, 21, 15, 0, tzinfo=UTC), 0),                              # the last day begins in Korea
    (datetime(2027, 12, 22, 14, 59, 59, tzinfo=UTC), 0),                         # and is valid to its end
    (datetime(2027, 12, 22, 15, 0, tzinfo=UTC), -1),                             # over; UTC still says the 22nd
    (datetime(2028, 1, 1, 3, 0, tzinfo=UTC), -10),
])
def test_the_approval_notice_starts_30_korean_days_before_and_counts_past_the_end(at, left):
    assert krx.approval_notice(UNTIL, at) == (None if left is None else {"expires": "2027-12-22", "left_days": left})
    assert krx.approval_notice(None, at) is None


def test_the_approval_date_is_read_strictly_and_a_bad_value_is_never_logged(caplog):
    assert krx.approval_date("2027-12-22") == krx.approval_date(" 2027-12-22\n") == UNTIL
    assert krx.approval_date("") is None and krx.approval_date("  ") is None
    assert caplog.records == []
    for bad in (KEY, "20271222", "2027-W51-3", "2027/12/22", "2027-13-01", "2027-02-29", "22-12-2027",
                "2027-12-22 23:59", "２０２７-12-22"):
        caplog.clear()
        assert krx.approval_date(bad) is None
        assert [r.levelname for r in caplog.records] == ["WARNING"]
        assert "DESK_KRX_APPROVAL_UNTIL" in caplog.text and bad not in caplog.text
        assert caplog.records[0].exc_info is None


def _approval_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "approval" in r.getMessage()]


def test_the_collector_warns_once_a_korean_day_near_the_end_of_the_approval(engine, caplog):
    desk = krx.KrxDaily(engine, _client(Krx()), clock=lambda: WED_0900, apis=(), approval_until=UNTIL)
    for at, lines in (
        (datetime(2027, 11, 21, 14, 45, tzinfo=UTC), 0),                         # 31 days left
        (datetime(2027, 11, 21, 15, 0, tzinfo=UTC), 1),                          # 30
        (datetime(2027, 11, 21, 15, 15, tzinfo=UTC), 1),                         # the next pass, the same day
        (datetime(2027, 11, 22, 14, 45, tzinfo=UTC), 1),                         # UTC's date changed, Korea's did not
        (datetime(2027, 11, 22, 15, 0, tzinfo=UTC), 2),                          # 29
    ):
        desk.run(at)
        assert len(_approval_lines(caplog)) == lines, at
    assert "30 day(s)" in _approval_lines(caplog)[0] and "29 day(s)" in _approval_lines(caplog)[1]
    assert {r.levelname for r in caplog.records} == {"WARNING"}
    caplog.clear()
    desk.run(datetime(2027, 12, 22, 3, 0, tzinfo=UTC))
    desk.run(datetime(2027, 12, 25, 3, 0, tzinfo=UTC))
    today, over = _approval_lines(caplog)
    assert "ends today" in today and "ended 3 day(s) ago" in over
    assert "2027-12-22" in today and "2027-12-22" in over


def test_a_pass_that_is_turned_away_does_not_warn(engine, caplog):
    at = datetime(2027, 12, 1, 0, 0, tzinfo=UTC)
    desk = krx.KrxDaily(engine, _client(Krx()), clock=lambda: at, apis=(), approval_until=UNTIL)
    with desk._running:                                                          # another pass still running
        desk.run()
    assert _approval_lines(caplog) == []
    desk.run()
    assert len(_approval_lines(caplog)) == 1
    krx.KrxDaily(engine, _client(Krx()), clock=lambda: at, apis=()).run()        # no date set: nothing to say
    assert len(_approval_lines(caplog)) == 1


@pytest.mark.parametrize("until, today, notice", [
    ("2027-12-22", date(2027, 11, 21), None),
    ("2027-12-22", date(2027, 11, 22), {"expires": "2027-12-22", "left_days": 30}),
    ("2027-12-22", date(2027, 12, 23), {"expires": "2027-12-22", "left_days": -1}),
    ("", date(2027, 12, 23), None),
    ("misplaced-secret", date(2027, 12, 23), None),                              # starts anyway, the notice off
])
def test_the_status_page_carries_the_approval_only_near_its_end(db_url, monkeypatch, caplog, until, today, notice):
    from fastapi.testclient import TestClient

    from tests.test_split_followups import _login

    app = _desk_app(db_url, monkeypatch, krx_approval_until=until)
    monkeypatch.setattr(krx, "kst_today", lambda at: today)
    with TestClient(app, base_url="https://testserver") as client:
        _login(client)
        answer = client.get("/api/status")
    body = answer.json()
    assert answer.status_code == 200
    assert body.get("krx_approval") == notice and ("krx_approval" in body) == (notice is not None)
    assert not [c for c in body["cooldowns"] if c["name"].startswith("krx_")]    # the page draws those as waits
    assert "misplaced-secret" not in caplog.text + answer.text
    assert ("DESK_KRX_APPROVAL_UNTIL" in caplog.text) == (until == "misplaced-secret")


def test_the_approval_date_comes_from_the_environment(monkeypatch):
    from desk.settings import Settings

    monkeypatch.setenv("DESK_KRX_APPROVAL_UNTIL", "2027-12-22")
    assert Settings().krx_approval_until == "2027-12-22"
    assert "2027-12-22" not in repr(Settings())                                  # a key pasted here must not show
    monkeypatch.delenv("DESK_KRX_APPROVAL_UNTIL")
    assert Settings().krx_approval_until == ""
