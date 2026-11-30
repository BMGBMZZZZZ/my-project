# Validation: the pandapower reference

perunit is correct when it agrees with pandapower. This directory holds the
script that asks pandapower, and the answers.

```bash
pip install -r validation/requirements.lock         # every package pinned
python validation/generate_reference.py            # write validation/reference/
python validation/generate_reference.py --check    # compare with the committed files; CI runs this
python validation/generate_reference.py --cases case9 case14
```

Why the answers are committed and how they are used at three levels of the
engine: [ADR-0003](../docs/adr/0003-conformance-strategy.md).

## Cases

| Case | Kind | Matrix rows | Notes |
|---|---|---:|---|
| `case9`, `case14`, `case30`, `case118`, `case300` | transmission test systems | 9 to 300 | generators, transformers with off-nominal taps, shunts |
| `case1354pegase` | European transmission snapshot | 1 354 | 259 generators, 1 082 shunts |
| `mv_oberrhein` | 20 kV distribution network | 185 | 179 buses; 6 open line switches (auxiliary buses), two 110/20 kV transformers with a 150 degree shift, two external grids |

All come from `pandapower.networks`. Every `runpp` option is spelled out in
the script (`RUNPP_OPTIONS`), so a change of pandapower's defaults cannot move
the reference unnoticed.

## Files per case

**`net.json`** is the network as `pandapower.to_json` writes it, as pure input:
result tables are cleared first, because some of pandapower's loaders run a
power flow of their own before they return a network.

**`kernel.json`** is the numeric problem at the boundary of pandapower's
Newton kernel, captured by wrapping the kernel call:

| Key | Content |
|---|---|
| `base_mva`, `n_bus` | system base, number of matrix rows |
| `ybus` | bus admittance matrix, compressed sparse column: `indptr`, `indices`, `re`, `im` |
| `sbus` | scheduled complex injection per row, per-unit: `re`, `im` |
| `v0` | start voltages pandapower used (DC start), per-unit |
| `ref`, `pv`, `pq` | rows of the reference, PV and PQ buses |
| `v` | voltages the kernel returned |
| `iterations` | Newton steps pandapower took |
| `bus_index`, `bus_lookup` | pandapower bus index of each row of `net.bus`, and the matrix row it maps to |

**`results.json`** holds every non-empty `res_*` table after `runpp`, as
`{"columns": [...], "index": [...], "data": [[...]]}`. Missing values are
`null`.

**`meta.json`** records the options, the element counts and the mismatch the
reference solution reached. It contains nothing machine-specific.

`index.json` lists the cases and the versions the reference was generated
with. Numbers are written with Python's shortest round-trip representation,
so nothing is lost in the files.

## Adding a case

Add it to `CASES` in the script, regenerate, and commit script and data
together. The loaders (`crates/perunit-testkit`, `python/tests`) pick it up
from `index.json`; every conformance test then runs on it.

## Things the reference taught us

- `pandapower.networks.mv_oberrhein()` runs a power flow before it returns. An
  input file saved straight from it carries result tables whose last digits
  depend on the environment (with or without numba), so the same script wrote
  a different `net.json` on another machine. The first CI run caught this.

- `tolerance_mva` is compared with the per-unit mismatch, not divided by the
  base power.
- The reference is solved to 1e-10 p.u.; `mv_oberrhein` cannot go much lower
  because of round-off on its 1 MVA base.
- pandapower's own kernel is entered exactly once per `runpp` for these cases;
  the script fails if that ever changes.
