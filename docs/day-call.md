# 오늘 장 방향 판정 (day call, #572)

평일마다 오늘 국장(KOSPI)과 미장(S&P 500)의 방향을 5단계 확률로 판정하고, 장이 끝나면 채점한다.
확률은 숫자 모델에서만 나온다. LLM 은 쓰지 않는다.

**두 판정을 나란히 낸다**(사용자 결정, 2026-11-18). 각각 자기 적중 기록 · 기준선 · 표본 수와 함께 보인다.

| key | 이름 | 정답 | 특징 | 검증 90일 결과 |
|---|---|---|---|---|
| `prev_close` | 전일 종가 대비 | 전일 종가 → 종가 | 일봉 + 야간 선물 | US 1차 방향 75%(항상 숏 59%), Brier skill +0.15(2015년부터 학습, #604). 2차는 이미 찍힌 갭 몫이 크다 |
| `open` | 시가 대비 | 시가 → 종가 | 일봉 | 기준선 대비 우위 없음. 롱 · 숏 확률 차 10%p 미만이면 **판단 보류** |

- `prev_close` 는 야간 선물 60분봉이 없을 때(KR 월요일 1차 등) `prev_close_plain`(선물 없는 모델)으로 대신한다.
- 판정 정의는 같은 검증 구간의 변형 비교를 보고 골랐다. 그래서 숫자가 조금 낙관적일 수 있다.
- 야간 선물 모델은 학습이 1.4~1.8년뿐이다. 이 두 가지는 리포트 `notes` 와 stats 응답 `note` 에 늘 싣는다.

- 코드: `backend/desk/day_call.py`(특징 · 추론 · 채점, 순수 파이썬)와 `backend/desk/day_call_train.py`(학습 · 백테스트, numpy, 로컬에서만 돌린다)
- 커밋하는 결과물: `backend/desk/data/day_call/model_<kr|us>.json`(서버가 읽는 모델)과 `report_<kr|us>.json`(검증 숫자)
- API 계약: [#572 이슈 댓글](https://github.com/shindonggeun/trading-desk/issues/572#issuecomment-6966479748)

## 단계

`z = (종가 − 시가) / ATR14`. ATR 은 판정 전날까지의 일봉으로 구한 Wilder 14일 값이다(최근 120봉으로 계산).

| 단계 | key | 조건 |
|---|---|---|
| 강한 롱 | `strong_long` | z > 1 |
| 약한 롱 | `weak_long` | 0.3 < z ≤ 1 |
| 약보합 | `flat` | −0.3 ≤ z ≤ 0.3 |
| 약한 숏 | `weak_short` | −1 ≤ z < −0.3 |
| 강한 숏 | `strong_short` | z < −1 |

- 지수: KR 은 `^KS11`, US 는 `^GSPC` 다(NQ 선물 일봉은 시가가 18:00 ET 라 "개장"이 아니다).
- 리포트에는 경계를 ±0.25 · ±0.75 로 바꾼 결과도 같이 싣는다.

## 회차와 누수 규칙

판정 시각(cutoff)에 **세션이 끝난 봉만** 읽는다(`day_call.cut`). 봉의 종료 시각은 거래소 현지 마감이다.

| 심볼 | 끝나는 시각 |
|---|---|
| ^KS11 | 15:30 KST |
| ^GSPC · ^IXIC | 16:00 ET |
| ^VIX | 16:15 ET |
| ^TNX · DX-Y.NYB | 17:00 ET |
| KRW=X | 런던 자정 봉 + 24시간 |

| 시장 · 회차 | 판정 시각 | 더 읽는 것 |
|---|---|---|
| KR 1차 | 07:30 KST | 코스피 전날까지 · 미국은 전날 밤 세션(05~06 시 KST 마감) · 원/달러는 그 전날 봉 |
| KR 2차 | 09:30 KST | 위 + 오늘 시가 갭 |
| US 1차 | 09:00 ET | S&P 전날까지 · 같은 날 코스피 종가(01:30~02:30 ET 마감) |
| US 2차 | 10:00 ET | 위 + 오늘 시가 갭 |

- "첫 30분 수익률"과 ES 야간 움직임은 야후 분봉이 60일(5 · 15 · 30분봉)과 730일(60분봉, 09:00~10:00 봉이라 09:30 을 넘는다)밖에 없다. 그래서 v1 모델에는 넣지 않는다.
- 과거 기록이 없는 값(KIS 야간선물 · 선물 수급 · VKOSPI · 커뮤니티 · 어닝콜)은 응답의 `context` 에만 싣고 확률에는 넣지 않는다.
- KRX 는 해마다 첫 거래일과 수능일에 10시에 연다. 이 날은 KR 2차 시각(09:30)에 시가가 아직 없으므로 2차를 내지 않는다(`day_call.kr_late_open`, 학습에서도 뺀다). 수능일은 `CSAT_DAYS` 에 해마다 더한다.
- Yahoo 는 진행 중인 세션의 일봉도 준다. 정답은 세션이 끝난 날만 매긴다(`label(now=…)`). 그래서 장중에 백테스트를 돌려도 그날은 들어가지 않는다.

## 특징

| 묶음 | 특징 |
|---|---|
| 공통(대상 지수) | 전일 등락 · 5일 · 20일 흐름(ATR 단위), 20일선 이격, 전일 시가→종가, 5일/20일 실현변동성 비, ATR 수준, VIX 수준 · 변화, 미 10년물 금리 변화, 만기일, 월요일 |
| KR | 전날 밤 S&P500 · 나스닥 등락(각 ATR 단위), 원/달러 변화 |
| US | 같은 날 코스피 등락, 달러인덱스 변화 |
| 2차 | 오늘 시가 갭(ATR 단위) |

선택 묶음(`extras`):

| 묶음 | 특징 | 비고 |
|---|---|---|
| `night` | ES · NQ 선물의 직전 세션 마감 → 판정 시각 변화(60분봉, ATR 단위) | KR 1차는 미장과 밤 선물, US 1차는 프리마켓. 야후 60분봉이 약 2년뿐이다 |
| `flow` | 코스피 외국인 · 기관 전일 · 5일 순매수(20일 평균 크기 대비) | `desk.flow_history` 파일. 수집은 서버에서 한다(`--flow-dir`) |

- `flow` 는 비교 표(`variants`)에서 더해지는 것이 거의 없어, 판정 모델에는 넣지 않았다.
- GDELT 뉴스 톤은 이 PC 에 기록이 거의 없어 넣지 않았다(`report.not_run`).
- 리포트의 `variants` 는 정답(oc · cc) × 묶음 × 경계(±0.3/1 · ±0.25/0.75 · 분포 맞춤)를 같은 검증 구간에서 비교한 표다.

## 모델

- 위치-척도 순서형 로지스틱이다.
  - `μ = β0 + β·x`, `s = exp(γ0 + γ·x)`, `P(z ≤ e) = logistic((e − μ)/s)` 를 고정 경계 ±0.3 · ±1 에서 읽는다.
  - `β` 는 방향(롱 · 숏)을, `γ` 는 크게 움직일지(강한 단계 쪽)를 정한다.
- 학습 구간의 단계 빈도(기후 확률)와 섞는다: `p = (1−λ)·p_model + λ·p_기후`.
- 학습은 표준화한 특징에 L2 를 걸고, 0 에서 시작해 Adam 1500 번(float64)을 돈다. 같은 머신에서 같은 봉이면 같은 계수가 나온다. 다른 머신은 BLAS 때문에 마지막 비트가 다를 수 있어, 버전 해시는 계수를 9자리로 반올림해서 만든다.
- L2 와 λ 는 학습 구간 안의 확장 창 폴드(마지막 3년을 1년씩)에서 Brier 가 가장 낮은 값으로 고른다. 최근 90일(검증)은 고르는 데 한 번도 쓰지 않는다.
- 학습 구간은 2015-01-01(`TRAIN_FROM`, `--from` 으로 바꾼다)부터 검증 전까지다(#604). 야간 선물 특징은 야후 60분봉이 약 2년뿐이라 그 판정(`prev_close`)은 있는 날만으로 학습하고, 특징 없는 판정(`prev_close_plain` · `open`)이 2015년부터를 쓴다.
- 서버는 학습하지 않는다. 커밋된 모델을 순수 파이썬으로 읽는다.
- 커밋하는 모델은 검증 구간 **전**까지로 학습한 것이다. 그래서 검증 90일을 PR-B 에서 정직한 백필로 채울 수 있다.

## 다시 만들기

```bash
cd backend
PYTHONIOENCODING=utf-8 .venv/Scripts/python -m desk.cli day-call backtest --market all --out-dir desk/data/day_call \
  --flow-dir <flow-history 디렉터리>      # 없으면 비교 표에서 flow 변형만 빠진다
```

- 장중에 돌려도 진행 중인 세션은 정답에 들어가지 않는다.
- 다만 야후의 일봉 · 60분봉은 받는 시각마다 끝이 달라져 모델 버전이 바뀐다.
- 그래서 커밋하는 모델은 두 장이 모두 끝난 시각(KST 06:30~08:00 이나 16:00~22:00)에 만드는 것이 깔끔하다.

`report.code` 는 `day_call.py` · `day_call_train.py` · `day_call_krx.py` 의 지문이다. 코드를 바꾸면 다시 만든다.

### 국장 정답은 KRX 일봉 (#604)

- KRX 수집기(#601, `krx_daily` 의 `kospi_dd_trd` · `코스피` 행)가 있으면 **정답만** KRX 공식 시가 · 종가로 읽는다(`desk/day_call_krx.py`, 정답 시리즈 `^KS11@answer`). 거래소 달력상 휴장일의 KRX 행은 제외한다. 정상 거래일의 KRX OHLC가 없거나 유효하지 않으면 기존 Yahoo 일봉을 사용한다.
- **특징은 야후 그대로**다. 1차(07:30)에는 전날 KRX 값이 아직 없어(08:30 반영) 운영 판정은 언제나 야후 봉을 본다. 학습도 같은 입력을 봐야 해서 KRX 봉은 정답에만 쓴다. 야후가 비면 예전처럼 판정하지 않는다(하루 늦은 KRX 봉으로 판정하지 않는다).
- 바꾸면서 KRX 와 야후의 시가 · 종가가 **0.1% 넘게** 다른 날, 한쪽에만 있는 날을 적는다 — 학습은 리포트 `answers`(+ 실행 로그), 운영은 WARNING 로그.
- 학습 PC 에는 `krx_daily` 가 없다. 서버에서 내보내 가져온다:

```bash
ssh -t homelab-backend-server docker exec -it trading-desk-backend-prod python -m desk.cli krx export --out /tmp/krx_kospi.json
# 파일을 PC 로 가져와
PYTHONIOENCODING=utf-8 .venv/Scripts/python -m desk.cli day-call backtest --market all --out-dir desk/data/day_call --krx-file krx_kospi.json
```

  서버에서 바로 돌릴 때는 `--krx-db`. 둘 다 없으면 리포트 `answers.kospi` 가 `yahoo` 다.
- 운영 채점: 장 마감 30분 뒤 채점할 때 채점 시각까지 수집한 KRX 행이 있으면 KRX 로, 없으면 야후로 채점하고 `outcome.answer_source` 에 적는다. 야후로 채점한 국장 판정은 다음 영업일 08:30 뒤 KRX 가 올라오면 다시 채점하고(최근 14일), 둘이 0.1% 넘게 다르거나 적중이 뒤집히면 야후 정답을 `outcome.yahoo_answer` 에 남긴다. 검증 구간 백필(`day-call backfill`)도 KRX 정답으로 채점하고, 그 기간 중 야후로 채점된 국장 판정을 KRX 로 다시 채점한다.
  채점과 재채점은 DB의 수집 시각(`fetched_at`)까지 확인한다. 이 시각은 수집기가 기록한 시각이다. 기존 내보내기 파일에는 원천의 실제 공표 시각이 없다.

#### #604 국장 표본 비교와 KRX 재현

저장소의 이전 리포트는 `0de89bf0^`의 `dc-20260820-619da11b`, 2015년으로 확장한 리포트는 `0de89bf0`의 `dc-20260820-a83a7217`이다. 두 버전 모두 Yahoo로 채점했다. 학습 종료일은 2026-08-20, 검증 시작일은 2026-08-21로 같다. 검증 종료일은 2026-11-17에서 2026-11-20으로 바뀌었다.

| 판정 | 회차 | 학습 표본 전 → 후 | 검증 표본 전 → 후 | 방향 적중 전 → 후 | Brier 전 → 후 | 후: 항상 롱 / 숏 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 전일 종가 대비 · 야간 선물 | 1 | 346 → 344 | 46 → 49 | 54.3% → 57.1% | 0.7006 → 0.7053 | 49.0% / 51.0% |
| 전일 종가 대비 · 야간 선물 | 2 | 425 → 424 | 57 → 59 | 66.7% → 67.8% | 0.6212 → 0.6200 | 45.8% / 54.2% |
| 전일 종가 대비 · 일봉 | 1 | 2,188 → 2,847 | 59 → 62 | 54.2% → 54.8% | 0.7209 → 0.7207 | 46.8% / 53.2% |
| 전일 종가 대비 · 일봉 | 2 | 2,172 → 2,827 | 59 → 61 | 67.8% → 68.9% | 0.6238 → 0.6294 | 45.9% / 54.1% |
| 시가 대비 · 일봉 | 1 | 2,192 → 2,851 | 59 → 62 | 64.4% → 59.7% | 0.6598 → 0.6492 | 37.1% / 62.9% |
| 시가 대비 · 일봉 | 2 | 2,176 → 2,831 | 59 → 61 | 64.4% → 63.9% | 0.6551 → 0.6501 | 36.1% / 63.9% |

일봉 판정의 학습 표본은 회차당 655~659세션 늘었다. 야간 선물 판정은 60분봉이 있는 2024년 10월부터 학습했다. 검증 종료일과 표본이 달라 적중률 차이에는 기간 변화도 포함된다. 원본은 두 커밋의 `backend/desk/data/day_call/report_kr.json`에 있는 `calls.<판정>.rounds.<회차>.train`과 `holdout`이다.

**KRX 결과 대기 중.** 로컬에서 찾은 KRX 코스피 JSON은 수집기 테스트용 응답이다. 실제 비교에는 아래 입력이 필요하다.

- `krx_daily`에서 이미 내보낸 `kospi_dd_trd`의 `코스피` 파일. `api`, `code`, 날짜별 `rows`와 유효한 시·고·저·종가가 필요하다. 최초 학습일 이전 ATR 계산 구간부터 검증 종료일까지 확보한다.
- 같은 기간의 Yahoo 일봉과 야간 선물 60분봉. #777과 같은 기간을 재현할 때는 2026-08-21~2026-11-20의 60분봉도 보관되어 있어야 한다. 일봉만 남은 기간은 야간 선물 판정 표본에서 빠진다.

#### 승인 파일 사전 점검 (#604)

아래 명령은 이미 확보한 두 로컬 파일만 읽는다. 기본 범위는 2014-07-04부터 2026-11-20까지이며,
학습 시작일은 2015-01-01, 홀드아웃은 2026-08-21~2026-11-20이다. Yahoo 파일은 아래 비교 절차의
`yahoo_features.json`과 같은 형식으로, 종목별 `Bar` 배열과 `ES=F@60m`·`NQ=F@60m`를 포함한다.

```sh
python -m desk.day_call_krx_preflight --krx-file krx_kospi.json --yahoo-file yahoo_features.json
python -m pytest -q tests/test_day_call_krx_preflight.py
```

점검은 저장소의 KRX 거래소 달력으로 휴장일과 누락 세션을 구분한다. 공식 KRX 파일의 시작·종료일,
중복 날짜, 잘못된 OHLC와 Yahoo 봉의 중복·누락을 기록한다. `daily.common_holdout`은 양쪽에
일봉이 있는 홀드아웃 세션이다. 공통 일봉의 시가·종가 차이는 기존 허용 기준으로 집계한다.
`eligible`은 기존 회차별 특징·정답 생성 규칙을 양쪽 입력에 각각
적용한 실제 비교 가능 표본이다. `merged`에는 KRX 미확보일의 Yahoo 대체 표본이 포함된다.
`common_official_prices`는 공통 표본 중 해당일의 KRX 가격이 있는 표본이며, 전일 종가 대비에는
직전 KRX 거래일 가격도 필요하다. ATR에는 이전 Yahoo 대체 봉이 들어갈 수 있다. 선물 60분봉의
원시 범위는 해당 회차의 마감 시각과 신선도까지 통과한 표본 범위와 다를 수 있다.

종료 코드 0은 점검 범위에서 일봉 누락이나 입력 오류가 없으며 각 회차의 학습·홀드아웃에
공식 가격 비교 표본이 있고 양쪽 학습 표본이 기존 최소치인 100세션 이상임을 뜻한다.
불완전하면 1과 `findings`를, 읽을 수 없는 파일이나
중복 JSON 날짜 등 구조 오류는 2와 사유를 반환한다. 범위는 `--from`, `--train-from`,
`--holdout-from`, `--holdout-to`로 고정할 수 있다. 이 도구는 모델을 학습하거나 리포트를 갱신하지
않는다. 합성 테스트의 통과 및 점검 결과는 승인 파일의 실제 성과나 표본 확대를 입증하지 않는다.

아래 코드를 로컬 스크립트로 저장해 `backend` 환경에서 실행한다. 인자는 KRX 파일, 로컬 출력 디렉터리, 검증 시작일, 확정 거래일 기준 검증 종료일 순서다. 출력 디렉터리의 `yahoo_features.json`에 Yahoo 일봉과 60분봉을 보관하고, 재실행할 때는 이 파일을 읽는다.

```python
import json
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path

from desk import day_call as call, day_call_krx as krx, day_call_train as train
from desk.broker.base import Bar

export, output, start, end = sys.argv[1:]
split, last = date.fromisoformat(start), date.fromisoformat(end)
output = Path(output)
output.mkdir(parents=True, exist_ok=True)
snapshot = output / "yahoo_features.json"
if snapshot.exists():
    raw = json.loads(snapshot.read_text(encoding="utf-8"))
    yahoo = {symbol: [Bar(**bar) for bar in bars] for symbol, bars in raw.items()}
else:
    yahoo = train.fetch()
    raw = {symbol: [asdict(bar) for bar in bars] for symbol, bars in yahoo.items()}
    snapshot.write_text(json.dumps(raw) + "\n", encoding="utf-8")
target = yahoo[krx.SYMBOL]
yahoo[krx.SYMBOL] = [bar for bar in target if call.session_day(krx.SYMBOL, bar) <= last]
if split > last or not any(call.session_day(krx.SYMBOL, bar) == last for bar in yahoo[krx.SYMBOL]):
    raise ValueError("검증 종료일에 확정된 Yahoo 코스피 봉이 필요합니다")
with_krx = dict(yahoo)
check = krx.apply(with_krx, {day: row for day, row in krx.load_file(export).items() if day <= last})
if not any(split <= day <= last for day in check["days"]):
    raise ValueError("검증 구간에 유효한 KRX 코스피 일봉이 필요합니다")

for name, series, source in (("yahoo", yahoo, None), ("krx", with_krx, check)):
    _, report = train.backtest("kr", series, (last - split).days + 1, compare=False, krx_check=source)
    (output / f"report_kr_{name}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

for name, (kind, extras) in call.CALLS.items():
    for turn in sorted(call.MARKETS["kr"].rounds):
        scored = train.rows("kr", turn, with_krx, kind=kind, extras=extras)
        for phase, sample in (
            ("train", [r for r in scored if train.TRAIN_FROM <= r["day"] < split]),
            ("holdout", [r for r in scored if r["day"] >= split]),
        ):
            official = sum(
                r["day"] in check["days"]
                and (kind != "cc" or call.previous_session("kr", r["day"]) in check["days"])
                for r in sample
            )
            print(name, turn, phase, f"KRX 정답 가격 {official}/{len(sample)}")
```

두 JSON의 회차별 학습·검증 날짜와 표본, 방향 적중률, Brier, Brier skill, 항상 롱·숏 기준선을 함께 적는다. `answers.kospi = krx`인 리포트에도 Yahoo 대체일이 들어갈 수 있다. 회차별 KRX 정답 가격 적용 건수와 가격 차이 일수(`answers.diff_days`)를 함께 보고한다. 전일 종가 대비는 당일 종가와 직전 거래일 종가 모두를 확인한다. ATR에는 과거 Yahoo 대체 봉이 들어갈 수 있다. 검증 세션이 다르면 날짜 범위를 명시하고 동일 세션 성능 비교를 별도로 수행한다.

## 지표

| 지표 | 정의 |
|---|---|
| 방향 적중 | P(롱 두 단계) ≥ P(숏 두 단계) 면 롱. 실제 방향은 시가→종가 부호다(0 은 뺀다). 95% 구간을 같이 적는다. |
| 단계 적중 | 확률이 가장 큰 단계가 실제 단계와 같은 비율 |
| Brier | 5단계 (p − 정답)² 의 합(0~2, 낮을수록 좋다). `brier_skill = 1 − Brier / 기후 Brier` |
| 보정 표 | 5단계 확률을 모두 모아 10% 구간마다 평균 확률과 실제 비율을 비교한다 |
| 기준선 | 항상 롱, 전날 따라가기(전날 시가→종가 부호), 기후 확률(Brier 비교) |

채점은 서비스와 같이 소수 한 자리 % 로 반올림한 확률로 한다. 값이 같으면 롱 쪽으로 친다.

검증 90일은 약 60세션이다(KR 59 · US 63). 방향 적중률의 표준오차는 약 ±6%p 이고, 55% 는 우연과 구분되지 않는다. 기준선은 항상 롱만이 아니라 **항상 숏**과도 같이 본다. 하락장 검증 구간에서는 숏 쪽으로 기운 모델이 항상 롱을 쉽게 이기기 때문이다(`called_long_share`).

## 운영 (`desk/day_calls.py`, Alembic 0019 `day_calls`, 0018 `notify_channels` 다음)

- **판정**: 앱 안 루프가 2분마다 돈다. 각 시장의 개장일에 회차 창 안이면 두 판정을 만든다. 전일 종가 대비 · 시가 대비를 한 번 받은 봉으로 만든다.
- **창**: KR 07:30~08:00 · 09:30~11:00 KST, US 09:00~09:30 · 10:00~10:30 ET.
  - 창이 지나면 만들지 않는다(늦은 판정은 누수다). 놓친 회차는 stats 의 `missed` 다.
  - 재시작해도 같은 회차를 두 번 넣지 않는다(시장 · 세션 · 회차 · 판정 유일).
  - 10시 개장일(첫 거래일 · 수능)에는 KR 2차를 내지 않는다.
- **채점**: 마감 30분 뒤부터 30분마다 다시 시도한다.
  - KR 은 15:30, 수능일은 16:30 이다. US 는 조기 폐장일에도 16:00 이다(야후 일봉을 같은 시각으로 읽는다).
  - 마감 2일 뒤에도 야후에 답이 없으면 `outcome: {"unscorable": true}` 로 닫는다. 그 판정은 모든 숫자에서 빠진다.
  - 판단 보류는 그 판정의 방향 적중이 없다(`hit_direction` null). 단계와 Brier 는 센다.
  - 시가 대비 판정의 `direction_hit_rate` 는 보류 날까지 포함한다. 확률이 기운 쪽으로 채점하며, 백테스트와 같은 정의다(`outcome.raw_hit_direction`). 보류가 아닌 날만 센 값은 `called` 다.
- **한 종목 실패**: 그 종목이 필요한 판정만 빠진다(야간 선물이 없으면 선물 없는 모델로 대신한다).
- **알림**: 시장마다 그날 1차 전일 종가 대비 판정 때 푸시를 보낸다(kind `day_call`, `/#/day-call`). 사용자 알림 설정에서 끈다.
- **기록**: 판정 옆 `record` 는 그 회차의 최근 90일 저장 판정으로 정한다.
  1. 실시간 판정이 30개 이상이면 실시간만(`basis: live`)
  2. 아니면 백필 판정(`basis: backtest`)
  3. 둘 다 없으면 검증 리포트
- **#571 아침 시황**: `today_call()` 이 시장마다 가장 최근 전일 종가 대비 판정의 한 줄을 준다.
  - 07:00 브리핑은 KR 1차(07:30)보다 먼저다. 그래서 그 시각에는 `kr` 이 null 이고, 줄은 "간밤 미장 판정은 …, 오늘 국장 판정은 07:30 에 나온다." 가 된다.
  - 어제 국장 판정을 오늘 것처럼 쓰지 않는다.
- **스크립트 실행(`DESK_FAKE_RUNS`)**: 아무것도 받지 않고 루프도 돌지 않는다. 저장된 판정만 보인다.

**배포 뒤 한 번**: 검증 구간(모델 학습 뒤 세션)을 판정 시각 기준으로 다시 만들어 넣고 채점한다(`source=backfill`).

```bash
ssh -t homelab-backend-server docker exec -it trading-desk-backend-prod python -m desk.cli day-call backfill --days 90
```

모델을 다시 만들면(`day-call backtest`) 새 학습 뒤 세션만 백필 대상이다. 백필은 학습한 세션은 넣지 않는다.

## 장중 회차 (#619)

장이 진행되는 동안 정해진 시각마다 "**지금부터 마감까지**" 방향을 다시 낸다. key 는 `to_close`, 회차 번호는 1차 · 2차 뒤로 이어 3차부터다.

- 코드: `backend/desk/day_rounds.py`(회차 시각 · 특징 · 정답 · 추론, 순수 파이썬), `backend/desk/day_rounds_train.py`(학습 · 백테스트, numpy, 로컬에서만)
- 커밋하는 결과물: `desk/data/day_call/rounds_<kr|us>.json`(모델) · `rounds_report_<kr|us>.json`(검증 숫자)

### 회차 시각

| 시장 | 회차 | 시각 |
|---|---|---|
| KR | 3차 ~ 8차 | 10:00 · 11:00 · 12:00 · 13:00 · 14:00 · 15:00 KST |
| US | 3차 ~ 8차 | 10:30 · 11:30 · 12:30 · 13:30 · 14:30 · 15:30 ET |

- 시각은 야후 지수 60분봉이 끝나는 시각이다. 그래서 지난 세션을 실시간과 똑같이 재현할 수 있다.
  - KRX 봉은 09:00 에 시작하고 마지막 봉은 15:00 에 끝난다. 15:00~15:30 봉은 야후에 없다.
  - NYSE 봉은 09:30 에 시작해 매시 30분에 끝난다.
  - 이슈 초안의 10:30 · 11:30(KR), 10:00 · 11:00 · 14:00 · 15:00(ET) 같은 시각은 그 시각 가격이 봉에 없어 과거 재현이 실시간과 어긋난다. 그래서 봉 끝으로 옮겼다.
- 미장 회차는 뉴욕 시각으로 고정이다. 서머타임이면 한국 시각으로 23:30 ~ 04:30, 아니면 00:30 ~ 05:30 이다(`zoneinfo`).
- 마감 시각 이후의 회차는 내지 않는다. 미국 반일장(13:00 마감)은 10:30 · 11:30 · 12:30 세 회차뿐이다.
- KRX 가 10:00 에 여는 날(해 첫 거래일 · 수능일)은 장중 회차를 내지 않는다. 아침 특징이 09:30 의 시가를 읽는데 그날은 시가가 없고, 학습에서도 그날들은 빠졌다.
- 야후의 KRX 봉은 약 20분, CME 선물은 약 10분 늦게 들어온다(`live_bars.YAHOO_LAG`). 그래서 KR 실시간 회차는 회차 시각 **25분 뒤**에 판정한다(`day_rounds.READY`). 그 전에 읽으면 덜 찬 봉을 끝난 봉으로 읽는다. 판정 기준 시각(`cutoff_at`)은 회차 시각 그대로이고, US 는 1분 뒤에 판정한다.
- 실시간 판정은 그때부터 40분 안에만 낸다(`day_calls.ROUND_WINDOW`). 놓친 회차는 `missed` 로 센다. 장중 회차는 첫 실시간 회차 뒤부터 센다.
- 개장 봉(KR 09:00 · US 09:30)이 야후에 없으면 그 회차는 내지 않는다(시가 기준 특징을 못 만든다).

### 정답과 단계

`z = (종가 − 기준가) / (ATR14 × √남은 비율)`

- 기준가(`anchor`)는 회차 시각까지 끝난 마지막 60분봉 종가다. 판정 행의 `features.anchor` 에 남겨 채점이 그대로 읽는다.
- 남은 비율은 정규장 가운데 아직 남은 시간의 몫이다(15:00 KST 면 30/390).
- 경계는 1차 · 2차와 같은 ±0.3 · ±1 이다. 다만 ATR 을 남은 시간에 맞춰 줄인다. 고정 ATR 이면 마감 가까운 회차는 거의 다 '약보합' 이 되어 쉬워 보인다.
- 기존 전일 종가 대비 · 시가 대비 정답과 채점은 그대로 둔다. 회차 판정은 따로 채점한다.

### 특징

| 묶음 | 특징 |
|---|---|
| 아침에 알던 것 | 1차 · 2차 모델의 일봉 특징 가운데 전일 등락 · 5일 흐름 · 20일선 이격 · 변동성 비 · ATR 수준 · VIX 수준과 변화 · 오늘 시가 갭 · 만기일 |
| 장중 진행 | 시가 이후 흐름 · 최근 1시간 · 오늘 고저 폭(모두 ATR 단위), 오늘 범위 안 위치, 남은 시간 |
| 갭 메움(#577) | 시가 갭이 아직 안 메워졌으면 그 방향(+1 · −1), 메웠거나 갭이 없으면 0 |
| 나스닥 선물(#568, KR만) | NQ 60분봉의 KRX 개장 → 회차 시각 변화(ATR 단위) |

- 회차 시각 뒤에 끝나는 봉은 읽지 않는다. 진행 중인 봉도 읽지 않는다.
- 장중 외국인 · 기관 현물/선물 누적 수급(#579)은 서버에만 기록이 있다. 이 PC 에서 학습할 과거가 없어 확률에 넣지 않았다.

### 모델 · 채점 · 알림

- 시장마다 모델 하나로 모든 회차를 낸다. 남은 시간이 특징이고, 회차 하나만으로는 표본(약 2년)이 적다.
- 학습 · 정규화 · λ 선택은 1차 · 2차와 같은 순서형 로지스틱이다(`day_call_train`).
- 기준선: 항상 롱 · 항상 숏, **지금 추세 따라가기**(`follow_trend`: 시가 → 회차 시각 움직임의 부호).
- 한 세션의 회차들은 서로 독립이 아니다. 묶음 적중률의 95% 구간은 실제보다 좁다. 회차별 표를 본다.
- 알림(kind `day_call`)은 회차 판정이 같은 세션 직전 회차보다 **단계 두 칸 이상** 바뀔 때만 보낸다. 그날 첫 장중 회차는 보내지 않는다(아침 1차 알림이 이미 갔다). 판단 보류이거나 모델이 우위 없음이면 보내지 않는다.

### API

`GET /api/day-call?market=` 에 필드를 더했다. 기존 필드는 그대로다.

- `calls.to_close`: 가장 최근 회차(적중 기록 `record` 포함)
- `rounds.to_close[]`: 그 세션의 회차들. 각 항목은 `round` · `round_label`("3차 10:00") · `cutoff_at` · `stage` · `probs` · `anchor` · `outcome`(마감 뒤)
- `schedule.to_close[]`: 그 세션의 회차 계획 `{round, round_label, at(ISO, 현지 오프셋), called}`. 아직 안 나온 회차 자리를 그릴 때 쓴다.

`GET /api/day-call/stats` 의 `calls.to_close.by_round["3".."8"]` 가 회차별 적중률이고, `rounds_backtest` 가 회차 모델 버전 · 검증 시작일 · stale 이다.
`GET /api/day-call/history` 는 기본으로 1차 · 2차만 준다. 장중 회차는 `?call=to_close` 로 따로 받는다(하루 최대 6개라 기본 응답을 키우지 않는다).

`GET /api/day-call/board?sectors=kr|us`(#705): 대시보드 '오늘 방향' 카드의 세 요청을 한 번에 준다.
- `calls.kr` · `calls.us` 는 `/api/day-call?market=` 와 같다.
- `sectors` 는 `/api/day-call/sectors` 와 같지만 캐시에서만 준다. 아직 없으면 바로 `loading` 이다. 계산은 시작되고, 카드는 섹터 경로로 다시 물어 그 계산을 기다린다. 판정 글(대시보드에서 가장 큰 글)이 식은 섹터 봉을 기다리지 않게 하려는 것이다.
- 실패한 부분은 `{error, detail}` 이고 나머지는 그대로 온다. 세션이 필요하다.
- 묶음 경로가 없는 서버(배포 사이)면 카드는 예전처럼 시장마다 읽는다.

### 검증 결과(2026-11-20, 최근 90일 홀드아웃)

**우위 없음.** 두 시장 모두 `verdict: no_edge` 다. 그래서 회차 항목은 `reference_only`("참고용 · 통계적 우위 없음")로 나가고, 단계 급변 알림도 보내지 않는다.

| 시장 | 학습 | 검증 | 방향 적중 | 항상 롱 | 추세 따라 | Brier skill |
|---|---|---|---|---|---|---|
| KR | 2024-07-03 ~ 2026-08-21, 496세션 | 57세션 × 6회차 = 342 | 53.2% | 46.2% | 57.3% | +0.015 |
| US | 2023-12-26 ~ 2026-08-21, 666세션 | 63세션 × 6회차 = 378 | 48.7% | 48.1% | 40.5% | −0.006 |

- 모델은 가장 강한 정규화와 큰 기후 혼합(λ 0.5 · 0.35)을 골랐다. 사실상 기후 확률이라 늘 '약보합' 이 가장 크다. 롱 · 숏 차가 10%p 를 넘는 판정은 KR 4.7% · US 1.3% 뿐이라, 거의 다 '판단 보류' 다.
- 회차별 기후 단계 적중(= 약보합 비율)은 KR 51~63%, US 48~70% 로 마감에 가까울수록 커지지 않는다. 남은 시간 ATR 경계가 "마감 가까우면 쉬워 보이는" 착시를 막는다.
- US 후반 회차(14:30 · 15:30)는 추세 따라가기가 27~29% 로, 반대로 가면 70% 를 넘었다. 다만 회차마다 63개뿐이고 회차들이 서로 독립이 아니며, 홀드아웃을 보고 고른 규칙이 된다. 그래서 모델에 넣지 않았다. 표본이 쌓이면 다시 본다.
- KR 학습이 2024-07 부터인 것은 나스닥 선물 60분봉(야후 약 2년)이 거기까지라서다.

### 다시 만들기

```bash
cd backend
PYTHONIOENCODING=utf-8 .venv/Scripts/python -m desk.cli day-call rounds --market all --out-dir desk/data/day_call
.venv/Scripts/python -m desk.cli day-call backfill --days 90      # 검증 구간을 DB 에 회차별로(1차 · 2차와 함께)
```

- 두 장이 모두 끝난 시각(KST 06:30~08:00 이나 16:00~22:00)에 만드는 것이 깔끔하다.
- `report.code` 는 `day_rounds.py` · `day_rounds_train.py` 의 지문이다.
