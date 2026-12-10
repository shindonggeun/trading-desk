"""The weekly market map (#202): where the main indices stand on their weekly bars, how far they
could fall or rise, and how often each line held before - in plain Korean for a beginner.

Each index gets, from its weekly bars only up to the week asked for (no look-ahead):

- two long trend lines - the 20-week ("검정선") and the 60-week ("빨간선") moving averages - and
  where the close sits against them; a close under the black line opens the way to the red one;
- the 50-week Bollinger band (2 sigma), the 52-week high / low, the fall's Fibonacci retracements and
  the nearest weekly swing lows / highs as support / resistance;
- this week's candle (a long black / white body, a long lower / upper wick) and a break or reclaim
  of the black line;
- the record behind the lines: after a weekly close broke under the black line (above the red one),
  how often the low reached the red line within ``REACH_WEEKS`` and in how many weeks, and the
  breaks that turned straight back up instead (the V-shaped exceptions, by date); after the low
  first touched the 50-week lower band, how often the close was higher ``REBOUND_WEEKS`` later.

Nothing here is a forecast: every line carries its own record with its sample size. Pure arithmetic
on the bars apart from ``Maps`` (Yahoo weekly bars, cached; desk.api builds one).
"""

from __future__ import annotations

import logging
import math
import statistics
import threading
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from . import pools

log = logging.getLogger(__name__)

VERSION = 3               # 2: position also reads the line order - "rebound" (#508); 3: "reclaimed_red" (#521)
# (symbol, Korean name, fallback symbol when the first has no bars)
TARGETS: tuple[tuple[str, str, str | None], ...] = (
    ("NQ=F", "나스닥100 선물", "^NDX"),
    ("QQQ", "나스닥100 ETF(QQQ)", None),
    ("SOXX", "반도체 ETF(SOXX)", None),
    ("^GSPC", "S&P 500", None),
    ("^KS200", "코스피200", "069500.KS"),     # Yahoo has no KOSPI200 bars: the KODEX 200 ETF tracks it
)
NAMES = {s: name for s, name, _ in TARGETS}
HISTORY_WEEKS = 520            # about ten years of weekly bars for the record
BLACK, RED = 20, 60            # the trend lines (weeks)
BB_WEEKS, BB_SIGMA = 50, 2.0
REACH_WEEKS = 26               # a break under the black line "reached" the red one within this
V_WEEKS = 8                    # ... or turned back above the black line within this: a V exception
REBOUND_WEEKS = 13             # the close this many weeks after a lower-band touch
TOUCH_GAP = 4                  # a new touch needs this many weeks without one
LONG_BODY = 1.5                # a body this many times the 20-week average body is "long"
SWING_K = 3                    # a weekly swing low / high: lower / higher than K weeks either side

# Leveraged and sector tickers whose analysis reads an index map (#202 -> desk.runner note)
UNDERLYING = {
    "SOXL": "SOXX", "SOXS": "SOXX", "USD": "SOXX", "SMH": "SOXX", "SOXX": "SOXX",
    "NVDA": "SOXX", "AMD": "SOXX", "AVGO": "SOXX", "MU": "SOXX", "TSM": "SOXX", "INTC": "SOXX",
    "TQQQ": "QQQ", "SQQQ": "QQQ", "QLD": "QQQ", "QID": "QQQ", "QQQ": "QQQ",
    "SPXL": "^GSPC", "UPRO": "^GSPC", "SPXS": "^GSPC", "SSO": "^GSPC", "SPY": "^GSPC", "VOO": "^GSPC",
    "122630.KS": "^KS200", "252670.KS": "^KS200", "069500.KS": "^KS200", "114800.KS": "^KS200",
}

GLOSSARY = [
    {"term": "주봉", "text": "한 주(월~금) 가격을 막대 하나로 그린 것. 하루하루의 흔들림을 걸러 큰 흐름을 본다."},
    {"term": "장대음봉 · 장대양봉", "text": "그 주에 크게 빠진(음봉) · 크게 오른(양봉) 막대. 평소보다 몸통이 길면 그 방향 힘이 셌다는 뜻."},
    {"term": "검정선 · 빨간선", "text": "여기서는 20주 · 60주 평균 가격선. 검정선 아래로 주봉이 마감하면 다음 받침으로 빨간선을 본다."},
    {"term": "볼린저밴드(50주)", "text": "50주 평균에서 위아래로 표준편차 2배 떨어진 띠. 아래 띠 근처는 과거에 큰 바닥이 자주 나온 자리."},
    {"term": "지지 · 저항", "text": "가격이 내려오다 멈춘(지지) · 올라가다 막힌(저항) 자리. 여러 번 확인될수록 강하다."},
]
CHECKLIST = [
    "지금 사려는 가격이 미리 계획한 자리(지지 · 밴드 하단 등)인가?",
    "바닥 신호가 두 개 이상 겹치는가(밴드 하단 · 지지선 · 아래꼬리 · 과매도)?",
    "이 선이 100% 지켜진다고 믿고 있지 않은가? (아래 '예외' 날짜를 볼 것)",
    "더 빠지면(다음 선까지) 어떻게 할지 — 추가 매수 · 손절 · 기다림이 정해져 있는가?",
]


def _sma(xs: list[float], n: int, i: int) -> float | None:
    return sum(xs[i - n + 1:i + 1]) / n if i + 1 >= n else None


def _pct(a: float | None, b: float | None) -> float | None:
    return round((a / b - 1) * 100, 1) if a is not None and b else None


def week_complete(last_at: str, today: date | None = None) -> bool:
    """A weekly bar is stamped on its Monday: the week is over once its Friday has passed."""
    monday = datetime.fromisoformat(last_at).date()
    return (today or datetime.now(UTC).date()) > monday + timedelta(days=4)


def candle(bars: list[dict], i: int) -> dict:
    """This week's bar in words: a long body, a long wick, or an ordinary week."""
    b = bars[i]
    body = abs(b["close"] - b["open"])
    rng = max(b["high"] - b["low"], 1e-9)
    past = [abs(x["close"] - x["open"]) for x in bars[max(0, i - 20):i]]
    avg = statistics.mean(past) if past else body
    lower = min(b["open"], b["close"]) - b["low"]
    upper = b["high"] - max(b["open"], b["close"])
    change = _pct(b["close"], bars[i - 1]["close"]) if i else None
    if avg and body >= LONG_BODY * avg and body >= 0.5 * rng:
        kind = "long_black" if b["close"] < b["open"] else "long_white"
    elif lower >= 2 * body and lower >= 0.5 * rng:
        kind = "lower_wick"
    elif upper >= 2 * body and upper >= 0.5 * rng:
        kind = "upper_wick"
    else:
        kind = "plain"
    label = {"long_black": "장대음봉", "long_white": "장대양봉", "lower_wick": "아래꼬리(밑에서 되받음)",
             "upper_wick": "윗꼬리(위에서 밀림)", "plain": "보통 주봉"}[kind]
    return {"kind": kind, "label": label, "change_pct": change}


def rolling_pstdev(values: list[float], n: int) -> list[float | None]:
    """``statistics.pstdev`` of each ``n``-long window ending at each index (None before ``n`` values), to the
    last bit. #858 pstdev works the window's variance out exactly as a fraction - (n * sum of squares - square of
    the sum) / n^2 - and returns its correctly rounded square root; here the same exact fraction comes from integer
    sums slid along the values (every float is an integer over a power of two: one common scale makes them all
    integers), and the same rounding (statistics' own) takes its root. One window at a time it was ~100 exact
    fraction sums a weekly map (6 ms of a playbook's 13 on a cold first look). Values that are not all finite
    floats or ints (a NaN, a Decimal) take pstdev window by window, as before."""
    sqrt_of_frac = getattr(statistics, "_float_sqrt_of_frac", None)
    plain = sqrt_of_frac is not None and all(
        type(v) is int or (type(v) is float and math.isfinite(v)) for v in values)
    if not plain:
        return [statistics.pstdev(values[i - n + 1:i + 1]) if i + 1 >= n else None for i in range(len(values))]
    ratios = [v.as_integer_ratio() for v in values]
    scale = max((q.bit_length() - 1 for _, q in ratios), default=0)       # every q is a power of two
    ints = [p << (scale - (q.bit_length() - 1)) for p, q in ratios]
    out: list[float | None] = []
    total = squares = 0
    for i, x in enumerate(ints):
        total += x
        squares += x * x
        if i >= n:
            old = ints[i - n]
            total -= old
            squares -= old * old
        if i + 1 < n:
            out.append(None)
            continue
        num, den = n * squares - total * total, (n * n) << (2 * scale)
        common = math.gcd(num, den)
        out.append(sqrt_of_frac(num // common, den // common))
    return out


class _Series:
    """#1306 what every week of the same bars shares, each worked out once: the moving averages, the band's
    spread, the swing points and the events of the record (a break of the black line, a touch of the lower
    band) with their outcomes. A week's map only reads the entries up to its own week, so ``build`` / ``history``
    for week ``i`` still see ``bars[:i+1]`` only. Every value is the same arithmetic the per-week loops did
    (``_sma``'s sum of the window, ``statistics.pstdev`` of it), so the maps come out the same to the last digit.
    Read from many threads: an entry worked out twice is the same list, and only whole lists are stored."""

    def __init__(self, bars: list[dict]) -> None:
        self.bars = bars
        self.closes = [b["close"] for b in bars]
        self._sma: dict[int, list[float | None]] = {}
        self._sd: list[float | None] | None = None
        self._breaks: dict[tuple[int, int], list[tuple[int, float, int | None, str | None]]] = {}
        self._touches: list[tuple[int, bool | None, str]] | None = None
        self._swings: dict[int, tuple[list[bool], list[bool]]] = {}

    def sma(self, n: int) -> list[float | None]:
        got = self._sma.get(n)
        if got is None:
            closes = self.closes
            got = self._sma[n] = [_sma(closes, n, i) for i in range(len(closes))]
        return got

    def sd(self) -> list[float | None]:
        """The 50-week band's population standard deviation at each week (None before 50 weeks)."""
        got = self._sd
        if got is None:
            closes = self.closes
            got = self._sd = rolling_pstdev(closes, BB_WEEKS)
        return got

    def breaks(self, black_w: int, red_w: int) -> list[tuple[int, float, int | None, str | None]]:
        """Each close under the black line from above it while over the red one, oldest first:
        (week, % to the red line, weeks until the low reached it, the date when it turned back up instead).
        The outcome is (None, None) when the bars end before ``REACH_WEEKS`` passed - pending for every week."""
        key = (black_w, red_w)
        got = self._breaks.get(key)
        if got is not None:
            return got
        bars, closes = self.bars, self.closes
        blacks, reds = self.sma(black_w), self.sma(red_w)
        last = len(bars) - 1
        got = []
        for j in range(max(black_w, red_w), last + 1):
            black, red, prev_black = blacks[j], reds[j], blacks[j - 1]
            if prev_black is not None and closes[j - 1] >= prev_black and closes[j] < black and closes[j] > red:
                gap = (red / closes[j] - 1) * 100
                hit = v_date = None
                if j + REACH_WEEKS <= last:
                    hit = next((w for w in range(1, REACH_WEEKS + 1)
                                if bars[j + w]["low"] <= (reds[j + w] or red)), None)
                    if not hit and any(closes[j + w] >= (blacks[j + w] or black) for w in range(1, V_WEEKS + 1)):
                        v_date = bars[j]["at"][:10]
                got.append((j, gap, hit, v_date))
        self._breaks[key] = got
        return got

    def touches(self) -> list[tuple[int, bool | None, str]]:
        """Each fresh touch of the 50-week lower band, oldest first: (week, closed higher ``REBOUND_WEEKS``
        later - None when the bars end before that, its date). Weeks hugging the band are one touch."""
        got = self._touches
        if got is not None:
            return got
        bars, closes = self.bars, self.closes
        mids, sds = self.sma(BB_WEEKS), self.sd()
        last = len(bars) - 1
        got, last_touch = [], -10 ** 9
        for j in range(max(BLACK, RED), last + 1):
            mid = mids[j]
            if mid is None:
                continue
            touching = bars[j]["low"] <= mid - BB_SIGMA * sds[j]
            fresh = touching and j - last_touch >= TOUCH_GAP
            if touching:
                last_touch = j
            if fresh:
                rebounded = closes[j + REBOUND_WEEKS] > closes[j] if j + REBOUND_WEEKS <= last else None
                got.append((j, rebounded, bars[j]["at"][:10]))
        self._touches = got
        return got

    def swings(self, i: int, k: int = SWING_K) -> tuple[list[float], list[float]]:
        """Weekly swing lows and highs (lower / higher than ``k`` weeks either side) that had both sides
        finished by week ``i``."""
        flags = self._swings.get(k)
        if flags is None:
            bars = self.bars
            lows, highs = [False] * len(bars), [False] * len(bars)
            for j in range(k, len(bars) - k):
                window = bars[j - k:j + k + 1]
                lows[j] = bars[j]["low"] == min(x["low"] for x in window)
                highs[j] = bars[j]["high"] == max(x["high"] for x in window)
            flags = self._swings[k] = (lows, highs)
        lows, highs = flags
        bars = self.bars
        return ([bars[j]["low"] for j in range(k, i - k + 1) if lows[j]],
                [bars[j]["high"] for j in range(k, i - k + 1) if highs[j]])


def line_breaks(bars: list[dict], i: int, black_w: int = BLACK, red_w: int = RED, series: _Series | None = None) -> dict:
    """After a weekly close broke under the ``black_w``-week line while above the ``red_w``-week one,
    up to week ``i``: how often the low reached the red line within ``REACH_WEEKS`` (and in how many
    weeks), and the V-shaped exceptions that took the black line back within ``V_WEEKS`` instead.
    Only breaks whose outcome was known by week ``i``; the rest are ``pending``. ``series`` (#1306): the
    bars' memo, shared by many weeks of the same bars."""
    breaks, reached, weeks_to, v_dates, open_breaks, gaps = 0, 0, [], [], 0, []
    for j, gap, hit, v_date in (series or _Series(bars)).breaks(black_w, red_w):
        if j > i:
            break
        if j + REACH_WEEKS > i:                         # its outcome was not known yet at week i
            open_breaks += 1
            continue
        breaks += 1
        gaps.append(gap)                                # how far down "the way to the red line" was
        if hit:
            reached += 1
            weeks_to.append(hit)
        elif v_date:
            v_dates.append(v_date)
    return {"n": breaks, "reached_red": reached, "rate": round(reached / breaks, 2) if breaks else None,
            "median_weeks": statistics.median(weeks_to) if weeks_to else None,
            "v_count": len(v_dates), "v_exceptions": v_dates[-5:], "pending": open_breaks,
            "gap_pct": round(statistics.median(gaps), 1) if gaps else None, "within_weeks": REACH_WEEKS}


def record(bars: list[dict], i: int, series: _Series | None = None) -> dict:
    """The lines' record up to week ``i`` - only events whose outcome was known by then."""
    series = series or _Series(bars)
    touches, rebounds, deeper, open_touches = 0, 0, [], 0
    for j, rebounded, day in series.touches():
        if j > i:
            break
        if j + REBOUND_WEEKS > i:
            open_touches += 1
        else:
            touches += 1
            if rebounded:
                rebounds += 1
            else:
                deeper.append(day)
    return {
        "black_break": line_breaks(bars, i, series=series),
        "bb_lower_touch": {"n": touches, "rebounded": rebounds,
                           "rate": round(rebounds / touches, 2) if touches else None,
                           "lower_after": deeper[-5:], "pending": open_touches, "after_weeks": REBOUND_WEEKS},
    }


def place(close: float, black: float, red: float) -> str:
    """Where the close sits against both lines (#508), not just against the black one:
    ``above_black`` over both with the lines in order (black over red), ``reclaimed_red`` over both while
    the black line is still under the red one (#521: the red line just won back after a long fall - an early
    rebound, not a long rise), ``between`` under the black but over the red one (black over red),
    ``rebound`` over the black but under the red one (black under red), ``below_red`` under both.
    A close equal to a line counts as on top of it; equal lines count as in order."""
    if close >= black and close >= red:
        return "reclaimed_red" if black < red else "above_black"
    if close >= black:
        return "rebound"
    if close >= red:
        return "between"
    return "below_red"


def build(symbol: str, bars: list[dict], i: int | None = None, today: date | None = None,
          series: _Series | None = None) -> dict | None:
    """The map of ``symbol`` as of week ``i`` (the last bar when None), from ``bars[:i+1]`` only.
    None with fewer than the red line's weeks. ``series`` (#1306): the bars' memo when many weeks are built."""
    i = len(bars) - 1 if i is None else i
    if i + 1 < RED:
        return None
    series = series or _Series(bars)
    closes = series.closes
    close = closes[i]
    black, red = series.sma(BLACK)[i], series.sma(RED)[i]
    mid = series.sma(BB_WEEKS)[i]
    sd = series.sd()[i]
    upper, lower = mid + BB_SIGMA * sd, mid - BB_SIGMA * sd
    year = bars[max(0, i - 51):i + 1]
    hi52, lo52 = max(b["high"] for b in year), min(b["low"] for b in year)
    span = hi52 - lo52
    fib = [{"ratio": r, "price": round(lo52 + r * span, 2)} for r in (0.382, 0.5, 0.618)] if span > 0 else []
    lows, highs = series.swings(i)
    supports = sorted({round(x, 2) for x in lows if x < close}, reverse=True)[:3]
    resistances = sorted({round(x, 2) for x in highs if x > close})[:3]
    prev_black = series.sma(BLACK)[i - 1]
    if prev_black is not None and closes[i - 1] >= prev_black and close < black:
        cross = "broke_black"
    elif prev_black is not None and closes[i - 1] < prev_black and close >= black:
        cross = "reclaimed_black"
    else:
        cross = None
    position = place(close, black, red)
    # the next line each way: under the black line the red one is the floor; under both lines the
    # nearest of the 52-week low and the lower band. Up: the line just above, or the nearest of the
    # 52-week high and the upper band above both lines. In a rebound (#508: the black line under the
    # red one after a long fall, the close between them) the black line is the floor, the red one the ceiling.
    if position == "below_red":
        down = max((x for x in (lower, lo52) if x < close), default=min(lower, lo52))
        up = min(black, red)
    elif position == "rebound":
        down, up = black, red
    else:
        down = red
        up = black if position == "between" else min((x for x in (hi52, upper) if x > close), default=max(hi52, upper))
    rec = record(bars, i, series)
    out = {
        "version": VERSION, "symbol": symbol, "name": NAMES.get(symbol, symbol),
        "week": bars[i]["at"][:10], "week_complete": week_complete(bars[i]["at"], today) if i == len(bars) - 1 else True,
        "close": round(close, 2),
        "lines": {"black": {"weeks": BLACK, "price": round(black, 2), "pct": _pct(black, close)},
                  "red": {"weeks": RED, "price": round(red, 2), "pct": _pct(red, close)}},
        "position": position, "cross": cross,
        "bollinger": {"weeks": BB_WEEKS, "upper": round(upper, 2), "middle": round(mid, 2), "lower": round(lower, 2),
                      "lower_pct": _pct(lower, close), "upper_pct": _pct(upper, close)},
        "range_52w": {"high": round(hi52, 2), "low": round(lo52, 2), "from_high_pct": _pct(close, hi52)},
        "fibonacci": fib, "supports": supports, "resistances": resistances,
        "candle": candle(bars, i),
        "scenario": {"down": {"price": round(down, 2), "pct": _pct(down, close)},
                     "up": {"price": round(up, 2), "pct": _pct(up, close)}},
        "record": rec,
    }
    out["text"] = explain(out)
    return out


def _won(_m: dict, v: float) -> str:
    return f"{v:,.0f}" if v >= 1000 else f"{v:,.2f}"


def explain(m: dict) -> dict:
    """Plain Korean from the numbers above: the bottom line, the lines with their record, the terms
    and the plan checklist. No forecast words - 'opens the way to', 'happened N of M times'."""
    name, close = m["name"], m["close"]
    black, red = m["lines"]["black"], m["lines"]["red"]
    bb, rec = m["bollinger"], m["record"]
    down, up = m["scenario"]["down"], m["scenario"]["up"]
    if m["position"] == "reclaimed_red":
        head = (f"{name}: 주봉이 빨간선(60주선 {_won(m, red['price'])})을 되찾아 두 선 모두 위에 있다. "
                f"다만 검정선(20주선 {_won(m, black['price'])})이 아직 빨간선 아래(역배열)인 초기 반등이라, "
                f"빨간선({red['pct']:+.1f}%) 위에서 주봉 종가가 버티는지가 먼저다.")
    elif m["position"] == "above_black":
        head = (f"{name}: 주봉이 검정선(20주선 {_won(m, black['price'])}) 위에 있다. 검정선을 깨고 마감하면 "
                f"빨간선(60주선 {_won(m, red['price'])}, 지금보다 {red['pct']:+.1f}%)까지 열어 둔다.")
    elif m["position"] == "rebound":
        head = (f"{name}: 주봉이 검정선(20주선 {_won(m, black['price'])}) 위로 올라왔지만 아직 빨간선"
                f"(60주선 {_won(m, red['price'])}, {red['pct']:+.1f}%) 아래다. 긴 하락 뒤 검정선이 빨간선보다 낮은 "
                f"역배열 — 빨간선을 주봉 종가로 넘기 전까지는 반등 시도다.")
    elif m["position"] == "between":
        head = (f"{name}: 주봉이 검정선 아래, 빨간선 위에 있다. 다음 받침 — 빨간선 {_won(m, red['price'])}"
                f"({red['pct']:+.1f}%), 그 아래 50주 볼린저 하단 {_won(m, bb['lower'])}({bb['lower_pct']:+.1f}%).")
    else:
        floors = [f"52주 저점 {_won(m, m['range_52w']['low'])}({_pct(m['range_52w']['low'], close):+.1f}%)"
                  if m["range_52w"]["low"] < close else None,
                  f"50주 볼린저 하단 {_won(m, bb['lower'])}({bb['lower_pct']:+.1f}%)" if bb["lower"] < close else None]
        head = f"{name}: 주봉이 빨간선(60주선) 아래로 내려와 있다."
        if bb["lower"] >= close:
            head += (f" 50주 볼린저 하단({_won(m, bb['lower'])})보다도 아래 — 과거 큰 바닥이 자주 나온 구간이지만"
                     f" 띠 안으로 돌아오는지 먼저 본다.")
        if any(floors):
            head += " 다음 바닥 후보 — " + ", ".join(f for f in floors if f) + "."
    if m["cross"] == "broke_black":
        head += " 이번 주 검정선을 깨고 마감했다."
    elif m["cross"] == "reclaimed_black":
        head += " 이번 주 검정선을 되찾고 마감했다."
    if not m["week_complete"]:
        head += " (이번 주봉은 아직 마감 전)"
    lines = [f"이번 주봉: {m['candle']['label']}"
             + (f" ({m['candle']['change_pct']:+.1f}%)" if m["candle"]["change_pct"] is not None else "") + "."]
    bk = rec["black_break"]
    if bk["n"]:
        # #508 inverted lines (black under red): the record is of breaks with the red line below - say so
        txt = ("(검정선이 빨간선 위에 있던 때의 기록) " if black["price"] < red["price"] else "") + (
               f"과거 검정선 이탈 {bk['n']}번 중 {bk['reached_red']}번이 {bk['within_weeks']}주 안에 빨간선까지 내려갔다"
               + (f"(보통 {bk['median_weeks']:.0f}주)" if bk["median_weeks"] else "") + ".")
        if bk["v_exceptions"]:
            txt += f" 예외 — 바로 검정선을 되찾은 V자: {', '.join(bk['v_exceptions'])}."
        lines.append(txt)
    else:
        lines.append("검정선 이탈 사례가 아직 없어 도달률을 말할 수 없다.")
    bt = rec["bb_lower_touch"]
    if bt["n"]:
        txt = f"50주 볼린저 하단에 닿은 {bt['n']}번 중 {bt['rebounded']}번은 {bt['after_weeks']}주 뒤 더 높았다."
        if bt["lower_after"]:
            txt += f" 그러지 못한 때: {', '.join(bt['lower_after'])}."
        lines.append(txt)
    lines.append(f"다음 선 — 아래 {_won(m, down['price'])}({down['pct']:+.1f}%), 위 {_won(m, up['price'])}"
                 f"({up['pct']:+.1f}%). 예측이 아니라 가격이 과거에 멈춘 자리다.")
    return {"headline": head, "lines": lines, "glossary": GLOSSARY, "checklist": CHECKLIST}


_CANDLE_EN = {"long_black": "a long down candle", "long_white": "a long up candle", "lower_wick": "a long lower wick",
              "upper_wick": "a long upper wick", "plain": "an ordinary candle"}


def note(m: dict | None, for_ticker: str) -> str | None:
    """One English line for the agents of a leveraged or sector ticker (desk.runner)."""
    if not m:
        return None
    bk = m["record"]["black_break"]
    where = {"above_black": "above its 20-week and 60-week lines",
             "reclaimed_red": "back above its 60-week line (and its 20-week one) with the 20-week still under the "
                              "60-week after a long fall (an early rebound, not a long rise yet)",
             "between": "under its 20-week but above its 60-week line",
             "rebound": "back above its 20-week line but still under its 60-week line, the 20-week under the 60-week "
                        "after a long fall (a rebound attempt, not a turn yet)",
             "below_red": "under its 20-week and 60-week lines"}[m["position"]]
    rate = f"; past 20-week breaks reached the 60-week line {bk['reached_red']}/{bk['n']}" if bk["n"] else ""
    return (f"Weekly map of {m['symbol']} (the index behind {for_ticker}, week of {m['week']}): close {m['close']}, "
            f"{where} (20w {m['lines']['black']['price']}, 60w {m['lines']['red']['price']}{rate}); "
            f"50-week band {m['bollinger']['lower']}-{m['bollinger']['upper']}; this week "
            f"{_CANDLE_EN[m['candle']['kind']]}. "
            f"Context for the bigger trend, not an entry signal.")


_HISTORY_KEYS = ("week", "week_complete", "close", "lines", "position", "cross", "candle", "scenario")


def history_week(symbol: str, bars: list[dict], i: int, series: _Series | None = None,
                 today: date | None = None) -> dict | None:
    """One row of ``history``: the map as of week ``i`` in short (None with too few weeks)."""
    m = build(symbol, bars, i, today, series)
    return {k: m[k] for k in _HISTORY_KEYS} | {"headline": m["text"]["headline"]} if m else None


def history_weeks(bars: list[dict], weeks: int) -> range:
    """The weeks ``history`` covers, newest first."""
    return range(len(bars) - 1, max(len(bars) - 1 - weeks, RED - 2), -1)


def history(symbol: str, bars: list[dict], weeks: int = 8) -> list[dict]:
    """The map as of each of the last ``weeks`` weeks, newest first - only the bars up to each week.
    #1306 the weeks share one memo of the bars (the averages, the band, the record's events)."""
    series = _Series(bars)
    rows = (history_week(symbol, bars, i, series) for i in history_weeks(bars, weeks))
    return [row for row in rows if row]


# ---------------------------------------------------------------- line candidates (#216)

BLACK_CANDIDATES = (10, 13, 20, 26)
RED_CANDIDATES = (40, 50, 60, 100)
MIN_BREAKS = 8            # fewer finished breaks than this per index: the rate is "thin"


def compare_lines(series: dict[str, list[dict]], blacks=BLACK_CANDIDATES, reds=RED_CANDIDATES) -> dict:
    """Every (black, red) pair with black < red over each index's whole weekly history: finished
    breaks, the share that reached the red line, the weeks it took, the share of V exceptions, and
    the totals over the indices. Indices start at different dates, so the totals weigh the longer ones."""
    rows = []
    for black in blacks:
        for red in reds:
            if black >= red:
                continue
            per, n, reached, v, weeks, gaps = {}, 0, 0, 0, [], []
            for symbol, bars in series.items():
                if len(bars) < red + REACH_WEEKS:
                    continue
                b = line_breaks(bars, len(bars) - 1, black, red)
                per[symbol] = {k: b[k] for k in ("n", "reached_red", "rate", "median_weeks", "v_count", "pending",
                                                 "gap_pct")}
                per[symbol]["thin"] = b["n"] < MIN_BREAKS
                n, reached, v = n + b["n"], reached + b["reached_red"], v + b["v_count"]
                if b["median_weeks"] is not None:
                    weeks.append(b["median_weeks"])
                if b["gap_pct"] is not None:
                    gaps.append(b["gap_pct"])
            rows.append({"black": black, "red": red, "current": (black, red) == (BLACK, RED), "n": n,
                         "reach_rate": round(reached / n, 2) if n else None,
                         "v_rate": round(v / n, 2) if n else None,
                         "median_weeks": statistics.median(weeks) if weeks else None,
                         "gap_pct": round(statistics.median(gaps), 1) if gaps else None, "by_index": per})
    return {"version": VERSION, "reach_weeks": REACH_WEEKS, "v_weeks": V_WEEKS, "min_breaks": MIN_BREAKS,
            "indices": {s: {"weeks": len(b), "from": b[0]["at"][:10] if b else None} for s, b in series.items()},
            "rows": rows}


def _cell(symbol: str, b: dict) -> str:
    rate = "-" if b["rate"] is None else f"{b['rate']:.2f}"
    return f"{symbol} {rate}({b['n']}{'*' if b['thin'] else ''})"


def print_lines(report: dict, out=None) -> None:
    import sys

    out = out or sys.stdout
    print(f"검정선 이탈 → {report['reach_weeks']}주 안 빨간선 도달 · {report['v_weeks']}주 안 되찾은 V자 "
          f"(지수별 이탈 {report['min_breaks']}번 미만은 *)", file=out)
    for s, meta in report["indices"].items():
        print(f"  {s}: 주봉 {meta['weeks']}개, {meta['from']}부터", file=out)
    print("가까운 빨간선일수록 도달률은 오르지만 '열어 둘 하락폭'(이탈 때 빨간선까지 %)은 작아진다 — 둘을 함께 본다.",
          file=out)
    head = f"{'검정':>4} {'빨강':>4} {'이탈':>5} {'도달률':>6} {'V자':>5} {'걸린 주':>6} {'빨간선까지':>8}  지수별 도달(이탈)"
    print(head, file=out)
    for r in report["rows"]:
        per = "  ".join(_cell(s, b) for s, b in r["by_index"].items())
        mark = " ← 지금" if r["current"] else ""
        rate = "-" if r["reach_rate"] is None else f"{r['reach_rate']:.2f}"
        vr = "-" if r["v_rate"] is None else f"{r['v_rate']:.2f}"
        wk = "-" if r["median_weeks"] is None else f"{r['median_weeks']:.1f}"
        gap = "-" if r["gap_pct"] is None else f"{r['gap_pct']:+.1f}%"
        print(f"{r['black']:>4} {r['red']:>4} {r['n']:>5} {rate:>6} {vr:>5} {wk:>6} {gap:>8}  {per}{mark}", file=out)


# ---------------------------------------------------------------- live


CACHE_SYMBOLS = 64        # any ticker can be asked for (#229): the oldest cached ones go first
_UNSET = object()


class _Built:
    """#1306 what one symbol's bars give on one day: the map, the bars' memo and the history's rows by week."""

    __slots__ = ("bars", "key", "map", "rows", "series")

    def __init__(self, bars: list[dict], key: tuple[str, date]) -> None:
        self.bars, self.key = bars, key
        self.series = _Series(bars)
        self.map: object = _UNSET
        self.rows: dict[int, dict | None] = {}


class Maps:
    """Weekly bars per index (or any ticker, #229) from Yahoo, cached; thread-safe (read from worker threads)."""

    def __init__(self, candles: Callable | None = None, ttl_sec: float = 3600.0, clock=time.monotonic) -> None:
        if candles is None:
            from .prices import yahoo_candles as candles
        self._candles = candles
        self.ttl = ttl_sec
        self._clock = clock
        self._lock = threading.Lock()
        self._rows: dict[str, tuple[float, str, list[dict]]] = {}
        self._maps: dict[str, _Built] = {}            # built from which bars

    def bars(self, symbol: str, ahead: float = 0.0) -> tuple[str, list[dict]]:
        """(the symbol the bars came from, weekly bars oldest first); a fallback symbol stands in.
        ``ahead`` (#536, the prewarm loop): refetch bars that expire within that many seconds."""
        with self._lock:
            hit = self._rows.get(symbol)
        if hit and self._clock() - hit[0] < self.ttl - ahead:
            return hit[1], hit[2]
        fallback = next((f for s, _n, f in TARGETS if s == symbol), None)
        got, used = [], symbol
        for sym in (symbol, fallback):
            if not sym:
                continue
            try:
                got = [{"at": b.at, "open": b.open, "high": b.high, "low": b.low, "close": b.close}
                       for b in self._candles(sym, "1w", HISTORY_WEEKS) if b.close]
            except Exception as exc:  # noqa: BLE001 - the fallback, or this index missing
                log.info("weekly map: %s failed: %s", sym, exc)
                got = []
            if len(got) >= RED:
                used = sym
                break
        with self._lock:
            old = self._rows.get(symbol)
            if len(got) < RED and old and len(old[2]) >= RED and self._clock() - old[0] < self.ttl:
                return old[1], old[2]            # #536: a failed refetch-ahead keeps the bars still in date
            self._rows.pop(symbol, None)
            self._rows[symbol] = (self._clock(), used, got)
            while len(self._rows) > CACHE_SYMBOLS:          # dicts keep insertion order: drop the oldest
                self._rows.pop(next(iter(self._rows)))
        return used, got

    def fresh(self, symbol: str, ahead: float = 0.0) -> bool:
        """Whether ``bars(symbol, ahead)`` answers from the cache (no Yahoo read)."""
        with self._lock:
            hit = self._rows.get(symbol)
        return bool(hit) and self._clock() - hit[0] < self.ttl - ahead

    def _built(self, symbol: str, used: str, bars: list[dict]) -> _Built:
        """#1218 / #1306 what is built from these bars today: rebuilt only for newly received bars (a refetch
        is a new list) or a new day (week_complete reads it)."""
        key = (used, datetime.now(UTC).date())
        with self._lock:
            hit = self._maps.get(symbol)
        if hit and hit.bars is bars and hit.key == key:
            return hit
        got = _Built(bars, key)
        with self._lock:
            self._maps.pop(symbol, None)
            self._maps[symbol] = got
            while len(self._maps) > CACHE_SYMBOLS:
                self._maps.pop(next(iter(self._maps)))
        return got

    def _map(self, symbol: str, used: str, bars: list[dict]) -> dict:
        built = self._built(symbol, used, bars)
        m = built.map
        if m is _UNSET:                    # a warm call answers the map built for these bars
            m = build(symbol, bars, None, built.key[1], built.series)
            if m is not None and used != symbol:
                m["source_symbol"] = used
            built.map = m
        if m is None:
            return {"symbol": symbol, "name": NAMES.get(symbol, symbol), "error": "주봉이 모자라 지도를 만들 수 없습니다"}
        return m

    def one(self, symbol: str, ahead: float = 0.0) -> dict:
        used, bars = self.bars(symbol, ahead)
        return self._map(symbol, used, bars)

    def all(self, ahead: float = 0.0) -> dict:
        """Every target; one that fails answers its error and the others still come. #536: the targets'
        bars are fetched side by side (each one a Yahoo request), the maps keep the targets' order. #1306 only
        the targets whose bars are not cached are fetched, on desk.pools.WEEKLY (not a pool made per call; never
        call this from a WEEKLY thread), and the maps are built here - a warm call starts no thread at all."""
        symbols = [symbol for symbol, _name, _f in TARGETS]
        cold = [symbol for symbol in symbols if not self.fresh(symbol, ahead)]
        got: dict[str, tuple[str, list[dict]] | BaseException] = {}
        if len(cold) > 1:
            futures = {symbol: pools.WEEKLY.submit(self.bars, symbol, ahead) for symbol in cold}
            for symbol, future in futures.items():
                try:
                    got[symbol] = future.result()
                except Exception as exc:  # noqa: BLE001 - answered as this target's error below
                    got[symbol] = exc

        def one(symbol: str) -> dict:
            try:
                hit = got.get(symbol)
                if isinstance(hit, BaseException):
                    raise hit
                used, bars = hit or self.bars(symbol, ahead)
                return self._map(symbol, used, bars)
            except Exception as exc:  # noqa: BLE001
                log.warning("weekly map %s failed: %s", symbol, exc)
                return {"symbol": symbol, "name": NAMES.get(symbol, symbol), "error": type(exc).__name__}
        maps = [one(symbol) for symbol in symbols]
        return {"maps": maps, "generated_at": datetime.now(UTC).isoformat(timespec="seconds")}

    def history(self, symbol: str, weeks: int = 8) -> list[dict]:
        """``history(symbol, bars, weeks)``; #1306 each week's row is built once for these bars (8 weeks and
        then 52 build only the 44 older ones), from the memo the map shares."""
        used, bars = self.bars(symbol)
        built = self._built(symbol, used, bars)
        rows = built.rows
        out = []
        for i in history_weeks(bars, weeks):
            row = rows.get(i, _UNSET)
            if row is _UNSET:
                row = rows[i] = history_week(symbol, bars, i, built.series, built.key[1])
            if row:
                out.append(row)
        return out

    def all_bars(self) -> dict[str, list[dict]]:
        """Every target's weekly bars (an index with too few is left out) - for compare_lines."""
        out = {}
        for symbol, _name, _f in TARGETS:
            _used, bars = self.bars(symbol)
            if len(bars) >= RED:
                out[symbol] = bars
        return out

    def note_for(self, ticker: str) -> str | None:
        index = UNDERLYING.get(ticker.upper())
        if not index:
            return None
        m = self.one(index)
        return None if "error" in m else note(m, ticker.upper())
