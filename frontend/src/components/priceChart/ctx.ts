import type { ChartCtxProps } from "./model";
import type { useReadingState } from "./useReadingState";
import type { useChartFeeds } from "./useChartFeeds";
import type { useReadOverlays } from "./useReadOverlays";
import type { useChartLayers } from "./useChartLayers";
import type { useChartExpand } from "./useChartExpand";
import type { useChartMeasure } from "./useChartMeasure";
import type { useChartFetch } from "./useChartFetch";
import type { useChartBuild } from "./useChartBuild";
import type { useChartPlanLines } from "./useChartPlanLines";
import type { useChartLines } from "./useChartLines";
import type { useChartPicks } from "./useChartPicks";
import type { useChartPatterns } from "./useChartPatterns";
import type { useChartOutlook } from "./useChartOutlook";
import type { useChartDerived } from "./useChartDerived";

/** 모든 훅의 반환값을 이름으로 합친 값 — 화면 조각이 필요한 것만 꺼내 쓴다 */
export type ChartAll = ChartCtxProps &
  ReturnType<typeof useReadingState> &
  ReturnType<typeof useChartFeeds> &
  ReturnType<typeof useReadOverlays> &
  ReturnType<typeof useChartLayers> &
  ReturnType<typeof useChartExpand> &
  ReturnType<typeof useChartMeasure> &
  ReturnType<typeof useChartFetch> &
  ReturnType<typeof useChartBuild> &
  ReturnType<typeof useChartPlanLines> &
  ReturnType<typeof useChartLines> &
  ReturnType<typeof useChartPicks> &
  ReturnType<typeof useChartPatterns> &
  ReturnType<typeof useChartOutlook> &
  ReturnType<typeof useChartDerived>;
