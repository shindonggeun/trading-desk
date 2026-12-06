import { LineStyle, type Time, type UTCTimestamp } from "lightweight-charts";
import { useEffect, useMemo, useRef } from "react";
import { price } from "../../format";
import { buyZoneDrawing, planBands, playbookDrawing, PriceBands, srBands, volumeProfileDrawing, withAlpha } from "../chartBands";
import { levelsContradict } from "../../listLevels";
import { oddsLabel } from "../../gapOdds";
import { css } from "../../chartColors";
import { Key, barFor, ohlcEdge, type ChartCtxProps } from "./model";
import type { useReadingState } from "./useReadingState";
import type { useChartFeeds } from "./useChartFeeds";
import type { useChartMeasure } from "./useChartMeasure";
import type { useChartBuild } from "./useChartBuild";
import type { useChartLayers } from "./useChartLayers";

type Ctx = Pick<ChartCtxProps, "lineAlert" | "highlight" | "plan" | "extraLines" | "tradeDate"> &
  Pick<ReturnType<typeof useReadingState>, "weeklyOverlay" | "weeklyLines" | "alertFrame" | "interval" | "show"> &
  Pick<ReturnType<typeof useChartFeeds>, "drawn" | "gapRep"> &
  Pick<ReturnType<typeof useChartLayers>, "vp" | "srShown" | "nowSr" | "srSource" | "fib"> &
  Pick<ReturnType<typeof useChartMeasure>, "ohlc"> &
  Pick<ReturnType<typeof useChartBuild>, "highlightRef">;

export function useChartPlanLines(c: Ctx) {
  const { weeklyOverlay, weeklyLines, drawn, lineAlert, alertFrame, interval, highlight, show, plan, extraLines, ohlc, highlightRef, tradeDate, vp, srShown, gapRep, nowSr, srSource, fib } = c;
  // #896의 연구 가격은 사용자가 켠 주봉에서만 추가한다. 계획선과 지지·저항의 축 설정은 그대로 둔다.
  useEffect(() => {
    if (!weeklyOverlay || !weeklyLines.length || drawn?.interval !== "1w" || !drawn.alive.current) return;
    const { series, alive } = drawn;
    const made = weeklyLines.map((line) => series.createPriceLine({
      price: line.price, title: line.title, color: css("--warn"), lineWidth: line.overlap ? 2 : 1,
      lineStyle: line.overlap ? LineStyle.Dashed : LineStyle.Dotted, axisLabelVisible: true,
    }));
    return () => {
      if (alive.current) for (const line of made) series.removePriceLine(line);
    };
  }, [drawn, weeklyLines, weeklyOverlay]);

  const alertAt = Date.parse(lineAlert?.at ?? "");
  const alertBarIndex = useMemo(() => alertFrame && drawn?.interval === interval && Number.isFinite(alertAt)
    ? drawn.rows.findIndex(row => Date.parse(row.bar.at) === alertAt) : -1, [alertFrame, drawn, interval, alertAt]);
  const focusedAlert = useRef<number | null>(null);
  useEffect(() => {
    if (!drawn?.alive.current || alertBarIndex < 0 || focusedAlert.current === alertAt) return;
    const scale = drawn.chart.timeScale();
    const range = scale.getVisibleLogicalRange();
    if (!range) return;
    focusedAlert.current = alertAt;
    if (alertBarIndex < range.from || alertBarIndex > range.to) {
      const half = (range.to - range.from) / 2;
      scale.setVisibleLogicalRange({ from: alertBarIndex - half, to: alertBarIndex + half });
    }
  }, [drawn, alertBarIndex, alertAt]);
  // #440 가격 사다리에서 고른 가격 — 겹친 라벨과 상관없이 그 가격 하나만 굵게
  useEffect(() => {
    if (!drawn?.alive.current || highlight == null) return;
    const line = drawn.series.createPriceLine({ price: highlight, title: "▶", color: css("--warn"), lineWidth: 3,
      lineStyle: LineStyle.Solid, axisLabelVisible: true });
    return () => {
      if (drawn.alive.current) drawn.series.removePriceLine(line);
    };
  }, [drawn, highlight]);

  // 지지 · 저항 구역 띠 · 타점의 손실 · 이익 영역 · 피보나치(#98) — 캔들 아래에 칠하고 축 라벨은 달지 않는다.
  useEffect(() => {
    if (!drawn?.alive.current) return;
    const { series, rows, intraday } = drawn;
    // #1217 이름표는 왼쪽 위 OHLC 줄과 제목 단 가격선(진입 · 손절 · 목표 · 덧붙인 선)을 비켜 놓는다
    const titled = [...(show.levels && plan && !levelsContradict(plan) ? [plan.entry_price, plan.stop_loss, plan.price_target] : []),
      ...(show.levels ? (extraLines ?? []).map((l) => l.price) : [])].filter((v): v is number => v != null);
    const bands = new PriceBands(`11px ${getComputedStyle(document.body).fontFamily}`, {
      reserve: () => ohlcEdge(ohlc.current),
      // 강조선은 사다리를 훑을 때마다 바뀐다 — 띠를 다시 붙이지 않고 그릴 때 읽는다(강조선이 바뀌면 어차피 다시 그린다)
      avoid: () => (highlightRef.current == null ? titled : [...titled, highlightRef.current]),
    });
    series.attachPrimitive(bands);
    const time = (k: Key) => (intraday ? (k as UTCTimestamp) : (k as Time));
    // 타점 영역은 분석한 날의 봉부터(분봉은 그날 첫 봉) — 분석일 마커와 같은 규칙
    const day = intraday ? barFor(rows.map((r) => r.day), tradeDate) : null;
    const at = intraday ? (day == null ? null : rows.find((r) => r.day === day)?.key ?? null) : barFor(rows.map((r) => r.key), tradeDate);
    const muted = css("--muted");
    const profile = vp
      ? volumeProfileDrawing(vp, { bar: muted, thick: css("--warn"), poc: css("--warn"), label: muted }, price)
      : { bands: [], marks: [], bars: [] };
    // 플레이북(#117) — 분석 당시 계획의 값(지금 기준으로 다시 계산하지 않는다)
    const book = show.pb && plan?.playbooks
      ? playbookDrawing(plan.playbooks, { long: css("--long"), short: css("--short") }, price)
      : { bands: [], marks: [] };
    // #321 저가매수 구간 — 지지 · 저항을 켰을 때만(가까운 지지 몇 개)
    const buyZones = buyZoneDrawing(srShown.filter((lv) => lv.kind === "support"), css("--ok"), price);
    // #466 안 메운 갭 — 생긴 봉부터 오른쪽으로 옅은 상자(아직 안 메운 부분), 가까운 것 몇 개만
    const gapColor = css("--warn");
    const gapFrom = (date: string): Time | null => {
      if (!intraday) {
        const k = barFor(rows.map((r) => r.key), date as Key);
        return k == null ? null : time(k);
      }
      const d = barFor(rows.map((r) => r.day), date as Key);
      const k = d == null ? null : rows.find((r) => r.day === d)?.key ?? null;
      return k == null ? null : time(k);
    };
    // #578 세션 갭(전 세션 종가 → 새 세션 시가) — 이 종목 자신의 갭이면 띠 + 메움 확률 이름표, 레버리지 상품이면 기초 갭의 환산 메움 가격 표시
    const own = !!gapRep && gapRep.basis.leverage == null && gapRep.basis.symbol === gapRep.ticker;
    const sessionGaps = show.gaps && gapRep ? gapRep.open.filter((g) => Math.abs(g.to_fill_pct) <= 30) : [];
    const sessionBands = own
      ? sessionGaps.map((g) => ({
          top: Math.max(g.fill_price, g.open), bottom: Math.min(g.fill_price, g.open),
          fill: withAlpha(gapColor, 0.16), edge: withAlpha(gapColor, 0.7),
          label: `세션 갭 · ${oddsLabel(g.odds)}`, labelColor: gapColor, from: gapFrom(g.day),
        }))
      : [];
    const productMarks = !own
      ? sessionGaps.filter((g) => g.product_fill_price != null).map((g) => ({
          price: g.product_fill_price as number, color: withAlpha(gapColor, 0.9),
          label: `기초 갭 메움≈ · ${oddsLabel(g.odds)}`,
        }))
      : [];
    // 같은 날 · 같은 방향의 일봉 갭(#465)은 세션 갭 띠와 겹치니 세션 갭 쪽만 그린다
    const sameDay = new Set(own ? sessionGaps.map((g) => `${g.day}|${g.direction}`) : []);
    const gapBands = show.gaps
      ? (nowSr?.gaps ?? []).filter((g) => Math.abs(g.distance_pct) <= 30)
        .filter((g) => !(g.timeframe === "1d" && sameDay.has(`${g.formed_at}|${g.direction}`))).slice(0, 4).map((g) => ({
          top: g.top, bottom: g.bottom, fill: withAlpha(gapColor, 0.12), edge: withAlpha(gapColor, 0.5),
          label: `${g.timeframe === "1w" ? "주봉" : "일봉"} 갭 · 메움 ${price(g.fill_price)}`, labelColor: gapColor, from: gapFrom(g.formed_at),
        }))
      : [];
    bands.set(
      [
        ...profile.bands,
        ...book.bands,
        ...(show.levels ? planBands(plan, at == null ? null : time(at), { loss: css("--danger"), profit: css("--ok") }) : []),
        ...srBands(srShown, srSource?.atr, { support: css("--sr-support"), resistance: css("--sr-resistance") }, price),
        ...buyZones.bands,
        ...gapBands,
        ...sessionBands,
      ],
      [
        ...buyZones.marks,
        ...productMarks,
        ...(fib?.levels ?? []).filter((lv) => Number.isFinite(lv.price)).map((lv) => ({ price: lv.price, color: withAlpha(muted, 0.85), label: String(lv.ratio) })),
        ...profile.marks,
        ...book.marks,
      ],
      profile.bars,
    );
    return () => {
      if (drawn.alive.current) series.detachPrimitive(bands);
    };
  }, [drawn, srShown, srSource, plan, fib, vp, show.levels, show.pb, tradeDate, show.gaps, nowSr, gapRep, extraLines]);

  return { alertAt, alertBarIndex };
}
