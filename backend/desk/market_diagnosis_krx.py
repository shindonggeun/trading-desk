"""KRX 정보데이터시스템 응답 녹화 → 시장 진단 사전 점검 입력 (#1034).

키나 로그인 없이 계약만 고정한다. 이 모듈은 KRX 에 요청하지 않는다. 담당자가 승인된 계정으로 받아
저장한 응답(``{"request": {...}, "output": [...]}`` 한 줄에 하나)을 ``market_diagnosis_preflight`` 가 읽는
정규화 JSONL(구성 · 조정 일봉 · 공식 지수 PBR)로 바꾼다. 요청 파라미터로 코스피 지수 · 수정주가 여부를
확인하므로 다른 지수 · ETF · 단순 종가 응답은 섞일 수 없다. 공식 값이 없는 날은 ``null`` 로 남긴다.
"""
from __future__ import annotations

import argparse
import json
import math
import re
from collections.abc import Iterable, Iterator
from datetime import date, datetime, timedelta
from pathlib import Path

from . import krx
from .market_diagnosis import InvalidExport, _decode_export_line, _monday, _sessions
from .market_diagnosis_preflight import _previous_window

CAPTURE_BYTES = 64 * 1024 * 1024
# 지수 PER/PBR/배당수익률 [11007] 개별지수: indTpCd 1(KOSPI 계열) · indTpCd2 001(코스피)
PBR_BLD = "dbms/MDC/STAT/standard/MDCSTAT00702"
# 지수구성종목 [11006]: indIdx 1 · indIdx2 001 의 trdDd 하루 구성
MEMBERS_BLD = "dbms/MDC/STAT/standard/MDCSTAT00601"
# 개별종목 시세 추이 [12003]: adjStkPrc 2 = 수정주가
BARS_BLD = "dbms/MDC/STAT/standard/MDCSTAT01701"
KOSPI = {"pbr": {"indTpCd": "1", "indTpCd2": "001"}, "members": {"indIdx": "1", "indIdx2": "001"}}
ADJUSTED = "2"
SOURCES = {
    "pbr": "KRX 정보데이터시스템 [11007] 지수 PER/PBR/배당수익률 · 코스피(1001)",
    "members": "KRX 정보데이터시스템 [11006] 지수구성종목 · 코스피(1001)",
    "bars": "KRX 정보데이터시스템 [12003] 개별종목 시세 추이 · 수정주가",
}
_SHORT_CODE = re.compile(r"[0-9A-Z]{6}")
_ISIN = re.compile(r"KR7[0-9A-Z]{6}[0-9A-Z]{2}[0-9]")


def isin_valid(isin: str) -> bool:
    """ISO 6166 check digit (letters as 10-35, Luhn over the digit string)."""
    if not _ISIN.fullmatch(isin):
        return False
    digits = "".join(str(int(ch, 36)) for ch in isin[:-1])
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch) * (2 if i % 2 == 0 else 1)
        total += n // 10 + n % 10
    return (10 - total % 10) % 10 == int(isin[-1])


def _day(text: object, field: str) -> date:
    for fmt in ("%Y/%m/%d", "%Y%m%d"):
        try:
            return datetime.strptime(str(text), fmt).date()
        except ValueError:
            continue
    raise InvalidExport(f"invalid_{field}")


def _captures(path: Path) -> Iterator[tuple[int, dict, list[dict]]]:
    try:
        with path.open("rb") as stream:
            raw = stream.read(CAPTURE_BYTES + 1)
    except OSError:
        raise InvalidExport("capture_unavailable") from None
    if len(raw) > CAPTURE_BYTES:
        raise InvalidExport("capture_too_large")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise InvalidExport("capture_not_utf8") from None
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            payload = _decode_export_line(line)
        except InvalidExport as exc:
            raise InvalidExport(f"capture:{number}: {exc}") from None
        except (ValueError, RecursionError):
            raise InvalidExport(f"capture:{number}: invalid_json") from None
        request, output = payload.get("request"), payload.get("output")
        if not isinstance(request, dict) or not isinstance(output, list) or not all(
            isinstance(row, dict) for row in output
        ):
            raise InvalidExport(f"capture:{number}: expected_request_and_output")
        yield number, request, output


def _expect(request: dict, bld: str, params: dict[str, str]) -> None:
    if request.get("bld") != bld:
        raise InvalidExport("unexpected_service")
    for key, value in params.items():
        if str(request.get(key, "")) != value:
            raise InvalidExport(f"unexpected_{key}")


def _number(value: object) -> float | None:
    """KRX 는 숫자를 문자열로 준다("1,234.56", "-"). 다른 타입(불리언 등)과 무한대는 결측이다."""
    if not isinstance(value, str):
        return None
    number = krx.num(value)
    return number if number is not None and math.isfinite(number) else None


def _put(target: dict, day: date, key: str | None, value: object) -> None:
    """One observation per date (and security); an identical repeat from overlapping requests is fine."""
    slot = target.setdefault(day, {}) if key is not None else target
    name = key if key is not None else day
    if name in slot and slot[name] != value:
        raise InvalidExport("conflicting_duplicate_observation")
    slot[name] = value


def read_pbr(path: Path) -> dict[date, float | None]:
    values: dict[date, float | None] = {}
    for number, request, output in _captures(path):
        try:
            _expect(request, PBR_BLD, KOSPI["pbr"])
            first, last = _day(request.get("strtDd"), "strtDd"), _day(request.get("endDd"), "endDd")
            for row in output:
                day = _day(row.get("TRD_DD"), "TRD_DD")
                if not first <= day <= last:
                    raise InvalidExport("row_outside_requested_period")
                value = _number(row.get("WT_STKPRC_NETASST_RTO"))
                _put(values, day, None, value if value is not None and value > 0 else None)
        except InvalidExport as exc:
            raise InvalidExport(f"pbr:{number}: {exc}") from None
    return values


def read_members(path: Path) -> dict[date, list[str] | None]:
    members: dict[date, list[str] | None] = {}
    for number, request, output in _captures(path):
        try:
            _expect(request, MEMBERS_BLD, KOSPI["members"])
            day = _day(request.get("trdDd"), "trdDd")
            codes = [str(row.get("ISU_SRT_CD", "")) for row in output]
            if any(not _SHORT_CODE.fullmatch(code) for code in codes):
                raise InvalidExport("invalid_security_id")
            if len(set(codes)) != len(codes):
                raise InvalidExport("duplicate_member_id")
            # 코스피 구성이 빈 응답은 공식 구성 0 이 아니라 받지 못한 날이다.
            _put(members, day, None, sorted(codes) if codes else None)
        except InvalidExport as exc:
            raise InvalidExport(f"members:{number}: {exc}") from None
    return members


def read_bars(path: Path) -> dict[date, dict[str, list[float] | None]]:
    bars: dict[date, dict[str, list[float] | None]] = {}
    seen: set[str] = set()
    for number, request, output in _captures(path):
        try:
            _expect(request, BARS_BLD, {"adjStkPrc": ADJUSTED})
            isin = str(request.get("isuCd", ""))
            if not isin_valid(isin):
                raise InvalidExport("invalid_isin")
            code = isin[3:9]  # 보통주의 ISU_SRT_CD(우선주 등은 단축코드가 달라 가격 없는 구성으로 드러난다)
            first, last = _day(request.get("strtDd"), "strtDd"), _day(request.get("endDd"), "endDd")
            # 수정주가는 받은 시점의 기준으로 다시 계산된다. 나눠 받은 조각이 같은 기준인지 확인하려고
            # 같은 종목의 다음 조각은 이미 받은 유효 일봉과 하루 이상 겹쳐야 한다(값이 다르면 아래에서 거절).
            overlap = code not in seen or not output
            for row in output:
                day = _day(row.get("TRD_DD"), "TRD_DD")
                if not first <= day <= last:
                    raise InvalidExport("row_outside_requested_period")
                high, low = _number(row.get("TDD_HGPRC")), _number(row.get("TDD_LWPRC"))
                valid = high is not None and low is not None and 0 < low <= high
                if valid and code in seen and bars.get(day, {}).get(code) is not None:
                    overlap = True
                _put(bars, day, code, [high, low] if valid else None)
            if not overlap:
                raise InvalidExport("adjusted_pieces_do_not_overlap")
            seen.add(code)
        except InvalidExport as exc:
            raise InvalidExport(f"bars:{number}: {exc}") from None
    return bars


def feed_lines(name: str, observations: dict, start: date, as_of: date, baseline_start: date) -> list[str]:
    """Normalized preflight JSONL: header plus one row per KRX session in [first, as_of] that has data."""
    first = _previous_window("kr", start) if name == "bars" else start
    sessions = _sessions("kr", first, _monday(as_of) + timedelta(days=6))
    open_days = set(sessions)
    stray = sorted(day for day in observations if first <= day <= as_of and day not in open_days)
    if stray:
        raise InvalidExport(f"{name}: date_outside_krx_calendar:{stray[0].isoformat()}")
    source_key = "pbr_source" if name == "pbr" else "breadth_source"
    header = {"version": 1, "index": "kospi", "as_of": as_of.isoformat(), "baseline_start": baseline_start.isoformat(),
              "sessions": [day.isoformat() for day in sessions], source_key: SOURCES[name]}
    lines = [json.dumps(header, ensure_ascii=False)]
    for day in sessions:
        if day > as_of or day not in observations:
            continue
        lines.append(json.dumps({"date": day.isoformat(), name: observations[day]}, ensure_ascii=False))
    return lines


READERS = {"pbr": read_pbr, "members": read_members, "bars": read_bars}


def convert(name: str, capture: Path, start: date, as_of: date, baseline_start: date | None = None) -> list[str]:
    baseline_start = baseline_start or start
    if not start <= baseline_start <= as_of:
        raise InvalidExport("invalid_window")
    return feed_lines(name, READERS[name](capture), start, as_of, baseline_start)


def _write(lines: Iterable[str], out: Path) -> None:
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("feed", choices=tuple(READERS))
    parser.add_argument("--capture", type=Path, required=True, help="KRX 응답 녹화 JSONL")
    parser.add_argument("--from", dest="start", type=date.fromisoformat, required=True)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--baseline-start", type=date.fromisoformat)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.out.resolve() == args.capture.resolve():
            raise InvalidExport("output_overlaps_capture")
        lines = convert(args.feed, args.capture, args.start, args.as_of, args.baseline_start)
        _write(lines, args.out)
    except InvalidExport as exc:
        print(json.dumps({"status": "invalid", "reason": str(exc)}))
        return 2
    except OSError:
        print(json.dumps({"status": "invalid", "reason": "output_write_failed"}))
        return 2
    except (OverflowError, ValueError):
        print(json.dumps({"status": "invalid", "reason": "invalid_capture_or_window"}))
        return 2
    print(json.dumps({"status": "written", "feed": args.feed, "rows": len(lines) - 1, "source": SOURCES[args.feed]},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
