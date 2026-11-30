import json
from pathlib import Path

import pytest

from tests.kis_spot_flow_evidence import main

SAMPLE = Path(__file__).parent / "fixtures" / "kis_spot_flow_evidence.json"


@pytest.fixture
def sample():
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


def _run(sample, tmp_path, capsys):
    path = tmp_path / "spot-evidence.json"
    path.write_text(json.dumps(sample), encoding="utf-8")
    code = main(["--input", str(path)])
    return code, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(("market", "code", "sector"), [("KOSPI", "KSP", "0001"), ("KOSDAQ", "KSQ", "1001")])
def test_same_scope_compares_won_totals_and_separates_clocks(sample, tmp_path, capsys, market, code, sector):
    sample["market"] = sample["reference"]["market"] = market
    for item in sample["captures"]:
        item["request"].update(FID_INPUT_ISCD=code, FID_INPUT_ISCD_2=sector)
    result, report = _run(sample, tmp_path, capsys)
    assert result == 0 and report["status"] == "sample_matches" and report["market"] == market
    assert report["amounts"] == "match"
    assert report["adapter_totals"] == report["reference_totals"] == {"buy": 21_000_000, "sell": 21_000_000, "net": 0}
    assert report["source_clock"]["age_sec"] == 120
    assert report["observed_change_clock"]["age_sec"] == 90
    assert report["source_clock"]["status"] == report["observed_change_clock"]["status"] == "within_2_minutes"


def test_a_different_market_cannot_enter_the_observation_sequence(sample, tmp_path, capsys):
    sample["captures"][0]["request"].update(FID_INPUT_ISCD="KSQ", FID_INPUT_ISCD_2="1001")
    assert _run(sample, tmp_path, capsys) == (1, {"status": "incomplete", "reason": "request_market_mismatch"})


@pytest.mark.parametrize(("field", "value", "reason"), [
    ("market", "KOSDAQ", "reference_market_mismatch"),
    ("scope", "krx_nxt_including_etp", "scope_unconfirmed_or_mismatch"),
    ("captured_at", "2026-11-30T10:02:00+09:00", "reference_minute_mismatch"),
])
def test_reference_alignment_is_required(sample, tmp_path, capsys, field, value, reason):
    sample["reference"][field] = value
    assert _run(sample, tmp_path, capsys) == (1, {"status": "incomplete", "reason": reason})


def test_capture_alone_cannot_identify_the_market_or_confirm_the_unit(sample, tmp_path, capsys):
    del sample["reference"]["unit"]
    assert _run(sample, tmp_path, capsys) == (1, {"status": "incomplete", "reason": "reference_unit_unconfirmed"})
    del sample["reference"]
    assert _run(sample, tmp_path, capsys) == (1, {"status": "incomplete", "reason": "reference_missing"})


def test_matching_totals_do_not_hide_investor_mix_or_unit_errors(sample, tmp_path, capsys):
    investors = sample["reference"]["investors"]
    investors["foreigner"], investors["institution"] = investors["institution"], investors["foreigner"]
    code, report = _run(sample, tmp_path, capsys)
    assert code == 1 and report["status"] == "mismatch"
    assert report["adapter_totals"] == report["reference_totals"]
    assert report["mismatched_investors"] == ["foreigner", "institution"]
    sample["reference"]["unit"] = "KRW"
    assert _run(sample, tmp_path, capsys)[1]["reference_totals"]["buy"] == 21


def test_source_delay_and_missing_source_time_are_not_equated_to_observed_change(sample, tmp_path, capsys):
    sample["reference"]["source_updated_at"] = "2026-11-30T09:59:29+09:00"
    code, report = _run(sample, tmp_path, capsys)
    assert code == 1 and report["status"] == "mismatch"
    assert report["source_clock"]["status"] == "over_2_minutes"
    assert report["observed_change_clock"]["status"] == "within_2_minutes"
    del sample["reference"]["source_updated_at"]
    code, report = _run(sample, tmp_path, capsys)
    assert code == 1 and report["status"] == "incomplete"
    assert report["source_clock"]["age_sec"] is None
    sample["reference"]["source_updated_at"] = "2026-11-30T10:00:30+09:00"
    assert _run(sample, tmp_path, capsys)[1]["source_clock"]["status"] == "within_1_minute"


def test_repeated_poll_does_not_refresh_the_observed_change_clock(sample, tmp_path, capsys):
    sample["captures"].append({**sample["captures"][-1], "received_at": "2026-11-30T10:03:00+09:00"})
    sample["reference"].update(captured_at="2026-11-30T10:03:05+09:00", source_updated_at="2026-11-30T10:02:20+09:00")
    code, report = _run(sample, tmp_path, capsys)
    assert code == 1 and report["status"] == "mismatch"
    assert report["source_clock"]["age_sec"] == 40
    assert report["observed_change_clock"]["status"] == "over_2_minutes"
    assert report["observed_change_clock"]["age_sec"] == 180


def test_explicit_zero_without_record_is_distinct_from_a_missing_field(sample, tmp_path, capsys):
    row = sample["captures"][-1]["response"]["output"][0]
    row.update(dict.fromkeys(row, "0"))
    for amounts in sample["reference"]["investors"].values():
        amounts.update(buy=0, sell=0)
    code, report = _run(sample, tmp_path, capsys)
    assert code == 1 and report["status"] == "incomplete"
    assert report["amounts"] == "explicit_zero_no_record"
    assert report["adapter_totals"] is None and report["reference_totals"] == {"buy": 0, "sell": 0, "net": 0}
    del row["frgn_shnu_tr_pbmn"]
    assert _run(sample, tmp_path, capsys) == (1, {"status": "incomplete", "reason": "provider_amount_missing_or_invalid"})
