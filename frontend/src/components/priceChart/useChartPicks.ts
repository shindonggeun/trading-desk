import { LineStyle, type MouseEventParams, type ISeriesApi, type Time } from "lightweight-charts";
import { useEffect, useState } from "react";
import { trendKey, trendWidth } from "../../trendLines";
import { css } from "../../chartColors";
import { every } from "../../poll";
import { MARKS, refIds } from "../../chartRead";
import { faded, type ChartCtxProps } from "./model";
import type { useChartFeeds } from "./useChartFeeds";
import type { useReadingState } from "./useReadingState";
import type { useReadOverlays } from "./useReadOverlays";
import type { useChartLines } from "./useChartLines";
import type { useChartLayers } from "./useChartLayers";
import type { useChartExpand } from "./useChartExpand";

type Ctx = Pick<ChartCtxProps, "onTrendPick"> &
  Pick<ReturnType<typeof useReadingState>, "readMarks" | "readPick" | "setReadPick" | "setReadExpanded" | "readId" | "show"> &
  Pick<ReturnType<typeof useChartFeeds>, "drawn" | "lineDrawn" | "drawingCapture" | "setLinePick" | "linePick"> &
  Pick<ReturnType<typeof useReadOverlays>, "box"> &
  Pick<ReturnType<typeof useChartLayers>, "trendDrawn" | "pickedId" | "pickTrend" | "pickedRef" | "pickedLine" | "when"> &
  Pick<ReturnType<typeof useChartExpand>, "expanded"> &
  Pick<ReturnType<typeof useChartLines>, "nearestLine" | "nearestTrend" | "planLinePrices">;

export function useChartPicks(c: Ctx) {
  const { drawn, readMarks, box, readPick, lineDrawn, setReadPick, setReadExpanded, readId, drawingCapture, setLinePick, nearestLine, linePick, show, trendDrawn, pickedId, nearestTrend, planLinePrices, pickTrend, pickedRef, expanded, onTrendPick, pickedLine, when } = c;
  // #672 번호 표식 — 설명 칸의 ①… 을 차트 오른쪽 끝(마지막 봉 위) 그 가격 높이에. 확대 · 이동 · 크기 변화 때 다시 놓는다
  const [markPos, setMarkPos] = useState<{ n: number; x: number; y: number }[]>([]);
  useEffect(() => {
    if (!drawn?.alive.current || readMarks.length === 0) {
      setMarkPos([]);
      return;
    }
    const { chart, series } = drawn;
    let raf = 0;
    const place = () => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        if (!drawn.alive.current) return;
        const w = chart.timeScale().width();
        const h = chart.panes()[0]?.getHeight() ?? 0;
        const out: { n: number; x: number; y: number }[] = [];
        for (const m of readMarks) {
          const y = series.priceToCoordinate(m.level.price);
          if (y == null || y < 8 || y > h - 8) continue;   // 축 범위 밖이면 설명 칸에만
          // 가까운 번호끼리 겹치지 않게 왼쪽으로 — #1217 개수가 아니라 비어 있는 첫 칸(사슬처럼 이어진 번호가 같은 칸에 겹쳤다)
          const used = new Set(out.filter((o) => Math.abs(o.y - y) < 20).map((o) => o.x));
          let col = 0;
          while (used.has(w - 16 - col * 22)) col++;
          out.push({ n: m.n, x: w - 16 - col * 22, y });
        }
        setMarkPos(out);
      });
    };
    place();
    const ts = chart.timeScale();
    ts.subscribeVisibleLogicalRangeChange(place);
    ts.subscribeSizeChange(place);
    // 높이만 바뀌어도(설명 칸을 펼침 · 접음, 보조 칸) 가격 높이가 달라진다
    const ro = typeof ResizeObserver === "undefined" || !box.current ? null : new ResizeObserver(place);
    if (ro && box.current) ro.observe(box.current);
    // 가격축만 바뀔 때(실시간 봉이 축을 넓힘 · 축을 위아래로 끎)는 알림이 없다 — 1초마다 첫 번호 높이만 견준다
    let lastY = series.priceToCoordinate(readMarks[0].level.price);
    const stopCheck = every(() => {
      if (!drawn.alive.current) return;
      const y = series.priceToCoordinate(readMarks[0].level.price);
      if (y !== lastY) {
        lastY = y;
        place();
      }
    }, 1000);
    return () => {
      cancelAnimationFrame(raf);
      stopCheck();
      ro?.disconnect();
      if (!drawn.alive.current) return;
      ts.unsubscribeVisibleLogicalRangeChange(place);
      ts.unsubscribeSizeChange(place);
    };
  }, [drawn, readMarks]);

  // #672 번호를 누르면 그 가격에 굵은 강조선 + 그 채널 · 추세선은 굵게, 나머지 채널 · 추세선은 흐리게
  useEffect(() => {
    const m = readPick == null ? null : readMarks.find((x) => x.n === readPick);
    if (!drawn?.alive.current || !m) return;
    const { series } = drawn;
    const ids = refIds(m.level);
    const short = m.level.name.split(" · ")[0];
    const line = series.createPriceLine({ price: m.level.price, title: `${MARKS[m.n]} ${short}`, color: css("--warn"), lineWidth: 2,
      lineStyle: LineStyle.Solid, axisLabelVisible: true });
    const restore: [ISeriesApi<"Line">, { color?: string; lineWidth?: 1 | 2 | 3 | 4 }][] = [];
    for (const { pick, series: s, alive } of lineDrawn) {
      if (!alive.current) continue;          // #983 지운 차트의 선은 건드리지 않는다
      try {   // 선을 다시 그리는 사이(초보 모드 · 표시를 바꿈)엔 지운 선이 남아 있을 수 있다
        const o = s.options();
        if (ids.has(pick.id)) {
          restore.push([s, { lineWidth: o.lineWidth }]);
          s.applyOptions({ lineWidth: 3 });
        } else {
          restore.push([s, { color: o.color }]);
          s.applyOptions({ color: faded(o.color) });
        }
      } catch {
        /* 지운 선 */
      }
    }
    return () => {
      if (!drawn.alive.current) return;
      series.removePriceLine(line);
      for (const [s, o] of restore) {
        try {
          s.applyOptions(o);
        } catch {
          /* 그 사이 지운 선 */
        }
      }
    };
  }, [drawn, readPick, readMarks, lineDrawn]);
  const pickMark = (n: number | null, from: "chart" | "panel") => {
    setReadPick(n);
    if (n == null) return;
    if (from === "chart") {
      setReadExpanded(true);
      document.getElementById(`${readId}-${n}`)?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    } else {
      box.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
  };

  // #612 채널 · 짧은 추세선 가까이(10px)를 누르면 그 선의 설명 카드, 선이 아닌 곳을 누르면 닫는다
  useEffect(() => {
    if (!drawn?.alive.current || lineDrawn.length === 0) return;
    const { chart } = drawn;
    const onClick = (param: MouseEventParams<Time>) => {
      if (drawingCapture.current) return;
      if (!drawn.alive.current || !param.point || (param.paneIndex ?? 0) !== 0) return;
      setLinePick(nearestLine(param)?.pick ?? null);
    };
    chart.subscribeClick(onClick);
    return () => {
      if (drawn.alive.current) chart.unsubscribeClick(onClick);
    };
  }, [drawn, lineDrawn, nearestLine]);

  // 그 종류를 끄면 열린 카드도 닫는다
  useEffect(() => {
    if (linePick && ((linePick.kind === "channel" && !show.chan) || (linePick.kind === "trend" && !show.ltrend)
      || (linePick.kind === "long" && !show.long))) setLinePick(null);
  }, [linePick, show.chan, show.ltrend, show.long]);

  // #531 고른 추세선 강조 · 나머지 흐리게. 먼 선(far)을 고르면 그 선 값까지 가격축을 넓혀 보이게 한다
  useEffect(() => {
    for (const { line, series: s, base, alive } of trendDrawn) {
      if (!alive.current) continue;          // #983 지운 차트의 선은 건드리지 않는다
      const sel = pickedId != null && trendKey(line) === pickedId;
      const dim = pickedId != null && !sel;
      const alpha = dim ? "40" : line.state === "broken" ? "80" : "";
      s.applyOptions({
        color: `${base}${alpha}`,
        lineWidth: (sel ? Math.min(4, trendWidth(line) + 1) : trendWidth(line)) as 1 | 2 | 3 | 4,
        lastValueVisible: !dim,
        autoscaleInfoProvider: sel ? () => ({ priceRange: { minValue: line.price_now, maxValue: line.price_now } }) : () => null,
      });
    }
  }, [trendDrawn, pickedId]);

  // #531 추세선 가까이(10px)를 누르면 그 선을 고른다. 선이 아닌 곳을 누르면 고름을 푼다
  useEffect(() => {
    if (!drawn?.alive.current || trendDrawn.length === 0) return;
    const { chart, series } = drawn;
    const onClick = (param: MouseEventParams<Time>) => {
      if (drawingCapture.current) return;
      const pt = param.point;
      if (!pt || (param.paneIndex ?? 0) !== 0) return;
      const hit = nearestTrend(param);
      // 같은 자리에 더 가까운 계획선(#466)이 있으면 그쪽만 반응한다
      const planD = planLinePrices.reduce<number | null>((m, p) => {
        const c = series.priceToCoordinate(p);
        if (c == null) return m;
        const d = Math.abs(c - pt.y);
        return d <= 12 && (m == null || d < m) ? d : m;
      }, null);
      if (hit && (planD == null || hit.d <= planD)) pickTrend(hit.line);
      else if (pickedRef.current) pickTrend(null);
    };
    chart.subscribeClick(onClick);
    return () => {
      if (drawn.alive.current) chart.unsubscribeClick(onClick);
    };
  }, [drawn, trendDrawn, pickTrend, nearestTrend, planLinePrices]);

  // #531 Esc 로 고름을 푼다. 다른 것의 Esc 를 가로채지 않는다 — 맨 위 층(채팅 · 입력 칸 · 대화 상자)이 먼저.
  // 크게 보기는 그 Esc 처리 안에서 "메뉴 → 고름 → 닫기" 순서로 따로 푼다
  useEffect(() => {
    if (!pickedId || expanded) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      const t = e.target as HTMLElement | null;
      if (t?.closest?.("input, textarea, select, [contenteditable], [role=dialog]")) return;
      if (document.querySelector(".cw-panel:not([hidden])")) return;   // 열린 채팅은 채팅이 닫는다
      pickTrend(null);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [pickedId, pickTrend, expanded]);

  // #531 제어 모드: 기준(분석 당시 ↔ 지금)이 바뀌어 같은 선의 값이 새로 오면 바깥 카드도 새 값 · 기준으로
  useEffect(() => {
    if (onTrendPick && pickedLine) onTrendPick(pickedLine, when);
  }, [pickedLine, when]);

  return { markPos, pickMark };
}
