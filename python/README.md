# perunit (Python)

Python bindings of [perunit](https://github.com/BMGBMZZZZZ/my-project), a
power-system steady-state engine written in Rust.

**Status: pre-alpha.** What there is, all of it on pandapower networks:

| Function | What it does |
|---|---|
| `runpp(net)` | AC power flow; writes `net.res_*` as `pandapower.runpp` does |
| `rundcpp(net)` | DC power flow |
| `calc_sc(net)` | short-circuit currents by IEC 60909-0:2016, for three-phase and unbalanced faults |
| `calc_fault(net)` | faults from the operating point that the power flow finds, with converters whose current is limited; also in an island that converters alone supply |
| `newton_pf(...)` | the Newton-Raphson kernel, at the level of `newtonpf(Ybus, Sbus, V0, ref, pv, pq)` of MATPOWER, PYPOWER and pandapower |
| `create_earthing(net, ...)` | adds an earthing transformer or the earthing of a generator's neutral, for which pandapower has no table |
| `create_converter(net, ...)` | says what a converter does in a fault: its limit, the impedance it holds its voltage behind or the voltage support it gives, the negative sequence |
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

A fault in an island that a battery forms. Its converter is the external
grid of the power flow:

```python
import pandapower as pp
import perunit as pu

net = pp.create_empty_network()
a, b = pp.create_bus(net, 10.0), pp.create_bus(net, 10.0)
pp.create_ext_grid(net, a)
pp.create_load(net, a, p_mw=2.0, q_mvar=0.5)
pp.create_line_from_parameters(net, a, b, 2.0, r_ohm_per_km=0.2, x_ohm_per_km=0.1, c_nf_per_km=0.0, max_i_ka=0.4)
pu.create_converter(net, 0, "ext_grid", control="grid_forming", sn_mva=5.0, k=1.5, x1_pu=0.1)
pu.calc_fault(net, b, branch_results=True)
print(net.res_bus_fault.ikss_ka[b])        # 0.4291 kA, of 0.4330 that the converter gives at its limit
```

The [report](https://github.com/BMGBMZZZZZ/my-project/blob/main/docs/reports/K4.md)
works this example by hand and says what the method does not cover.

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
