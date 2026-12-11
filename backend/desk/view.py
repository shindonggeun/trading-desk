"""#1230 which view of the desk's shared market state the work in hand runs with.

The desk shares what it reads between screens: the KIS feed's trades (a ticker some screen subscribed), the
quote and candle caches in memory and Redis, the collector's demand marks and the quotes the market stream
publishes. Which tickers those hold tells what someone reads - the owner's holdings among them - so only the
owner's requests and the desk's own background work (the prewarm, the collector, the KIS loop) use them:
``GUEST`` False. Every other request - and a request whose owner check did not say yes - is a guest: a price
source of its own (desk.prices.ViewPrices), no KIS trade, no demand mark, no shared tier (docs/security.md §3).

- A request starts as a guest (``Requests``, an ASGI middleware: fail closed). desk.api's session check turns
  it into the owner's view (``as_owner``) only when its owner check says so.
- Outside a request (the default) the view is the owner's: background work is the desk's own.
- A task or a worker thread a request starts carries its view (contextvars: asyncio tasks, ``to_thread``
  and a streaming response's frames run in a copy of the request's context); it never reaches another request.
- A request's state lives in contextvars only, never in ``threading.local`` or a cache keyed by thread: a worker
  thread serves request after request, of every account (#1381: anyio's workers live as long as the process).

A leaf module: it imports nothing from the desk, so any module can read the view without an import cycle.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

GUEST: ContextVar[bool] = ContextVar("desk_view_guest", default=False)
GUEST_KEY = "guest"     # the first item of a guest's cache key (``scoped``)


def guest() -> bool:
    """The work in hand runs for a request that is not the owner's."""
    return GUEST.get()


def scoped(key: tuple) -> tuple:
    """A cache key as the view in hand keeps it: a guest's apart from the owner's, the owner's as it was."""
    return (GUEST_KEY, *key) if GUEST.get() else key


@contextmanager
def as_owner() -> Iterator[None]:
    """Inside: the owner's view (desk.api's session check, once the owner check said yes)."""
    token = GUEST.set(False)
    try:
        yield
    finally:
        GUEST.reset(token)


class Requests:
    """ASGI middleware: every request starts as a guest. Each request runs in its own task, so the view ends
    with it; the lifespan (and the background work it starts) keeps the default, the owner's."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "lifespan":
            GUEST.set(True)
        await self.app(scope, receive, send)
