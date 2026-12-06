import type { ReactNode } from "react";
import type { ChartPattern, ChartReadRef, FibLevel, Fibonacci, OutlookPeriodId, Plan, RunOutlook, SrLevel, SupportResistance, Trendline, VolumeProfile } from "../../types";
import { type IChartApi, type ISeriesApi, type ISeriesMarkersPluginApi, type Time } from "lightweight-charts";
import { type CandleInterval, type Candles, type LineAlertInterval, type OscReading, type ReviewRow } from "../../api";
import { price } from "../../format";
import { withAlpha } from "../chartBands";
import { type MaOn } from "../chartIndicators";
import type { WeeklyDrawdownObservation } from "../../weeklyDrawdownTypes";

export type WeeklyPriceLine = { price: number; title: string; overlap: boolean };
export const WEEKLY_LEVELS = [
  ["bollinger", "연구 BB 하단"],
  ["channel", "연구 채널 하단"],
  ["fib", "연구 2.618"],
] as const;

export function weeklyPriceLines(observation: WeeklyDrawdownObservation | undefined): WeeklyPriceLine[] {
  if (observation?.status !== "available" || observation.week.candle !== "closed"
      || !observation.week.start || !observation.week.source) return [];

  const lines = new Map<string, WeeklyPriceLine>();
  const add = (value: number | null, title: string, overlap = false) => {
    if (value === null || !Number.isFinite(value) || value <= 0) return;
    const key = value.toFixed(2);
    if (overlap || !lines.has(key)) lines.set(key, { price: value, title, overlap });
  };
  for (const [key, title] of WEEKLY_LEVELS) {
    if (observation.evidence[key].state !== "missing") add(observation.evidence[key].value, title);
  }
  const { state, low, high } = observation.overlap;
  if (state === "overlap" && low !== null && high !== null
      && Number.isFinite(low) && Number.isFinite(high) && low > 0 && low <= high) {
    if (low.toFixed(2) === high.toFixed(2)) add(low, "연구 겹침", true);
    else {
      add(low, "연구 겹침 하단", true);
      add(high, "연구 겹침 상단", true);
    }
  }
  return [...lines.values()];
}

export type Interval = Exclude<CandleInterval, "1m"> | LineAlertInterval;
export const INTERVALS: { iv: Interval; label: string; count: number }[] = [
  // 분봉은 야후 보관 한도 안에서(5 · 15 · 30분 60일, 1 · 4시간 730일), 일봉 이상은 백엔드 최대 500개 안에서.
  { iv: "5m", label: "5분", count: 300 },
  { iv: "15m", label: "15분", count: 300 },
  { iv: "30m", label: "30분", count: 300 },
  { iv: "60m", label: "1시간", count: 300 },
  { iv: "240m", label: "4시간", count: 250 },
  { iv: "1d", label: "일", count: 130 },
  { iv: "1w", label: "주", count: 104 },
  { iv: "1M", label: "월", count: 120 },
  { iv: "1y", label: "년", count: 30 },
];
export const ALERT_INTERVALS: Record<LineAlertInterval, { iv: LineAlertInterval; label: string; count: number }> = {
  // Read the whole bounded source window before deciding whether an older alert has its candle.
  "10m": { iv: "10m", label: "10분", count: 820 },
  "120m": { iv: "120m", label: "2시간", count: 820 },
};
export const INTRADAY = new Set<Interval>(["5m", "10m", "15m", "30m", "60m", "120m", "240m"]);
// 주 · 월 · 년봉은 몇 배씩 오른 긴 기간이라 로그 눈금 — 0 근처에서 시작해도 축이 음수로 내려가지 않는다.
export const LOG_SCALE = new Set<Interval>(["1w", "1M", "1y"]);
export const CONFIG = Object.fromEntries([...INTERVALS, ...Object.values(ALERT_INTERVALS)].map(i => [i.iv, i])) as
  Record<Interval, (typeof INTERVALS)[number]>;
export const LABEL = Object.fromEntries(Object.values(CONFIG).map(i => [i.iv, i.label])) as Record<Interval, string>;
// #206 왼쪽 끝까지 끌면 과거 봉을 두 배씩 더 받는다 — 백엔드 최대(prices.MAX_COUNT)까지.
export const MAX_BARS = 2000;
// 보이는 범위의 왼쪽 끝이 첫 봉에서 이만큼 안쪽이면 더 받는다
export const OLDER_EDGE = 5;
// #1265 사람이 보이는 범위를 바꾸는 입력(끌기 · 휠 · 터치) — 이것이 있은 뒤에만 과거 봉을 더 받는다
export const USER_MOVES = ["pointerdown", "wheel", "touchstart"] as const;

export type Show = { long: boolean; levels: boolean; pb: boolean; sr: boolean; all: boolean; vp: boolean; trend: boolean; pattern: boolean; proj: boolean; fib: boolean; fills: boolean; analysis: boolean; rsi: boolean; opt: boolean; stoch: boolean; bb: boolean; osc: boolean; bz: boolean; entry: boolean; gaps: boolean; ma: boolean; chan: boolean; ltrend: boolean };
export const SHOW_LABEL: Record<keyof Show, string> = {
  levels: "타점선", pb: "플레이북", sr: "지지 · 저항", all: "모든 지지 · 저항", vp: "매물대", trend: "추세선", pattern: "삼각수렴 · 쐐기", proj: "예상도", fib: "피보나치", fills: "매수 · 매도", analysis: "분석일", rsi: "RSI",
  opt: "옵션 벽 · 맥스 페인",
  bz: "인생 타점 줍줍",
  entry: "지금 타점(최적)",
  gaps: "안 메운 갭 · 메움 확률",
  chan: "평행 채널(분봉 · 일봉)",
  ltrend: "짧은 추세선 · 이탈 표시",
  long: "긴 추세선(일봉 · 몇 달)",
  stoch: "스토캐스틱", bb: "볼린저밴드(20)", osc: "과열 · 침체 표시",
  ma: "이동평균(5 · 20 · 60 · 120)",
};
// #158 옵션 벽: 미국 상장 종목만(Cboe), 현재가에서 이 범위 안의 벽만 그린다(멀리 있는 벽이 가격 축을 늘이지 않게)
export const US_TICKER = /^[A-Z]{1,6}(?:[.-][A-Z])?$/;
export const WALL_RANGE = 0.15;
export const WALLS_SHOWN = 2;
// #98: 지지 · 저항은 가까운 3개씩만, 피보나치는 켤 때만 — 차트가 선으로 덮이지 않게
export const DEFAULT_SHOW: Show = { long: true, levels: true, pb: true, sr: true, all: false, vp: true, trend: true, pattern: false, proj: false, fib: false, fills: true, analysis: true, rsi: true, opt: true, stoch: true, bb: false, osc: true, bz: true, entry: true, gaps: true, ma: true, chan: true, ltrend: true };
// #298 표시 묶음: 가격 칸 위의 선 · 표시만 한 번에 바꾼다(RSI · 스토캐스틱 칸 · #550 이동평균은 그대로). 체크를 손으로 바꾸면 "직접".
// #313 "타점 보기" = 지금가 기준 최적 타점 + 분석 타점선 · 체결 · 분석일만(처음 여는 사람의 기본)
export type Preset = "entry" | "sr" | "trend" | "all" | "custom";
export const PRESET_LABEL: Record<Preset, string> = { entry: "타점 보기", sr: "지지·저항만", trend: "추세·패턴", all: "전부", custom: "직접" };
export const OVERLAYS: (keyof Show)[] = ["levels", "pb", "sr", "all", "vp", "trend", "pattern", "proj", "fib", "fills", "analysis", "opt", "bb", "osc", "bz", "entry", "gaps", "chan", "ltrend", "long"];
export const PRESET_ON: Record<Exclude<Preset, "custom">, (keyof Show)[]> = {
  // #701 긴 추세선은 몇 달 동안 지켜진 선이라 어느 묶음에서나(타점 · 지지저항 · 추세) 보인다
  entry: ["entry", "levels", "fills", "analysis", "gaps", "long"],
  sr: ["sr", "vp", "gaps", "long"],
  trend: ["sr", "trend", "pattern", "fib", "chan", "ltrend", "long"],
  all: OVERLAYS,
};
export function applyPreset(show: Show, p: Exclude<Preset, "custom">): Show {
  const out = { ...show };
  for (const k of OVERLAYS) out[k] = PRESET_ON[p].includes(k);
  return out;
}
export const NEAR_LEVELS = 3;
/**
 * #672 초보 모드 — 가격 칸에는 설명에 나온 선만: 채널 · 짧은 추세선(설명에 나온 것만, beginnerLines) · 이동평균 20.
 * 갭 · 삼각수렴은 설명에 나올 때만. 분석 타점선 · 내 체결 · 분석일은 그대로(그 화면의 주인공).
 * RSI · 스토캐스틱 · 볼린저밴드는 고른 대로 둔다 — 봉과 같은 응답에 실려 바꾸면 차트를 새로 만들어야 해서,
 * 켜고 끌 때마다 보던 자리가 풀리고 지운 차트에 예약된 그리기가 돈다.
 */
export function beginnerShow(s: Show, kinds: Set<ChartReadRef["kind"]>): Show {
  return { ...s, pb: false, sr: false, all: false, vp: false, trend: false, pattern: kinds.has("pattern"), proj: false, fib: false,
    opt: false, osc: false, bz: false, entry: false, gaps: kinds.has("gap"), ma: true,
    chan: kinds.has("channel"), ltrend: kinds.has("trendline") };
}
export const BEGINNER_MA: MaOn = { 5: false, 20: true, 60: false, 120: false };
/** 강조할 때 나머지 선을 흐리게 — 8자리 색(#rrggbbaa)은 알파를 갈아 끼운다 */
export const faded = (c: string) => withAlpha(/^#[0-9a-f]{8}$/i.test(c) ? c.slice(0, 7) : c, 0.18);
/** RSI 패널 높이 — 낮은 화면(가로 모드 · 크게 보기)에서 가격 패널을 누르지 않게 차트 높이에 비례 */
// #1217 휴대폰 폭(600px 미만)은 아래 패널 몫을 줄여 가격 패널을 먼저 지킨다
export const rsiHeight = (el: HTMLElement) => Math.round(Math.min(110, Math.max(56, el.clientHeight * (el.clientWidth < 600 ? 0.15 : 0.22))));
/**
 * #1217 아래 패널(RSI · 스토캐스틱)을 같은 높이로, 나머지는 가격 패널에. lightweight-charts 의 pane.setHeight 는 바뀐 만큼을
 * 다른 패널 모두에서 나눠 빼서, RSI 다음 스토캐스틱을 맞추면 RSI 가 다시 줄었다 — 비율(stretch factor)을 한꺼번에 정한다.
 */
export function sizePanes(chart: IChartApi, el: HTMLElement) {
  const panes = chart.panes();
  if (panes.length < 2) return;
  const osc = rsiHeight(el);
  panes[0].setStretchFactor(Math.max(osc, el.clientHeight - 28 - osc * (panes.length - 1)));
  for (const pane of panes.slice(1)) pane.setStretchFactor(osc);
}

// 주기 · 표시 선택은 이 브라우저에 기억한다(사생활 모드 · 막힌 저장소에서도 화면은 그대로 동작).
export const PREFS_KEY = "desk.priceChart.v2";
export const OLD_PREFS_KEY = "desk.priceChart.v1";   // #98 전 — 피보나치는 기본 꺼짐으로 바뀌어 옮기지 않는다
export function loadPrefs(): { interval: Interval; show: Show; preset: Preset; custom: Show } {
  try {
    const stored = localStorage.getItem(PREFS_KEY);
    if (stored == null && localStorage.getItem(OLD_PREFS_KEY) == null) {
      return { interval: "1d", show: applyPreset({ ...DEFAULT_SHOW }, "entry"), preset: "entry", custom: { ...DEFAULT_SHOW } };
    }
    const raw = JSON.parse(stored ?? localStorage.getItem(OLD_PREFS_KEY) ?? "{}");
    if (stored == null && raw.show) delete raw.show.fib;
    const interval = INTERVALS.some((i) => i.iv === raw.interval) ? (raw.interval as Interval) : "1d";
    const show = { ...DEFAULT_SHOW };
    for (const k of Object.keys(DEFAULT_SHOW) as (keyof Show)[]) if (typeof raw.show?.[k] === "boolean") show[k] = raw.show[k];
    const preset: Preset = raw.preset in PRESET_LABEL ? raw.preset : "custom";
    // #313 저장된 설정에 entry 가 없으면(이 기능 전) 고른 묶음을 따른다 — 버튼과 화면이 어긋나지 않게
    if (typeof raw.show?.entry !== "boolean") show.entry = preset !== "custom" && PRESET_ON[preset].includes("entry");
    // #466 갭 표시가 생기기 전 설정: 고른 묶음을 따르고, "직접" 이면 켠다
    if (typeof raw.show?.gaps !== "boolean") show.gaps = preset === "custom" || PRESET_ON[preset].includes("gaps");
    // #612 평행 채널 · 짧은 추세선이 생기기 전 설정: 고른 묶음을 따르고, "직접" 이면 켠다
    for (const k of ["chan", "ltrend", "long"] as const) if (typeof raw.show?.[k] !== "boolean") show[k] = preset === "custom" || PRESET_ON[preset].includes(k);
    const custom = { ...show };
    for (const k of Object.keys(DEFAULT_SHOW) as (keyof Show)[]) if (typeof raw.custom?.[k] === "boolean") custom[k] = raw.custom[k];
    if (typeof raw.custom?.entry !== "boolean") custom.entry = false;
    return { interval, show, preset, custom };
  } catch {
    return { interval: "1d", show: applyPreset({ ...DEFAULT_SHOW }, "entry"), preset: "entry" as Preset, custom: { ...DEFAULT_SHOW } };
  }
}
export function savePrefs(interval: Interval, show: Show, preset: Preset, custom: Show) {
  try {
    localStorage.setItem(PREFS_KEY, JSON.stringify({ interval, show, preset, custom }));
  } catch {
    /* 저장소가 막혀 있으면 기억만 못 한다 */
  }
}

// 마지막 종가에서 이만큼 넘게 떨어진 계획선(분할 전 옛 분석 등)은 축 범위 계산에서 뺀다 — 봉이 납작해지지 않게.
export const AUTOSCALE_MAX_GAP = 0.5;
// #560 전망 기준가와 분석일 종가가 이만큼 넘게 다르면 원뿔을 그리지 않는다
export const OUTLOOK_FAR = 0.2;

/** 체결이 든 봉 — 분봉은 체결 시각이 든 봉(장 전 · 시간외는 그날 첫 봉, 그날 봉이 없으면 null), 일봉 이상은 그 거래일이 든 봉. */
export function fillBar(f: ReviewRow, rows: { key: Key; day?: string }[], intraday: boolean, ticker: string): Key | null {
  const keys = rows.map((r) => r.key);
  const fillOn = marketDay(f.filled_at, ticker);
  const at = barFor(keys, intraday ? kstStamp(f.filled_at) : fillOn);
  if (at == null) return null;
  if (intraday && rows.find((r) => r.key === at)?.day !== fillOn) return rows.find((r) => r.day === fillOn)?.key ?? null;
  return at;
}

export const isKorean = (ticker: string) => /\.(KS|KQ)$/i.test(ticker);
export const baseCode = (ticker: string) => ticker.split(".")[0].toUpperCase();
export const KST_SEC = 9 * 3600;

/** 봉 시각(UTC) → 한국 날짜. 국장 자정(KST) · 미장 자정(ET) 모두 그 거래일 날짜가 된다. */
export function kstDay(iso: string): string {
  return new Date(new Date(iso).getTime() + KST_SEC * 1000).toISOString().slice(0, 10);
}

export const ET_DAY = new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit" });

/** 어떤 시각이 그 종목의 몇 일 거래인지. 미장 정규장은 KST 로 자정을 넘기므로 뉴욕 날짜로 본다. */
export function marketDay(iso: string, ticker: string): string {
  return isKorean(ticker) ? kstDay(iso) : ET_DAY.format(new Date(iso));
}

/** 분봉 시간축 값 — 차트는 UTC 로 그리므로 9시간을 더해 눈금 · 십자선이 한국 시각으로 보이게 한다. */
export function kstStamp(iso: string): number {
  return Math.floor(new Date(iso).getTime() / 1000) + KST_SEC;
}

export type Key = string | number; // 일봉 이상: "YYYY-MM-DD", 분봉: 한국 시각 초
export type Row = { key: Key; day: string; bar: Candles["bars"][number] };

/** 봉을 시간축 값으로 — 같은 값은 마지막 봉만 남기고 오름차순(야후가 진행 중 봉을 덧붙여도 setData 가 throw 하지 않게). */
export function toRows(bars: Candles["bars"], intraday: boolean, ticker: string): Row[] {
  const byKey = new Map<Key, Row>();
  for (const bar of bars) {
    const key = intraday ? kstStamp(bar.at) : kstDay(bar.at);
    byKey.set(key, { key, day: intraday ? marketDay(bar.at, ticker) : (key as string), bar });
  }
  return [...byKey.values()].sort((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
}

/** 그 시점이 들어가는 봉(그 시점 이하의 마지막 봉). 차트 앞이면 null. */
/** #206 과열 · 침체 판정의 이름과 극단 마커 문구 */
export const OSC_ZONE: Record<"hot" | "cold" | "neutral", string> = { hot: "위험 구간(과열)", cold: "바닥권(침체)", neutral: "중립" };
export const pct = (x: number | undefined | null) => (x == null ? "" : `${x > 0 ? "+" : ""}${(x * 100).toFixed(0)}%`);
export function oscLine(r: OscReading | null | undefined, label: string): string | null {
  if (!r || !r.zone) return null;
  return `${label} ${OSC_ZONE[r.zone]}${r.reason ? ` — ${r.reason}` : ""}`;
}

export function barFor(keys: Key[], at: Key): Key | null {
  let hit: Key | null = null;
  for (const k of keys) {
    if (k <= at) hit = k;
    else break;
  }
  return hit;
}

// #438 방향 전망 보기 · 기간 — 이 브라우저에 기억(기본 켜짐 · 1개월)
export const OUTLOOK_KEY = "desk.chart.outlook";
export type OutlookPrefs = { on: boolean; period: OutlookPeriodId };
export function loadOutlookPrefs(): OutlookPrefs {
  try {
    const raw = JSON.parse(localStorage.getItem(OUTLOOK_KEY) ?? "{}");
    return { on: raw.on !== false, period: raw.period === "1w" ? "1w" : "1m" };
  } catch {
    return { on: true, period: "1m" };
  }
}
export function saveOutlookPrefs(p: OutlookPrefs) {
  try {
    localStorage.setItem(OUTLOOK_KEY, JSON.stringify(p));
  } catch {
    /* 저장 못 해도 이번 화면은 그대로 */
  }
}


export type SrMode = "plan" | "now";
export const SR_LABEL: Record<SrMode, string> = { plan: "분석 당시", now: "지금" };
export const TF_LABEL: Record<SrLevel["timeframe"], string> = { "1d": "일봉", "1w": "주봉" };
/** 추세선의 봉 주기 — 분봉 지평이면 5m · 60m 도 온다. */
export function tfLabel(tf: string): string {
  if (tf in TF_LABEL) return TF_LABEL[tf as SrLevel["timeframe"]];
  const m = /^(\d+)m$/.exec(tf);
  return m ? `${m[1]}분봉` : tf;
}
export const TREND_NAME: Record<Trendline["kind"], string> = { support: "상승 지지선", resistance: "하락 저항선" };
export const TREND_STATE: Record<Trendline["state"], string> = { intact: "유지", testing: "시험 중", broken: "이탈" };
export const PATTERN_STATE: Record<ChartPattern["state"], string> = { converging: "수렴 중", broke_up: "위로 이탈", broke_down: "아래로 이탈" };
export const TEXTBOOK: Record<ChartPattern["expected"], string> = { up: "위", down: "아래", none: "정해진 쪽 없음" };
/** #297 측정 한 줄: 검증 구간이 무작위로 섞은 가격과 다른지 */
export function patternRecord(p: ChartPattern): string {
  const s = p.stats;
  if (!s) return "이 주기는 과거 측정이 없습니다 — 선으로만 보세요.";
  const v = s.valid, b = s.null;
  const head = v?.expected_pct != null && b?.expected_pct != null
    ? `과거 검증 ${v.n}건 중 교과서 방향(${TEXTBOOK[p.expected]}) 이탈 ${v.expected_pct}% · 무작위로 섞은 가격 ${b.expected_pct}%`
    : `과거 ${s.n}건 측정`;
  const verdict = s.verdict === "edge" ? `→ 우위 있음(${s.edge_pct && s.edge_pct > 0 ? "+" : ""}${s.edge_pct}%p)`
    : s.verdict === "unstable" ? "→ 학습 · 검증 구간이 엇갈려 믿기 어려움"
      : "→ 무작위와 차이 없음: 방향 근거가 아니라 지지 · 저항선으로만";
  return `${head} ${verdict}`;
}
export const signed = (v: number) => `${v > 0 ? "+" : ""}${v}`;

/**
 * 추세선의 그 시각 가격. 선은 로그 가격에서 직선이라 앵커 · 끝 세 점 사이를 로그로 시간 비례해 잇는다 —
 * 보는 차트 주기(주봉 · 분봉)가 선을 그은 주기와 달라도 같은 자리에 놓인다.
 */
export function lineAt(t: Trendline, ms: number): number {
  const pts = [...t.anchors, t.end]
    .map((p) => ({ ms: Date.parse(p.at), lp: Math.log(p.price) }))
    .sort((a, b) => a.ms - b.ms);
  let [a, b] = [pts[0], pts[1]];
  for (let i = 1; i < pts.length - 1; i++) if (ms > pts[i].ms) [a, b] = [pts[i], pts[i + 1]];
  if (b.ms === a.ms) return Math.exp(b.lp);
  return Math.exp(a.lp + ((b.lp - a.lp) * (ms - a.ms)) / (b.ms - a.ms));
}

/** 분봉 주기(1m · 5m · 60m …) — 1M(월봉)과 구별 */
export const isIntradayTf = (tf: string) => /^\d+m$/.test(tf);

export type Hover = { x: number; y: number; key: string } & (
  | { type: "sr"; level: SrLevel }
  | { type: "trend"; line: Trendline; here: number }
  | { type: "fib"; level: FibLevel; fib: Fibonacci }
  | { type: "vp"; vp: VolumeProfile }
);

/** 지지 · 저항은 그 계산의 기준가 위 · 아래로 나뉜다 — 어느 가격 기준인지 같이 적는다. */
export function srNote(mode: SrMode, src: Partial<SupportResistance> | null): string {
  const ref = src?.reference_price != null ? price(src.reference_price) : null;
  const kind = src?.reference === "live" ? "실시간가" : "종가";
  const day = src?.as_of ? ` · ${kstDay(src.as_of)}` : "";
  const base = ref ? `기준가 ${ref}(${kind}${day}) 아래는 지지, 위는 저항` : "기준가 아래는 지지, 위는 저항";
  return mode === "plan"
    ? `분석할 때 에이전트가 받은 구역 — ${base}. 지금 가격과는 위아래가 다를 수 있습니다. 가격 기록의 계산이지 예측이 아닙니다.`
    : `지금 봉 기준 — ${base}. 가격 기록의 계산이지 예측이 아닙니다.`;
}

export const TIP_W = 260;
/** 툴팁을 차트 상자 안에 — 오른쪽 끝에선 왼쪽으로, 위쪽 끝에선 선 아래로. */
export function tipPosition(h: { x: number; y: number }, el: HTMLDivElement | null): { left: number; top: number } {
  const width = el?.clientWidth ?? TIP_W + 8;
  const left = Math.min(Math.max(4, h.x - TIP_W / 2), Math.max(4, width - TIP_W - 4));
  const top = h.y > 80 ? h.y - 72 : h.y + 12;
  return { left, top };
}

export type Drawn = {
  chart: IChartApi;
  series: ISeriesApi<"Candlestick">;
  volume: ISeriesApi<"Histogram">;
  rsi: ISeriesApi<"Line"> | null;
  /** #206 스토캐스틱 %K (아래 패널) */
  stoch: ISeriesApi<"Line"> | null;
  markers: ISeriesMarkersPluginApi<Time>;
  rows: Row[];
  ticker: string;
  source: string | null;
  intraday: boolean;
  /** 그린 봉 주기 — 같은 주기의 추세선은 봉 순서로 */
  interval: Interval;
  lastClose: number;
  /** chart.remove() 뒤에는 false — 지운 차트에 선을 지우면 다시 그리기가 예약돼 throw 한다.
   * #983 effect 는 정리뿐 아니라 시작할 때도 본다: 봉이 바뀌는 커밋에서 차트 effect 가 옛 차트를 지운 뒤, deps 가 함께 바뀐 다른 effect 가
   * 아직 옛 `drawn` 으로 다시 돌며 선 · 시리즈 · 띠를 붙이면 지운 차트에 그리기가 예약돼 "Object is disposed" 가 난다. */
  alive: { current: boolean };
};

/** #1217 차트 왼쪽 위 OHLC 줄이 덮는 칸(차트 상자 기준 CSS px) — 글자가 있는 자식들의 오른쪽 · 아래 끝 */
export function ohlcEdge(el: HTMLElement | null): { right: number; bottom: number } | null {
  const host = el?.parentElement;
  if (!el || !host || !el.childElementCount) return null;
  const origin = host.getBoundingClientRect();
  let right = 0, bottom = 0;
  for (const c of el.children) {
    const r = c.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    right = Math.max(right, r.right - origin.left);
    bottom = Math.max(bottom, r.bottom - origin.top);
  }
  return right > 0 ? { right, bottom } : null;
}

export const ohlc = (b: Row["bar"]) => ({ open: b.open, high: b.high, low: b.low, close: b.close });
export type ShownTail = { drawn: Drawn; bar: Row["bar"]; source: string | null };
/** 봉 한 칸(초) — 실시간 값이 이보다 오래 끊겼다 오면(가린 탭 · 화면 밖) 그 사이 봉이 빠지므로 봉을 다시 받는다 */
export const STEP_SEC: Record<Interval, number> = {
  "5m": 300, "10m": 600, "15m": 900, "30m": 1800, "60m": 3600, "120m": 7200, "240m": 14400, "1d": 86400, "1w": 7 * 86400, "1M": 28 * 86400, "1y": 365 * 86400,
};

/** 계획의 진입 · 손절 · 목표 말고 더 그을 가로선(관망 계획의 롱 · 숏 진입 조건 등, #68). */
export interface ExtraLine {
  price: number;
  label: string;
  color: string;
  dashed?: boolean;
}


export interface ChartProps {
  ticker: string;
  tradeDate: string;
  plan: Plan | null;
  /** 머리글 이름(기본 "가격 차트") — 분석 결과 차트가 본주 · 레버리지를 구분한다. */
  title?: string;
  extraLines?: ExtraLine[];
  /** 처음 봉 주기 — 분석 결과 차트는 계획의 시간축에 맞춘다. 없으면 마지막으로 고른 주기. */
  initialInterval?: Interval;
  /** 차트 아래 지지 · 저항 · 추세선 · 피보나치 글 목록. 분석 화면(#99)은 근거 탭에 따로 보여 주고 끈다. */
  lists?: boolean;
  /** 크게 보기(#97)로 연다 — 차트 주소(#/chart/…) 화면. */
  startExpanded?: boolean;
  /** 크게 보기를 닫을 때(차트 주소 화면은 이전 화면으로 돌아간다). 없으면 카드로 접힌다. */
  onClose?: () => void;
  /** 머리줄 아래 한 줄 안내(차트 주소 화면: 분석 기록을 못 찾았을 때 등). */
  notice?: string;
  /** #539 머리줄 아래 자리(차트 주소 화면: 상세 분석 시작 · 최근 분석 보기) — 크게 보기 안에서도 보인다 */
  banner?: ReactNode;
  /** #220 봉 주기를 바꿀 때마다 — 차트 탭이 주소(iv=)를 맞춘다 */
  onIntervalChange?: (interval: Interval) => void;
  /** #440 가격 사다리에서 고른 가격 — 같은 가격에 굵은 강조선을 잠깐 긋는다 */
  highlight?: number | null;
  includeHighlightInScale?: boolean;
  lineAlert?: { interval: LineAlertInterval; at: string | null; fallbackHref: string; fallbackLabel: string };
  /** #438 run 의 1주 · 1개월 방향 전망 — 일봉에서 마지막 봉 오른쪽에 원뿔 · 경로를 그리고 아래에 한 줄 요약 */
  outlook?: RunOutlook | null;
  /** #466 진입 · 손절 · 목표 선 제목 · 색(시나리오 · 근거 한 단어) — 없으면 "진입" · "손절" · "목표" */
  planLabels?: Partial<Record<"entry_price" | "stop_loss" | "price_target", { title: string; color?: string }>>;
  /** #466 계획선(진입 · 손절 · 목표 · extraLines) 가까이를 누르면 그 선의 가격 — 해설 패널이 근거를 펼친다 */
  onLineClick?: (price: number) => void;
  /**
   * #531 추세선을 누르면 그 선(빈 곳 · Esc 면 null) — 주면 바깥(분석 화면 오른쪽 자리)이 선 카드를 그리고 trendPick 으로 고른 선을 알려 준다.
   * 없으면 차트가 제 아래에 카드를 그린다(큰 차트 화면).
   */
  trendPick?: string | null;
  /** when: 그 선 값의 기준("지금" · "분석 당시") — 카드가 같은 기준으로 말하게 */
  onTrendPick?: (line: Trendline | null, when?: string) => void;
  /** #632 · #672 '지금 이 차트 읽기' 칸(차트만 분석 /api/chart-read · 번호 표식 · 초보 모드)을 둔다 — 큰 차트 · 차트 탭 */
  readable?: boolean;
  /** 그 칸을 켜고 연다(#/chart/…?read=1 — 분석 결과의 "차트만 다시 보기") */
  readOpen?: boolean;

}

/** 기본값을 채운 props — 훅과 화면 조각이 같은 이름으로 받는다 */
export type ChartCtxProps = Omit<ChartProps, "lists" | "startExpanded" | "highlight" | "includeHighlightInScale" | "outlook" | "readable" | "readOpen"> & { [K in "lists" | "startExpanded" | "highlight" | "includeHighlightInScale" | "outlook" | "readable" | "readOpen"]-?: Exclude<ChartProps[K], undefined> };

export function chartCtxProps(props: ChartProps): ChartCtxProps {
  const { lists = true, startExpanded = false, highlight = null, includeHighlightInScale = false, outlook = null, readable = false, readOpen = false } = props;
  return { ...props, lists, startExpanded, highlight, includeHighlightInScale, outlook, readable, readOpen };
}

export const patternKey = (p: ChartPattern) => `${p.kind}-${p.timeframe}-${p.upper.from.at}`;
