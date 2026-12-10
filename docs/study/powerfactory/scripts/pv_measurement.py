"""Interpret native PV scans; the initial fixture was 未在 PowerFactory 中运行过 before on-machine verification."""
import math
import re


def classified_messages(messages):
    return [str(line) for line in messages if re.match(r"^\s*(?:警告|错误|warn(?:ing)?|err(?:or)?)\s*[-:]",str(line),re.I)]


def read_value(result, row, column):
    rc, value = result.GetValue(row, column)
    if rc or not math.isfinite(value):
        raise ValueError(f"Invalid PV result cell {row}, {column}: {rc} {value}")
    return float(value)


def scan_result(parent, buses, voltage_field, base_demand, base_voltage, messages, demand_variable):
    """Read the one basic-case ElmRes, qualify its axis and first point, and locate the native critical bus."""
    candidates=[]
    for result in [parent,*parent.GetContents("*.ElmRes",1)]:
        if result.Load() not in (None,0):
            raise ValueError("Cannot load " + result.GetFullName())
        try:
            if result.GetNumberOfRows() > 0:
                candidates.append(result)
        finally:
            result.Release()
    if len(candidates)!=1:
        raise ValueError(f"PV scan has {len(candidates)} populated result objects")
    result=candidates[0]
    result.Load()
    try:
        if result.GetVariable(-1)!=demand_variable or result.GetUnit(-1).strip()!="MW":
            raise ValueError("PV abscissa is not the native scalable demand in MW")
        cols={name:result.FindColumn(obj,voltage_field) for name,obj in buses.items()}
        if any(col<0 or result.GetUnit(col).strip()!="p.u." for col in cols.values()):
            raise ValueError("PV result missing required station voltage column or unit")
        n=result.GetNumberOfRows()
        if n<2:
            raise ValueError("PV scan contains fewer than two operating points")
        first_demand=read_value(result,0,-1)
        if not math.isclose(first_demand,base_demand,rel_tol=0.001,abs_tol=0.002):
            raise ValueError(f"PF scalable demand {first_demand} MW disagrees with the ordinary loads plus motors {base_demand} MW")
        curve=[]
        for i in range(n):
            demand=read_value(result,i,-1)
            for name,col in cols.items():
                vm=read_value(result,i,col)
                if i==0 and abs(vm-base_voltage[name])>0.0005:
                    raise ValueError(f"PV initial voltage {name}: {vm} vs independent load flow {base_voltage[name]}")
                curve.append(dict(step=i,load_scale=demand/first_demand,bus_id=name,vm_pu=vm))
    finally:
        result.Release()
    warnings=classified_messages(messages)
    summary=[str(m) for m in messages if re.search(r"(?:Base Case|基础工况)\s+\S+\s+>?\s*[-\d.]+\s*$",str(m),re.I)]
    peak=max(r["load_scale"] for r in curve)
    record={"result":result.GetFullName(),"rows":n,"initial_MW":first_demand,"last_sample_MW":demand,
            "maximum_sample_scale":peak,"native_summary":summary,"native_warnings":warnings}
    nose=None
    if len(summary)==1 and not warnings:
        match=re.search(r"(?:Base Case|基础工况)\s+(\S+)\s+([\d.]+)\s*$",summary[0],re.I)
        if match and abs(float(match[2])-peak*first_demand)<=0.11:
            nose={"load_scale_max":peak,"critical_bus":match[1]}
    return curve,nose,record
