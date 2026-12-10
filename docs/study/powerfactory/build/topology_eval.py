"""Compare the physically wired and initial switched T4 bus graphs with the handover."""
from collections import Counter, defaultdict


def _components(buses, branches):
    adj = {b: set() for b in buses}
    for a, b in branches:
        if a in adj and b in adj:
            adj[a].add(b)
            adj[b].add(a)
    unseen = set(buses)
    parts = []
    while unseen:
        stack = [min(unseen)]
        members = set()
        while stack:
            node = stack.pop()
            if node not in members:
                members.add(node)
                unseen.discard(node)
                stack.extend(adj[node] - members)
        parts.append(tuple(sorted(members)))
    return sorted(parts, key=lambda p: (-len(p), p)), adj


def evaluate(tables, raw):
    output = []
    fields = ("kind","id","connection","expected","actual","result","note","path")
    def emit(kind, oid, key, expected, actual, ok, note="", path=""):
        output.append(dict(zip(fields, (kind,oid,key,expected,actual,"通过" if ok else "未通过",note,path))))
    data = defaultdict(list)
    for r in raw["topology"]:
        data[r["id"],r["connection"]].append(r)
    reported = set()
    def verify(kind, oid, key, expected):
        reported.add((oid,key))
        records = data[oid,key]
        if len(records)!=1:
            emit(kind,oid,key,expected,"",False,f"要求唯一，实得 {len(records)} 条。")
            return ""
        r=records[0]
        ok=r["kind"]==kind and r["result"]=="通过" and r["actual"]==expected and bool(r["path"])
        emit(kind,oid,key,expected,r["actual"],ok,"",r["path"])
        return r["actual"]

    ports, planned = {}, {}
    pt_columns = {"line":("from_bus","to_bus"),"transformer":("hv_bus","lv_bus")}
    for kind, rows in tables.items():
        if kind=="bus":
            continue
        for row in rows:
            oid=next(iter(row.values()))
            if kind=="switch":
                if row["kind"]=="element":
                    members=("bus","element")
                else:
                    members=("bus","other_bus")
            else:
                members=pt_columns.get(kind,("bus",))
            planned[oid]={key:row[key] for key in members}
            ports[oid]={key:verify(kind,oid,key,row[key]) for key in members}
            if kind!="switch" or row["kind"]!="element":
                for key in members:
                    verify(kind,oid,key+".cubicle_object",oid)
            if row.get("switch","NA")!="NA":
                verify(kind,oid,"associated_switch.bus",row["bus"])
                verify(kind,oid,"associated_switch.element",oid)
            if kind=="external_grid":
                verify(kind,oid,"pcc_switch.bus",row["bus"])
                verify(kind,oid,"pcc_switch.pcc_bus",row["pcc_bus"])
    for key, records in data.items():
        if key not in reported:
            for rec in records:
                emit(rec["kind"],key[0],key[1],"待定位",rec["actual"],False,"原始连接记录无对应交接表接口。",rec["path"])

    names=[r["bus_id"] for r in tables["bus"]]
    actual_names=[p.rsplit("\\",1)[-1].rsplit(".",1)[0] for p in raw["inventory"]["bus"]]
    emit("network","T4","bus_inventory",",".join(sorted(names)),",".join(sorted(actual_names)),
         Counter(names)==Counter(actual_names),"核对全部物理母线名称和唯一性。")
    states, requested={},{}
    readings=defaultdict(list)
    for r in raw["values"]:
        if r["kind"]=="switch" and r["semantic"]=="closed":
            readings[r["id"]].append(r)
    for row in tables["switch"]:
        oid=row["switch_id"]
        requested[oid]=int(row["default_closed"])
        found=readings[oid]
        reading=found[0] if len(found)==1 else {}
        state=reading.get("actual")
        states[oid]=state
        ok=state in (0,1) and state==requested[oid] and reading.get("result")=="通过"
        emit("switch",oid,"default_closed",requested[oid],state,ok,"独立进程读回的初始分合位。",reading.get("object",""))

    def graph(port_map, state_map):
        end_open=set()
        physical, switched=[],[]
        for sw in tables["switch"]:
            k=sw["switch_id"]
            ends=port_map[k]
            if sw["kind"]=="element" and state_map[k]!=1:
                end_open.add((ends["element"],ends["bus"]))
        for kind in ("line","transformer","switch"):
            for row in tables[kind]:
                if kind=="switch" and row["kind"]!="bus_bus":
                    continue
                oid=next(iter(row.values()))
                terms=port_map[oid]
                a,b=(terms[c] for c in (pt_columns[kind] if kind!="switch" else ("bus","other_bus")))
                physical.append((a,b))
                closed=state_map[oid]==1 if kind=="switch" else (oid,a) not in end_open and (oid,b) not in end_open
                if closed:
                    switched.append((a,b))
        return physical,switched

    ephy,esw=graph(planned,requested)
    aphy,asw=graph(ports,states)
    physical_ok=all(r["result"]=="通过" for r in output if r["connection"]!="default_closed")
    switched_ok=all(r["result"]=="通过" for r in output)
    expect_phy,_=_components(names,ephy)
    got_phy,adj=_components(actual_names,aphy)
    for bus in sorted(names):
        neighbors=sorted(adj.get(bus,set()))
        emit("bus",bus,"physically_wired","至少连接另一母线","、".join(neighbors),bool(neighbors),
             "统计线路、两绕组变压器和母线间开关的邻接母线，包含分闸的物理支路。")
    def members(parts):
        return " | ".join(f"{len(part)} [{', '.join(part)}]" for part in parts)
    emit("network","T4","physical_components",members(expect_phy),members(got_phy),
         physical_ok and expect_phy==got_phy and len(got_phy)==1,
         "按接线图判断物理连通性，包含分闸支路。")
    expect_sw,_=_components(names,esw)
    got_sw,_=_components(actual_names,asw)
    emit("network","T4","initial_components",members(expect_sw),members(got_sw),
         switched_ok and expect_sw==got_sw,"使用实际初始开关状态。分闸的母联、PCC 或元件端会断开相应电气路径。")
    return output

