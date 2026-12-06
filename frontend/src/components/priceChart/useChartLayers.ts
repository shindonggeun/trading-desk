import { type ISeriesApi } from "lightweight-charts";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { api } from "../../api";
import { useEntryNow } from "../chartEntry";
import { nearestLevels } from "../chartBands";
import { loadMaOn, type MaOn, type MaPeriod, type PaneId, saveMaOn } from "../chartIndicators";
import { devExample, loadTrendFilter, passes, saveTrendFilter, trendKey, type TrendFilter } from "../../trendLines";
import type {
  BottomZone,
  ChartPattern,
  HsPattern,
  Fibonacci,
  Positioning,
  Projection,
  SrLevel,
  SupportResistance,
  Trendline,
  VolumeProfile,
} from "../../types";
import { PROJECTION_HORIZON } from "../chartProjection";
import { patternKey } from "../PatternCard";
import { Show, US_TICKER, Preset, OVERLAYS, applyPreset, NEAR_LEVELS, BEGINNER_MA, savePrefs, SrMode, Hover, type ChartCtxProps } from "./model";
import type { useReadingState } from "./useReadingState";

type Ctx = Pick<ChartCtxProps, "plan" | "onTrendPick" | "trendPick" | "ticker" | "onIntervalChange"> &
  Pick<ReturnType<typeof useReadingState>, "beginner" | "pickRead" | "show" | "interval" | "alertFrame" | "prefs" | "showSaved" | "preset" | "custom" | "setShow" | "setPreset" | "setCustom">;

export function useChartLayers(c: Ctx) {
  const { beginner, pickRead, plan, show, onTrendPick, trendPick, interval, ticker, alertFrame, prefs, showSaved, preset, custom, onIntervalChange, setShow, setPreset, setCustom } = c;
  // #550 이동평균 선마다 켜고 끄기(브라우저에 기억) · 보조 칸 이름표 위치 · 펼친 설명
  const [maOnSaved, setMaOn] = useState<MaOn>(loadMaOn);
  const maOn: MaOn = beginner ? BEGINNER_MA : maOnSaved;
  const flipMa = (n: MaPeriod) => {
    const next = { ...maOnSaved, [n]: !maOn[n] };
    if (beginner) pickRead({ beginner: false });
    setMaOn(next);
    saveMaOn(next);
  };
  const [paneTops, setPaneTops] = useState<Partial<Record<PaneId, number>>>({});
  const [paneHelp, setPaneHelp] = useState<PaneId | null>(null);
  // 한 화면에 차트가 여럿(본주 · 레버리지)이어도 범례 id 가 겹치지 않게
  const legendId = useId();
  // 지지 · 저항 — 기본은 그 분석이 에이전트에게 준 레벨(계획에 저장됨), 없으면(옛 분석) 지금 봉 기준.
  const saved = plan?.support_resistance?.levels?.length ? plan.support_resistance : null;
  const [srMode, setSrMode] = useState<SrMode | null>(null);
  const mode: SrMode = srMode ?? (saved ? "plan" : "now");
  const [nowSr, setNowSr] = useState<SupportResistance | null>(null);
  const [srFailed, setSrFailed] = useState(false);
  const [hover, setHover] = useState<Hover | null>(null);
  // 매 렌더 새 배열이면 선을 계속 다시 그린다 — 근거가 바뀔 때만.
  const sr: SrLevel[] = useMemo(
    () => (!show.sr ? [] : mode === "plan" ? saved?.levels ?? [] : nowSr?.levels ?? []),
    [show.sr, mode, saved, nowSr],
  );
  const srSource = mode === "plan" ? saved : nowSr;
  // 차트에 띠로 그릴 구역 — 기준가에서 가까운 지지 · 저항 3개씩(표시 메뉴 "모든 지지 · 저항" 이면 전부). 목록은 전부.
  const srShown: SrLevel[] = useMemo(
    () => (srSource?.reference_price != null ? nearestLevels(sr, srSource.reference_price, NEAR_LEVELS, show.all) : sr),
    [sr, srSource, show.all],
  );
  // 추세선 · 피보나치(#73) — 지지 · 저항과 같은 출처(분석 당시 / 지금)
  // #531 여러 스윙의 선 — 범례로 짧은 · 중간 · 긴 · 지지 · 저항을 켜고 끈다(개발 서버에서 #530 이 없으면 예시 값)
  const [trendFilter, setTrendFilterState] = useState<TrendFilter>(loadTrendFilter);
  const setTrendFilter = (f: TrendFilter) => { setTrendFilterState(f); saveTrendFilter(f); };
  const allTrends: Trendline[] = useMemo(
    () => (show.trend ? devExample(srSource?.trendlines ?? [], srSource?.reference_price) : []), [show.trend, srSource]);
  const trendLines: Trendline[] = useMemo(() => allTrends.filter((t) => passes(t, trendFilter)), [allTrends, trendFilter]);
  const [ownPick, setOwnPick] = useState<string | null>(null);
  const pickedId = onTrendPick ? trendPick ?? null : ownPick;
  const pickedLine = pickedId ? trendLines.find((t) => trendKey(t) === pickedId) ?? null : null;
  const pickTrend = useCallback((t: Trendline | null) => {
    if (onTrendPick) onTrendPick(t); else setOwnPick(t ? trendKey(t) : null);
  }, [onTrendPick]);
  const pickedRef = useRef(pickedId);
  pickedRef.current = pickedId;
  // 고른 선이 거르기 · 기준 바꾸기로 사라지면 고름도 푼다
  useEffect(() => { if (pickedId && !pickedLine) pickTrend(null); }, [pickedId, pickedLine, pickTrend]);
  const patterns: ChartPattern[] = useMemo(() => (show.pattern ? srSource?.patterns ?? [] : []), [show.pattern, srSource]);
  // #630 고른 패턴(목록 칩 · 다시 누르면 풀림) — 강조해 그리고 돌파 예상 구간 띠 · 꼭짓점 · 목표선 · 설명 카드
  const [patSel, setPatSel] = useState<string | null>(null);
  // #695 헤드앤숄더: 패턴 겹(삼각수렴과 같은 스위치)이 켜졌을 때 넥라인 · 목표
  const hsList: HsPattern[] = useMemo(() => (show.pattern ? srSource?.hs ?? [] : []), [show.pattern, srSource]);
  const picked = patterns.find((p) => patternKey(p) === patSel) ?? null;
  // #300 예상도: 이 봉 주기와 짝인 시간축만(일봉 · 1시간 · 5분). 모델 설명이 오는 중이면 20초 뒤 한 번 더 읽는다.
  const projFor = PROJECTION_HORIZON[interval];
  const [proj, setProj] = useState<Projection | null>(null);
  const [projFailed, setProjFailed] = useState(false);
  useEffect(() => {
    setProj(null);
    setProjFailed(false);
    if (!show.proj || !projFor) return;
    let alive = true;
    let again: number | undefined;
    const load = (tries: number) =>
      api.projection(ticker, projFor.horizon)
        .then((p) => {
          if (!alive) return;
          setProj(p);
          if (p.note_pending && tries < 3) again = window.setTimeout(() => load(tries + 1), 20_000);
        })
        .catch(() => alive && setProjFailed(true));
    load(0);
    return () => {
      alive = false;
      window.clearTimeout(again);
    };
  }, [show.proj, projFor, ticker]);
  const fib: Fibonacci | null = show.fib ? srSource?.fibonacci ?? null : null;
  // 매물대(#108) — 지지 · 저항과 같은 출처, 거래량이 없는 지수 · 옛 분석은 없다
  const vp: VolumeProfile | null = show.vp && srSource?.volume_profile?.bins.length ? srSource.volume_profile : null;
  const wantSr = show.sr || show.trend || show.pattern || show.fib || show.vp;
  // 분석 당시 값이면 "지금" 이라 하지 않는다 — 선은 오늘까지 그어도 거리 · 상태는 그때 기준
  const when = mode === "plan" ? "분석 당시" : "지금";
  const [trendDrawn, setTrendDrawn] = useState<{ line: Trendline; series: ISeriesApi<"Line">; base: string; alive: { current: boolean } }[]>([]);

  useEffect(() => savePrefs(alertFrame ? prefs.interval : interval, showSaved, preset, custom),
    [alertFrame, prefs.interval, interval, showSaved, preset, custom]);
  useEffect(() => onIntervalChange?.(interval), [interval, onIntervalChange]);
  const toggle = (k: keyof Show) => {
    // 초보 모드에서 손으로 고르면 그 모드를 끄고 저장해 둔 고름에서 — 보이던 칸만 뒤집는다
    const next = { ...showSaved, [k]: !show[k] };
    if (beginner) pickRead({ beginner: false });
    setShow(next);
    if (OVERLAYS.includes(k)) {   // 손으로 고르면 그 고름이 "직접"
      setPreset("custom");
      setCustom(next);
    }
  };
  const pickPreset = (p: Preset) => {
    if (beginner) pickRead({ beginner: false });
    setPreset(p);
    setShow((s) => (p === "custom" ? { ...custom, rsi: s.rsi, stoch: s.stoch } : applyPreset(s, p)));
  };

  // #158 옵션 벽 · 맥스 페인(#154 positioning) — 켤 때만 읽는다
  const [optionData, setOptionData] = useState<Positioning["options"] | null>(null);
  useEffect(() => {
    setOptionData(null);
    if (!show.opt || !US_TICKER.test(ticker)) return;
    let alive = true;
    api.positioning(ticker).then((p) => alive && setOptionData(p.options), () => {});
    return () => { alive = false; };
  }, [ticker, show.opt]);

  // #241 인생 타점(장기 바닥권, #240) 분할 매수 선 — "접근" 이상일 때만 그린다
  const [bottom, setBottom] = useState<BottomZone | null>(null);
  useEffect(() => {
    setBottom(null);
    if (!show.bz) return;
    let alive = true;
    api.bottomZone(ticker).then((z) => alive && setBottom(z), () => {});
    return () => { alive = false; };
  }, [ticker, show.bz]);
  // #313 지금가 기준 최적 타점(#312) — 분석 없이도
  const { entry, failed: entryFailed } = useEntryNow(ticker, show.entry);

  return { pickedRef, pickTrend, maOn, setPaneTops, wantSr, mode, nowSr, setSrFailed, setNowSr, optionData, bottom, vp, srShown, srSource, fib, trendDrawn, entry, trendLines, setTrendDrawn, pickedId, pickedLine, when, patterns, patSel, hsList, proj, setHover, sr, pickPreset, toggle, saved, setSrMode, entryFailed, flipMa, legendId, paneTops, paneHelp, setPaneHelp, hover, projFor, projFailed, allTrends, trendFilter, setTrendFilter, srFailed, setPatSel, picked };
}
