import type { BoardItem, Estimate, StockInvestorDay, StockInvestorsIntraday } from "./types";

/**
 * #1272 국장 종목 화면(#/chart/005930.KS)의 머리줄 · 투자자 동향 · 시간대별 동향을 그리는 순수 계산.
 * 화면(components/KrStock*.tsx)은 여기서 낸 문구 · 단위 · 배지만 보인다 — node 시험(krStock.test.mjs)이 이것을 본다.
 */

/** 맨 코드(005930)와 시장 접미사(005930.KS · 005930.KQ) 모두 — ticker.ts 의 KRX 형식과 같다 */
const KR = /^[0-9][0-9A-Z]{5}(\.(KS|KQ))?$/i;
export const isKrStock = (ticker: string): boolean => KR.test(ticker.trim());

const KST_MS = 9 * 3600_000;
/** KST 의 요일(0=일)과 0시부터의 분 */
export function kstClock(now: number): { day: number; minutes: number; date: string } {
  const d = new Date(now + KST_MS);
  return { day: d.getUTCDay(), minutes: d.getUTCHours() * 60 + d.getUTCMinutes(), date: d.toISOString().slice(0, 10) };
}

export type PhaseKind = "regular" | "nxt" | "overtime" | "stale" | "estimate" | "holiday" | "closed";
export type Phase = { kind: PhaseKind; label: string; title: string };

const REGULAR_OPEN = 9 * 60;
const REGULAR_CLOSE = 15 * 60 + 30;

/**
 * 거래 구간 배지: 정규 · NXT · 시간외 · 장중(시세 없음) · 장외 추정 · 휴장 · 장 마감.
 * 서버가 준 session 을 먼저 본다 — 정규장인데 실시간이 아니면 시세 원천이 잠깐 끊긴 것이지 휴장이 아니다.
 * 휴장 = KST 주말, 또는 평일 정규장 시간인데 서버가 closed 라고 하는 날(공휴일 · 임시 휴장). 그 밖의 시간은 장외.
 * hasPrice = 지금 보이는 가격이 있나(없으면 문구가 "마지막 종가" 대신 "가격 없음").
 */
export function tradingPhase(it: Pick<BoardItem, "state" | "session" | "quote_source" | "overtime"> | null | undefined, now: number,
  hasPrice = true): Phase | null {
  if (!it) return null;
  const { day, minutes } = kstClock(now);
  if (it.state === "live") {
    if (it.session === "regular") return { kind: "regular", label: "정규장", title: "KRX 정규장 실시간 체결" };
    if (it.quote_source === "krx-overtime" || it.overtime) {
      return { kind: "overtime", label: "시간외", title: "KRX 시간외 체결(NXT 미상장 종목)" };
    }
    return { kind: "nxt", label: "NXT", title: "넥스트레이드 프리 · 애프터마켓 실시간 체결" };
  }
  if (it.session === "regular") {
    return { kind: "stale", label: "정규장 · 시세 지연", title: "정규장 중인데 실시간 시세 원천이 응답하지 않습니다 — 곧 다시 읽습니다" };
  }
  const weekend = day === 0 || day === 6;
  const regularHours = minutes >= REGULAR_OPEN && minutes < REGULAR_CLOSE;
  const holiday = weekend || (regularHours && (it.session === "closed" || it.session == null));
  const what = it.state === "estimate" ? "가격은 해외 계약으로 낸 추정가"
    : hasPrice ? "추정 원천이 없어 마지막 시세" : "추정 원천이 없어 가격을 낼 수 없습니다";
  return holiday
    ? { kind: "holiday", label: "휴장", title: `장이 쉬는 날 — ${what}` }
    : it.state === "estimate"
      ? { kind: "estimate", label: "장외 추정", title: `정규장 · NXT 밖 — ${what}` }
      : { kind: "closed", label: "장 마감", title: `거래가 없는 시간 — ${what}` };
}

/** 종목 이름 찾기(/api/instruments 결과): 같은 종목(접미사 무시)의 이름, 없으면 null */
export function instrumentName(list: { ticker: string; symbol?: string; name: string }[] | null | undefined, ticker: string): string | null {
  const code = ticker.trim().toUpperCase().replace(/\.(KS|KQ)$/, "");
  const hit = list?.find((i) => [i.ticker, i.symbol].some((t) => t && t.toUpperCase().replace(/\.(KS|KQ)$/, "") === code));
  return hit?.name?.trim() || null;
}

export type EstimateSource = { kind: "binance" | "hyperliquid" | "index_beta" | "proxy" | "leveraged"; label: string; detail: string | null };

const str = (v: unknown): string | null => (typeof v === "string" && v.trim() ? v.trim() : null);
const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

/**
 * 추정가 원천 배지 문구(#1271 method: binance_perp_mark · hyperliquid_perp_mark · index_beta · proxy · leveraged). 느슨하게 읽는다 —
 * 알아보는 값만 배지로, 모르면 null(감춘다). 읽는 곳: /api/estimate 의 source_kind · source · venue · provider · method(문자열 또는 {kind}),
 * 없으면 시세판 칸의 source.kind.
 */
export function estimateSource(est: Estimate | Record<string, unknown> | null | undefined,
  item?: Pick<BoardItem, "source"> | null): EstimateSource | null {
  const e = (est && (est as { supported?: unknown }).supported !== false ? est : null) as Record<string, unknown> | null;
  const kindOf = (v: unknown): string | null => str(v) ?? (v && typeof v === "object" ? str((v as { kind?: unknown }).kind) : null);
  const raw = [e?.source_kind, e?.source, e?.venue, e?.provider, e?.method].map(kindOf).find(Boolean) ?? kindOf(item?.source);
  if (!raw) return null;
  const basis = str(e?.basis) ?? str(item?.source?.basis);
  const contract = str(e?.contract) ?? str(item?.source?.contract);
  const multiple = num(e?.multiple) ?? num(item?.source?.multiple);
  const r = raw.toLowerCase();
  if (r.includes("hyperliquid")) return { kind: "hyperliquid", label: "하이퍼리퀴드", detail: contract };
  if (r.includes("beta") || r.includes("index")) {
    // #1271 index_beta: basis = 지수 ETF(069500.KS = KODEX 200), multiple = 종목 베타, beta_samples = 표본 수
    const beta = num(e?.beta) ?? multiple;
    const base = basis === "069500.KS" ? "KODEX 200" : basis;
    const samples = num(e?.beta_samples);
    return { kind: "index_beta", label: "지수 베타",
      detail: [base, beta != null ? `β ${beta.toFixed(2)}` : null, samples != null ? `${samples}일 표본` : null].filter(Boolean).join(" · ") || null };
  }
  if (r === "proxy") return { kind: "proxy", label: "대용 계약", detail: basis ? `${basis} 계약` : null };
  if (r === "leveraged") return { kind: "leveraged", label: "레버리지 환산", detail: basis ? `${basis} × ${multiple ?? 1}` : null };
  if (r.includes("binance")) return { kind: "binance", label: "바이낸스", detail: contract };
  return null;
}

/** 순매수 수량(주): ±1.2억주 · ±35만주 · ±1,234주 */
export function sharesShort(v: number | null | undefined, signed = true): string {
  if (v == null || !Number.isFinite(v)) return "—";
  const abs = Math.abs(v);
  let body: string;
  if (abs >= 1e8 - 0.5e6) body = `${(abs / 1e8).toFixed(abs >= 1e9 ? 0 : 1).replace(/\.0$/, "")}억주`;
  else if (abs >= 1e4 - 0.5) body = `${Math.round(abs / 1e4).toLocaleString("ko-KR")}만주`;
  else body = `${Math.round(abs).toLocaleString("ko-KR")}주`;
  if (abs < 0.5) return "0주";
  return (v < 0 ? "-" : signed && v > 0 ? "+" : "") + body;
}

export const WHO = [
  { key: "individual", label: "개인" },
  { key: "foreign", label: "외국인" },
  { key: "institution", label: "기관" },
] as const;
export type Who = (typeof WHO)[number]["key"];

/** 표의 막대 크기: 투자자별 금액(없으면 수량)의 가장 큰 절댓값으로 나눈 0~1 */
export function barScale(days: StockInvestorDay[], by: "amount" | "qty"): Record<Who, number> {
  const out = { individual: 0, foreign: 0, institution: 0 } as Record<Who, number>;
  for (const d of days) for (const { key } of WHO) out[key] = Math.max(out[key], Math.abs(d[key]?.[by] ?? 0));
  return out;
}

/** 금액이 하나라도 있으면 금액, 아니면 수량으로 본다 */
export const investorUnit = (days: StockInvestorDay[]): "amount" | "qty" =>
  days.some((d) => WHO.some(({ key }) => d[key]?.amount != null)) ? "amount" : "qty";

/** 잠정 표시: KRX 확정(마감 + 4시간 40분) 전의 날 */
export const provisionalText = (d: Pick<StockInvestorDay, "confirmed">): string | null => (d.confirmed ? null : "잠정");

/** 최근 n일 합(금액 단위면 원, 아니면 주). 값이 하나도 없으면 null */
export function sumOf(days: StockInvestorDay[], who: Who, by: "amount" | "qty"): number | null {
  let seen = false;
  let total = 0;
  for (const d of days) {
    const v = d[who]?.[by];
    if (v == null) continue;
    seen = true;
    total += v;
  }
  return seen ? total : null;
}

/** 시간대별 칸의 고정 시각(KIS 추정가집계 5구간) — 그래프 가로축 */
export const SLOT_TIMES = ["09:30", "10:00", "11:20", "13:20", "14:30"] as const;

/**
 * 시간대별 머리 문구: 오늘이면 "오늘 · n구간", 장 전 · 휴장일이라 직전 거래일이면 "직전 거래일 11-28".
 * 구간이 비었으면 이유를 말한다.
 */
export function intradayCaption(r: Pick<StockInvestorsIntraday, "session" | "slots" | "error">, now: number): { head: string; empty: string | null; past: boolean } {
  const today = kstClock(now).date;
  const session = r.session ?? null;
  const past = !!session && session < today;
  const head = past ? `직전 거래일 ${session!.slice(5)}` : session ? `오늘 ${session.slice(5)}` : "오늘";
  if (r.error) return { head, empty: `시간대별 동향을 읽지 못했습니다 — ${r.error}`, past };
  if (!r.slots.length) {
    return { head, empty: past ? "직전 거래일 집계가 아직 없습니다." : "첫 집계(09:30) 전입니다 — 장이 열리면 30분 안에 채워집니다.", past };
  }
  return { head, empty: null, past };
}

/** SVG 선 좌표: 09:00 의 0 에서 시작해 받은 구간까지. 세로는 두 투자자 모두의 절댓값 최대로 맞춘다 */
export function flowPath(slots: StockInvestorsIntraday["slots"], who: "foreign" | "institution", w: number, h: number, pad = 6): string {
  const xs = [0, ...SLOT_TIMES.map((_, i) => i + 1)];
  const top = Math.max(1, ...slots.flatMap((s) => [Math.abs(s.foreign ?? 0), Math.abs(s.institution ?? 0)]));
  const x = (i: number) => pad + (i / (xs.length - 1)) * (w - pad * 2);
  const y = (v: number) => h / 2 - (v / top) * (h / 2 - pad);
  const pts: string[] = [`${x(0).toFixed(1)},${y(0).toFixed(1)}`];
  for (const s of slots) {
    const i = SLOT_TIMES.indexOf(s.time as (typeof SLOT_TIMES)[number]);
    const v = s[who];
    if (i < 0 || v == null) continue;
    pts.push(`${x(i + 1).toFixed(1)},${y(v).toFixed(1)}`);
  }
  return `M${pts.join(" L")}`;
}
