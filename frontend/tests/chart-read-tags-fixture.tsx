// #1363 차트 읽기 칸의 작은 태그(조심할 때 · 볼 때 · 충족 · 대기 · 확인 전 · 근거 상태)를 실제 컴포넌트로 여러 바탕 위에 그린다.
// 데이터는 DESK_FAKE_RUNS 가짜 백엔드의 /api/chart-read 응답에서 떼어 온 것(chart-read-tags-fixture.json).
import { createRoot } from "react-dom/client";
import "pretendard/dist/web/variable/pretendardvariable-dynamic-subset.css";
import "../src/styles.css";
import "../src/styles/screens/components_PriceChart.css";
import ChartReadPanel from "../src/components/ChartReadPanel";
import TrendFollowPanel from "../src/components/TrendFollowPanel";
import type { ChartRead, ChartReadFrame, TrendFollowObservation } from "../src/types";
import data from "./chart-read-tags-fixture.json";

const frame = data.frame as unknown as ChartReadFrame;
const trend = data.trend as unknown as TrendFollowObservation;
const read: ChartRead = { ticker: "005930.KS", generated_at: frame.as_of ?? "", timeframes: [frame], conflicts: [], summary: "" };
// 고른 상태 둘: 근거 하나(.trend-ev.on) · 지켜야 할 가격 카드(button.trend-key.on). 둘 다 --accent 10% transparent
// 바탕이라 안의 태그 · 글자 대비가 가장 낮아지던 곳
const PICKS = [trend.evidence[0]?.id ?? null, "hold"] as const;
const noop = () => {};
// 태그가 놓이는 바탕: 카드(--surface) · 입력 · 눌린 면(--surface-2) · 화면 바탕(--bg)
const BACKS = ["--surface", "--surface-2", "--bg"];

function Fixture() {
  return (
    <main style={{ maxWidth: 920, margin: "0 auto", padding: 12 }}>
      <h1 className="sr-only">차트 읽기 태그 대비</h1>
      {BACKS.flatMap((back) => PICKS.map((pick) => (
        <section key={`${back}${pick}`} data-back={back} data-pick={pick ?? ""} aria-label={`바탕 ${back} · 고름 ${pick}`}
          style={{ background: `var(${back})`, padding: 12, marginBottom: 12, borderRadius: 8 }}>
          <ChartReadPanel read={read} failed={false} frame={frame} interval="1d" onInterval={noop} marks={[]}
            picked={null} onPick={noop} beginner={false} applied={false} onBeginner={noop} idPrefix={`read${back}${pick}`}
            open onToggle={noop} selectedAccumulation="mid"
            trendFollow={<TrendFollowPanel observation={trend} interval="1d" intervalKo="일봉" focus={{
              available: () => true, coverage: () => null, active: pick, onPick: noop,
              canPractice: () => false, onPractice: noop,
            }} />} />
        </section>
      )))}
    </main>
  );
}

createRoot(document.getElementById("root")!).render(<Fixture />);
