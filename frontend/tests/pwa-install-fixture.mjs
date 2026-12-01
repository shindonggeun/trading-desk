// Serve a built frontend from loopback for native PWA relaunch verification.
import { randomUUID } from "node:crypto";
import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import { extname, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

const address = "127.0.0.1";
const port = Number(process.argv[2] ?? 15451);
if (!Number.isInteger(port) || (port !== 0 && (port < 1024 || port > 65535))) {
  throw new Error("Use 0 for an automatically assigned port, or a port between 1024 and 65535.");
}

const dist = fileURLToPath(new URL("../dist", import.meta.url));
const cookie = `pwa_fixture=${randomUUID()}`;
let seeded = false;

const contentTypes = {
  ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
  ".webmanifest": "application/manifest+json", ".ico": "image/x-icon", ".png": "image/png", ".svg": "image/svg+xml",
  ".woff": "font/woff", ".woff2": "font/woff2",
};

async function observe() {
  const standalone = matchMedia("(display-mode: standalone)").matches;
  const result = document.querySelector("#pwa-fixture-result");
  try {
    const { status } = await fetch("/api/auth/me", { cache: "no-store" });
    result.textContent = `standalone=${standalone} · session=${status}`;
  } catch {
    result.textContent = `standalone=${standalone} · session=unavailable`;
  }
}

const originalIndex = await readFile(resolve(dist, "index.html"), "utf8");
const index = originalIndex.replace("</body>", `<aside style="padding:8px;border:1px solid;position:fixed;right:10px;bottom:70px;background:#fff;color:#181818;z-index:9999">
  <strong>#451 격리 검증</strong> <output id="pwa-fixture-result">확인 중</output>
</aside><script>document.title='Trading Desk · #451 격리 검증';(${observe.toString()})();</script></body>`);

function send(res, status, contentType, body) {
  res.writeHead(status, { "Content-Type": contentType, "Cache-Control": "no-store" });
  res.end(body);
}

function json(res, status, body) {
  send(res, status, "application/json", JSON.stringify(body));
}

function paginationValue(query, key, defaultValue, maximum) {
  const value = query.getAll(key).at(-1);
  if (value === undefined) return defaultValue;
  if (!/^[+-]?\d+$/.test(value)) return null;
  return Math.min(Math.max(Number(value), 1), maximum);
}

const server = createServer(async (req, res) => {
  const host = `${address}:${server.address().port}`;
  if (req.headers.host !== host || req.method !== "GET") {
    return send(res, 403, "text/plain", "Fixture GET only");
  }
  const url = URL.parse(req.url, `http://${host}`);
  if (!url) return send(res, 400, "text/plain", "Invalid request URL");

  if (url.pathname === "/__pwa_fixture/start") {
    if (seeded) return send(res, 409, "text/plain", "Session was already seeded. Open the installed app.");
    seeded = true;
    res.writeHead(302, {
      Location: "/#/settings", "Cache-Control": "no-store",
      "Set-Cookie": `${cookie}; Max-Age=3600; HttpOnly; SameSite=Strict; Path=/`,
    });
    console.log("[pwa-fixture] synthetic session issued once");
    return res.end();
  }
  if (url.pathname.startsWith("/api/") && !(req.headers.cookie ?? "").split(/;\s*/).includes(cookie)) {
    return json(res, 401, { detail: "Fixture session required" });
  }
  if (url.pathname === "/api/auth/me") {
    return json(res, 200, {
      username: "pwa-fixture",
      otp_enabled: false,
      recovery_codes_left: null,
      otp_available: false,
    });
  }
  if (url.pathname === "/api/runs") {
    const page = paginationValue(url.searchParams, "page", 1, 100_000);
    const size = paginationValue(url.searchParams, "size", 20, 100);
    if (page === null || size === null) return json(res, 422, { detail: "Use integer page and size parameters" });
    return json(res, 200, { items: [], total: 0, page, size });
  }
  if (url.pathname.startsWith("/api/")) return json(res, 503, { detail: "PWA verification fixture" });
  if (url.pathname === "/" || url.pathname === "/index.html") return send(res, 200, contentTypes[".html"], index);

  const file = resolve(dist, `.${url.pathname}`);
  if (!file.startsWith(dist + sep)) return send(res, 404, "text/plain", "Not found");
  try {
    send(res, 200, contentTypes[extname(file)] ?? "application/octet-stream", await readFile(file));
  } catch {
    send(res, 404, "text/plain", "Not found");
  }
});

server.listen(port, address, () => {
  console.log(`[pwa-fixture] http://${address}:${server.address().port}/__pwa_fixture/start`);
});
