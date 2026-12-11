// node tests/otp-qr-chunk-playwright.mjs <playwright/index.mjs> [loopback-port]
// #1410 OTP 등록 QR 의 qrcode 청크: 등록 요청과 나란히 받고, 못 받으면 한국어 안내, otpSetup 실패 문구는 그대로.
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { fixtureJson, startFixturePreview } from "./fixture-preview.mjs";

const [playwrightPath, portArg] = process.argv.slice(2);
assert.ok(playwrightPath, "Supply the local Playwright index.mjs path");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));

const CHUNK_ERROR = "QR 화면을 불러오지 못했습니다. 연결을 확인하고 새로 고침한 뒤 다시 시도하세요.";
const server = await startFixturePreview(Number(portArg ?? 15468), (req, res, url) => {
  if (req.method === "GET" && url.pathname === "/api/auth/me") {
    return fixtureJson(res, { username: "fixture", otp_enabled: false, otp_available: true, recovery_codes_left: null });
  }
  return false;
});

// chunk: "ok" | "fail"; setup: "ok" | "password"
async function scenario(browser, { chunk, setup, width = 390 }) {
  const context = await browser.newContext({ viewport: { width, height: 900 }, serviceWorkers: "block" });
  try {
    await context.route(url => url.origin !== server.origin, route => route.abort("blockedbyclient"));
    const page = await context.newPage();
    const pageErrors = [];
    page.on("pageerror", error => pageErrors.push(error.message));
    const order = [];
    let releaseSetup;
    const setupGate = new Promise(done => { releaseSetup = done; });
    await page.route(/\/assets\/qrcode-[^/]+\.js$/, async route => {
      order.push("chunk");
      if (chunk === "fail") return route.abort("internetdisconnected");
      return route.continue();
    });
    await page.route(server.origin + "/api/auth/otp/setup", async route => {
      order.push("setup");
      // hold the answer until the chunk request has started: it must not wait for the setup response
      await setupGate;
      if (setup === "password") return route.fulfill({ status: 403, json: { detail: "bad password" } });
      return route.fulfill({ json: { secret: "JBSWY3DPEHPK3PXP", uri: "otpauth://totp/Desk:fixture?secret=JBSWY3DPEHPK3PXP&issuer=Desk" } });
    });
    await page.goto(server.origin + "/#/settings");
    await page.getByRole("button", { name: "사용하기", exact: true }).click();
    await page.locator('input[type="password"]').fill("fixture-password");
    await page.getByRole("button", { name: "다음", exact: true }).click();
    const deadline = Date.now() + 10_000;
    while (!(order.includes("setup") && order.includes("chunk")) && Date.now() < deadline) await page.waitForTimeout(25);
    assert.deepEqual([...order].sort(), ["chunk", "setup"], `the qrcode chunk must start before the setup answer: ${order}`);
    releaseSetup();
    const form = page.locator("form.settings-form");

    if (setup === "password") {
      await form.getByRole("alert").filter({ hasText: /^비밀번호가 맞지 않습니다\.$/ }).waitFor();
    } else if (chunk === "fail") {
      await form.getByRole("alert").filter({ hasText: new RegExp(`^${CHUNK_ERROR.replace(/\./g, "\\.")}$`) }).waitFor();
      assert.equal(await page.locator("img.otp-qr").count(), 0);
      assert.ok(await page.locator('input[type="password"]').isVisible(), "stays on the password step");
    } else {
      const qr = form.getByRole("img", { name: "OTP 등록 QR 코드" });
      await qr.waitFor();
      assert.match(await qr.getAttribute("src"), /^data:image\/png;base64,/);
      assert.equal(await form.getByRole("alert").count(), 0);
    }
    const body = await page.locator(".settings-card").first().innerText();
    assert.doesNotMatch(body, /Failed to fetch|dynamically imported module|Importing a module script failed/);
    // let a stray rejection surface before checking
    await page.waitForTimeout(200);
    assert.deepEqual(pageErrors, [], "no unhandled rejection");
  } finally {
    await context.close();
  }
  console.log(`${width}px · chunk ${chunk} · setup ${setup} · ok`);
}

try {
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || undefined });
  try {
    await scenario(browser, { chunk: "ok", setup: "ok" });
    await scenario(browser, { chunk: "ok", setup: "ok", width: 1440 });
    await scenario(browser, { chunk: "fail", setup: "ok" });
    await scenario(browser, { chunk: "fail", setup: "password" });
    await scenario(browser, { chunk: "ok", setup: "password" });
  } finally {
    await browser.close();
  }
} finally {
  await server.close();
}
