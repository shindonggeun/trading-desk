# 프로그램매매 전환 알림 수신 증거 대조 (#743)

[#743의 11월 26일 관측](https://github.com/shindonggeun/trading-desk/issues/743#issuecomment-7266618871)은
운영 타임라인의 프로그램 전환 네 건을 확인했다. 실제 텔레그램 수신은 미확인이다.
[기존 전환 규칙과 표본](lead-lag.md#프로그램매매-전환-알림-743) 및 `test_program_flow.py`는
밴드·전환·묶음·저장 중복을 검증한다. 아래 절차는 그 판정에 저장 이벤트와 최초 수신을 연결한다.

## 인수할 증거

1. 같은 KRX 거래일과 시장의 승인된 프로그램 수급 표본, 적용 밴드, 유효 신호를 대조한다.
   필요한 경우 그 시점까지의 동일 세션 표본을 기존 `program_flow.judge(points, band)`로
   재현한다. 차트 화살표가 있어도 발송에 사용한 판정·묶음·횟수 제한을 함께 확인한다.
   `prog_total`과 `prog_nonarb`, `buy_turn`과 `sell_turn`을 각각 보존한다.
2. 저장 타임라인의 `trade_date`, `kind`, `rule`, `market`, `who`, `t`, `value`,
   `pushed`를 승인 요약에 옮긴다. `t`는 전환을 확정한 표본 시각이다. `pushed: true`는
   발송 대상으로 분류됐다는 기록이다. 텔레그램 수신 증거는 별도로 확인한다. 보호 모드는
   현재 승인 수신처가 있어야 한다. 레거시는 해당 채널의 종류·톤 설정을 확인한다.
3. 승인된 수신 증거에서 같은 종류·시장·프로그램 주체·방향·본문의 기준 시각을 함께 대조한다.
   기준 시각 표기가 분 단위라도 같은 분의 후보가 하나로 좁혀질 때만 저장 이벤트의 `t`를
   수신 기록의 연결값으로 적는다. 전체·비차익 묶음은 `prog_total` 한 건으로 연결한다.
   여러 후보가 있거나 종류를 구분할 수 없으면 미확인이다.
   연결한 `t`와 실제 첫 수신 시각 `received_at`을 따로 기록한다. 수신·관측 시각에는
   초와 UTC 오프셋을 적고 분 단위 표시만 있으면 미확인으로 둔다.
4. 수신 확인 구간의 시작 `observed_from`과 종료 `checked_through`, 승인된 판정 마감
   `expected_by`를 적는다. 마감은 이 확인에 쓰는 관측 기준이다. 미수신 판정에는 발송 대상
   확인과 신호부터 마감까지의 수신 확인 기록이 필요하다. 수신 지연은 신호 표본 시각부터의
   경과이며, 저장·전송·수신 중 어디에서 지연됐는지는 이 자료로 분리할 수 없다.

## 오프라인 재현

백엔드 가상환경에서 아래 코드를 `check-program-receipt.py`로 저장한 뒤 실행한다. 합성 실행은
기존 `test_program_flow` 표본을 사용하므로 `backend`를 `PYTHONPATH`에 두고 실행한다.

- `python -B check-program-receipt.py`는 순매수→순매도 전환과 수신 대조를 합성 자료로 재현한다.
- `python -B check-program-receipt.py approved-summary.json`은 같은 구조의 승인 요약을 읽는다.
  상태만 출력하며 원시 메시지·계정·로그는 파일이나 결과에 포함하지 않는다.

```python
import json
import math
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from desk import market_calendar, program_flow

IDENTITY = ("kind", "rule", "market", "who")


def stamp(value):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})", value):
        raise ValueError("seconds and offset required")
    return datetime.fromisoformat(value).astimezone(program_flow.KST)


def compare(data):
    try:
        day = date.fromisoformat(data["trade_date"])
        if not market_calendar.is_open("kr", day):
            return "session_mismatch"
        start, close = market_calendar.session_bounds("kr", day)
        signal, saved, receipt = (data[key] for key in ("signal", "saved", "receipt"))
        key = tuple(signal[field] for field in IDENTITY)
        at = stamp(signal["t"])
        if (key[0] != "program_alert" or key[1] not in ("buy_turn", "sell_turn")
                or key[2] not in program_flow.MARKETS or key[3] not in program_flow.ALERT_WHO.values()):
            return "kind_mismatch"
        if (not start <= at < close
                or not program_flow.FROM <= at.time() < program_flow.UNTIL):
            return "session_mismatch"
        value = signal["value"]
        if (type(value) not in (float, int) or not math.isfinite(value)
                or (value if key[1] == "buy_turn" else -value) <= 0):
            return "missing"
        if saved is None:
            return "missing"
        if saved["trade_date"] != day.isoformat():
            return "session_mismatch"
        if tuple(saved[field] for field in IDENTITY) != key:
            return "kind_mismatch"
        if stamp(saved["t"]) != at:
            return "time_mismatch"
        if type(saved["value"]) not in (float, int) or saved["value"] != value:
            return "value_mismatch"
        if saved["pushed"] is not True or data["telegram_expected"] is not True:
            return "missing"

        opened = stamp(data["observed_from"])
        checked = stamp(data["checked_through"])
        deadline = stamp(data["expected_by"])
        if not opened <= at <= checked or not at < deadline <= close:
            return "missing"
        if receipt is None:
            return "not_received" if data["coverage_complete"] is True and checked >= deadline else "missing"
        if receipt["channel"] != "telegram" or tuple(receipt[field] for field in IDENTITY) != key:
            return "kind_mismatch"
        received = stamp(receipt["received_at"])
        if received.date() != day:
            return "session_mismatch"
        if stamp(receipt["t"]) != at or received < at:
            return "time_mismatch"
        if received > checked or data["coverage_complete"] is not True:
            return "missing"
        return "late" if received > deadline or received >= close else "match"
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return "missing"


def example():
    from tests.test_program_flow import SELL_THEN_BUY, _day

    signal, = program_flow.judge(_day([-value for value in SELL_THEN_BUY]))
    assert signal["rule"] == "sell_turn"
    at = stamp(signal["t"])
    day = at.date().isoformat()
    receipt = {key: signal[key] for key in (*IDENTITY, "t")}
    receipt.update(channel="telegram", received_at=(at + timedelta(seconds=20)).isoformat())
    return {"trade_date": day, "signal": signal,
            "saved": {**signal, "trade_date": day, "pushed": True},
            "receipt": receipt, "telegram_expected": True, "coverage_complete": True,
            "observed_from": at.isoformat(),
            "expected_by": (at + timedelta(minutes=2)).isoformat(),
            "checked_through": (at + timedelta(minutes=5)).isoformat()}


if len(sys.argv) > 1:
    try:
        result = compare(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        result = "missing"
    print(result)
    raise SystemExit(0 if result == "match" else 1)

data = example()
assert compare(data) == "match"
data["receipt"]["kind"] = "flow_shift"
assert compare(data) == "kind_mismatch"
data = example()
data["saved"]["t"] = data["expected_by"]
assert compare(data) == "time_mismatch"
data = example()
data["receipt"]["received_at"] = data["checked_through"]
assert compare(data) == "late"
data["receipt"]["received_at"] = "2026-11-10T09:11+09:00"
assert compare(data) == "missing"
data["receipt"] = None
assert compare(data) == "not_received"
data["coverage_complete"] = False
assert compare(data) == "missing"
print("synthetic cases passed")
```

`match`는 같은 세션에서 연결한 전환이 저장되고 승인 마감 안에 수신됐다는 대조 결과다.
`late`는 해당 날짜의 늦은 수신, `not_received`는 승인된 관측 마감까지 확인되지 않은 수신이다.
`missing`은 누락·불충분으로 남기며, 나머지 불일치는 종류·시각·세션·값별로 판정한다.
합성 성공은 운영 첫 수신의 완료 증거에 포함하지 않는다.
