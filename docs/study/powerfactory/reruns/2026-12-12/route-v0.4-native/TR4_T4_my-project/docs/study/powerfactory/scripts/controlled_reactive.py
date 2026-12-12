"""Native station controllers for BESS voltage and reactive sharing."""
from controlled_interface import PF
def configure(state,refs,component,sources,enabled,write):
    for ctrl in state.sharing.values():
        write(ctrl,PF["out_of_service"],1)
    for comp,ref in refs.items():
        gens=[g for g in state.bess if enabled[g] and component[sources[g]["bus"]]==comp]
        if not gens:
            continue
        grid=ref.startswith("GRID_")
        if grid:
            groups={"PCC":[*gens]}
        else:
            groups={}
            for g in gens:
                newbus="BUS_NEW_35_I" if g[-1] in ("A","B") else "BUS_NEW_35_II"
                groups.setdefault(newbus,[]).append(g)
            if len(groups)==2 and state.o["SW_TIE_NEW_35"].GetAttribute(PF["switch_closed"]):
                groups={"BUS_NEW_35_I":gens}
        for bus,members in groups.items():
            name="Pkg2_Q_"+(ref if grid else bus)
            if name not in state.sharing:
                old=state.grid.GetContents(name+PF["station_suffix"],0)
                state.sharing[name]=old[0] if old else state.grid.CreateObject(PF["station_class"],name)
            ctrl=state.sharing[name]
            write(ctrl,PF["participants"],[state.o[g] for g in members])
            write(ctrl,PF["distribution_mode"],1)
            if grid:
                write(ctrl,PF["station_control_mode"],2)
                write(ctrl,PF["measurement_cubicle"],state.o[ref].GetAttribute(PF["first_cubicle"]))
                write(ctrl,PF["station_pf_target"],0.95)
                # Grid-connected BESS can only supply reactive power.
                for g in members:
                    write(state.o[g],PF["reactive_lower_limit"],0.)
            else:
                write(ctrl,PF["station_control_mode"],0)
                write(ctrl,PF["controlled_bus"],state.o[bus])
                write(ctrl,PF["voltage_target"],1.)
                for g in members:
                    write(state.o[g],PF["reactive_lower_limit"],float(sources[g]["q_min_mvar"])/float(sources[g]["sn_mva"]))
            write(ctrl,PF["out_of_service"],0)
