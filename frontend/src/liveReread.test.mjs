// #1308 livePoll.skipReread — live 가 됐을 때 다시 읽기를 건너뛰는 것은 ready(서버 구독 시작) 뒤에 보낸 REST 뿐이다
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
const { skipReread } = await import("./livePoll.ts");

test("a REST sent after the new connection's ready already covers the stream — skip", () => {
  assert.equal(skipReread(21_050, 21_040, 1_000), true);
});

test("#866 first entry: the REST went out before ready (the bus may have sent alerts in between) — read again", () => {
  assert.equal(skipReread(205, 560, 150), false);
});

test("a dropped stream: the REST sent at the drop is older than the reconnect's ready — read again", () => {
  assert.equal(skipReread(10_010, 11_600, 10_000), false);
});

test("same connection back from degraded (ready before it went down) — read again", () => {
  assert.equal(skipReread(50_000, 1_000, 40_000), false);
});

test("no ready connection or no REST yet — read", () => {
  assert.equal(skipReread(5_000, null, 0), false);
  assert.equal(skipReread(0, 5_000, 0), false);
});
