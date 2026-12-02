import assert from "node:assert/strict";
import { test } from "node:test";
import { clearDayCallSnapshot, readDayCallSnapshot, saveDayCallSnapshot, tradeDay } from "./dayCallSnapshot.ts";

const memory = () => {
  const m = new Map();
  return {
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => m.set(k, String(v)),
    removeItem: (k) => m.delete(k),
    get size() { return m.size; },
    raw: () => [...m.values()][0],
  };
};
const blocked = { getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); }, removeItem() { throw new Error("blocked"); } };
const call = { stage: "up", verdict: "long", probs: { up: 60 } };
const kr = { market: "kr", date: "2026-12-02", today: true, stages: [], calls: { prev_close: call }, rounds: { prev_close: [call, call] } };
const us = { market: "us", date: "2026-12-01", today: false, stages: [], calls: {}, rounds: {} };
// 2026-12-02 10:00 KST
const NOW = Date.parse("2026-12-02T01:00:00Z");

test("the trade day turns at 06:00 KST, so the US session before dawn belongs to the day before", () => {
  assert.equal(tradeDay(Date.parse("2026-12-01T20:59:00Z")), "2026-12-01");   // 05:59 KST
  assert.equal(tradeDay(Date.parse("2026-12-01T21:00:00Z")), "2026-12-02");   // 06:00 KST
  assert.equal(tradeDay(NOW), "2026-12-02");
});

test("a saved board comes back for the same account on the same trade day, without round lists", () => {
  const s = memory();
  saveDayCallSnapshot("owner@example.test", { kr, us }, NOW, s);
  const got = readDayCallSnapshot("owner@example.test", NOW + 3_600_000, s);
  assert.deepEqual(got.kr.calls, kr.calls);
  assert.deepEqual(got.kr.rounds, {});
  assert.equal(got.us.date, "2026-12-01");
});

test("only the fields the card draws are stored", () => {
  const s = memory();
  saveDayCallSnapshot("owner@example.test", { kr: { ...kr, note: ["n"], context: ["x"], schedule: { at: "07:30" } } }, NOW, s);
  assert.deepEqual(Object.keys(JSON.parse(s.raw()).calls.kr).sort(), ["calls", "date", "market", "note", "rounds", "stages", "today"]);
});

test("another account never reads the saved board", () => {
  const s = memory();
  saveDayCallSnapshot("owner@example.test", { kr }, NOW, s);
  assert.equal(readDayCallSnapshot(null, NOW, s), null);
  assert.equal(readDayCallSnapshot("guest@example.test", NOW, s), null);
  assert.equal(s.size, 0, "another account's value is removed when read");
  saveDayCallSnapshot("owner@example.test", { kr }, NOW, s);
  // 다음 계정의 저장은 같은 칸을 덮는다 — 두 계정의 값이 함께 남지 않는다
  saveDayCallSnapshot("guest@example.test", { us }, NOW, s);
  assert.equal(s.size, 1);
  assert.equal(readDayCallSnapshot("guest@example.test", NOW, s).us.market, "us");
  assert.equal(readDayCallSnapshot("owner@example.test", NOW, s), null);
});

test("signed-out pages neither save nor read", () => {
  const s = memory();
  saveDayCallSnapshot(null, { kr }, NOW, s);
  assert.equal(s.size, 0);
});

test("a new trade day, a cleared slot, or a malformed value falls back to waiting for the server", () => {
  const s = memory();
  saveDayCallSnapshot("owner@example.test", { kr }, NOW, s);
  assert.equal(readDayCallSnapshot("owner@example.test", NOW + 24 * 3_600_000, s), null);
  assert.equal(s.size, 0, "a past trade day's value is removed when read");
  saveDayCallSnapshot("owner@example.test", { kr }, NOW, s);
  clearDayCallSnapshot(s);
  assert.equal(readDayCallSnapshot("owner@example.test", NOW, s), null);
  s.setItem("desk.daycall.snapshot", "{not json");
  assert.equal(readDayCallSnapshot("owner@example.test", NOW, s), null);
  s.setItem("desk.daycall.snapshot", JSON.stringify({ v: 1, account: "owner@example.test", day: "2026-12-02", calls: { kr: { market: "us" }, us: "x" } }));
  assert.equal(readDayCallSnapshot("owner@example.test", NOW, s), null);
});

test("a board with no usable market removes the old slot", () => {
  const s = memory();
  saveDayCallSnapshot("owner@example.test", { kr }, NOW, s);
  saveDayCallSnapshot("owner@example.test", {}, NOW, s);
  assert.equal(s.size, 0);
});

test("blocked storage (private mode) never throws", () => {
  assert.doesNotThrow(() => saveDayCallSnapshot("owner@example.test", { kr }, NOW, blocked));
  assert.equal(readDayCallSnapshot("owner@example.test", NOW, blocked), null);
  assert.doesNotThrow(() => clearDayCallSnapshot(blocked));
  assert.equal(readDayCallSnapshot("owner@example.test", NOW, null), null);
});
