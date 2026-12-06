# 종목별 뉴스·공시 심리 관찰 (#934)

`GET /api/stock-social?ticker=SOXX&days=7`는 기존 세션 인증으로 조회한다.
기본 종목은 `SOXX`이고 기본 기간은 7일이다. 기간은 1~30일이며 잘못된 종목 형식이나
기간은 422를 반환한다. 요청 시 뉴스 원문을 방문하거나 분석·모델 작업을 시작하지 않는다.

## 화면 계약 (#936)

- `ticker`, `days`, `generated_at`, `method`, `coverage`, `news`, `community`,
  `sources[]`, `items[]`가 최상위 필드다. `generated_at`은 응답 산정 기준 UTC 시각이다.
- `method.version`은 `headline-rules-v1`, `baseline`은 50,
  `min_samples`는 3이며 `min_publishers`는 2다. `coverage.requested_days`와
  `news_max_days`를 함께 표시할 수 있다. GDELT 뉴스는 기존 최대 72시간의 제한된 캐시에 있다.
- `news`와 `community`는 `status`, nullable `score`, `sample_count`, `reason`,
  `updated_at`을 담는다. 뉴스는 `publisher_count`도 제공한다. 점수가 없으면 `score: null`이다.
  `available`, `partial`, `insufficient`, `stale`, `unavailable`을 구분한다.
  `partial`은 일부 스냅샷에 문제가 있어도 남은 최신 뉴스가 산정 기준을 충족했다는 뜻이다.
  뉴스가 충분해도 공시와 커뮤니티의 상태는 각 출처에서 따로 확인한다.
- `sources[]`는 `id`, `status`, `reason`, `updated_at`, `prior_http_status`를 제공한다.
  과거 HTTP 코드는 당시 관측이며 요청할 때 다시 확인한 결과가 아니다.
  `updated_at`은 출처 상태의 기준 시각이다. GDELT는 뉴스 신선도 기준 시각을, SEC는 응답 조회
  기준 시각을 반환한다. DART RSS는 사용한 회사별 피드 중 가장 오래된 성공 조회 시각을 반환하며
  캐시를 읽어도 이 시각은 바뀌지 않는다. 개별 공시의 시각은 `items[]`에서 확인한다.
- `items[]`는 `kind`(`news` 또는 `filing`), `source`, `publisher`, `title`,
  `summary`, `url`, `at`, `filed_date`, `time_basis`, `relevance`, `tags`,
  `sentiment`, `reason`, `weight`, `contribution`, `stale`로 구성된다.
  `time_basis`가 `gdelt_seen`이면 `at`은 GDELT의 발견 시각이다. `edgar_acceptance`는 SEC
  접수 시각을 뜻하며, 날짜만 있는 `edgar_filing_date`는 `at` 대신 `filed_date`를 사용한다.
  `dart_rss_pubdate`의 `at`은 피드가 제공한 시간대 포함 시각이다. 별도 접수일이나 공표 지연은
  이 시각으로 추정하지 않는다.
  `open_dart_receipt_date`는 Open DART 공시검색의 접수일(한국 날짜)만 있다는 뜻으로 `at`은 null,
  `filed_date`가 접수일이다. 같은 접수번호가 DART RSS에도 있으면 한 항목으로 합치고 보고서명은 Open DART,
  `at`과 `time_basis`(`dart_rss_pubdate`)는 RSS 것을 쓴다. `source`는 `open_dart`로 남는다.
  공시나 계산에 반영하지 않은 항목은 `weight`와 `contribution`이 null이다.
- `relevance`가 `direct`인 항목은 종목이나 발행사를 직접 식별한다. `indirect`는
  SOXX·SOXL과 관련된 반도체 산업·기업 자료다. 종목과 테마의 연결이 현재 ETF 편입을 뜻하지 않는다.

## 출처와 이용 범위

| 출처 | 사용 범위와 실제 확인 |
| --- | --- |
| GDELT DOC | 기존 거시 뉴스 캐시에서 제목, 매체, 링크와 발견 시각을 읽는다. 최대 72시간, 주제별 건수 제한이 있다. 개발 환경에서 실행한 공개 DOC 조회는 성공하지 않아 캐시 계약과 합성 응답으로 검증했다. [GDELT DOC 기사 목록](https://blog.gdeltproject.org/gdelt-doc-2-0-api-debuts/amp/) |
| 기존 종목 뉴스, Google News RSS, 뉴스 다이제스트 | 관련 경로와 캐시를 확인했다. Google·Yahoo 데이터는 새 용도에 대한 표시 조건을 확인하지 못해 이번 응답에 포함하지 않는다. 기존 모델 다이제스트와 별도로 제목에 대한 고정 규칙을 적용한다. [Google News 이용 조건](https://www.google.com/intl/en_us/terms_google_news.html) |
| SEC EDGAR | 공개 submissions 메타데이터를 발행사로 연결한다. 등록된 사용자 에이전트와 기존 캐시를 사용하며 요청을 제한한다. SEC에서 공개한 NVIDIA 제출 JSON 접근을 확인했다. 공시 유형과 접수 날짜·원문 링크를 제공한다. [EDGAR API](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) · [SEC Fair Access](https://www.sec.gov/about/developer-resources) · [NVIDIA 제출 메타데이터](https://data.sec.gov/submissions/CIK0001045810.json) |
| Open DART 공시 검색 | 발급된 인증키(`OPEN_DART_API_KEY`, 선택)가 필요하다. 공시검색 API 데이터에는 출처표시 제1유형이 명시돼 있어 보고서명·접수번호·접수일·DART 원문 링크만 `출처: 금융감독원 전자공시시스템`과 함께 표시한다. 제출인 이름과 공시 본문은 담지 않는다. 키가 없거나 가짜 실행이면 `not_configured`이고 요청하지 않는다. 개발 환경에는 발급 키가 없어 실제 응답 대신 공식 가이드 형식의 녹화 픽스처(`backend/tests/fixtures/open_dart_list_2026-11-24.json`)로 검증했다. [Open DART 공시검색](https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS001&apiId=2019001) · [공시검색 API 이용허락범위](https://www.data.go.kr/data/3075133/openapi.do) |
| 금융감독원 DART 회사별 RSS | 공식 안내에 따라 인증된 1인용 화면에서 RSS 독자 범위로 회사별 공시를 표시한다. 삼성전자 및 SK하이닉스의 공식 피드와 회사명, 접수번호 링크, 오프셋 시각을 확인했다. 응답에는 자체 라벨·금감원 출처·시각·원문 링크를 담는다. RSS의 외부 재배포·상업 이용 허가까지 확인하지 않았다. [DART RSS 안내](https://dart.fss.or.kr/introduction/content6.do) |
| 회사·ETF 운용사 IR/RSS | 삼성전자 뉴스룸은 자체 제작 기사와 외부 작성 콘텐츠의 조건이 다르며 임의 가공을 제한한다. SK하이닉스 한국어 뉴스룸은 출처 표시와 비상업 이용 등 조건을 두고 영문 뉴스룸은 자동 수집을 제한한다. NVIDIA의 공개 RSS 이용 안내에서 별도 앱의 기사 재게시 조건을 확인하지 못했다. iShares와 Direxion의 공식 제품 페이지는 상품·업종 관계를 확인하는 데 사용했다. 기사별 권리와 앱 내 표시가 확인될 때까지 `issuer_ir`는 미연결이다. [삼성전자 이용 안내](https://news.samsung.com/kr/삼성전자-뉴스룸-콘텐츠-이용에-대한-안내) · [SK하이닉스 이용 안내](https://news.skhynix.co.kr/guideline/) · [NVIDIA 공식 RSS](https://investor.nvidia.com/investor-resources/rss/default.aspx) · [iShares SOXX](https://www.ishares.com/us/products/239705/ISHARES-PHLX-SEMICONDUCTOR-ETF) · [Direxion SOXL](https://www.direxion.com/product/daily-semiconductor-bull-bear-3x-etfs) · [Direxion 이용 조건](https://www.direxion.com/legal) |
| Reddit | 정식 API 이용·표시 승인이 확인된 연결이 없다. #861의 Reddit RSS 404를 과거 관측으로 반환한다. [Reddit Data API 조건](https://redditinc.com/policies/data-api-terms) |
| Stocktwits | 공식 등록 페이지는 신규 애플리케이션 접수를 중단했다고 안내한다. #861의 403을 과거 관측으로 반환한다. [Stocktwits 개발자 페이지](https://api.stocktwits.com/developers) · [Stocktwits 이용 조건](https://stocktwits.com/about/legal/terms/) |

기사 전문과 소셜 게시물은 이 기능의 응답에 들어가지 않는다. 제목에 대한 짧은 분류 근거를 제공하고
원문은 링크로 연다. SEC 공시는 서식·접수 메타데이터에 근거하며 그 자체는 득점 표본에 포함하지 않는다.
SEC의 종목·CIK 연결이 없는 경우 `symbol_unmapped`를 반환한다. ETF 신탁의 제출 자료에서 개별
시리즈나 클래스를 식별하는 별도 조회는 제공하지 않는다.

### DART RSS 조회 범위

삼성전자(`005930.KS`)와 SK하이닉스(`000660.KS`) 공시는 각 종목에서 직접 근거로 제공한다.
SOXX·SOXL에서는 두 회사 공시를 반도체 산업의 간접 근거로 표시한다. ETF 자체 공시나 현재 보유 종목을
뜻하지 않는다. 공식 피드는 최근 5영업일을 제공하므로 요청 기간이 더 길어도 과거치를 추가 조회하지 않는다.
유효한 피드에서 기간 내 공시가 0건이면 출처는 사용 가능이며, 일부 피드 실패와 모든 피드 실패는 따로 표시한다.
회사 식별이나 접수번호·시간대가 확인되지 않는 응답은 해당 피드의 조회 오류로 처리한다.
공시 텍스트나 피드 원본을 저장하지 않으며 접수번호로 중복을 제외한다. GDELT에 들어온 같은 DART
공시 링크도 뉴스 득점에서 제외한다. RSS 공시 건수와 장애는 뉴스 점수에 영향을 주지 않는다.
캐시는 프로세스 안에서 회사 단위로 공유하며, 성공 5분·실패 1분 동안 재요청하지 않는다. 동시 조회는
회사마다 한 요청으로 합치며, 기간과 종목 관계는 각 조회마다 적용한다.

### Open DART 공시검색 조회 범위

DART RSS와 같은 회사(삼성전자·SK하이닉스)와 같은 직접·간접 관계를 쓴다. 회사마다 한 번에 최근 30일(한국 날짜,
`page_count` 100)을 받아 요청 기간을 접수일 기준 양 끝 포함으로 거른다. 목록이 한 페이지를 넘으면 `partial`이다.
Open DART는 HTTP 200에 자체 `status`를 담는다. `013`은 정상 빈 응답(`no_recent_items`), `010`·`011`·`901`은
`key_rejected`, `012`는 `access_denied`, `020`은 `rate_limited`, `800`은 `source_maintenance`, 나머지는
`source_error`다. 캐시는 회사·한국 날짜 단위로 성공 10분·실패 1분이며 동시 조회는 한 요청으로 합친다.
인증키는 요청 쿼리에만 들어가고 로그·캐시·응답에 남지 않는다. 공시 건수와 장애는 뉴스 점수에 영향을 주지 않는다.

### 발행사 메타데이터 오프라인 인수 (#934)

승인 기록에서 발행사 또는 운용사, 메타데이터 원천과 허용 도메인, 허용 필드, 서버 조회·캐시·
앱 표시 범위와 보존 기간을 확인한다. 공식 도메인이나 공개 RSS라는 사실만으로 사용 범위를
판정할 수 없다. 운영 앱의 `issuer_ir`는 `unavailable/not_configured`다. 운영 연결에는
승인된 파일과 별도 검토가 필요하다.

시험할 파일은 제목, 원문 URL, 발행사 식별자와 시간대가 있는 최초 공표 시각을 포함한다.
수집 시각은 파일에 별도로 기록한다. 공표 시각이 없거나 수집 시각보다 늦으면 해당 행을
보류한다. 제목은 공백 정리 후 비어 있지 않아야 한다. HTTPS 원문 링크의 호스트를 승인 기록과
정확히 비교한다. 승인 호스트가 URL의 접두사나 중간 문자열로 등장하는 경우는 일치하지 않는다.
기사 전문, 게시물 작성자 정보, 인증 정보가 붙은 링크는 인수 자료에서 제외한다.

표시 대상은 발행사와 증권의 관계 및 실제 제목에 따라 대조한다. ETF 자체 발표와 업종·구성
기업 뉴스의 관련도를 각각 직접·간접으로 구분한다. 파일의 발행사 식별자를 제목에 덧붙여
관련도를 강제로 바꾸지 않는다. 동일 링크의 추적 쿼리·프래그먼트 변형과 제목이 중복된 재게시
자료도 실제 근거 목록과 대조한다.

백엔드 디렉터리에서 승인 기록과 승인된 로컬 표본을 배치로 대조한다. 두 파일은 저장소 밖에 보관한다.

```sh
python -m desk.stock_news_intake --approvals issuer-approvals.json --sample issuer-sample.json
```

승인 파일에는 `schema_version: 1`과 `sources`를 넣는다. 아래는 허용하는 레코드의 합성 예다.
`allow_offline_review`는 담당자가 제목·원문 URL·최초 공표 시각의 로컬 검토 범위와 보존 조건을
확인한 뒤 기록한다. `approval_ref`는 실제 승인 기록을 찾기 위한 식별자다.

```json
{"schema_version":1,"sources":{"fund":{"issuer":"SOXX","hosts":["ir.soxx.example.com"],
 "approval_ref":"synthetic-approval","allow_offline_review":true}}}
```

표본에는 `schema_version: 1`, 시간대가 있는 `as_of`, 대문자 `tickers`, 원천별 `feeds`를 넣는다.
원천 ID는 배치 안에서 한 번만 쓴다. 성공 표본의 `items` 행은 아래 네 필드만 받는다.

```json
{"schema_version":1,"as_of":"2026-11-24T14:00:00Z","tickers":["SOXX","SOXL"],"feeds":[
 {"source":"fund","http_status":200,"fetched_at":"2026-11-24T13:00:00Z","items":[
  {"issuer":"SOXX","title":"SOXX synthetic portfolio notice","url":"https://ir.soxx.example.com/notice",
   "published_at":"2026-11-24T12:00:00Z"}]}]}
```

- 원천 조회 시각은 `as_of` 이전 또는 같아야 하며, 최초 공표 시각은 조회 시각 이전 또는 같아야 한다.
  기존 뉴스와 같은 신선도 기준을 적용하고 제목은 `as_of` 기준 최근 7일에 대해 비교한다.
- 실패 원천은 받은 HTTP 상태와 빈 `items`를 넣는다. 응답이 없었으면 `http_status: null`과
  `failure: "source_timeout"` 또는 `"source_error"`를 넣는다. 승인 없음, 접근 거절, 404,
  호출 제한, 지연, 정상 빈 표본, 일부 메타데이터 오류는 각각 상태와 사유로 확인한다.
- `rows`의 `index`는 원천 안에서 0부터 시작한다. 통과한 제목은 각 대상 종목별
  `direct`·`indirect`·`ticker_unmatched`로 대조하며, 중복은 기존 뉴스 규칙으로 표시한다.
  채택된 항목의 원문 링크·제목·공표 시각만 결과에 담는다. 검토 대상의 실패 상태는 JSON에 기록하고,
  파일 형식 오류나 중복 JSON 키는 종료 코드 2를 반환한다.

이 명령은 로컬 파일을 읽고 표준 출력에 검토 결과를 쓴다. 네트워크 조회와 앱 반영에는 별도 승인이 필요하다.

아래의 기존 합성 예시는 파일을 임시 캐시 형식으로 투영해 현재 `stock_social.read`의 제목, 시각,
관련도와 중복 제거를 재현한다. 예시에서만 공표 시각을 `seen`에 넣으며, 응답의
`gdelt_seen`은 기존 캐시 계약의 표시다. 실제 IR 공표 시각을 뜻하는 앱 필드는 아직 없다.
발행사 식별자와 허용 호스트 대조는 파일 인수 조건이며 앱의 URL 검사와 별도로 수행한다.

```python
import asyncio
import json
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from desk import macro_news, stock_social

now = datetime.fromisoformat("2026-11-24T14:00:00+00:00")
published = "2026-11-24T12:00:00+00:00"
allowed = {"SOXX": "ir.fund.example.com", "NVDA": "ir.issuer.example.com"}
rows = [
    ["SOXX", "SOXX  synthetic portfolio notice",
     "https://ir.fund.example.com/portfolio?utm_source=fixture#example", published],
    ["SOXX", "SOXX duplicate at the same URL",
     "https://ir.fund.example.com/portfolio", "2026-11-24T11:00:00+00:00"],
    ["NVDA", "NVIDIA synthetic quarterly release",
     "https://ir.issuer.example.com/quarterly", published],
    ["NVDA", "NVIDIA host mismatch",
     "https://ir.issuer.example.com.other.example.com/quarterly", published],
    ["NVDA", "NVIDIA published after capture",
     "https://ir.issuer.example.com/future", "2026-11-24T13:05:00+00:00"],
    ["NVDA", "NVIDIA publication missing its timezone",
     "https://ir.issuer.example.com/no-zone", "2026-11-24T12:00:00"],
]
with TemporaryDirectory() as directory:
    root = Path(directory)
    path = root / "synthetic-issuer-metadata.json"
    data = {"fetched_at": "2026-11-24T13:00:00+00:00", "items": rows}
    path.write_text(json.dumps(data), encoding="utf-8")
    data = json.loads(path.read_text(encoding="utf-8"))
    captured = datetime.fromisoformat(data["fetched_at"])
    assert captured.utcoffset() is not None and captured <= now
    headlines = []
    for issuer, title, url, stamp in data["items"]:
        link = urlsplit(url)
        published_at = datetime.fromisoformat(stamp)
        if (link.scheme == "https" and link.hostname == allowed[issuer]
                and published_at.utcoffset() is not None and published_at <= captured):
            headlines.append({"title": title, "url": url, "seen": stamp})

    macro_news.CACHE = macro_news.Cache(cache_file=root / "macro_news.json")
    macro_news.CACHE.themes["chips"] = {
        "source": "gdelt", "fetched_at": data["fetched_at"], "headlines": headlines,
    }
    soxx = asyncio.run(stock_social.read("SOXX", 7, now=now, include_filings=False))
    nvda = asyncio.run(stock_social.read("NVDA", 7, now=now, include_filings=False))
    by_host = {item["publisher"]: item for item in soxx["items"]}
    assert len(soxx["items"]) == 2 and set(by_host) == set(allowed.values())
    fund = by_host[allowed["SOXX"]]
    assert (fund["title"], fund["url"], fund["at"], fund["relevance"]) == (
        "SOXX synthetic portfolio notice", "https://ir.fund.example.com/portfolio", published, "direct"
    )
    assert by_host[allowed["NVDA"]]["relevance"] == "indirect"
    assert [item["relevance"] for item in nvda["items"]] == ["direct"]
    assert next(s["reason"] for s in soxx["sources"] if s["id"] == "issuer_ir") == "not_configured"
```

백엔드 가상환경의 `backend` 디렉터리에서 예시는 독립 Python 프로세스로 실행하고 아래 회귀를 확인한다. 예시는 중복 제거 후 근거 두 건과
발행사 IR 미설정을 함께 확인한다.

```text
python -m pytest -q tests/test_stock_social.py tests/test_stock_social_api.py tests/test_dart_rss.py tests/test_open_dart.py
```

## 점수 표기

중복을 제거한 관련 헤드라인에 긍정(+1), 부정(-1), 중립(0)을 부여한다. 같은 제목에 긍정과 부정
근거가 모두 있으면 양쪽을 근거에 남기고 중립으로 둔다. 뉴스 점수는 관련도·최근성·주제에 따라
가중 평균을 구한 뒤 `50 + 50 × 가중평균`으로 0~100에 맞춘다. 직접 기사는 1, 간접 기사는
0.5에서 시작한다. 최근성 가중치는 72시간에 걸쳐 1에서 0.25로 낮아지며 주제 태그가 있는
헤드라인에는 1.25를 곱한다. 매체당 최신 표본 최대 2건과 총 가중치 최대 60%를 적용한다.
뉴스 신선도는 GDELT 기사 목록을 마지막으로 조회한 시각을 기준으로 삼는다. 이 시각이 6시간을
넘긴 테마의 헤드라인은 근거 목록에만 표시한다. 목록을 조회하지 않은 장외 갱신은 이 시각을
유지한다. 기사 발견 시각은 마지막 목록 조회 시각에 허용 오차 15분을 더한 시각과 응답 기준
시각을 넘을 수 없다. 목록이 비어 있어도 마지막 조회를 확인할 수 있으면 시각에 따라 표본 부족이나 오래된
스냅샷으로 구분한다. 새 조회 시각 필드가 없는 기존 캐시는 유효한 헤드라인을 발견한 시각과
테마 갱신 시각 중 이른 시각을 쓴다. 유효한 헤드라인이 없으면 해당 테마의 뉴스 조회 시각은
확인할 수 없다. 근거 목록은 점수에 반영된 항목을 기여도 절댓값 순으로 먼저 표시한다.

50은 충분한 표본에서 중립이거나 신호가 상쇄된 결과다. 뉴스 표본, 출처의 범위와 산정 버전을 함께
표시한다. 방향은 헤드라인 전체에 나타난 표현에서 구한다. 두 회사가 함께 언급된 제목에서는
개별 회사에 대한 평가로 표시하지 않는다.

예를 들어 SOXX 실적 관련 제목은 `direct`, NVIDIA 실적 제목은 SOXX에서 `indirect`로 분류한다.
서로 다른 매체 두 곳에서 관련 제목 세 건 이상을 확보하면 점수를 표시할 수 있다. 같은 제목이 여러
곳에 실려도 중복 규칙에 걸리면 한 건만 남는다. 과거 커뮤니티 HTTP 코드와 공시 건수는 뉴스 점수에
영향을 주지 않는다.
