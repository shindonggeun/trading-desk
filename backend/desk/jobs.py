"""The background loops' one runner and their status (#623).

Every loop of desk.api's lifespan runs through ``Jobs.run_forever``: a pass is an async ``step`` that
returns how long to wait before the next one. An exception in a pass is logged (``log.exception``) and
the loop carries on after ``retry`` seconds - a pass never ends the loop, and two passes never overlap
(one task, one pass at a time). ``spawn`` starts the task and logs it if it ever ends on its own.

Each job keeps what ``GET /api/status`` shows: runs, the last success, the last error (the exception's
type name, or a short fixed text - never a message that could carry a URL, a key or a response body)
and when the next pass is due. A loop that covers more than one source records each one as a ``part``
(GDELT news and sector news in one pass), so one source failing marks only its own line.

#1307 a pass has a time limit (``LIMITS``, by job name): past it the pass is recorded as failed ("timed out
after Ns", logged) and, for a job whose pass is safe to cancel, cancelled - the loop then waits ``retry`` and
runs again. A job whose pass must not be cut (it holds the ChatGPT slot around a model call in a worker thread,
claims queued runs, or issues a broker token that revokes the last one) is only watched: the pass runs on, the
failure is recorded, and its line shows ``stale`` until it ends. Either way two passes still never overlap - a
cancelled pass is waited for until it has really ended.

State, in order: ``off`` (not started here: a switch, no key, scripted runs), ``stopped`` (the task
ended), ``running`` (a task that keeps its own loop - only whether it is alive is known), ``stale`` (a pass
of it or its parent is still running past its time limit), ``error`` (the last attempt failed), ``starting``
(no pass finished yet), ``stale`` (the next pass is overdue by more than its grace, while no pass of it or
its parent is running), ``fresh``.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

log = logging.getLogger(__name__)

GRACE_MIN_SEC = 120.0          # a pass may run late by this much (or half its interval) before "stale"
MAX_ERROR_LEN = 80

Delay = float | Callable[[], float]


@dataclass(frozen=True)
class Limit:
    """How long one pass of a job may run (#1307). ``cancel=False``: past it the pass is recorded as failed
    and shown ``stale``, but left to finish - cutting it would do more harm than waiting (see ``LIMITS``)."""
    sec: float
    cancel: bool = True


_WATCH = False
# #1307 every run_forever job of desk.roles.JOBS (tests/test_jobs.py holds them to it): a few times a normal
# pass, at least a minute, and well under how long the job may stay silent. Parts run inside their parent's
# pass and share its limit; prewarm, kis_stream and run_events keep loops of their own (state ``running``).
LIMITS: dict[str, Limit] = {
    # the new token revokes the last one: cut between the issue and its save, the desk would stand on neither
    "tokens": Limit(120, _WATCH),
    "listing": Limit(600),
    # a KIS token renewed on a 401 inside a read keeps the ask counted through a cancel (desk.token_store)
    "futures_snapshot": Limit(300),
    "futures_close_quote": Limit(120),
    "futures_bars": Limit(180),
    "demand_wants": Limit(60),
    "demand": Limit(120),
    "nq_watch": Limit(180),
    "nq_weekly": Limit(180),
    "nq_fast": Limit(90),
    "line_signals": Limit(180),
    "sector_movers": Limit(300),
    "holding_watch": Limit(180),
    # the flush reads the counts, writes them and only then takes them off: a cut flush thread runs on, and the
    # next pass's flush would write the same counts again (the sockets are their own tasks, untimed)
    "btc_liquidations": Limit(120, _WATCH),
    "credit": Limit(600),
    # the news digest reads the headlines under the ChatGPT slot in a worker thread: a cancel would free the
    # slot while the model call goes on (a run could start beside it) and let the next pass start a second one
    "news": Limit(1800, _WATCH),
    "calendar": Limit(1800),
    "snapshots": Limit(120),
    "snapshots_analyst": Limit(120),
    "briefs": Limit(1800, _WATCH),      # the ChatGPT slot and the brief's one-at-a-time flag, as the news digest
    "day_call": Limit(900),             # each of its three reads is already bounded at 180 s
    "krx": Limit(900),                  # its read is already bounded at 600 s
    "report_scheduler": Limit(3600, _WATCH),   # the slot and the flag as above, and a push claimed mid-send
    "funds": Limit(1800),
    # #1034 a step's STEP_CALLS reads at two a second (and Toss' 429 waits), then both snapshots in a thread
    "market_breadth_us": Limit(900),
    "scoring": Limit(1800),             # one write per run: a cut sweep only leaves the rest for the next
    "calibration_live": Limit(300),
    "purge": Limit(1800),               # one transaction in a worker thread: it ends on its own either way
    # a claim cut between the database and the run manager would leave a run "running" with no worker
    "run_queue": Limit(120, _WATCH),
}


def _error_text(exc: BaseException | str) -> str:
    """What the status shows of a failure: the exception's type name, or the caller's fixed text."""
    return (exc if isinstance(exc, str) else type(exc).__name__)[:MAX_ERROR_LEN]


@dataclass
class Job:
    name: str
    label: str
    source: str
    parent: str | None = None
    enabled: bool = False
    runs: int = 0
    errors: int = 0
    last_run: datetime | None = None
    last_ok: datetime | None = None
    last_error: str | None = None
    last_error_at: datetime | None = None
    next_due: datetime | None = None
    interval: float | None = None
    running: bool = False
    looped: bool = False          # run through run_forever (else a spawned task with its own loop)
    ended: str | None = None
    note: dict | None = None      # #674 what the last pass judged on (a job's own words, e.g. its source)
    limit: float | None = None    # #1307 how long one pass may run (run_forever's Limit)
    _failed_in_pass: bool = field(default=False, init=False, repr=False)
    _timed_out: bool = field(default=False, init=False, repr=False)     # this pass ran past its limit
    _last_outcome_failed: bool = field(default=False, init=False, repr=False)
    _own_schedule: bool = field(default=False, init=False, repr=False)

    def overran(self, at: datetime) -> bool:
        """A pass still running past its time limit (#1307)."""
        return (self.running and self.limit is not None and self.last_run is not None
                and at > self.last_run + timedelta(seconds=self.limit))

    def ok(self, at: datetime) -> None:
        self.last_ok = at
        self._last_outcome_failed = False

    def fail(self, at: datetime, exc: BaseException | str) -> None:
        self.errors += 1
        self.last_error = _error_text(exc)
        self.last_error_at = at
        self._failed_in_pass = self._last_outcome_failed = True


class _Cut(Exception):
    """A pass cancelled at its time limit (already recorded as failed)."""


class Jobs:
    min_delay = 1.0            # tests lower it

    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.clock = clock
        self._jobs: dict[str, Job] = {}
        self._bad_wait: set[str] = set()       # jobs whose pass returned no usable wait (warned once)

    # --- registry
    def add(self, name: str, label: str, source: str, parent: str | None = None) -> Job:
        job = self._jobs.get(name)
        if job is None:
            job = self._jobs[name] = Job(name, label, source, parent)
        return job

    def get(self, name: str) -> Job:
        return self._jobs[name]

    def mark_error(self, name: str, what: BaseException | str) -> None:
        """A pass (or a part) that did not raise but did not do its work: its line shows ``error``."""
        self.get(name).fail(self.clock(), what)

    def set_part_schedule(self, name: str, due: datetime | None) -> None:
        """Give a part its own deadline, including no deadline, instead of its parent's next pass."""
        job = self.get(name)
        job._own_schedule = True
        job.next_due = due
        job.interval = max(0.0, (due - self.clock()).total_seconds()) if due is not None else None

    @contextmanager
    def part(self, name: str, failed: str) -> Iterator[None]:
        """One source inside a pass: its own success or error; an exception is logged (``failed``) and
        does not reach the pass, so the pass's other sources still run."""
        job = self.get(name)
        job.enabled = True
        job.runs += 1
        job.last_run = self.clock()
        job._failed_in_pass = False
        try:
            yield
        except Exception as exc:
            log.exception(failed)
            job.fail(self.clock(), exc)
        except asyncio.CancelledError:
            job.fail(self.clock(), "cancelled")    # #1307 cut at its pass's limit: the source that hung shows
            raise
        else:
            if not job._failed_in_pass:
                job.ok(self.clock())

    # --- running
    async def run_forever(self, name: str, step: Callable[[], Awaitable[float]], retry: Delay,
                          failed: str | None = None, limit: Limit | None = None) -> None:
        """Run ``step`` again and again: wait what it returns, or ``retry`` after an exception (logged).
        A pass past its ``limit`` (default ``LIMITS[name]``, none for a name not there) is recorded as failed
        and, if it may be, cancelled (#1307). Cancellation ends it (the app is shutting down)."""
        job = self.get(name)
        job.enabled = job.looped = True
        limit = limit if limit is not None else LIMITS.get(name)
        job.limit = limit.sec if limit is not None else None
        while True:
            at = self.clock()
            job.runs += 1
            job.last_run = at
            job.running = True
            job._failed_in_pass = job._timed_out = False
            try:
                delay = await self._pass(job, step, limit)
            except asyncio.CancelledError:
                raise
            except _Cut:
                delay = retry() if callable(retry) else retry
            except Exception as exc:
                log.exception(failed or f"{name} failed")
                if not job._timed_out:     # a pass past its limit is already one failure ("timed out")
                    job.fail(self.clock(), exc)
                delay = retry() if callable(retry) else retry
            else:
                if not job._failed_in_pass:
                    job.ok(self.clock())
            finally:
                job.running = False
            delay = self._wait(name, delay, retry)
            job.interval = delay
            job.next_due = self.clock() + timedelta(seconds=delay)
            for child in self._jobs.values():          # parts inherit the loop's schedule unless it sets theirs
                if child.parent == name and not child._own_schedule:
                    child.interval, child.next_due = delay, job.next_due
            await asyncio.sleep(delay)

    async def _pass(self, job: Job, step: Callable[[], Awaitable[float]], limit: Limit | None) -> object:
        """One pass, in a task of its own so its time limit can be told apart from a timeout of its own.
        Past the limit: recorded as failed, then cancelled (``_Cut``) or, ``cancel=False``, waited for. A
        cancelled pass is waited for until it has ended either way, so two passes never overlap; one that
        ignores the cancel keeps its line ``stale`` (``Job.overran``)."""
        if limit is None:
            return await step()
        task = asyncio.ensure_future(step())
        try:
            done, _ = await asyncio.wait({task}, timeout=limit.sec)
            if done:
                return task.result()
            job.fail(self.clock(), f"timed out after {limit.sec:.0f}s")
            job._timed_out = True
            if limit.cancel:
                log.error("%s: a pass ran past its %.0fs limit - cancelled, the next one runs after the retry wait",
                          job.name, limit.sec)
                task.cancel()
            else:
                log.error("%s: a pass ran past its %.0fs limit - left to finish (not safe to cancel)",
                          job.name, limit.sec)
            await asyncio.wait({task})
        except asyncio.CancelledError:
            task.cancel()                  # shutting down: the pass goes with the loop, once it has ended
            await asyncio.wait({task})
            if not task.cancelled() and task.exception() is not None:
                log.warning("%s: a pass ended at shutdown: %s", job.name, type(task.exception()).__name__)
            raise
        if task.cancelled():
            raise _Cut
        return task.result()               # a pass left to finish: its own wait (or its exception, as any)

    def _wait(self, name: str, delay: object, retry: Delay) -> float:
        """What a pass returned as its wait. #628: None or a value that is no finite number would end the
        loop - it waits ``retry`` instead, with one WARNING per job."""
        try:
            value = float(delay)  # type: ignore[arg-type]
            if not math.isfinite(value):
                raise ValueError(value)
        except (TypeError, ValueError):
            value = float(retry() if callable(retry) else retry)
            if name not in self._bad_wait:
                self._bad_wait.add(name)
                log.warning("%s: a pass returned no wait (%s) - waiting %.0fs instead", name, type(delay).__name__, value)
        return max(self.min_delay, value)

    def spawn(self, name: str, coro: Awaitable[None]) -> asyncio.Task:
        """Start a job's task; if it ever ends other than by cancellation, say so in the log and status."""
        job = self.get(name)
        job.enabled = True
        task = asyncio.ensure_future(coro)

        def ended(t: asyncio.Task) -> None:
            if t.cancelled():
                job.ended = "cancelled"
                return
            exc = t.exception()
            job.ended = "error" if exc else "finished"
            if exc:
                job.fail(self.clock(), exc)
                log.error("background job %s ended: %s", name, type(exc).__name__, exc_info=exc)
            else:
                log.warning("background job %s ended on its own", name)

        task.add_done_callback(ended)
        return task

    # --- status
    def state(self, job: Job, at: datetime) -> str:
        if not job.enabled:
            return "off"
        if job.ended and job.ended != "cancelled":
            return "stopped"
        if not job.looped and job.parent is None:
            return "running"
        parent = self._jobs.get(job.parent) if job.parent else None
        if job.overran(at) or (parent is not None and parent.overran(at)):
            return "stale"                 # #1307 a pass stuck past its limit (or a cancel it ignores)
        if job._last_outcome_failed:
            return "error"
        if job.last_ok is None:
            return "starting"
        if job.next_due is not None and not job.running and not (parent and parent.running):
            grace = max(GRACE_MIN_SEC, (job.interval or 0) / 2)
            if at > job.next_due + timedelta(seconds=grace):
                return "stale"
        return "fresh"

    def status(self) -> list[dict]:
        at = self.clock()
        iso = lambda d: d.astimezone(UTC).isoformat(timespec="seconds") if d else None
        return [{"name": j.name, "label": j.label, "source": j.source, "parent": j.parent, "state": self.state(j, at),
                 "runs": j.runs, "errors": j.errors, "last_run": iso(j.last_run), "last_ok": iso(j.last_ok),
                 "last_error": j.last_error, "last_error_at": iso(j.last_error_at), "next_due": iso(j.next_due),
                 "interval_sec": round(j.interval) if j.interval else None, "note": j.note}
                for j in self._jobs.values()]
