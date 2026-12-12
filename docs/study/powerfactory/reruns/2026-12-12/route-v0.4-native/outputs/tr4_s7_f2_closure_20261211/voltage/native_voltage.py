"""Install project-local PF 27 phase-to-phase and 47 negative-sequence permission.

Run after study.build. Instances retain their original breaker CT/VT, timer,
overcurrent and directional settings. This module performs no calculation.
"""
from math import sqrt

UNBALANCE_GATE = "U2> (47)"
UNBALANCE_MEAS = "Measurement U2"
PERMISSION = "Voltage Permission"
UV_GATE = "U< (I>)"
DELTA_MEAS = "Measurement Delta"
DEFAULTS = {"LF1": (.40, .06), "LF2": (.40,.06), "BC10": (.37,.09)}


def library(app):
    lib=app.GetGlobalLibrary()
    for label in ("Prot","ProtRelay","ProtGeneric"):
        lib,=lib.GetContents(label+".*",0)
    return lib


def lookup(ty):
    return {s.loc_name:(s,d) for s,d in zip(ty.pblk,ty.ptyp)}


def configure_type(app, source, mode):
    eq=app.GetProjectFolder("equip")
    ty=eq.AddCopy(source,source.loc_name+"_P27Q_"+mode)
    frame=ty.typ_id
    blocks=lookup(ty)

    def append(slot_source,type_source,label):
        s=frame.AddCopy(slot_source)
        s.loc_name=label
        s.order=max(b[0].order for b in blocks.values())+1
        d=ty.AddCopy(type_source)
        d.loc_name=label
        ty.pblk=list(ty.pblk)+[s]
        ty.ptyp=list(ty.ptyp)+[d]
        blocks[label]=(s,d)
        return s,d

    def connect(src,oi,dst,ii):
        w=frame.CreateObject("BlkSig",src.replace("<","_").replace(">","_")+f"_{oi}_{ii}_"+dst.replace("<","_").replace(">","_"))
        w.pnodfrom=blocks[src][0]
        w.pnodto=blocks[dst][0]
        w.iconfrom,w.iconto,w.inodfrom,w.inodto=2,1,oi,ii
        return w

    uv, uvtype=blocks[UV_GATE]
    old_uv=[w for w in frame.GetContents("*.BlkSig",1) if w.pnodfrom==uv]
    if mode in ("delta","both"):
        inst,=library(app).GetContents("F27 Phase undervoltage.TypRelay",1)
        delta,delta_type=append(*lookup(inst)["Measurement Delta"],DELTA_MEAS)
        assert delta_type.usedLoopVoltage==1
        for phase in range(3):
            connect("Phase Vt",phase,DELTA_MEAS,phase)
        feed,=[w for w in frame.GetContents("*.BlkSig",1) if w.pnodto==uv and w.inodto==0]
        feed.pnodfrom=delta
        uv.sInput=["wUabs_A;wUabs_B;wUabs_C"+(",iblock" if source.loc_name.endswith("LF") else "")]
        uvtype.itype=1
        uvtype.puBaseV=0
    if mode in ("u2","both"):
        slot,typ=append(*blocks["Measurement Seq"],UNBALANCE_MEAS)
        slot.sOutput=["U2"]
        for phase in range(3):
            connect("Phase Vt",phase,UNBALANCE_MEAS,phase)
        slot,typ=append(uv,uvtype,UNBALANCE_GATE)
        slot.sInput=["wUabs"]
        slot.sOutput=["yout"]
        typ.itype,typ.ifunc,typ.puBaseV,typ.Kr=4,1,1,95.
        typ.sfansi="59"
        typ.sfiec="U>"
        connect(UNBALANCE_MEAS,0,UNBALANCE_GATE,0)
        slot,typ=append(*blocks["BlocknegLogic"],PERMISSION)
        slot.sInput=typ.sInput=["wlow,wneg"]
        typ.sDefLogic=["yout = wlow.or.wneg"]
        for wire in old_uv:
            wire.pnodfrom=slot
        connect(UV_GATE,0,PERMISSION,0)
        connect(UNBALANCE_GATE,0,PERMISSION,1)
    return ty


def apply(app, relays, mode="delta", settings=None, targets=("LF1","LF2","BC10")):
    if mode not in ("delta","u2","both"):
        raise ValueError(f"Unsupported native voltage mode: {mode}")
    levels=DEFAULTS if settings is None else settings
    types={}
    result={}
    for tag,entry in relays.items():
        relay,oc,blocks=entry
        if tag not in targets:
            result[tag]=entry
            continue
        ty=relay.typ_id
        if ty.loc_name not in types:
            types[ty.loc_name]=configure_type(app,ty,mode)
        breaker=blocks["Output Logic"].pBreaker
        delay=blocks["tI>"].Tdelay if "tI>" in blocks else oc.Tset
        amp=oc.Ipsetr
        relay.typ_id=types[ty.loc_name]
        blocks={o.loc_name:o for o in relay.GetContents("*",1)}
        for unit in relay.GetContents("*.RelMeasure",1):
            unit.Unom=100.
        for stage in relay.GetContents("*.RelToc",1)+relay.GetContents("*.RelIoc",1):
            stage.outserv=1
        oc=blocks["I>>>"] if tag=="BC10" else blocks["I> (50-51)"]
        oc.outserv=0
        oc.Ipsetr=amp
        if tag=="BC10":
            oc.idir=1
            oc.Tset=delay
            blocks["VI angle directional"].mtau=45.
            blocks["VI angle directional"].outserv=0
            blocks["Pcosphi Qsinphi directional"].outserv=1
        else:
            blocks["tI>"].Tdelay=delay
        low,negative=levels[tag]
        blocks[UV_GATE].Usetr=low*100/(1 if mode in ("delta","both") else sqrt(3))
        if mode in ("u2","both"):
            blocks[UNBALANCE_GATE].Usetr=negative*100/sqrt(3)
        assert blocks["Output Logic"].pBreaker==breaker
        assert abs(blocks["Output Logic"].Tbrkopen-.06)<1e-6
        assert abs(blocks[UV_GATE].Uset-low)<1e-5
        if mode in ("u2","both"):
            assert abs(blocks[UNBALANCE_GATE].Uset-negative)<1e-5
        result[tag]=(relay,oc,blocks)
    return result


def channels(relays,disabled=""):
    result=[]
    for tag,(relay,oc,blocks) in relays.items():
        if tag==disabled:
            continue
        if PERMISSION in blocks:
            result.extend(((blocks[PERMISSION],"s:yout",f"{tag}_permit"),
                           (blocks[UNBALANCE_MEAS],"s:U2",f"{tag}_U2_secondary_V"),
                           (blocks[UNBALANCE_GATE],"s:yout",f"{tag}_u2_permission")))
        if tag=="BC10" and "VI angle directional" in blocks:
            for phase in "BC":
                for direction in ("fwd","rev"):
                    result.append((blocks["VI angle directional"],f"s:{direction}_{phase}",f"BC10_{direction}_{phase}"))
        if DELTA_MEAS in blocks:
            for phase in "ABC":
                result.append((blocks[DELTA_MEAS],f"s:U_{phase}",f"{tag}_Ull_{phase}_secondary_V"))
    return result
