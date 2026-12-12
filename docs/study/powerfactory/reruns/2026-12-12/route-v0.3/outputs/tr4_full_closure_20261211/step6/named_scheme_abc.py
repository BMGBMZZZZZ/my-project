"""Independently validate the archived Scheme 2 and 7 static asymmetrical cases."""
import csv
import hashlib
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import sys

os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["OMP_NUM_THREADS"] = "1"
import numpy as np
from scipy.optimize import least_squares, root

HERE = Path(__file__).resolve().parent
ARCHIVE = HERE.parents[1] / "tr4_archive/TR4-PF-v0.11-2026-12-11"
RERUNS = ARCHIVE / "docs/study/powerfactory/reruns/2026-12-10"
PROJ = ARCHIVE / "inputs/S7/cases_db74192/projects/tr4-typical"
S2 = RERUNS / "route-v0.11/d2_scheme2_single"
S7 = RERUNS / "route-v0.2/scheme7"
sys.path.insert(0, str(PROJ))
from mgflow import model, sc

alpha = np.exp(2j * np.pi / 3)
ABC = np.array([[1, 1, 1], [1, alpha ** 2, alpha], [1, alpha, alpha ** 2]])
SEQ = ABC.conj().T / 3
FAULTS = {
    "2ph": np.array([[0., 1., -1.]]),
    "2phg": np.array([[0., 1., 0.], [0., 0., 1.]]),
    "1ph": np.array([[1., 0., 0.]]),
}
G_BOLT = 1e6


def csv_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(enumerate(csv.DictReader(handle), 2))


def save(name, records):
    with (HERE / name).open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, list(dict.fromkeys(k for r in records for k in r)))
        writer.writeheader()
        writer.writerows(records)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def scheme2_states():
    cfg = model.load_scheme("S2", {"link35": None, "diesel": {"enabled": False}})
    for _line, state in csv_rows(S2 / "state_topology.csv"):
        m = model.build(cfg)
        source_ids = set(state["ess_online"].split("|"))
        m.sources = [s for s in m.sources if s["kind"] != "ess" or s["id"] in source_ids]
        mode = model.normal_mode(m, "island")
        for switch in ("BC35", "BC10", "GS35_2", "GS10_2"):
            mode[switch] = int(state[switch.lower()])
        m.sbus[1] = "S" + state["section"]
        for theta in sc.theta_samples(cfg):
            if "|k_pcs=" in theta["name"] or "|neg=" in theta["name"]:
                continue
            params = dict(theta, k_pcs=float(state["limit_pu"]), neg_pcs="y2", ess_units="all",
                          pv_on=False, dg=False, motors=False)
            net = sc.SeqNet(m, mode, params, False)  # assembler only
            assert set(net.buses) == set(state["buses"].split("|"))
            yield (state["state"], state["section"], state["limit_pu"], theta["name"]), net, sc.relay_points(m)


def scheme7_states():
    spec = spec_from_file_location("archived_scheme7_topology", S7 / "study_s7.py")
    study = module_from_spec(spec)
    spec.loader.exec_module(study)
    for case in study.cases():
        layout, state, grid, _tie, ess, pv, motor, dg, _anchor = case
        cfg, m, mode, live, relays = study.topology(*case)
        for theta in study.samples(cfg, grid, ess, pv, motor, dg):
            net = sc.SeqNet(m, mode, theta, False)  # assembler only
            assert set(net.buses) == live
            yield (layout, state, theta["name"]), net, relays


class PhaseSolver:
    def __init__(self, net):
        self.net = net
        self.y = sum(np.kron(y, np.outer(ABC[:, i], SEQ[i])) for i, y in enumerate(net.Y))
        self.y = self.y.astype(complex)
        self.source = np.zeros(self.y.shape[0], complex)
        self.conv = net.conv
        self.nodes = np.array([c["bus"] for c in self.conv], dtype=int)
        self.inputs = np.zeros((len(self.source), 2 * len(self.conv)), complex)
        self.adm = np.zeros(len(self.conv), complex)
        self.emf = net.th["c"] * np.exp(1j * net.ang0[self.nodes])
        self.gfm_neg = net.th.get("neg_pcs", net.th["neg"]) == "y2"
        self.gfl_neg = net.th["neg"] == "y2"
        self.limits = np.array([c["k"] * c["in"] for c in self.conv])
        for _sid, i, y1, _y2, _y0, emf in net.src_stamps:
            self.source[3*i:3*i + 3] += y1 * emf * ABC[:, 1]
        for j, cv in enumerate(self.conv):
            i = cv["bus"]
            ph = slice(3 * i, 3 * i + 3)
            self.inputs[ph, 2*j:2*j + 2] = ABC[:, 1:]
            if cv["kind"] == "gfm":
                y = 1 / cv["z"]
                self.adm[j] = y
                self.y[ph, ph] += ABC @ np.diag((0, y, y if self.gfm_neg else 0)) @ SEQ
                self.source[ph] += y * self.emf[j] * ABC[:, 1]

    def target(self, voltage, phase_rule):
        targets = np.zeros(len(self.inputs.T), complex)
        for j, cv in enumerate(self.conv):
            v0, v1, v2 = voltage[j]
            lim = self.limits[j]
            if cv["kind"] == "gfm":
                raw1 = self.adm[j] * (self.emf[j] - v1)
                raw2 = -self.adm[j] * v2 if self.gfm_neg else 0j
                i2 = clip(raw2, lim / 2)
                i1 = clip(raw1, max(lim - abs(i2), .2 * lim))
                targets[2*j:2*j+2] = i1 - raw1, i2 - raw2
            else:
                net = self.net
                pvi = net.cfg["pv_inverter"]
                i2 = clip(-pvi["y2_pu"] * cv["in"] * v2, lim / 2) if self.gfl_neg else 0j
                magnitude = abs(v1)
                ph = v1 / magnitude if magnitude > phase_rule else self.emf[j] / abs(self.emf[j])
                iq = min(net.th["k_q"] * max(pvi["v_lvrt_pu"] - magnitude, 0), cv["k"])
                id_ = min(cv["id0"], np.sqrt(max(0., cv["k"] ** 2 - iq ** 2)))
                i1 = clip(ph * cv["in"] * complex(id_, -iq), max(lim - abs(i2), .2 * lim))
                targets[2*j:2*j+2] = i1, i2
        return targets

    def solve(self, fault_bus, fault):
        n = len(self.source)
        f = self.net.ix[fault_bus]
        boundary = np.zeros((len(FAULTS[fault]), n), complex)
        boundary[:, 3*f:3*f+3] = FAULTS[fault]
        # Include the archived small finite fault resistance explicitly as
        # a branch law on fault-current unknowns, avoiding the large stamp.
        lhs = np.block([[self.y, boundary.T], [boundary, -np.eye(len(boundary)) / G_BOLT]])
        rhs = np.zeros((len(lhs), 1 + self.inputs.shape[1]), complex)
        rhs[:n, 0] = self.source
        rhs[:n, 1:] = self.inputs
        sol = np.linalg.solve(lhs, rhs)
        vo = sol[:n, 0].reshape(-1, 3)[self.nodes] @ SEQ.T
        vresponse = np.einsum("ab,nbc->nac", SEQ, sol[:n, 1:].reshape(self.net.n, 3, -1)[self.nodes])
        start = np.zeros(self.inputs.shape[1], complex).view(float)

        def residual(x, rule):
            current = x.view(complex)
            voltage = vo + vresponse @ current
            return (self.target(voltage, rule) - current).view(float)

        if not len(start):
            correction = start
            fit = 0.
            rule = .02
        else:
            fit, correction, rule = float("inf"), start, .02
            gfl = any(cv["kind"] == "gfl" for cv in self.conv)
            for candidate_rule in ((.02, 1e-7) if gfl else (.02,)):
                for guess in (start, self.target(vo, candidate_rule).view(float), correction):
                    trial = root(residual, guess, args=(candidate_rule,), method="hybr", tol=1e-10)
                    error = max(abs(residual(trial.x, candidate_rule)))
                    if error < fit:
                        fit, correction, rule = error, trial.x, candidate_rule
                    if error < 1e-8:
                        break
                if fit < 1e-8:
                    break
            if fit >= 1e-8:
                trial = least_squares(residual, correction, args=(rule,), max_nfev=120,
                                      ftol=1e-11, xtol=1e-11, gtol=1e-11)
                error = max(abs(residual(trial.x, rule)))
                if error < fit:
                    fit, correction = error, trial.x

        x = sol[:, 0] + sol[:, 1:] @ correction.view(complex)
        v = x[:n].reshape(-1, 3)
        current = FAULTS[fault].T @ x[n:] * self.net.ibase[f]
        kcl = max(abs(lhs @ x - (rhs[:, 0] + rhs[:, 1:] @ correction.view(complex))))
        return v, current, float(fit), float(kcl), rule


def clip(x, limit):
    return x if abs(x) <= limit else x * (limit / abs(x))


def relay_measure(net, v, relay):
    seq = v @ SEQ.T
    kind, *args = relay["meas"]
    if kind == "branch":
        branch, end = args
        _bid, i, j, blocks = next(b for b in net.branches if b[0] == branch)
        side = 0 if end == "f" else 1
        iobs = np.array([blk[side, :] @ seq[[i, j], order] if blk is not None else 0
                         for order, blk in enumerate(blocks)])
        node = i if side == 0 else j
    elif kind == "source":
        key, = args
        _id, node, y1, y2, y0, emf = next(src for src in net.src_stamps if src[0] == key)
        v0, v1, v2 = seq[node]
        iobs = np.array([-y0 * v0, y1 * (emf - v1), -y2 * v2])
    else:
        raise ValueError(kind)
    scaled = iobs * net.ibase[node] * 1000.
    return max(abs(ABC @ scaled)), abs(scaled[2]), 3 * abs(scaled[0])


def voltage(v, net, bus):
    node = net.ix[bus]
    phases = v[node]
    v0, _v1, v2 = SEQ @ phases
    return min(abs(phases - np.roll(phases, 1))) / np.sqrt(3), abs(v2), 3 * abs(v0)


def discrepancy(record, field, computed):
    old = record.get(field)
    return float(abs(float(old) - computed)) if old else None


def run(label, path, keys, point, fault, generators, ftable, ctable):
    frows = {}
    crows = {}
    for line, row in csv_rows(path / "faults.csv"):
        if row[fault] in FAULTS:
            key = tuple(row[k] for k in (*keys, point, fault))
            assert key not in frows
            frows[key] = (line, row)
    for line, row in csv_rows(path / "relay_measurements.csv"):
        if row[fault] in FAULTS:
            crows.setdefault(tuple(row[k] for k in (*keys, point, fault)), []).append((line, row))
    seen = set()
    for coords, net, relays in generators():
        solver = PhaseSolver(net)
        relays = {r["id"]: r for r in relays}
        for bus in net.buses:
            for fault_kind in FAULTS:
                key = (*coords, bus, fault_kind)
                if key not in frows:
                    continue
                seen.add(key)
                line, archived = frows[key]
                v, amps, error, kcl, angle_rule = solver.solve(bus, fault_kind)
                ik = float(max(abs(amps)))
                zero = float(1000 * abs(sum(amps)))
                good = error < 1e-6 and kcl < 1e-7
                base = dict(scheme=label, **dict(zip(keys, coords)), fault_bus=bus, fault=fault_kind,
                            original_fault_line=line, archived_status=archived["converged"], abc_solved=good,
                            converter_control_residual_pu=error, phase_kcl_residual_pu=kcl, pv_angle_threshold_pu=angle_rule)
                ftable.append(dict(**base, abc_ik_ka=ik, original_ik_ka=archived["ik_ka"],
                                   abs_error_ik_ka=discrepancy(archived, "ik_ka", ik),
                                   abc_3i0_a=zero, abs_error_3i0_a=discrepancy(archived, "three_i0_A", zero)))
                for ct_line, ct in crows.get(key, []):
                    r = relays[ct["relay"]]
                    i, i2, i0 = relay_measure(net, v, r)
                    ct_vpp, ct_v2, ct_u0 = voltage(v, net, ct["ct_bus"])
                    pt_vpp, pt_v2, _ = voltage(v, net, ct.get("pt_bus", ct["ct_bus"]))
                    ctable.append(dict(**base, original_ct_line=ct_line, relay=ct["relay"], ct_bus=ct["ct_bus"],
                                       pt_bus=ct.get("pt_bus", ct["ct_bus"]), abc_branch_a=i,
                                       original_branch_a=ct.get("ct_a", ct.get("i_A")), abc_branch_i2_a=i2,
                                       abc_branch_3i0_a=i0, abc_local_vpp_pu=ct_vpp, abc_local_v2_pu=ct_v2,
                                       abc_local_3u0_pu=ct_u0, abc_pt_vpp_pu=pt_vpp, abc_pt_v2_pu=pt_v2,
                                       abs_error_branch_a=discrepancy(ct, "ct_a" if label == "2" else "i_A", i),
                                       abs_error_branch_i2_a=discrepancy(ct, "i2_A", i2),
                                       abs_error_branch_3i0_a=discrepancy(ct, "three_i0_A", i0),
                                       abs_error_local_vpp_pu=discrepancy(ct, "local_vpp_pu", ct_vpp),
                                       abs_error_local_v2_pu=discrepancy(ct, "local_v2_pu", ct_v2),
                                       abs_error_local_3u0_pu=discrepancy(ct, "local_3u0_pu", ct_u0),
                                       abs_error_pt_vpp_pu=discrepancy(ct, "pt_vpp_pu", pt_vpp),
                                       abs_error_pt_v2_pu=discrepancy(ct, "pt_v2_pu", pt_v2)))
    assert seen == set(frows), sorted(frows.keys() - seen)[:12]


def summary(faults, ct, scheme):
    def top(values, field):
        rows = [r for r in values if r.get(field) is not None]
        item = max(rows, key=lambda r: r[field], default=None)
        if item is None:
            return None
        return {k: v for k, v in item.items() if k in ("scheme", "layout", "state", "sample", "fault_bus", "fault", "relay",
                                                     "original_fault_line", "original_ct_line", field)}

    faults = [r for r in faults if r["scheme"] == scheme]
    ct = [r for r in ct if r["scheme"] == scheme]
    both_faults = [r for r in faults if r["archived_status"] == "True" and r["abc_solved"]]
    both_ct = [r for r in ct if r["archived_status"] == "True" and r["abc_solved"]]
    return dict(fault_points=len(faults), ct_points=len(ct), both_fault_points=len(both_faults), both_ct_points=len(both_ct),
                archived_failure=sum(r["archived_status"] != "True" for r in faults),
                abc_failure=sum(not r["abc_solved"] for r in faults),
                abc_fallback_angle_assumption=sum(r["pv_angle_threshold_pu"] != .02 for r in faults),
                faults_over_half_amp=sum(r["abs_error_ik_ka"] > 0.0005 for r in both_faults),
                ct_over_half_amp=sum(bool(r["abs_error_branch_a"] > 0.5) for r in both_ct),
                maximum_ik_error=top(both_faults, "abs_error_ik_ka"),
                maximum_3i0_error=top(both_faults, "abs_error_3i0_a"),
                maximum_ct_error=top(both_ct, "abs_error_branch_a"),
                maximum_ct_i2_error=top(both_ct, "abs_error_branch_i2_a"),
                maximum_ct_3i0_error=top(both_ct, "abs_error_branch_3i0_a"),
                maximum_pt_vpp_error=top(both_ct, "abs_error_pt_vpp_pu"),
                maximum_pt_v2_error=top(both_ct, "abs_error_pt_v2_pu"),
                maximum_local_vpp_error=top(both_ct, "abs_error_local_vpp_pu"),
                maximum_local_v2_error=top(both_ct, "abs_error_local_v2_pu"),
                worst_phase_kcl=max(r["phase_kcl_residual_pu"] for r in faults))


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    reference = json.loads((S7 / "verification.json").read_text(encoding="utf-8"))
    # The review archive has a different protection-window script. This solve shares only physical inputs.
    same = {path: sha(PROJ / path) == expected for path, expected in reference["input_hashes"].items()}
    assert all(matches for path, matches in same.items() if path != "mgflow/protection.py")
    for _line, blob in csv_rows(RERUNS / "route-v0.2/scheme2/input_git_blobs.csv"):
        rel = blob["file"].removeprefix("source_cases/projects/tr4-typical/")
        if rel in ("schemes/S2.json", "schemes/base.json", "mgflow/model.py", "mgflow/sc.py"):
            raw = (PROJ / rel).read_bytes().replace(b"\r\n", b"\n")
            assert hashlib.sha1(f"blob {len(raw)}\0".encode("ascii") + raw).hexdigest() == blob["git_blob"], rel
    faults, ct = [], []
    run("2", S2, ("state", "section", "limit_pu", "sample"), "bus", "fault", scheme2_states, faults, ct)
    print("scheme 2", len(faults), len(ct), flush=True)
    run("7", S7, ("layout", "state", "sample"), "fault_bus", "fault_type", scheme7_states, faults, ct)
    print("scheme 7 cumulative", len(faults), len(ct), flush=True)
    save("named_scheme_asymmetric_faults.csv", faults)
    save("named_scheme_asymmetric_ct.csv", ct)
    inputs = [PROJ / key for key in ("mgflow/sc.py", "mgflow/model.py", "schemes/base.json", "schemes/S2.json", "schemes/S7.json")]
    inputs += [case / key for case in (S2, S7) for key in ("faults.csv", "relay_measurements.csv")]
    results = {"S7_historical_input_hash_match": same,
               "methods": "independent ABC augmented KCL and damped least-residual solver; archived topology and control equations shared",
               "inputs": {str(value.relative_to(ARCHIVE)): sha(value) for value in inputs},
               "schemes": {scheme: summary(faults, ct, scheme) for scheme in ("2", "7")}}
    (HERE / "named_scheme_asymmetric_summary.json").write_text(
        json.dumps(results, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results["schemes"], ensure_ascii=False))


if __name__ == "__main__":
    main()
