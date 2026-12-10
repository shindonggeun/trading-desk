// Isolated Vite: node tests/chart-read-tags-playwright.mjs <origin> <playwright/index.mjs>
// #1363 차트 읽기 칸의 작은 태그(.read-tag · .trend-cond-tag · .trend-status)가 밝게 · 어둡게, 390 · 1440 에서
// 어느 바탕(--surface · --surface-2 · --bg · 고른 근거 줄 .trend-ev.on) 위에서도 axe color-contrast(4.5:1) 0건이고,
// 고른 근거 줄 안의 회색 글자도 4.5:1 이상이다.
// 태그 바탕이 transparent 면 부모 바탕과 겹쳐 어두워져 4.05~4.45:1 까지 떨어졌다(#1286 대비 시험 밖이던 차트 화면).
// The panels are the real ChartReadPanel · TrendFollowPanel on tests/chart-read-tags.html; their data is
// tests/chart-read-tags-fixture.json (cut from the DESK_FAKE_RUNS backend's /api/chart-read). No /api is called.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const [origin, driver] = process.argv.slice(2);
assert.ok(origin && driver, "supply a Vite origin and Playwright index.mjs");
const { chromium } = await import(pathToFileURL(resolve(driver)));
const axePath = process.env.AXE_CORE_PATH ?? createRequire(import.meta.url).resolve("axe-core/axe.min.js");
const axeSource = readFileSync(axePath, "utf8");

const TAGS = ".read-tag, .trend-cond-tag, .trend-status";
const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL });
const failures = [];
try {
  for (const colorScheme of ["light", "dark"]) {
    for (const width of [390, 1440]) {
      const context = await browser.newContext({ colorScheme, viewport: { width, height: 900 } });
      const page = await context.newPage();
      const errors = [];
      page.on("pageerror", (e) => errors.push(e.message));
      await page.goto(`${origin}/tests/chart-read-tags.html`);
      await page.locator(".read-caution").first().waitFor();
      // every tag kind is drawn on every background, and one evidence row is picked (.trend-ev.on)
      const kinds = await page.evaluate((sel) => [...new Set([...document.querySelectorAll(sel)]
        .map((el) => [...el.classList].find((c) => /^(read-(caution|look)|trend-(cond-tag|status)-)/.test(c))))].sort(), TAGS);
      assert.deepEqual(kinds, ["read-caution", "read-look", "trend-cond-tag-met", "trend-cond-tag-open",
        "trend-cond-tag-unknown", "trend-status-confirmed", "trend-status-insufficient", "trend-status-pending"]);
      assert.equal(await page.locator("section[data-back] .trend-ev.on .trend-status").count(), 3);
      await page.addScriptTag({ content: axeSource });
      // the whole page is checked, the failures that count are the tags' and the picked evidence row's (its own grey text)
      const found = await page.evaluate(async (sel) => {
        const result = await window.axe.run(document, { runOnly: ["color-contrast"], resultTypes: ["violations"] });
        return result.violations.flatMap((v) => v.nodes
          .filter((n) => document.querySelector(n.target.join(" "))?.closest(`${sel}, .trend-ev.on`))
          .map((n) => `${n.target.join(" ")}: ${n.any[0]?.message ?? v.help}`));
      }, TAGS);
      console.log(`${found.length ? "FAIL" : "ok  "} ${colorScheme} ${width}: ${found.length}`);
      for (const line of found) failures.push(`${colorScheme} ${width}: ${line}`);
      assert.deepEqual(errors, [], `page errors ${colorScheme} ${width}`);
      await context.close();
    }
  }
} finally {
  await browser.close();
}
assert.deepEqual(failures, [], `axe color-contrast violations:\n${failures.join("\n")}`);
console.log("chart read tags: contrast 4.5:1 on every background, light and dark");
