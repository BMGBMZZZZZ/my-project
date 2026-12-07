"""Readers of sections, modes, events and grid availability."""

from __future__ import annotations

import json

import pytest

from perunit_study import inputs
from perunit_study.e2 import voltage_tier

PCC = {"MINE": "SW_PCC_MINE_35", "NEW": "SW_PCC_NEW_35"}


@pytest.fixture()
def files(tmp_path):
    (tmp_path / "p.csv").write_text(
        "section_id,kind,group,t_start_h,dt_h,state,hour_used,operation_state,PV_A,LOAD_I_IMPORTANT\n"
        "S001,extreme,Y,1.0,1.0,G,1,regular,26.0,-2.7\n"
        "S004,extreme,Y,2.0,1.0,I,2,regular,0.0,-2.7\n", encoding="utf-8")
    (tmp_path / "modes.csv").write_text(
        "mode_id,SW_TIE_LOAD_10,pcc,legal,violations\nM1,0,MINE,1,\nM2,1,NEW,0,EM_RING_35_10\nM3,1,ISLAND,1,\n", encoding="utf-8")
    (tmp_path / "n1.csv").write_text(
        "event_id,category,kind,elements,dead_bus,note\nNONE,正常,none,,,\nOUT_L,元件N-1,line,LINE_STATION_I,,\n"
        "OUT_T,元件N-1,transformer,TR_MAIN_I,,\nBF,母线故障,bus,BUS_NEW_35_I,BUS_NEW_35,\n", encoding="utf-8")
    (tmp_path / "grid.json").write_text(json.dumps({"states": {"BOTH": ["MINE", "NEW", "ISLAND"], "NONE": ["ISLAND"]}}), encoding="utf-8")
    return tmp_path


def test_sections_modes_events_availability(files):
    sections = inputs.read_sections(files / "p.csv")
    assert [(s.id, s.state) for s in sections] == [("S001", "G"), ("S004", "I")]
    assert sections[0].dispatch_mw == {"PV_A": 26.0, "LOAD_I_IMPORTANT": -2.7}

    modes = inputs.read_modes(files / "modes.csv", PCC)
    assert [(m.id, m.legal_before_contingency) for m in modes] == [("M1", True), ("M2", False), ("M3", True)]  # every combination
    assert modes[0].switches == {"SW_TIE_LOAD_10": False, "SW_PCC_MINE_35": True, "SW_PCC_NEW_35": False}
    assert modes[2].switches == {"SW_TIE_LOAD_10": True, "SW_PCC_MINE_35": False, "SW_PCC_NEW_35": False}
    assert [m.id for m in inputs.read_modes(files / "modes.csv", PCC, legal_only=True)] == ["M1", "M3"]

    events = inputs.read_events(files / "n1.csv")
    assert [e.id for e in events] == ["NONE", "OUT_L", "OUT_T", "BF"]
    assert events[1].outages == {"LINE_STATION_I"} and events[3].dead_buses == {"BUS_NEW_35"} and not events[3].outages

    availability = inputs.read_availability(files / "grid.json")
    rows = inputs.scenarios(sections, availability, events)
    assert len(rows) == 2 * 2 * 4 and rows[0].id == "S001|BOTH|NONE"  # every combination


def test_dispatch_match_and_voltage_tier(files, cfg):
    g, i = inputs.read_sections(files / "p.csv")
    none, fault = inputs.read_events(files / "n1.csv")[0], inputs.read_events(files / "n1.csv")[3]
    assert inputs.dispatch_matches(g, "BOTH", cfg) and inputs.dispatch_matches(g, "NEW_ONLY", cfg) and not inputs.dispatch_matches(g, "NONE", cfg)
    assert inputs.dispatch_matches(i, "NONE", cfg) and not inputs.dispatch_matches(i, "MINE_ONLY", cfg)
    tier = lambda s, a, e: voltage_tier(inputs.Scenario(s, a, e), inputs.dispatch_matches(s, a, cfg), cfg)
    assert tier(g, "BOTH", none) == "normal" and tier(i, "NONE", none) == "normal"
    assert tier(g, "BOTH", fault) == "post_contingency"
    assert tier(g, "NONE", none) == "post_contingency" and tier(i, "BOTH", none) == "post_contingency"  # not re-dispatched
    cfg["voltage"]["post_contingency_applies_when"] = ["event_not_none"]
    assert tier(g, "NONE", none) == "normal"


def test_repeated_ids_and_unknown_kinds_are_refused(files):
    (files / "p.csv").write_text((files / "p.csv").read_text(encoding="utf-8").replace("S004", "S001"), encoding="utf-8")
    with pytest.raises(ValueError, match="repeat"):
        inputs.read_sections(files / "p.csv")
    (files / "n1.csv").write_text("event_id,category,kind,elements,dead_bus,note\nX,?,meteor,,,\n", encoding="utf-8")
    with pytest.raises(ValueError, match="meteor"):
        inputs.read_events(files / "n1.csv")
