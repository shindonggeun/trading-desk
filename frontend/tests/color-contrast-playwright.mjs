// #1286 axe color-contrast(serious) 0 on the run view, the dashboard and settings - light and dark, 390 and 1440.
//   node tests/color-contrast-playwright.mjs <playwright/index.mjs> [loopback-port]
// axe-core comes from node_modules (CI installs it with Playwright: npm install --no-save axe-core) or AXE_CORE_PATH.
// The run view answers from tests/contrast-run-fixture.json (one DESK_FAKE_RUNS run); every other /api is 503 or
// empty, so the dashboard and settings are checked in their loading · error · empty states.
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

const fixture = JSON.parse(readFileSync(new URL("./contrast-run-fixture.json", import.meta.url), "utf8"));
const { run } = fixture;
const events = fixture.events.map((event) =>
  event.type === "plan" ? { ...event, data: run.plan } : event.type === "outlook" ? { ...event, data: run.outlook } : event);
const stream = events.map((event) => `id: ${event.seq}\ndata: ${JSON.stringify(event)}\n\n`).join("");

const server = await startFixturePreview(Number(portArg ?? 15479), (req, res, url) => {
  if (req.method !== "GET") return false;
  const path = url.pathname;
  if (path === `/api/runs/${run.id}`) return fixtureJson(res, run);
  if (path === `/api/runs/${run.id}/stream`) {
    res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-store" });
    res.end(stream);
    return true;
  }
  if (path === "/api/config") return fixtureJson(res, fixture.config);
  if (path === "/api/positioning") return fixtureJson(res, fixture.positioning);
  if (path === "/api/bottom-zone") return fixtureJson(res, fixture.bottomZone);
  if (path === "/api/quote") return fixtureJson(res, fixture.quote);
  if (path === "/api/tips" && url.searchParams.get("ticker")) return fixtureJson(res, fixture.tips);
  if (path === "/api/favorites") return fixtureJson(res, []);
  return false;
});

const PAGES = [
  // the summary tab: Hold chip (--flat), horizon fit chips, trade map stop (--danger), reference rows
  { name: "run", hash: `#/runs/${run.id}`, ready: ".hz-board .hz-fit-chip" },
  { name: "dashboard", hash: "#/", ready: ".app-main" },
  { name: "settings", hash: "#/settings", ready: ".app-main h1, .app-main h2" },
];

async function contrastViolations(page) {
  await page.addScriptTag({ content: axeSource });
  return page.evaluate(async () => {
    const result = await window.axe.run(document, { runOnly: ["color-contrast"], resultTypes: ["violations"] });
    return result.violations.flatMap((rule) => rule.nodes
      .filter((node) => node.impact === "serious" || node.impact === "critical")
      .map((node) => `${node.target.join(" ")} - ${(node.any[0] ?? {}).message ?? rule.help}`));
  });
}

const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL });
const failures = [];
try {
  for (const colorScheme of ["light", "dark"]) {
    for (const width of [390, 1440]) {
      const mobile = width === 390;
      const context = await browser.newContext({ colorScheme, viewport: { width, height: 900 }, hasTouch: mobile,
        isMobile: mobile, serviceWorkers: "block", reducedMotion: "reduce" });
      await context.route((url) => url.origin !== server.origin, (route) => route.abort("blockedbyclient"));
      for (const { name, hash, ready } of PAGES) {
        const page = await context.newPage();
        await page.goto(`${server.origin}/${hash}`);
        await page.locator(ready).first().waitFor({ timeout: 20_000 });
        await page.waitForLoadState("networkidle").catch(() => {});
        await page.waitForTimeout(600);   // fade-ins and late lazy chunks
        const found = await contrastViolations(page);
        console.log(`${found.length ? "FAIL" : "ok  "} ${colorScheme} ${width} ${name}: ${found.length}`);
        for (const line of found) failures.push(`${colorScheme} ${width} ${name}: ${line}`);
        await page.close();
      }
      await context.close();
    }
  }
} finally {
  await browser.close();
  await server.close();
}
assert.deepEqual(failures, [], `axe color-contrast violations:\n${failures.join("\n")}`);
console.log("color contrast: 0 serious violations on run · dashboard · settings, light · dark, 390 · 1440");
