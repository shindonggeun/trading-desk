"""KRX 정보데이터시스템 녹화 응답 → 사전 점검 → 스냅숏 → 공식 표본 대조 (#1034).

응답 모양(서비스 · 요청 파라미터 · 필드 이름 · 쉼표 숫자 문자열 · "-")은 KRX 화면 [11006] · [11007] · [12003] 의
JSON 응답을 따르고, 값은 전부 합성이다. 실제 지수 관측이 아니다.
"""
import json
from datetime import date, datetime, timedelta

import pytest

from desk import market_calendar
from desk.market_diagnosis import Diagnosis, InvalidExport, Snapshot
from desk.market_diagnosis_accept import main as accept
from desk.market_diagnosis_krx import (
    BARS_BLD,
    MEMBERS_BLD,
    PBR_BLD,
    SOURCES,
    convert,
    isin_valid,
)
from desk.market_diagnosis_krx import main as krx_main
from desk.market_diagnosis_preflight import _previous_window
from desk.market_diagnosis_preflight import main as preflight

START = date(2026, 11, 2)          # 평가 · PBR 기준 시작(월)
AS_OF = date(2026, 11, 26)         # 목요일: 금요일이 남은 진행 중 주
HISTORY = _previous_window("kr", START)
SAMSUNG, HYNIX, NAVER, LGCHEM = "KR7005930003", "KR7000660001", "KR7035420009", "KR7051910008"
LISTED = date(2026, 10, 1)         # NAVER 자리에 넣은 합성 신규 상장일
SUSPENDED = date(2026, 10, 15)     # LG화학 자리의 합성 거래정지(일봉 "-")
REMOVED = date(2026, 11, 25)       # SK하이닉스 자리의 합성 편출일
PBR_GAP = date(2026, 11, 11)       # 공식 PBR 이 비어 있는 날


def _sessions(first, last):
    return [d for i in range((last - first).days + 1) if market_calendar.is_open("kr", d := first + timedelta(days=i))]


def _slash(day):
    return day.strftime("%Y/%m/%d")


def _compact(day):
    return day.strftime("%Y%m%d")


def _bar(day, high, low):
    return {"TRD_DD": _slash(day), "TDD_CLSPRC": f"{low:,}", "FLUC_TP_CD": "1", "CMPPREVDD_PRC": "0", "FLUC_RT": "0.00",
            "TDD_OPNPRC": f"{low:,}", "TDD_HGPRC": f"{high:,}", "TDD_LWPRC": f"{low:,}",
            "ACC_TRDVOL": "1,000", "ACC_TRDVAL": "10,000,000"}


def _bars_capture(isin, rows, first=HISTORY, last=AS_OF, adjusted="2"):
    return {"request": {"bld": BARS_BLD, "isuCd": isin, "strtDd": _compact(first), "endDd": _compact(last),
                        "adjStkPrc": adjusted}, "output": rows}


def _members_capture(day, codes, index=("1", "001")):
    return {"request": {"bld": MEMBERS_BLD, "indIdx": index[0], "indIdx2": index[1], "trdDd": _compact(day)},
            "output": [{"ISU_SRT_CD": code, "ISU_ABBRV": "합성", "TDD_CLSPRC": "10", "FLUC_TP_CD": "1",
                        "STR_CMP_PRC": "0", "FLUC_RT": "0.00", "MKTCAP": "1,000,000"} for code in codes]}


def _pbr_capture(rows, first=START, last=AS_OF, index=("1", "001")):
    return {"request": {"bld": PBR_BLD, "indTpCd": index[0], "indTpCd2": index[1],
                        "strtDd": _compact(first), "endDd": _compact(last)},
            "output": [{"TRD_DD": _slash(day), "CLSPRC_IDX": "2,500.00", "FLUC_TP_CD": "1", "PRV_DD_CMPR": "1.00",
                        "FLUC_RT": "0.04", "WT_PER": "12.00", "FWD_PER": "-", "WT_STKPRC_NETASST_RTO": value,
                        "DIV_YD": "2.00"} for day, value in rows]}


def _captures():
    history = _sessions(HISTORY, AS_OF)
    window = _sessions(START, AS_OF)
    samsung = [_bar(d, 12, 9) if d == AS_OF else _bar(d, 10, 8) for d in history]
    hynix = [_bar(d, 9, 7) if d == date(2026, 11, 24) else _bar(d, 10, 8) for d in history]
    naver = [_bar(d, 10, 8) for d in history if d >= LISTED]
    lgchem = [{**_bar(d, 10, 8), "TDD_HGPRC": "-", "TDD_LWPRC": "-"} if d == SUSPENDED else _bar(d, 10, 8)
              for d in history]
    roster = lambda d: ["005930", "035420", "051910"] + (["000660"] if d < REMOVED else [])
    pbr = [(d, "-" if d == PBR_GAP else ("1.10" if d < date(2026, 11, 16) else "1.30")) for d in window]
    return {
        # 녹화는 요청 구간을 나눠 받으므로 같은 값의 겹침이 있을 수 있다.
        "bars": [_bars_capture(SAMSUNG, samsung), _bars_capture(SAMSUNG, samsung[-3:], first=history[-3]),
                 _bars_capture(HYNIX, hynix), _bars_capture(NAVER, naver), _bars_capture(LGCHEM, lgchem)],
        "members": [_members_capture(d, roster(d)) for d in window],
        "pbr": [_pbr_capture(pbr)],
    }


def _write(path, envelopes):
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in envelopes) + "\n", encoding="utf-8")
    return path


def _feeds(tmp_path, capsys, captures):
    paths = {}
    for name, envelopes in captures.items():
        capture = _write(tmp_path / f"capture-{name}.jsonl", envelopes)
        paths[name] = tmp_path / f"{name}.jsonl"
        args = [name, "--capture", str(capture), "--from", START.isoformat(), "--as-of", AS_OF.isoformat(),
                "--out", str(paths[name])]
        assert krx_main(args) == 0, capsys.readouterr().out
        assert json.loads(capsys.readouterr().out)["source"] == SOURCES[name]
    return paths


def _reference():
    # 독립 계산: 11-23 주의 거래일별 당시 구성, 252일 유효 분모, 신고가 · 신저가, 공식 PBR
    days = [
        {"date": "2026-11-23", "eligible_members": 4, "sample_size": 2, "highs": 0, "lows": 0, "pbr": 1.3},
        {"date": "2026-11-24", "eligible_members": 4, "sample_size": 2, "highs": 0, "lows": 1, "pbr": 1.3},
        {"date": "2026-11-25", "eligible_members": 3, "sample_size": 1, "highs": 0, "lows": 0, "pbr": 1.3},
        {"date": "2026-11-26", "eligible_members": 3, "sample_size": 1, "highs": 1, "lows": 0, "pbr": 1.3},
    ]
    return {"version": 1, "index": "kospi", "as_of": AS_OF.isoformat(), "source": "synthetic independent recount",
            "approval": {"record": "synthetic review only", "app_display": True,
                         "breadth_source": f"{SOURCES['members']} / {SOURCES['bars']}", "pbr_source": SOURCES["pbr"]},
            "pbr_unit": "x", "baseline_start": START.isoformat(), "baseline_weeks": 2, "days": days}


def test_recorded_krx_responses_flow_through_preflight_snapshot_and_official_sample_check(tmp_path, capsys):
    paths = _feeds(tmp_path, capsys, _captures())
    pbr_rows = [json.loads(line) for line in paths["pbr"].read_text(encoding="utf-8").splitlines()]
    assert pbr_rows[0]["sessions"][-1] == "2026-11-27"                       # 진행 중 주의 남은 거래일까지
    assert {"date": PBR_GAP.isoformat(), "pbr": None} in pbr_rows             # "-" 는 0 이 아니라 결측
    bars_header = json.loads(paths["bars"].read_text(encoding="utf-8").splitlines()[0])
    assert bars_header["sessions"][0] == HISTORY.isoformat()                  # 첫 평가일 앞 251거래일 준비 구간

    snapshot = tmp_path / "review" / "kospi.json"
    args = ["--index", "kospi", "--from", START.isoformat(), "--as-of", AS_OF.isoformat(),
            *(arg for name, path in paths.items() for arg in (f"--{name}", str(path))),
            "--out", str(snapshot), "--allow-incomplete"]
    assert preflight(args) == 0
    report = json.loads(capsys.readouterr().out)
    gaps = report["member_price_history_gaps"]["2026-11-26"]
    assert set(gaps) == {"035420", "051910"}            # 신규 상장의 준비 부족, 창 안의 거래정지
    assert report["member_ids_without_daily_bar"] == {}

    built = Snapshot.model_validate_json(snapshot.read_bytes())
    week = built.breadth[-1]
    assert (week.week, week.partial, week.as_of) == (date(2026, 11, 23), True, AS_OF)
    assert (week.sample_size, week.eligible_members) == (6, 14)
    assert week.value == pytest.approx((0 - 50 + 0 + 100) / 4)               # 일별 차이의 거래일 평균
    assert [p.value for p in built.breadth[:-1]] == [0, 0, 0]
    pbr_weeks = {p.week: p for p in built.pbr}
    assert pbr_weeks[date(2026, 11, 9)].coverage.observed_days == 4          # 결측일은 평균에서 빠진다
    assert pbr_weeks[date(2026, 11, 23)].partial

    out = tmp_path / "accepted" / "kospi.json"
    reference = _write(tmp_path / "reference.json", [_reference()])
    assert accept(["--index", "kospi", "--snapshot", str(snapshot), "--reference", str(reference),
                   "--out", str(out)]) == 0
    decision = json.loads(capsys.readouterr().out)
    assert decision["comparisons"] == {"breadth": "match", "pbr": "match", "pbr_baseline": "match"}

    service = Diagnosis(path=out)
    at = datetime.fromisoformat("2026-11-27T09:00:00+09:00")
    narrow, wide = service.read("kospi", "1y", now=at), service.read("kospi", "max", now=at)
    assert narrow["pbr"]["baseline"] == wide["pbr"]["baseline"]              # 표시 기간과 무관한 기준선
    baseline = narrow["pbr"]["baseline"]
    assert (baseline.count, baseline.mean) == (2, pytest.approx(1.2))        # 결측 있는 주 · 진행 중 주 제외
    assert narrow["breadth"]["status"] == narrow["pbr"]["status"] == "ok"


def _convert_one(tmp_path, name, envelopes):
    return convert(name, _write(tmp_path / "c.jsonl", envelopes), START, AS_OF)


@pytest.mark.parametrize(("name", "envelope", "reason"), [
    ("pbr", _pbr_capture([(START, "1.00")], index=("1", "028")), "unexpected_indTpCd2"),     # 코스피 200
    ("pbr", _pbr_capture([(START, "1.00")], index=("5", "300")), "unexpected_indTpCd"),      # KRX 300
    ("pbr", {**_pbr_capture([(START, "1.00")]), "request": {**_pbr_capture([])["request"], "bld": MEMBERS_BLD}},
     "unexpected_service"),
    ("pbr", _pbr_capture([(date(2026, 12, 1), "1.00")]), "row_outside_requested_period"),
    ("members", _members_capture(START, ["005930"], index=("2", "001")), "unexpected_indIdx"),
    ("members", _members_capture(START, ["005930", "005930"]), "duplicate_member_id"),
    ("members", _members_capture(START, ["5930"]), "invalid_security_id"),
    ("bars", _bars_capture(SAMSUNG, [_bar(START, 10, 8)], adjusted="1"), "unexpected_adjStkPrc"),       # 단순 종가
    ("bars", _bars_capture("KR7005930004", [_bar(START, 10, 8)]), "invalid_isin"),
])
def test_other_indexes_services_unadjusted_prices_and_bad_ids_are_refused(tmp_path, name, envelope, reason):
    with pytest.raises(InvalidExport, match=reason):
        _convert_one(tmp_path, name, [envelope])


def test_holiday_rows_conflicting_repeats_and_empty_rosters(tmp_path):
    hangul_day = date(2026, 10, 9)
    assert not market_calendar.is_open("kr", hangul_day)
    stray = _bars_capture(SAMSUNG, [_bar(hangul_day, 10, 8)])
    with pytest.raises(InvalidExport, match="date_outside_krx_calendar"):
        _convert_one(tmp_path, "bars", [stray])
    clash = [_pbr_capture([(START, "1.00")]), _pbr_capture([(START, "1.01")])]
    with pytest.raises(InvalidExport, match="conflicting_duplicate_observation"):
        _convert_one(tmp_path, "pbr", clash)
    empty = [json.loads(line) for line in _convert_one(tmp_path, "members", [_members_capture(START, [])])]
    assert empty[1] == {"date": START.isoformat(), "members": None}              # 받지 못한 날, 구성 0 이 아님
    zero = [json.loads(line) for line in _convert_one(tmp_path, "pbr", [_pbr_capture([(START, "0.00")])])]
    assert zero[1] == {"date": START.isoformat(), "pbr": None}
    after = [json.loads(line) for line in convert("pbr", _write(tmp_path / "late.jsonl", [_pbr_capture(
        [(AS_OF, "1.00")])]), START, date(2026, 11, 25))]
    assert len(after) == 1                                                         # 기준일 이후 관측은 버린다


def test_isin_check_digit():
    assert all(isin_valid(code) for code in (SAMSUNG, HYNIX, NAVER, LGCHEM))
    assert not isin_valid("US0378331005")        # 국내 주식 ISIN 만
    assert not isin_valid("KR7005930001")


def test_cli_reports_invalid_capture_without_writing(tmp_path, capsys):
    capture = tmp_path / "capture.jsonl"
    capture.write_text('{"request": {}, "output": [], "output": []}\n', encoding="utf-8")
    out = tmp_path / "pbr.jsonl"
    code = krx_main(["pbr", "--capture", str(capture), "--from", START.isoformat(), "--as-of", AS_OF.isoformat(),
                     "--out", str(out)])
    assert code == 2
    assert json.loads(capsys.readouterr().out)["reason"].endswith("duplicate_json_key")
    assert not out.exists()


def test_split_adjusted_pieces_must_overlap_on_the_same_basis(tmp_path):
    # 1:50 분할 전에 받은 조각(500/400)과 분할 뒤 다시 계산된 수정주가 조각(10/8)이 섞이면 거짓 신저가가 된다.
    history = _sessions(HISTORY, AS_OF)
    cut = history.index(date(2026, 11, 16))
    before = _bars_capture(SAMSUNG, [_bar(d, 500, 400) for d in history[:cut]], last=history[cut - 1])
    after = _bars_capture(SAMSUNG, [_bar(d, 10, 8) for d in history[cut:]], first=history[cut])
    with pytest.raises(InvalidExport, match="adjusted_pieces_do_not_overlap"):
        _convert_one(tmp_path, "bars", [before, after])
    overlapping = _bars_capture(SAMSUNG, [_bar(d, 10, 8) for d in history[cut - 1:]], first=history[cut - 1])
    with pytest.raises(InvalidExport, match="conflicting_duplicate_observation"):
        _convert_one(tmp_path, "bars", [before, overlapping])
    same_basis = _bars_capture(SAMSUNG, [_bar(d, 500, 400) for d in history[cut - 1:]], first=history[cut - 1])
    rows = [json.loads(line) for line in _convert_one(tmp_path, "bars", [before, same_basis])]
    assert len(rows) == 1 + len(history)


def test_non_string_numbers_inverted_bars_and_rows_after_as_of_are_not_observations(tmp_path):
    flagged = _pbr_capture([(START, "1.00")])
    flagged["output"][0]["WT_STKPRC_NETASST_RTO"] = True
    assert json.loads(_convert_one(tmp_path, "pbr", [flagged])[1]) == {"date": START.isoformat(), "pbr": None}
    inverted = _bars_capture(SAMSUNG, [_bar(START, 8, 10), _bar(AS_OF + timedelta(days=1), 10, 8)],
                             last=AS_OF + timedelta(days=1))
    rows = [json.loads(line) for line in _convert_one(tmp_path, "bars", [inverted])]
    assert rows[1:] == [{"date": START.isoformat(), "bars": {"005930": None}}]


@pytest.mark.parametrize(("options", "reason"), [
    (("--baseline-start", "2027-01-04"), "invalid_window"),
    (("--baseline-start", "2026-10-01"), "invalid_window"),
    (("--as-of", "9999-12-31"), "invalid_capture_or_window"),
])
def test_cli_rejects_windows_outside_the_capture_contract(tmp_path, capsys, options, reason):
    capture = _write(tmp_path / "capture.jsonl", [_pbr_capture([(START, "1.00")])])
    out = tmp_path / "pbr.jsonl"
    args = ["pbr", "--capture", str(capture), "--from", START.isoformat(), "--as-of", AS_OF.isoformat(),
            "--out", str(out), *options]
    assert krx_main(args) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == reason
    assert not out.exists()
