import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

// optionFlow.ts 는 Vite 처럼 확장자 없이 import 한다("./format") — node 시험에서는 .ts 를 붙여 찾는다
registerHooks({
  resolve(spec, ctx, next) {
    try {
      return next(spec, ctx);
    } catch (e) {
      if (spec.startsWith(".") && !spec.endsWith(".ts")) return next(`${spec}.ts`, ctx);
      throw e;
    }
  },
});
const { optionDeltaAmount, optionSampleStamp, optionsAsOf, putCallLine, PUT_CALL_TIP } = await import("./optionFlow.ts");

test("외국인 풋 − 콜: 금액과 더 많은 쪽을 단정하지 않는 말로", () => {
  const put = putCallLine(900);                       // 백만 원 → 9억
  assert.equal(put.value, "+9억");
  assert.equal(put.lean, "풋 쪽 순매수가 더 많아요(하락 대비일 수 있음)");
  const call = putCallLine(-25_000);
  assert.equal(call.value, "-250억");
  assert.match(call.lean, /콜 쪽/);
  assert.equal(putCallLine(40).lean, "콜 · 풋이 비슷합니다");   // 1억 원 미만
  assert.equal(putCallLine(null), null);
  assert.match(PUT_CALL_TIP, /팔아도 순매수가 음수/);
});

test("옵션 시각은 한국시간으로 표시하고 장외·장중 표본 대기·원천 실패를 구분한다", () => {
  const response = {
    fetched_at: "2026-11-30T10:30:05+09:00", options: { as_of: "2026-11-30T01:30:05Z" },
    options_error: null, market_open: true,
  };
  assert.equal(optionsAsOf(response), "2026-11-30 10:30 기준");
  const previous = { ...response, options: { as_of: "2026-11-27T15:45:00+09:00" } };
  assert.equal(optionsAsOf(previous), "2026-11-27 15:45 마지막 정상값 · 새 표본 대기");
  assert.equal(optionsAsOf({ ...previous, market_open: false }), "2026-11-27 15:45 마지막 값 · 장외");
  assert.equal(optionsAsOf({ ...response, freshness: { live: false } }), "2026-11-30 10:30 마지막 값 · 장외");
  assert.equal(optionsAsOf({ ...response, options_error: "원천 오류" }), "2026-11-30 10:30 마지막 정상값");
  assert.equal(optionsAsOf(response, true), "2026-11-30 10:30 마지막 정상값");
  assert.equal(optionsAsOf({ ...response, options: null }), null);
  assert.equal(optionSampleStamp("2026-11-29T23:46:00Z"), "2026-11-30 08:46");
});

test("장중 전환 후에도 이전 장외 응답의 옵션 표본은 새 표본 대기로 표시한다", () => {
  const at = "2026-11-30T15:50:00+09:00";
  assert.equal(optionsAsOf({
    fetched_at: at, options: { as_of: at }, market_open: false, freshness: { live: true },
  }), "2026-11-30 15:50 마지막 정상값 · 새 표본 대기");
});

test("비교값의 부호, 실제 0과 결측을 구분한다", () => {
  assert.equal(optionDeltaAmount(100), "+1억");
  assert.equal(optionDeltaAmount(-20), "-2,000만");
  assert.equal(optionDeltaAmount(0), "0원");
  assert.equal(optionDeltaAmount(null), "자료 없음");
  assert.equal(optionDeltaAmount(undefined), "자료 없음");
  assert.equal(optionDeltaAmount(NaN), "자료 없음");
});
