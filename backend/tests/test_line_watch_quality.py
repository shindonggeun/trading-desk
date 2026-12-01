import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from desk import line_watch_quality as quality
from desk.line_watch_bars import MINUTES, TIMEFRAMES

START = datetime(2026, 11, 2, 14, 30, tzinfo=UTC)
CUTOFF = START + timedelta(weeks=4)


def _frame(timeframe):
    series = {"symbol": "NQ=F", "product": "synthetic-nq", "timeframe": timeframe}
    width = timedelta(minutes=MINUTES[timeframe])
    end = START + width
    later = end + timedelta(seconds=30)
    stop = later + width
    bars = [
        {"series": series, "source": "fixture", "index": 0, "at": START.isoformat(), "end": end.isoformat(),
         "available_at": end.isoformat(), "low": 99, "high": 101, "close": 100},
        {"series": series, "source": "fixture", "index": 1, "at": later.isoformat(), "end": stop.isoformat(),
         "available_at": stop.isoformat(), "low": 98, "high": 111, "close": 105},
    ]
    alert = {"series": series, "source": "fixture", "message_id": "case-1", "bar_at": START.isoformat(),
             "observed_at": end.isoformat(), "rule": "touch_support", "levels": {"target": 110, "invalidation": 95}}
    return {"series": series, "bars": bars, "alerts": [alert],
            "session_ends": [{"bar_at": START.isoformat(), "last_index": 1}]}


def _document(*frames):
    return {"schema_version": 1, "as_of": CUTOFF.isoformat(), "horizon": 1, "frames": list(frames)}


def test_cli_uses_eight_timeframes_and_separates_window_reasons(tmp_path):
    frames = {tf: _frame(tf) for tf in TIMEFRAMES}
    touch = frames["5m"]["alerts"][0]
    frames["5m"]["alerts"] += [dict(touch), {**touch, "message_id": "case-2"}]
    frames["10m"]["session_ends"][0]["last_index"] = 0
    frames["15m"]["bars"][1]["index"] = 2
    frames["15m"]["session_ends"][0]["last_index"] = 2
    frames["60m"]["bars"][1]["available_at"] = (CUTOFF + timedelta(seconds=1)).isoformat()
    frames["120m"]["alerts"][0]["levels"] = None
    frames["240m"]["bars"].pop(0)
    frames["1d"]["bars"].pop()
    frames["1w"]["alerts"].clear()

    path = tmp_path / "evidence.json"
    path.write_text(json.dumps(_document(*frames.values())), encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, "-m", "desk.line_watch_quality", str(path)],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, encoding="utf-8", check=False,
    )
    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout)
    rows = report["frames"]
    assert list(rows) == list(TIMEFRAMES) and not report["not_provided_timeframes"]
    assert rows["5m"]["reaction"] == {"target_first": 1}
    assert rows["5m"]["input_signals"] == 3 and rows["5m"]["unique_signals"] == 1
    assert rows["5m"]["duplicate_signals"] == 2 and rows["5m"]["duplicate_rate"] == pytest.approx(2 / 3)
    for tf, reason in (("10m", "session_end"), ("15m", "bar_gap"), ("60m", "after_cutoff"),
                       ("1d", "history_exhausted")):
        assert rows[tf]["window_coverage"] == {reason: 1}
        assert rows[tf]["reaction"] == {"incomplete": 1}
    assert rows["120m"]["reaction"] == {"levels_missing": 1}
    assert rows["240m"]["signal_status"] == {"unmatched": 1}
    assert rows["240m"]["validation"][0]["code"] == "anchor_bar_missing"
    assert rows["1w"]["input_signals"] == 0 and rows["1w"]["duplicate_rate"] is None


@pytest.mark.parametrize("ends", [[], [{"bar_at": START.isoformat(), "last_index": -1}],
                                  [{"bar_at": START.isoformat(), "last_index": 0}] * 2])
def test_invalid_session_boundary_is_rejected(ends):
    frame = _frame("5m")
    frame["session_ends"] = ends
    with pytest.raises(ValueError):
        quality.build_report(_document(frame))


def test_absent_frames_and_mixed_products_cannot_appear_as_zero_samples():
    frame = _frame("5m")
    result = quality.build_report(_document(frame))
    assert result["not_provided_timeframes"] == list(TIMEFRAMES[1:])
    with pytest.raises(ValueError, match="distinct timeframes"):
        quality.build_report(_document(frame, frame))
    other = _frame("10m")
    other["series"] = {**other["series"], "product": "mixed-contract"}
    with pytest.raises(ValueError, match="one product"):
        quality.build_report(_document(frame, other))


def test_reaction_is_retained_when_the_session_ends_before_n_bars():
    frame = _frame("5m")
    document = _document(frame)
    document["horizon"] = 2
    row = quality.build_report(document)["frames"]["5m"]
    assert row["reaction"] == {"target_first": 1}
    assert row["window_coverage"] == {"session_end": 1}
