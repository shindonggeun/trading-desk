import type { LineTf } from "./types";

/** #612 평행 채널 · 짧은 추세선(#611)을 그리는 시간봉 — 차트 주기 이름 그대로(60m · 240m) */
export const LINE_TFS: readonly LineTf[] = ["5m", "15m", "60m", "240m", "1d"];
export const isLineTf = (iv: string): iv is LineTf => (LINE_TFS as readonly string[]).includes(iv);
