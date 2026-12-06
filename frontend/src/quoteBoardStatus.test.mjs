import assert from "node:assert/strict";
import { test } from "node:test";
import { boardStatus, boardStatusText, boardStatusTitle, failureReason } from "./quoteBoardStatus.ts";

// #1287 시세판 머리 줄: 첫 응답 전 · 값 없음(원천 없음) · 실패 · 정상을 가른다
const fmt = (iso) => `T(${iso.slice(11, 16)})`;
const text = (tickers, items, failure = null) => boardStatusText(boardStatus(tickers, items, failure), fmt);
const none = (ticker) => ({ ticker, state: "unavailable", fetched_at: null });
const est = (ticker, at) => ({ ticker, state: "estimate", fetched_at: at });
const fail = { at: "2026-12-06T05:10:00Z", reason: "서버에서 오류가 났습니다." };

test("첫 응답 전에만 불러오는 중이다", () => {
  assert.deepEqual(boardStatus(["NVDA"], {}, null), { kind: "loading" });
  assert.equal(text(["NVDA"], {}), "불러오는 중");
});

test("응답을 받았는데 모든 칸이 추정 불가면 원천 없음을 말한다(불러오는 중에 멈추지 않는다)", () => {
  const items = { NVDA: none("NVDA"), AMD: none("AMD") };
  assert.deepEqual(boardStatus(["NVDA", "AMD"], items, null), { kind: "empty", noSource: true, failure: null });
  assert.equal(text(["NVDA", "AMD"], items), "시세 원천 없음 — 실시간 · 추정 모두 불가");
  // 일부만 받은 동안에도 받은 칸이 모두 추정 불가면 같다
  assert.equal(text(["NVDA", "AMD"], { NVDA: none("NVDA") }), "시세 원천 없음 — 실시간 · 추정 모두 불가");
});

test("값이 있는 칸의 가장 늦은 시각으로 갱신 시각을 보인다 — 지금 묶음 밖의 칸은 보지 않는다", () => {
  const items = {
    NVDA: est("NVDA", "2026-12-06T05:01:00Z"),
    AMD: none("AMD"),
    OLD: est("OLD", "2026-12-06T05:09:00Z"),
    BAD: est("BAD", "not a time"),
  };
  assert.equal(text(["NVDA", "AMD", "BAD"], items), "T(05:01) 갱신");
});

test("값을 받기 전 실패는 사유와 시각을, 받은 뒤 실패는 꼬리로 보인다", () => {
  assert.equal(text(["NVDA"], {}, fail), "T(05:10) 불러오지 못함 — 서버에서 오류가 났습니다.");
  assert.equal(text(["NVDA"], { NVDA: est("NVDA", "2026-12-06T05:01:00Z") }, fail), "T(05:01) 갱신 · T(05:10) 갱신 실패 — 마지막 값");
  assert.equal(text(["NVDA"], { NVDA: none("NVDA") }, fail), "시세 원천 없음 — 실시간 · 추정 모두 불가 · T(05:10) 갱신 실패 — 다시 시도하는 중");
});

test("실패 사유는 값을 받은 뒤에도 툴팁으로 남는다", () => {
  assert.equal(boardStatusTitle(boardStatus(["NVDA"], { NVDA: est("NVDA", "2026-12-06T05:01:00Z") }, fail)), "서버에서 오류가 났습니다.");
  assert.equal(boardStatusTitle(boardStatus(["NVDA"], {}, null)), undefined);
});

test("읽을 종목이 없으면 불러오는 중이 아니라 볼 종목 없음이다", () => {
  assert.equal(text([], {}), "볼 종목 없음");
});

test("값이 있는 상태인데 시각이 없는 칸만 있으면 받은 값 없음이다", () => {
  assert.equal(text(["NVDA"], { NVDA: { state: "live", fetched_at: null } }), "받은 값 없음");
});

test("실패 사유: 한국어 오류는 첫 문장, 그 밖은 연결 실패", () => {
  assert.equal(failureReason(new Error("서버에서 오류가 났습니다. 잠시 뒤 다시 시도해 주세요.")), "서버에서 오류가 났습니다.");
  assert.equal(failureReason(new TypeError("Failed to fetch")), "서버에 연결할 수 없습니다.");
  assert.equal(failureReason("x"), "서버에 연결할 수 없습니다.");
});
