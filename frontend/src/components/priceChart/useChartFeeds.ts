import { type ISeriesApi } from "lightweight-charts";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, type Candles, type OscillatorView, type ReviewRow } from "../../api";
import { type LinePick } from "../ChannelLineCard";
import type { GapReport, LinesReport, OpenGap } from "../../types";
import { type DrawingQuote } from "../ChartDrawingPanel";
import { barsWanted, Drawn, type ChartCtxProps } from "./model";
import type { useReadingState } from "./useReadingState";

type Ctx = Pick<ChartCtxProps, "ticker"> &
  Pick<ReturnType<typeof useReadingState>, "interval" | "show" | "alertFrame">;

export function useChartFeeds(c: Ctx) {
  const { ticker, interval, show, alertFrame } = c;
   // "직접" 으로 돌아오면 이 고름으로
  const [candles, setCandles] = useState<Candles | null>(null);
  const drawingCapture = useRef(false);
  const [drawingActive, setDrawingActive] = useState(false);
  const captureDrawing = useCallback((active: boolean) => {
    drawingCapture.current = active;
    setDrawingActive(active);
  }, []);
  const drawingQuote = useRef<{ drawn: Drawn; quote: DrawingQuote } | null>(null);
  const recordDrawingQuote = useCallback((drawn: Drawn, quote: DrawingQuote | null) => {
    if (quote) drawingQuote.current = { drawn, quote };
    else if (drawingQuote.current?.drawn === drawn) drawingQuote.current = null;
  }, []);
  // 과거 봉 배수(1 · 2 · 4 …) — 종목 · 주기가 바뀌면 처음으로
  const [older, setOlder] = useState({ key: "", times: 1 });
  const olderKey = `${ticker}|${interval}`;
  const olderKeyRef = useRef(olderKey);
  olderKeyRef.current = olderKey;
  const times = older.key === olderKey ? older.times : 1;
  const wanted = barsWanted(interval, times, alertFrame);   // #1342 경로 진입 미리 받기(chartPrefetch.ts)와 같은 함수
  // 더 받은 뒤 새 차트에서 보던 자리를 지키려고: 받기 전 보이던 논리 범위와 봉 수
  const keepView = useRef<{ from: number; to: number; bars: number } | null>(null);
  // #654 실시간 값이 오래 끊겼다 돌아오면 봉을 다시 받는다 — 지우지 않고 받은 뒤 갈아 끼운다
  const [refreshed, setRefreshed] = useState(0);
  const quietReload = useRef(false);
  const loadingOlder = useRef(false);
  const [fills, setFills] = useState<ReviewRow[]>([]);
  // #334 체결 표에서 고른 체결(filled_at) — 그 봉의 마커를 크게
  const [pickedFill, setPickedFill] = useState<string | null>(null);
  // #578 세션 갭 메움 확률(#577 GET /api/gaps) — 띠 이름표와 띠를 누르면 여는 카드
  const [gapRep, setGapRep] = useState<GapReport | null>(null);
  const [gapPick, setGapPick] = useState<OpenGap | null>(null);
  const closeGap = useCallback(() => setGapPick(null), []);
  // #612 평행 채널 · 짧은 추세선(#611 /api/lines) — 이 주기(5m · 15m · 60m · 240m · 1d)의 선, 누른 선의 설명 카드
  const [linesRep, setLinesRep] = useState<LinesReport | "fake" | null>(null);
  const [linePick, setLinePick] = useState<LinePick | null>(null);
  const closeLine = useCallback(() => setLinePick(null), []);
  // #983 alive: 그 선을 붙인 차트가 살아 있는지 — 차트가 null 을 거치지 않고 바뀌면(과거 봉 더 받기 · 조용한 재요청) 한 렌더 동안 옛 선이 남는다
  const [lineDrawn, setLineDrawn] = useState<{ pick: LinePick; series: ISeriesApi<"Line">; alive: { current: boolean } }[]>([]);
  const [failed, setFailed] = useState(false);
  // #206 과열 · 침체 판정(일봉 · 주봉만 — 분봉 · 월 · 년봉은 일봉 판정을 배지로만)
  const [osc, setOsc] = useState<OscillatorView | null>(null);
  const oscInterval: "1d" | "1w" = interval === "1w" ? "1w" : "1d";
  useEffect(() => {
    if (!show.osc) return setOsc(null);
    let live = true;
    api.oscillator(ticker, oscInterval).then((v) => live && setOsc(v), () => live && setOsc(null));
    return () => {
      live = false;
    };
  }, [ticker, oscInterval, show.osc]);
  const [drawn, setDrawn] = useState<Drawn | null>(null);

  return { drawn, keepView, quietReload, setRefreshed, setGapRep, setGapPick, setLinesRep, setLinePick, linesRep, times, setCandles, setFailed, wanted, loadingOlder, refreshed, setFills, candles, setOlder, olderKeyRef, setDrawn, fills, pickedFill, osc, gapRep, lineDrawn, drawingCapture, setLineDrawn, linePick, drawingQuote, setPickedFill, recordDrawingQuote, captureDrawing, failed, drawingActive, gapPick, closeGap, closeLine };
}
