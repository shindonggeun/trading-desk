import json
from pathlib import Path

import pytest

from tests.kis_toss_scope_check import main

SAMPLE = Path(__file__).parent / "fixtures" / "kis_toss_scope_check.json"


@pytest.fixture
def sample():
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


def _run(sample, tmp_path, capsys):
    path = tmp_path / "comparison.json"
    path.write_text(json.dumps(sample), encoding="utf-8")
    code = main(["--input", str(path)])
    return code, json.loads(capsys.readouterr().out)


def test_approved_fixed_common_basis_reuses_parser_without_assuming_candidate_is_the_default(capsys):
    assert main(["--input", str(SAMPLE)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "within_tolerance" and report["candidate_code"] == "KSP/0002"
    assert report["kis_krw"] == report["toss_krw"] == 10_000_000


def test_comparison_cannot_replace_an_invalid_cumulative_row_with_a_later_row(sample, tmp_path, capsys):
    sample["kis"]["response"]["output"].insert(0, None)

    assert _run(sample, tmp_path, capsys) == (1, {"status": "not_comparable", "reason": "kis_value_missing"})


@pytest.mark.parametrize(("feed", "key", "value", "reason"), [
    ("toss", "market", "KOSDAQ", "market_mismatch"),
    ("toss", "exchange_scope", "krx_nxt_with_etp", "exchange_scope_unconfirmed_or_mismatch"),
    ("kis", "exchange_scope", None, "exchange_scope_unconfirmed_or_mismatch"),
    ("toss", "investor_scope", "institution", "investor_scope_unconfirmed_or_mismatch"),
    ("kis", "unit", "KRW", "unit_unconfirmed_or_mismatch"),
    ("toss", "source_at", "2026-11-30T01:00:01+00:00", "source_time_mismatch"),
    ("kis", "source_at", None, "source_time_unconfirmed"),
    ("toss", "record", None, "toss_value_missing"),
    ("kis", "response", None, "kis_value_missing"),
])
def test_different_or_missing_basis_excludes_the_result(sample, tmp_path, capsys, feed, key, value, reason):
    sample[feed][key] = value
    assert _run(sample, tmp_path, capsys) == (1, {"status": "not_comparable", "reason": reason})


def test_equal_timestamps_after_close_or_wrong_record_date_do_not_make_a_common_session(sample, tmp_path, capsys):
    sample["toss"]["record"]["date"] = "2026-11-27"
    assert _run(sample, tmp_path, capsys)[1]["reason"] == "toss_record_date_mismatch"
    for feed in ("kis", "toss"):
        sample[feed]["source_at"] = "2026-11-30T15:31:00+09:00"
    assert _run(sample, tmp_path, capsys)[1]["reason"] == "outside_krx_regular_session"


@pytest.mark.parametrize(("kis_mn", "toss_krw", "expected"), [
    (9, 10_000_000, "within_tolerance"),
    (11, 10_000_000, "within_tolerance"),
    (11, 9_999_999, "outside_tolerance"),
    (-11, -10_000_000, "within_tolerance"),
    (-11, -9_999_999, "outside_tolerance"),
    (-10, 10_000_000, "sign_mismatch"),
    (0, 10_000_000, "outside_tolerance"),
    (0, 0, "both_zero"),
    (1, 0, "zero_reference"),
])
def test_signed_boundary_and_zero_reference(sample, tmp_path, capsys, kis_mn, toss_krw, expected):
    sample["kis"]["response"]["output"][0]["prsn_shnu_tr_pbmn"] = str(100 + kis_mn)
    sample["toss"]["record"]["investors"]["individual"].update(
        buy=100_000_000 + toss_krw, sell=100_000_000, net=toss_krw,
    )
    code, report = _run(sample, tmp_path, capsys)
    assert code == int(expected != "within_tolerance")
    assert report["status"] == expected and report["kis_krw"] == kis_mn * 1_000_000
    assert report["toss_krw"] == toss_krw
