/**
 * #1308 한 화면이 혼자 쓰는 SSE(내 투자 · 실시간 차트)의 연결 관리 — api.ts 의 followPortfolio · followLive 가 쓴다.
 * - 탭이 가려지면 연결을 닫고("paused") 재연결 예약도 지운다. 다시 보이면 바로 연다(서버가 숨은 탭을 위해 스냅숏을 만들지 않게).
 * - 끊겨 브라우저가 포기하면(CLOSED) check 로 API 에 한 번 묻고, 다시 이을지 정한다. 이을 때는 3초부터 두 배씩, 60초까지 늦춘다.
 * - check 가 false(401 · 403)면 닫힌 채로 둔다 — 탭이 다시 보여도 열지 않는다(#775 비소유자가 재연결 고리에 빠지지 않게).
 * 시장 스트림(marketStream.ts)이 같은 규칙으로 숨은 탭에서 쉰다. 여기는 화면 하나가 연결 하나를 갖는 경우다.
 */

export type StreamState = "live" | "lost" | "paused";

export type SseFollow = {
  url: string;
  onMessage: (data: string) => void;
  onState: (s: StreamState) => void;
  /** 브라우저가 연결을 포기했을 때 한 번 — true 면 다시 잇고 false 면 닫힌 채로. current() 가 false 면 그 답은 버려진다(닫힘 · 숨김 뒤) */
  check: (current: () => boolean) => Promise<boolean>;
};

const RETRY_BASE_MS = 3000;
const RETRY_CAP_MS = 60000;

/** 테스트용: EventSource · 문서를 바꿔 끼운다 */
export type SseEnv = {
  makeSource: (url: string) => EventSource;
  doc: Pick<Document, "addEventListener" | "removeEventListener"> & { readonly visibilityState: DocumentVisibilityState };
};
const browserEnv = (): SseEnv => ({ makeSource: (url) => new EventSource(url), doc: document });

export function followSse({ url, onMessage, onState, check }: SseFollow, env: SseEnv = browserEnv()): () => void {
  const { makeSource, doc } = env;
  let source: EventSource | null = null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let stopped = false;
  let ended = false;    // 401 · 403 — 다시 열지 않는다
  let gen = 0;          // 연결 · 숨김마다 늘린다: 그 전 연결의 늦은 답(check)은 버린다
  let delay = RETRY_BASE_MS;
  const hidden = () => doc.visibilityState === "hidden";

  const clearTimer = () => {
    if (timer !== undefined) clearTimeout(timer);
    timer = undefined;
  };
  const retry = () => {
    clearTimer();
    timer = setTimeout(() => { timer = undefined; open(); }, delay);
    delay = Math.min(delay * 2, RETRY_CAP_MS);
  };
  function open() {
    if (stopped || ended || hidden()) return;   // 숨은 탭은 보일 때 연다
    clearTimer();
    source?.close();
    const my = ++gen;
    const es = makeSource(url);
    source = es;
    const current = () => !stopped && my === gen;
    es.onopen = () => {
      if (!current()) return;
      delay = RETRY_BASE_MS;
      onState("live");
    };
    es.onmessage = (msg) => {
      if (current()) onMessage(msg.data);
    };
    es.onerror = () => {
      if (!current()) return;
      onState("lost");
      if (es.readyState !== 2 /* CLOSED */) return; // the browser is retrying
      check(current).then((again) => {
        if (!current()) return;
        if (again) retry();
        else ended = true;
      }, () => { if (current()) retry(); });
    };
  }
  const pause = () => {
    if (source === null && timer === undefined) return;   // 이미 쉬는 중 · 아직 열지 않음 · 끝남
    gen += 1;               // 묻는 중이던 check 의 답을 버린다
    clearTimer();
    source?.close();
    source = null;
    onState("paused");
  };
  const onVisibility = () => {
    if (stopped || ended) return;
    if (hidden()) pause();
    else if (source === null) open();
  };
  doc.addEventListener("visibilitychange", onVisibility);
  if (hidden()) onState("paused");   // 가려진 채 시작 — 보일 때 열고, 그 사이 빠진 것을 화면이 채우게(LiveChart refill)
  open();
  return () => {
    stopped = true;
    doc.removeEventListener("visibilitychange", onVisibility);
    clearTimer();
    source?.close();
    source = null;
  };
}
