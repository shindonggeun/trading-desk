// 칸 켜기 · 초보 모드는 이 브라우저에 기억한다
const KEY = "desk.chartRead.v1";
export type ReadPrefs = { on: boolean; beginner: boolean };
export function loadReadPrefs(): ReadPrefs {
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) ?? "null") as Partial<ReadPrefs> | null;
    return { on: raw?.on ?? true, beginner: raw?.beginner ?? true };
  } catch {
    return { on: true, beginner: true };
  }
}
export function saveReadPrefs(p: ReadPrefs): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(p));
  } catch {
    /* 막힌 저장소 — 이번 화면에서만 */
  }
}
