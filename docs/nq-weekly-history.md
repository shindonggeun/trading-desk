# NQ=F 주봉 과매도 과거 표본 검증 (#914)

2026-11-24에 #675의 기존 Yahoo `NQ=F` 주봉 보관본을 #945 규칙으로 재연산했다.
사용 가능한 798주에서 기본 조건 충족은 0건이었다. 4주·12주 수익률과 최대 추가 하락을
산출할 전환 표본이 없었다. 2026-12-06에 공개 Yahoo 전체 이력(`NQ=F` 2000~, 대리 `^NDX` 1985~)으로
넓혀 전환 3건·7건의 결과를 [아래](#공개-yahoo-전체-이력-재연산-2026-12-06)에 기록했다.

## 원천과 시점

| 원천 | 가져올 수 있는 근거 | 비교 범위 |
| --- | --- | --- |
| Yahoo Finance `NQ=F` | 기존 #675의 로컬 OHLCV 보관본을 사용했다. `auto_adjust=False`로 읽은 값이며 행의 시각은 뉴욕 월요일을 식별한다. | 사용 가능한 범위에서 같은 보관본의 가격끼리 비교한다. 주별 당시 공급·정정 시각, 만기 연결, 롤오버 보정, `Close`의 정산가 여부는 확인되지 않았다. 이번 검증에서 새 자동 수집은 하지 않았다. [#675 자료·해시](references/nq-weekly-support.md#재현) · [Yahoo 이력](https://finance.yahoo.com/quote/NQ%3DF/history/) · [Yahoo 이용약관](https://legal.yahoo.com/us/en/yahoo/terms/otos/index.html) |
| TradingView `NQ1!` | #675의 사용자 제공 캡처를 참고했다. TradingView는 과거 계약 자동 조정 옵션과 일봉 이상에서 정산가·최종 체결가 선택을 제공한다. | 캡처의 설정과 연결 계약이 확인되지 않아 전체 주봉을 같은 시계열로 볼 수 없다. 이번 재연산에서 화면 자료를 수집하지 않았다. [과거 계약 조정](https://www.tradingview.com/support/solutions/43000685266-how-can-i-enable-backadjustment-for-continuous-futures/) · [종가 선택](https://www.tradingview.com/support/solutions/43000685268-can-i-switch-settlement-and-last-prices-as-close-for-futures/) · [TradingView 정책](https://www.tradingview.com/policies/) |
| CME NQ 개별 만기 및 DataMine | 공식 문서로 거래시간, 일일·최종 정산 절차와 롤 일정을 확인했다. CME 연속 가격 상품 설명은 Active·Front 선택, 일별 정산가와 라이선스 경로를 제시한다. | 이번 검증에서 이용 권한이 확인된 만기별 과거 OHLC·롤·공급 시각 사본은 확보하지 못했다. 정산가만으로 주간 최저가를 계산할 수 없다. [정산 절차](https://cmegroupclientsite.atlassian.net/wiki/spaces/EPICSANDBOX/pages/457222172/Nasdaq-100) · [CME 롤 일정](https://www.cmegroup.com/trading/equity-index/rolldates.html) · [연속 가격 데이터](https://www.cmegroup.com/market-data/cme-group-continuous-price-series.html) · [CME 데이터 이용 조건](https://www.cmegroup.com/trading/market-data-explanation-disclaimer.html) |

- 평시 CME Globex 주 마지막 거래 종료는 금요일 17:00 ET다. #945는 그 뒤 일요일
  18:00 ET에 도달하고 다음 뉴욕 월요일 라벨을 포함한 응답을 받을 때까지 확정을 보류한다.
  휴일의 실제 일정과 정정·공급 시각은 본 역사 자료에서 확인되지 않는다. [CME NQ 거래시간](https://www.cmegroup.com/markets/equities/nasdaq/e-mini-nasdaq-100.timeAndSales.html)
- 대표 만기의 일일 정산은 현재 14:59:30~15:00:00 CT를 기준으로 산정하며 거래가 없을 때
  별도 대체 규칙을 적용한다. CME 신고에 따르면 NQ는 2020-10-26 거래일부터 15:15에서
  15:00 CT로 바뀌었다. 분기 만기의 최종 정산은 해당 만기의 특별개장지수(SOQ) 기준이다.
  거래 종료와 두 정산 기준을 Yahoo 주봉의 종가나 수신 시각으로 대입하지 않았다. [정산 절차](https://cmegroupclientsite.atlassian.net/wiki/spaces/EPICSANDBOX/pages/457222172/Nasdaq-100) · [2020 정산 변경 신고](https://www.cftc.gov/filings/orgrules/rule092420cmedcm001.pdf)

## 실제 가격 보관본 재연산

보관본의 800행에서 기준일 이후 진행 주를 빼면 #675에 기록된 799행
(2011-08-01~2026-11-16) 및 정규화 SHA-256과 일치한다. 분석 기준은
2026-11-22 05:45 KST다. 2026-11-16 주는 그 기준에 #945의 다음 일요일 경계를 넘지
않아 분석에서 제외했다. 사용할 수 있는 주는 2011-08-01~2026-11-09의 798개다.
보관본에 주별 당시 수신 기록이 없어 이 결과는 현재 규칙으로 만든 사후 재연산이다.
당시에도 같은 봉·조건을 검증할 수 있었는지는 미확인이다.

설정은 기본값인 Wilder RSI(14) ≤ 30, 볼린저·채널·피보나치 지지 중 최소 1개 충족으로
고정했다. 전체 이력은 오프라인에서 처음부터 워밍업했고, 별도 비교는 앱의 최대 120개
원천 행과 104주 표시 범위를 적용했다. 기본 규칙과 차트 캡처의 Buy 1·Buy 2 설정은
서로 확인할 수 없으므로 캡처의 표시나 확률은 집계하지 않았다.

| 범위 | 사용 주 | 평가 주 | 판정 불가 주 | RSI ≤ 30 | 전체 충족 | 유효 전환 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 전체 보관본 | 798 | 798 | 15 | 3 | 0 | 0 |
| 앱 최대 표시 범위 대조 (2024-11-18~2026-11-09) | 119 | 104 | 0 | 0 | 0 | 0 |

유효 전환은 직전 인접 주의 유효 미충족에서 충족으로 바뀐 주다. 후속 수익률은 해당
전환 주 종가 대비 정확히 N주 후 종가의 변화율이다. 최대 추가 하락은 그 종가 대비
다음 N개 주 최저가로 계산하며 하락이 없으면 0이다. 두 실제 가격 범위 모두 4주·12주
각각 전환 0건, 관측 0건, 후속 미확인 0건이다. 수익률 중앙값과 최대 추가 하락은
미산출이다. 52주 고점 대비 사전 15% 급락과 후속 15% 이상 하락을 관측한 전환 역시
0건이며, 이 건수에서 발생률을 추정할 수 없다. 2011-08-01 이전, 2026-11-09 이후,
정산가 기반 만기별 성과, 롤에 따른 차이와 당시 공개 시점은 이 표에서 미검증이다.

### 보관본 재현

`backend/`에서 아래 Python을 기존에 사용할 수 있는 로컬 JSON 파일 경로를 인자로 주어
실행한다. 거래소·Yahoo에 접속하거나 원본 행을 출력할 필요가 없다. #945의 연구 함수가
입력 날짜 검증, RSI·지지 판정과 결과 집계를 담당한다. 확인되지 않은 `fetched_at`은
채우지 않는다.

```python
import hashlib
import json
import sys
from datetime import date, datetime
from pathlib import Path

from desk import nq_weekly_research as nq
from desk import nq_weekly_signal as signal

cutoff = datetime.fromisoformat("2026-11-22T05:45:00+09:00")
rows = [
    row for row in json.loads(Path(sys.argv[1]).read_bytes())
    if date(2011, 8, 1) <= nq._monday(row["at"]) <= date(2026, 11, 16)
]
canonical = (json.dumps(rows, sort_keys=True, separators=(",", ":")) + "\n").encode()
expected = "ee5da88fa9fe189f476530fb233d8e00d6cb714273b844196565085f795a23aa"
if len(rows) != 799 or hashlib.sha256(canonical).hexdigest() != expected:
    raise ValueError("The input does not match the #675 archived snapshot")

for name, source_rows, weeks in (
    ("full_archive", rows, len(rows) - 1),
    ("app_limit", rows[-signal.FETCH_WEEKS:], signal.MAX_HISTORY_WEEKS),
):
    labels = {nq._monday(row["at"]) for row in source_rows}
    eligible = []
    for bar in nq._closed(source_rows, cutoff):
        monday = date.fromisoformat(bar["at"])
        if monday + nq.WEEK in labels and cutoff >= signal._confirmed_at(monday):
            eligible.append(bar)
    bands, rsis = signal._series(eligible)
    _, study = signal._replay(
        signal._Weekly(None, eligible, None, None), bands, rsis, signal.DEFAULT_SETTINGS, weeks,
    )
    rsi_hits = sum(rsi is not None and rsi <= signal.DEFAULT_SETTINGS["rsi_limit"] for rsi in rsis[-weeks:])
    print(name, json.dumps({"rsi_hits": rsi_hits, **study}))
```

### 승인된 새 보관본 인수

사용 권한이 확인된 Yahoo `NQ=F` 주봉 JSON 배열을 로컬에 준비한다. 각 행에 뉴욕 기준
월요일 `at`과 `open`, `high`, `low`, `close`를 넣고 과거부터 정렬한다. 같은 파일에는
같은 가격·롤오버 산식의 봉을 넣는다. 실제 공급·정정 시각이나 롤오버 설정을 별도로 확인할 수
있으면 인수 기록에 붙인다. 아래 `--as-of`는 주봉 확정과 성과를 자르는 시각이다. 당시 실제
원천 공급 시각은 저장된 별도 근거로 확인한다.

```powershell
cd backend
python -m desk.nq_weekly_history D:/approved/nq-weekly.json --as-of 2026-11-22T05:45:00+09:00
```

기본 #914 규칙을 적용한다. 다른 설정을 대조할 때는 `--settings`로 `enabled`, `rsi_limit`,
`price_conditions`, `min_hits`를 포함한 설정 JSON을 전달한다. 출력에는 입력 SHA-256, 기준
시각과 적용 설정, 구간별 표본 수, 전환 주와 후속 성과가 있으며 원본 봉은 출력하지 않는다.

- 다음 CME 개장 시각과 인접한 다음 주 라벨이 확인된 주만 계산한다. 다음 주 라벨이 있어도
  그 주의 가격은 그 주 자체가 확정될 때까지 쓰지 않는다.
- 파일 내부 공백은 `missing_ranges`로 기록한다. 바로 다음 라벨이 빠진 주도 계산에서
  제외하고 `weeks_without_next_label`로 기록한다. 각 연속 구간에서 지표를 다시 워밍업하므로
  공백을 넘는 상태 전환이나 후속 수익률은 집계하지 않는다. 파일 앞뒤 범위는 미확인이다.
- 4주와 12주를 각각 집계한다. 기간 내 모든 주가 확정된 경우만 종가 수익률과 최대 추가
  하락을 기록한다. 사전 52주 급락과 후속 최대 추가 하락 15% 이상을 각각 세고, 자료가
  부족한 건수도 남긴다. 유효 표본이 없으면 수익률과 하락폭은 `null`이다.

#675 보관본의 고정 해시와 결과는 위 재현 절차를 사용한다. 이 명령은 승인된 별도 파일을
오프라인으로 읽는다. 운영 채널과 설정은 건드리지 않는다.

## 공개 Yahoo 전체 이력 재연산 (2026-12-06)

위 #675 보관본은 2011-08-01부터라 기본 조건 충족이 0건이었다. 같은 #945 규칙을 공개 Yahoo
주봉 전체 이력에 적용해 표본을 늘렸다. 앱의 기존 가격 모듈(`desk.prices.yahoo_candles`,
`auto_adjust=False`)로 받은 값이며 기준 시각은 2026-12-06 12:00 KST다. 입력의 마지막
2026-11-30 주는 확정 경계(일요일 18:00 뉴욕) 전이라 빠졌다. 사후 재연산이며 당시 공급 시각·정정은 확인하지 않았다.
#675 인수 절차의 승인 보관본이 아니라 공개 자료를 새로 받은 참고 재연산이며, 원본 행은 커밋하지 않고 파생 통계만 적는다.
CLI 출력의 `ticker`는 `^NDX`를 넣어도 `NQ=F`로 고정되므로 대리 자료 여부는 이 문서로만 구분한다.

| 자료 | 입력 SHA-256 | 범위 |
| --- | --- | --- |
| `NQ=F` (연속 선물, Yahoo) | `9fd96390f4b7…` | 입력 2000-09-18~2026-11-30 1,368행(확정 ~2026-11-23) |
| `^NDX` (나스닥100 지수, 선물이 아닌 대리 자료) | `a179a12e4a07…` | 입력 1985-09-30~2026-11-30 2,149행(확정 ~2026-11-23) |

`NQ=F`의 6개 주(2001-03-12, 2001-09-17, 2003-09-15, 2005-06-13, 2007-06-11, 2010-03-15)는
분기 만기 주이며 종가가 그 주 저가~고가 밖에 있다. Yahoo가 종가에 최종 정산가(SOQ)를 넣은
것으로 보이나 확인하지 않았다. 그래서 두 방식으로 각각 계산했다.

- **제외**: `--drop-inconsistent`로 6개 주를 결측으로 둔다. 각 공백 뒤 지표를 다시 워밍업하므로
  판정 불가 주가 늘고, 공백을 넘는 전환·후속 성과는 집계하지 않는다.
- **보정**: 저가·고가를 종가까지 넓힌 사본이다. 가격을 고친 것이므로 참고용이다.

### 기본 규칙 (RSI(14) ≤ 30, 볼린저·채널·피보나치 중 1개 이상)

| 자료 | 확정 주 | 판정 불가 주 | 유효 전환 | 4주 수익률 중앙값 (음수/관측) | 12주 수익률 중앙값 (음수/관측) | 최대 추가 하락 | 추가 하락 15% 이상 (4주/12주) | 사전 52주 고점 대비 15% 이상 급락 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `NQ=F` 제외 | 1,355 | 107 | 3 | +11.01% (1/3) | +5.26% (1/3) | 21.01% | 1 / 1 | 2 (미확인 1) |
| `NQ=F` 보정 | 1,367 | 22 | 3 | −6.10% (2/3) | −8.48% (2/3) | 21.01% | 1 / 2 | 3 |
| `^NDX` 대리 | 2,148 | 17 | 7 | +3.18% (2/7) | +15.23% (2/7) | 25.62% | 2 / 3 | 7 |

판정 불가 주는 시작·공백 뒤 워밍업으로 RSI를 계산할 수 없거나 지지 근거를 판정할 수 없던(예: 채널 미발견) 주다. 자료가 없는
2000-09-18 이전(`NQ=F`)과 1985-09-30 이전(`^NDX`), 제외 방식의 6개 결측 주는 미검증이다. 제외 방식에서는
결측 주 바로 앞 6주도 다음 주 라벨이 없어 확정 주에서 빠진다(1,367 − 1,355 = 12주).
모든 전환에서 4주·12주 후속 기간이 끝나 후속 미확인은 0건이다.

| 신호 주 | 자료 | 사전 급락 | 4주 수익률 | 4주 최대 추가 하락 | 12주 수익률 | 12주 최대 추가 하락 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1987-11-23 | `^NDX` | 33.0% | +10.34% | 9.69% | +16.55% | 9.69% |
| 1990-10-08 | `^NDX` | 32.5% | +9.31% | 1.50% | +18.06% | 1.50% |
| 2001-03-05 | `^NDX` | 62.4% | −20.12% | 25.62% | +1.53% | 25.62% |
| 2002-07-08 | `NQ=F` 보정 | 43.8% | −6.10% | 14.30% | −18.00% | 18.80% |
| 2002-07-15 | `^NDX` | 45.4% | +3.18% | 11.29% | −7.74% | 17.62% |
| 2002-07-22 | `NQ=F` 제외 | 미확인 | +11.01% | 6.08% | +5.26% | 12.60% |
| 2002-09-23 | `NQ=F` 보정 | 50.4% | +15.21% | 7.43% | +17.85% | 7.43% |
| 2002-09-30 | `NQ=F` 제외 | 52.8% | +24.45% | 2.74% | +22.13% | 2.74% |
| 2002-09-30 | `^NDX` | 53.0% | +24.98% | 2.47% | +22.38% | 2.47% |
| 2006-07-10 | `^NDX` | 17.0% | +1.68% | 1.05% | +15.23% | 1.05% |
| 2008-11-03 | `NQ=F` 제외·보정 | 40.5% | −8.58% | 21.01% | −8.48% | 21.01% |
| 2008-11-03 | `^NDX` | 40.8% | −7.37% | 19.88% | −7.19% | 19.88% |

- 표본이 3건(`NQ=F`)·7건(`^NDX`)이라 승률·기대수익을 추정할 수 없다. 결과는 방향이 엇갈린다.
  `NQ=F` 보정 방식에서는 3건 중 2건이 4주·12주 모두 손실이었고, 2008-11-03 신호는 이후 12주
  안에 21% 더 내려갔다. 신호 주 종가 매수는 바닥이 아니라 추가 하락을 견뎌야 하는 진입이었다.
- `NQ=F`에서 마지막 기본 조건 전환은 2008-11-03이다. 2009년 이후 약 18년 동안 0건이라
  위 #675 보관본 결과(798주 0건)와 일치한다. 2020-03 주봉 RSI 최저는 33.5였다. 2022-05-16 주는
  RSI 29.0으로 기준 이하였지만 볼린저·피보나치 지지는 미충족이고 채널을 찾지 못해 `unavailable`
  (판정 불가)이었다. 이 주는 위 판정 불가 주 수에 들어 있다.
- 같은 2002년 하락에서도 결측 처리 방식에 따라 첫 신호 주(07-08 vs 07-22)와 결과가 달라진다.
  공백 뒤 워밍업과 만기 주 종가 처리에 결과가 민감하다.
- `^NDX`는 현물 지수라 선물의 롤·베이시스·야간 거래가 없다. 같은 규칙이 선물에서 같은 주에
  나온다는 근거로 쓰지 않는다.

### 민감도: RSI(14) ≤ 35 (다른 조건 동일)

| 자료 | 유효 전환 | 4주 중앙값 (음수/관측) | 12주 중앙값 (음수/관측) | 최대 추가 하락 | 추가 하락 15% 이상 (4주/12주) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `NQ=F` 제외 | 8 | +5.21% (2/8) | +7.12% (2/8) | 18.80% | 0 / 1 |
| `NQ=F` 보정 | 11 | +1.82% (5/11) | +2.17% (5/11) | 24.66% | 2 / 4 |
| `^NDX` 대리 | 19 | +1.68% (8/19) | +2.24% (9/19) | 39.05% | 3 / 6 |

기준을 완화하면 2011-08, 2022년(03-07, 05-02, 06-06) 신호가 생긴다. 결과는 자료별로 다르다. `^NDX`는 12주 손실
비율이 2/7(28.6%)에서 9/19(47.4%)로 오르고 중앙값이 +15.23%에서 +2.24%로 낮아졌으며 최대 추가 하락이 39.05%로 커졌다.
`NQ=F` 보정은 손실 비율이 2/3에서 5/11(45.5%)로 내려갔지만 최대 추가 하락(24.66%)과 12주 15% 이상 사례(2→4건)가 늘었다.
`NQ=F` 제외는 최대 추가 하락이 21.01%에서 18.80%로 줄었다. 이 표는 설정을 정하는 근거가 아니라 표본이 기준값에
얼마나 민감한지 보여 주는 참고다.

### 재현

`backend/`에서 기존 가격 모듈로 받아 같은 CLI로 계산한다. Yahoo 이력은 정정될 수 있으므로
입력 SHA-256이 위 표와 다르면 결과도 달라질 수 있다.

```text
python -c "import json,sys; from desk import prices; json.dump([{k: getattr(b, k) for k in ('at','open','high','low','close')} for b in prices.yahoo_candles(sys.argv[1], '1w', 2500)], open(sys.argv[2], 'w'))" NQ=F nq.json
python -m desk.nq_weekly_history nq.json --as-of 2026-12-06T12:00:00+09:00 --drop-inconsistent
```

보정 방식은 각 행의 `low`를 `min(low, open, close)`, `high`를 `max(high, open, close)`로 바꾼
사본을 같은 명령(옵션 없이)으로 계산했다. RSI 35는 `--settings`에
`{"enabled":false,"rsi_limit":35,"price_conditions":["bollinger","channel","fib"],"min_hits":1}`을 준다.

## 합성 대조와 운영 인계

#945의 61주 fixture는 상태 전환을 검증하기 위해 볼린저 조건만 켰다. 아래 두 기간에서
유효 전환 2건이 모두 관측됐고, 수익률 음수 2건과 사후 추가 하락 15% 이상 1건이
집계됐다. 기간이 아직 끝나지 않은 별도 테스트는 수익률과 최대 추가 하락을 미확인으로
유지한다. [회귀 코드](../backend/tests/test_nq_weekly_signal.py)

| 합성 기간 | 관측 / 전환 | 수익률 중앙값 | 최대 추가 하락 |
| --- | ---: | ---: | ---: |
| 4주 | 2 / 2 | −3.81% | 53.27% |
| 12주 | 2 / 2 | −11.43% | 53.27% |

`backend/`에서 같은 합성 집계를 다시 출력할 수 있다.

```python
import json
from runpy import run_path

from desk import nq_weekly_signal as signal

fixture = run_path("tests/test_nq_weekly_signal.py")
last = fixture["LAST"]
now = fixture["_scheduled_confirmation"](last)
rows = fixture["_rows"]()[:last + 2]
rows[44]["low"] = 50
view = signal.view(fixture["_source"](rows, now), fixture["_rules"](), now, weeks=104)
print(json.dumps(view["study"]["horizons"]))
```

운영 인계 항목은 승인된 텔레그램의 실제 시험 수신과 첫 실신호 발송 확인이다.
이번 검증에는 운영 채널이나 설정 변경이 포함되지 않는다.
