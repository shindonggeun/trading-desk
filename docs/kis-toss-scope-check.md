# 코스피 현물 수급의 동등 범위 대조 (#711)

#810은 FHPTJ04030000의 시장 코드와 백만원 단위 변환을 검증했다. #711에 기록된 과거 코스피
0.43배와 코스닥 0.67배는 KRX 정규 주식과 NXT·ETF/ETN을 포함하는 더 넓은 집계의 비교다.
이 비율로 후보 코드의 적합성을 판단할 수 없다. [기존 시장 범위 기록](lead-lag.md)

`backend`에서 합성 표본으로 실행한다.

```sh
python -m tests.kis_toss_scope_check --input tests/fixtures/kis_toss_scope_check.json
python -m pytest -q tests/test_kis_toss_scope_check.py tests/test_kis_spot_flow.py tests/test_market_flow.py
```

승인 입력에는 양쪽의 코스피 시장, KRX 정규 주식 범위(`exchange_scope: "krx_regular_stock"`),
같은 투자자 범위(`investor_scope`)와 같은 원천 기준 시각(`source_at`, 시간대 포함)을 기록한다.
투자자 이름이 같아도 집계에 들어가는 주체가 다르면 같은 범위로 기록하지 않는다.
비교 시각은 정규장 안의 동일한 시점이어야 한다. 수신 시각이나 값의 변화를 관측한 시각은
원천 시각으로 쓰지 않는다. 기존 Toss 응답의 실제 범위가 더 넓거나 증거가 없으면 제외된다.

- `kis`에는 기존 TR과 실제 후보 요청 코드 쌍(`request`), 백만원 단위(`unit: "million_KRW"`)와
  승인된 고정 응답(`response`)을 넣는다. 거래소 범위와 시장 확인은 코드 문자열만으로 대체할 수 없다.
- `toss`에는 원 단위(`unit: "KRW"`) 정규화 행(`record`)을 넣는다. `date`와 선택한
  투자자의 `investors` 매수·매도·순매수 값이 필요하다. `metric`으로 `buy`, `sell`, `net` 중
  하나를 선택한다. 기존 개인 매수대금 기준을 대조할 때는 `individual`과 `buy`를 쓴다.

한투 값은 기존 어댑터로 원 단위로 변환한다. 두 값의 부호가 같고 0이 아닌 Toss 기준값에 대한
차이가 Toss 절댓값의 10% 이하면 경계값을 포함해 `within_tolerance`다. 반대 부호와 10% 초과는
각각 구분한다. 두 값 모두 0이면 일치가 관측됐지만 후보 코드 판단 근거가 부족하다. 기준값만
0이면 상대 차이를 계산할 수 없다. 원천 누락은 어느 경우에도 0으로 채우지 않는다.

종료 코드는 허용 범위일 때 0, 차이 또는 제외는 1, 파일 구조 오류는 2다. 합성 예제의 후보 코드와
수치는 검증용이다. 승인 실표본이 없어 운영 코드나 ±10% 기준 충족 여부는 미확인이다.
실제 자료는 로컬에만 보관하며 KIS 호출과 기본값 변경은 필요 없다.
