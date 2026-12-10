"""#858 the cold first look's CPU cuts give the same answers to the last bit: each rewritten function against the
code it replaced, on random bars with ties, flat runs and short series."""

import random
import statistics
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

import pytest

from desk import prices, sr, trend, weekly_map
from desk.broker import Bar


def _old_swing_idx(bars, k, field):
    pick = min if field == "low" else max
    return [i for i in range(k, len(bars) - k)
            if bars[i][field] == pick(b[field] for b in bars[i - k:i + k + 1])]


def _old_swings(bars, k, timeframe, label, weight, half_life=timedelta(days=sr.HALF_LIFE_DAYS), atr=None):
    out = []
    ages = sr._ages(bars, timeframe, half_life)
    hi_after, lo_after = [float("-inf")] * (len(bars) + 1), [float("inf")] * (len(bars) + 1)
    for j in range(len(bars) - 1, -1, -1):
        hi_after[j] = max(hi_after[j + 1], bars[j]["close"])
        lo_after[j] = min(lo_after[j + 1], bars[j]["close"])
    for i in range(k, len(bars) - k):
        window = bars[i - k:i + k + 1]
        decayed = weight * 0.5 ** ages[i]
        if decayed < 1e-6:
            continue
        if bars[i]["high"] == max(b["high"] for b in window):
            broken = bool(atr and hi_after[i + 1] > bars[i]["high"] + sr.BROKEN_ATR * atr)
            out.append(sr._Candidate(bars[i]["high"], timeframe, f"{label} 스윙 고점" + (" (돌파됨)" if broken else ""),
                                     decayed * (sr.BROKEN_FACTOR if broken else 1.0),
                                     max(bars[i]["open"], bars[i]["close"])))
        if bars[i]["low"] == min(b["low"] for b in window):
            broken = bool(atr and lo_after[i + 1] < bars[i]["low"] - sr.BROKEN_ATR * atr)
            out.append(sr._Candidate(bars[i]["low"], timeframe, f"{label} 스윙 저점" + (" (이탈됨)" if broken else ""),
                                     decayed * (sr.BROKEN_FACTOR if broken else 1.0),
                                     min(bars[i]["open"], bars[i]["close"])))
    return out


def _bars(rng: random.Random, n: int, ties: bool) -> list[dict]:
    start = datetime(2026, 1, 5, tzinfo=UTC)
    out, close = [], 100.0
    for i in range(n):
        close = round(close * (1 + rng.gauss(0, 0.02)), 0 if ties else 4)   # whole numbers: many equal highs
        high, low = close + abs(rng.gauss(0, 1)), close - abs(rng.gauss(0, 1))
        if ties:
            high, low = round(high), round(low)
        out.append({"at": (start + timedelta(days=i)).isoformat(), "open": close, "high": high, "low": low,
                    "close": close, "volume": 1000.0})
    return out


@pytest.mark.parametrize("seed", range(6))
def test_swing_points_are_the_ones_the_generator_found(seed):
    rng = random.Random(seed)
    for n in (0, 1, 2, 5, 9, 63, 200):
        bars = _bars(rng, n, ties=seed % 2 == 0)
        for k in (0, 1, 2, 3, 4, 8, 12):
            for field in ("high", "low"):
                assert trend._swing_idx(bars, k, field) == _old_swing_idx(bars, k, field)
            for atr in (None, 1.5):
                assert sr._swings(bars, k, "1d", "일봉", 1.0, atr=atr) == _old_swings(bars, k, "1d", "일봉", 1.0,
                                                                                      atr=atr)


def test_the_band_spread_is_pstdev_to_the_last_bit():
    """weekly_map.rolling_pstdev: exact integer sums for statistics.pstdev's exact fraction, then its own rounding."""
    rng = random.Random(858)
    cases = [[round(rng.uniform(1, 500), 2) for _ in range(160)],          # prices to the cent
             [rng.uniform(1e-6, 1e6) for _ in range(120)],                 # every magnitude
             [rng.choice([100.0, 100.0, 100.5]) for _ in range(90)],       # flat runs: a zero spread
             [rng.randint(1, 10**6) for _ in range(70)],                   # whole numbers
             [rng.lognormvariate(3, 2) for _ in range(60)],
             [5.0] * 49, []]
    for values in cases:
        for n in (1, 2, 3, 50):
            want = [statistics.pstdev(values[i - n + 1:i + 1]) if i + 1 >= n else None for i in range(len(values))]
            got = weekly_map.rolling_pstdev(values, n)
            assert got == want
            assert [type(v) for v in got] == [type(v) for v in want]


def test_a_band_with_a_nan_takes_pstdev_window_by_window():
    """Not all finite: pstdev's own path, so the same answer or the same error as before (its type differs by Python
    version: AttributeError on 3.12, ValueError on 3.13)."""
    values = [1.0, 2.0, float("nan"), 4.0, 5.0, 6.0]
    with pytest.raises(Exception) as old:
        [statistics.pstdev(values[i - 1:i + 1]) for i in range(1, len(values))]
    with pytest.raises(Exception) as new:
        weekly_map.rolling_pstdev(values, 2)
    assert type(new.value) is type(old.value) and str(new.value) == str(old.value)
    assert weekly_map.rolling_pstdev(values[3:], 2) == [None, statistics.pstdev([4.0, 5.0]),
                                                        statistics.pstdev([5.0, 6.0])]


def test_bar_rows_are_asdict_of_the_bars():
    bars = [Bar("2026-12-10T14:30:00+00:00", 1.5, 2, 0.5, 1.75, 10), Bar("2026-12-10T14:35:00+00:00", 2.0, 3.0,
                                                                         1.0, 2.5, 0.0)]
    rows = prices._rows(bars, ())
    assert rows == [asdict(b) for b in bars]
    assert [list(r) for r in rows] == [list(asdict(b)) for b in bars]     # the same key order
    assert rows[0] is not rows[1] and type(rows[0]["high"]) is int           # values as they are
