// node tests/history-keyboard-playwright.mjs <playwright/index.mjs> [loopback-port]
// #1375 분석 기록 표(#/history)의 지난 분석을 키보드만으로 연다 — 소유자 · guest, 390 · 1440, 밝게 · 어둡게.
// Tab 만으로 종목 링크(이름 "엔비디아 NVDA 2026-12-06 스윙 분석 열기")에 닿고 Enter 로 #/runs/<id> 가 열린다.
// 마우스로 행 아무 칸이나 눌러 여는 동작은 그대로이고, Ctrl+클릭은 새 탭만 열며, 390 에서도 가로로 넘치지 않고, 소유자의 삭제 버튼은 행 이동 없이 확인창만 띄운다.
// 기록 화면 axe(wcag2a · wcag2aa) 위반 0건.
// The run answers from tests/contrast-run-fixture.json (one DESK_FAKE_RUNS run); every other /api is the loopback default.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { fixtureJson, startFixturePreview } from "./fixture-preview.mjs";

const [playwrightPath, portArg] = process.argv.slice(2);
assert.ok(playwrightPath, "Supply the local Playwright index.mjs path");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));
const axePath = process.env.AXE_CORE_PATH ?? createRequire(import.meta.url).resolve("axe-core/axe.min.js");
const axeSource = readFileSync(axePath, "utf8");

const { run } = JSON.parse(readFileSync(new URL("./contrast-run-fixture.json", import.meta.url), "utf8"));
const RUN_HASH = `#/runs/${run.id}`;
let viewer = "owner";   // the list as the owner (can delete) or a guest (can_delete false) sees it

const server = await startFixturePreview(Number(portArg ?? 15483), (req, res, url) => {
  if (req.method !== "GET") return false;
  if (url.pathname === "/api/runs") {
    const item = { ...run, can_delete: viewer === "owner" };
    return fixtureJson(res, { items: [item], total: 1, page: 1, size: Number(url.searchParams.get("size") ?? 50) });
  }
  if (url.pathname === `/api/runs/${run.id}`) return fixtureJson(res, run);
  return false;
});

const focusedClass = (page) => page.evaluate(() => {
  const el = document.activeElement;
  return el ? `${el.tagName.toLowerCase()}.${[...el.classList].join(".")}` : "";
});

async function openHistory(context) {
  const page = await context.newPage();
  await page.goto(`${server.origin}/#/history`);
  await page.locator(".runs tbody tr").first().waitFor({ timeout: 20_000 });
  return page;
}

const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL });
try {
  for (const who of ["owner", "guest"]) {
    viewer = who;
    for (const colorScheme of ["light", "dark"]) {
      for (const width of [390, 1440]) {
        const tag = `${who} ${colorScheme} ${width}`;
        const mobile = width === 390;
        const context = await browser.newContext({ colorScheme, viewport: { width, height: 900 }, hasTouch: mobile,
          isMobile: mobile, serviceWorkers: "block", reducedMotion: "reduce" });
        await context.route((url) => url.origin !== server.origin, (route) => route.abort("blockedbyclient"));

        // 1) Tab only: the run link is reachable, named, and Enter opens the run
        let page = await openHistory(context);
        const link = page.getByRole("link", { name: `엔비디아 NVDA ${run.trade_date} 스윙 분석 열기` });
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth),
          `${tag}: no horizontal overflow`);
        const rowBg = () => page.evaluate(() => getComputedStyle(document.querySelector(".runs tbody tr")).backgroundColor);
        const before = await rowBg();
        assert.equal(await link.count(), 1, `${tag}: the run row has one named link`);
        assert.equal(await link.getAttribute("href"), RUN_HASH, `${tag}: the link points at the run`);
        let reached = false;
        for (let i = 0; i < 80 && !reached; i++) {
          await page.keyboard.press("Tab");
          reached = (await focusedClass(page)) === "a.run-open";
        }
        assert.ok(reached, `${tag}: Tab reaches the run link`);
        const surface2 = await page.evaluate(() => {
          const probe = document.body.appendChild(document.createElement("i"));
          probe.style.background = "var(--surface-2)";
          const bg = getComputedStyle(probe).backgroundColor;
          probe.remove();
          return bg;
        });
        assert.notEqual(before, surface2, `${tag}: the row is not highlighted before focus`);
        assert.equal(await rowBg(), surface2, `${tag}: the focused row is highlighted like hover (--surface-2)`);
        await page.keyboard.press("Enter");
        await page.waitForFunction((hash) => location.hash === hash, RUN_HASH, { timeout: 5_000 });

        // 2) axe wcag2a · wcag2aa on the history page
        await page.goto(`${server.origin}/#/history`);
        await page.locator(".runs tbody tr").first().waitFor({ timeout: 20_000 });
        await page.waitForTimeout(400);
        await page.addScriptTag({ content: axeSource });
        const violations = await page.evaluate(async () => {
          const result = await window.axe.run(document, { runOnly: { type: "tag", values: ["wcag2a", "wcag2aa"] },
            resultTypes: ["violations"] });
          return result.violations.flatMap((rule) => rule.nodes.map((node) => `${rule.id} ${node.target.join(" ")}`));
        });
        assert.deepEqual(violations, [], `${tag}: axe violations on #/history`);
        await page.close();

        // 3) the mouse still opens the run from any cell of the row
        page = await openHistory(context);
        await page.locator(".runs tbody tr td[data-label='기준일']").first().click();
        await page.waitForFunction((hash) => location.hash === hash, RUN_HASH, { timeout: 5_000 });
        await page.close();

        // 3b) Ctrl+click on the link opens the run in a new tab and this tab stays on the list
        if (!mobile) {
          page = await openHistory(context);
          const opened = context.waitForEvent("page", { timeout: 5_000 });
          await page.locator("a.run-open").first().click({ modifiers: ["ControlOrMeta"] });
          const tab = await opened;
          await page.waitForTimeout(300);
          assert.equal(await page.evaluate(() => location.hash), "#/history", `${tag}: Ctrl+click keeps this tab`);
          await tab.close();
          await page.close();
        }

        // 4) the owner's delete button asks, and does not open the run
        if (who === "owner") {
          page = await openHistory(context);
          let asked = "";
          page.once("dialog", (dialog) => { asked = dialog.message(); dialog.dismiss(); });
          await page.locator("button.run-delete").first().click();
          await page.waitForTimeout(300);
          assert.match(asked, /분석 기록을 지울까요/, `${tag}: delete asks first`);
          assert.equal(await page.evaluate(() => location.hash), "#/history", `${tag}: delete does not open the run`);
          await page.close();
        } else {
          assert.equal(await (await openHistory(context)).locator("button.run-delete").count(), 0, `${tag}: no delete for a guest`);
        }
        console.log(`ok   ${tag}`);
        await context.close();
      }
    }
  }
} finally {
  await browser.close();
  await server.close();
}
console.log("history keyboard: the run link opens by Tab · Enter, the row by mouse, delete stays put - owner · guest");
