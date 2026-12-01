import asyncio
import json
from pathlib import Path

import pytest

from desk.kr_short_sales_compare import compare, main

SAMPLE = Path(__file__).parent / "fixtures" / "krx" / "short_sale_reconciliation.json"


@pytest.fixture
def sample():
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


def test_cli_replays_both_dates_and_normalizes_money(capsys):
    assert main(["--input", str(SAMPLE)]) == 0
    result = json.loads(capsys.readouterr().out)
    trade, balance = result["trade"], result["balance"]
    assert trade["comparison"] == balance["comparison"] == "match"
    assert trade["adapter_latest"]["as_of"] == "2026-11-24"
    assert trade["adapter_latest"]["ratio_pct"] == pytest.approx(1.176)
    assert trade["adapter_won"] == trade["reference_won"] == {"short": 1_176_000, "total": 100_000_000}
    assert balance["adapter_latest"]["as_of"] == "2026-11-20"


@pytest.mark.parametrize(("section", "field", "value", "result_key", "expected"), [
    ("krx_trade", "ticker", "000660.KS", "trade", "ticker_mismatch"),
    ("krx_trade", "as_of", "2026-11-23", "trade", "date_mismatch"),
    ("krx_trade", "scope", "krx_nxt_all", "trade", "scope_mismatch"),
    ("krx_trade", "scope", "krx_regular", "trade", "scope_mismatch"),
    ("krx_trade", "scope", "unknown", "trade", "scope_unconfirmed"),
    ("krx_trade", "unit", "unknown", "trade", "unit_unconfirmed"),
    ("krx_trade", "unit", "KRW", "trade", "turnover_mismatch"),
    ("krx_trade", "ratio_pct", 1.17, "trade", "ratio_mismatch"),
    ("krx_balance", "as_of", "2026-11-24", "balance", "date_mismatch"),
    ("balance_input", "scope", "unknown", "balance", "scope_unconfirmed"),
    ("krx_balance", "scope", "unknown", "balance", "scope_unconfirmed"),
    ("krx_balance", "unit", "shares", "balance", "unit_unconfirmed"),
    ("krx_balance", "ratio_pct", 0.50, "balance", "ratio_mismatch"),
])
def test_incompatible_or_different_reference_does_not_pass(sample, section, field, value, result_key, expected):
    sample[section][field] = value
    result = asyncio.run(compare(sample))
    assert result[result_key]["comparison"] == expected


def test_unconfirmed_trade_scope_and_unconnected_balance_are_inconclusive(sample, tmp_path, capsys):
    del sample["kis_scope"], sample["balance_input"]
    path = tmp_path / "kis-only.json"
    path.write_text(json.dumps(sample), encoding="utf-8")
    assert main(["--input", str(path)]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["trade"]["comparison"] == "scope_unconfirmed"
    assert result["balance"]["adapter_status"] == "source_unavailable"
    assert result["balance"]["comparison"] == "adapter_unavailable"


def test_fixed_clock_keeps_provisional_row_from_matching(sample):
    sample["observed_at"] = "2026-11-24T20:09:59+09:00"
    result = asyncio.run(compare(sample))
    assert result["trade"]["adapter_status"] == "not_published"
    assert result["trade"]["comparison"] == "adapter_unavailable"


@pytest.mark.parametrize("scope", ["krx_regular", "krx_all", "krx_nxt_all"])
def test_kosdaq_sample_can_compare_with_the_same_explicit_trade_scope(sample, scope):
    sample["ticker"] = "247540.KQ"
    for section in ("krx_trade", "balance_input", "krx_balance"):
        sample[section]["ticker"] = sample["ticker"]
    sample["kis_scope"] = sample["krx_trade"]["scope"] = scope
    result = asyncio.run(compare(sample))
    assert result["market"] == "KOSDAQ"
    assert result["trade"]["comparison"] == result["balance"]["comparison"] == "match"


@pytest.mark.parametrize(("section", "field"), [("sample", "kis_published_at"), ("krx_trade", "published_at")])
@pytest.mark.parametrize(("published_at", "expected"), [
    ("2026-11-23T23:59:59+09:00", "publication_before_as_of"),
    ("2026-11-24T06:29:59+00:00", "publication_before_as_of"),
    ("2026-11-24T06:30:00+00:00", "match"),
    ("2026-11-24T12:00:01+00:00", "publication_after_observation"),
    ("2026-11-24T12:00:00+00:00", "match"),
    ("2026-11-24T20:10:00", "publication_unconfirmed"),
])
def test_trade_checks_publication_of_each_row_version(sample, section, field, published_at, expected):
    target = sample if section == "sample" else sample[section]
    target[field] = published_at
    result = asyncio.run(compare(sample))
    assert result["trade"]["comparison"] == expected
    assert result["balance"]["comparison"] == "match"
    if section == "sample" and expected != "match":
        assert result["trade"]["adapter_latest"] is None
    else:
        assert result["trade"]["adapter_latest"]["as_of"] == "2026-11-24"


def test_older_file_without_trade_publication_evidence_remains_readable(tmp_path, sample, capsys):
    del sample["kis_published_at"], sample["krx_trade"]["published_at"]
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps(sample), encoding="utf-8")
    assert main(["--input", str(path)]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["trade"]["comparison"] == "publication_unconfirmed"
    assert result["balance"]["comparison"] == "match"


def test_published_zero_compares_but_zero_denominator_and_unpublished_balance_do_not(sample):
    kis = sample["kis_response"]["output2"][0]
    kis["ssts_tr_pbmn"] = "0"
    kis["ssts_tr_pbmn_rlim"] = "0"
    sample["krx_trade"].update(short_value=0, ratio_pct=0)
    sample["balance_input"].update(published=False, ratio_pct=None)
    result = asyncio.run(compare(sample))
    assert result["trade"]["comparison"] == "match"
    assert result["trade"]["adapter_latest"]["ratio_pct"] == 0
    assert result["balance"]["adapter_status"] == "not_published"
    assert result["balance"]["comparison"] == "adapter_unavailable"
    kis["acml_tr_pbmn"] = "0"
    result = asyncio.run(compare(sample))
    assert result["trade"]["adapter_status"] == "zero_denominator"
    assert result["trade"]["comparison"] == "adapter_unavailable"


def test_failed_kis_response_cannot_match_even_with_turnover_rows(sample):
    sample["kis_response"]["rt_cd"] = "1"
    result = asyncio.run(compare(sample))
    assert result["trade"]["adapter_status"] == "source_error"
    assert result["trade"]["comparison"] == "adapter_unavailable"
    assert result["balance"]["comparison"] == "match"


@pytest.mark.parametrize(("ticker", "expected"), [
    (None, "ticker_unconfirmed"), ("000660.KS", "ticker_mismatch"),
])
def test_balance_input_must_be_bound_to_the_same_ticker(sample, ticker, expected):
    sample["balance_input"]["ticker"] = ticker
    result = asyncio.run(compare(sample))
    assert result["trade"]["comparison"] == "match"
    assert result["balance"]["comparison"] == expected
    assert result["balance"]["adapter_latest"] is None


@pytest.mark.parametrize("section", ["balance_input", "krx_balance"])
@pytest.mark.parametrize(("published_at", "expected"), [
    ("2026-11-19T14:59:59+00:00", "publication_before_as_of"),
    ("2026-11-24T12:00:01+00:00", "publication_after_observation"),
    ("2026-11-24T16:00:00", "publication_unconfirmed"),
    ("unverified", "publication_unconfirmed"),
])
def test_balance_requires_publication_on_or_after_its_basis_and_by_capture(sample, section, published_at, expected):
    sample[section]["published_at"] = published_at
    result = asyncio.run(compare(sample))
    assert result["trade"]["comparison"] == "match"
    assert result["balance"]["comparison"] == expected


def test_balance_publication_boundaries_use_kst_date_and_absolute_time(sample):
    sample["balance_input"]["published_at"] = "2026-11-19T15:00:00+00:00"
    sample["krx_balance"]["published_at"] = "2026-11-24T12:00:00+00:00"
    assert asyncio.run(compare(sample))["balance"]["comparison"] == "match"


def test_balance_correction_uses_its_own_publication_time(sample):
    sample["krx_balance"]["published_at"] = "2026-11-25T16:00:00+09:00"
    before = asyncio.run(compare(sample))
    assert before["trade"]["comparison"] == "match"
    assert before["balance"]["comparison"] == "publication_after_observation"

    sample["observed_at"] = sample["krx_balance"]["published_at"]
    after = asyncio.run(compare(sample))
    assert after["balance"]["comparison"] == "match"
    assert after["balance"]["adapter_latest"]["as_of"] == "2026-11-20"


def test_late_input_corrections_do_not_replace_observed_trade_or_balance(sample):
    kis_row = sample["kis_response"]["output2"][0]
    sample["kis_response"]["output2"].append({**kis_row, "stck_bsop_date": "20261123"})
    sample["kis_published_at"] = sample["balance_input"]["published_at"] = "2026-11-25T16:00:00+09:00"
    result = asyncio.run(compare(sample))
    assert result["trade"]["comparison"] == result["balance"]["comparison"] == "publication_after_observation"
    assert result["trade"]["adapter_latest"]["as_of"] == "2026-11-23"
    assert result["balance"]["adapter_latest"] is None
    assert result["trade"]["adapter_status"] == result["balance"]["adapter_status"] == "not_published"


def test_older_files_without_balance_publication_evidence_remain_readable(tmp_path, sample, capsys):
    del sample["balance_input"]["published_at"], sample["krx_balance"]["published_at"]
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps(sample), encoding="utf-8")
    assert main(["--input", str(path)]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["trade"]["comparison"] == "match"
    assert result["balance"]["comparison"] == "publication_unconfirmed"


def test_capture_requires_a_time_zone(sample, tmp_path, capsys):
    sample["observed_at"] = "2026-11-24T21:00:00"
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(sample), encoding="utf-8")
    assert main(["--input", str(path)]) == 2
    assert capsys.readouterr().out.strip() == "invalid sample file"
