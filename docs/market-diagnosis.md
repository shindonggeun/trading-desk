# 시장 위치 진단 (#1034)

`GET /api/market/diagnosis?index=kospi&range=3y`는 세션 인증 아래 주간 시장 폭과 지수 PBR을 읽는다.
`index`는 `kospi`, `nasdaq100`, `sp500`이고 `range`는 `1y`, `3y`, `max`다. 기본값은 `kospi`, `3y`다.

## 데이터 경로

- KRX 정보데이터시스템에 [지수구성종목과 지수 PER/PBR 메뉴](https://data.krx.co.kr/)가 있다. 프로젝트의 [KRX OPEN API 수집 목록](krx.md)은 지수 **시세**를 저장한다. 시점별 구성종목, 분할 조정 고가·저가 및 공식 지수 일별 PBR을 포함한 승인된 이력 파일이 들어오기 전까지 코스피는 지표별로 `missing`을 반환한다.
- NDX와 S&P 500은 승인된 지수별 스냅숏이 없으면 `unsupported`다. 다만 시장 폭은 계정 소유자에게만 비공식 구성 이력 기준 값을 보여 준다([아래 절](#비공식-구성-이력-기준-미국)). 데이터 확보 시 시점별 구성증권 이력, 분할 조정 일봉, 공식 지수 PBR의 역사 범위와 앱 표시 이용 조건을 지수별로 확인한다. [Nasdaq-100 공식 페이지](https://indexes.nasdaqomx.com/Index/Overview/ndx) · [S&P 500 공식 페이지](https://www.spglobal.com/spdji/en/indices/equity/sp-500/)
- 입력은 세션 인증 사용자에게 표시할 수 있도록 이용 조건이 확인된 내보내기 파일을 사용한다. 지수 PBR은 공식 지수 시계열로 입력한다. 원천 표본은 같은 날짜의 공식 자료와 대조한 뒤 배치한다. 원천 데이터와 스냅숏은 저장소 밖에 둔다.

## 원천 확인 (2026-12-10)

공개 문서로 확인한 결과다. "계약 고정"은 응답 형식을 녹화 픽스처로 고정했다는 뜻이며 앱 표시 승인이나 실제 값 대조를 대신하지 않는다.
검증 가능한 원천이 없으면 값을 합성하지 않고 상태와 사유를 돌려준다. ETF 배수나 종목 PBR 단순 평균은 어느 칸에도 쓰지 않는다.

| 지수 · 입력 | 원천 | 범위 · 집계 | 갱신 | 이용 조건 | 상태 |
| --- | --- | --- | --- | --- | --- |
| 코스피 구성 | KRX 정보데이터시스템 [11006] 지수구성종목(`MDCSTAT00601`, `indIdx=1`, `indIdx2=001`) | 조회일(`trdDd`) 하루의 구성 종목. 날짜마다 받으면 편입 · 편출 이력이 된다. 식별자는 단축코드 `ISU_SRT_CD` | 미확인 — 승인 계정으로 확인. 앱은 다음 거래일 08:30 KST부터 기대 | KRX 회원 로그인 필요([pykrx README](https://github.com/sharebook-kr/pykrx)). KRX 자료는 사전 허락 없이 복제 · 전송 · 제3자 배포 · 게시 불가([고지](https://data.krx.co.kr/templets/mdc/disclaimer_p1.jsp)) | 계약 고정, 앱 표시 승인 전 → `missing` |
| 코스피 조정 일봉 | 같은 시스템 [12003] 개별종목 시세 추이(`MDCSTAT01701`, `adjStkPrc=2` 수정주가) | 종목(ISIN)별 기간 일봉 고가 · 저가. 보통주 단축코드는 ISIN 4~9번째 자리(우선주 등은 달라 가격 없는 구성으로 드러난다) | 같음 | 같음 | 계약 고정, 승인 전 |
| 코스피 PBR | 같은 시스템 [11007] 지수 PER/PBR/배당수익률 개별지수(`MDCSTAT00702`, `indTpCd=1`, `indTpCd2=001`) | 거래일별 공식 지수 PBR(`WT_STKPRC_NETASST_RTO`). 값이 없는 날은 `-` | 같음 | 같음 | 계약 고정, 승인 전 |
| 코스피 (참고) | KRX OPEN API | 지수 시세 이력([서비스 목록](https://openapi.krx.co.kr/contents/OPP/INFO/service/OPPINFO004.cmd)). 지수 구성 · 지수 PBR 서비스 없음, 종목 일봉은 수정주가가 아님 | 다음 거래일 아침 | [API 이용 약관](https://openapi.krx.co.kr/contents/OPP/INFO/OPPINFO005.jsp) | 이 진단의 원천 아님 |
| 나스닥100 | Nasdaq Global Index Data Service · Global Index Watch | 지수 값 · 구성 · 기업행위. 공개 자료에 공식 NDX 일별 PBR 없음 | — | 2024-08-01부터 장 마감 · 과거 데이터는 Nasdaq 과 직접 라이선스, 재배포는 사전 승인([안내](https://www.nasdaqtrader.com/TraderNews.aspx?id=DN2024-5)) | `unsupported` |
| 나스닥100 · S&P 500 구성 (비공식) | [unliftedq/index-constitution](https://github.com/unliftedq/index-constitution) 고정 커밋 `d001634` | 종목별 편입(`opt_in`) · 편출(`opt_out`) 구간과 더 쓸 수 없는 종목코드(`index_deletion`). 위키백과 기반이라 공식 자료가 아니다 | 고정 커밋은 2026-12-21 까지. 다음 정기 변경일 전에 SHA 를 올린다 | MIT, 원자료 위키백과 CC BY-SA 4.0 — 출처 표시 | 소유자에게만 시장 폭 계산 |
| 미국 조정 일봉 | 토스증권 Open API `/api/v1/candles`(`interval=1d`, `adjusted=true`) | 종목별 수정주가 일봉 고가 · 저가, 한 번에 200개, `nextBefore` 로 과거로. 날짜는 응답에 적힌 날짜(앞 10자) | 미국 정규장 마감 30분 뒤 | 토스증권 Open API 이용약관 제5조 3항 — 본인 매매 목적, 제3자 제공 금지 | 소유자에게만 |
| S&P 500 | S&P Dow Jones Indices 데이터 라이선스 | 장 마감 · 과거 지수 데이터는 S&P DJI 직접 라이선스([CME FAQ](https://www.cmegroup.com/articles/faqs/sp-indices-and-dow-jones-indices-licensing-faq.html)). 공개 페이지에 일별 지수 P/B 이력 없음 | — | [SPICE 이용 조건](https://www.spglobal.com/spdji/en/spice-terms-of-use) · 별도 계약 | `unsupported` |

- KRX 응답 필드 이름과 요청 파라미터는 정보데이터시스템 화면의 JSON 응답과, 이를 문서화한 공개 라이브러리(pykrx 1.2.10 `website/krx/market/core.py`)로 확인했다. 계정 · 키가 필요해 실제 응답은 받지 않았다.
- 단축코드는 상장폐지 뒤 재사용될 수 있다. 승인 원천을 배치하기 전에 기간 안 재사용이 없는지 확인한다.
- 미국 두 지수의 `reason`은 `market_diagnosis.UNSUPPORTED_REASONS`가 위 표의 결론을 그대로 돌려준다. 승인 스냅숏을 배치하면 이 사유는 쓰이지 않는다. 비공식 시장 폭이 보이는 소유자 화면에서도 PBR 은 이 사유로 `unsupported`다.
- 앱은 1인용이고 세션 인증 뒤에서만 보이지만, 표시 권한은 담당자가 원천 계약을 확인해 `market_diagnosis_accept`의 `approval.app_display`로 기록한다. 이 저장소는 그 판단을 대신하지 않는다.

### KRX 녹화 응답 변환

승인된 계정으로 받은 응답을 `{"request": {요청 파라미터와 "bld"}, "output": [응답 행]}` 한 줄씩 JSONL 로 저장하고 사전 점검 입력으로 바꾼다.
모듈은 KRX 에 요청하지 않는다. 요청 파라미터로 코스피 지수 · 수정주가를 확인하므로 다른 지수(코스피 200, KRX 300 …), 다른 서비스, 단순 종가 응답, 검증 숫자가 틀린 ISIN은 거절한다.
같은 날 같은 값의 겹침은 허용하고 값이 다르면 거절한다. 수정주가는 받은 시점 기준으로 다시 계산되므로 한 종목을 나눠 받을 때 다음 조각은 이미 받은 유효 일봉과 하루 이상 겹쳐야 한다(분할 전후 기준이 섞이면 겹친 날 값이 달라 거절된다). `[--from(bars 는 준비 구간 시작), --as-of]` 안의 KRX 휴장일 행은 거절한다. `-`, 빈 값, 문자열이 아닌 값, 0 이하 PBR, 저가 > 고가는 결측(`null`), 구성이 빈 응답은 구성 0 이 아니라 결측이다. 기준일 뒤 행은 버린다.

```sh
python -m desk.market_diagnosis_krx members --capture members.capture.jsonl --from 2026-11-02 --as-of 2026-11-26 --out members.jsonl
python -m desk.market_diagnosis_krx bars --capture bars.capture.jsonl --from 2026-11-02 --as-of 2026-11-26 --out bars.jsonl
python -m desk.market_diagnosis_krx pbr --capture pbr.capture.jsonl --from 2026-11-02 --as-of 2026-11-26 --baseline-start 2026-11-02 --out pbr.jsonl
```

`bars`는 `--from` 앞 251거래일 준비 구간부터 달력을 적는다. `--baseline-start`는 `--from`과 `--as-of` 사이여야 한다. 이어서 아래 "세 입력 사전 점검" → "로컬 스냅숏" → "공식 표본 대조"를 쓰되, 사전 점검의 `--from`은 변환과 같게, `--as-of`는 변환의 `--as-of` 이하로 준다(늦으면 `source_as_of_before_window_end`).

### 고정 데이터 시험 대응

| 완료 기준 | 시험 |
| --- | --- |
| 일별 분모 · 주간 평균 | `test_market_diagnosis.py::test_breadth_uses_point_in_time_members_and_day_weighting_with_missing_observations`, `test_market_diagnosis_krx.py::test_recorded_krx_responses_flow_through_preflight_snapshot_and_official_sample_check` |
| 편입 · 편출, 신규 상장 | `test_market_diagnosis_preflight.py::test_import_combines_point_in_time_inputs_and_reports_exclusions`, KRX 녹화 흐름 시험(편출 · 상장 30일 차 종목) |
| 분할 · 결측 | `test_market_diagnosis.py::test_us_breadth_uses_adjusted_pre_entry_prices_across_a_split_and_holiday`, KRX 녹화 흐름 시험(거래정지 `-`), `test_other_indexes_services_unadjusted_prices_and_bad_ids_are_refused`(단순 종가 거절) |
| 휴장 · 진행 중 주 | `test_market_diagnosis.py::test_kospi_builder_rejects_a_missing_open_session_and_an_added_holiday`, `test_us_exports_use_local_holidays_and_do_not_learn_from_future_observations`, `test_holiday_rows_conflicting_repeats_and_empty_rosters` |
| PBR 기준선 불변 | `test_market_diagnosis.py::test_pbr_baseline_ignores_future_partial_and_missing_weeks_and_is_range_invariant`, KRX 녹화 흐름 시험(1y · max 기준선 동일) |
| 공식 · 승인 원천 대조 | `test_market_diagnosis_accept.py` 전체, KRX 녹화 흐름 시험의 독립 재계산 기준 대조 |
| 미제공 시장을 합성하지 않음 | `test_unconfigured_us_index_explains_its_missing_license_instead_of_a_synthetic_value` |
| 비공식 미국 시장 폭 | `test_market_diagnosis_us.py` 전체(구성 구간 경계, 쓸 수 없는 코드, SHA-256 · 내려받기, 90% 경계, 날짜 표기, 재조정 · 페이지 · 호출 상한, 늦은 봉, 멈춤 오류 · 연속 오류, 상태판, 화면 기대 시각, 소유자만), `test_account_egress.py` 의 보호 모드 소유자 · 다른 계정 |

남은 일: KRX 세 화면의 과거 제공 범위(조회 가능한 가장 이른 날짜)와 갱신 시각 확인, 승인된 계정으로 받은 실제 코스피 응답과 같은 기준일 공식 화면 값의 대조, 앱 표시 권한 기록, 미국 두 지수의 공식 구성 · 지수 PBR 라이선스 결정. 계정과 계약 판단이 필요한 일이라 이 저장소 작업으로는 닫지 않는다. 미국 시장 폭은 그동안 소유자에게만 비공식 구성 이력 기준으로 보이며, 분기마다(다음은 2027-03-22 전) 구성 이력 SHA 를 올려야 한다. 첫 배포 뒤에는 아래 "배포 뒤 확인"을 한다.

## 비공식 구성 이력 기준 (미국)

나스닥100 · S&P 500 의 승인 스냅숏이 없을 때 **계정 소유자에게만** 시장 폭(52주 신고가 · 신저가 차이)을 무료 자료로 계산해 보여 준다. PBR 은 그대로 `unsupported`다(공개 원천에 공식 지수 PBR 이 없다). 코드는 `desk/market_diagnosis_us.py`.

- **무엇으로**: 구성 이력은 unliftedq/index-constitution(MIT, 위키백과 기반)의 고정 커밋 `d001634798d547be7b51a260dc46fd2562cc9e97`(2026-12-21 까지)에 있는 `history/nasdaq100.csv` · `history/sp500.csv` · `event/us.csv`. 일봉은 토스증권 수정주가 일봉만 쓴다. 화면에는 "비공식 구성 이력 기준"과 출처 `unliftedq/index-constitution (MIT) · Wikipedia (CC BY-SA 4.0)`, 일봉 출처 "토스증권 일봉"을 적는다.
- **어떻게**: 계산은 승인 파일과 같다(`_build` · `_observe_breadth`: 252거래일, 동률은 기록 아님, 거래일별 값의 주간 산술평균). 그날 구성 종목은 `opt_in` ≤ 그날 < `opt_out`(빈 `opt_out` = 지금도 구성)이고, 편입 전 일봉도 창에 쓴다. 화면 3년 + 준비 251거래일 + 5일을 읽는다.
- **90% 기준**: 그날 판정한 종목(그날 일봉이 있고 252거래일이 이어진 구성 종목)이 그날 구성 종목의 90% 미만이면 그날 값은 내지 않는다(만들어 넣지 않는다). 정확히 90% 는 낸다. 응답 `breadth.constituents` 에 마지막 계산일의 `members` = `judged` + `missing`(일봉 없음, 쓸 수 없는 코드 포함) + `short_history`(252거래일 미만)와 `coverage_pct` 를 싣고, 미달이면 `reason` 에 적는다.
- **쓸 수 없는 종목코드**: `event/us.csv` 의 `index_deletion` 코드는 다른 회사가 다시 쓸 수 있어 **조회하지 않고**, 구성이던 날에는 "일봉 없음"으로 센다.
- **왜 소유자만**: 토스증권 Open API 이용약관 제5조 3항은 받은 정보를 본인의 매매 목적으로만 쓰고 제3자에게 제공하지 못하게 한다. 그래서 라우트가 `not request_view.guest()` 를 `Diagnosis.read(owner=...)` 로 넘긴다(기본값은 닫힘). 다른 계정은 파일이 있든 없든 예전과 같은 `unsupported` 와 사유만 받는다 — **이 응답으로는** 값 · 기준일 · 파일이 있는지 드러나지 않는다. 다만 `/api/status` 의 작업 목록에 `market_breadth_us` 의 실행 시각 · 상태가 있어 수집이 도는지는 보인다.
- **언제 · 얼마나 부르나**: collector 역할의 잡 `market_breadth_us`(브로커가 토스이고 뉴스 흐름 스위치가 켜졌을 때만). 미국 정규장 동안은 읽지 않고, 정규장 마감 30분 뒤 확정된 거래일까지만 저장한다(진행 중 봉은 버린다). 한 종목씩 차례로, 호출 사이 0.5초 이상(초당 2회 이하), step 마다 120회 · 거래일마다 5,000회가 상한이고 step 사이 30초 쉰다. 토스 차트 그룹(`MARKET_DATA_CHART`) 한도는 공식 문서 기준 초당 20회(명세 1.2.32, 2026-12-23 확인)다. 거래일 상한은 프로세스 메모리에서 세므로 다시 켜면 0 부터 센다. 처음에는 종목(지금 약 590개)마다 6페이지 안팎 ≈ 3,600회(1시간 안팎), 그 뒤에는 거래일마다 종목당 1회 ≈ 600회.
- **날짜 · 페이지**: 1d 봉의 날짜는 응답 문자열에 **적힌 날짜(앞 10자)** 를 그대로 쓴다. 명세는 "해당 거래일(현지 자정)"이라고만 하고 오프셋은 확인되지 않아, UTC 로 바꾸면 `+09:00` 자정이 하루 밀린다. `nextBefore` 는 문자열이든 숫자든 그대로 돌려준다. `nextBefore` 가 없는데 페이지가 꽉 찼고(200개) 필요한 시작일에 못 미치면 다 받은 것으로 보지 않고 다음 거래일에 처음부터 다시 받는다.
- **재조정**: 저장값과 겹친 날의 고가 · 저가가 다르면(분할 등) 그 종목만 처음부터 다시 받는다. 단 저장된 마지막 날은 비교에서 빼고 새 값으로 덮는다(시간외 반영으로 확정값이 바뀔 수 있다). 그 앞 날과 겹치는 날이 없으면 처음부터 다시 받는다.
- **늦은 봉**: 그날 구성 종목(두 지수 중 하나라도, 쓸 수 없는 코드 제외)인데 그날 봉이 아직 없으면 그 종목은 그날 읽은 것으로 치지 않고 30분 간격으로 최대 3번 더 묻는다(거래일 상한 안에서, 횟수는 메모리). 지금 구성이 아닌 옛 종목은 다시 묻지 않는다. 한 지수에서 그날 봉이 있는 구성 종목이 90% 미만이고 더 물을 종목이 남았으면 그 지수 스냅숏은 아직 쓰지 않는다. 다 묻고 나면 그대로(값 없음 + 사유) 쓴다. 90% 이상이면 바로 쓰고, 뒤에 봉이 더 들어오면 같은 날짜라도 다시 쓴다.
- **오류**: 없는 종목(4xx) · 알아볼 수 없는 응답 · 봉이 하나도 없는 응답은 그 종목만 그날 "일봉 없음"으로 두고 다음 거래일에 다시 묻는다. 토큰 · 401 · 403 · 429 · 5xx · 네트워크 오류, 그리고 **개별 오류가 연속 10종목**이면 전체 장애로 보고 step 을 멈춘다(받은 것은 저장, 그 10종목은 "일봉 없음"으로 남기지 않음, 15분 뒤 다시). 사이에 성공이 하나 끼면 연속 수는 0 으로 돌아가고 앞의 개별 오류는 확정된다. 연속 수는 step 을 넘어 이어진다. 멈춘 동안은 스냅숏을 새로 쓰지 않아 이전 값이 남는다. 로그에는 예외 형 이름만 남긴다.
- **상태판**: 구성 파일을 못 받았을 때, step 이 위 오류로 멈췄을 때, 거래일 상한을 다 썼을 때, 구성 이력이 만료됐을 때는 `/api/status` 의 `market_breadth_us` 줄이 error 로 보인다(`jobs.mark_error`, 응답 본문 · 비밀값 없음).
- **화면의 기대 시각**: 비공식 보기는 그날 값을 정규장 마감 + 30분 + 60분 뒤부터 기대한다. 매일 수집에 시간이 걸리므로 그 전에는 "갱신 예정 기준일보다 이전"으로 보지 않는다. 그 전에 새 스냅숏이 먼저 와도 그대로 보인다. 승인 파일 · 코스피의 기대 시각은 그대로다.
- **파일**(`~/.tradingagents/market-diagnosis/`, api 와 collector 가 같은 볼륨을 쓴다): `us-constitution/<SHA>/*.csv`(고정 커밋 주소, 리다이렉트 없음, 1 MB · 30초 상한, SHA-256 이 맞을 때만 저장, 있고 맞으면 다시 받지 않음), `us-bars/<SYMBOL>.json`(날짜 · 고가 · 저가, 원자 교체 — 재시작해도 이어서 한다), `<index>.unofficial.json`(비공식 스냅숏). 승인 `<index>.json` · `.last-good` 복구본 · accept/preflight 도구와 섞지 않으며, 승인 파일이 있으면 그것이 우선이다. 코스피 파일과 응답은 바뀌지 않는다.
- **유효 기간**: 고정 커밋은 2026-12-21 까지의 구성만 안다. 다음 분기 정기 변경일(3 · 6 · 9 · 12월 셋째 금요일 다음 월요일, 지금은 2027-03-22 — `next_reconstitution`) 이후 거래일은 계산하지 않고, 그 뒤 응답은 `stale` 과 "구성 이력 갱신이 필요" 사유다. 만료 뒤 잡은 6시간마다만 깨어나고 경고 로그는 한 번만 남긴다.
- **SHA 올리기**: 새 커밋의 세 파일을 받아 열 이름(`entity_id,symbol,opt_in,opt_out` · `event_type`)과 라이선스를 확인하고, `market_diagnosis_us.REVISION` · `REVISION_AS_OF` · `FILES` 의 SHA-256 과 `tests/test_market_diagnosis_us.py::test_the_pinned_files_are_the_reviewed_ones` 를 같이 고친다. 배포 뒤 다음 수집이 새 폴더로 받고 스냅숏을 다시 쓴다.
- **되돌리기**: 스냅숏(`nasdaq100.unofficial.json` · `sp500.unofficial.json`)만 지우면 다음 수집 때 다시 생긴다. 계속 숨기려면 api.py 의 `start("market_breadth_us", ...)` 스위치를 `False` 로 고정해 배포한 뒤 두 스냅숏을 지운다(캐시 최대 30초). `us-bars/` · `us-constitution/` 폴더도 지워도 된다.
- **배포 뒤 확인**: 실제 토스 응답의 날짜 표기(오프셋), `nextBefore` 의 모양, 과거를 언제까지 주는지, 상장폐지 종목의 응답은 아직 확인되지 않았다. 첫 수집 뒤 응답의 `constituents` 로 본다 — `missing` 이 크면 날짜 밀림 · 상장폐지 · 미제공, `short_history` 가 크면 과거 제공 기간이 짧거나 페이지 넘김이 끊긴 것이다.

## 승인 파일 집계

UTF-8 JSONL의 첫 줄은 헤더다. `index`는 `kospi`, `nasdaq100` 또는 `sp500` 중 하나다. `sessions`에 가격 준비 기간부터 기준일이 속한 주의 마지막 정규 거래일까지 전체 거래소 거래일을 오름차순으로 적는다. 주말과 거래소 휴장일은 제외한다. 세 지수 모두 거래소 달력과 대조하며, 관측값이 빠진 거래일도 달력에는 남긴다. `as_of`는 집계에 포함할 마지막 시장 날짜, `baseline_start`는 표시 기간과 별개인 PBR 기준 기간의 시작 날짜다.

아래 헤더와 일별 행은 입력 형식 예시다. 실제 지수 관측값을 담고 있지 않다.

```jsonl
{"version":1,"index":"kospi","as_of":"2026-11-24","baseline_start":"2026-11-23","sessions":["2026-11-23","2026-11-24","2026-11-25","2026-11-26","2026-11-27"],"breadth_source":"승인된 구성종목·일봉 자료 이름","pbr_source":"승인된 공식 지수 PBR 자료 이름"}
{"date":"2026-11-23","members":["stable-id"],"bars":{"stable-id":[120,100]},"pbr":null}
{"date":"2026-11-24","members":null,"bars":{"stable-id":null},"pbr":null}
```

- 일별 행은 날짜순이며 `members`는 그날의 확정 구성증권 식별자 집합이다. 식별자는 종목코드 변경·재사용과 무관하게 같은 증권을 가리켜야 한다. 구성 집합이 결측이면 `null`이다. 편입 전 일봉도 `bars`에 포함하면 편입일부터 해당 증권의 과거 이력을 사용할 수 있다.
- `bars`는 확정 일봉의 분할 조정 `[고가, 저가]`다. 같은 252일 내 가격에 같은 조정 기준을 적용한다. 거래정지, 결측 또는 미확정 봉은 `null` 또는 생략으로 전달한다. 저가가 0 이하이거나 고가보다 높으면 결측으로 취급한다. 고가·저가에 불리언 값이 들어온 경우도 결측으로 처리한다. 같은 JSON 객체 내 중복 키는 입력 오류다.
- 유효한 공식 지수 PBR은 양수다. 비어 있거나 0 이하이면 결측이다. 공급되지 않는 지표의 출처 필드는 비운다. `--as-of YYYY-MM-DD`를 사용하면 그날까지의 관측으로 재집계할 수 있다. 과거 재현용 구성과 가격도 당시 기준을 충족하는 입력을 사용한다.
- `python -m desk.market_diagnosis --input /path/to/export.jsonl`은 같은 디렉터리의 임시 파일로 작성한 뒤 스냅숏을 원자 교체한다. 기본 디렉터리는 `~/.tradingagents/market-diagnosis/`이고 검증용 별도 파일은 `--out`에 지정할 수 있다. API 컨테이너의 기존 TradingAgents 볼륨 안에서 같은 경로를 읽는다. 원천 수집과 갱신은 승인 자료를 받는 배치에서 이 명령을 호출한다. 읽기 API는 원천에 요청하지 않는다.

### 미국 지수 입력

- 미국 지수는 `as_of`, `baseline_start`, `sessions` 및 일별 `date`에 뉴욕 현지 거래일을 사용한다. 미국 정규 주식시장 달력과 세션 목록을 비교해 휴장일이나 주말이 섞이거나 중간·마지막 거래일이 빠진 입력을 거절한다. 거래일의 관측 누락은 해당 일별 행을 생략하거나 값을 `null`로 남긴다. 거래소 공지와 달력의 차이는 승인 자료를 배치하기 전에 해소한다. [Nasdaq 거래 달력](https://www.nasdaqtrader.com/trader.aspx?id=calendar) · [NYSE 휴일·거래시간](https://www.nyse.com/trade/hours-calendars)
- PBR만 제공하는 최소 입력의 예시는 아래와 같다. 값과 출처 이름은 입력 모양 설명용이다. 시장 폭을 넣을 때는 편입 전 가격을 포함해 최소 252거래일의 당시 구성과 조정 일봉을 준비한다.

```jsonl
{"version":1,"index":"nasdaq100","as_of":"2026-11-27","baseline_start":"2026-11-23","sessions":["2026-11-23","2026-11-24","2026-11-25","2026-11-27"],"pbr_source":"승인된 공식 NDX PBR 자료 이름"}
{"date":"2026-11-27","pbr":3.0}
```

- 같은 명령은 입력 헤더에 따라 기본 디렉터리에 `kospi.json`, `nasdaq100.json` 또는 `sp500.json`을 쓴다. `--out`으로 다른 지수의 정규 파일명을 쓰면 교체를 거절한다. API도 파일 안 지수 키를 대조한다. 파일이 빠졌거나 깨졌거나 다른 지수의 파일이면 미국 지수는 `unsupported`다. 일치하는 파일에 일부 지표만 있으면 나머지는 `missing`이다.
- 앱 표시 승인을 확인한 뒤 지수별 최소 한 개의 같은 거래일에 구성 변경, 분할 조정 고가·저가 및 공식 지수 PBR 원천 표본을 대조한다. 지수 이름·가치 산식·기준일이 일치해야 한다. ETF PBR과 종목별 단순평균은 이 형식의 공식 지수 PBR로 입력할 수 없다.

### 세 입력 사전 점검

단일 집계 입력을 만들기 전에 구성·조정 일봉·공식 PBR을 별도의 정규화 JSONL로 점검할 수 있다.
세 파일은 각각 위와 같은 헤더와 거래일 행을 사용한다. 구성 파일은 `members`, 가격 파일은
`bars`, PBR 파일은 `pbr`를 담는다. 파일마다 원본의 `as_of` 및 관측 범위를 유지한다.
가격 파일에는 첫 평가 거래일 전의 준비 구간과 편입 전 가격을 포함한다. 전체 PBR 기준 기간을 검사하려면
`--from`을 그 기간 시작일 또는 그 이전으로 지정한다.

```sh
python -m desk.market_diagnosis_preflight --index kospi --from 2026-11-23 --as-of 2026-11-27 --members members.jsonl --bars bars.jsonl --pbr pbr.jsonl
python -m pytest -q tests/test_market_diagnosis_preflight.py tests/test_market_diagnosis.py
```

점검은 세 파일의 지수, 달력, 기준일, 날짜별 관측과 중복 식별자를 확인한다. `common_sessions`는
세 입력에 유효한 관측이 하나 이상 있는 공통 날짜다. 당시 구성 식별자가 가격 키에 없거나 당일
봉이 무효하면 `member_ids_without_daily_bar`에 표시한다. `member_price_history_gaps`는 평가일을
포함한 252거래일 창에서 당시 구성증권마다 유효하지 않거나 빠진 가격 일수를 기록한다.
평가 대상 이전의 정상 일봉은 당시 편입 전이었어도 사용할 수 있다. 요청 기준일 이후 관측은
평가에 포함하지 않으며, 파일의 선언 기준일보다 미래인 행은 사전 점검과 스냅숏 집계 모두에서 입력 오류다.

`--out`을 생략하면 점검만 하며, 완전하면 0, 날짜·가격 이력 등의 공백이 있으면 1,
파일 구조 오류나 지수 혼입은 2를 반환한다.

### 로컬 스냅숏과 인수 보고

세 승인 파일에서 바로 집계하려면 검증용 로컬 출력 경로를 지정한다. 점검에 사용한 행에서 구성,
가격, PBR 필드만 각각 취하고 지수별 거래일로 합친다. 편입 전 일봉은 준비 이력에 사용하며,
`--from`보다 앞선 주는 스냅숏에서 제외한다. PBR 기준 시작일은 `--from`과 PBR 파일의
`baseline_start` 중 늦은 날짜다.

```sh
python -m desk.market_diagnosis_preflight --index kospi --from 2026-11-23 --as-of 2026-11-27 --members members.jsonl --bars bars.jsonl --pbr pbr.jsonl --out ./review/kospi.json
```

- 출력 경로의 스냅숏은 성공 시 원자적으로 교체된다. `--allow-incomplete`를 함께 지정하면 관측이나
  종목 가격 이력이 일부 빠져도 출력한다. 이 경우 종료 코드는 0이고 점검 `status`는 `incomplete`다.
  출처 이름 누락, 거래일 달력 불일치, 원천 기준일이 평가 마지막 거래일보다 앞선 경우에는 이 옵션으로도
  출력할 수 없다. 종료 코드 1이면 보고의 `snapshot`은 `null`이다. 입력 오류나 출력 실패는 2를 반환한다.
- 표준 출력 JSON의 `snapshot`에는 해당 스냅숏의 기준일, 평가 구간 마지막 거래일, 지표별 최신 유효
  관측과 마지막 주의 진행 여부·커버리지, PBR 기준선 시작일·마지막 반영 거래일·포함 주 수·표본 부족
  사유가 들어간다. 지표 상태는 평가 구간 마지막 거래일을 기준으로 판단한다. 최신 관측이 그보다 앞서면
  `stale`, 유효 관측이 하나도 없으면 `missing`이다.
- 파일 점검과 합성 재현이 확인하는 범위는 입력 구조, 집계 및 관측 커버리지다. 실사용 전 원천 정확성,
  분할 조정 방법, 앱 표시 권한과 같은 기준일의 공식 표본을 별도 확인한다.

## 공식 표본 대조와 표시용 내보내기

`market_diagnosis_preflight --out`으로 만든 후보 파일은 API가 읽는 디렉터리 밖에 둔다.
한 지수씩 해당 거래일의 독립 기준값과 표시 승인을 검토한 뒤 아래 명령을 실행한다.

```sh
python -m desk.market_diagnosis_accept --index kospi --snapshot ./review/kospi.json --reference ./review/official-kospi.json
python -m desk.market_diagnosis_accept --index kospi --snapshot ./review/kospi.json --reference ./review/official-kospi.json --out ./accepted/kospi.json
```

기준 파일에는 `version: 1`, `index`, 후보와 같은 거래일 `as_of`, 독립 기준 이름 `source`를 적는다.
`approval`에는 증빙 식별자 `record`, 후보의 두 출처명 `breadth_source`와 `pbr_source`, 그리고
해당 지수와 기간을 앱에 표시할 권한이 확인된 경우에만 `app_display: true`를 적는다.
담당자가 원천·표시 권한을 확인해 작성하는 기록이며 명령이 라이선스를 조회하거나 증명하지 않는다.

- `days`에는 해당 주 월요일부터 `as_of`까지 실제 거래일을 순서대로 모두 넣는다.
  거래일마다 `date`, 당시 편입 종목 수 `eligible_members`, 유효 분모 `sample_size`,
  신고가·신저가 건수 `highs`·`lows`, 공식 지수 배수 `pbr`를 기록한다.
  `pbr_unit`은 `"x"`다. 기준선 확인에는 같은 `baseline_start`와 완료·완전 관측 주 수
  `baseline_weeks`를 적는다.
- 후보와 독립 표본을 같은 기준일의 주간 값으로 비교한다. 거래일 커버리지와 진행 중 주 여부,
  폭 집계 분모와 편입 표본 수, 기준선 표본 수는 정확히 맞아야 한다. 주간 수치의 표시 반올림
  허용치는 0.005이며 폭은 %p, PBR은 배수로 비교한다. 이 검사는 해당 주의 집계와 기준선
  표본 수를 대조하므로 승인 기간 전체의 일별 값이나 기준선 평균을 개별 확인하는 절차는 별도로 남는다.
- `display_allowed: true`일 때 종료 코드 0이며, `--out`을 지정했다면 해당 지수의 파일을
  원자적으로 내보낸다. 결측·불일치·권한 미확인은 1과 사유를 반환한다. 형식·입출력 오류는 2다.
  두 경우 모두 기존 출력은 유지된다. 대조 결과의 후보·기준 파일 SHA-256과 승인 참조를 함께 보관한다.
  미검증 지수의 후보 파일을 읽기 디렉터리에 복사하면 이 검사를 우회하게 되므로 표시에는 통과한 파일만 사용한다.
- 승인 내보내기는 기본 파일 옆에 같은 포맷의 `<지수>.json.last-good` 복구본을 저장한다. 두 파일은
  각각 원자적으로 교체한다. `recovery_saved: false`면 기본 파일 내보내기는 성공했으며 이번 복구본을
  갱신하지 못했다. 승인 파일을 옮길 때는 복구본도 함께 옮긴다. 후보 생성 명령은 복구본을 만들지 않는다.

### API 조회와 복구

- 기본 파일이 누락되거나 검증에 실패하면 같은 지수의 유효 복구본을 읽는다. API 재시작 뒤에도
  기존 값을 `stale`과 파일 오류 사유로 반환한다. 기본·복구 파일 모두 기준일과 미국 장 마감 경계를
  확인한다. 유효 파일이 없는 미국 지수는 `unsupported`, 코스피는 `missing`이다(두 승인 파일이 모두 없는
  미국 지수의 소유자 요청은 비공식 스냅숏이 있으면 그 시장 폭을 읽는다).
- 유효한 기본 파일의 지표가 일부만 갱신됐고 같은 출처의 복구본에 기본 기준일 이내의 더 최신 정상 관측이 있으면,
  해당 지표만 복구본의 기준선·시계열과 함께 `stale`로 표시한다. 기본 파일에서 출처가 빠졌거나
  달라진 지표는 기존 출처 값으로 채우지 않는다. 날짜가 지나 오래된 승인 관측은 `stale`로 남는다.
- 지수 표시를 철회할 때는 기본·복구 파일을 함께 제거한다. 파싱 캐시 만료까지 최대 30초가 걸린다.

## 계산과 응답

- 거래일마다 당시 구성증권 중 당일과 직전 251거래일 모두 유효한 일봉이 있는 증권을 분모로 사용한다. 상장 초기에 252일이 부족하거나 창 안에 거래정지·누락이 있으면 해당 거래일 분모에서 제외한다. 신고가는 직전 251일 최고가 초과, 신저가는 최저가 미만이다. 동률은 기록으로 세지 않고, 같은 날 양쪽 조건을 충족하면 두 비율의 분자에 각각 한 번 들어간다.
- 주간 시장 폭은 일별 신고가%와 신저가% 차이의 산술평균(%p)이다. 유효 표본이 없는 날은 주간 평균에서 제외하고 커버리지에 반영한다. 주간 `sample_size`와 `eligible_members`는 각각 유효 분모와 확인된 구성증권 수의 종목×거래일 합계다.
- 주간 PBR은 해당 주의 유효 일별 PBR 산술평균이다. 기준선은 기준 시작일 이후에 월요일이 있으며 완료되고 거래일 관측이 모두 있는 주의 평균과 모표준편차(±1, ±2)를 쓴다. 입력 달력이 첫 주 중간에 시작하면 그 주의 앞선 거래일은 결측으로 세며 기준선에서 제외한다. 완료 주가 두 개 미만이면 기준선은 `null`과 `insufficient_weeks`를 반환한다. 표시 기간을 바꾸면 시리즈만 잘리고 기준선은 그대로다. 해석은 ±1 표준편차 범위를 과거 평균 근처로 본다.
- 응답은 `index`, `range`, 스냅숏 날짜 `as_of`와 `breadth`, `pbr`을 반환한다. `breadth.constituents` 는 비공식 구성 이력 기준일 때만 값이 있고 그 밖에는 `null` 이다. 두 지표에는 `status`, `reason`, `unit`(`pp`·`x`), `source`, `method`, `series`, `latest`, `interpretation`이 있다. 각 주간 점의 `week`는 해당 주 월요일, `as_of`는 마지막 유효 거래일, `value`는 값 또는 `null`이다. `partial`은 스냅숏 기준일 현재 그 주에 남은 정규 거래일이 있는지, `coverage`는 `observed_days`와 기준일까지의 `expected_days`다. 결측 주에는 최신값을 덮어쓰지 않는다.
- `ok`는 갱신 기준일을 충족한 관측, `stale`은 그 이전 관측, `missing`은 유효 관측 없음, `unsupported`는 승인 입력 경로가 확인되지 않은 지수다. 기존 KRX 이력 읽기와 같이 코스피 거래일 D 관측은 다음 거래일 08:30 KST부터 기대한다. 미국 지수는 뉴욕 현지 정규장 마감부터 그날 확정 관측을 기대하며 조기 마감과 서머타임을 적용한다. 이는 파일의 신선도를 판단하는 기준이다. 스냅숏의 파싱 결과를 지수별로 30초 캐시하고 응답은 `private, no-store`로 반환한다.
