"""Running an analysis: the TradingAgents pipeline (or a scripted fake) in a worker
thread, with every new chat event written to the store as it happens."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Any

from . import (
    all_horizons,
    analysis_sources,
    calibration,
    horizons,
    language,
    macro_news,
    outlook,
    playbook,
    risk_regime,
    session_progress,
    setup_filter,
    summary,
    timing,
    trade_map,
    value_swing,
    verdict,
)
from . import underlying as under
from . import view as desk_view
from .broker.base import Broker
from .consensus import CONSENSUS_TIMEOUT_SEC, ConsensusContext, llm_summariser
from .consensus import parse as parse_consensus
from .consensus import render as render_consensus
from .direction import prompt_note as direction_note
from .events import StateDiffer
from .levels import LEVELS, entry_vs_live, fill_levels, triggers_vs_live
from .leverage_analyst import (
    LEVER_TIMEOUT_SEC,
    LeverContext,
    llm_analyst,
    parse_holder_exit,
    parse_pair,
    strip_extras,
)
from .plan import BIAS, HORIZON_LABELS, parse_plan, with_sides
from .prices import CRYPTO_SUFFIXES, PriceSource, is_market_symbol
from .privacy import PolicyChanged
from .profile import desk_portfolio
from .recent import prompt_note as recent_note
from .related import collect as collect_related
from .related import inverse_pair
from .related import prompt_note as related_note
from .run_access import OWNER_VIEW
from .sr import frame_bars, live_note, prompt_note, support_resistance
from .store import Store

log = logging.getLogger(__name__)

ANALYSTS = ("market", "social", "news", "fundamentals")
# #171: the analysts whose reports are data rather than a read of the price (agent, state field) -
# reusable from a recent run of the same ticker; market and sentiment are always fresh.
REUSABLE = {"news": ("news_analyst", "news_report"), "fundamentals": ("fundamentals_analyst", "fundamentals_report")}
_SOURCE_REPORTS = {"social": ("sentiment_analyst", "sentiment_report"), "news": REUSABLE["news"]}

Emit = Callable[[dict], None]
_INHERIT = object()     # RunManager.start: the run keeps the view of whoever starts it (submit's request)


@dataclass
class RunRequest:
    ticker: str
    trade_date: str
    name: str | None = None
    # desk.horizons.HORIZONS key: how long the trade is meant to live. None (older runs) = swing.
    horizon: str | None = None
    analysts: list[str] = field(default_factory=lambda: list(ANALYSTS))
    use_portfolio: bool = False
    output_language: str | None = None
    max_debate_rounds: int | None = None
    max_risk_rounds: int | None = None
    # #171: analyst -> report taken over from a recent run; set by RunManager, never by the API
    reused: dict[str, str] | None = None

    def asset_type(self) -> str:
        return "crypto" if self.ticker.upper().endswith(CRYPTO_SUFFIXES) else "stock"

    def selected_analysts(self) -> list[str]:
        chosen = [a for a in ANALYSTS if a in self.analysts] or list(ANALYSTS)
        # Crypto, indices (^KS11), futures (NQ=F) and FX (KRW=X) have no company statements to read.
        # (desk.prices.is_market_symbol)
        no_statements = self.asset_type() == "crypto" or is_market_symbol(self.ticker)
        return [a for a in chosen if not (no_statements and a == "fundamentals")]

    def graph_analysts(self) -> list[str]:
        """The analysts the graph runs: the selected ones less those whose report is reused."""
        return [a for a in self.selected_analysts() if a not in (self.reused or {})]



@dataclass
class RunResult:
    final_state: dict[str, Any]
    report_path: str | None = None


Runner = Callable[[RunRequest, Emit, Any], RunResult]


# --- the real pipeline ---------------------------------------------------------------

def models_in_use() -> dict | None:
    """#416: the provider, each tier's model and reasoning effort the runs use - names only, from the
    same TRADINGAGENTS_* config the graph reads (no key, no endpoint). None when it cannot be read."""
    try:
        from tradingagents.default_config import build_default_config

        c = build_default_config()
    except Exception as exc:  # noqa: BLE001 - a label on the chat, never a reason to fail the run
        log.info("run models unreadable: %s", exc)
        return None
    effort = c.get("openai_reasoning_effort")
    return {"provider": c.get("quick_think_provider") or c.get("llm_provider"),
            "quick": c.get("quick_think_llm"), "deep": c.get("deep_think_llm"),
            # per tier on the pinned fork (#171), else the shared setting
            "quick_effort": c.get("quick_think_reasoning_effort") or effort,
            "deep_effort": c.get("deep_think_reasoning_effort") or effort}


_GRAPH_SETUP = Lock()


def run_tradingagents(
    request: RunRequest, emit: Emit, portfolio: Any, *, isolate_artifacts: bool = False,
    public_memory: bool = False,
) -> RunResult:
    """One TradingAgents run, the same steps the CLI takes, streamed through StateDiffer.

    Provider, models and keys come from the TRADINGAGENTS_* environment (see .env),
    so switching from the ChatGPT plan to an API key or Ollama is a config change.
    """
    from tradingagents.default_config import build_default_config

    config = build_default_config()
    if request.output_language:
        config["output_language"] = request.output_language
    # #567: TradingAgents says "Write your entire response in <output_language>" - a Korean run gets
    # "Hangul only, never Japanese or Chinese" spelled out inside that name
    config["output_language"] = language.instruction_name(config.get("output_language"))
    if request.max_debate_rounds:
        config["max_debate_rounds"] = request.max_debate_rounds
    if request.max_risk_rounds:
        config["max_risk_discuss_rounds"] = request.max_risk_rounds

    if public_memory:
        # #775 the default memory file holds the owner's account runs' decisions (their positions): a run anyone
        # may read keeps a memory of its own beside it, so those decisions never reach its prompt
        default = Path(config["memory_log_path"])
        config["memory_log_path"] = str(default.with_name(f"{default.stem}.public{default.suffix}"))
    if isolate_artifacts:
        with TemporaryDirectory(prefix="desk-protected-run-") as temp:
            root = Path(temp)
            config.update(memory_log_path=str(root / "trading_memory.md"), data_cache_dir=str(root / "cache"),
                          results_dir=str(root / "results"), checkpoint_enabled=False)
            return _stream_graph(request, emit, portfolio, config, isolated=True)
    return _stream_graph(request, emit, portfolio, config, isolated=False)


def _stream_graph(
    request: RunRequest, emit: Emit, portfolio: Any, config: dict, *, isolated: bool,
) -> RunResult:
    from tradingagents.dataflows.config import get_config, run_config, set_config
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    requested = request.graph_analysts()
    managed = [analyst for analyst in requested if analyst in _SOURCE_REPORTS]
    native = [analyst for analyst in requested if analyst not in managed]
    managed_agents = {_SOURCE_REPORTS[analyst][0] for analyst in managed}
    if managed:
        # The public checkpoint signature includes config as well as native analysts.
        config = {**config, "desk_analysis_source_reports": managed}
    market_fallback = bool(managed and not native)
    if market_fallback:
        # The pinned graph requires at least one native analyst to run its debate pipeline.
        native = ["market"]
    # The pinned graph constructor also sets the library's process-wide fallback.
    # Keep temporary paths out of later unrelated reads as soon as setup is done.
    with _GRAPH_SETUP:
        previous = get_config() if isolated else None
        try:
            graph = TradingAgentsGraph(selected_analysts=native, config=config)
        finally:
            if previous is not None:
                set_config(previous)
    ticker, date, asset_type = request.ticker, request.trade_date, request.asset_type()
    differ = StateDiffer(config.get("output_language"))
    final_state: dict[str, Any] = {}

    with run_config(graph.config):
        init_state = graph.create_run_state(ticker, date, asset_type, portfolio)
        # #171: a reused report is in the state from the start - the researchers read it as if its
        # analyst had just filed it; the chat already shows it (RunManager), so the differ skips it
        for analyst, report in (request.reused or {}).items():
            key = REUSABLE[analyst][1]
            init_state[key] = report
            differ.seed(key, report)
        args = graph.propagator.get_graph_args()
        thread_id = None if isolated else graph.begin_checkpoint(ticker, date, asset_type, portfolio)
        if thread_id is not None:
            args.setdefault("config", {}).setdefault("configurable", {})["thread_id"] = thread_id
        try:
            graph_input = init_state if isolated else graph.checkpoint_input(init_state)
            if graph_input is not None and managed:
                korean = language.korean(config.get("output_language"))
                reports = analysis_sources.prepare_reports(
                    managed, ticker, dt.date.fromisoformat(date), graph.config, korean=korean,
                )
                for analyst, report in reports.items():
                    agent, key = _SOURCE_REPORTS[analyst]
                    if market_fallback and analyst == managed[0]:
                        report += ("\n\n대체 입력과 함께 기본 시장 분석을 실행합니다." if korean
                                   else "\n\nThe market analyst runs alongside the prepared evidence.")
                    graph_input[key] = report
                    differ.seed(key, report)
                    emit({"type": "message", "agent": agent, "content": report, "data": {"source_evidence": True}})
            for messages, chunk in graph.stream_run(graph_input, **args):
                for event in differ.feed(messages, chunk):
                    if event["agent"] in managed_agents:
                        event["data"] = {"source_evidence": True}
                    emit(event)
                if chunk is not None:
                    final_state.update(chunk)
        finally:
            if not isolated:
                graph.end_checkpoint()
        if isolated:
            return RunResult(final_state=final_state)
        graph.record_decision(ticker, date, final_state)
        graph.clear_checkpoint_on_success(ticker, date, asset_type, portfolio)
        report_path = graph.save_reports(final_state, ticker)
    return RunResult(final_state=final_state, report_path=str(report_path))


# --- a scripted run, for building the UI without spending quota ----------------------

# A made-up ATR per horizon so a scripted intraday plan has intraday-sized levels.
_FAKE_ATR = {"scalp": 0.4, "intraday": 0.9, "short_swing": 3.0}


def _fake_lines(main: str, levels: tuple[float, float, float]) -> str:
    """#696: the PM's four horizon lines (desk.plan.split_horizon_lines); the run's own repeats its levels."""
    out = []
    for hid in all_horizons.ORDER:
        h = horizons.HORIZONS[hid]
        if hid == main:
            entry, stop, target = levels
        else:
            atr, entry = _FAKE_ATR.get(hid, 6.0), 182.5
            stop, target = round(entry - h.stop_atr * atr, 2), round(entry + h.target_atr * atr, 2)
        rating = "Hold" if hid == "scalp" and hid != main else "Overweight"
        out.append(f"{HORIZON_LABELS[hid]} Plan: {rating} / Entry: {entry} / Stop: {stop} / Target: {target} / "
                   f"Why: {h.label} 기준 대본 예시")
    return "\n".join(out)


def _fake_decision(request: RunRequest) -> dict:
    h = horizons.get(request.horizon)
    if h.id not in _FAKE_ATR:   # swing: the original script, plus the four horizon lines (#696)
        text = ("**Rating**: Overweight\n\n**Executive Summary**: 182.5 부근 분할 진입, 171 손절, 목표 205.\n"
                f"{_fake_lines(h.id, (182.5, 171, 205))}\n"
                f"{verdict.FAKE_SUMMARY_LINE}\n{playbook.FAKE_LINES}\n\n"
                f"**Investment Thesis**: 수주 모멘텀과 이익 성장, 밸류 부담은 비중으로 관리.\n{verdict.FAKE_THESIS_LINE}\n\n"
                "**Price Target**: 205\n\n**Time Horizon**: 2-4주")
        return {"final_trade_decision": text, "final_rating": "Overweight"}
    atr, entry = _FAKE_ATR[h.id], 182.5
    stop, target = round(entry - h.stop_atr * atr, 2), round(entry + h.target_atr * atr, 2)
    text = (f"**Rating**: Overweight\n\n**Executive Summary**: {entry} 눌림 지정가 진입. "
            f"Entry Price: {entry} / Stop Loss: {stop} / Price Target: {target}\n"
            f"Entry: limit / Invalidation: {stop} 아래 마감 / Exit by: {h.holding} 안에\n"
            f"{_fake_lines(h.id, (entry, stop, target))}\n\n"
            f"{verdict.FAKE_SUMMARY_LINE}\n{playbook.FAKE_LINES}\n\n"
            f"**Investment Thesis**: {h.label} 기준 구조상 지지 위.\n{verdict.FAKE_THESIS_LINE}\n\n"
            f"**Price Target**: {target}\n\n**Time Horizon**: {h.holding}")
    return {"final_trade_decision": text, "final_rating": "Overweight"}


def make_fake_runner(delay: float) -> Runner:
    def run_fake(request: RunRequest, emit: Emit, portfolio: Any) -> RunResult:
        t = request.ticker
        known = portfolio is not None and getattr(portfolio, "book_known", True)
        held = f"\n\n보유 현황 반영: {portfolio.render(t)}" if known else ""
        steps: list[tuple[list, dict | None]] = []
        reports = {
            "market": ("market_report", f"## {t} 기술적 분석\n\n- 20일선 위, 50일선 지지 확인\n- RSI 61, 과열 아님\n- MACD 골든크로스 3일차"),
            "social": ("sentiment_report", f"## {t} 시장 심리\n\nStockTwits 강세 62% / 약세 21%. Reddit 언급량 전주 대비 +35%."),
            "news": ("news_report", f"## {t} 뉴스\n\n- 신규 데이터센터 수주 보도\n- 거시: 금리 동결 기대 유지"),
            "fundamentals": ("fundamentals_report", f"## {t} 재무\n\n| 항목 | 값 |\n|---|---|\n| 매출 성장(YoY) | +18% |\n| 영업이익률 | 31% |\n| PER | 34 |"),
        }
        for analyst in request.graph_analysts():
            key, text = reports[analyst]
            steps.append(([_FakeToolCall(f"{analyst}-tool", _TOOLS[analyst], {"symbol": t})], None))
            steps.append(([], {key: text}))

        bull = f"Bull Analyst: {t} 는 수주 모멘텀과 실적 가시성이 모두 살아 있습니다. 눌림에서 분할 매수가 유리합니다."
        bear = "Bear Analyst: PER 34배는 이미 기대를 반영합니다. 수주 지연 시 하방이 큽니다."
        bull2 = bull + "\nBull Analyst: 밸류에이션 부담은 이익 성장률로 상당 부분 상쇄됩니다."
        steps += [
            ([], {"investment_debate_state": {"bull_history": bull, "bear_history": ""}}),
            ([], {"investment_debate_state": {"bull_history": bull, "bear_history": bear}}),
            ([], {"investment_debate_state": {"bull_history": bull2, "bear_history": bear}}),
            ([], {"investment_plan": "**Recommendation**: Overweight\n\n**Rationale**: 성장 근거가 우세하나 밸류 부담으로 비중 확대에 그친다."}),
            ([], {"trader_investment_plan": (
                "**Action**: Buy\n\n**Reasoning**: 20일선 근처 분할 진입.\n\n"
                "**Entry Price**: 182.5\n\n**Stop Loss**: 171.0\n\n**Position Sizing**: 포트폴리오의 5%"
                + held + "\n\nFINAL TRANSACTION PROPOSAL: **BUY**")}),
            ([], {"risk_debate_state": {"aggressive_history": "Aggressive Analyst: 모멘텀 구간이라 8%까지 늘려도 됩니다.",
                                        "conservative_history": "", "neutral_history": ""}}),
            ([], {"risk_debate_state": {"aggressive_history": "Aggressive Analyst: 모멘텀 구간이라 8%까지 늘려도 됩니다.",
                                        "conservative_history": "Conservative Analyst: 실적 발표 전이므로 3%로 시작해야 합니다.",
                                        "neutral_history": ""}}),
            ([], {"risk_debate_state": {"aggressive_history": "Aggressive Analyst: 모멘텀 구간이라 8%까지 늘려도 됩니다.",
                                        "conservative_history": "Conservative Analyst: 실적 발표 전이므로 3%로 시작해야 합니다.",
                                        "neutral_history": "Neutral Analyst: 5%로 시작해 171 이탈 시 정리하는 안이 균형적입니다."}}),
            ([], _fake_decision(request)),
        ]

        differ = StateDiffer(request.output_language)
        final_state: dict[str, Any] = {}
        for messages, chunk in steps:
            time.sleep(delay)
            for event in differ.feed(messages, chunk):
                emit(event)
            if chunk:
                final_state.update(chunk)
        return RunResult(final_state=final_state)

    run_fake.fake = True          # #416: no model answers a scripted run
    return run_fake


_TOOLS = {"market": "get_stock_data", "social": "get_stocktwits_posts", "news": "get_news",
          "fundamentals": "get_fundamentals"}


class _FakeToolCall:
    def __init__(self, msg_id: str, name: str, args: dict) -> None:
        self.id = msg_id
        self.content = ""
        self.tool_calls = [{"name": name, "args": args}]


# --- orchestration -------------------------------------------------------------------

async def _none() -> None:
    return None


def _background_note(read: Callable[[], str | None] | None, name: str) -> str | None:
    """A note read from a background cache; a failure leaves it out and never fails a run."""
    if read is None:
        return None
    try:
        return read()
    except Exception:
        log.exception("%s note failed", name)
        return None


class Hub:
    """Wakes SSE readers when a run gets a new event. Take ``listen()`` before reading
    the store, so an event written in between still wakes the reader. Loop thread only.

    #688: on PostgreSQL an event written by another process (the analyst) wakes it too -
    ``desk.run_events.follow`` calls ``notify`` for each ``pg_notify`` the store sends. This
    process's own events then wake a reader twice (here and via the channel): one extra read."""

    def __init__(self) -> None:
        self._events: dict[str, asyncio.Event] = {}

    def listen(self, run_id: str) -> asyncio.Event:
        return self._events.setdefault(run_id, asyncio.Event())

    def notify(self, run_id: str) -> None:
        event = self._events.pop(run_id, None)
        if event is not None:
            event.set()

    def wake_all(self) -> None:
        """Every open stream re-reads: notifications may have been missed (run_events reconnected)."""
        waiting, self._events = self._events, {}
        for event in waiting.values():
            event.set()


# The levels are a reference, not a prerequisite: a slow Toss (429 retries) or Yahoo must not
# hold the run — and the queue behind it — at "running" with nothing on screen.
SR_TIMEOUT_SEC = 20.0
# A leverage-analyst level further than this from the product's price is not a product price.
IMPLAUSIBLE = 0.5
# The same for the quote, now fetched before the run as well as after it.
QUOTE_TIMEOUT_SEC = 10.0
# And for the related instruments (desk.related): one Yahoo download plus a few news lists.
RELATED_TIMEOUT_SEC = 30.0
# #437: the outlook's projection (daily levels and bars, mostly cache hits after the run's own)
OUTLOOK_TIMEOUT_SEC = 30.0
# #171: how long the graph waits, per horizon, for the slow notes (related instruments, filings,
# positioning) once the levels are in. Past it the agents start without them; a late related set
# still reaches the plan. A scalp is worth less a minute later than a swing is.
NOTES_WAIT_SEC = {"scalp": 5.0, "intraday": 8.0, "short_swing": 15.0, "swing": 20.0}
NOTES_WAIT_DEFAULT = 20.0


def _korean(ticker: str) -> bool:
    return ticker.upper().endswith((".KS", ".KQ"))


async def _quiet(name: str, coro: Awaitable):
    """A note lookup that never fails the run: an error leaves the note out."""
    try:
        return await coro
    except Exception as exc:  # noqa: BLE001
        log.warning("%s note failed: %s", name, exc)
        return None


# #171 step 7: after the model provider says "too many requests", runs go one at a time this long.
RATE_LIMIT_COOLDOWN_MIN = 30.0
_RATE_LIMIT_WORDS = re.compile(r"\b429\b|rate.?limit|too many requests|usage.?limit", re.IGNORECASE)


def rate_limited(error: BaseException | str | None) -> bool:
    """A provider's rate limit anywhere in ``error``: an exception (its cause and context chain
    too - openai's RateLimitError has status 429, a wrapper may hide it) or an error string."""
    seen: set[int] = set()
    while isinstance(error, BaseException) and id(error) not in seen:
        seen.add(id(error))
        if getattr(error, "status_code", None) == 429 or type(error).__name__ == "RateLimitError":
            return True
        if _has_rate_words(str(error)):
            return True
        error = error.__cause__ or error.__context__
    return isinstance(error, str) and _has_rate_words(error)


def _has_rate_words(text: str) -> bool:
    return bool(_RATE_LIMIT_WORDS.search(text))


class _Gate:
    """At most ``limit`` runs at once; one at a time for ``cooldown`` seconds after ``back_off()``.

    Shrinking never stops a run already going: the next one just waits until fewer than the
    current limit are running."""

    def __init__(self, limit: int, cooldown: float, clock: Callable[[], float] = time.monotonic) -> None:
        self._max = max(1, limit)
        self._cooldown = cooldown
        self._clock = clock
        self._calm_until = 0.0
        self._active = 0
        self._changed = asyncio.Condition()

    def limit(self) -> int:
        return 1 if self._clock() < self._calm_until else self._max

    def back_off(self) -> bool:
        """Start (or extend) the cooldown; True when it was not already on."""
        was_on = self._clock() < self._calm_until
        self._calm_until = self._clock() + self._cooldown
        return not was_on and self._max > 1

    async def __aenter__(self) -> None:
        async with self._changed:
            await self._changed.wait_for(lambda: self._active < self.limit())
            self._active += 1

    async def __aexit__(self, *_exc) -> None:
        async with self._changed:
            self._active -= 1
            self._changed.notify_all()


class RunManager:
    def __init__(self, store: Store, hub: Hub, runner: Runner, broker: Broker, max_concurrent: int,
                 levels=fill_levels, prices: PriceSource | None = None, related=collect_related,
                 lever_analyst=llm_analyst, summariser=llm_summariser, translator=language.llm_translator,
                 macro: Callable[[str], str | None] | None = None,
                 tips: Callable[[str], str | None] | None = None,
                 filings: Callable[[str], Awaitable[str | None]] | None = None,
                 positioning: Callable[[str], Awaitable[str | None]] | None = None,
                 calendar: Callable[[], str | None] | None = None,
                 credit: Callable[[], str | None] | None = None,
                 futures: Callable[[], Awaitable[str | None]] | None = None,
                 oscillator: Callable[[str], Awaitable[str | None]] | None = None,
                 gaps: Callable[[str], Awaitable[str | None]] | None = None,
                 weekly: Callable[[str], Awaitable[str | None]] | None = None,
                 risk: Callable[[str, str | None], dict | None] | None = None,
                 outlook: Callable[[str, str, float | None, dict | None], Awaitable[dict | None]] | None = None,
                 reuse_minutes: float = 0, rate_limit_cooldown_min: float = RATE_LIMIT_COOLDOWN_MIN,
                 direct: bool = True, protect_account_runs: bool = False,
                 calibration_table: calibration.Table | None = None,
                 account_broker: Callable[[], Broker | None] | None = None, *,
                 runner_for: Callable[[str], Runner | None] | None = None,
                 market_owner: Callable[[], int | None] | None = None) -> None:
        # #688 direct (DESK_ROLE=all): a submitted run runs here. Otherwise submit only queues it and the
        # analyst's desk.run_queue claims it (start), calling on_free when one of its runs ends
        self.direct = direct
        # #1336 the account whose view is the owner's right now (desk.api market_owner; None: none, fails closed). A
        # claimed run (start's submitted_view) gets the owner's view only when its submitter is that account.
        self.market_owner = market_owner
        # #775 runner_for(run id) may pick another runner for a stored run (None: the default one)
        self.pick_runner = runner_for
        self.protect_account_runs = protect_account_runs
        self.account_broker = account_broker
        self.calibration_table = calibration_table
        self.on_free: Callable[[], None] | None = None
        self.levels = levels
        # #171: news and fundamentals reports this fresh are taken over from an earlier run (0 = off)
        self.reuse_minutes = reuse_minutes
        # #146: the market-wide selling score (desk.risk_regime.Cache.current: ticker, trade date) that
        # gates the dip-catch ladder and the short - None leaves the playbooks as built
        self.risk = risk
        # #148: recent SEC filings of a US company (desk.filings.note_for) and the economic calendar
        # (desk.events_calendar.prompt_note). Both read "now": same-day runs only. None leaves them out.
        self.filings = filings
        # #154: short volume and option positioning of a US ticker (desk.positioning.note_for), same day
        self.positioning = positioning
        self.calendar = calendar
        # #155: Korean margin debt vs investor deposits (desk.credit.prompt_note) - Korean tickers, same day
        self.credit = credit
        # #160: KOSPI200 futures (desk.futures_flow.prompt_note over the cached KIS view) - Korean
        # tickers, same day; a slow KIS is one of the notes the run does not wait for past its budget
        self.futures = futures
        # #203: RSI / Stochastic extremes and what followed them (desk.oscillator.note_for) on the run's
        # own instrument (a product's underlying) - same day only, the latest bars are today's
        self.oscillator = oscillator
        # #577: the open session gaps and how often gaps like them filled (desk.gap_fill.note_for) - the
        # owner's ticker (a product reads its underlying's gaps, in both prices), same day only
        self.gaps = gaps
        # #202: the weekly map of the index behind a leveraged / sector ticker (desk.weekly_map), same day
        self.weekly = weekly
        # #115: the world news-flow note (desk.macro_news.prompt_note) - None leaves it out
        self.macro = macro
        # #330: rate / dollar regime tips on the run's own ticker (desk.tips.Cache.note, Yahoo in a thread)
        self.tips = tips
        self.summariser = summariser
        # #567: the quick-model translation of a Korean run's decision, leverage call and summary when
        # they came back in Japanese or Chinese - None only marks them (desk.language)
        self.translator = translator
        self._language: dict[str, dict] = {}   # run id -> {"fixed": [...], "mismatch": [...]}
        # #437: the daily projection (desk.projection, #299) for (ticker, trade date, price, levels),
        # frozen with the plan as the run's outlook - None leaves the run without one
        self.outlook = outlook
        self.lever_analyst = lever_analyst
        self.related = related
        self.prices = prices
        self.store = store
        self.hub = hub
        self.runner = runner
        self.broker = broker
        # #171 step 7: every run draws on the same model plan - up to max_concurrent at once, one at a
        # time for a while after a rate limit; the same instrument (a product and its underlying
        # alike) never twice at once, so a re-run waits for, and can reuse, the run before it
        self._slots = _Gate(max_concurrent, rate_limit_cooldown_min * 60)
        self._instrument_locks: dict[str, asyncio.Lock] = {}
        self._tasks: set[asyncio.Task] = set()
        self._run_ids: dict[asyncio.Task, str] = {}
        self._for_instrument = 0      # #688 runs here still waiting for their instrument (no slot held)

    @contextlib.asynccontextmanager
    async def spare_slot(self):
        """Background LLM work (#242) holds one run slot, only if it is free right now: no run
        queued or running and no rate-limit cooldown. Yields False otherwise (skip the work). A run
        submitted meanwhile waits for the slot - one call on the plan at a time - and a rate limit
        hit by the work starts the cooldown like a run's would."""
        gate = self._slots
        async with gate._changed:
            free = not self._tasks and gate._active == 0 and gate._clock() >= gate._calm_until
            if free:
                gate._active += 1
        try:
            yield free
        except Exception as exc:
            if free and rate_limited(exc) and gate.back_off():
                log.warning("background model call hit the rate limit: one run at a time for %.0f min",
                            gate._cooldown / 60)
            raise
        finally:
            if free:
                async with gate._changed:
                    gate._active -= 1
                    gate._changed.notify_all()

    def _note_rate_limit(self, run_id: str, error: BaseException | str | None) -> None:
        if rate_limited(error) and self._slots.back_off():
            log.warning("run %s hit the model provider's rate limit: one run at a time for %.0f min",
                        run_id, self._slots._cooldown / 60)

    # #314: the desk chat draws on the same model plan as the runs - it reads and feeds this cooldown
    def rate_limit_wait(self) -> float:
        """Seconds left of the cooldown after a rate limit (0 when there is none)."""
        return max(0.0, self._slots._calm_until - self._slots._clock())

    def note_rate_limit(self, source: str, error: BaseException | str | None) -> bool:
        """A rate limit seen outside a run (the chat): start the shared cooldown. True when it was one."""
        if not rate_limited(error):
            return False
        self._note_rate_limit(source, error)
        return True

    async def _playbooks(self, request: RunRequest, sr: dict | None, live: dict | None, h: horizons.Horizon,
                         related: dict | None, ticker: str, market: dict | None = None) -> dict | None:
        """desk.playbook from the frame's bars (a cache hit right after the levels), gated by the
        market's selling score ``market`` (#146, ``_risk``) when there is one. None without prices or
        levels; a failure is logged and the run goes on without playbooks."""
        if self.prices is None or not sr:
            return None
        try:
            primary, secondary, _complete, _p, _s = await asyncio.wait_for(
                frame_bars(self.prices, ticker, request.trade_date, h), SR_TIMEOUT_SEC)
            daily = primary if h.primary == "1d" else secondary
            today = None
            if h.primary != "1d" and primary:
                day = primary[-1]["at"][:10]
                first = next(i for i, b in enumerate(primary) if b["at"][:10] == day)
                session = primary[first:]
                # only when the window reaches back past the session's start; else its "open" is
                # just the first bar fetched and a gap would be invented
                today = None if first == 0 else {"at": session[0]["at"], "open": session[0]["open"], "close": session[-1]["close"],
                         "high": max(b["high"] for b in session), "low": min(b["low"] for b in session),
                         "volume": sum(b.get("volume") or 0 for b in session)}
            vix = next((row.get("price") for row in (related or {}).get("instruments") or []
                        if row.get("ticker") == "^VIX"), None)
            macro = macro_news.CACHE.brief(ticker) if self.macro is not None else None
            pb = await asyncio.to_thread(playbook.build, sr, daily, primary, h, live=live, vix=vix,
                                         macro=macro, today=today, market=market)
            pb = risk_regime.apply(pb, market)
            # #167: the oversold swing buy (the swing frame's secondary bars are the weekly ones)
            pb = value_swing.apply(pb, daily, secondary if h.secondary == "1w" else None, h.id, sr, market, vix)
            # #285: the setups kept where the chart showed an edge, scored on it
            pb = setup_filter.apply(pb, daily, secondary if h.secondary == "1w" else None, market, h.id,
                                    elapsed=session_progress.elapsed(ticker, daily))   # #432: today's volume so far
            return playbook.set_exits(pb, ticker, h)          # #239: the trail where the backtest chose it
        except Exception as exc:  # noqa: BLE001 - incl. timeout
            log.warning("playbooks for %s failed: %s", ticker, exc)
            return None

    async def _risk(self, ticker: str, trade_date: str) -> dict | None:
        """#146: the market's selling score on the run's date; a failure leaves the playbooks ungated."""
        if self.risk is None:
            return None
        try:
            return await asyncio.wait_for(asyncio.to_thread(self.risk, ticker, trade_date), RELATED_TIMEOUT_SEC)
        except Exception as exc:  # noqa: BLE001 - incl. timeout
            log.warning("risk regime for %s failed: %s", ticker, exc)
            return None

    async def _product_playbooks(self, request: RunRequest, lever, pb_main: dict | None, sr: dict | None,
                                 frame: horizons.Horizon, related: dict | None, live: dict | None,
                                 final_state: dict, starts: tuple, srs: tuple) -> dict | None:
        """The playbooks on the traded instrument's prices: the main ones for an ordinary run, the
        product's own bars for a leveraged one (the model's lines, in the underlying's prices, are
        converted through the same anchors as its levels, or set aside)."""
        parsed = playbook.parse((final_state or {}).get("final_trade_decision") or "")
        if not lever:
            return playbook.merge(playbook.refresh(pb_main, live), parsed)
        # the product's own frame: its levels may have fallen back to daily bars when the
        # underlying's did not (or the other way round)
        own = horizons.get(None) if sr and sr.get("fallback") else horizons.get(request.horizon)
        pb = await self._playbooks(request, sr, live, own, related, request.ticker,
                                   await self._risk(request.ticker, request.trade_date))
        if not pb:
            return None
        anchor = under.anchors(*starts, *srs)
        leverage = lever[1]
        if leverage < 0:   # an inverse product: the underlying's long is the product's short
            bias = parsed.get("bias")
            flip = {"long": "short", "short": "long"}
            parsed = {**parsed, "long": parsed.get("short"), "short": parsed.get("long"),
                      "bias": {**bias, "side": flip.get(bias["side"], bias["side"]), "source": "converted"}
                      if bias else None}
        convert = (lambda p: under.to_product(p, anchor, leverage)) if anchor else (lambda _p: None)
        return playbook.merge(playbook.refresh(pb, live), parsed, convert=convert)

    def _calendar_note(self) -> str | None:
        return _background_note(self.calendar, "economic calendar")

    def _credit_note(self, ticker: str) -> str | None:
        if not _korean(ticker):
            return None
        return _background_note(self.credit, "KOFIA credit")

    def _macro_note(self, ticker: str) -> str | None:
        if self.macro is None:
            return None
        try:
            return self.macro(ticker)
        except Exception:  # background context; never fails a run
            log.exception("macro note for %s failed", ticker)
            return None

    def submit(self, request: RunRequest, *, authenticated_submitter_id: int | None = None,
               owner_generation: str | None = None, owner_view: bool = False) -> str:
        """``owner_view`` (#1336): the submitting request reads as the owner (desk.view). Run here (direct) the run
        keeps the request's own view; queued, it is stored with the run for the analyst that claims it."""
        # #688 the run and its first event in one transaction: an analyst can claim the run the moment it is
        # committed, and its own events must come after this one. Queued for the analyst: the screen says so.
        queued = {"type": "status", "agent": "system", "content": "queued",
                  **({} if self.direct else {"data": {"waiting_for": "analyst"}})}
        run_id = self.store.create_run(
            request.ticker, request.trade_date, asdict(request), first_event=queued, guarded_writer=True,
            authenticated_submitter_id=authenticated_submitter_id, owner_generation=owner_generation,
            owner_view=owner_view is True,
        )
        self.hub.notify(run_id)
        if self.direct:
            self.start(run_id, request)
        return run_id

    def _require_current_binding(self, run_id: str) -> None:
        current = self.store.account_run_is_current(run_id)
        if current is False or (self.protect_account_runs and current is not True):
            raise RuntimeError("account authorization changed")

    def _account_source(self, run_id: str):
        self._require_current_policy()
        self._require_current_binding(run_id)
        if self.store.protected:
            broker = self.account_broker() if self.account_broker is not None else None
            if broker is None:
                raise RuntimeError("account authorization changed")
            return broker
        return self.broker

    def _require_current_policy(self) -> None:
        if not self.store.policy_is_current():
            raise PolicyChanged("process privacy mode changed")

    def _runner_for(self, run_id: str) -> Runner:
        """#775 asked of the stored run just before it runs, in whichever process claimed it (all or analyst)."""
        chosen = self.pick_runner(run_id) if self.pick_runner is not None else None
        return chosen if chosen is not None else self.runner

    async def _run_portfolio(self, run_id: str):
        broker = self._account_source(run_id)
        book = await broker.portfolio()
        self._account_source(run_id)
        return book

    def start(self, run_id: str, request: RunRequest, *, submitted_view: object = _INHERIT) -> None:
        """Run a queued run here (submit's own, or one desk.run_queue claimed).

        #1336 submit's own run keeps its request's view (the task copies the context). One the run queue claimed
        passes ``submitted_view``, the view stored with it: the run starts as a guest (desk.view - fail closed: no
        shared prices, KIS feed, demand or shared cache) and reads as the owner only when, once it holds its
        slot, the stored view is the owner's and its submitter is the market owner still (``_reads_as_owner``)."""
        if not self.direct and submitted_view is _INHERIT:
            submitted_view = None         # queued for an analyst: never the background's view (fail closed)
        token = desk_view.GUEST.set(True) if submitted_view is not _INHERIT else None
        try:
            with calibration.use_table(self.calibration_table):
                task = asyncio.create_task(self._execute(run_id, request, submitted_view))
        finally:
            if token is not None:
                desk_view.GUEST.reset(token)
        self._tasks.add(task)
        self._run_ids[task] = run_id
        task.add_done_callback(self._ended)

    def _ended(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        self._run_ids.pop(task, None)
        if self.on_free is not None:
            self.on_free()

    def run_ids(self) -> set[str]:
        """The runs this process is running (or about to): #688 a queue taken over spares them."""
        return set(self._run_ids.values())

    def room(self) -> bool:
        """#688 whether the run queue may claim one more: fewer runs here than the gate lets go at once (one
        during a rate-limit cooldown). A run waiting for its instrument holds no slot and is not counted - as
        under ``all``, another ticker runs meanwhile."""
        return len(self._tasks) - self._for_instrument < self._slots.limit()

    @contextlib.asynccontextmanager
    async def _instrument(self, request: RunRequest):
        lock = self._instrument_lock(request)
        self._for_instrument += 1
        try:
            await lock.acquire()
        finally:
            self._for_instrument -= 1
        try:
            yield
        finally:
            lock.release()

    def fail_claimed(self, run_id: str, message: str) -> None:
        """A claimed run that cannot start (its stored options do not make a request)."""
        try:
            self.store.mark_failed(run_id, message)
        except PolicyChanged:
            return
        self._publish(run_id, {"type": "error", "agent": "system", "content": message})
        self._publish(run_id, {"type": "done", "agent": "system", "content": "failed"})

    async def _live_quote(self, request: RunRequest, ticker: str | None = None) -> dict | None:
        """The current quote of ``ticker`` (default: the run's) for a same-day analysis; None for a
        past date or no price."""
        ticker = ticker or request.ticker
        if self.prices is None or request.trade_date != dt.date.today().isoformat():
            return None
        try:
            quote = await asyncio.wait_for(self.prices.quote(ticker), QUOTE_TIMEOUT_SEC)
        except Exception as exc:  # noqa: BLE001 - incl. timeout: levels then start from the last close
            log.warning("no live quote for %s: %s", ticker, exc)
            return None
        return {"price": quote.price, "source": quote.source, "fetched_at": quote.fetched_at}

    async def _pair_price(self, request: RunRequest, ticker: str) -> dict | None:
        """The pair's price for the leverage analyst and the check of its levels: live for a same-day
        analysis, else (or when the quote fails) the last daily close up to the analysis date."""
        live = await self._live_quote(request, ticker)
        if live or self.prices is None:
            return live
        try:
            bars = (await asyncio.wait_for(self.prices.candles(ticker, "1d", 30), QUOTE_TIMEOUT_SEC))["bars"]
        except Exception as exc:  # noqa: BLE001 - incl. timeout: no pair trade then
            log.warning("no close for pair %s: %s", ticker, exc)
            return None
        bars = [b for b in bars if str(b["at"])[:10] <= request.trade_date]
        return {"price": bars[-1]["close"], "source": "close", "fetched_at": bars[-1]["at"]} if bars else None

    async def _support_resistance(self, request: RunRequest, live: dict | None = None,
                                  ticker: str | None = None) -> dict | None:
        """Daily/weekly support and resistance of ``ticker`` (default: the run's) up to the analysis
        date, sided around the live price when there is one; None without prices."""
        ticker = ticker or request.ticker
        if self.prices is None:
            return None
        try:
            return await asyncio.wait_for(
                support_resistance(self.prices, ticker, request.trade_date,
                                   price=live["price"] if live else None, horizon=request.horizon),
                SR_TIMEOUT_SEC)
        except Exception as exc:  # noqa: BLE001 - incl. timeout: the analysis runs without the reference
            log.warning("no support/resistance for %s: %s", ticker, exc)
            return None

    @staticmethod
    def _frame_lines(lines: dict, ticker: str, live: dict | None, sr: dict | None, start: dict | None) -> dict:
        """#696: each horizon line with the instrument its prices are on (a leveraged run's: the underlying the
        agents analysed), its entry window and how its entry sits against the live price (now · limit · stop,
        a level already passed) - what desk.outcome.judge reads, as for the run's own plan."""
        out = {}
        for hid, line in lines.items():
            framed = entry_vs_live({**line, "live_price": live}, None, sr and sr.get("last_close"))
            framed.pop("live_price", None)
            framed["ticker"] = ticker
            framed["valid_until"] = horizons.valid_until(horizons.get(hid), start["fetched_at"] if start else None)
            out[hid] = framed
        return out

    async def _horizons_note(self, request: RunRequest, horizon: horizons.Horizon) -> str | None:
        """#696: the four horizons' deterministic map for the deciding agents (desk.all_horizons.prompt_note)."""
        got = await all_horizons.maps(self.prices, request.ticker, horizon.id, None, same_day=True, risk=self.risk)
        return all_horizons.prompt_note(got)

    async def _related(self, request: RunRequest) -> dict | None:
        """Underlying, peers, drivers and their headlines; None when Yahoo has nothing or is slow."""
        if self.related is None:
            return None
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(self.related, request.ticker, request.trade_date), RELATED_TIMEOUT_SEC)
        except Exception as exc:  # noqa: BLE001 - incl. timeout: the analysis runs without it
            log.warning("no related instruments for %s: %s", request.ticker, exc)
            return None

    async def _underlying_plan(self, sub: dict, request: RunRequest, sr_u: dict | None,
                               live_u: dict | None) -> dict:
        """The underlying side, ATR-filled from its own bars and checked against its own price. Without
        its support/resistance the model's levels still stand; missing ones come from Yahoo bars."""
        # The same horizon as the product, unless its levels fell back to daily bars: then its
        # last close and ATR are daily ones and only the swing multiples fit them.
        kwargs = {"live": live_u, "horizon": None if sr_u and sr_u.get("fallback") else request.horizon}
        if sr_u:
            kwargs["prices"] = lambda *_args: (sr_u["last_close"], sr_u["atr"])
        sub = await asyncio.to_thread(self.levels, sub, sub["ticker"], request.trade_date, **kwargs)
        sub = entry_vs_live(sub, sr_u and sr_u.get("atr"), sr_u and sr_u.get("last_close"))
        if sr_u:
            sub["support_resistance"] = sr_u
        return sub

    async def _leveraged_plan(self, run_id: str, request: RunRequest, lever: tuple, result: RunResult,
                              horizon, starts: tuple, lives: tuple, srs: tuple, related: dict | None) -> dict:
        """The product's plan from the underlying's run: the underlying side as analysed, then the
        leverage analyst's call on the product, its gaps filled by conversion and ATR. A failing
        analyst leaves the underlying's direction (flipped for inverse) and converted levels."""
        base, leverage, proxy = lever
        u_plan = parse_plan(result.final_state)
        u_plan.pop("underlying_levels", None)
        # #171: the underlying side's levels (bars, ATR) need nothing from the analyst - fill them
        # while it thinks (fill_levels and entry_vs_live work on copies)
        u_task = asyncio.ensure_future(self._underlying_plan(
            {**u_plan, "ticker": base, "leverage": leverage, "proxy": proxy}, request, srs[1], lives[1]))
        try:
            plan = await self._product_call(run_id, request, lever, result, horizon, starts, lives, srs,
                                            related, u_plan)
            underlying = await u_task
        finally:
            u_task.cancel()   # a no-op once it is done; else (the call above raised) it is not waited for
        plan["underlying"] = underlying
        plan["analysis_subject"] = base
        if u_plan.get("horizon_lines"):
            plan["horizon_lines"] = u_plan["horizon_lines"]   # #696: on the underlying (runner tags them)
        return plan

    async def _product_call(self, run_id: str, request: RunRequest, lever: tuple, result: RunResult, horizon,
                            starts: tuple, lives: tuple, srs: tuple, related: dict | None,
                            u_plan: dict) -> dict:
        """The leverage analyst's call on the product, checked and filled."""
        base, leverage, proxy = lever
        (start, start_u), (live, live_u), (sr, sr_u) = starts, lives, srs
        daily = sr_u and (sr_u.get("fallback") or horizon.primary == "1d")
        pair = inverse_pair(request.ticker)
        live_pair = await self._pair_price(request, pair[0]) if pair else None
        if not live_pair:   # no price to check its levels against: no pair trade offered
            pair = None
        ctx = LeverContext(
            product=request.ticker, base=base, leverage=leverage, proxy=proxy, horizon=horizon.id,
            holding=horizon.holding_en, u_plan=u_plan,
            u_decision=result.final_state.get("final_trade_decision") or "", live=live, live_u=live_u,
            sr=sr, sr_u=sr_u, beta=(related or {}).get("tracking"),
            language=request.output_language, daily_atr_u=sr_u["atr"] if daily else None,
            intraday=horizon.flat_by_close,
            pair=pair and pair[0], pair_leverage=pair and pair[1], live_pair=live_pair)
        text, error = None, None
        expected = under.flip_rating(u_plan["rating"]) if leverage < 0 else u_plan["rating"]
        if self.lever_analyst is not None:
            # the rail shows who is working while the call runs
            self._publish(run_id, {"type": "status", "agent": "leverage_analyst", "content": "thinking"})
            try:   # the HTTP call has its own timeout; this is the backstop for the thread
                text = await asyncio.wait_for(asyncio.to_thread(self.lever_analyst, ctx), LEVER_TIMEOUT_SEC + 30)
            except Exception as exc:  # noqa: BLE001 - incl. timeout: the run ends on the underlying's call
                log.warning("leverage analyst failed for %s: %s", request.ticker, exc)
                error = f"{type(exc).__name__}: {exc}"
        if text and text.strip() and self._korean_run(request) and language.foreign(text):   # #567
            same = language.plan_text_same(lambda t: parse_plan(
                {"final_trade_decision": strip_extras(t), "trader_investment_plan": strip_extras(t)}))
            text, kind, status = await self._guard(lambda t=text: language.fix_text(t, self.translator, same),
                                                   (text, language.foreign(text), "mismatch"))
            self._language_note(run_id, "leverage", kind, status)
        if text and text.strip():
            self._publish(run_id, {"type": "message", "agent": "leverage_analyst", "content": text.strip(),
                                   "data": None})
            clean = strip_extras(text)   # the pair's and a holder's numbers are not the product's entry
            plan = parse_plan({"final_trade_decision": clean, "trader_investment_plan": clean})
            plan.pop("horizon_lines", None)   # #696: the PM's (the underlying's) lines are the run's, not these
            plan.pop("underlying_levels", None)
            if plan["rating"] == "REVIEW":   # '**Rating**: 매수 (Buy)', '**Buy**' ...
                loose = under.loose_rating(text)
                rating = loose or expected
                plan["rating"], plan["bias"] = rating, BIAS.get(rating, "review")
                if not loose:
                    plan["leverage_analyst_warning"] = "rating not readable; the underlying's call is used"
            # A level far from the product's price is the underlying's number in the wrong slot
            # ('Entry Price: 450' for a $60 product): set aside, conversion fills it.
            ref = (live or {}).get("price") or (sr or {}).get("last_close")
            for key in LEVELS:
                if ref and plan.get(key) is not None and abs(plan[key] - ref) > IMPLAUSIBLE * ref:
                    plan.setdefault("implausible_levels", {})[key] = plan[key]
                    plan[key] = None
        else:
            rating = expected
            plan = {"rating": rating, "bias": BIAS.get(rating, "review"), "trader_action": None,
                    "entry_price": None, "stop_loss": None, "price_target": None, "reward_risk": None,
                    "time_horizon": u_plan.get("time_horizon"), "position_sizing": None,
                    "executive_summary": None, "levels_origin": {},
                    "leverage_analyst_error": error or "no answer"}
        # Gaps in the analyst's levels: converted from the underlying's (anchor = the pre-run pair) —
        # only when the analyst kept the underlying's direction; a Sell SOXL must not get a long setup.
        kept = plan["bias"] == BIAS.get(expected) and plan["bias"] in ("long", "short")
        if kept:
            plan["underlying_levels"] = {k: u_plan[k] for k in LEVELS if u_plan.get(k) is not None}
        # #64's filter needs a checklist and a win probability: the research team scored the
        # underlying, so its checklist carries over (sides swapped for inverse) and, when the
        # analyst kept the direction and gave none, so does its probability.
        if plan.get("checklist") is None and u_plan.get("checklist"):
            plan["checklist"] = under.flip_checklist(u_plan["checklist"]) if leverage < 0 else u_plan["checklist"]
            score = u_plan.get("score") or {}
            plan["score"] = {"long": score.get("short"), "short": score.get("long")} if leverage < 0 else score
        if plan.get("win_probability") is None and (kept or not text):
            plan["win_probability"] = u_plan.get("win_probability")
        plan, _ = under.split(plan, base, leverage, proxy, under.anchors(start, start_u, sr, sr_u))
        plan = await asyncio.to_thread(self.levels, plan, request.ticker, request.trade_date, live=live,
                                       horizon=horizon.id)
        plan = entry_vs_live(plan, sr and sr.get("atr"), sr and sr.get("last_close"))
        # #109: the bet against the product, bought in its pair; a holder's exit in the product's price
        if paired := parse_pair(text or "", ctx, plan.get("bias")):
            plan["pair"] = paired
        if (holder := parse_holder_exit(text or "", ctx)) is not None:
            plan["holder_exit"] = holder
        return plan

    def _korean_run(self, request: RunRequest) -> bool:
        return language.korean(language.target(request.output_language))

    def _language_note(self, run_id: str, where: str, kind: str | None, status: str) -> None:
        """#567: the run's record of text that was not Korean - fixed or left - and one chat line."""
        if status == "ok":
            return
        note = self._language.setdefault(run_id, {"fixed": [], "mismatch": []})
        note[status].append(where)
        what = {"decision": "최종 결정", "leverage": "레버리지 분석", "consensus": "결론 정리"}.get(where, where)
        name = language.NAMES.get(kind or "", "다른 언어")
        content = (f"{what} 글이 {name}로 나와 한국어로 옮겼습니다(등급 · 가격은 그대로)" if status == "fixed" else
                   f"{what} 글이 {name}로 나왔습니다 — 원문 언어가 달라 그대로 둡니다")
        log.warning("run %s language %s: %s (%s)", run_id, status, where, kind)
        self._publish(run_id, {"type": "status", "agent": "system", "content": content,
                               "data": {"code": f"language_{status}", "where": where, "kind": kind}})

    async def _guard(self, fix: Callable[[], Any], fallback: Any) -> Any:
        """A desk.language fix in a thread with a backstop; the fallback (left as it was) on timeout."""
        try:
            # the fix starts no call after BUDGET_SEC; the one in flight has its own timeout
            return await asyncio.wait_for(asyncio.to_thread(fix),
                                          language.BUDGET_SEC + language.TRANSLATE_TIMEOUT_SEC + 30)
        except Exception as exc:  # noqa: BLE001 - incl. timeout: the text stays as the model wrote it
            log.warning("language guard failed: %s", type(exc).__name__)
            return fallback

    async def _decision_language(self, run_id: str, request: RunRequest, result: RunResult) -> RunResult:
        """#567: the decision fields in Korean before the plan is read from them (levels unchanged)."""
        if not self._korean_run(request):
            return result
        state = result.final_state
        foreign = {k: kind for k in language.STATE_FIELDS
                   if isinstance(state.get(k), str) and (kind := language.foreign(state[k]))}
        if not foreign:
            return result
        fixed, report = await self._guard(
            lambda: language.fix_state(state, self.translator),
            (state, {"fixed": [], "mismatch": list(foreign), "kind": next(iter(foreign.values()))}))
        if report["fixed"]:
            self._language_note(run_id, "decision", report["kind"], "fixed")
        if report["mismatch"]:
            self._language_note(run_id, "decision", report["kind"], "mismatch")
        return replace(result, final_state=fixed)

    async def _consensus(self, run_id: str, request: RunRequest, subject: str, final_state: dict,
                         plan: dict, price: float | None = None, book: Any = None) -> dict:
        """#94: the closing summary as ``{"consensus": ...}``; a failure only gives
        ``{"consensus_error": ...}`` — the run still ends with its plan.

        #171: it runs beside the product's playbooks and trade map, so the caller hands it a copy of the
        plan and merges the result."""
        if self.summariser is None:
            return {}
        self._publish(run_id, {"type": "status", "agent": "consensus", "content": "thinking"})
        held = book.position_in(request.ticker) if book is not None else None
        position = {"quantity": held.quantity, "average_price": held.average_price} if held else None
        ctx = ConsensusContext(ticker=request.ticker, subject=subject, final_state=final_state, plan=plan,
                               language=request.output_language, price=price, position=position)
        try:   # the HTTP call has its own timeout; this is the backstop for the thread
            text = await asyncio.wait_for(asyncio.to_thread(self.summariser, ctx), CONSENSUS_TIMEOUT_SEC + 30)
            summary = parse_consensus(text, final_state, subject, plan, price, position)
            if self._korean_run(request):   # #567
                summary, kind, status = await self._guard(
                    lambda: language.fix_summary(summary, self.translator), (summary, "?", "timeout"))
                if status == "timeout":   # the fix ran out of time: say what the text is, or nothing if Korean
                    kind = language.foreign(render_consensus(summary))
                    status = "mismatch" if kind else "ok"
                self._language_note(run_id, "consensus", kind, status)
        except Exception as exc:  # noqa: BLE001 - incl. timeout and unreadable JSON
            log.warning("consensus failed for %s: %s", request.ticker, exc)
            # the rail and chat stop showing the summariser as working
            self._publish(run_id, {"type": "status", "agent": "consensus", "content": "skipped"})
            return {"consensus_error": f"{type(exc).__name__}: {exc}"[:300]}
        self._publish(run_id, {"type": "message", "agent": "consensus", "content": render_consensus(summary),
                               "data": None})
        return {"consensus": summary}

    async def _projection(self, request: RunRequest, price: float | None, sr: dict | None) -> dict | None:
        """#437: the projection for the outlook, or None (no source, too few bars, a failure, too slow)."""
        if self.outlook is None:
            return None
        try:
            return await asyncio.wait_for(self.outlook(request.ticker, request.trade_date, price, sr), OUTLOOK_TIMEOUT_SEC)
        except Exception as exc:  # noqa: BLE001 - incl. timeout: the run ends with its plan
            log.warning("no outlook for %s: %s", request.ticker, type(exc).__name__)
            return None

    def _publish_outlook(self, run_id: str, request: RunRequest, plan: dict, proj: dict | None) -> None:
        """#437: the ``outlook`` event when the projection drew a cone; nothing otherwise."""
        if not proj or not proj.get("cone"):
            return
        try:
            data = outlook.build(proj, plan, dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), request.trade_date)
            self._publish(run_id, {"type": "outlook", "agent": "outlook", "content": outlook.render(data), "data": data})
        except Exception:   # the plan is already done
            log.exception("outlook for %s failed", request.ticker)

    def _publish(self, run_id: str, event: dict) -> None:
        try:
            self.store.append_event(run_id, event)
        except PolicyChanged:
            return
        self.hub.notify(run_id)

    def _reusable(self, request: RunRequest, analysts: list[str]) -> list[dict]:
        """#171: reports to take over - per reusable analyst the newest one filed within
        ``reuse_minutes`` by a finished run of the same ticker, day, horizon and language, that was
        itself written fresh. At least one analyst always runs. A failed lookup reuses nothing."""
        wanted = [a for a in analysts if a in REUSABLE]
        if self.reuse_minutes <= 0 or not wanted or len(wanted) == len(analysts):
            return []
        since = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=self.reuse_minutes)
        try:
            rows = self.store.recent_reports(request.ticker, request.trade_date,
                                             [REUSABLE[a][0] for a in wanted], since)
        except Exception:   # a run without reuse is just slower
            log.exception("report reuse lookup failed for %s", request.ticker)
            return []
        by_agent = {agent: analyst for analyst, (agent, _key) in REUSABLE.items()}
        picked: dict[str, dict] = {}
        for row in rows:                                   # newest first
            options, analyst = row["options"] or {}, by_agent[row["agent"]]
            data = row["data"] or {}
            if (analyst in picked or not (row["content"] or "").strip() or data.get("reused") or data.get("source_evidence")
                    or options.get("horizon") != request.horizon
                    or options.get("output_language") != request.output_language):
                continue
            picked[analyst] = row
        return [{"analyst": analyst, **row} for analyst, row in picked.items()]

    def _instrument_lock(self, request: RunRequest) -> asyncio.Lock:
        """One lock per analysed instrument: SOXL and SOXX both run the graph on SOXX."""
        lever = under.leverage_of(request.ticker)
        key = (lever[0] if lever else request.ticker).upper()
        return self._instrument_locks.setdefault(key, asyncio.Lock())

    def _reads_as_owner(self, run_id: str, submitted_view: object) -> bool:
        """#1336 whether a claimed run reads as the owner: its submitting request did (the stored view) and its
        submitter is the market owner now (an approval lapsed or a binding moved since: a guest). Anything
        else - no stored view (an older run), no submitter, no owner check, a failure - is a guest's."""
        if submitted_view != OWNER_VIEW or self.market_owner is None:
            return False
        try:
            submitter = self.store.submitter_of(run_id)
            owner = self.market_owner()
        except Exception as exc:  # noqa: BLE001 - fails closed: the run reads as a guest
            log.warning("run %s: owner check failed, it runs as a guest: %s", run_id, type(exc).__name__)
            return False
        return type(submitter) is int and type(owner) is int and submitter == owner

    async def _execute(self, run_id: str, request: RunRequest, submitted_view: object = _INHERIT) -> None:
        # the instrument first: a second run of it waits without holding a slot another ticker could use
        async with self._instrument(request), self._slots:
            try:
                self.store.mark_running(run_id)
            except PolicyChanged:
                return
            # #1336 a claimed run started as a guest (start); just before it reads anything, the owner's view only
            # for the owner's own run. Set in this task: what it starts from here on carries it.
            if submitted_view is not _INHERIT and await asyncio.to_thread(self._reads_as_owner, run_id, submitted_view):
                desk_view.GUEST.set(False)
            # A leveraged/inverse product is analysed through its underlying (desk.underlying, #82):
            # TradingAgents reads SOXX, then the leverage analyst turns the call into one on SOXL.
            lever = under.leverage_of(request.ticker)
            base = lever[0] if lever else None
            subject = replace(request, ticker=base) if base else request
            # #416: which models this run used, so runs before and after a model change can be compared
            models = {"fake": True} if getattr(self.runner, "fake", False) else models_in_use()
            self._publish(run_id, {"type": "status", "agent": "system", "content": "running",
                                   "data": {"analysts": subject.selected_analysts(), "models": models}})
            # #171: the reused reports go into the chat now, marked, and into the graph's first state
            reused = self._reusable(request, subject.selected_analysts())
            # Only the reports selected by Store.recent_reports carry established provenance.
            source_visibility = None if request.reused else tuple(row["is_shareable"] for row in reused)
            for row in reused:
                minutes = max(0, int((dt.datetime.now(dt.UTC) - row["ts"]).total_seconds() // 60))
                self._publish(run_id, {"type": "message", "agent": row["agent"], "content": row["content"],
                                       "data": {"reused": {"run_id": row["run_id"], "filed_at": row["ts"].isoformat(),
                                                           "minutes": minutes}}})
            if reused:
                subject = replace(subject, reused={row["analyst"]: row["content"] for row in reused})
            loop = asyncio.get_running_loop()
            watch = timing.Stopwatch()       # #171: where the minutes go

            def emit(event: dict) -> None:   # called from the worker thread
                watch.message(event)
                loop.call_soon_threadsafe(self._publish, run_id, event)

            notes: dict[str, asyncio.Future] = {}
            try:
                # The agents set levels against the price now, not only a close days old.
                book, start, start_u = await asyncio.gather(
                    self._run_portfolio(run_id) if request.use_portfolio else _none(),
                    self._live_quote(request), self._live_quote(request, base) if base else _none())
                same_day = request.trade_date == dt.date.today().isoformat()
                horizon = horizons.get(request.horizon)
                # #171: the slow notes run on their own; the levels are waited for, the notes only up
                # to the horizon's budget (counted from here)
                waited = loop.time()
                notes["related"] = asyncio.ensure_future(self._related(request))
                if self.filings and same_day:
                    notes["filings"] = asyncio.ensure_future(_quiet("filings", self.filings(base or request.ticker)))
                if self.positioning and same_day:
                    notes["positioning"] = asyncio.ensure_future(
                        _quiet("positioning", self.positioning(base or request.ticker)))
                if self.futures and same_day and _korean(base or request.ticker):
                    notes["futures"] = asyncio.ensure_future(_quiet("futures", self.futures()))
                if self.oscillator and same_day:
                    notes["oscillator"] = asyncio.ensure_future(
                        _quiet("oscillator", self.oscillator(base or request.ticker)))
                if self.gaps and same_day:
                    notes["gaps"] = asyncio.ensure_future(_quiet("gaps", self.gaps(request.ticker)))
                if self.weekly and same_day:
                    notes["weekly"] = asyncio.ensure_future(_quiet("weekly", self.weekly(request.ticker)))
                if self.tips and same_day:     # #330: the run's own ticker (a leveraged product is in a tip)
                    notes["tips"] = asyncio.ensure_future(_quiet("tips", asyncio.to_thread(self.tips, request.ticker)))
                if self.prices is not None and same_day and not lever:
                    # #696: the four horizons' levels and playbooks for the PM's four lines - a note like the
                    # others (its budget). A leveraged run's agents read the underlying: no product map there.
                    notes["horizons"] = asyncio.ensure_future(_quiet("horizons", self._horizons_note(request, horizon)))
                # the levels and #146's selling score gate the playbooks: waited for in full
                sr, sr_u, market = await asyncio.gather(
                    self._support_resistance(request, start),
                    self._support_resistance(request, start_u, base) if base else _none(),
                    self._risk(base or request.ticker, request.trade_date))
                budget = NOTES_WAIT_SEC.get(horizon.id, NOTES_WAIT_DEFAULT) - (loop.time() - waited)
                if (pending := [f for f in notes.values() if not f.done()]) and budget > 0:
                    await asyncio.wait(pending, timeout=budget)
                late = sorted(name for name, f in notes.items() if not f.done())
                if late:
                    log.info("run %s %s: starting without %s (horizon %s)", run_id, request.ticker,
                             ", ".join(late), horizon.id)
                (related, filings_note, positioning_note, futures_note, oscillator_note, weekly_note, gaps_note,
                 horizons_note) = (
                    notes[name].result() if name in notes and notes[name].done() else None
                    for name in ("related", "filings", "positioning", "futures", "oscillator", "weekly", "gaps",
                                 "horizons"))
                # The run's own instrument: the underlying for a leveraged product.
                main_live, main_sr = (start_u, sr_u) if lever else (start, sr)
                lever_note = under.prompt_note(request.ticker, *lever) if lever else None
                macro_note = self._macro_note(base or request.ticker)
                tips_note = notes["tips"].result() if "tips" in notes and notes["tips"].done() else None
                macro_note = "\n\n".join(n for n in (macro_note, tips_note) if n) or None
                calendar_note = self._calendar_note() if same_day else None
                credit_note = self._credit_note(base or request.ticker) if same_day else None
                frame = horizons.get(None) if main_sr and main_sr.get("fallback") else horizon
                # #116: both playbooks from the bars the levels came from - the run's own instrument
                # for the agents (the underlying of a leveraged product)
                pb_main = await self._playbooks(request, main_sr, main_live, frame, related, base or request.ticker,
                                                market)
                pb_note = playbook.prompt_note(pb_main)
                if lever and pb_note:   # #239: the trail was chosen for stocks - the product keeps T1 half -> T2
                    pb_note += "\nThe leveraged product itself exits the fixed way: half at T1, the rest at T2."
                note = "\n\n".join(part for part in (live_note(main_live, main_sr and main_sr.get("atr")),
                                                     prompt_note(main_sr), recent_note((main_sr or {}).get("recent")),
                                                     pb_note, direction_note((pb_main or {}).get("direction")),
                                                     lever_note,
                                                     related_note(related), macro_note, calendar_note, credit_note,
                                                     futures_note, weekly_note, filings_note, positioning_note, oscillator_note,
                                                     gaps_note, horizons_note,
                                                     # the score stands for the agents with or without playbooks
                                                     risk_regime.prompt_note(market))
                                   if part) or None
                mandate = horizons.horizon_mandate(horizon, main_sr and main_sr.get("atr"), frame=frame,
                                                   levels_below=bool(main_sr))
                # #64: the symmetric checklist and high-probability filter, swing included
                # #696: the instrument's class in place of a chosen style, and the four horizon lines
                mandate = "\n\n".join(part for part in (
                    mandate, verdict.mandate(horizon), playbook.mandate() if pb_note else None,
                    all_horizons.class_note(all_horizons.instrument_class(request.ticker)),
                    all_horizons.mandate(horizon.id, subject.ticker)) if part)
                self._require_current_policy()
                if request.use_portfolio:
                    self._account_source(run_id)
                portfolio = desk_portfolio(book, note, horizon_mandate=mandate)
                runner = self._runner_for(run_id)
                watch.mark("desk_pre")
                result = await asyncio.to_thread(runner, subject, emit, portfolio)
                watch.mark("graph")
                result = await self._decision_language(run_id, request, result)   # #567
                # a related set too slow for the prompt still serves the plan (beta, VIX, the panel);
                # it has its own timeout. Late filings/positioning only ever fed the prompt.
                if "related" in late:
                    related = await notes["related"]
                for name in late:
                    notes[name].cancel()
                # The model may still leave a level out; fill it from ATR and mark it as computed.
                fresh, fresh_u = await asyncio.gather(
                    self._live_quote(request), self._live_quote(request, base) if base else _none())
                live, live_u = fresh or start, fresh_u or start_u
                if lever:
                    plan = await self._leveraged_plan(run_id, request, lever, result, horizon,
                                                      (start, start_u), (live, live_u), (sr, sr_u), related)
                    watch.mark("leverage")          # the leverage analyst's model call, apart from the desk
                else:
                    plan = parse_plan(result.final_state)
                    plan.pop("underlying_levels", None)   # a model that wrote the line anyway
                    plan = await asyncio.to_thread(self.levels, plan, request.ticker, request.trade_date,
                                                   live=live, horizon=horizon.id)
                    plan = entry_vs_live(plan, sr and sr.get("atr"), sr and sr.get("last_close"))
                # The entry is valid from the price the agents saw, so the minutes spent analysing count.
                plan["horizon"] = horizon.id
                plan["valid_until"] = horizons.valid_until(horizon, start["fetched_at"] if start else None)
                if plan.get("horizon_lines"):
                    plan["horizon_lines"] = self._frame_lines(plan["horizon_lines"], subject.ticker,
                                                              live_u if lever else live, sr_u if lever else sr, start)
                # #151: a trigger beyond the horizon's reach is a watch level (the playbooks' cap)
                plan = triggers_vs_live(plan, sr and sr.get("atr"), playbook.MAX_ZONE_PCT[horizon.id])
                plan = verdict.apply(plan, horizon)   # opinion + filter; rating, bias and levels stay
                if sr:
                    plan["support_resistance"] = sr
                price = (live or {}).get("price") or (sr or {}).get("last_close")
                watch.mark("desk_post")
                # #437: the look ahead is the desk's projection - it runs beside the summary and playbooks
                ahead = asyncio.ensure_future(self._projection(request, price or plan.get("entry_price"), sr))
                # #171: the closing summary reads the levels, rating and zones above, nothing below it -
                # it thinks while the product's playbooks and trade map are built
                closing = asyncio.ensure_future(   # its own copy: the summariser's thread must not see it grow
                    self._consensus(run_id, request, subject.ticker, result.final_state, dict(plan), price, book))
                # #696 every horizon's map, the instrument's class and the horizon the market suits - no model,
                # beside the summary (the model's plan on the run's horizon is its own copy)
                wide = asyncio.ensure_future(all_horizons.build(
                    self.prices, request.ticker, dict(plan), horizon.id, sr,
                    same_day=request.trade_date == dt.date.today().isoformat(),
                    scripted=bool(getattr(self.runner, "fake", False)), risk=self.risk))
                try:
                    # #116: the product's playbooks (its own bars), the model's three lines merged when sane
                    try:
                        plan_pb = await self._product_playbooks(request, lever, pb_main, sr, frame, related, live,
                                                                result.final_state, (start, start_u), (sr, sr_u))
                        if plan_pb:
                            plan["playbooks"] = plan_pb
                            # #166: score · bias · parts (with which ones the backtest validated) · turning
                            plan["direction"] = plan_pb.get("direction")
                    except Exception as exc:  # noqa: BLE001 - the plan stands without its playbooks
                        log.warning("no playbooks for %s: %s", request.ticker, exc)
                    # #221: the one card - verdict · split buy · the single price · stop · targets
                    try:
                        plan["summary"] = summary.build(plan, plan.get("playbooks"))
                    except Exception as exc:  # noqa: BLE001 - the plan stands without its card
                        log.warning("no summary for %s: %s", request.ticker, exc)
                    # #106: entry → targets → guards → stop from the plan, the zones and the volume profile
                    try:
                        plan["trade_map"] = trade_map.build(plan, sr)
                    except Exception as exc:  # noqa: BLE001 - the plan stands without its map
                        log.warning("no trade map for %s: %s", request.ticker, exc)
                    if related:
                        plan["related"] = related
                    try:
                        plan.update(await asyncio.wait_for(asyncio.shield(wide), all_horizons.TIMEOUT_SEC * 2))
                    except Exception as exc:  # noqa: BLE001 - incl. timeout: the run's own horizon stands
                        log.warning("no other horizons for %s: %s", request.ticker, type(exc).__name__)
                        plan.update({"instrument_class": all_horizons.instrument_class(request.ticker),
                                     "horizons": None, "horizon_fit": None,
                                     "horizons_note": f"기간별 계획을 만들지 못했어요({type(exc).__name__})"})
                    watch.mark("horizons")      # #696: what the four horizons cost past the summary's overlap
                    plan.update(await closing)
                finally:
                    closing.cancel()   # a no-op once it is done
                    wide.cancel()
                watch.mark("consensus")         # the summary, with the playbooks and trade map beside it
                plan["timing"] = watch.result()
                if reused:
                    plan["timing"]["reused"] = sorted(row["analyst"] for row in reused)
                if late:
                    plan["timing"]["late_notes"] = late
                log.info("run %s %s timing: %s", run_id, request.ticker, watch.line())
                # the side calls catch their own failures; a rate limit there still slows the queue
                for error in (plan.get("leverage_analyst_error"), plan.get("consensus_error")):
                    self._note_rate_limit(run_id, error)
                if note := self._language.pop(run_id, None):   # #567: what was translated or left foreign
                    plan["language"] = note
                    if note["mismatch"]:
                        plan["language_mismatch"] = note["mismatch"]
                plan = with_sides(plan)     # #311: long / short view of the levels, conflicts, trigger warnings
                # #437 first: a run read as done already carries its outlook
                self._publish_outlook(run_id, request, plan, await ahead)
                if request.use_portfolio:
                    self._account_source(run_id)
                self.store.mark_done(
                    run_id, plan, result.report_path, executed_use_portfolio=request.use_portfolio,
                    source_visibility=source_visibility,
                )
                self._publish(run_id, {"type": "plan", "agent": "portfolio_manager", "data": plan})
                self._publish(run_id, {"type": "done", "agent": "system", "content": "done"})
            except PolicyChanged:
                return
            except Exception as exc:   # surface every failure to the page, not just the log
                log.exception("run %s failed", run_id)
                # a slow run that fails is still worth timing (up to the last finished stage)
                log.info("run %s %s timing (failed): %s", run_id, request.ticker, watch.line())
                message = f"{type(exc).__name__}: {exc}"
                self._note_rate_limit(run_id, exc)
                self.fail_claimed(run_id, message)
            finally:
                self._language.pop(run_id, None)
                for lookup in notes.values():   # a failed run does not wait for its notes
                    lookup.cancel()
