import {
  createSeriesMarkers,
  LineSeries,
  LineStyle,
  type MouseEventParams,
  type ISeriesApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { useCallback, useEffect, useMemo } from "react";
import { price } from "../../format";
import { drawEntry } from "../chartEntry";
import { keepSeriesTitlesApart, withAlpha } from "../chartBands";
import { levelsContradict } from "../../listLevels";
import { trendLabel, trendWidth } from "../../trendLines";
import { type LinePick } from "../ChannelLineCard";
import type { Trendline } from "../../types";
import { css } from "../../chartColors";
import { sizePanes, kstDay, marketDay, kstStamp, Key, barFor, lineAt, isIntradayTf, type ChartCtxProps } from "./model";
import type { useChartFeeds } from "./useChartFeeds";
import type { useChartLayers } from "./useChartLayers";
import type { useReadingState } from "./useReadingState";
import type { useReadOverlays } from "./useReadOverlays";
import type { useChartFetch } from "./useChartFetch";

type Ctx = Pick<ChartCtxProps, "onLineClick" | "plan" | "extraLines" | "ticker"> &
  Pick<ReturnType<typeof useReadingState>, "show"> &
  Pick<ReturnType<typeof useChartFeeds>, "drawn" | "lineDrawn" | "gapRep" | "drawingCapture" | "setGapPick" | "setLineDrawn"> &
  Pick<ReturnType<typeof useReadOverlays>, "box"> &
  Pick<ReturnType<typeof useChartLayers>, "trendDrawn" | "entry" | "trendLines" | "fib" | "srSource" | "setTrendDrawn"> &
  Pick<ReturnType<typeof useChartFetch>, "lines">;

export function useChartLines(c: Ctx) {
  const { drawn, trendDrawn, lineDrawn, gapRep, show, drawingCapture, setGapPick, onLineClick, plan, extraLines, entry, box, trendLines, fib, ticker, srSource, setTrendDrawn, lines, setLineDrawn } = c;
  // #531 누른 자리에서 가장 가까운(10px 안) 추세선 — 계획선 클릭(#466)과 추세선 클릭이 같은 자리면 가까운 쪽만 반응하게 둘이 같이 쓴다
  const nearestTrend = useCallback((param: MouseEventParams<Time>): { line: Trendline; d: number } | null => {
    const pt = param.point;
    if (!drawn || !pt || (param.paneIndex ?? 0) !== 0) return null;
    let best: { line: Trendline; d: number } | null = null;
    for (const { line, series: s } of trendDrawn) {
      const v = param.seriesData.get(s) as { value?: number } | undefined;
      if (v?.value == null) continue;
      const y = drawn.series.priceToCoordinate(v.value);
      if (y == null) continue;
      const d = Math.abs(y - pt.y);
      if (d <= 10 && (!best || d < best.d)) best = { line, d };
    }
    return best;
  }, [drawn, trendDrawn]);

  // #612 누른 자리에서 가장 가까운(10px 안) 평행 채널 · 짧은 추세선 — 갭 띠 클릭(#578)도 이 선에 양보한다
  const nearestLine = useCallback((param: MouseEventParams<Time>): { pick: LinePick; d: number } | null => {
    const pt = param.point;
    if (!drawn || !pt || (param.paneIndex ?? 0) !== 0) return null;
    let best: { pick: LinePick; d: number } | null = null;
    for (const { pick, series: s } of lineDrawn) {
      const v = param.seriesData.get(s) as { value?: number } | undefined;
      const y = v?.value == null ? null : drawn.series.priceToCoordinate(v.value);
      if (y == null) continue;
      const d = Math.abs(y - pt.y);
      if (d <= 10 && (!best || d < best.d)) best = { pick, d };
    }
    return best;
  }, [drawn, lineDrawn]);

  // #578 세션 갭 띠 안을 누르면 그 갭의 메움 확률 카드 — 띠 밖을 누르면 닫는다. 그린 띠(지금에서 30% 안, 갭이 생긴 봉부터 오른쪽)만
  // 반응하고, 추세선 가까이를 누른 것은 추세선 카드(#531)에 맡긴다
  useEffect(() => {
    if (!drawn?.alive.current || !gapRep || !show.gaps || gapRep.basis.leverage != null || gapRep.basis.symbol !== gapRep.ticker) return;
    const { chart, series, rows } = drawn;
    const gaps = gapRep.open.filter((g) => Math.abs(g.to_fill_pct) <= 30);
    const onClick = (param: MouseEventParams<Time>) => {
      if (drawingCapture.current) return;
      if (!drawn.alive.current) return;
      const pt = param.point;
      if (!pt || (param.paneIndex ?? 0) !== 0 || rows.length === 0) return;
      if (nearestTrend(param) || nearestLine(param)) return;
      const p = series.coordinateToPrice(pt.y);
      const at = chart.timeScale().coordinateToLogical(pt.x);   // 오른쪽 빈 칸(미래)도 마지막 봉으로
      if (p == null || at == null) return;
      const day = rows[Math.min(rows.length - 1, Math.max(0, Math.round(at)))].day;
      const hit = gaps.find((g) => day >= g.day && p >= Math.min(g.fill_price, g.open) && p <= Math.max(g.fill_price, g.open));
      setGapPick(hit ?? null);
    };
    chart.subscribeClick(onClick);
    return () => {
      if (drawn.alive.current) chart.unsubscribeClick(onClick);
    };
  }, [drawn, gapRep, show.gaps, nearestTrend, nearestLine]);
  // 누를 수 있는 계획선 가격(#466 과 같은 규칙) — 추세선 클릭이 더 가까운 계획선에 양보할 때 쓴다
  const planLinePrices = useMemo(() => (!onLineClick || !show.levels ? [] : [
    ...(levelsContradict(plan) ? [] : [plan?.entry_price, plan?.stop_loss, plan?.price_target]),
    ...(extraLines ?? []).map((l) => l.price),
  ].filter((p): p is number => p != null && Number.isFinite(p))), [onLineClick, show.levels, plan, extraLines]);

  // #466 계획선 가까이(12px)를 누르면 그 선의 가격을 알린다 — 해설 패널이 근거를 펼친다
  useEffect(() => {
    // 실제로 그린 선만 — 타점선을 끄면 없고, 진입을 사이에 두지 않는 계획(#436)은 진입 · 손절 · 목표를 그리지 않는다
    if (!drawn?.alive.current || !onLineClick || !show.levels) return;
    const { chart, series } = drawn;
    const own = levelsContradict(plan) ? [] : [plan?.entry_price, plan?.stop_loss, plan?.price_target];
    const prices = [...own, ...(extraLines ?? []).map((l) => l.price)]
      .filter((p): p is number => p != null && Number.isFinite(p));
    const onClick = (param: MouseEventParams<Time>) => {
      if (drawingCapture.current) return;
      const y = param.point?.y;
      if (y == null) return;
      let best: { p: number; d: number } | null = null;
      for (const p of prices) {
        const c = series.priceToCoordinate(p);
        if (c == null) continue;
        const d = Math.abs(c - y);
        if (d <= 12 && (!best || d < best.d)) best = { p, d };
      }
      // #531 같은 자리에 더 가까운 추세선이 있으면 그쪽(추세선 클릭)만 반응한다
      const t = nearestTrend(param);
      if (best && !(t && t.d < (best as { d: number }).d)) onLineClick((best as { p: number }).p);
    };
    chart.subscribeClick(onClick);
    return () => {
      if (drawn.alive.current) chart.unsubscribeClick(onClick);
    };
  }, [drawn, plan, extraLines, onLineClick, show.levels, nearestTrend]);

  // #313 타점 보기 — 자기 띠 · 선을 붙이고 뗀다(다른 그리기와 섞지 않는다)
  useEffect(() => {
    if (!drawn?.alive.current || !show.entry || !entry) return;
    return drawEntry(drawn.series, entry, {
      long: css("--long"), short: css("--short"), loss: css("--danger"),
      profit: css("--ok"), muted: css("--muted"),
    }, price, `11px ${getComputedStyle(document.body).fontFamily}`, () => drawn.alive.current);
  }, [drawn, entry, show.entry]);

  // #1217 선마다 붙은 오른쪽 축 제목이 겹겹이 붙지 않게(전부 모드에서 10개 넘게 쌓였다)
  useEffect(() => {
    if (!drawn?.alive.current) return;
    const stop = keepSeriesTitlesApart(drawn.chart, drawn.series, 16, () => drawn.alive.current);
    return () => stop(drawn.alive.current);
  }, [drawn]);

  // RSI · 스토캐스틱 패널은 차트 높이(크게 보기 · 가로 모드 · 창 크기)에 맞춰 다시 잰다 — #1217 둘 다(스토캐스틱만 남아 납작해졌다)
  useEffect(() => {
    const el = box.current;
    if (!drawn?.alive.current || !el) return;
    const apply = () => {
      if (drawn.alive.current) sizePanes(drawn.chart, el);
    };
    const ro = new ResizeObserver(apply);
    ro.observe(el);
    return () => ro.disconnect();
  }, [drawn]);

  // 추세선 — 앵커부터 오늘까지 잇는 선, 터치 봉에 번호, 이탈한 선은 흐린 점선. 축 범위엔 넣지 않는다(먼 선이 봉을 누르지 않게).
  // 피보나치 — 비율 제목이 붙은 가는 가로선 + 스윙 구간(시작 → 끝) 점선.
  useEffect(() => {
    if (!drawn?.alive.current || (trendLines.length === 0 && !fib)) return;
    const { chart, series, rows, intraday } = drawn;
    const time = (k: Key) => (intraday ? (k as UTCTimestamp) : (k as Time));
    const keys = rows.map((r) => r.key);
    const first = Date.parse(rows[0].bar.at);
    const index = new Map(keys.map((k, i) => [k, i]));
    /**
     * 그 시각이 든 봉. 분봉 차트에 일봉 이상 시각(자정)이 오면 그날 첫 봉 — 분석일 마커와 같은 규칙
     * (자정은 그날 첫 분봉보다 앞이라 그대로 찾으면 전 거래일 마지막 봉에 붙는다).
     */
    const keyOf = (iso: string, tf: string): Key | null => {
      if (!Number.isFinite(Date.parse(iso))) return null;
      if (intraday && !isIntradayTf(tf)) return rows.find((r) => r.day === marketDay(iso, ticker))?.key ?? null;
      return barFor(keys, intraday ? kstStamp(iso) : kstDay(iso));
    };
    const quiet = { priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, autoscaleInfoProvider: () => null };
    const lines: { line: Trendline; series: ISeriesApi<"Line">; base: string; alive: { current: boolean } }[] = [];
    const marks: { key: Key; m: Omit<SeriesMarker<Time>, "time"> }[] = [];
    let swing: ISeriesApi<"Line"> | null = null;
    const marked = new Set<string>(); // 같은 봉 · 같은 쪽엔 앞(더 강한) 선의 번호 하나만 — 비슷한 선끼리 겹쳐 찍지 않게
    const sameFrame = (tf: string) => tf === drawn.interval;
    for (const line of trendLines) {
      try {
        const a0 = Date.parse(line.anchors[0]?.at);
        if (!Number.isFinite(a0) || !(line.anchors[0].price > 0)) continue;
        // 앵커가 든 봉부터(보는 기간 전에 시작한 선은 첫 봉부터)
        const startKey = a0 < first ? keys[0] : keyOf(line.anchors[0].at, line.timeframe);
        const from = startKey == null ? -1 : index.get(startKey) ?? -1;
        if (from < 0) continue;
        let value: (i: number) => number;
        if (sameFrame(line.timeframe)) {
          // 같은 주기: 백엔드와 같은 "로그 가격 × 봉 순서" 직선 — 장 마감 · 주말 공백에 계단이 생기지 않는다
          const ref = [line.anchors[0], line.anchors[1], line.end]
            .map((p) => ({ p, i: p && Date.parse(p.at) >= first ? index.get(keyOf(p.at, line.timeframe) ?? "") : undefined }))
            .filter((r): r is { p: Trendline["end"]; i: number } => r.i !== undefined && r.p.price > 0);
          const [r0, r1] = ref;
          const slope = r0 && r1 && r1.i > r0.i ? Math.log(r1.p.price / r0.p.price) / (r1.i - r0.i) : Math.log(1 + line.slope_pct_per_bar / 100);
          const at0 = r0 ?? { p: line.end, i: keys.length - 1 };
          value = (i) => at0.p.price * Math.exp(slope * (i - at0.i));
        } else {
          value = (i) => lineAt(line, Date.parse(rows[i].bar.at));
        }
        const data = [];
        for (let i = from; i < rows.length; i++) {
          const v = value(i);
          if (Number.isFinite(v) && v > 0) data.push({ time: time(rows[i].key), value: v });
        }
        if (data.length < 2) continue; // 선이 보는 기간 밖에서 끝났다
        const base = css(line.kind === "support" ? "--sr-support" : "--sr-resistance");
        const broken = line.state === "broken";
        // #531 굵기 = 스윙 크기(짧게 얇게 · 길게 굵게), 먼 선(far)은 점선, 이탈은 흐린 파선. 끝 이름표는 가격축에("중기 저항 · +18%")
        const s = chart.addSeries(LineSeries, {
          ...quiet, color: broken ? `${base}80` : base, lineWidth: trendWidth(line),
          lineStyle: broken ? LineStyle.Dashed : line.status === "far" ? LineStyle.Dotted : LineStyle.Solid,
          lastValueVisible: true, title: trendLabel(line),
        });
        lines.push({ line, series: s, base, alive: drawn.alive });
        s.setData(data);
        line.touches.forEach((at, i) => {
          const key = Date.parse(at) < first ? null : keyOf(at, line.timeframe);
          const spot = `${key}-${line.kind}`;
          if (key == null || marked.has(spot)) return;
          marked.add(spot);
          marks.push({ key, m: { position: line.kind === "support" ? "belowBar" : "aboveBar", shape: "circle", color: base, text: String(i + 1), size: 0.6 } });
        });
      } catch {
        /* 이상한 선 하나는 건너뛴다 — 차트 · 분석 화면은 그대로 */
      }
    }
    if (fib) {
      try {
        const color = css("--muted");   // 비율 가로선은 띠 effect 가 왼쪽 글자와 함께 그린다
        const tf = srSource?.intervals?.primary ?? "1d";
        const a = keyOf(fib.from.at, tf);
        const b = keyOf(fib.to.at, tf);
        if (a != null && b != null && a !== b && Date.parse(fib.from.at) >= first && Date.parse(fib.to.at) >= first) {
          swing = chart.addSeries(LineSeries, { ...quiet, color, lineWidth: 1, lineStyle: LineStyle.Dashed });
          swing.setData([{ time: time(a), value: fib.from.price }, { time: time(b), value: fib.to.price }].sort((x, y) => (x.time < y.time ? -1 : 1)));
        }
      } catch {
        /* 되돌림을 못 그려도 차트는 그대로 */
      }
    }
    marks.sort((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
    // 분석일 · 체결 마커와 따로 — 그 effect 를 건드리지 않고 같은 캔들에 번호만 얹는다.
    const touchMarks = createSeriesMarkers(series, marks.map(({ key, m }) => ({ ...m, time: time(key) }) as SeriesMarker<Time>));
    setTrendDrawn(lines);
    return () => {
      setTrendDrawn([]);
      if (!drawn.alive.current) return;
      touchMarks.detach();
      for (const { series: s } of lines) chart.removeSeries(s);
      if (swing) chart.removeSeries(swing);
    };
  }, [drawn, trendLines, fib, ticker, srSource]);

  // #612 평행 채널 — 하단 굵은 실선 · 상단 얇은 실선 · 가운데 흐린 파선 · 바깥(폭 한 칸 밖) 점선, 둘째 채널은 흐리게.
  // 짧은 추세선은 다른 색(주황), 이탈한 선은 파선 + 이탈 봉에 화살표. 선은 로그 가격 × 봉 순서 직선(#611 과 같게),
  // 축 범위엔 넣지 않는다(바깥 선이 봉을 누르지 않게). 가격축 이름표는 첫 채널 상 · 하단과 추세선만.
  useEffect(() => {
    if (!drawn?.alive.current || !lines || lines.timeframe !== drawn.interval || (!show.chan && !show.ltrend && !show.long)) return;
    const { chart, series, rows, intraday } = drawn;
    if (rows.length < 2) return;
    const time = (k: Key) => (intraday ? (k as UTCTimestamp) : (k as Time));
    const keys = rows.map((r) => r.key);
    const first = Date.parse(rows[0].bar.at);
    const index = new Map(keys.map((k, i) => [k, i]));
    const idxOf = (iso: string | null | undefined): number | null => {
      if (!iso) return null;
      const t = Date.parse(iso);
      if (!Number.isFinite(t) || t < first) return null;
      const k = barFor(keys, intraday ? kstStamp(iso) : kstDay(iso));
      return k == null ? null : index.get(k) ?? null;
    };
    const quiet = { priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, autoscaleInfoProvider: () => null };
    const made: { pick: LinePick; series: ISeriesApi<"Line">; alive: { current: boolean } }[] = [];
    const marks: { key: Key; m: Omit<SeriesMarker<Time>, "time"> }[] = [];
    type Style = { color: string; lineWidth: 1 | 2 | 3 | 4; lineStyle: LineStyle; lastValueVisible?: boolean; title?: string };
    // 두 점(또는 끝점 + 봉당 기울기)으로, 그 선이 시작한 봉(보는 기간 전이면 첫 봉)부터 마지막 봉까지
    const draw = (a: { at: string; price: number }, b: { at: string; price: number }, slopePct: number, style: Style, pick: LinePick) => {
      const ia = idxOf(a.at);
      const ib = idxOf(b.at) ?? rows.length - 1;
      const k = ia != null && ib > ia && a.price > 0 && b.price > 0 ? Math.log(b.price / a.price) / (ib - ia) : Math.log(1 + slopePct / 100);
      const from = ia ?? (Date.parse(a.at) < first ? 0 : null);
      if (from == null || !(b.price > 0)) return;
      const data = [];
      for (let i = from; i < rows.length; i++) {
        const v = b.price * Math.exp(k * (i - ib));
        if (Number.isFinite(v) && v > 0) data.push({ time: time(rows[i].key), value: v });
      }
      if (data.length < 2) return;
      const s = chart.addSeries(LineSeries, { ...quiet, ...style });
      s.setData(data);
      made.push({ pick, series: s, alive: drawn.alive });
    };
    try {
      if (show.chan) {
        lines.channels.slice(0, 2).forEach((c, ci) => {
          const accent = css("--accent");
          const color = accent + (ci === 0 ? "" : "99");
          const faint = accent + (ci === 0 ? "88" : "55");
          const pick: LinePick = { kind: "channel", id: c.id };
          const name = ci === 0 ? "채널" : "채널2";
          draw(c.lower.start, c.lower.end, c.slope_pct_per_bar, { color, lineWidth: 3, lineStyle: LineStyle.Solid, lastValueVisible: ci === 0, title: `${name} 하단` }, pick);
          draw(c.upper.start, c.upper.end, c.slope_pct_per_bar, { color, lineWidth: 1, lineStyle: LineStyle.Solid, lastValueVisible: ci === 0, title: `${name} 상단` }, pick);
          draw(c.mid.start, c.mid.end, c.slope_pct_per_bar, { color: faint, lineWidth: 1, lineStyle: LineStyle.Dashed }, pick);
          draw(c.outer_upper.start, c.outer_upper.end, c.slope_pct_per_bar, { color: faint, lineWidth: 1, lineStyle: LineStyle.Dotted }, pick);
          draw(c.outer_lower.start, c.outer_lower.end, c.slope_pct_per_bar, { color: faint, lineWidth: 1, lineStyle: LineStyle.Dotted }, pick);
          const bi = idxOf(c.broke_at);
          if (bi != null && (c.state === "above" || c.state === "below")) {
            const up = c.state === "above";
            marks.push({ key: keys[bi], m: { position: up ? "belowBar" : "aboveBar", shape: up ? "arrowUp" : "arrowDown", color, text: "채널 밖" } });
          }
        });
      }
      if (show.ltrend) {
        const base = css("--warn");
        for (const t of lines.trendlines) {
          if (!t.anchors[0]) continue;
          const broken = t.state === "broken";
          const label = `${t.kind === "support" ? "상승선" : "하락선"}${broken ? " 이탈" : ""}`;
          draw(t.anchors[0], t.end, t.slope_pct_per_bar,
            { color: broken ? `${base}99` : base, lineWidth: 2, lineStyle: broken ? LineStyle.Dashed : LineStyle.Solid, lastValueVisible: true, title: label },
            { kind: "trend", id: t.id });
          const bi = idxOf(t.broken_at);
          if (bi != null) {
            const down = t.kind === "support";
            marks.push({ key: keys[bi], m: { position: down ? "aboveBar" : "belowBar", shape: down ? "arrowDown" : "arrowUp", color: base, text: "이탈" } });
          }
        }
      }
      // #701 긴 추세선(일봉 차트, #679) — 굵게(4), 지지는 지지색 · 저항은 저항색, 이탈은 파선. 닿은 자리마다 ↑(지지) · ↓(저항),
      // 거짓 이탈(종가가 잠깐 넘었다 돌아온 구간)은 시작 봉에 옅은 점. 좁은 차트는 가격축 이름표를 빼고 표식만
      if (show.long && drawn.interval === "1d") {
        const narrow = (box.current?.clientWidth ?? 1000) < 520;
        for (const t of lines.long_lines ?? []) {
          if (!t.anchors[0]) continue;
          const sup = t.kind === "support";
          const color = css(sup ? "--sr-support" : "--sr-resistance");
          const broken = t.status === "broken";
          const label = `${t.timeframe === "1w" ? "주봉 " : ""}장기 ${sup ? "지지" : "저항"}${t.status === "testing" ? " 시험 중" : broken ? " 이탈" : ""}`;
          const style = { color: broken ? withAlpha(color, 0.6) : color, lineWidth: 4 as const, lineStyle: broken ? LineStyle.Dashed : LineStyle.Solid,
            lastValueVisible: !narrow, title: narrow ? "" : label };
          if (t.timeframe === "1w") {
            // 주봉 선은 기울기가 주봉 한 봉 기준이고 첫 기준점이 일봉 차트(130봉) 앞인 일이 많다 — 봉 순서가 아니라 시각으로
            // 두 점(첫 기준점 · 끝점)을 로그 가격 직선으로 잇는다(주봉은 시각 간격이 고르다)
            const ta = Date.parse(t.anchors[0].at), te = Date.parse(t.end.at);
            if (!(te > ta) || !(t.anchors[0].price > 0) || !(t.end.price > 0)) continue;
            const kt = Math.log(t.end.price / t.anchors[0].price) / (te - ta);
            const data = [];
            for (const r of rows) {
              const tr = Date.parse(r.bar.at);
              if (tr < ta) continue;
              const v = t.end.price * Math.exp(kt * (tr - te));
              if (Number.isFinite(v) && v > 0) data.push({ time: time(r.key), value: v });
            }
            if (data.length >= 2) {
              const s = chart.addSeries(LineSeries, { ...quiet, ...style });
              s.setData(data);
              made.push({ pick: { kind: "long", id: t.id }, series: s, alive: drawn.alive });
            }
          } else {
            draw(t.anchors[0], t.end, t.slope_pct_per_bar, style, { kind: "long", id: t.id });
          }
          for (const tp of t.touch_points) {
            const bi = idxOf(tp.at);
            if (bi != null) marks.push({ key: keys[bi], m: { position: sup ? "belowBar" : "aboveBar", shape: sup ? "arrowUp" : "arrowDown", color, text: "" } });
          }
          for (const fb of t.false_breaks) {
            const bi = idxOf(fb.from);
            if (bi != null) marks.push({ key: keys[bi], m: { position: sup ? "belowBar" : "aboveBar", shape: "circle", color: withAlpha(color, 0.45), text: narrow ? "" : "거짓 이탈" } });
          }
        }
      }
    } catch {
      /* 이상한 선 하나 때문에 차트가 깨지지 않게 — 그린 것까지만 */
    }
    marks.sort((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
    const breakMarks = createSeriesMarkers(series, marks.map(({ key, m }) => ({ ...m, time: time(key) }) as SeriesMarker<Time>));
    setLineDrawn(made);
    return () => {
      setLineDrawn([]);
      if (!drawn.alive.current) return;
      breakMarks.detach();
      for (const { series: s } of made) chart.removeSeries(s);
    };
  }, [drawn, lines, show.chan, show.ltrend, show.long]);

  return { nearestLine, nearestTrend, planLinePrices };
}
