# 데스크 리포트 (#495 · #681)

`desk/reports.py` 와 `desk/report_plan.py` 가 쓴다. 숫자는 모두 데스크 계산값이다. 모델은 초안의 문장만 다시 쓴다. 데스크가 주지 않은 숫자가 든 문장은 버린다(`explain.clean`).

## 일정 (#681)

| 종류 | 언제 | 내용 |
|---|---|---|
| `daily` | 미국 거래일마다 정규장 마감(서머타임 · 조기 마감 반영) + 40분 | 순환 목록의 주제 하나 |
| `weekly` | 토요일 10:00 KST | 주간 정리 |
| `next_week` | 일요일 18:00 KST | 다음 주 관점 |

- 칸(`slot`, 예 `daily:2026-11-20`)마다 한 번만 쓴다. 리포트 본문에 `slot` 을 저장하고, 슬롯이 있는 자동 리포트 중 최근 40개를 읽어 이미 쓴 칸을 안다.
- 20시간 넘게 지난 칸(데스크가 꺼져 있었음)은 늦게 쓰지 않고 넘어간다.
- 수동 생성(`POST /api/reports`)은 그날 요일의 종류를 쓴다(토 = 주간, 일 = 다음 주, 그 밖 = 오늘). 칸은 채우지 않는다. 10분 간격 · 동시 1개 제한은 그대로다.
- `DESK_REPORT_EVERY_DAYS` 는 이제 켜고 끄는 값으로만 쓴다(0 = 끔).

자동 리포트의 Web Push가 허용되고 설정돼 있으면 보고서와 소유자 발송 기록을 같은 트랜잭션에서 저장한다.
차트·이미지 준비 뒤 발송 가능 상태로 전환한다. 준비 도중 재시작하면 저장 5분 뒤 처리할 수 있다.
발송은 같은 보고서 ID를 사용한다. 보고서마다 알림 태그도 달라서 금요일 일일 리포트와 토요일 정리가
함께 생성되어도 서로의 알림을 교체하지 않는다. 기존 리포트와 수동 생성은 이 발송 대기열에 들어가지 않는다.

명시적인 Web Push 429 응답으로 어느 대상도 수락하지 않았으면 30분, 60분 뒤까지 재시도한다.
저장 뒤 20시간이 지나면 새 발송을 시작하지 않는다. 하나 이상의 구독이 수락하면 더 보내지 않으며,
타임아웃·5xx·발송 도중 재시작처럼 수락 여부가 불명확한 경우에는 `unknown`으로 기록한다.
구독이 없거나 모두 만료되면 `no_target`, 소유자 또는 개인정보 보호 정책이 바뀌면 `suppressed`로 끝낸다.
재시도에는 리포트 생성이나 모델 호출이 필요하지 않다.

### 자동 생성과 수신 증거 대조

검증 단위는 **자동 생성 슬롯당 한 건**이다. `daily`의 키 날짜는 미국 거래일이고 due는
한국에서 다음 날이 될 수 있다. 금요일 미국장 마감 뒤 `daily`와 토요일 `weekly` 두 건이 토요일
KST에 생성되어도 슬롯별로 한 건이면 중복이 아니다. 미국장이 열리지 않은 일요일 직후의 월요일
KST 아침에는 일일 슬롯이 없다. 수동 생성은 `slot: null`이며 자동 슬롯의 생성이나 수신에 합산하지 않는다.

승인된 로그에서 `report saved slot=… report_id=…`와 `report push … attempt=… outcome=…`를
리포트 ID로 연결할 수 있다. DB의 `report_deliveries`에는 현재 상태, 시도 횟수와 갱신 시각이 남는다.
`accepted`는 전송 서비스가 하나 이상의 구독을 수락했다는 뜻이다. 단말 수신은 별도 증거로 대조한다.

2026-11-23 운영 화면에서 일일·토요일·일요일 리포트 각 한 건의 생성을 확인했다. 11-25 운영 목록에는
2026-11-20~25 KST에 대응하는 일일 네 슬롯과 주말 두 슬롯의 생성이 기록됐다. 이때 푸시 실패 로그가
없었다는 기록은 사용자 기기의 수신 증거가 아니다. 아래 예시는 이미 승인된 기록을 대조할 로컬 경로와
합성 확인을 제공한다. 운영 수신과 해당 기간의 완전한 자동 생성 확인은 별도다.
[이전 운영 확인](https://github.com/shindonggeun/trading-desk/issues/681#issuecomment-7149462263)

`backend`에서 아래 명령을 실행한다. CLI는 현행 `report_plan.slots`와 재시도 대기 경계로
예상 슬롯을 계산한다. 구조화 증거를 읽고 표준 출력에 JSON을 쓴다.

```bash
python -m desk.report_evidence_audit tests/fixtures/report_evidence_audit.json
python -m pytest -q tests/test_report_evidence_audit.py tests/test_report_plan.py tests/test_reports.py
```

실측에는 저장소 밖에 보관한 승인 UTF-8 JSON을 사용한다. 아래 필드를 모두 넣고 기록이 없는 배열에는
`[]`를 넣는다. 예시는 [합성 입력](../backend/tests/fixtures/report_evidence_audit.json)에 있다.

| 필드 | 의미 |
| --- | --- |
| `schema_version`, `kind`, `evidence`, `recipient_scope` | 버전 1, `synthetic` 또는 `approved`, 증거 보관본과 단일 수신 기기를 가리키는 비식별 키. `approved`는 입력자의 확인 선언이다. |
| `start_date_kst`, `end_date_kst`, `as_of` | 포함할 양끝 KST 예정일과 증거의 관측 마감 시각. 수신은 다음 날에 확인돼도 리포트 ID로 원래 슬롯과 연결한다. |
| `coverage` | `generation`, `receipts`, `attempts` 세 부울 값. 선택 슬롯의 해당 기록이 관측 마감까지 빠짐없이 확보된 경우만 `true`로 둔다. |
| `generation[]` | 저장 기록의 `report_id`, 본문의 `slot`과 `kind`, 저장 시각 `at`. `kind`는 `daily`·`weekly`·`next_week`이며 목록의 `subject.kind: topic`을 사용하지 않는다. |
| `receipts[]` | 지정 기기에서 확인한 `receipt_id`, 연결된 `report_id`, 실제 수신 시각 `at`. 여러 기기의 수신을 한 입력에 합치지 않는다. |
| `attempts[]` | 슬롯이 확인된 스케줄러 시도의 `attempt_id`, `slot`, 시각 `at`과 결과 `outcome`(`made`·`failed`·`busy`·`none`). 슬롯을 특정할 수 없는 로그로 시도를 채우지 않는다. |

날짜는 `YYYY-MM-DD`, 시각은 UTC 오프셋을 포함한 ISO 문자열이다. 입력 시각과 KST 날짜를
구분해 출력한다. 같은 ID와 내용의 증거 반복은 정규화 후 한 건으로 처리하고 진단에 기록한다.
내용이 상충하는 같은 ID, 시각 형식 오류, 관측 마감 이후 자료는 입력 오류다. 알림 본문·계정·토큰은 입력하지 않는다.

- 생성·수신 각각 증거 범위가 완전할 때 한 건이면 `single`이다. 한 건을 확인했지만 범위가
  불완전하면 `observed`로 남긴다. 서로 다른 리포트 ID가 슬롯에 두 건 이상이면 생성 `duplicate`,
  한 리포트의 서로 다른 수신 ID가 두 건 이상이면 그 리포트의 수신 `duplicate`다.
- 생성 기록이 없고 범위가 완전하면 아직 due 전(`not_due`), due 후 20시간 안(`pending`),
  그 이후(`missing`)을 구분한다. 재시도 경계 밖에 저장된 기록에는 `created_after_retry_window`를
  표시한다. 저장 시각만으로 생성 시작 시각을 확정할 수 없다.
- 생성이 확인된 리포트의 수신이 없고 수신 범위가 완전하면 `missing_at_cutoff`다. 범위가
  불완전하면 `unverified`로 둔다. 생성 기록이 없으면 수신을 연결할 리포트가 없다.
- 실패·대기·미생성 시도 후 별도의 후속 시도가 기록되면 `retried`다. 저장이나 실제 수신은
  별도의 증거를 사용한다. 알 수 없는 리포트의 수신, 생성 전 수신, 잘못된 슬롯의 기록은 진단에 남긴다.

## 주제 순환

- 기본 목록: 비트코인 · 엔비디아 · 필라델피아 반도체 · 삼성전자 · SK하이닉스 · KORU · SOXL · GDXU. `DESK_REPORT_TOPICS="기호[:이름],..."` 로 바꾼다.
- 점수(#495 `measure`: 평소 대비 한 주 움직임, 거래량, 전저 · 전고점, 다이버전스, 대세 전환)가 가장 큰 것을 고른다. 최근 7일 안에 쓴 주제는 맨 뒤로 보내고, 그 안에서는 오래된 것부터 고른다.
- 즐겨찾기는 후보가 아니다(docs/security.md).

## 본문

- `daily`
  - ① 코스피 · 나스닥100 선물의 지금 위치. 가장 가까운 저항 · 지지 구역(desk.sr)과 일봉 수렴 패턴(#297 · #664)을 적는다. 주제가 따르는 지수가 앞에 온다.
  - ② 주제 종목의 레벨 · 단계 · 체크리스트(#495 `rules`)
  - ③ 지수와의 연결. 최근 60거래일 동안 하루 등락이 같은 방향이었던 비율과, 지수의 저항 · 지지를 적는다. 삼성전자 · SK하이닉스 · KORU 는 코스피, 나머지는 나스닥100 선물에 잇는다.
- `weekly`: 지수 주간 등락, 순환 종목의 많이 오른 · 내린 쪽, 이번 주 '오늘 방향' 예측 적중(#572 `day_calls`, 이전 종가 기준 7일), 다음 주에 볼 자리
- `next_week`:
  - 다음 주 월~금 일정: 거시 달력(#148, 시장 전체 중요도)의 FOMC · CPI · 고용, 코스피200 옵션 만기(둘째 목요일), 미국 월물 옵션 만기(셋째 금요일). 시각은 KST 로 적는다.
  - 두 지수의 볼 자리
  - 순환 종목 가운데 점수 상위 3개
- 수급 · 섹터 주범은 아직 넣지 않았다.
- 섹션마다 `chart` 에 `symbol` · `timeframe` 이 있다. 멀티 타임프레임 차트(#682)는 이 값으로 캔들을 그린다.
- 본문에 `kind` · `slot` 이 더해졌다. 목록 항목의 `subject.kind` 는 `topic` · `weekly` · `next_week`(옛 리포트는 `index` · `favorite`) 다.

## 모델 (#681)

- 기본은 TradingAgents 의 deep 모델(`TRADINGAGENTS_DEEP_THINK_LLM`)이고, 한 번 시도하며 300초 제한이다.
- `DESK_REPORT_MODEL` 로 모델 ID 를, `DESK_REPORT_REASONING` 으로 추론 강도를 바꾼다(`low` · `medium` · `high` · `xhigh`).
  - 추론 강도는 공급자마다 OpenAI · ChatGPT `reasoning_effort`, Anthropic `effort`, Google `thinking_level` 로 넘긴다.
- 고정한 TradingAgents 의 모델 목록에 있는 ChatGPT 고추론 모델은 `gpt-6-sol` · `gpt-6-astra` 다. 사용자가 말한 "gpt-6.2 sol" 은 목록에 없다. 운영 `.env` 에 넣기 전에 공급자에 그 ID 가 있는지 확인한다.
- 실패 · 시간 초과면 데스크 초안을 그대로 저장한다(`fallback`). 한도 초과(rate limit)는 실행 칸의 쉬기 로직으로 넘긴다.
