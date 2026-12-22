# 외부 선 알림 로컬 대조 입력 (#675)

정규화한 UTF-8 JSON 파일 하나로 알림 이후 확정 봉과 알림 관측 시점에 확보된 근거를 대조한다. 저장소의 `backend`에서 개발 의존성이 설치된 Python으로 실행한다.

```bash
python -m desk.line_alert_replay_cli tests/fixtures/line_alert_replay_input.json
```

고정 예시는 [합성 입력 파일](../../backend/tests/fixtures/line_alert_replay_input.json)이다. 실제 자료가 생기면 저장소 밖의 로컬 파일 경로를 인자로 사용한다. 원본 메시지·이름·계정 값을 옮기지 않고 비식별화한 ID와 자료 출처 키를 별도로 정한다.

## Telegram Desktop 내보내기에서 시작하기

승인된 한 채팅의 로컬 JSON 내보내기와 `alerts: []`인 기존 비교 입력을 준비한다. 비교 입력에는
승인된 같은 상품·시간봉의 확정 봉, 당시 우리 선과 기준선의 근거를 넣는다. 내보내기는 원본
경로에서 읽고 저장소 밖에 보관한다.

```bash
python -m desk.line_alert_telegram_import export.json replay-template.json --timezone Asia/Seoul
```

입력은 최상위 `messages` 배열을 갖는 채팅 JSON이다. 본문 문자열과 문자열·텍스트 객체가 섞인
본문 배열을 지원한다. 현재 지원 헤더는 `🔵 지지 | NQ1! 일봉` 및 `저항`이고, 각각
`touch_support`와 `touch_resistance`로 비교한다. 상품은 템플릿의 심볼과 시간봉이 일치할 때만 받는다.
상품 유형과 롤오버 규칙은 템플릿 작성자가 원천 근거로 확인한다.

- 별도 줄의 `봉 시작:` 또는 `bar_at:`에 UTC 오프셋이 있는 ISO 시각이 필요하다. 본문에 대상
  봉의 시작이 없으면 `missing_bar_at`으로 남긴다. 메시지 시각을 반올림해 봉을 추정하지 않는다.
- `목표:`와 `무효화:` 또는 `target:`과 `invalidation:`을 함께 선택적으로 적는다. 둘 다
  없으면 `levels: null`이다. 알림 가격이나 본문의 다른 숫자로 목표를 채우지 않는다.
- 메시지 발행 시각을 비교의 `observed_at`으로 사용한다. `date_unixtime` 또는 UTC 오프셋이
  있는 `date`를 우선 사용하며, 오프셋 없는 `date`만 확인할 때는 `--timezone`을 지정한다.
  중복 시각 표현이 함께 주어지면 대조할 수 있는 경우 일치해야 한다. 서머타임의 이중 또는
  누락 시각은 Unix 시각 등으로 해소되지 않으면 제외한다. 단말 수신 시각은 이 입력에서 확인할 수 없다.
- 마이크로초보다 세밀한 시각은 `invalid_observed_at` 또는 `invalid_bar_at`으로 제외한다.
  비교 템플릿의 시각도 아래 정밀도 계약을 따른다.
- 같은 원본 ID의 일치 복사본은 한 행만 남기고, 자료가 충돌하면 해당 ID의 복사본을 모두 제외한다.
  ID가 다른 재전송은 기존 재생기가 같은 사건으로 대조한다. 편집된 본문, 가림·스포일러,
  다른 상품 또는 시간봉은 검증 사유를 남긴다.

stdout의 `alerts`는 기존 재생기에 그대로 전달할 수 있는 배열이다. `replay`에는 세 비교군
표가 있고 `import_validation`에는 원본 배열의 1부터 시작하는 행 번호와 사유 코드만 있다.
출력 ID는 배열의 행 번호로 만든다. 채팅·계정·발신자·원본 ID·본문·링크는 내보내지 않는다.
두 입력 파일은 각각 최대 16MiB다. 읽기·형식·템플릿 오류 시 종료 코드 2와 일반 오류만 표시한다.

## JSON 계약

최상위에는 아래 필드가 모두 필요하다. 여분 필드, 중복 JSON 키, 형식 오류 또는 같은 ID의 상충 입력은 종료 코드 2를 반환한다. 오류의 위치나 사유는 stderr에 표시하고 결과표는 출력하지 않는다.

| 필드 | 값 |
| --- | --- |
| `schema_version` | 정수 `1` |
| `series` | `symbol`, `product`, `timeframe` 문자열. `product`는 거래소·상품 유형·만기/롤오버·가격 조정·호가 단위까지 구분하는 고정 키. 시간봉은 `5m`, `10m`, `15m`, `30m`, `60m`, `120m`, `240m`, `1d`, `1w` |
| `as_of`, `horizon` | 평가 자료의 시점과 이후 확정 봉 수인 1 이상의 정수 |
| `bars` | 행 공통 필드와 `index`, `at`(시작), `end`(종료), `available_at`(완결값 최초 확인), `low`, `high`, `close` |
| `alerts` | 행 공통 필드와 `message_id`(비식별 ID), `bar_at`(대상 봉 시작), `observed_at`(알림 최초 관측), `rule`(사건 코드), `levels` |
| `desk`, `baseline` | 행 공통 필드와 `bar_at`, `available_at`(이 근거 최초 확인), `rule`, `levels`. 자료가 없으면 빈 배열 |

- 모든 행에 `series` 객체와 `source` 문자열을 둔다. `source`는 원천과 보관본을 다시 식별할 수 있는 비식별 키다. 같은 심볼이라도 현물·선물·무기한, 원천 또는 가격 조정 조건이 다른 자료에는 구분되는 `product` 키를 사용한다. 예를 들어 `NQ1!`의 TradingView 연속물과 `NQ=F`의 Yahoo 근월물은 별도 입력 파일로 평가한다.
- 모든 시각은 UTC 오프셋을 포함한 ISO 시각이다. 시간대 표현이 달라도 같은 순간이면 동일하게 매칭한다. `bars.index`는 해당 상품 세션에서 기대하는 봉의 0 이상 순번이다. 선택 시리즈의 봉은 순번순으로 정렬하고 서로 겹치지 않게 한다. 휴장에는 순번을 만들지 않고 누락된 봉의 순번은 건너뛴다. 봉에는 `at < end <= available_at`와 `low <= close <= high`가 필요하다.
- 시각은 마이크로초까지 정확히 표현할 수 있어야 한다. 소수점 아래 일곱째 자리 이후가 모두 0이면
  받아들인다. 그 자리에 0이 아닌 숫자가 있으면 종료 코드 2와 필드 위치를 반환한다. 예를 들어
  `22:03:00.000000001Z`의 근거를 `22:03:00Z` 알림과 같은 시각으로 처리하면 사후 근거가 판정에 포함된다.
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

## 시간봉별 선 감시 신호 품질 (#929)

같은 상품의 여러 시간봉에서 수집한 정규 알림과 봉을 하나의 기준 시각 및 후속 봉 수 N으로 대조한다.
이 명령은 #675와 같은 확정 봉·목표·무효화 판단을 사용한다.

```bash
python -m desk.line_watch_quality quality-evidence.json
```

최상위는 `schema_version: 1`, UTC 오프셋을 포함한 `as_of`, 1 이상의 `horizon`, 비어 있지 않은
`frames` 배열이다. 각 프레임에 위 형식의 `series`, `bars`, `alerts`와 `session_ends`를 넣는다.
한 입력에서 심볼·상품 키를 고정하고 시간봉당 한 프레임만 제공한다. 생략된 시간봉은
`not_provided_timeframes`에 표시한다. 프레임의 빈 알림 배열은 관측 신호 0건으로 표시한다.

- `session_ends` 각 항목은 알림 대상 봉의 시작인 `bar_at`과 해당 평가 세션의 마지막 **예정** 봉
  순번인 `last_index`를 가진다. 같은 대상 봉에 대한 값을 중복 제공할 수 없다. 거래 일정과 단축장
  또는 주봉의 평가 구간은 입력자가 고정한다. 결측 때문에 마지막 예정 순번을 줄이지 않는다.
- 알림 시각 전에 시작한 봉은 반응에서 제외한다. 후속 봉은 확정값 가용 시각이 `as_of` 이하여야
  하며, 대상 봉의 세션을 넘어가지 않는다. `window_coverage`는 N봉 확보 `complete`, 세션 종료
  `session_end`, 순번 건너뜀 `bar_gap`, 기준 시각 뒤 가용 `after_cutoff`, 입력 끝 `history_exhausted`를
  구분한다. 확정된 반응이 먼저 나타나면 N봉 미확보이더라도 그 반응을 보존한다. 같은 봉에서 목표와
  무효화에 모두 닿았을 때는 기존의 `ambiguous`를 사용한다.
- `input_signals`는 제출 행 수, `unique_signals`는 기존 사건 중복 제거 이후의 수다.
  `duplicate_rate`는 제외된 중복 행을 제출 행 수로 나눈 값이고, 제출이 없으면 `null`이다.
  이 비율의 분모는 정규 입력에 기록된 시도다. 실시간 재무장이나 채널이 억제한 발송을 이 값으로
  추정하지 않는다. `signal_status`와 `validation`에서 고유 신호의 대상 봉 또는 근거 결측을 찾을 수 있다.

종료 코드 2는 입력 오류다. 이 도구는 주어진 합성·로컬 자료의 건수를 비교하며 채널 발송은 하지 않는다.
