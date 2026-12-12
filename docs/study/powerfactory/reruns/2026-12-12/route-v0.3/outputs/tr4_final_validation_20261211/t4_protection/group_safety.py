"""Compare T3 budgets with applied group combinations and guarded fallback."""
import itertools
import json
from pathlib import Path

from weak_feed import write

HERE = Path(__file__).resolve().parent
DELAYS = ((300,200),(600,400),(900,600))
MECHANICAL_MS = 60
NATIVE_PICKUP_ALLOWANCE_MS = 10
NAMES = ("feeder","tie","incomer")


def command(level, group):
    return DELAYS[level][group-1] + NATIVE_PICKUP_ALLOWANCE_MS


def rows():
    results = []
    for groups in itertools.product((1,2),repeat=3):
        commands = [command(level,group) for level,group in enumerate(groups)]
        opened = [time+MECHANICAL_MS for time in commands]
        margin = [commands[level]-opened[level-1] for level in (1,2)]
        results.append(dict(**{f"{p}_group":g for p,g in zip(NAMES,groups)},
                            **{f"{p}_native_assumed_command_ms":t for p,t in zip(NAMES,commands)},
                            **{f"{p}_nominal_contact_ms":t for p,t in zip(NAMES,opened)},
                            tie_after_feeder_ms=margin[0], incomer_after_tie_ms=margin[1],
                            corresponding_min_time_budget_ms=min(margin),
                            chronological_selectivity=all(v > 0 for v in margin),
                            two_second_pcs_budget_ms=2000-max(opened)))
    return results


def guarded_cases():
    """Interlock faster upstream delay until consistent fresh downstream confirmation."""
    results = []
    for target, installed, ack in itertools.product((1,2),
        itertools.product((1,2),repeat=3),itertools.product((False,True),repeat=3)):
        # An all-ack message is only trusted with matching active-group readback.
        current_verified = all(ack) and all(g == target for g in installed)
        # Hold fallback to slower backup stages through the transition.
        # Keep the local feeder's active-group time. The fast backup is released
        # only where both active groups and fresh acknowledgements are complete.
        overrides = []
        for stage, level in enumerate(NAMES):
            overrides.append(DELAYS[stage][installed[stage]-1]
                             if level == "feeder" or current_verified else DELAYS[stage][0])
        margin_tie = overrides[1] - (overrides[0]+MECHANICAL_MS)
        margin_incomer = overrides[2] - (overrides[1]+MECHANICAL_MS)
        results.append(dict(requested=target, installed="".join(str(g) for g in installed),
                            acknowledgements="".join(str(int(x)) for x in ack), all_confirmed=current_verified,
                            resolved_delays_ms=";".join(str(x) for x in overrides), tie_margin_ms=margin_tie,
                            incomer_margin_ms=margin_incomer, selective=margin_tie>0 and margin_incomer>0))
    return results


if __name__ == "__main__":
    unguarded = rows()
    guarded = guarded_cases()
    write("mixed_group_t3_budget.csv",unguarded)
    write("group_guard_logic.csv",guarded)
    assert len(guarded) == 128 and all(r["selective"] for r in guarded)
    report = dict(mixed_timing_cases=len(unguarded),
                  negative_tie_to_transformer_cases=sum(r["incomer_after_tie_ms"]<0 for r in unguarded),
                  smallest_tie_clear_margin_ms=min(r["tie_after_feeder_ms"] for r in unguarded),
                  smallest_transformer_clear_margin_ms=min(r["incomer_after_tie_ms"] for r in unguarded),
                  guard_logic_cases=len(guarded),
                  smallest_guarded_clear_margin_ms=min(min(r["tie_margin_ms"],r["incomer_margin_ms"])
                                                        for r in guarded))
    (HERE/"group_logic_summary.json").write_text(json.dumps(report,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(report))
