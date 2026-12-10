// #1308 sseFollow.ts — 숨은 탭에서 닫고, 보이면 다시 열고, 401 · 403 뒤에는 열지 않는다
import assert from "node:assert/strict";
import { test } from "node:test";
import { followSse } from "./sseFollow.ts";

class FakeSource {
  constructor(url) {
    this.url = url;
    this.readyState = 0;
    this.closed = false;
  }
  close() {
    this.closed = true;
    this.readyState = 2;
  }
  open() { this.readyState = 1; this.onopen?.(); }
  message(data) { this.onmessage?.({ data }); }
  fail(closed = true) { this.readyState = closed ? 2 : 0; this.onerror?.(); }
}

function fixture(t, { visibility = "visible", check = async () => true } = {}) {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const sources = [];
  const doc = Object.assign(new EventTarget(), { visibilityState: visibility });
  const states = [];
  const messages = [];
  const checks = [];
  const stop = followSse({
    url: "/api/portfolio/stream",
    onMessage: (d) => messages.push(d),
    onState: (s) => states.push(s),
    check: (current) => { checks.push(current); return check(current); },
  }, { makeSource: (url) => { const s = new FakeSource(url); sources.push(s); return s; }, doc });
  const show = (v) => { doc.visibilityState = v; doc.dispatchEvent(new Event("visibilitychange")); };
  const open = () => sources.filter((s) => !s.closed);
  return { sources, states, messages, checks, stop, show, open };
}
const settle = () => new Promise((r) => setImmediate(r));

test("hidden closes the stream as paused; visible opens one new stream", (t) => {
  const f = fixture(t);
  f.sources[0].open();
  f.sources[0].message("a");
  f.show("hidden");
  assert.equal(f.open().length, 0);
  assert.deepEqual(f.states, ["live", "paused"]);
  f.show("hidden");   // 두 번 와도 그대로
  assert.deepEqual(f.states, ["live", "paused"]);
  f.show("visible");
  assert.equal(f.sources.length, 2);
  assert.equal(f.open().length, 1);
  f.sources[0].message("late");   // 닫힌 연결의 늦은 메시지는 버린다
  f.sources[1].message("b");
  assert.deepEqual(f.messages, ["a", "b"]);
  f.stop();
  assert.equal(f.open().length, 0);
});

test("a tab that starts hidden opens nothing until it is shown", (t) => {
  const f = fixture(t, { visibility: "hidden" });
  assert.equal(f.sources.length, 0);
  assert.deepEqual(f.states, ["paused"], "the screen learns it started paused (LiveChart refills on return)");
  f.show("visible");
  assert.equal(f.sources.length, 1);
  f.sources[0].open();
  assert.deepEqual(f.states, ["paused", "live"]);
  f.stop();
});

test("a pending retry is dropped while hidden — showing the tab reconnects at once", async (t) => {
  const f = fixture(t);
  f.sources[0].fail();
  await settle();
  assert.deepEqual(f.states, ["lost"]);
  f.show("hidden");
  t.mock.timers.tick(120_000);
  assert.equal(f.sources.length, 1, "no reconnect while hidden");
  f.show("visible");
  assert.equal(f.sources.length, 2);
  f.stop();
});

test("an access check answered after the tab was hidden is ignored", async (t) => {
  let answer;
  const f = fixture(t, { check: () => new Promise((r) => { answer = r; }) });
  f.sources[0].fail();
  f.show("hidden");
  answer(true);
  await settle();
  t.mock.timers.tick(120_000);
  assert.equal(f.sources.length, 1);
  assert.equal(f.checks[0](), false, "the check's current() turns false once hidden");
  f.show("visible");
  assert.equal(f.sources.length, 2);
  f.stop();
});

test("#775 after a 401 · 403 (check false) the stream stays closed, even across tab returns", async (t) => {
  const f = fixture(t, { check: async () => false });
  f.sources[0].fail();
  await settle();
  t.mock.timers.tick(120_000);
  f.show("hidden");
  f.show("visible");
  assert.equal(f.sources.length, 1);
  assert.deepEqual(f.states, ["lost"]);
  f.stop();
});

test("a transient failure retries with a growing pause from 3s", async (t) => {
  const f = fixture(t);
  f.sources[0].fail(false);   // the browser is retrying by itself — no check
  assert.equal(f.checks.length, 0);
  f.sources[0].fail();
  await settle();
  t.mock.timers.tick(2999);
  assert.equal(f.sources.length, 1);
  t.mock.timers.tick(1);
  assert.equal(f.sources.length, 2);
  f.sources[1].fail();
  await settle();
  t.mock.timers.tick(5999);
  assert.equal(f.sources.length, 2);
  t.mock.timers.tick(1);
  assert.equal(f.sources.length, 3);
  f.stop();
});
