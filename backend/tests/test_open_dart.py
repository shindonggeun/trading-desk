"""Open DART 공시검색 contract on a recorded-shape fixture (#934): parse, status codes, cache, key handling."""

import asyncio
import json
import logging
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from desk import dart_rss, macro_news, open_dart, stock_social
from tests.test_dart_rss import HYNIX_ID, RECEIPT, SAMSUNG, SAMSUNG_ID, document, item

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "open_dart_list_2026-11-24.json").read_text("utf-8"))
NOW = datetime(2026, 11, 24, 14, tzinfo=UTC)      # 2026-11-24 23:00 KST
KEY = "synthetic-open-dart-key"
HYNIX = "000660.KS"


@pytest.fixture
def keyed(monkeypatch, tmp_path):
    monkeypatch.setenv(open_dart.KEY_ENV, KEY)
    monkeypatch.delenv("SEC_EDGAR_USER_AGENT", raising=False)
    monkeypatch.setattr(macro_news, "CACHE", macro_news.Cache(cache_file=tmp_path / "macro_news.json"))


def answer(name):
    return httpx.Response(200, content=json.dumps(FIXTURE[name], ensure_ascii=False).encode())


def serve_fixture(calls):
    def serve(request):
        calls.append(request.url)
        return answer("samsung" if request.url.params["corp_code"] == SAMSUNG_ID else "hynix_empty")
    return serve


def test_parse_recorded_list_and_empty_answer():
    filings, truncated = open_dart.parse(FIXTURE["samsung"], dart_rss.COMPANIES[SAMSUNG])
    assert not truncated
    assert [(f.receipt, f.filed_on, f.report) for f in filings] == [
        ("20261124800101", date(2026, 11, 24), "기업설명회(IR)개최(안내공시)"),
        (RECEIPT, date(2026, 11, 23), "임원ㆍ주요주주특정증권등소유상황보고서"),
        ("20261114000300", date(2026, 11, 14), "분기보고서 (2026.09)"),
    ]
    assert open_dart.parse(FIXTURE["hynix_empty"], dart_rss.COMPANIES[HYNIX]) == ((), False)
    assert open_dart.parse({**FIXTURE["samsung"], "total_page": 2}, dart_rss.COMPANIES[SAMSUNG])[1] is True


def _row(**changes):
    return {**FIXTURE["samsung"], "list": [{**FIXTURE["samsung"]["list"][0], **changes}]}


@pytest.mark.parametrize("payload", [
    None, [], {"message": "no status"},
    _row(corp_code=HYNIX_ID), _row(rcept_no="2026112480010"), _row(rcept_dt="2026-11-24"),
    _row(report_nm="  \u200b "), _row(rcept_dt="20261125"), _row(rcept_dt="20261399", rcept_no="20261399800101"),
    {**FIXTURE["samsung"], "list": None},
    {**FIXTURE["samsung"], "list": FIXTURE["samsung"]["list"] * 34},
])
def test_parse_rejects_foreign_or_incomplete_rows(payload):
    with pytest.raises(ValueError):
        open_dart.parse(payload, dart_rss.COMPANIES[SAMSUNG])


def test_report_name_is_cleaned_and_bounded():
    [filing], _ = open_dart.parse(_row(report_nm="주요사항\n보고서\x00" + "가" * 300), dart_rss.COMPANIES[SAMSUNG])
    assert filing.report.startswith("주요사항 보고서 ") and len(filing.report) == open_dart.TITLE_MAX


def test_request_is_bounded_cached_per_company_and_day_and_coalesced(keyed):
    async def scenario():
        calls, tick = [], 0
        began, release = asyncio.Event(), asyncio.Event()

        async def serve(request):
            calls.append(request.url)
            began.set()
            await release.wait()
            return serve_fixture([])(request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            api = open_dart.OpenDart(client, clock=lambda: tick)
            first = asyncio.create_task(api.read(SAMSUNG, NOW))
            await began.wait()
            second = asyncio.create_task(api.read(SAMSUNG, NOW + timedelta(seconds=1)))
            release.set()
            listing, joined = await asyncio.gather(first, second)
            assert listing is joined and listing.checked_at == NOW and len(listing.filings) == 3
            assert await api.read(SAMSUNG, NOW + timedelta(minutes=5)) is listing
            assert (await api.read("NVDA", NOW)).reason == "unsupported_symbol"
            # 01:00 KST the next day: a new receipt-date window
            assert (await api.read(SAMSUNG, NOW + timedelta(hours=2))).checked_at == NOW + timedelta(hours=2)
        return calls

    calls = asyncio.run(scenario())
    assert len(calls) == 2
    assert dict(calls[0].params) == {"crtfc_key": KEY, "corp_code": SAMSUNG_ID, "page_no": "1", "page_count": "100",
                                     "bgn_de": "20261025", "end_de": "20261124"}
    assert calls[1].params["end_de"] == "20261125"


def test_without_key_no_request_is_made(monkeypatch):
    monkeypatch.delenv(open_dart.KEY_ENV, raising=False)

    def serve(request):
        raise AssertionError("no key, no request")

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            return await open_dart.OpenDart(client).read(SAMSUNG, NOW)

    assert asyncio.run(scenario()).reason == "not_configured"


@pytest.mark.parametrize(("response", "reason"), [
    ("key_rejected", "key_rejected"), ("ip_denied", "access_denied"), ("rate_limited", "rate_limited"),
    ("maintenance", "source_maintenance"), ({"status": "900", "message": "x"}, "source_error"),
    (302, "source_error"), (403, "access_denied"), (404, "not_found"), (429, "rate_limited"), (503, "source_error"),
    (None, "source_timeout"), (b"<html>not json</html>", "source_error"),
])
def test_failures_keep_only_the_desks_reason_briefly(keyed, response, reason):
    async def scenario():
        calls, tick = [], 0

        def serve(request):
            calls.append(request)
            if len(calls) > 1:
                return answer("samsung")
            if response is None:
                raise httpx.ReadTimeout(str(request.url), request=request)
            if isinstance(response, int):
                return httpx.Response(response, headers={"Location": "https://endpoint.example.invalid/"})
            if isinstance(response, bytes):
                return httpx.Response(200, content=response)
            body = FIXTURE[response] if isinstance(response, str) else response
            return httpx.Response(200, content=json.dumps(body, ensure_ascii=False).encode())

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve), follow_redirects=True) as client:
            api = open_dart.OpenDart(client, clock=lambda: tick)
            failed = await api.read(SAMSUNG, NOW)
            assert (failed.reason, failed.checked_at, failed.filings) == (reason, None, ())
            assert KEY not in repr(failed)
            assert await api.read(SAMSUNG, NOW + timedelta(seconds=1)) is failed
            tick = open_dart.ERROR_CACHE_SEC
            assert (await api.read(SAMSUNG, NOW)).reason is None
        assert len(calls) == 2

    asyncio.run(scenario())


def _read_all(serve_open_dart, serve_rss, tickers, days=7):
    async def scenario():
        async with (httpx.AsyncClient(transport=httpx.MockTransport(serve_open_dart)) as listed,
                    httpx.AsyncClient(transport=httpx.MockTransport(serve_rss)) as rss):
            stock_social.open_dart.API = open_dart.OpenDart(listed)
            stock_social.dart_rss.RSS = dart_rss.DartRss(rss)
            return [await stock_social.read(t, days, now=NOW) for t in tickers]
    return asyncio.run(scenario())


@pytest.fixture
def restore_clients():
    saved = open_dart.API, dart_rss.RSS
    yield
    open_dart.API, dart_rss.RSS = saved


def test_stock_social_lists_open_dart_reports_merged_with_rss_time(keyed, restore_clients):
    def rss(request):
        if request.url.params["crpCd"] == SAMSUNG_ID:
            return httpx.Response(200, content=document("삼성전자", item(), item("20261124000999",
                                                                             "Tue, 24 Nov 2026 13:01:00 GMT")))
        return httpx.Response(200, content=document("SK하이닉스"))

    calls = []
    samsung, soxx, hynix, nvda, short = _read_all(serve_fixture(calls), rss,
                                                  (SAMSUNG, "SOXX", HYNIX, "NVDA", SAMSUNG), days=7)
    filings = [row for row in samsung["items"] if row["kind"] == "filing"]
    assert [(row["source"], row["title"], row["at"], row["filed_date"], row["time_basis"]) for row in filings] == [
        ("open_dart", "삼성전자 기업설명회(IR)개최(안내공시)", None, "2026-11-24", "open_dart_receipt_date"),
        ("open_dart", "삼성전자 임원ㆍ주요주주특정증권등소유상황보고서", "2026-11-23T06:04:00+00:00", "2026-11-23",
         "dart_rss_pubdate"),
        ("dart_rss", "삼성전자 공시 (20261124000999)", "2026-11-24T13:01:00+00:00", None, "dart_rss_pubdate"),
    ]
    first = filings[0]
    assert first["url"] == dart_rss.LINK_PREFIX + "20261124800101" and first["relevance"] == "direct"
    assert first["publisher"] == "금융감독원 전자공시시스템" and "출처: 금융감독원 전자공시시스템" in first["summary"]
    assert (first["sentiment"], first["weight"], first["contribution"]) == (None, None, None)
    assert "합성 제출인" not in json.dumps(samsung, ensure_ascii=False)     # filer names are not shown
    assert KEY not in json.dumps(samsung)
    source = next(row for row in samsung["sources"] if row["id"] == "open_dart")
    assert (source["status"], source["reason"], source["updated_at"]) == ("available", None, NOW.isoformat())

    assert {row["relevance"] for row in soxx["items"] if row["source"] == "open_dart"} == {"indirect"}
    assert len([row for row in soxx["items"] if row["source"] == "open_dart"]) == 2      # 2026-11-14 is out of 7 days
    assert soxx["news"]["score"] is None and soxx["news"]["sample_count"] == 0
    hynix_source = next(row for row in hynix["sources"] if row["id"] == "open_dart")
    assert (hynix_source["status"], hynix_source["reason"]) == ("available", "no_recent_items")
    nvda_source = next(row for row in nvda["sources"] if row["id"] == "open_dart")
    assert (nvda_source["status"], nvda_source["reason"]) == ("unavailable", "unsupported_symbol")
    assert short == samsung | {"generated_at": short["generated_at"]}
    assert len(calls) == 2           # one request per company, the rest from the cache


def test_stock_social_open_dart_partial_and_failed_sources(keyed, restore_clients):
    def rss(request):
        return httpx.Response(200, content=document("삼성전자" if request.url.params["crpCd"] == SAMSUNG_ID
                                                    else "SK하이닉스"))

    def listed(request):
        return answer("samsung" if request.url.params["corp_code"] == SAMSUNG_ID else "rate_limited")

    soxl, hynix = _read_all(listed, rss, ("SOXL", HYNIX))
    by_id = {row["id"]: row for row in soxl["sources"]}
    assert (by_id["open_dart"]["status"], by_id["open_dart"]["reason"]) == ("partial", "partial_source")
    assert by_id["dart_rss"]["status"] == "available"
    failed = next(row for row in hynix["sources"] if row["id"] == "open_dart")
    assert (failed["status"], failed["reason"]) == ("unavailable", "rate_limited")
    assert hynix["items"] == []


def test_stock_social_open_dart_is_off_without_key_or_in_fake_runs(keyed, restore_clients, monkeypatch):
    def refuse(request):
        if "opendart" in request.url.host:
            raise AssertionError("Open DART must not be called")
        return httpx.Response(200, content=document("삼성전자"))

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as client:
            open_dart.API, dart_rss.RSS = open_dart.OpenDart(client), dart_rss.DartRss(client)
            disabled = await stock_social.read(SAMSUNG, 7, now=NOW, include_filings=False)
            monkeypatch.delenv(open_dart.KEY_ENV)
            unkeyed = await stock_social.read(SAMSUNG, 7, now=NOW)
        return disabled, unkeyed

    for result in asyncio.run(scenario()):
        source = next(row for row in result["sources"] if row["id"] == "open_dart")
        assert (source["status"], source["reason"]) == ("unavailable", "not_configured")


def test_httpx_request_log_never_shows_the_key(keyed, caplog):
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(serve_fixture([]))) as client:
            return await open_dart.OpenDart(client).read(SAMSUNG, NOW)

    with caplog.at_level("DEBUG", logger="httpx"):
        logging.getLogger("httpx").info('HTTP Request: %s %s "%s %d %s"', "GET",
                                        httpx.URL(open_dart.LIST_URL, params={"crtfc_key": KEY, "corp_code": "1"}),
                                        "HTTP/1.1", 200, "OK")
        assert asyncio.run(scenario()).reason is None
    text = caplog.text
    assert "crtfc_key=***" in text and KEY not in text
