# 코스피200 옵션 수급 HTS 동시각 대조 (#1007)

[#1033](https://github.com/shindonggeun/trading-desk/pull/1033)은 장중·전일 비교 기준을 추가했다.
[#1007의 2026-11-30 10:54 KST 관측](https://github.com/shindonggeun/trading-desk/issues/1007#issuecomment-7266620138)에서는
`kis` 원천의 장중 응답에 두 옵션과 세 투자자 값이 있었다. 그 기록에는 승인된 동시각 HTS 수치
짝이 없어서 HTS와의 수치 일치는 미확인이다.

## 인수할 증거

- 승인된 HTS [0403]의 코스피200 일반 옵션 콜·풋 화면에서 같은 거래일, 주간 정규 세션,
  같은 행 시각의 외국인·개인·기관 순매수 **계약과 금액**을 옮긴다. 한투 시장 코드는
  `K2I/OC01`·`K2I/OP01`이다. 선물·미니·위클리 및 다른 집계 범위는 별도로 분류한다.
  금액 단위, 표시 정밀도와 순매수 부호를 함께 기록한다.
- 같은 조건에서 받은 승인 API 응답은 필요한 필드만 옮긴다. `options.call|put`의
  `foreign|individual|institution`별 `net_contracts`, `net_value_mn`이 기준이다.
  `options.comparison.trade_date`와 `options.as_of`를 사용한다. `options.as_of`는
  KST 조회 완료 시각이며 원천 갱신 시각은 제공되지 않는다. 바깥 `fetched_at`만 보고
  보존된 옵션 값을 새 값으로 판단하지 않는다. 두 시각이 다른 보존 표본이나 오류 응답은 미확인으로 둔다.
- 화면 시각과 API 옵션 표본 시각에 초 단위 증거가 있을 때 동일한 순간을 대조한다.
  분 단위 화면 표시에 초를 덧붙이지 않는다. 두 캡처가 같은 주간 세션인지는 자료를 받은 사람이
  확인해 양쪽 `session`에 `day`를 기록한다. 화면과 API가 가진 서로 다른 시각 기준은
  인계에 표시한다. 같은 조회 시각과 숫자가 일치해도 원천 갱신의 동시성은 입증되지 않는다.
- `net_contracts`와 금액의 부호는 각각 대조한다. 같은 투자자에서 계약과 금액의 부호가
  다를 수 있다. 계약은 순매수 계약 수, API 금액은 백만 원이다. 화면의 표시 단위를
  환산하되 반올림·절삭 전 금액이 확인되지 않으면 미확인으로 남긴다. 숫자 `0`은 값이며
  빈칸·누락·`null`은 결측이다. 앱 화면 표시 검증은 #1008에서 별도로 수행한다.

## 로컬 재현

아래 코드를 독립 Python 파일 `check-option-flow.py`로 저장한다.
`python -B check-option-flow.py`는 합성 값을 검사한다. 인수 자료를 예시 구조로 정리한 뒤에는
`python -B check-option-flow.py approved-summary.json`을 실행한다. 결과에는 상태와 일치한
0 필드 개수만 출력한다. 입력 파일과 원시 화면·응답은 게시하지 않는다.

```python
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

KST = timezone(timedelta(hours=9))
SIDES = ("call", "put")
INVESTORS = ("foreign", "individual", "institution")
WON = {"won": 1, "thousand_won": 1000, "ten_thousand_won": 10000,
       "million_won": 1000000, "hundred_million_won": 100000000}


def instant(text):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})", text):
        raise ValueError("expected an ISO 8601 timestamp with seconds and UTC offset")
    return datetime.fromisoformat(text).astimezone(KST)


def number(value):
    if type(value) not in (int, Decimal) or not Decimal(value).is_finite():
        raise ValueError("missing or invalid numeric field")
    return Decimal(value)


def compare(data):
    try:
        api, hts = data["api"], data["hts"]
        body = api["payload"]
        options = body["options"]
        if (api["http_status"] != 200 or body["source"] != "kis" or body["market_open"] is not True
                or body["options_error"] is not None or hts["amount_exact"] is not True
                or hts["time_precision"] != "second"):
            return "missing", 0
        if hts["market"] != "KOSPI200" or api["session"] != "day" or hts["session"] != "day":
            return "scope_mismatch", 0
        api_at, hts_at = instant(options["as_of"]), instant(hts["row_at"])
        if instant(body["fetched_at"]) != api_at:
            return "missing", 0
        api_date = options["comparison"]["trade_date"]
        if not api_date or not hts["trade_date"]:
            return "missing", 0
        if not (api_date == api_at.date().isoformat() == hts["trade_date"] == hts_at.date().isoformat()):
            return "scope_mismatch", 0
        if api_at != hts_at:
            return "time_mismatch", 0
        scale = Decimal(WON[hts["amount_unit"]])
        fields = []
        for side in SIDES:
            for investor in INVESTORS:
                left, right = options[side][investor], hts[side][investor]
                api_qty, hts_qty = number(left["net_contracts"]), number(right["net_contracts"])
                if any(qty != qty.to_integral_value() for qty in (api_qty, hts_qty)):
                    return "missing", 0
                fields.extend(((api_qty, hts_qty),
                               (number(left["net_value_mn"]) * 1000000,
                                number(right["net_amount"]) * scale)))
        if any(left != right for left, right in fields):
            return "mismatch", 0
        return "match", sum(left == 0 for left, _ in fields)
    except (KeyError, TypeError, ValueError, AttributeError):
        return "missing", 0


def example():
    stamp, day = "2026-11-27T10:20:30+09:00", "2026-11-27"
    options = {"as_of": stamp, "comparison": {"trade_date": day}}
    hts = {"market": "KOSPI200", "session": "day", "trade_date": day, "row_at": stamp,
           "time_precision": "second", "amount_unit": "thousand_won", "amount_exact": True}
    for side, quantities, amounts in (("call", (10, 0, -3), (4, 0, -2)),
                                      ("put", (-7, 3, 0), (2, -1, 0))):
        options[side], hts[side] = {}, {}
        for investor, qty, amount in zip(INVESTORS, quantities, amounts, strict=True):
            options[side][investor] = {"net_contracts": qty, "net_value_mn": amount}
            hts[side][investor] = {"net_contracts": qty, "net_amount": amount * 1000}
    return {"api": {"http_status": 200, "session": "day",
                    "payload": {"source": "kis", "market_open": True,
                                "fetched_at": stamp, "options_error": None, "options": options}},
            "hts": hts}


if len(sys.argv) > 1:
    try:
        packet = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"), parse_float=Decimal)
        status, zeros = compare(packet)
    except (OSError, ValueError):
        status, zeros = "missing", 0
    print(f"{status} zero_fields={zeros}")
    raise SystemExit({"match": 0, "mismatch": 1, "missing": 2,
                      "time_mismatch": 3, "scope_mismatch": 4}[status])

assert compare(example()) == ("match", 4)
packet = example()
packet["hts"]["put"]["foreign"]["net_amount"] *= -1
assert compare(packet) == ("mismatch", 0)
packet = example()
packet["hts"]["call"]["individual"]["net_amount"] = None
assert compare(packet) == ("missing", 0)
packet = example()
packet["hts"]["row_at"] = "2026-11-27T10:20:31+09:00"
assert compare(packet) == ("time_mismatch", 0)
packet["hts"]["row_at"] = "2026-11-27T10:20+09:00"
assert compare(packet) == ("missing", 0)
packet = example()
packet["hts"]["session"] = "night"
assert compare(packet) == ("scope_mismatch", 0)
print("synthetic cases passed")
```

`match`는 합의한 두 표본의 12개 값이 일치한다는 뜻이다. 숫자나 부호가 다르면 `mismatch`,
거래일·시장·세션이 다르면 `scope_mismatch`, 비교 시각이 다르면 `time_mismatch`다.
증거·정밀도 누락은 `missing`으로 남긴다. 운영 완료에는 승인 자료와 위 조건으로 확인한 결과가
필요하다. 합성 성공은 운영 대조나 화면 표시의 완료 근거에 포함하지 않는다.

## 시장 수급 선물 카드 (#1008)

미결제약정의 괄호 값은 원천에서 받은 증감이다. 선물 응답의 확인 시각과 증감의 비교일을 구분한다. 현재 응답에 비교일이 없으면 화면에 **비교일 미제공**을 표시한다. 원천이 보낸 0계약은 표시하고 값이 없으면 **증감 자료 없음**을 표시한다.

외국인 풋 − 콜 방향 요약의 시각은 옵션을 읽은 시각이다. 비교표가 제공되면 그 거래일과 기준 표본 시각도 확인할 수 있다. 선물 확인 시각과 옵션 표본이 다를 때는 각각의 시각과 새 표본 대기 또는 마지막 정상값 상태를 함께 읽는다.
