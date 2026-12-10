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

const at = "2026-11-30T12:00:00Z";
const estimate = (ticker, id, price) => ({
  kind: "quote", key: ticker, event_id: id, source: "binance-estimate", source_at: at, observed_at: at,
  payload: { ticker, state: "estimate", price, fetched_at: at, session: "closed" },
});

class FixtureSource extends EventTarget {
  constructor(url) {
    super();
    this.url = new URL(url, "https://desk.example");
    this.closed = false;
  }
  close() {
    this.closed = true;
  }
  emit(event, data) {
    this.dispatchEvent(new MessageEvent(event, { data: JSON.stringify({ v: 1, ...data }) }));
  }
}

async function fixture(t) {
  t.mock.timers.enable({ apis: ["setTimeout", "setInterval"] });
  globalThis.window = globalThis;
  globalThis.document = Object.assign(new EventTarget(), { visibilityState: "visible" });
  globalThis.EventSource = FixtureSource;
  const module = new URL("./marketStream.ts", import.meta.url);
  module.searchParams.set("test", t.name);
  const { setEventSourceFactory, streamConnecting, streamCovers, streamReadyAt, subscribe } = await import(module);
  const connections = [];
  setEventSourceFactory((url) => {
    const connection = new FixtureSource(url);
    connections.push(connection);
    return connection;
  });
  const changeVisibility = (visibilityState) => {
    document.visibilityState = visibilityState;
    document.dispatchEvent(new Event("visibilitychange"));
    t.mock.timers.tick(300);
  };
  return { connections, changeVisibility, streamConnecting, streamCovers, streamReadyAt, subscribe };
}

test("a retained quote snapshot reaches the replacement subscription after a hidden-tab reconnect", async (t) => {
  const { connections, changeVisibility, streamCovers, subscribe } = await fixture(t);
  const soxl = estimate("SOXL", "soxl-snapshot", 45);
  const koru = estimate("KORU", "koru-snapshot", 52);
  const initial = [];
  const stopInitial = subscribe("quote", ["SOXL"], (event) => initial.push(event.payload.price));
  t.mock.timers.tick(300);
  connections[0].emit("quote", soxl);
  connections[0].emit("ready", { degraded: [] });
  assert.deepEqual(initial, [45]);

  changeVisibility("hidden");
  assert.equal(connections[0].closed, true);
  stopInitial();
  const replacement = [];
  const stopReplacement = subscribe("quote", ["SOXL", "KORU"], (event) => {
    replacement.push([event.key, event.payload.price]);
  });
  t.after(stopReplacement);
  changeVisibility("visible");
  assert.equal(connections[1].url.searchParams.get("tickers"), "KORU,SOXL");

  // The API sends retained snapshots before ready, retaining each original event ID.
  connections[1].emit("quote", soxl);
  connections[1].emit("quote", koru);
  connections[1].emit("ready", { degraded: [] });
  assert.ok(streamCovers("quote", ["SOXL", "KORU"]));
  assert.deepEqual(replacement, [["SOXL", 45], ["KORU", 52]]);
});

test("a repeated quote ID on one connection is delivered once", async (t) => {
  const { connections, subscribe } = await fixture(t);
  const seen = [];
  t.after(subscribe("quote", ["SOXL"], (event) => seen.push(event.event_id)));
  t.mock.timers.tick(300);
  const snapshot = estimate("SOXL", "soxl-snapshot", 45);
  connections[0].emit("quote", snapshot);
  connections[0].emit("quote", snapshot);
  assert.deepEqual(seen, ["soxl-snapshot"]);
});

test("a repeated alert ID after reconnect is still delivered only once", async (t) => {
  const { connections, changeVisibility, subscribe } = await fixture(t);
  const seen = [];
  t.after(subscribe("alert", [], (event) => seen.push(event.event_id)));
  t.mock.timers.tick(300);
  const alert = { kind: "alert", key: "event", event_id: "alert-event", source: "fixture", observed_at: at, payload: {} };
  connections[0].emit("alert", alert);
  changeVisibility("hidden");
  changeVisibility("visible");
  connections[1].emit("alert", alert);
  assert.deepEqual(seen, ["alert-event"]);
});

test("#1308 a visible tab reopens the stream at once (no gathering pause); connecting until ready, then ready is stamped", async (t) => {
  const { connections, streamConnecting, streamReadyAt, subscribe } = await fixture(t);
  t.after(subscribe("alert", [], () => {}));
  t.mock.timers.tick(300);
  assert.equal(connections.length, 1);
  document.visibilityState = "hidden";
  document.dispatchEvent(new Event("visibilitychange"));
  assert.equal(connections[0].closed, false, "hidden: gathered for 0.3s (a quick return keeps the connection)");
  t.mock.timers.tick(300);
  assert.equal(connections[0].closed, true);
  assert.equal(streamConnecting(), false);
  assert.equal(streamReadyAt(), null);
  document.visibilityState = "visible";
  document.dispatchEvent(new Event("visibilitychange"));
  assert.equal(connections.length, 2, "visible: reopened in the same task, before any timer");
  assert.equal(streamConnecting(), true);
  assert.equal(streamReadyAt(), null);
  connections[1].emit("ready", { degraded: [] });
  assert.equal(streamConnecting(), false);
  assert.equal(typeof streamReadyAt(), "number");
});

test("#1308 hidden and back within 0.3s keeps the same connection", async (t) => {
  const { connections, subscribe } = await fixture(t);
  t.after(subscribe("alert", [], () => {}));
  t.mock.timers.tick(300);
  document.visibilityState = "hidden";
  document.dispatchEvent(new Event("visibilitychange"));
  t.mock.timers.tick(100);
  document.visibilityState = "visible";
  document.dispatchEvent(new Event("visibilitychange"));
  t.mock.timers.tick(1000);
  assert.equal(connections.length, 1);
  assert.equal(connections[0].closed, false);
});
