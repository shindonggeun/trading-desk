// #1309 DEV-only example data (*Fake.ts · paperSample.ts) stays out of the product build:
// every use is a dynamic import() inside an import.meta.env.DEV branch, so the production build drops it.
//   node --test tests/dev-fixtures-bundle.test.mjs   (the dist/ check runs after `npm run build`, as in CI)
import assert from "node:assert/strict";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const FIXTURES = ["briefsFake", "fundsFake", "halvingFake", "reportsFake", "paperSample"];
// a phrase only each fixture file has — none of it may reach a product chunk
const MARKERS = {
  briefsFake: "S&P500 6,712",
  fundsFake: "Howard Hughes Holdings",
  halvingFake: "예시 데이터(개발 서버) — 실제 값 아님",
  reportsFake: "rp_example_1",
  paperSample: "Direxion Semiconductor Bull 3X",
};

function sources(dir) {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const p = join(dir, e.name);
    if (e.isDirectory()) return sources(p);
    return /\.(ts|tsx)$/.test(e.name) && !/\.test\./.test(e.name) ? [p] : [];
  });
}

test("the markers are really in the fixture files (so the dist check means something)", () => {
  for (const [name, marker] of Object.entries(MARKERS)) {
    const text = readFileSync(join(root, "src", `${name}.ts`), "utf8");
    assert.ok(text.includes(marker), `${name}.ts has "${marker}"`);
  }
});

test("no static import of a DEV fixture — only import() inside an import.meta.env.DEV branch", () => {
  const bad = [];
  for (const file of sources(join(root, "src"))) {
    const text = readFileSync(file, "utf8");
    for (const name of FIXTURES) {
      if (new RegExp(`^\\s*import\\s[^;]*from\\s+["'][./]+${name}["']`, "m").test(text)) bad.push(`${file}: ${name}`);
      if (text.includes(`import("`) && new RegExp(`import\\(["'][./]+${name}["']\\)`).test(text)
        && !text.includes("import.meta.env.DEV")) bad.push(`${file}: import(${name}) without a DEV branch`);
    }
  }
  assert.deepEqual(bad, []);
});

const assets = join(root, "dist", "assets");
test("the product build has no fixture chunk and no fixture text", { skip: !existsSync(assets) && "build first" }, () => {
  const js = readdirSync(assets).filter((f) => f.endsWith(".js"));
  assert.ok(js.length > 0);
  assert.deepEqual(js.filter((f) => FIXTURES.some((n) => f.startsWith(`${n}-`))), [], "no fixture chunk");
  for (const f of js) {
    const text = readFileSync(join(assets, f), "utf8");
    for (const [name, marker] of Object.entries(MARKERS)) assert.ok(!text.includes(marker), `${f} carries ${name} ("${marker}")`);
  }
});
