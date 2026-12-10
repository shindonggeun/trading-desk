// Isolated Vite: node tests/chart-read-tags-playwright.mjs <origin> <playwright/index.mjs>
// #1363 차트 읽기 칸의 작은 태그(.read-tag · .trend-cond-tag · .trend-status)가 밝게 · 어둡게, 390 · 1440 에서
// 어느 바탕(--surface · --surface-2 · --bg · 고른 근거 줄 .trend-ev.on) 위에서도 axe color-contrast(4.5:1) 0건이고,
// 고른 근거 줄 · 고른 카드(button.trend-key.on) 안의 글자도 4.5:1 이상이다 — 노드마다 axe 판정이 pass 여야 한다.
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
      // each background is drawn twice: one evidence row picked, the hold card picked
      assert.equal(await page.locator("section[data-back] .trend-ev.on .trend-status").count(), 3);
      assert.equal(await page.locator("section[data-back] button.trend-key.on").count(), 3);
      await page.addScriptTag({ content: axeSource });
      // Every visible tag, and every visible text element inside a picked row or card, must be judged and PASS.
      // A violation fails; so does "incomplete" (axe could not tell the background - a see-through tag over a
      // scrolled-away box) or a node axe never judged, so a see-through background cannot slip by again.
      const found = await page.evaluate(async (sel) => {
        // checkVisibility: a closed <details> hides its content without display:none on the element itself
        const shown = (el) => el.checkVisibility({ visibilityProperty: true, contentVisibilityAuto: true });
        const hasText = (el) => [...el.childNodes].some((n) => n.nodeType === Node.TEXT_NODE && n.textContent.trim());
        const want = [
          ...document.querySelectorAll(sel),
          ...[...document.querySelectorAll(".trend-ev.on, button.trend-key.on")]
            .flatMap((row) => [row, ...row.querySelectorAll("*")]).filter(hasText),
        ].filter(shown);
        const result = await window.axe.run(document, { runOnly: ["color-contrast"], resultTypes: ["passes", "violations", "incomplete"] });
        const verdict = new Map();
        for (const [kind, list] of [["pass", result.passes], ["violation", result.violations], ["incomplete", result.incomplete]]) {
          for (const v of list) for (const n of v.nodes) {
            const el = document.querySelector(n.target.join(" "));
            if (el && !verdict.has(el)) verdict.set(el, kind === "pass" ? "pass" : `${kind}: ${n.any[0]?.message ?? v.help}`);
          }
        }
        const name = (el) => `${el.tagName.toLowerCase()}.${[...el.classList].join(".")} "${el.textContent.trim().slice(0, 24)}"`;
        return [...new Set(want)].filter((el) => verdict.get(el) !== "pass")
          .map((el) => `${el.closest("section[data-back]")?.getAttribute("aria-label")} ${name(el)}: ${verdict.get(el) ?? "not judged"}`);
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
