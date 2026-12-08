"""A small network in the schema of the TR4 cases, for tests.

The layout of TR4's T4 with fewer feeders: two 35 kV sections at the
new-energy station (a storage converter and an earthing transformer each, a
PV converter on section I), two station lines, two 35 kV sections at the
load station with a main transformer each, two 10 kV sections with a load
and a generator each. Cables have no capacitance and transformers no
magnetising branch, so that a case can be checked by hand.
"""

from __future__ import annotations


def _line(i, a, b, km=1.0):
    return {
        "id": i, "name": i, "from_bus": a, "to_bus": b, "length_km": km, "parallel": 1,
        "r_ohm_per_km": 0.1, "x_ohm_per_km": 0.12, "c_nf_per_km": 0.0,
        "r0_ohm_per_km": 0.4, "x0_ohm_per_km": 0.5, "c0_nf_per_km": 0.0, "max_i_ka": 0.7,
        "iec_sc_reference": {"IEC 短路温度(C)": 20.0},  # the end temperature of the lowest currents: 20 C, no change of resistance
    }


def _trafo(i, hv, lv, sn, vn_lv, vk=7.5, vkr=0.5):
    return {
        "id": i, "name": i, "hv_bus": hv, "lv_bus": lv, "sn_mva": sn, "vn_hv_kv": 35.0, "vn_lv_kv": vn_lv,
        "vk_percent": vk, "vkr_percent": vkr, "shift_degree": 0.0, "vector_group": "Yd11", "pfe_kw": 0.0, "i0_percent": 0.0,
    }


def _switch(i, bus, *, other=None, element=None, closed=True):
    item = {"id": i, "name": i, "bus": bus, "default_closed": closed}
    item.update({"kind": "bus_bus", "other_bus": other} if other else {"kind": "element", "element_id": element})
    return item


def _converter(i, kind, bus, sn):
    return {
        "id": i, "name": i, "kind": kind, "ac_bus": bus, "sn_mva": sn, "vm_pu_source": 1.0,
        "q_min_mvar_source": -0.2 * sn, "q_max_mvar_source": 0.2 * sn,
        "sc_reference": {"current_multiple_pu": 1.5 if kind == "bess" else 1.2},
    }


def mini_model() -> dict:
    ac = {
        "BUS_GRID_35_MINE": 35.0, "BUS_GRID_35_NEW": 35.0,
        "BUS_NEW_35_I": 35.0, "BUS_NEW_35_II": 35.0, "BUS_LOAD_35_I": 35.0, "BUS_LOAD_35_II": 35.0,
        "BUS_LOAD_10_I": 10.0, "BUS_LOAD_10_II": 10.0,
        "BUS_BESS_A_HV": 35.0, "BUS_BESS_A_LV": 0.69, "BUS_BESS_C_HV": 35.0, "BUS_BESS_C_LV": 0.69,
        "BUS_PV_A_HV": 35.0, "BUS_PV_A_LV": 0.8,
    }
    grid = {
        "default_vm_pu": 1.0, "default_va_degree": 0.0, "s_sc_min_mva": 711.2, "s_sc_max_mva": 1016.0,
        "x_over_r_min": 10.0, "x_over_r_max": 10.0,
    }
    return {
        "schema_version": "1.1.0",
        "model_id": "MINI",
        "name": "mini",
        "base": {"power_mva": 100.0, "frequency_hz": 50.0},
        "topology_variant": {"id": "MINI", "merged_buses": {}, "removed_switches": []},
        "buses": [{"id": b, "name": b, "vn_kv": v, "kind": "ac"} for b, v in ac.items()],
        "lines": [
            _line("LINE_BESS_A", "BUS_BESS_A_HV", "BUS_NEW_35_I", 0.2),
            _line("LINE_BESS_C", "BUS_BESS_C_HV", "BUS_NEW_35_II", 0.2),
            _line("LINE_PV_A", "BUS_PV_A_HV", "BUS_NEW_35_I", 2.0),
            _line("LINE_STATION_I", "BUS_LOAD_35_I", "BUS_NEW_35_I"),
            _line("LINE_STATION_II", "BUS_LOAD_35_II", "BUS_NEW_35_II"),
        ],
        "transformers": [
            _trafo("TR_MAIN_I", "BUS_LOAD_35_I", "BUS_LOAD_10_I", 25.0, 10.0),
            _trafo("TR_MAIN_II", "BUS_LOAD_35_II", "BUS_LOAD_10_II", 25.0, 10.0),
            _trafo("TR_BESS_A", "BUS_BESS_A_HV", "BUS_BESS_A_LV", 25.7, 0.69, 8.0),
            _trafo("TR_BESS_C", "BUS_BESS_C_HV", "BUS_BESS_C_LV", 25.7, 0.69, 8.0),
            _trafo("TR_PV_A", "BUS_PV_A_HV", "BUS_PV_A_LV", 28.0, 0.8, 7.0),
        ],
        "switches": [
            _switch("SW_TIE_NEW_35", "BUS_NEW_35_I", other="BUS_NEW_35_II", closed=False),
            _switch("SW_TIE_LOAD_35", "BUS_LOAD_35_I", other="BUS_LOAD_35_II", closed=False),
            _switch("SW_TIE_LOAD_10", "BUS_LOAD_10_I", other="BUS_LOAD_10_II", closed=False),
            _switch("SW_PCC_MINE_35", "BUS_LOAD_35_I", other="BUS_GRID_35_MINE", closed=False),
            _switch("SW_PCC_NEW_35", "BUS_NEW_35_I", other="BUS_GRID_35_NEW", closed=False),
            _switch("SW_LINE_BESS_A", "BUS_NEW_35_I", element="LINE_BESS_A"),
            _switch("SW_LINE_BESS_C", "BUS_NEW_35_II", element="LINE_BESS_C"),
            _switch("SW_LINE_PV_A", "BUS_NEW_35_I", element="LINE_PV_A"),
            _switch("SW_LINE_STATION_I", "BUS_NEW_35_I", element="LINE_STATION_I"),
            _switch("SW_LINE_STATION_II", "BUS_NEW_35_II", element="LINE_STATION_II"),
            _switch("SW_ZIG_I", "BUS_NEW_35_I", element="ZIG_I", closed=False),
            _switch("SW_ZIG_II", "BUS_NEW_35_II", element="ZIG_II"),
            _switch("SW_LOAD_I_IMPORTANT", "BUS_LOAD_10_I", element="LOAD_I_IMPORTANT"),
            _switch("SW_LOAD_II_IMPORTANT", "BUS_LOAD_10_II", element="LOAD_II_IMPORTANT"),
            _switch("SW_MOTOR_I", "BUS_LOAD_10_I", element="MOTOR_I"),
            _switch("SW_CAP_LOAD_I", "BUS_LOAD_10_I", element="CAP_LOAD_I"),
            _switch("SW_GEN_A", "BUS_LOAD_10_I", element="GEN_A", closed=False),
            _switch("SW_GEN_B", "BUS_LOAD_10_II", element="GEN_B", closed=False),
        ],
        "loads": [
            {"id": "LOAD_I_IMPORTANT", "name": "L1", "bus": "BUS_LOAD_10_I", "p_mw": 10.0, "q_mvar": 4.0},
            {"id": "LOAD_II_IMPORTANT", "name": "L2", "bus": "BUS_LOAD_10_II", "p_mw": 10.0, "q_mvar": 4.0},
        ],
        "motors": [
            {"id": "MOTOR_I", "name": "M1", "bus": "BUS_LOAD_10_I", "pn_mech_mw": 2.5, "cos_phi": 0.82, "efficiency_percent": 91.0, "lrc_pu": 6.0, "rx": 0.1},
        ],
        "capacitors": [{"id": "CAP_LOAD_I", "name": "C1", "bus": "BUS_LOAD_10_I", "q_mvar_injected": 5.0, "vn_kv": 10.0}],
        "generators": [
            {"id": g, "name": g, "bus": bus, "sn_mva": 33.75, "vn_kv": 10.5, "cos_phi": 0.8, "xdss_pu": 0.18, "rdss_pu": 0.0075, "vm_pu_source": 1.0}
            for g, bus in (("GEN_A", "BUS_LOAD_10_I"), ("GEN_B", "BUS_LOAD_10_II"))
        ],
        "converters": [
            _converter("BESS_A", "bess", "BUS_BESS_A_LV", 25.2),
            _converter("BESS_C", "bess", "BUS_BESS_C_LV", 25.2),
            _converter("PV_A", "pv", "BUS_PV_A_LV", 25.6),
        ],
        "grounding_transformers": [
            {"id": "ZIG_I", "name": "Z1", "bus": "BUS_NEW_35_I", "vn_kv": 35.0},
            {"id": "ZIG_II", "name": "Z2", "bus": "BUS_NEW_35_II", "vn_kv": 35.0},
        ],
        "external_grids": [
            {"id": "GRID_35_MINE", "name": "G1", "bus": "BUS_GRID_35_MINE", "pcc_bus": "BUS_LOAD_35_I", "switch_id": "SW_PCC_MINE_35", **grid},
            {"id": "GRID_35_NEW", "name": "G2", "bus": "BUS_GRID_35_NEW", "pcc_bus": "BUS_NEW_35_I", "switch_id": "SW_PCC_NEW_35", **grid},
        ],
        "grid_interconnection": {"scr": {"basis_mw": 76.0, "required_min": 3.0}},
    }


def with_transformer_breakers(model: dict) -> dict:
    """The mini network with a breaker at each side of the main transformers, as the corrected TR4 inputs have them."""
    for t, n in (("TR_MAIN_I", "I"), ("TR_MAIN_II", "II")):
        model["switches"] += [_switch(f"SW_{t}_HV", f"BUS_LOAD_35_{n}", element=t), _switch(f"SW_{t}_LV", f"BUS_LOAD_10_{n}", element=t)]
    return model


# Ties and PCC breakers of a few modes of the mini network.
ALL_TIES = {"SW_TIE_NEW_35": False, "SW_TIE_LOAD_35": True, "SW_TIE_LOAD_10": True}  # one island, no ring
BOTH_35 = {"SW_TIE_NEW_35": True, "SW_TIE_LOAD_35": True, "SW_TIE_LOAD_10": False}  # a station ring
EM_RING = {"SW_TIE_NEW_35": True, "SW_TIE_LOAD_35": False, "SW_TIE_LOAD_10": True}  # a ring across 35 and 10 kV
COUPLED_AT_10 = {"SW_TIE_NEW_35": False, "SW_TIE_LOAD_35": False, "SW_TIE_LOAD_10": True}  # two halves joined at 10 kV only
SPLIT = {"SW_TIE_NEW_35": False, "SW_TIE_LOAD_35": False, "SW_TIE_LOAD_10": False}
MINE = {"SW_PCC_MINE_35": True, "SW_PCC_NEW_35": False}
NEW = {"SW_PCC_MINE_35": False, "SW_PCC_NEW_35": True}
ISLAND = {"SW_PCC_MINE_35": False, "SW_PCC_NEW_35": False}
