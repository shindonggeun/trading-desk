import type { BoardItem } from "./types";

/**
 * #1287 시세판 머리 줄이 말하는 상태. 예전엔 `fetched_at` 이 하나도 없으면 무조건 "불러오는 중" 이라
 * 응답을 받았는데 값이 없는 경우(원천 없음) · 실패 · 볼 종목이 없는 경우가 모두 "불러오는 중" 에 멈췄다.
 * - idle: 읽을 종목이 없다(관심 종목 없음 + 묶음 접힘) — 요청 자체가 없다
 * - loading: 지금 묶음의 첫 응답 전
 * - failed: 값을 하나도 받기 전에 요청이 실패했다
 * - empty: 응답은 받았는데 값이 없다 — 모든 칸이 추정 불가면 "원천 없음"
 * - updated: 값이 있는 칸의 가장 늦은 시각
 * 실패는 앞서 받은 값이 있으면(empty · updated) 덧붙이는 꼬리로만 보인다.
 */
export type BoardFailure = { at: string; reason: string | null };
export type BoardStatus =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "failed"; failure: BoardFailure }
  | { kind: "empty"; noSource: boolean; failure: BoardFailure | null }
  | { kind: "updated"; at: string; failure: BoardFailure | null };

type Row = Pick<BoardItem, "state" | "fetched_at">;

const validAt = (at: string | null | undefined): at is string => !!at && Number.isFinite(Date.parse(at));

/** 지금 묶음(tickers)의 칸만 본다 — 구독이 바뀌어도 칸 값은 남겨 두지만 시각 · 상태는 지금 묶음 것만 */
export function boardStatus(tickers: string[], items: Record<string, Row | undefined>, failure: BoardFailure | null): BoardStatus {
  if (!tickers.length) return { kind: "idle" };
  const rows = tickers.map((t) => items[t]).filter((it): it is Row => !!it);
  const at = rows.map((it) => it.fetched_at).filter(validAt).sort((a, b) => Date.parse(a) - Date.parse(b)).pop();
  if (at) return { kind: "updated", at, failure };
  if (!rows.length) return failure ? { kind: "failed", failure } : { kind: "loading" };
  return { kind: "empty", noSource: rows.every((it) => it.state === "unavailable"), failure };
}

/** 실패 사유 — api.ts 의 오류는 한국어 문장(첫 문장만), 그 밖(fetch 의 TypeError 등)은 연결 실패로 */
export function failureReason(e: unknown): string {
  const message = e instanceof Error ? e.message.trim() : "";
  if (/[가-힣]/.test(message)) return message.split(/(?<=[.!?])\s/)[0];
  return "서버에 연결할 수 없습니다.";
}

/** 머리 줄 툴팁 — 값을 받은 뒤의 실패도 사유는 여기서 본다(꼬리는 짧게 "마지막 값"만) */
export function boardStatusTitle(s: BoardStatus): string | undefined {
  return "failure" in s && s.failure?.reason ? s.failure.reason : undefined;
}

/** 머리 줄 문구 — 시각 형식은 화면의 time()(테스트에서는 바꿔 끼운다) */
export function boardStatusText(s: BoardStatus, fmt: (iso: string) => string): string {
  const tail = (f: BoardFailure | null, what: string) => (f ? ` · ${fmt(f.at)} 갱신 실패 — ${what}` : "");
  switch (s.kind) {
    case "idle":
      return "볼 종목 없음";
    case "loading":
      return "불러오는 중";
    case "failed":
      return `${fmt(s.failure.at)} 불러오지 못함 — ${s.failure.reason ?? "다시 시도하는 중"}`;
    case "empty":
      return (s.noSource ? "시세 원천 없음 — 실시간 · 추정 모두 불가" : "받은 값 없음") + tail(s.failure, "다시 시도하는 중");
    case "updated":
      return `${fmt(s.at)} 갱신${tail(s.failure, "마지막 값")}`;
  }
}
