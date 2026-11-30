// Run by backend/tests/estimate_board_wire.py with two real loopback API roles.
import assert from "node:assert/strict";
import { readFile, rename, writeFile } from "node:fs/promises";
import { request } from "node:http";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import { fixtureJson, startFixturePreview } from "./fixture-preview.mjs";

const [playwrightPath, apiOrigin, markFile, port] = process.argv.slice(2);
const upstreamOrigin = new URL(apiOrigin);
assert.ok(upstreamOrigin.protocol === "http:" && upstreamOrigin.hostname === "127.0.0.1");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));
const ESTIMATES = "/api/estimates";
const STREAM = "/api/stream/market";
const FORWARD = new Set(["/api/auth/login", "/api/auth/me", "/api/status", ESTIMATES, STREAM]);
const TICKERS = ["NVDA", "005930.KS"];
const CONTRACTS = { NVDA: "NVDAUSDT", "005930.KS": "SAMSUNGUSDT" };
const streams = new Map();
let blockStreams = false;
let restReads = 0;

const preview = await startFixturePreview(Number(port), (req, res, url) => {
  if (url.pathname === "/api/favorites") return fixtureJson(res, TICKERS.map(ticker => ({ ticker, name: ticker })));
  if (!FORWARD.has(url.pathname)) return;
  const isStream = url.pathname === STREAM;
  if (isStream && blockStreams) return fixtureJson(res, { detail: "fixture stream disconnected" }, 503);
  if (url.pathname === ESTIMATES) restReads += 1;
  const headers = { ...req.headers };
  delete headers.host;
  const upstream = request(new URL(url.pathname + url.search, upstreamOrigin), { method: req.method, headers },
    incoming => {
      res.writeHead(incoming.statusCode, incoming.headers);
      res.flushHeaders();
      incoming.on("error", () => res.destroy());
      incoming.pipe(res);
    });
  if (isStream) streams.set(res, url);
  res.once("close", () => {
    streams.delete(res);
    upstream.destroy();
  });
  upstream.on("error", () => {
    if (res.headersSent || res.destroyed) res.destroy();
    else fixtureJson(res, { detail: "fixture upstream unavailable" }, 502);
  });
  req.pipe(upstream);
  return true;
});

async function eventually(probe, label, timeout = 8000) {
  const end = Date.now() + timeout;
  while (Date.now() < end) {
    if (await probe()) return;
    await delay(30);
  }
  throw new Error(`Timed out: ${label}`);
}

const initial = JSON.parse(await readFile(markFile, "utf8"));
const base = Date.parse(initial.at);
const iso = (stamp) => new Date(stamp).toISOString();
async function setStage(stage, seconds, marks) {
  const at = iso(base + seconds * 1000);
  await writeFile(markFile + ".next", JSON.stringify({ stage, at, marks }), "utf8");
  await rename(markFile + ".next", markFile);
  return Date.parse(at);
}

let browser;
try {
  browser = await chromium.launch({ channel: "chrome", args: ["--disable-background-networking"] });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, serviceWorkers: "block" });
  await context.route(url => url.origin !== preview.origin, route => route.abort());
  const login = await context.request.post(preview.origin + "/api/auth/login", {
    data: { username: "wire-fixture@example.test", password: "wire-fixture-only" },
  });
  assert.equal(login.status(), 204);
  const status = async () => {
    const response = await context.request.get(preview.origin + "/api/status");
    assert.ok(response.ok(), `API status returned ${response.status()}`);
    return (await response.json()).market_stream;
  };
  await eventually(async () => {
    const bus = await status();
    return bus.mode === "redis" && bus.subscribed && bus.streams === 0;
  }, "API subscribed to Redis");

  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.addInitScript(() => localStorage.setItem("desk.board.weekend.open", "false"));
  await page.clock.install({ time: base - 1000 });
  await page.clock.pauseAt(base);
  const cdp = await context.newCDPSession(page);
  const quotes = new Map();
  let quoteReady = false;
  cdp.on("Network.eventSourceMessageReceived", (message) => {
    if (message.eventName === "ready") {
      const info = JSON.parse(message.data);
      quoteReady ||= info.bus === "redis" && info.channels.includes("quote");
    }
    if (message.eventName !== "quote") return;
    const event = JSON.parse(message.data);
    if (event.source === "binance-estimate" && TICKERS.includes(event.key)) quotes.set(event.key, event);
  });
  await cdp.send("Network.enable");
  await page.goto(preview.origin + "/#/live");
  const tiles = Object.fromEntries(TICKERS.map(ticker =>
    [ticker, page.locator(".qb-tile").filter({ has: page.getByText(ticker, { exact: true }) })]));
  const displays = async (expected) => {
    for (const ticker of TICKERS) {
      const contents = tiles[ticker].locator(".qb-price");
      if (await contents.count() !== 1) return false;
      const number = (await contents.textContent()).trim().split(/\s/)[0].replaceAll(",", "");
      if (Number(number) !== expected[ticker]) return false;
    }
    return true;
  };
  await eventually(async () => {
    await page.clock.runFor(100);
    return quoteReady && [...streams.values()].some(url => {
      const names = (url.searchParams.get("tickers") ?? "").split(",");
      return TICKERS.every(ticker => names.includes(ticker));
    }) && await displays({ NVDA: 204.2, "005930.KS": 218000 });
  }, "initial REST prices and quote subscription");

  const before = restReads;
  const publishedAt = await setStage("sse", 12, { NVDAUSDT: "209.10", SAMSUNGUSDT: "167.28" });
  await page.clock.setSystemTime(publishedAt);
  const ssePrices = { NVDA: 208.28, "005930.KS": 222360 };
  const closes = { NVDA: 204.2, "005930.KS": 218000 };
  await eventually(async () => quotes.size === 2 && await displays(ssePrices), "real Redis SSE updates both tiles", 12000);
  assert.equal(restReads, before, "SSE changed the tiles before any further REST call");
  for (const ticker of TICKERS) {
    const event = quotes.get(ticker);
    assert.equal(event.v, 1);
    assert.equal(event.kind, "quote");
    assert.equal(event.payload.ticker, ticker);
    assert.equal(event.payload.state, "estimate");
    assert.equal(event.payload.quote_source, "binance-estimate");
    assert.equal(event.payload.source.contract, CONTRACTS[ticker]);
    assert.equal(event.payload.price, ssePrices[ticker]);
    assert.equal(event.payload.close, closes[ticker]);
    assert.equal(event.payload.change_pct, 2);
    assert.equal(Date.parse(event.payload.fetched_at), publishedAt);
    assert.equal(Date.parse(event.source_at), publishedAt - 2000);
    assert.ok(Math.abs(Date.now() - Date.parse(event.observed_at)) < 30_000, "collector observation uses the real clock");
    assert.equal(await tiles[ticker].locator(".qb-badge").innerText(), "추정(바이낸스)");
    assert.ok((await tiles[ticker].locator(".qb-sub").innerText()).includes(CONTRACTS[ticker]));
  }

  const fallbackAt = await setStage("rest", 25, { NVDAUSDT: "213.20", SAMSUNGUSDT: "170.56" });
  await page.clock.setSystemTime(fallbackAt);
  await delay(2300); // fixture's Redis estimate TTL is 2s
  blockStreams = true;
  for (const res of streams.keys()) res.destroy();
  await eventually(async () => {
    await page.clock.runFor(1000);
    return restReads > before && await displays({ NVDA: 212.37, "005930.KS": 226720 });
  }, "actual API REST replaces the disconnected stream", 12000);
  await context.close();
  // Authenticate a fresh client to check that the backend unsubscribed as well as the proxy.
  const check = await browser.newContext();
  const relogin = await check.request.post(preview.origin + "/api/auth/login", {
    data: { username: "wire-fixture@example.test", password: "wire-fixture-only" },
  });
  assert.equal(relogin.status(), 204);
  await eventually(async () => {
    const response = await check.request.get(preview.origin + "/api/status");
    return streams.size === 0 && (await response.json()).market_stream.streams === 0;
  }, "backend and proxy released the browser subscriptions");
  await check.close();
  assert.deepEqual(errors, []);
  console.log("split API → board: NVDA USD 208.28, Samsung KRW 222360, REST fallback and subscription cleanup");
} finally {
  for (const res of streams.keys()) res.destroy();
  if (browser) await browser.close();
  await preview.close();
}
