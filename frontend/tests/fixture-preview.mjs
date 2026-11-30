import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { preview } from "vite";

export function fixtureJson(res, value, status = 200) {
  res.writeHead(status, { "Content-Type": "application/json", "Cache-Control": "no-store" });
  res.end(JSON.stringify(value));
  return true;
}

export async function startFixturePreview(port, handleApi) {
  assert.ok(Number.isInteger(port) && port >= 1024 && port <= 65535, "Use a local port between 1024 and 65535");
  const origin = `http://127.0.0.1:${port}`;
  const server = await preview({
    root: fileURLToPath(new URL("../", import.meta.url)),
    configFile: false, // Never inherit the product's backend proxy.
    preview: { host: "127.0.0.1", port, strictPort: true },
    plugins: [{
      name: "loopback-browser-fixture",
      configurePreviewServer(previewServer) {
        previewServer.middlewares.use((req, res, next) => {
          const url = new URL(req.url ?? "/", origin);
          if (!url.pathname.startsWith("/api/")) return next();
          if (handleApi(req, res, url)) return;
          if (req.method === "GET" && url.pathname === "/api/auth/me") {
            return fixtureJson(res, { username: "fixture", otp_enabled: false });
          }
          if (req.method === "GET" && url.pathname === "/api/runs") return fixtureJson(res, { items: [] });
          return fixtureJson(res, { detail: "synthetic fixture" }, 503);
        });
      },
    }],
  });
  return { origin, close: () => new Promise((resolve, reject) =>
    server.httpServer.close((error) => error ? reject(error) : resolve())) };
}
