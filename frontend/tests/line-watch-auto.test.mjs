import assert from "node:assert/strict";
import { test } from "node:test";
import { autoWatch } from "../src/components/lineWatchSettingsModel.ts";

const auto = (held, holdings_available = true) => ({ always: ["NQ=F"], held, holdings_available });

test("#1284 an older server without auto shows nothing", () => {
  assert.equal(autoWatch({ enabled: true }), null);
});

test("#1284 the held tickers show while the switch is on", () => {
  const view = autoWatch({ enabled: true, holdings: true, auto: auto(["SOXL", "KORU"]) });
  assert.deepEqual(view, { on: true, available: true, always: ["NQ=F"], held: ["SOXL", "KORU"], note: null,
    timeframes: [], events: [], alwaysTimeframes: [], alwaysEvents: [] });
  assert.equal(autoWatch({ enabled: true, auto: auto(["SOXL"]) }).on, true);           // default on
});

test("#1284 off, a watch not yet on, nothing read yet and protected mode", () => {
  assert.deepEqual(autoWatch({ enabled: true, holdings: false, auto: auto(["SOXL"]) }).held, []);
  assert.match(autoWatch({ enabled: false, holdings: true, auto: auto([]) }).note, /켜면/);
  assert.match(autoWatch({ enabled: true, holdings: true, auto: auto([]) }).note, /아직/);
  const guarded = autoWatch({ enabled: true, holdings: true, auto: auto(["SOXL"], false) });
  assert.equal(guarded.available, false);
  assert.deepEqual(guarded.held, []);
  assert.match(guarded.note, /보호 모드/);
});

test("#1284 the frames and events the auto tickers use", () => {
  const view = autoWatch({ enabled: true, auto: { ...auto([]), timeframes: ["60m"], events: { touch: true, break: false } } });
  // a server before #1429 used the same values for the holdings
  assert.deepEqual([view.timeframes, view.events], [["60m"], ["touch"]]);
  assert.deepEqual([view.alwaysTimeframes, view.alwaysEvents], [["60m"], ["touch"]]);
});

test("#1430 the holdings' own frames and events stay apart from NQ=F's", () => {
  const held_timeframes = ["15m", "30m", "60m", "120m", "240m"];
  const view = autoWatch({ enabled: true, auto: { ...auto(["SOXL"]), timeframes: ["1d"], events: { touch: true },
    held_timeframes, held_events: { touch: true, break: true, retest: false, long: false } } });
  assert.deepEqual([view.timeframes, view.events], [held_timeframes, ["touch", "break"]]);
  assert.deepEqual([view.alwaysTimeframes, view.alwaysEvents], [["1d"], ["touch"]]);
  assert.equal(view.note, null);
  const quiet = autoWatch({ enabled: true, auto: { ...auto([]), held_timeframes, held_events: { touch: false } } });
  assert.match(quiet.note, /알림 유형.*모두 꺼져/);
  // the empty values another account gets never fall back to NQ=F's
  const hidden = autoWatch({ enabled: false, auto: { ...auto([]), timeframes: ["60m"], events: { touch: true },
    held_timeframes: [], held_events: {} } });
  assert.deepEqual([hidden.timeframes, hidden.events], [[], []]);
});
