# 비트코인 강제 청산 (#1268)

`GET /api/crypto/liquidations?symbol=BTC&window=4h` — 거래소 **공개 웹소켓**(키 없음)에서 BTC 선물 강제 청산을 모아
최근 1 · 4 · 12 · 24시간 롱 · 숏 합계와 비중을 준다. 전 거래소 합계(코인글래스 등 유료 집계)가 **아니다**.

## 원천

| 거래소 | 연결 · 구독 | 방향 | 단위 | 비고 |
|--------|-------------|------|------|------|
| 바이낸스 USDⓈ-M | `wss://fstream.binance.com/ws/!forceOrder@arr` (구독 메시지 없음) | `o.S` SELL = 롱 청산, BUY = 숏 청산 | `o.z`(없으면 `q`) × `o.ap`(없으면 `p`) = USDT | 심볼당 1초에 마지막 1건만 보냄 → **실제보다 적게 잡힘**. BTCUSDT · BTCUSDC |
| 바이비트 v5 | `wss://stream.bybit.com/v5/public/linear`, `allLiquidation.BTCUSDT` | `S` Buy = 롱 청산 | `v`(BTC) × `p` | 20초마다 `{"op":"ping"}` |
| OKX | `wss://ws.okx.com:8443/ws/v5/public`, `liquidation-orders` / `SWAP` | `posSide` long = 롱 청산(`net` 이면 `side` sell = 롱) | `sz`(계약 수) × 계약 단위: BTC-USDT-SWAP = 0.01 BTC × `bkPx`, BTC-USD-SWAP = 100 USD | 20초마다 `ping` 문자열. 계약 단위는 코드 상수 |
| 하이퍼리퀴드 | — | — | — | **제외**: 키 없이 쓸 수 있는 전체 청산 공개 피드를 확인하지 못함 |

주의: 이 환경에서는 거래소에 실제로 접속하지 못해, 시험 픽스처는 각 거래소 **공식 문서의 메시지 형태**로 손으로 만들었다
(녹화 아님). 배포 뒤 운영에서 실제 프레임과 비교하는 것이 남은 확인이다(이슈 완료 기준의 운영 확인).

## 수집 · 저장

- `collector` 역할의 잡 `btc_liquidations`(`roles.JOBS`) 가 소켓 3개를 유지한다(끊기면 1초부터 2배 백오프, 최대 60초, 지터).
- 메모리에서 분 단위 버킷(거래소 · 롱/숏 · USD · 건수)으로 세다가 10초마다 `crypto_liq_minutes` 에 더한다. 7일 보관.
- 소켓이 붙어 있던 분은 `crypto_liq_alive` 에 남긴다. 구간 안에 없는 분 = **수집이 끊긴 분**(조용한 시장이 아님).
- 한 건이 50억 USD 를 넘으면 잘못된 메시지로 보고 버린다.
- 플러시 때 4개 창 요약을 공유 캐시(`btc-liquidations-v1`, Redis 가 있을 때)에 넣고, api 는 30초 안의 것을 읽거나 DB 로 직접 계산한다. 소켓이 죽어도 응답은 막히지 않는다.

## 응답 계약 (#1269 FE 가 쓴다)

세션 필수. `window` ∈ `1h|4h|12h|24h`(기본 `4h`), `symbol` = `BTC` 만. 그 밖의 값은 422.

```json
{
  "symbol": "BTC", "window": "4h", "as_of": "2026-12-06T12:30:00Z",
  "total_usd": 220000.0, "long_usd": 200000.0, "short_usd": 20000.0,
  "long_pct": 90.9, "short_pct": 9.1,
  "count": 4,
  "by_exchange": [{"exchange": "binance", "name": "바이낸스", "total_usd": 0, "long_usd": 0, "short_usd": 0,
                   "count": 0, "gap_minutes": 0}],
  "sources": [{"exchange": "binance", "name": "바이낸스", "note": "…"}],
  "coverage": {"window_minutes": 240, "gap_minutes": 0,
               "gap_minutes_by_exchange": {"binance": 0, "bybit": 0, "okx": 0}}
}
```

- 금액은 USD(합친 3개 거래소). `long_*` = 롱 포지션이 청산된 금액(가격 하락 때 늘어남).
- 합계가 0 이면 `long_pct` · `short_pct` 는 `null`(0% 가 아님).
- `coverage.gap_minutes` = 거래소별 끊긴 분의 **최댓값**, 거래소별은 `gap_minutes_by_exchange`. 수집을 막 시작했거나 collector 가 꺼져 있으면 창 전체(`window_minutes`)가 끊김으로 나온다.
- `as_of` 는 UTC 분 단위, 아직 열린 현재 분을 포함하는 `window_minutes` 개 분 버킷을 합친다.
- `sources` 는 항상 합친 거래소 3개 전체(응답 값에 쓰인 것과 같다). 한 원천이 죽어도 나머지로 응답한다.

## 화면이 커버리지를 읽는 법 (#1322, `frontend/src/liquidations.ts`)

- 거래소별 끊김은 `coverage.gap_minutes_by_exchange` 를 먼저, 없으면 `by_exchange[].gap_minutes`, 그것도 없으면 `coverage.gap_minutes`(거래소 모름)를 읽는다.
- 출처 **모든** 거래소가 창 전체(`window_minutes`) 끊김이고 합계가 0 이면 금액 · 비중 카드 대신 "집계할 수 없음" 사유를 보인다(청산 0 이 아니다).
  거래소별 값이 없고 최댓값 `gap_minutes` 만 오면, 그 값이 창 전체이고 합계가 0 일 때 보수적으로 집계 불가로 보고 거래소를 나열하지 않는다.
- 일부 거래소만 창 전체 끊김이면 값은 보이고, 경고에 거래소별 분(`바이낸스 240분(구간 전체)`)을, 출처 줄에 그 거래소를 합계에서 빼 "수집 없음"으로 적는다.
  끊김 기록이 창 전체여도 값이 잡힌 거래소(플러시 전에 소켓이 끊긴 경우)는 빠졌다고 하지 않는다.
- 합계가 0 이고 끊긴 분이 조금이라도 있으면 "수집된 시간에는 … 없습니다"로 한정한다(수집기가 막 다시 붙어 창 −1분만 끊긴 경우 등).
