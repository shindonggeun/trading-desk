import assert from "node:assert/strict";
import { test } from "node:test";
import {
  coverageGaps, failureText, gapWarning, isLiqWindow, noCoverageSource, noCoverageText, pctText, ratioSentence, readLiquidations, sourceLine, usdShort,
} from "../src/liquidations.ts";

// #1322 백엔드 `crypto_liquidations.summarize()` 의 실제 응답 모양(docs/crypto-liquidations.md 응답 계약).
// per: 거래소별 [롱 USD, 숏 USD, 끊긴 분]. 합계 · 비중 · coverage 는 summarize() 와 같은 규칙으로 만든다.
const SOURCES = { binance: "바이낸스", bybit: "바이비트", okx: "OKX" };
const MINUTES = { "1h": 60, "4h": 240, "12h": 720, "24h": 1440 };
function summarizeLike(window, per) {
  const rows = Object.entries(SOURCES).map(([exchange, name]) => {
    const [long_usd, short_usd, gap_minutes] = per[exchange] ?? [0, 0, 0];
    return { exchange, name, total_usd: long_usd + short_usd, long_usd, short_usd, count: long_usd + short_usd > 0 ? 3 : 0, gap_minutes };
  });
  const long = rows.reduce((a, r) => a + r.long_usd, 0);
  const short = rows.reduce((a, r) => a + r.short_usd, 0);
  const total = long + short;
  const pct = (v) => (total > 0 ? Math.round((v / total) * 1000) / 10 : null);
  const gaps = Object.fromEntries(rows.map((r) => [r.exchange, r.gap_minutes]));
  return {
    symbol: "BTC", window, as_of: "2026-12-06T05:32:00Z",
    total_usd: total, long_usd: long, short_usd: short, long_pct: pct(long), short_pct: pct(short),
    count: rows.reduce((a, r) => a + r.count, 0),
    by_exchange: rows,
    sources: rows.map((r) => ({ exchange: r.exchange, name: r.name, note: "…" })),
    coverage: { window_minutes: MINUTES[window], gap_minutes: Math.max(...Object.values(gaps)), gap_minutes_by_exchange: gaps },
  };
}

// 정상: 세 거래소 모두 끊김 없음
const contract = summarizeLike("4h", {
  binance: [60_000_000, 500_000, 0], bybit: [25_000_000, 300_000, 0], okx: [6_500_000, 83_000, 0],
});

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
  assert.equal(v.windowMinutes, 240);
  assert.equal(v.noCoverage, false);
  assert.deepEqual(v.missing, []);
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

test("#1322 전부 끊김: 수집 없음은 청산 0 이 아니라 집계 불가다", () => {
  for (const win of ["4h", "24h"]) {
    const m = MINUTES[win];
    const raw = summarizeLike(win, { binance: [0, 0, m], bybit: [0, 0, m], okx: [0, 0, m] });
    const v = readLiquidations(raw, win);
    assert.equal(v.noCoverage, true, win);
    assert.equal(v.windowMinutes, m);
    assert.deepEqual(v.missing, ["바이낸스", "바이비트", "OKX"]);
    assert.equal(noCoverageSource(v.missing), "바이낸스 · 바이비트 · OKX 수집 없음");
    assert.match(noCoverageText("4시간").title, /집계할 수 없습니다/);
  }
  // 응답 창과 계약의 window_minutes 가 없어도 창 이름으로 안다
  const bare = summarizeLike("1h", { binance: [0, 0, 60], bybit: [0, 0, 60], okx: [0, 0, 60] });
  delete bare.coverage.window_minutes;
  assert.equal(readLiquidations(bare, "1h").noCoverage, true);
});

test("#1322 한 거래소만 창 전체 끊김: 값은 보이고 그 거래소를 밝힌다", () => {
  const raw = summarizeLike("4h", { binance: [0, 0, 240], bybit: [2_000_000, 500_000, 0], okx: [400_000, 100_000, 0] });
  const v = readLiquidations(raw, "4h");
  assert.equal(v.noCoverage, false);
  assert.equal(v.total, 3_000_000);
  assert.deepEqual(v.gaps, [{ exchange: "binance", minutes: 240 }]);
  assert.deepEqual(v.missing, ["바이낸스"]);
  assert.equal(gapWarning(v.gaps, v.windowMinutes), "수집 끊김: 바이낸스 240분(구간 전체) — 실제보다 적게 잡혔을 수 있습니다.");
  assert.equal(sourceLine(v.sources, v.missing), "바이비트 · OKX 합계(전 거래소 아님 · 바이낸스 수집 없음)");
  assert.equal(ratioSentence(v), "롱 청산이 80.0%로 더 많습니다.");
});

test("#1322 일부 시간만 끊김 · 값 0: 거래소별 분을 적고 '없다'는 수집된 곳으로 한정한다", () => {
  const partial = readLiquidations(summarizeLike("1h", { binance: [0, 0, 0], bybit: [0, 0, 12], okx: [0, 0, 3] }), "1h");
  assert.equal(partial.noCoverage, false);
  assert.deepEqual(partial.missing, []);
  assert.equal(gapWarning(partial.gaps, partial.windowMinutes), "수집 끊김: 바이비트 12분 · OKX 3분 — 실제보다 적게 잡혔을 수 있습니다.");
  assert.equal(ratioSentence(partial), "수집된 시간에는 이 구간에 잡힌 청산이 없습니다.");
  // 수집기가 막 다시 붙어 창 전체에서 1분만 빠짐: 집계 불가는 아니지만 "없다"를 수집된 시간으로 한정한다
  const restarted = readLiquidations(summarizeLike("24h", { binance: [0, 0, 1439], bybit: [0, 0, 1439], okx: [0, 0, 1439] }), "24h");
  assert.equal(restarted.noCoverage, false);
  assert.equal(ratioSentence(restarted), "수집된 시간에는 이 구간에 잡힌 청산이 없습니다.");
  const twoDead = readLiquidations(summarizeLike("1h", { binance: [0, 0, 60], bybit: [0, 0, 60], okx: [0, 0, 0] }), "1h");
  assert.equal(twoDead.noCoverage, false, "한 곳이라도 수집됐으면 0 은 실제 값");
  assert.equal(ratioSentence(twoDead), "수집된 거래소에서는 이 구간에 잡힌 청산이 없습니다.");
  assert.equal(sourceLine(twoDead.sources, twoDead.missing), "OKX 합계(전 거래소 아님 · 바이낸스 · 바이비트 수집 없음)");
});

test("#1322 거래소별 끊김: gap_minutes_by_exchange 가 없으면 by_exchange[].gap_minutes, 그것도 없으면 최댓값", () => {
  const raw = summarizeLike("4h", { binance: [0, 0, 240], bybit: [1_000, 0, 0], okx: [0, 0, 30] });
  const noMap = { ...raw, coverage: { window_minutes: 240, gap_minutes: 240 } };
  assert.deepEqual(coverageGaps(noMap.coverage, noMap.by_exchange),
    [{ exchange: "binance", minutes: 240 }, { exchange: "okx", minutes: 30 }]);
  assert.deepEqual(readLiquidations(noMap, "4h").missing, ["바이낸스"]);
  const onlyMax = { ...noMap, by_exchange: raw.by_exchange.map(({ gap_minutes: _g, ...r }) => r) };
  assert.deepEqual(coverageGaps(onlyMax.coverage, onlyMax.by_exchange), [{ exchange: null, minutes: 240 }]);
  // 어느 거래소인지 모르면 값이 있는 한 집계 불가라고 하지 않는다
  assert.equal(readLiquidations(onlyMax, "4h").noCoverage, false);
  const maxDead = readLiquidations({ ...onlyMax, total_usd: 0, long_usd: 0, short_usd: 0 }, "4h");
  assert.equal(maxDead.noCoverage, true);
  assert.equal(noCoverageSource(maxDead.missing), "공개 거래소 피드 · 수집 기록 없음", "어느 거래소인지 모르면 나열하지 않는다");
});

test("#1322 경계: 값이 잡힌 거래소 · 끊김 0분 거래소 · window_minutes 키", () => {
  // 끊김 기록은 창 전체지만 값이 잡힌 거래소(플러시 전 소켓이 끊김)는 빠졌다고 하지 않고, 값도 숨기지 않는다
  const flap = readLiquidations(summarizeLike("1h", { binance: [5_000, 0, 60], bybit: [0, 0, 60], okx: [0, 0, 60] }), "1h");
  assert.equal(flap.noCoverage, false);
  assert.equal(flap.total, 5_000);
  assert.deepEqual(flap.missing, ["바이비트", "OKX"]);
  assert.equal(sourceLine(flap.sources, flap.missing), "바이낸스 합계(전 거래소 아님 · 바이비트 · OKX 수집 없음)");
  // sources · by_exchange 가 없어도 끊김 지도의 0분 거래소는 수집 중이던 곳이다
  const loose = readLiquidations({ total_usd: 0, coverage: { window_minutes: 240, gap_minutes_by_exchange: { binance: 240, bybit: 0, okx: 0 } } }, "4h");
  assert.equal(loose.noCoverage, false);
  assert.deepEqual(loose.missing, ["바이낸스"]);
  // window_minutes 는 거래소가 아니다
  assert.deepEqual(coverageGaps({ window_minutes: 60, binance: 60 }), [{ exchange: "binance", minutes: 60 }]);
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
