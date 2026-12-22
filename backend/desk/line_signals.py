"""Channel and trendline signals on watched tickers and timeframes (#613), sent through desk.notify.

The lines are desk.channels' (the same ``pick`` /api/lines draws and desk.lines_bt measured), found on
the finished bars only. Just after a bar of a watched ticker · timeframe closes, that bar is judged:

- **touch**: its low reaches a line below the price (a channel's lower line, a rising support) without
  closing through it, the bar before not near it - or its high a line above (upper line, falling
  resistance). "Arrived at the line", not "sitting on it".
- **break**: its close is the first beyond a trendline (desk.channels' ``broken_at``) or a channel.
- **retest**: a trendline broken within HORIZON bars is reached again from the broken side and the bar
  closes on that side still.
- **long** (daily bars only, #679): a long line of months (desk.long_lines) is reached - the bar's low
  arrives at a long support (high at a long resistance) and its close holds: "장기 지지 시험" - or its
  second close beyond it confirms the break. Read once the daily bar has ended.
- **approach** (#1427, a holding only): its high first comes within APPROACH_ATR of a resistance (a channel's
  upper line, an unbroken falling trendline) yet stays short of the touch band, the bar before further off.
  It has no switch of its own - it follows touch - and a bar whose touch or break of a resistance went out says
  that alone.

#1284 the watched tickers are the setting's plus, on their own, NQ=F (AUTO_ALWAYS: the common timeframes and
events, under per-ticker rules 1-hour touches - auto_rule) and the owner's holdings (``holdings``, default on -
read from the broker's holdings list only, refreshed every HELD_REFRESH_SEC, kept in this process's memory and
shown to the owner only). #1429 a holding is watched on HELD_TIMEFRAMES (15 minutes to 4 hours, no daily) on
closed bars whatever the setting lists (held_rule: the common events; under per-ticker rules its rule's events and
side - none under a rule turned off - or, with no rule, touches and breaks). A ticker · timeframe the setting lists
keeps the setting's way alone - read, kept and sent once. The ticker · timeframes taken on their own stop at
DAILY_MAX - AUTO_RESERVE a day, and on a ticker the setting lists too leave PER_TICKER_RESERVE of PER_TICKER_MAX to
its listed timeframes.
A holding's alert carries the ticker (with its listed name, #1428), the timeframe and the line only - no quantity,
average or return (#694).
NQ=F's resistance says to be careful of chasing (CAUTION).

#1428 a title names its ticker, "금 선물(GC=F) 4시간봉": MARKET_NAMES, else the instrument list's name (``name_of``);
with neither, or a failed lookup, the ticker alone. The name is for reading only: the gates go by the ticker.

What goes out is gated: the watch is off until the owner turns it on (``line_watch``, default off);
the same line · signal goes once a KST day; a ticker · timeframe · kind of signal waits COOLDOWN_MIN
(or COOLDOWN_BARS bars) before the next; at most DAILY_MAX a day, PER_TICKER_MAX of them per ticker.
#1427 an approach has caps of its own on top - APPROACH_MAX a day, APPROACH_PER_TICKER per ticker - and takes no room
in those above; a line approached, touched or broken that KST day or the day before (_earlier: 2 days on daily bars,
14 on weekly) is not approached again.
Every signal sent is kept in ``line_signals``. The text says what happened in plain words, the line ·
the price · the past rate (desk.lines_bt), that short bars often mislead, and that it is no advice.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import blake2s
from urllib.parse import quote

from sqlalchemy import and_, desc, insert, or_, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from . import channels, gap_fill, line_watch_bars, lines_bt, long_lines, long_lines_bt, notify
from .db import aware, line_signals, line_watch, now

log = logging.getLogger(__name__)

KIND = "line_signal"
TIMEFRAMES = line_watch_bars.TIMEFRAMES
SHORT = {"5m", "10m", "15m", "30m", "60m", "120m"}       # bars short enough to warn about
EVENTS = ("touch", "break", "retest", "long")
SIDES = ("both", "support", "resistance")
_RESISTANCE = {"touch_resistance", "break_up", "retest_up", "long_resistance", "long_break_up", "approach_resistance"}
# #1427 a holding's high coming within this of a resistance (above the touch band) is an approach
APPROACH_ATR = 1.0
APPROACH_MAX = 4           # approaches a KST day, all tickers: beside DAILY_MAX, not of it
APPROACH_PER_TICKER = 2
_SWITCH = {"approach": "touch"}   # #1427 the setting's events have no approach: it follows touch
# #1427 one of these sent for a bar is what the bar says: no approach of it goes out
_RESISTANCE_HIT = {"touch_resistance", "break_up", "long_resistance", "long_break_up"}
# #1427 a line one of these went out for lately (admit's ``before`` and today) is not approached again
_APPROACH_SEEN = {"approach_resistance", "touch_resistance", "break_up"}
_TF_KO = {**channels.TF_KO, "10m": "10분봉", "30m": "30분봉", "1w": "주봉"}
_SWING_K = {**channels.SWING_K, "10m": 3, "30m": 3, "1w": 3}
_HORIZON = {**channels.HORIZON, "10m": 8, "30m": 8, "1w": 5}
MAX_TICKERS = 10
COOLDOWN_MIN = 30
COOLDOWN_BARS = 2
DAILY_MAX = 12
PER_TICKER_MAX = 6
GRACE_SEC = 20             # after a bar's end before it is read (the source's last bar settles)
FETCH_SLACK_SEC = 5        # ``fetched_at`` is when the read ended (in whole seconds): it began a little before
IDLE_SEC = 15 * 60         # the longest wait when no bar is trading (a closed market)
TICK_SEC = 30
PASS_MAX = 20              # market data reads in one pass; the rest wait for the next (a 4-hour mark makes all due)
DEFAULT = {"enabled": False, "tickers": ["NQ=F"], "timeframes": ["60m"],
           "events": {e: True for e in EVENTS}, "rules": None, "holdings": True}
AUTO_ALWAYS = ("NQ=F",)    # #1284 watched with the watch on, whatever the setting lists
# #1429 a holding's own frames, whatever the setting lists (no daily: a long line is the setting's to ask for)
HELD_TIMEFRAMES = ("15m", "30m", "60m", "120m", "240m")
HELD_EVENTS = {e: e in ("touch", "break") for e in EVENTS}   # #1429 under per-ticker rules, a holding with none
MAX_HELD = 20              # holdings taken into the watch at most
AUTO_RESERVE = 4           # of DAILY_MAX, kept for the tickers the owner chose: the auto ones stop at DAILY_MAX - this
PER_TICKER_RESERVE = 2     # #1429 of PER_TICKER_MAX, kept for the frames the owner chose on a ticker also watched on its own
HELD_STALE_SEC = 60 * 60   # failed reads this long (a broker 403 after an IP change): the last list is dropped
HELD_REFRESH_SEC = 5 * 60  # the holdings list read again (a sale leaves the watch on the next read)
CAUTION = {"NQ=F": " · 추격 매수 조심"}            # #1284 said after a resistance's "지켜볼 자리"
_CAUTION_RULES = {"touch_resistance", "long_resistance"}
# #1428 futures and indexes: the instrument list (stocks and funds, desk.universe) has none of them
MARKET_NAMES = {**gap_fill.NAMES, "GC=F": "금 선물", "^KS11": "코스피", "^KQ11": "코스닥"}
NAME_MAX = 60              # a longer name is cut: the kept text (600 characters) must still hold the whole body
NO_ADVICE = "※ 매수 · 매도 추천이 아닙니다"
# #613 a line's edge is thin (#679: long supports 40% against 35-36%): every line signal is "참고" - the
# title says it and it goes out under tone_neutral, so a device or channel taking warnings only skips it
REFERENCE = "참고"
TONE = "neutral"

_ICON = {"touch_support": "🟢 지지", "touch_resistance": "🔵 저항", "break_down": "🔻 하향 이탈",
         "break_up": "🔺 상향 이탈", "retest_down": "↩️ 되돌림", "retest_up": "↩️ 되돌림",
         "long_support": "🟢 장기 지지 시험", "long_resistance": "🔵 장기 저항 시험",
         "long_break_down": "🔻 장기 지지 이탈", "long_break_up": "🔺 장기 저항 돌파",
         "approach_resistance": "🔵 저항 접근"}
_SAY = {
    "touch_support": "가격이 지지 구간({line})에 닿았어요 → 하락이 멈추는지 지켜볼 자리",
    "touch_resistance": "가격이 저항 구간({line})에 닿았어요 → 상승이 막히는지 지켜볼 자리",
    "break_down": "종가가 {line} 아래로 넘었어요 → 다시 선 위로 돌아오는지 지켜볼 자리",
    "break_up": "종가가 {line} 위로 넘었어요 → 다시 선 아래로 돌아오는지 지켜볼 자리",
    "retest_down": "아래로 이탈한 {line}에 다시 닿았지만 넘지 못했어요 → 이탈이 굳는지 지켜볼 자리",
    "retest_up": "위로 이탈한 {line}에 다시 닿았지만 넘지 못했어요 → 이탈이 굳는지 지켜볼 자리",
    "long_support": "몇 달 이어 온 {line}을 시험 중이에요 → 버티는지 지켜볼 자리",
    "long_resistance": "몇 달 이어 온 {line}을 시험 중이에요 → 막히는지 지켜볼 자리",
    "long_break_down": "종가가 이틀째 {line} 아래예요 → 다시 선 위로 돌아오는지 지켜볼 자리",
    "long_break_up": "종가가 이틀째 {line} 위예요 → 다시 선 아래로 돌아오는지 지켜볼 자리",
    "approach_resistance": "가격이 저항 구간({line})에 가까워지고 있어요 → 닿기 전이에요, 상승이 막히는지 지켜볼 자리",
}
_DIR_KO = {"up": "상승", "down": "하락", "flat": "횡보"}


def _bar_end(bar: dict, tf: str) -> datetime:
    """When a bar ends by its length (for a folded 2h / 4h bar, an estimate - see _finished_end)."""
    return datetime.fromisoformat(bar["at"]) + timedelta(minutes=line_watch_bars.MINUTES[tf])


def _finished_end(bars: list[dict], i: int, tf: str) -> datetime | None:
    """When ``bars[i]`` ended; None while it may still trade. desk.prices folds 2h / 4h bars from 60m
    ones by the exchange's day, so around a session break a fold runs past its length: it has ended
    only once the next one has begun."""
    if tf in channels.GROUPED:
        return datetime.fromisoformat(bars[i + 1]["at"]) if i + 1 < len(bars) else None
    return _bar_end(bars[i], tf)


def detect(bars: list[dict], tf: str, now: datetime | None = None, *, confirmed: bool = False,
           approach: bool = False) -> list[dict]:
    """The signals of the last finished bar of ``bars`` (oldest first; a last bar still trading at
    ``now`` is left out). ``approach``: the approaches to a resistance too (#1427, a holding's)."""
    now = now or datetime.now(UTC)
    usable = [b for b in bars if b["low"] > 0 and b["close"] > 0 and b["high"] >= b["low"]]
    if usable and not confirmed and (tf in channels.GROUPED or _bar_end(usable[-1], tf) > now):
        usable = usable[:-1]
    k = _SWING_K[tf]
    a = channels.atr(usable)
    if len(usable) < channels.MIN_SPAN + 4 * k + 1 or not a:
        return []
    c = len(usable) - 1
    unit = a / usable[c]["close"]
    touch, brk = channels.TOUCH_ATR * unit, channels.BREAK_ATR * unit
    near = APPROACH_ATR * unit
    lo = [math.log(b["low"]) for b in usable]
    hi = [math.log(b["high"]) for b in usable]
    cl = [math.log(b["close"]) for b in usable]
    found_channels, found_lines = channels.pick(usable, tf, unit, a, swing_k=k)
    out: list[dict] = []

    def add(rule, role, line_id, name, f):
        out.append({"event": rule.split("_")[0], "rule": rule, "role": role, "line_id": line_id, "line": name,
                    "at": usable[c]["at"], "price": usable[c]["close"], "line_price": math.exp(f(c))})

    def touched_from_above(f):
        return lo[c] <= f(c) + touch and cl[c] >= f(c) - brk and lo[c - 1] > f(c - 1) + touch

    def touched_from_below(f):
        return hi[c] >= f(c) - touch and cl[c] <= f(c) + brk and hi[c - 1] < f(c - 1) - touch

    def approached_from_below(f):
        # #1427 the high first within APPROACH_ATR of the line, still short of the touch band
        return approach and f(c) - near <= hi[c] < f(c) - touch and hi[c - 1] < f(c - 1) - near

    for ch in found_channels:
        cid = f"{tf}-channel-{usable[ch.i]['at']}-{usable[ch.j]['at']}"
        word = _DIR_KO[channels._direction(ch, len(usable))]
        for f, side, ko in ((ch.lower, "lower", "하단"), (ch.upper, "upper", "상단")):
            name = f"{word} 채널 {ko}"
            if side == "lower" and touched_from_above(f):
                add("touch_support", "channel_lower", cid, name, f)
            elif side == "upper" and touched_from_below(f):
                add("touch_resistance", "channel_upper", cid, name, f)
            elif side == "upper" and approached_from_below(f):
                add("approach_resistance", "approach", cid, name, f)
        if cl[c] < ch.lower(c) - brk and cl[c - 1] >= ch.lower(c - 1) - brk:
            add("break_down", "channel_break", cid, f"{word} 채널 하단", ch.lower)
        elif cl[c] > ch.upper(c) + brk and cl[c - 1] <= ch.upper(c - 1) + brk:
            add("break_up", "channel_break", cid, f"{word} 채널 상단", ch.upper)
    for t in found_lines:
        tid = f"{tf}-trend-{t.kind}-{usable[t.i]['at']}-{usable[t.j]['at']}"
        support = t.kind == "support"
        name = "상승 추세선" if support else "하락 추세선"
        if t.broken_at is None:
            if support and touched_from_above(t.at):
                add("touch_support", "trend_support", tid, name, t.at)
            elif not support and touched_from_below(t.at):
                add("touch_resistance", "trend_resistance", tid, name, t.at)
            elif not support and approached_from_below(t.at):
                add("approach_resistance", "approach", tid, name, t.at)
        elif t.broken_at == c:
            add("break_down" if support else "break_up", "trend_break", tid, name, t.at)
        elif c - t.broken_at <= _HORIZON[tf]:    # back at the line from the broken side, arriving
            if support and hi[c] >= t.at(c) - touch and cl[c] < t.at(c) and hi[c - 1] < t.at(c - 1) - touch:
                add("retest_down", "trend_retest", tid, name, t.at)
            elif not support and lo[c] <= t.at(c) + touch and cl[c] > t.at(c) and lo[c - 1] > t.at(c - 1) + touch:
                add("retest_up", "trend_retest", tid, name, t.at)
    if tf == "1d":
        _long(usable, add, lo, hi, cl)
    return out


def _long(usable: list[dict], add, lo: list[float], hi: list[float], cl: list[float]) -> None:
    """#679 the long lines' signals on the last finished daily bar (``add`` appends to detect's list)."""
    a = long_lines.atr(usable)
    if not a:
        return
    c = len(usable) - 1
    unit = a / usable[c]["close"]
    touch, brk = long_lines.TOUCH_ATR * unit, long_lines.BREAK_ATR * unit
    for ln in long_lines.find(usable, "1d", unit):
        lid = f"1d-long-{ln.kind}-{usable[ln.i]['at']}-{usable[ln.j]['at']}"
        support = ln.kind == "support"
        since = datetime.fromisoformat(usable[ln.touches[0]]["at"]).astimezone(long_lines.KST)  # a KR day: KST
        name = f"{since.month}월 {since.day}일부터의 장기 {'상승 지지선' if support else '하락 저항선'}"
        if ln.broken_at is None:
            if support and lo[c] <= ln.at(c) + touch and cl[c] >= ln.at(c) - brk and lo[c - 1] > ln.at(c - 1) + touch:
                add("long_support", "long_support", lid, name, ln.at)
            elif not support and hi[c] >= ln.at(c) - touch and cl[c] <= ln.at(c) + brk and                     hi[c - 1] < ln.at(c - 1) - touch:
                add("long_resistance", "long_resistance", lid, name, ln.at)
        elif ln.run == long_lines.CONFIRM_BARS:        # this close confirmed it
            add("long_break_down" if support else "long_break_up", "long_break", lid, name, ln.at)


def _fmt(price: float) -> str:
    return f"{price:,.0f}" if price >= 1000 else f"{price:,.2f}"


def _rate_line(sig: dict, rates: dict) -> str:
    role = sig["role"]
    if role == "approach":
        return "과거 맞은 비율: 접근은 따로 재지 않았어요"
    got = (rates.get("channel") or {}).get(role.split("_")[1]) if role.startswith("channel_") and role != "channel_break" \
        else rates.get(role) if role in ("trend_support", "trend_resistance") \
        else rates.get("trend_break") if role == "trend_break" else None
    if role.startswith("long_"):
        return long_lines_bt.rate_text(role)
    if role in ("channel_break", "trend_retest"):
        return "과거 맞은 비율: 이 사건은 따로 재지 않았어요"
    if not got or not got.get("n"):
        return "과거 맞은 비율: 이 선 · 시간봉은 아직 재지 않았어요"
    pct = (lambda x: "-" if x is None else f"{x * 100:.0f}%")
    if role == "trend_break":
        return (f"과거 막 이탈 뒤 {got['horizon_bars']}봉 안에 1 ATR 더 간 비율 {pct(got['follow_rate'])} "
                f"(같은 자리 아무 선 {pct(got['baseline_rate'])}, {got['n']}번)"
                f"{lines_bt.edge_note(got['follow_rate'], got['baseline_rate'])}")
    return (f"과거 닿은 뒤 {got['horizon_bars']}봉 안 반등 {pct(got['bounce_rate'])} · 이탈 {pct(got['break_rate'])} "
            f"(같은 자리 아무 선 반등 {pct(got['baseline_bounce_rate'])}, {got['n']}번)"
            f"{lines_bt.edge_note(got['bounce_rate'], got['baseline_bounce_rate'])}")


def label(ticker: str, name: str | None = None) -> str:
    """#1428 how a title calls a ticker: "금 선물(GC=F)"; the ticker alone without a name of its own."""
    name = " ".join((name or "").split())              # one line: a kept text's first line is its title
    if not name or name.upper() == ticker.upper():
        return ticker
    if len(name) > NAME_MAX:
        name = name[:NAME_MAX - 1].rstrip() + "…"
    return f"{name}({ticker})"


def text(sig: dict, ticker: str, tf: str, rates: dict, name: str | None = None) -> tuple[str, str]:
    """(title, body) of a signal: what happened and what to watch / the line, the price, the past rate /
    the short-bar warning / no advice. ``name``: the ticker's, if known (#1428)."""
    tf_ko = _TF_KO[tf]
    say = _SAY[sig["rule"]].format(line=sig["line"])
    if sig["rule"] in _CAUTION_RULES:
        say += CAUTION.get(ticker, "")
    title = f"{_ICON[sig['rule']]} · {REFERENCE} | {label(ticker, name)} {tf_ko} — {say}"
    price_label = "관측가" if sig.get("closed_at") else "지금"
    if sig["event"] == "approach":     # #1427 how far the resistance still is, and the bar's end it was read at
        ahead = (sig["line_price"] / sig["price"] - 1) * 100
        lines = [f"저항 {_fmt(sig['line_price'])} · {price_label} {_fmt(sig['price'])} (저항까지 {ahead:+.2f}%)",
                 _rate_line(sig, rates)]
        if stamp := sig.get("closed_at") or sig.get("bar_end"):
            ended = datetime.fromisoformat(stamp).astimezone(channels.KST)
            lines.append(f"기준 시각 {ended:%Y-%m-%d %H:%M} KST(봉 마감)")
    else:
        gap = (sig["price"] / sig["line_price"] - 1) * 100
        lines = [f"선 {_fmt(sig['line_price'])} · {price_label} {_fmt(sig['price'])} ({gap:+.2f}%)",
                 _rate_line(sig, rates)]
    if tf in SHORT:
        lines.append(f"⚠️ {tf_ko}은 짧은 봉이라 신호가 자주 틀릴 수 있어요")
    if sig.get("closed_at"):
        lines.append(f"확정 봉 마감 {sig['closed_at']} · 원천 {sig['source']} · 지연 여유 {sig['lag_minutes']}분")
        lines.append(f"마감 이후 확인 {sig['fetched_at']}")
        if tf in line_watch_bars.ALERT_CHART_FRAMES:
            lines.append(f"차트는 {_TF_KO[tf]}으로 열려요")
    lines.append(NO_ADVICE)
    return title, "\n".join(lines)


def _timeframes(values: list[str]) -> list[str]:
    tfs = [channels.TF_ALIASES.get(t, t) for t in values]
    if any(t not in TIMEFRAMES for t in tfs):
        raise ValueError(f"timeframes must be among {', '.join(TIMEFRAMES)}")
    return list(dict.fromkeys(tfs))


def _events(events: dict) -> dict:
    if set(events) - set(EVENTS):
        raise ValueError(f"events must be among {', '.join(EVENTS)}")
    return {e: bool(events.get(e, True)) for e in EVENTS}


def _clean_rules(rules: list[dict] | None) -> list[dict] | None:
    if rules is None:
        return None
    if len(rules) > MAX_TICKERS:
        raise ValueError(f"at most {MAX_TICKERS} rules")
    cleaned = []
    seen = set()
    for rule in rules:
        ticker = rule.get("ticker")
        if not ticker or ticker in seen:
            raise ValueError("each rule needs a unique ticker")
        seen.add(ticker)
        tfs = _timeframes(rule.get("timeframes") or [])
        side = rule.get("side", "both")
        if side not in SIDES:
            raise ValueError(f"side must be among {', '.join(SIDES)}")
        enabled = bool(rule.get("enabled"))
        if enabled and not tfs:
            raise ValueError("an enabled rule needs timeframes")
        if tfs and line_watch_bars.market_of(ticker) is None:
            raise ValueError(f"unsupported_market: {ticker}")
        cleaned.append({"ticker": ticker, "enabled": enabled, "timeframes": tfs,
                        "events": _events(rule.get("events") or {}), "side": side})
    return cleaned


def allowed_support(ticker: str | None = None) -> dict:
    return line_watch_bars.allowed_support(ticker)


def clean(body: dict) -> dict:
    """A watch setting as stored: known timeframes and events, tickers as given (the API checks them)."""
    tfs = _timeframes(body.get("timeframes") or [])
    tickers = list(dict.fromkeys(body.get("tickers") or []))
    if len(tickers) > MAX_TICKERS:
        raise ValueError(f"at most {MAX_TICKERS} tickers")
    rules = _clean_rules(body.get("rules"))
    if rules is None and any(tf not in channels.TIMEFRAMES for tf in tfs):
        for ticker in tickers:
            if line_watch_bars.market_of(ticker) is None:
                raise ValueError(f"unsupported_market: {ticker}")
    return {"enabled": bool(body.get("enabled")), "tickers": tickers, "timeframes": tfs,
            "events": _events(body.get("events") or {}), "rules": rules,
            "holdings": bool(body.get("holdings", True))}


def _selected(sig: dict, events: dict, side: str) -> bool:
    if not events.get(_SWITCH.get(sig["event"], sig["event"]), False):
        return False
    return side == "both" or (sig["rule"] in _RESISTANCE) == (side == "resistance")


def admit(sig: dict, ticker: str, tf: str, today: list[dict], before: list[dict] = (), *, auto: bool = False,
          kept: int = 0) -> bool:
    """Whether ``sig`` goes out given the KST day's signals sent so far (``before``: the earlier days' of _earlier,
    for the cooldown across midnight and an approach's repeat only; ``kept``: of PER_TICKER_MAX, left to the
    ticker's other frames). #1427 the approaches are counted apart: they take no room from the other signals."""
    if any(r["ticker"] == ticker and r["timeframe"] == tf and r["rule"] == sig["rule"] and r["line_id"] == sig["line_id"]
           for r in today):
        return False                                   # the same line, the same signal: once a day
    at = datetime.fromisoformat(sig["at"])
    gap = _cooldown(tf)
    if any(r["ticker"] == ticker and r["timeframe"] == tf and r["event"] == sig["event"]
           and abs(at - datetime.fromisoformat(r["at"])) < gap for r in [*before, *today]):
        return False
    if sig["event"] == "approach":
        return _admit_approach(sig, ticker, tf, today, before)
    others = [r for r in today if r["event"] != "approach"]
    if len(others) >= DAILY_MAX - (AUTO_RESERVE if auto else 0):   # #1284 the owner's own keep AUTO_RESERVE
        return False
    return sum(1 for r in others if r["ticker"] == ticker) < PER_TICKER_MAX - kept


def _admit_approach(sig: dict, ticker: str, tf: str, today: list[dict], before: list[dict]) -> bool:
    """#1427 an approach's own gates: not on a bar whose touch or break of a resistance went out (one held back by a
    gate leaves it), not a line approached, touched or broken lately (a US session spans KST midnight), its own caps."""
    here = [r for r in [*before, *today] if r["ticker"] == ticker and r["timeframe"] == tf]
    if any(r["at"] == sig["at"] and r["rule"] in _RESISTANCE_HIT
           or r["line_id"] == sig["line_id"] and r["rule"] in _APPROACH_SEEN for r in here):
        return False
    approaches = [r for r in today if r["event"] == "approach"]
    return (len(approaches) < APPROACH_MAX
            and sum(1 for r in approaches if r["ticker"] == ticker) < APPROACH_PER_TICKER)


def _cooldown(tf: str) -> timedelta:
    return timedelta(minutes=max(COOLDOWN_MIN, COOLDOWN_BARS * line_watch_bars.MINUTES[tf]))


def chart_url(ticker: str, tf: str, signal_id: int | None = None) -> str:
    """Where the alert opens: that ticker · timeframe's chart (the timeline's link, frontend lineSignals.chartHref)."""
    url = f"/#/charts?t={quote(ticker, safe='')}&iv={tf}"
    if tf in line_watch_bars.ALERT_CHART_FRAMES:
        url += f"&signal_tf={tf}"
        if signal_id is not None:
            url += f"&signal_id={signal_id}"
    return url


def kst_day(at: str) -> str:
    return datetime.fromisoformat(at).astimezone(channels.KST).date().isoformat()


@dataclass(frozen=True)
class SignalOwner:
    user_id: int
    generation: str

    @classmethod
    def legacy(cls, user_id: int, password_verifier: str) -> SignalOwner:
        # A salted verifier distinguishes accounts even if SQLite reuses IDs in the same second.
        version = blake2s(password_verifier.encode(), digest_size=12, person=b"lnsignal").hexdigest()
        return cls(user_id, f"legacy:{version}")


def _signals_owned_by(owner: SignalOwner):
    return and_(line_signals.c.signal_owner_id == owner.user_id,
                line_signals.c.signal_owner_generation == owner.generation)


def _read_settings(conn, *, lock: bool = False) -> dict:
    stmt = select(line_watch.c.body).where(line_watch.c.id == 1)
    row = conn.execute(stmt.with_for_update() if lock else stmt).first()
    got = {**DEFAULT, **(row[0] if row else {})}
    # An event added later (#679 long) keeps its default for settings saved before it.
    return {**got, "events": {**DEFAULT["events"], **(got.get("events") or {})}}


class LineWatch:
    """The watch setting (one row of line_watch) and the signals sent (line_signals). A signal is kept
    before it is sent and never sent again: at most once, even if the process stops in between."""

    def __init__(self, engine: Engine, clock=lambda: datetime.now(UTC), *, send_notice=None, owner_snapshot=None,
                 holdings_source=None, name_of: Callable[[str], str | None] | None = None) -> None:
        self.engine = engine
        self.name_of = name_of          # #1428 the instrument list's name of a ticker (a database read)
        # #1284 an async callable giving the owner's held tickers (the broker's list only - no quote, no quantity);
        # None (protected mode, tests): no holding is watched on its own
        self.holdings_source = holdings_source
        self._held: list[str] = []
        self._held_at: datetime | None = None
        self._held_ok_at: datetime | None = None
        # #1429 the (ticker, timeframe)s of the last pass taken on their own (their own daily budget): a holding's
        # timeframe the setting lists is the setting's
        self.auto: set[tuple[str, str]] = set()
        self.listed: set[str] = set()   # #1429 the tickers of that pass with a timeframe of the setting's
        self.send_notice = send_notice
        self.owner_snapshot = owner_snapshot
        self.clock = clock
        self._due: dict[tuple[str, str], datetime] = {}

    def _name(self, ticker: str) -> str | None:
        """#1428 the name a title shows; a failed lookup is no name, never a lost signal."""
        if ticker in MARKET_NAMES:
            return MARKET_NAMES[ticker]
        if self.name_of is None:
            return None
        try:
            return self.name_of(ticker)
        except Exception as exc:  # noqa: BLE001 - the type only, as the holdings read
            log.info("line watch name lookup failed: %s", type(exc).__name__)
            return None

    def settings(self) -> dict:
        with self.engine.connect() as conn:
            return _read_settings(conn)

    def save(self, body: dict) -> dict:
        """Write the setting: the fields ``body`` leaves out keep their value."""
        cur = self.settings()
        value = clean({**cur, **body, "events": {**cur["events"], **(body.get("events") or {})}})
        # #1429 with the holdings on (and read: legacy mode), no ticker listed is a watch of the holdings (and NQ=F)
        if (value["enabled"] and value["rules"] is None
                and not (value["tickers"] and value["timeframes"])
                and not (value["holdings"] and self.holdings_source is not None and not value["tickers"])):
            raise ValueError("a watch that is on needs tickers and timeframes")
        with self.engine.begin() as conn:
            hit = conn.execute(update(line_watch).where(line_watch.c.id == 1).values(body=value, updated_at=now()))
            if not hit.rowcount:
                conn.execute(insert(line_watch).values(id=1, body=value, updated_at=now()))
        self._due.clear()
        return self.settings()

    def held_now(self) -> list[str]:
        """The holdings watched on their own as of the last read (the owner's view only - never a shared tier)."""
        return list(self._held)

    def forget_held(self) -> None:
        self._held, self._held_at, self._held_ok_at = [], None, None

    async def held(self, cfg: dict) -> list[str]:
        """#1284 the owner's held tickers, read again every HELD_REFRESH_SEC; a failed read keeps the last list."""
        if not cfg.get("holdings", True) or self.holdings_source is None:
            self.forget_held()
            return []
        at = self.clock()
        if self._held_at is not None and at - self._held_at < timedelta(seconds=HELD_REFRESH_SEC):
            return list(self._held)
        try:
            got = await self.holdings_source()
        except Exception as exc:  # noqa: BLE001 - the type only: a broker's message can carry its reply
            log.info("line watch holdings read failed: %s", type(exc).__name__)
            self._held_at = at - timedelta(seconds=HELD_REFRESH_SEC - IDLE_SEC)   # try again after IDLE_SEC
            if self._held_ok_at is None or at - self._held_ok_at >= timedelta(seconds=HELD_STALE_SEC):
                self._held = []                # a sale in a long outage must not stay watched
            return list(self._held)
        # a market the watch reads (desk.line_watch_bars); past MAX_HELD the rest wait (by code: KR first)
        self._held = sorted({t for t in got if isinstance(t, str) and line_watch_bars.market_of(t)})[:MAX_HELD]
        self._held_at = self._held_ok_at = at
        return list(self._held)

    def recent(self, limit: int = 20, *, owner: SignalOwner | None = None) -> list[dict]:
        stmt = select(line_signals).order_by(desc(line_signals.c.id)).limit(limit)
        if owner is not None:
            allowed = _signals_owned_by(owner)
            if owner.generation.startswith("legacy:"):
                # Legacy timelines retain older ordinary frames. An unowned row never opens an exact alert price.
                allowed = or_(allowed, and_(line_signals.c.signal_owner_id.is_(None),
                                           line_signals.c.signal_owner_generation.is_(None),
                                           line_signals.c.timeframe.not_in(line_watch_bars.ALERT_CHART_FRAMES)))
            stmt = stmt.where(allowed)
        with self.engine.connect() as conn:
            rows = conn.execute(stmt).mappings().all()
        return [{"trade_date": r["trade_date"], "ticker": r["ticker"], "timeframe": r["timeframe"],
                 "event": r["event"], "rule": r["rule"], "line_id": r["line_id"], "at": r["at"],
                 "price": r["price"], "line_price": r["line_price"], "text": r["text"],
                 "recorded_at": aware(r["created_at"]).astimezone(UTC).isoformat(),
                 **({"signal_id": r["id"]} if owner is not None
                    and r["timeframe"] in line_watch_bars.ALERT_CHART_FRAMES else {})} for r in rows]

    def chart_signal(self, signal_id: int, owner: SignalOwner) -> dict | None:
        stmt = select(line_signals.c.ticker, line_signals.c.timeframe, line_signals.c.line_price, line_signals.c.at).where(
            line_signals.c.id == signal_id, _signals_owned_by(owner),
            line_signals.c.timeframe.in_(line_watch_bars.ALERT_CHART_FRAMES),
        )
        with self.engine.connect() as conn:
            row = conn.execute(stmt).mappings().one_or_none()
        return dict(row) if row is not None else None

    def _day(self, conn, day: str) -> list[dict]:
        rows = conn.execute(select(line_signals).where(line_signals.c.trade_date == day)).mappings().all()
        return [dict(r) for r in rows]

    def _earlier(self, conn, day: str, tf: str) -> list[dict]:
        gap_days = math.ceil(_cooldown(tf) / timedelta(days=1))
        first = (datetime.fromisoformat(day) - timedelta(days=gap_days)).date().isoformat()
        rows = conn.execute(select(line_signals).where(line_signals.c.trade_date >= first,
                                                       line_signals.c.trade_date < day)).mappings().all()
        return [dict(r) for r in rows]

    def due(self, ticker: str, tf: str, at: datetime | None = None) -> bool:
        return (at or self.clock()) >= self._due.get((ticker, tf), datetime.min.replace(tzinfo=UTC))

    def _schedule(self, ticker: str, tf: str, bars: list[dict], at: datetime, seen: datetime) -> None:
        """Next read: just after the bar now trading ends. A copy of the bars taken before the last bar
        ended (a cache another reader filled) is read again on the next pass; with no bar trading (a
        closed market), after IDLE_SEC."""
        end = _bar_end(bars[-1], tf) if bars else None
        if end is not None and end > at:
            nxt = end + timedelta(seconds=GRACE_SEC)
        elif end is not None and end > seen:
            nxt = at + timedelta(seconds=TICK_SEC)
        else:
            nxt = at + timedelta(seconds=IDLE_SEC)
        self._due[(ticker, tf)] = nxt

    def scan(self, ticker: str, tf: str, bars: list[dict], pusher=None, cfg: dict | None = None,
             fetched_at: str | None = None, *, owner: SignalOwner | None = None) -> list[dict]:
        """Judge the last bar of ``bars`` finished when they were fetched (``fetched_at``: a cached copy
        may predate a bar's end); send and keep the signals that get through. A bar that ended long ago
        (a market closed, the server down) is not news: nothing goes out for it."""
        at = self.clock()
        seen = min(at, datetime.fromisoformat(fetched_at) - timedelta(seconds=FETCH_SLACK_SEC)) if fetched_at else at
        cfg = cfg or self.settings()
        self._schedule(ticker, tf, bars, at, seen)
        events = auto_rule(cfg)["events"] if (ticker, tf) in self.auto else cfg["events"]   # #1284
        # #1427 a holding's approaches too: the list of the last read (none with the holdings off or sold)
        found = [s for s in detect(bars, tf, seen, approach=ticker in self._held) if _selected(s, events, "both")]
        if not found:
            return []
        index = next(i for i in range(len(bars) - 1, -1, -1) if bars[i]["at"] == found[0]["at"])
        end = _finished_end(bars, index, tf)
        if end is None:
            return []
        # A successor confirms a fold has ended, but a reopen after a gap does not make it fresh.
        freshness_end = min(end, _bar_end(bars[index], tf))
        if at - freshness_end > timedelta(minutes=max(2 * channels.MINUTES[tf], 10)):
            return []
        if end > seen:
            self._due[(ticker, tf)] = at + timedelta(seconds=TICK_SEC)
            return []
        # #1427 an approach says when the bar it was read on ended
        found = [{**s, "bar_end": freshness_end.isoformat()} if s["event"] == "approach" else s for s in found]
        return self._deliver(ticker, tf, found, pusher, owner=owner, expected_settings=cfg)

    def _scan_confirmed(self, ticker: str, tf: str, rules: dict, sample: line_watch_bars.Sample,
                        end: datetime, pusher, *, expected_settings: dict, owner: SignalOwner | None = None) -> list[dict]:
        found = [{**signal, "closed_at": end.isoformat(), "source": sample.source,
                  "fetched_at": sample.fetched_at.isoformat(), "lag_minutes": sample.lag_minutes}
                 for signal in detect(sample.bars, tf, confirmed=True, approach=ticker in self._held)
                 if _selected(signal, rules["events"], rules["side"])]
        return self._deliver(ticker, tf, found, pusher, owner=owner, expected_settings=expected_settings)

    def _deliver(self, ticker: str, tf: str, found: list[dict], pusher, *,
                 owner: SignalOwner | None = None, expected_settings: dict | None = None) -> list[dict]:
        if not found:
            return []
        rates = lines_bt.rates(ticker, tf)
        name = self._name(ticker)
        auto = (ticker, tf) in self.auto
        sent = []
        # #1427 approaches last (what the bar sent before them decides, see _admit_approach), the nearest resistance
        # first (the cooldown holds back a second one of the bar)
        order = {"long": 0, "break": 1, "retest": 2, "touch": 3, "approach": 4}
        for sig in sorted(found, key=lambda s: (order[s["event"]], s["line_price"] if s["event"] == "approach" else 0)):
            if self.owner_snapshot is not None and (owner is None or owner != self.owner_snapshot()):
                break
            title, body = text(sig, ticker, tf, rates, name)
            day = kst_day(sig.get("closed_at") or sig["at"])
            try:
                with self.engine.begin() as conn:
                    # A save during a market-data read may have replaced the rule that selected this signal.
                    if expected_settings is not None and _read_settings(conn, lock=True) != expected_settings:
                        self._due.clear()
                        break
                    today, kept = self._day(conn, day), 0
                    if auto and ticker in self.listed:     # #1429 what its listed frames have not used of theirs
                        used = sum(1 for r in today if r["ticker"] == ticker and r["event"] != "approach"
                                   and (ticker, r["timeframe"]) not in self.auto)
                        kept = max(PER_TICKER_RESERVE - used, 0)
                    if not admit(sig, ticker, tf, today, self._earlier(conn, day, tf),
                                 auto=auto, kept=kept):
                        continue
                    inserted = conn.execute(insert(line_signals).values(
                        trade_date=day, ticker=ticker, timeframe=tf, event=sig["event"], rule=sig["rule"],
                        line_id=sig["line_id"][:160], at=sig["at"], price=sig["price"], line_price=sig["line_price"],
                        signal_owner_id=owner.user_id if owner else None,
                        signal_owner_generation=owner.generation if owner else None,
                        text=f"{title}\n{body}"[:600], created_at=now()))
                    signal_id = inserted.inserted_primary_key[0]
            except IntegrityError:                     # another pass kept it first
                continue
            payload = {"title": title, "body": body, "tag": f"line-{ticker}-{tf}",
                       "url": chart_url(ticker, tf, signal_id if owner else None), "tone": TONE}
            if "closed_at" in sig:
                payload.update({key: sig[key] for key in ("closed_at", "source", "fetched_at", "lag_minutes")})
            recipient = {"owner": owner} if self.owner_snapshot is not None else {}
            (self.send_notice or notify.send)(pusher, KIND, f"tone_{TONE}", payload=payload, **recipient)
            sent.append({**sig, "title": title, "body": body})
        return sent


def auto_tickers(cfg: dict) -> list[str]:
    """#1284 the tickers watched on their own on auto_rule's frames: NQ=F unless the setting lists it (a ticker it
    lists, a rule turned off too, keeps the setting's way). #1429 the holdings have their own frames: held_rule."""
    listed = set(cfg["tickers"]) if cfg["rules"] is None else {r["ticker"] for r in cfg["rules"]}
    return [t for t in AUTO_ALWAYS if t not in listed]


def _work(cfg: dict):
    if cfg["rules"] is None:
        fallback = {"events": cfg["events"], "side": "both"}
        for ticker in cfg["tickers"]:
            for tf in cfg["timeframes"]:
                yield ticker, tf, fallback, tf not in channels.TIMEFRAMES
        return
    for rule in cfg["rules"]:
        if rule["enabled"] and any(rule["events"].values()):
            for tf in rule["timeframes"]:
                yield rule["ticker"], tf, rule, True


def auto_rule(cfg: dict) -> dict:
    """#1284 how a ticker taken on its own is watched: the common timeframes and events the screen shows in
    common mode; under per-ticker rules (the common ones hidden there) the default 1-hour bars, touches only."""
    if cfg["rules"] is None:
        return {"timeframes": cfg.get("timeframes") or DEFAULT["timeframes"],
                "events": cfg.get("events") or DEFAULT["events"], "side": "both"}
    return {"timeframes": list(DEFAULT["timeframes"]), "events": {e: e == "touch" for e in EVENTS}, "side": "both"}


def _auto_work(cfg: dict, auto: list[str]):
    rule = auto_rule(cfg)
    for ticker in auto:
        for tf in rule["timeframes"]:
            yield ticker, tf, rule, tf not in channels.TIMEFRAMES


def held_rule(cfg: dict, ticker: str) -> dict | None:
    """#1429 how a holding is watched on HELD_TIMEFRAMES: the common events in common mode; under per-ticker rules
    its own rule's events and side or, with no rule of its own, HELD_EVENTS (the common events are hidden there).
    None - not read - under a rule turned off or with every event off that these frames can give (long: daily only)."""
    if cfg["rules"] is None:
        way = {"events": cfg["events"], "side": "both"}
    else:
        rule = next((r for r in cfg["rules"] if r["ticker"] == ticker), None)
        if rule is not None and not rule["enabled"]:
            return None
        way = {"events": rule["events"], "side": rule["side"]} if rule else {"events": dict(HELD_EVENTS), "side": "both"}
    return way if any(on for event, on in way["events"].items() if event != "long") else None


def _held_work(cfg: dict, held: list[str]):
    for ticker in held:
        rule = held_rule(cfg, ticker)
        if rule is not None:
            for tf in HELD_TIMEFRAMES:
                yield ticker, tf, rule, True        # closed bars on the session grid only (desk.line_watch_bars)


def _plan(cfg: dict, held: list[str]) -> list[tuple[str, str, dict, bool, bool]]:
    """#1429 each (ticker, timeframe) once, the first way that asks for it: the setting's, NQ=F's, the holdings'
    - with whether it is taken on its own."""
    work: dict[tuple[str, str], tuple[str, str, dict, bool, bool]] = {}
    for auto, items in ((False, _work(cfg)), (True, _auto_work(cfg, auto_tickers(cfg))),
                        (True, _held_work(cfg, held))):
        for ticker, tf, rule, verified in items:
            work.setdefault((ticker, tf), (ticker, tf, rule, verified, auto))
    return list(work.values())


async def run_pass(watch: LineWatch, prices, pusher) -> int:
    """Read at most PASS_MAX due frames, those due longest first (#1429: a bar missing on every pass cannot keep
    the frames after it from their turn). A missing/uncertain bar never falls back to an older signal."""
    owner = await asyncio.to_thread(watch.owner_snapshot) if watch.owner_snapshot is not None else None
    if watch.owner_snapshot is not None and owner is None:
        watch.forget_held()
        return 0
    cfg = await asyncio.to_thread(watch.settings)
    if not cfg["enabled"]:
        watch.forget_held()
        return 0
    work = _plan(cfg, await watch.held(cfg))
    watch.auto = {(ticker, tf) for ticker, tf, _rule, _verified, auto in work if auto}
    watch.listed = {ticker for ticker, _tf, _rule, _verified, auto in work if not auto}
    started, never = watch.clock(), datetime.min.replace(tzinfo=UTC)
    due = sorted((w for w in work if watch.due(w[0], w[1], started)),      # stable: ties keep the order above
                 key=lambda w: watch._due.get((w[0], w[1]), never))
    sent = reads = 0
    for ticker, tf, rule, verified, _auto in due:
        if reads >= PASS_MAX:
            break
        try:
            if not verified:
                reads += 1
                got = await prices.candles(ticker, tf, channels.BARS[tf])
                sent += len(await asyncio.to_thread(watch.scan, ticker, tf, got["bars"], pusher, cfg,
                                                    got.get("fetched_at"), owner=owner))
                continue
            market = line_watch_bars.market_of(ticker)
            if market is None:  # a stale stored rule rather than a verified request
                watch._due[(ticker, tf)] = watch.clock() + timedelta(seconds=IDLE_SEC)
                continue
            plan = line_watch_bars.plan(market, tf, watch.clock())
            watch._due[(ticker, tf)] = plan.next_at
            if plan.expected is None:
                log.debug("line watch %s %s: %s", market, tf, plan.reason)
                continue
            reads += 1
            interval, count = line_watch_bars.source_request(tf)
            got = await prices.candles(ticker, interval, count)
            at = watch.clock()
            sample = line_watch_bars.sample(market, tf, plan, got, at)
            if sample.reason is not None:
                log.debug("line watch %s %s: %s", market, tf, sample.reason)
                watch._due[(ticker, tf)] = min(plan.next_at, at + timedelta(seconds=TICK_SEC))
                continue
            sent += len(await asyncio.to_thread(watch._scan_confirmed, ticker, tf, rule, sample, plan.expected.end,
                                                pusher, owner=owner, expected_settings=cfg))
        except Exception as exc:  # noqa: BLE001 - one rule's failure leaves the others
            log.warning("line signals %s failed: %s", tf, type(exc).__name__)
            watch._due[(ticker, tf)] = watch.clock() + timedelta(seconds=IDLE_SEC)
    return sent
