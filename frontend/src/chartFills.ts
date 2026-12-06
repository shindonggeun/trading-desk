/** #1260 차트 체결 마커 — /api/review 를 그 종목 하나로만 부른다(#1253 서버 ticker 쿼리) */

/** 복기 경로 — ticker 가 있으면 서버가 그 종목만 계산한다. 없으면(복기 화면) 전체 */
export function reviewPath(days: number, ticker?: string): string {
  const q = new URLSearchParams({ days: String(days) });
  if (ticker) q.set("ticker", ticker);
  return `/api/review?${q}`;
}

/** 거래소 접미사를 뗀 종목 코드(005930.KS → 005930) */
export const baseCode = (ticker: string) => ticker.split(".")[0].toUpperCase();

/**
 * 차트에 찍을 체결 — 그 종목만 요청하고, 응답이 이미 그 종목뿐이어도 코드로 한 번 더 거른다(안전장치).
 * 403(비소유자 · 보호 모드)이나 실패면 빈 목록: 차트는 마커 없이 그린다.
 */
export function loadChartFills<T extends { ticker: string }>(
  ticker: string,
  review: (days: number, ticker: string) => Promise<{ fills: T[] }>,
  days = 180,
): Promise<T[]> {
  const code = baseCode(ticker);
  return review(days, ticker).then(
    ({ fills }) => fills.filter((f) => baseCode(f.ticker) === code),
    () => [],
  );
}
