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
const sessionFixtures = {
  "kr-after": { ticker: "005930.KS", boundary: "2026-11-30T20:00:00+09:00" },
  "us-regular": { ticker: "SOXL", boundary: "2026-12-01T00:00:00+09:00" },
  "us-overnight": { ticker: "SOXL", boundary: "2026-12-01T00:00:00-05:00" },
};

function estimate(ticker, price, at) {
  const close = ticker === "SOXL" ? 40 : 68_000;
  const source = ticker === "SOXL"
    ? { kind: "leveraged", contract: "TESTUSDT", basis: "테스트", multiple: 3 }
    : { kind: "binance_perp_mark", contract: "TESTKRUSDT", basis: null, multiple: 1 };
  return {
    ticker, state: "estimate", price, change_pct: (price / close - 1) * 100, close, close_date: DAY,
    source,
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

function usLive(ticker, price, at, session, quoteSource, closeDate) {
  // The estimate contract may be present even when a broker supplied the price.
  return {
    ...estimate(ticker, price, at), state: "live", session, quote_source: quoteSource, close_date: closeDate,
    source: { kind: "binance_perp_mark", contract: "TESTUSDT", basis: null, multiple: 1 },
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
  const sessionFixture = sessionFixtures[scenario];
  const fx = scenario === "fx-order";
  const favorite = scenario === "favorites";
  const ticker = sessionFixture?.ticker ?? (fx ? "KRW=X" : scenario === "nxt" ? "005930.KS" : "SOXL");
  const boundary = sessionFixture ? Date.parse(sessionFixture.boundary) : null;
  const at = boundary === null ? timestamp(scenario === "nxt" ? "18" : "21") : boundary - 60_000;
  const mobile = width === 390;
  const initial = estimate(ticker, 42, at - 60_000);
  const rest = {
    nxt: () => nxt(ticker, at - 60_000),
    "fx-order": () => ({ ...usLive(ticker, 1450, at, "regular", "yahoo", DAY), close: 1440, source: null }),
    "kr-after": () => ({ ...nxt(ticker, at - 60_000), source: initial.source }),
    "us-regular": () => usLive(ticker, 41, at, "regular", "kis", "2026-11-27"),
    "us-overnight": () => usLive(ticker, 43, at, "overnight", "toss", DAY),
  }[scenario]?.() ?? initial;
  state = {
    ticker, rest,
    restKeys: [], sockets: new Map(), disconnected: false,
  };
  const context = await browser.newContext({
    viewport: { width, height: 900 }, isMobile: mobile, hasTouch: mobile, serviceWorkers: "block",
  });
  try {
    await context.route((url) => url.origin !== server.origin, (route) => route.abort("blockedbyclient"));
    const page = await context.newPage();
    await page.bringToFront();
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.addInitScript(() => localStorage.setItem("desk.board.weekend.open", "false"));
    await page.clock.install({ time: at - 60_000 });
    await page.clock.pauseAt(at);
    const cdp = await context.newCDPSession(page);
    const events = new Set();
    cdp.on("Network.eventSourceMessageReceived", ({ eventName, eventId }) => {
      if (eventName === "quote" || eventName === "heartbeat") events.add(eventId);
    });
    await cdp.send("Network.enable");
    await page.goto(`${server.origin}/#/${favorite ? "" : "live"}`);
    if (favorite) {
      const section = page.locator('[data-section="favorites"]');
      await section.scrollIntoViewIfNeeded();
      const toggle = section.locator(".dash-toggle");
      if (await toggle.getAttribute("aria-expanded") === "false") await toggle.click();
    }
    const tile = page.locator(favorite ? ".fav-tile" : ".qb-tile").filter({ has: page.getByText(ticker, { exact: true }) });
    const price = tile.locator(".qb-price");
    const displays = async (value) => {
      if (!await price.count()) return false;
      const number = (await price.textContent())?.trim().split(/\s/)[0].replaceAll(",", "");
      return Number(number) === value;
    };
    const shows = (value) => eventually(() => displays(value), `${width}px ${scenario}: ${ticker} displays ${value}`);
    await eventually(async () => {
      // Let the app schedule its initial poll and debounced subscription on the paused clock.
      await page.clock.runFor(100);
      return [...state.sockets.values()].some((keys) => keys.includes(ticker)) && await displays(state.rest.price);
    }, `${width}px ${scenario}: initial REST price and quote stream subscription`);
    assert.ok(state.restKeys.some((keys) => keys.includes(ticker)));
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
    const publish = (price, sampleAt = now) => emit("quote", {
      kind: "quote", key: ticker, source: "binance-estimate", source_at: iso(sampleAt), observed_at: iso(now),
      payload: { ...estimate(ticker, price, sampleAt), close_at: `${DAY}T06:30:00Z` },
    });

    if (fx) {
      const publishFx = (price, quotedAt) => emit("quote", {
        kind: "quote", key: ticker, source: "yahoo", source_at: iso(quotedAt), observed_at: iso(now),
        payload: { ticker, price, source: "yahoo", fetched_at: iso(quotedAt) },
      });
      await advance(2_000);
      const firstAt = now;
      await publishFx(1452, firstAt);
      await shows(1452);
      await advance(2_000);
      await publishFx(1452, now);
      await publishFx(1449, firstAt + 1_000);
      await advance(250);
      assert.ok(await displays(1452), "A late USD/KRW quote must not replace the latest value");
    } else if (boundary !== null) {
      const publishLive = (price, source, quotedAt = now) => emit("quote", {
        kind: "quote", key: ticker, source, source_at: iso(quotedAt), observed_at: iso(now),
        payload: { ticker, price, currency: source === "nxt" ? "KRW" : "USD", source, fetched_at: iso(quotedAt) },
      });
      const badge = tile.locator(".qb-badge");
      const sub = tile.locator(".qb-sub");
      const showsSession = async (price, label, detail) => {
        await shows(price);
        assert.equal(await badge.innerText(), label);
        assert.match(await sub.innerText(), detail);
      };
      const crossBoundary = async (nextRest) => {
        assert.ok(now < boundary, `${scenario} must start before the boundary`);
        await advance(boundary - now);
        assert.ok(await page.evaluate(() => Date.now()) >= boundary);
        if (!nextRest) return;
        state.rest = nextRest;
        // A poll begun before the boundary may still be settling. Yield to real HTTP
        // responses between virtual clock steps so the app can schedule the next poll.
        await eventually(async () => {
          if (await displays(nextRest.price)) return true;
          assert.ok(now < boundary + 25_000, `${scenario}: REST price did not land within 25 virtual seconds`);
          await advance(1_000);
          return false;
        }, `${width}px ${scenario}: REST price after boundary`);
      };
      const restBefore = state.restKeys.length;

      if (scenario === "kr-after") {
        await publish(77_777);
        await advance(250);
        await showsSession(70_000, "NXT · 애프터", /^NXT$/);
        await crossBoundary(estimate(ticker, 69_000, boundary));
        await showsSession(69_000, "추정(바이낸스)", /^기준 .+\(11-30\) · 바이낸스 TESTKRUSDT/);
        assert.ok(state.restKeys.length > restBefore, "After-hours close should be read over REST");
        await publishLive(70_000, "nxt", boundary - 1_000);
        await advance(250);
        await showsSession(69_000, "추정(바이낸스)", /바이낸스 TESTKRUSDT/);
      } else if (scenario === "us-regular") {
        await showsSession(41, "실시간 · 정규", /^기준 .+\(11-27\) · 한투$/);
        // If a conflicting estimate prompts reconciliation, REST still serves the regular price.
        await publishLive(46, "toss");
        await showsSession(46, "실시간 · 정규", /^기준 .+\(11-27\) · 토스$/);
        state.rest = usLive(ticker, 46, now, "regular", "toss", "2026-11-27");
        await publish(99);
        await advance(250);
        await showsSession(46, "실시간 · 정규", /^기준 .+\(11-27\) · 토스$/);
        await crossBoundary();
        await advance(1_000);
        await showsSession(46, "실시간 · 정규", /^기준 .+\(11-27\) · 토스$/);
      } else {
        const detail = /^기준 .+\(11-30\) · 토스$/;
        await showsSession(43, "실시간 · 주간거래", detail);
        await publishLive(98, "kis");
        await publish(99);
        await advance(250);
        await showsSession(43, "실시간 · 주간거래", detail);
        await crossBoundary(usLive(ticker, 47, boundary, "overnight", "toss", DAY));
        await showsSession(47, "실시간 · 주간거래", detail);
        assert.ok(state.restKeys.length > restBefore, "The daytime session should continue polling REST");
      }
    } else if (scenario === "nxt") {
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
      if (!favorite) {
        await eventually(async () => (await badge.textContent())?.includes("실시간"), "estimate tile is stream-covered");
      }
      assert.match(await tile.getAttribute("class"), /qb-est/);
      const restBefore = state.restKeys.length;
      await advance(10_000);
      await publish(45);
      await shows(45);
      assert.equal(state.restKeys.length, restBefore, "Fresh estimate stream should suppress REST");
      const [connection] = state.sockets.keys();
      if (scenario === "disconnect" || favorite) {
        const recentAt = now;
        await advance(500);
        await publish(43, recentAt - 2_000);
        assert.ok(await displays(45), "A late estimate must not replace the latest value");
        state.rest = estimate(ticker, 40, recentAt - 3_000);
        const disconnectedRest = page.waitForResponse((r) => {
          const url = new URL(r.url());
          return url.pathname === ESTIMATES && url.searchParams.get("tickers") === ticker;
        });
        state.disconnected = true;
        for (const res of state.sockets.keys()) res.end();
        await advance(10_500);
        await eventually(() => state.sockets.size === 0, "The original quote connection was closed");
        await disconnectedRest;
        assert.ok(await displays(45), "An older REST response must not replace the estimate after disconnect");
        state.rest = estimate(ticker, 51, now + 1);
        await advance(11_000);
      } else {
        state.rest = estimate(ticker, 51, now + 1);
        const recentAt = now;
        await advance(15_000);
        await publish(43, recentAt - 2_000);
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
    if (!favorite) assert.ok(state.restKeys.every((keys) => keys.length === 1 && keys[0] === ticker));
    assert.equal(await page.evaluate(() => innerWidth), width);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), "Page overflow");
    assert.deepEqual(errors, []);
    console.log(`${width}px · ${scenario} passed`);
  } finally {
    try {
      await context.close();
    } finally {
      for (const res of state.sockets.keys()) res.end();
    }
  }
}

try {
  for (const width of [390, 1440]) {
    const browser = await chromium.launch({ channel: "chrome" });
    try {
      for (const scenario of ["disconnect", "missing", "favorites", "fx-order", "nxt", ...Object.keys(sessionFixtures)]) {
        await verify(browser, width, scenario);
      }
    } finally {
      await browser.close();
    }
  }
} finally {
  await server.close();
}
