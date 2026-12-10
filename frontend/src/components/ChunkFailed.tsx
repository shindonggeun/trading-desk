const WHY = "새 버전이 올라왔거나 연결이 잠시 끊겼을 수 있습니다.";

/**
 * #537 화면 · 구역 코드를 받지 못했을 때(배포로 옛 조각이 사라졌거나 연결이 끊겼을 때) — 앱 전체 대신 이 자리만 안내하고 새로 고침을 권한다.
 * #1309 `compact` 는 작은 창(#/mini, 높이 76px 띠)용 — 한 줄에 짧은 안내 + 새로 고침, 긴 이유는 두 줄까지만(전문은 title).
 */
export default function ChunkFailed({ compact = false }: { compact?: boolean }) {
  return (
    <div className={compact ? "chunk-failed chunk-failed-compact" : "chunk-failed"} role="alert">
      {compact
        ? <p className="small" title={`작은 창을 불러오지 못했습니다. ${WHY}`}>작은 창을 불러오지 못했습니다. <span className="muted">{WHY}</span></p>
        : <p className="small">이 부분을 불러오지 못했습니다. {WHY}</p>}
      <button type="button" className="small" onClick={() => window.location.reload()}>새로 고침</button>
    </div>
  );
}
