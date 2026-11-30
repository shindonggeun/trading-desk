# 마지막 차트 봉의 시각 대조 (#653)

`GET /api/candles/live`가 쓰는 `LiveBars.get`의 5분봉 한 개를 기존 `test_live_bars.py`의 합성 시세·종가 fixture로 재현한다. 실제 공급자와 브라우저 연결 없이 테스트가 주입한 시계로 실행한다.

```bash
cd backend
python -m pytest -q -s tests/test_chart_tail_replay.py
python -m pytest -q tests/test_live_bars.py tests/test_futures_evening_bar.py
```

첫 명령은 사례별 JSON 한 줄을 출력한다. `source`는 현재가 원천, `series_source`는 바탕 봉 시계열의 원천이다. `reference_session`과 `reference_trade_price`는 합성 대조 자료에서 온다.

| 필드 | 의미 |
| --- | --- |
| `reference_trade_at` | 대조 자료의 합성 체결 시각. 체결 대조가 없는 사례에서는 비어 있다. |
| `price_at` | 현재가에 붙은 시각. KIS는 수신, 토스는 시세 읽기, 바이낸스 추정은 계산, NQ 야후 가격은 사용한 1분봉의 시작이다. |
| `bar_at` | 차트가 표시하는 마지막 5분봉의 시작이다. |
| `fetched_at` | 백엔드가 마지막 봉 응답에 붙인 시각이다. |
| `observed_at` | 검증이 응답을 봤다고 가정한 시각이다. |

`observed_at - reference_trade_at`이 0~5초이며, 거래 세션과 봉 구간이 맞고 대조 자료의 가격이 응답 가격과 봉 종가에 모두 같을 때 `within_5s`를 기록한다. 다른 시계로 체결 시각을 채우지 않는다. #999의 Redis → SSE 검증은 추정 이벤트 **수신 간격**을 잰다. 여기서는 차트의 **한 응답**을 독립된 합성 체결과 대조한다.

| 합성 사례 | 관측 결과 |
| --- | --- |
| SOXL·KORU·삼성전자 정규장 | 한투·토스 가격으로 같은 5분봉을 갱신한다. 독립 체결부터 4초와 5초에 본 응답은 기준 안, 6초는 기준 밖이다. 응답의 지연 필드는 세 경우 모두 1초다. |
| SOXL 새 5분봉과 정규장 시작 | 같은 세션·새 구간의 체결이면 새 봉에 맞는다. 직전 구간 체결(`previous_bucket`)과 프리 세션 체결(`different_session`)은 관측까지 5초여도 새 봉을 열지 않는다. 현재가를 반환하고 기존 봉을 유지해 `bar_preserved`로 기록한다. |
| NQ Globex 장중·점검 후 재개 | 원래 야후 5분봉을 그대로 두고 지연된 1분봉 종가와 그 봉의 시각을 제공한다. 점검 직전과 재개 직후를 재현한 사례의 지연은 각각 718초, 4,322초였다. |
| 삼성전자 NXT·폐장 | NXT 실제 체결 대역은 `nxt`와 `estimated=false`로 분리된다. 폐장 뒤 추정도 없으면 마지막 가격만 반환하고 봉을 유지한다. |
| 네 종목 폐장 | 합성 바이낸스 추정은 `binance-estimate` 및 `estimated=true`로 기록되고, 새 구간에 추정 봉을 추가한다. |

운영 인수에는 동일 종목·거래소·세션의 승인된 원천 체결 시각과 가격, 차트 관측 시각이 필요하다. NQ 장중은 현재 야후 지연 원천이므로 5초 기준 확인 대상에서 보류한다. 위 롤오버 표본은 봉 구간·세션 전환을 다룬다. 선물 월물 교체 시점과 연속선물 가격 보정은 별도로 맞춰야 한다.
