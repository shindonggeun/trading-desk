# 백엔드 역할별 운영 증거 대조 (#965)

[#969](https://github.com/shindonggeun/trading-desk/pull/969)와 [#971](https://github.com/shindonggeun/trading-desk/pull/971)은 배포 선택과 근거 기록을 구현했다.
[#785](https://github.com/shindonggeun/trading-desk/issues/785)의 역할 잡 인계·권한 검증과
[#776](https://github.com/shindonggeun/trading-desk/issues/776)의 [Compose 리허설](compose-split-roundtrip.md)은
격리 환경에서 역할 분리와 워커 유지를 검증한다. 아래 절차는 승인된 운영 증거를 **이미 받은 뒤** 두 완료
기준을 대조하는 데 쓴다.

## 실행별로 필요한 증거

1. 같은 부모 실행의 대상 커밋, 시작·완료 시각, 기본 `SERVICES=auto` 사용 여부, 결과와
   `SERVICES`·`reason`·`PR` 결정 요약을 확인한다. API 전용은 API 라벨만 확인된 사례를 고른다.
   공용 변경 또는 마이그레이션은 `shared-path` 또는 `migration`과 실제 변경 근거를 대조한다.
   수동 전체 배포나 조회 실패에 따른 전체 선택으로 이 기준을 충족할 수 없다.
2. 해당 부모 실행이 준비한 이미지가 한 개인지 확인한다. 모든 하위 실행의 역할·순서·결과가 같은
   부모·대상 커밋·이미지에 연결되는지 대조한다. 원시 결과 설명에는 배포 인계 토큰이 포함되므로
   인계 파일에는 승인된 값과 일치 판정만 옮긴다.
3. 실행 직전과 정상 종료 직후 세 역할의 컨테이너 ID, 이미지 ID, 기동 시각, OCI 커밋 라벨을 대조한다.
   두 스냅숏 사이에 별도 배포·재생성·복구가 없고, 대상 기동 시각이 해당 실행 구간 안인지도 확인한다.
   준비된 이미지를 이미 쓰던 역할이나 건너뛴 역할은 그 실행의 교체 증거로 세지 않는다.
4. 파일에는 실제 값 대신 일관된 별칭을 사용할 수 있다. 같은 값은 같은 별칭, 다른 값은 다른 별칭을
   쓴다. 기동 시각은 전후에 동일한 UTC 형식(예: 둘 다 Z)과 원래 정밀도로 적는다. 호스트·자격·
   원시 로그는 인계하지 않는다.

부모·하위 실행과 스냅숏의 연결, 배포 구간, PR의 변경 종류를 승인 증거로 확인한 뒤 아래 대조를
수행한다. 하나라도 비어 있거나 관측 구간이 겹치면 운영 판정은 **미확인**이다. 결정에 맞는 충분한
자료가 있지만 하위 실행 또는 전후 상태가 어긋나면 **불일치**다.

## 오프라인 인수 검사

저장소 루트에서 [합성 API 전용 표본](../scripts/tests/fixtures/backend-rollout-evidence.json)으로 실행을 확인한 뒤,
동일한 구조로 정리한 승인 파일을 지정한다.

```sh
python -B -X utf8 scripts/jenkins/check_backend_rollout_evidence.py scripts/tests/fixtures/backend-rollout-evidence.json
python -B -X utf8 scripts/jenkins/check_backend_rollout_evidence.py /path/to/approved-summary.json
```

| 항목 | 승인 파일에 기록할 값 |
| --- | --- |
| `expectation` | 변경 근거를 별도로 대조해 `reason`을 `merged-pr-labels`, `shared-path`, `migration` 중 하나로 기록한다. 역할 라벨 판정에는 `roles`를 `api → collector → analyst`의 실행 순서로 적는다. 공용 변경·마이그레이션은 자동으로 세 역할을 기대한다. |
| 확인 근거 | 역할별 이전 리비전부터 대상 리비전까지의 변경과 해당 PR 라벨 또는 공용·마이그레이션 경로를 확인한 뒤에만 `expectation.selection_basis_confirmed`를 `true`로 둔다. 각 증거의 출처가 같은 실행이고 관측 구간에 다른 배포·재생성이 없음을 확인한 뒤에만 `expectation.exclusive_window_confirmed`를 `true`로 둔다. |
| `parent` | `id`, `revision`, 준비한 단일 `image`, `mode`, `result`, `started_at`, `finished_at`, 같은 부모 실행의 `decision` 한 줄을 넣는다. `decision`은 기존 선택 스크립트의 `백엔드 배포 판정: SERVICES=… reason=… PR=…` 형식을 유지한다. 완료한 자동 배포는 `mode: "auto"`, `result: "success"`로 옮긴다. |
| `children` | 관측한 전체 하위 실행을 실제 순서대로 기록한다. 각 행에 `role`, `parent_id`, `revision`, `image`, `result`를 넣고 기존 인계의 성공을 확인한 실행만 `success`로 옮긴다. 전체 목록을 확인할 수 없으면 `null`로 두거나 필드를 생략한다. 관측 결과가 하위 실행 0건이면 빈 배열을 사용한다. |
| `before` / `after` | 각 `captured_at`과 `services`를 넣는다. `services`의 세 역할마다 `id`, `image`, `started_at`, `revision`을 기록한다. 모든 시각은 UTC `Z` 표기와 원래 소수점 정밀도(최대 9자리)를 유지한다. |

같은 부모 ID·이미지·리비전에는 일관된 별칭을 사용한다. 하위 실행 결과에서 항목만 옮기고 원시 `TD_RESULT`
행과 인계 토큰은 포함하지 않는다. 실행은 파일 한 개만 읽으며 Jenkins, Docker, GitHub에 접속하지 않는다.

| 종료 코드 | JSON 결과 | 판정 |
| --- | --- | --- |
| 0 | `match` | 선택 방식·근거·기대 역할·하위 실행 목록·전후 관측이 일치한다. 대상의 교체 시각이 부모 실행 안에 있으며 비대상은 네 관측값이 그대로다. |
| 1 | `mismatch` | 자료는 갖췄지만 결정, 하위 실행 또는 전후 상태가 어긋난다. `issues`로 확인할 항목을 찾는다. 예를 들어 #1150의 `pr-merge-changed`로 `all`을 선택했더라도 공용 변경 사례의 일치로 판정하지 않는다. |
| 2 | `missing` | 파일이나 필수 관측값이 없거나 형식이 잘못됐거나 관측 구간·근거가 확인되지 않았다. 근거를 보완한 뒤 같은 명령을 실행한다. |

`match`는 승인 파일의 일치 판정이다. #965의 운영 완료 기준에 기록하려면 API 전용 사례의 PR 근거가
API 라벨에만 해당하는지 출력의 `pr_label_roles`에서 확인하고, 공용 변경 또는 마이그레이션 사례도 별도로 검사한다. 합성 표본은
검사 도구의 회귀 확인에 사용한다.

## 역할 분리 전후 지연 비교 (#688)

[#1071](https://github.com/shindonggeun/trading-desk/pull/1071)의 [동시 부하 리허설](compose-split-roundtrip.md)은
동일 합성 요청을 단일 `all`과 분리 `api`·`collector`·`analyst`에서 실행한다.
[#1126](https://github.com/shindonggeun/trading-desk/pull/1126)은 동시 구간이 없을 때도 수집한 표본을 남긴다.
[#1165](https://github.com/shindonggeun/trading-desk/pull/1165)는 격리 smoke의 헬스 응답 직후 자식 프로세스의
생존을 확인한다. 운영 전후 판정에는 아래 기준에 맞는 실측 자료를 쓴다.

### 기존 기준선의 범위

| 기록 | 관측 범위 | 비교에 빠진 근거 |
| --- | --- | --- |
| [11월 20일 분리 전 기록](https://github.com/shindonggeun/trading-desk/issues/688#issuecomment-7028295453) | `all`의 health와 프로파일, 기동 뒤 약 7분의 경로별 누적치 | 같은 창의 이벤트 루프 표본. 차트는 단일 종목 대시보드 요청, estimates는 2건 |
| [11월 25일 분리 후 재측정](https://github.com/shindonggeun/trading-desk/issues/688#issuecomment-7153400809) | `api`의 약 25분 누적치, 별도 최근 300초 루프 통계. 앞선 16.8시간 집계도 인용 | 같은 시간창과 요청 구성. 기존 사용자 요청에 14종목 점검을 더했고 차트 봉 수·용도와 캐시 상태가 달랐음 |

health와 프로파일은 원래 측정 조건에서 참고할 수 있다. 대응 경로가 없었던 batch는 직접 대조할 짝이 없다.
기록된 자료로는 주요 API와 이벤트 루프의 동등 조건 전후 비교가 미확인이다.

### 비교에 필요한 집계

1. **기준선과 비교군.** 분리 전의 `all`과 분리 후의 `api`에 각각 관측 시작·종료 UTC, 배포 리비전,
   역할, 프로세스 기동 시각을 붙인다. 비교군에는 같은 구간의 collector·analyst 기동 및 활동 근거를
   붙인다. 역할 자체의 효과를 비교하려면 같은 리비전과 실행 조건을 쓴다. 리비전이나 다른 조건이 다르면
   차이를 기록하고 해당 두 배포에서 관측한 값으로 해석한다.
2. **측정 창.** 준비 구간 다음에 같은 길이의 `[시작, 종료)` 창을 전후에 고정한다. 대시보드·차트·수급·분석 준비
   중 공통으로 제공되는 각 요청의 메서드·경로·입력 크기·호출 순서·간격·예정 건수와 캐시 준비 조건을 미리
   기록한다. 같은 장 상태와 부하 조건을 사용한다. 창 안에서 끝난 요청과 창 밖 완료·실패·누락 건수를 구분한다.
   요청 혼입을 제거할 수 없거나 프로세스가 창 중간에 바뀌면 해당 비교는 미확인으로 기록한다.
3. **API 표본.** 경로별 예정·성공·실패·누락 건수, p95에 사용한 표본 수와 측정 지점을 적는다.
   앱 처리 시간을 비교할 때는 양쪽에서 응답 헤더까지의 `Server-Timing: app;dur`를 쓴다. 합의한 응답 조건을
   만족한 요청을 집계하고 HTTP 오류·타임아웃은 별도 건수로 남긴다. `/api/perf/timings`의 `since`는
   프로세스의 집계 시작 또는 초기화 시각이며, 경로별 최근 500건은 상태 코드나 개별 관측 시각 없이 합쳐진다.
   누적 p95 두 개나 느린 요청 로그만으로 지정 창의 p95를 복원할 수 없다.
4. **루프 표본.** API와 같은 관측 창에서 각 프로세스의 샘플링 간격, 표본 수, p95를 기록한다.
   응답 역할인 전 `all`과 후 `api`를 직접 대조하고 collector·analyst 표본은 해당 역할의 값으로 적는다.
   현행 샘플러는 0.1초를 잔 뒤 실제로 더 늦게 깨어난 시간을 ms로 한 번 기록한다. 대기 중 루프가 오래
   멈추면 표본 수가 줄 수 있으므로 빠진 틱을 0으로 채우지 않는다. `/api/status`의 `loop_lag`는
   읽은 시점 직전 300초의 해당 프로세스 통계다. 그 집계의 실제 구간이 비교 창과 일치하는지 확인한다.
   경계가 다른 창을 평가하려면 타임스탬프가 붙은 승인 표본을 사용한다. 표본이 0개면 p95는 비어 있다.
5. **재계산.** 분리한 경로별 API 또는 역할별 루프 표본을 ms 오름차순으로 정렬한다. 한 창에 유효 표본이
   `n`개면 1부터 세어 `ceil(0.95 × n)`번째 값을 보고한다. 예를 들어 검산용 값이 1~20ms이면
   `n=20`, p95는 19ms다. 1~5ms이면 `n=5`, p95는 5ms로 최댓값과 같다. 적은 표본으로 지연
   개선을 단정하지 않도록 두 창에서 적용할 경로별 표본 기준을 측정 전에 정한다.

산식과 보존 범위는 [요청 타이밍 구현](../backend/desk/req_timing.py)과
[루프 지연 구현](../backend/desk/loop_lag.py)에서 확인할 수 있다. 승인된 두 창에서 경로별 표본 수·
오류 건수·API p95와 루프 표본 수·간격·p95를 짝지을 수 있을 때 #688에 수치와 관측 조건을 남긴다.
자료가 빠진 항목은 미확인으로 표시한다. [#859의 배포 후 24시간 기준](secondary-api-latency.md)은 별도로 판정한다.
