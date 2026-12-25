import type { NqWeeklyOversoldSettings, NqWeeklyOversoldView } from "./nqWeeklyOversold";
import { activityHeaders, BACKGROUND_HEADER } from "./activity";
import { noteAccount } from "./guestView";
import type { MarketOutlookResponse } from "./marketOutlook";
import type { DiagnosisIndex, DiagnosisRange, MarketDiagnosisResponse } from "./marketDiagnosis";
import type { WatchboardGroup, WatchboardResponse } from "./marketWatchboard";
import type { KrFlowBoardResponse, KrFlowMarket } from "./krFlowBoard";
import type { ExtremeFearResponse, ExtremeFearSymbol } from "./extremeFear";
import type { LoadUsOptions, UsOptionsResponse } from "./usOptionsTypes";
import type { FundingRateResponse, LoadFundingRate } from "./fundingRateTypes";
import type { StockSocialResponse } from "./stockSocial";
import type { DayCallSectorsResponse } from "./components/DayCallSectors";
import type { ChartRead, GapReport, LinesReport, LineTf, SrLevel, Trendline } from "./types";
import type { RunRead, StockFutures, StockInvestors, StockInvestorsIntraday } from "./types";
import { reviewPath } from "./chartFills";
import { followSse, type StreamState } from "./sseFollow";
import type { DayCallHistory, DayCallMarket, DayCallStats, DayCallToday, MorningBrief, MorningBriefEmpty, MorningBriefList } from "./types";
import type { EarningsPreview, FuturesCandles, FuturesInterval, FuturesQuote, FuturesSession, PaperEquity, PaperSettings, PaperSettingsPatch, PaperSummary, PaperTrades, RunExplain, TipsView } from "./types";
import type { BacktestReport, BacktestSummary, WeeklyHistoryRow, WeeklyMap, WeeklyMapError, CreditView, DeskConfig, EconCalendar, Favorite, Positioning, Sector, DeskEvent, BoardItem, Estimate, EstimatedCandles, FlowInterval, FuturesFlow, FlowMarket, Instrument, LivePlaybooks, MacroBrief, MarketFlow, PlanStats, Portfolio, RegimeSnapshot, RunPage, SupportResistance, BottomZone, ReportDetail, ReportList, Halving, FundBrief, FundChanges, FundDetail, FearIndex, FuturesDaily, FuturesIntraday, IntradayBucket, IntradayFlow, MarketMonth, SectorNewsView, LongShortItem, Projection, StockProfile } from "./types";

// Auth is an HttpOnly session cookie (docs/security.md): scripts never see it, the
// browser sends it with every same-origin fetch and with EventSource.

export class Unauthorized extends Error {
  constructor() {
    super("로그인이 필요합니다. 다시 로그인해 주세요.");
  }
}

const HANGUL = /[가-힣]/;

/** #1215 서버 원문(detail)이 영어면 상태 코드별 한국어 문구로 보인다. 한국어로 온 원문은 그대로. */
export function apiErrorText(status: number, detail: string): string {
  if (HANGUL.test(detail)) return detail;
  if (status === 400) return "요청을 처리할 수 없습니다. 입력을 확인해 주세요.";
  if (status === 401) return "로그인이 필요합니다. 다시 로그인해 주세요.";
  if (status === 403) return "이 작업을 할 수 있는 권한이 없습니다.";
  if (status === 404) return "찾는 항목이 없습니다. 지워졌거나 주소가 바뀌었을 수 있습니다.";
  if (status === 409) return "지금 상태에서는 처리할 수 없습니다. 이미 진행 중이거나 다른 곳에서 바뀌었습니다.";
  if (status === 413) return "보낸 내용이 너무 큽니다.";
  if (status === 422) return "입력 값이 올바르지 않습니다. 확인해 주세요.";
  if (status === 429) return "요청이 너무 많습니다. 잠시 뒤 다시 시도해 주세요.";
  if (status === 503) return "지금은 이 기능을 쓸 수 없습니다. 서버 상태나 설정을 확인해 주세요.";
  if (status === 502 || status === 504) return "서버에 잠시 연결할 수 없습니다. 잠시 뒤 다시 시도해 주세요.";
  if (status >= 500) return "서버에서 오류가 났습니다. 잠시 뒤 다시 시도해 주세요.";
  return `요청이 실패했습니다(${status}).`;
}

export class ApiError extends Error {
  /** 서버가 보낸 원문 — 화면 문구(message)는 한국어로 바꾼 것이라 분기는 이 값으로 한다. */
  readonly detail: string;
  constructor(detail: string, readonly status: number, readonly retryAfter?: number) {
    super(apiErrorText(status, detail));
    this.detail = detail;
  }
}

// App registers this to drop back to the login screen when a session ends mid-use.
let onUnauthorized: () => void = () => {};
export function setUnauthorizedHandler(handler: () => void) {
  onUnauthorized = handler;
}

/**
 * #537 같은 GET 은 한 번만 — 대시보드 구역 여럿이 같은 경로(설정 · 달력 · 시세판 …)를 동시에 부르면 요청 하나를 나눠 쓴다.
 * 천천히 바뀌는 경로는 짧게 기억해, 다른 화면에 갔다 돌아오면 다시 받지 않고 바로 보인다. 기억 시간은 그 구역의
 * 갱신 간격보다 짧게 잡아 주기 갱신이 늘 새 값을 받는다. 쓰기(POST · PUT · DELETE …)가 한 번이라도 있으면 전부 잊는다.
 */
const CACHE_TTL: [RegExp, number][] = [
  [/^\/api\/config$/, 300_000],
  [/^\/api\/market\/credit\b/, 300_000],       // 하루 한 번 올라온다(구역 갱신 30분)
  [/^\/api\/calendar\b/, 60_000],
  [/^\/api\/regime$/, 60_000],
  [/^\/api\/stats\/plans\b/, 60_000],
  [/^\/api\/market\/weekly\b/, 60_000],
  [/^\/api\/bottom-zone\b/, 60_000],
  [/^\/api\/batch\/bottom-zone\b/, 60_000],   // #705 대시보드 바닥권 칸(지수 + 즐겨찾기 한 번에)
  [/^\/api\/sector-news\b/, 60_000],            // 구역 갱신 10분
  [/^\/api\/macro\/brief$/, 30_000],
  // 모의 투자 요약은 설정 저장 뒤 서버가 다시 계산하는 동안 3초마다 다시 읽는다 — 기억하지 않는다
  [/^\/api\/market\/fear$/, 30_000],            // 구역 갱신 1분
  // #705 즐겨찾기 저장소와 바닥권 칸이 첫 화면에서 0.1초 차이로 따로 읽던 것 — 짧게(탭에 돌아왔을 때 다른 탭 · 기기의
  // 변경을 맞추는 읽기는 기억 밖), 추가 · 삭제 · 순서(쓰기)는 기억을 지운다
  [/^\/api\/favorites$/, 3_000],
];
const cached = new Map<string, { at: number; data: unknown }>();
const inflight = new Map<string, Promise<unknown>>();
/** 지울 때마다 늘린다 — 지우기 전에 떠난 GET 의 응답은 기억하지도, 뒤에 온 호출과 나누지도 않는다 */
let generation = 0;
/**
 * #1342 경로에 들어오며 미리 보낸 GET — 화면 훅의 같은 경로 첫 호출이 한 번만 이어받는다(응답이 끝난 뒤여도).
 * inflight 묶기는 응답이 끝나면 사라져 늦게 부른 훅이 새로 받게 되므로 따로 둔다. 오래 묵히지 않는다(PRIMED_TTL).
 */
const primed = new Map<string, { at: number; gen: number; p: Promise<unknown>; own: boolean }>();
const PRIMED_TTL = 15_000;
let priming = false;

/** 넘긴 api GET 들을 미리 받기로 보낸다(응답은 버리지 않고 첫 호출에 넘긴다). 실패는 그 첫 호출이 받는다 — 여기서는 삼킨다 */
export function primeGets(calls: readonly (false | (() => Promise<unknown>))[]) {
  priming = true;
  try {
    for (const run of calls) if (run) run().catch(() => {});
  } finally {
    priming = false;
  }
}

function ttlFor(path: string): number {
  return CACHE_TTL.find(([re]) => re.test(path))?.[1] ?? 0;
}

/** 기억한 응답을 모두 잊는다(로그아웃 · 계정 바뀜 · 쓰기 뒤) */
export function clearApiCache() {
  generation++;
  cached.clear();
  inflight.clear();
  primed.clear();
}

// 응답 객체를 화면 여럿이 나눠 쓰면 한쪽이 고친 값이 다른 쪽에 비친다 — 나눠 줄 때는 복사본
const copy = <T,>(v: T): T => (v == null || typeof v !== "object" ? v : structuredClone(v));

// #1235 index.html 이 미리 띄운 세션 확인 — 모듈을 읽을 때 한 번 꺼내 전역에서 지운다(값은 Promise 일 때만 믿는다).
// mark 는 그때의 세션 변경 표시 — 쓰기 전에 다시 읽어 다르면 버린다
/** 다른 탭에 로그인 · 로그아웃을 알리는 localStorage 키(App.tsx). index.html 의 미리 확인 스크립트도 같은 문자열을 쓴다 */
export const SESSION_CHANGE_KEY = "desk-session-change";
function sessionMark(): string | null {
  try { return localStorage.getItem(SESSION_CHANGE_KEY); } catch { return null; }
}
let earlyMe: { res: Promise<Response>; mark: string | null } | undefined = (() => {
  if (typeof window === "undefined") return undefined;
  const w = window as unknown as { __deskMe?: { res?: unknown; mark?: unknown } };
  const v = w.__deskMe;
  delete w.__deskMe;
  if (!v || !(v.res instanceof Promise) || !(typeof v.mark === "string" || v.mark === null)) return undefined;
  return { res: v.res as Promise<Response>, mark: v.mark };
})();

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const method = (init?.method ?? "GET").toUpperCase();
  if (method !== "GET" || init?.body != null) {
    clearApiCache();
    return request<T>(path, init);
  }
  const share = !init?.signal;
  const pre = share && !priming ? primed.get(path) : undefined;
  if (pre) {
    primed.delete(path);
    // 미리 받기가 직접 보낸 요청이면 그 응답을 쓰는 곳은 여기 하나라 복사하지 않는다
    if (pre.gen === generation && Date.now() - pre.at < PRIMED_TTL) return pre.own ? (pre.p as Promise<T>) : pre.p.then((v) => copy(v as T));
  }
  const ttl = ttlFor(path);
  const hit = ttl ? cached.get(path) : undefined;
  if (hit && Date.now() - hit.at < ttl) return copy(hit.data as T);
  // 나눠 쓰는 요청은 경로로만 묶는다 — 한 호출자의 signal 로 끊으면 나머지도 실패하니 GET 에 signal 을 넘기면 묶지 않는다
  const running = share ? inflight.get(path) : undefined;
  if (running) {
    if (priming) primed.set(path, { at: Date.now(), gen: generation, p: running, own: false });
    return running.then((v) => copy(v as T));
  }
  const gen = generation;
  const p = request<T>(path, init)
    .then((data) => {
      // 저장본은 따로 — 첫 호출자가 받은 객체를 고쳐도 기억한 값은 그대로
      if (ttl && gen === generation) cached.set(path, { at: Date.now(), data: copy(data) });
      return data;
    })
    .finally(() => {
      if (inflight.get(path) === p) inflight.delete(path);
    });
  if (share) inflight.set(path, p);
  if (share && priming) {
    primed.set(path, { at: Date.now(), gen, p, own: true });
    p.catch(() => {});   // 이어받는 호출이 없어도 처리되지 않은 거부로 남지 않게
  }
  return p;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    credentials: "same-origin",
    // #762 사람이 2분 넘게 손대지 않은 동안의 요청은 활동이 아니라고 알린다(activity.ts)
    headers: { "Content-Type": "application/json", ...activityHeaders(), ...init?.headers },
  });
  // 이 화면을 떠난 요청의 늦은 응답은 현재 로그인 상태에 영향을 주면 안 된다.
  init?.signal?.throwIfAborted();
  return settle<T>(path, res);
}

/** 응답 하나를 읽는다 — 401 은 로그아웃 처리, 실패는 ApiError. index.html 이 미리 받은 세션 확인(#1235)도 여기를 지난다 */
async function settle<T>(path: string, res: Response): Promise<T> {
  if (res.status === 401 && path !== "/api/auth/login") {
    clearApiCache();
    onUnauthorized();
    throw new Unauthorized();
  }
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    const detail = Array.isArray(body.detail)
      ? body.detail.map((d: any) => d.msg).join(", ")
      : body.detail ?? res.statusText;
    throw new ApiError(detail, res.status, body.retry_after);
  }
  if (res.status === 204) return undefined as T;
  return res.json();
}

export interface NewRun {
  ticker: string;
  name?: string;
  profile?: string;
  horizon?: string;
  trade_date?: string;
  analysts: string[];
  use_portfolio: boolean;
  output_language?: string;
  max_debate_rounds?: number;
}

/** 1단계 응답. OTP 를 켠 계정이면 세션 대신 challenge 가 온다(docs/security.md §6). */
export type LoginStep = { otp_required: true; challenge: string } | undefined;

export interface Me {
  username: string;
  otp_enabled: boolean;
  recovery_codes_left: number | null;
  /** 서버에 DESK_OTP_KEY 가 있는지 — 없으면 OTP 를 켤 수 없다. */
  otp_available: boolean;
}

/** 봉 주기(backend desk/prices.py INTERVALS). 대소문자 구분: 1m = 1분, 1M = 월봉. */
export type CandleInterval = "1m" | "5m" | "15m" | "30m" | "60m" | "120m" | "240m" | "1d" | "1w" | "1M" | "1y";
export type LineAlertInterval = "10m" | "30m" | "120m";

/** GET /api/candles — 봉은 오래된 것부터, at 은 봉 시작 시각(UTC ISO). */
export interface Candles {
  ticker: string;
  interval: string;
  source: string;
  fetched_at: string;
  /** rsi 는 indicators 에 rsi14 를 요청했을 때만(역사가 짧으면 앞쪽 null). stoch · bb 도 같다(#203). */
  bars: {
    at: string; open: number; high: number; low: number; close: number; volume: number; rsi?: number | null;
    stoch_k?: number | null; stoch_d?: number | null;
    bb20?: { mid: number; upper: number; lower: number } | null;
    bb50?: { mid: number; upper: number; lower: number } | null;
  }[];
  indicators?: string[];
  /** 야후 분봉 보관 한도(일). 분봉이 아니면 null. */
  history_limit_days?: number | null;
  /** 요청한 개수보다 적게 왔다. 안내는 history_limit_days 가 있을 때만 — 년봉은 늘 적게 온다. */
  truncated?: boolean;
  /** #559 일봉만: 마지막 봉의 장이 얼마나 지났는지(0~1). 끝난 봉 · 하루 장이 없는 시장은 null */
  session_elapsed?: number | null;
  /** #653 이 봉 원천이 얼마나 늦는지(초) — 야후 국장 · CME 선물은 10~20분. 보이기만 한다 */
  delay_sec?: number | null;
}

/** #1404 GET /api/batch/candles?fields=close — 봉마다 at · close 만(작은 차트는 종가 선만 그린다). 일괄 경로가 없는 서버에서
 *  하나씩 받은 전체 봉(Candles)도 이 모양에 맞는다 */
export type CloseCandles = Omit<Candles, "bars"> & { bars: Pick<Candles["bars"][number], "at" | "close">[] };

/** #1405 GET /api/batch/levels?view=board — 시장 보드 한 줄(지지 · 저항 · 추세선)이 읽는 필드만. 일괄 경로가 없는 서버에서
 *  하나씩 받은 전체 지지 · 저항(SupportResistance)도 이 모양에 맞는다 */
export type BoardLevels = Pick<SupportResistance, "reference_price" | "as_of"> & {
  levels: Pick<SrLevel, "price" | "basis">[];
  trendlines?: Pick<Trendline, "kind" | "state" | "price_now" | "slope_pct_per_bar">[];
};

/** #653 GET /api/candles/live — 마지막 봉을 지금 값으로 이어 붙인 것. bar.at 은 봉 시작(UTC ISO).
 *  state: updated(마지막 봉이 움직임) · appended(새 봉) · price_only(봉은 그대로, 값만 — 체결 · 추정이 없거나 추정이 실제 봉 칸에 듦) */
export interface CandleLive {
  ticker: string;
  interval: string;
  bar: (Candles["bars"][number] & { estimated?: boolean }) | null;
  state: "updated" | "appended" | "price_only";
  price: number | null;
  /** kis · toss · yahoo · nxt · krx-overtime · binance-estimate */
  source: string;
  estimated: boolean;
  live?: boolean;
  session: "regular" | "pre" | "post" | "overnight" | "closed" | string;
  price_at: string | null;
  delay_sec: number | null;
  series_source?: string | null;
  fetched_at: string;
}

export type Alignment = "with_plan" | "against_plan" | "plan_flat" | "no_plan";

export interface ReviewRow {
  order_id: string;
  symbol: string;
  ticker: string;
  name: string | null;
  side: "BUY" | "SELL" | string;
  quantity: number;
  price: number;
  fee: number;
  currency: string;
  filled_at: string;
  plan: {
    run_id: string;
    trade_date: string;
    rating: string | null;
    bias: string | null;
    entry_price: number | null;
    stop_loss: number | null;
    price_target: number | null;
  } | null;
  alignment: Alignment;
  entry_gap_pct: number | null;
  outcome: { result: "target" | "stop" | "both" | "open"; on: string | null } | null;
  realized: {
    matched_quantity: number;
    unmatched_quantity: number;
    realized_pnl: number | null;
    realized_rate: number | null;
  } | null;
}

export interface ReviewResponse {
  supported: boolean;
  source: string;
  from?: string;
  to?: string;
  fills: ReviewRow[];
  summary: {
    fills: number;
    with_plan: number;
    against_plan: number;
    plan_flat: number;
    no_plan: number;
    outcomes: Record<"target" | "stop" | "both" | "open", number>;
    realized_pnl: Record<string, number>;
  } | null;
  errors: string[];
}

export type ChartMemoResponse = {
  ticker: string;
  memo: { text: string; created_at: string; updated_at: string; source: "user" } | null;
};

export const api = {
  /** #315 채팅처럼 이 파일 밖에서 같은 인증 · 오류 처리로 부를 때 */
  raw: <T>(path: string, init?: RequestInit) => call<T>(path, init),
  login: (username: string, password: string) =>
    call<LoginStep>("/api/auth/login", { method: "POST", body: JSON.stringify({ username, password }) }),
  /** 2단계: 6자리 코드 또는 복구 코드. 맞으면 세션 쿠키가 생긴다. */
  loginCode: (challenge: string, code: string) =>
    call<void>("/api/auth/login", { method: "POST", body: JSON.stringify({ challenge, code }) }),
  logout: () => call<void>("/api/auth/logout", { method: "POST" }),
  me: () => call<Me>("/api/auth/me", { cache: "no-store" }),
  /**
   * #1235 App 의 세션 확인 전용. index.html 이 JS 다운로드와 함께 미리 띄운 /api/auth/me 응답이 있으면 그것을 한 번만 쓰고
   * (401 · 오류 처리는 settle 로 같다), 이미 썼거나 없거나 그 사이 세션이 바뀌었으면 me() 와 같다.
   * 로그인 직후 등 다른 곳은 늘 me() 로 새로 묻는다
   */
  sessionMe: (): Promise<Me> => {
    const early = earlyMe;
    earlyMe = undefined;
    if (early && early.mark === sessionMark()) return early.res.then((res) => settle<Me>("/api/auth/me", res));
    return call<Me>("/api/auth/me", { cache: "no-store" });
  },
  otpSetup: (password: string) =>
    call<{ secret: string; uri: string }>("/api/auth/otp/setup", { method: "POST", body: JSON.stringify({ password }) }),
  otpEnable: (code: string) =>
    call<{ recovery_codes: string[] }>("/api/auth/otp/enable", { method: "POST", body: JSON.stringify({ code }) }),
  otpDisable: (password: string, code: string) =>
    call<void>("/api/auth/otp/disable", { method: "POST", body: JSON.stringify({ password, code }) }),
  config: () => call<DeskConfig>("/api/config"),
  runs: (page = 1, size = 50) => request<RunPage>(`/api/runs?page=${page}&size=${size}`, { cache: "no-store" }),
  deleteRun: (id: string) => call<void>(`/api/runs/${encodeURIComponent(id)}`, { method: "DELETE" }),
  run: (id: string, signal?: AbortSignal) => request<RunRead>(`/api/runs/${encodeURIComponent(id)}`, { signal, cache: "no-store" }),
  // #528 모의 투자(#527) — 실제 주문 없음. 설정을 바꾸면 다음 읽기에서 settings_version 이 따라온다
  paperSettings: () => call<PaperSettings>("/api/paper/settings"),
  savePaperSettings: (patch: PaperSettingsPatch) =>
    call<PaperSettings>("/api/paper/settings", { method: "PUT", body: JSON.stringify(patch) }),
  paperSummary: () => call<PaperSummary>("/api/paper/summary"),
  paperEquity: () => call<PaperEquity>("/api/paper/equity"),
  paperTrades: (q: { status?: string; direction?: string; ticker?: string; limit?: number } = {}) => {
    const p = new URLSearchParams();
    for (const [k, v] of Object.entries(q)) if (v !== undefined && v !== "") p.set(k, String(v));
    const qs = p.toString();
    return call<PaperTrades>(`/api/paper/trades${qs ? `?${qs}` : ""}`);
  },
  // #494 초보자 해설(#493) — 처음 한 번은 모델이 쓰는 동안 수십 초
  runExplain: (id: string, refresh = false, signal?: AbortSignal) =>
    request<RunExplain>(`/api/runs/${encodeURIComponent(id)}/explain${refresh ? "?refresh=1" : ""}`, { signal, cache: "no-store" }),
  createRun: (body: NewRun) => call<RunRead>("/api/runs", { method: "POST", body: JSON.stringify(body) }),
  // 계좌 응답은 진행 중인 GET과 공유하지 않고 현재 세션으로 다시 확인한다.
  portfolio: () => request<Portfolio>("/api/portfolio", { cache: "no-store" }),
  regime: () => call<RegimeSnapshot>("/api/regime"),
  /** #115 거시 · 정책 뉴스 흐름 — 서버가 30분마다 새로 모은다. */
  macroBrief: () => call<MacroBrief>("/api/macro/brief"),
  marketOutlook: () => call<MarketOutlookResponse>("/api/macro/market-outlook?market=us"),
  /** #293 실적 프리뷰 — 종목당 서버 캐시. */
  earningsPreview: (ticker: string) => call<EarningsPreview>(`/api/earnings/preview?ticker=${encodeURIComponent(ticker)}`),
  /** 계획 채점 통계(#64 desk/outcome.py) — 서버가 보관 기간까지로 자른다. */
  planStats: (days = 90) => call<PlanStats>(`/api/stats/plans?days=${days}`),
  /** #185 저장소에 커밋한 바스켓 백테스트 스냅샷 — 보기별 요약과 한 보기의 리포트 */
  backtestReports: () => call<BacktestSummary[]>("/api/backtest/reports"),
  backtestReport: (horizon: string) => call<BacktestReport>(`/api/backtest/reports/${encodeURIComponent(horizon)}`),
  extremeFear: (symbol: ExtremeFearSymbol, signal?: AbortSignal) =>
    call<ExtremeFearResponse>(`/api/research/extreme-fear?symbol=${encodeURIComponent(symbol)}`, { signal }),
  /** #202 주간 시장 지도 — 주요 지수별(한 지수 실패는 그 지수만 error), symbol 로 하나만 */
  weeklyMaps: (symbol?: string) =>
    call<{ maps: (WeeklyMap | WeeklyMapError)[]; generated_at?: string }>(
      `/api/market/weekly${symbol ? `?symbol=${encodeURIComponent(symbol)}` : ""}`),
  weeklyHistory: (symbol: string, weeks = 4) =>
    call<{ symbol: string; weeks: WeeklyHistoryRow[] }>(`/api/market/weekly/${encodeURIComponent(symbol)}/history?weeks=${weeks}`),
  /** #160: 코스피200 근월물 선물 현황(한국투자증권) */
  marketFutures: () => call<FuturesFlow>("/api/market/futures"),
  /** #463 공포지수 4종(VIX · CNN 공포탐욕 · VKOSPI · 암호화폐 공포탐욕), #462. */
  marketFear: () => call<FearIndex>("/api/market/fear"),
  /** #1269 비트코인 강제 청산 합계(#1268) — 계약 초안이라 모양은 liquidations.ts 가 느슨하게 읽는다 */
  cryptoLiquidations: (window: string, symbol = "BTC") =>
    call<unknown>(`/api/crypto/liquidations?${new URLSearchParams({ symbol, window })}`),
  /** #254 선물 수급 기록: 날마다 마감 스냅샷 · 그날 장중 스냅샷 */
  marketFuturesDaily: (days = 20) => call<FuturesDaily>(`/api/market/futures/daily?days=${days}`),
  marketFuturesIntraday: (date?: string) =>
    call<FuturesIntraday>(`/api/market/futures/intraday${date ? `?date=${encodeURIComponent(date)}` : ""}`),
  marketWatchboard: (group: WatchboardGroup, signal?: AbortSignal) =>
    call<WatchboardResponse>(`/api/market/watchboard?group=${encodeURIComponent(group)}&days=30`, { signal }),
  marketDiagnosis: (index: DiagnosisIndex, range: DiagnosisRange, signal?: AbortSignal) =>
    call<MarketDiagnosisResponse>(`/api/market/diagnosis?${new URLSearchParams({ index, range })}`, { signal }),
  krFlowBoard: (market: KrFlowMarket, signal?: AbortSignal) =>
    call<KrFlowBoardResponse>(`/api/market/flow-board/kr?market=${encodeURIComponent(market)}&days=22`, { signal, cache: "no-store" }),
  /** 코스피 · 코스닥 투자자별 매매대금(#76). 장중 60초 · 장 밖 10분 서버 캐시. */
  marketFlow: (market: FlowMarket, interval: FlowInterval, count = 20) =>
    call<MarketFlow>(`/api/market/flow?market=${market}&interval=${interval}&count=${count}`),
  /** #360 오늘 장중 현물 · 선물 수급 분 단위 봉과 외국인 전향 지점(#359). */
  marketFlowIntraday: (bucket: IntradayBucket, date?: string) =>
    call<IntradayFlow>(`/api/market/flow/intraday?bucket=${bucket}${date ? `&date=${encodeURIComponent(date)}` : ""}`),
  /** #444 코스피200 선물 근월물 주간 · 야간 시세(#443) — session 을 빼면 지금 열린 세션, 닫혔으면 마지막 세션 */
  futuresQuote: (session?: FuturesSession) =>
    call<FuturesQuote>(`/api/market/futures/quote${session ? `?session=${session}` : ""}`),
  /** #444 그 세션의 분봉(오래된 것부터) */
  futuresCandles: (session?: FuturesSession, interval: FuturesInterval = "1m") =>
    call<FuturesCandles>(`/api/market/futures/candles?interval=${interval}${session ? `&session=${session}` : ""}`),
  /** 매매 복기(백엔드 desk/review.py): 최근 days 일 체결을 그때의 분석 계획과 묶는다. 읽기 전용. ticker 를 주면 그 종목만(#1260 차트) */
  review: (days: number, ticker?: string) => request<ReviewResponse>(reviewPath(days, ticker), { cache: "no-store" }),
  quote: (ticker: string) =>
    call<{ ticker: string; price: number; currency: string | null; source: string; fetched_at: string }>(
      `/api/quote?ticker=${encodeURIComponent(ticker)}`,
    ),
  estimate: (ticker: string) => call<Estimate>(`/api/estimate?ticker=${encodeURIComponent(ticker)}`),
  /** #1270 종목별 개인 · 외국인 · 기관 일별 순매수(최신 먼저) */
  stockInvestors: (ticker: string, days = 20) =>
    call<StockInvestors>(`/api/stock/investors?ticker=${encodeURIComponent(ticker)}&days=${days}`),
  /** #1270 오늘(장 전 · 휴장이면 직전 거래일) 시간대별 외국인 · 기관 순매수 추정 */
  stockInvestorsIntraday: (ticker: string) =>
    call<StockInvestorsIntraday>(`/api/stock/investors/intraday?ticker=${encodeURIComponent(ticker)}`),
  /** #1454 종목별 주식선물 미결제약정 · 거래량 · 베이시스의 일별 이력(#1452, 최신 먼저) — KRX 마감 자료, 장중 값이 아니다 */
  stockFutures: (ticker: string, days = 60) =>
    call<StockFutures>(`/api/stock/futures?ticker=${encodeURIComponent(ticker)}&days=${days}`),
  /** #123 시세판: 여러 종목(최대 30)의 실시간 · 추정가 */
  board: (tickers: string[]) =>
    call<{ items: BoardItem[] }>(`/api/estimates?tickers=${encodeURIComponent(tickers.join(","))}`),
  /** #271 바이낸스 선물 롱/숏 비율(최대 30종목, 계약 없으면 contract: null) */
  longShort: (tickers: string[]) =>
    call<{ items: LongShortItem[] }>(`/api/longshort?tickers=${encodeURIComponent(tickers.join(","))}`),
  /** #156 섹터 탭(계정별). 처음 읽으면 기본 섹터가 생긴다 — 쓰기 전에 먼저 읽는다. */
  sectors: () => call<Sector[]>("/api/sectors"),
  createSector: (name: string, tickers: { ticker: string; name?: string | null }[] = []) =>
    call<Sector>("/api/sectors", { method: "POST", body: JSON.stringify({ name, tickers }) }),
  updateSector: (id: number, patch: { name?: string; tickers?: { ticker: string; name?: string | null }[] }) =>
    call<Sector>(`/api/sectors/${id}`, { method: "PUT", body: JSON.stringify(patch) }),
  reorderSectors: (ids: number[]) => call<Sector[]>("/api/sectors/order", { method: "PUT", body: JSON.stringify({ ids }) }),
  deleteSector: (id: number) => call<void>(`/api/sectors/${id}`, { method: "DELETE" }),
  /** #154 공매도 · 옵션 포지션 — 미국 종목만(나머지 supported: false) */
  positioning: (ticker: string) => call<Positioning>(`/api/positioning?ticker=${encodeURIComponent(ticker)}`),
  usOptions: ((ticker, expiration, signal) => {
    const query = new URLSearchParams({ ticker });
    if (expiration) query.set("expiration", expiration);
    return call<UsOptionsResponse>(`/api/positioning/options?${query}`, { signal });
  }) satisfies LoadUsOptions,
  fundingRate: ((symbol, days, signal) => {
    const query = new URLSearchParams({ symbol, days: String(days) });
    return call<FundingRateResponse>(`/api/positioning/funding?${query}`, { signal });
  }) satisfies LoadFundingRate,
  /** #240 장기 바닥권(인생 타점) */
  bottomZone: (ticker: string) => call<BottomZone>(`/api/bottom-zone?ticker=${encodeURIComponent(ticker)}`),
  positioningBatch: (tickers: string[]) =>
    call<{ items: Positioning[] }>(`/api/positioning/batch?tickers=${encodeURIComponent(tickers.join(","))}`),
  /** #155 빚투 · 예탁금(금융투자협회) */
  credit: (days = 90) => call<CreditView>(`/api/market/credit?days=${days}`),
  /** #134 즐겨찾기(계정별 · 순서대로). 추가 · 교체도 전체 목록을 돌려준다. */
  favorites: (signal?: AbortSignal) => signal ? request<Favorite[]>("/api/favorites", { signal, cache: "no-store" })
    : call<Favorite[]>("/api/favorites"),
  addFavorite: (ticker: string, name?: string) =>
    call<Favorite[]>("/api/favorites", { method: "POST", body: JSON.stringify({ ticker, name }) }),
  replaceFavorites: (items: { ticker: string; name?: string | null }[]) =>
    call<Favorite[]>("/api/favorites", { method: "PUT", body: JSON.stringify({ items }) }),
  removeFavorite: (ticker: string) => call<void>(`/api/favorites/${encodeURIComponent(ticker)}`, { method: "DELETE" }),
  /** #123 추정 봉 — 계약이 없으면 supported: false */
  estimateCandles: (ticker: string, interval: string) =>
    call<EstimatedCandles | { ticker: string; supported: false }>(
      `/api/estimate/candles?ticker=${encodeURIComponent(ticker)}&interval=${interval}`),
  /** indicators: true = RSI 만(예전 호출), 또는 ["rsi", "stoch", "bb"] 처럼 고른 지표(#206) */
  candles: (ticker: string, interval: CandleInterval | LineAlertInterval, count: number,
    indicators: boolean | string[] = false, lineAlert = false) => {
    const wanted = indicators === true ? ["rsi14"] : indicators === false ? [] : indicators;
    return call<Candles>(
      `/api/candles?ticker=${encodeURIComponent(ticker)}&interval=${encodeURIComponent(interval)}&count=${count}` +
        (wanted.length ? `&indicators=${encodeURIComponent(wanted.join(","))}` : "") + (lineAlert ? "&line_alert=true" : ""),
    );
  },
  /** #631 · #632 차트만 읽기 — 시간봉(5분 ~ 일)별 흐름 · 가까운 선 · 쉬운 문장(규칙 기반, 가장 짧은 봉이 끝날 때까지 캐시) */
  chartRead: (ticker: string) => call<ChartRead>(`/api/chart-read?ticker=${encodeURIComponent(ticker)}`),
  /** #653 마지막 봉 · 현재가(서버 2초 캐시) — 차트가 보일 때만 몇 초마다 */
  // Active charts already share this request through usePoll. A new subscription must make its
  // own request even when it returns to a ticker/interval whose previous request is still pending.
  candlesLive: (ticker: string, interval: CandleInterval) =>
    request<CandleLive>(`/api/candles/live?ticker=${encodeURIComponent(ticker)}&interval=${encodeURIComponent(interval)}`),
  /** #203 RSI · 스토캐스틱 과열 · 침체 판정과 과거 극단 뒤 통계(레버리지는 기초자산 판정도) */
  oscillator: (ticker: string, interval: "1d" | "1w" = "1d") =>
    call<OscillatorView>(`/api/oscillator?ticker=${encodeURIComponent(ticker)}&interval=${interval}`),
  /** 지지 · 저항(backend desk/sr.py) — 지금 봉 기준, 서버가 몇 분 캐시. */
  /** #128: 분석(run)의 구역 · 사다리 · 손절 · 목표는 그대로, 조건 · 점수 · 상태만 지금 값. ticker · horizon 은 run 에서 */
  livePlaybooks: (run: string) => request<LivePlaybooks>(`/api/playbooks?run=${encodeURIComponent(run)}`, { cache: "no-store" }),
  /** #317 분석 없이 종목만으로 — 지금 봉 · 현재가로 새로 계산한 롱 · 숏 플레이북 */
  playbooksFor: (ticker: string, horizon?: string) =>
    call<LivePlaybooks>(`/api/playbooks?ticker=${encodeURIComponent(ticker)}${horizon ? `&horizon=${encodeURIComponent(horizon)}` : ""}`),
  /** #148 다가오는 FOMC · 주요 BLS 발표(공식 일정, 서버가 백그라운드로 갱신)와 지금 열린 진입 보류 창 */
  /** #740 섹터 급등락 주범(#680) — 서버 60초 캐시 */
  sectorMovers: (sector: SectorMoverKey) => call<SectorMovers>(`/api/sectors/movers?sector=${sector}`),
  /** #1453 KRX 업종 지수의 마감 등락 · KRX 300 대비 초과 · 거래대금 배수(#1451) — 저장된 일별 자료, 장중 값이 아니다 */
  krSectors: () => call<KrSectors>("/api/market/kr-sectors"),
  /** #244 섹터 · 인물 이슈(기사 급증) — 헤드라인에 한글 판정 */
  sectorNews: (sector?: string) => call<SectorNewsView>(`/api/sector-news${sector ? `?sector=${encodeURIComponent(sector)}` : ""}`),
  econCalendar: (days = 14) => call<EconCalendar>(`/api/events/calendar?days=${days}`),
  /** #243 한 달의 휴장 · 발표(KST) · 만기 · 실적 — month "YYYY-MM", 없으면 이번 달 */
  marketMonth: (month?: string) => call<MarketMonth>(`/api/calendar${month ? `?month=${encodeURIComponent(month)}` : ""}`),
  /** run 을 주면(#465) 그 분석의 시간축으로 계획선 근거(basis) · 해설(explain)도 — horizon 은 넣지 않는다 */
  levels: (ticker: string, run?: string) => {
    const path = `/api/levels?ticker=${encodeURIComponent(ticker)}`;
    return run ? request<SupportResistance>(`${path}&run=${encodeURIComponent(run)}`, { cache: "no-store" })
      : call<SupportResistance>(path);
  },
  /** #299 차트 예상도: 보정한 확률 원뿔 · 레벨 경로 · 설명 */
  projection: (ticker: string, horizon: string) =>
    call<Projection>(`/api/projection?ticker=${encodeURIComponent(ticker)}&horizon=${encodeURIComponent(horizon)}`),
  instruments: (q: string) => call<Instrument[]>(`/api/instruments?q=${encodeURIComponent(q)}`),
  instrumentsStatus: () =>
    call<{ source: string; count: number; updated_at: string | null; error: string | null }>("/api/instruments/status"),
  /** #296 종목 정보 카드(#295) */
  stockProfile: (ticker: string) => call<StockProfile>(`/api/stock/profile?ticker=${encodeURIComponent(ticker)}`),
  stockSocial: (ticker: string, signal?: AbortSignal) =>
    call<StockSocialResponse>(`/api/stock-social?ticker=${encodeURIComponent(ticker)}&days=7`, { signal, cache: "no-store" }),
  chartMemo: (ticker: string, account: string, signal?: AbortSignal) =>
    request<ChartMemoResponse>(`/api/chart-memo?ticker=${encodeURIComponent(ticker)}`, {
      headers: { "X-Desk-Memo-Account": encodeURIComponent(account) }, signal, cache: "no-store",
    }),
  saveChartMemo: (ticker: string, text: string, account: string, signal?: AbortSignal) =>
    request<ChartMemoResponse>(`/api/chart-memo?ticker=${encodeURIComponent(ticker)}`, {
      method: "PUT", body: JSON.stringify({ text }),
      headers: { "X-Desk-Memo-Account": encodeURIComponent(account) }, signal, cache: "no-store",
    }),
  /** #484 유명 기관 13F(#483): 목록 · 한 기관의 분기 보유 */
  funds: () => call<{ funds: FundBrief[]; checked_at: string | null }>("/api/funds"),
  /** 즐겨찾기 배지: 종목별 각 기관 최신 분기 변화(최대 30개, 변화 없는 종목은 빠짐) */
  fundChanges: (tickers: string[]) => call<FundChanges>(`/api/funds/changes?tickers=${encodeURIComponent(tickers.slice(0, 30).join(","))}`),
  fund: (id: string, quarter?: string) =>
    call<FundDetail>(`/api/funds/${encodeURIComponent(id)}${quarter ? `?quarter=${encodeURIComponent(quarter)}` : ""}`),
  /** #496 초보자 리포트(#495) — 목록 · 본문 · 지금 하나 만들기(동시 1개) · 진행 상태 */
  reports: (before?: string) => call<ReportList>(`/api/reports?limit=20${before ? `&before=${encodeURIComponent(before)}` : ""}`),
  report: (id: string) => call<ReportDetail>(`/api/reports/${encodeURIComponent(id)}`),
  /** 202 { generating: true } · 이미 만드는 중이면 409 */
  createReport: () => call<{ generating: boolean }>("/api/reports", { method: "POST" }),
  /** #515 비트코인 반감기 사이클 비교(#514, 하루 캐시) */
  halving: () => call<Halving>("/api/crypto/halving"),
  /** #332 금리 · 달러 국면과 매매 팁(#330) */
  /** #577 세션 갭 메움 확률(서버 30분 캐시) */
  gaps: (ticker: string) => call<GapReport>(`/api/gaps?ticker=${encodeURIComponent(ticker)}`),
  /** #612 평행 채널 · 짧은 추세선(#611) — 5m · 15m · 60m · 240m · 1d */
  lines: (ticker: string, tf: LineTf) => call<LinesReport>(`/api/lines?ticker=${encodeURIComponent(ticker)}&tf=${tf}`),
  tips: (ticker?: string) => call<TipsView>(`/api/tips${ticker ? `?ticker=${encodeURIComponent(ticker)}` : ""}`),
  /** #362 웹 푸시(#361): 서버 공개키 · 이 기기 구독 · 시험 알림 */
  pushKey: (signal?: AbortSignal) => call<{ enabled: boolean; public_key: string | null }>("/api/push/key", { signal }),
  pushSubscribe: (sub: PushSubscriptionJSON, device: string, kinds: PushKinds) =>
    call<{ endpoint: string; device: string; kinds: PushKinds }>("/api/push/subscriptions", {
      method: "POST", body: JSON.stringify({ endpoint: sub.endpoint, keys: sub.keys, device, kinds }),
    }),
  pushUnsubscribe: (endpoint: string) =>
    call<void>("/api/push/subscriptions", { method: "DELETE", body: JSON.stringify({ endpoint }) }),
  // #573 아침 시황(#571) — 아직 없으면 404
  morningBrief: (date?: string) =>
    call<MorningBrief | MorningBriefEmpty>(`/api/briefs/morning${date ? `?date=${encodeURIComponent(date)}` : ""}`),
  morningBriefs: (limit = 20) => call<MorningBriefList>(`/api/briefs/morning/list?limit=${limit}`),
  // #573 오늘 방향(#572) — 판정이 없으면 200 + call: null
  dayCall: (market: DayCallMarket) => call<DayCallToday>(`/api/day-call?market=${market}`),
  dayCallSectors: (market: DayCallMarket) => call<DayCallSectorsResponse>(`/api/day-call/sectors?market=${market}`),
  /** #705 오늘 방향 카드의 세 요청(국장 · 미장 판정, 한 시장의 섹터)을 한 번에 — 실패한 부분은 {error, detail} */
  dayCallBoard: (sectors?: DayCallMarket) =>
    call<DayCallBoard>(`/api/day-call/board${sectors ? `?sectors=${sectors}` : ""}`),
  dayCallHistory: (market: DayCallMarket, days = 90) =>
    call<DayCallHistory>(`/api/day-call/history?market=${market}&days=${days}`),
  dayCallStats: (market: DayCallMarket, days = 90) =>
    call<DayCallStats>(`/api/day-call/stats?market=${market}&days=${days}`),
  pushTest: () => call<{ sent: number }>("/api/push/test", { method: "POST" }),
  /** #362 오늘(또는 date) 보낸 수급 전향 알림 — 앱 안 토스트가 폴링한다 */
  flowAlerts: (date?: string) =>
    call<{ date: string; items: FlowAlert[] }>(`/api/alerts/flow${date ? `?date=${encodeURIComponent(date)}` : ""}`),
  /** #581 오늘(또는 date, KST) 알림 타임라인 — 수급 전향(#361) · 수급 흐름 변화 · NQ 이상 징후(#579), 오래된 것부터 */
  // #624 데이터 원천 상태(#623)
  status: () => call<DeskStatus>("/api/status"),
  alertsToday: (date?: string) =>
    call<MarketAlertsDay>(`/api/alerts/today${date ? `?date=${encodeURIComponent(date)}` : ""}`),
  // #581 알림 채널(#580) — 텔레그램. 웹 푸시는 기기별 구독(/api/push/*)
  notifyChannels: () => call<NotifyChannels>("/api/notify/channels"),
  saveNotifyChannel: (id: NotifyChannelId, body: { enabled?: boolean; kinds?: Record<string, boolean> }) =>
    call<NotifyChannel>(`/api/notify/channels/${id}`, { method: "PUT", body: JSON.stringify(body) }),
  testNotifyChannel: (id: NotifyChannelId) =>
    call<{ ok: boolean; error: string | null }>(`/api/notify/channels/${id}/test`, { method: "POST" }),
  /** #614 차트 선 알림(#613) 감시 설정 · 최근 보낸 선 알림 */
  lineWatch: (ticker?: string, signal?: AbortSignal) =>
    request<LineWatch>(`/api/notify/line-watch${ticker ? `?ticker=${encodeURIComponent(ticker)}` : ""}`, { cache: "no-store", signal }),
  lineWatchSignal: (id: number, signal: AbortSignal) =>
    request<{ signal: Pick<LineSignal, "ticker" | "timeframe" | "line_price" | "at"> | null }>(
      `/api/notify/line-watch?signal_id=${id}`, { cache: "no-store", signal }),
  lineWatchChannels: (signal?: AbortSignal) =>
    request<LineWatchChannels>("/api/notify/channels", { cache: "no-store", signal }),
  saveLineWatch: (body: LineWatchPatch, signal?: AbortSignal) =>
    call<LineWatch>("/api/notify/line-watch", { method: "PUT", body: JSON.stringify(body), signal }),
  nqWeeklyOversold: (signal?: AbortSignal) =>
    request<NqWeeklyOversoldView>("/api/nq/weekly-oversold?weeks=52", { cache: "no-store", signal }),
  saveNqWeeklyOversold: (settings: NqWeeklyOversoldSettings, signal?: AbortSignal) =>
    call<{ settings: NqWeeklyOversoldSettings; revision: number }>("/api/nq/weekly-oversold/settings",
      { method: "PUT", body: JSON.stringify(settings), signal }),
  /** #714 보유 종목 손절 · 익절 알림(#694) — 설정과 지난 판정의 종목별 선 */
  holdingWatch: () => call<HoldingWatch>("/api/holding-watch"),
  saveHoldingWatch: (body: HoldingWatchBody) =>
    call<HoldingWatch>("/api/holding-watch", { method: "PUT", body: JSON.stringify(body) }),
};

/** #705 GET /api/batch/{kind} — 종목마다 같은 경로를 부르던 화면이 한 번에(최대 30종목, 서버가 4개씩 같은 핸들러로) */
export type BatchKind = "bottom-zone" | "candles" | "levels" | "playbooks" | "projection" | "gaps" | "estimate-candles";
const BATCH_MAX = 30;
const batchFailed = (x: unknown): boolean =>
  x != null && typeof x === "object" && typeof (x as { error?: unknown }).error === "number"
  && Object.keys(x).every((k) => k === "error" || k === "detail");

/** 묶음 응답(#705 /api/day-call/board 등)의 한 부분 — 그 부분만 실패하면 {error: 상태, detail} */
export type PartError = { error: number; detail?: unknown };
export const isPartError = (x: unknown): x is PartError => batchFailed(x);
export interface DayCallBoard {
  calls: Partial<Record<DayCallMarket, DayCallToday | PartError>>;
  sectors?: DayCallSectorsResponse | PartError;
}

/**
 * 종목 → 값(그 종목이 실패하면 null). 30개 넘으면 나눠 부른다. 일괄 경로가 없는 서버(배포 사이 404)면 single 로 하나씩.
 * 묶음 자체가 실패하면(네트워크 · 5xx) 모두 null — 화면은 종목마다 실패로 그린다.
 */
export async function batchGet<T>(kind: BatchKind, tickers: string[], params: Record<string, string | number> = {},
  single?: (ticker: string) => Promise<T>): Promise<Record<string, T | null>> {
  const names = [...new Set(tickers.filter(Boolean))];
  const out: Record<string, T | null> = {};
  if (!names.length) return out;
  const extra = Object.entries(params).map(([k, v]) => `&${k}=${encodeURIComponent(String(v))}`).join("");
  const parts: string[][] = [];
  for (let i = 0; i < names.length; i += BATCH_MAX) parts.push(names.slice(i, i + BATCH_MAX));
  await Promise.all(parts.map(async (part) => {
    try {
      const got = await call<{ kind: string; items: Record<string, unknown> }>(
        `/api/batch/${kind}?tickers=${encodeURIComponent(part.join(","))}${extra}`);
      for (const t of part) {
        const v = got.items?.[t];
        out[t] = v == null || batchFailed(v) ? null : (v as T);
      }
    } catch (e) {
      if (single && e instanceof ApiError && e.status === 404) {
        const each = await Promise.allSettled(part.map((t) => single(t)));
        part.forEach((t, i) => { const r = each[i]; out[t] = r.status === "fulfilled" ? r.value : null; });
      } else {
        for (const t of part) out[t] = null;
      }
    }
  }));
  return out;
}

/** #361 구독 알림 종류 — flow 는 전체 스위치, 나머지는 그 시장의 전향만(빠진 키는 서버가 켜짐으로) */
export interface PushKinds {
  flow: boolean;
  flow_futures: boolean;
  flow_kospi: boolean;
  flow_kosdaq: boolean;
  morning_brief?: boolean;   // #573 아침 시황(#571)
  day_call?: boolean;        // #573 오늘 방향(#572)
  flow_shift?: boolean;      // #581 수급 흐름 변화(#579)
  nq_alert?: boolean;        // #581 나스닥 선물 이상 징후(#579)
  flow_warn?: boolean;       // #699 수급 경고(개미 홀로 받치기 · 과도한 매도)
  line_signal?: boolean;     // #614 차트 선 닿음 · 이탈(#613)
  holding_alert?: boolean;   // #714 보유 종목 손절 · 익절(#694)
  sector_mover?: boolean;    // #740 섹터 급등락 주범(#680)
  program_alert?: boolean;   // #743 프로그램매매 매수 · 매도 전환
  tone_positive?: boolean;   // #642 수급 알림의 뜻(#641) — 끈 tone 은 이 기기로 보내지 않는다
  tone_neutral?: boolean;
  tone_caution?: boolean;
  tone_warning?: boolean;
}

/** #581 알림 타임라인 한 건(GET /api/alerts/today) — flow_turn 은 #361 의 수급 전향 */
export interface MarketAlert {
  trade_date: string;
  /** #581 holding_alert(#694 보유 종목 손절 · 익절)은 주인 계정에만 온다. 서버가 새 종류를 먼저 내도 화면은 "알림" 으로 보인다 */
  kind: "flow_turn" | "flow_shift" | "flow_warn" | "nq_alert" | "holding_alert" | "sector_mover" | "program_alert";
  rule: string;
  /** 지수 시장, holding_alert 은 그 종목 코드, sector_mover(#740)는 섹터 키(SectorMoverKey) */
  market: "kospi" | "kosdaq" | "futures" | "nq" | SectorMoverKey | (string & {});
  /** #743 program_alert 는 prog_total(프로그램 전체) · prog_nonarb(비차익) */
  who: "foreign" | "institution" | "individual" | "all" | "prog_total" | "prog_nonarb";
  severity: "info" | "caution" | "strong";
  /** #642 지수에 어떤 뜻인지(#641) — 크기(severity)와 따로. 예전 서버 · 예전 알림에는 없다 */
  tone?: AlertTone;
  t: string;               // ISO (KST 오프셋)
  value: number | null;
  prev: number | null;
  text: string;            // 서버가 만든 한국어 한 줄
  pushed: boolean;         // 푸시로 나간 것(info 는 타임라인에만)
}
/** #740 섹터 급등락 주범(#680 GET /api/sectors/movers) — 기여도 = 비중 ÷ 적힌 종목 비중 합 × 등락(%p) */
export type SectorMoverKey = "sox" | "ndx" | "kr_semi";
export interface SectorMoverRow {
  ticker: string;
  name: string;
  weight: number;            // 적힌 종목 안에서의 비중(%)
  return_pct: number;
  contribution_pp: number;
  cause?: string;            // down · up 행에만: "실적 발표" · "전날 실적 발표" · "원인 미확인"
}
export interface SectorMovers {
  sector: SectorMoverKey;
  name: string;
  label: string;             // 문장의 이름, 예: "미국 반도체"
  market: "US" | "KR";
  index: string;
  date: string | null;       // 그 시장의 날짜
  move_pct: number;
  index_pct: number | null;
  members_pct: number;
  members: SectorMoverRow[];
  down: SectorMoverRow[];    // 가장 크게 끌어내린 3종목
  up: SectorMoverRow[];
  big: boolean;              // 지수 ±2% 이상
  sentence: string | null;   // 큰 날의 한 줄
  weights_as_of: string | null;
  method: string | null;
}

/** #1451 GET /api/market/kr-sectors(docs/krx.md) — 등락률은 %, 초과는 %p, 기간은 거래일 */
export type KrSectorPeriod = "1d" | "5d" | "20d";
/** 빈 칸의 이유: missing_row · missing_day · short_history · no_benchmark(초과 등락률만 비었다) */
export interface KrSectorReturn {
  pct: number | null;
  excess_pct: number | null;
  reason: string | null;
}
export interface KrSector {
  name: string;
  index: string | null;      // KRX 가 적은 지수 이름
  returns: Record<KrSectorPeriod, KrSectorReturn>;
  value: { krw: number | null; avg20_krw: number | null; ratio: number | null; reason: string | null };
}
export interface KrSectors {
  as_of: string | null;      // 값의 기준일(마감). 저장된 날이 없으면 null 이고 items 가 빈다
  expected: string;          // 지금 공개돼 있어야 할 가장 최근 거래일
  stale: boolean;            // expected 자료가 아직 없다
  reason: string | null;     // stale 일 때만: no_key · fake_runs · feeds_off · key_error · not_approved · refused · not_collected
  source: "krx";
  benchmark: { name: string; returns: Record<KrSectorPeriod, { pct: number | null; reason: string | null }> } | null;
  items: KrSector[];
}

/** #641 호재 · 참고 · 주의 · 경고 */
export type AlertTone = "positive" | "neutral" | "caution" | "warning";
export interface MarketAlertsDay {
  date: string;
  items: MarketAlert[];
}

/** #581 알림 채널(#580) */
export type NotifyChannelId = "telegram";
export interface NotifyChannel {
  id: NotifyChannelId;
  label: string;
  configured: boolean;     // 서버 env 가 있는지
  connected: boolean;      // 텔레그램 = configured
  enabled: boolean;
  kinds: Record<string, boolean>;
  needs_reconnect: boolean;
  refresh_expires_at: string | null;
}
export interface NotifyChannels {
  kinds: string[];
  can_edit: boolean;
  channels: NotifyChannel[];
}

/** 정책 기반 수신처는 서버에서 승인하며 이 화면에서 편집할 수 없다. */
export type ApprovedLineWatchChannel = Pick<NotifyChannel, "label" | "configured" | "enabled" | "kinds"> & {
  name: NotifyChannelId;
};
export type LineWatchChannels = Omit<NotifyChannels, "channels"> & {
  channels: (NotifyChannel | ApprovedLineWatchChannel)[];
};

/** #361 수급 전향 한 건 */
export interface FlowAlert {
  trade_date: string;
  market: "futures" | "kospi" | "kosdaq";
  kind: "buy_turn" | "sell_turn";
  t: string;
  value: number | null;
  text: string;
}

/** Follow a run's events. The server replays from the start, then streams live. */
export function followRun(id: string, onEvent: (e: DeskEvent) => void, onClosed?: () => void): () => void {
  const source = new EventSource(`/api/runs/${id}/stream`);
  source.onmessage = (msg) => {
    const event: DeskEvent = JSON.parse(msg.data);
    onEvent(event);
    if (event.type === "done") source.close(); // otherwise EventSource reconnects forever
  };
  source.onerror = () => {
    // A 401 closes the stream for good; ask the API once so an ended session shows the login screen.
    if (source.readyState === EventSource.CLOSED) {
      api.me().catch(() => {});
      onClosed?.();
    }
  };
  return () => {
    source.onmessage = null;
    source.onerror = null;
    source.close();
  };
}

export type { StreamState } from "./sseFollow";

/** Live "내 투자" snapshots every few seconds (GET /api/portfolio/stream).
 * EventSource retries a dropped connection by itself, but any non-200 answer (a 502 while
 * the backend is redeployed, a 401 after logout) ends it for good. Recheck access with
 * the current cookie: 401 shows the login screen, 403 clears the panel, and temporary
 * failures retry with a growing pause. #705 The stream's first message is the snapshot, so the panel opens
 * it straight away (no REST read before it — the server built the snapshot twice); the access check's
 * answer is drawn when the stream fails, and its other errors go to ``onFailure`` until a snapshot was drawn.
 * #775 a 403 calls ``onAccessDenied`` and schedules no retry — that is what keeps a not-owner from reconnecting.
 * #1308 a hidden tab closes the stream ("paused") and a visible one reopens it; the new stream's first message is
 * the snapshot again, so nothing else is read. After a 401 · 403 it stays closed, visible or not (sseFollow.ts). */
export function followPortfolio(
  onSnapshot: (p: Portfolio) => void,
  onState: (s: StreamState) => void,
  onAccessDenied: () => void,
  onFailure?: (e: unknown) => void,
): () => void {
  let seen = false;     // a snapshot was drawn: later failures show only as "lost", as before
  return followSse({
    url: "/api/portfolio/stream",
    onMessage: (data) => {
      seen = true;
      noteAccount(true);
      onSnapshot(JSON.parse(data));
    },
    onState,
    check: (current) =>
      request<Portfolio>("/api/portfolio", { cache: "no-store", headers: { [BACKGROUND_HEADER]: "1" } }).then((p) => {
        if (!current()) return false;
        seen = true;
        noteAccount(true);
        onSnapshot(p);        // the account answers: draw it while the stream comes back
        return true;
      }, (e) => {
        if (!current() || e instanceof Unauthorized) return false;
        if (e instanceof ApiError && e.status === 403) {
          noteAccount(false);
          onAccessDenied();
          return false;
        }
        if (!seen) onFailure?.(e);   // first load only, as the REST read before the stream did
        return true;
      }),
  });
}

/** GET /api/live/stream 한 프레임(백엔드 desk/live.py): 장중이면 현재가 · 최근 1분봉, 장 마감이면 state=closed. */
export interface LiveFrame {
  state: "open" | "closed";
  ticker: string;
  quote?: { price: number; currency: string | null; source: string; fetched_at: string };
  bars?: Candles["bars"];
  source?: string;
  quote_error?: string;
  bars_error?: string;
}

/** 실시간 차트(#26)의 흐름. 끊기면 followPortfolio 처럼 API 에 한 번 묻고 점점 늦게 다시 연다.
 * #1308 숨은 탭에서는 닫고("paused") 보이면 다시 연다 — 그 사이 봉은 LiveChart 가 refill 로 채운다. */
export function followLive(ticker: string, onFrame: (f: LiveFrame) => void, onState: (s: StreamState) => void): () => void {
  return followSse({
    url: `/api/live/stream?ticker=${encodeURIComponent(ticker)}`,
    onMessage: (data) => onFrame(JSON.parse(data)),
    onState,
    check: () => api.me().then(() => true, (e) => !(e instanceof Unauthorized)),
  });
}

/** #203 · #206 GET /api/oscillator — RSI · 스토캐스틱 과열 · 침체 판정과 과거 극단 뒤 통계 */
export type OscKind = "rsi_hot" | "rsi_cold" | "stoch_hot" | "stoch_cold";
export interface OscEpisode {
  kind: OscKind;
  at: string;
  value: number;
  ret5?: number; ret10?: number; ret20?: number; max_drop?: number; max_rise?: number;
}
export interface OscStats {
  n: number; thin: boolean; up20?: number | null; ret5?: number | null; ret10?: number | null; ret20?: number | null;
  max_drop?: number | null; max_rise?: number | null;
}
export interface OscReading {
  ticker: string;
  interval: string;
  zone: "hot" | "cold" | "neutral" | null;
  by?: "rsi" | "stoch" | null;
  rsi?: number | null;
  stoch_k?: number | null;
  stoch_d?: number | null;
  divergence?: "bearish" | "bullish" | null;
  /** 한국어 근거 문장 */
  reason?: string;
  by_kind?: Partial<Record<OscKind, OscStats>>;
  recent?: OscEpisode[];
  episodes?: OscEpisode[];
  years?: number;
  bars?: number;
  error?: string;
  leverage?: number;
}
export interface OscillatorView {
  ticker: string;
  interval: "1d" | "1w";
  own: OscReading;
  underlying: OscReading | null;
}

/** #312 지금가 기준 최적 타점(롱 · 숏 중 계획당 기대 R 이 큰 쪽, 관망 이유) — #313 차트 "타점 보기" */
export function entryNow(ticker: string, horizon?: string): Promise<import("./types").EntryNow> {
  const q = new URLSearchParams({ ticker, ...(horizon ? { horizon } : {}) });
  return call(`/api/entry-now?${q}`);
}

/** #623 GET /api/status — 백그라운드 작업 · 원천마다 한 줄. 오류는 예외 종류 이름(또는 짧은 고정 문구)만 */
export interface StatusJob {
  name: string;
  label: string;
  source: string;
  parent: string | null;
  state: "fresh" | "stale" | "error" | "starting" | "running" | "stopped" | "off";
  runs: number;
  errors: number;
  last_run: string | null;
  last_ok: string | null;
  last_error: string | null;
  last_error_at: string | null;
  next_due: string | null;
  interval_sec: number | null;
}
export interface StatusCooldown { name: string; label: string; until: string | null; left_sec: number }
export interface DeskStatus { now: string; jobs: StatusJob[]; cooldowns: StatusCooldown[] }

/** #614 차트 선 알림(#613 GET · PUT /api/notify/line-watch) — 감시는 주인이 켜기 전까지 꺼짐 */
export type LineWatchEvent = "touch" | "break" | "retest" | "long";
export type LineWatchSide = "both" | "support" | "resistance";
export interface LineWatchSupport {
  market: string | null;
  supported: string[];
  unsupported: Record<string, string>;
}
export interface LineWatchRule {
  ticker: string;
  enabled: boolean;
  timeframes: string[];
  events: Partial<Record<LineWatchEvent, boolean>>;
  side: LineWatchSide;
}
export interface LineSignal {
  signal_id?: number;         // current account's persistent exact-chart reference
  trade_date: string;        // KST 날짜
  ticker: string;
  timeframe: string;         // 5m · 10m · 15m · 30m · 60m · 120m · 240m · 1d · 1w
  event: string;             // LineWatchEvent 또는 이 화면이 아직 모르는 새 종류
  rule: string;
  line_id: string;
  at: string;                // 판정한 봉의 시작(ISO)
  recorded_at?: string | null; // 실제 저장 시각(UTC ISO)
  price: number;
  line_price: number;
  text: string;              // "제목\n본문"
}
export interface LineWatch {
  enabled: boolean;
  tickers: string[];
  timeframes: string[];
  events: Partial<Record<LineWatchEvent, boolean>>;
  can_edit: boolean;
  rules?: LineWatchRule[] | null;
  /** #1284 보유 종목 자동 포함(기본 켬). 예전 서버는 보내지 않는다. */
  holdings?: boolean;
  /** #1284 설정 밖에서 스스로 보는 종목. held 는 주인에게만, 마지막으로 읽은 보유 종목(종목 코드만) */
  auto?: LineWatchAuto;
  allowed: {
    timeframes: string[];
    events: LineWatchEvent[];
    max_tickers: number;
    sides?: LineWatchSide[];
    support?: Record<string, LineWatchSupport>;
  };
  limits: { cooldown_min: number; cooldown_bars: number; daily_max: number; per_ticker_max: number };
  recent: LineSignal[];
}

export interface LineWatchAuto {
  always: string[];               // 설정에 없는 NQ=F(설정에 적었으면 설정을 따르므로 빈다)
  held: string[];
  holdings_available: boolean;    // 보호 모드면 false
  /** #1446 선 감시가 다른 프로세스에서 돌아 held 가 늘 빈다(주인에게만 true). 예전 서버는 보내지 않는다. */
  held_elsewhere?: boolean;
  timeframes?: string[];          // NQ=F 가 쓰는 시간봉 · 이벤트(종목별 규칙 모드면 1시간봉 닿음만)
  events?: Partial<Record<LineWatchEvent, boolean>>;
  /** #1429 따로 규칙이 없는 보유 종목이 쓰는 시간봉 · 이벤트(주인에게만). 예전 서버는 보내지 않고 위 값을 같이 썼다. */
  held_timeframes?: string[];
  held_events?: Partial<Record<LineWatchEvent, boolean>>;
}

/** rules 생략은 유지, 배열은 전체 교체, null은 보존한 공통 모드로 돌아간다. */
export type LineWatchPatch = Partial<Pick<LineWatch, "enabled" | "tickers" | "timeframes" | "events" | "rules" | "holdings">>;

/** #714 보유 종목 손절 · 익절 알림(#694 GET · PUT /api/holding-watch) — 감시는 주인이 켜기 전까지 꺼짐.
 *  수량 · 금액은 없다. 손절선이 최대 손실선(평단 −n%)이면 stop 은 null(가격을 쓰면 평단이 드러난다). */
export type HoldingRegime = "trend_up" | "trend_down" | "range" | "turning" | "unknown";
export interface HoldingLine {
  ticker: string;
  regime: HoldingRegime;
  label: string;
  stop: number | null;
  stop_basis: string;
  to_stop_pct: number;        // 현재가가 손절선보다 몇 % 위(음수면 아래)
  take_profit: number | null; // 박스권 위 끝 근처(박스권만)
  tp_basis: string | null;
  profit_pct: number;         // 평단 대비 %
  max_loss_pct: number;
  basis: string[];            // 장세 근거(ADX · 박스 …)
  at: string;
}
export interface HoldingTicker { enabled: boolean; max_loss_pct: number | null }
export interface HoldingWatch {
  enabled: boolean;
  max_loss_pct: number;
  tickers: Record<string, HoldingTicker>;
  can_edit: boolean;
  limits: { max_loss_pct: [number, number]; max_tickers: number };
  holdings: HoldingLine[];
}
/** 빠진 필드는 그대로. tickers 는 종목별로 합치고, null 이면 그 종목 설정을 지운다(전체 설정을 따름) */
export interface HoldingWatchBody {
  enabled?: boolean;
  max_loss_pct?: number;
  tickers?: Record<string, Partial<HoldingTicker> | null>;
}
