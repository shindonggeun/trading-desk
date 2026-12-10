// #1269 비트코인 청산 카드 배치(1440 · 390) · 창 전환 · 끊김 경고 · 준비 중 · 실패 사유
// #1322 응답은 백엔드 summarize() 와 같은 모양 — 정상 · 한 거래소 창 전체 끊김 · 전부 끊김(집계 불가)
// node tests/liquidations-playwright.mjs <vite-origin> <playwright/index.mjs>
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [base, playwrightPath] = process.argv.slice(2);
assert.ok(base && playwrightPath, "supply a Vite origin and Playwright index.mjs");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));

// 백엔드 crypto_liquidations.summarize() 와 같은 모양. per: 거래소별 [롱 USD, 숏 USD, 끊긴 분]
const NAMES = { binance: "바이낸스", bybit: "바이비트", okx: "OKX" };
const MINUTES = { "1h": 60, "4h": 240, "12h": 720, "24h": 1440 };
function summarizeLike(window, per) {
  const rows = Object.entries(NAMES).map(([exchange, name]) => {
    const [long_usd, short_usd, gap_minutes] = per[exchange] ?? [0, 0, 0];
    return { exchange, name, total_usd: long_usd + short_usd, long_usd, short_usd, count: long_usd + short_usd > 0 ? 3 : 0, gap_minutes };
  });
  const long = rows.reduce((a, r) => a + r.long_usd, 0);
  const short = rows.reduce((a, r) => a + r.short_usd, 0);
  const total = long + short;
  const pct = (v) => (total > 0 ? Math.round((v / total) * 1000) / 10 : null);
  const gaps = Object.fromEntries(rows.map((r) => [r.exchange, r.gap_minutes]));
  return {
    symbol: "BTC", window, as_of: "2026-12-06T05:32:00Z",
    total_usd: total, long_usd: long, short_usd: short, long_pct: pct(long), short_pct: pct(short),
    count: rows.reduce((a, r) => a + r.count, 0), by_exchange: rows,
    sources: rows.map((r) => ({ exchange: r.exchange, name: r.name, note: "공개 피드" })),
    coverage: { window_minutes: MINUTES[window], gap_minutes: Math.max(...Object.values(gaps)), gap_minutes_by_exchange: gaps },
  };
}
const BY_WINDOW = {
  "1h": summarizeLike("1h", { binance: [400_000, 1_000_000, 0], bybit: [200_000, 500_000, 0] }),
  "4h": summarizeLike("4h", { binance: [60_000_000, 500_000, 0], bybit: [25_000_000, 300_000, 0], okx: [6_500_000, 83_000, 0] }),
  // 바이낸스만 창 전체 끊김, 바이비트 · OKX 합계 $300만
  "12h": summarizeLike("12h", { binance: [0, 0, 720], bybit: [2_000_000, 500_000, 0], okx: [400_000, 100_000, 0] }),
  "24h": summarizeLike("24h", { binance: [150_000_000, 80_000_000, 0], bybit: [50_000_000, 30_000_000, 0] }),
};
// 수집기가 꺼져 있었음: 모든 거래소가 창 전체 끊김, 값 0
const dead = (win) => summarizeLike(win, Object.fromEntries(Object.keys(NAMES).map((k) => [k, [0, 0, MINUTES[win]]])));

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
      if (mode === "dead") return route.fulfill({ json: dead(win) });
      return route.fulfill({ json: BY_WINDOW[win] });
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

    // #1322 한 거래소만 창 전체 끊김: 값은 보이고, 경고와 출처 줄이 그 거래소를 밝힌다
    await page.getByRole("button", { name: "12h", exact: true }).click();
    await page.locator('[data-liq="gap"]').waitFor();
    assert.equal(await page.locator('[data-liq="gap"]').textContent(),
      "수집 끊김: 바이낸스 720분(구간 전체) — 실제보다 적게 잡혔을 수 있습니다.");
    assert.equal(await total.textContent(), "$300만");
    assert.match(await page.locator('[data-liq="source"]').textContent(),
      /^바이비트 · OKX 합계\(전 거래소 아님 · 바이낸스 수집 없음\)/);
    assert.equal(await page.locator('[data-liq="no-coverage"]').count(), 0);
    if (process.env.LIQ_SHOT_DIR) await page.screenshot({ path: `${process.env.LIQ_SHOT_DIR}/liquidations-gap-${width}.png`, fullPage: true });

    await page.getByRole("button", { name: "24h", exact: true }).click();
    await page.waitForFunction(() => document.querySelector('[data-liq="total"]')?.textContent === "$3.1억");
    await page.reload();
    await total.waitFor();
    assert.equal(requests.at(-1), "BTC:24h", `${width}: 새로고침 뒤에도 고른 창(24h)`);

    // #1322 전부 끊김: $0 · "잡힌 청산이 없습니다" 대신 집계 불가 사유. 창을 바꿔도 같고, 가로로 넘치지 않는다
    mode = "dead";
    await page.reload();
    const nocov = page.locator('[data-liq="no-coverage"]');
    await nocov.waitFor();
    assert.match(await nocov.textContent(), /최근 24시간은 청산 수집 기록이 없어 집계할 수 없습니다/);
    assert.match(await nocov.textContent(), /청산이 0 이라는 뜻이 아닙니다/);
    assert.equal(await page.locator('[data-liq="total"]').count(), 0, `${width}: 집계 불가면 금액 카드가 없다`);
    assert.equal(await page.locator('[data-liq="sentence"]').count(), 0);
    assert.equal(await page.locator('[data-liq="gap"]').count(), 0, `${width}: 사유와 겹치는 끊김 경고는 두지 않는다`);
    assert.match(await page.locator('[data-liq="source"]').textContent(), /^바이낸스 · 바이비트 · OKX 수집 없음/);
    assert.ok(!/\$0/.test(await page.locator(".liq").textContent()), `${width}: $0 을 보이지 않는다`);
    const deadOverflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    assert.ok(deadOverflow <= 0, `${width}: 집계 불가 가로 넘침 ${deadOverflow}px`);
    if (process.env.LIQ_SHOT_DIR) await page.screenshot({ path: `${process.env.LIQ_SHOT_DIR}/liquidations-dead-${width}.png`, fullPage: true });
    // 제목은 고른 칩을 따르므로, 4h 응답이 실제로 온 뒤에 집계 불가 칸을 본다
    const got4h = page.waitForResponse((r) => r.url().includes("/api/crypto/liquidations") && r.url().includes("window=4h"));
    await page.getByRole("button", { name: "4h", exact: true }).click();
    await got4h;
    await page.waitForFunction(() => /최근 4시간은/.test(document.querySelector('[data-liq="no-coverage"]')?.textContent ?? ""));
    assert.equal(requests.at(-1), "BTC:4h", `${width}: 4h 응답을 받아 그린다`);
    assert.equal(await nocov.count(), 1);
    assert.equal(await page.locator('[data-liq="total"]').count(), 0, `${width}: 4h 도 금액 카드 없음`);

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
