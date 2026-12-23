"""#688 which process runs which background job: ``DESK_ROLE=all|api|collector|analyst``.

The backend is one image run as up to three processes, each with its own event loop and GIL:

- ``api``       - the screens: HTTP, SSE, login, and what they read straight from this process: the KIS live
                  stream and the prewarm that fills this process's memory caches (until those caches are shared,
                  a job that fills them runs where they are read);
- ``collector`` - the feeds and alerts: the broker listing, futures / market flow snapshots, NQ and line alerts,
                  credit, news, calendars, KRX history, 13F, and periodic upkeep;
- ``analyst``   - the model work: LLM runs (the api queues them, desk.run_queue), the morning brief, reports, the day call
                  and plan scoring.

``all`` (the default) runs every job in one process - exactly the desk before #688.

``JOBS`` is the one list of background jobs: its name (``desk.jobs`` / ``GET /api/status``), label, source,
parent (a part read inside its parent's pass) and the role that runs it. A new job is one line here; the
lifespan in ``desk.api`` starts a job only when ``runs(role, name)`` - and its own switch - says so.

The broker tokens are shared already (desk.token_store: only ``all`` | ``collector`` issue, the ``tokens`` job
below). Production stays on ``all`` until the later steps of #688 land, because these still live in one
process's memory:
- caches read both by the screens and by a run's notes: credit, market / futures flow and tips (prewarm) - the
  economic calendar, macro news and earnings calendar are followed from the files their passes save (#996,
  desk.feed_snapshots: the ``snapshots`` jobs), and so are the news digest (the headlines' Korean reads) and the
  sector news (#1004);
- the KIS live quotes (``kis_stream``, api) that ``nq_fast`` (collector) reads for QQQ;
- the run gate's ``spare_slot`` the news digest, the brief and the reports wait on, and its rate-limit cooldown
  the chat (api) reads.

Read back from the database instead where they are not made (#1005): the earnings ``want`` set (the collector's
earnings pass reads every account's favorites itself) and ``calibration.TABLE``'s live record (the analyst's
scoring sets it, the api's ``calibration_live`` job reads the scored runs back for the playbooks). 13F institutional
holdings (``funds``, collector) share ``state.json`` and table/ticker caches through ``funds13f.CACHE_DIR`` on
the shared volume, which the api syncs on startup and reads (#1422). The unofficial US breadth
(``market_breadth_us``, collector) writes its snapshots beside the approved ones on that volume, where the api's
diagnosis reads them (#1034, desk.market_diagnosis_us).

A run's events already cross processes on PostgreSQL (desk.run_events: ``pg_notify`` on write, the ``run_events``
job listens where the streams are served), and runs from the api to the analyst (desk.run_queue).

The ChatGPT sign-in (``chatgpt-auth.json`` on the shared ``tradingagents_home`` volume) is used by the api's chat
and the analyst's runs alike. The library renews it under a file lock beside it and reads it again inside the lock,
so two processes renew once (#766, tests/test_chatgpt_refresh.py) - on one host's local volume, as the same user.
"""

from __future__ import annotations

ROLES = ("all", "api", "collector", "analyst")

API, COLLECTOR, ANALYST = "api", "collector", "analyst"

# (name, label, source, parent, role). A part (parent set) runs inside its parent's pass, so it has its parent's role.
JOBS: tuple[tuple[str, str, str, str | None, str], ...] = (
    ("tokens", "브로커 토큰", "토스 · 한투(KIS)", None, COLLECTOR),
    ("listing", "종목 목록", "토스", None, COLLECTOR),
    ("futures_snapshot", "코스피200 선물 수급 스냅숏", "한투(KIS)", None, COLLECTOR),
    ("futures_close_quote", "코스피200 선물 세션 마감가", "한투(KIS)", None, COLLECTOR),
    ("futures_bars", "코스피200 선물 세션 분봉 저장", "한투(KIS)", None, COLLECTOR),   # #1223 화면과 상관없이 5분마다
    ("demand_wants", "화면이 읽는 시세 목록", "Redis", None, API),          # #689 the api writes what screens read
    ("demand", "화면 시세 수집", "토스 · 한투(KIS)", None, COLLECTOR),     # #689 ... the collector keeps it fresh
    ("nq_watch", "나스닥 선물 이상 징후", "야후", None, COLLECTOR),
    ("nq_weekly", "나스닥 선물 주봉 과매도", "야후", None, COLLECTOR),
    ("nq_fast", "나스닥 선물 1분 판정", "QQQ 실시간 · 바이낸스 추정", None, COLLECTOR),
    ("line_signals", "채널 · 추세선 신호", "야후 · 토스", None, COLLECTOR),
    ("sector_movers", "섹터 급등락 주범", "야후 · 토스", None, COLLECTOR),   # #680
    ("holding_watch", "보유 종목 손절 · 익절", "토스 · 야후", None, COLLECTOR),   # #694
    ("btc_liquidations", "비트코인 강제 청산 수집", "바이낸스 · 바이비트 · OKX 공개 웹소켓", None, COLLECTOR),   # #1268
    ("credit", "빚투 · 예탁금", "금융투자협회(KOFIA)", None, COLLECTOR),
    ("news", "뉴스 흐름", "GDELT · 구글 뉴스", None, COLLECTOR),
    ("macro_news", "거시 · 정책 뉴스", "GDELT · 구글 뉴스", "news", COLLECTOR),
    ("sector_news", "섹터 · 인물 이슈", "GDELT · 구글 뉴스", "news", COLLECTOR),
    ("calendar", "일정", "FOMC · BLS · 나스닥", None, COLLECTOR),
    ("economic_calendar", "경제 일정(FOMC · BLS)", "연준 · BLS", "calendar", COLLECTOR),
    ("earnings", "실적 일정", "나스닥", "calendar", COLLECTOR),
    # #996 what the calendar and news passes save, read where they do not run (desk.feed_snapshots) - a line
    # per role, as a job has one; off in all and the collector, which run those passes themselves. #1004 the news
    # digest and the sector news too
    ("snapshots", "수집 스냅숏 따라 읽기(경제 일정 · 거시 · 섹터 뉴스와 해석 · 실적)", "collector 저장 파일", None, API),
    ("snapshots_analyst", "수집 스냅숏 따라 읽기(경제 일정 · 거시 · 섹터 뉴스와 해석 · 실적)", "collector 저장 파일", None,
     ANALYST),
    ("prewarm", "대시보드 미리 읽기", "야후 · 토스 · 한투", None, API),
    ("briefs", "아침 시황", "ChatGPT · 데스크", None, ANALYST),
    ("day_call", "오늘 방향", "야후", None, ANALYST),
    ("day_calls", "오늘 방향 판정", "야후", "day_call", ANALYST),
    ("day_call_scoring", "오늘 방향 채점", "야후", "day_call", ANALYST),
    ("krx", "KRX 일별 이력", "KRX OPEN API", None, COLLECTOR),
    ("report_scheduler", "리포트 일정 확인", "데스크", None, ANALYST),
    ("reports", "정기 리포트 생성", "ChatGPT · 야후", "report_scheduler", ANALYST),
    ("report_delivery", "리포트 알림 발송", "Web Push", "report_scheduler", ANALYST),
    ("funds", "13F 기관 보유", "SEC EDGAR", None, COLLECTOR),
    # #1034 the api reads its snapshots from the shared volume (desk.market_diagnosis.Diagnosis, the owner only)
    ("market_breadth_us", "미국 지수 신고가 · 신저가 폭(비공식 구성 이력)", "토스 · index-constitution", None, COLLECTOR),
    ("scoring", "분석 채점", "야후", None, ANALYST),
    # #1005 the playbooks' live record read back from the scored runs where the scoring runs elsewhere - off in all
    ("calibration_live", "플레이북 보정 live 기록 따라 읽기", "DB 채점 결과", None, API),
    ("purge", "오래된 분석 정리", "DB", None, COLLECTOR),
    ("kis_stream", "실시간 시세 스트림", "한투(KIS)", None, API),   # #677 + 장전 1시간 예상체결(지수 · NXT): GET /api/market/flow 가 같은 api 에서 읽음
    ("run_events", "분석 이벤트 알림", "PostgreSQL LISTEN", None, API),   # wakes this process's SSE streams
    ("run_queue", "분석 실행 대기열", "DB", None, ANALYST),   # claims what the api queued (desk.run_queue)
)

_ROLE_OF = {name: role for name, _label, _source, _parent, role in JOBS}


def parse(raw: str | None) -> str:
    """``DESK_ROLE`` as one of ``ROLES`` (empty = ``all``). A typo stops the start instead of quietly becoming
    ``all``: a second process running every job would also mint its own broker tokens (#688)."""
    role = (raw or "").strip().lower() or "all"
    if role not in ROLES:
        raise ValueError(f"DESK_ROLE must be one of {', '.join(ROLES)}")
    return role


def runs(role: str, name: str) -> bool:
    """Whether a process of ``role`` runs the job ``name``. An unlisted job is an error, not a silent skip."""
    own = _ROLE_OF.get(name)
    if own is None:     # checked before the role: a job switched off still needs its line (CI catches it)
        raise KeyError(f"background job {name!r} has no line in desk.roles.JOBS")
    return role == "all" or own == role
