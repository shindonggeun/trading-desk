import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";

const worker = readFileSync(new URL("../public/sw.js", import.meta.url), "utf8");
const origin = "https://desk.example";
const target = origin + "/#/market";

async function click(clients) {
  const handlers = new Map();
  runInNewContext(worker, { URL, self: {
    location: { origin }, clients, addEventListener: (type, handle) => handlers.set(type, handle),
  } });
  let work, closed = false;
  handlers.get("notificationclick")({
    notification: { data: { url: target }, close: () => { closed = true; } },
    waitUntil: promise => { work = promise; },
  });
  await work;
  assert.equal(closed, true);
}

test("a focused tab with no navigated client receives the route message", async () => {
  const calls = [];
  await click({
    matchAll: async () => [{ url: origin + "/#/settings", focus: async () => { calls.push("focus"); },
      navigate: async url => { calls.push(url); return null; },
      postMessage: message => { assert.equal(message.type, "open"); calls.push(message.url); } }],
    openWindow: async () => assert.fail("the focused tab can still handle the route"),
  });
  assert.deepEqual(calls, ["focus", target, target]);
});

test("a tab lost during navigation or message delivery falls back to opening the chart", async () => {
  const opened = [];
  await click({
    matchAll: async () => [{ url: origin, focus: async () => {}, navigate: async () => null,
      postMessage: () => { throw new Error("client was closed"); } }],
    openWindow: async url => { opened.push(url); },
  });
  assert.deepEqual(opened, [target]);
});
