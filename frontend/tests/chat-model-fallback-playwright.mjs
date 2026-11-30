// node tests/chat-model-fallback-playwright.mjs <playwright/index.mjs> [loopback-port]
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { startFixturePreview } from "./fixture-preview.mjs";

const [playwrightPath, portArg] = process.argv.slice(2);
assert.ok(playwrightPath, "Supply the local Playwright index.mjs path");
const { chromium } = await import(pathToFileURL(resolve(playwrightPath)));
const server = await startFixturePreview(Number(portArg ?? 15471), () => false);
const oldModel = "fixture-retired";
const oldDefault = "fixture-old-default";
const newDefault = "fixture-next";
const models = (defaultId, ids) => ({ default: defaultId, items: ids.map((id) => ({ id, label: id })) });
const at = "2026-11-30T01:00:00Z";
const thread = { id: "fixture-thread", title: "합성 대화", created_at: at, updated_at: at };

async function verify(browser, mode) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, serviceWorkers: "block" });
  let releaseRefresh;
  const heldRefresh = new Promise((resolve) => { releaseRefresh = resolve; });
  try {
    await page.route((url) => url.origin !== server.origin, (route) => route.abort("blockedbyclient"));
    await page.addInitScript((model) => localStorage.setItem("desk.chat.model", model), oldModel);
    const sent = [];
    let modelReads = 0;
    await page.route("**/api/chat/**", async (route) => {
      const request = route.request();
      const { pathname } = new URL(request.url());
      if (pathname === "/api/chat/models") {
        if (++modelReads === 1) return route.fulfill({ json: models(oldDefault, [oldDefault, oldModel]) });
        if (mode === "failure") return route.fulfill({ status: 503, json: { detail: "synthetic unavailable" } });
        if (mode === "pending") await heldRefresh;
        return route.fulfill({ json: models(newDefault, [newDefault]) });
      }
      if (pathname === "/api/chat/threads" && request.method() === "POST") {
        return route.fulfill({ status: 201, json: thread });
      }
      if (pathname === "/api/chat/threads") return route.fulfill({ json: { items: [] } });
      if (request.method() !== "POST") return route.fulfill({ json: { thread, items: [] } });
      sent.push(request.postDataJSON());
      if (sent.length === 1) return route.fulfill({ status: 422, json: { detail: "model not offered" } });
      const token = { type: "token", text: "합성 공급자의 응답" };
      const done = { type: "done", message_id: "assistant-1", user_message_id: "user-1", model: newDefault };
      return route.fulfill({
        contentType: "text/event-stream",
        body: [token, done].map((event) => `event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`).join(""),
      });
    });
    await page.goto(`${server.origin}/#/chat`);
    const select = page.locator("#ch-model");
    const draft = page.locator("#ch-text");
    const send = page.getByRole("button", { name: "보내기", exact: true });
    await select.waitFor();
    assert.equal(await select.inputValue(), oldModel);
    await draft.fill("거시 요약을 보여 주세요");
    const refreshing = page.waitForRequest((request) => request.url() === server.origin + "/api/chat/models");
    await send.click();
    await refreshing;
    await page.locator(".ch-error").waitFor();
    assert.equal(modelReads, 2);
    assert.equal(await draft.inputValue(), "거시 요약을 보여 주세요");
    if (mode !== "success") assert.equal(await select.count(), 0);
    else {
      await select.waitFor();
      assert.equal(await select.inputValue(), newDefault);
    }
    await send.click();
    await page.getByText("합성 공급자의 응답", { exact: true }).waitFor();
    assert.deepEqual(sent.map(({ model }) => model), [oldModel, mode === "success" ? newDefault : undefined]);
    console.log(`모델 목록 갱신 ${mode}: 재전송 성공`);
  } finally {
    releaseRefresh();
    await page.close();
  }
}

try {
  const browser = await chromium.launch({ channel: "chrome" });
  try {
    for (const mode of ["success", "failure", "pending"]) await verify(browser, mode);
  } finally {
    await browser.close();
  }
} finally {
  await server.close();
}
