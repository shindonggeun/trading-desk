// #1269 비트코인 청산 카드 배치(1440 · 390) · 창 전환 · 끊김 경고 · 준비 중 · 실패 사유
// node tests/liquidations-playwright.mjs <vite-origin> <playwright/index.mjs>
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [base, playwrightPath] = process.argv.slice(2);
assert.ok(base && playwrightPath, "supply a Vite origin and Playwright index.mjs");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));

const sources = ["binance", "bybit", "okx"];
const BY_WINDOW = {
  "1h": { total_usd: 2_100_000, long_usd: 600_000, short_usd: 1_500_000, long_pct: 28.57, short_pct: 71.43, coverage: { gap_minutes: 0 } },
  "4h": { total_usd: 92_383_000, long_usd: 91_500_000, short_usd: 883_000, long_pct: 99.04, short_pct: 0.96, coverage: { gap_minutes: 0 } },
  "12h": { total_usd: 0, long_usd: 0, short_usd: 0, long_pct: 0, short_pct: 0, coverage: { binance: 0, okx: { gap_minutes: 14 } } },
  "24h": { total_usd: 310_000_000, long_usd: 200_000_000, short_usd: 110_000_000, long_pct: 64.5, short_pct: 35.5, coverage: { gap_minutes: 0 } },
};

const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL });
try {
  for (const width of [1440, 390]) {
    const page = await browser.newPage({ viewport: { width, height: 900 }, reducedMotion: "reduce" });
    const errors = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    let mode = "ok";
    const requests = [];
    await page.route("**/api/crypto/liquidations**", (route) => {
      const url = new URL(route.request().url());
      const win = url.searchParams.get("window");
      requests.push(`${url.searchParams.get("symbol")}:${win}`);
      if (mode === "pending") return route.fulfill({ status: 503, json: { detail: "liquidations not ready" } });
      if (mode === "fail") return route.fulfill({ status: 500, json: { detail: "boom" } });
      return route.fulfill({ json: { symbol: "BTC", window: win, ...BY_WINDOW[win], sources, as_of: "2026-12-06T05:32:00Z" } });
    });

    await page.goto(`${base}/tests/liquidations.html`);
    const total = page.locator('[data-liq="total"]');
    await total.waitFor();
    // 기본 창 4h
    assert.equal(requests[0], "BTC:4h", `${width}: 처음 요청은 BTC 4h`);
    assert.equal(await total.textContent(), "$9,238만");
    assert.equal(await page.locator('[data-liq="long"]').textContent(), "$9,150만");
    assert.equal(await page.locator('[data-liq="short"]').textContent(), "$88.3만");
    assert.equal(await page.locator('[data-liq="sentence"]').textContent(), "롱 청산이 99.0%로 더 많습니다.");
    assert.match(await page.locator('[data-liq="source"]').textContent(), /바이낸스 · 바이비트 · OKX 합계\(전 거래소 아님\)/);
    assert.equal(await page.locator(".liq-warn").count(), 0, `${width}: 끊김 없으면 경고 없음`);

    // 배치: 1440 은 카드 4개 한 줄, 390 은 세로로 쌓는다. 가로로 넘치지 않는다
    const boxes = await page.locator(".liq-card").evaluateAll((els) => els.map((e) => e.getBoundingClientRect().toJSON()));
    assert.equal(boxes.length, 4);
    if (width === 1440) {
      assert.ok(boxes.every((b) => Math.abs(b.top - boxes[0].top) < 1), "1440: 4칸이 한 줄");
      assert.ok(boxes[3].width > boxes[0].width, "1440: 비중 칸이 가장 넓다");
    } else {
      for (let i = 1; i < 4; i++) assert.ok(boxes[i].top >= boxes[i - 1].bottom - 1, `390: ${i}번째 칸이 아래로 쌓인다`);
    }
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    assert.ok(overflow <= 0, `${width}: 가로 넘침 ${overflow}px`);
    const clipped = await page.locator(".liq-value").evaluateAll((els) => els.filter((e) => e.scrollWidth > e.clientWidth).length);
    assert.equal(clipped, 0, `${width}: 금액이 잘리지 않는다`);
    // 눈으로 볼 때만: LIQ_SHOT_DIR=<폴더>
    if (process.env.LIQ_SHOT_DIR) await page.screenshot({ path: `${process.env.LIQ_SHOT_DIR}/liquidations-${width}.png`, fullPage: true });

    // 창을 바꾸면 값과 문구가 바뀌고, 선택을 기억한다
    await page.getByRole("button", { name: "1h", exact: true }).click();
    await page.waitForFunction(() => document.querySelector('[data-liq="sentence"]')?.textContent?.startsWith("숏"));
    assert.equal(await page.locator('[data-liq="short"]').textContent(), "$150만");
    assert.match(await page.locator(".liq-total .liq-label").textContent(), /최근 1시간/);
    assert.equal(await page.getByRole("button", { name: "1h", exact: true }).getAttribute("aria-pressed"), "true");

    // 값 0 + 거래소 끊김: 깨지지 않고 이유가 보인다
    await page.getByRole("button", { name: "12h", exact: true }).click();
    await page.locator(".liq-warn").waitFor();
    assert.equal(await page.locator(".liq-warn").textContent(), "수집 끊김: OKX 14분 — 실제보다 적게 잡혔을 수 있습니다.");
    assert.equal(await page.locator('[data-liq="sentence"]').textContent(), "이 구간에 잡힌 청산이 없습니다.");
    assert.equal(await total.textContent(), "$0");

    await page.getByRole("button", { name: "24h", exact: true }).click();
    await page.waitForFunction(() => document.querySelector('[data-liq="total"]')?.textContent === "$3.1억");
    await page.reload();
    await total.waitFor();
    assert.equal(requests.at(-1), "BTC:24h", `${width}: 새로고침 뒤에도 고른 창(24h)`);

    // API 가 아직 없음(503) → 준비 중, 다른 실패 → 사유
    mode = "pending";
    await page.reload();
    await page.locator(".liq-pending").waitFor();
    assert.match(await page.locator(".liq-pending").textContent(), /준비 중/);
    mode = "fail";
    await page.reload();
    await page.waitForFunction(() => /불러오지 못했습니다/.test(document.querySelector(".liq-empty")?.textContent ?? ""));
    assert.deepEqual(errors, [], `${width}: 페이지 오류 없음`);
    await page.close();
  }
  console.log("liquidations playwright: ok");
} finally {
  await browser.close();
}
