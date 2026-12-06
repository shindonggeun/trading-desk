import { createSeriesMarkers, LineSeries, LineStyle, type MouseEventParams, type ISeriesApi, type SeriesMarker, type Time } from "lightweight-charts";
import { useEffect } from "react";
import { price } from "../../format";
import { withAlpha, zoneEdges } from "../chartBands";
import { levelsContradict } from "../../listLevels";
import type { OutlookPeriodId } from "../../types";
import { futureKeys } from "../chartProjection";
import { clipPath, ConeShade, OUTLOOK_PERIODS, outlookCone } from "../chartOutlook";
import { css } from "../../chartColors";
import { OUTLOOK_FAR, Hover, type ChartCtxProps } from "./model";
import type { useReadingState } from "./useReadingState";
import type { useChartFeeds } from "./useChartFeeds";
import type { useChartLayers } from "./useChartLayers";

type Ctx = Pick<ChartCtxProps, "outlook" | "plan"> &
  Pick<ReturnType<typeof useReadingState>, "outlookPrefs" | "show"> &
  Pick<ReturnType<typeof useChartFeeds>, "drawn"> &
  Pick<ReturnType<typeof useChartLayers>, "setHover" | "srShown" | "srSource" | "fib" | "vp" | "trendDrawn">;

export function useChartOutlook(c: Ctx) {
  const { outlook, outlookPrefs, drawn, show, plan, setHover, srShown, srSource, fib, vp, trendDrawn } = c;
  // #438 방향 전망 — 일봉에서만: 원뿔 음영(68% 진하게 · 95% 옅게) + 68% 경계 실선, 계획 방향의 시나리오 경로(굵은 점선)와
  // 강세 · 약세 끝점 마커(확률). 원뿔은 분석한 날의 봉에서 시작한다 — 옛 분석이면 그 뒤 실제 봉과 견줘 볼 수 있다.
  // 분석일이 받아 온 봉보다 앞이면(오래된 run) 그리지 않는다. 경로 · 95% 띠는 축 범위에 넣지 않는다.
  const outlookPeriod: OutlookPeriodId = outlook?.periods[outlookPrefs.period] ? outlookPrefs.period
    : (OUTLOOK_PERIODS.find((p) => outlook?.periods[p.id])?.id ?? outlookPrefs.period);
  const outlookOutside = !!drawn && !!outlook && drawn.interval === "1d" && String(drawn.rows[0].key) > outlook.trade_date;
  // #560 전망 기준가가 분석일 봉 종가와 20% 넘게 다르면(분할 · 상품/본주 · 가짜 run) 원뿔이 봉과 떨어져 축만 늘린다 — 그리지 않고 요약에 적는다
  const outlookFar = (() => {
    if (!drawn || !outlook?.price || drawn.interval !== "1d" || outlookOutside) return false;
    for (let i = drawn.rows.length - 1; i >= 0; i--) {
      if (String(drawn.rows[i].key) <= outlook.trade_date) {
        const c = drawn.rows[i].bar.close;
        return c > 0 && Math.abs(outlook.price - c) / c > OUTLOOK_FAR;
      }
    }
    return false;
  })();
  useEffect(() => {
    if (!drawn?.alive.current || !outlook || !outlookPrefs.on || drawn.interval !== "1d" || outlookFar) return;
    const cone = outlookCone(outlook, outlookPeriod);
    if (cone.length < 2) return;
    const { chart, series, rows } = drawn;
    const n = cone.length - 1;
    const lastIdx = rows.length - 1;
    let from = -1;
    for (let i = lastIdx; i >= 0; i--) if (String(rows[i].key) <= outlook.trade_date) { from = i; break; }
    if (from < 0) return;
    const over = Math.max(0, from + n - lastIdx);   // 마지막 봉 뒤로 필요한 미래 칸
    const future = futureKeys(rows[lastIdx].key, "1d", over);
    const keyAt = (bar: number) => {
      const i = from + Math.min(Math.max(bar, 0), n);
      return (i <= lastIdx ? rows[i].key : future[i - lastIdx - 1]) as Time;
    };
    const times = cone.map((c) => keyAt(c.bar));
    const quiet = { priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false };
    const muted = css("--muted");
    const color = { bull: css("--long"), bear: css("--short"), range: muted };
    const added: ISeriesApi<"Line">[] = [];
    const detach: (() => void)[] = [];
    const shade = new ConeShade();
    const ts = chart.timeScale();
    let before: { from: number; to: number } | null = null;   // 넓히기 전 보이던 범위 — 끄면 되돌린다
    try {
      series.attachPrimitive(shade);
      shade.set([
        { times, lo: cone.map((c) => c.lo95), hi: cone.map((c) => c.hi95), fill: withAlpha(muted, 0.08) },
        { times, lo: cone.map((c) => c.lo68), hi: cone.map((c) => c.hi68), fill: withAlpha(muted, 0.16) },
      ]);
      for (const k of ["lo68", "hi68"] as const) {
        const s = chart.addSeries(LineSeries, { ...quiet, color: withAlpha(muted, 0.8), lineWidth: 1 });
        added.push(s);   // setData 가 실패해도 정리되게 먼저 넣는다
        s.setData(cone.map((c) => ({ time: keyAt(c.bar), value: c[k] })));
      }
      // 굵은 경로는 계획 방향의 경로만 — 그 방향 경로가 없으면(신고가 롱 등) 굵게 그리지 않는다
      const main = outlook.decision.scenario;
      const marks: { s: ISeriesApi<"Line">; m: SeriesMarker<Time> }[] = [];
      for (const path of outlook.paths) {
        const pts = clipPath(path.points.filter((p) => p.price > 0), n);
        if (pts.length < 2) continue;
        const isMain = path.name === main;
        const s = chart.addSeries(LineSeries, { ...quiet, autoscaleInfoProvider: () => null, color: withAlpha(color[path.name], isMain ? 1 : 0.55),
          lineWidth: isMain ? 2 : 1, lineStyle: isMain ? LineStyle.Dashed : LineStyle.Dotted });
        added.push(s);
        const data = new Map<string, number>();   // 같은 칸의 두 점은 뒤 점만
        for (const p of pts) data.set(keyAt(p.bar) as string, p.price);
        s.setData([...data].map(([k, v]) => ({ time: k as Time, value: v })).sort((a, b) => (a.time < b.time ? -1 : 1)));
        if (path.name !== "range") {
          const end = pts[pts.length - 1];
          marks.push({ s, m: { time: keyAt(end.bar), position: path.name === "bear" ? "belowBar" : "aboveBar", shape: "circle",
            color: color[path.name], text: `${path.label} ${Math.round(path.prob * 100)}%`, size: 0.6 } });
        }
      }
      for (const { s, m } of marks) {
        const made = createSeriesMarkers(s, [m]);
        detach.push(() => made.detach());
      }
      // 최신 봉을 보고 있었으면 미래 칸까지 보이게 넓힌다(원뿔이 화면 오른쪽 밖에 그려지지 않게) — 끝점 마커 글자가 잘리지 않게 몇 칸 더
      const r = ts.getVisibleLogicalRange();
      if (over > 0 && r && r.to >= lastIdx - 1) {
        before = { from: r.from, to: r.to };
        ts.setVisibleLogicalRange({ from: r.from, to: lastIdx + over + 4 });
      }
    } catch {
      /* 전망을 못 그려도 차트는 그대로 */
    }
    return () => {
      if (!drawn.alive.current) return;
      for (const d of detach) d();
      for (const s of added) chart.removeSeries(s);
      series.detachPrimitive(shade);
      if (before) ts.setVisibleLogicalRange(before);
    };
  }, [drawn, outlook, outlookPrefs.on, outlookPeriod, outlookFar]);

  // #438 전망 무효 가격 — 가는 선, 축 라벨 없이(#434 타점 라벨과 겹치지 않게). 계획 손절선이 같은 가격에 그려져 있으면 생략
  // (#436 모순인 계획은 손절선을 그리지 않으므로 그때는 이 선을 긋는다).
  useEffect(() => {
    if (!drawn?.alive.current || !outlook || !outlookPrefs.on || drawn.interval !== "1d" || outlookOutside || outlookFar) return;
    const inv = outlook.invalidation;
    const stopDrawn = show.levels && !!plan && !levelsContradict(plan) && plan.stop_loss != null && inv != null && price(plan.stop_loss) === price(inv);
    if (inv == null || !(inv > 0) || stopDrawn) return;
    const line = drawn.series.createPriceLine({ price: inv, title: `전망 무효 ${price(inv)}`, color: withAlpha(css("--danger"), 0.7),
      lineWidth: 1, lineStyle: LineStyle.SparseDotted, axisLabelVisible: false });
    return () => {
      if (drawn.alive.current) drawn.series.removePriceLine(line);
    };
  }, [drawn, outlook, outlookPrefs.on, outlookOutside, outlookFar, plan, show.levels]);

  // 선 근처(5px)에 마우스를 올리면 근거 — 지지 · 저항 · 피보나치(가로선)와 추세선(그 봉에서의 선 높이).
  useEffect(() => {
    if (!drawn?.alive.current) return;
    const { chart, series } = drawn;
    const onMove = (param: MouseEventParams<Time>) => {
      if (!drawn.alive.current) return;          // #585 지운 차트의 시리즈는 좌표를 묻지 않는다
      const pt = param.point;
      // y 는 패널 기준 좌표다 — RSI 패널 위에서는 찾지 않는다.
      if (!pt || (param.paneIndex ?? 0) !== 0) return setHover(null);
      let best: { hit: Hover; d: number } | null = null;
      const consider = (price: number, make: (y: number) => Hover) => {
        const y = series.priceToCoordinate(price);
        if (y === null) return;
        const d = Math.abs(y - pt.y);
        if (d <= 5 && (!best || d < best.d)) best = { hit: make(y), d };
      };
      // 선 근처(5px) 후보가 먼저 — 추세선 · 피보나치가 구역 띠를 지나가도 그 선의 근거가 뜨게
      let inBand: { hit: Hover; d: number } | null = null;
      for (const level of srShown) {
        const make = (y: number): Hover => ({ type: "sr", level, key: `sr-${level.kind}-${level.price}`, x: pt.x, y });
        consider(level.price, make);
        const [lo, hi] = zoneEdges(level, srSource?.atr);
        const a = series.priceToCoordinate(hi);
        const b = series.priceToCoordinate(lo);
        if (a != null && b != null && pt.y >= Math.min(a, b) && pt.y <= Math.max(a, b)) {
          const d = Math.abs((a + b) / 2 - pt.y);   // 겹친 띠는 가운데에 가까운 쪽
          if (!inBand || d < inBand.d) inBand = { hit: make((a + b) / 2), d };
        }
      }
      if (fib) for (const level of fib.levels) consider(level.price, (y) => ({ type: "fib", level, fib, key: `fib-${level.ratio}`, x: pt.x, y }));
      if (vp) consider(vp.poc, (y) => ({ type: "vp", vp, key: "vp-poc", x: pt.x, y }));
      for (const { line, series: s } of trendDrawn) {
        const v = param.seriesData.get(s) as { value?: number } | undefined;
        if (v?.value != null) consider(v.value, (y) => ({ type: "trend", line, here: v.value as number, key: `trend-${line.kind}-${line.anchors[0].at}-${line.anchors[1]?.at}`, x: pt.x, y }));
      }
      // 선 근처가 없으면 커서가 든 구역 띠
      const hit = (best as { hit: Hover } | null)?.hit ?? (inBand as { hit: Hover } | null)?.hit ?? null;
      // 다른 선으로 옮겨 갈 때만 다시 그린다(마우스 이동마다 렌더하지 않게).
      setHover((prev) => (!hit ? null : prev?.key === hit.key ? prev : hit));
    };
    chart.subscribeCrosshairMove(onMove);
    return () => {
      setHover(null);
      if (drawn.alive.current) chart.unsubscribeCrosshairMove(onMove);
    };
  }, [drawn, srShown, srSource, fib, vp, trendDrawn]);

  return { outlookPeriod, outlookOutside, outlookFar };
}
