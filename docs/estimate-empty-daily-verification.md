# 장외 추정의 빈 일봉 복구 검증 (#391)

금요일 16:15와 토요일 10:00(뉴욕 시각)에 KORU·NVDA의 인증된 `GET /api/estimates`를 합성 원천으로 검사한다. 정상 종가가 없을 때 첫 Yahoo 일봉과 즉시 재시도 응답을 비우고, 다음 원천 호출에는 금요일의 종가를 준다. Binance 계약, 기준 마크, 현재 마크도 합성 응답이다.

```bash
cd backend
python -m pytest -q tests/test_estimate_recovery.py
```

| 검사 시각 | 결과 |
| --- | --- |
| 0초 | 빈 일봉을 두 번 받은 뒤 `unavailable`과 `YahooEmpty`를 반환한다. 가격과 원천은 비어 있다. |
| 15초 | 원천은 복구됐지만 Yahoo를 추가로 읽지 않는다. 직전의 `unavailable`을 반환한다. |
| 30초 | 금요일 폐장과 주말의 두 종목 모두 일봉을 다시 읽고 `estimate`로 전환한다. 합성 가격 KORU 8.80, NVDA 208.28이 개별 계약과 `quote_source: binance-estimate`로 표시된다. |
| 29초에 추가 요청, 30~37초 | 29초에 만든 추정 실패 캐시가 30초 요청에도 남을 수 있다. 현재 구현을 재현한 NVDA 표본은 37초에 복구됐다. Yahoo의 30초 재시도와 추정 실패의 8초 TTL을 각각 적용한 결과다. |

`tests/test_estimate.py`의 기존 검증은 마지막 정상 종가가 있을 때의 대체, 오래된 값의 만료, Yahoo 재시도를 확인한다. 이 검증은 종가 캐시가 비었을 때의 REST 응답과 추정 출처가 복구되는지 확인한다. #999 분리 서버 검증의 SSE 수신 간격과 #1000 브라우저 검증의 스트림 중단 후 REST 복귀는 별도 증거다. [#1000 검증](estimate-stream-browser-verification.md)

운영 인수는 승인된 실제 Yahoo 복구와 같은 시점의 KORU·NVDA 즐겨찾기 추정 표시를 확인해야 한다. 위 시각과 가격은 합성 자료다.
