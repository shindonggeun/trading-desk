"""#1355 the option detail (/api/positioning/options) keeps its caches per request view (desk.view): a chain the
owner's view read is never another account's hit - its ``fetched_at`` would tell when the owner opened the ticker's
option screen, and the skipped source read how fast. Neither is the Cboe snapshot under it. A guest's entries live a
minute at most, GUEST_MAX of them, never evict the owner's, and its source reads go one at a time."""

import asyncio
from datetime import UTC, datetime, timedelta

from desk import options_cboe as cboe
from desk import options_detail as opt
from desk import shared_cache as sc
from desk import view
from tests.test_favorites import OTHER, OWNER, PASSWORD, _app, _login
from tests.test_options_cboe import Cdn
from tests.test_options_cboe import _source as _cboe
from tests.test_options_detail_api import Source

PATH = "/api/positioning/options"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _as(guest: bool, coro):
    """Run ``coro`` in a guest's view (``guest``) or the owner's, as desk.view's middleware would."""
    async def go():
        view.GUEST.set(guest)
        return await coro
    return asyncio.run(go())


def _get(client, ticker):
    response = client.get(PATH, params={"ticker": ticker})
    assert response.status_code == 200, response.text
    return response.json()


def test_another_account_never_gets_the_owners_chain_or_its_fetched_at(db_url):
    source = Source()
    app = _app(db_url, options_provider=source)
    with _login(app) as client:
        owner = _get(client, "NVDA")
        assert owner["status"] == "ok" and len(source.calls) == 2

        client.post("/api/auth/logout")
        assert client.post("/api/auth/login", json={"username": OTHER, "password": PASSWORD}).status_code == 204
        other = _get(client, "NVDA")
        assert len(source.calls) == 4                           # read again: not the owner's catalog and chain
        assert other["fetched_at"] != owner["fetched_at"]       # its own read time, not the owner's
        assert _get(client, "NVDA")["fetched_at"] == other["fetched_at"] and len(source.calls) == 4  # its own hit

        client.post("/api/auth/logout")
        assert client.post("/api/auth/login", json={"username": OWNER, "password": PASSWORD}).status_code == 204
        assert _get(client, "NVDA")["fetched_at"] == owner["fetched_at"] and len(source.calls) == 4  # still the owner's


def test_a_guests_entries_live_a_minute_and_never_evict_the_owners():
    source, clock = Source(), Clock()
    detail = opt.OptionsDetail(source, clock=clock)
    _as(False, detail.get("NVDA"))
    owner_calls = len(source.calls)
    for n in range(sc.GUEST_MAX + 1):                           # a guest past its limit
        _as(True, detail.get(f"G{n}"))
    assert len(detail._guest_chains) == sc.GUEST_MAX and len(detail._guest_catalogs) == sc.GUEST_MAX
    _as(False, detail.get("NVDA"))
    assert len(source.calls) == owner_calls + 2 * (sc.GUEST_MAX + 1)   # the owner's entry still answers it

    _as(True, detail.get("NVDA"))
    seen = len(source.calls)
    clock.t += sc.GUEST_TTL_SEC - 1
    _as(True, detail.get("NVDA"))
    assert len(source.calls) == seen                             # the guest's own hit within the minute
    clock.t += 1
    _as(True, detail.get("NVDA"))
    assert len(source.calls) == seen + 2                         # gone after it
    _as(False, detail.get("NVDA"))
    assert len(source.calls) == seen + 2                         # the owner's still hits: it lives 180 s


def test_a_guests_source_reads_go_one_at_a_time_and_leave_the_owner_its_share():
    class Slow(Source):
        def __init__(self):
            super().__init__()
            self.running = self.most = 0

        async def catalog(self, ticker):
            self.running += 1
            self.most = max(self.most, self.running)
            await asyncio.sleep(0.01)
            self.running -= 1
            return await super().catalog(ticker)

    source = Slow()
    detail = opt.OptionsDetail(source)

    async def guest(ticker):
        view.GUEST.set(True)
        return await detail.get(ticker)

    async def go():
        await asyncio.gather(*(guest(f"G{n}") for n in range(4)))
        guests_most = source.most
        source.most = 0
        await asyncio.gather(*(detail.get(f"O{n}") for n in range(4)))   # the owner's view (no request)
        return guests_most, source.most

    assert asyncio.run(go()) == (opt.GUEST_PARALLEL, opt.MAX_PARALLEL)


def test_the_cboe_snapshot_is_not_shared_between_views():
    cdn = Cdn()
    source, clock = _cboe(cdn)
    _as(False, source.snapshot("NVDA"))
    assert len(cdn.urls) == 1
    _as(True, source.snapshot("NVDA"))
    assert len(cdn.urls) == 2                                    # downloaded again: not the owner's snapshot
    _as(True, source.snapshot("NVDA"))
    assert len(cdn.urls) == 2                                    # the guest's own
    clock.t += sc.GUEST_TTL_SEC
    _as(True, source.snapshot("NVDA"))
    assert len(cdn.urls) == 3                                    # a minute at most
    _as(False, source.snapshot("NVDA"))
    assert len(cdn.urls) == 3                                    # the owner's lives CACHE_SEC


def test_a_guests_cboe_failure_is_held_a_minute_at_most_and_not_the_owners():
    cdn = Cdn({"NVDA": (503, b"")})
    source, clock = _cboe(cdn)
    for guest in (True, True):
        try:
            _as(guest, source.snapshot("NVDA"))
        except RuntimeError:
            pass
    assert len(cdn.urls) == 1                                    # the guest's failure held
    cdn.answers.clear()
    assert _as(False, source.snapshot("NVDA")) is not None and len(cdn.urls) == 2   # not the owner's failure
    clock.t += sc.GUEST_TTL_SEC
    assert _as(True, source.snapshot("NVDA")) is not None and len(cdn.urls) == 3    # held a minute, not FAIL_SEC
    assert source._guest_cache.max_items <= sc.GUEST_MAX


def test_the_detail_over_cboe_tells_a_guest_its_own_fetched_at():
    source, _ = _cboe()
    now = [datetime(2026, 12, 5, 15, tzinfo=UTC)]
    detail = opt.OptionsDetail(source, now=lambda: now[0])
    owner = _as(False, detail.get("NVDA"))
    now[0] += timedelta(seconds=30)
    other = _as(True, detail.get("NVDA"))
    assert owner["status"] == other["status"] == "ok" and other["source"] == cboe.SOURCE
    assert (owner["fetched_at"], other["fetched_at"]) == (
        "2026-12-05T15:00:00+00:00", "2026-12-05T15:00:30+00:00")
