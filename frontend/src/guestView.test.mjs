import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";

const store = new Map();
globalThis.window = { localStorage: {
  getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v), removeItem: (k) => store.delete(k),
} };
const { clearGuestView, guestParts, guestSession, isGuestView, noteAccount, noteStatus } = await import("./guestView.ts");
const KEY = "desk.guestView";
const guestStatus = { now: "", jobs: [], cooldowns: {} };
const fullStatus = { ...guestStatus, role: "all" };

beforeEach(() => clearGuestView());

test("아직 모르면 소유자로 친다", () => {
  assert.equal(isGuestView(), false);
  noteStatus(fullStatus, guestSession());
  noteAccount(true);
  assert.equal(isGuestView(), false);
  assert.equal(store.has(KEY), false);
});

test("진단 필드 없는 상태 응답은 guest, 다시 오면 소유자로 돌아온다", () => {
  noteStatus(guestStatus, guestSession());
  assert.equal(isGuestView(), true);
  assert.equal(store.get(KEY), "status");
  noteStatus(fullStatus, guestSession());
  assert.equal(isGuestView(), false);
});

test("계좌 403 으로 안 guest 는 모두에게 진단을 주는 legacy 상태 응답에 풀리지 않는다", () => {
  noteAccount(false);
  noteStatus(fullStatus, guestSession());
  assert.equal(isGuestView(), true);
  noteAccount(true);      // 계좌가 답하면 소유자다
  assert.equal(isGuestView(), false);
  assert.equal(store.has(KEY), false);
});

test("로그아웃하면 지운다", () => {
  noteAccount(false);
  clearGuestView();
  assert.equal(isGuestView(), false);
  assert.equal(store.has(KEY), false);
});

test("로그아웃은 이 탭이 몰랐던, 다른 탭이 써 둔 값도 지운다", () => {
  store.set(KEY, "account");
  assert.equal(isGuestView(), false);
  clearGuestView();
  assert.equal(store.has(KEY), false);
});

test("로그아웃 전에 보낸 상태 요청의 늦은 응답은 다음 계정의 것으로 읽지 않는다", () => {
  const sentIn = guestSession();
  clearGuestView();
  noteStatus(guestStatus, sentIn);
  assert.equal(isGuestView(), false);
  assert.equal(store.has(KEY), false);
});

test("저장소가 막혀도 이번 화면에서는 안다", () => {
  const { localStorage } = window;
  window.localStorage = { setItem() { throw new Error("blocked"); }, removeItem() { throw new Error("blocked"); } };
  try {
    noteStatus(guestStatus, guestSession());
    assert.equal(isGuestView(), true);
    clearGuestView();
    assert.equal(isGuestView(), false);
  } finally {
    window.localStorage = localStorage;
  }
});

test("나눈 차례는 빠짐없이 순서대로, 빈 차례 없이", () => {
  const items = Array.from({ length: 27 }, (_, i) => i);
  const parts = guestParts(items, 3);
  assert.deepEqual(parts.map((p) => p.length), [3, 8, 8, 8]);
  assert.deepEqual(parts.flat(), items);
  assert.deepEqual(guestParts([1, 2, 3], 3), [[1, 2, 3]]);
  assert.deepEqual(guestParts([], 3), []);
});
