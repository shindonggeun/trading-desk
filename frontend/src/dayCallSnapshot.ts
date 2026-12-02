import type { DayCallMarket, DayCallToday } from "./types";

/**
 * #1254 오늘 방향 카드의 직전 응답 — 다음 방문의 첫 렌더에 먼저 그려 대시보드 LCP 를 서버 응답(/api/day-call/board)에서 떼어 낸다.
 *
 * - 한 칸만 둔다. 값 안에 계정(App 이 내려 주는 로그인 계정)을 적고, 지금 계정과 다르면 읽지 않는다 — 계정을 바꿔도 다른 계정(보호 모드 비소유자 등)의
 *   값이 섞이지 않고, 지난 계정의 값은 다음 저장이 덮는다.
 * - 같은 거래일(KST 06:00 기준 — 미장이 끝나는 새벽까지는 전날)에 저장한 값만 쓴다.
 * - 로그아웃 · 세션 만료(401)는 지운다(App.tsx). 계정 · 거래일이 다른 값은 읽을 때 지운다. 저장소를 못 쓰면(사생활 모드 등)
 *   지금처럼 응답을 기다린다.
 * - 계정과 무관한 시장 판정만 저장한다(docs/security.md §3) — 카드가 그리는 필드만 골라(허용 목록) 서버가 나중에 붙이는 필드가
 *   저장소에 따라 들어오지 않게 한다.
 */
export type DayCallSnapshot = Partial<Record<DayCallMarket, DayCallToday>>;

const KEY = "desk.daycall.snapshot";
const VERSION = 1;
const MARKETS: DayCallMarket[] = ["kr", "us"];

const defaultStorage = (): Storage | null => {
  try { return typeof localStorage === "undefined" ? null : localStorage; } catch { return null; }
};

/** 거래일 열쇠 — KST 날짜를 6시간 늦춰 센다(KST 06시 전은 전날: 미장 정규장이 끝나는 시각) */
export function tradeDay(now: number = Date.now()): string {
  return new Date(now + (9 - 6) * 3_600_000).toISOString().slice(0, 10);
}

const isToday = (v: unknown, m: DayCallMarket): v is DayCallToday => {
  if (!v || typeof v !== "object") return false;
  const t = v as Partial<DayCallToday>;
  return t.market === m && typeof t.date === "string" && !!t.calls && typeof t.calls === "object" && Array.isArray(t.stages);
};

export function readDayCallSnapshot(account: string | null, now: number = Date.now(), storage: Storage | null = defaultStorage()): DayCallSnapshot | null {
  if (!account || !storage) return null;
  try {
    const raw = storage.getItem(KEY);
    if (!raw) return null;
    const saved = JSON.parse(raw) as { v?: unknown; account?: unknown; day?: unknown; calls?: Record<string, unknown> } | null;
    if (!saved || saved.v !== VERSION || saved.account !== account || saved.day !== tradeDay(now)) {
      storage.removeItem(KEY);   // 다른 계정 · 지난 거래일 값은 남겨 두지 않는다
      return null;
    }
    const out: DayCallSnapshot = {};
    for (const m of MARKETS) {
      const t = saved.calls?.[m];
      if (isToday(t, m)) out[m] = t;
    }
    return Object.keys(out).length ? out : null;
  } catch {
    return null;
  }
}

/** 받은 판정을 저장한다 — 카드가 그리는 필드만(회차 목록 rounds 는 그리지 않아 빈 값) */
export function saveDayCallSnapshot(account: string | null, calls: DayCallSnapshot, now: number = Date.now(), storage: Storage | null = defaultStorage()) {
  if (!account || !storage) return;
  const kept: DayCallSnapshot = {};
  for (const m of MARKETS) {
    const t = calls[m];
    if (isToday(t, m)) kept[m] = { market: t.market, date: t.date, today: t.today, stages: t.stages, calls: t.calls, rounds: {}, note: t.note };
  }
  try {
    if (!Object.keys(kept).length) storage.removeItem(KEY);
    else storage.setItem(KEY, JSON.stringify({ v: VERSION, account, day: tradeDay(now), calls: kept }));
  } catch { /* 저장 못 해도 다음 방문이 응답을 기다릴 뿐 */ }
}

export function clearDayCallSnapshot(storage: Storage | null = defaultStorage()) {
  try { storage?.removeItem(KEY); } catch { /* 저장소를 못 쓰면 지울 값도 없다 */ }
}
