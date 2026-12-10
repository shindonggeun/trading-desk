// node tests/sse-pause-playwright.mjs <product-build-origin> <playwright/index.mjs>
// #1308 숨은 탭은 내 투자 · 실시간 차트 · 시장 스트림 SSE 를 닫고, 다시 보이면 한 번씩만 다시 열며 같은 피드를 두 번 읽지 않는다.
// The product build (vite preview; tests/run-browser-tests.mjs): the dev server's StrictMode runs effects twice, so the
// request counts below would not hold there. EventSource is a stand-in the page records (opened · closed) and that answers
// open (and the market stream's ready) by itself; every other /api answer is a fixture, and anything else is a 404.
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [base, playwrightPath] = process.argv.slice(2);
assert.ok(base && playwrightPath, "supply a Vite origin and Playwright index.mjs");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));
const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL });

const today = new Date(Date.now() + 9 * 3600_000).toISOString().slice(0, 10);
const bars = Array.from({ length: 30 }, (_, i) => {
  const at = new Date(Date.now() - (30 - i) * 60_000).toISOString();
  return { at, open: 100 + i, high: 101 + i, low: 99 + i, close: 100.5 + i, volume: 1000 };
});

function stubs() {
  // the page's EventSource: records each connection, opens it (and sends the market stream's ready) after a moment
  window.__vis = "visible";
  Object.defineProperty(document, "visibilityState", { get: () => window.__vis, configurable: true });
  Object.defineProperty(document, "hidden", { get: () => window.__vis === "hidden", configurable: true });
  window.__setVisibility = (v) => {
    window.__vis = v;
    document.dispatchEvent(new Event("visibilitychange"));
  };
  window.__streams = [];
  class StubSource extends EventTarget {
    static CONNECTING = 0;
    static OPEN = 1;
    static CLOSED = 2;
    constructor(url) {
      super();
      this.url = String(url);
      this.readyState = 0;
      this.onopen = this.onmessage = this.onerror = null;
      const row = { path: new URL(this.url, location.href).pathname, closed: false };
      window.__streams.push(row);
      this.close = () => {
        row.closed = true;
        this.readyState = 2;
      };
      setTimeout(() => {
        if (row.closed) return;
        this.readyState = 1;
        this.onopen?.(new Event("open"));
        if (row.path === "/api/stream/market") {
          this.dispatchEvent(new MessageEvent("ready", { data: JSON.stringify({ v: 1, channels: [], bus: "local", degraded: [] }) }));
        }
      }, 30);
    }
  }
  window.EventSource = StubSource;
}

async function open(route) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.addInitScript(stubs);
  await page.addInitScript(() => { try { localStorage.setItem("desk.board.view", "live"); } catch { /* 기본값 */ } });
  const reads = [];
  await page.route("**/api/**", async (r) => {
    const { pathname } = new URL(r.request().url());
    reads.push(pathname);
    if (pathname === "/api/auth/me") return r.fulfill({ json: { username: "fixture", otp_enabled: false } });
    if (pathname === "/api/runs") return r.fulfill({ json: { items: [] } });
    if (pathname === "/api/alerts/today") return r.fulfill({ json: { date: today, items: [] } });
    if (pathname === "/api/candles") return r.fulfill({ json: { ticker: "TSLA", interval: "1m", source: "fixture", fetched_at: new Date().toISOString(), bars } });
    return r.fulfill({ status: 404, json: { detail: "fixture: not here" } });
  });
  await page.goto(`${base}/${route}`);
  return { page, reads };
}

const count = (reads, path) => reads.filter((p) => p === path).length;
const live = (page, path) => page.evaluate((p) => window.__streams.filter((s) => s.path === p && !s.closed).length, path);
const made = (page, path) => page.evaluate((p) => window.__streams.filter((s) => s.path === p).length, path);
const setVisibility = (page, v) => page.evaluate((v) => window.__setVisibility(v), v);

try {
  // 대시보드(1440): 내 투자 · 시장 스트림
  {
    const { page, reads } = await open("#/");
    await page.waitForFunction(() => window.__streams.some((s) => s.path === "/api/portfolio/stream"), null, { timeout: 15_000 });
    await page.waitForFunction(() => window.__streams.some((s) => s.path === "/api/stream/market"), null, { timeout: 15_000 });
    await page.waitForTimeout(1_500);
    // #866 첫 진입은 REST(먼저) + live 뒤 맞춤(알림은 스냅숏이 없다) 두 번 — 그대로 둔다
    assert.equal(count(reads, "/api/alerts/today"), 2, "first entry: the first read and the catch-up after ready");
    assert.equal(await live(page, "/api/portfolio/stream"), 1);
    assert.equal(await live(page, "/api/stream/market"), 1);

    await setVisibility(page, "hidden");
    await page.waitForTimeout(800);   // the market stream gathers the hide for 0.3s
    assert.equal(await live(page, "/api/portfolio/stream"), 0, "hidden: the portfolio stream is closed");
    assert.equal(await live(page, "/api/stream/market"), 0, "hidden: the market stream is closed");
    const portfolioMade = await made(page, "/api/portfolio/stream");
    const alertsBefore = count(reads, "/api/alerts/today");

    await setVisibility(page, "visible");
    await page.waitForTimeout(1_500);
    assert.equal(await live(page, "/api/portfolio/stream"), 1, "visible: the portfolio stream is open again");
    assert.equal(await made(page, "/api/portfolio/stream"), portfolioMade + 1, "visible: one new portfolio stream");
    assert.equal(await live(page, "/api/stream/market"), 1, "visible: the market stream is open again");
    assert.equal(count(reads, "/api/alerts/today"), alertsBefore + 1, "tab return reads today's alerts once (after the stream's ready)");
    await page.close();
  }
  // 실시간 차트(#/live): 숨기면 닫고, 보이면 다시 연다
  {
    const { page, reads } = await open("#/live?t=TSLA");
    await page.waitForFunction(() => window.__streams.some((s) => s.path === "/api/live/stream"), null, { timeout: 15_000 });
    await page.waitForTimeout(500);
    const candles = count(reads, "/api/candles");
    assert.equal(await live(page, "/api/live/stream"), 1);
    await setVisibility(page, "hidden");
    await page.waitForTimeout(500);
    assert.equal(await live(page, "/api/live/stream"), 0, "hidden: the live chart stream is closed");
    await setVisibility(page, "visible");
    await page.waitForTimeout(1_000);
    assert.equal(await live(page, "/api/live/stream"), 1, "visible: the live chart stream is open again");
    // 2분 안에 돌아오면 흐름 한 프레임(최근 1분봉 3개)이 빈 구간을 덮는다 — 봉을 다시 읽지 않는다(오래 숨었을 때의 refill 은 LiveChart)
    assert.equal(count(reads, "/api/candles"), candles, "a short hide reads no candles again");
    await page.close();
  }
  console.log("sse-pause: ok");
} finally {
  await browser.close();
}
