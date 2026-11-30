# 외부 선 알림 로컬 대조 입력 (#675)

정규화한 UTF-8 JSON 파일 하나로 알림 이후 확정 봉과 알림 관측 시점에 확보된 근거를 대조한다. 저장소의 `backend`에서 개발 의존성이 설치된 Python으로 실행한다.

```bash
python -m desk.line_alert_replay_cli tests/fixtures/line_alert_replay_input.json
```

고정 예시는 [합성 입력 파일](../../backend/tests/fixtures/line_alert_replay_input.json)이다. 실제 자료가 생기면 저장소 밖의 로컬 파일 경로를 인자로 사용한다. 원본 메시지·이름·계정 값을 옮기지 않고 비식별화한 ID와 자료 출처 키를 별도로 정한다.

## JSON 계약

최상위에는 아래 필드가 모두 필요하다. 여분 필드, 중복 JSON 키, 형식 오류 또는 같은 ID의 상충 입력은 종료 코드 2를 반환한다. 오류의 위치나 사유는 stderr에 표시하고 결과표는 출력하지 않는다.

| 필드 | 값 |
| --- | --- |
| `schema_version` | 정수 `1` |
| `series` | `symbol`, `product`, `timeframe` 문자열. `product`는 거래소·상품 유형·만기/롤오버·가격 조정·호가 단위까지 구분하는 고정 키. 시간봉은 `5m`, `10m`, `15m`, `60m`, `120m`, `240m`, `1d`, `1w` |
| `as_of`, `horizon` | 평가 자료의 시점과 이후 확정 봉 수인 1 이상의 정수 |
| `bars` | 행 공통 필드와 `index`, `at`(시작), `end`(종료), `available_at`(완결값 최초 확인), `low`, `high`, `close` |
| `alerts` | 행 공통 필드와 `message_id`(비식별 ID), `bar_at`(대상 봉 시작), `observed_at`(알림 최초 관측), `rule`(사건 코드), `levels` |
| `desk`, `baseline` | 행 공통 필드와 `bar_at`, `available_at`(이 근거 최초 확인), `rule`, `levels`. 자료가 없으면 빈 배열 |

- 모든 행에 `series` 객체와 `source` 문자열을 둔다. `source`는 원천과 보관본을 다시 식별할 수 있는 비식별 키다. 같은 심볼이라도 현물·선물·무기한, 원천 또는 가격 조정 조건이 다른 자료에는 구분되는 `product` 키를 사용한다. 예를 들어 `NQ1!`의 TradingView 연속물과 `NQ=F`의 Yahoo 근월물은 별도 입력 파일로 평가한다.
- 모든 시각은 UTC 오프셋을 포함한 ISO 시각이다. 시간대 표현이 달라도 같은 순간이면 동일하게 매칭한다. `bars.index`는 해당 상품 세션에서 기대하는 봉의 0 이상 순번이다. 선택 시리즈의 봉은 순번순으로 정렬하고 서로 겹치지 않게 한다. 휴장에는 순번을 만들지 않고 누락된 봉의 순번은 건너뛴다. 봉에는 `at < end <= available_at`와 `low <= close <= high`가 필요하다.
- `rule`은 `touch_support`, `touch_resistance`, `break_up`, `break_down`, `retest_up`, `retest_down`, `long_support`, `long_resistance`, `long_break_up`, `long_break_down` 중 하나다. `levels`에는 유한한 양수인 `target`과 `invalidation`이 필요하다. 외부 알림에 비교 가격이 없으면 `levels: null`로 둔다.
- 우리 선과 기준선은 상품·시간봉·봉 시작·사건이 맞고 당시 사용할 수 있었던 입력을 준비한다. 같은 시점의 후보가 여러 개면 사례 평가 전에 선택 규칙과 기준선 생성 방법을 기록한다. 재생 도구는 자료의 시각과 가격 관계를 검사한다. 실제로 당시 확보한 기록인지는 출처 보관본에서 확인해야 한다. [기존 알림 대조 규칙](nq-weekly-support.md#외부-알림의-오프라인-대조)

## 결과와 검증 누락

성공하면 stdout에 JSON 한 개를 출력한다. `table`의 각 행은 한 알림의 정확한 상품·관측 시각·매칭 상태와 외부·우리 선·기준선의 판정을 담는다. `sources`에는 입력에서 찾은 출처를 표시하며 시점 부적격 근거도 식별할 수 있다. 목표·무효화에 닿은 봉이 있으면 그 시각과 출처를 반환한다. 같은 봉에서 둘 다 닿으면 `ambiguous`다.

별도 `validation` 배열에는 시리즈 혼입, 누락, 시점 부적격, 같은 사건의 재전송 제외 건수가 들어간다. 아래는 고정 예시의 확인점이다.

| 입력 상황 | 결과 |
| --- | --- |
| UTC와 KST로 적은 같은 사건 | 가장 이른 관측 한 건만 남고 `duplicate_alert_rows` 기록 |
| 다음 봉은 마감됐으나 아직 원천에서 확인하지 못함 | 이미 도달한 외부 판정은 유지하고 미결 내부 판정은 `incomplete` |
| 다음 봉은 알림까지 마감됐으나 평가 시각 이후 확보됨 | 해당 봉은 `stale_alert` 판정에서 제외 |
| 알림 전에 시작한 봉의 확정 데이터가 늦게 확보됨 | 겹친 봉은 결과에 포함하지 않고, 순번이 이어지는 이후 확정 봉부터 평가 |
| 기준 봉이 확정되기 전에 관측한 알림 | `unavailable_at_alert` |
| 다른 상품의 봉·알림 또는 다른 시간봉의 기준선이 섞임 | `series_mismatch`. 해당 자료는 선택 시리즈 판정에서 제외 |
| 알림 대상 봉이나 비교 가격이 없음 | 각각 `anchor_bar_missing`, `levels_missing` |
| 우리 선·기준선이 비어 있거나 뒤늦게 확보됨 | 각각 `reference_missing`, `reference_unavailable_at_alert` |

유효한 입력에서 증거가 부족하면 보고서와 함께 종료 코드 0을 반환한다. 실제 알림과 당시 확정 봉·비교 근거를 확보한 뒤 실측 표본과 적중률을 산출하고 정책 반영 여부를 평가한다.

```bash
python -m pytest -q tests/test_line_alert_replay_cli.py tests/test_line_alert_replay.py tests/test_drawing_cases_2026_11_24.py
```
