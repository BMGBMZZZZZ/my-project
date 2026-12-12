"""Independently read contacts, voltage thresholds and sequence voltages in W1."""
import argparse
import csv
import gzip
import hashlib
import io
import json
import math
from pathlib import Path

from offline_u2 import HERE, OUTPUTS, sequence_roots, listed_cases, extract

NATIVE = HERE / "native"
SEALED = OUTPUTS / "tr4_s7_f2_hardcap_20261211/S7_F2_1p1In_HardCap.pfd"
DIGEST = "6e6b043712c741a40b7e1c770fab5ba89fd13d1237dde64956035cef0f7af907"


def contents(p):
    return json.loads(p.read_text(encoding="utf-8-sig"))


def first(rows, key, low=False):
    return next(((i, t) for i, t, r in rows if (r[key] < .5 if low else r[key] > .5)), None)


def inspect(attempt):
    folder = NATIVE / attempt["folder"]
    log, = folder.glob("*.json")
    result = contents(log)
    prior = contents(OUTPUTS / attempt["source"])
    relay = result["expected"]
    assert attempt["state"] == "finished" and attempt["result"] == result["category"]
    assert result["case"] == attempt["case"] and result["Rf_ohm"] == attempt["R_ohm"]
    assert result["qualified_calc"] and not result["numerical_warnings"]
    assert all(c["rc"] == 0 and not c["errors"] for c in result["commands"])
    assert abs(result["last_s"] - prior["last_s"]) < 1e-6
    assert result["fault_readback"] == prior["fault_readback"]
    wave = log.with_name(result["trace"])
    with gzip.open(wave, "rt", encoding="utf-8", newline="") as f:
        samples = [(i, float(r["time_s"]) - .5, {k: float(v) for k, v in r.items()})
                   for i, r in enumerate(csv.DictReader(f), 2) if float(r["time_s"]) >= .5 - 1e-9]
    u2_early = [(t, r[relay + "_U2_secondary_V"] * math.sqrt(3) / 100, i)
                for i, t, r in samples if t <= .2 + 1e-9]
    early_delta = max(abs(v - sequence_roots(r, relay)[1])
                      for (_, v, _), (_, _, r) in zip(u2_early, samples))
    assert early_delta < 1e-5, (wave, early_delta)
    assert all((r[relay + "_permit"] > .5) == ((r[relay + "_line_permit"] > .5)
               or (r[relay + "_u2_permission"] > .5)) for _, _, r in samples)
    neg_on = first(samples, relay + "_u2_permission")
    neg_off = (first((x for x in samples if x[0] > neg_on[0]), relay + "_u2_permission", low=True)
               if neg_on else None)
    opened = first(samples, relay + "_closed", low=True)
    trips = first(samples, relay + "_trip")
    expected = result["opens_s"]
    assert (not expected and not opened) or (set(expected) == {relay} and opened
                                              and abs(opened[1] - expected[relay]) < 1e-8)
    for agent in ("LF1", "FX1", "BC10", "LF2"):
        if agent != relay:
            assert first(samples, agent + "_closed", low=True) is None
            if agent + "_trip" in samples[0][2]:
                assert first(samples, agent + "_trip") is None
    assert result["checks"]["current_limit"] and result["checks"]["no_PCS_trip"]
    assert first(samples, "PCS_trip") is None
    if opened:
        assert result["checks"]["healthy_recovery"] and trips
    if result["Rf_ohm"] == 0:
        assert opened and opened[1] < 2
    result_line = next(i for i, s in enumerate(log.read_text(encoding="utf-8-sig").splitlines(), 1)
                       if s.strip().startswith('"opens_s":'))
    sec = lambda e: "" if e is None else f"{e[1]:.9f}"
    peak = max(u2_early, key=lambda v: v[1])
    prev_t = prior["opens_s"].get(relay)
    return {"故障": attempt["case"].split("_")[0], "保护": relay, "电阻_Ω": result["Rf_ohm"],
            "组别": "金属性对照" if result["Rf_ohm"] == 0 else "高阻",
            "观察窗_s": f"{samples[-1][1]:.6f}", "原生U2最大_pu": f"{peak[1]:.9f}",
            "序分量重构最大差_pu": f"{early_delta:.9f}", "负序许可首次_s": sec(neg_on),
            "负序许可首次复归_s": sec(neg_off),
            "首段负序许可_ms": "" if not (neg_off and neg_on) else f"{(neg_off[1]-neg_on[1])*1000:.6f}",
            "线电压许可首次_s": sec(first(samples, relay + "_line_permit")),
            "跳令_s": sec(trips), "实际分位_s": sec(opened),
            "原分位_s": "" if prev_t is None else f"{prev_t:.9f}",
            "观察结论": "2 s内选择性切除" if opened and opened[1] <= 2 else
                           ("2 s后分位，健全侧恢复" if opened else "观察窗内保持合位"),
            "其余开关": "保持合位", "原生录波": wave.relative_to(HERE).as_posix(), "U2峰值行": peak[2],
            "负序许可行": neg_on[0] if neg_on else "", "复归行": neg_off[0] if neg_off else "",
            "分位行": opened[0] if opened else "", "窗末行": samples[-1][0],
            "原生摘要及行": f"{log.relative_to(HERE).as_posix()}:{result_line}",
            "历史摘要_相对outputs": attempt["source"]}


def main(write=False):
    with (HERE / "U2_10组.csv").open(encoding="utf-8-sig", newline="") as source:
        offline = list(csv.DictReader(source))
    computed = [{k: str(v) for k, v in extract(c).items()} for c in listed_cases()]
    assert len(offline) == 10 and computed == offline
    attempts = contents(NATIVE / "attempts.json")
    if len(attempts) != 14 or len({(r["case"], r["R_ohm"]) for r in attempts}) != 14:
        raise AssertionError("Unexpected run count")
    assert hashlib.sha256(SEALED.read_bytes()).hexdigest() == DIGEST
    rows = [inspect(r) for r in attempts]
    counts = [sum(r["观察结论"] == status for r in rows) for status in
              ("2 s内选择性切除", "2 s后分位，健全侧恢复", "观察窗内保持合位")]
    assert counts == [4, 4, 6]
    data = io.StringIO(newline="")
    writer = csv.DictWriter(data, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    archive = HERE / "PF_14组.csv"
    payload = data.getvalue().encode("utf-8-sig")
    if write:
        archive.write_bytes(payload)
    else:
        assert archive.read_bytes() == payload
    print("W1 verified: 10 high-resistance + 4 metallic; contacts, selectivity, sequence reconstruction, OR logic and frozen PFD hash.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    main(parser.parse_args().write)
