#!/usr/bin/env node
// Runs the wasm kernel in Node against the pandapower reference cases.
//
//   cargo build --release --target wasm32-unknown-unknown -p perunit-wasm-smoke
//   node experiments/wasm-smoke/run.mjs
//
// Exits non-zero if the module needs host imports or any case disagrees.
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";

import { instantiate, markdown, runAll } from "./harness.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "../..");
const wasmPath =
  process.argv[2] ?? path.join(root, "target/wasm32-unknown-unknown/release/perunit_wasm_smoke.wasm");
const reference = path.join(root, "validation/reference");

const bytes = await readFile(wasmPath);
const { instance } = await instantiate(bytes);
const index = JSON.parse(await readFile(path.join(reference, "index.json"), "utf8"));
const loadKernel = async (name) =>
  JSON.parse(await readFile(path.join(reference, name, "kernel.json"), "utf8"));

const rows = await runAll(instance, index.cases, loadKernel, () => performance.now());

console.log(`Node ${process.version} (${process.arch}), V8 ${process.versions.v8}`);
console.log(
  `module: ${bytes.length} bytes, ${gzipSync(bytes, { level: 9 }).length} bytes gzipped, 0 imports\n`,
);
console.log(markdown(rows));
if (!rows.every((row) => row.ok)) {
  console.error("\nat least one case does not agree with pandapower");
  process.exit(1);
}
