import {
  CandlestickSeries,
  ColorType,
  createChart,
  createSeriesMarkers,
  HistogramSeries,
  LineSeries,
  LineStyle,
  PriceScaleMode,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef, useState } from "react";
import { price } from "../../format";
import { keepAxisLabelsApart, withAlpha } from "../chartBands";
import { crosshairTime, ticksClearOfLabels } from "../chartFormat";
import { levelsContradict } from "../../listLevels";
import { css } from "../../chartColors";
import { afterNextPaint } from "./afterPaint";
import {
  Interval,
  INTRADAY,
  LOG_SCALE,
  MAX_BARS,
  OLDER_EDGE,
  USER_MOVES,
  WALL_RANGE,
  WALLS_SHOWN,
  sizePanes,
  AUTOSCALE_MAX_GAP,
  fillBar,
  Key,
  toRows,
  pct,
  barFor,
  type ChartCtxProps,
} from "./model";
import type { useReadOverlays } from "./useReadOverlays";
import type { useChartFeeds } from "./useChartFeeds";
import type { useReadingState } from "./useReadingState";
import type { useChartLayers } from "./useChartLayers";

type Ctx = Pick<ChartCtxProps, "includeHighlightInScale" | "highlight" | "plan" | "planLabels" | "extraLines" | "tradeDate" | "ticker"> &
  Pick<ReturnType<typeof useReadingState>, "show" | "readOn" | "chartRead" | "readFailed"> &
  Pick<ReturnType<typeof useChartFeeds>, "candles" | "keepView" | "loadingOlder" | "setOlder" | "olderKeyRef" | "setDrawn" | "setFailed" | "drawn" | "fills" | "pickedFill" | "osc"> &
  Pick<ReturnType<typeof useReadOverlays>, "box"> &
  Pick<ReturnType<typeof useChartLayers>, "optionData" | "bottom">;

/** 첫 차트를 차트 읽기 답을 기다리며 미루는 최대 시간(ms, 봉이 온 때부터) */
const FIRST_DRAW_WAIT = 300;
/** 페이지를 연 뒤 첫 차트인가 — 기다림은 페이지 첫 그리기(LCP)에만. 앱 안 종목 전환(재마운트)은 지금처럼 바로 그린다 */
let pageFirstChart = true;

export function useChartBuild(c: Ctx) {
  const { readOn, chartRead, readFailed, box, candles, keepView, loadingOlder, setOlder, olderKeyRef, setDrawn, setFailed, includeHighlightInScale, highlight, drawn, show, optionData, plan, planLabels, extraLines, bottom, tradeDate, fills, ticker, pickedFill, osc } = c;
  // 차트 · 봉 · 거래량 · RSI — 봉이 바뀔 때만 새로 만든다(계획 · 체결이 늦게 와도 확대 · 이동 상태가 유지된다).
  // #1342 페이지의 첫 차트는 차트 읽기 글(휴대폰 LCP 요소)이 먼저 화면에 나간 다음 프레임에 만든다 — 차트 생성 · 첫 캔버스
  // 그리기(CPU 4배에서 200ms 남짓)가 그 글의 그리기를 막았다. 읽기 칸이 없거나 답 · 실패가 왔으면 바로, 늦어도 봉이 온 뒤
  // FIRST_DRAW_WAIT 뒤에는 만든다. 그 밖의 생성(주기 · 과거 봉 · 종목 전환 · 다른 화면)은 지금처럼 같은 커밋에서
  // 렌더 중에는 읽기만 — 커밋되지 않고 버려지는 렌더(동시 렌더 · 재시도)가 표시를 먼저 써 버리지 않게, 지우기는 마운트 effect 에서
  // 가려진 탭(가운데 클릭으로 연 차트)은 rAF 가 멈춰 미루면 탭을 볼 때 생성이 몰린다 — 그때는 지금처럼 바로 만든다
  const [waitsForRead] = useState(() => pageFirstChart && document.visibilityState !== "hidden");
  useEffect(() => { pageFirstChart = false; }, []);
  const builtOnce = useRef(!waitsForRead);
  const readSettled = !readOn || chartRead != null || readFailed;
  const [waitOver, setWaitOver] = useState(false);
  const hasBars = !!candles && candles.bars.length > 0;
  useEffect(() => {
    if (builtOnce.current || readSettled || !hasBars) return;
    const t = window.setTimeout(() => setWaitOver(true), FIRST_DRAW_WAIT);
    return () => window.clearTimeout(t);
  }, [readSettled, hasBars]);
  const firstGo = builtOnce.current || readSettled || waitOver;
  useEffect(() => {
    const el = box.current;
    if (!el || !candles || candles.bars.length === 0 || !firstGo) return;
    if (!builtOnce.current) {
      builtOnce.current = true;
      let undo: (() => void) | void;
      const cancel = afterNextPaint(() => { undo = build(el, candles); });
      return () => { cancel(); undo?.(); };
    }
    return build(el, candles);
    // 첫 생성 뒤에는 builtOnce 가 firstGo 를 늘 true 로 잡아 둔다(그 전의 true → false 는 아무것도 하지 않고 돌아간다)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [candles, firstGo]);

  function build(el: HTMLDivElement, candles: NonNullable<Ctx["candles"]>): (() => void) | void {
    const iv = candles.interval as Interval;
    const intraday = INTRADAY.has(iv);
    let chart: IChartApi | null = null;
    const alive = { current: true };
    let untouch = () => {};
    try {
      const up = css("--up");
      const down = css("--down");
      const grid = css("--border");
      chart = createChart(el, {
        autoSize: true,
        layout: {
          background: { type: ColorType.Solid, color: "transparent" },
          textColor: css("--muted"),
          fontFamily: getComputedStyle(document.body).fontFamily,
          panes: { separatorColor: grid },
        },
        grid: { vertLines: { color: grid }, horzLines: { color: grid } },
        rightPriceScale: { borderColor: grid },
        // 분봉은 시 · 분까지(시각은 한국 시각), 창 크기를 바꿔도 보던 기간 유지
        timeScale: { borderColor: grid, lockVisibleTimeRangeOnResize: true, timeVisible: intraday, secondsVisible: false },
        // #434 가격 표기는 시리즈 priceFormat 에서 — 차트 전체 priceFormatter 는 시리즈의 눈금 포맷(tickmarksFormatter)을 덮는다
        localization: { locale: "ko-KR", timeFormatter: crosshairTime },
      });
      const rows = toRows(candles.bars, intraday, candles.ticker);
      const time = (k: Key) => (intraday ? (k as UTCTimestamp) : (k as Time));
      // #434 지금가 · 타점 라벨 가까운 눈금은 비운다(뒤로 비쳐 겹쳐 보였다)
      const series: ISeriesApi<"Candlestick"> = chart.addSeries(CandlestickSeries, {
        upColor: up, downColor: down, borderUpColor: up, borderDownColor: down, wickUpColor: up, wickDownColor: down,
        priceFormat: { type: "custom", minMove: 0.01, formatter: (v: number) => price(v), tickmarksFormatter: ticksClearOfLabels(() => [series], price) },
      });
      series.priceScale().applyOptions({
        // 거래량은 트레이딩뷰처럼 아래쪽에 반투명하게 겹친다 — 큰 여백은 넓은 가격 범위에서 음수 눈금을 만들었다(#206)
        scaleMargins: { top: 0.08, bottom: 0.1 },
        mode: LOG_SCALE.has(iv) ? PriceScaleMode.Logarithmic : PriceScaleMode.Normal,
      });
      series.setData(rows.map(({ key, bar }) => ({ time: time(key), open: bar.open, high: bar.high, low: bar.low, close: bar.close })));
      const volume = chart.addSeries(HistogramSeries, { priceFormat: { type: "volume" }, priceScaleId: "", lastValueVisible: false, priceLineVisible: false });
      volume.priceScale().applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
      volume.setData(rows.map(({ key, bar }) => ({ time: time(key), value: bar.volume, color: (bar.close >= bar.open ? up : down) + "55" })));

      // RSI(14) — 아래 패널(시간축 공유라 확대 · 이동이 같이 움직인다), 30 · 70 점선.
      let rsi: ISeriesApi<"Line"> | null = null;
      const osc = (v: number) => v.toFixed(0);
      if (candles.indicators?.includes("rsi14")) {
        const own: ISeriesApi<"Line">[] = [];
        rsi = chart.addSeries(LineSeries, {
          color: css("--warn"), lineWidth: 2, priceLineVisible: false, lastValueVisible: true,
          // #434 작은 패널에서 70 · 30 라벨과 눈금 80 · 0 이 겹쳐 "70/80" 으로 보였다 — 라벨 가까운 눈금은 비운다
          priceFormat: { type: "custom", formatter: osc, tickmarksFormatter: ticksClearOfLabels(() => own, osc), minMove: 0.01 },
          autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 100 } }),
        }, 1);
        // RSI 축은 늘 0~100 일반 눈금 — 주 · 월 · 년봉의 로그 눈금이 번지지 않게.
        own.push(rsi);
        rsi.priceScale().applyOptions({ mode: PriceScaleMode.Normal, scaleMargins: { top: 0.08, bottom: 0.08 } });
        rsi.setData(rows.flatMap(({ key, bar }) => (bar.rsi == null ? [] : [{ time: time(key), value: bar.rsi }])));
        const muted = css("--muted");
        // #550 기준선 옆 짧은 이름표
        for (const [lv, name] of [[70, "과열"], [30, "과매도"]] as const) rsi.createPriceLine({ price: lv, color: muted, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: name });
      }

      // #206 볼린저밴드(20, 2σ) — 가격 패널, 상 · 하단 실선 · 가운데 점선
      if (candles.indicators?.includes("bb20")) {
        const band = css("--muted");
        for (const [k, style] of [["upper", LineStyle.Solid], ["mid", LineStyle.Dotted], ["lower", LineStyle.Solid]] as const) {
          const line = chart.addSeries(LineSeries, { color: band, lineWidth: 1, lineStyle: style, priceLineVisible: false,
            lastValueVisible: false, crosshairMarkerVisible: false });
          line.setData(rows.flatMap(({ key, bar }) => (bar.bb20 ? [{ time: time(key), value: bar.bb20[k] }] : [])));
        }
      }

      // #206 스토캐스틱(14, 1, 3) — RSI 아래 패널, %K 실선 · %D 점선, 20 · 80 점선
      let stoch: ISeriesApi<"Line"> | null = null;
      if (candles.indicators?.includes("stoch")) {
        const pane = rsi ? 2 : 1;
        const own: ISeriesApi<"Line">[] = [];
        const scale = { autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 100 } }),
          priceFormat: { type: "custom" as const, formatter: osc, tickmarksFormatter: ticksClearOfLabels(() => own, osc), minMove: 0.01 } };
        stoch = chart.addSeries(LineSeries, { color: css("--accent"), lineWidth: 2, priceLineVisible: false,
          lastValueVisible: true, ...scale }, pane);
        own.push(stoch);
        stoch.priceScale().applyOptions({ mode: PriceScaleMode.Normal, scaleMargins: { top: 0.08, bottom: 0.08 } });
        stoch.setData(rows.flatMap(({ key, bar }) => (bar.stoch_k == null ? [] : [{ time: time(key), value: bar.stoch_k }])));
        const d = chart.addSeries(LineSeries, { color: css("--warn"), lineWidth: 1, lineStyle: LineStyle.Dashed,
          priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, ...scale }, pane);
        d.setData(rows.flatMap(({ key, bar }) => (bar.stoch_d == null ? [] : [{ time: time(key), value: bar.stoch_d }])));
        const muted = css("--muted");
        for (const [lv, name] of [[80, "과열"], [20, "침체"]] as const) stoch.createPriceLine({ price: lv, color: muted, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: name });
      }
      sizePanes(chart, el);

      // 과거 봉을 더 받은 뒤면 보던 자리 그대로(앞에 붙은 봉 수만큼 밀어서), 아니면 전체
      const kept = keepView.current;
      keepView.current = null;
      if (kept) {
        const added = rows.length - kept.bars;
        chart.timeScale().setVisibleLogicalRange({ from: kept.from + added, to: kept.to + added });
      } else {
        chart.timeScale().fitContent();
      }
      // 왼쪽 끝 가까이 끌면 과거 봉을 더 — 요청만큼 다 왔을 때만(보관 한도 · 상장 이후 끝이면 멈춘다)
      const more = !candles.truncated && rows.length < MAX_BARS;
      const ts = chart.timeScale();
      if (more) {
        // #1265 사람이 차트를 끌거나 확대 · 축소한 뒤에만. 처음 그린 전체 보기(fitContent)는 왼쪽 끝이 첫 봉이라
        // 손대기 전에 두 배를 다시 받고 차트를 한 번 더 만들었다(전망 원뿔이 범위를 넓힐 때도 같다)
        let touched = !!kept;
        const touch = () => { touched = true; };
        for (const type of USER_MOVES) el.addEventListener(type, touch, { capture: true, passive: true });
        untouch = () => { for (const type of USER_MOVES) el.removeEventListener(type, touch, { capture: true }); };
        ts.subscribeVisibleLogicalRangeChange((r) => {
          if (!touched || !r || r.from > OLDER_EDGE || loadingOlder.current || !alive.current) return;
          loadingOlder.current = true;
          keepView.current = { from: r.from, to: r.to, bars: rows.length };
          setOlder((o) => ({ key: olderKeyRef.current, times: (o.key === olderKeyRef.current ? o.times : 1) * 2 }));
        });
      }
      setDrawn({ chart, series, volume, rsi, stoch, markers: createSeriesMarkers(series, []), rows, ticker: candles.ticker,
        source: candles.source ?? null, intraday, interval: iv, lastClose: rows[rows.length - 1].bar.close, alive });
    } catch {
      untouch();
      chart?.remove(); // 봉 데이터가 이상하면 앱 전체가 아니라 차트만 실패로
      setFailed(true);
      return;
    }
    const made = chart;
    return () => {
      alive.current = false;
      untouch();
      setDrawn(null);
      made.remove();
    };
  }

  // 계획선 · 마커 · 축 범위 — 차트를 다시 만들지 않고 갈아 끼운다. 끈 선은 축 범위에서도 뺀다.
  const selectedScalePrice = includeHighlightInScale ? highlight : null;
  const highlightRef = useRef(highlight);
  highlightRef.current = highlight;
  useEffect(() => {
    if (!drawn?.alive.current) return;
    const { series, markers, rows, intraday, lastClose } = drawn;
    const nearPrice = (v: number) => Math.abs(v - lastClose) / lastClose <= WALL_RANGE;
    const optionLines: [number, string, string, LineStyle][] = show.opt && optionData ? [
      ...optionData.call_walls.filter((w) => nearPrice(w.strike)).slice(0, WALLS_SHOWN)
        .map((w): [number, string, string, LineStyle] => [w.strike, "콜벽", css("--sr-resistance"), LineStyle.Dashed]),
      ...optionData.put_walls.filter((w) => nearPrice(w.strike)).slice(0, WALLS_SHOWN)
        .map((w): [number, string, string, LineStyle] => [w.strike, "풋벽", css("--sr-support"), LineStyle.Dashed]),
      ...(optionData.max_pain.strike != null && nearPrice(optionData.max_pain.strike)
        ? [[optionData.max_pain.strike, "맥스페인", css("--warn"), LineStyle.SparseDotted] as [number, string, string, LineStyle]]
        : []),
    ] : [];
    // #436 진입을 사이에 두지 않는 등급상 타점(손절 = 목표 등)은 그리지 않는다 — 조건선 · 띠는 그대로
    const ownLevels: [number | null | undefined, string, string, LineStyle][] = levelsContradict(plan) ? [] : [
      // #466 근거가 있으면 "롱 진입 · 갭 메움" 처럼 시나리오 · 근거 한 단어, 관망 계획은 시나리오 색
      [plan?.entry_price, planLabels?.entry_price?.title ?? "진입", planLabels?.entry_price?.color ?? css("--accent"), LineStyle.Solid],
      // #311 손절 = 손실색 · 목표 = 이익색(롱 · 숏 어느 관점이든 같은 뜻)
      [plan?.stop_loss, planLabels?.stop_loss?.title ?? "손절", planLabels?.stop_loss?.color ?? css("--danger"), LineStyle.Solid],
      [plan?.price_target, planLabels?.price_target?.title ?? "목표", planLabels?.price_target?.color ?? css("--ok"), LineStyle.Solid],
    ];
    const planLines: [number | null | undefined, string, string, LineStyle][] = show.levels
      ? [
          ...ownLevels,
          ...(extraLines ?? []).map(
            (l): [number, string, string, LineStyle] => [l.price, l.label, l.color, l.dashed ? LineStyle.Dotted : LineStyle.Solid],
          ),
        ]
      : [];
    const made: IPriceLine[] = [];
    const labelled: IPriceLine[] = [];
    for (const [value, title, color, lineStyle] of planLines) {
      if (value == null) continue;
      const line = series.createPriceLine({ price: value, title, color, lineWidth: 2, lineStyle, axisLabelVisible: true });
      made.push(line);
      labelled.push(line);
    }
    // 옵션 벽은 축 라벨 없이 선 위 제목만 — 타점 라벨을 가리지 않고, 가격 축도 늘이지 않는다(분봉에서 봉이 납작해진다)
    for (const [value, title, color, lineStyle] of optionLines) {
      made.push(series.createPriceLine({ price: value, title, color, lineWidth: 1, lineStyle, axisLabelVisible: false }));
    }
    // #241 인생 타점 줍줍 선: 단계별 가격(비중) · 계획 접는 선 — 옵션 벽처럼 축 라벨 · 축 범위 없이
    if (show.bz && bottom?.supported && (bottom.stage === "approach" || bottom.stage === "bottom")) {
      const color = css("--long");
      // #310 지금가가 이미 지나간 옛 단계는 그리지 않는다
      for (const s of (bottom.ladder ?? []).filter((x) => x.status !== "passed")) {
        made.push(series.createPriceLine({ price: s.price, title: `줍줍${s.step} ${s.weight_pct}%`, color: withAlpha(color, 0.7),
          lineWidth: 1, lineStyle: LineStyle.Dotted, axisLabelVisible: false }));
      }
      const voidAt = bottom.invalidation?.monthly_close_below;
      if (voidAt != null) {
        made.push(series.createPriceLine({ price: voidAt, title: "바닥 판단 접기(월봉)", color: css("--muted"),
          lineWidth: 1, lineStyle: LineStyle.SparseDotted, axisLabelVisible: false }));
      }
    }
    // 오른쪽 축의 가까운 라벨은 하나로(좌표는 그려진 뒤에 나온다)
    const stopLabels = keepAxisLabelsApart(drawn.chart, series, labelled, 16, () => drawn.alive.current);
    const near = planLines.map(([v]) => v).filter((v): v is number => v != null && Math.abs(v - lastClose) / lastClose <= AUTOSCALE_MAX_GAP);
    if (selectedScalePrice != null) near.push(selectedScalePrice);
    series.applyOptions({
      autoscaleInfoProvider: (base: () => { priceRange: { minValue: number; maxValue: number } } | null) => {
        const r = base();
        if (!r || near.length === 0) return r;
        return { ...r, priceRange: { minValue: Math.min(r.priceRange.minValue, ...near), maxValue: Math.max(r.priceRange.maxValue, ...near) } };
      },
    });

    const up = css("--up");
    const down = css("--down");
    const keys = rows.map((r) => r.key);
    const time = (k: Key) => (intraday ? (k as UTCTimestamp) : (k as Time));
    const list: { key: Key; m: Omit<SeriesMarker<Time>, "time"> }[] = [];
    if (show.analysis) {
      // 분봉: 분석한 거래일의 첫 봉, 일봉 이상: 그 날짜가 든 봉
      // 주말 · 휴장일 분석이면 그 전 거래일 — 일봉과 같은 규칙
      const day = intraday ? barFor(rows.map((r) => r.day), tradeDate) : null;
      const at = intraday ? (day == null ? null : rows.find((r) => r.day === day)?.key ?? null) : barFor(keys, tradeDate);
      if (at != null) list.push({ key: at, m: { position: "aboveBar", shape: "arrowDown", color: css("--warn"), text: "분석" } });
    }
    if (show.fills) {
      // #334 같은 봉의 체결은 하나로 — 매수만 ↑ · 매도만 ↓ · 둘 다 ●, 글자 없이 작게(가격은 옆 표에). 표에서 고른 날은 크게.
      const byBar = new Map<Key, { buy: boolean; sell: boolean; picked: boolean }>();
      for (const f of fills) {
        const at = fillBar(f, rows, intraday, ticker);
        if (at == null) continue;
        const g = byBar.get(at) ?? { buy: false, sell: false, picked: false };
        if (f.side === "BUY") g.buy = true;
        else g.sell = true;
        if (f.filled_at === pickedFill) g.picked = true;
        byBar.set(at, g);
      }
      for (const [at, g] of byBar) {
        const size = g.picked ? 1.6 : 0.7;
        const text = g.picked ? "선택한 체결" : "";
        if (g.buy && g.sell) list.push({ key: at, m: { position: "aboveBar", shape: "circle", size, color: css("--warn"), text } });
        else if (g.buy) list.push({ key: at, m: { position: "belowBar", shape: "arrowUp", size, color: up, text } });
        else list.push({ key: at, m: { position: "aboveBar", shape: "arrowDown", size, color: down, text } });
      }
    }
    if (show.osc && osc && !intraday && osc.interval === (drawn.interval === "1w" ? "1w" : drawn.interval === "1d" ? "1d" : null)) {
      // RSI 극단만 점으로(스토캐스틱은 너무 자주 닿아 차트를 덮는다 — 근거는 배지 문장에), 글자는 짧게 · 좁은 화면은 점만
      const narrow = (box.current?.clientWidth ?? 1000) < 600;
      for (const e of osc.own.episodes ?? []) {
        if (!e.kind.startsWith("rsi")) continue;
        const at = barFor(keys, e.at.slice(0, 10));
        if (at == null || at === keys[0]) continue;          // before the chart's first bar
        const hot = e.kind.endsWith("hot");
        const text = narrow ? "" : `${hot ? "과열" : "침체"}${e.ret20 != null ? ` ${pct(e.ret20)}` : ""}`;
        list.push({ key: at, m: { position: hot ? "aboveBar" : "belowBar", shape: "circle", size: 0.6,
          color: hot ? css("--warn") : css("--accent"), text } });
      }
    }
    list.sort((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
    markers.setMarkers(list.map(({ key, m }) => ({ ...m, time: time(key) }) as SeriesMarker<Time>));
    return () => {
      // 봉이 바뀌면 차트 effect 가 먼저 chart.remove() 한다 — 그때는 지울 선도 이미 없다.
      stopLabels(drawn.alive.current);
      if (drawn.alive.current) for (const line of made) series.removePriceLine(line);
    };
  }, [drawn, plan, fills, pickedFill, tradeDate, ticker, show.levels, show.analysis, show.fills, extraLines, show.opt, optionData, show.osc, osc, show.bz, bottom, planLabels, selectedScalePrice]);

  return { highlightRef };
}
