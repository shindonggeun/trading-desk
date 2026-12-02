import RunsCard from "../components/RunsCard";

/** 분석 기록 전체(#100) — 페이지 · 시간축 필터 · 삭제는 RunsCard(#36 · #65) 그대로. */
export default function History() {
  return (
    <div className="history">
      <h1 className="sr-only">분석 기록</h1>
      <RunsCard />
    </div>
  );
}
