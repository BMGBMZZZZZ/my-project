// Shared between run.mjs (Node) and index.html (browser): loads the module,
// solves reference cases and compares the result with pandapower's.
// No dependencies, no build step.

export const VM_TOLERANCE_PU = 1e-6;
export const VA_TOLERANCE_DEGREE = 1e-4;
export const NEWTON = { tolerancePu: 1e-8, maxIterations: 10 };

/** Compiles and instantiates the module with an empty import object. */
export async function instantiate(bytes) {
  const module = await WebAssembly.compile(bytes);
  const imports = WebAssembly.Module.imports(module);
  if (imports.length !== 0) {
    throw new Error(`the module asks its host for ${JSON.stringify(imports)}`);
  }
  const instance = await WebAssembly.instantiate(module, {});
  return { instance, imports };
}

/**
 * Solves one case `repeat` times inside the module.
 * `kernel` is the parsed kernel.json of a reference case.
 */
export function solve(instance, kernel, repeat, now) {
  const ex = instance.exports;
  const n = kernel.n_bus;
  const nnz = kernel.ybus.indices.length;
  const buffers = [];
  // Views are created right before use: growing the memory detaches old ones.
  const put = (ArrayType, values) => {
    const bytes = values.length * ArrayType.BYTES_PER_ELEMENT;
    const ptr = ex.pu_alloc(bytes);
    if (ptr === 0) throw new Error("allocation inside the module failed");
    new ArrayType(ex.memory.buffer, ptr, values.length).set(values);
    buffers.push([ptr, bytes]);
    return ptr;
  };

  const busType = new Uint8Array(n).fill(2);
  for (const bus of kernel.ref) busType[bus] = 0;
  for (const bus of kernel.pv) busType[bus] = 1;

  const colPtr = put(Uint32Array, kernel.ybus.indptr);
  const rowIdx = put(Uint32Array, kernel.ybus.indices);
  const yRe = put(Float64Array, kernel.ybus.re);
  const yIm = put(Float64Array, kernel.ybus.im);
  const sRe = put(Float64Array, kernel.sbus.re);
  const sIm = put(Float64Array, kernel.sbus.im);
  const types = put(Uint8Array, busType);
  const vRe = put(Float64Array, kernel.v0.re);
  const vIm = put(Float64Array, kernel.v0.im);

  const start = now();
  const steps = ex.pu_newton(
    n, nnz, colPtr, rowIdx, yRe, yIm, sRe, sIm, types, vRe, vIm,
    NEWTON.tolerancePu, NEWTON.maxIterations, repeat,
  );
  const ms = now() - start;

  const re = Array.from(new Float64Array(ex.memory.buffer, vRe, n));
  const im = Array.from(new Float64Array(ex.memory.buffer, vIm, n));
  for (const [ptr, bytes] of buffers) ex.pu_free(ptr, bytes);
  return { steps, re, im, ms };
}

/** Largest magnitude (p.u.) and angle (degree) deviation from the reference. */
export function deviation(re, im, ref) {
  let vm = 0;
  let va = 0;
  for (let i = 0; i < re.length; i++) {
    const dvm = Math.abs(Math.hypot(re[i], im[i]) - Math.hypot(ref.re[i], ref.im[i]));
    // angle of v / v_ref, wrapped to (-180, 180]
    const cross = im[i] * ref.re[i] - re[i] * ref.im[i];
    const dot = re[i] * ref.re[i] + im[i] * ref.im[i];
    const dva = Math.abs(Math.atan2(cross, dot)) * 180 / Math.PI;
    if (!(dvm <= vm)) vm = dvm;
    if (!(dva <= va)) va = dva;
  }
  return { vm, va };
}

/**
 * Runs every case. `loadKernel(name)` returns the parsed kernel.json.
 *
 * Timing is done over batches of calls, because browsers round
 * `performance.now()` to 0.1 ms. `cold` is one call from JavaScript: copying
 * the problem into the module, structure analysis and one solve. `warm` is the
 * extra time per additional solve with the same solver object.
 */
export async function runAll(instance, names, loadKernel, now) {
  // Milliseconds per call of `solve(.., repeat)`: fastest of five batches.
  const perCall = (kernel, repeat) => {
    let batch = 1;
    let last;
    for (;;) {
      const start = now();
      for (let i = 0; i < batch; i++) last = solve(instance, kernel, repeat, now);
      if (now() - start >= 25 || batch >= 8192) break;
      batch *= 2;
    }
    let best = Infinity;
    for (let k = 0; k < 5; k++) {
      const start = now();
      for (let i = 0; i < batch; i++) last = solve(instance, kernel, repeat, now);
      best = Math.min(best, (now() - start) / batch);
    }
    return { ms: best, last };
  };

  const rows = [];
  for (const name of names) {
    const kernel = await loadKernel(name);
    const extra = 20;
    const cold = perCall(kernel, 1);
    const many = perCall(kernel, 1 + extra);
    const dev = deviation(cold.last.re, cold.last.im, kernel.v);
    rows.push({
      name,
      buses: kernel.n_bus,
      steps: cold.last.steps,
      coldUs: cold.ms * 1e3,
      warmUs: Math.max(0, many.ms - cold.ms) * 1e3 / extra,
      vm: dev.vm,
      va: dev.va,
      ok: cold.last.steps >= 0 && dev.vm < VM_TOLERANCE_PU && dev.va < VA_TOLERANCE_DEGREE,
    });
  }
  return rows;
}

export function markdown(rows) {
  const lines = [
    "| case | buses | steps | cold (us) | warm (us) | max dVm (p.u.) | max dVa (deg) | agrees |",
    "|---|---:|---:|---:|---:|---:|---:|:---:|",
  ];
  for (const r of rows) {
    lines.push(
      `| ${r.name} | ${r.buses} | ${r.steps} | ${r.coldUs.toFixed(1)} | ${r.warmUs.toFixed(1)} ` +
        `| ${r.vm.toExponential(1)} | ${r.va.toExponential(1)} | ${r.ok ? "yes" : "NO"} |`,
    );
  }
  return lines.join("\n");
}
