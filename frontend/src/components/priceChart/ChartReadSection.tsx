import { TF_KO } from "../../channelLines";
import WeeklyDrawdownGuide from "../WeeklyDrawdownGuide";
import NqWeeklyOversoldPanel from "../NqWeeklyOversoldPanel";
import DailyResistancePanel from "../DailyResistancePanel";
import { isDailyResistanceExample } from "../../dailyResistance";
import TrendFollowPanel from "../TrendFollowPanel";
import { trendSummaryLine } from "../../trendFollow";
import { sameTicker } from "../../ticker";
import AccumulationPanel from "../AccumulationPanel";
import { Interval } from "./model";

import ChartReadPanel from "../ChartReadPanel";
import type { ChartAll } from "./ctx";

/** #1256 '지금 이 차트 읽기' 칸 — 첫 그리기에 필요 없어 읽기 모드를 켰을 때만 받는다(lazy) */
export default function ChartReadSection({ c }: { c: ChartAll }) {
  const { ticker, interval, setBarInterval, pickRead, weeklyRead, nqSelected, readMarks, readPick, pickMark, chartRead, readFailed, readFrame, readPrefs, beginner, readId, readExpanded, setReadExpanded, selectedAccumulation, trendObservation, trendTargets, trendActive, pickTrendFollow, trendPractices, setTrendPractice, dailyObservation, dailyEvidence, dailyTarget, dailyActive, toggleDailyResistance, dailyRead, dailyResponse, weeklyObservation, weeklyLines, weeklyOverlay, setWeeklyOverlay, nqOversold, nqMarkersOn, setNqMarkersOn, setNqPicked, nqDetailId, selectAccumulationView } = c;
  return (
    <ChartReadPanel read={chartRead} failed={readFailed} frame={readFrame} interval={interval}
      onInterval={(tf) => setBarInterval(tf as Interval)} marks={readMarks} picked={readPick} onPick={(n) => pickMark(n, "panel")}
      beginner={readPrefs.beginner} applied={beginner} onBeginner={(b) => pickRead({ beginner: b })} idPrefix={readId}
      open={readExpanded} onToggle={setReadExpanded} selectedAccumulation={selectedAccumulation}
      trendLine={trendObservation ? `${interval !== "1d" ? "일봉 " : ""}${trendSummaryLine(trendObservation)}` : null}
      trendFollow={trendObservation ? (
        <TrendFollowPanel observation={trendObservation} interval={interval} intervalKo={TF_KO[interval] ?? interval}
          focus={{
            available: (key) => trendTargets.has(key),
            coverage: (key) => {
              const t = trendTargets.get(key);
              return t ? { shown: t.target.anchors.length, total: t.total } : null;
            },
            active: trendActive,
            onPick: pickTrendFollow,
            canPractice: (id) => trendPractices.has(id),
            onPractice: (id) => {
              const practice = trendPractices.get(id);
              if (practice) setTrendPractice({ key: `${id}:${Date.now()}`, ticker, interval, practice });
            },
          }} />
      ) : undefined}
      dailyResistance={dailyObservation ? (
        <DailyResistancePanel observation={dailyObservation}
          focus={dailyEvidence ? { available: dailyTarget !== null, active: dailyActive, onToggle: toggleDailyResistance } : undefined} />
      ) : dailyRead && isDailyResistanceExample(ticker) && (readFailed || dailyResponse) ? (
        <p className="muted small" role="status">일봉 저항 반응 자료를 받지 못했어요. 차트 읽기를 다시 확인해 주세요.</p>
      ) : undefined}
      weeklyDrawdown={weeklyRead && (readFailed || sameTicker(ticker, chartRead?.ticker)) ? (
        <WeeklyDrawdownGuide observation={weeklyObservation ?? {
          status: "unavailable", reason: readFailed ? "차트 읽기 자료를 다시 받아야 합니다." : null,
        }} overlay={weeklyLines.length ? { enabled: weeklyOverlay, onChange: setWeeklyOverlay } : undefined} />
      ) : undefined}
      weeklyOversold={weeklyRead && <NqWeeklyOversoldPanel state={nqOversold}
        markersOn={nqMarkersOn} onMarkers={setNqMarkersOn} selectedWeek={nqSelected} onSelectWeek={setNqPicked} detailId={nqDetailId} />}
      accumulation={chartRead && (
        <AccumulationPanel read={chartRead} selected={selectedAccumulation} onSelect={(view) => {
          selectAccumulationView(view);
          const target = chartRead.accumulation?.[view];
          if (target && target.error === undefined) setBarInterval(target.timeframe);
        }} />
      )} />
  );
}
