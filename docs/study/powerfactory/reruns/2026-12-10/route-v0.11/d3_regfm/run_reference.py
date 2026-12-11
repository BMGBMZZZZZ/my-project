"""正序降阶参照，用于验证构网控制方程、限流和低电压计时边界。"""
import argparse
from dataclasses import dataclass
from itertools import product
import math
from pathlib import Path
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from study_io import write_csv, write_json

P0, Q0 = 0.1, 0.
XL, MP, MQ = 0.1, 0.04, 0.05
F0, S_MVA, V_KV = 50., 100.8, 35.
T_P = T_Q = 0.02
I_SS, U_TRIP, T_TRIP = 1.0, 0.3, 2.0
FAULT_START, FAULT_CLEAR = 0.5, 2.0
E_INITIAL = 1+1j*XL*P0


@dataclass(frozen=True)
class Case:
    mode: str
    scenario: str
    h: float
    current_limit: float = 1.5


def constant_power_terminal(e, p, q):
    b = abs(e)**2 - 2*XL*q
    radicand = b*b - 4*XL**2*(p*p+q*q)
    if radicand < 0:
        raise ValueError("No high-voltage constant-power solution")
    u2 = (b+math.sqrt(radicand))/2
    return (u2 + XL*q - 1j*XL*p)/e.conjugate()


def terminal(case, t, emf):
    if case.scenario == "load_step":
        return constant_power_terminal(emf, P0+0.02*(t >= FAULT_START), Q0)
    if case.scenario == "cleared_fault" and FAULT_START <= t < FAULT_CLEAR:
        return 0j
    if case.scenario == "sustained_limit" and FAULT_START <= t < 3.1:
        return 0.55+0j
    if case.scenario == "sustained_deep_sag" and FAULT_START <= t:
        return 0j
    return 1+0j


def circuit(case, t, state, trip):
    theta, _, _, _, q, _, _ = state
    emf = (abs(E_INITIAL)+MQ*(Q0-q))*np.exp(1j*theta)
    v = terminal(case,t,emf)
    request = (emf-v)/(1j*XL)
    if abs(v) < 0.85:
        current = request*min(1.,case.current_limit/max(1e-9,abs(request)))
    else:
        axis = v/abs(v)
        dq = request/axis
        d = np.clip(dq.real,-I_SS,I_SS)
        q_room = math.sqrt(max(0,I_SS**2-d*d))
        current = axis*complex(d,np.clip(dq.imag,-q_room,q_room))
    if trip:
        current = 0j
    return v,current,v*current.conjugate(),abs(request)


def equations(case,t,state,trip):
    _, swing, washout, p, q, pll, pll_int = state
    v, _, power, _ = circuit(case,t,state,trip)
    error = (v*np.exp(-1j*pll)).imag/max(abs(v),0.05)
    f_pll = np.clip(0.265*error+pll_int,-0.2,0.2)
    w = np.clip(swing,-0.05,0.05)
    p_input = power.real if case.scenario == "load_step" else p
    d_w = (P0-p_input-w/MP-100*(w-washout))/(2*case.h)
    if (swing >= 0.05 and d_w > 0) or (swing <= -0.05 and d_w < 0):
        d_w = 0
    if case.mode == "A1":
        w, d_w = MP*(P0-p_input),0
    update_pll = case.mode == "B1" and abs(v) >= 0.05
    deriv = np.array([2*math.pi*F0*w, d_w, 50*(w-washout),
                      (power.real-p)/T_P,(power.imag-q)/T_Q,
                      2*math.pi*F0*f_pll if update_pll else 0.,2.65*error if update_pll else 0.])
    return deriv,w


def simulate(case,dt=0.001):
    angle = math.atan2(E_INITIAL.imag,E_INITIAL.real)
    state = np.array([angle,0.,0.,P0,Q0,0.,0.])
    reset_ticks, trip = 0, False
    rows = []
    for step in range(round(10/dt)+1):
        t = step*dt
        v, i, s, requested = circuit(case,t,state,trip)
        reset_ticks = reset_ticks+1 if abs(v) < U_TRIP else 0
        if (reset_ticks-1)*dt >= T_TRIP-1e-12:
            trip = True
            v,i,s,requested = circuit(case,t,state,trip)
        deriv,w = equations(case,t,state,trip)
        if step % 5 == 0:
            rows.append(dict(mode=case.mode, scenario=case.scenario, h_s=case.h, imax_pu=case.current_limit,
                             time_s=round(t,6), terminal_pu=abs(v), current_pu=abs(i), requested_i_pu=requested,
                             freq_hz=F0*(1+w), p_pu=s.real, q_pu=s.imag, tilt_rad=state[0],
                             vsm_rocof_hz_per_s=F0*deriv[1], trip=trip))
        f = lambda time, x: equations(case,time,x,trip)[0]
        # Use the left limit at a step endpoint, so the next sample carries the event.
        k1=deriv
        k2=f(t+dt/2,state+dt*k1/2)
        k3=f(t+dt/2,state+dt*k2/2)
        k4=f(t+dt-1e-10,state+dt*k3)
        state += (dt/6)*(k1+2*k2+2*k3+k4)
    return rows


def evaluate(case, rows):
    result = dict(mode=case.mode,scenario=case.scenario,h_s=case.h,imax_pu=case.current_limit)
    scenario = case.scenario
    if scenario == "no_event":
        span = max(abs(r["freq_hz"]-50) + abs(r["p_pu"]-P0) + abs(r["terminal_pu"]-1) for r in rows)
        result.update(max_combined_deviation=span, accepted=span < 1e-8)
    elif scenario == "load_step":
        event = next(r for r in rows if r["time_s"] == FAULT_START)
        expected = -F0*0.02/(2*case.h) if case.mode == "B1" else None
        measured = event["vsm_rocof_hz_per_s"] if expected is not None else None
        steady = rows[-1]["freq_hz"]
        expected_steady = F0*(1-MP*0.02)
        result.update(rocof_hz_per_s=measured, expected_rocof_hz_per_s=expected,
                      final_frequency_hz=steady, expected_steady_hz=expected_steady,
                      accepted=abs(steady-expected_steady)<0.002 and
                      (expected is None or abs(measured/expected-1)<=0.05))
    elif scenario == "cleared_fault":
        plateau = [r["current_pu"] for r in rows if FAULT_START <= r["time_s"] < FAULT_CLEAR]
        measured_ka = min(plateau)*S_MVA/(math.sqrt(3)*V_KV)
        target = 2.494 if case.current_limit == 1.5 else 1.829
        post = [r for r in rows if r["time_s"] >= FAULT_CLEAR]
        frequency_recovered = [abs(r["freq_hz"]-50)<=0.5 for r in post]
        last_frequency_bad = max((i for i,ok in enumerate(frequency_recovered) if not ok), default=-1)
        frequency_recovery = (post[last_frequency_bad+1]["time_s"]-FAULT_CLEAR
                              if last_frequency_bad+1<len(post) and
                              post[-1]["time_s"]-post[last_frequency_bad+1]["time_s"]>=0.5 else None)
        power_recovered = [abs(r["p_pu"]-P0)<=0.02 for r in post]
        last_bad = max((i for i,(f,p) in enumerate(zip(frequency_recovered,power_recovered)) if not (f and p)),default=-1)
        recovery = (post[last_bad+1]["time_s"]-FAULT_CLEAR if last_bad+1<len(post) and
                    post[-1]["time_s"]-post[last_bad+1]["time_s"]>=0.5 else None)
        result.update(plateau_ka=measured_ka, target_ka=target, deviation_pct=100*(measured_ka/target-1),
                      recovers_after_s=recovery,frequency_within_0p5_after_s=frequency_recovery,tripped=any(r["trip"] for r in rows),
                      accepted=abs(measured_ka/target-1)<=0.02 and recovery is not None
                      and not any(r["trip"] for r in rows))
    elif scenario == "sustained_limit":
        interval = [r for r in rows if FAULT_START <= r["time_s"] < 3.1]
        sustained = interval[-1]["time_s"]-interval[0]["time_s"]
        result.update(duration_s=sustained, terminal_v_pu=min(r["terminal_pu"] for r in interval),
                      min_current_pu=min(r["current_pu"] for r in interval), tripped=any(r["trip"] for r in rows),
                      accepted=sustained>2 and min(r["current_pu"] for r in interval)>1
                      and not any(r["trip"] for r in rows))
    else:
        trip_at = next((r["time_s"] for r in rows if r["trip"]),None)
        result.update(trip_delay_s=trip_at-FAULT_START if trip_at else None,
                      accepted=trip_at is not None and abs(trip_at-FAULT_START-T_TRIP)<0.006)
    return result


def draw(rows,output):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(2,2,figsize=(11,6),layout="constrained")
    sections = (("cleared_fault","current_pu","1.5 s zero-voltage fault","Current (p.u.)"),
                ("cleared_fault","freq_hz","Frequency and recovery","Frequency (Hz)"),
                ("load_step","freq_hz","Island active load increased by 0.02 p.u.","Frequency (Hz)"),
                ("sustained_limit","current_pu","Sustained limiting at 0.55 p.u.","Current (p.u.)"))
    for ax,(scenario,quantity,title,label) in zip(axes.flat,sections):
        for mode,color in (("A1","#146488"),("B1","#a4542d")):
            selected = [r for r in rows if (r["scenario"],r["mode"],r["h_s"],r["imax_pu"]) == (scenario,mode,2.,1.5)]
            ax.plot([r["time_s"] for r in selected],[r[quantity] for r in selected],color=color,label=mode)
        ax.set(title=title,xlabel="Time (s)",ylabel=label)
        ax.grid(alpha=0.2)
        ax.legend(frameon=False)
    fig.savefig(output/"reference_curves.png",dpi=160)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=HERE)
    args = parser.parse_args()
    rows,audit = [],[]
    main_cases = [Case(mode,event,2.) for mode,event in product(
        ("A1","B1"),("no_event","load_step","cleared_fault","sustained_limit","sustained_deep_sag"))]
    cases = main_cases + [Case(mode,"cleared_fault",2.,1.1) for mode in ("A1","B1")]
    cases += [Case("B1",event,h) for h,event in product((0.5,5.),("load_step","cleared_fault"))]
    for case in cases:
        values = simulate(case)
        result = evaluate(case,values)
        audit.append({k:v.item() if isinstance(v,np.generic) else v for k,v in result.items()})
        rows.extend(values)
    write_csv(args.output/"reference_traces.csv",rows)
    write_json(args.output/"reference_checks.json",dict(
        provenance="positive_sequence_reference",cases=audit,passing=sum(r["accepted"] for r in audit)))
    draw(rows,args.output)
    print([(r["mode"],r["scenario"],r["h_s"],r["imax_pu"],r["accepted"]) for r in audit])


if __name__ == "__main__":
    main()
