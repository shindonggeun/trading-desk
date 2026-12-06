import { type Time } from "lightweight-charts";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { AccumulationViewKey } from "../../types";
import { css } from "../../chartColors";
import { nqMarkedRows } from "../../nqWeeklyChart";
import { dailyResistanceFocus, findDailyResistanceCandle } from "../../dailyResistance";
import { revealDailyResistanceBar, useDailyResistanceOverlay, type DailyOverlayTarget } from "../dailyResistanceOverlay";
import { revealTrendTimes, useTrendFollowOverlay, type TrendOverlayTarget } from "../trendFollowOverlay";
import { byStamp, trendFocus } from "../../trendFollow";
import type { DrawingPractice } from "../chartDrawingPractice";
import { sameTicker } from "../../ticker";
import { useAccumulationOverlay } from "../accumulationOverlay";
import { kstDay, kstStamp, isIntradayTf, type ChartCtxProps } from "./model";
import type { useReadingState } from "./useReadingState";
import type { useChartFeeds } from "./useChartFeeds";

type Ctx = Pick<ChartCtxProps, "ticker"> &
  Pick<ReturnType<typeof useReadingState>, "weeklyRead" | "nqMarkersOn" | "nqMatches" | "setNqPicked" | "setReadExpanded" | "nqDetailId" | "readOn" | "interval" | "chartRead" | "readFailed"> &
  Pick<ReturnType<typeof useChartFeeds>, "drawn" | "keepView" | "quietReload" | "setRefreshed">;

export function useReadOverlays(c: Ctx) {
  const { weeklyRead, nqMarkersOn, drawn, nqMatches, setNqPicked, setReadExpanded, nqDetailId, readOn, interval, ticker, chartRead, readFailed, keepView, quietReload, setRefreshed } = c;
  const nqMarkerPoints = useMemo(() => {
    if (!weeklyRead || !nqMarkersOn || drawn?.interval !== "1w" || !sameTicker(drawn.ticker, "NQ=F")) return [];
    const matched = nqMarkedRows(drawn.rows, nqMatches.map(item => item.week.start), row => row.bar.at);
    return [...matched].map(([week, row]) => ({ week, time: row.key as Time, low: row.bar.low }));
  }, [drawn, weeklyRead, nqMarkersOn, nqMatches]);
  const pickNqMarker = (week: string) => {
    setNqPicked(week);
    setReadExpanded(true);
    requestAnimationFrame(() => document.getElementById(nqDetailId)?.scrollIntoView({ block: "nearest" }));
  };
  const dailyRead = readOn && interval === "1d";
  const dailyResponse = dailyRead && sameTicker(ticker, chartRead?.ticker) ? chartRead : null;
  const dailyObservation = !readFailed && sameTicker(ticker, dailyResponse?.daily_reaction?.ticker)
    ? dailyResponse?.daily_reaction : undefined;
  const dailyEvidence = useMemo(() => dailyObservation ? dailyResistanceFocus(dailyObservation) : null, [dailyObservation]);
  const dailyTarget = useMemo((): DailyOverlayTarget | null => {
    if (!dailyEvidence || !drawn?.alive.current || drawn.interval !== "1d" || !sameTicker(ticker, drawn.ticker)) return null;
    const row = findDailyResistanceCandle(drawn.rows, dailyEvidence.barAt, row => row.bar.at);
    return row ? {
      time: row.key as Time, high: dailyEvidence.high, low: dailyEvidence.low,
      resistancePrice: dailyEvidence.resistance?.price ?? null,
    } : null;
  }, [dailyEvidence, drawn, ticker]);
  const dailyKey = dailyTarget && dailyEvidence ? JSON.stringify([ticker, dailyEvidence.barAt, dailyTarget.resistancePrice]) : null;
  const [dailyPicked, setDailyPicked] = useState<string | null>(null);
  const dailyActive = dailyKey !== null && dailyPicked === dailyKey;
  useEffect(() => setDailyPicked(null), [dailyKey]);
  useDailyResistanceOverlay(drawn, dailyActive ? dailyTarget : null);
  const toggleDailyResistance = () => {
    if (!drawn?.alive.current || !dailyTarget || !dailyKey) return;
    setDailyPicked(dailyActive ? null : dailyKey);
    if (dailyActive) return;
    revealDailyResistanceBar(drawn.chart, dailyTarget.time);
    box.current?.scrollIntoView({ block: "nearest" });
  };
  // #978 일봉 추세추종 근거 — 어느 시간봉에서도 칸은 보이고, 앵커 · 확정봉 강조는 일봉 차트에서만 같은 시각 봉에 건다
  const trendObservation = (readOn && !readFailed && sameTicker(ticker, chartRead?.ticker) ? chartRead?.trend_follow : null) ?? null;
  const [trendFollowPick, setTrendFollowPick] = useState<string | null>(null);
  useEffect(() => setTrendFollowPick(null), [ticker]);
  // 일봉 차트의 같은 시각 봉을 찾는 표(렌더마다 선형 탐색하지 않게)
  const trendRowAt = useMemo(() => (drawn && drawn.interval === "1d" ? byStamp(drawn.rows, (r) => r.bar.at) : null), [drawn]);
  const trendTargets = useMemo(() => {
    const out = new Map<string, { target: TrendOverlayTarget; total: number }>();
    if (!trendObservation || !drawn?.alive.current || !sameTicker(ticker, drawn.ticker)) return out;
    for (const key of ["stage", "hold", "break", ...trendObservation.evidence.map((e) => e.id)]) {
      const f = trendFocus(trendObservation, key);
      if (!f) continue;
      const anchors = trendRowAt ? f.anchors.flatMap((a) => {
        const row = trendRowAt(a.at);
        return row ? [{ time: row.key as Time, price: a.price, n: a.n }] : [];
      }) : [];
      const barRow = trendRowAt && f.barAt ? trendRowAt(f.barAt) : undefined;
      const bar = barRow && trendObservation.last_bar
        ? { time: barRow.key as Time, high: trendObservation.last_bar.high, low: trendObservation.last_bar.low } : null;
      if (f.prices.length || anchors.length || bar) out.set(key, { target: { prices: f.prices, anchors, bar }, total: f.anchors.length });
    }
    return out;
  }, [trendObservation, drawn, ticker, trendRowAt]);
  // 지금 차트에서 그릴 수 없는 선택은 눌린 상태로 남기지 않는다(시간봉을 바꾼 뒤 등)
  const trendActive = trendFollowPick && trendTargets.has(trendFollowPick) ? trendFollowPick : null;
  const trendTarget = trendActive ? trendTargets.get(trendActive)!.target : null;
  useTrendFollowOverlay(drawn, trendTarget);
  const pickTrendFollow = (key: string | null) => {
    setTrendFollowPick(key);
    const target = key ? trendTargets.get(key)?.target : null;
    if (!target || !drawn?.alive.current) return;
    revealTrendTimes(drawn.chart, [...target.anchors.map((a) => a.time), ...(target.bar ? [target.bar.time] : [])]);
    box.current?.scrollIntoView({ block: "nearest" });
  };
  const [trendPractice, setTrendPractice] = useState<{ key: string; ticker: string; interval: string; practice: DrawingPractice } | null>(null);
  useEffect(() => setTrendPractice(null), [ticker, interval]);
  const [accumulationView, selectAccumulationView] = useState<AccumulationViewKey | null>(null);
  const selectedAccumulation = accumulationView
    ?? (interval === "1d" ? "mid" : isIntradayTf(interval) ? "short" : "long");
  const accumulationTime = useCallback((at: string): Time | null => {
    if (!drawn || !Number.isFinite(Date.parse(at))) return null;
    const key = drawn.intraday ? kstStamp(at) : kstDay(at);
    return drawn.rows.some((row) => row.key === key) ? key as Time : null;
  }, [drawn]);
  useAccumulationOverlay(
    drawn, readOn ? chartRead?.accumulation?.[selectedAccumulation] : null,
    chartRead?.legs?.[selectedAccumulation], accumulationTime,
    { accent: css("--sr-resistance"), muted: css("--muted"), surface: css("--surface") }, "12px sans-serif",
  );
  const reloadBars = useCallback(() => {
    // 보던 논리 범위 그대로(봉 수가 같으면 오른쪽 끝이 새 마지막 봉)
    const r = drawn?.alive.current ? drawn.chart.timeScale().getVisibleLogicalRange() : null;
    if (r && drawn) keepView.current = { from: r.from, to: r.to, bars: drawn.rows.length };
    quietReload.current = true;
    setRefreshed((n) => n + 1);
  }, [drawn]);
  const box = useRef<HTMLDivElement>(null);

  return { box, trendObservation, setTrendPractice, trendPractice, reloadBars, nqMarkerPoints, pickNqMarker, selectedAccumulation, trendTargets, trendActive, pickTrendFollow, dailyObservation, dailyEvidence, dailyTarget, dailyActive, toggleDailyResistance, dailyRead, dailyResponse, selectAccumulationView };
}
