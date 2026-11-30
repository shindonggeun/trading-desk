import assert from "node:assert/strict";
import { test } from "node:test";
import { chartTailBar } from "./liveBar.ts";

const bar = { at: "2026-11-23T15:05:00+00:00", open: 100, high: 102, low: 99, close: 101, volume: 10 };
const quote = { state: "price_only", live: true, estimated: false, price: 150, bar };

test("the source's intraday candle still renders when a quote cannot move it", () => {
  assert.equal(chartTailBar(quote, true), bar);
  assert.equal(chartTailBar(quote, true).close, 101);
});

test("closed prices and estimates keep their price-only rendering", () => {
  assert.equal(chartTailBar({ ...quote, live: false }, true), null);
  assert.equal(chartTailBar({ ...quote, estimated: true }, true), null);
  assert.equal(chartTailBar({ ...quote, bar: { ...bar, estimated: true } }, true), null);
  assert.equal(chartTailBar(quote, false), null);
  assert.equal(chartTailBar({ ...quote, state: "appended" }, true), bar);
});
