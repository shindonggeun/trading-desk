// node tests/estimate-stream-playwright.mjs <playwright/index.mjs> [loopback-port]
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import { fixtureJson, startFixturePreview } from "./fixture-preview.mjs";

const [playwrightPath, portArg] = process.argv.slice(2);
assert.ok(playwrightPath, "Supply the local Playwright index.mjs path");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));
const ESTIMATES = "/api/estimates";
const STREAM = "/api/stream/market";
const DAY = "2026-11-30";
const iso = (time) => new Date(time).toISOString();
const timestamp = (hour) => Date.parse(`${DAY}T${hour}:00:00+09:00`);

function estimate(ticker, price, at) {
  const close = ticker === "SOXL" ? 40 : 68_000;
  return {
    ticker, state: "estimate", price, change_pct: (price / close - 1) * 100, close, close_date: DAY,
    source: { kind: "leveraged", contract: "TESTUSDT", basis: "테스트", multiple: 3 },
    quote_source: "binance-estimate", session: "closed", fetched_at: iso(at),
  };
}

function nxt(ticker, at) {
  const close = 68_000;
  const priorClose = 65_000;
  const part = (price, base, baseDate = DAY) => ({ pct: (price / base - 1) * 100, base, base_date: baseDate });
  return {
    ticker, state: "live", price: 70_000, change_pct: part(70_000, close).pct, close, close_date: DAY,
    source: null, quote_source: "nxt", session: "post", fetched_at: iso(at),
    change_split: {
      regular: part(close, priorClose, "2026-11-27"),
      extended: { ...part(70_000, close), session: "post", source: "nxt", at: iso(at) },
      total: part(70_000, priorClose, "2026-11-27"),
    },
  };
}

function frame(res, event, data, id) {
  res.write(`${id === undefined ? "" : `id: ${id}\n`}event: ${event}\ndata: ${JSON.stringify({ v: 1, ...data })}\n\n`);
}

let state;
const server = await startFixturePreview(Number(portArg ?? 15463), (req, res, url) => {
  if (!state || req.method !== "GET") return;
  if (url.pathname === "/api/favorites") return fixtureJson(res, [{ ticker: state.ticker, name: state.ticker }]);
  if (url.pathname === ESTIMATES) {
    const keys = (url.searchParams.get("tickers") ?? "").split(",");
    state.restKeys.push(keys);
    return fixtureJson(res, { items: keys.includes(state.ticker) ? [state.rest] : [] });
  }
  if (url.pathname !== STREAM) return;
  if (state.disconnected) return fixtureJson(res, { detail: "synthetic stream offline" }, 503);
  const sockets = state.sockets;
  const channels = (url.searchParams.get("channels") ?? "").split(",");
  res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache, no-transform", Connection: "keep-alive" });
  res.flushHeaders();
  if (channels.includes("quote")) {
    sockets.set(res, (url.searchParams.get("tickers") ?? "").split(","));
    res.once("close", () => sockets.delete(res));
  }
  frame(res, "ready", { degraded: [] });
  return true;
});

async function eventually(probe, label) {
  const limit = Date.now() + 8_000;
  while (Date.now() < limit) {
    if (await probe()) return;
    await delay(25);
  }
  throw new Error(`Timed out: ${label}`);
}

async function verify(browser, width, scenario) {
  const ticker = scenario === "nxt" ? "005930.KS" : "SOXL";
  const at = timestamp(scenario === "nxt" ? "18" : "21");
  const mobile = width === 390;
  state = {
    ticker, rest: scenario === "nxt" ? nxt(ticker, at - 60_000) : estimate(ticker, 42, at - 60_000),
    restKeys: [], sockets: new Map(), disconnected: false,
  };
  const context = await browser.newContext({
    viewport: { width, height: 900 }, isMobile: mobile, hasTouch: mobile, serviceWorkers: "block",
  });
  try {
    await context.route((url) => url.origin !== server.origin, (route) => route.abort("blockedbyclient"));
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.addInitScript(() => localStorage.setItem("desk.board.weekend.open", "false"));
    await page.clock.install({ time: at });
    const cdp = await context.newCDPSession(page);
    const events = new Set();
    cdp.on("Network.eventSourceMessageReceived", ({ eventName, eventId }) => {
      if (eventName === "quote" || eventName === "heartbeat") events.add(eventId);
    });
    await cdp.send("Network.enable");
    await page.goto(`${server.origin}/#/live`);
    const tile = page.locator(".qb-tile").filter({ has: page.getByText(ticker, { exact: true }) });
    const price = tile.locator(".qb-price");
    await price.waitFor();
    const shows = (value) => eventually(async () => {
      const number = (await price.textContent())?.trim().split(/\s/)[0].replaceAll(",", "");
      return Number(number) === value;
    }, `${width}px ${scenario}: ${ticker} displays ${value}`);
    await shows(state.rest.price);
    await eventually(() => [...state.sockets.values()].some((keys) => keys.includes(ticker)), "quote stream subscription");
    assert.ok(state.restKeys.some((keys) => keys.includes(ticker)));
    await page.clock.pauseAt((await page.evaluate(() => Date.now())) + 1_000);
    let now = await page.evaluate(() => Date.now());
    let seq = 0;
    const advance = async (ms) => { now += ms; await page.clock.runFor(ms); };
    const emit = async (event, data) => {
      const id = `fixture-${++seq}`;
      const streams = [...state.sockets].filter(([, keys]) => keys.includes(ticker));
      assert.ok(streams.length, "No matching real EventSource connection");
      for (const [res] of streams) frame(res, event, { ...data, event_id: id }, id);
      await eventually(() => events.has(id), `Chrome received SSE ${event}/${id}`);
    };
    const publish = (price) => emit("quote", {
      kind: "quote", key: ticker, source: "binance-estimate", source_at: iso(now), observed_at: iso(now),
      payload: { ...estimate(ticker, price, now), close_at: `${DAY}T06:30:00Z` },
    });

    if (scenario === "nxt") {
      const before = await tile.innerText();
      assert.match(before, /NXT/);
      assert.match(await tile.locator(".qb-split").innerText(), /정규[\s\S]*NXT/);
      await publish(77_777);
      await advance(250);
      await shows(70_000);
      assert.equal(await tile.innerText(), before);
      assert.doesNotMatch(await tile.getAttribute("class"), /qb-est/);
    } else {
      await publish(44);
      await shows(44);
      const badge = page.getByRole("region", { name: "시세판" }).locator(".live-badge");
      await eventually(async () => (await badge.textContent())?.includes("실시간"), "estimate tile is stream-covered");
      assert.match(await tile.getAttribute("class"), /qb-est/);
      const restBefore = state.restKeys.length;
      await advance(10_000);
      await publish(45);
      await shows(45);
      assert.equal(state.restKeys.length, restBefore, "Fresh estimate stream should suppress REST");
      state.rest = estimate(ticker, 51, now + 1);
      const [connection] = state.sockets.keys();
      if (scenario === "disconnect") {
        state.disconnected = true;
        for (const res of state.sockets.keys()) res.end();
        await advance(10_500);
        await eventually(() => state.sockets.size === 0, "The original quote connection was closed");
      } else {
        await advance(15_000);
        await emit("heartbeat", { degraded: [] });
        await advance(14_000);
        await emit("heartbeat", { degraded: [] });
        assert.equal(state.restKeys.length, restBefore, "Estimate under 30 seconds old should still cover the tile");
        await advance(11_000);
      }
      await shows(51);
      if (scenario === "missing") {
        assert.ok(state.sockets.has(connection), "A missing estimate must recover over REST on the same live stream");
      }
      assert.ok(state.restKeys.length > restBefore, "REST should resume for the same ticker");
    }
    assert.ok(state.restKeys.every((keys) => keys.length === 1 && keys[0] === ticker));
    assert.equal(await page.evaluate(() => innerWidth), width);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), "Page overflow");
    assert.deepEqual(errors, []);
    console.log(`${width}px · ${scenario} passed`);
  } finally {
    await context.close();
  }
}

let browser;
try {
  browser = await chromium.launch({ channel: "chrome" });
  for (const width of [390, 1440]) {
    for (const scenario of ["disconnect", "missing", "nxt"]) await verify(browser, width, scenario);
  }
} finally {
  try {
    await browser?.close();
  } finally {
    await server.close();
  }
}
