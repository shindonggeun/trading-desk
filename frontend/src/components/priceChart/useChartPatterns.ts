import {
  createSeriesMarkers,
  HistogramSeries,
  LineSeries,
  LineStyle,
  type ISeriesApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect } from "react";
import { price } from "../../format";
import { withAlpha } from "../chartBands";
import type { ChartPattern } from "../../types";
import { futureKeys } from "../chartProjection";
import { patternKey } from "../PatternCard";
import { css } from "../../chartColors";
import { kstDay, marketDay, kstStamp, Key, barFor, tfLabel, PATTERN_STATE, isIntradayTf, type ChartCtxProps } from "./model";
import type { useReadingState } from "./useReadingState";
import type { useChartLayers } from "./useChartLayers";
import type { useChartFeeds } from "./useChartFeeds";

type Ctx = Pick<ChartCtxProps, "ticker"> &
  Pick<ReturnType<typeof useReadingState>, "show" | "interval"> &
  Pick<ReturnType<typeof useChartFeeds>, "drawn"> &
  Pick<ReturnType<typeof useChartLayers>, "srSource" | "patterns" | "patSel" | "hsList" | "proj">;

export function useChartPatterns(c: Ctx) {
  const { show, srSource, drawn, interval, patterns, ticker, patSel, hsList, proj } = c;
 // eslint-disable-line react-hooks/exhaustive-deps

  // #321 휩소 — 직전 저점(고점)을 깨고 구역에 들어왔다가 되돌아 마감한 봉에 "스윕 후 회복". 지지 · 저항을 켰을 때만.
  const sweeps = show.sr ? srSource?.events ?? null : null;
  useEffect(() => {
    if (!drawn?.alive.current || !sweeps?.length) return;
    const tf = srSource?.intervals?.primary ?? "1d";
    if (tf !== interval) return;                     // 다른 주기 봉에는 달지 않는다
    const { rows, intraday } = drawn;
    const keys = rows.map((r) => r.key);
    const time = (k: Key) => (intraday ? (k as UTCTimestamp) : (k as Time));
    const keyOf = (iso: string): Key | null =>
      Number.isFinite(Date.parse(iso)) ? barFor(keys, intraday ? kstStamp(iso) : kstDay(iso)) : null;
    const list: SeriesMarker<Time>[] = [];
    for (const e of sweeps) {
      if (e.kind !== "sweep_reclaim") continue;
      const key = keyOf(e.at);
      if (key == null) continue;
      const up = e.side === "support";
      list.push({ time: time(key), position: up ? "belowBar" : "aboveBar", shape: up ? "arrowUp" : "arrowDown",
                  color: css(up ? "--ok" : "--danger"), text: "스윕 후 회복" } as SeriesMarker<Time>);
    }
    list.sort((a, b) => (a.time < b.time ? -1 : a.time > b.time ? 1 : 0));
    // 이웃한 봉의 글자가 겹치니 글자는 가장 최근 것에만(앞의 것은 화살표만)
    for (const mk of list.slice(0, -1)) mk.text = "";
    const m = createSeriesMarkers(drawn.series, list);
    return () => {
      if (drawn.alive.current) m.detach();
    };
  }, [drawn, sweeps, srSource, interval]);

  // #298 삼각수렴 · 쐐기 — 윗선 · 아랫선을 첫 터치부터 마지막 봉까지 점선으로, 윗선 끝에 종류 · 상태 · 정점까지 남은 봉.
  // 추세선과 같은 규칙(같은 주기는 로그 가격 × 봉 순서 직선, 다른 주기는 시각으로)이고 축 범위엔 넣지 않는다.
  useEffect(() => {
    if (!drawn?.alive.current || patterns.length === 0) return;
    const { chart, rows, intraday } = drawn;
    const time = (k: Key) => (intraday ? (k as UTCTimestamp) : (k as Time));
    const keys = rows.map((r) => r.key);
    const first = Date.parse(rows[0].bar.at);
    const index = new Map(keys.map((k, i) => [k, i]));
    const keyOf = (iso: string, tf: string): Key | null => {
      if (!Number.isFinite(Date.parse(iso))) return null;
      if (intraday && !isIntradayTf(tf)) return rows.find((r) => r.day === marketDay(iso, ticker))?.key ?? null;
      return barFor(keys, intraday ? kstStamp(iso) : kstDay(iso));
    };
    const quiet = { priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, autoscaleInfoProvider: () => null };
    const added: ISeriesApi<"Line">[] = [];
    const detach: (() => void)[] = [];
    const warn = css("--warn");
    const sel = patSel && patterns.some((x) => patternKey(x) === patSel) ? patSel : null;
    for (const p of patterns) {
      const mine = sel === patternKey(p);
      const color = sel && !mine ? withAlpha(warn, 0.3) : warn;
      try {
        const series: ISeriesApi<"Line">[] = [];
        for (const side of [p.upper, p.lower]) {
          const t0 = Date.parse(side.from.at), t1 = Date.parse(side.to.at);
          if (!(side.from.price > 0 && side.to.price > 0) || !Number.isFinite(t0) || !Number.isFinite(t1)) continue;
          const rate = Math.log(side.to.price / side.from.price);
          const i0 = t0 >= first ? index.get(keyOf(side.from.at, p.timeframe) ?? "") : undefined;
          const i1 = index.get(keyOf(side.to.at, p.timeframe) ?? "");
          const value = p.timeframe === drawn.interval && i0 !== undefined && i1 !== undefined && i1 > i0
            ? (i: number) => side.from.price * Math.exp((rate * (i - i0)) / (i1 - i0))
            : (i: number) => side.from.price * Math.exp((rate * (Date.parse(rows[i].bar.at) - t0)) / Math.max(1, t1 - t0));
          const start = i0 ?? (t0 < first ? 0 : -1);
          if (start < 0) continue;
          const data = [];
          for (let i = start; i < rows.length; i++) {
            const v = value(i);
            if (Number.isFinite(v) && v > 0) data.push({ time: time(rows[i].key), value: v });
          }
          if (data.length < 2) continue;
          const s = chart.addSeries(LineSeries, { ...quiet, color, lineWidth: mine ? 3 : sel ? 1 : 2, lineStyle: mine ? LineStyle.Solid : LineStyle.Dashed });
          s.setData(data);
          added.push(s);
          series.push(s);
        }
        if (mine) drawPicked(p);
        if (series[0]) {
          const state = p.state === "converging" ? `수렴 중 · 정점 ${Math.round(p.apex.bars_ahead)}봉 뒤` : PATTERN_STATE[p.state];
          const m = createSeriesMarkers(series[0], [{ time: time(rows[rows.length - 1].key), position: "aboveBar", shape: "square",
            color, text: `${p.label}(${tfLabel(p.timeframe)}) · ${state}`, size: 0.5 } as SeriesMarker<Time>]);
          detach.push(() => m.detach());
        }
      } catch {
        /* 이상한 패턴 하나는 건너뛴다 — 차트는 그대로 */
      }
    }
    // #630 고른 패턴: 돌파 예상 구간(이 차트 주기와 같을 때 — 마지막 봉 뒤 bars_ahead 칸)을 세로 띠로,
    // 꼭짓점을 점으로, 위 · 아래 목표를 점선 가격선(축 이름표)으로. 띠 · 점은 축 범위에 넣지 않는다.
    function drawPicked(p: ChartPattern) {
      const last = rows[rows.length - 1].key;
      const w = p.breakout_window;
      const sameTf = p.timeframe === drawn!.interval;
      const reach = Math.max(sameTf ? Math.ceil(p.apex.bars_ahead) : 0, sameTf && w ? w.bars_ahead[1] : 0);
      const future = reach > 0 ? futureKeys(last, drawn!.interval, Math.min(reach, 400)) : [];
      const keyAt = (bar: number) => (bar <= 0 ? last : future[Math.min(bar, future.length) - 1]);
      if (w && sameTf && !w.passed && future.length) {
        const band = chart.addSeries(HistogramSeries, { priceScaleId: "pattern-band", color: withAlpha(warn, w.basis === "measured" ? 0.2 : 0.12),
          priceLineVisible: false, lastValueVisible: false, base: 0 });
        band.priceScale().applyOptions({ scaleMargins: { top: 0, bottom: 0 }, visible: false });
        const keys = new Set<Key>();
        for (let b = Math.max(1, w.bars_ahead[0]); b <= w.bars_ahead[1]; b++) keys.add(keyAt(b));
        band.setData([...keys].map((k) => ({ time: time(k), value: 1 })));
        added.push(band as unknown as ISeriesApi<"Line">);
      }
      if (sameTf && p.apex.price > 0 && p.apex.bars_ahead > 0 && future.length) {
        const apex = chart.addSeries(LineSeries, { ...quiet, color: warn, lineVisible: false, pointMarkersVisible: false });
        apex.setData([{ time: time(keyAt(Math.round(p.apex.bars_ahead))), value: p.apex.price }]);
        added.push(apex);
        const m = createSeriesMarkers(apex, [{ time: time(keyAt(Math.round(p.apex.bars_ahead))), position: "inBar", shape: "circle",
          color: warn, text: "꼭짓점", size: 0.8 } as SeriesMarker<Time>]);
        detach.push(() => m.detach());
      }
      const t = p.targets;
      if (t && t.basis !== "omitted") {      // #662 omitted: 목표선 없음(카드에 이유)
        for (const [v, label, c] of [[t.up, "위 목표", css("--long")], [t.down, "아래 목표", css("--short")]] as const) {
          if (v == null || !(v > 0)) continue;
          const line = drawn!.series.createPriceLine({ price: v, title: `${label} ${price(v)}`, color: withAlpha(c, 0.85),
            lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true });
          detach.push(() => drawn!.series.removePriceLine(line));
        }
      }
    }
    return () => {
      if (!drawn.alive.current) return;
      for (const d of detach) d();
      for (const s of added) chart.removeSeries(s);
    };
  }, [drawn, patterns, ticker, patSel]);

  // #695 헤드앤숄더 넥라인(점선, 왼쪽 골부터 마지막 봉까지)과 깬 뒤의 목표(가격선) — 축 범위엔 넣지 않는다
  useEffect(() => {
    if (!drawn?.alive.current || hsList.length === 0) return;
    const { chart, rows, intraday } = drawn;
    const time = (k: Key) => (intraday ? (k as UTCTimestamp) : (k as Time));
    const first = Date.parse(rows[0].bar.at);
    const added: ISeriesApi<"Line">[] = [];
    const detach: (() => void)[] = [];
    for (const p of hsList) {
      try {
        const t0 = Date.parse(p.neckline.from.at), t1 = Date.parse(p.neckline.to.at);
        if (!(p.neckline.from.price > 0 && p.neckline.to.price > 0) || !Number.isFinite(t0) || !Number.isFinite(t1)) continue;
        const rate = Math.log(p.neckline.to.price / p.neckline.from.price);
        const data = [];
        for (const r of rows) {
          const t = Date.parse(r.bar.at);
          if (t < Math.max(t0, first)) continue;
          data.push({ time: time(r.key), value: p.neckline.from.price * Math.exp((rate * (t - t0)) / Math.max(1, t1 - t0)) });
        }
        if (data.length < 2) continue;
        const color = css(p.kind === "head_shoulders" ? "--down" : "--up");
        const s = chart.addSeries(LineSeries, { priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
          autoscaleInfoProvider: () => null, color, lineWidth: 2, lineStyle: LineStyle.Dashed });
        s.setData(data);
        added.push(s);
        const m = createSeriesMarkers(s, [{ time: data[data.length - 1].time, position: "belowBar", shape: "square", color,
          text: `${p.label}(${tfLabel(p.timeframe)}) 넥라인 · ${p.state_label}`, size: 0.5 } as SeriesMarker<Time>]);
        detach.push(() => m.detach());
        if (p.state === "broken" || p.state === "retest") {
          const line = drawn.series.createPriceLine({ price: p.target, title: `${p.label} 목표 ${price(p.target)}`,
            color: withAlpha(color, 0.85), lineWidth: 1, lineStyle: LineStyle.Dotted, axisLabelVisible: true });
          detach.push(() => drawn.series.removePriceLine(line));
        }
      } catch {
        /* 이상한 패턴 하나는 건너뛴다 */
      }
    }
    return () => {
      if (!drawn.alive.current) return;
      for (const d of detach) d();
      for (const s of added) chart.removeSeries(s);
    };
  }, [drawn, hsList]);

  // #300 예상도 — 마지막 봉 뒤 미래 칸에 확률 원뿔(68% 실선 · 95% 점선 · 가운데 점선)과 시나리오 경로(강세 · 약세 · 범위)를 그린다.
  // 축 범위엔 95% 띠를 넣지 않는다(먼 범위가 봉을 누르지 않게). 이 차트 주기와 같은 시간축의 예상도만 그린다.
  useEffect(() => {
    if (!drawn?.alive.current || !proj || proj.timeframe !== drawn.interval || proj.cone.length === 0 || !proj.price) return;
    const { chart, rows, intraday } = drawn;
    const time = (k: string | number) => (intraday ? (k as UTCTimestamp) : (k as Time));
    const last = rows[rows.length - 1].key;
    const future = futureKeys(last, drawn.interval, proj.steps);
    const keyAt = (bar: number) => (bar <= 0 ? last : future[Math.min(bar, future.length) - 1]);
    const quiet = { priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false };
    const noScale = { ...quiet, autoscaleInfoProvider: () => null };
    const muted = css("--muted");
    const added: ISeriesApi<"Line">[] = [];
    const detach: (() => void)[] = [];
    const line = (values: number[], opts: object) => {
      const s = chart.addSeries(LineSeries, { ...quiet, lineWidth: 1, ...opts });
      s.setData([{ time: time(last), value: proj.price as number }, ...values.map((v, i) => ({ time: time(future[i]), value: v }))]);
      added.push(s);
      return s;
    };
    try {
      line(proj.cone.map((c) => c.p84), { color: withAlpha(muted, 0.9) });
      line(proj.cone.map((c) => c.p16), { color: withAlpha(muted, 0.9) });
      line(proj.cone.map((c) => c.p97_5), { ...noScale, color: withAlpha(muted, 0.6), lineStyle: LineStyle.Dotted });
      line(proj.cone.map((c) => c.p2_5), { ...noScale, color: withAlpha(muted, 0.6), lineStyle: LineStyle.Dotted });
      line(proj.cone.map((c) => c.p50), { color: withAlpha(muted, 0.7), lineStyle: LineStyle.Dashed });
      const color = { bull: css("--long"), bear: css("--short"), range: muted };
      for (const path of proj.paths) {
        const pts = path.points.filter((p) => p.price > 0);
        if (pts.length < 2) continue;
        const s = chart.addSeries(LineSeries, { ...quiet, color: color[path.name], lineWidth: 2, lineStyle: LineStyle.LargeDashed });
        // 같은 칸에 두 점이 오면(마지막 칸에서 멈춤) 뒤 점만 둔다 — 시각이 겹치면 그릴 수 없다
        const data = new Map<string | number, number>();
        for (const p of pts) data.set(keyAt(p.bar), p.price);
        s.setData([...data].map(([k, v]) => ({ time: time(k), value: v })).sort((a, b) => (a.time < b.time ? -1 : 1)));
        added.push(s);
        const end = pts[pts.length - 1];
        const m = createSeriesMarkers(s, [{ time: time(keyAt(end.bar)), position: path.name === "bear" ? "belowBar" : "aboveBar",
          shape: "circle", color: color[path.name], text: `${path.label} ${Math.round(path.prob * 100)}%`, size: 0.6 } as SeriesMarker<Time>]);
        detach.push(() => m.detach());
      }
    } catch {
      /* 예상도를 못 그려도 차트는 그대로 */
    }
    return () => {
      if (!drawn.alive.current) return;
      for (const d of detach) d();
      for (const s of added) chart.removeSeries(s);
    };
  }, [drawn, proj]);

  return {  };
}
