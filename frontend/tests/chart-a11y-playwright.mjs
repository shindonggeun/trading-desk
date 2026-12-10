// #1364 가격 차트 상자 안의 버튼이 낭독기에서 이름으로 읽힌다 — node tests/chart-a11y-playwright.mjs <origin> <playwright/index.mjs> [shotDir]
// 국장(005930.KS) · 미장(AAPL) 일봉, 390(밝게) · 1440(어둡게): 차트 카드에 axe nested-interactive · 이름 규칙 0건,
// aria 트리에서 차트 읽기 표시 ①~⑥ · 칸 설명 버튼이 aria-label 로 보이고, 그림(role=img)은 캔버스 설명만 갖는다.
// axe-core 는 node_modules(npm install --no-save axe-core) 또는 AXE_CORE_PATH.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [base, driver, shotDir] = process.argv.slice(2);
assert.ok(base && driver, "supply a Vite origin and Playwright index.mjs");
const { chromium } = await import(pathToFileURL(resolve(driver)));
const axePath = process.env.AXE_CORE_PATH ?? createRequire(import.meta.url).resolve("axe-core/axe.min.js");
const axeSource = readFileSync(axePath, "utf8");
const origin = new URL(base).origin;
const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL });
const NOW = "2026-12-02T01:00:00Z";
// 이름 · 역할 규칙만 본다(대비는 color-contrast 시험이 따로 본다)
const RULES = ["nested-interactive", "button-name", "link-name", "aria-allowed-role", "aria-prohibited-attr", "role-img-alt", "scrollable-region-focusable"];

function chartRead(ticker, last) {
  return { ticker, generated_at: NOW, conflicts: [], summary: "일봉 상승 추세", note: "",
    timeframes: [{ timeframe: "1d", price: last, as_of: "2026-12-01",
      levels: { above: [{ price: last * 1.01, name: "합성 저항", distance_pct: 1 }], below: [{ price: last * 0.97, name: "합성 지지", distance_pct: -3 }] } }] };
}

async function scene(width, ticker) {
  const kr = ticker.endsWith(".KS");
  const page = await browser.newPage({ viewport: { width, height: 900 }, serviceWorkers: "block", colorScheme: width === 390 ? "light" : "dark" });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.clock.setFixedTime(new Date(NOW));
  const last = kr ? 70_950 : 195.5;
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== origin) return route.abort("blockedbyclient");
    if (!url.pathname.startsWith("/api/")) return route.continue();
    const p = url.pathname;
    if (p === "/api/auth/me") return route.fulfill({ json: { username: "fixture", otp_enabled: false } });
    if (p === "/api/candles") {
      const interval = url.searchParams.get("interval");
      const bars = Array.from({ length: 60 }, (_, i) => {
        const close = kr ? 68_000 + i * 50 : 180 + i * 0.25;
        const d = kr ? 300 : 1.5;
        return { at: new Date(Date.UTC(2026, 9, 1 + i)).toISOString(), open: close - d / 3, high: close + d, low: close - d, close, volume: 1_000 };
      });
      return route.fulfill({ json: { ticker, interval, source: "fixture", fetched_at: NOW, bars } });
    }
    if (p === "/api/chart-read") return route.fulfill({ json: chartRead(ticker, last) });
    if (p === "/api/runs") return route.fulfill({ json: { items: [], total: 0 } });
    return route.fulfill({ status: 503, json: { detail: "fixture unavailable" } });
  });
  await page.goto(`${origin}/#/chart/${ticker}?interval=1d`);
  await page.locator(".price-chart-box canvas").first().waitFor({ timeout: 15_000 });
  await page.locator(".read-mark").first().waitFor({ timeout: 15_000 });
  return { page, errors };
}

try {
  for (const ticker of ["005930.KS", "AAPL"]) {
    for (const width of [1440, 390]) {
      const label = `${ticker} ${width}`;
      const { page, errors } = await scene(width, ticker);
      const card = page.locator(".price-chart").first();
      // 그림은 상자 안 한 곳: 이름이 있고, 카드의 어떤 role=img 도 누를 것을 품지 않는다
      assert.equal(await card.getByRole("img", { name: /봉 가격 차트/ }).count(), 1, `${label}: 차트 그림(role=img)이 하나`);
      const inside = await card.locator('[role="img"]').evaluateAll((imgs) => imgs.flatMap((el) =>
        [...el.querySelectorAll("a[href], button, input, select, textarea, [tabindex]")]
          .filter((n) => n.getAttribute("tabindex") !== "-1").map((n) => n.outerHTML.slice(0, 80))));
      assert.deepEqual(inside, [], `${label}: 그림 안에 초점이 들어가는 요소`);
      // 낭독기 트리: 표시 · 설명 버튼이 이름으로 읽힌다
      const marks = await page.locator(".read-mark").count();
      assert.ok(marks >= 2, `${label}: 차트 읽기 표시 ${marks}개`);
      await card.getByRole("button", { name: /^① / }).waitFor();
      await card.getByRole("button", { name: /^② / }).waitFor();
      await card.getByRole("button", { name: "거래량 설명" }).waitFor();
      const tree = await card.locator(".price-chart-box").ariaSnapshot();
      assert.match(tree, /- img "[^"]*봉 가격 차트/, `${label}: aria 트리에 그림이 없다\n${tree}`);
      assert.match(tree, /- button "① /, `${label}: aria 트리에 ① 버튼이 없다\n${tree}`);
      assert.match(tree, /- button "거래량 설명"/, `${label}: aria 트리에 칸 설명 버튼이 없다\n${tree}`);
      // 차트 라이브러리 로고 링크는 Tab 순서에서 빠지거나 이름이 있다
      const logo = await card.locator(".price-chart-box a").evaluateAll((as) => as.map((a) => ({
        tab: a.tabIndex, name: (a.getAttribute("aria-label") ?? a.getAttribute("title") ?? a.textContent ?? "").trim() })));
      for (const a of logo) assert.ok(a.tab < 0 || a.name, `${label}: 이름 없는 로고 링크가 Tab 순서에 있다`);
      await page.addScriptTag({ content: axeSource });
      const violations = await page.evaluate(async (rules) => {
        const r = await window.axe.run(".price-chart", { runOnly: rules, resultTypes: ["violations"] });
        return r.violations.map((v) => `${v.id}(${v.impact}) ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
      }, RULES);
      assert.deepEqual(violations, [], `${label}: axe`);
      if (shotDir) await card.screenshot({ path: `${shotDir}/chart-a11y-${ticker}-${width}.png` });
      if (process.env.CHART_A11Y_TREE) console.log(`--- ${label}\n${tree}`);
      assert.deepEqual(errors, []);
      await page.close();
    }
  }
  console.log("chart-a11y: ok");
} finally {
  await browser.close();
}
