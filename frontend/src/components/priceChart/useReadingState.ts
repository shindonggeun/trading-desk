import { useEffect, useId, useMemo, useState } from "react";
import { api } from "../../api";
import type { ChartRead } from "../../types";
import { usePoll } from "../../poll";
import { confirmedNqMarkers } from "../../nqWeeklyOversold";
import { useNqWeeklyOversold } from "../../useNqWeeklyOversold";
import { sameTicker } from "../../ticker";
import { loadReadPrefs, marksOf, type ReadPrefs, refKinds, saveReadPrefs } from "../../chartRead";
import {
  weeklyPriceLines,
  Interval,
  Show,
  Preset,
  beginnerShow,
  loadPrefs,
  OutlookPrefs,
  loadOutlookPrefs,
  saveOutlookPrefs,
  type ChartCtxProps,
} from "./model";


type Ctx = Pick<ChartCtxProps, "initialInterval" | "lineAlert" | "readOpen" | "readable" | "ticker">;

export function useReadingState(c: Ctx) {
  const { initialInterval, lineAlert, readOpen, readable, ticker } = c;
  const [outlookPrefs, setOutlookPrefs] = useState(loadOutlookPrefs);
  const pickOutlook = (next: Partial<OutlookPrefs>) => {
    const p = { ...outlookPrefs, ...next };
    setOutlookPrefs(p);
    saveOutlookPrefs(p);
  };
  const [prefs] = useState(loadPrefs);
  const [interval, setBarInterval] = useState<Interval>(initialInterval ?? prefs.interval);
  const alertFrame = lineAlert?.interval === interval;
  const [showSaved, setShow] = useState<Show>(prefs.show);
  // #632 · #672 지금 이 차트 읽기 — 칸 켜기 · 초보 모드(기본 켬)는 이 브라우저에 기억, 초보 모드면 설명에 나온 선만 남긴다
  const [readPrefs, setReadPrefs] = useState<ReadPrefs>(() => {
    const p = loadReadPrefs();
    return readOpen ? { ...p, on: true } : p;
  });
  const pickRead = (next: Partial<ReadPrefs>) => setReadPrefs((cur) => {
    const out = { ...cur, ...next };
    saveReadPrefs(out);
    return out;
  });
  const readOn = readable && readPrefs.on;
  // 넓은 화면은 펼쳐 두고, 좁은 화면은 차트 위에 접어 둔다(번호 표식은 차트에 그대로)
  const [readExpanded, setReadExpanded] = useState(() => readOpen || typeof window === "undefined" || !window.matchMedia
    || window.matchMedia("(min-width: 1100px)").matches);
  const [chartRead, setChartRead] = useState<ChartRead | null>(null);
  const [readFailed, setReadFailed] = useState(false);
  useEffect(() => {
    setChartRead(null);
    setReadFailed(false);
  }, [ticker]);
  // 서버가 가장 짧은 봉이 끝날 때까지 한 답을 캐시한다 — 1분마다 물어도 새로 계산하는 건 봉이 끝날 때뿐
  usePoll(readOn ? `chart-read:${ticker}` : null, () => api.chartRead(ticker), 60_000, {
    // 서버 캐시가 같은 답을 주면 그대로 — 초보 모드의 선을 1분마다 지우고 다시 그리지 않게
    onData: (r) => { setChartRead((cur) => (cur && cur.ticker === r.ticker && cur.generated_at === r.generated_at ? cur : r)); setReadFailed(false); },
    onError: () => setReadFailed(true),
  });
  const weeklyRead = readOn && interval === "1w" && sameTicker(ticker, "NQ=F");
  const nqOversold = useNqWeeklyOversold(weeklyRead);
  const [nqMarkersOn, setNqMarkersOn] = useState(true);
  const [nqPicked, setNqPicked] = useState<string | null>(null);
  const nqDetailId = useId();
  const nqMatches = useMemo(() => nqOversold.view ? confirmedNqMarkers(nqOversold.view) : [], [nqOversold.view]);
  const nqSelected = nqPicked && nqMatches.some(item => item.week.start === nqPicked) ? nqPicked : null;
  useEffect(() => {
    if (!weeklyRead) setNqPicked(null);
  }, [weeklyRead]);
  const weeklyObservation = weeklyRead && !readFailed && sameTicker(ticker, chartRead?.ticker)
    ? chartRead?.weekly_drawdown
    : undefined;
  const weeklyLines = useMemo(() => weeklyPriceLines(weeklyObservation), [weeklyObservation]);
  const [weeklyOverlay, setWeeklyOverlay] = useState(false);
  useEffect(() => {
    if (!weeklyLines.length) setWeeklyOverlay(false);
  }, [weeklyLines.length]);
  const readFrame = useMemo(() => chartRead?.timeframes.find((f) => f.timeframe === interval && !f.error) ?? null, [chartRead, interval]);
  const readMarks = useMemo(() => (readOn ? marksOf(readFrame) : []), [readOn, readFrame]);
  const beginner = readOn && readPrefs.beginner && readMarks.length > 0;
  const readKinds = useMemo(() => refKinds(readMarks), [readMarks]);
  const show: Show = useMemo(() => (beginner ? beginnerShow(showSaved, readKinds) : showSaved), [beginner, showSaved, readKinds]);
  const [readPick, setReadPick] = useState<number | null>(null);
  // 번호가 다시 매겨지면(새 읽기 · 주기 · 종목) 고른 번호를 푼다 — 강조가 말없이 다른 선으로 옮겨 가지 않게
  useEffect(() => setReadPick(null), [ticker, interval, readOn, readMarks]);
  const readId = useId();
  const [preset, setPreset] = useState<Preset>(prefs.preset);
  const [custom, setCustom] = useState<Show>(prefs.custom);

  return { interval, show, weeklyRead, nqMarkersOn, nqMatches, setNqPicked, setReadExpanded, nqDetailId, readOn, chartRead, readFailed, beginner, pickRead, alertFrame, prefs, showSaved, preset, custom, setShow, setPreset, setCustom, readMarks, weeklyOverlay, weeklyLines, readPick, setReadPick, readId, outlookPrefs, setBarInterval, nqSelected, readFrame, readPrefs, readExpanded, weeklyObservation, setWeeklyOverlay, nqOversold, setNqMarkersOn, pickOutlook };
}
