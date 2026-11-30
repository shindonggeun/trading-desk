// node tests/push-state-playwright.mjs <playwright/index.mjs> [loopback-port]
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { fixtureJson, startFixturePreview } from "./fixture-preview.mjs";

const [playwrightPath, portArg] = process.argv.slice(2);
assert.ok(playwrightPath, "Supply the local Playwright index.mjs path");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));
const turn = {
  trade_date: "2026-11-30", market: "kospi", kind: "buy_turn",
  t: "2026-11-30T10:05:00+09:00", value: 100, text: "합성 코스피 순매수 전향",
};
let items = [];
let postFails = true;
let deleteFails = true;
const server = await startFixturePreview(Number(portArg ?? 15463), (req, res, { pathname }) => {
  if (pathname === "/api/alerts/flow") return fixtureJson(res, { items });
  if (pathname === "/api/alerts/today") return fixtureJson(res, { items: [] });
  if (pathname === "/api/push/key") return fixtureJson(res, { enabled: true, public_key: "AQ" });
  if (pathname === "/api/push/test") return fixtureJson(res, { sent: 0 });
  if (pathname !== "/api/push/subscriptions") return;
  if (req.method === "POST") {
    return postFails ? fixtureJson(res, { detail: "합성 등록 실패" }, 503) : fixtureJson(res, {}, 201);
  }
  if (req.method === "DELETE") {
    if (deleteFails) return fixtureJson(res, { detail: "합성 해지 실패" }, 503);
    res.writeHead(204).end();
    return true;
  }
});
const { origin } = server;
let browser;
try {
  browser = await chromium.launch({ channel: "chrome" });
  const context = await browser.newContext({ serviceWorkers: "allow", viewport: { width: 1280, height: 800 } });
  await context.grantPermissions(["notifications"], { origin });
  await context.route("**/*", route => new URL(route.request().url()).origin === origin
    ? route.continue() : route.abort("blockedbyclient"));
  await context.addInitScript(() => {
    // Keep the browser's local subscription observable without ever contacting a push service.
    const key = "fixture-push-subscription";
    const endpoint = "https://push.invalid/fixture";
    const sub = {
      endpoint,
      toJSON: () => ({ endpoint, keys: { p256dh: "fixture", auth: "fixture" } }),
      unsubscribe: async () => { sessionStorage.removeItem(key); return true; },
    };
    PushManager.prototype.subscribe = async () => { sessionStorage.setItem(key, "on"); return sub; };
    PushManager.prototype.getSubscription = async () => sessionStorage.getItem(key) ? sub : null;
    Notification.requestPermission = async () => sessionStorage.getItem("fixture-permission") ?? "granted";
  });
  const page = await context.newPage();
  page.setDefaultTimeout(12_000);
  await page.clock.install({ time: new Date(turn.t) });
  await page.goto(origin + "/#/settings");
  const section = page.locator("#notify");
  const enable = section.getByRole("button", { name: "이 기기 알림 켜기" });
  const disable = section.getByRole("button", { name: "이 기기 알림 끄기" });
  const success = section.getByText("이 기기에서 알림을 받습니다.", { exact: true });
  await enable.waitFor();

  await page.evaluate(() => sessionStorage.setItem("fixture-permission", "default"));
  await enable.click();
  await page.waitForFunction(() => !document.querySelector("#notify .settings-actions button")?.disabled);
  assert.equal(await success.count(), 0, "dismissing permission cannot report a successful subscription");
  await page.evaluate(() => sessionStorage.removeItem("fixture-permission"));

  await enable.click();
  await section.getByText(/합성 등록 실패/).waitFor();
  assert.equal(await page.evaluate(() => sessionStorage.getItem("fixture-push-subscription")), null);
  postFails = false;
  await enable.click();
  await disable.waitFor();

  await section.getByRole("button", { name: "시험 알림 보내기" }).click();
  await section.getByText(/시험 알림을 보낼 수 없었습니다/).waitFor();
  await disable.waitFor();
  await disable.click();
  await section.getByText(/합성 해지 실패/).waitFor();
  assert.equal(await page.evaluate(() => sessionStorage.getItem("fixture-push-subscription")), "on");
  deleteFails = false;
  await disable.click();
  await enable.waitFor();

  items = [turn, turn];
  await page.clock.fastForward(60_000);
  const toast = page.getByRole("link", { name: turn.text, exact: true });
  await toast.first().waitFor();
  assert.equal(await toast.count(), 1, "duplicate entries in one poll must show as one toast");
  await toast.click();
  await page.waitForURL(/#\/\?flow=intraday/);
  console.log("Local push state, failure recovery, duplicate toast and chart route passed");
} finally {
  try { await browser?.close(); } finally { await server.close(); }
}
