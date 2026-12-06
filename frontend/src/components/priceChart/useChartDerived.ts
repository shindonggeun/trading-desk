import { useCallback, useMemo } from "react";
import { stopInsideZone } from "../chartBands";
import { levelsContradict } from "../../listLevels";
import { type DrawingQuote } from "../ChartDrawingPanel";
import { byStamp, evidencePractice } from "../../trendFollow";
import type { DrawingPractice } from "../chartDrawingPractice";
import { sameTicker } from "../../ticker";
import { AUTOSCALE_MAX_GAP, fillBar, isKorean, oscLine, type ChartCtxProps } from "./model";
import type { useChartFeeds } from "./useChartFeeds";
import type { useReadingState } from "./useReadingState";
import type { useReadOverlays } from "./useReadOverlays";
import type { useChartLayers } from "./useChartLayers";

type Ctx = Pick<ChartCtxProps, "ticker" | "plan" | "extraLines"> &
  Pick<ReturnType<typeof useReadingState>, "interval" | "show"> &
  Pick<ReturnType<typeof useChartFeeds>, "drawn" | "drawingQuote" | "candles" | "osc" | "fills" | "setPickedFill"> &
  Pick<ReturnType<typeof useReadOverlays>, "box" | "trendObservation" | "setTrendPractice" | "trendPractice"> &
  Pick<ReturnType<typeof useChartLayers>, "sr">;

export function useChartDerived(c: Ctx) {
  const { ticker, drawn, interval, drawingQuote, box, trendObservation, setTrendPractice, trendPractice, plan, extraLines, show, sr, candles, osc, fills, setPickedFill } = c;
  const currency = isKorean(ticker) ? "원" : "달러";
  const drawingChart = drawn?.interval === interval && sameTicker(ticker, drawn.ticker) ? drawn : null;
  const product = drawingChart?.ticker ?? ticker;
  const drawingUnit = /^\^|^(?:NQ|ES|YM|RTY|MNQ|MES|MYM|M2K)=F$|^(?:NAS100|US100)$/i.test(product)
    ? "포인트" : isKorean(product) ? "원" : "달러";
  const drawingCandles = useMemo(() => drawingChart?.rows.map(({ key, bar: { at, open, high, low, close } }) => ({
    time: key, stamp: at, open, high, low, close,
  })) ?? [], [drawingChart]);
  const readDrawingQuote = useCallback((): DrawingQuote | null => {
    if (!drawingChart) return null;
    if (drawingQuote.current?.drawn === drawingChart) return drawingQuote.current.quote;
    return { price: drawingChart.lastClose, label: "최근 봉 종가", observedAt: drawingCandles.at(-1)?.stamp };
  }, [drawingChart, drawingCandles]);
  const focusDrawingChart = useCallback(() => box.current?.focus({ preventScroll: true }), []);
  const trendPractices = useMemo(() => {
    const out = new Map<string, DrawingPractice>();
    if (!trendObservation || !drawingChart || interval !== "1d") return out;
    const find = byStamp(drawingCandles, (c) => c.stamp);
    for (const e of trendObservation.evidence) {
      const practice = evidencePractice(e, find);
      if (practice) out.set(e.id, practice);
    }
    return out;
  }, [trendObservation, drawingChart, drawingCandles, interval]);
  const clearTrendPractice = useCallback(() => setTrendPractice(null), []);
  const trendGuided = trendPractice && trendPractice.ticker === ticker && trendPractice.interval === interval ? trendPractice : null;
  const planShown = !!plan && !levelsContradict(plan);   // #436 모순이라 그리지 않은 값은 경고 · 범위 안내에서도 뺀다
  const levels = [...(plan && planShown ? [plan.entry_price, plan.stop_loss, plan.price_target] : []), ...(extraLines ?? []).map((l) => l.price)];
  const hasLevels = levels.some((v) => v != null);
  // #321 계획 손절이 지지 구역 안쪽이면 경고 — 그 분석이 본 레벨(없으면 지금 레벨)로
  const stopWarn = show.levels && plan && planShown ? stopInsideZone(plan.stop_loss, plan.entry_price, sr) : null;
  const outOfRange = show.levels && !!drawn && levels.some((v) => v != null && Math.abs(v - drawn.lastClose) / drawn.lastClose > AUTOSCALE_MAX_GAP);
  // 보관 한도 안내는 분봉일 때만 — 년봉은 늘 요청보다 적게 오지만 한도 탓이 아니다.
  const limited = candles?.truncated && candles.history_limit_days != null ? candles.history_limit_days : null;
  const rsiOn = show.rsi && !!candles?.indicators?.includes("rsi14");
  const stochOn = show.stoch && !!candles?.indicators?.includes("stoch");
  const oscLines = show.osc && osc ? [
    oscLine(osc.own, `${osc.own.ticker ?? ticker} ${osc.interval === "1w" ? "주봉" : "일봉"}`),
    osc.underlying ? oscLine(osc.underlying, `기초자산 ${osc.underlying.ticker}(${osc.underlying.leverage ?? ""}배 기준)`) : null,
  ].filter((x): x is string => !!x) : [];
  const hot = show.osc && (osc?.own.zone === "hot" || osc?.underlying?.zone === "hot");
  // #334 표에는 이 종목 · 차트에 보이는 기간의 체결만(마커와 같은 봉 규칙으로 봉이 있는 것)
  const tableFills = useMemo(
    () => (show.fills && drawn ? fills.filter((f) => fillBar(f, drawn.rows, drawn.intraday, ticker) != null) : []),
    [show.fills, drawn, fills, ticker],
  );
  const pickFill = (filledAt: string) => {
    setPickedFill(filledAt);
    const f = fills.find((x) => x.filled_at === filledAt);
    if (!drawn?.alive.current || !f) return;
    const at = fillBar(f, drawn.rows, drawn.intraday, ticker);
    const i = drawn.rows.findIndex((r) => r.key === at);
    if (i < 0) return;
    const ts = drawn.chart.timeScale();
    const span = ts.getVisibleLogicalRange();
    const half = span ? Math.max(10, (span.to - span.from) / 2) : 40;
    ts.setVisibleLogicalRange({ from: i - half, to: i + half });
  };

  return { currency, drawingChart, product, drawingUnit, drawingCandles, readDrawingQuote, focusDrawingChart, trendGuided, clearTrendPractice, oscLines, hot, limited, tableFills, rsiOn, stochOn, hasLevels, pickFill, trendPractices, outOfRange, stopWarn };
}
