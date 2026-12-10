"""对独立重连后的原生回读执行本次交接验收。"""
from pathlib import Path
from collections import Counter
import csv
import json
import sys
from checklist_eval import evaluate as checklist
from topology_eval import evaluate as topology
from mapping_eval import evaluate as parameters, PARAMETER_KEYS, MAPPING_KEYS


def read(path):
    with path.open(encoding="utf-8-sig",newline="") as f:
        return list(csv.DictReader(f))


def write(path, rows, keys):
    with path.open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=keys,extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def evaluate_run(out,handover):
    raw=json.loads((out/"readback.json").read_text(encoding="utf8"))
    tables={p.stem:read(p) for p in sorted((handover/"build").glob("*.csv"))}
    verified=checklist(tables,read(handover/"build_checklist.csv"),raw)
    wiring=topology(tables,raw)
    mapping,details,diffs=parameters(tables,raw)
    write(out/"checklist.csv",verified,("group","item","expected","unit","actual","delta","status","note"))
    write(out/"field_mapping.csv",mapping,MAPPING_KEYS)
    write(out/"parameter_readback.csv",details,PARAMETER_KEYS)
    write(out/"parameter_differences.csv",diffs,PARAMETER_KEYS)
    write(out/"topology.csv",wiring,("kind","id","connection","expected","actual","path","result","note"))
    states=dict(Counter(x["status"] for x in verified))
    net=dict(Counter(x["result"] for x in wiring))
    status=dict(Counter(x["status"] for x in details))
    summary={"equipment":{k:len(v) for k,v in raw["inventory"].items()},"checklist":states,
             "topology":net,"mapping_columns":len(mapping),"source_column_count":sum(len(r[0]) for r in tables.values()),
             "parameter_rows":len(details),"parameter_status":status,"discrepancies":len(diffs),
             "direct_checks":dict(Counter(x["result"] for x in raw["values"])),"observation_errors":[r for r in raw["observations"] if r.get("error")],
             "context":raw["context"]}
    summary["accepted"]=bool(raw["context"].get("finished") and not raw["errors"] and set(states)<={"通过","仅资料核对"} and
                              set(net)=={"通过"} and len(diffs)==0 and summary["mapping_columns"]==summary["source_column_count"] and
                              set(summary["direct_checks"])=={"通过"} and not summary["observation_errors"])
    (out/"acceptance.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf8")
    return summary


if __name__=="__main__":
    result=evaluate_run(Path(sys.argv[1]),Path(sys.argv[2]))
    print(json.dumps(result,ensure_ascii=True))
    sys.exit(0 if result["accepted"] else 2)

