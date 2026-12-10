"""#1355 the option detail (/api/positioning/options) keeps its caches per request view (desk.view): a chain the
owner's view read is never another account's hit - its ``fetched_at`` would tell when the owner opened the ticker's
option screen, and the skipped source read how fast. Neither is the Cboe snapshot under it. A guest's entries live a
minute at most, GUEST_MAX of them, never evict the owner's, and its source reads go one at a time."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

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


class _Held(Source):
    """A source whose reads wait for ``release``, counting reads under way per view."""

    def __init__(self):
        super().__init__()
        self.release = asyncio.Event()
        self.running = {True: 0, False: 0}
        self.most = {True: 0, False: 0}

    async def catalog(self, ticker):
        guest = view.guest()
        self.running[guest] += 1
        self.most[guest] = max(self.most[guest], self.running[guest])
        await self.release.wait()
        self.running[guest] -= 1
        return await super().catalog(ticker)


def test_a_guest_asking_while_the_owners_read_is_under_way_reads_on_its_own():
    source = _Held()
    detail = opt.OptionsDetail(source)

    async def guest():
        view.GUEST.set(True)
        return await detail.get("NVDA")

    async def go():
        owner = asyncio.ensure_future(detail.get("NVDA"))
        await asyncio.sleep(0.01)
        other = asyncio.ensure_future(guest())
        await asyncio.sleep(0.01)
        source.release.set()
        return await owner, await other

    owner, other = asyncio.run(go())
    assert [t for t, _ in source.calls] == ["NVDA"] * 4      # catalog and chain read for each view: no shared flight
    assert owner["status"] == other["status"] == "ok"


def test_guests_under_load_leave_the_owner_its_share_of_source_reads():
    source = _Held()
    detail = opt.OptionsDetail(source)

    async def guest(ticker):
        view.GUEST.set(True)
        return await detail.get(ticker)

    async def go():
        reads = [asyncio.ensure_future(guest(f"G{n}")) for n in range(4)]
        await asyncio.sleep(0.01)
        reads += [asyncio.ensure_future(detail.get(f"O{n}")) for n in range(4)]
        await asyncio.sleep(0.01)
        source.release.set()
        await asyncio.gather(*reads)

    asyncio.run(go())
    assert source.most == {True: opt.GUEST_PARALLEL, False: opt.MAX_PARALLEL - opt.GUEST_PARALLEL}


def test_a_guest_never_joins_the_owners_cboe_download():
    release = asyncio.Event()
    cdn = Cdn()

    async def slow(url):
        await release.wait()
        return await Cdn.__call__(cdn, url)

    source, _ = _cboe(slow)

    async def guest():
        view.GUEST.set(True)
        return await source.snapshot("NVDA")

    async def go():
        owner = asyncio.ensure_future(source.snapshot("NVDA"))
        await asyncio.sleep(0.01)
        other = asyncio.ensure_future(guest())
        await asyncio.sleep(0.01)
        release.set()
        return await owner, await other

    asyncio.run(go())
    assert len(cdn.urls) == 2                                    # one download per view


def test_a_guests_cboe_downloads_under_way_are_bounded_and_the_owners_are_not():
    release = asyncio.Event()
    cdn = Cdn()

    async def slow(url):
        await release.wait()
        return await Cdn.__call__(cdn, url)

    source, _ = _cboe(slow)

    async def guest(ticker):
        view.GUEST.set(True)
        return await source.snapshot(ticker)

    async def go():
        first = [asyncio.ensure_future(guest(t)) for t in ("NVDA", "AMD")]
        await asyncio.sleep(0.01)
        with pytest.raises(RuntimeError):                         # a third guest download is refused, not queued
            await asyncio.ensure_future(guest("MU"))           # (a task: its view is its own)
        again = asyncio.ensure_future(guest("NVDA"))              # joining one under way is fine
        owner = asyncio.ensure_future(source.snapshot("MU"))      # the owner is not bounded
        await asyncio.sleep(0.01)
        release.set()
        await asyncio.gather(*first, again, owner)
        return await asyncio.ensure_future(guest("MU"))           # free again once they landed

    assert asyncio.run(go()) is not None
    assert sorted(u.rsplit("/", 1)[1] for u in cdn.urls) == ["AMD.json", "MU.json", "MU.json", "NVDA.json"]
    assert source._guest_cache.get("MU") is not None and not source._guest_flights
