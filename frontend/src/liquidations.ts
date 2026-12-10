// #1269 비트코인 강제 청산 카드(총 · 롱 · 숏 · 비중)의 순수 계산 — 화면(LiquidationPanel)과 node 시험이 같이 쓴다.
// 응답은 #1268 `GET /api/crypto/liquidations?symbol=BTC&window=4h` 다. 계약 초안을 느슨하게 읽는다:
// 숫자는 문자열이어도 받고, 거래소 · 출처 · 커버리지는 배열 · 객체 · 숫자 어느 모양이어도 같은 형태로 고친다.

export const LIQ_WINDOWS = ["1h", "4h", "12h", "24h"] as const;
export type LiqWindow = (typeof LIQ_WINDOWS)[number];
export const DEFAULT_WINDOW: LiqWindow = "4h";
export const WINDOW_KO: Record<LiqWindow, string> = { "1h": "1시간", "4h": "4시간", "12h": "12시간", "24h": "24시간" };

/** 창 길이(분) — 응답에 coverage.window_minutes 가 없을 때만 쓴다 */
const WINDOW_MINUTES: Record<string, number> = { "1h": 60, "4h": 240, "12h": 720, "24h": 1440 };

export function isLiqWindow(v: unknown): v is LiqWindow {
  return typeof v === "string" && (LIQ_WINDOWS as readonly string[]).includes(v);
}

const EXCHANGE_KO: Record<string, string> = {
  binance: "바이낸스", bybit: "바이비트", okx: "OKX", hyperliquid: "하이퍼리퀴드", bitget: "비트겟", deribit: "데리빗",
};

export function exchangeKo(name: string): string {
  return EXCHANGE_KO[name.trim().toLowerCase()] ?? name.trim();
}

export interface LiqExchange { name: string; label: string; long: number; short: number; total: number }
export interface LiqGap { exchange: string | null; minutes: number }
export interface LiqView {
  window: string;
  total: number;
  long: number;
  short: number;
  /** 0~100. 합계가 0 이면 null */
  longPct: number | null;
  shortPct: number | null;
  exchanges: LiqExchange[];
  /** 화면에 쓰는 거래소 이름(한국어), 응답 순서 */
  sources: string[];
  /** 수집이 끊긴 분 수 — 0 보다 큰 것만. 거래소별로 알면 거래소마다 하나 */
  gaps: LiqGap[];
  /** 창 길이(분). coverage.window_minutes, 없으면 창 이름에서 */
  windowMinutes: number | null;
  /** 창 전체가 끊긴 거래소(한국어 이름) — 합계에 들어가지 못한 곳 */
  missing: string[];
  /** 모든 거래소가 창 전체 끊김이고 잡힌 값도 없음 — "청산 0" 이 아니라 "집계할 수 없음" */
  noCoverage: boolean;
  asOf: string | null;
}

type Raw = Record<string, unknown>;

function num(v: unknown): number | null {
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  if (typeof v === "string" && v.trim() !== "") {
    const n = Number(v.replace(/,/g, ""));
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

function pick(o: Raw, ...keys: string[]): number | null {
  for (const k of keys) {
    const n = num(o[k]);
    if (n !== null) return n;
  }
  return null;
}

function isObj(v: unknown): v is Raw {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function exchangeRow(name: string, o: unknown): LiqExchange | null {
  if (!isObj(o)) {
    const t = num(o);
    return t === null ? null : { name, label: exchangeKo(name), long: 0, short: 0, total: t };
  }
  const n = String(o.exchange ?? o.name ?? o.source ?? name);
  const long = pick(o, "long_usd", "long") ?? 0;
  const short = pick(o, "short_usd", "short") ?? 0;
  const total = pick(o, "total_usd", "total") ?? long + short;
  return { name: n, label: exchangeKo(n), long, short, total };
}

function exchanges(v: unknown): LiqExchange[] {
  const rows: (LiqExchange | null)[] = Array.isArray(v)
    ? v.map((o) => exchangeRow("", o))
    : isObj(v) ? Object.entries(v).map(([k, o]) => exchangeRow(k, o)) : [];
  return rows.filter((r): r is LiqExchange => r !== null && r.name !== "");
}

function sourceNames(v: unknown): string[] {
  if (!Array.isArray(v)) return isObj(v) ? Object.keys(v) : [];
  return v.map((s) => (typeof s === "string" ? s : isObj(s) ? String(s.exchange ?? s.name ?? s.id ?? "") : ""))
    .filter((s) => s !== "");
}

const GAP_KEYS = ["gap_minutes", "missing_minutes", "gap_min", "minutes", "gaps", "missing"];

function gapOf(exchange: string | null, v: unknown): LiqGap | null {
  const m = isObj(v) ? pick(v, ...GAP_KEYS) : num(v);
  if (m === null || m <= 0) return null;
  const ex = isObj(v) && typeof (v.exchange ?? v.name) === "string" ? String(v.exchange ?? v.name) : exchange;
  return { exchange: ex, minutes: Math.round(m) };
}

/** 행 배열(by_exchange)에서 거래소별 끊김 — gap_minutes 류 필드를 가진 행이 하나도 없으면 null(모름) */
function rowGaps(v: unknown): LiqGap[] | null {
  const rows = Array.isArray(v) ? v.filter(isObj) : isObj(v) ? Object.entries(v).filter(([, o]) => isObj(o)).map(([k, o]) => ({ exchange: k, ...(o as Raw) })) : [];
  const known = rows.filter((o) => pick(o, ...GAP_KEYS) !== null);
  if (!known.length) return null;
  return known.map((o) => gapOf(null, o)).filter((g): g is LiqGap => g !== null);
}

/**
 * 수집 끊김(분). #1268 계약: coverage = {window_minutes, gap_minutes(최댓값), gap_minutes_by_exchange: {binance, …}}.
 * 거래소별 값을 먼저 읽고(gap_minutes_by_exchange → exchanges · by_exchange 객체), 없으면 응답의 by_exchange[].gap_minutes,
 * 그것도 없으면 최댓값 하나(거래소 모름). 그 밖에 숫자 · {binance: 3, …} · [{exchange, gap_minutes}] 모양도 받는다.
 */
export function coverageGaps(v: unknown, byExchange?: unknown): LiqGap[] {
  const rows = () => rowGaps(byExchange);
  if (v == null) return rows() ?? [];
  if (Array.isArray(v)) return v.map((o) => gapOf(null, o)).filter((g): g is LiqGap => g !== null);
  if (!isObj(v)) {
    const g = gapOf(null, v);
    return g ? [g] : [];
  }
  const per = [v.gap_minutes_by_exchange, v.exchanges, v.by_exchange].find(isObj);
  if (per) return coverageGaps(Object.entries(per).map(([k, o]) => (isObj(o) ? { exchange: k, ...o } : { exchange: k, gap_minutes: o })));
  const fromRows = rows();
  if (fromRows) return fromRows;
  const whole = pick(v, ...GAP_KEYS);
  if (whole !== null) return whole > 0 ? [{ exchange: null, minutes: Math.round(whole) }] : [];
  // 거래소 이름을 키로 둔 객체({binance: 3, okx: {gap_minutes: 0}}) — window_minutes 같은 계약 필드는 거래소가 아니다
  return Object.entries(v).filter(([k]) => k !== "window_minutes")
    .map(([k, o]) => gapOf(k, o)).filter((g): g is LiqGap => g !== null);
}

/** 응답 하나를 화면 값으로. 모양이 맞지 않으면(합계를 하나도 못 읽으면) null */
export function readLiquidations(raw: unknown, window: string): LiqView | null {
  if (!isObj(raw)) return null;
  const ex = exchanges(raw.exchanges ?? raw.by_exchange);
  const sumEx = (f: (e: LiqExchange) => number) => (ex.length ? ex.reduce((s, e) => s + f(e), 0) : null);
  const long = pick(raw, "long_usd", "long") ?? sumEx((e) => e.long);
  const short = pick(raw, "short_usd", "short") ?? sumEx((e) => e.short);
  const total = pick(raw, "total_usd", "total") ?? (long !== null || short !== null ? (long ?? 0) + (short ?? 0) : null);
  if (total === null) return null;
  const l = long ?? 0;
  const s = short ?? 0;
  let longPct = pick(raw, "long_pct");
  let shortPct = pick(raw, "short_pct");
  const base = l + s;
  if (longPct === null || shortPct === null) {
    longPct = base > 0 ? (l / base) * 100 : null;
    shortPct = base > 0 ? (s / base) * 100 : null;
  } else if (longPct <= 1 && shortPct <= 1 && longPct + shortPct > 0 && longPct + shortPct <= 1.0001) {
    // 0~1 비율로 온 경우
    longPct *= 100; shortPct *= 100;
  }
  if (base <= 0 && total <= 0) { longPct = null; shortPct = null; }
  const names = sourceNames(raw.sources);
  const sourceIds = names.length ? names : ex.map((e) => e.name);
  const win = typeof raw.window === "string" ? raw.window : window;
  const gaps = coverageGaps(raw.coverage, raw.by_exchange ?? raw.exchanges);
  const cov = isObj(raw.coverage) ? raw.coverage : null;
  const wm = (cov ? pick(cov, "window_minutes") : null) ?? WINDOW_MINUTES[win] ?? null;
  const windowMinutes = wm !== null && wm > 0 ? wm : null;
  // 창 전체가 끊긴 거래소. 거래소를 모르는 최댓값 하나뿐이면 어느 곳인지 말할 수 없다
  const full = (g: LiqGap) => windowMinutes !== null && g.minutes >= windowMinutes;
  const named = gaps.filter((g) => g.exchange);
  // 거래소는 한국어 이름으로 맞춘다(출처가 "binance" 든 "바이낸스" 든 같은 곳)
  // 값이 잡힌 거래소는 끊김 기록과 어긋나도(플러시 전 소켓이 끊긴 경우) 빠졌다고 하지 않는다
  const counted = new Set(ex.filter((e) => e.total > 0).map((e) => exchangeKo(e.name)));
  const missing = [...new Set(named.filter(full).map((g) => exchangeKo(g.exchange as string)))].filter((n) => !counted.has(n));
  const sources = [...new Set(sourceIds.map(exchangeKo))];
  // 끊김 0분인 거래소도 수집 중이던 곳이다 — 거래소별 끊김 지도 · 거래소 행의 이름도 센다
  const gapMap = cov ? [cov.gap_minutes_by_exchange, cov.exchanges, cov.by_exchange].find(isObj) : undefined;
  const universe = new Set([...sources, ...ex.map((e) => e.name), ...Object.keys(gapMap ?? {}), ...named.map((g) => g.exchange as string)]
    .map(exchangeKo));
  // 거래소별로 알면 출처 전부가 창 전체 끊김일 때, 최댓값 하나뿐이면 그 값이 창 전체일 때
  const allDead = named.length ? [...universe].every((n) => missing.includes(n)) : gaps.length > 0 && gaps.every(full);
  return {
    window: win,
    total, long: l, short: s, longPct, shortPct,
    exchanges: ex, sources, gaps, windowMinutes, missing,
    // 잡힌 값이 있으면(끊김 기록과 어긋나도) 값을 숨기지 않는다
    noCoverage: allDead && total <= 0,
    asOf: typeof raw.as_of === "string" ? raw.as_of : null,
  };
}

function trim(s: string): string {
  return s.includes(".") ? s.replace(/\.?0+$/, "") : s;
}

/**
 * 달러 금액을 한국식 단위로: 91_500_000 → "$9,150만", 883_000 → "$88.3만", 125_000_000 → "$1.25억", 4_200 → "$4,200".
 * 만 단위가 100 미만이면 소수 한 자리까지(0 은 지운다), 억 이상은 소수 두 자리까지.
 */
export function usdShort(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return "—";
  const a = Math.abs(v);
  const sign = v < 0 ? "-" : "";
  let body: string;
  if (a >= 1e8 - 5e3) { // 9,999.5만 이상은 반올림하면 1억
    const eok = a / 1e8;
    body = `${trim(eok.toFixed(eok >= 100 ? 0 : eok >= 10 ? 1 : 2)).replace(/\B(?=(\d{3})+(?!\d))/g, ",")}억`;
  } else if (a >= 1e4 - 0.5) {
    const man = a / 1e4;
    body = man < 99.95 ? `${trim(man.toFixed(1))}만` : `${Math.round(man).toLocaleString("en-US")}만`;
  } else {
    body = Math.round(a).toLocaleString("en-US");
  }
  return body === "0" ? "$0" : `${sign}$${body}`;
}

/** 비중 숫자 표기: 99.04 → "99.0%" */
export function pctText(v: number | null): string {
  return v == null ? "—" : `${v.toFixed(1)}%`;
}

/** 비중 한 줄 해석. 창 전체가 끊긴 거래소가 있으면(missing) "없다"를 수집된 곳으로 한정한다 */
export function ratioSentence(
  v: Pick<LiqView, "total" | "long" | "short" | "longPct" | "shortPct"> & { missing?: string[]; gaps?: LiqGap[] },
): string {
  if (v.longPct == null || v.shortPct == null || v.total <= 0) {
    if (v.missing?.length) return "수집된 거래소에서는 이 구간에 잡힌 청산이 없습니다.";
    // 끊긴 분이 있으면(예: 수집기가 막 다시 붙음) "없다"를 수집된 시간으로 한정한다
    return v.gaps?.length ? "수집된 시간에는 이 구간에 잡힌 청산이 없습니다." : "이 구간에 잡힌 청산이 없습니다.";
  }
  const l = v.longPct.toFixed(1);
  const s = v.shortPct.toFixed(1);
  if (l === s) return `롱 · 숏 청산이 ${l}%로 비슷합니다.`;
  return v.longPct > v.shortPct ? `롱 청산이 ${l}%로 더 많습니다.` : `숏 청산이 ${s}%로 더 많습니다.`;
}

/**
 * 출처 줄: "바이낸스 · 바이비트 · OKX 합계(전 거래소 아님)".
 * 창 전체가 끊긴 거래소(missing)는 합계에서 빼고 따로 적는다: "바이비트 · OKX 합계(전 거래소 아님 · 바이낸스 수집 없음)"
 */
export function sourceLine(sources: string[], missing: string[] = []): string {
  const counted = sources.filter((s) => !missing.includes(s));
  const note = missing.length ? ` · ${missing.join(" · ")} 수집 없음` : "";
  if (!counted.length) return missing.length ? `${missing.join(" · ")} 수집 없음` : "공개 거래소 피드 합계(전 거래소 아님)";
  return `${counted.join(" · ")} 합계(전 거래소 아님${note})`;
}

/**
 * 수집 끊김 경고 — 없으면 null. 거래소별로 알면 "수집 끊김: 바이낸스 240분(구간 전체) · OKX 14분 — …",
 * 최댓값 하나뿐이면 "구간 중 240분 수집 끊김 — …"
 */
export function gapWarning(gaps: LiqGap[], windowMinutes: number | null = null): string | null {
  if (!gaps.length) return null;
  const named = gaps.filter((g) => g.exchange);
  if (!named.length) return `구간 중 ${Math.max(...gaps.map((g) => g.minutes))}분 수집 끊김 — 실제보다 적게 잡혔을 수 있습니다.`;
  const parts = named.map((g) => {
    const whole = windowMinutes !== null && g.minutes >= windowMinutes;
    return `${exchangeKo(g.exchange as string)} ${g.minutes}분${whole ? "(구간 전체)" : ""}`;
  });
  return `수집 끊김: ${parts.join(" · ")} — 실제보다 적게 잡혔을 수 있습니다.`;
}

/** 집계 불가일 때의 출처 줄 — 어느 거래소인지 모르면(최댓값 하나뿐) 거래소를 나열하지 않는다 */
export function noCoverageSource(missing: string[]): string {
  return missing.length ? `${missing.join(" · ")} 수집 없음` : "공개 거래소 피드 · 수집 기록 없음";
}

/** 모든 거래소가 창 전체 끊김일 때 카드 대신 보이는 사유(제목 · 본문) */
export function noCoverageText(windowKo: string): { title: string; detail: string } {
  return {
    title: `최근 ${windowKo}은 청산 수집 기록이 없어 집계할 수 없습니다.`,
    detail: "수집기가 꺼져 있었거나 막 시작했습니다 — 청산이 0 이라는 뜻이 아닙니다.",
  };
}

/** 실패 사유 — 404 · 503 은 준비 중(#1268 이 아직 배포 전이거나 수집기가 아직 첫 값을 못 냄) */
export function failureText(status: number | null, message: string | null): { pending: boolean; text: string } {
  if (status === 404 || status === 503) {
    return { pending: true, text: "청산 집계를 준비 중입니다 — 서버에 수집이 아직 없거나 첫 값을 모으는 중입니다." };
  }
  return { pending: false, text: `청산 집계를 불러오지 못했습니다${message ? `: ${message}` : ""}` };
}
