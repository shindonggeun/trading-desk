// #1342 차트 첫 그리기 순서 — 제품 빌드: node tests/chart-first-draw-playwright.mjs <origin> <playwright/index.mjs>
// 휴대폰(390)에서 읽기 답이 봉보다 조금 늦게 와도 차트 읽기 한 줄(.chart-read-trend, LCP 요소)이 차트 캔버스보다 먼저(늦어도 같은 때) 생긴다 —
// 페이지 첫 차트 생성은 읽기 답이 화면에 나간 다음 프레임으로 미룬다. 읽기 답이 오지 않으면 차트는 기다리지 않고(300ms 상한) 먼저 그리고,
// 읽기가 실패해도 차트는 그린다. 차트 생성 · 첫 캔버스 그리기가 읽기 글의 그리기를 막던 것(재방문 LCP).
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [base, driver] = process.argv.slice(2);
assert.ok(base && driver, "supply a Vite origin and Playwright index.mjs");
const { chromium } = await import(pathToFileURL(resolve(driver)));
const origin = new URL(base).origin;
const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL });
const at = "2026-12-02T01:00:00Z";
const bars = Array.from({ length: 120 }, (_, i) => {
  const close = 100 + i * 0.5;
  return { at: new Date(Date.UTC(2026, 7, 1 + i)).toISOString(), open: close - 1, high: close + 2, low: close - 2, close, volume: 1_000 };
});
const read = (ticker) => ({ ticker, generated_at: at, conflicts: [], summary: "일봉 상승", note: "",
  trend_follow: { ticker, timeframe: "1d", status: "in_progress", reason: null,
    instrument: { kind: "stock", unit: "USD", symbol: ticker, provider: "fixture", rollover: null, note: null },
    observed_at: at, as_of: "2026-12-01", last_bar: { at, open: 158, high: 161, low: 157, close: 159.5 },
    trend: { state: "up", basis: "고점과 저점이 함께 높아지는 중" }, stage: { state: "awaiting_confirmation", signal: null, confirmed_at: null, basis: "저항 위 마감 확인 전" },
    key_prices: { hold: { price: 150, label: "지지", distance_pct: -6 }, break: { price: 165, label: "저항", distance_pct: 3.4 } },
    conditions: [{ id: "c1", kind: "confirm", text: "165 위 일봉 마감", price: 165, met: false }], evidence: [], note: "관찰이지 매매 신호가 아닙니다." },
  timeframes: [{ timeframe: "1d", price: 159.5, as_of: "2026-12-01", trend: { state: "up", text: "상승 추세" },
    levels: { above: [{ price: 165, name: "저항", distance_pct: 3.4 }], below: [{ price: 150, name: "지지", distance_pct: -6 }] } }] });

/** readMode: "held"(시험이 풀 때까지 잡아 둔다) | "fail"(503). 돌려준 release() 가 잡아 둔 읽기 답을 보낸다 */
async function visit(readMode) {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 }, serviceWorkers: "block" });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.clock.setFixedTime(new Date(at));
  await page.addInitScript(() => {
    window.__first = {};
    new MutationObserver(() => {
      for (const [k, sel] of [["trend", ".chart-read-trend"], ["canvas", ".price-chart canvas"]]) {
        if (window.__first[k] == null && document.querySelector(sel)) window.__first[k] = performance.now();
      }
    }).observe(document, { childList: true, subtree: true });
  });
  let release;
  const gate = new Promise((done) => { release = done; });
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== origin) return route.abort("blockedbyclient");
    if (!url.pathname.startsWith("/api/")) return route.continue();
    const p = url.pathname;
    const ticker = url.searchParams.get("ticker") ?? "NVDA";
    if (p === "/api/auth/me") return route.fulfill({ json: { username: "fixture", otp_enabled: false } });
    if (p === "/api/runs") return route.fulfill({ json: { items: [], total: 0 } });
    if (p === "/api/candles") return route.fulfill({ json: { ticker, interval: url.searchParams.get("interval"), source: "fixture", fetched_at: at, bars } });
    if (p === "/api/chart-read") {
      if (readMode === "fail") return route.fulfill({ status: 503, json: { detail: "fixture down" } });
      await gate;
      return route.fulfill({ json: read(ticker) });
    }
    return route.fulfill({ status: 503, json: { detail: "fixture unavailable" } });
  });
  await page.goto(`${base}/#/chart/NVDA`);
  return { page, errors, release };
}

/** 봉이 화면에 커밋됐다(차트 상자의 "불러오는 중…" 이 사라짐) */
async function barsCommitted(page) {
  await page.locator(".price-chart-box").first().waitFor({ timeout: 20_000 });
  await page.waitForFunction(() => {
    const box = document.querySelector(".price-chart-box");
    return box && !box.textContent.includes("불러오는 중");
  }, null, { timeout: 20_000 });
}

try {
  // 봉이 먼저 커밋되고 읽기 답이 바로 뒤에 와도(기다림 상한 300ms 안) 읽기 한 줄이 캔버스보다 먼저(같은 때 포함) 생긴다 —
  // 예전에는 봉이 커밋되자마자 차트를 만들었다
  {
    const { page, errors, release } = await visit("held");
    await barsCommitted(page);
    release();
    await page.locator(".chart-read-trend").waitFor({ timeout: 10_000 });
    await page.locator(".price-chart canvas").first().waitFor({ timeout: 10_000 });
    const first = await page.evaluate(() => window.__first);
    assert.ok(first.trend <= first.canvas, `읽기 한 줄(${first.trend}) 이 캔버스(${first.canvas}) 보다 먼저`);
    assert.equal(await page.locator(".tv-lightweight-charts").count(), 1, "차트는 하나만 만든다");
    assert.deepEqual(errors, []);
    await page.close();
  }
  // 읽기 답이 오지 않으면 차트는 기다리지 않는다(상한 300ms) — 캔버스가 먼저, 읽기 한 줄은 답이 온 뒤
  {
    const { page, errors, release } = await visit("held");
    await page.locator(".price-chart canvas").first().waitFor({ timeout: 20_000 });
    assert.equal(await page.locator(".chart-read-trend").count(), 0, "읽기 답 전에 차트가 먼저 그려진다");
    release();
    await page.locator(".chart-read-trend").waitFor({ timeout: 10_000 });
    assert.equal(await page.locator(".tv-lightweight-charts").count(), 1, "차트는 하나만 만든다");
    assert.deepEqual(errors, []);
    await page.close();
  }
  // 읽기가 실패해도 차트는 그린다
  {
    const { page, errors } = await visit("fail");
    await page.locator(".price-chart canvas").first().waitFor({ timeout: 20_000 });
    assert.equal(await page.locator(".chart-read-trend").count(), 0);
    assert.deepEqual(errors, []);
    await page.close();
  }
  console.log("chart-first-draw: ok");
} finally {
  await browser.close();
}
