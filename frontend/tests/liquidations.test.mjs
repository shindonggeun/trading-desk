import assert from "node:assert/strict";
import { test } from "node:test";
import {
  coverageGaps, failureText, gapWarning, isLiqWindow, pctText, ratioSentence, readLiquidations, sourceLine, usdShort,
} from "../src/liquidations.ts";

// #1269 계약 초안(#1268) 모양
const contract = {
  symbol: "BTC", window: "4h", total_usd: 92_383_000, long_usd: 91_500_000, short_usd: 883_000,
  long_pct: 99.04, short_pct: 0.96,
  exchanges: [
    { exchange: "binance", long_usd: 60_000_000, short_usd: 500_000 },
    { exchange: "bybit", long_usd: 25_000_000, short_usd: 300_000 },
    { exchange: "okx", long_usd: 6_500_000, short_usd: 83_000 },
  ],
  sources: ["binance", "bybit", "okx"], coverage: { gap_minutes: 0 }, as_of: "2026-12-06T05:32:00Z",
};

test("금액은 한국식 단위로 적는다", () => {
  assert.equal(usdShort(91_500_000), "$9,150만");
  assert.equal(usdShort(883_000), "$88.3만");
  assert.equal(usdShort(880_000), "$88만");
  assert.equal(usdShort(125_000_000), "$1.25억");
  assert.equal(usdShort(1_234_000_000), "$12.3억");
  assert.equal(usdShort(99_999_000), "$1억");
  assert.equal(usdShort(4_200), "$4,200");
  assert.equal(usdShort(0), "$0");
  assert.equal(usdShort(null), "—");
  assert.equal(usdShort(Number.NaN), "—");
});

test("계약 모양을 그대로 읽고 비중 문구를 만든다", () => {
  const v = readLiquidations(contract, "4h");
  assert.equal(v.total, 92_383_000);
  assert.equal(pctText(v.longPct), "99.0%");
  assert.equal(ratioSentence(v), "롱 청산이 99.0%로 더 많습니다.");
  assert.deepEqual(v.sources, ["바이낸스", "바이비트", "OKX"]);
  assert.equal(sourceLine(v.sources), "바이낸스 · 바이비트 · OKX 합계(전 거래소 아님)");
  assert.deepEqual(v.gaps, []);
  assert.equal(gapWarning(v.gaps), null);
});

test("숏이 많으면 숏 문구, 같으면 비슷하다고 한다", () => {
  assert.equal(ratioSentence(readLiquidations({ long_usd: 100, short_usd: 300 }, "1h")), "숏 청산이 75.0%로 더 많습니다.");
  assert.equal(ratioSentence(readLiquidations({ long_usd: 5, short_usd: 5 }, "1h")), "롱 · 숏 청산이 50.0%로 비슷합니다.");
});

test("값이 0 이면 비중 없이 없다고 말한다", () => {
  const v = readLiquidations({ total_usd: 0, long_usd: 0, short_usd: 0, long_pct: 0, short_pct: 0 }, "1h");
  assert.equal(v.longPct, null);
  assert.equal(ratioSentence(v), "이 구간에 잡힌 청산이 없습니다.");
  assert.equal(usdShort(v.total), "$0");
});

test("느슨하게 읽는다: 문자열 숫자 · 거래소 객체 · 비율 0~1 · 합계 없음", () => {
  const v = readLiquidations({
    long_usd: "3000", short_usd: "1000", long_pct: 0.75, short_pct: 0.25,
    exchanges: { binance: { long_usd: 2000, short_usd: 500 }, okx: { long: "1000", short: "500" } },
  }, "12h");
  assert.equal(v.total, 4000);
  assert.equal(v.longPct, 75);
  assert.equal(v.window, "12h");
  assert.deepEqual(v.sources, ["바이낸스", "OKX"]);
  // 합계 필드가 없으면 거래소 합으로
  const fromEx = readLiquidations({ exchanges: [{ name: "bybit", long_usd: 10, short_usd: 30 }] }, "1h");
  assert.equal(fromEx.total, 40);
  assert.equal(fromEx.shortPct, 75);
  assert.equal(readLiquidations({ detail: "x" }, "4h"), null);
  assert.equal(readLiquidations(null, "4h"), null);
});

test("수집 끊김 경고: 숫자 · 객체 · 거래소별 모양", () => {
  assert.equal(gapWarning(coverageGaps(12)), "구간 중 12분 수집 끊김 — 실제보다 적게 잡혔을 수 있습니다.");
  assert.equal(gapWarning(coverageGaps({ gap_minutes: 7 })), "구간 중 7분 수집 끊김 — 실제보다 적게 잡혔을 수 있습니다.");
  assert.equal(gapWarning(coverageGaps({ binance: 3, okx: { gap_minutes: 0 }, bybit: { missing_minutes: 15 } })),
    "수집 끊김: 바이낸스 3분 · 바이비트 15분 — 실제보다 적게 잡혔을 수 있습니다.");
  assert.equal(gapWarning(coverageGaps([{ exchange: "okx", gap_minutes: 4 }])),
    "수집 끊김: OKX 4분 — 실제보다 적게 잡혔을 수 있습니다.");
  assert.equal(gapWarning(coverageGaps({ exchanges: { binance: { gap_minutes: 2 } } })),
    "수집 끊김: 바이낸스 2분 — 실제보다 적게 잡혔을 수 있습니다.");
  assert.equal(gapWarning(coverageGaps(null)), null);
  assert.equal(gapWarning(coverageGaps({ gap_minutes: 0 })), null);
});

test("404 · 503 은 준비 중, 나머지는 사유를 보인다", () => {
  assert.equal(failureText(404, null).pending, true);
  assert.equal(failureText(503, "x").pending, true);
  const other = failureText(500, "서버에서 오류가 났습니다.");
  assert.equal(other.pending, false);
  assert.match(other.text, /불러오지 못했습니다: 서버에서 오류/);
});

test("창 값 검사", () => {
  assert.ok(isLiqWindow("4h"));
  assert.ok(!isLiqWindow("2h"));
  assert.ok(!isLiqWindow(null));
});
