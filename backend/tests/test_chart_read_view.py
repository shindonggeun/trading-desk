"""#1354 the chart read (/api/chart-read) and the line memo (/api/lines) are kept per request view (desk.view): an
answer the owner's view made is never another account's hit - its ``generated_at`` / ``observed_at`` would tell when
the owner opened the ticker's chart, and the skipped source reads how fast. A guest's entries live a minute at most,
GUEST_MAX of them, and never clear the owner's. One client (one lifespan), accounts in turn."""

import pytest

from desk import chart_read, long_lines
from desk import shared_cache as sc
from desk.prices import Bar, PriceSource, ViewPrices
from tests.test_favorites import OTHER, OWNER, PASSWORD, _app, _login
from tests.test_sr import WEEKLY, _Bars, _source

CHART = "/api/chart-read"
LINES = "/api/lines"


@pytest.fixture
def desk(db_url, monkeypatch):
    """(client, owner's Yahoo reads, guest's Yahoo reads, computed chart reads, computed line sets, switch)."""
    owner_source, owner_yahoo = _source()
    guest_yahoo = []

    def guest_candles(ticker, interval, count):
        guest_yahoo.append((interval, count))
        return [Bar(**bar) for bar in WEEKLY[-count:]]

    guest_source = PriceSource(_Bars(), yahoo_candles=guest_candles, shared=False)
    reads, lines = [], []
    real_read, real_lines = chart_read.read, long_lines.for_chart

    def counted_read(ticker, frames):
        reads.append(ticker)
        return real_read(ticker, frames)

    def counted_lines(bars, *args):                     # only /api/lines' daily answer calls it
        lines.append(len(bars))
        return real_lines(bars, *args)

    monkeypatch.setattr(chart_read, "read", counted_read)
    monkeypatch.setattr(long_lines, "for_chart", counted_lines)
    app = _app(db_url, prices=ViewPrices(owner_source, guest_source))

    def switch(client, username):
        client.post("/api/auth/logout")
        assert client.post("/api/auth/login", json={"username": username, "password": PASSWORD}).status_code == 204

    with _login(app) as client:
        yield client, owner_yahoo, guest_yahoo, reads, lines, switch


def _get(client, path, ticker, tf="1d"):
    response = client.get(path, params={"ticker": ticker, "tf": tf})
    assert response.status_code == 200, response.text
    return response.json()


def test_another_account_never_gets_the_owners_chart_read_or_line_memo(desk):
    client, owner_yahoo, guest_yahoo, reads, lines, switch = desk
    _get(client, CHART, "NVDA")
    _get(client, LINES, "NVDA")
    assert (len(reads), len(lines)) == (1, 1)
    owner_reads = len(owner_yahoo)

    switch(client, OTHER)
    _get(client, CHART, "NVDA")
    _get(client, LINES, "NVDA")
    assert (len(reads), len(lines)) == (2, 2)               # computed again: not the owner's answer
    assert guest_yahoo and len(owner_yahoo) == owner_reads  # on its own source
    seen = len(guest_yahoo)
    _get(client, CHART, "NVDA")
    _get(client, LINES, "NVDA")
    assert (len(reads), len(lines), len(guest_yahoo)) == (2, 2, seen)   # the guest's own entries do answer it

    switch(client, OWNER)
    _get(client, CHART, "NVDA")
    _get(client, LINES, "NVDA")
    assert (len(reads), len(lines), len(owner_yahoo)) == (2, 2, owner_reads)   # the owner's still hit


def test_a_guests_entries_are_bounded_short_lived_and_never_clear_the_owners(desk, monkeypatch):
    client, _owner_yahoo, _guest_yahoo, reads, lines, switch = desk
    _get(client, CHART, "NVDA")
    _get(client, LINES, "NVDA")
    switch(client, OTHER)
    monkeypatch.setattr(sc, "GUEST_MAX", 2)
    for ticker in ("AMD", "INTC", "MU", "AVGO"):            # the guest's view fills and clears twice
        _get(client, CHART, ticker)
        _get(client, LINES, ticker)
    before = (len(reads), len(lines))
    _get(client, CHART, "AMD")                              # cleared with the guest's first two
    _get(client, LINES, "AMD")
    assert (len(reads), len(lines)) == (before[0] + 1, before[1] + 1)
    monkeypatch.setattr(sc, "GUEST_TTL_SEC", 0.0)           # kept no longer than this
    _get(client, CHART, "TSM")
    _get(client, LINES, "TSM")
    before = (len(reads), len(lines))
    _get(client, CHART, "TSM")
    _get(client, LINES, "TSM")
    assert (len(reads), len(lines)) == (before[0] + 1, before[1] + 1)

    switch(client, OWNER)
    before = (len(reads), len(lines))
    _get(client, CHART, "NVDA")
    _get(client, LINES, "NVDA")
    assert (len(reads), len(lines)) == before               # the owner's entries survived the guest's


def test_the_owners_full_view_clears_its_own_entries_only(desk, monkeypatch):
    from desk import api

    client, _owner_yahoo, _guest_yahoo, reads, _lines, switch = desk
    switch(client, OTHER)
    _get(client, CHART, "NVDA")
    switch(client, OWNER)
    monkeypatch.setattr(api, "CHART_MEMO_MAX", 2)
    for ticker in ("AMD", "INTC", "MU"):
        _get(client, CHART, ticker)
    switch(client, OTHER)
    before = len(reads)
    _get(client, CHART, "NVDA")
    assert len(reads) == before                             # the guest's entry stayed
    switch(client, OWNER)
    _get(client, CHART, "AMD")
    assert len(reads) == before + 1                         # the owner's own were cleared at CHART_MEMO_MAX


def test_the_lines_are_computed_on_the_compute_pool_in_the_requests_view(desk, monkeypatch):
    # #1380 the lines' maths runs on desk.pools.COMPUTE, not the default executor - and still in the request's
    # view (desk.view), as asyncio.to_thread carried it: the owner's computes as the owner, another account's as a guest
    from desk import channels, view

    client, _owner_yahoo, _guest_yahoo, _reads, _lines, switch = desk
    seen = []
    real_channels, real_long = channels.lines, long_lines.for_chart

    def where(fn, name):
        def wrapped(*args):
            import threading
            seen.append((name, threading.current_thread().name.rsplit("_", 1)[0], view.guest()))
            return fn(*args)
        return wrapped

    monkeypatch.setattr(channels, "lines", where(real_channels, "channels"))
    monkeypatch.setattr(long_lines, "for_chart", where(real_long, "long"))
    _get(client, LINES, "AMD")
    assert seen == [("channels", "desk-compute", False), ("long", "desk-compute", False)]
    switch(client, OTHER)
    seen.clear()
    _get(client, LINES, "AMD")
    assert seen == [("channels", "desk-compute", True), ("long", "desk-compute", True)]
