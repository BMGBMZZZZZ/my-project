# Experiment: the solver kernel in WebAssembly

- Date: 2026-11-29
- Status: concluded

## Question

The API layer lists WebAssembly as an option, and one candidate direction is
a zero-install browser lab. Both stand or fall with one fact: does the core
(`perunit-numeric` + `perunit-solve` with the faer backend) compile to
`wasm32-unknown-unknown`, and does the result run and give right answers?
Compiling is not enough: a module can build and still ask its host for
threads, clocks or random numbers that a browser will not provide.

## Method

`src/lib.rs` wraps the Newton kernel in three C-ABI functions (`pu_alloc`,
`pu_free`, `pu_newton`) without wasm-bindgen or generated JavaScript, so the
module's import list shows exactly what the kernel needs from its host.
`harness.mjs` loads the module with an **empty** import object, copies each
pandapower reference case into its memory, solves, and compares the voltages
with pandapower's using the project's conformance thresholds. `run.mjs` does
this in Node, `run_browser.mjs` in headless Chromium through Playwright.

```text
cargo build --release --target wasm32-unknown-unknown -p perunit-wasm-smoke
node experiments/wasm-smoke/run.mjs            # also: cargo xtask wasm-run
node experiments/wasm-smoke/run_browser.mjs    # optional, needs Playwright
```

## Results

Module: 102 012 bytes, 38 418 bytes gzipped, **no imports**; exports are its
memory and the three functions.

Same host as the native measurements (Intel Xeon @ 2.10 GHz, shared VM),
microseconds, fastest of five batches. `cold` is one call from JavaScript
including copying the problem into the module; `warm` is the time per further
solve with the same solver object.

| case | buses | steps | Node 22 cold | Node 22 warm | Chromium 158 cold | Chromium 158 warm | native warm |
|---|---:|---:|---:|---:|---:|---:|---:|
| case9 | 9 | 3 | 20.6 | 13.0 | 37.8 | 10.8 | 8.0 |
| case14 | 14 | 3 | 31.8 | 18.0 | 26.4 | 17.1 | 12.4 |
| case30 | 30 | 3 | 63.7 | 47.0 | 60.7 | 46.7 | 32.3 |
| case118 | 118 | 3 | 340.7 | 153.2 | 325.0 | 138.1 | 105.5 |
| case300 | 300 | 4 | 1 857.3 | 1 536.8 | 1 868.7 | 1 461.6 | 1 252.0 |
| case1354pegase | 1 354 | 5 | 13 359.7 | 8 845.8 | 9 650.0 | 8 487.5 | 7 278.2 |
| mv_oberrhein | 185 | 4 | 626.8 | 488.6 | 559.4 | 397.0 | 287.8 |

All fourteen runs agree with pandapower; the deviations are those of the
native build (at most 4.8e-10 p.u. and 4.5e-8 degree).

## Conclusion

1. **Feasible, with no caveats found.** The kernel needs nothing from its
   host. faer is built without its `rayon` feature, which is what keeps
   threads out of the picture.
2. **1.2 to 1.7 times the native time** for a warm solve; a 1 354-bus power
   flow takes about 9 ms in a browser tab.
3. **Small enough to ship:** 38 kB gzipped for the kernel. File-format readers
   and the compile layer will add to that.
4. CI builds the module and runs it in Node on every push (`cargo xtask
   wasm-run`), so the kernel cannot quietly lose this property.

## Not covered

- The KLU backend on this target (it would need a C compiler that targets
  WebAssembly).
- A real browser API (wasm-bindgen, typed arrays in and out, a worker). This
  probe's interface is deliberately minimal and will not be kept.
- Safari and Firefox.
- Whether a browser lab is worth building. tellegen already offers in-browser
  AC power flow on local files; see the roadmap.
