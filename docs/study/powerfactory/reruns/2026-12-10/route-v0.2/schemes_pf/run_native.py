"""Independent, balanced PCS-only checks in a fresh PF database, using pinned project inputs."""
import csv
import hashlib
import json
import math
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROUTE = HERE.parent
INPUT = ROUTE / "scheme2/source_workflow/cases/tr4-typical"
CASES = ROUTE / "scheme2/source_cases/projects/tr4-typical"
PF_ROOT = Path(os.environ["POWERFACTORY_HOME"]).expanduser().resolve()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, rows):
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf8")


def cubicle(bus, device):
    obj = bus.CreateObject("StaCubic", device)
    assert obj is not None
    return obj


def build(app, scheme, name):
    source = INPUT / ("S2-base" if scheme == "S2" else "S7-island-base") / "network.json"
    net = read_json(source)["_object"]
    settings = read_json(CASES / "schemes" / (scheme + ".json"))
    base = read_json(CASES / "schemes/base.json")
    def table(key):
        data = json.loads(net[key]["_object"])
        return {i: dict(zip(data["columns"], row)) for i, row in zip(data["index"], data["data"])}

    project = app.CreateProject(name, name)
    assert project and app.ActivateProject(name) == 0
    grid, = [g for g in app.GetCalcRelevantObjects("*.ElmNet") if g.loc_name == name]
    assert not any(g.GetContents("*.ElmTerm",1) for g in app.GetCalcRelevantObjects("*.ElmNet") if g != grid)
    equip = app.GetProjectFolder("equip")
    buses = {}
    direct = name.startswith("S2_Drawing2")
    for idx, row in table("bus").items():
        if direct and row["name"] in ("H1", "H2"):
            continue
        bus = grid.CreateObject("ElmTerm", row["name"])
        bus.uknom = row["vn_kv"]
        buses[idx] = bus
    by_name = {t.loc_name: t for t in buses.values()}
    lines = {}
    for row in table("line").values():
        tag = row["name"]
        if direct and tag in ("TL1", "TL2"):
            continue
        ty = equip.CreateObject("TypLne", "Type_" + tag)
        ty.uline = buses[row["from_bus"]].uknom
        ty.sline = row["max_i_ka"]
        ty.rline, ty.xline, ty.cline = row["r_ohm_per_km"], row["x_ohm_per_km"], row["c_nf_per_km"] / 1000
        ty.rline0, ty.xline0, ty.cline0 = row["r0_ohm_per_km"], row["x0_ohm_per_km"], row["c0_nf_per_km"] / 1000
        ty.rtemp = 20
        line = grid.CreateObject("ElmLne", tag)
        line.typ_id, line.dline = ty, row["length_km"]
        source_bus = by_name["L1"] if scheme == "S7" and tag in ("C_ESS2", "C_PV2") else buses[row["from_bus"]]
        line.bus1, line.bus2 = cubicle(source_bus, tag), cubicle(buses[row["to_bus"]], tag)
        lines[tag] = line
    transformers = {}
    for row in table("trafo").values():
        tag = row["name"]
        ty = equip.CreateObject("TypTr2", "Type_" + tag)
        ty.strn, ty.utrn_h, ty.utrn_l = row["sn_mva"], row["vn_hv_kv"], row["vn_lv_kv"]
        ty.uktr, ty.pcutr = row["vk_percent"], row["sn_mva"] * row["vkr_percent"] * 10
        ty.pfe, ty.curmg = row["pfe_kw"], row["i0_percent"]
        ty.tr2cn_h, ty.tr2cn_l, ty.nt2ag = "YN", "D", 11
        tr = grid.CreateObject("ElmTr2", tag)
        tr.typ_id = ty
        hv = by_name["S"+tag[1:]] if direct else buses[row["hv_bus"]]
        tr.bushv, tr.buslv = cubicle(hv, tag), cubicle(buses[row["lv_bus"]], tag)
        transformers[tag] = dict(hv=tr.bushv.GetParent().loc_name, lv=tr.buslv.GetParent().loc_name,
                                 sn=ty.strn, uk=ty.uktr, vector=ty.vecgrp)
    ties = {}
    for row in table("switch").values():
        if row["et"] != "b":
            assert row["closed"]
            continue
        tag = row["name"]
        sw = grid.CreateObject("ElmCoup", tag)
        end = by_name["L2"] if tag == "PCC" else buses[row["element"]]
        sw.bus1, sw.bus2 = cubicle(buses[row["bus"]], tag), cubicle(end, tag)
        separate_sections = name.endswith("Split") and tag in ("BC10", "BC35")
        sw.on_off = int(row["closed"] and tag != "PCC" and not separate_sections)
        ties[tag] = sw
    for row in table("ext_grid").values():
        grid_source = grid.CreateObject("ElmXnet", "Utility")
        grid_source.bus1 = cubicle(buses[row["bus"]], "Utility")
        grid_source.snss, grid_source.snssmin = row["s_sc_max_mva"], row["s_sc_min_mva"]
        grid_source.outserv = 1
    sources = {}
    for row in table("sgen").values():
        tag = row["name"]
        bus = buses[row["bus"]]
        g = grid.CreateObject("ElmGenstat", "Inverter_" + tag)
        g.bus1 = cubicle(bus, tag)
        g.sgn, g.cosn, g.pgini, g.qgini = row["sn_mva"], 1.0, 0., 0.
        g.iShcModel, g.searchBlockTrf, g.Kfactor = 3, 0, 2.
        reference = tag == "ESS2" or (scheme == "S2" and name.endswith("Split") and tag == "ESS4")
        g.ip_ctrl, g.av_mode = int(reference), "constv" if reference else "constq"
        g.outserv = int(not tag.startswith("ESS"))
        sources[tag] = g
    topo = dict(network_sha256=hashlib.sha256(source.read_bytes()).hexdigest(), drawing=settings["drawing"],
                blackstart=settings["ess_blackstart"], projects_base_transformer=base["transformer"]["vector_group"],
                buses=list(by_name), lines={n:[x.bus1.GetParent().loc_name, x.bus2.GetParent().loc_name, x.dline] for n,x in lines.items()},
                transformers=transformers, switches={n:x.on_off for n,x in ties.items()}, switch_terminals={n:[x.bus1.GetParent().loc_name,x.bus2.GetParent().loc_name] for n,x in ties.items()},
                ext_grid_available=[e.outserv == 0 for e in grid.GetContents("*.ElmXnet")])
    assert not any(topo["ext_grid_available"]) and topo["switches"].get("PCC",0) == 0
    return project, by_name, lines, sources, topo


def operate(app, pf, name, scheme, readings, events):
    project, buses, lines, gen, topo = build(app, scheme, name)
    ess = sorted(k for k in gen if k.startswith("ESS"))
    combinations = [("blackstart", ["ESS"+str(i) for i in topo["blackstart"]]), ("all_ess", ess)]
    if scheme == "S2":
        combinations.insert(0, ("single_ess2_sensitivity", ["ESS2"]))
    ldf = app.GetFromStudyCase("ComLdf")
    ldf.iopt_at, ldf.iopt_asht = 0, 0
    shc = app.GetFromStudyCase("ComShc")
    for k,v in dict(iopt_allbus=0, iopt_asc=0, Rf=0., Xf=0., iopt_mde=3, ildfinit=1, iiterMethod=1,
                    cfac_full=1, iopt_cur=0, iopt_shc="3psc").items():
        shc.SetAttribute(k, v)
    win = app.GetOutputWindow()
    for label, on in combinations:
        for limit in [1.1, 1.5]:
            for k,g in gen.items():
                g.outserv = int(k not in on)
                g.imax = limit
                rated = g.sgn / (math.sqrt(3.)*g.bus1.GetParent().uknom)
                g.Ikss3PF, g.Ikss2PF, g.Ikss1PF = [rated * limit] * 3
            locations = (["S1"] if scheme == "S2" else []) + ["L1", "F1", "X1"]
            right_is_dead = name.endswith("Split") and (scheme == "S7" or on == ["ESS2"])
            if not right_is_dead:
                locations.append("X2")
            for location in locations:
                term = buses[location]
                win.Clear()
                assert ldf.Execute() == 0 and term.IsEnergized(), list(win.GetContent() or [])
                assert bool(buses["X2"].IsEnergized()) == (not right_is_dead)
                assert bool(buses["L2"].IsEnergized()) == (not right_is_dead)
                vm = term.GetAttribute("m:u")
                shc.shcobj = term
                rc = shc.Execute()
                warn = list(win.GetContent(pf.OutputWindow.MessageType.Warn) or [])
                err = list(win.GetContent(pf.OutputWindow.MessageType.Error) or [])
                assert rc == 0 and app.IsShcValid() and not err, (rc, err, list(win.GetContent() or []))
                ik = term.GetAttribute("m:Ikss")
                assert term.GetAttributeUnit("m:Ikss") == "kA" and ik > 0
                local_sources = on
                if scheme == "S2" and name.endswith("Split"):
                    local_ids = ("ESS3", "ESS4") if location == "X2" else ("ESS1", "ESS2")
                    local_sources = [k for k in on if k in local_ids]
                capacity = sum(gen[k].sgn for k in local_sources)
                bound = capacity * limit / (math.sqrt(3) * term.uknom)
                ports = {k:gen[k].GetAttribute("m:Ikss:bus1") for k in on}
                readings.append(dict(project=name, fleet=label, sources="+".join(on), sources_in_faulted_island="+".join(local_sources), right_energized=int(not right_is_dead),
                                     limit_pu=limit, fault_bus=location,
                                     pre_fault_voltage_pu=vm, ik_ka=ik, rated_current_sum_at_bus_ka=bound,
                                     difference_pct=100*(ik/bound-1), lf1_head_ka=lines["LF1"].GetAttribute("m:Ikss:bus1"),
                                     fx1_head_ka=lines["FX1"].GetAttribute("m:Ikss:bus1"), warnings=len(warn)))
                events.append(dict(row=len(readings), rc=rc, native_sources_ka=ports, warnings=warn, errors=err))
    assert app.CommitTransaction() in (0, None)
    project.Deactivate()
    return topo


def main():
    from datetime import datetime
    run = HERE / ("run_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
    run.mkdir()
    workspace = Path(tempfile.mkdtemp(prefix="tr4_scheme_pf_"))
    with os.add_dll_directory(str(PF_ROOT)):
        os.environ["PATH"] = str(PF_ROOT) + os.pathsep + os.environ["PATH"]
        sys.path.insert(0, str(PF_ROOT / "Python/3.10"))
        import powerfactory as pf
        app = pf.GetApplicationExt(None,None,f'/general.workspacedirectory "{workspace}"')
        assert Path(app.GetWorkspaceDirectory()).resolve() == workspace.resolve()
        rows, events, topologies = [], [], {}
        for project, scheme in [("S2_Drawing2","S2"), ("S2_R2","S2"), ("S2_Drawing2_Split","S2"), ("S7_Drawing7","S7"), ("S7_Drawing7_Split","S7")]:
            topologies[project] = operate(app,pf,project,scheme,rows,events)
        assert len(rows) == 116 and len(rows) == len(events)
        with (run/"faults.csv").open("w", encoding="utf-8-sig", newline="") as f:
            out = csv.DictWriter(f,fieldnames=list(rows[0]))
            out.writeheader()
            out.writerows(rows)
        save(run/"audit.json",dict(topologies=topologies, commands=events, workspace="fresh temporary database", pf_version="PowerFactory 2024"))
        print(run)


if __name__ == "__main__":
    main()
