"""KOSPI200 option flow comparisons from the existing collector reads of KIS [0403]."""

from datetime import date, datetime, timedelta

from . import market_calendar, shared_cache
from .market_calendar import KST
from .ttl_cache import TTLCache

NAMESPACE = "option_flow"
VERSION = 1  # raw normalized call/put observations and their collection time, not the derived view
KEEP_SEC = shared_cache.MAX_TTL_SEC
CLASSES = ("foreign", "institution")
NOTE = ("순매수 금액은 산 프리미엄에서 판 프리미엄을 뺀 값입니다. 풋과 콜 모두 매도 금액이 더 크면 순매수는 음수입니다. "
        "풋 − 콜과 그 변화만으로 매매 신호를 단정하지 말고 선물 · 현물 수급과 함께 보세요.")


def _difference(left: float | None, right: float | None) -> float | None:
    return None if left is None or right is None else round(left - right, 1)


def _spread(sample: dict, investor: str) -> float | None:
    put = sample["put"].get(investor, {}).get("net_value_mn")
    call = sample["call"].get(investor, {}).get("net_value_mn")
    return _difference(put, call)


def _delta(sample: dict, baseline: dict | None) -> dict | None:
    if baseline is None or baseline["as_of"] >= sample["as_of"]:
        return None
    return {"baseline_as_of": baseline["as_of"], **{
        f"{inv}_delta_mn": _difference(_spread(sample, inv), _spread(baseline, inv)) for inv in CLASSES
    }}


def _view(sample: dict, day: date, opening: dict | None, previous: dict | None) -> dict:
    return {**sample, "note": NOTE, **{f"{inv}_put_minus_call_mn": _spread(sample, inv) for inv in CLASSES},
            "comparison": {"trade_date": day.isoformat(), "intraday": _delta(sample, opening),
                           "previous_session": _delta(sample, previous)}}


class OptionSnapshots:
    """First valid day-session and closing observations for each trading day.

    The collector owns writes. A card falling back to KIS can use the same baselines without moving them.
    The normalized observations survive a process restart or deploy when the shared tier is available.
    """

    def __init__(self, clock) -> None:
        self._cache = TTLCache(max_items=14, ttl=KEEP_SEC, clock=clock)

    async def _read(self, key: tuple[str, str]) -> tuple[dict | None, bool]:
        local, shared = self._cache.get(key, (None, False))
        if shared:
            return local, True
        hit = await shared_cache.aget_versioned(NAMESPACE, VERSION, key)
        if hit is None:
            return local, False
        snapshot, _, left = hit
        if (not isinstance(snapshot, dict) or not isinstance(snapshot.get("as_of"), str)
                or not snapshot["as_of"].startswith(key[0] + "T")
                or not all(isinstance(snapshot.get(side), dict) for side in ("call", "put"))):
            return local, False
        self._cache.put(key, (snapshot, True), ttl=left)
        return snapshot, True

    async def _save(self, key: tuple[str, str], snapshot: dict) -> None:
        written = await shared_cache.aput_versioned(NAMESPACE, VERSION, key, snapshot, KEEP_SEC)
        self._cache.put(key, (snapshot, written))

    async def _last_close(self, day: date, last: dict | None) -> dict | None:
        close, _ = await self._read((day.isoformat(), "close"))
        if close is None or (last and last["as_of"] >= close["as_of"]):
            return last
        opening, _ = await self._read((day.isoformat(), "open"))
        prior = market_calendar.previous_open("kr", day)
        previous, _ = await self._read((prior.isoformat(), "close"))
        return _view(close, day, opening, previous)

    async def observe(self, sample: dict | None, last: dict | None, started: datetime, *, capture: bool) -> dict | None:
        local = started.astimezone(KST)
        day = local.date()
        prior = market_calendar.previous_open("kr", day)
        if not market_calendar.is_open("kr", day):
            return await self._last_close(prior, last)

        # KOSPI200's regular derivatives session starts 15 min before spot and ends 15 min after it.
        # Reuse the calendar's late opens and CSAT close; the collector also reads shortly after the close.
        spot_open, spot_close = market_calendar.session_bounds("kr", day)
        offset = timedelta(minutes=15)
        opens, closes = spot_open - offset, spot_close + offset
        if local < opens:
            return await self._last_close(prior, last)
        if sample is None or local >= closes + offset or not sample["as_of"].startswith(day.isoformat() + "T"):
            latest = await self._last_close(day, last)
            return await self._last_close(prior, latest)

        previous, _ = await self._read((prior.isoformat(), "close"))
        open_key = (day.isoformat(), "open")
        opening, open_shared = await self._read(open_key)
        # The source has no trading date. At the opening, a leg can still repeat the previous close.
        if opening is None and previous and any(sample[side] == previous[side] for side in ("call", "put")):
            return await self._last_close(prior, last)

        if capture and any(_spread(sample, inv) is not None for inv in CLASSES):
            if local < closes and not open_shared:
                opening = opening or sample
                await self._save(open_key, opening)
            if local > closes:
                close_key = (day.isoformat(), "close")
                close, close_shared = await self._read(close_key)
                if not close_shared:
                    await self._save(close_key, close or sample)
        return _view(sample, day, opening, previous)
