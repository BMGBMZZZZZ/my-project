"""The network of the TR4 study's topology T4 as it was built in PowerFactory.

``build_net()`` reads the tables of the hand-over from which the
PowerFactory model was made (``docs/study/results/pf_handover/T4``) and
returns a pandapower net; ``apply_state`` puts it into the state of a row of
a PowerFactory export: the operating mode, the event, what protection and
operator do after it, and which generators run. ``read_export`` reads such
an export.

``island`` puts it into an operating section of the islanded mode T4-M21,
in which converters alone supply it, with what they do in a fault.

Nothing here calculates, and nothing needs the repository the network came
from.
"""

import csv
import functools
import math
from pathlib import Path

import pandapower as pp
import pandas as pd

import perunit

STUDY = Path(__file__).parents[2] / "docs" / "study"
HANDOVER = STUDY / "results" / "pf_handover" / "T4"
RERUN = STUDY / "powerfactory/reruns/2026-12-10/route-v0.2/interlock/short_circuit_20261210_173456_197617/exports"
K4 = STUDY / "powerfactory/reruns/2026-12-10/route-v0.2"
TIE_10KV = "SW_TIE_LOAD_10"
NOTHING = ("-", "NA", "")


def rows(path):
    with open(path, encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def names(text, separator=None):
    return [] if text in NOTHING else [part for part in text.split(separator) if part]


def read_export(path):
    """The rows by IEC 60909-0:2016 of an export; "NA" is NaN."""
    table = pd.read_csv(path, keep_default_na=False)
    table = table[table["method"] == "IEC60909-2016"].reset_index(drop=True)
    for column in ("ik_ka", "ip_ka", "i3i0_ka"):
        table[column] = pd.to_numeric(table[column], errors="coerce")
    return table


def build_net(directory=HANDOVER):
    """The network with every element present and every switch where the hand-over has it.

    ``net["at"]`` gives the table and the row of every identifier of the
    hand-over, ``net["handover"]`` what :func:`apply_state` reads. Switches
    between buses and at the ends of lines and transformers are rows of
    ``net.switch``; the breaker of a device with one terminal is the
    ``in_service`` of that device, and the ``closed`` of an earthing
    transformer.
    """
    table = {path.stem: rows(path) for path in sorted((directory / "build").glob("*.csv"))}
    net = pp.create_empty_network(name="TR4 T4", f_hz=50.0, sn_mva=100.0)
    bus = {r["bus_id"]: int(pp.create_bus(net, float(r["vn_kv"]), name=r["bus_id"])) for r in table["bus"]}
    at = {name: ("bus", index) for name, index in bus.items()}

    for r in table["line"]:
        at[r["line_id"]] = "line", int(pp.create_line_from_parameters(
            net, bus[r["from_bus"]], bus[r["to_bus"]], float(r["length_km"]), name=r["line_id"], parallel=int(r["parallel"]),
            r_ohm_per_km=float(r["r_ohm_per_km"]), x_ohm_per_km=float(r["x_ohm_per_km"]), c_nf_per_km=float(r["c_nf_per_km"]),
            r0_ohm_per_km=float(r["r0_ohm_per_km"]), x0_ohm_per_km=float(r["x0_ohm_per_km"]), c0_nf_per_km=float(r["c0_nf_per_km"]),
            max_i_ka=float(r["rated_current_ka"]), endtemp_degree=float(r["sc_end_temperature_c"]),
        ))  # fmt: skip
    for r in table["transformer"]:
        # every star point is isolated, so no zero-sequence impedance is read; the taps are at neutral
        at[r["tr_id"]] = "trafo", int(pp.create_transformer_from_parameters(
            net, bus[r["hv_bus"]], bus[r["lv_bus"]], sn_mva=float(r["sn_mva"]), vn_hv_kv=float(r["vn_hv_kv"]), vn_lv_kv=float(r["vn_lv_kv"]),
            vk_percent=float(r["uk_percent"]), vkr_percent=float(r["ukr_percent"]), pfe_kw=float(r["pfe_kw"]), i0_percent=float(r["i0_percent"]),
            shift_degree=float(r["phase_shift_degree"]), vector_group=r["vector_group"], vk0_percent=float(r["uk0_percent"]), name=r["tr_id"],
        ))  # fmt: skip
    for r in table["external_grid"]:
        assert r["zero_sequence"] == "open", r
        at[r["grid_id"]] = "ext_grid", int(pp.create_ext_grid(
            net, bus[r["bus"]], vm_pu=float(r["vm_pu"]), va_degree=float(r["va_degree"]), name=r["grid_id"],
            s_sc_max_mva=float(r["s_sc_max_mva"]), s_sc_min_mva=float(r["s_sc_min_mva"]),
            rx_max=1.0 / float(r["x_over_r_max"]), rx_min=1.0 / float(r["x_over_r_min"]),
            x0x_max=math.inf, r0x0_max=0.0, x0x_min=math.inf, r0x0_min=0.0,
        ))  # fmt: skip
    for r in table["synchronous_machine"]:
        assert r["neutral_earthing"] == "isolated", r
        sn, vn = float(r["sn_mva"]), float(r["vn_kv"])
        at[r["gen_id"]] = "gen", int(pp.create_gen(
            net, bus[r["bus"]], p_mw=0.0, vm_pu=float(r["vm_setpoint_pu"]), sn_mva=sn, vn_kv=vn, cos_phi=float(r["cos_phi"]),
            xdss_pu=float(r["xdss_pu"]), rdss_ohm=float(r["rdss_pu"]) * vn * vn / sn, name=r["gen_id"],
        ))  # fmt: skip
    for r in table["static_generator"]:
        assert r["sc_model"] == "current_source_k_times_in", r
        at[r["sgen_id"]] = "sgen", int(pp.create_sgen(
            net, bus[r["bus"]], p_mw=0.0, sn_mva=float(r["sn_mva"]), name=r["sgen_id"], generator_type="current_source",
            k=float(r["k_sc_pu"]) * float(r["sc_contribution_factor"]),
        ))  # fmt: skip
    for r in table["motor"]:
        at[r["motor_id"]] = "motor", int(pp.create_motor(
            net, bus[r["bus"]], pn_mech_mw=float(r["pn_mech_mw"]), cos_phi=float(r["cos_phi"]), cos_phi_n=float(r["cos_phi"]),
            efficiency_percent=float(r["efficiency_percent"]), efficiency_n_percent=float(r["efficiency_percent"]),
            lrc_pu=float(r["lrc_pu"]), rx=float(r["r_over_x"]), vn_kv=float(r["vn_kv"]), name=r["motor_id"],
        ))  # fmt: skip
    # neither loads nor capacitors take part in the method; they are here so that the net is the whole one
    for r in table["load"]:
        at[r["load_id"]] = "load", int(pp.create_load(net, bus[r["bus"]], float(r["p_rated_mw"]), float(r["q_rated_mvar"]), name=r["load_id"]))
    for r in table["shunt"]:
        at[r["cap_id"]] = "shunt", int(pp.create_shunt(net, bus[r["bus"]], q_mvar=-float(r["q_rated_mvar"]), vn_kv=float(r["vn_kv"]), name=r["cap_id"]))
    # an earthing transformer in PowerFactory's terms: its zero-sequence impedance has three times the neutral resistor in it
    net["earthing"] = pd.DataFrame([{
        "name": r["zig_id"], "element_type": "bus", "element": bus[r["bus"]],
        "r0_ohm": float(r["seq0_total_r_ohm"]) - 3.0 * float(r["neutral_resistance_ohm"]), "x0_ohm": float(r["x0_ohm"]),
        "rn_ohm": float(r["neutral_resistance_ohm"]), "xn_ohm": float(r["neutral_reactance_ohm"]), "closed": False, "in_service": True,
    } for r in table["earthing_transformer"]])  # fmt: skip
    at.update({name: ("earthing", index) for index, name in net["earthing"]["name"].items()})

    for r in table["switch"]:
        end = bus[r["bus"]]
        if r["kind"] == "bus_bus":
            at[r["switch_id"]] = "switch", int(pp.create_switch(net, end, bus[r["other_bus"]], et="b", type="CB", name=r["switch_id"]))
        elif at[r["element"]][0] in ("line", "trafo"):
            kind, element = at[r["element"]]
            at[r["switch_id"]] = "switch", int(pp.create_switch(net, end, element, et=kind[0], type="CB", name=r["switch_id"]))

    net["at"] = at
    net["handover"] = {
        **table,
        "modes": {r["mode_id"]: r for r in rows(directory / "modes.csv")},
        "events": {r["event_id"]: r for r in rows(directory / "contingencies.csv")},
        "actions": rows(directory / "post_actions.csv"),
    }
    return net


def switch_state(net, mode, event, generators, interlock_10kv):
    """The position of every breaker after the event, and what is out of service.

    ``interlock_10kv`` is the interlock that the study added later: with the
    10 kV tie closed, the 10 kV incomer of a main transformer that has lost
    its feed opens, and the tie opens if both incomers are still closed.
    """
    data = net["handover"]
    item, setting = data["events"][event], data["modes"][mode]
    closed = {r["switch_id"]: setting[r["switch_id"]] == "1" for r in data["switch"]}
    out = set()
    for action in data["actions"]:
        if (action["mode_id"], action["event_id"]) != (mode, event):
            continue
        if action["action"] == "out_of_service":
            out.update(names(action["switch"]))
        elif action["action"] in ("open", "close"):
            closed[action["switch"]] = action["action"] == "close"
        else:
            assert action["action"] == "none", action
    if item["kind"] == "bus":
        out.add(item["dead_bus"])
        closed.update(dict.fromkeys(names(item["breakers_tripped_at_fault"]), False))
    for r in data["synchronous_machine"]:
        closed[r["switch"]] = r["gen_id"] in generators
        if r["gen_id"] not in generators:
            out.add(r["gen_id"])
    out.update(r["grid_id"] for r in data["external_grid"] if not closed[r["pcc_switch"]])
    if interlock_10kv and closed[TIE_10KV]:
        incomers = []
        for side in ("I", "II"):
            trafo = f"TR_MAIN_{side}"
            if trafo in out or not closed[f"SW_{trafo}_HV"] or f"BUS_LOAD_35_{side}" in out:
                closed[f"SW_{trafo}_LV"] = False
            incomers.append(closed[f"SW_{trafo}_LV"])
        if all(incomers):
            closed[TIE_10KV] = False
    return closed, out


def apply_state(net, mode, event, generators, interlock_10kv):
    """Writes one state into the tables of ``net``; every state overwrites the one before."""
    closed, out = switch_state(net, mode, event, generators, interlock_10kv)
    at, data = net["at"], net["handover"]
    for r in data["switch"]:
        if r["switch_id"] in at:
            net.switch.at[at[r["switch_id"]][1], "closed"] = closed[r["switch_id"]]
    of = {
        "bus": "bus_id", "line": "line_id", "transformer": "tr_id", "external_grid": "grid_id", "static_generator": "sgen_id",
        "synchronous_machine": "gen_id", "motor": "motor_id", "load": "load_id", "shunt": "cap_id",
    }  # fmt: skip
    for kind, key in of.items():
        for r in data[kind]:
            table, index = at[r[key]]
            behind_a_breaker = kind in ("synchronous_machine", "motor", "load", "shunt") and r["switch"] not in NOTHING
            net[table].at[index, "in_service"] = r[key] not in out and (not behind_a_breaker or closed[r["switch"]])
    for r in data["earthing_transformer"]:
        net["earthing"].at[at[r["zig_id"]][1], "closed"] = closed[r["switch"]]


@functools.lru_cache(maxsize=None)
def _operating_points(name, key, value):
    """What PowerFactory's package 2 found in the sections of mode T4-M21
    without an event: ``{section: {key: value}}``."""
    found = {}
    with open(STUDY / "results/pf_exports/T4" / name, encoding="utf-8-sig", newline="") as stream:
        for r in csv.DictReader(stream):
            if r["mode_id"] == "T4-M21" and r["event_id"] == "NONE" and r[value] not in NOTHING:
                found.setdefault(r["section_id"], {})[r[key]] = float(r[value])
    return found


def island(section, k_storage, k_pv, negative=0.0, x1_pu=0.10):
    """The network in ``section`` of mode T4-M21 without diesel generators:
    four storage units form the island and share what it needs, the
    photovoltaic plants follow. Returns it with the voltages PowerFactory
    found there, by the names of the buses.

    The operating point is that of the hand-over and of PowerFactory's
    package 2 (loads, taps, capacitors, the voltage at the storage). The
    storage holds its voltage behind ``x1_pu`` and shows ``negative`` times
    the admittance of that to the negative sequence; the plants add twice
    the drop of the voltage. The 10 kV feeders are there as the capacitance
    that gives 13 A of earth-fault current per section.
    """
    net = build_net()
    apply_state(net, "T4-M21", "NONE", (), False)
    at, data = net["at"], net["handover"]
    powers = next(r for r in rows(HANDOVER / "sections.csv") if r["section_id"] == section)
    controls = _operating_points("pkg2_controls.csv", "element_id", "value")[section]
    voltages = _operating_points("pkg2_bus.csv", "bus_id", "vm_pu")[section]
    for r in data["static_generator"]:
        index, p_mw = at[r["sgen_id"]][1], float(powers[r["sgen_id"] + "_p_mw"])
        if r["kind"] == "bess":
            net.sgen.loc[index, "in_service"] = False
            bus = int(net.sgen.bus[index])
            forming = pp.create_ext_grid(net, bus, vm_pu=voltages[r["bus"]], name=r["sgen_id"])
            perunit.create_converter(
                net, forming, "ext_grid", control="grid_forming", k=k_storage, sn_mva=float(r["sn_mva"]), x1_pu=x1_pu,
                x2_pu=x1_pu / negative if negative else math.nan,
            )  # fmt: skip
        elif p_mw:
            net.sgen.loc[index, "p_mw"] = p_mw
            # the drop is counted from the voltage before the fault
            perunit.create_converter(net, index, control="grid_following", k=k_pv, k_factor=2.0, vm_support_pu=2.0)
        else:
            net.sgen.loc[index, "in_service"] = False
    for r in data["load"]:
        p_mw = -float(powers[r["load_id"] + "_p_mw"])
        net.load.loc[at[r["load_id"]][1], ["p_mw", "q_mvar"]] = p_mw, p_mw * float(r["q_rated_mvar"]) / float(r["p_rated_mw"])
    for r in data["motor"]:
        motor = net.motor.loc[at[r["motor_id"]][1]]
        electrical = motor.pn_mech_mw / (motor.efficiency_percent / 100.0)
        net.motor.loc[motor.name, "loading_percent"] = -100.0 * float(powers[r["motor_id"] + "_p_mw"]) / electrical
    for r in data["shunt"]:
        net.shunt.loc[at[r["cap_id"]][1], "in_service"] &= bool(controls[r["cap_id"]])
    for r in data["transformer"]:
        if r["oltc"] == "1":
            of = net.trafo.index == at[r["tr_id"]][1]
            net.trafo.loc[of, ["tap_side", "tap_changer_type"]] = r["tap_side"], "Ratio"
            for column, value in (("neutral", r["tap_neutral"]), ("step_percent", r["tap_step_percent"]), ("pos", controls[r["tr_id"]])):
                net.trafo.loc[of, f"tap_{column}"] = float(value)
    capacitance = 13.0 / (math.sqrt(3.0) * 10_000.0 * 2.0 * math.pi * 50.0) * 1e9
    for name in ("BUS_LOAD_10_I", "BUS_LOAD_10_II"):
        end = pp.create_bus(net, 10.0)
        pp.create_line_from_parameters(
            net, at[name][1], end, 1.0, r_ohm_per_km=1e-4, x_ohm_per_km=1e-4, c_nf_per_km=0.0, max_i_ka=1.0,
            r0_ohm_per_km=1e-4, x0_ohm_per_km=1e-4, c0_nf_per_km=capacitance,
        )  # fmt: skip
    return net, voltages
