import json
import sys
from datetime import UTC, date, datetime, timedelta

import pytest

from desk import krx, market_calendar, market_diagnosis
from tests.test_api import OWNER, PASSWORD, _client

FRIDAY = date(2026, 11, 27)
THURSDAY = FRIDAY - timedelta(days=1)
MONDAY = FRIDAY - timedelta(days=4)
WEDNESDAY = MONDAY + timedelta(days=2)
AFTER_RELEASE = datetime(2026, 11, 26, 23, 30, tzinfo=UTC)
ROUTE = "/api/market/diagnosis"


def _export(sessions, rows, *, as_of=THURSDAY, breadth=None, pbr=None, baseline_start=date(2024, 1, 1),
            index="kospi"):
    header = {"version": 1, "index": index, "sessions": sessions, "as_of": as_of,
              "breadth_source": breadth, "pbr_source": pbr, "baseline_start": baseline_start}
    return [json.dumps(row, default=str) for row in (header, *rows)]


def test_breadth_uses_point_in_time_members_and_day_weighting_with_missing_observations():
    sessions = krx.open_days(date(2025, 9, 1), FRIDAY)
    flat = {ticker: (10, 5) for ticker in ("A", "B", "OUT", "IN")}
    rows = [{"date": day, "bars": flat} for day in sessions if day < MONDAY]
    members = ["A", "B", "IN", "NEW"]
    rows.extend([
        {"date": MONDAY, "members": members,
         "bars": {"A": (11, 5), "B": (10, 4), "OUT": (50, 1), "IN": (12, 3), "NEW": (20, 2)}},
        {"date": MONDAY + timedelta(days=1), "members": members,
         "bars": {"A": (12, 5), "B": (10, 5), "IN": None, "NEW": (20, 2)}},
        {"date": WEDNESDAY, "bars": {"A": (12, 5)}},
        {"date": THURSDAY, "members": members,
         "bars": {"A": (12, 5), "B": (10, 0), "IN": (30, 1), "NEW": (20, 2)}},
    ])
    snapshot = market_diagnosis.build(_export(sessions, rows, breadth="Approved fixture"))
    week = snapshot.breadth[-1]
    assert (week.week, week.as_of, week.partial) == (MONDAY, THURSDAY, True)
    assert week.coverage.model_dump() == {"observed_days": 3, "expected_days": 4}
    assert (week.sample_size, week.eligible_members) == (6, 12)
    assert week.high_pct == pytest.approx((2 / 3 * 100 + 50) / 3)
    assert week.low_pct == pytest.approx(2 / 3 * 100 / 3)
    assert week.value == pytest.approx(50 / 3)


@pytest.mark.parametrize("index", list(market_diagnosis.MARKETS))
@pytest.mark.parametrize("bad_bar_offset", [-1, -10], ids=["entry-day", "warmup"])
def test_boolean_adjusted_price_is_missing_at_the_entry_boundary(index, bad_bar_offset):
    market = market_diagnosis.MARKETS[index]
    sessions = market_diagnosis._sessions(market, date(2025, 9, 1), FRIDAY)[-market_diagnosis.LOOKBACK:]
    rows = [{"date": day, "bars": {ticker: (10, 5) for ticker in ("STAY", "IN", "OUT")}} for day in sessions]
    rows[0]["members"] = ["STAY", "OUT"]
    rows[-1]["members"] = ["STAY", "IN"]
    rows[-1]["bars"] = {"STAY": (11, 5), "IN": (11, 4), "OUT": (50, 1)}
    rows[bad_bar_offset]["bars"]["IN"] = (11, True)

    snapshot = market_diagnosis.build(_export(sessions, rows, as_of=FRIDAY, index=index,
                                             breadth="Approved format fixture"))
    week = snapshot.breadth[-1]
    assert (week.sample_size, week.eligible_members) == (1, 2)
    assert (week.high_pct, week.low_pct, week.value) == (100, 0, 100)


def test_builder_rejects_ambiguous_duplicate_adjusted_prices():
    sessions = krx.open_days(date(2025, 9, 1), FRIDAY)[-market_diagnosis.LOOKBACK:]
    rows = [{"date": day, "bars": {"IN": (10, 5)}} for day in sessions[:-1]]
    lines = _export(sessions, rows, as_of=FRIDAY, breadth="Approved format fixture")
    lines.append(f'{{"date":"{FRIDAY}","members":["IN"],"bars":{{"IN":null,"IN":[11,5]}}}}')
    with pytest.raises(ValueError, match="duplicate_json_key"):
        market_diagnosis.build(lines)


def test_a_record_requires_252_sessions_and_expires_when_the_previous_extreme_leaves():
    window = market_diagnosis.PriceWindow()
    assert window.push(0, 500, 1) is None
    for i in range(1, 251):
        assert window.push(i, 20, 10) is None
    assert window.push(251, 21, 9) == (False, False)
    assert window.push(252, 22, 8) == (True, True)
    assert window.push(254, 23, 7) is None


def _pbr_export():
    sessions = krx.open_days(date(2024, 1, 1), FRIDAY)
    pbrs = {day: 2 for day in sessions if day < date(2024, 1, 8)}
    pbrs.update({day: 4 for day in sessions if date(2026, 11, 16) <= day < MONDAY})
    pbrs.update({date(2026, 11, 9): 100, date(2026, 11, 16): 3, date(2026, 11, 17): 5,
                 MONDAY: 5, MONDAY + timedelta(days=1): 6, WEDNESDAY: 0, THURSDAY: 7})
    return _export(sessions, [{"date": day, "pbr": pbrs[day]} for day in sessions if day in pbrs],
                   pbr="Official index PBR fixture")


def test_pbr_baseline_ignores_future_partial_and_missing_weeks_and_is_range_invariant(tmp_path):
    snapshot = market_diagnosis.build(_pbr_export())
    path = tmp_path / "kospi.json"
    market_diagnosis.publish(snapshot, path)
    reader = market_diagnosis.Diagnosis(path)
    views = [reader.read("kospi", span, AFTER_RELEASE) for span in ("1y", "3y", "max")]
    assert [sum(point.value is not None for point in v["pbr"]["series"]) for v in views] == [3, 4, 4]
    assert views[0]["pbr"]["series"][0].week > views[1]["pbr"]["series"][0].week
    assert all(v["pbr"]["baseline"] == views[0]["pbr"]["baseline"] for v in views)
    baseline = views[0]["pbr"]["baseline"]
    assert (baseline.start, baseline.end, baseline.count) == (date(2024, 1, 1), date(2026, 11, 20), 2)
    assert (baseline.sd, baseline.mean, baseline.minus_1sd, baseline.plus_1sd) == (1, 3, 2, 4)
    assert (baseline.minus_2sd, baseline.plus_2sd) == (1, 5)
    pbr = views[0]["pbr"]
    assert pbr["status"] == "ok" and views[0]["breadth"]["status"] == "missing"
    assert pbr["latest"].value == 6 and pbr["latest"].partial
    assert pbr["latest"].coverage.model_dump() == {"observed_days": 3, "expected_days": 4}
    assert reader.read("kospi", "1y", datetime(2026, 11, 30, 0, 30, tzinfo=UTC))["pbr"]["status"] == "stale"
    early = market_diagnosis.build(_pbr_export(), date(2026, 11, 16))
    assert early.pbr[-1].partial and early.pbr[-1].value == 3
    market_diagnosis.publish(early, path)
    early_view = market_diagnosis.Diagnosis(path).read("kospi", "max", AFTER_RELEASE)
    assert early_view["pbr"]["baseline"].count == 1
    assert early_view["pbr"]["baseline"].reason == "insufficient_weeks"
    assert early_view["pbr"]["interpretation"] is None


def test_valid_zero_and_null_week_and_stale_cutoff_are_distinct(tmp_path):
    path = tmp_path / "kospi.json"
    previous_week = MONDAY - timedelta(days=7)
    sessions = [d for d in krx.open_days(date(2025, 9, 1), FRIDAY)]
    rows = [{"date": d, "bars": {"A": (10, 5)}} for d in sessions if d <= THURSDAY]
    rows[sessions.index(THURSDAY)]["members"] = ["A"]
    snapshot = market_diagnosis.build(_export(sessions, rows, breadth="Approved fixture"))
    market_diagnosis.publish(snapshot, path)
    reader = market_diagnosis.Diagnosis(path)
    breadth = reader.read("kospi", "1y", AFTER_RELEASE)["breadth"]
    assert breadth["latest"].value == 0 and breadth["status"] == "ok"
    old_week = next(p for p in breadth["series"] if p.week == previous_week)
    assert old_week.value is None and old_week.as_of is None

    # At the release boundary a previously current Wednesday is stale when Thursday is missing.
    wednesday = THURSDAY - timedelta(days=1)
    rows[sessions.index(THURSDAY)].pop("members")
    rows[sessions.index(wednesday)]["members"] = ["A"]
    market_diagnosis.publish(market_diagnosis.build(_export(sessions, rows, breadth="Approved fixture")), path)
    reader = market_diagnosis.Diagnosis(path)
    assert reader.read("kospi", "max", AFTER_RELEASE - timedelta(seconds=1))["breadth"]["status"] == "ok"
    assert reader.read("kospi", "max", AFTER_RELEASE)["breadth"]["status"] == "stale"


def test_cached_snapshot_refreshes_and_invalid_or_unknown_sources_fail_closed(tmp_path):
    path = tmp_path / "kospi.json"
    reader = market_diagnosis.Diagnosis(path)
    assert reader.read("kospi", "3y", AFTER_RELEASE)["pbr"]["status"] == "missing"
    market_diagnosis.publish(market_diagnosis.build(_pbr_export()), path)
    assert reader.read("kospi", "max", AFTER_RELEASE)["pbr"]["status"] == "missing"
    reader.cache.clear()  # represents expiry
    assert reader.read("kospi", "1y", AFTER_RELEASE)["pbr"]["status"] == "ok"
    assert reader.read("nasdaq100", "1y", AFTER_RELEASE)["pbr"]["status"] == "unsupported"
    path.write_text('{"index": "sp500"}', encoding="utf-8")
    reader.cache.clear()
    assert reader.read("kospi", "1y", AFTER_RELEASE)["pbr"]["status"] == "missing"


def test_cli_keeps_previous_snapshot_if_input_cannot_be_built(tmp_path, monkeypatch):
    source, output = tmp_path / "export.jsonl", tmp_path / "market-diagnosis" / "kospi.json"
    lines = _pbr_export()
    source.write_text("\n".join(lines), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["market_diagnosis", "--input", str(source), "--out", str(output)])
    market_diagnosis.main()
    snapshot = output.read_bytes()
    assert market_diagnosis.Snapshot.model_validate_json(snapshot).pbr[-1].value == 6

    source.write_text("\n".join([*lines[:2], *lines[1:]]), encoding="utf-8")
    with pytest.raises(ValueError, match="unique exchange sessions"):
        market_diagnosis.main()
    assert output.read_bytes() == snapshot


def test_diagnosis_route_requires_session_validates_query_and_serializes_latest(db_url, monkeypatch, tmp_path):
    path = tmp_path / "kospi.json"
    market_diagnosis.publish(market_diagnosis.build(_pbr_export()), path)
    monkeypatch.setattr(market_diagnosis, "DEFAULT_PATH", path)
    read = market_diagnosis.Diagnosis.read
    monkeypatch.setattr(market_diagnosis.Diagnosis, "read",
                        lambda reader, index, span, **kw: read(reader, index, span, AFTER_RELEASE, **kw))
    with _client(db_url, login=False) as client:
        assert client.get(ROUTE).status_code == 401
        assert client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD}).status_code == 204
        response = client.get(ROUTE, params={"index": "kospi", "range": "max"})
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "private, no-store"
        out = response.json()
        assert out["as_of"] == THURSDAY.isoformat() and out["range"] == "max"
        assert out["pbr"]["latest"]["value"] == 6 and out["pbr"]["baseline"]["mean"] == 3
        assert out["breadth"]["status"] == "missing" and out["breadth"]["latest"] is None
        for index in ("nasdaq100", "sp500"):
            item = client.get(ROUTE, params={"index": index}).json()
            assert item["index"] == index and item["pbr"]["status"] == item["breadth"]["status"] == "unsupported"
            assert item["pbr"]["series"] == [] and item["breadth"]["series"] == []
        assert client.get(ROUTE, params={"index": "../../x"}).status_code == 422
        assert client.get(ROUTE, params={"range": "5y"}).status_code == 422


def _us_sessions(first, last):
    return [first + timedelta(days=i) for i in range((last - first).days + 1)
            if market_calendar.is_open("us", first + timedelta(days=i))]


def test_us_exports_use_local_holidays_and_do_not_learn_from_future_observations(tmp_path):
    sessions = _us_sessions(date(2025, 6, 2), FRIDAY)
    first_week = date(2025, 6, 2)
    prior_week = date(2026, 11, 16)
    early_close = datetime(2026, 11, 27, 18, tzinfo=UTC)
    pbrs = {d: 2 if d < first_week + timedelta(days=7) else 4
            for d in sessions if d < first_week + timedelta(days=7) or prior_week <= d < MONDAY}
    pbrs.update({MONDAY: 6, date(2026, 11, 24): 8, FRIDAY: 1000})
    rows = [{"date": d, "pbr": value} for d, value in pbrs.items()]
    snapshot = market_diagnosis.build(_export(sessions, rows, index="nasdaq100", as_of=FRIDAY, pbr="NDX fixture"),
                                      as_of=date(2026, 11, 25))
    assert snapshot.pbr[-1].value == 7
    assert snapshot.pbr[-1].partial
    assert snapshot.pbr[-1].coverage.model_dump() == {"observed_days": 2, "expected_days": 3}
    market_diagnosis.publish(snapshot, tmp_path / "nasdaq100.json")
    reader = market_diagnosis.Diagnosis(tmp_path / "kospi.json")
    views = [reader.read("nasdaq100", span, early_close - timedelta(seconds=1)) for span in ("1y", "3y", "max")]
    assert all(v["pbr"]["baseline"].mean == 3 and v["pbr"]["baseline"].sd == 1 for v in views)
    assert all(v["pbr"]["status"] == "stale" and v["breadth"]["status"] == "missing" for v in views)
    assert views[0]["pbr"]["series"][0].week > views[1]["pbr"]["series"][0].week
    assert reader.read("sp500", "max", early_close)["pbr"]["status"] == "unsupported"


@pytest.mark.parametrize(("day", "close_utc", "week_end"), [
    (date(2026, 3, 6), 21, date(2026, 3, 6)),    # EST
    (date(2026, 3, 9), 20, date(2026, 3, 13)),   # EDT
    (FRIDAY, 18, FRIDAY),                        # Thanksgiving Friday
])
def test_us_reader_uses_new_york_close_including_dst_and_half_days(tmp_path, day, close_utc, week_end):
    close = datetime(day.year, day.month, day.day, close_utc, tzinfo=UTC)
    prior = market_calendar.previous_open("us", day)
    sessions = _us_sessions(prior, week_end)
    rows = [{"date": prior, "pbr": 2}]
    file = tmp_path / "sp500.json"
    reader = market_diagnosis.Diagnosis(tmp_path / "kospi.json")
    historical = market_diagnosis.build(_export(sessions, rows, index="sp500", as_of=day, pbr="SPX fixture"),
                                        as_of=prior)
    market_diagnosis.publish(historical, file)
    assert reader.read("sp500", "1y", close - timedelta(seconds=1))["pbr"]["status"] == "ok"
    assert reader.read("sp500", "1y", close)["pbr"]["status"] == "stale"
    rows.append({"date": day, "pbr": 4})
    market_diagnosis.publish(market_diagnosis.build(_export(sessions, rows, index="sp500", as_of=day,
                                                          pbr="SPX fixture")), file)
    reader.cache.clear()
    assert reader.read("sp500", "1y", close - timedelta(seconds=1))["pbr"]["status"] == "missing"
    latest = reader.read("sp500", "1y", close)
    assert latest["pbr"]["status"] == "ok" and latest["pbr"]["latest"].as_of == day


@pytest.mark.parametrize("bad_day", [THURSDAY, FRIDAY + timedelta(days=1)])
def test_us_exports_reject_non_session_dates_and_missing_sessions(bad_day):
    sessions = _us_sessions(MONDAY, FRIDAY)
    with pytest.raises(ValueError, match="US calendar"):
        market_diagnosis.build(_export(sorted([*sessions, bad_day]), [], index="sp500", as_of=FRIDAY))
    with pytest.raises(ValueError, match="US calendar"):
        market_diagnosis.build(_export(sessions[:-1], [], index="sp500", as_of=FRIDAY))


def test_cli_selects_the_input_index_file_and_reader_rejects_mixed_or_future_snapshots(tmp_path, monkeypatch):
    default_path = tmp_path / "kospi.json"
    monkeypatch.setattr(market_diagnosis, "DEFAULT_PATH", default_path)
    kospi = market_diagnosis.build(_pbr_export())
    market_diagnosis.publish(kospi, default_path)
    sessions = _us_sessions(MONDAY, FRIDAY)
    source = tmp_path / "index.jsonl"
    source.write_text("\n".join(_export(sessions, [{"date": FRIDAY, "pbr": 3}], index="nasdaq100",
                                        as_of=FRIDAY, pbr="NDX fixture")), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["market_diagnosis", "--input", str(source)])
    market_diagnosis.main()
    assert market_diagnosis.Snapshot.model_validate_json(default_path.read_bytes()) == kospi
    nasdaq = tmp_path / "nasdaq100.json"
    ndx_snapshot = market_diagnosis.Snapshot.model_validate_json(nasdaq.read_bytes())
    with pytest.raises(ValueError, match="another index"):
        market_diagnosis.publish(ndx_snapshot, default_path)
    assert market_diagnosis.Snapshot.model_validate_json(default_path.read_bytes()) == kospi
    sp500 = tmp_path / "sp500.json"
    sp500.write_bytes(nasdaq.read_bytes())
    reader = market_diagnosis.Diagnosis()
    after_close = datetime(2026, 11, 27, 19, tzinfo=UTC)
    assert reader.read("nasdaq100", "max", after_close)["pbr"]["latest"].value == 3
    assert reader.read("sp500", "max", after_close)["pbr"]["status"] == "unsupported"
    assert reader.read("kospi", "max", after_close)["pbr"]["latest"].value == 6

    data = json.loads(nasdaq.read_bytes())
    data["as_of"] = "2026-11-25"  # packaged Friday would now be beyond the claimed cutoff
    nasdaq.write_text(json.dumps(data), encoding="utf-8")
    reader.cache.clear()
    assert reader.read("nasdaq100", "max", after_close)["pbr"]["status"] == "unsupported"


def test_kospi_builder_rejects_a_missing_open_session_and_an_added_holiday():
    monday = date(2026, 10, 5)
    holiday = date(2026, 10, 9)
    sessions = krx.open_days(monday, holiday)
    for invalid in (sessions[:-1], [*sessions, holiday]):
        with pytest.raises(ValueError, match="KR calendar"):
            market_diagnosis.build(_export(invalid, [], as_of=holiday))


def test_pbr_baseline_omits_the_first_week_if_calendar_starts_midweek():
    first = date(2026, 11, 25)
    last = date(2026, 12, 4)
    sessions = krx.open_days(first, last)
    rows = [{"date": day, "pbr": 9 if day <= FRIDAY else 2} for day in sessions]
    snapshot = market_diagnosis.build(_export(sessions, rows, as_of=last, pbr="PBR fixture"))
    first_week = snapshot.pbr[0]
    assert first_week.coverage.model_dump() == {"observed_days": 3, "expected_days": 5}
    assert market_diagnosis._baseline(snapshot).count == 1


def test_builder_rejects_a_row_after_the_export_cutoff_even_in_historical_replay():
    sessions = _us_sessions(MONDAY, FRIDAY)
    rows = [{"date": MONDAY, "pbr": 3}, {"date": MONDAY + timedelta(days=1), "pbr": 4}, {"date": FRIDAY, "pbr": 99}]
    with pytest.raises(ValueError, match="after export as-of"):
        market_diagnosis.build(_export(sessions, rows, index="sp500", as_of=FRIDAY - timedelta(days=2),
                                       pbr="SPX fixture"), as_of=MONDAY)


def test_us_breadth_uses_252_open_sessions_across_a_holiday(tmp_path):
    sessions = _us_sessions(date(2025, 9, 1), FRIDAY)[-252:]
    rows = [{"date": d, "bars": {"stock": (10, 5)}} for d in sessions]
    rows[-1].update(members=["stock"], bars={"stock": (11, 5)})
    rows[-2].update(members=["stock"])
    snapshot = market_diagnosis.build(_export(sessions, rows, index="nasdaq100", as_of=FRIDAY,
                                             breadth="NDX breadth fixture"))
    market_diagnosis.publish(snapshot, tmp_path / "nasdaq100.json")
    result = market_diagnosis.Diagnosis(tmp_path / "kospi.json").read(
        "nasdaq100", "1y", datetime(2026, 11, 27, 18, tzinfo=UTC))
    latest = result["breadth"]["latest"]
    assert result["breadth"]["status"] == "ok" and result["pbr"]["status"] == "missing"
    assert latest.value == 100 and latest.sample_size == 1 and latest.eligible_members == 2
    assert latest.as_of == FRIDAY and not latest.partial
    assert latest.coverage.model_dump() == {"observed_days": 1, "expected_days": 4}


@pytest.mark.parametrize("index", ["nasdaq100", "sp500"])
def test_us_breadth_uses_adjusted_pre_entry_prices_across_a_split_and_holiday(index):
    sessions = _us_sessions(date(2025, 9, 1), FRIDAY)[-(market_diagnosis.LOOKBACK + 1):]
    assert sessions[-2:] == [WEDNESDAY, FRIDAY]  # Thanksgiving is closed.
    # IN's pre-split raw range of [40, 20] is already on the post-split scale after a 2-for-1 split.
    rows = [{"date": day, "bars": {"IN": (20, 10), "OUT": (20, 10)}} for day in sessions]
    rows[-2].update(members=["OUT"], bars={"IN": (20, 10), "OUT": (20, 9)})
    rows[-1].update(members=["IN"], bars={"IN": (21, 10), "OUT": (100, 1)})

    snapshot = market_diagnosis.build(_export(sessions, rows, index=index, as_of=FRIDAY,
                                             breadth="Synthetic split-adjusted prices"))

    week = snapshot.breadth[-1]
    assert (week.week, week.as_of, week.partial) == (MONDAY, FRIDAY, False)
    assert week.coverage.model_dump() == {"observed_days": 2, "expected_days": 4}
    assert (week.sample_size, week.eligible_members) == (2, 2)
    assert (week.high_pct, week.low_pct, week.value) == (50, 50, 0)


def test_pending_marks_a_source_not_connected_yet_but_not_a_damaged_file(tmp_path):
    # #1290 the card says "원천 준비 중" only when there is nothing to connect to yet (#1034)
    path = tmp_path / "kospi.json"
    none = market_diagnosis.Diagnosis(path).read("kospi", "1y", AFTER_RELEASE)
    assert none["breadth"]["pending"] and none["pbr"]["pending"]                  # no snapshot file
    sessions = [d for d in krx.open_days(date(2025, 9, 1), FRIDAY)]
    rows = [{"date": d, "bars": {"A": (10, 5)}} for d in sessions if d <= THURSDAY]
    rows[sessions.index(THURSDAY)]["members"] = ["A"]
    market_diagnosis.publish(market_diagnosis.build(_export(sessions, rows, breadth="Approved fixture")), path)
    got = market_diagnosis.Diagnosis(path).read("kospi", "1y", AFTER_RELEASE)
    assert not got["breadth"]["pending"] and got["pbr"]["pending"]                # a snapshot without a PBR source
    path.write_text("{broken", encoding="utf-8")
    damaged = market_diagnosis.Diagnosis(path).read("kospi", "1y", AFTER_RELEASE)
    assert damaged["breadth"]["status"] == "missing" and not damaged["breadth"]["pending"]   # a fault, not "not yet"


def test_unconfigured_us_index_explains_its_missing_license_instead_of_a_synthetic_value(tmp_path):
    # #1034 원천 확인 표: 승인 스냅숏이 없는 미국 지수는 값 없이 지수별 사유만 돌려준다
    reader = market_diagnosis.Diagnosis(tmp_path / "kospi.json")
    for index in ("nasdaq100", "sp500"):
        got = reader.read(index, "3y", AFTER_RELEASE)
        for name in ("breadth", "pbr"):
            assert got[name]["status"] == "unsupported" and got[name]["pending"]
            assert got[name]["reason"] == market_diagnosis.UNSUPPORTED_REASONS[index]
            assert got[name]["series"] == [] and got[name]["latest"] is None
