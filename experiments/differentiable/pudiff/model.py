"""pandapower's element models as JAX functions of pandapower's own columns.

:func:`from_pandapower` splits a network into what stays fixed (which bus an
element is at, what is in service, the kind of tap changer) and what can be
differentiated: the numeric columns of the element tables, in their own
units. :meth:`Model.solve` maps those columns to bus voltages,
:meth:`Model.results` maps columns and voltages to flows and losses. Both
are differentiable, so ``jax.grad`` of anything computed from them gives the
derivative with respect to every column of every element at once.

The element models repeat those of perunit's compile layer (which follow
pandapower 3.5.6); `test_pudiff.py` checks them against `pandapower.runpp`.
"""

from __future__ import annotations

from dataclasses import dataclass

import jax
import jax.numpy as jnp
import numpy as np

import perunit

from . import adjoint, jax_op

#: The columns that can be differentiated, per table.
COLUMNS = {
    "line": ["length_km", "r_ohm_per_km", "x_ohm_per_km", "c_nf_per_km", "g_us_per_km"],
    "trafo": ["sn_mva", "vn_hv_kv", "vn_lv_kv", "vk_percent", "vkr_percent", "pfe_kw", "i0_percent",
              "shift_degree", "tap_pos", "tap_step_percent"],
    "load": ["p_mw", "q_mvar", "scaling"],
    "sgen": ["p_mw", "q_mvar", "scaling"],
    "gen": ["p_mw", "vm_pu", "scaling"],
    "ext_grid": ["vm_pu", "va_degree"],
    "shunt": ["p_mw", "q_mvar", "step"],
}


@dataclass
class Model:
    structure: adjoint.Structure
    #: The differentiable columns, as ``params[table][column]``: one value per
    #: element in service, in table order.
    params: dict
    #: Row labels of the elements behind every entry of ``params[table]``.
    index: dict
    bus_index: np.ndarray
    _static: dict
    _power_flow: object

    def assemble(self, params):
        """What the power flow is given: ``(g, b, p, q, vm_set, va_ref)``."""
        st, n = self._static, self.structure.n
        (lff, lft, ltf, ltt), (tff, tft, ttf, ttt) = self._blocks(params)
        shunt = st["shunt"]
        sh = params["shunt"]
        y_shunt = (sh["p_mw"] - 1j * sh["q_mvar"]) * sh["step"] * shunt["scale"]
        y = jnp.concatenate([lff, lft, ltf, ltt, tff, tft, ttf, ttt, y_shunt])

        s = jnp.zeros(n, dtype=complex)
        load, sgen, gen = params["load"], params["sgen"], params["gen"]
        s = s.at[st["load"]["bus"]].add(-(load["p_mw"] + 1j * load["q_mvar"]) * load["scaling"])
        s = s.at[st["sgen"]["bus"]].add((sgen["p_mw"] + 1j * sgen["q_mvar"]) * sgen["scaling"])
        s = s.at[st["gen"]["bus"]].add(gen["p_mw"] * gen["scaling"])
        s = s / st["sn_mva"]

        vm_set = jnp.ones(n).at[st["gen"]["bus"]].set(gen["vm_pu"])
        vm_set = vm_set.at[st["ext_grid"]["bus"]].set(params["ext_grid"]["vm_pu"])
        va_ref = jnp.zeros(n).at[st["ext_grid"]["bus"]].set(jnp.deg2rad(params["ext_grid"]["va_degree"]))
        return y.real, y.imag, s.real, s.imag, vm_set, va_ref

    def solve(self, params):
        """Voltage magnitudes (p.u.) and angles (radians) of the buses in service."""
        return self._power_flow(*self.assemble(params))

    def results(self, params, vm, va):
        """Flows, losses and loadings in pandapower's units and signs."""
        st = self._static
        v = vm * jnp.exp(1j * va)
        out = {"vm_pu": vm, "va_degree": jnp.rad2deg(va)}
        total = 0.0
        for name, block in zip(("line", "trafo"), self._blocks(params)):
            f, t = st[name]["from"], st[name]["to"]
            yff, yft, ytf, ytt = block
            i_from = yff * v[f] + yft * v[t]
            i_to = ytf * v[f] + ytt * v[t]
            s_from = v[f] * jnp.conj(i_from) * st["sn_mva"]
            s_to = v[t] * jnp.conj(i_to) * st["sn_mva"]
            i_from_ka = jnp.abs(i_from) * st["sn_mva"] / (np.sqrt(3) * st["vn_kv"][f])
            i_to_ka = jnp.abs(i_to) * st["sn_mva"] / (np.sqrt(3) * st["vn_kv"][t])
            sides = ("from", "to") if name == "line" else ("hv", "lv")
            out[name] = {
                f"p_{sides[0]}_mw": s_from.real, f"q_{sides[0]}_mvar": s_from.imag,
                f"p_{sides[1]}_mw": s_to.real, f"q_{sides[1]}_mvar": s_to.imag,
                "pl_mw": s_from.real + s_to.real, "ql_mvar": s_from.imag + s_to.imag,
                f"i_{sides[0]}_ka": i_from_ka, f"i_{sides[1]}_ka": i_to_ka,
            }
            if name == "line":
                out[name]["loading_percent"] = jnp.maximum(i_from_ka, i_to_ka) / st["line"]["rating_ka"] * 100.0
            else:
                tr = params["trafo"]
                s_max = np.sqrt(3) * jnp.maximum(i_from_ka * tr["vn_hv_kv"], i_to_ka * tr["vn_lv_kv"])
                out[name]["loading_percent"] = s_max / (tr["sn_mva"] * st["trafo"]["rating_factor"]) * 100.0
            total = total + jnp.sum(s_from.real + s_to.real)
        out["losses_mw"] = total
        return out

    def _blocks(self, params):
        """The admittances ``(Yff, Yft, Ytf, Ytt)`` of lines and of transformers, per unit."""
        st = self._static
        sn, f_hz = st["sn_mva"], st["f_hz"]

        ln, line = st["line"], params["line"]
        base_z = ln["vn_from"] ** 2 / sn
        length = line["length_km"]
        z = (line["r_ohm_per_km"] + 1j * line["x_ohm_per_km"]) * length / ln["parallel"] / base_z
        ys = 1.0 / z
        half = (line["g_us_per_km"] * 1e-6 + 1j * 2 * np.pi * f_hz * line["c_nf_per_km"] * 1e-9) * (
            length * ln["parallel"] * base_z / 2.0
        )
        lines = (ys + half, -ys, -ys, ys + half)

        tr, t = st["trafo"], params["trafo"]
        # A ratio tap changer moves the rated voltage of its winding.
        factor = 1.0 + tr["tapped"] * (t["tap_pos"] - tr["tap_neutral"]) * t["tap_step_percent"] / 100.0
        vn_hv = t["vn_hv_kv"] * jnp.where(tr["tap_at_hv"], factor, 1.0)
        vn_lv = t["vn_lv_kv"] * jnp.where(tr["tap_at_hv"], 1.0, factor)
        ratio = (vn_hv / vn_lv) * (tr["vn_lv_bus"] / tr["vn_hv_bus"])
        k = (vn_lv / tr["vn_lv_bus"]) ** 2 * sn / t["sn_mva"]
        z_abs = t["vk_percent"] / 100.0 * k
        r = t["vkr_percent"] / 100.0 * k
        z = (r + 1j * _sqrt(z_abs**2 - r**2)) / tr["parallel"]
        base_r = tr["vn_lv_bus"] ** 2 / sn
        pfe = t["pfe_kw"] * 1e-3
        g = pfe / t["vn_lv_kv"] ** 2 * base_r
        b = _sqrt((t["i0_percent"] / 100.0 * t["sn_mva"]) ** 2 - pfe**2) * base_r / t["vn_lv_kv"] ** 2
        ym = (g - 1j * b) * tr["parallel"] / (vn_lv / t["vn_lv_kv"]) ** 2
        # T equivalent, half the impedance on either side of the magnetising
        # branch, as a pi section; written so that ym = 0 needs no special case.
        za = zb = z / 2.0
        d = za + zb + za * zb * ym
        ys, y_from, y_to = 1.0 / d, zb * ym / d, za * ym / d
        tap = ratio * jnp.exp(1j * jnp.deg2rad(t["shift_degree"]))
        trafos = ((ys + y_from) / ratio**2, -ys / jnp.conj(tap), -ys / tap, ys + y_to)
        return lines, trafos


def _sqrt(x):
    """Square root that is 0, with derivative 0, where its argument is not positive."""
    positive = x > 0
    return jnp.where(positive, jnp.sqrt(jnp.where(positive, x, 1.0)), 0.0)


def from_pandapower(net, *, tolerance_pu: float = 1e-10, start: str = "base", warm_start: bool = False) -> Model:
    """Builds the model of a network that ``perunit.runpp`` accepts.

    ``start="base"``: every solve starts from the solution of the network as
    it is given, which a vector group of 150 degrees needs. ``"flat"``: from
    1 p.u. at the reference angle. ``warm_start``: from the solve before."""
    import copy

    solved = copy.deepcopy(net)
    perunit.runpp(solved)  # refuses, by name, what is not modelled
    if start not in ("base", "flat"):
        raise ValueError(f'start has to be "base" or "flat", not {start!r}')
    base = solved.res_bus.vm_pu.to_numpy() * np.exp(1j * np.deg2rad(solved.res_bus.va_degree.to_numpy()))
    if not net.bus.in_service.all():
        raise NotImplementedError("buses out of service are not handled by this prototype")
    # perunit models more than this prototype does (since M2): what the
    # prototype's own element models lack is refused here, not left out.
    beyond = [name for name in ("switch", "trafo3w", "impedance", "ward", "xward", "storage", "motor", "dcline")
              if name in net and len(net[name])]
    shares = [c for c in ("const_z_p_percent", "const_z_q_percent", "const_i_p_percent", "const_i_q_percent")
              if c in net.load.columns and (net.load[c].fillna(0.0) != 0.0).any()]
    if beyond or shares:
        raise NotImplementedError(
            "not handled by this prototype: " + ", ".join(beyond + (["voltage-dependent loads"] if shares else []))
        )
    bus_index = net.bus.index.to_numpy()
    row = {int(label): position for position, label in enumerate(bus_index)}
    rows_of = lambda labels: np.array([row[int(label)] for label in labels], dtype=np.int64)  # noqa: E731
    vn = net.bus.vn_kv.to_numpy(dtype=float)
    n, sn = len(bus_index), float(net.sn_mva)

    def column(frame, name, default):
        if name not in frame.columns:
            return np.full(len(frame), default, dtype=float)
        return frame[name].astype(float).fillna(default).to_numpy()

    params, index, static = {}, {}, {"sn_mva": sn, "f_hz": float(net.f_hz), "vn_kv": vn}
    tables = {name: net[name][net[name].in_service.astype(bool)] for name in COLUMNS}
    defaults = {"scaling": 1.0, "step": 1.0, "g_us_per_km": 0.0, "shift_degree": 0.0, "tap_pos": 0.0,
                "tap_step_percent": 0.0, "va_degree": 0.0, "p_mw": 0.0}
    for name, columns in COLUMNS.items():
        frame = tables[name]
        index[name] = frame.index.to_numpy()
        params[name] = {c: jnp.asarray(column(frame, c, defaults.get(c, np.nan))) for c in columns}

    line, trafo = tables["line"], tables["trafo"]
    lf, lt = rows_of(line.from_bus), rows_of(line.to_bus)
    static["line"] = {
        "from": lf, "to": lt, "vn_from": vn[lf], "parallel": column(line, "parallel", 1.0),
        "rating_ka": column(line, "max_i_ka", np.nan) * column(line, "df", 1.0) * column(line, "parallel", 1.0),
    }
    tf, tt = rows_of(trafo.hv_bus), rows_of(trafo.lv_bus)
    kind = trafo["tap_changer_type"] if "tap_changer_type" in trafo.columns else [None] * len(trafo)
    side = trafo["tap_side"] if "tap_side" in trafo.columns else [None] * len(trafo)
    tapped = np.array([k == "Ratio" for k in kind], dtype=float) * np.isfinite(column(trafo, "tap_pos", np.nan))
    static["trafo"] = {
        "from": tf, "to": tt, "vn_hv_bus": vn[tf], "vn_lv_bus": vn[tt], "parallel": column(trafo, "parallel", 1.0),
        "tapped": tapped * np.isfinite(column(trafo, "tap_neutral", np.nan)),
        "tap_neutral": column(trafo, "tap_neutral", 0.0), "tap_at_hv": np.array([s != "lv" for s in side]),
        "rating_factor": column(trafo, "df", 1.0) * column(trafo, "parallel", 1.0),
    }
    shunt = tables["shunt"]
    sb = rows_of(shunt.bus)
    vn_shunt = column(shunt, "vn_kv", np.nan)
    vn_shunt = np.where(np.isfinite(vn_shunt), vn_shunt, vn[sb])
    static["shunt"] = {"bus": sb, "scale": (vn[sb] / vn_shunt) ** 2 / sn}
    for name in ("load", "sgen", "gen", "ext_grid"):
        static[name] = {"bus": rows_of(tables[name].bus)}

    gen = tables["gen"]
    slack = gen["slack"].astype(bool).to_numpy() if "slack" in gen.columns else np.zeros(len(gen), dtype=bool)
    ref = np.unique(np.concatenate([static["ext_grid"]["bus"], static["gen"]["bus"][slack]]))
    pv = np.setdiff1d(np.unique(static["gen"]["bus"]), ref)
    pq = np.setdiff1d(np.arange(n), np.concatenate([ref, pv]))
    entries_r = np.concatenate([lf, lf, lt, lt, tf, tf, tt, tt, sb])
    entries_c = np.concatenate([lf, lt, lf, lt, tf, tt, tf, tt, sb])
    structure = adjoint.Structure(n, entries_r, entries_c, ref, pv, pq)
    return Model(
        structure, params, index, bus_index, static,
        jax_op.power_flow(structure, tolerance_pu=tolerance_pu, start=base if start == "base" else None,
                          warm_start=warm_start),
    )


__all__ = ["COLUMNS", "Model", "from_pandapower", "jax"]
