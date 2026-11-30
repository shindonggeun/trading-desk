// node tests/push-acceptance-playwright.mjs <playwright/index.mjs> [loopback-port]
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import { fixtureJson, startFixturePreview } from "./fixture-preview.mjs";

const [playwrightPath, portArg] = process.argv.slice(2);
assert.ok(playwrightPath, "Supply the local Playwright index.mjs path");
const port = Number(portArg ?? 15462);

const date = "2026-11-30";
const times = ["09:05", "09:10"].map((time) => `${date}T${time}:00+09:00`);
const deltas = { foreign_delta: 12, institution_delta: -8, individual_delta: -4 };
const intraday = {
  supported: true, date, bucket_min: 5, market_open: false, turns: [],
  spot: { kospi: times.map((t, i) => ({ t, foreign: 12 * (i + 1), institution: -8 * (i + 1), individual: -4 * (i + 1), ...deltas })), kosdaq: [] },
  futures: times.map((t, i) => ({ t, foreign_contracts: 12 * (i + 1), institution_contracts: -8 * (i + 1),
    individual_contracts: -4 * (i + 1), price: 420, ...deltas })),
};
const payload = {
  title: "Test fixture: flow turn", body: "Local synthetic push acceptance", tag: `desk-362-test-${randomUUID()}`,
  url: "/#/?flow=intraday&view=flow",
};
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));

const requests = [];
const server = await startFixturePreview(port, (req, res, { pathname }) => {
  requests.push([req.method, pathname]);
  if (req.method === "GET" && pathname === "/api/market/flow/intraday") return fixtureJson(res, intraday);
});
const { origin } = server;

let browser;
try {
  // Use Chrome's browser-side notification store in the ephemeral instance, independent of the Windows toast host.
  browser = await chromium.launch({ channel: "chrome", args: ["--disable-features=NativeNotifications"] });
  const context = await browser.newContext({ serviceWorkers: "allow", viewport: { width: 1280, height: 800 } });
  await context.grantPermissions(["notifications"], { origin });
  await context.route("**/*", (route) => new URL(route.request().url()).origin === origin
    ? route.continue() : route.abort("blockedbyclient"));

  const page = await context.newPage();
  const cdp = await context.newCDPSession(page);
  let registrationId;
  cdp.on("ServiceWorker.workerRegistrationUpdated", ({ registrations }) => {
    const registration = registrations.find(({ scopeURL, isDeleted }) => scopeURL === `${origin}/` && !isDeleted);
    if (registration) registrationId = registration.registrationId;
  });
  await cdp.send("ServiceWorker.enable");
  await page.goto(`${origin}/#/live`);
  await page.waitForFunction(() => navigator.serviceWorker.controller?.scriptURL.endsWith("/sw.js"));
  for (let retries = 0; !registrationId && retries < 50; retries++) await delay(100);
  assert.ok(registrationId, "Chrome did not report the product worker's root registration");
  const worker = context.serviceWorkers().find((candidate) => candidate.url() === `${origin}/sw.js`);
  assert.ok(worker, "The product worker did not start");
  assert.equal(await page.evaluate(() => Notification.permission), "granted");
  assert.equal(await page.evaluate(async () => {
    const registration = await navigator.serviceWorker.ready;
    return await registration.pushManager.getSubscription() === null;
  }), true, "The isolated context should have no push subscription");
  assert.ok(!requests.some(([, path]) => path === "/api/market/flow/intraday"));

  async function observeAndClick(tag) {
    // Capture the browser's Notification and reuse that object; the host may dismiss it between separate reads.
    const limit = performance.now() + 10_000;
    let item;
    do {
      [item] = await self.registration.getNotifications({ tag });
      if (item) break;
      await new Promise((resolve) => setTimeout(resolve, 10));
    } while (performance.now() < limit);
    if (!item) throw new Error("Chrome did not create a notification for the test payload");
    const notification = { title: item.title, body: item.body, tag: item.tag, data: item.data, icon: item.icon };
    // Dispatch does not grant the window-activation privilege of an OS click. Bridge only focus for this exercise.
    // Real matchAll(), WindowClient.navigate() and Notification.close() remain in use.
    const prototype = WindowClient.prototype;
    const focus = prototype.focus;
    const pending = [];
    const event = new NotificationEvent("notificationclick", { notification: item });
    let closeCalls = 0;
    const close = item.close.bind(item);
    item.close = () => { closeCalls++; close(); };
    event.waitUntil = (promise) => pending.push(promise);
    try {
      let focusCalls = 0;
      prototype.focus = async function () { focusCalls++; return this; };
      self.dispatchEvent(event);
      await Promise.all(pending);
      return { notification, click: { trusted: event.isTrusted, focusCalls, closeCalls, handlers: pending.length } };
    } finally {
      prototype.focus = focus;
    }
  }
  const [, { notification, click }] = await Promise.all([
    page.waitForResponse((response) => new URL(response.url()).pathname === "/api/market/flow/intraday" && response.ok()),
    worker.evaluate(observeAndClick, payload.tag),
    cdp.send("ServiceWorker.deliverPushMessage", { origin, registrationId, data: JSON.stringify(payload) }),
  ]);
  assert.deepEqual(notification, {
    title: payload.title, body: payload.body, tag: payload.tag, data: { url: origin + payload.url }, icon: origin + "/icons/icon-192.png",
  });
  console.log("Chrome notification created by the product worker: title, body, tag, icon and target matched");
  assert.deepEqual(click, { trusted: false, focusCalls: 1, closeCalls: 1, handlers: 1 });
  const flow = page.locator("#market-flow");
  await flow.getByRole("button", { name: "오늘 장중", pressed: true }).waitFor();
  await flow.getByLabel("오늘 장중 현물 수급 차트(억원)").locator("canvas").first().waitFor();
  await page.waitForFunction(async (tag) => (await (await navigator.serviceWorker.ready).getNotifications({ tag })).length === 0, payload.tag);
  assert.equal(context.pages().length, 1, "The click should navigate the existing tab");
  assert.ok(!requests.some(([, path]) => path.startsWith("/api/push/")), "The test must never subscribe or send via the API");
  console.log("Synthetic notification click navigated the existing tab, rendered the intraday chart and closed the notification");
} finally {
  try {
    await browser?.close();
  } finally {
    await server.close();
  }
}
