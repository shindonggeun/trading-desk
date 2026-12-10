// #1342 차트 주소 미리 받기 — 제품 빌드: node tests/chart-prefetch-playwright.mjs <origin> <playwright/index.mjs>
// 차트를 열면 첫 그리기 GET(candles · chart-read · levels · lines · gaps, 국장은 머리줄 estimates)이 각 1번만 나가고
// (미리 받은 응답을 훅이 이어받는다), 첫 데이터 요청이 PriceChart 청크 응답보다 먼저 출발한다.
// 청크 응답을 일부러 늦춰(400ms) 순서를 분명히 한다. 다른 종목으로 옮겨도 같다. 분석 기록(run=) 주소는 훅이 직접 받되 1번씩.
// 미리 받은 요청이 실패(AAPL gaps 503)해도 다시 보내지 않고 처리되지 않은 거부가 없다.
// 저장된 주기 · 표시 · 읽기 칸 끔과 주소의 interval= · read=1 에서도 훅과 같은 쿼리로 1번씩(읽기 칸을 끄면 그 청크 · 요청이 없다).
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [base, driver] = process.argv.slice(2);
assert.ok(base && driver, "supply a Vite origin and Playwright index.mjs");
const { chromium } = await import(pathToFileURL(resolve(driver)));
const origin = new URL(base).origin;
const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL });
const FIRST = ["candles", "chart-read", "levels", "lines", "gaps"];
const at = "2026-12-02T01:00:00Z";
const bars = Array.from({ length: 60 }, (_, i) => {
  const close = 100 + i * 0.5;
  return { at: new Date(Date.UTC(2026, 9, 1 + i)).toISOString(), open: close - 1, high: close + 2, low: close - 2, close, volume: 1_000 };
});

async function open(page, hash) {
  await page.evaluate((h) => { location.hash = h; }, hash);
  await page.locator(".price-chart canvas").first().waitFor({ timeout: 20_000 });
  await page.locator(".chart-read").first().waitFor();
  await page.waitForTimeout(1_500);   // 늦게 나가는 두 번째 요청이 있으면 잡히게
}

try {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 }, serviceWorkers: "block" });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.clock.setFixedTime(new Date(at));
  const log = [];
  page.on("request", (r) => log.push({ kind: "start", url: new URL(r.url()), t: performance.now() }));
  page.on("requestfinished", (r) => log.push({ kind: "end", url: new URL(r.url()), t: performance.now() }));
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== origin) return route.abort("blockedbyclient");
    if (/\/assets\/PriceChart-[\w-]+\.js$/.test(url.pathname)) {
      const res = await route.fetch();
      await new Promise((done) => setTimeout(done, 400));
      return route.fulfill({ response: res });
    }
    if (!url.pathname.startsWith("/api/")) return route.continue();
    const p = url.pathname;
    const ticker = url.searchParams.get("ticker") ?? "NVDA";
    if (p === "/api/auth/me") return route.fulfill({ json: { username: "fixture", otp_enabled: false } });
    if (p === "/api/runs") return route.fulfill({ json: { items: [], total: 0 } });
    if (p === "/api/runs/fx-run") {
      return route.fulfill({ json: { id: "fx-run", ticker: "NVDA", trade_date: "2026-12-01", status: "done", plan: null, options: { name: "엔비디아" },
        created_at: at, finished_at: at, error: null } });
    }
    if (p === "/api/candles") return route.fulfill({ json: { ticker, interval: url.searchParams.get("interval"), source: "fixture", fetched_at: at, bars } });
    if (p === "/api/chart-read") {
      return route.fulfill({ json: { ticker, generated_at: at, conflicts: [], summary: "일봉 상승", note: "",
        timeframes: [{ timeframe: "1d", price: 129, as_of: "2026-12-01", trend: { state: "up" },
          levels: { above: [{ price: 135, name: "저항", distance_pct: 4.6 }], below: [{ price: 120, name: "지지", distance_pct: -7 }] } }] } });
    }
    if (p === "/api/levels") {
      return route.fulfill({ json: { ticker, reference_price: 129, reference: "close", atr: 2, as_of: "2026-12-01", levels: [], computed_at: at, trendlines: [], gaps: [] } });
    }
    if (p === "/api/lines") {
      return route.fulfill({ json: { ticker, interval: "1d", timeframe: "1d", source: "fixture", as_of: null, reference_price: 129, atr: 2,
        channels: [], trendlines: [], long_lines: [], events: [], note: "", backtest: null } });
    }
    // 미리 받은 요청이 실패해도 처리되지 않은 거부(pageerror)가 없고 훅이 그 실패를 한 번 받는다
    if (p === "/api/gaps" && ticker === "AAPL") return route.fulfill({ status: 503, json: { detail: "fixture down" } });
    if (p === "/api/gaps") {
      return route.fulfill({ json: { ticker, name: null, basis: { ticker, symbol: ticker, leverage: null, note: null }, as_of: "2026-12-01",
        last_close: 129, since: "2020-01-01", gaps_counted: 0, open: [], table: null, calendar_from: null } });
    }
    if (p === "/api/estimates") {
      return route.fulfill({ json: { items: [{ ticker: "005930.KS", fetched_at: at, state: "live", session: "regular", quote_source: "kis", price: 71_200,
        change_pct: 1.71, close: 70_000, close_date: "2026-12-01", source: null }] } });
    }
    return route.fulfill({ status: 503, json: { detail: "fixture unavailable" } });
  });
  // 대시보드에서 시작해 차트 주소로 — 앱이 이미 떠 있는 상태에서 경로에 들어오는 경우
  await page.goto(`${origin}/#/`);
  await page.locator("#main").waitFor();

  const count = (since, name, ticker) => log.filter((e) => e.kind === "start" && e.t >= since && e.url.pathname === `/api/${name}`
    && (!ticker || e.url.searchParams.get("ticker") === ticker || e.url.searchParams.get("tickers") === ticker)).length;
  for (const [hash, ticker, extra] of [["#/chart/NVDA", "NVDA"], ["#/chart/AAPL", "AAPL"], ["#/chart/005930.KS?name=%EC%82%BC%EC%84%B1%EC%A0%84%EC%9E%90", "005930.KS", ["estimates"]]]) {
    const since = performance.now();
    await open(page, hash);
    for (const name of [...FIRST, ...(extra ?? [])]) assert.equal(count(since, name, ticker), 1, `${hash}: /api/${name} 요청 수`);
    if (hash === "#/chart/NVDA") {
      // 첫 데이터 요청은 PriceChart 청크 응답(400ms 늦춤)보다 먼저 출발한다 — 청크를 다 받고 훅이 부르기를 기다리지 않는다
      const firstData = log.find((e) => e.kind === "start" && e.t >= since && FIRST.some((n) => e.url.pathname === `/api/${n}`));
      const chunk = log.find((e) => e.kind === "end" && /\/assets\/PriceChart-[\w-]+\.js$/.test(e.url.pathname));
      assert.ok(firstData && chunk, "첫 데이터 요청 · PriceChart 청크 응답이 있다");
      assert.ok(firstData.t < chunk.t, `첫 데이터 요청(${Math.round(firstData.t)}) 이 PriceChart 청크 응답(${Math.round(chunk.t)}) 보다 먼저`);
    }
  }
  // 분석 기록 주소: 선 기준이 분석을 따라 바뀌어 데이터는 훅이 직접 받는다 — 그래도 1번씩
  {
    const since = performance.now();
    await open(page, "#/chart/NVDA?run=fx-run");
    for (const name of ["candles", "chart-read"]) assert.equal(count(since, name, "NVDA"), 1, `run=: /api/${name} 요청 수`);
  }
  assert.deepEqual(errors, []);
  await page.close();

  // 저장된 주기 · 표시 · 읽기 칸(끔)과 주소의 interval= · read= — 미리 받은 쿼리가 훅과 어긋나면 같은 종류 요청이 두 번 나간다
  const saved = await browser.newPage({ viewport: { width: 390, height: 844 }, serviceWorkers: "block" });
  saved.on("pageerror", (e) => errors.push(e.message));
  await saved.addInitScript(() => {
    localStorage.setItem("desk.priceChart.v2", JSON.stringify({ interval: "60m", preset: "custom", show: { bb: true, chan: true, ltrend: true, stoch: false } }));
    localStorage.setItem("desk.chartRead.v1", JSON.stringify({ on: false, beginner: true }));
  });
  await saved.clock.setFixedTime(new Date(at));
  const seen = [];
  saved.on("request", (r) => seen.push({ url: new URL(r.url()), t: performance.now() }));
  await saved.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== origin) return route.abort("blockedbyclient");
    if (!url.pathname.startsWith("/api/")) return route.continue();
    const ticker = url.searchParams.get("ticker") ?? "MSFT";
    if (url.pathname === "/api/auth/me") return route.fulfill({ json: { username: "fixture", otp_enabled: false } });
    if (url.pathname === "/api/candles") return route.fulfill({ json: { ticker, interval: url.searchParams.get("interval"), source: "fixture", fetched_at: at, bars } });
    if (url.pathname === "/api/runs") return route.fulfill({ json: { items: [], total: 0 } });
    return route.fulfill({ status: 503, json: { detail: "fixture unavailable" } });
  });
  await saved.goto(`${origin}/#/`);
  await saved.locator("#main").waitFor();
  const asked = (since, name) => seen.filter((e) => e.t >= since && e.url.pathname === `/api/${name}`).map((e) => e.url.search);
  {
    const since = performance.now();
    await saved.evaluate(() => { location.hash = "#/chart/MSFT"; });
    await saved.locator(".price-chart canvas").first().waitFor({ timeout: 20_000 });
    await saved.waitForTimeout(1_500);
    assert.deepEqual(asked(since, "candles"), ["?ticker=MSFT&interval=60m&count=300&indicators=rsi%2Cbb20"], "저장된 주기 · 지표로 1번");
    assert.deepEqual(asked(since, "lines"), ["?ticker=MSFT&tf=60m"], "저장된 주기의 선 1번");
    assert.equal(asked(since, "chart-read").length, 0, "읽기 칸을 끈 사람은 차트 읽기를 받지 않는다");
    assert.equal(seen.filter((e) => /\/assets\/ChartReadSection-/.test(e.url.pathname)).length, 0, "읽기 칸 청크도 받지 않는다");
  }
  {
    const since = performance.now();
    await saved.evaluate(() => { location.hash = "#/chart/MSFT?interval=1w&read=1"; });
    await saved.locator(".chart-read").first().waitFor({ timeout: 20_000 });
    await saved.waitForTimeout(1_500);
    assert.deepEqual(asked(since, "candles"), ["?ticker=MSFT&interval=1w&count=104&indicators=rsi%2Cbb20"], "주소의 주기로 1번");
    assert.equal(asked(since, "chart-read").length, 1, "read=1 이면 읽기 칸을 켜고 1번");
    assert.equal(asked(since, "lines").length, 0, "주봉은 선을 받지 않는다");
  }
  assert.deepEqual(errors, []);
  console.log("chart-prefetch: ok");
} finally {
  await browser.close();
}
