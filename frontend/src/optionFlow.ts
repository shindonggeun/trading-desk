import { krwShort } from "./format";
import type { FuturesFlow } from "./types";

/**
 * #1008 시장 수급 선물 카드의 코스피200 콜 · 풋 옵션 투자자별 순매수(#1007 GET /api/market/futures 의 options).
 * 풋 − 콜 순매수 금액은 숫자와 쉬운 말만 — 옵션 매도도 순매수 음수로 보이므로 매매 신호로 단정하지 않는다.
 */

/** 외국인 풋 − 콜 순매수 금액(백만 원)을 한 줄로: 값과 어느 쪽이 더 많은지(단정하지 않는 말). 색은 입히지 않는다 —
 *  +(풋 우세)가 수급 색 규칙의 빨강(순매수)과 뜻이 엇갈리므로 */
export function putCallLine(mn: number | null | undefined): { value: string; lean: string } | null {
  if (mn == null || !Number.isFinite(mn)) return null;
  const value = krwShort(mn * 1_000_000);
  if (Math.abs(mn) < 100) return { value, lean: "콜 · 풋이 비슷합니다" };        // 1억 원 미만
  return mn > 0
    ? { value, lean: "풋 쪽 순매수가 더 많아요(하락 대비일 수 있음)" }
    : { value, lean: "콜 쪽 순매수가 더 많아요(상승 쪽일 수 있음)" };
}

const OPTION_STAMP = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});

export function optionSampleStamp(iso: string): string {
  return OPTION_STAMP.format(new Date(iso));
}

export function optionDeltaAmount(mn: number | null | undefined): string {
  return mn == null || !Number.isFinite(mn) ? "자료 없음" : krwShort(mn * 1_000_000);
}

type OptionSnapshot = Pick<FuturesFlow, "fetched_at" | "options" | "options_error" | "market_open" | "freshness">;

export function optionSampleIsCurrent(d: OptionSnapshot, refreshFailed = false): boolean {
  // freshness.live은 응답 시점의 장 상태라 이전 장외 캐시에서도 true일 수 있다.
  return !!d.options && !refreshFailed && !d.options_error && d.market_open && d.freshness?.live !== false
    && Date.parse(d.options.as_of) >= Date.parse(d.fetched_at);
}

/** 옵션 표본 시각을 기준으로 표시한다. 선물 수급의 추정 지연은 옵션에 적용하지 않는다. */
export function optionsAsOf(d: OptionSnapshot, refreshFailed = false): string | null {
  const o = d.options;
  if (!o) return null;
  const stamp = optionSampleStamp(o.as_of);
  const live = d.freshness?.live ?? d.market_open;
  if (refreshFailed || d.options_error) return `${stamp} 마지막 정상값`;
  if (!live) return `${stamp} 마지막 값 · 장외`;
  return optionSampleIsCurrent(d) ? `${stamp} 기준` : `${stamp} 마지막 정상값 · 새 표본 대기`;
}

export const PUT_CALL_TIP =
  "풋 순매수 − 콜 순매수 금액입니다. 풋을 사면 하락 대비, 콜을 사면 상승 쪽 베팅인 경우가 많습니다. " +
  "다만 옵션을 팔아도 순매수가 음수로 보이므로(풋 매도는 상승 · 횡보 쪽), 선물 · 현물 수급과 함께 보세요.";
