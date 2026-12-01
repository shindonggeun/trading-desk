import json
from datetime import date, timedelta

import pytest

from desk import market_calendar
from desk.market_diagnosis import LOOKBACK, MARKETS, Snapshot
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


def _cli(inputs, tmp_path, capsys, *, index="kospi", start=FIRST, as_of=LAST, options=()):
    args = ["--index", index, "--from", start.isoformat(), "--as-of", as_of.isoformat(), *options]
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


def _cut_off_before_last_session(rows):
    rows[0].update(as_of=FIRST, sessions=[FIRST])
    del rows[2:]


def test_stale_pbr_and_null_membership_are_distinguished(tmp_path, capsys):
    inputs = _fixture("sp500")
    _cut_off_before_last_session(inputs["pbr"])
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


@pytest.mark.parametrize(("index", "open_days"), [("kospi", 5), ("nasdaq100", 4), ("sp500", 4)])
def test_import_combines_point_in_time_inputs_and_reports_exclusions(tmp_path, capsys, index, open_days):
    start = date(2026, 11, 23)
    market = MARKETS[index]
    sessions = _fixture(index)["bars"][0]["sessions"]
    while sum(day < start for day in sessions) < LOOKBACK - 1:
        sessions.insert(0, market_calendar.previous_open(market, sessions[0]))
    evaluation = [day for day in sessions if day >= start]
    header = {"index": index, "version": 1, "as_of": SOURCE_WEEK_END, "baseline_start": date(2026, 11, 2)}
    inputs = {
        "members": [{**header, "sessions": evaluation, "breadth_source": "Synthetic roster"},
                    *({"date": day, "members": ["OUT"] if day < FIRST else ["IN", "NEW"], "pbr": 99}
                      for day in evaluation)],
        "bars": [{**header, "sessions": sessions, "breadth_source": "Synthetic adjusted OHLC"},
                 *({"date": day, "bars": {"IN": [21 if day == FIRST else 20, 10],
                                         "OUT": [100, 1] if day >= FIRST else [20, 10],
                                         **({"NEW": [40, 5]} if day >= FIRST else {})}}
                   for day in sessions)],
        "pbr": [{**header, "sessions": evaluation, "pbr_source": "Synthetic PBR"},
                *({"date": day, "pbr": 2 if day <= LAST else 99}
                  for day in evaluation if day != SOURCE_CUTOFF)],
    }
    out = tmp_path / f"{index}.json"
    args = {"index": index, "start": start, "as_of": SOURCE_CUTOFF, "options": ["--out", str(out)]}
    code, rejected = _cli(inputs, tmp_path, capsys, **args)
    assert (code, rejected["status"], rejected["snapshot"]) == (1, "incomplete", None)
    assert not out.exists()

    args["options"].append("--allow-incomplete")
    code, report = _cli(inputs, tmp_path, capsys, **args)
    assert (code, report["status"]) == (0, "incomplete")
    assert report["member_price_history_gaps"][str(FIRST)] == {"NEW": 251}
    assert report["findings"] == [{"source": "pbr", "reason": "missing_observations", "dates": [str(SOURCE_CUTOFF)]}]
    snapshot = Snapshot.model_validate_json(out.read_text(encoding="utf-8"))
    assert (snapshot.index, snapshot.as_of, snapshot.baseline_start) == (index, SOURCE_CUTOFF, start)
    assert snapshot.breadth_source == "Synthetic roster / Synthetic adjusted OHLC"
    assert [point.week for point in snapshot.breadth] == [start, LAST]
    finished, partial = snapshot.breadth
    assert (finished.sample_size, finished.eligible_members) == (open_days, open_days + 1)
    assert finished.value == pytest.approx(100 / open_days)
    assert (partial.sample_size, partial.eligible_members, partial.partial) == (2, 4, True)
    handoff = report["snapshot"]
    assert handoff["breadth"]["status"] == "ok"
    assert handoff["pbr"]["status"] == "stale"
    assert handoff["pbr"]["latest"]["as_of"] == str(LAST)
    assert handoff["pbr"]["last_week"]["coverage"] == {"expected_days": 2, "observed_days": 1}
    assert handoff["pbr"]["last_week"]["value"] == 2
    baseline = handoff["pbr_baseline"]
    assert (baseline["start"], baseline["end"], baseline["count"], baseline["reason"]) == (
        str(start), str(FIRST), 1, "insufficient_weeks",
    )


def test_import_writes_ready_snapshot_and_allows_no_pbr_observations_only_when_explicit(tmp_path, capsys):
    out = tmp_path / "kospi.json"
    inputs = _fixture("kospi")
    args = ["--out", str(out)]
    code, ready = _cli(inputs, tmp_path, capsys, options=args)
    assert (code, ready["status"], ready["snapshot"]["pbr"]["status"]) == (0, "ready", "ok")
    before = out.read_bytes()
    for row in inputs["pbr"][1:]:
        row["pbr"] = None
    assert _cli(inputs, tmp_path, capsys, options=args)[0] == 1
    assert out.read_bytes() == before

    code, incomplete = _cli(inputs, tmp_path, capsys, options=[*args, "--allow-incomplete"])
    assert (code, incomplete["snapshot"]["pbr"]["status"], incomplete["snapshot"]["pbr"]["latest"]) == (
        0, "missing", None,
    )


@pytest.mark.parametrize(("source", "mutate", "reason"), [
    ("members", lambda rows: rows[0].update(breadth_source=" "), "source_unconfirmed"),
    ("pbr", lambda rows: rows[0]["sessions"].remove(SOURCE_WEEK_END), "sessions_omitted_from_header"),
    ("pbr", _cut_off_before_last_session, "source_as_of_before_window_end"),
])
def test_import_cannot_override_metadata_errors(tmp_path, capsys, source, mutate, reason):
    inputs = _fixture("kospi")
    mutate(inputs[source])
    out = tmp_path / "kospi.json"
    out.write_bytes(b"previous snapshot")
    code, report = _cli(inputs, tmp_path, capsys, options=["--out", str(out), "--allow-incomplete"])
    assert (code, report["snapshot"]) == (1, None)
    assert reason in {finding["reason"] for finding in report["findings"]}
    assert out.read_bytes() == b"previous snapshot"


def test_import_respects_declared_pbr_baseline_on_historical_replay(tmp_path, capsys):
    inputs = _fixture("kospi")
    inputs["pbr"][0]["baseline_start"] = SOURCE_CUTOFF
    out = tmp_path / "kospi.json"
    options = ["--out", str(out)]
    code, report = _cli(inputs, tmp_path, capsys, options=options)
    assert (code, report) == (2, {"status": "invalid", "reason": "pbr_baseline_after_requested_as_of"})
    assert not out.exists()

    code, report = _cli(inputs, tmp_path, capsys, as_of=SOURCE_CUTOFF, options=[*options, "--allow-incomplete"])
    assert code == 0
    assert report["snapshot"]["pbr_baseline"]["start"] == str(SOURCE_CUTOFF)
    assert report["snapshot"]["pbr_baseline"]["count"] == 0


@pytest.mark.parametrize(("name", "reason"), [
    ("bars.jsonl", "snapshot_overlaps_input"),
    ("sp500.json", "snapshot_output_index_mismatch"),
    ("directory.json", "snapshot_write_failed"),
])
def test_import_rejects_invalid_destination(tmp_path, capsys, name, reason):
    (tmp_path / "directory.json").mkdir()
    (tmp_path / "sp500.json").write_bytes(b"other snapshot")
    code, report = _cli(_fixture("kospi"), tmp_path, capsys, options=["--out", str(tmp_path / name)])
    assert (code, report) == (2, {"status": "invalid", "reason": reason})
    assert (tmp_path / "sp500.json").read_bytes() == b"other snapshot"
    assert json.loads((tmp_path / "bars.jsonl").read_text(encoding="utf-8").splitlines()[0])["version"] == 1
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "bars.jsonl", "directory.json", "members.jsonl", "pbr.jsonl", "sp500.json",
    ]
