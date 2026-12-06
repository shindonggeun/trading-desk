"""#887 Cboe delayed-quote source, against a fixture in Cboe's delayed-quote file shape."""

import asyncio
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from desk import options_cboe as cboe
from desk import options_detail as opt

RAW = (Path(__file__).parent / "fixtures" / "cboe_delayed_options_nvda.json").read_bytes()
NOW = datetime(2026, 12, 5, 15, tzinfo=UTC)   # Saturday in New York, after Friday's snapshot
NEAR, FAR = date(2026, 12, 11), date(2027, 1, 15)


class Clock:
    def __init__(self):
        self.t = 1000.0
        self.slept = []

    def __call__(self):
        return self.t

    async def sleep(self, seconds):
        self.slept.append(seconds)
        self.t += seconds


class Cdn:
    def __init__(self, answers=None):
        self.answers = answers or {}
        self.urls = []

    async def __call__(self, url):
        self.urls.append(url)
        await asyncio.sleep(0)
        ticker = url.rsplit("/", 1)[1].removesuffix(".json")
        return self.answers.get(ticker, (200, RAW))


def _source(cdn=None, clock=None):
    clock = clock or Clock()
    return cboe.CboeOptions(cdn or Cdn(), clock=clock, sleep=clock.sleep), clock


def test_parse_reads_expiries_adjusted_roots_and_declared_timing():
    snap = cboe.parse(RAW, "NVDA")
    assert snap.expirations == (NEAR, FAR)
    near = snap.contracts[NEAR]
    assert len(near) == 7 and [c.symbol for c in near if not c.standard] == ["NVDA1261211C00180000"]
    first = near[0]
    assert (first.side, first.strike, first.volume, first.oi) == ("call", 180.0, 15320.0, 21050.0)
    stamp = datetime(2026, 12, 4, 16, 15, 2, tzinfo=opt.ET)
    assert snap.volume == opt.MetricTime(date(2026, 12, 4), stamp, 900)
    assert snap.oi == opt.MetricTime()   # Cboe does not stamp open interest
    assert snap.spot == opt.Underlying(183.42, stamp, 900)


@pytest.mark.parametrize("body", [b"<!DOCTYPE html><title>Attention Required!</title>", b'{"data": {}}', b"[]"])
def test_parse_refuses_a_body_that_is_not_a_cboe_file(body):
    with pytest.raises((ValueError, TypeError)):
        cboe.parse(body, "NVDA")


def test_share_class_ticker_matches_its_unpunctuated_root():
    raw = {"data": {"options": [{"option": "BRKB261211C00500000", "volume": 1, "open_interest": 2}]}}
    snap = cboe.parse(raw, "BRK.B")
    assert snap.expirations == (NEAR,) and snap.contracts[NEAR][0].standard is True
    assert snap.volume == opt.MetricTime(None, None, 900)   # no timestamp: date and time unknown


def test_detail_reports_cboe_ratios_label_and_delay():
    source, _ = _source()

    async def go():
        detail = opt.OptionsDetail(source, now=lambda: NOW)
        return await detail.get("NVDA"), await detail.get("NVDA", FAR)

    near, far = asyncio.run(go())
    assert (near["status"], near["source"], near["source_label"]) == ("ok", "cboe", "지연 견적 · 원천 Cboe")
    assert near["expirations"] == [NEAR.isoformat(), FAR.isoformat()] and near["expiration"] == NEAR.isoformat()
    assert (near["volume"]["calls"], near["volume"]["puts"]) == (45550, 22450)
    assert near["volume"]["put_call_ratio"] == pytest.approx(22450 / 45550)
    assert (near["oi"]["calls"], near["oi"]["puts"]) == (93150, 55569)
    assert near["volume"]["trade_date"] == "2026-12-04" and near["volume"]["delay_sec"] == 900
    assert near["volume"]["as_of"] == "2026-12-04T21:15:02+00:00"
    assert (near["oi"]["trade_date"], near["oi"]["as_of"], near["oi"]["delay_sec"]) == (None, None, None)
    assert near["spot"] == {"price": 183.42, "as_of": "2026-12-04T21:15:02+00:00", "delay_sec": 900}
    assert near["excluded_contracts"] == 1   # the adjusted NVDA1 series
    assert near["top"]["oi"]["calls"][0] == {"strike": 200.0, "count": 41890}
    # a missing volume keeps the ratio out instead of counting it as zero
    assert (far["volume"]["status"], far["volume"]["put_call_ratio"]) == ("partial", None)
    assert far["oi"]["put_call_ratio"] == pytest.approx(47800 / 51000)


def test_one_download_serves_catalog_and_every_chain_until_the_cache_expires():
    cdn = Cdn()
    source, clock = _source(cdn)

    async def go():
        await asyncio.gather(source.catalog("NVDA"), source.chain("NVDA", NEAR), source.chain("NVDA", FAR))
        await source.chain("NVDA", NEAR)
        assert cdn.urls == ["https://cdn.cboe.com/api/global/delayed_quotes/options/NVDA.json"]
        clock.t += cboe.CACHE_SEC
        await source.catalog("NVDA")
        assert len(cdn.urls) == 2

    asyncio.run(go())


def test_downloads_are_spaced_apart():
    cdn = Cdn()
    source, clock = _source(cdn)

    async def go():
        await asyncio.gather(source.catalog("NVDA"), source.catalog("AMD"), source.catalog("SPY"))

    asyncio.run(go())
    assert len(cdn.urls) == 3
    assert clock.slept == [cboe.MIN_INTERVAL_SEC, cboe.MIN_INTERVAL_SEC]


def test_not_found_is_not_listed_but_a_refusal_is_a_failure():
    cdn = Cdn({"ZZZZ": (404, b""), "NVDA": (403, b"")})
    source, clock = _source(cdn)

    async def go():
        detail = opt.OptionsDetail(source, now=lambda: NOW, clock=clock)
        missing = await detail.get("ZZZZ")
        refused = await detail.get("NVDA")
        assert (missing["status"], missing["reason"], missing["source"]) == ("no_options", "not_listed", "cboe")
        assert (refused["status"], refused["reason"]) == ("unavailable", "catalog_unavailable")
        with pytest.raises(RuntimeError):
            await source.catalog("NVDA")
        assert cdn.urls.count(cboe.positioning.CBOE_URL.format(ticker="NVDA")) == 1   # failure held FAIL_SEC
        cdn.answers.pop("NVDA")
        clock.t += cboe.FAIL_SEC
        assert (await source.catalog("NVDA")).expirations == (NEAR, FAR)

    asyncio.run(go())


def test_chain_for_an_expiry_gone_from_the_file_fails():
    source, _ = _source()
    with pytest.raises(LookupError):
        asyncio.run(source.chain("NVDA", date(2026, 12, 18)))
    with pytest.raises(ValueError):
        asyncio.run(source.catalog("005930.KS"))


def test_a_failure_is_held_as_a_marker_not_the_exception_with_its_body():
    async def broken(url):
        raise ConnectionError("dropped mid-body")

    source, _ = _source(broken)
    with pytest.raises(RuntimeError):
        asyncio.run(source.catalog("NVDA"))
    assert not isinstance(source._cache.get("NVDA"), BaseException)


def test_a_detail_timeout_is_not_held_while_the_download_lands():
    gate = asyncio.Event()

    async def slow(url):
        await gate.wait()
        return 200, RAW

    source, clock = _source(slow)

    async def go():
        detail = opt.OptionsDetail(source, now=lambda: NOW, clock=clock)
        original = opt.SOURCE_TIMEOUT_SECONDS
        opt.SOURCE_TIMEOUT_SECONDS = 0.01
        try:
            first = await detail.get("NVDA")
        finally:
            opt.SOURCE_TIMEOUT_SECONDS = original
        gate.set()
        await asyncio.sleep(0.05)   # the shielded download finishes into the source's cache
        return first, await detail.get("NVDA")

    first, retry = asyncio.run(go())
    assert first["reason"] == "catalog_unavailable"
    assert retry["status"] == "ok"   # not stuck behind a 30-second failure entry
