"""#874 desk.pools: each kind of blocking work on threads of its own."""

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar

from desk import api, pools, prewarm

_SEEN: ContextVar[str] = ContextVar("seen", default="")


def test_run_takes_the_callers_context_to_the_pools_thread():
    def where() -> tuple[str, str]:
        return threading.current_thread().name, _SEEN.get()

    async def go():
        _SEEN.set("caller")
        return [await pools.run(pool, where) for pool in (pools.SOURCE, pools.COMPUTE, pools.PREWARM,
                                                          pools.ADMISSION)]

    got = asyncio.run(go())
    assert [name.split("_")[0] for name, _ in got] == ["desk-source", "desk-compute", "desk-prewarm",
                                                       "desk-admission"]
    assert all(seen == "caller" for _, seen in got)


def test_a_page_does_not_wait_behind_the_sources_reads():
    """#874 원천 읽기가 SOURCE 를 꽉 채워도(그 두 배가 줄 서도) 화면의 to_thread 와 요청 입장 검사는 바로 돈다."""
    release = threading.Event()

    async def go():
        reading = [asyncio.ensure_future(pools.run(pools.SOURCE, release.wait, 5))
                   for _ in range(pools.SOURCE_WORKERS * 2)]
        await asyncio.sleep(0.05)
        start = time.perf_counter()
        await asyncio.to_thread(lambda: None)                        # a page's read
        page = time.perf_counter() - start
        start = time.perf_counter()
        name = await api._admit(lambda: threading.current_thread().name)      # a request's session check
        admitted = time.perf_counter() - start
        release.set()
        await asyncio.gather(*reading)
        return page, admitted, name

    page, admitted, name = asyncio.run(go())
    assert page < 0.5 and admitted < 0.5
    assert name.startswith("desk-admission")


def test_the_prewarm_keeps_its_own_workers():
    assert prewarm.WORKERS == pools.PREWARM_WORKERS == pools.PREWARM._max_workers
    name = asyncio.run(prewarm.off(lambda: threading.current_thread().name))
    assert name.startswith("desk-prewarm")


def test_the_process_reads_yahoo_at_most_so_many_at_once():
    """#874 review: SOURCE 와 기본 풀(시세판 종가)을 합쳐도 야후 읽기는 프로세스 전체에서 YAHOO_AT_ONCE 개까지."""
    lock, now, peak = threading.Lock(), [0], [0]
    release = threading.Event()

    def read():
        with lock:
            now[0] += 1
            peak[0] = max(peak[0], now[0])
        release.wait(5)
        with lock:
            now[0] -= 1

    others = ThreadPoolExecutor(max_workers=10)          # the default executor's part (its size varies by CPU)

    async def go():
        loop = asyncio.get_running_loop()
        reads = [asyncio.ensure_future(pools.run(pools.SOURCE, pools.yahoo, read))
                 for _ in range(pools.SOURCE_WORKERS)]
        reads += [loop.run_in_executor(others, pools.yahoo, read) for _ in range(10)]
        deadline = time.monotonic() + 5
        while pools.YAHOO._value and time.monotonic() < deadline:    # every permit taken
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        held = peak[0]
        release.set()
        await asyncio.gather(*reads)
        return held

    try:
        assert asyncio.run(go()) == pools.YAHOO_AT_ONCE == peak[0]
    finally:
        others.shutdown(wait=False)


def test_a_yahoo_read_inside_another_takes_no_second_permit():
    """desk.prices' daily bars read their hourly fix-up inside the same read: one permit, never two (nested permits
    could all be taken by reads waiting for their second)."""
    def nested():
        with pools.yahoo_slot():
            outer = pools.YAHOO._value
            with pools.yahoo_slot():
                inner = pools.YAHOO._value
            return outer, inner

    outer, inner = asyncio.run(pools.run(pools.SOURCE, nested))
    assert outer == inner == pools.YAHOO_AT_ONCE - 1
    assert pools.YAHOO._value == pools.YAHOO_AT_ONCE


def test_prestart_starts_every_thread_of_the_pool_and_holds_none():
    """#1360 기동 때 풀을 max_workers 만큼 채운다: 그 뒤 제출은 새 스레드를 띄우지 않는다(루프 위 Thread.start 없음)."""
    pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="prestart-test")
    try:
        pool.submit(lambda: None).result()
        for _ in range(10):                    # its idle count ahead of its one idle thread: a submit may start none
            pool._idle_semaphore.release()
        assert len(pool._threads) == 1
        release = threading.Event()
        busy = pool.submit(release.wait, 5)    # a thread busy with real work stays so
        start = time.perf_counter()
        assert pools.prestart(pool) == 4
        assert time.perf_counter() - start < 1.0          # the gate opens once full: no wait on its timeout
        assert pool.submit(lambda: threading.current_thread().name).result(timeout=1).startswith("prestart-test")
        assert len(pool._threads) == 4
        release.set()
        assert busy.result(timeout=1) is True
    finally:
        pool.shutdown(wait=True)


def test_prestart_leaves_a_pool_shut_down_as_it_is():
    pool = ThreadPoolExecutor(max_workers=3)
    pool.shutdown(wait=True)
    assert pools.prestart(pool) == 0


def test_the_screen_pools_are_the_loops_default_executor_and_the_desks():
    """#1360 화면이 스레드를 띄우는 풀: 루프 기본 executor(크기 그대로) · SOURCE · COMPUTE · ADMISSION · 섹터 화면,
    이 프로세스가 미리 읽기를 돌리면 PREWARM 도."""
    default = ThreadPoolExecutor(max_workers=1)
    try:
        assert api._screen_pools(default, False) == [default, pools.SOURCE, pools.COMPUTE, pools.ADMISSION,
                                                     api.day_sectors.SCREEN_WORKER]
        assert api._screen_pools(default, True)[-1] is pools.PREWARM
    finally:
        default.shutdown()


def test_the_loops_default_executor_is_the_one_to_thread_runs_on():
    """asyncio 루프는 이미 만든 기본 executor 를 그대로, 보이는 것이 없는 루프(uvloop)는 같은 크기로 지금 단다."""
    async def made_first():
        await asyncio.to_thread(lambda: None)
        loop = asyncio.get_running_loop()
        return loop._default_executor, api._loop_default_executor(loop)

    made, kept = asyncio.run(made_first())
    assert made is kept

    async def none_yet():
        default = api._loop_default_executor(asyncio.get_running_loop())
        name = await asyncio.to_thread(lambda: threading.current_thread().name)
        return default, name

    default, name = asyncio.run(none_yet())
    assert name.startswith("asyncio_") and default._max_workers == ThreadPoolExecutor()._max_workers


def test_compute_runs_one_job_at_a_time():
    """#1380 계산 풀은 1 스레드: 둘이면 선 burst 에서 두 계산 스레드(와 원천 파싱)가 GIL 을 돌려 써 루프가 50 ms 굶었다."""
    assert pools.COMPUTE_WORKERS == 1 and pools.COMPUTE._max_workers == 1
