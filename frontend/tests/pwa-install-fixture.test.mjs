import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { copyFile, mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import test from "node:test";

async function startFixture(t) {
  const root = await mkdtemp(join(tmpdir(), "desk-pwa-fixture-"));
  let child;
  let closed;
  t.after(async () => {
    if (child) {
      child.kill();
      await closed;
    }
    await rm(root, { recursive: true, force: true });
  });
  await mkdir(join(root, "dist"));
  await mkdir(join(root, "tests"));
  await writeFile(join(root, "dist", "index.html"), "<html><body>Test shell</body></html>");
  const manifest = JSON.stringify({ start_url: "/#/", display: "standalone" });
  await writeFile(join(root, "dist", "manifest.webmanifest"), manifest);

  const fixture = join(root, "tests", "pwa-install-fixture.mjs");
  await copyFile(new URL("./pwa-install-fixture.mjs", import.meta.url), fixture);
  child = spawn(process.execPath, [fixture, "0"], { stdio: ["ignore", "pipe", "inherit"] });
  closed = new Promise((resolve) => child.once("close", resolve));
  const lines = createInterface({ input: child.stdout });
  const [line] = await Promise.race([
    once(lines, "line", { signal: AbortSignal.timeout(10_000) }),
    closed.then((code) => assert.fail(`Fixture exited before listening (code ${code})`)),
  ]);
  const match = /^\[pwa-fixture\] (http:\/\/127\.0\.0\.1:\d+)\/__pwa_fixture\/start$/.exec(line);
  assert.ok(match, line);
  const request = (path, options) =>
    fetch(new URL(path, match[1]), { signal: AbortSignal.timeout(5_000), ...options });
  return { request, manifest };
}

test("native relaunch fixture HTTP contract", async (t) => {
  const { request, manifest } = await startFixture(t);
  let headers;

  await t.test("serves the shell and preserves the manifest", async () => {
    const shell = await request("/");
    assert.equal(shell.status, 200);
    assert.match(await shell.text(), /id="pwa-fixture-result"/);
    const response = await request("/manifest.webmanifest");
    assert.equal(response.headers.get("content-type"), "application/manifest+json");
    assert.equal(await response.text(), manifest);
  });

  await t.test("requires a session and issues a single synthetic cookie", async () => {
    for (const route of ["/api/auth/me", "/api/runs"]) {
      assert.equal((await request(route)).status, 401);
    }
    assert.equal((await request("/__pwa_fixture/start", { method: "POST" })).status, 403);
    const session = await request("/__pwa_fixture/start", { redirect: "manual" });
    assert.equal(session.status, 302);
    assert.equal(session.headers.get("location"), "/#/settings");
    const cookie = session.headers.get("set-cookie");
    assert.match(cookie, /^pwa_fixture=[^;]+; Max-Age=3600; HttpOnly; SameSite=Strict; Path=\/$/);
    headers = { cookie: cookie.split(";")[0] };
    const repeated = await request("/__pwa_fixture/start", { redirect: "manual" });
    assert.equal(repeated.status, 409);
    assert.equal(repeated.headers.get("set-cookie"), null);
  });

  await t.test("returns the complete account fields on later requests with the same cookie", async () => {
    const session = await request("/api/auth/me", { headers });
    assert.equal(session.status, 200);
    assert.equal(session.headers.get("cache-control"), "no-store");
    assert.deepEqual(await session.json(), {
      username: "pwa-fixture",
      otp_enabled: false,
      recovery_codes_left: null,
      otp_available: false,
    });
  });

  await t.test("returns the empty runs page with defaults, requested values and limits", async () => {
    const cases = [
      ["", 1, 20],
      ["?page=3&size=50", 3, 50],
      ["?page=100001&size=101", 100_000, 100],
      ["?page=0&size=-3", 1, 1],
    ];
    for (const [query, page, size] of cases) {
      const response = await request(`/api/runs${query}`, { headers });
      assert.equal(response.status, 200);
      assert.equal(response.headers.get("cache-control"), "no-store");
      assert.deepEqual(await response.json(), { items: [], total: 0, page, size });
    }
    assert.equal((await request("/api/runs?size=wrong", { headers })).status, 422);
  });
});
