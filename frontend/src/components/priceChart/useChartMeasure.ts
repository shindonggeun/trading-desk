import { LineSeries, type MouseEventParams, type ISeriesApi, type Time, type UTCTimestamp } from "lightweight-charts";
import { useEffect, useMemo, useRef } from "react";
import { price } from "../../format";
import { MA_PERIODS, type MaPeriod, type PaneId, sma } from "../chartIndicators";
import { css } from "../../chartColors";
import { Key } from "./model";
import type { useChartFeeds } from "./useChartFeeds";
import type { useReadingState } from "./useReadingState";
import type { useChartLayers } from "./useChartLayers";
import type { useReadOverlays } from "./useReadOverlays";

type Ctx = Pick<ReturnType<typeof useReadingState>, "show"> &
  Pick<ReturnType<typeof useChartFeeds>, "drawn"> &
  Pick<ReturnType<typeof useReadOverlays>, "box"> &
  Pick<ReturnType<typeof useChartLayers>, "maOn" | "setPaneTops">;

export function useChartMeasure(c: Ctx) {
  const { drawn, show, maOn, box, setPaneTops } = c;
  // #550 이동평균(SMA) — 봉 종가로 계산, 앞쪽 n-1 봉은 비운다
  const maValues = useMemo(() => {
    if (!drawn) return null;
    const closes = drawn.rows.map((r) => r.bar.close);
    return Object.fromEntries(MA_PERIODS.map((n) => [n, sma(closes, n)])) as Record<MaPeriod, (number | null)[]>;
  }, [drawn]);
  const maShown = show.ma && !!maValues;
  // #550 이동평균선 — 가는 선, 축 범위 · 마지막 값 라벨 없이(가격 축을 늘이거나 타점 라벨과 겹치지 않게). 켜고 끌 때 차트는 그대로
  useEffect(() => {
    if (!drawn?.alive.current || !maValues || !show.ma) return;
    const { chart, rows, intraday } = drawn;
    const time = (k: Key) => (intraday ? (k as UTCTimestamp) : (k as Time));
    const added: ISeriesApi<"Line">[] = [];
    try {
      for (const n of MA_PERIODS) {
        if (!maOn[n]) continue;
        const s = chart.addSeries(LineSeries, { color: css(`--ma${n}`), lineWidth: 1, priceLineVisible: false,
          lastValueVisible: false, crosshairMarkerVisible: false, autoscaleInfoProvider: () => null });
        added.push(s);
        s.setData(rows.flatMap(({ key }, i) => (maValues[n][i] == null ? [] : [{ time: time(key), value: maValues[n][i] as number }])));
      }
    } catch {
      /* 이동평균을 못 그려도 차트는 그대로 */
    }
    return () => {
      if (!drawn.alive.current) return;
      for (const s of added) chart.removeSeries(s);
    };
  }, [drawn, maValues, show.ma, maOn]);

  // #550 보조 칸 이름표 자리 — 칸 높이는 창 크기 · 크게 보기에 따라 바뀌므로 그릴 때와 크기가 바뀔 때 다시 잰다.
  // 거래량은 가격 칸 아래쪽(축 여백 0.82)에 겹쳐 있다.
  useEffect(() => {
    const el = box.current;
    if (!drawn?.alive.current || !el) {
      setPaneTops({});
      return;
    }
    const measure = () => {
      if (!drawn.alive.current) return;
      const panes = drawn.chart.panes();
      const h = panes.map((p) => p.getHeight());
      const tops: Partial<Record<PaneId, number>> = { vol: Math.round(h[0] * 0.82) };
      let y = h[0] + 1;
      for (let i = 1; i < panes.length; i++) {
        if (i === 1 && drawn.rsi) tops.rsi = y;
        else if (drawn.stoch && (i === 2 || !drawn.rsi)) tops.stoch = y;
        y += h[i] + 1;
      }
      setPaneTops((prev) => (JSON.stringify(prev) === JSON.stringify(tops) ? prev : tops));
    };
    const frame = requestAnimationFrame(measure);
    const ro = new ResizeObserver(() => requestAnimationFrame(measure));
    ro.observe(el);
    return () => {
      cancelAnimationFrame(frame);
      ro.disconnect();
    };
  }, [drawn]);

  // 십자선 범례: 커서(모바일은 누른 채로) 아래 봉의 시가 · 고가 · 저가 · 종가 · 거래량 · RSI.
  // 마우스가 움직일 때마다 렌더하지 않게 DOM 을 직접 고친다.
  const ohlc = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!drawn?.alive.current) return;
    const { chart, series, volume, rsi, stoch, rows } = drawn;
    const last = rows[rows.length - 1];
    const write = (o: number, h: number, l: number, c: number, v: number | null, r: number | null, prev: number | null,
      k: number | null = null, d: number | null = null, idx = -1) => {
      const el = ohlc.current;
      if (!el) return;
      const chg = prev ? ((c - prev) / prev) * 100 : null;
      const tone = c >= o ? "up" : "down";
      el.replaceChildren();
      const add = (label: string, value: string, cls = "") => {
        const span = document.createElement("span");
        if (label) {
          const i = document.createElement("i");
          i.textContent = label;
          span.append(i, " ");
        }
        const strong = document.createElement("b");
        strong.textContent = value;
        if (cls) strong.className = cls;
        span.append(strong);
        el.appendChild(span);
      };
      add("시", price(o), tone); add("고", price(h), tone); add("저", price(l), tone); add("종", price(c), tone);
      // #627 색만으로 오름 · 내림을 가르지 않게 ▲▼ 와 부호를 같이
      if (chg != null) add("", `${chg > 0 ? "▲ +" : chg < 0 ? "▼ " : ""}${chg.toFixed(2)}%`, chg >= 0 ? "up" : "down");
      if (v != null) add("거래량", v.toLocaleString("ko-KR"));
      if (r != null) add("RSI", r.toFixed(1));
      if (stoch && k != null) add("스토캐스틱", `${k.toFixed(0)}${d != null ? ` / ${d.toFixed(0)}` : ""}`);
      // #550 커서 봉의 이동평균 값 — 켠 선만, 선 색으로
      if (maShown && maValues && idx >= 0) {
        for (const n of MA_PERIODS) {
          const m = maOn[n] ? maValues[n][idx] : null;
          if (m != null) add(`MA${n}`, price(m), `ma-v ma-${n}`);
        }
      }
    };
    const showLast = () => {
      const prev = rows.length > 1 ? rows[rows.length - 2].bar.close : null;
      write(last.bar.open, last.bar.high, last.bar.low, last.bar.close, last.bar.volume, last.bar.rsi ?? null, prev,
        last.bar.stoch_k ?? null, last.bar.stoch_d ?? null, rows.length - 1);
    };
    showLast();
    const onMove = (param: MouseEventParams<Time>) => {
      const bar = param.seriesData.get(series) as { open?: number; high?: number; low?: number; close?: number } | undefined;
      if (!param.point || bar?.close == null) return showLast();
      const v = param.seriesData.get(volume) as { value?: number } | undefined;
      const r = rsi ? (param.seriesData.get(rsi) as { value?: number } | undefined) : undefined;
      const i = param.logical != null ? Math.round(param.logical as number) : -1;
      const prev = i > 0 && rows[i - 1] ? rows[i - 1].bar.close : null;
      const here = i >= 0 ? rows[i]?.bar : undefined;
      write(bar.open ?? bar.close, bar.high ?? bar.close, bar.low ?? bar.close, bar.close, v?.value ?? null, r?.value ?? null, prev,
        here?.stoch_k ?? null, here?.stoch_d ?? null, here ? i : -1);
    };
    chart.subscribeCrosshairMove(onMove);
    return () => {
      ohlc.current?.replaceChildren(); // 다른 주기를 불러오는 동안 이전 봉 값을 남기지 않게
      if (drawn.alive.current) chart.unsubscribeCrosshairMove(onMove);
    };
  }, [drawn, maShown, maValues, maOn]);

  return { ohlc, maShown, maValues };
}
