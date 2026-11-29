# Benchmarks

Two kinds live here.

**Criterion benches** (`benches/*.rs`) track the kernel over time:

```bash
cargo bench --bench newton --bench sparse_lu                  # faer backend
cargo bench --features klu --bench newton --bench sparse_lu   # faer and KLU
cargo xtask bench                                             # quick mode, plus the feasibility tables
```

- `newton`: the whole Newton kernel on each reference case, `cold` (build the
  solver, solve once) and `warm` (solve with an existing solver).
- `sparse_lu`: analysis, factorization and solve on the Newton Jacobian of
  each case.

**Comparisons with other tools** (`benches/python/`):

```bash
pip install -r benches/python/requirements.txt
(cd python && maturin develop --release)
python benches/python/kernel_compare.py --json benches/results/kernel_compare.json
```

`kernel_compare.py` times one kernel call of pandapower, lightsim2grid and
perunit on identical inputs. It compares kernels. It is not an end-to-end or
batch benchmark; that one is owed by M3 and will add Power Grid Model.

`benches/results/` is scratch space and is not committed. Numbers that matter
go into a report under `docs/reports/`.

## Rules for any number that leaves this directory

1. State the hardware, the OS, and the version of everything involved.
2. Give the command that reproduces it.
3. Say what was measured and what was not (kernel or end to end, cold or
   warm, one thread or many).
4. Report the cases where perunit is slower.
5. Verify the result before timing it: a benchmark of a wrong answer is not a
   benchmark. The scripts here check against pandapower first.
6. Shared machines are noisy. The scripts take the fastest of repeated
   batches; say so, and do not quote differences smaller than the noise.
