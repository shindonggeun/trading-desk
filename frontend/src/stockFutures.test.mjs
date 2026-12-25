import assert from "node:assert/strict";
import { test } from "node:test";
import { bars, emptyText, linePath, reading, rollDays, signed, staleReason } from "./stockFutures.ts";

const day = (spot, oi_change) => ({ spot, oi_change });

test("주가와 미결제약정의 조합: 방향 네 가지와 그대로인 날", () => {
  const say = (move, change) => reading([day(100 + move, change), day(100, null)]);
  assert.match(say(1, 5), /오르고 미결제약정도 늘었습니다/);
  assert.match(say(1, -5), /올랐지만 미결제약정은 줄었습니다/);
  assert.match(say(-1, 5), /내렸지만 미결제약정은 늘었습니다/);
  assert.match(say(-1, -5), /내리고 미결제약정도 줄었습니다/);
  assert.match(say(0, 5), /그대로인데 미결제약정은 늘었습니다/);
  assert.match(say(-1, 0), /내렸지만 미결제약정은 그대로/);
  assert.match(say(0, 0), /모두 전날 그대로/);
});

test("전날과 비교할 수 없으면 방향을 말하지 않는다", () => {
  for (const items of [[], [day(100, 5)], [day(101, null), day(100, 3)], [day(null, 5), day(100, 3)], [day(101, 5), day(null, 3)]]) {
    assert.match(reading(items), /비교할 값이 없어/);
  }
});

test("빈 상태마다 다른 안내", () => {
  const say = (status, reason = null, items = []) => emptyText({ status, reason, items });
  assert.equal(say("ok", null, [day(1, 1)]), null);
  const texts = [say("ok"), say("no_futures"), say("no_key"), say("collecting", "not_collected"), say("collecting", "not_approved"),
    ...["kosdaq", "no_name", "ambiguous_name", "price_mismatch", "name_mismatch", "unchecked", "new_code"].map((r) => say("unmapped", r))];
  assert.equal(new Set(texts).size, texts.length);
  assert.match(say("collecting", "not_collected"), /모으는 중/);
  for (const r of ["not_approved", "key_error", "feeds_off", "fake_runs", "refused"]) assert.doesNotMatch(say("collecting", r), /모으는 중/, r);
  assert.match(say("unmapped", "kosdaq"), /선물이 없다는 뜻은 아닙니다/);
  assert.equal(staleReason("new_code"), staleReason("not_collected"));
});

test("부호: 0 과 반올림해 0 인 값에는 붙이지 않는다", () => {
  assert.deepEqual([1234.5, -300, 0, -0.001, null].map(signed), ["+1,234.5", "-300", "0", "0", "—"]);
});

test("선은 빈 날에서 끊기고 홀로 남은 날은 점으로 남는다", () => {
  assert.equal(linePath([null, null], 100, 40), "");
  const path = linePath([1, 2, null, 3, null, 4, 5], 70, 40);
  assert.equal(path.match(/M/g).length, 3);
  assert.equal(path.match(/h0\.01/g).length, 1);
  assert.ok(!linePath([5, 5], 100, 40).includes("NaN"));
});

test("막대는 0 에서 자라고 상자를 벗어나지 않는다", () => {
  for (const values of [[10, -30, null, 0, 20], [5, 6], [-5, -6], [0, 0], [null], Array.from({ length: 60 }, (_, i) => i - 30)]) {
    const { zero, bars: got } = bars(values, 320, 44);
    assert.equal(got.length, values.filter((v) => v).length);
    for (const b of got) {
      assert.ok(Math.abs((b.value > 0 ? b.y + b.height : b.y) - zero) < 1e-6);
      assert.ok(b.x >= 0 && b.x + b.width <= 320 && b.y >= -1 && b.y + b.height <= 45, JSON.stringify(b));
    }
  }
});

test("최근월물이 바뀐 날", () => {
  const e = (expiry) => ({ expiry });
  assert.deepEqual(rollDays([e("2026-11-12"), e("2026-11-12"), e("2026-12-10"), e(null), e("2027-01-14")]), [2]);
});
