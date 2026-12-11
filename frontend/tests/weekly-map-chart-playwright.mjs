// node tests/weekly-map-chart-playwright.mjs <playwright/index.mjs> [loopback-port]
// #1401 주간 지도(#/weekly)는 차트 라이브러리 청크(charts-*.js)를 기다리지 않고 첫 글 · 카드를 그린다.
// 1) charts 청크 응답을 붙잡아 둔 채로도 소개 문단과 지수 카드(결론 · 숫자)가 뜨고, 차트 자리는 같은 높이로 잡혀 있다.
// 2) 붙잡은 청크를 놓으면 그 자리에 주봉 차트(canvas)와 범례가 그려지고, 숫자 칸(dl.wm-facts)의 위치는 그대로다.
// 3) 붙잡지 않으면 데이터가 온 뒤 차트가 그대로 그려진다(390 · 1440).
// 4) charts 청크를 못 받으면(배포 직후 옛 청크 404 등) 화면은 그대로이고 차트 자리만 같은 높이의 새로 고침 안내(.chunk-failed)
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { fixtureJson, startFixturePreview } from "./fixture-preview.mjs";

const [playwrightPath, portArg] = process.argv.slice(2);
assert.ok(playwrightPath, "Supply the local Playwright index.mjs path");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));

const line = (price, pct) => ({ weeks: 20, price, pct });
const MAP = {
  version: 1, symbol: "^GSPC", name: "S&P 500", week: "2026-W50", week_complete: false, close: 6000,
  lines: { black: line(5800, 3.4), red: { ...line(5500, 9.1), weeks: 60 } }, position: "above_black", cross: null,
  bollinger: { weeks: 50, upper: 6300, middle: 5700, lower: 5100, lower_pct: -15, upper_pct: 5 },
  range_52w: { high: 6100, low: 4800, from_high_pct: -1.6 }, fibonacci: [], supports: [5600], resistances: [6100],
  candle: { kind: "plain", label: "보통 봉", change_pct: 0.4 },
  scenario: { down: { price: 5800, pct: -3.3 }, up: { price: 6100, pct: 1.7 } },
  record: { black_break: { n: 4, reached_red: 2, rate: 50, median_weeks: 6, v_exceptions: [], pending: 0, within_weeks: 26 },
    bb_lower_touch: { n: 3, rebounded: 2, rate: 67, lower_after: [], pending: 0, after_weeks: 8 } },
  text: { headline: "검정선 위 — 추세 유지", lines: ["검정선 5,800 이 첫 지지"], glossary: [{ term: "검정선", text: "20주 이동평균" }], checklist: ["손절 자리를 먼저 정했나"] },
};
const bars = Array.from({ length: 120 }, (_, i) => { const c = 5000 + i * 8 + Math.sin(i / 5) * 60;
  return { at: new Date(Date.UTC(2024, 6, 1) + i * 7 * 86400e3).toISOString(), open: c - 20, high: c + 40, low: c - 40, close: c, volume: 1e6 }; });

const server = await startFixturePreview(Number(portArg ?? 15499), (req, res, url) => {
  if (req.method !== "GET") return false;
  if (url.pathname === "/api/market/weekly") return fixtureJson(res, { maps: [MAP] });
  if (url.pathname.startsWith("/api/market/weekly/")) return fixtureJson(res, { symbol: MAP.symbol, weeks: [] });
  if (url.pathname === "/api/candles") return fixtureJson(res, { ticker: url.searchParams.get("ticker"), interval: "1w", source: "fixture", fetched_at: new Date().toISOString(), bars, indicators: [] });
  if (url.pathname === "/api/favorites") return fixtureJson(res, []);
  return false;
});

const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL });
try {
  for (const width of [390, 1440]) {
    const mobile = width === 390;
    const context = await browser.newContext({ viewport: { width, height: 900 }, isMobile: mobile, hasTouch: mobile, serviceWorkers: "block" });
    await context.route((u) => u.origin !== server.origin, (route) => route.abort("blockedbyclient"));

    // 1) charts 청크를 붙잡은 채로 연다
    let release;
    const held = new Promise((r) => { release = r; });
    let heldUrl = null;
    await context.route(/\/assets\/charts-[\w-]+\.js$/, async (route) => { heldUrl = route.request().url(); await held; await route.continue(); });
    const page = await context.newPage();
    await page.goto(`${server.origin}/#/weekly`);
    await page.locator(".wm-intro .screen-title").waitFor({ timeout: 20_000 });
    await page.locator(".wm-card .wm-headline", { hasText: MAP.text.headline }).waitFor({ timeout: 20_000 });
    assert.ok(heldUrl, `${width}: the chart chunk was requested (prefetched) while the page painted`);
    assert.equal(await page.locator(".wm-card canvas").count(), 0, `${width}: no chart before the chunk arrives`);
    const slot = page.locator(".wm-card .wm-chart-box[aria-busy='true'] .wm-chart");
    const slotBox = await slot.boundingBox();
    assert.ok(slotBox && slotBox.height >= 200, `${width}: the chart slot keeps the chart height (${slotBox?.height})`);
    await page.evaluate(() => document.fonts.ready);   // 글꼴이 바뀌며 줄바꿈이 달라지는 이동은 빼고 본다
    const factsBefore = await page.locator(".wm-card .wm-facts").boundingBox();

    // 2) 놓으면 같은 자리에 차트가 그려진다
    release();
    await page.locator(".wm-card .wm-chart canvas").first().waitFor({ timeout: 20_000 });
    await page.locator(".wm-card .wm-legend").first().waitFor();
    assert.equal(await page.locator(".wm-chart-box[aria-busy='true']").count(), 0, `${width}: the slot is replaced`);
    const factsAfter = await page.locator(".wm-card .wm-facts").boundingBox();
    assert.ok(Math.abs(factsAfter.y - factsBefore.y) <= 1, `${width}: the facts did not move (${factsBefore.y} → ${factsAfter.y})`);
    await page.close();
    await context.unroute(/\/assets\/charts-[\w-]+\.js$/);

    // 3) 붙잡지 않은 보통 방문
    const again = await context.newPage();
    await again.goto(`${server.origin}/#/weekly`);
    await again.locator(".wm-card .wm-chart canvas").first().waitFor({ timeout: 20_000 });
    await again.close();

    // 4) 청크를 못 받는 방문 — 새 컨텍스트(모듈 캐시 없음)
    const broken = await browser.newContext({ viewport: { width, height: 900 }, isMobile: mobile, hasTouch: mobile, serviceWorkers: "block" });
    await broken.route((u) => u.origin !== server.origin, (route) => route.abort("blockedbyclient"));
    await broken.route(/\/assets\/charts-[\w-]+\.js$/, (route) => route.abort("failed"));
    const bad = await broken.newPage();
    await bad.goto(`${server.origin}/#/weekly`);
    await bad.locator(".wm-card .wm-headline", { hasText: MAP.text.headline }).waitFor({ timeout: 20_000 });
    const failedSlot = bad.locator(".wm-card .wm-chart .chunk-failed");
    await failedSlot.waitFor({ timeout: 20_000 });
    assert.ok(await failedSlot.getByRole("button", { name: "새로 고침" }).isVisible(), `${width}: the failed chart offers a reload`);
    const failedBox = await bad.locator(".wm-card .wm-chart").first().boundingBox();
    assert.ok(failedBox && failedBox.height >= 200, `${width}: the failed slot keeps the chart height (${failedBox?.height})`);
    assert.equal(await bad.locator(".page-loading").count(), 0, `${width}: no page-wide error`);
    assert.ok(await bad.locator(".wm-card .wm-facts").isVisible(), `${width}: the numbers stay when the chart chunk fails`);
    await broken.close();
    await context.close();
    console.log(`ok ${width}`);
  }
} finally {
  await browser.close();
  await server.close();
}
console.log("weekly map chart: text paints before the chart chunk, the chart fills the same slot - 390 · 1440");
