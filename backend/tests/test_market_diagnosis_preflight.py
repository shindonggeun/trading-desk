import json
from datetime import date, timedelta

import pytest

from desk import market_calendar
from desk.market_diagnosis import LOOKBACK, MARKETS
from desk.market_diagnosis_preflight import main

FIRST = date(2026, 11, 27)
LAST = date(2026, 11, 30)
SOURCE_CUTOFF = date(2026, 12, 1)
SOURCE_WEEK_END = date(2026, 12, 4)


def _fixture(index):
    market = MARKETS[index]
    start = date(2025, 9, 1)
    days = [day for i in range((SOURCE_WEEK_END - start).days + 1)
            if market_calendar.is_open(market, day := start + timedelta(days=i))]
    history = days[days.index(FIRST) - LOOKBACK + 1:]
    core = history[LOOKBACK - 1:]
    current = [day for day in core if day <= SOURCE_CUTOFF]
    headers = {"index": index, "version": 1, "as_of": SOURCE_CUTOFF, "baseline_start": FIRST}
    return {
        "members": [{**headers, "sessions": core, "breadth_source": "synthetic roster"},
                    {"date": FIRST, "members": ["A"]},
                    {"date": LAST, "members": ["PRE_ENTRY"]},
                    {"date": SOURCE_CUTOFF, "members": ["FUTURE_ONLY"]}],
        "bars": [{**headers, "sessions": history, "breadth_source": "synthetic adjusted prices"},
                 *({"date": day, "bars": {"A": [10, 8], "PRE_ENTRY": [11, 9]}}
                   for day in history if day <= SOURCE_CUTOFF)],
        "pbr": [{**headers, "sessions": core, "pbr_source": "synthetic valuation"},
                *({"date": day, "pbr": 1.0} for day in current)],
    }


def _cli(inputs, tmp_path, capsys, *, index="kospi"):
    args = ["--index", index, "--from", FIRST.isoformat(), "--as-of", LAST.isoformat()]
    for name, rows in inputs.items():
        path = tmp_path / f"{name}.jsonl"
        serialized = [row if isinstance(row, str) else json.dumps(row, default=str) for row in rows]
        path.write_text("\n".join(serialized) + "\n", encoding="utf-8")
        args += [f"--{name}", str(path)]
    code = main(args)
    return code, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("index", list(MARKETS))
def test_common_sessions_and_pre_entry_history_are_checked_without_future_values(tmp_path, capsys, index):
    code, report = _cli(_fixture(index), tmp_path, capsys, index=index)
    assert code == 0 and report["status"] == "ready"
    assert report["common_sessions"] == {"count": 2, "from": str(FIRST), "to": str(LAST)}
    assert report["inputs"]["bars"]["as_of"] == str(SOURCE_CUTOFF)
    assert report["price_lookback_sessions"] == 252
    assert report["member_price_history_gaps"] == {}
    assert report["member_ids_without_daily_bar"] == {}
    assert set(tmp_path.iterdir()) == {tmp_path / f"{name}.jsonl" for name in ("members", "bars", "pbr")}


def test_reports_warmup_gap_and_current_member_id_mismatch_separately(tmp_path, capsys):
    inputs = _fixture("kospi")
    inputs["bars"].pop(1)
    bars_monday = next(row for row in inputs["bars"][1:] if row["date"] == LAST)
    bars_monday["bars"]["WRONG_ID"] = bars_monday["bars"].pop("PRE_ENTRY")
    code, report = _cli(inputs, tmp_path, capsys)
    assert code == 1 and report["status"] == "incomplete"
    assert report["common_sessions"]["count"] == 2
    assert report["member_ids_without_daily_bar"] == {str(LAST): ["PRE_ENTRY"]}
    assert report["member_price_history_gaps"] == {str(FIRST): {"A": 1}, str(LAST): {"PRE_ENTRY": 1}}


def test_boolean_warmup_price_counts_as_a_member_history_gap(tmp_path, capsys):
    inputs = _fixture("nasdaq100")
    entry_warmup = next(row for row in inputs["bars"][1:] if row["date"] == FIRST)
    entry_warmup["bars"]["PRE_ENTRY"] = [11, True]
    code, report = _cli(inputs, tmp_path, capsys, index="nasdaq100")
    assert (code, report["status"]) == (1, "incomplete")
    assert report["member_price_history_gaps"] == {str(LAST): {"PRE_ENTRY": 1}}
    assert report["member_ids_without_daily_bar"] == {}


def test_stale_pbr_and_null_membership_are_distinguished(tmp_path, capsys):
    inputs = _fixture("sp500")
    inputs["pbr"][0].update(as_of=FIRST, sessions=[FIRST])
    del inputs["pbr"][2:]
    inputs["members"][2]["members"] = None
    code, report = _cli(inputs, tmp_path, capsys, index="sp500")
    assert code == 1 and report["common_sessions"]["to"] == str(FIRST)
    assert report["findings"] == [
        {"source": "members", "reason": "missing_observations", "dates": [str(LAST)]},
        {"source": "pbr", "reason": "source_as_of_before_window_end"},
        {"source": "pbr", "reason": "missing_observations", "dates": [str(LAST)]},
    ]


def test_exchange_header_cannot_omit_a_session_or_include_a_holiday(tmp_path, capsys):
    inputs = _fixture("nasdaq100")
    sessions = inputs["bars"][0]["sessions"]
    sessions.remove(sessions[1])
    sessions.append(date(2026, 11, 26))
    sessions.sort()
    inputs["bars"].pop(2)
    code, report = _cli(inputs, tmp_path, capsys, index="nasdaq100")
    assert code == 1
    assert {item["reason"] for item in report["findings"]} >= {
        "sessions_outside_export_calendar", "sessions_omitted_from_header",
    }


@pytest.mark.parametrize(("source", "mutate", "reason"), [
    ("members", lambda rows: rows[1].update(members=["A", "A"]), "members:2: duplicate_member_id"),
    ("pbr", lambda rows: rows[0].update(index="sp500"), "pbr: index_mismatch"),
    ("pbr", lambda rows: rows[0].update(as_of=FIRST), "pbr:3: daily_date_after_source_as_of"),
    ("pbr", lambda rows: rows[0].update(baseline_start=SOURCE_WEEK_END), "pbr: source_as_of_precedes_declared_period"),
    ("bars", lambda rows: rows.__setitem__(1, '{"date":"2025-12-01","bars":{"A":null,"A":[5,4]}}'),
     "bars:2: duplicate_json_key"),
])
def test_invalid_exports_report_the_source_without_building_a_snapshot(tmp_path, capsys, source, mutate, reason):
    inputs = _fixture("kospi")
    mutate(inputs[source])
    assert _cli(inputs, tmp_path, capsys) == (2, {"status": "invalid", "reason": reason})
