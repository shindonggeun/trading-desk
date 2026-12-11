/** #205 주봉 차트 범례 — 차트(WeeklyMapChart)와 차트를 받는 동안의 자리(#1401)가 같은 글을 쓴다 */
export default function WeeklyMapLegend() {
  return (
    <p className="wm-legend muted small">
      <span className="wm-key wm-key-black" /> 검정선(20주) <span className="wm-key wm-key-red" /> 빨간선(60주){" "}
      <span className="wm-key wm-key-bb" /> 50주 볼린저 · 점선 = 지지 · 저항 · ↑ V자 예외 · ● 밴드 하단 뒤 더 하락
    </p>
  );
}
