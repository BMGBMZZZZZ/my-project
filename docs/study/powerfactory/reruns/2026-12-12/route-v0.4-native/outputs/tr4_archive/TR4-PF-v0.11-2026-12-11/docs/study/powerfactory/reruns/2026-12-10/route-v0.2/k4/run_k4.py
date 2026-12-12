"""T4 M21 prefault AC reconstruction and phase-limited sequence fault screening."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path

os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
import numpy as np
from scipy.optimize import least_squares, root


HERE = Path(__file__).resolve().parent
BASE = 100.0  # three-phase MVA
ROOT3 = np.sqrt(3)
A = np.exp(2j * np.pi / 3)
# Sequence ordering is positive, negative, zero.
T = np.array([[1, 1, 1], [A**2, A, 1], [A, A**2, 1]])
FAULTS = {
    "3PH": [[1, -1, 0], [0, 1, -1]],
    "LL": [[0, 1, -1]],
    "LLG": [[0, 1, 0], [0, 0, 1]],
    "LG": [[1, 0, 0]],
}
BUSES = ["BESS_LV", "BESS_HV", "PV_LV", "PV_HV", "NEW35", "LOAD35", "LOAD10_I", "LOAD10_II"]
BESS, PV = 0, 2
N = len(BUSES)
FAULT_BUSES = BUSES[4:]


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def save(path, values):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(values[0]))
        w.writeheader()
        w.writerows(values)


def idx(bus):
    # M21 closes both 35-kV ties. The four identical and equally dispatched
    # renewable branches of each type remain electrically symmetric for these faults.
    if "BESS" in bus or "PV" in bus:
        return BUSES.index(bus.split("_")[1] + "_" + bus.split("_")[-1])
    if "_35_" in bus:
        return BUSES.index("NEW35" if "NEW" in bus else "LOAD35")
    return BUSES.index("LOAD10_" + bus.split("_")[-1])


def stamp(y, i, j, z, ratio=1.0):
    adm = 1 / z
    y[i, i] += adm / abs(ratio)**2
    y[i, j] -= adm / ratio.conjugate()
    y[j, i] -= adm / ratio
    y[j, j] += adm


class Circuit:
    def __init__(self, data, sec, pf_vm, ctrl):
        self.sec = sec["section_id"]
        self.y1 = np.zeros((N, N), complex)
        self.y2 = np.zeros_like(self.y1)
        self.y0 = np.zeros_like(self.y1)
        self.load = np.zeros(N, complex)
        self.pv_p = 0.0
        self.bess_sn = self.pv_sn = 0.0
        for r in data["static_generator"]:
            p = float(sec[r["sgen_id"] + "_p_mw"]) / BASE
            if r["kind"] == "bess":
                self.bess_sn += float(r["sn_mva"]) / BASE
            else:
                self.pv_sn += float(r["sn_mva"]) / BASE
                self.pv_p += p
        self.station_z = None
        self.station_shunt = None
        for r in data["line"]:
            i, j = idx(r["from_bus"]), idx(r["to_bus"])
            km, cnt = float(r["length_km"]), float(r["parallel"])
            zb = 35**2 / BASE
            for y, seq in [(self.y1, ""), (self.y2, ""), (self.y0, "0")]:
                z = complex(float(r["r"+seq+"_ohm_per_km"]), float(r["x"+seq+"_ohm_per_km"])) * km / cnt / zb
                b2 = 1j*np.pi*50*float(r["c"+seq+"_nf_per_km"])*1e-9*km*cnt*zb
                stamp(y, i, j, z)
                y[i,i] += b2
                y[j,j] += b2
                if r["line_id"] == "LINE_STATION_I" and not seq:
                    self.station_z, self.station_shunt = z, b2
                if r["line_id"] == "LINE_STATION_I" and seq == "0":
                    self.station_z0, self.station_shunt0 = z, b2
        for r in data["transformer"]:
            tr = r["tr_id"]
            i, j = idx(r["hv_bus"]), idx(r["lv_bus"])
            sn = float(r["sn_mva"])
            rr, zz = float(r["ukr_percent"])/sn, float(r["uk_percent"])/sn
            z = (rr + 1j*np.sqrt(zz**2 - rr**2)) * BASE / 100
            tap = ctrl[tr] * float(r["tap_step_percent"]) / 100 if r["oltc"] == "1" else 0.0
            ratio = (1+tap)*np.exp(1j*np.deg2rad(float(r["phase_shift_degree"])))
            stamp(self.y1, i, j, z, ratio)
            stamp(self.y2, i, j, z, ratio.conjugate())
            assert r["vector_group"] in ("Dy11", "Yd11")
        earthing = next(r for r in data["earthing_transformer"] if r["zig_id"]=="ZIG_I")
        self.y0[4,4] += (35**2/BASE) / complex(float(earthing["seq0_total_r_ohm"]),float(earthing["seq0_total_x_ohm"]))
        for r in data["shunt"]:
            i = idx(r["bus"])
            adm = 1j * ctrl[r["cap_id"]] * float(r["q_rated_mvar"]) / BASE
            self.y1[i,i] += adm
            self.y2[i,i] += adm
        for r in data["load"]+data["motor"]:
            motor = "motor_id" in r
            k = r["motor_id"] if motor else r["load_id"]
            q_over_p = np.tan(np.arccos(float(r["cos_phi"]))) if motor else float(r["q_rated_mvar"])/float(r["p_rated_mw"])
            self.load[idx(r["bus"])] += -float(sec[k+"_p_mw"])*(1+1j*q_over_p)/BASE
        self.voltage = self.prefault(pf_vm["BUS_BESS_A_LV"])
        self.vm_error = max(abs(abs(self.voltage[idx(bus)])-vm) for bus,vm in pf_vm.items())
        self.ib_pre = (self.y1@self.voltage)[BESS]
        for i in range(N):
            adm = self.load[i].conjugate()/abs(self.voltage[i])**2
            self.y1[i,i] += adm
            self.y2[i,i] += adm

    def prefault(self, vref):
        s = -self.load.copy()
        s[PV] += self.pv_p
        def voltage(x):
            return np.r_[vref, x[:N-1] + 1j*x[N-1:]]
        def mismatch(x):
            u = voltage(x)
            diff = (u * (self.y1 @ u).conjugate() - s)[1:]
            return np.r_[diff.real, diff.imag]
        initial = np.exp(1j*np.deg2rad([0,-30,0,-30,-30,-30,0,0]))[1:]
        res = root(mismatch, np.r_[initial.real, initial.imag], tol=1e-11)
        if np.max(abs(mismatch(res.x)))>1e-8:
            raise ValueError(f"prefault mismatch {self.sec}: {res.message}")
        return voltage(res.x)

    def zero_admittance(self, f, c10_nf, ground10="isolated"):
        if f in (6, 7):
            zb = 10**2/BASE
            yc = 2j*np.pi*50*c10_nf*1e-9*zb
            if ground10 == "coil_res606":
                return yc - 1j*13/(ROOT3*10000)*zb + zb/(3*606)
            if ground10 == "res15.2":
                return yc + zb/(3*15.2)
            assert ground10 == "isolated"
            return yc
        connected = [1, 3, 4, 5]  # zero sequence blocked by all main/collector transformers
        sub = self.y0[np.ix_(connected, connected)]
        return 1 / np.linalg.inv(sub)[connected.index(f),connected.index(f)]


def linear_fault(net, f, fault, xv, neg, c10_nf, rf_ohm, ground10):
    """Fixed network; a three-variable Woodbury reduction speeds nonlinear solves."""
    N = len(net.y1)
    y = np.zeros((2*N+1, 2*N+1), complex)
    y[:N,:N], y[N:2*N,N:2*N] = net.y1, net.y2
    y[-1,-1] = net.zero_admittance(f, c10_nf, ground10)
    d = np.array(FAULTS[fault])
    vtest = np.zeros((len(d), len(y)), complex)
    vtest[:,[f,N+f,2*N]] = d@T
    assert not rf_ohm or fault == "LG"
    zf = rf_ohm*BASE/(10 if f in (6,7) else 35)**2
    full = np.block([[y, vtest.conj().T/3], [vtest, -zf*np.eye(len(d))]])
    xyz = [BESS, BESS+N, PV]
    rhs = np.eye(len(full), dtype=complex)[:, xyz]
    basis = np.linalg.solve(full, rhs)
    z = basis[xyz,:]
    e = net.voltage[BESS] + 1j*xv/net.bess_sn*net.ib_pre
    unit = np.array([1, neg], complex)*net.bess_sn/(1j*xv)
    def calculate(gain, i_pv):
        gain_adm = unit*gain
        ib = np.linalg.solve(np.eye(2)+gain_adm[:,None]*z[:2,:2],
                             gain_adm*(np.array([e,0])-z[:2,2]*i_pv))
        ans = basis @ np.r_[ib, i_pv]
        return ans, ib
    return calculate, full, d


def solve_fault(net, bus, fault, stage, neg, xv, kb, kp, c10_nf, pv_on=True, rf_ohm=0.0, ground10="isolated", observe=None):
    N = len(net.y1)
    f = getattr(net,"names",BUSES).index(bus)
    calculate, kkt, d = linear_fault(net, f, fault, xv, neg, c10_nf, rf_ohm, ground10)
    cap_b, cap_p = kb*net.bess_sn, kp*net.pv_sn
    p = net.pv_p
    v0 = net.voltage[PV]
    pf_frame = v0/abs(v0)
    def pv_injection(v):
        if not pv_on or p==0:
            return 0j
        # Frozen prefault positive-sequence angle; bounded P at low voltage.
        iq = min(cap_p, max(0, 2*(abs(v0)-abs(v))*net.pv_sn))
        ip = min(np.sqrt(max(0,cap_p**2-iq**2)), p/max(abs(v),0.01))
        return pf_frame*(ip-1j*iq)
    def evaluate(x):
        gain = x[0]
        ipv = complex(x[1],x[2])
        ans, ib = calculate(gain, ipv)
        imax = max(abs(T[:,:2]@ib))
        diff = ipv-pv_injection(ans[PV])
        return np.array([min(1-gain, (cap_b-imax)/cap_b), diff.real, diff.imag])
    # Unbounded root finds the closed endpoint g=1 in the unsaturated regime.
    start = [0.45, p, -0.4 if p else 0]
    for initial in [start, [1,0,0], [1,p,0], [0.15,0,-cap_p], [0.85,p,-0.3]]:
        sol = root(evaluate, initial, tol=1e-10)
        if max(abs(evaluate(sol.x)))<1e-8 and 0<sol.x[0]<=1+1e-8:
            break
    else:
        sol = least_squares(evaluate, np.clip(start,[1e-8,-2,-2],[1,2,2]),
                            bounds=([1e-8,-3,-3],[1.0000001,3,3]), gtol=1e-13, ftol=1e-13, xtol=1e-13)
    residual = max(abs(evaluate(sol.x)))
    gain, ipr, ipi = sol.x
    ipv = complex(ipr,ipi)
    ans, ib = calculate(gain, ipv)
    if residual>1e-7 or not 0<gain<=1+1e-7:
        raise ValueError(f"unresolved {net.sec} {bus} {fault} {xv} {kb} {neg}: {sol.x} {residual}")
    rhs = np.zeros(len(ans),complex)
    rhs[[BESS, BESS+N, PV]] = [*ib,ipv]
    kcl = max(abs(kkt@ans-rhs))
    ibase = BASE/(ROOT3*(10 if f in (6,7) else 35))
    ifault = d.T@ans[2*N+1:]*ibase
    ufault = T@ans[[f,N+f,2*N]]
    imin = min(abs(ifault)[np.any(d!=0,axis=0)])
    line0_new = 0j
    line0_load = 0j
    if f in (4,5):
        connected = [1,3,4,5]
        zi = np.linalg.inv(net.y0[np.ix_(connected,connected)])[:,connected.index(f)]
        u0 = zi*ans[2*N]/zi[connected.index(f)]
        line0_new = (u0[2]-u0[3])/net.station_z0 + net.station_shunt0*u0[2]
        line0_load = (u0[3]-u0[2])/net.station_z0 + net.station_shunt0*u0[3]
    def station_phases(a, b, i0):
        seqs=[(ans[offset+a]-ans[offset+b])/net.station_z + net.station_shunt*ans[offset+a] for offset in (0,N)]
        return abs(T@np.array([*seqs,i0]))*BASE/(ROOT3*35)
    line_new, line_load = station_phases(4,5,line0_new), station_phases(5,4,line0_load)
    def min_line_voltage(vpos,vneg):
        phase=T@np.array([vpos,vneg,0])
        return min(abs(phase-np.roll(phase,1)))/ROOT3
    boundary_err = max(abs(d@ufault - rf_ohm*BASE/(10 if f in (6,7) else 35)**2*ans[2*N+1:]))
    if observe is not None:
        observe(ans)
    return dict(section=net.sec, fault_bus=bus, fault=fault, stage=stage, neg_strategy="admittance_0.5" if neg else "suppress",
                xv_pu=xv,bess_limit_pu=kb,pv_limit_pu=kp,c10_nf_per_phase=c10_nf,pv_policy="available" if pv_on else "blocked",
                rf_ohm=rf_ohm,ground10=ground10,line_i_3i0_new_to_load_ka=3*abs(line0_new)*BASE/(ROOT3*35),
                line_ii_3i0_new_to_load_ka=3*abs(line0_new)*BASE/(ROOT3*35),
                line_i_3i0_angle_deg=np.angle(line0_new,deg=True),
                line_i_new_end_max_phase_ka=max(line_new),line_i_load_end_max_phase_ka=max(line_load),
                line_i_load_end_3i0_ka=3*abs(line0_load)*BASE/(ROOT3*35),
                bess_min_line_voltage_pu=min_line_voltage(ans[BESS],ans[BESS+N]),
                pv_min_line_voltage_pu=min_line_voltage(ans[PV],ans[PV+N]),
                ia_ka=abs(ifault[0]),ib_ka=abs(ifault[1]),ic_ka=abs(ifault[2]),ik_min_faulted_phase_ka=imin,
                ik_max_phase_ka=max(abs(ifault)),i_earth_ka=abs(sum(ifault)),u1_fault_pu=abs(ans[f]),
                bess_i1_pu=abs(ib[0])/net.bess_sn,bess_i2_pu=abs(ib[1])/net.bess_sn,
                bess_max_phase_pu=max(abs(T[:,:2]@ib))/net.bess_sn,pv_i1_pu=abs(ipv)/net.pv_sn,
                v1_bess_pu=abs(ans[BESS]),v2_bess_pu=abs(ans[BESS+N]),v1_pv_pu=abs(ans[PV]),
                kcl_residual_pu=kcl, fault_boundary_residual_pu=boundary_err,
                control_residual_pu=residual,gain=gain)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo",type=Path,default=HERE.parents[2]/"TR4_T4_my-project")
    parser.add_argument("--out",type=Path,default=HERE)
    args = parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    study = args.repo/"docs/study/results"
    hand = study/"pf_handover/T4"
    x = study/"pf_exports/T4"
    files = []
    def read(path):
        files.append(path)
        return rows(path)
    data = {name:read(hand/"build"/(name+".csv")) for name in
            ["load","motor","line","transformer","static_generator","earthing_transformer","shunt"]}
    mode = next(r for r in read(hand/"modes.csv") if r["mode_id"]=="T4-M21")
    assert all(mode[j]=="1" for j in ["SW_TIE_NEW_35","SW_TIE_LOAD_35","SW_ZIG_I"])
    assert all(mode[j]=="0" for j in ["SW_TIE_LOAD_10","SW_ZIG_II","SW_PCC_MINE_35","SW_PCC_NEW_35"])
    assert all(v=="1" for j,v in mode.items() if j.startswith(("SW_LINE","SW_LOAD","SW_MOTOR","SW_TR_MAIN")))
    selected = [r for r in read(hand/"sections.csv") if r["state"]=="I" and not any(float(r[g+"_p_mw"]) for g in ["GEN_A","GEN_B"])]
    assert len(selected)==8
    def prefault_rows(filename):
        return [r for r in read(x/filename) if r["event_id"]=="NONE" and r["mode_id"]=="T4-M21"]
    ctrlrows=prefault_rows("pkg2_controls.csv")
    vmrows=prefault_rows("pkg2_bus.csv")
    cases=prefault_rows("pkg2_cases.csv")
    base, sensitive, pref, snapshots, grounding = [],[],[],[],[]
    for section in selected:
        sid=section["section_id"]
        for kind in ("BESS","PV"):
            assert len({section[f"{kind}_{k}_p_mw"] for k in "ABCD"})==1
        assert next(r["converged"] for r in cases if r["section_id"]==sid)=="1"
        ctrl={r["element_id"]:float(r["value"]) for r in ctrlrows if r["section_id"]==sid}
        vm={r["bus_id"]:float(r["vm_pu"]) for r in vmrows if r["section_id"]==sid and r["vm_pu"]!="NA"}
        net=Circuit(data, section, vm, ctrl)
        print(sid,net.vm_error,flush=True)
        for bus,pf in vm.items():
            v=net.voltage[idx(bus)]
            pref.append(dict(section=sid,bus=bus,pf_vm_pu=pf,reconstructed_vm_pu=abs(v),
                             reconstructed_angle_deg=np.angle(v,deg=True),delta_vm_pu=abs(v)-pf))
        snapshots.append(dict(section=sid,pv_total_mw=net.pv_p*BASE,bess_actual_mw=(net.voltage[BESS]*net.ib_pre.conjugate()).real*BASE,
                              bess_actual_mvar=(net.voltage[BESS]*net.ib_pre.conjugate()).imag*BASE,
                              load_total_mw=sum(net.load.real)*BASE,max_pf_vm_error_pu=net.vm_error))
        for bus in FAULT_BUSES:
            for fault in FAULTS:
                for stage,kb,kp in [("short",1.5,1.2),("sustained",1.1,1.1)]:
                    for neg in [0,0.5]:
                        pars=(net,bus,fault,stage,neg)
                        # 13-A assumed capacitive earth-fault current per 10-kV section.
                        nf=13/(ROOT3*10000*2*np.pi*50)*1e9
                        base.append(solve_fault(*pars,0.1,kb,kp,nf))
                        # One-at-a-time stress cases; no claim to a global minimum over joint uncertainties.
                        settings=[(v,kb,kp,nf,True) for v in (0.05,0.2)]
                        settings += [(0.1,b,kp,nf,True) for b in ((1.2,2.0,3.0) if stage=="short" else (1.0,1.2))]
                        if net.pv_p:
                            settings += [(0.1,kb,kp,nf,False)]
                            if stage=="short":
                                settings += [(0.1,kb,pvc,nf,True) for pvc in (1.1,1.5)]
                        if bus.startswith("LOAD10") and fault in ("LG","LLG"):
                            settings += [(0.1,kb,kp,c,True) for c in (500,8000)]
                        if fault == "LG":
                            schemes = ["isolated","coil_res606","res15.2"] if bus.startswith("LOAD10") else ["isolated"]
                            for scheme in schemes:
                                for rf in np.r_[0.0,np.geomspace(1.0,1e4,25)]:
                                    trial=solve_fault(*pars,0.1,kb,kp,nf,rf_ohm=float(rf),ground10=scheme)
                                    grounding.append({key:trial[key] for key in (
                                        "section","fault_bus","stage","neg_strategy","ground10","rf_ohm","i_earth_ka",
                                        "line_i_3i0_new_to_load_ka","line_ii_3i0_new_to_load_ka","line_i_3i0_angle_deg",
                                        "bess_max_phase_pu","bess_limit_pu","pv_i1_pu","pv_limit_pu","kcl_residual_pu",
                                        "fault_boundary_residual_pu","control_residual_pu")})
                                    if not rf and scheme=="isolated":
                                        assert abs(trial["i_earth_ka"] - base[-1]["i_earth_ka"]) < 1e-9
                        for setting in settings:
                            sensitive.append(solve_fault(*pars,*setting))
    for name,table in [("grounding_rf",grounding),("prefault_v",pref),("sections",snapshots),("faults",base),("sensitivity",sensitive)]:
        save(args.out/(name+".csv"),table)
    envelope=[]
    for group in ("all","S006_only","PV_positive"):
        sel=[r for r in base if group=="all" or (r["section"]=="S006")== (group=="S006_only")]
        for bus in FAULT_BUSES:
            for fault in FAULTS:
                for stage in ("short","sustained"):
                    for policy in ("suppress","admittance_0.5"):
                        sub=[r for r in sel if (r["fault_bus"],r["fault"],r["stage"],r["neg_strategy"])==(bus,fault,stage,policy)]
                        low=min(sub,key=lambda r:r["ik_min_faulted_phase_ka"])
                        envelope.append(dict(group=group,bus=bus,fault=fault,stage=stage,neg_strategy=policy,
                                             n_sections=len(sub),min_section=low["section"],min_faulted_phase_ka=low["ik_min_faulted_phase_ka"],
                                             max_phase_across_sections_ka=max(r["ik_max_phase_ka"] for r in sub)))
    save(args.out/"envelope.csv",envelope)
    s006=[r for r in base if r["section"]=="S006" and r["neg_strategy"]=="admittance_0.5"]
    checks=[]
    for r in s006:
        if r["fault_bus"]=="NEW35" and r["fault"]=="3PH":
            estimate=4*25.2*r["bess_limit_pu"]/(ROOT3*35)
            name="S006_35kV_3PH_"+r["stage"]
        elif r["fault_bus"]=="LOAD10_I" and r["fault"]=="LG" and r["stage"]=="sustained":
            vm=next(pt["pf_vm_pu"] for pt in pref if pt["section"]=="S006" and pt["bus"]=="BUS_LOAD_10_I")
            estimate=0.013*vm
            name="S006_10kV_C0_LG"
        else:
            continue
        relative=(r["ia_ka"]-estimate)/estimate
        assert abs(relative)<0.001
        checks.append(dict(test=name,estimate_ka=estimate,result_ka=r["ia_ka"],relative_diff=relative,tolerance=0.001))
    save(args.out/"handcheck.csv",checks)
    total=base+sensitive+grounding
    verification=dict(n_baseline=len(base),n_sensitivity=len(sensitive),n_grounding=len(grounding),n_sections=len(selected),prefault_points=len(pref),
                      max_vm_error_pu=max(r["max_pf_vm_error_pu"] for r in snapshots),max_kcl_residual_pu=max(r["kcl_residual_pu"] for r in total),
                      max_fault_residual_pu=max(r["fault_boundary_residual_pu"] for r in total),
                      max_control_residual_pu=max(r["control_residual_pu"] for r in total),
                      max_excess_bess_pu=max(0,max(r["bess_max_phase_pu"]-r["bess_limit_pu"] for r in total)),
                      max_excess_pv_pu=max(0,max(r["pv_i1_pu"]-r["pv_limit_pu"] for r in total)),
                      inputs_sha256={p.relative_to(args.repo).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in files})
    assert verification["max_vm_error_pu"] < 0.002
    assert all(verification[k]<1e-6 for k in ("max_kcl_residual_pu","max_fault_residual_pu","max_control_residual_pu","max_excess_bess_pu","max_excess_pv_pu"))
    (args.out/"verification.json").write_text(json.dumps(verification,indent=2),encoding="utf-8")
    print(json.dumps({k:v for k,v in verification.items() if k!="inputs_sha256"},indent=2))


if __name__ == "__main__":
    main()
