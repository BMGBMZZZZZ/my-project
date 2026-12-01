#!/usr/bin/env node
// Runs the same check as run.mjs inside headless Chromium, through Playwright.
// Optional: needs `playwright` to be resolvable and a Chromium it can launch.
//
//   node experiments/wasm-smoke/run_browser.mjs
import { createReadStream, existsSync } from "node:fs";
import http from "node:http";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "../..");
const routes = [
  ["/perunit_wasm_smoke.wasm", path.join(root, "target/wasm32-unknown-unknown/release/perunit_wasm_smoke.wasm")],
  ["/reference/", path.join(root, "validation/reference") + path.sep],
  ["/", here + path.sep],
];
const types = { ".html": "text/html", ".mjs": "text/javascript", ".json": "application/json", ".wasm": "application/wasm" };

const server = http.createServer((req, res) => {
  const url = decodeURIComponent(new URL(req.url, "http://localhost").pathname);
  const route = routes.find(([prefix]) => (prefix.endsWith("/") ? url.startsWith(prefix) : url === prefix));
  const [prefix, target] = route;
  const file = path.normalize(prefix.endsWith("/") ? path.join(target, url.slice(prefix.length) || "index.html") : target);
  if (!file.startsWith(prefix.endsWith("/") ? target : path.dirname(target)) || !existsSync(file)) {
    res.writeHead(404).end();
    return;
  }
  res.writeHead(200, { "content-type": types[path.extname(file)] ?? "application/octet-stream" });
  createReadStream(file).pipe(res);
});
await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
const { port } = server.address();

const { chromium } = createRequire(import.meta.url)("playwright");
const browser = await chromium.launch();
try {
  const page = await browser.newPage();
  await page.goto(`http://127.0.0.1:${port}/index.html`);
  await page.waitForFunction(() => window.result !== undefined, null, { timeout: 120_000 });
  const result = await page.evaluate(() => window.result);
  console.log(`Chromium ${browser.version()} (headless)`);
  if (result.error) throw new Error(result.error);
  console.log(`module: ${result.bytes} bytes\n`);
  console.log(result.markdown);
  if (!result.ok) process.exitCode = 1;
} finally {
  await browser.close();
  server.close();
}
