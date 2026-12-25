import type { StockFutures, StockFuturesDay } from "./types";

/**
 * #1454 국장 종목 화면 "선물" 탭의 순수 계산: 안내 문구 · 주가와 미결제약정의 조합 풀이 · 작은 차트 좌표.
 * 화면(components/StockFuturesPanel.tsx)은 여기서 낸 것만 보인다 — node 시험(stockFutures.test.mjs)이 이것을 본다.
 */

/** 저장된 최신 자료가 없는 이유(docs/krx.md stale_reason) */
const STALE: Record<string, string> = {
  no_key: "KRX 인증키가 없어 주식선물 자료를 받지 않습니다.",
  fake_runs: "대본 실행 모드라 KRX 주식선물 자료를 받지 않습니다.",
  feeds_off: "서버의 자료 수집이 꺼져 있습니다.",
  key_error: "KRX 가 인증키를 받아 주지 않았습니다. 서버의 키를 확인해 주세요.",
  not_approved: "KRX 주식선물 서비스의 이용 승인이 필요합니다(신청 또는 갱신).",
  refused: "KRX 가 요청을 거절했습니다.",
  not_collected: "아직 받지 못했습니다(수집 대기 · 하루 한도 · 오류). 서버가 다시 시도합니다.",
};
export const staleReason = (reason: string | null): string => STALE[reason ?? ""] ?? STALE.not_collected;

const UNMAPPED: Record<string, string> = {
  kosdaq: "코스닥 종목의 주식선물은 제공 범위 밖입니다. 선물이 없다는 뜻은 아닙니다.",
  no_name: "종목 목록에 이 종목이 없어 어느 선물인지 찾지 못했습니다.",
  ambiguous_name: "이름이 같은 종목이 둘 이상이라 어느 선물인지 정할 수 없습니다.",
  price_mismatch: "이름이 같은 선물이 있지만 기초자산 가격이 이 종목의 종가와 맞지 않아 값을 표시하지 않습니다.",
  name_mismatch: "이 종목과 이름이 다른 선물만 있어 같은 종목인지 확인할 수 없습니다.",
  unchecked: "이름이 맞는 선물이 없고, 종가를 읽지 못해 다른 이름의 선물인지도 확인하지 못했습니다.",
};

/** 보여 줄 값이 없을 때의 안내. 값이 있으면 null */
export function emptyText(r: StockFutures): string | null {
  switch (r.status) {
    case "ok": return r.items.length ? null : "이 종목의 주식선물 자료가 아직 없습니다.";
    case "no_futures": return "이 종목은 주식선물이 없습니다.";
    case "unmapped": return UNMAPPED[r.reason ?? ""] ?? "이 종목의 선물이 어느 것인지 확인하지 못했습니다.";
    case "no_key": return staleReason("no_key");
    // 기다리면 되는 것(not_collected)만 "모으는 중" — 꺼져 있거나 거절된 것은 저절로 풀리지 않는다
    default: return `${STALE[r.reason ?? ""] && r.reason !== "not_collected" ? "저장된 주식선물 자료가 없습니다." : "주식선물 자료를 모으는 중입니다."} ${staleReason(r.reason)}`;
  }
}

const CHANGE: Record<string, string> = {
  missing_day: "전날 없음",
  new_listing: "신규 상장",
  adjusted: "계약 조정",
  missing_value: "값 없음",
};
/** 증감이 빈 이유(표의 칸) */
export const changeReason = (reason: string | null): string => CHANGE[reason ?? ""] ?? "값 없음";

/** 부호 붙은 정수 · 소수(둘째 자리까지): "+12,345" · "-300" · "0". 모르면 "—" */
export function signed(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return "—";
  const body = Math.abs(v).toLocaleString("ko-KR", { maximumFractionDigits: 2 });
  return (body === "0" ? "" : v > 0 ? "+" : "-") + body;
}
export const count = (v: number | null | undefined): string =>
  v == null || !Number.isFinite(v) ? "—" : v.toLocaleString("ko-KR", { maximumFractionDigits: 2 });

/** 가장 최근 날의 주가 방향과 미결제약정 증감을 함께 읽는다. 어느 쪽이든 전날과 비교할 수 없으면 그렇다고 말한다 */
export function reading(items: StockFuturesDay[]): string {
  const [now, before] = items;
  const change = now?.oi_change ?? null;
  // oi_change 가 있으면 직전 거래일이 저장돼 있다 — 그때만 다음 항목이 바로 전날이다
  if (change === null || now.spot === null || before?.spot == null) {
    return "직전 거래일과 비교할 값이 없어 주가와 미결제약정을 함께 읽을 수 없습니다.";
  }
  const move = now.spot - before.spot;
  if (move === 0 && change === 0) return "주가와 미결제약정이 모두 전날 그대로입니다.";
  if (move === 0) return `주가는 그대로인데 미결제약정은 ${change > 0 ? "늘었습니다" : "줄었습니다"}.`;
  if (change === 0) return `주가는 ${move > 0 ? "올랐지만" : "내렸지만"} 미결제약정은 그대로입니다.`;
  if (move > 0) {
    return change > 0 ? "주가가 오르고 미결제약정도 늘었습니다 — 새 계약이 쌓이면서 오른 날입니다."
      : "주가는 올랐지만 미결제약정은 줄었습니다 — 기존 계약이 정리되면서 오른 날입니다.";
  }
  return change > 0 ? "주가는 내렸지만 미결제약정은 늘었습니다 — 새 계약이 쌓이면서 내린 날입니다."
    : "주가가 내리고 미결제약정도 줄었습니다 — 기존 계약이 정리되면서 내린 날입니다.";
}

/** 칸 i 의 가운데 x — 모든 작은 차트가 같은 가로축을 쓴다 */
export const xAt = (i: number, n: number, w: number): number => ((i + 0.5) / n) * w;

/** 선: 그 값들의 최소 ~ 최대에 맞춘다. 빈 날은 잇지 않고 끊고, 홀로 남은 날은 점으로 남긴다. 값이 없으면 "" */
export function linePath(values: (number | null)[], w: number, h: number, pad = 4): string {
  const known = values.filter((v): v is number => v !== null);
  if (!known.length) return "";
  const low = Math.min(...known), high = Math.max(...known);
  const y = (v: number) => (high === low ? h / 2 : h - pad - ((v - low) / (high - low)) * (h - pad * 2));
  let path = "";
  values.forEach((v, i) => {
    if (v === null) return;
    const starts = (values[i - 1] ?? null) === null;
    const alone = starts && (values[i + 1] ?? null) === null;
    path += `${starts ? "M" : "L"}${xAt(i, values.length, w).toFixed(1)},${y(v).toFixed(1)}${alone ? "h0.01" : ""}`;
  });
  return path;
}

export type Bar = { i: number; x: number; y: number; width: number; height: number; value: number };
/** 막대: 0 에서 자란다. 음수가 있으면 0 이 가운데쯤으로 올라온다. zero = 0 의 y */
export function bars(values: (number | null)[], w: number, h: number): { zero: number; bars: Bar[] } {
  const known = values.filter((v): v is number => v !== null);
  const high = Math.max(0, ...known), low = Math.min(0, ...known);
  const span = high - low || 1;
  const zero = (high / span) * h;
  const slot = w / values.length;
  const width = Math.min(12, Math.max(1, slot - Math.min(2, slot * 0.35)));
  return {
    zero: known.some((v) => v !== 0) ? zero : h,
    bars: values.flatMap((value, i) => {
      if (value === null || value === 0) return [];
      const height = Math.max(1, (Math.abs(value) / span) * h);
      return [{ i, x: xAt(i, values.length, w) - width / 2, y: value > 0 ? zero - height : zero, width, height, value }];
    }),
  };
}

/** 최근월물이 바뀐 날(만기 다음 거래일)의 칸 — 오래된 날이 앞인 배열 */
export const rollDays = (days: Pick<StockFuturesDay, "expiry">[]): number[] =>
  days.flatMap((d, i) => (i > 0 && d.expiry && days[i - 1].expiry && d.expiry !== days[i - 1].expiry ? [i] : []));
