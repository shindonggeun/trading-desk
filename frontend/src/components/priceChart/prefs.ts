import type { CandleInterval, LineAlertInterval } from "../../api";
import { isLineTf } from "../../lineTfs";

/**
 * #1342 차트의 주기 · 표시 기억과 첫 그리기 요청을 만드는 순수 함수 — 무거운 차트 코드 없이 읽힌다.
 * 차트 훅(useChartFeeds · useChartFetch · useChartLayers · useReadingState)과 경로 진입 미리 받기(chartPrefetch.ts)가
 * 같은 함수로 요청을 만들어야 미리 받은 응답을 이어받는다(쿼리가 어긋나면 미리 받기는 낭비 요청이 된다).
 * model.ts 가 그대로 다시 내보낸다.
 */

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
  "30m": { iv: "30m", label: "30분", count: 820 },
  "120m": { iv: "120m", label: "2시간", count: 820 },
};
// 30분은 양쪽에 있다 — 여기서는 일반 차트의 값을 쓰고, 알림 봉은 barsWanted 가 고른다
export const CONFIG = Object.fromEntries([...Object.values(ALERT_INTERVALS), ...INTERVALS].map(i => [i.iv, i])) as
  Record<Interval, (typeof INTERVALS)[number]>;
// #206 왼쪽 끝까지 끌면 과거 봉을 두 배씩 더 받는다 — 백엔드 최대(prices.MAX_COUNT)까지.
export const MAX_BARS = 2000;
export type Show = { long: boolean; levels: boolean; pb: boolean; sr: boolean; all: boolean; vp: boolean; trend: boolean; pattern: boolean; proj: boolean; fib: boolean; fills: boolean; analysis: boolean; rsi: boolean; opt: boolean; stoch: boolean; bb: boolean; osc: boolean; bz: boolean; entry: boolean; gaps: boolean; ma: boolean; chan: boolean; ltrend: boolean };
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

/** 봉과 같은 응답에 싣는 지표(useChartFetch 의 candles 요청) */
export const candleIndicators = (show: Pick<Show, "rsi" | "stoch" | "bb">): string[] =>
  [...(show.rsi ? ["rsi"] : []), ...(show.stoch ? ["stoch"] : []), ...(show.bb ? ["bb20"] : [])];
/** 받을 봉 수 — 과거 봉을 더 받을 때마다(times) 두 배씩, 백엔드 최대까지 */
export const barsWanted = (interval: Interval, times: number, alertFrame = false) =>
  Math.min((alertFrame ? ALERT_INTERVALS[interval as LineAlertInterval] : CONFIG[interval]).count * times, MAX_BARS);
/** 지지 · 저항 계열(선 · 매물대 · 패턴 · 피보나치) 중 하나라도 켰다 */
export const srWanted = (show: Show) => show.sr || show.trend || show.pattern || show.fib || show.vp;
/** 지금 레벨(/api/levels) 요청 — #466 갭 상자도 지금 레벨 응답의 gaps 를 쓴다 */
export const levelsWanted = (show: Show, mode: "plan" | "now") => (srWanted(show) && mode === "now") || show.gaps;
/** #612 평행 채널 · 짧은 추세선(/api/lines) 요청 — 알림 봉(확정 봉) 차트는 다른 봉 경로라 받지 않는다 */
export const linesWanted = (show: Show, interval: Interval, alertFrame: boolean) =>
  !alertFrame && (show.chan || show.ltrend || (show.long && interval === "1d")) && isLineTf(interval);
/** 주소의 interval= 이 고를 수 있는 봉 주기면 그것(알림에만 있는 봉 주기 10m · 120m 는 빼고) — ChartView 와 미리 받기가 같이 쓴다 */
export const askedInterval = (raw: string | null): Interval | undefined => INTERVALS.find((i) => i.iv === raw)?.iv;
/** 차트 읽기 칸 기억에 주소의 read=1(readOpen)을 얹는다 — useReadingState 와 미리 받기가 같이 쓴다 */
export const startReadPrefs = <P extends { on: boolean }>(p: P, readOpen: boolean): P => (readOpen ? { ...p, on: true } : p);
