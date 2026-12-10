# 국장 종목 장외 · 주말 추정가 원천 (#1271)

추정 = 앵커(정규장 종가, 있으면 NXT 마지막 체결) × 계약 가격 변화율. 원천은 위에서부터 차례로 쓰고, 읽다 실패하면 다음 원천으로 넘어간다(`desk/estimate.py` `candidates()`).

| 순서 | `method` | 계약 | 대상 | 비고 |
|---|---|---|---|---|
| 1 | `binance_perp_mark` | 바이낸스 `KR_CONTRACTS` 8개 | 삼성전자 · SK하이닉스 · 현대차 · 삼성전기 · 한미반도체 · LG전자 · NAVER · KODEX 200 | 마크가격 1분봉 |
| 2 | `hyperliquid_perp_mark` | 하이퍼리퀴드 HIP-3 `xyz:SMSN` · `xyz:SKHX` · `xyz:HYUNDAI` | 삼성전자 · SK하이닉스 · 현대차 | 표에 있어도 dex 가 상장 중일 때만 쓴다. 봉은 체결가(`candleSnapshot`), 현재가는 `markPx` |
| 3 | `index_beta` | 바이낸스 `KODEX200USDT`, 없으면 `xyz:KR200` | 위 둘 다 없는 `.KS` · `.KQ` 종목 | 변화율 = 베타 × 지수 계약 변화율 |
| – | 없음 | | 베타를 못 구한 종목 | 추정 없음 |

## 하이퍼리퀴드 공개 API (키 없음, `POST https://api.hyperliquid.xyz/info`)

- `{"type":"perpDexs"}` → dex 목록(`xyz` · `flx` · `vntl` · `hyna` · `km` · `cash` · `para` · `io` …).
- `{"type":"metaAndAssetCtxs","dex":"xyz"}` → `universe`(상장 · `isDelisted`)와 계약별 `markPx` · `dayNtlVlm` · `openInterest`.
- `{"type":"candleSnapshot","req":{"coin":"xyz:SMSN","interval":"1m","startTime":ms,"endTime":ms}}` → 봉 `t o h l c v n`(문자열 가격, 최대 5000개). 체결이 없는 분은 직전 가격으로 채워진다.

## 국장 관련 계약 조사 (2026-12-06 조회)

| 계약 | 의미 | 최대 레버리지 | 24h 거래대금 | 미결제약정 |
|---|---|---|---|---|
| `xyz:SMSN` | 삼성전자 | 10x | 약 806만 달러 | 약 18.3만 |
| `xyz:SKHX` | SK하이닉스 | 10x | 약 2,865만 달러 | 약 17.3만 |
| `xyz:HYUNDAI` | 현대차 | 10x | 약 10만 달러(얇음) | 약 3,660 |
| `xyz:KR200` | KOSPI 200 지수 | 20x | 약 32만 달러(얇음) | 약 960 |
| `xyz:EWY` | iShares 한국 ETF | 20x | 약 885만 달러 | 약 9.5만 |
| `xyz:SKHY` | SK하이닉스 관련 별도 계약(의미 미확인, 쓰지 않음) | 10x | | |
| `cash:EWY` · `io:EWY` · `io:SKHX` | 다른 dex 의 같은 이름 | | | 쓰지 않음(xyz 가 가장 깊다) |

- 그 밖의 8개 밖 국장 개별 종목 계약은 조회 시점에 없었다. 새로 상장되면 `desk/hyperliquid.py` 의 `KR_CONTRACTS` 에 KRX 코드로 한 줄 추가한다.
- 24시간 거래라 얇은 시간대의 가격은 튄다(특히 `xyz:HYUNDAI` · `xyz:KR200`). 지수 베타의 지수 원천은 바이낸스 KODEX 200 이 먼저고 `xyz:KR200` 은 다음이다.
- 바이낸스 `exchangeInfo` 재조회는 이 세션의 IP 가 바이낸스 제한 지역이라 못 했다(HTTP 451류). 운영 서버에서 `underlyingType=KR_EQUITY` 를 다시 보고 `KR_CONTRACTS` 를 갱신한다.

## 지수 베타

- 종목과 KODEX 200(`069500.KS`)의 일봉 종가에서 둘 다 거래한 연속 날짜의 일간 수익률을 최근 60개까지 모아 OLS 기울기를 구한다.
- 일봉은 베타 전용으로 야후 6개월치(`BETA_PERIOD`)를 따로 읽어 하루 캐시한다(`yahoo_beta_closes`, #1318). 앵커용 15일 일봉(`yahoo_daily_closes`)은 약 10개 수익률뿐이라 표본 20개를 못 채운다. 아직 거래 중인 오늘 봉은 빼고, 빈 응답은 캐시하지 않고 30초 뒤 다시 묻는다.
- 표본 20개 미만 · 지수가 평평함 · 기울기가 0.1~3.0 밖이면 베타를 쓰지 않는다(잘못된 추정보다 추정 없음).
- 응답에 `beta_samples`(표본 수)와 `beta_window`(`첫날~끝날`)를 담는다. `multiple` 이 베타다.
- 앵커 · NXT 규칙은 다른 원천과 같다. 하루 캐시.

## 응답 계약 (`/api/estimates`, `/api/candles` 추정 구간)

- `method`: `binance_perp_mark` | `hyperliquid_perp_mark` | `index_beta` | `proxy` | `leveraged`.
- `contract`: 바이낸스 심볼(`SAMSUNGUSDT`) 또는 하이퍼리퀴드 `dex:NAME`(`xyz:SMSN`).
- `index_beta`: `basis`=`069500.KS`, `multiple`=베타, `beta_samples` · `beta_window` 추가(다른 방법에서는 `null`).

## 오차 기록 (운영 확인 — 남은 일)

추정가와 다음 거래일 시가의 차이를 표본 종목으로 원천별로 기록해 #1271 에 남긴다.
