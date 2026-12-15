# perunit (Python)

Python bindings of [perunit](https://github.com/BMGBMZZZZZ/my-project), a
power-system steady-state engine written in Rust.

**Status: pre-alpha, not published on PyPI.** The wheel holds two packages.

`perunit` is the kernel's binding. It reads a pandapower network and writes
pandapower's result tables:

```python
import pandapower.networks as pn
import perunit as pu

net = pn.case118()
pu.runpp(net)                    # AC power flow: net.res_bus, net.res_line, ...
pu.rundcpp(net)                  # DC power flow
pu.calc_sc(net, case="max", ip=True, ith=True)   # IEC 60909-0:2016: net.res_bus_sc
```

`runpp` takes `algorithm="nr"`, `"nr_damped"`, `"fdxb"` or `"fdbx"`,
`init="dc"`, `"flat"` or `"continuation"`, and `enforce_q_lims`. What it does
not model it refuses with a `NetworkError` that names the table or element.
It needs numpy only; no pandapower code runs.

`perunit_study` is a study layer on top (extra `perunit[study]`, which
brings pandapower): batch scans of scenarios against operating modes,
control loops around the power flow, short-circuit scans and pass/fail
criteria. It imports `perunit` and is run as `python -m perunit_study`.
What both do, and what they do not, is in the
[README of the repository](https://github.com/BMGBMZZZZZ/my-project#readme).

Below `runpp` sits the Newton-Raphson kernel at the level of the classic
`newtonpf(Ybus, Sbus, V0, ref, pv, pq)` of MATPOWER, PYPOWER and pandapower:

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
