import asyncio
import copy
import json
import sys
from datetime import date

import pytest
from pydantic import ValidationError

from desk import options_detail, options_sample

NEAR = "2026-11-06"
LATER = "2026-11-13"
CAPTURE = "2026-11-07T01:00:00Z"  # November 6 in New York.
VOLUME_TIME = {"trade_date": NEAR, "as_of": "2026-11-07T00:45:00Z", "delay_sec": 900}
OI_TIME = {"trade_date": "2026-11-05", "as_of": None, "delay_sec": None}


def _contract(symbol, side, strike, volume, oi):
    return {"symbol": symbol, "side": side, "strike": strike, "volume": volume, "oi": oi, "standard": True}


def _fixture():
    near_call = _contract("NEARC", "call", 100, 0, 5)
    later_put = _contract("LATERP", "put", 110, 10, 6)
    return copy.deepcopy({
        "version": 1, "ticker": "NVDA", "source": "Fixture", "captured_at": CAPTURE, "expirations": [LATER, NEAR],
        "chains": [
            {"expiration": NEAR, "volume_time": VOLUME_TIME, "oi_time": OI_TIME,
             "contracts": [near_call, _contract("NEARP", "put", 95, 14, None)]},
            {"expiration": LATER, "volume_time": VOLUME_TIME, "oi_time": OI_TIME,
             "contracts": [_contract("LATERC", "call", 110, 2, 3), later_put]},
        ],
        "references": [
            {"expiration": NEAR, **near_call, "volume_time": {**VOLUME_TIME, "as_of": "2026-11-06T19:45:00-05:00"},
             "oi_time": OI_TIME},
            {"expiration": LATER, **later_put, "volume_time": VOLUME_TIME, "oi_time": OI_TIME},
        ],
    })


def _load(value):
    return options_sample.load(json.dumps(value).encode())


def test_replays_multiple_expirations_with_the_existing_source_injection_and_aggregation():
    sample, source = _load(_fixture())
    report = asyncio.run(options_sample.verify(sample, source))
    assert report["reference_count"] == 2 and report["default_expiration"] == NEAR
    near, later = report["results"]
    assert near["volume"]["status"] == "zero_calls" and near["oi"]["status"] == "partial"
    assert near["oi"]["trade_date"] == "2026-11-05" and near["oi"]["observed_age_sec"] is None
    assert near["volume"]["delay_sec"] == near["volume"]["observed_age_sec"] == 900
    assert later["oi"]["status"] == later["volume"]["status"] == "ok"

    async def read():
        desk = options_detail.OptionsDetail(source, now=lambda: sample.captured_at)
        return await desk.get("NVDA"), await desk.get("NVDA", date.fromisoformat(LATER))

    near_detail, later_detail = asyncio.run(read())
    assert near_detail["volume"]["calls"] == 0 and near_detail["volume"]["put_call_ratio"] is None
    assert near_detail["oi"]["puts"] is None
    assert [row["strike"] for row in near_detail["strikes"]] == [95, 100]
    assert later_detail["volume"]["put_call_ratio"] == 5 and later_detail["oi"]["put_call_ratio"] == 2
    assert [row["strike"] for row in later_detail["strikes"]] == [110]


@pytest.mark.parametrize(("field", "wrong"), [
    ("expiration", LATER),
    ("strike", 110),
    ("volume", None),
    ("oi", 0),
    ("volume_time.trade_date", "2026-11-05"),
    ("oi_time.trade_date", NEAR),
    ("volume_time.delay_sec", 0),
    ("volume_time.as_of", "2026-11-07T00:44:00Z"),
])
def test_returns_independent_reference_mismatches(field, wrong):
    fixture = _fixture()
    reference = fixture["references"][0]
    first, separator, leaf = field.partition(".")
    if separator:
        reference[first] = {**reference[first], leaf: wrong}
    else:
        reference[first] = wrong
    with pytest.raises(ValueError, match=f"mismatch in {field}"):
        _load(fixture)


def test_report_keeps_declared_delay_and_capture_age_separate():
    fixture = _fixture()
    # The declared delay is a property of the data feed, not a measurement of elapsed time.
    fixture["captured_at"] = "2026-11-07T01:05:00Z"
    sample, source = _load(fixture)
    assert asyncio.run(options_sample.verify(sample, source))["results"][0]["volume"]["observed_age_sec"] == 1200


def test_rejects_incomplete_catalog_duplicate_rows_and_uncovered_expirations():
    fixture = _fixture()
    fixture["expirations"].append(NEAR)
    with pytest.raises(ValueError, match="duplicate or expired"):
        _load(fixture)
    fixture["expirations"].pop()
    fixture["chains"].append(fixture["chains"][0])
    with pytest.raises(ValueError, match="Exactly one chain"):
        _load(fixture)
    fixture["chains"].pop()
    fixture["chains"][1]["contracts"].append(fixture["chains"][0]["contracts"][0])
    with pytest.raises(ValueError, match="Duplicate contract symbol"):
        _load(fixture)
    fixture["chains"][1]["contracts"].pop()
    fixture["references"].pop()
    with pytest.raises(ValueError, match="independent reference"):
        _load(fixture)


@pytest.mark.parametrize(("patch", "error"), [
    ({"trade_date": "2026-11-07"}, "later than its timestamp"),
    ({"as_of": "2026-11-07T01:00:01Z"}, "later than capture"),
    ({"as_of": "2026-11-06T23:00:00"}, "timezone"),
    ({"delay_sec": -1}, "greater than or equal"),
])
def test_rejects_invalid_trade_date_timestamp_or_delay(patch, error):
    fixture = _fixture()
    fixture["chains"][0]["volume_time"] = {**VOLUME_TIME, **patch}
    with pytest.raises(ValueError, match=error):
        _load(fixture)


@pytest.mark.parametrize("count", [True, "0", -1, 1.5, options_detail.MAX_FIELD_COUNT + 1])
def test_invalid_counts_cannot_fall_through_as_missing(count):
    fixture = _fixture()
    fixture["chains"][0]["contracts"][0]["volume"] = count
    with pytest.raises(ValidationError):
        _load(fixture)


def test_command_reports_comparison_without_contract_symbols_or_quotes(tmp_path, monkeypatch, capsys):
    fixture = _fixture()
    source = tmp_path / "sample.json"
    monkeypatch.setattr(sys, "argv", ["options_sample", "--input", str(source)])
    source.write_text(json.dumps(fixture), encoding="utf-8")
    options_sample.main()
    output = capsys.readouterr().out
    assert json.loads(output)["reference_count"] == 2
    assert all(secret not in output for secret in ("NEARC", "LATERP", "strike", "put_call_ratio"))

    fixture["references"][0]["volume"] = 7
    source.write_text(json.dumps(fixture), encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        options_sample.main()
    assert exc.value.code == 1
    assert capsys.readouterr().err == "Reference 1: mismatch in volume\n"
