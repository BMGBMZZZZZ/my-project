"""pandapower's copies of MATPOWER cases against the originals.

For every MATPOWER case file in a directory: solve it with MATPOWER's branch
model (written out here from the formulas of the MATPOWER manual) and perunit's
Newton kernel; solve pandapower's library network of the same name with
pandapower; compare the voltages. Then, in a copy of pandapower's network, put
every tap changer at the bus that is the from-bus of its branch in the
MATPOWER file, and compare again. Then replace every negative `i0_percent`,
which pandapower's converter writes for the line charging of a branch between
two voltage levels and its power flow treats as inductive, by capacitive
shunts of half the charging at either end, and compare a third time.

Usage:  python upstream_cases.py DIRECTORY_WITH_M_FILES > results/upstream_cases.md

The case files are not part of this repository; they are in the MATPOWER
distribution, https://github.com/MATPOWER/matpower/tree/master/data, under the
licences stated there. They are read as numbers, not executed.
"""

from __future__ import annotations

import copy
import re
import sys
import warnings
from pathlib import Path

import numpy as np
import scipy.sparse as sp

warnings.filterwarnings("ignore")

import pandapower as pp  # noqa: E402
import pandapower.networks as pn  # noqa: E402

import perunit  # noqa: E402

PANDAPOWER_NAME = {"case_ACTIVSg200": "case_illinois200"}


def matrix(text: str, name: str) -> np.ndarray:
    body = re.search(r"mpc\." + name + r"\s*=\s*\[(.*?)\];", text, re.S).group(1)
    rows = [[float(x) for x in row.split()] for row in body.replace("\n", ";").split(";") if row.strip()]
    width = min(len(row) for row in rows)
    return np.array([row[:width] for row in rows])


def solve_matpower(path: Path) -> dict:
    """Bus numbers, voltages and branch table of the case, solved as MATPOWER
    models it (no reactive limits, as `runpf` by default)."""
    text = re.sub(r"%[^\n]*", "", path.read_text())
    base = float(re.search(r"mpc\.baseMVA\s*=\s*([\d.eE+-]+)", text).group(1))
    bus, gen, branch = matrix(text, "bus"), matrix(text, "gen"), matrix(text, "branch")
    live = bus[:, 1] != 4
    row = {int(number): i for i, number in enumerate(bus[live, 0])}
    n = len(row)
    kept = bus[live]
    on = (branch[:, 10] > 0) & np.array([int(f) in row and int(t) in row for f, t in branch[:, :2]])
    b = branch[on]
    f = np.array([row[int(x)] for x in b[:, 0]])
    t = np.array([row[int(x)] for x in b[:, 1]])
    ys = 1.0 / (b[:, 2] + 1j * b[:, 3])
    tap = np.where(b[:, 8] == 0, 1.0, b[:, 8]) * np.exp(1j * np.pi / 180.0 * b[:, 9])
    ytt = ys + 1j * b[:, 4] / 2.0
    yff = ytt / (tap * np.conj(tap))
    yft, ytf = -ys / np.conj(tap), -ys / tap
    ybus = sp.csc_matrix((np.r_[yff, yft, ytf, ytt], (np.r_[f, f, t, t], np.r_[f, t, f, t])), shape=(n, n))
    ybus = (ybus + sp.diags((kept[:, 4] + 1j * kept[:, 5]) / base)).tocsc()
    sbus = -(kept[:, 2] + 1j * kept[:, 3]) / base
    stored = kept[:, 7] * np.exp(1j * np.pi / 180.0 * kept[:, 8])
    v0 = stored.copy()
    controlled = np.zeros(n, dtype=bool)
    for g in gen[gen[:, 7] > 0]:
        if int(g[0]) not in row:
            continue
        i = row[int(g[0])]
        sbus[i] += (g[1] + 1j * g[2]) / base
        v0[i] = g[5] * np.exp(1j * np.angle(v0[i]))
        controlled[i] = True
    ref = np.flatnonzero(kept[:, 1] == 3)
    pv = np.flatnonzero((kept[:, 1] == 2) & controlled)
    pq = np.setdiff1d(np.arange(n), np.r_[ref, pv])
    result = None
    for start in (v0, np.where(controlled, np.abs(v0), 1.0).astype(complex)):
        try:
            result = perunit.newton_pf(ybus, sbus, start, ref, pv, pq, tolerance_pu=1e-8, max_iterations=30)
        except (ValueError, perunit.SolverError):
            continue
        if result.converged:
            break
    converged = bool(result is not None and result.converged)
    return {"numbers": kept[:, 0].astype(int), "live": live, "v": result.v if converged else None, "converged": converged,
            "stored_vm": kept[:, 7], "branch": branch, "all_numbers": bus[:, 0].astype(int)}


def pandapower_voltages(net) -> np.ndarray | None:
    try:
        pp.runpp(net)
    except Exception:  # noqa: BLE001
        return None
    return net.res_bus.vm_pu.to_numpy()


def at_the_from_bus(net, case: dict) -> tuple[object, int, int]:
    """A copy of ``net`` with every tap changer at the bus that is the from-bus
    of the transformer's branch in the MATPOWER file; nothing else is touched.
    Returns the copy with the number of off-nominal tap changers and how many
    of them had to move."""
    position = {int(number): i for i, number in enumerate(case["all_numbers"])}
    index_of = dict(enumerate(net.bus.index))
    branches = [(index_of[position[int(b[0])]], index_of[position[int(b[1])]]) for b in case["branch"]
                if int(b[0]) in position and int(b[1]) in position]
    used = np.zeros(len(branches), dtype=bool)
    fixed = copy.deepcopy(net)
    off_nominal = moved = 0
    for i, t in net.trafo.iterrows():
        pair = {int(t.hv_bus), int(t.lv_bus)}
        match = next((k for k, (a, b) in enumerate(branches) if not used[k] and {a, b} == pair), None)
        if match is None:
            continue
        used[match] = True
        from_bus = branches[match][0]
        side = "hv" if from_bus == int(t.hv_bus) else "lv"
        stepped = np.isfinite(t.tap_pos) and np.isfinite(t.tap_neutral) and t.tap_pos != t.tap_neutral
        if stepped:
            off_nominal += 1
            moved += t.tap_side != side
        fixed.trafo.at[i, "tap_side"] = side
    return fixed, off_nominal, moved


def charging_as_shunts(net) -> tuple[object, int]:
    """A copy of ``net`` in which every transformer with a negative no-load
    current has none, and capacitive shunts of half that charging at either
    end instead. Returns it with the number of transformers changed."""
    changed_net = copy.deepcopy(net)
    changed = 0
    for i, t in net.trafo.iterrows():
        if t.i0_percent < 0:
            charging = -(t.i0_percent / 100.0) * t.sn_mva
            for bus, rated in ((t.hv_bus, t.vn_hv_kv), (t.lv_bus, t.vn_lv_kv)):
                pp.create_shunt(changed_net, int(bus), q_mvar=-charging / 2.0, p_mw=0.0, vn_kv=float(rated))
            changed_net.trafo.at[i, "i0_percent"] = 0.0
            changed += 1
    return changed_net, changed


def compare(path: Path) -> str:
    name = path.stem
    function = getattr(pn, PANDAPOWER_NAME.get(name, name), None)
    if function is None:
        return f"| {name} | not in pandapower's library | | | | | | | |"
    if re.search(r"mpc\.branch\(:", path.read_text()):
        return f"| {name} | skipped: the file converts units in code, which is not executed here | | | | | | | |"
    case = solve_matpower(path)
    if not case["converged"]:
        return f"| {name} | {len(case['numbers'])} | did not converge here | | | | | | |"
    vm = np.abs(case["v"])
    net = function()
    if len(net.bus) != len(case["all_numbers"]):
        return f"| {name} | {len(case['numbers'])} | {vm.min():.3f} to {vm.max():.3f} | | bus count differs: {len(net.bus)} | | | | |"
    shipped = pandapower_voltages(copy.deepcopy(net))
    taps_net, off_nominal, moved = at_the_from_bus(net, case)
    taps = pandapower_voltages(taps_net)
    charging_net, negative = charging_as_shunts(taps_net)
    charging = pandapower_voltages(charging_net) if negative else taps

    def against(values: np.ndarray | None, detail: bool = True) -> str:
        if values is None:
            return "does not converge"
        values = values[case["live"]]
        ok = np.isfinite(values)
        outside = int(((values[ok] < 0.8) | (values[ok] > 1.2)).sum())
        difference = f"{np.abs(values[ok] - vm[ok]).max():.1e}"
        return f"{np.nanmin(values):.3f} to {np.nanmax(values):.3f}, {outside} outside; {difference}" if detail else difference

    outside = int(((vm < 0.8) | (vm > 1.2)).sum())
    return (f"| {name} | {len(case['numbers'])} | {vm.min():.3f} to {vm.max():.3f}, {outside} outside | "
            f"{np.abs(vm - case['stored_vm']).max():.0e} | {against(shipped)} | {moved} of {off_nominal} | "
            f"{against(taps, False)} | {negative} of {len(net.trafo)} | {against(charging, False)} |")


if __name__ == "__main__":
    files = sorted(Path(sys.argv[1]).glob("*.m"), key=lambda p: p.stat().st_size)
    print(f"pandapower {pp.__version__}. Voltage magnitudes in p.u.; \"outside\" counts buses outside 0.8 to 1.2 p.u.; "
          "a difference is the largest difference in voltage magnitude over all buses, against the MATPOWER solution of the second column.\n")
    print("| case | buses | MATPOWER file solved with MATPOWER's branch model and perunit's kernel | its difference from the voltages stored in the file | "
          "pandapower's library network as shipped; difference | off-nominal tap changers not at MATPOWER's from-bus | "
          "difference after moving them there | transformers with a negative i0_percent | "
          "difference after also modelling those as line charging |")
    print("|---|---:|---|---:|---|---:|---:|---:|---:|")
    for path in files:
        try:
            print(compare(path), flush=True)
        except Exception as err:  # noqa: BLE001
            print(f"| {path.stem} | failed here: {type(err).__name__}: {str(err)[:80]} | | | | | | | |", flush=True)
