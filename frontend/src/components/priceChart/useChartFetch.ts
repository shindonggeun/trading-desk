import { useEffect, useMemo } from "react";
import { api, ApiError } from "../../api";
import { fakeLines, isLineTf } from "../../channelLines";
import type { LinesReport, LineTf } from "../../types";
import { usePoll } from "../../poll";
import { sameTicker } from "../../ticker";
import { beginnerLines } from "../../chartRead";
import { INTRADAY, baseCode, type ChartCtxProps } from "./model";
import type { useChartLayers } from "./useChartLayers";
import type { useReadingState } from "./useReadingState";
import type { useChartFeeds } from "./useChartFeeds";

type Ctx = Pick<ChartCtxProps, "ticker"> &
  Pick<ReturnType<typeof useReadingState>, "show" | "alertFrame" | "interval" | "beginner" | "readMarks"> &
  Pick<ReturnType<typeof useChartFeeds>, "setGapRep" | "setGapPick" | "setLinesRep" | "setLinePick" | "linesRep" | "drawn" | "quietReload" | "times" | "keepView" | "setCandles" | "setFailed" | "wanted" | "loadingOlder" | "refreshed" | "setFills"> &
  Pick<ReturnType<typeof useChartLayers>, "wantSr" | "mode" | "nowSr" | "setSrFailed" | "setNowSr">;

export function useChartFetch(c: Ctx) {
  const { wantSr, mode, show, nowSr, setSrFailed, ticker, setNowSr, setGapRep, setGapPick, alertFrame, interval, setLinesRep, setLinePick, linesRep, drawn, beginner, readMarks, quietReload, times, keepView, setCandles, setFailed, wanted, loadingOlder, refreshed, setFills } = c;
  useEffect(() => {
    // #466 갭 상자는 분석 당시 레벨(plan 모드)이 아니라 지금 레벨 응답의 gaps 를 쓴다
    if (!((wantSr && mode === "now") || show.gaps) || nowSr) return;
    let live = true;
    setSrFailed(false);
    api.levels(ticker).then((v) => live && setNowSr(v)).catch(() => live && setSrFailed(true));
    return () => {
      live = false;
    };
  }, [wantSr, mode, nowSr, ticker, show.gaps]);

  useEffect(() => {
    setGapRep(null);
    setGapPick(null);
    if (!show.gaps) return;
    let live = true;
    api.gaps(ticker).then((r) => live && setGapRep(r), () => {});   // 없으면 기존 #465 갭 띠만
    return () => {
      live = false;
    };
  }, [ticker, show.gaps]);

  // #612 평행 채널 · 짧은 추세선 — 분봉은 1분마다 다시 받는다(서버는 같은 마지막 봉 · 종가면 다시 계산하지 않는다).
  // DEV 에서 API 가 없으면(#611 전) 그린 봉으로 만든 가짜를 쓴다
  // The general 2h channel feed uses a different candle path from the confirmed alert chart.
  const wantLines = !alertFrame && (show.chan || show.ltrend || (show.long && interval === "1d")) && isLineTf(interval);
  useEffect(() => {
    setLinesRep(null);
    setLinePick(null);
  }, [ticker, interval, wantLines]);
  // #626 분봉은 1분, 일봉은 30분마다(가려진 탭은 쉰다)
  usePoll(wantLines && isLineTf(interval) ? `lines:${ticker}:${interval}` : null, () => api.lines(ticker, interval as LineTf), INTRADAY.has(interval) ? 60_000 : 30 * 60_000, {
    onData: (r) => setLinesRep(r),
    onError: (e) => { if (import.meta.env.DEV && e instanceof ApiError && e.status === 404) setLinesRep("fake"); },
  });
  const linesAll: LinesReport | null = useMemo(() => {
    if (linesRep !== "fake") return linesRep;
    if (!drawn || !isLineTf(drawn.interval)) return null;
    return fakeLines(drawn.rows.map((r) => r.bar), drawn.interval, ticker);
  }, [linesRep, drawn, ticker]);
  const lines: LinesReport | null = useMemo(
    () => (beginner && linesAll && linesAll.timeframe === interval ? beginnerLines(linesAll, readMarks) : linesAll),
    [beginner, linesAll, readMarks, interval]);

  // RSI 를 켜고 끄면 다시 받는다(서버가 30초 캐시) — RSI 는 봉과 같은 응답에 실린다.
  useEffect(() => {
    let live = true;
    const quiet = quietReload.current;
    // 과거 봉을 더 받을 땐 지금 차트를 둔 채 받는다(깜빡임 없이)
    if (times === 1 && !quiet) {
      keepView.current = null;
      setCandles(null);
    }
    quietReload.current = false;
    setFailed(false);
    api
      .candles(ticker, interval, wanted,
        [...(show.rsi ? ["rsi"] : []), ...(show.stoch ? ["stoch"] : []), ...(show.bb ? ["bb20"] : [])], alertFrame)
      .then((c) => {
        if (!live) return;
        if (alertFrame && (c.interval !== interval || !sameTicker(ticker, c.ticker))) setFailed(true);
        else setCandles(c);
      })
      .catch(() => {
        if (!live) return;
        if (times === 1 && !quiet) setFailed(true);
        else keepView.current = null;
      })
      .finally(() => {
        if (live) loadingOlder.current = false;
      });
    return () => {
      live = false;
      loadingOlder.current = false;
    };
  }, [ticker, interval, wanted, show.rsi, show.stoch, show.bb, refreshed, alertFrame]);

  // 현재 세션으로 복기를 조회한다. 권한이 없거나 조회에 실패하면 마커 없이 그린다.
  useEffect(() => {
    let live = true;
    setFills([]);
    api.review(180).then(
      ({ fills }) => live && setFills(fills.filter((f) => baseCode(f.ticker) === baseCode(ticker))),
      () => {},
    );
    return () => {
      live = false;
    };
  }, [ticker]);

  return { lines, wantLines };
}
