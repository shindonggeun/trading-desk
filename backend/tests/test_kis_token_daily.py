"""#1448 the KIS access token is renewed once a day at 06:00 KST: the rule itself, the token store's ``renew`` hook,
and days of the ``tokens`` job against a fake KIS that hands out the same token for 6 hours, as KIS documents."""

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from desk import token_store
from desk.db import make_engine, migrate
from desk.futures_flow import TOKEN_LIFE_SEC, TOKEN_PATH, KisError, KisRest, token_due
from desk.market_flow import KST
from desk.token_store import Issued, TokenUnavailable, token_hash
from tests.test_broker_token_share import _toss
from tests.test_token_store import Clock, Issuer, _row, _store
from tests.test_toss_token import FakeToss

AHEAD = 600.0                                    # api.TOKEN_AHEAD_SEC
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)


def kst(day: int, hour: int = 0, minute: int = 0, second: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, second, tzinfo=KST).astimezone(UTC)


T = kst(24, 6)                                   # a 06:00 KST


@pytest.fixture
def engine(db_url, monkeypatch):
    monkeypatch.setattr(token_store, "FAIL_FAST_SEC", 0.0)
    migrate(db_url)
    eng = make_engine(db_url)
    yield eng
    eng.dispose()


def _clock(at: datetime) -> Clock:
    clock = Clock()
    clock.at = at
    return clock


# --- the rule -------------------------------------------------------------------------------------------

SEC, MIN = timedelta(seconds=1), timedelta(minutes=1)
YESTERDAY = T - DAY + 2 * SEC                    # issued 06:00:02, ends 06:00:02 today
REISSUE = timedelta(hours=6, minutes=10)


@pytest.mark.parametrize(("issued", "life", "now", "due"), [
    pytest.param(YESTERDAY, DAY, T - 10 * MIN, False, id="ends-just-after-0600-at-0550"),
    pytest.param(YESTERDAY, DAY, T - SEC, False, id="ends-just-after-0600-at-055959"),
    pytest.param(YESTERDAY, DAY, T, True, id="ends-just-after-0600-at-0600"),
    pytest.param(T + 2 * SEC, DAY, T + 5 * SEC, False, id="issued-today"),
    pytest.param(T + 2 * SEC, DAY, T + DAY - SEC, False, id="issued-today-until-tomorrow"),
    pytest.param(T - 4 * MIN, DAY, T, False, id="issued-inside-the-grace"),
    pytest.param(T - 4 * MIN, DAY, T + 12 * HOUR, False, id="issued-inside-the-grace-later"),
    pytest.param(T - 6 * MIN, DAY, T, False, id="issued-before-the-grace"),
    pytest.param(T - 6 * MIN, DAY, T - 6 * MIN + REISSUE - SEC, False, id="kis-would-send-the-same-token"),
    pytest.param(T - 6 * MIN, DAY, T - 6 * MIN + REISSUE, True, id="kis-would-send-a-new-token"),
    pytest.param(T - 20 * HOUR, 24 * HOUR, T, True, id="issued-20-hours-ago"),
    pytest.param(None, DAY, T + HOUR, True, id="issue-time-unknown"),
    pytest.param(T + HOUR, HOUR, T + 2 * HOUR - 10 * MIN - SEC, False, id="an-hours-token-early"),
    pytest.param(T + HOUR, HOUR, T + 2 * HOUR - 10 * MIN, True, id="an-hours-token-near-its-end"),
    pytest.param(T - 30 * MIN, HOUR, T + 20 * MIN, True, id="an-hours-token-across-0600"),
])
def test_when_a_valid_token_is_due(issued, life, now, due):
    expires = (issued or T) + life
    assert token_due(issued, expires, now, AHEAD) is due


# --- the store's hook -----------------------------------------------------------------------------------

def test_a_renew_rule_never_holds_back_an_expired_or_a_refused_token(engine):
    clock, issue = Clock(), Issuer()
    minter = _store(engine, "collector", clock).slot("kis_rest", "secret")
    reader = _store(engine, "api", clock, wait_sec=0.05).slot("kis_rest", "secret")
    asked = []

    def never(*args):
        asked.append(args)
        return False

    async def keep():
        return await minter.keep(issue, ahead=AHEAD, renew=never)

    assert asyncio.run(keep())[0] == "tok-1" and not asked          # none yet: issued without asking the rule
    issued_at = clock.at
    clock.tick(3600 - 60)                                           # inside ``ahead``, still valid: the rule's call
    assert asyncio.run(keep()) is None and issue.count == 1
    assert asked == [(issued_at, issued_at + HOUR, clock.at)]
    clock.tick(60)
    assert asyncio.run(keep())[0] == "tok-2"                        # expired
    clock.tick(700)
    with pytest.raises(TokenUnavailable):
        asyncio.run(reader.get(issue, refused="tok-2"))             # a reader's 401
    assert _row(engine, "kis_rest")["refresh_for"] == token_hash("tok-2")
    assert asyncio.run(keep())[0] == "tok-3" and issue.count == 3


def test_a_renew_rule_waits_for_the_gap_and_never_touches_get(engine):
    clock, issue = Clock(), Issuer(life=86400)
    minter = _store(engine, "collector", clock).slot("kis_rest", "secret")

    async def keep():
        return await minter.keep(issue, ahead=AHEAD, renew=lambda *_: True)

    assert asyncio.run(keep())[0] == "tok-1"
    clock.tick(59)
    assert asyncio.run(keep()) is None and issue.count == 1         # the token stands until the gap has passed
    assert asyncio.run(minter.get(issue))[0] == "tok-1"
    clock.tick(1)
    assert asyncio.run(minter.get(issue))[0] == "tok-1"             # get(): any valid token will do
    assert issue.count == 1
    assert asyncio.run(keep())[0] == "tok-2" and issue.count == 2


@pytest.mark.parametrize("late", [False, True], ids=["together", "after-the-issue"])
def test_minters_meeting_0600_together_issue_once(engine, monkeypatch, late):
    """Every store has read yesterday's row before one of them issues. ``late``: the others go on only when the
    issue is done and its 60 s gap is past, so nothing but the rule asked again under the lease stops them."""
    clock, issue = _clock(T - 16 * HOUR), Issuer(life=86400, delay=0.0 if late else 0.05)
    slots = [_store(engine, "collector", clock, wait_sec=3.0).slot("kis_rest", "secret") for _ in range(4)]

    def due(issued, expires, now):
        return token_due(issued, expires, now, AHEAD)

    async def scenario():
        assert (await slots[0].keep(issue, ahead=AHEAD, renew=due))[0] == "tok-1"    # 14:00 the day before
        clock.at = T
        everyone, go_on, waiting = asyncio.Event(), asyncio.Event(), len(slots)

        def held(slot):
            read, first = slot._read, True

            async def read_then_wait():
                nonlocal first, waiting
                got = await read()
                if first:
                    first = False
                    waiting -= 1
                    if not waiting:
                        everyone.set()
                    await everyone.wait()
                    if late and slot is not slots[0]:
                        await go_on.wait()
                return got
            return read_then_wait

        for slot in slots:
            monkeypatch.setattr(slot, "_read", held(slot))
        async with asyncio.timeout(10):
            tasks = [asyncio.create_task(slot.keep(issue, ahead=AHEAD, renew=due)) for slot in slots]
            if late:
                await tasks[0]
                clock.tick(61)
                go_on.set()
            return await asyncio.gather(*tasks)

    got = [g for g in asyncio.run(scenario()) if g is not None]
    assert [g[0] for g in got] == ["tok-2"] and issue.count == 2    # one issue, and there was one
    row = _row(engine, "kis_rest")
    assert token_store.aware(row["issued_at"]) == T and row["lease_until"] is None


# --- days of the ``tokens`` job against KIS ----------------------------------------------------------------

class DailyKis:
    """tokenP as KIS documents it: 24 hours, the same token again within 6 hours of its issue. Only the newest
    token is served. Every answer takes a second, so a token issued by the 06:00:00 tick ends at 06:00:01."""

    def __init__(self, clock, expires_in=86400):
        self.clock, self.expires_in = clock, expires_in
        self.asks: list[datetime] = []           # tokenP requests, answered or not
        self.issues: list[datetime] = []         # new tokens (each notifies the owner)
        self.served: list[str] = []              # the token of each data call
        self.revoked = self.down = self.lose = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path != TOKEN_PATH:
            token = request.headers["authorization"].removeprefix("Bearer ")
            self.served.append(token)
            alive = self.issues and not self.revoked and self.clock.at < self.issues[-1] + DAY
            if not alive or token != f"k{len(self.issues)}":
                return httpx.Response(401, json={"rt_cd": "1", "msg_cd": "EGW00123"})
            return httpx.Response(200, json={"rt_cd": "0", "output": {}})
        self.asks.append(self.clock.at)
        if self.down:
            return httpx.Response(500, json={})
        if not self.issues or self.clock.at - self.issues[-1] >= 6 * HOUR:
            self.issues.append(self.clock.at)
            self.revoked = False
        self.clock.tick(1)
        if self.lose:
            raise httpx.ReadTimeout("answer lost", request=request)
        return httpx.Response(200, json={"access_token": f"k{len(self.issues)}", "expires_in": self.expires_in})


def _rest(engine, clock, kis, role="collector") -> KisRest:
    """KisRest wholly on the fake clock: its monotonic clock and the wall clock it reads the expiry by."""
    return KisRest("key", "secret", "https://kis.test", clock=lambda: clock.at.timestamp(), now=clock,
                   tokens=_store(engine, role, clock),
                   http=httpx.AsyncClient(transport=httpx.MockTransport(kis)))


async def _call(rest) -> None:
    await rest.get("/uapi/x", "TR", {})


async def _tick(rest) -> bool:
    """One pass of the job over this token (api.keep_tokens logs a failure and goes on)."""
    try:
        return await rest.keep_token(AHEAD)
    except (KisError, httpx.HTTPError):
        return False


async def _run(rest, clock, until: datetime) -> None:
    """The job until then: its 5 s ticks around 05:50 and 06:00, a minute apart for the rest of the morning
    (to 11:30) and ten minutes apart after that - where only the expiry could ask for anything."""
    while clock.at < until:
        await _tick(rest)
        local = clock.at.astimezone(KST)
        minute = local.hour * 60 + local.minute
        if 5 * 60 + 49 <= minute < 5 * 60 + 51 or 5 * 60 + 58 <= minute < 6 * 60 + 2:
            step = 5
        elif 5 * 60 + 40 <= minute < 11 * 60 + 30:
            step = 60 - local.second
        else:
            step = 600 - (local.minute % 10) * 60 - local.second
        clock.at = min(clock.at + timedelta(seconds=step), until)


def _at(times: list[datetime]) -> list[str]:
    return [t.astimezone(KST).strftime("%d %H:%M") for t in times]


def test_days_in_a_row_ask_kis_once_a_day_at_0600(engine):
    clock = _clock(kst(20, 6))
    kis = DailyKis(clock)
    rest = _rest(engine, clock, kis)

    async def days():
        for day in range(20, 24):
            await _run(rest, clock, kst(day, 14))
            await _call(rest)
            await _run(rest, clock, kst(day + 1, 5, 50))
            before = len(kis.asks)
            await _run(rest, clock, kst(day + 1, 5, 59, 58))
            await _call(rest)                    # the token's last seconds: still served
            await _run(rest, clock, kst(day + 1, 6))
            assert len(kis.asks) == before       # 05:50-06:00: neither the job nor a call asks for a token

    asyncio.run(days())
    assert _at(kis.asks) == [f"{day} 06:00" for day in range(20, 24)]
    assert kis.issues == kis.asks                # each ask brought a new token
    assert kis.served == ["k1", "k1", "k2", "k2", "k3", "k3", "k4", "k4"]


def test_a_token_that_ends_just_before_0600_is_that_days_issue(engine):
    clock = _clock(kst(20, 6))
    kis = DailyKis(clock, expires_in=86400 - 65)                    # ends at 05:58:56 the next morning
    asyncio.run(_run(_rest(engine, clock, kis), clock, kst(21, 23)))
    assert _at(kis.asks) == ["20 06:00", "21 05:59"] and kis.issues == kis.asks    # not at 06:00 again


def test_a_restart_past_0600_catches_up_on_its_first_tick(engine):
    clock = _clock(kst(20, 6))
    kis = DailyKis(clock)

    async def days():
        await _run(_rest(engine, clock, kis), clock, kst(21, 5))
        clock.at = kst(21, 9, 30)                                   # down over 06:00
        rest = _rest(engine, clock, kis)
        assert await _tick(rest) and not await _tick(rest)
        await _run(rest, clock, kst(23, 5))

    asyncio.run(days())
    assert _at(kis.asks) == ["20 06:00", "21 09:30", "22 06:00"] and kis.issues == kis.asks


def test_a_token_refused_in_the_afternoon_goes_back_to_0600(engine):
    clock = _clock(kst(20, 6))
    kis = DailyKis(clock)
    rest = _rest(engine, clock, kis)

    async def days():
        await _run(rest, clock, kst(20, 14))
        kis.revoked = True
        await _call(rest)                                           # 401, a new token, served
        assert kis.served == ["k1", "k2"]
        await _run(rest, clock, kst(22, 5))

    asyncio.run(days())
    assert _at(kis.asks) == ["20 06:00", "20 14:00", "21 06:00"] and kis.issues == kis.asks


def test_a_token_refused_before_dawn_is_renewed_when_kis_has_a_new_one(engine):
    clock = _clock(kst(20, 6))
    kis = DailyKis(clock)
    rest = _rest(engine, clock, kis)

    async def days():
        await _run(rest, clock, kst(21, 4, 50))
        kis.revoked = True
        await _call(rest)                                           # 04:50: a new token
        await _run(rest, clock, kst(22, 7))

    asyncio.run(days())
    # not at 06:00 (KIS would send the 04:50 token again): 6 h 10 min after it, then 06:00 again
    assert _at(kis.asks) == ["20 06:00", "21 04:50", "21 11:00", "22 06:00"]
    assert kis.issues == kis.asks


def test_a_failed_0600_is_tried_again_only_after_the_backoff(engine):
    clock = _clock(kst(20, 6))
    kis = DailyKis(clock)
    rest = _rest(engine, clock, kis)

    async def days():
        await _run(rest, clock, kst(21, 5, 59))
        kis.down = True
        await _run(rest, clock, kst(21, 6, 0, 10))                  # the 06:00 ask fails, the old token ends
        assert _at(kis.asks) == ["20 06:00", "21 06:00"]
        kis.down = False
        served = len(kis.served)
        for minute in range(1, 10):                                 # ten minutes without a token
            await _run(rest, clock, kst(21, 6, minute))
            with pytest.raises(KisError, match="none available"):
                await _call(rest)
        assert len(kis.asks) == 2 and len(kis.served) == served     # neither the job nor a call asked KIS
        await _run(rest, clock, kst(21, 6, 15))
        await _call(rest)
        assert kis.served[-1] == "k2"
        await _run(rest, clock, kst(22, 7))

    asyncio.run(days())
    assert _at(kis.asks) == ["20 06:00", "21 06:00", "21 06:10", "22 06:00"]


def test_a_lost_answer_gets_the_same_token_and_the_next_day_is_0600(engine):
    clock = _clock(kst(20, 6))
    kis = DailyKis(clock)
    rest = _rest(engine, clock, kis)

    async def days():
        await _run(rest, clock, kst(21, 5, 59))
        kis.lose = True
        await _run(rest, clock, kst(21, 6, 5))                      # KIS issued k2, we never saw it
        kis.lose = False
        await _run(rest, clock, kst(21, 7))
        await _call(rest)
        assert kis.served[-1] == "k2"
        await _run(rest, clock, kst(23, 5))

    asyncio.run(days())
    assert _at(kis.asks) == ["20 06:00", "21 06:00", "21 06:10", "22 06:00"]
    assert _at(kis.issues) == ["20 06:00", "21 06:00", "22 06:00"]


def test_a_reader_takes_the_new_token_on_its_first_401(engine):
    clock = _clock(kst(20, 14))
    kis = DailyKis(clock)
    collector, api = _rest(engine, clock, kis), _rest(engine, clock, kis, role="api")

    async def scenario():
        assert await collector.keep_token(AHEAD)
        await _call(api)
        clock.at = kst(21, 6)                                       # 8 hours left on the token the reader holds
        assert await collector.keep_token(AHEAD)
        await _call(api)

    asyncio.run(scenario())
    assert kis.served == ["k1", "k1", "k2"]                         # one 401, then the new one
    assert _row(engine, "kis_rest")["refresh_for"] is None and len(kis.asks) == 2


@pytest.mark.parametrize(("start", "caught_up"), [
    pytest.param(kst(23, 6, 30), "23 07:12", id="before-kis-has-a-new-token"),
    pytest.param(kst(23, 15), "23 15:00", id="in-the-afternoon"),
])
def test_a_row_from_before_1448_catches_up_once(engine, start, caught_up):
    clock = _clock(kst(23, 1, 2))
    slot = _store(engine, "collector", clock).slot("kis_rest", "secret")
    asyncio.run(slot.keep(Issuer(life=20 * 3600), ahead=AHEAD))     # 01:02, ends at 21:02 (the old 20 hours)
    kis = DailyKis(clock)
    kis.issues.append(clock.at)
    clock.at = start                                                # the deploy
    asyncio.run(_run(_rest(engine, clock, kis), clock, kst(26, 5)))
    assert _at(kis.asks) == [caught_up, "24 06:00", "25 06:00"] and kis.issues[1:] == kis.asks


def test_toss_is_still_renewed_ten_minutes_before_its_end(engine):
    fake, clock = FakeToss(), _clock(T - 30 * MIN)                  # an hour's token, across 06:00
    broker = _toss(fake, engine, "collector", clock=clock)

    async def scenario():
        renewed = [await broker.keep_token(AHEAD)]
        for at in (T, T + 20 * MIN - SEC, T + 20 * MIN):
            clock.at = at
            renewed.append(await broker.keep_token(AHEAD))
        return renewed

    assert asyncio.run(scenario()) == [True, False, False, True] and fake.issued == 2


# --- expires_in ----------------------------------------------------------------------------------------

ABSENT = object()


def _issue(expires_in) -> Issued:
    def answer(_request):
        body = {"access_token": "t"} | ({} if expires_in is ABSENT else {"expires_in": expires_in})
        return httpx.Response(200, text=json.dumps(body))           # NaN and Infinity as Python's json reads them

    return asyncio.run(KisRest("key", "secret", "https://kis.test",
                               http=httpx.AsyncClient(transport=httpx.MockTransport(answer)))._issue())


@pytest.mark.parametrize(("sent", "life"), [(86400, 86400.0), ("86400", 86400.0), (3600, 3600.0), (7776000, 7776000.0)])
def test_a_believable_expires_in_is_kept(sent, life, caplog):
    assert _issue(sent).life_sec == life and not caplog.records


@pytest.mark.parametrize("sent", [ABSENT, None, "abc", True, float("nan"), float("inf"), 0, -5, 7776001, 300, 10**400],
                         ids=["absent", "none", "text", "bool", "nan", "inf", "zero", "negative", "over-90-days",
                              "five-minutes", "huge"])
def test_an_expires_in_that_makes_no_sense_reads_as_24_hours(sent, caplog):
    with caplog.at_level(logging.WARNING):
        assert _issue(sent).life_sec == TOKEN_LIFE_SEC == 86400
    assert [r.message for r in caplog.records] == [
        "kis access token: expires_in missing or out of range, 24 hours assumed"]          # never what was sent


def test_a_tiny_expires_in_does_not_become_an_issue_loop(engine):
    clock = _clock(kst(20, 12))
    kis = DailyKis(clock, expires_in=300)
    rest = _rest(engine, clock, kis)

    async def an_hour():
        for _ in range(120):
            await _tick(rest)
            clock.tick(30)

    asyncio.run(an_hour())
    assert len(kis.asks) == 1
