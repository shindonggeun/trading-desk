# 미국 시장 관점 조회 (#903, #904)

거시 브리핑은 기존 뉴스 테마 계약을 유지한다. 별도
`GET /api/macro/market-outlook?market=us`는 같은 세션 쿠키를 사용하는 읽기 경로다.
세션이 없으면 401, `us` 이외의 시장은 422를 반환한다. 시장을 생략하면 `us`다.
원천 일부가 실패해도 나머지가 응답할 수 있도록 200 안에서 원천 및 지표 상태를 제공한다.

| 필드 | 의미 |
| --- | --- |
| `market`, `as_of` | `us`와 응답을 평가한 UTC 시각. 원천의 관측·발행 시각은 아래 각 항목에 있다. |
| `views[]` | `id`, `expert`, `organization`, `source`, `source_url`, `date_source_url`, `spoken_on`, `published_on`, `stance`, `horizon`, `summary`, `basis`, `change`, `positions`, `age_days`, `status`. |
| `filings[]` | Duquesne의 최신 등록 분기. `fund_id`, `name`, `cik`, `quarter`, `period_of_report`, `filed_at`, `form`, `accession`, `source_url`, `publication_lag_days`, `holdings_status`, `previous_quarter`, `holdings`. |
| `regime` | `state`, `supporting`와 `opposing`(지표 ID 배열), `next_checks`(한국어 확인 조건), `evidence[]`. |
| `sources` | `views`와 `filings` 섹션 각각의 `status`와 `reason`. SEC는 백그라운드 확인 시각 `checked_at`도 제공한다. |

## 출처와 기준일

- 관점은 원문 링크를 확인한 뒤 저장소에서 한국어로 요약한 기록이다. 뉴스 검색 결과를 자동으로
  인터뷰 발언으로 바꾸거나 원문 영상·문서를 재배포하지 않는다. 날짜는 원천의 현지 날짜다.
  발언일과 공개일은 각각 확인된 값만 표시한다. 둘 다 확인할 수 없으면 `unverified`이고,
  더 이른 날짜 기준 90일을 넘으면 `stale`이다. 확인된 비교 대상이 없으면 `change: null`이다.
  Duquesne 발표 일정은 2026-11-17이고 영상 공개일과 구리 포지션의 시점은 미확인이다.
  벤 스나이더의 기관 공개 요약은 2026-11-19로, 별도의 발언일을 넣지 않는다.
  두 관점은 방향과 전망 기간이 다르므로 배열에 함께 남긴다.
  [TomorrowX 일정](https://tomorrowxsummit.com/) · [공식 영상](https://www.youtube.com/watch?v=6r3D-CMJkuI) ·
  [Goldman Sachs 공개 글](https://www.goldmansachs.com/insights/articles/us-stocks-predicted-to-extend-historic-rally-as-gains-moderate)
- 13F는 기존 SEC 백그라운드 갱신의 캐시를 재사용한다. Duquesne의 CIK는 `0001536411`이다.
  기본 단일 프로세스(`DESK_ROLE=all`)에서 해당 캐시를 사용한다. 분리된 API 역할에
  갱신 스냅샷이 없으면 기존 기관 공시 조회와 같이 결측으로 표시한다.
  2026년 3분기 예시는 2026-09-30 기준, 2026-11-16 제출이다. 분기말과 제출 사이 날짜 차이는
  `publication_lag_days`이다. 새로운 분기나 수정 공시가 캐시에서 발견되면 그 접수 번호 기준으로
  바뀐다. 이전 분기의 수정도 보유 변화 계산의 캐시 키에 반영한다. 일치하는 보유 계산이 아직
  없으면 `holdings_status: missing`, `holdings: []`이며, 비교할 직전 분기가 없으면
  `previous_quarter: null`이다. 원천 최신 확인이 실패하거나 48시간을 넘은 캐시에는 `stale`을 붙인다.
  보유는 공식 보고 대상 증권과 공시된 옵션 행 및 전 분기 비교로 한정되며 전체 포트폴리오,
  실시간 거래, 인터뷰 포지션 또는 미보고 숏을 여기서 알 수 없다.
  [Duquesne 13F EDGAR 제출 정보](https://www.sec.gov/Archives/edgar/data/1536411/000153641126000011/0001536411-26-000011-index.html) ·
  [SEC 13F 범위 FAQ](https://www.sec.gov/rules-regulations/staff-guidance/frequently-asked-questions-about-form-13f)

## 장세 판정

| `state` | 조건 |
| --- | --- |
| `downtrend` | 60거래일 종가 고점 대비 5% 이상 낙폭, 20·50일선 하락 구조, 5거래일 반등 기준 미달. 변동성·시장 폭·신용 중 신선한 악화 근거가 하나 이상 필요하며 같은 보조 지표 집합에서 신선한 개선 근거가 있으면 유보한다. |
| `rebound_candidate` | 낙폭이 남은 하락·중립 구조에서 5거래일 종가 +2% 이상, 별도 시장 폭·신용·변동성 중 개선이 있으며 악화 증거와 충돌하지 않는다. |
| `recovery_watch` | 최근 20거래일에 위 낙폭 조건을 충족했던 뒤 종가 > 20일선 > 50일선과 20일선 상승이 관측된다. 신선한 시장 폭 또는 신용 개선이 필요하고 변동성 등 보조 지표의 악화가 있으면 유보한다. |
| `undetermined` | 자료·과거 봉이 부족하거나 독립 지표에서 방향을 확인할 수 없거나 위 조건에 맞지 않는다. 확인 가능한 개선·악화 근거를 함께 표시한다. |

`evidence`는 지표별 `id`, `value`, `unit`, `direction`, `details`,
`source`, `observed_at`(원천 관측 시각), `fetched_at`(데스크 조회 시각),
`age_days`, `status`, `reason`을 담는다. `index_trend`, `index_drawdown`,
`index_rebound`는 S&P 500 일봉을 사용한다. `volatility`는 Cboe VIX의 5거래일 변화이며,
−2pt 이하는 개선, +3pt 이상은 악화로 본다. 지수와 VIX는 기존 가격 조회의 공급자 표기와
마감 일봉을 사용한다. `breadth`는 승인된 무료 공식 원천이 없어 `disabled/source_unconfigured`로
둔다(사용자 결정 2026-12-01). 지수의 상대 수익률을 시장 폭이나 회사채 신용 스프레드의
실측치로 대입하지 않는다.

`credit_spread`는 FRED **BAA10Y**(Moody's Baa 회사채 수익률 − 10년 만기 국채 수익률, 일별, %)다
(`desk/fred_credit.py`). 키가 필요 없는 공개 CSV
`https://fred.stlouisfed.org/graph/fredgraph.csv?id=BAA10Y`를 읽으므로 새 환경 변수가 없다
(`FRED_API_KEY`는 쓰지 않는다). `DESK_FAKE_RUNS=true`이면 꺼져 `disabled`다.

- `value`는 bp(% × 100), `details.percent`는 원 값(%), `details.change5_bps`는 5개 앞 미국 개장일
  관측과의 차이다. 10bp 이상 축소는 `positive`(개선), 10bp 이상 확대는 `negative`, 그 사이와
  비교 표본이 부족하면 `neutral`이다.
- `source`는 `FRED BAA10Y (…)`, `observed_at`은 기준일(관측 거래일)의 16:00 ET, `fetched_at`은
  데스크가 CSV를 실제로 내려받은 시각이다. CSV에는 공표 시각이 없으므로 `observed_at`은
  공표 시각이 아니다. FRED는 보통 다음 영업일에 전일 값을 올리며, 직전 개장일까지는
  `available`, 더 오래되면 `stale/publication_lag`다.
- 빈칸·`.`(FRED 결측), NYSE 휴장일의 채권 시장 값(성금요일 등), 수집 시각까지 마감하지 않은
  거래일은 버린다. 머리글이 `BAA10Y`가 아니면(차단 페이지 등) 오류로 본다.
- 한 시간 동안 같은 내려받기를 재사용하고 동시 요청은 한 번만 받는다. 실패하면 5분 동안
  다시 부르지 않고 마지막 성공 표본을 원래 수집 시각 그대로 낸다. 성공한 적이 없으면
  `error/source_error`이며 다른 섹션은 그대로 응답한다.
- 원천 연결이 켜져 있으면 승인 관측 파일의 `credit_spread`보다 실측 원천이 우선한다.
  [FRED BAA10Y](https://fred.stlouisfed.org/series/BAA10Y)

신선한 `available` 지표만 판정에 쓴다. 세션 마감에 뒤처진 `stale`, 관측이 없거나 표본이
짧은 `missing`, 원천 오류·시간 초과 `error`, 미설정 `disabled`도 이유와 함께 표시한다.

- `as_of`는 조회가 끝난 후 고정한 공통 UTC 시각이다. 지수와 VIX는 출처가 있고 조회 시각이
  `as_of` 이내이며 해당 일봉의 마감 기준 시각이 조회 시각 이내인 경우에 사용한다.
  조회 시각이 없거나 확인되지 않거나 미래이면 `missing/invalid_observation`이다.
- S&P 500은 16:00 ET, VIX는 16:15 ET를 일봉에 적용하는 보수적 마감 기준으로 쓰며
  단축장에도 같은 시각을 적용한다. 지수의 완료 거래일이 VIX보다 앞서면 직전 거래일 VIX를
  `stale/latest_session_missing`으로 표시하고 판정에서 제외한다. 이 시각들은 원천의 최초
  공표 시각을 확인한 값이 아니다. [NYSE 거래 시간 및 휴장일](https://www.nyse.com/trade/hours-calendars) · [Cboe VIX 방법론](https://cdn.cboe.com/resources/indices/governance/Volatility_Index_Methodology_Cboe_Volatility_Index.pdf)
- 시장 폭·신용 스프레드는 미국 개장일의 관측이며 `observed_at ≤ fetched_at ≤ as_of`와
  관측 거래일의 보수적 지수 마감 이후 조회를 모두 확인한다. 해당 조건을 확인할 수 없으면
  `missing/invalid_observation`이다. 발표 지연을 고려해 지수의 최근 완료 거래일과 바로
  전 개장일의 값까지 허용하고 더 오래된 값에는 `stale/publication_lag`를 표시한다.

### 승인 관측 파일로 재현하기

파일은 UTF-8 JSON이고 `version: 1`을 사용한다. `breadth`와 `credit_spread` 중 제공하는
시리즈마다 출처 이름과 `observations` 배열을 넣는다. 시장 폭의 단위는 % (0–100),
신용 스프레드의 단위는 bp다. `direction`에는 승인 자료가 정의한 장세 개선·악화·중립을
각각 `positive`, `negative`, `neutral`로 넣는다. 비교 방향을 확인할 수 없는 결측
관측에는 `value`와 `direction`을 함께 `null`로 둔다.

다음은 2026-11-27 미국 단축장에 대한 합성 시장 폭 파일이다. 신용 스프레드에는 같은 행
형식을 쓴다.

```json
{
  "version": 1,
  "breadth": {
    "source": "synthetic",
    "observations": [
      {
        "session": "2026-11-27",
        "observed_at": "2026-11-27T13:00:00-05:00",
        "published_at": "2026-11-27T13:10:00-05:00",
        "fetched_at": "2026-11-27T16:00:00-05:00",
        "value": 38,
        "direction": "negative"
      },
      {
        "session": "2026-11-27",
        "observed_at": "2026-11-27T13:00:00-05:00",
        "published_at": "2026-11-27T13:10:00-05:00",
        "revised_at": "2026-11-30T09:00:00-05:00",
        "fetched_at": "2026-11-30T09:05:00-05:00",
        "value": 58,
        "direction": "positive"
      }
    ]
  }
}
```

- 각 거래일은 미국 시장 달력 기준이다. 관측은 해당 거래일의 실제 마감 이후이고, 최초
  공표·정정·수집 시각은 이 순서로 이어져야 한다. 시각에는 UTC 오프셋을 명시한다.
  수집 시각에는 기존 장세 판정의 보수적 16:00 ET 마감 기준도 적용한다.
- `fetched_at`은 해당 버전을 실제 확보한 시각이다. 파일을 복사하거나 검증한 시각으로
  대신하면 과거 조회에 쓸 수 없다. 정정 버전은 원래 공표 시각과 정정 시각을 함께 보관한다.
- `as_of`까지 확보한 행 중 가장 최근 거래일을 선택한 뒤 그날의 최신 정정을 적용한다.
  예시에서 11월 30일 09:00 ET에 공표한 정정은 수집 시각인 09:05 ET부터 조회된다.
  명시 결측이 선택되면 이전 값으로 채우지 않는다.

백엔드 가상환경에서 아래 명령을 실행하면 합성 파일의 입력 검증과 장세 판정을 함께
재현할 수 있다.

```text
cd backend
python -m pytest -q tests/test_market_outlook_observations.py tests/test_market_outlook.py tests/test_market_outlook_api.py
```

### 원천 표본과 대조하기

승인 원천에서 같은 날짜의 수치와 업체가 정의한 개선·악화 방향, 최초 공표·정정 시각, 실제 확보
시각을 대조표에 기록한다. 시장 폭은 기준 유니버스와 산식, 신용 스프레드는 시계열 식별자와 단위
변환 근거도 함께 보관한다. 대조표는 정규화 파일과 독립적으로 작성한다. 각 `as_of`에 두 지표의
기대 상태를 넣고 최초 수집 전후, 정정 공표와 수집 사이, 명시 결측 또는 지연 표본을 포함한다.
시각에는 UTC 오프셋을 적는다. 단위는 API 응답과 같은 `%`, `bps`다.

```sh
cd backend
python -m desk.market_outlook_acceptance --archive observations.json --reference checkpoints.json
```

위 합성 시장 폭 파일을 검사하는 `checkpoints.json` 예시는 다음과 같다. 이 파일에는 신용
스프레드 시리즈가 없어 해당 상태를 `disabled`로 기대한다.

```json
{
  "checkpoints": [
    {
      "as_of": "2026-11-30T09:05:00-05:00",
      "breadth": {
        "source": "synthetic", "unit": "%", "value": 58, "direction": "positive",
        "status": "available", "reason": null,
        "release": {
          "session": "2026-11-27",
          "observed_at": "2026-11-27T13:00:00-05:00",
          "published_at": "2026-11-27T13:10:00-05:00",
          "revised_at": "2026-11-30T09:00:00-05:00",
          "fetched_at": "2026-11-30T09:05:00-05:00"
        }
      },
      "credit_spread": {
        "source": null, "unit": "bps", "value": null, "direction": null,
        "status": "disabled", "reason": "source_unconfigured", "release": null
      }
    }
  ]
}
```

`source`는 파일에 선언된 시리즈 이름이다. `release`가 `null`이면 해당 시각까지 선택된 관측
버전이 없다. 명시 결측은 `value: null`이면서 `release`에 거래일과 공표·수집 시각이 남는다.
명령은 로컬 파일만 읽고, API가 사용하는 서비스로 두 지표를 재생해 JSON으로 실제값과 차이를
출력한다. 종료 코드 0은 표본 일치, 1은 차이 발견, 2는 파일 또는 형식 오류다.

표본 일치는 지정 시점에 대한 대조 결과다. 자료 이용·게시 승인과 운영 연결은 별도로 확인한다.
운영 API의 승인 파일 경로가 확정되기 전까지 해당 지표는 `disabled/source_unconfigured`로 유지한다.
발언·13F와 장세 판정은 서로 다른 데이터 흐름이며 시장 상태는 지표 기반의 관찰 구분이다.
