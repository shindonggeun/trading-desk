// #1308 livePoll.skipReread — 탭 복귀 · 첫 진입에 같은 피드를 두 번 읽지 않되, 끊긴 동안의 값은 다시 읽는다
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

registerHooks({
  resolve(specifier, context, next) {
    try {
      return next(specifier, context);
    } catch (error) {
      if (specifier.startsWith(".") && !specifier.endsWith(".ts")) return next(`${specifier}.ts`, context);
      throw error;
    }
  },
});
globalThis.window ??= globalThis;
const { skipReread, LIVE_REREAD_GRACE_MS } = await import("./livePoll.ts");

test("tab return: the missed-turn REST was sent as the new connection opened (even a moment before) — skip", () => {
  const downAt = 1_000, openedAt = 21_000;
  assert.equal(skipReread(20_999, openedAt, downAt), true);
});

test("first entry: REST was sent just before the gathered connection opened (within the grace) — skip", () => {
  assert.equal(skipReread(205, 524, 150), true);
  assert.equal(skipReread(5_000 - LIVE_REREAD_GRACE_MS, 5_000, 0), true);
  assert.equal(skipReread(5_000 - LIVE_REREAD_GRACE_MS - 1, 5_000, 0), false);
});

test("a dropped stream: the REST sent at the drop is older than the backoff reopen (≥1.5s) — read again, however slow it was", () => {
  const downAt = 10_000;
  assert.equal(skipReread(10_010, 10_000 + 1_500, downAt), false);
});

test("same connection back from degraded (opened before it went down) — read again", () => {
  assert.equal(skipReread(50_000, 1_000, 40_000), false);
});

test("no connection or no REST yet — read", () => {
  assert.equal(skipReread(5_000, null, 0), false);
  assert.equal(skipReread(0, 5_000, 0), false);
});
