import assert from "node:assert/strict";
import { test } from "node:test";
import { loadChartFills, reviewPath } from "./chartFills.ts";

test("the chart asks the review for its one ticker, the review screen for all", () => {
  assert.equal(reviewPath(180, "005930.KS"), "/api/review?days=180&ticker=005930.KS");
  assert.equal(reviewPath(180, "BRK.B"), "/api/review?days=180&ticker=BRK.B");
  assert.equal(reviewPath(90), "/api/review?days=90");
});

test("the chart loads fills with its ticker and keeps only that code", async () => {
  const calls = [];
  const review = async (days, ticker) => {
    calls.push([days, ticker]);
    return { fills: [{ ticker: "005930", price: 1440 }, { ticker: "005930.KS", price: 390 }, { ticker: "000660.KS", price: 1 }] };
  };
  const fills = await loadChartFills("005930.KS", review);
  assert.deepEqual(calls, [[180, "005930.KS"]]);
  assert.deepEqual(fills.map((f) => f.price), [1440, 390]);
});

test("a forbidden or failed review draws the chart without markers", async () => {
  const forbidden = Object.assign(new Error("forbidden"), { status: 403 });
  assert.deepEqual(await loadChartFills("AAPL", () => Promise.reject(forbidden)), []);
  assert.deepEqual(await loadChartFills("AAPL", () => Promise.reject(new TypeError("network"))), []);
});
