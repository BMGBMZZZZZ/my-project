# perunit (Python)

Python bindings of [perunit](https://github.com/BMGBMZZZZZ/my-project), a
power-system steady-state engine written in Rust.

**Status: pre-alpha.** What there is, all of it on pandapower networks:

| Function | What it does |
|---|---|
| `runpp(net)` | AC power flow; writes `net.res_*` as `pandapower.runpp` does |
| `rundcpp(net)` | DC power flow |
| `calc_sc(net)` | short-circuit currents by IEC 60909-0:2016, for three-phase and unbalanced faults |
| `newton_pf(...)` | the Newton-Raphson kernel, at the level of `newtonpf(Ybus, Sbus, V0, ref, pv, pq)` of MATPOWER, PYPOWER and pandapower |
| `create_earthing(net, ...)` | adds an earthing transformer or the earthing of a generator's neutral, for which pandapower has no table |
| `schema()` | the tables and columns that are read |

```python
import pandapower.networks as pn
import perunit as pu

net = pn.create_cigre_network_mv()
pu.runpp(net)                                              # net.res_bus, net.res_line, ...
pu.calc_sc(net, case="max", ip=True, ith=True, tk_s=0.5)   # net.res_bus_sc
```

By default a negative `i0_percent` of a transformer and voltage-dependent
loads are read as the physics has them and not as pandapower does; see the
docstring of `runpp`. Where results differ from pandapower's, and why, is in
the project's reports (`docs/reports/`).

The kernel by itself:

```python
import numpy as np
import pandapower as pp
import pandapower.networks as pn
import perunit as pu

net = pn.case118()
pp.runpp(net)                              # pandapower assembles Ybus and Sbus
k = net._ppc["internal"]

vm = np.abs(k["V"])                        # setpoints at reference and PV buses,
vm[k["pq"]] = 1.0                          # 1.0 p.u. everywhere else,
v0 = vm * np.exp(1j * np.angle(k["V"][k["ref"][0]]))   # all at the reference angle

res = pu.newton_pf(k["Ybus"], k["Sbus"], v0, k["ref"], k["pv"], k["pq"])
print(res.converged, res.iterations, abs(res.v - k["V"]).max())
```

Build from source, in a virtualenv:

```bash
pip install maturin
maturin develop --release
```
