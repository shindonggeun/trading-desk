// node tests/pwa-product-playwright.mjs <playwright/index.mjs> [loopback-port] [recovery]
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { fixtureJson, startFixturePreview } from "./fixture-preview.mjs";

const [playwrightPath, portArg, only] = process.argv.slice(2);
assert.ok(playwrightPath, "Supply the local Playwright index.mjs path");
assert.ok(!only || only === "recovery", "The optional scenario is recovery");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));
const sessionPath = "/api/auth/me";
const seedPath = "/api/fixture/pwa-session";
const cookie = "pwa_product_fixture=synthetic";
let seeds = 0;
const server = await startFixturePreview(Number(portArg ?? 15466), (req, res, url) => {
  if (req.method !== "GET") return;
  if (url.pathname === seedPath) {
    seeds++;
    res.setHeader("Set-Cookie", `${cookie}; Max-Age=3600; HttpOnly; SameSite=Strict; Path=/`);
    return fixtureJson(res, {});
  }
  if (url.pathname === sessionPath) {
    return req.headers.cookie?.split(/;\s*/).includes(cookie)
      ? fixtureJson(res, { username: "pwa-fixture", otp_enabled: false })
      : fixtureJson(res, { detail: "Fixture sign-in required" }, 401);
  }
});
const settings = server.origin + "/#/settings";
const authenticated = (response) => response.url() === server.origin + sessionPath && response.ok();

async function offer(page, fail = false) {
  await page.evaluate((fail) => {
    const choice = new Promise((resolve) => { window.fixtureInstallChoice = resolve; });
    const event = new Event("beforeinstallprompt", { cancelable: true });
    event.prompt = () => {
      window.fixturePromptCalls = (window.fixturePromptCalls ?? 0) + 1;
      if (fail) return Promise.reject(new Error("synthetic prompt failure"));
      return choice.then(() => {});
    };
    event.userChoice = choice;
    window.dispatchEvent(event);
  }, fail);
}

async function verify(browser, width) {
  const mobile = width === 390;
  const context = await browser.newContext({
    viewport: { width, height: 900 }, hasTouch: mobile, isMobile: mobile, serviceWorkers: "allow",
  });
  try {
    await context.route((url) => url.origin !== server.origin, (route) => route.abort("blockedbyclient"));
    await context.addInitScript(() => window.addEventListener("beforeinstallprompt", (event) => {
      if (!event.isTrusted) return;
      // Exercise only the synthetic prompt state. Never open a native installer.
      event.preventDefault();
      event.stopImmediatePropagation();
    }, { capture: true }));
    assert.equal((await context.request.get(server.origin + sessionPath)).status(), 401);
    const before = seeds;
    assert.ok((await context.request.get(server.origin + seedPath)).ok());

    const page = await context.newPage();
    await page.addInitScript(() => {
      const match = window.matchMedia.bind(window);
      const standalone = Object.assign(new EventTarget(), { matches: false });
      window.matchMedia = (query) => query === "(display-mode: standalone)" ? standalone : match(query);
      window.fixtureSetStandalone = (matches) => {
        standalone.matches = matches;
        standalone.dispatchEvent(new Event("change"));
      };
    });
    await page.goto(settings);
    const section = page.locator("#install");
    const button = section.getByRole("button", { name: "앱으로 설치", exact: true });
    const banner = page.getByRole("region", { name: "앱으로 설치", exact: true });
    await section.getByText(/이 브라우저는 지금 설치 버튼을 주지 않습니다/).waitFor();
    await offer(page);
    await button.waitFor();
    await page.evaluate(() => window.fixtureSetStandalone(true));
    await section.getByText("앱으로 실행 중이거나 이미 설치했습니다.", { exact: true }).waitFor();
    assert.equal(await button.count(), 0);
    assert.equal(await banner.count(), 0);
    await page.evaluate(() => window.fixtureSetStandalone(false));
    await button.waitFor();
    for (const [index, outcome] of ["dismissed", "accepted"].entries()) {
      await offer(page);
      await button.waitFor();
      assert.equal(await banner.count(), mobile ? 1 : 0);
      const trigger = index === 1 && mobile ? banner.getByRole("button", { name: "설치", exact: true }) : button;
      await trigger.click();
      await button.waitFor({ state: "hidden", timeout: 3_000 });
      await banner.waitFor({ state: "hidden", timeout: 3_000 });
      await section.getByText("브라우저의 설치 창에서 선택하세요.", { exact: true }).waitFor();
      assert.equal(await page.evaluate(() => window.fixturePromptCalls), index + 1);
      await page.evaluate((outcome) => window.fixtureInstallChoice({ outcome }), outcome);
      await section.getByText(/이 브라우저는 지금 설치 버튼을 주지 않습니다/).waitFor();
      if (outcome === "dismissed") await section.getByText("설치를 취소했습니다.", { exact: true }).waitFor();
      if (outcome === "accepted") {
        const notice = mobile ? page.getByRole("status") : section;
        await notice.getByText(/^설치를 요청했습니다/).waitFor();
      }
    }
    assert.equal(await section.getByText("설치를 취소했습니다.", { exact: true }).count(), 0);
    if (mobile) {
      await offer(page, true);
      await banner.getByRole("button", { name: "설치", exact: true }).click();
      await page.getByRole("status").getByText(/^설치 창을 띄우지 못했습니다/).waitFor();
    }
    assert.equal(await section.getByText(/이미 설치했습니다|^설치했습니다/).count(), 0);
    await page.evaluate(() => window.dispatchEvent(new Event("appinstalled")));
    await section.getByText("앱으로 실행 중이거나 이미 설치했습니다.", { exact: true }).waitFor();
    await fits(page, width);
    await page.close();

    // A fresh document in the same cookie jar exercises the standalone UI branch.
    // This does not exercise an OS app window or an icon relaunch.
    const standalone = await context.newPage();
    await standalone.addInitScript(() => {
      const match = window.matchMedia.bind(window);
      window.matchMedia = (query) => query === "(display-mode: standalone)" ? { matches: true } : match(query);
    });
    const retained = standalone.waitForResponse(authenticated);
    await standalone.goto(settings);
    assert.equal((await retained).fromServiceWorker(), false);
    await standalone.locator("#install").getByText("앱으로 실행 중이거나 이미 설치했습니다.", { exact: true }).waitFor();
    await offer(standalone);
    assert.equal(await standalone.locator("#install").getByRole("button", { name: "앱으로 설치" }).count(), 0);
    await standalone.waitForFunction(() => navigator.serviceWorker.controller?.scriptURL.endsWith("/sw.js"));
    assert.deepEqual(await standalone.evaluate(async () => {
      const entries = await Promise.all((await caches.keys()).map(async (key) => (await (await caches.open(key)).keys())));
      return entries.flat().map((request) => new URL(request.url).pathname);
    }), ["/offline.html"]);

    await context.setOffline(true);
    await standalone.getByText(/인터넷에 다시 연결되면/).waitFor();
    const fallback = await standalone.reload({ waitUntil: "domcontentloaded" });
    assert.ok(fallback?.fromServiceWorker());
    await standalone.getByRole("heading", { name: "연결 없음", exact: true }).waitFor();
    assert.equal(await standalone.evaluate(() => fetch("/api/auth/me", { cache: "no-store" }).then(() => true, () => false)), false);
    await fits(standalone, width);
    const recovered = standalone.waitForResponse(authenticated);
    await context.setOffline(false);
    await recovered;
    await standalone.locator("#install").getByText("앱으로 실행 중이거나 이미 설치했습니다.", { exact: true }).waitFor();
    assert.equal(await standalone.getByRole("heading", { name: "연결 없음", exact: true }).count(), 0);
    assert.equal(seeds, before + 1, "Recovery must retain the original synthetic session");
    await fits(standalone, width);
    console.log(`${width}px · synthetic installation UI, standalone, offline recovery and session passed`);
  } finally {
    await context.close();
  }
}

async function fits(page, width) {
  assert.equal(await page.evaluate(() => innerWidth), width);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), "Page overflow");
}

async function verifySessionRecovery(browser, width, expired) {
  const mobile = width === 390;
  const context = await browser.newContext({
    viewport: { width, height: 900 }, hasTouch: mobile, isMobile: mobile, serviceWorkers: "allow",
  });
  try {
    await context.route((url) => url.origin !== server.origin, (route) => route.abort("blockedbyclient"));
    assert.ok((await context.request.get(server.origin + seedPath)).ok());
    const page = await context.newPage();
    await page.addInitScript(() => {
      const match = window.matchMedia.bind(window);
      window.matchMedia = (query) => query === "(display-mode: standalone)" ? { matches: true } : match(query);
    });
    await page.goto(server.origin + "/offline.html");
    await page.evaluate(async () => {
      await navigator.serviceWorker.register("/sw.js");
      await navigator.serviceWorker.ready;
    });

    let interrupted = false;
    await page.route(server.origin + sessionPath, async (route) => {
      if (interrupted) return route.continue();
      interrupted = true;
      // Lose the connection after the installed app shell loads, before its first session reply.
      // #1235 index.html starts this first check while the shell scripts are still downloading, so wait for the shell first.
      await page.waitForLoadState("load");
      await context.setOffline(true);
      await route.abort("internetdisconnected");
    });
    await page.goto(settings, { waitUntil: "domcontentloaded" });
    const badge = page.getByText("API 연결 안 됨", { exact: true });
    const login = page.getByRole("heading", { name: "로그인", exact: true });
    await badge.waitFor();
    const connectionNoticeShown = await page.getByRole("heading", { name: "연결을 확인해 주세요", exact: true }).isVisible();
    const prematureLogin = await login.count();
    if (expired) await context.clearCookies({ name: "pwa_product_fixture" });

    const checked = page.waitForResponse((response) => response.url() === server.origin + sessionPath, { timeout: 8_000 })
      .catch(() => null);
    await context.setOffline(false);
    const response = await checked;
    assert.ok(response, "Reconnecting after the shell's offline session check must request /api/auth/me again");
    assert.equal(response.status(), expired ? 401 : 200);
    assert.equal(response.fromServiceWorker(), false);
    assert.ok(connectionNoticeShown, "An unverified session must show the connection recovery notice");
    assert.equal(prematureLogin, 0, "A network failure must leave the session unresolved until the server replies");
    await badge.waitFor({ state: "hidden" });
    if (expired) {
      await login.waitFor();
      assert.equal(await page.locator("#install").count(), 0);
    } else {
      await page.locator("#install").getByText("앱으로 실행 중이거나 이미 설치했습니다.", { exact: true }).waitFor();
      assert.equal(await login.count(), 0);
    }
    assert.equal(page.url(), settings, "The settings destination must survive session verification");
    await fits(page, width);
    console.log(`${width}px · standalone reconnect ${expired ? "shows login for an expired session" : "restores the valid session"}`);
  } finally {
    await context.close();
  }
}

try {
  for (const width of [390, 1440]) {
    const browser = await chromium.launch({ channel: "chrome" });
    try {
      if (!only) await verify(browser, width);
      await verifySessionRecovery(browser, width, false);
      await verifySessionRecovery(browser, width, true);
    } finally {
      await browser.close();
    }
  }
} finally {
  await server.close();
}
