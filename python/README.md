# perunit (Python)

Python bindings of [perunit](https://github.com/BMGBMZZZZZ/my-project), a
power-system steady-state engine written in Rust.

**Status: pre-alpha.** Today the package exposes the Newton-Raphson kernel at
the level of the classic `newtonpf(Ybus, Sbus, V0, ref, pv, pq)` of MATPOWER,
PYPOWER and pandapower. Reading a pandapower network directly
(`perunit.runpp(net)`) is the next milestone.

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
