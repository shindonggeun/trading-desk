import "../styles/screens/components_PriceChart.css"; // #1236 이 화면만 쓰는 전역 규칙 — 다른 import 보다 먼저(원래 순서 유지)
import { useColorScheme } from "../chartColors";
import ChartLayout from "./priceChart/ChartLayout";
import { type ChartProps, chartCtxProps } from "./priceChart/model";
import { useReadingState } from "./priceChart/useReadingState";
import { useChartFeeds } from "./priceChart/useChartFeeds";
import { useReadOverlays } from "./priceChart/useReadOverlays";
import { useChartLayers } from "./priceChart/useChartLayers";
import { useChartExpand } from "./priceChart/useChartExpand";
import { useChartMeasure } from "./priceChart/useChartMeasure";
import { useChartFetch } from "./priceChart/useChartFetch";
import { useChartBuild } from "./priceChart/useChartBuild";
import { useChartPlanLines } from "./priceChart/useChartPlanLines";
import { useChartLines } from "./priceChart/useChartLines";
import { useChartPicks } from "./priceChart/useChartPicks";
import { useChartPatterns } from "./priceChart/useChartPatterns";
import { useChartOutlook } from "./priceChart/useChartOutlook";
import { useChartDerived } from "./priceChart/useChartDerived";

export type { ExtraLine, Interval } from "./priceChart/model";

/**
 * 분석 화면의 가격 차트 — 분봉 · 일 · 주 · 월 · 년 캔들 · 거래량, RSI(14) 보조 칸,
 * 진입 · 손절 · 목표선, 지지 · 저항선, 분석일 · 내 체결 마커(#18 · #25 · #61). 겹쳐 그리는 선 · 상태 · 효과는 priceChart/ 의 훅이 나눠 맡는다(#1256).
 * 훅은 앞 훅의 반환값을 이름으로 받아 쓰므로 호출 순서가 곧 의존 순서다(React 훅 순서도 원래와 같다).
 */
function PriceChartInner(props: ChartProps) {
  const s0 = chartCtxProps(props);
  const s1 = { ...s0, ...useReadingState(s0) };
  const s2 = { ...s1, ...useChartFeeds(s1) };
  const s3 = { ...s2, ...useReadOverlays(s2) };
  const s4 = { ...s3, ...useChartLayers(s3) };
  const s5 = { ...s4, ...useChartExpand(s4) };
  const s6 = { ...s5, ...useChartMeasure(s5) };
  const s7 = { ...s6, ...useChartFetch(s6) };
  const s8 = { ...s7, ...useChartBuild(s7) };
  const s9 = { ...s8, ...useChartPlanLines(s8) };
  const s10 = { ...s9, ...useChartLines(s9) };
  const s11 = { ...s10, ...useChartPicks(s10) };
  const s12 = { ...s11, ...useChartPatterns(s11) };
  const s13 = { ...s12, ...useChartOutlook(s12) };
  const s14 = { ...s13, ...useChartDerived(s13) };
  return <ChartLayout c={s14} />;
}

/** #627 테마(다크 · 라이트)가 바뀌면 새 색으로 차트를 다시 만든다 — 차트 라이브러리는 CSS 변수를 직접 못 받는다 */
export default function PriceChart(props: ChartProps) {
  const scheme = useColorScheme();
  return <PriceChartInner key={scheme} {...props} />;
}
