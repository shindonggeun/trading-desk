"""#1356 the stock card's Yahoo ``info`` (/api/stock/profile) is kept per request view (desk.view): the owner's entry
is never another account's hit - by how fast the card answers it would tell which tickers the owner opened within a
day (its held failure, that the owner's read failed). A guest's entries live a minute at most, GUEST_MAX of them,
never evict the owner's, and its Yahoo reads go GUEST_INFO_PARALLEL at a time."""

import asyncio
import functools
import threading
import time

import pytest

from desk import api, view
from desk import shared_cache as sc
from desk import stock_profile as sp
from desk.prices import Bar, PriceSource, ViewPrices
from desk.ttl_cache import TTLCache
from tests.test_favorites import OTHER, OWNER, PASSWORD, _app, _login
from tests.test_sr import WEEKLY, _Bars, _source

PATH = "/api/stock/profile"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    """Module caches of the test's own (the guest gate is per event loop already)."""
    monkeypatch.setattr(sp, "_INFO", TTLCache(sp.INFO_CACHE_MAX, sp.INFO_TTL_SEC))
    guest = getattr(sp, "_GUEST_INFO", None)
    monkeypatch.setattr(sp, "_GUEST_INFO", TTLCache(guest.max_items, guest.ttl) if guest else
                        TTLCache(sc.GUEST_MAX, sc.GUEST_TTL_SEC), raising=False)   # the module's own limits


def test_a_guests_info_limits_are_the_guest_tiers():
    assert (sp._GUEST_INFO.max_items, sp._GUEST_INFO.ttl) == (sc.GUEST_MAX, sc.GUEST_TTL_SEC)
    assert (sp._GUEST_READS.parallel, sp._GUEST_READS.waiting) == (sp.GUEST_INFO_PARALLEL, sp.GUEST_INFO_WAITING)


class Info:
    """Yahoo ``info`` stand-in: counts its calls (thread-safe), answers a whole card."""

    def __init__(self, fail=(), delay=0.02):
        self.calls, self.fail, self.running, self.most, self.delay = [], set(fail), 0, 0, delay
        self._lock = threading.Lock()

    def __call__(self, ticker):
        with self._lock:
            self.calls.append(ticker)
            self.running += 1
            self.most = max(self.most, self.running)
        try:
            time.sleep(self.delay)
            if ticker in self.fail:
                raise ValueError("yahoo info down")
            return {"longName": ticker, "marketCap": 1}
        finally:
            with self._lock:
                self.running -= 1


async def _levels(prices, ticker):
    return {"levels": []}


class _Prices:
    async def candles(self, ticker, interval="1d", count=120, indicators=()):
        return {"bars": [], "source": "yahoo"}

    async def quote(self, ticker):
        raise RuntimeError("no quote")


def _as(guest: bool, coro):
    async def go():
        view.GUEST.set(guest)
        return await coro
    return asyncio.run(go())


def test_another_account_never_gets_the_owners_info(db_url, monkeypatch):
    info = Info()
    owner_source, _ = _source()
    guest_source = PriceSource(_Bars(), yahoo_candles=lambda t, i, c: [Bar(**b) for b in WEEKLY[-c:]], shared=False)
    monkeypatch.setattr(api, "Profiles", functools.partial(sp.Profiles, info=info))
    app = _app(db_url, prices=ViewPrices(owner_source, guest_source))

    def switch(client, username):
        client.post("/api/auth/logout")
        assert client.post("/api/auth/login", json={"username": username, "password": PASSWORD}).status_code == 204

    def card(client, **params):
        response = client.get(PATH, params=params)
        assert response.status_code == 200, response.text
        return response.json()

    with _login(app) as client:
        assert card(client, ticker="AMD")["facts"]["name"] == "AMD" and info.calls == ["AMD"]
        assert card(client, tickers="NVDA,MU")["items"] and sorted(info.calls) == ["AMD", "MU", "NVDA"]

        switch(client, OTHER)
        card(client, ticker="AMD")
        assert info.calls.count("AMD") == 2                      # read again: not the owner's info
        card(client, tickers="AMD,NVDA,MU")                      # the many-ticker card too
        assert (info.calls.count("AMD"), info.calls.count("NVDA"), info.calls.count("MU")) == (2, 2, 2)

        switch(client, OWNER)
        card(client, tickers="AMD,NVDA,MU")
        assert len(info.calls) == 6                              # the owner's still hit


def test_a_guests_info_lives_a_minute_and_never_evicts_the_owners():
    info, now = Info(), [0.0]
    p = sp.Profiles(_Prices(), info=info, levels=_levels, clock=lambda: now[0])
    _as(False, p.one("AMD"))
    for n in range(sc.GUEST_MAX + 1):                            # a guest past its limit
        _as(True, p.one(f"G{n}"))
    assert len(sp._GUEST_INFO) == sc.GUEST_MAX and len(sp._INFO) == 1
    _as(False, p.one("AMD"))
    assert info.calls.count("AMD") == 1                          # the owner's entry still answers it

    _as(True, p.one("AMD"))
    now[0] += sc.GUEST_TTL_SEC - 1
    _as(True, p.one("AMD"))
    assert info.calls.count("AMD") == 2                          # the guest's own hit within the minute
    now[0] += 1
    _as(True, p.one("AMD"))
    assert info.calls.count("AMD") == 3                          # gone after it
    now[0] = sp.INFO_TTL_SEC - 1
    _as(False, p.one("AMD"))
    assert info.calls.count("AMD") == 3                          # the owner's lives its day


def test_a_failure_is_held_per_view_and_a_guests_a_minute_at_most():
    info, now = Info(fail={"AMD"}), [0.0]
    p = sp.Profiles(_Prices(), info=info, levels=_levels, clock=lambda: now[0])
    assert _as(False, p.one("AMD"))["errors"]["info"] == "ValueError"
    info.fail.clear()
    assert "info" not in _as(True, p.one("AMD"))["errors"]       # the owner's held failure is not the guest's
    assert info.calls == ["AMD", "AMD"]
    assert _as(False, p.one("AMD"))["errors"]["info"] == "ValueError" and len(info.calls) == 2   # still the owner's

    info.fail.add("MU")
    _as(True, p.one("MU"))
    now[0] += sc.GUEST_TTL_SEC
    info.fail.clear()
    assert "info" not in _as(True, p.one("MU"))["errors"]        # held a minute, not INFO_RETRY_SEC


def test_a_guests_info_reads_go_a_few_at_a_time_and_the_owners_do_not_wait():
    info = Info(delay=0.1)                                       # long enough for the reads under way to overlap
    p = sp.Profiles(_Prices(), info=info, levels=_levels)

    async def guest():
        view.GUEST.set(True)
        return await p.many([f"G{n}" for n in range(8)])

    async def owner():
        return await p.many([f"O{n}" for n in range(8)])

    asyncio.run(guest())
    guests_most, info.most = info.most, 0
    asyncio.run(owner())
    assert (guests_most, info.most) == (sp.GUEST_INFO_PARALLEL, sp.PARALLEL)


def test_too_many_guest_reads_waiting_leave_the_card_without_its_facts(monkeypatch):
    monkeypatch.setattr(sp, "_GUEST_READS", sc.GuestSlots(1, 1))
    info = Info()
    p = sp.Profiles(_Prices(), info=info, levels=_levels)

    async def go():
        view.GUEST.set(True)
        return await asyncio.gather(p.one("AMD"), p.one("NVDA"))

    cards = asyncio.run(go())
    assert sorted(c["errors"].get("info", "") for c in cards) == ["", "GuestBusy"]
    assert len(info.calls) == 1 and len(sp._GUEST_INFO) == 1    # the busy one read nothing, held nothing


def test_yahoo_info_skips_yfinances_cached_complementary_call(monkeypatch):
    """#1356 the complementary key-statistics call goes through yfinance's process-wide LRU: never made."""
    import yfinance as yf

    asked = []

    def fetch_info(self):
        asked.append("info")
        self._info = {"longName": "AMD"}

    def complementary(self):
        if not self._already_fetched_complementary:
            asked.append("complementary")

    quote = type(yf.Ticker("AMD")._quote)
    monkeypatch.setattr(quote, "_fetch_info", fetch_info)
    monkeypatch.setattr(quote, "_fetch_complementary", complementary)
    assert sp.yahoo_info("AMD") == {"longName": "AMD"} and asked == ["info"]
