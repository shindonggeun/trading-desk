# 화면 API 공유 캐시 리허설 (#689)

대시보드 지수 요약, 차트, 시장판에서 쓰는 요청을 합성 시세로 재생한다. 각 요청 묶음의 응답 시간과 원천 호출을 기록해 프로세스 로컬 캐시와 Redis 공유 경로의 효과를 확인할 수 있다. 수급 카드와 선물 수급의 비교는 [#844 도구](../backend/tests/flow_cache_benchmark.py)에서 실행한다.

## 미국 장외 추정 냉간 비교 (#858)

`/api/estimates` 한 요청을 뉴욕 17:00의 고정 거래일에서 재생한다. 비교 기준은 develop `c2d059d7`이다.
기준과 수정본 모두 같은 벤치마크 코드와 SQLite·ASGI·합성 Yahoo/Binance/브로커 입력을 사용한다. 벤치는
마감일, 앵커 1분의 시작 시각, 요청 종목 순서와 반환 추정가를 검사한다. 기준 워크트리에는 벤치마크 파일만
복사한다. `backend`에서 다음 두 명령을 기준과 수정본에 각각 실행한다.

```powershell
python -m tests.cold_burst_profile --bundle off-hours-12 --samples 20 --http 1 --origin-ms 170 --cold-only --json
python -m tests.cold_burst_profile --bundle off-hours-24 --samples 20 --http 1 --origin-ms 170 --cold-only --json
```

| 종목 수 | 냉간 p95 전 → 후 | 가짜 원천 호출 전 → 후 | 원천별 최대 동시 호출 전 → 후 |
| --- | ---: | ---: | --- |
| 12 | 1,074 → 896ms | 38 → 38 | Yahoo 6 → 6, Binance 6 → 6, 브로커 시세 6 → 6 |
| 24 | 1,777 → 1,423ms | 74 → 74 | Yahoo 6 → 6, Binance 6 → 6, 브로커 시세 6 → 6 |

한 종목의 종가, 마감 앵커, 현재 mark 순서는 유지한다. 다른 종목의 종가를 앵커 대기와 겹쳐 읽는다.
각 표본의 호출 구성은 종목당 종가·앵커·브로커 시세 각 1회와 계약 목록·전체 mark 각 1회였다.
24종목의 1초 기준과 실운영 측정은 남았다. 수집 작업의 호출 주기와 공유 저장 경로는 기존대로이며
대상 회귀에서 mark 1회 재사용을 재검증했다.

### 24종목 장외 처리 상한 조정

develop `20068ad1`과 수정본을 같은 Windows 환경에서 원천 지연 170ms, 냉간 20표본으로 비교했다.
`off-hours-24`는 위와 같은 명령으로, 배치는 `--bundle stress --samples 20 --http 1 --origin-ms 170
--cold-only --json`으로 요청별 p95를 확인했다.

| 경로 | 기준 p95 | 수정본 p95 | 표본당 원천 호출 |
| --- | ---: | ---: | --- |
| 장외 추정 24종목 | 1,378ms | 856ms | 74 → 74 |
| 배치 일봉 120개 | 382ms | 409ms | 24 → 24 |
| 배치 일봉 240개 | 433ms | 442ms | 24 → 24 |
| 배치 5분봉 78개 | 396ms | 392ms | 24 → 24 |

장외 종가와 Binance 단계 상한은 요청별 6개에서 앱 전체 각 12개로 조정했다. 브로커 시세는 요청별 6개,
Yahoo 전체는 프로세스당 20개다. 응답 순서, 종가와 앵커 시각, 출처는 기존 검증으로 대조했다.
`--bundle off-hours-three-boards --http 3`은 같은 24종목을 별개의 요청 세 개로 나눠 앱 전체 상한을 확인한다.

`stress --http 5`에서는 배치 p95 최대가 1,173ms였다. 캔들 게이트를 실험적으로 16으로 늘리면
980ms였지만, 같은 묶음의 장중 추정은
973ms에서 1,020ms로 느려져 캔들 게이트를 12로 유지했다. 이 동시 요청의 배치 기준과 운영 24시간
검증은 남았다.

## 실행

백엔드 개발 의존성이 설치된 격리 워크트리에서 실행한다.

```powershell
cd backend
.venv/Scripts/python -m tests.screen_cache_benchmark --samples 30 --upstream-ms 20 --redis-ms 1
.venv/Scripts/python -m pytest -q tests/test_screen_cache_benchmark.py
```

임시 SQLite와 합성 계정으로 로그인한 뒤 인프로세스 ASGI 요청을 보낸다. 원천은 합성 Yahoo 봉을 반환하며, Redis 비교에는 짧은 지연을 넣은 메모리 대역을 사용한다. 공유 캐시를 활성화한 경우 앱의 직렬화, 캐시 키, TTL과 조회·저장 경로를 유지한다. 결과에는 브라우저 렌더링, 실제 Redis 왕복, 운영 브로커 요청 시간이 포함되지 않는다.

## 요청과 캐시 상태

| 묶음 | 대표 요청 | 확인하는 공유 경계 |
| --- | --- | --- |
| 대시보드 첫 지수 요약 | `/api/candles`로 `^KS11`, `^KQ11`, `NQ=F`의 일봉 5개씩 조회 | 휴대폰 요약에 쓰이는 L1 전용 요청 |
| 차트 | QQQ의 `/api/candles`(RSI·스토캐스틱 포함)와 `/api/oscillator` | 봉과 오실레이터 계산 결과의 캐시 동작을 함께 확인 |
| 시장판 | `NQ=F`, `ES=F`, `^KS11`, `^KQ11`의 `/api/batch/candles`와 `/api/batch/levels` | 타일의 L1 전용 봉과 공유 가능한 지지·저항을 묶어서 확인 |

각 묶음을 Redis 비활성·활성에 대해 세 상태로 실행한다.

- `cold`는 매 표본마다 API 로컬 캐시와 공유 캐시가 비어 있다.
- `peer_warm`은 별도의 프로세스가 먼저 같은 응답 경로를 요청한 상황을 재현한다. 매 표본의 준비 요청 뒤 API 로컬 캐시를 비우고 공유 캐시를 남긴다.
- `api_warm`은 API가 같은 HTTP 요청 묶음을 한 번 처리한 상태에서 재요청한다.

p50과 p95는 요청 묶음 전체의 완료 시간이다. 앱 시작과 로그인은 측정 전에 끝낸다. 시장판의 두 API를 동시에 호출하므로 브라우저가 첫 지지·저항 호출에 적용하는 2.5초 대기 시간은 포함하지 않는다. `api_origin_by_method`와 `redis_calls_by_method`는 준비 요청을 제외한 원천과 Redis 호출 수다. `redis_stats`는 같은 표본 구간의 적중·미적중·저장 등 캐시 통계다. p95는 정렬한 표본에서 `ceil(0.95 × n)`번째 값이다.

## 결과 해석

Redis 활성 `peer_warm`과 Redis 비활성 `peer_warm`을 비교해 다른 API 프로세스에서 재사용한 효과를 확인한다. 캐시 적중이 생겨도 같은 묶음의 L1 전용 캔들은 계속 원천을 호출할 수 있으므로, 묶음 p95와 함께 메서드별 원천 호출을 확인한다. `api_warm`은 기존 API 프로세스의 재요청 비용을 비교하는 기준이다.

### 측정 예시

Windows에서 표본 30개, 합성 원천 지연 20ms, 합성 Redis 지연 1ms로 실행한 `peer_warm` 결과다.

| 묶음 | p95 비활성 → 활성 (ms) | 원천 호출 비활성 → 활성 | Redis 적중 (활성) |
| --- | ---: | ---: | ---: |
| 대시보드 첫 지수 요약 | 39.165 → 42.883 | 90 → 90 | 0 |
| 차트 | 45.282 → 29.797 | 60 → 30 | 30 |
| 시장판 | 80.078 → 56.194 | 360 → 360 | 120 |

차트의 공유 오실레이터는 표본당 원천 호출 하나를 줄였다. 시장판은 지지·저항을 공유했지만 로컬 갭 계산이 일봉·주봉을 읽어 원천 호출 수는 같았다. 모든 `api_warm` 사례의 원천 호출과 Redis 왕복은 0이었다. 실행 환경과 스케줄링에 따라 지연 수치는 달라진다.

운영의 p95 100ms 목표와 브로커 호출 수는 실제 트래픽과 실제 Redis가 포함된 별도 운영 측정으로 검증한다.

## 승인 집계의 API 직접 호출 대조 (#689)

#760은 프로세스별 외부 호출 계수를, #911과 #932는 공유값과 원천·확인 시각 경계를, #1026은
제공자별 호출 종류와 환율·국장 1분봉 수요 수집을 검증했다. 위 합성 벤치는 공유 경로를 재현한다.
실제 API 직접 호출을 확인할 때는 승인된 집계로 아래 파일을 구성한다.

| 필드 | 내용 |
| --- | --- |
| `window` | 같은 KRX 장중 창의 `from`, `to`. 두 경계에 시간대가 있어야 한다. |
| `before`, `after` | 동일 API 프로세스임을 확인할 수 있는 익명 `instance`와 각 경계의 `status`. `status`에는 `now`, `role`, `outbound`, `outbound_by_kind`, `shared_cache`를 보존한다. |
| `screen` | 같은 `from`·`to`·`role`·`instance`, 해당 화면 요청 수 `requests`. 관측이 완전할 때만 `complete: true`, 다른 화면·작업의 호출이 섞이지 않았음이 확인될 때만 `isolated: true`. |
| `log` | 같은 `from`·`to`·`role`·`instance`와 `counts.toss`·`counts.kis`. 성공·실패·재시도 데이터 요청을 포함하고 토큰 발급은 제외하는 기존 계수와 같은 정의를 쓴다. 빠진 로그 없이 집계된 경우에만 `complete: true`이며 0건도 명시한다. |
| `allowed_fallback` | 별도 승인된 호출이 있을 때만 추가한다. 같은 `from`·`to`·`role`·`instance`, `approval_reference`, 제공자·종류별 `by_kind` 집계가 필요하다. |

같은 프로세스의 경계 응답을 사용하고, 첫 요청을 보내기 전과 마지막 요청·재시도가 정리된 뒤에
경계를 잡는다. 계측 시각을 반올림하거나 서로 다른 구간을 이어 붙이지 않는다. 재시작·재설정 전후의
카운터, collector 상태, 오류나 일부 호출만 포함한 로그로 API의 0건을 판단할 수 없다.

`backend`에서 읽기 전용 합성 예제를 실행한다.

```sh
python -m tests.outbound_evidence --input tests/fixtures/outbound_evidence.json
python -m pytest -q tests/test_outbound_evidence.py tests/test_outbound.py tests/test_screen_cache_benchmark.py
```

도구는 같은 장중 창의 API 누적 계수를 차분하고, 종류 합계와 로그 집계가 일치하는지 검사한다.
화면 요청 수와 API Redis 적중·미적중 차분을 함께 표시한다. 캐시 통계는 프로세스 단위 집계라
개별 요청의 호출 원인으로 해석하지 않는다. `observed_zero`는 해당 창의 확인된 호출 0건을 뜻한다.
`approved_fallback_only`는 호출 총수가 남아 있고, 별도 승인 기록과 일치하는 호출만 있었다는 뜻이다.
보유·콜드·수집 실패 같은 종류만으로 예외 승인을 추정하지 않으며 승인분을 전체 수치에서 숨기지
않는다. `incomplete`는 집계 조건이 부족하고, `unexplained_calls`는 승인 기록으로 설명되지 않은
호출이 남은 경우다. 두 상태의 종료 코드는 1이고 입력 구조가 잘못되면 2다.

합성 결과와 단일 장중 창은 운영 전체의 추세나 이슈 종료 근거가 아니다. 입력에는 승인된 수치와
익명 식별자만 남기고 운영 원시 로그, 요청 URL의 쿼리, 계좌·인증 정보를 포함하지 않는다.
