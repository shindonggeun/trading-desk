/** 다음 화면 그리기가 끝난 뒤 fn — rAF 는 그리기 직전이라 그 안에서 한 번 더 미룬다(MessageChannel 은 setTimeout 최소 지연이 없다). */
export function afterNextPaint(fn: () => void): () => void {
  let live = true;
  const ch = new MessageChannel();
  ch.port1.onmessage = () => { if (live) fn(); };
  const raf = requestAnimationFrame(() => ch.port2.postMessage(null));
  return () => { live = false; cancelAnimationFrame(raf); ch.port1.onmessage = null; };
}
