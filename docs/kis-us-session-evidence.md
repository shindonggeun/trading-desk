# NVDA·SOXL 미국 본장 KIS 수신 증거 대조 (#143)

[2026-11-16 운영 기록](https://github.com/shindonggeun/trading-desk/issues/143#issuecomment-6914354190)은
미국 프리마켓의 시장 단위 수신을 확인했다. #143의 본장 두 종목 확인은 남아 있다.
NAS/NYS/AMS 구독 코드와 RSYM 유무에 따른 파싱, 상태 조회 인증은 기존
`tests/test_kis_stream.py`에서 검증한다.

본장 합성 스트림에서는 NVDA를 `DNASNVDA`, SOXL을 `DAMSSOXL`로 요청한다.
`subscribed`와 `tickers`에는 현재 연결에서 구독 성공 응답 또는 유효 체결을 받은 종목만 집계한다.
RSYM이 있으면 현재 구독 키와 일치해야 한다. RSYM 생략 형식은 구독한 종목 코드로 처리한다.
구독 확인 뒤에도 새 체결이 도착할 때까지 시세는 기존 조회 경로를 사용한다.
연결이 끊기면 확인 상태와 마지막 시세를 비우고, 재구독 후 새 체결부터 KIS 시세를 다시 사용한다.
[KIS WebSocket 응답 예제](https://github.com/koreainvestment/open-trading-api/blob/main/legacy/websocket/python/multi_processing_sample_ws.py)

## 인수할 증거

- 승인된 동일 관측 구간의 뉴욕 거래일과 시작·종료 시각을 기록한다. 앱의 미국 거래일 달력과
  정규 개장·마감 시각을 사용한다. 서머타임·단축장·휴장일에 KST 고정 시간표를 적용하지 않는다.
- 승인된 `/api/live/kis` 요약에서는 연결 여부, 두 종목 중 구독·거절된 종목과
  `last_tick.US`를 확인한다. 이 필드는 미국 틱의 마지막 **서버 수신 시각**이다. 종목별
  확인은 NVDA와 SOXL 각각의 `kis` 시세 및 전진하는 관측 시각으로 한다.
- 종목별 관측 시각은 KIS 시세의 `fetched_at` 또는 시세 SSE의 `observed_at` 중 한 가지
  기준으로 통일해 `observation_basis`에 기록한다. 새 캡처에서 이전 데이터를 반복해 읽은 경우는 관측 갱신에
  포함되지 않는다. KIS의 `fetched_at`은 초 단위 수신 시각이고, SSE의 `observed_at`은
  종목당 초당 한 번의 발행 제한을 적용하기 전에 붙인 밀리초 단위 관측 시각이다. 관측 간격은
  거래·전송·브라우저 새로고침 간격과 구분한다.
- 현재 상태 API·KIS 시세의 위 시각은 거래소 체결 시각을 제공하지 않는다. 원천 체결 시각을
  같은 종목·관측과 연결한 별도 승인 증거가 있으면 `traded_at`에 기록한다. 체결 시각
  증거가 없으면 관측 간격을 계산하되 거래소 시각은 미확인이다.
- 시작부터 종료까지 연속 확인한 종목별 표본만 인수한다. 원하는 최대 관측 간격을
  `max_gap_seconds`에 명시한다. 아래 합성 기준은 1초이며, 실제 인수 시 기준과 표본 범위를
  함께 기록한다. 수신·시세·구독 증거에는 두 대상만 남긴다.

## 오프라인 재현

백엔드 가상환경에서 아래 코드로 `check-us-kis-evidence.py`를 저장한다. 모듈을 가져올 수
있도록 `backend`를 `PYTHONPATH`에 둔다.

- `python -B check-us-kis-evidence.py`는 합성 본장·프리마켓·단축장과 종목별 원천·갱신
  간격·체결 시각을 검사한다.
- `python -B check-us-kis-evidence.py approved-summary.json`은 같은 구조의 승인 요약만
  읽고 판정과 관측 개수·최대 간격을 출력한다. 실제 소켓이나 브로커 호출 없이 수행하며
  인증 정보·원시 프레임·타 종목 목록은 첨부하지 않는다.

```python
import json
import math
import re
import sys
from datetime import date, datetime
from pathlib import Path

from desk import market_calendar

SYMBOLS = ("NVDA", "SOXL")


def stamp(value):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})", value):
        raise ValueError("seconds and UTC offset required")
    return datetime.fromisoformat(value)


def trade_status(samples, observed, start, close):
    incomplete = not samples
    for row, at in zip(samples, observed, strict=True):
        try:
            trade = stamp(row.get("traded_at"))
        except (TypeError, ValueError, OverflowError):
            incomplete = True
            continue
        if not start <= trade <= at < close:
            return "time_mismatch"
    return "missing" if incomplete else "regular"


def compare(data):
    try:
        day = date.fromisoformat(data["trade_date"])
        start, close = market_calendar.session_bounds("us", day)
        first, last = stamp(data["from"]), stamp(data["through"])
        limit = data["max_gap_seconds"]
        if type(limit) not in (int, float) or not math.isfinite(limit) or limit <= 0:
            return {"session": "missing"}
        if not market_calendar.is_open("us", day) or not start <= first < last < close:
            return {"session": "session_mismatch"}
        basis = data["observation_basis"]
        if basis not in ("quote_fetched_at", "sse_observed_at"):
            return {"session": "missing"}
        rows = data["rows"]
        if not isinstance(rows, list):
            return {"session": "missing"}
        if any(row["symbol"] not in SYMBOLS for row in rows):
            return {"session": "symbol_mismatch"}

        result = {"session": "regular", "symbols": {}}
        for symbol in SYMBOLS:
            samples = [row for row in rows if row["symbol"] == symbol]
            if any(row["source"] != "kis" for row in samples):
                result["symbols"][symbol] = {"observation": "source_mismatch"}
                continue
            observed = [stamp(row["observed_at"]) for row in samples]
            if any(not first <= at <= last for at in observed):
                result["symbols"][symbol] = {"observation": "window_mismatch"}
                continue

            unique = sorted(set(observed))
            gaps = [(right - left).total_seconds() for left, right in zip(unique, unique[1:])]
            largest = max(gaps, default=None)
            boundary = max((unique[0] - first).total_seconds(), (last - unique[-1]).total_seconds()) if unique else None
            observation = "missing"
            if largest is not None:
                observation = ("gap_over_limit" if largest > limit else
                               "window_sparse" if boundary > limit else "within_limit")
            result["symbols"][symbol] = {
                "observation": observation, "count": len(unique), "max_gap_seconds": largest,
                "max_boundary_gap_seconds": boundary,
                "trade_time": trade_status(samples, observed, start, close),
            }
        return result
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return {"session": "missing"}


def example():
    return {"trade_date": "2026-11-18", "from": "2026-11-18T15:00:00Z",
            "through": "2026-11-18T15:00:02Z", "max_gap_seconds": 1,
            "observation_basis": "sse_observed_at",
            "rows": [{"symbol": symbol, "source": "kis", "observed_at": f"2026-11-18T15:00:0{n}Z",
                      "traded_at": f"2026-11-18T15:00:0{n}Z" if symbol == "NVDA" else None}
                     for symbol in SYMBOLS for n in (0, 1, 2)]}


if len(sys.argv) > 1:
    try:
        result = compare(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        result = {"session": "missing"}
    print(json.dumps(result))
    observed = result.get("symbols", {})
    both_within_limit = len(observed) == 2 and all(
        row["observation"] == "within_limit" for row in observed.values()
    )
    raise SystemExit(0 if both_within_limit else 1)

data = example()
symbols = compare(data)["symbols"]
assert symbols["NVDA"] == {"observation": "within_limit", "count": 3,
                          "max_gap_seconds": 1.0, "max_boundary_gap_seconds": 0.0, "trade_time": "regular"}
assert symbols["SOXL"]["trade_time"] == "missing"
data["rows"][0]["traded_at"] = "2026-11-18T15:00Z"
assert compare(data)["symbols"]["NVDA"]["observation"] == "within_limit"
assert compare(data)["symbols"]["NVDA"]["trade_time"] == "missing"
data["through"] = "2026-11-18T15:00:10Z"
assert compare(data)["symbols"]["NVDA"]["observation"] == "window_sparse"
data = example()
data["rows"][1]["observed_at"] = data["rows"][0]["observed_at"]
data["rows"][1]["traded_at"] = data["rows"][0]["traded_at"]
assert compare(data)["symbols"]["NVDA"]["observation"] == "gap_over_limit"
data["rows"][3]["source"] = "toss"
assert compare(data)["symbols"]["SOXL"]["observation"] == "source_mismatch"
data = example()
data.update({"from": "2026-11-18T12:00:00Z", "through": "2026-11-18T12:00:02Z"})
assert compare(data)["session"] == "session_mismatch"
data.update({"trade_date": "2026-11-27", "from": "2026-11-27T18:10:00Z",
             "through": "2026-11-27T18:10:02Z"})
assert compare(data)["session"] == "session_mismatch"
print("synthetic cases passed")
```

`within_limit`는 갱신 간격 및 증거 구간 양 끝의 공백이 기준 이내라는 뜻이다. 끝 공백만
기준을 넘으면 `window_sparse`다. 종료 코드 0은 두 종목의 관측 조건이 맞았다는 뜻이다.
`trade_time: missing`은 그 결과와 함께 반환될 수 있다. 관측 기간 전체의 상태, 두 대상의
갱신 및 수신 근거는 승인 자료와 함께 판단한다. 합성 결과나 프리마켓 상태는 #143의 본장
운영 완료로 기록하지 않는다.
