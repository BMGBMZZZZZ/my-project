"""Checks that need no power flow: structure, element data, phase shifts.

Every rule here is relative to the network it runs on (peers at the same
voltage level, the rating of what feeds a bus), not a fixed band of "sane"
values: networks converted from other formats carry values that fixed bands
flag wholesale.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandapower.topology as top
import pandas as pd

from .model import NETWORK, Diagnostic, Edit, Fix, Location
from .network import apparent_power, bus_label, graph, in_service

#: A value this many times the median of its peers ...
OUTLIER_RATIO = 100.0
#: ... and this many times the largest of them is treated as a slip, not as spread.
STANDS_ALONE = 5.0
#: Peers needed before a median means anything.
MIN_PEERS = 5
#: Ratings above this (MVA or kA) are placeholders, as format converters write them.
PLACEHOLDER_MVA = 3000.0
#: Short-circuit voltage of power transformers on their own rating, in percent.
VK_USUAL = (1.0, 40.0)
#: Columns that hold a bus index, per element table.
BUS_COLUMNS = {
    "load": ["bus"], "sgen": ["bus"], "gen": ["bus"], "ext_grid": ["bus"], "shunt": ["bus"], "storage": ["bus"],
    "ward": ["bus"], "xward": ["bus"], "motor": ["bus"], "switch": ["bus"],
    "line": ["from_bus", "to_bus"], "trafo": ["hv_bus", "lv_bus"], "trafo3w": ["hv_bus", "mv_bus", "lv_bus"],
    "impedance": ["from_bus", "to_bus"], "dcline": ["from_bus", "to_bus"],
}
#: Numeric columns pandapower reads for the power flow, per element table.
NUMERIC = {
    "bus": ["vn_kv"],
    "load": ["p_mw", "q_mvar", "scaling"], "sgen": ["p_mw", "q_mvar", "scaling"], "storage": ["p_mw", "q_mvar", "scaling"],
    "gen": ["p_mw", "vm_pu", "scaling"], "ext_grid": ["vm_pu", "va_degree"],
    "shunt": ["p_mw", "q_mvar", "vn_kv"], "ward": ["ps_mw", "qs_mvar", "pz_mw", "qz_mvar"],
    "xward": ["ps_mw", "qs_mvar", "pz_mw", "qz_mvar", "r_ohm", "x_ohm", "vm_pu"],
    "line": ["length_km", "r_ohm_per_km", "x_ohm_per_km", "c_nf_per_km", "parallel"],
    "trafo": ["sn_mva", "vn_hv_kv", "vn_lv_kv", "vk_percent", "vkr_percent", "pfe_kw", "i0_percent", "shift_degree", "parallel"],
    "trafo3w": ["sn_hv_mva", "sn_mv_mva", "sn_lv_mva", "vn_hv_kv", "vn_mv_kv", "vn_lv_kv", "vk_hv_percent", "vk_mv_percent",
                "vk_lv_percent", "vkr_hv_percent", "vkr_mv_percent", "vkr_lv_percent", "pfe_kw", "i0_percent"],
    "impedance": ["rft_pu", "xft_pu", "rtf_pu", "xtf_pu", "sn_mva"],
    "dcline": ["p_mw", "loss_percent", "loss_mw", "vm_from_pu", "vm_to_pu"],
}


def run_static_checks(net: Any, options: dict[str, Any] | None = None) -> list[Diagnostic]:
    options = options or {}
    found: list[Diagnostic] = []
    # Later checks read values the first two vouch for; stop if those fail.
    for check in (missing_values, dangling_references):
        found.extend(_guarded(check, net))
    if any(d.severity == "error" for d in found):
        return found
    rules = [reference_and_supply, switches_across_voltage_levels, standard_types, line_data, line_charging, transformer_data,
             voltage_setpoints, voltage_levels, load_signs, injections_beyond_supply]
    if options.get("calculate_voltage_angles", True):
        rules.append(phase_shifts)  # without angles pandapower ignores the shifts
    for check in rules:
        found.extend(_guarded(check, net, options))
    return found


def _guarded(check: Any, net: Any, options: dict[str, Any] | None = None) -> list[Diagnostic]:
    """One rule that cannot cope with the data must not take the report down."""
    try:
        return check(net, options) if check is line_data else check(net)
    except Exception as err:  # noqa: BLE001 - reported, not hidden
        return [Diagnostic(
            "PU0900", "note", f"the check '{check.__name__}' could not be applied to this network", Location(NETWORK),
            evidence=[f"{type(err).__name__}: {err}"[:200], "a column it needs is missing or holds something unexpected"],
            confidence=0.1,
        )]


def _number(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float("nan")


def _wrap(angle: float) -> float:
    """Angle in degrees wrapped to (-180, 180]."""
    return -((-angle + 180.0) % 360.0 - 180.0)


def _level(net: Any, bus: int) -> float:
    return float(net.bus.vn_kv.at[bus])


def _close(a: float, b: float, tolerance: float = 0.25) -> bool:
    """Whether two voltages are the same level: symmetric, and exactly 5 %
    apart (10.5 against 10 kV, the usual rated voltage of a generator or
    transformer) still counts with the 6 % used for levels."""
    a, b = abs(float(a)), abs(float(b))
    return max(a, b) > 0 and abs(a - b) <= tolerance * max(a, b) + 1e-9


def _placeholder(rating: float) -> bool:
    """Ratings that stand for "no limit": not a number, absurdly large, or all
    nines (99999, 9900, 99.999), as format converters write them."""
    if not np.isfinite(rating) or rating <= 0 or rating > PLACEHOLDER_MVA:
        return True
    return bool(rating / 10.0 ** np.floor(np.log10(rating)) >= 9.9)


def _standouts(values: Any) -> dict[Any, float]:
    """Rows that tower over their peers: at most three, each at least
    OUTLIER_RATIO times the median of the rest and separated from the largest
    of the rest by a factor of STANDS_ALONE. Returns row -> ratio to that median."""
    positive = values[values > 0].sort_values(ascending=False)
    for count in (3, 2, 1):
        rest = positive.iloc[count:]
        if len(rest) < MIN_PEERS:
            continue
        lowest_out, median = float(positive.iloc[count - 1]), float(rest.median())
        if lowest_out >= STANDS_ALONE * float(rest.iloc[0]) and lowest_out >= OUTLIER_RATIO * median:
            return {index: float(value) / median for index, value in positive.iloc[:count].items()}
    return {}


def _fits_after(value: float, rest: Any, divisor: float = 1000.0) -> bool:
    """Whether the value divided by a unit factor falls among its peers."""
    rest = rest[rest > 0]
    return len(rest) > 0 and float(rest.min()) / 3.0 <= value / divisor <= float(rest.max()) * 3.0


# --------------------------------------------------------------------- values
def missing_values(net: Any) -> list[Diagnostic]:
    found = []
    for table, columns in NUMERIC.items():
        if table not in net or not len(net[table]):
            continue
        rows = in_service(net[table])
        for column in columns:
            if column not in rows.columns:
                continue
            values = pd.to_numeric(rows[column], errors="coerce")
            for index in rows.index[~np.isfinite(values.to_numpy(dtype=float))]:
                raw = rows[column].at[index]
                found.append(Diagnostic(
                    "PU0212", "error", f"{table}.{column} has no usable value",
                    Location(table, int(index), column), value=raw if isinstance(raw, str) else _number(raw),
                    evidence=["a missing, infinite or non-numeric entry here reaches the solver as NaN; "
                              "pandapower then reports non-convergence or a FloatingPointError without naming the element"],
                    confidence=0.95,
                ))
    return found


def dangling_references(net: Any) -> list[Diagnostic]:
    found = []
    buses = set(net.bus.index)

    def report(table: str, index: Any, column: str, value: Any, missing: str) -> None:
        found.append(Diagnostic(
            "PU0104", "error", f"{table} refers to a {missing} that does not exist",
            Location(table, int(index), column), value=None if pd.isna(value) else int(value),
            evidence=[f"net.{missing} has no row with index {value}"], confidence=0.95,
        ))

    for table, columns in BUS_COLUMNS.items():
        if table not in net or not len(net[table]):
            continue
        for column in columns:
            if column not in net[table].columns:
                continue
            for index, bus in net[table][column].items():
                if pd.isna(bus) or bus not in buses:
                    report(table, index, column, bus, "bus")
    targets = {"b": ("bus", buses), "l": ("line", set(net.line.index)), "t": ("trafo", set(net.trafo.index)),
               "t3": ("trafo3w", set(net.trafo3w.index))}
    for index, switch in net.switch.iterrows():
        name, known = targets.get(switch.et, (None, None))
        if name is not None and (pd.isna(switch.element) or switch.element not in known):
            report("switch", index, "element", switch.element, name)
    return found


# ------------------------------------------------------------- standard types
STANDARD = {
    "line": ("r_ohm_per_km", "x_ohm_per_km", "c_nf_per_km", "max_i_ka"),
    "trafo": ("sn_mva", "vn_hv_kv", "vn_lv_kv", "vk_percent", "vkr_percent", "shift_degree"),
}


def standard_types(net: Any) -> list[Diagnostic]:
    """Elements whose values differ from the standard type they refer to."""
    library = net.get("std_types", {})
    per_element: dict[tuple[str, int], list[tuple[str, float, float]]] = {}
    per_column: dict[tuple[str, str], int] = {}
    for table, columns in STANDARD.items():
        rows = in_service(net[table])
        if "std_type" not in rows.columns:
            continue
        known = library.get(table, {})
        for index, row in rows.iterrows():
            standard = known.get(row.std_type) if isinstance(row.std_type, str) else None
            if not standard:
                continue
            for column in columns:
                if column not in standard or column not in rows.columns:
                    continue
                expected, actual = _number(standard[column]), _number(row[column])
                if not (np.isfinite(expected) and np.isfinite(actual)) or abs(actual - expected) <= 0.01 * max(abs(expected), 1e-9):
                    continue
                per_element.setdefault((table, int(index)), []).append((column, actual, expected))
                per_column[(table, column)] = per_column.get((table, column), 0) + 1

    found = []
    # A whole column that differs is a unit or a deliberate choice, not a slip per row.
    wide = {key for key, count in per_column.items() if count > max(3, 0.05 * len(in_service(net[key[0]])))}
    for table, column in sorted(wide):
        members = [(index, a, e) for (t, index), items in per_element.items() if t == table for c, a, e in items if c == column]
        index, actual, expected = members[0]
        found.append(Diagnostic(
            "PU0213", "note", f"{table}.{column} differs from the standard types in {len(members)} rows",
            Location(table, None, column), related=[Location(table, i, column) for i, _, _ in members[:5]],
            evidence=[f"{table}[{index}] has {actual:g}; its standard type gives {expected:g}"],
            cause="a unit or a factor applied to the whole column, or values set on purpose", confidence=0.4,
            fixes=[Fix("restore the values of the standard types", [Edit(table, i, column, e) for i, _, e in members])],
        ))
    for (table, index), items in per_element.items():
        items = [item for item in items if (table, item[0]) not in wide]
        if not items:
            continue
        # A value from a test report differs by per cent; a slip by factors.
        far = any(e == 0 or a == 0 or a / e < 0 or not 1.0 / 3.0 <= a / e <= 3.0 for _, a, e in items)
        column, actual, _ = items[0]
        found.append(Diagnostic(
            "PU0213", "warning" if far else "note",
            f"{table} differs from its standard type in " + ", ".join(c for c, _, _ in items),
            Location(table, index, column), value=actual, context=f'std_type "{net[table].std_type.at[index]}"',
            evidence=[f"{c} = {a:g}; the standard type gives {e:g}" for c, a, e in items],
            cause="a value edited after the element was created from its type: on purpose, as from a test report, or by a slip",
            fixes=[Fix("restore the values of the standard type", [Edit(table, index, c, e) for c, _, e in items])],
            confidence=0.75 if far else 0.3,
        ))
    return found


# ------------------------------------------------------------------ structure
def reference_and_supply(net: Any) -> list[Diagnostic]:
    grids = in_service(net.ext_grid)
    slack_gens = in_service(net.gen)
    slack_gens = slack_gens[slack_gens.slack.fillna(False).astype(bool)] if "slack" in slack_gens.columns else slack_gens.iloc[:0]
    live_buses = set(net.bus.index[net.bus.in_service.fillna(False).astype(bool)])
    sources = [b for b in list(grids.bus) + list(slack_gens.bus) if b in live_buses]
    if not sources:
        out = net.ext_grid.index[~net.ext_grid.in_service.fillna(False).astype(bool)]
        fixes = [Fix("put every external grid back in service", [Edit("ext_grid", int(i), "in_service", True) for i in out])] \
            if len(out) > 1 else []
        fixes += [Fix(f"put ext_grid {i} back in service", [Edit("ext_grid", int(i), "in_service", True)]) for i in out[:3]]
        return [Diagnostic(
            "PU0101", "error", "the network has no reference: no external grid is in service",
            Location("ext_grid"), evidence=[
                f"{len(net.ext_grid)} external grid(s) defined, none in service on a live bus",
                "without a reference bus voltage angles are undetermined; pandapower raises a UserWarning",
            ], fixes=fixes, confidence=0.99,
        )]

    unsupplied = {int(b) for b in top.unsupplied_buses(net)} & live_buses
    if not unsupplied:
        return []
    mg = graph(net)
    found = []
    for component in sorted(top.connected_components(mg.subgraph(unsupplied)), key=lambda c: (-len(c), min(c))):
        component = set(component)
        loads = in_service(net.load)
        loads = loads[loads.bus.isin(component)]
        gens = [in_service(net[t])[in_service(net[t]).bus.isin(component)] for t in ("sgen", "gen")]
        p_load = float((loads.p_mw * loads.get("scaling", 1.0)).sum())
        p_gen = float(sum((g.p_mw * g.get("scaling", 1.0)).sum() for g in gens))
        carries_power = abs(p_load) + abs(p_gen) > 0
        first = min(component)
        spare = not carries_power and len(component) == 1 and not len(loads) and not sum(len(g) for g in gens)
        found.append(Diagnostic(
            "PU0102", "error" if carries_power else "note" if spare else "warning",
            f"{len(component)} bus(es) are cut off from every external grid",
            Location("bus", first), context=bus_label(net, first),
            related=[Location("bus", b) for b in sorted(component - {first})[:5]]
            + [Location("load", int(i)) for i in loads.index[:5]],
            evidence=[
                f"the section holds {p_load:.3g} MW of load in {len(loads)} load(s) and {p_gen:.3g} MW of generation",
                "pandapower drops such a section silently: runpp reports success, these buses get NaN "
                "and their loads disappear from the balance",
            ],
            cause="an open switch or an out-of-service branch separates the section from its supply",
            fixes=_reconnections(net, component, unsupplied),
            confidence=0.9 if carries_power else 0.5,
        ))
    return found


def _reconnections(net: Any, component: set[int], unsupplied: set[int]) -> list[Fix]:
    """Open switches and out-of-service branches that bridge to a supplied bus."""
    def bridges(a: int, b: int) -> bool:
        return (a in component and b not in unsupplied) or (b in component and a not in unsupplied)

    fixes = []
    for index, switch in net.switch[~net.switch.closed.astype(bool)].iterrows():
        if switch.et == "b":
            ends = (switch.bus, switch.element)
        elif switch.et == "l" and switch.element in net.line.index:
            ends = (net.line.from_bus.at[switch.element], net.line.to_bus.at[switch.element])
        elif switch.et == "t" and switch.element in net.trafo.index:
            ends = (net.trafo.hv_bus.at[switch.element], net.trafo.lv_bus.at[switch.element])
        else:
            continue
        if bridges(int(ends[0]), int(ends[1])):
            fixes.append(Fix(f"close switch {index}", [Edit("switch", int(index), "closed", True)]))
    for table, a, b in (("line", "from_bus", "to_bus"), ("trafo", "hv_bus", "lv_bus")):
        for index, row in net[table][~net[table].in_service.astype(bool)].iterrows():
            if bridges(int(row[a]), int(row[b])):
                fixes.append(Fix(f"put {table} {index} back in service", [Edit(table, int(index), "in_service", True)]))
    return fixes[:4]


def switches_across_voltage_levels(net: Any) -> list[Diagnostic]:
    found = []
    closed = net.switch[(net.switch.et == "b") & net.switch.closed.astype(bool)]
    for index, switch in closed.iterrows():
        a, b = int(switch.bus), int(switch.element)
        va, vb = _level(net, a), _level(net, b)
        if not _close(va, vb, 0.06):
            found.append(Diagnostic(
                "PU0103", "error", "a closed bus-bus switch joins two voltage levels",
                Location("switch", int(index)), context=f"{bus_label(net, a)} to {bus_label(net, b)}",
                related=[Location("bus", a), Location("bus", b)],
                evidence=[f"a bus-bus switch makes its two buses one node; here that fuses {va:g} kV with {vb:g} kV",
                          "pandapower merges them without a message; the power flow then fails or returns nonsense"],
                cause="the switch is attached to the wrong bus, or one bus has the wrong vn_kv",
                fixes=[Fix(f"open switch {index}", [Edit("switch", int(index), "closed", False)])],
                confidence=0.95,
            ))
    return found


# ---------------------------------------------------------------- line values
def line_data(net: Any, options: dict[str, Any] | None = None) -> list[Diagnostic]:
    found = []
    dc_start = (options or {}).get("init", "dc") in ("dc", "auto")
    lines = in_service(net.line)
    negative_r = lines.index[lines.r_ohm_per_km < 0]
    lone = len(negative_r) <= max(1, 0.02 * len(lines))
    if not lone:
        found.append(Diagnostic(
            "PU0204", "note", f"{len(negative_r)} of {len(lines)} lines have a negative resistance",
            Location("line", None, "r_ohm_per_km"), related=[Location("line", int(i), "r_ohm_per_km") for i in negative_r[:5]],
            evidence=["as the branches of a network equivalent do; a single one would be reported as a sign slip"], confidence=0.3,
        ))
    for index, line in lines.iterrows():
        where = f"{bus_label(net, int(line.from_bus))} to bus {int(line.to_bus)}"
        if line.x_ohm_per_km == 0 or line.length_km == 0:
            column = "length_km" if line.length_km == 0 else "x_ohm_per_km"
            found.append(Diagnostic(
                "PU0201", "error", "line has no reactance", Location("line", int(index), column),
                value=float(line[column]), context=where,
                evidence=["pandapower's DC start divides by the branch reactance and stops with "
                          "FloatingPointError('divide by zero encountered in divide') without naming the line"] if dc_start else
                         ["with a DC start pandapower would divide by the branch reactance and stop; "
                          "with the start chosen here it may still solve"],
                cause="a missing value entered as 0, or two buses that should be one bus (use a bus-bus switch)",
                confidence=0.95,
            ))
        for column in ("r_ohm_per_km", "length_km"):
            if line[column] < 0 and (lone or column == "length_km"):
                found.append(Diagnostic(
                    "PU0202", "error", f"line has a negative {column}", Location("line", int(index), column),
                    value=float(line[column]), context=where,
                    cause="a sign slip; a negative series resistance injects power", confidence=0.9,
                    fixes=[Fix("flip the sign", [Edit("line", int(index), column, float(-line[column]))])],
                ))
        if line.x_ohm_per_km < 0:
            # Series compensation and network equivalents have negative reactance.
            found.append(Diagnostic(
                "PU0204", "note", "line has a negative reactance", Location("line", int(index), "x_ohm_per_km"),
                value=float(line.x_ohm_per_km), context=where,
                evidence=["correct for a series capacitor or an equivalent; a sign slip otherwise"], confidence=0.3,
            ))

    levels = lines.from_bus.map(net.bus.vn_kv)
    z_total = np.hypot(lines.r_ohm_per_km, lines.x_ohm_per_km) * lines.length_km / lines.parallel
    for level_kv, group in lines.groupby(levels):
        long = _standouts(group.length_km)
        rest = group.length_km.drop(list(long))
        for index, ratio in long.items():
            line = group.loc[index]
            slip = _fits_after(float(line.length_km), rest)
            found.append(Diagnostic(
                "PU0203", "note", f"line is {ratio:.0f} times as long as its peers",
                Location("line", int(index), "length_km"), value=float(line.length_km), unit="km",
                context=f"{bus_label(net, int(line.from_bus))} to bus {int(line.to_bus)}",
                evidence=[f"the other {len(rest)} lines at {level_kv:g} kV: median {rest.median():.3g} km, longest {rest.max():.3g} km"],
                cause="a factor of this size suggests metres entered as kilometres; a long line among short ones looks the same"
                if slip else None,
                fixes=[Fix("divide the length by 1000, if it was meant in metres",
                           [Edit("line", int(index), "length_km", float(line.length_km) / 1000.0)])] if slip else [],
                confidence=0.35,
            ))
        heavy = _standouts(z_total.loc[group.index])
        rest = z_total.loc[group.index].drop(list(heavy))
        for index, ratio in heavy.items():
            if index in long:
                continue
            line = group.loc[index]
            found.append(Diagnostic(
                "PU0206", "note", f"line impedance is {ratio:.0f} times that of its peers",
                Location("line", int(index)), value=float(z_total.at[index]), unit="ohm",
                context=f"{bus_label(net, int(line.from_bus))} to bus {int(line.to_bus)}",
                evidence=[f"the other {len(rest)} lines at {level_kv:g} kV: median {rest.median():.3g} ohm, largest {rest.max():.3g} ohm"],
                cause="a long line among short ones, a total impedance entered where a per-kilometre value is expected, or a unit slip",
                confidence=0.3,
            ))
    return found


# --------------------------------------------------------- transformer values
def line_charging(net: Any) -> list[Diagnostic]:
    """Lines that would generate more reactive power than they can carry."""
    lines = in_service(net.line)
    if lines.empty or "c_nf_per_km" not in lines.columns:
        return []
    kv = lines.from_bus.map(net.bus.vn_kv)
    frequency = float(net.get("f_hz", 50.0))
    charging = 2.0 * np.pi * frequency * lines.c_nf_per_km * 1e-9 * lines.length_km * lines.parallel * kv ** 2
    derating = lines.df if "df" in lines.columns else 1.0
    rating = np.sqrt(3.0) * kv * lines.max_i_ka * derating * lines.parallel
    credible = ~lines.max_i_ka.map(lambda value: _placeholder(float(value))).astype(bool)
    over = lines.index[credible & (charging > rating)]
    if len(over) == 0:
        return []

    def divided(indices: Any) -> list[Edit]:
        return [Edit("line", int(i), "c_nf_per_km", float(lines.c_nf_per_km.at[i]) / 1000.0) for i in indices]

    if len(over) > max(3, 0.05 * len(lines)):
        typical = float((charging[over] / rating[over]).median())
        return [Diagnostic(
            "PU0211", "error", f"{len(over)} of {len(lines)} lines generate more reactive power than they can carry",
            Location("line", None, "c_nf_per_km"), value=float(lines.c_nf_per_km.median()), unit="nF/km (median)",
            related=[Location("line", int(i), "c_nf_per_km") for i in over[:5]],
            evidence=[f"charging power at nominal voltage is typically {typical:.1f} times the thermal rating of the line"],
            cause="c_nf_per_km a factor of 1000 too large throughout: picofarads or a per-metre value entered as nF/km",
            fixes=[Fix("divide c_nf_per_km of every line by 1000", divided(lines.index[lines.c_nf_per_km > 0]))],
            confidence=0.9,
        )]
    found = []
    for i in over:
        ratio = float(charging.at[i] / rating.at[i])
        slip = ratio > 3.0
        found.append(Diagnostic(
            "PU0211", "error" if slip else "note",
            "line generates far more reactive power than it can carry" if slip else "line's charging power exceeds its thermal rating",
            Location("line", int(i), "c_nf_per_km"), value=float(lines.c_nf_per_km.at[i]), unit="nF/km",
            context=f"{bus_label(net, int(lines.from_bus.at[i]))} to bus {int(lines.to_bus.at[i])}",
            evidence=[f"charging power at nominal voltage: {charging.at[i]:.3g} Mvar; thermal rating: {rating.at[i]:.3g} MVA"]
            + ([] if slip else ["possible for a long cable, which is then beyond its critical length; a unit slip otherwise"]),
            cause="a unit slip in c_nf_per_km or in length_km" if slip else None,
            fixes=[Fix("divide c_nf_per_km by 1000", divided([i]))] if slip else [], confidence=0.8 if slip else 0.3,
        ))
    return found


def transformer_data(net: Any) -> list[Diagnostic]:
    found = []
    trafos = in_service(net.trafo)
    # Short-circuit voltages mean something only on a real rating.
    credible = trafos.loc[np.array([not _placeholder(float(rating)) for rating in trafos.sn_mva], dtype=bool)]
    usual = credible.vk_percent.between(*VK_USUAL)
    for index, t in trafos.iterrows():
        hv, lv = int(t.hv_bus), int(t.lv_bus)
        where = f"{bus_label(net, hv)} to {bus_label(net, lv)}"
        if t.vk_percent == 0:
            found.append(Diagnostic(
                "PU0205", "error", "transformer has no short-circuit voltage",
                Location("trafo", int(index), "vk_percent"), value=0.0, unit="%", context=where,
                evidence=["a transformer with vk_percent = 0 has no series impedance; pandapower divides by it"],
                cause="a missing value entered as 0", confidence=0.95,
            ))
        elif abs(t.vkr_percent) > abs(t.vk_percent):
            found.append(Diagnostic(
                "PU0205", "error", "transformer short-circuit data is impossible",
                Location("trafo", int(index), "vkr_percent"), value=float(t.vkr_percent), unit="%", context=where,
                evidence=[f"vkr_percent = {t.vkr_percent:g} exceeds vk_percent = {t.vk_percent:g}: "
                          "the resistive part of an impedance cannot exceed the impedance",
                          "pandapower stops with FloatingPointError('invalid value encountered ...') without naming the transformer"],
                cause="vk_percent and vkr_percent swapped, or a unit slip in one of them", confidence=0.95,
            ))
        elif t.vk_percent < 0:
            # pandapower reads a negative vk_percent as a negative reactance:
            # the star equivalent of a three-winding transformer has one.
            found.append(Diagnostic(
                "PU0204", "note", "transformer has a negative short-circuit voltage",
                Location("trafo", int(index), "vk_percent"), value=float(t.vk_percent), unit="%", context=where,
                evidence=["correct for a branch of an equivalent; a sign slip otherwise"], confidence=0.3,
            ))
        elif index in credible.index and not _close(t.vn_hv_kv, t.vn_lv_kv, 0.06):
            # (between equal voltage levels sits a regulator, whose impedance is small by design)
            vk = float(t.vk_percent)
            others = credible.vk_percent.drop(index)
            absurd = vk < 0.1 or vk > 100.0
            if len(others) >= MIN_PEERS:
                # Only where the rest of the network keeps to the convention
                # is a value outside it a finding.
                ratio = vk / float(others.median())
                odd = usual.drop(index).mean() >= 0.9 and not usual.at[index] and (ratio >= 5.0 or ratio <= 0.2)
                basis = (f"the other {len(others)} transformers have {others.quantile(0.1):.3g} to "
                         f"{others.quantile(0.9):.3g} % (10th to 90th percentile)")
            else:
                odd = absurd
                basis = "power transformers have short-circuit voltages of roughly 4 to 20 % on their own rating"
            if odd:
                found.append(Diagnostic(
                    "PU0207", "error" if absurd else "warning", "transformer short-circuit voltage is out of range",
                    Location("trafo", int(index), "vk_percent"), value=vk, unit="%", context=where, evidence=[basis],
                    cause="per-unit entered as percent, a factor of ten, or a value given on another base",
                    confidence=0.7 if absurd else 0.4,
                ))

        v_hv, v_lv = _level(net, hv), _level(net, lv)
        if not (_close(t.vn_hv_kv, v_hv) and _close(t.vn_lv_kv, v_lv)):
            if _close(t.vn_hv_kv, v_lv) and _close(t.vn_lv_kv, v_hv):
                found.append(Diagnostic(
                    "PU0208", "error", "transformer is connected the wrong way round",
                    Location("trafo", int(index), "hv_bus"), value=hv, context=where,
                    related=[Location("trafo", int(index), "lv_bus")],
                    evidence=[f"its {t.vn_hv_kv:g} kV side sits on a {v_hv:g} kV bus and its {t.vn_lv_kv:g} kV side on a {v_lv:g} kV bus"],
                    cause="hv_bus and lv_bus swapped",
                    fixes=[Fix("swap hv_bus and lv_bus",
                               [Edit("trafo", int(index), "hv_bus", lv), Edit("trafo", int(index), "lv_bus", hv)])],
                    confidence=0.95,
                ))
            else:
                side, rated, bus, level = (("vn_hv_kv", t.vn_hv_kv, hv, v_hv) if not _close(t.vn_hv_kv, v_hv)
                                           else ("vn_lv_kv", t.vn_lv_kv, lv, v_lv))
                found.append(Diagnostic(
                    "PU0209", "error", "transformer rated voltage does not match its bus",
                    Location("trafo", int(index), side), value=float(rated), unit="kV", context=where,
                    related=[Location("bus", bus, "vn_kv")],
                    evidence=[f"the bus it is connected to has vn_kv = {level:g}; the off-nominal ratio would be {rated / level:.3g}"],
                    cause="the wrong bus, the wrong bus voltage, or a unit slip (V for kV)", confidence=0.85,
                ))

        tap, low, high = (_number(t.get(name)) for name in ("tap_pos", "tap_min", "tap_max"))
        if np.isfinite(tap):
            if np.isfinite(low) and np.isfinite(high) and not low <= tap <= high:
                nearest = float(min(max(tap, low), high))
                found.append(Diagnostic(
                    "PU0210", "error", "tap position is outside the tap changer's range",
                    Location("trafo", int(index), "tap_pos"), value=float(tap), context=where,
                    evidence=[f"the tap changer goes from {low:g} to {high:g}"],
                    fixes=[Fix(f"set the nearest end position, {nearest:g}", [Edit("trafo", int(index), "tap_pos", nearest)])],
                    confidence=0.9,
                ))
    return found


# ------------------------------------------------------------------ setpoints
def voltage_setpoints(net: Any) -> list[Diagnostic]:
    found = []
    node = _nodes(net)
    by_node: dict[int, list[tuple[str, int, float, int]]] = {}
    for table in ("ext_grid", "gen"):
        for index, row in in_service(net[table]).iterrows():
            bus, vm = int(row.bus), float(row.vm_pu)
            by_node.setdefault(node.get(bus, bus), []).append((table, int(index), vm, bus))
            if not 0.85 <= vm <= 1.15:
                far = not 0.8 <= vm <= 1.2
                in_kv = _close(vm, _level(net, bus), 0.15)
                found.append(Diagnostic(
                    "PU0220", "error" if far else "warning",
                    "voltage setpoint is far from 1 p.u." if far else "voltage setpoint is unusual",
                    Location(table, int(index), "vm_pu"), value=vm, unit="p.u.", context=bus_label(net, bus),
                    evidence=["a setpoint outside 0.8 to 1.2 p.u. is no operating value"] if far else
                             ["setpoints outside 0.85 to 1.15 p.u. are rare in operation"],
                    cause=("kilovolts entered where per-unit is expected" if in_kv else "a slip in the setpoint") if far else None,
                    fixes=[Fix("set 1.0 p.u.", [Edit(table, int(index), "vm_pu", 1.0)])] if far else [],
                    confidence=0.9 if far else 0.4,
                ))
    for controllers in by_node.values():
        if len({round(vm, 6) for _, _, vm, _ in controllers}) > 1:
            table, index, vm, bus = controllers[0]
            apart = len({b for _, _, _, b in controllers}) > 1
            found.append(Diagnostic(
                "PU0221", "error", "two voltage controllers at one bus disagree",
                Location(table, index, "vm_pu"), value=vm, unit="p.u.", context=bus_label(net, bus),
                related=[Location(t, i, "vm_pu") for t, i, _, _ in controllers[1:]],
                evidence=["setpoints: " + ", ".join(f"{t}[{i}] = {v:g}" + (f" at bus {b}" if apart else "") for t, i, v, b in controllers)]
                + (["their buses are joined by closed bus-bus switches and are one node"] if apart else [])
                + ["pandapower raises a UserWarning as an exception and does not run"],
                confidence=0.95,
            ))
    return found


def voltage_levels(net: Any) -> list[Diagnostic]:
    """Lines whose two ends have different nominal voltages."""
    lines = in_service(net.line)
    mismatched = [(int(i), int(l.from_bus), int(l.to_bus)) for i, l in lines.iterrows()
                  if not _close(_level(net, int(l.from_bus)), _level(net, int(l.to_bus)), 0.06)]
    if not mismatched:
        return []
    incident: dict[int, list[int]] = {}
    for index, line in lines.iterrows():
        for bus in (int(line.from_bus), int(line.to_bus)):
            incident.setdefault(bus, []).append(int(index))
    bad_lines = {i for i, _, _ in mismatched}
    found, blamed = [], set()
    for index, a, b in mismatched:
        # The odd one out is the bus all of whose lines disagree with it.
        odd = [bus for bus in (a, b) if all(i in bad_lines for i in incident[bus])]
        if len(odd) == 1:
            bus, other = odd[0], (b if odd[0] == a else a)
            if bus in blamed:
                continue
            blamed.add(bus)
            found.append(Diagnostic(
                "PU0230", "error", "bus nominal voltage disagrees with every line connected to it",
                Location("bus", bus, "vn_kv"), value=_level(net, bus), unit="kV", context=bus_label(net, bus),
                related=[Location("line", i) for i in incident[bus][:5]],
                evidence=[f"its {len(incident[bus])} line(s) lead to buses at {_level(net, other):g} kV; "
                          "a line cannot join two voltage levels"],
                cause="a slip in vn_kv of this bus",
                fixes=[Fix(f"set vn_kv to {_level(net, other):g}", [Edit("bus", bus, "vn_kv", _level(net, other))])],
                confidence=0.9,
            ))
        else:
            found.append(Diagnostic(
                "PU0231", "error", "line joins two voltage levels", Location("line", index),
                context=f"{bus_label(net, a)} to {bus_label(net, b)}",
                related=[Location("bus", a, "vn_kv"), Location("bus", b, "vn_kv")],
                evidence=["its per-unit impedance is computed on one of the two voltages and is wrong for the other"],
                cause="a transformer modelled as a line, or the line attached to the wrong bus", confidence=0.85,
            ))
    return found


# ----------------------------------------------------------------- injections
def load_signs(net: Any) -> list[Diagnostic]:
    """A load with negative active power where the network otherwise has none."""
    loads = in_service(net.load)
    negative = loads.index[loads.p_mw < 0]
    if len(negative) == 0 or len(loads) < MIN_PEERS + 1 or len(negative) > max(1, 0.02 * len(loads)):
        return []
    return [Diagnostic(
        "PU0215", "note", "load has negative active power",
        Location("load", int(i), "p_mw"), value=float(loads.p_mw.at[i]), unit="MW", context=bus_label(net, int(loads.bus.at[i])),
        evidence=[f"{len(loads) - len(negative)} of the {len(loads)} loads consume; a load with negative p_mw feeds in"],
        cause="generation entered as a load, which pandapower allows, or a sign slip", confidence=0.3,
    ) for i in negative]


def _nodes(net: Any) -> dict[int, int]:
    """Bus -> representative of the buses it is fused with by closed bus-bus switches."""
    parent = {int(bus): int(bus) for bus in net.bus.index}

    def find(bus: int) -> int:
        while parent[bus] != bus:
            parent[bus] = parent[parent[bus]]
            bus = parent[bus]
        return bus

    closed = net.switch[(net.switch.et == "b") & net.switch.closed.astype(bool)]
    for a, b in zip(closed.bus, closed.element):
        if int(a) in parent and int(b) in parent:
            parent[find(int(a))] = find(int(b))
    return {bus: find(bus) for bus in parent}


def _capacity_at_node(net: Any, node: dict[int, int]) -> tuple[dict[int, float], dict[int, list[tuple[str, int, float]]]]:
    """Sum of the ratings (MVA) of the branches that leave each node, and
    those branches; nodes with a branch of unknown or placeholder rating are
    left out."""
    capacity: dict[int, float] = {}
    members: dict[int, list[tuple[str, int, float]]] = {}
    unknown: set[int] = set()

    def add(bus: int, mva: float, placeholder: bool = False, element: tuple[str, int] | None = None) -> None:
        if placeholder or _placeholder(mva):
            unknown.add(node[bus])
        else:
            capacity[node[bus]] = capacity.get(node[bus], 0.0) + mva
            if element:
                members.setdefault(node[bus], []).append((*element, mva))

    for index, line in in_service(net.line).iterrows():
        a, b = int(line.from_bus), int(line.to_bus)
        if node[a] == node[b]:
            continue
        ka = float(line.max_i_ka) * float(line.get("df", 1.0)) * float(line.parallel)
        for bus in (a, b):
            add(bus, np.sqrt(3) * _level(net, bus) * ka, _placeholder(float(line.max_i_ka)), ("line", int(index)))
    for index, t in in_service(net.trafo).iterrows():
        for bus in (int(t.hv_bus), int(t.lv_bus)):
            add(bus, float(t.sn_mva) * float(t.parallel), element=("trafo", int(index)))
    for _, t in in_service(net.trafo3w).iterrows():
        for bus, rating in ((t.hv_bus, t.sn_hv_mva), (t.mv_bus, t.sn_mv_mva), (t.lv_bus, t.sn_lv_mva)):
            add(int(bus), float(rating))
    for table, columns in (("impedance", ("from_bus", "to_bus")), ("dcline", ("from_bus", "to_bus"))):
        if table in net and len(net[table]):
            for _, row in in_service(net[table]).iterrows():
                for column in columns:
                    unknown.add(node[int(row[column])])
    return {n: mva for n, mva in capacity.items() if n not in unknown}, members


def injections_beyond_supply(net: Any) -> list[Diagnostic]:
    found = []
    node = _nodes(net)
    capacity, members = _capacity_at_node(net, node)
    under_rated: dict[int, list[tuple[str, int]]] = {}
    # What has to cross the branches of a node: consumption less generation,
    # every injection with its sign (a negative load is a generator, a storage
    # that charges is a load).
    balance: dict[int, float] = {}
    for table, sign in (("load", 1.0), ("storage", 1.0), ("sgen", -1.0), ("gen", -1.0)):
        if table not in net or not len(net[table]):
            continue
        rows = in_service(net[table])
        scaling = rows.scaling if "scaling" in rows.columns else 1.0
        for bus, p in zip(rows.bus, rows.p_mw * scaling):
            if int(bus) in node and np.isfinite(p):
                balance[node[int(bus)]] = balance.get(node[int(bus)], 0.0) + sign * float(p)
    balancing = set(in_service(net.ext_grid).bus)
    gens = in_service(net.gen)
    if "slack" in gens.columns:
        balancing |= set(gens.bus[gens.slack.fillna(False).astype(bool)])
    slack_nodes = {node[int(b)] for b in balancing if int(b) in node}

    for table, noun in (("load", "load"), ("sgen", "generator")):
        rows = in_service(net[table])
        if rows.empty:
            continue
        s = apparent_power(rows)
        levels = rows.bus.map(net.bus.vn_kv)
        towering: dict[Any, float] = {}
        for _, group in s.groupby(levels):
            towering.update(_standouts(group))
        rated, others = [], []
        for index, row in rows.iterrows():
            bus, size = int(row.bus), float(s.at[index])
            at = node[bus]
            crossing = abs(balance.get(at, 0.0))
            beyond_rating = (at in capacity and at not in slack_nodes
                             and size > 3.0 * capacity[at] and crossing > 3.0 * capacity[at])
            beyond_peers = index in towering
            if not (beyond_rating or beyond_peers):
                continue
            peers = s[(levels == levels.at[index]) & ~s.index.isin(list(towering)) & (s > 0)]
            enough = len(peers) >= MIN_PEERS
            evidence = []
            if beyond_rating:
                evidence.append(f"the branches at its bus are rated {capacity[at]:.3g} MVA in total; the {noun} is "
                                f"{size:.4g} MVA, and {crossing:.4g} MW have to cross them")
            if beyond_peers:
                evidence.append(f"the other {len(peers)} {noun}s at {levels.at[index]:g} kV: median {peers.median():.3g} MVA, "
                                f"largest {peers.max():.3g} MVA; this one is {towering[index]:.0f} times the median")
            fits = enough and _fits_after(size, peers)
            edits = [Edit(table, int(index), "p_mw", float(row.p_mw) / 1000.0)]
            if "q_mvar" in rows.columns and row.q_mvar != 0:
                edits.append(Edit(table, int(index), "q_mvar", float(row.q_mvar) / 1000.0))
            # A value that towers over its peers is weak evidence on its own:
            # large customers exist. It is an error once the ratings agree.
            diagnostic = Diagnostic(
                "PU0240", "error" if beyond_rating else "note",
                f"{noun} is far larger than what can reach its bus" if beyond_rating
                else f"{noun} is {towering[index]:.0f} times the median of its peers",
                Location(table, int(index), "p_mw"), value=float(row.p_mw), unit="MW", context=bus_label(net, bus),
                evidence=evidence,
                cause="a factor of this size against its peers suggests a unit slip: kilowatts entered as megawatts"
                if beyond_peers and fits else None,
                fixes=[Fix("divide by 1000, if the value was meant in kW", edits)] if fits or (beyond_rating and not enough) else [],
                confidence=0.95 if beyond_peers and beyond_rating else 0.8 if beyond_rating else 0.3,
            )
            if beyond_rating:
                diagnostic.related = [Location(t, i, "sn_mva" if t == "trafo" else "max_i_ka") for t, i, _ in members.get(at, [])[:4]]
                # ordinary among its peers: then it is the rating that stands out, not the injection
                diagnostic.ordinary = enough and not beyond_peers
                diagnostic.node = at
            (rated if beyond_rating else others).append((diagnostic, size / capacity[at] if beyond_rating else 0.0))

        if len(rated) > max(3, 0.05 * len(rows)):
            # Not one slip but a pattern: say it once.
            ratios = sorted(ratio for _, ratio in rated)
            everything = []
            for index, row in rows.iterrows():
                everything.append(Edit(table, int(index), "p_mw", float(row.p_mw) / 1000.0))
                if "q_mvar" in rows.columns and row.q_mvar != 0:
                    everything.append(Edit(table, int(index), "q_mvar", float(row.q_mvar) / 1000.0))
            found.append(Diagnostic(
                "PU0241", "error", f"{len(rated)} of {len(rows)} {noun}s exceed what the branches at their buses are rated for",
                Location(table, None, "p_mw"), value=float(s.sum()), unit="MVA in total",
                related=[d.location for d, _ in rated[:5]],
                evidence=[f"typically {ratios[len(ratios) // 2]:.0f} times the rating at the bus (median over the {len(rated)})"],
                cause="a unit or a scaling factor applied to the whole table, or ratings that are wrong throughout",
                fixes=[Fix(f"divide p_mw and q_mvar of every {noun} by 1000, if the values were meant in kW", everything)],
                confidence=0.9,
            ))
        else:
            for diagnostic, _ in rated:
                if getattr(diagnostic, "ordinary", False):
                    under_rated.setdefault(diagnostic.node, []).append((table, diagnostic.location.index))
                else:
                    found.append(diagnostic)
        found.extend(d for d, _ in others)

    for at, injections in under_rated.items():
        branches = sorted(members.get(at, []), key=lambda member: (member[0] != "trafo", member[2]))
        if not branches:
            continue
        kind, index, mva = branches[0]
        need = abs(balance.get(at, 0.0))
        bus = int(net[injections[0][0]].bus.at[injections[0][1]])
        found.append(Diagnostic(
            "PU0242", "error" if kind == "trafo" else "warning",
            ("transformer" if kind == "trafo" else "line") + " is rated far below what its bus needs",
            Location(kind, index, "sn_mva" if kind == "trafo" else "max_i_ka"), value=mva, unit="MVA", context=bus_label(net, bus),
            related=[Location(t, i, "p_mw") for t, i in injections[:4]] + [Location(t, i) for t, i, _ in branches[1:4]],
            evidence=[f"{need:.4g} MW have to cross the branches at this bus, which are rated {capacity[at]:.3g} MVA in total",
                      "the injections there are ordinary for this network: none stands out among its peers, so it is the "
                      "rating that does"],
            cause="a rating in kVA entered as MVA, or the wrong type" if kind == "trafo" else "a rating that is wrong",
            fixes=[Fix("multiply sn_mva by 1000, if the value was meant in kVA",
                       [Edit("trafo", index, "sn_mva", float(net.trafo.sn_mva.at[index]) * 1000.0)])] if kind == "trafo" else [],
            confidence=0.8,
        ))
    return found


# ---------------------------------------------------------------- phase shift
def _vector_part(shift: float) -> float:
    """The part of a phase shift that a vector group accounts for: the shift
    itself if it is a multiple of 30 degrees (to within a degree), nothing
    otherwise. A shift that is no such multiple belongs to a phase-shifting
    transformer, which is there to drive power around a loop and is free to
    be anything; only the vector groups have to add up."""
    if not np.isfinite(shift):
        return 0.0
    nearest = 30.0 * round(float(shift) / 30.0)
    return nearest if abs(float(shift) - nearest) <= 1.0 else 0.0


def _edge_shift(net: Any, key: Any, u: int, v: int) -> float:
    """Angle of bus v minus angle of bus u that the element's vector group imposes, degrees."""
    kind, index = (key if isinstance(key, tuple) and len(key) == 2 else (None, None))
    if kind == "trafo":
        t = net.trafo.loc[index]
        # Between equal voltage levels sits a regulator or a phase shifter, not a vector group.
        shift = 0.0 if _close(t.vn_hv_kv, t.vn_lv_kv, 0.06) else _vector_part(t.shift_degree)
        return -shift if (u, v) == (int(t.hv_bus), int(t.lv_bus)) else shift
    if kind == "trafo3w":
        t = net.trafo3w.loc[index]
        angle = {int(t.hv_bus): 0.0, int(t.mv_bus): -_vector_part(t.shift_mv_degree), int(t.lv_bus): -_vector_part(t.shift_lv_degree)}
        return angle[v] - angle[u]
    return 0.0


def shift_potentials(net: Any):
    """Angle each bus would have at no load, relative to the start bus of its
    island, from transformer phase shifts alone. Returns the potentials, the
    edges that contradict them, the spanning tree used and each bus's island."""
    mg = graph(net, dclines=False)  # a DC link carries power, not an angle
    potential: dict[int, float] = {}
    parent: dict[int, tuple[int, Any]] = {}
    island: dict[int, int] = {}
    starts = [int(b) for b in in_service(net.ext_grid).bus if b in mg] + sorted(mg.nodes)
    for start in starts:
        if start in potential:
            continue
        potential[start], island[start] = 0.0, start
        queue = [start]
        while queue:
            u = queue.pop(0)
            for _, v, key in mg.edges(u, keys=True):
                if v not in potential:
                    potential[v] = potential[u] + _edge_shift(net, key, u, v)
                    parent[v], island[v] = (u, key), start
                    queue.append(v)
    conflicts = []
    for u, v, key in mg.edges(keys=True):
        left_over = _wrap(potential[u] + _edge_shift(net, key, u, v) - potential[v])
        if abs(left_over) > 1.0:
            conflicts.append((u, v, key, left_over))
    return potential, conflicts, parent, island


def _loop_edges(parent: dict[int, tuple[int, Any]], u: int, v: int, key: Any) -> list[Any]:
    """Keys of the edges on the loop that edge (u, v) closes in the spanning tree."""
    def chain(node: int) -> tuple[list[int], list[Any]]:
        nodes, edges = [node], []
        while node in parent:
            node, edge = parent[node]
            nodes.append(node)
            edges.append(edge)
        return nodes, edges

    nodes_u, edges_u = chain(u)
    nodes_v, edges_v = chain(v)
    depth_in_u = {node: depth for depth, node in enumerate(nodes_u)}
    for depth_v, node in enumerate(nodes_v):
        if node in depth_in_u:
            return [key] + edges_u[: depth_in_u[node]] + edges_v[:depth_v]
    return [key]


def _is_trafo(key: Any) -> bool:
    return isinstance(key, tuple) and len(key) == 2 and key[0] in ("trafo", "trafo3w")


def _chain(parent: dict[int, tuple[int, Any]], bus: int) -> list[Any]:
    """Keys of the edges from a bus up to the start of its island."""
    edges = []
    while bus in parent:
        bus, edge = parent[bus]
        edges.append(edge)
    return edges


def _agreed_shift(net: Any, index: int) -> float | None:
    """The shift this transformer should have by its standard type or, failing
    that, the one the other transformers between the same two voltage levels
    agree on; None if it has that shift."""
    t = net.trafo.loc[index]
    standard = net.get("std_types", {}).get("trafo", {}).get(t.get("std_type")) if isinstance(t.get("std_type"), str) else None
    if standard and "shift_degree" in standard and abs(_wrap(float(standard["shift_degree"]) - float(t.shift_degree))) > 1.0:
        return float(standard["shift_degree"]) % 360.0
    siblings = in_service(net.trafo).drop(index, errors="ignore")
    siblings = siblings[np.isclose(siblings.vn_hv_kv, t.vn_hv_kv, rtol=0.05) & np.isclose(siblings.vn_lv_kv, t.vn_lv_kv, rtol=0.05)]
    shifts = {round(float(shift) % 360.0, 3) for shift in siblings.shift_degree}
    if len(shifts) == 1 and abs(_wrap(next(iter(shifts)) - float(t.shift_degree))) > 1.0:
        return next(iter(shifts))
    return None


def _suspects(net: Any, groups: list[list[Any]]) -> list[Any]:
    """Transformers on every one of the paths if there are any, else on any;
    those that disagree with their siblings first."""
    common = [key for key in groups[0] if all(key in group for group in groups)]
    pool = common or list(dict.fromkeys(key for group in groups for key in group))
    return sorted(pool, key=lambda key: key[0] != "trafo" or _agreed_shift(net, key[1]) is None)


def _shift_fixes(net: Any, suspects: list[Any], left_over: float) -> list[Fix]:
    fixes = []
    for kind, index in suspects:
        if kind != "trafo":
            continue
        current = float(net.trafo.shift_degree.at[index])
        agreed = _agreed_shift(net, index)
        candidates = [agreed] if agreed is not None else sorted({(current + left_over) % 360.0, (current - left_over) % 360.0})
        for candidate in candidates:
            note = ", as its standard type or the other transformers between these voltage levels" if agreed is not None else ""
            fixes.append(Fix(f"set shift_degree of trafo {index} to {candidate:g}{note}",
                             [Edit("trafo", int(index), "shift_degree", float(candidate))]))
    return fixes[:6]


def _shifts_text(net: Any, suspects: list[Any]) -> str:
    return ", ".join(f"trafo[{i}] shifts {net.trafo.shift_degree.at[i]:g} degrees" if kind == "trafo" else f"{kind}[{i}]"
                     for kind, i in suspects[:6])


def _loop_nodes(parent: dict[int, tuple[int, Any]], u: int, v: int) -> list[int]:
    """Buses on the loop that an edge between u and v closes in the spanning tree."""
    def up(node: int) -> list[int]:
        nodes = [node]
        while node in parent:
            node = parent[node][0]
            nodes.append(node)
        return nodes

    path_u, path_v = up(u), up(v)
    depth_in_u = {node: depth for depth, node in enumerate(path_u)}
    for depth_v, node in enumerate(path_v):
        if node in depth_in_u:
            return path_u[: depth_in_u[node] + 1] + path_v[:depth_v]
    return path_u + path_v


def phase_shifts(net: Any) -> list[Diagnostic]:
    found = []
    potential, conflicts, parent, island = shift_potentials(net)
    grids = in_service(net.ext_grid)
    grids = grids[grids.bus.isin(potential.keys())]
    # Angle of the grid each island's potentials are counted from, and that grid.
    reference = {int(g.bus): float(g.va_degree) for _, g in grids.iloc[::-1].iterrows() if island[int(g.bus)] == int(g.bus)}
    grid_at = {int(g.bus): int(i) for i, g in grids.iloc[::-1].iterrows()}

    def located(suspects: list[Any]) -> dict[str, Any]:
        kind, index = suspects[0]
        return {
            "location": Location(kind, int(index), "shift_degree" if kind == "trafo" else "shift_mv_degree"),
            "value": float(net.trafo.shift_degree.at[index]) if kind == "trafo" else None,
            "unit": "degree",
            "related": [Location(k, int(i), "shift_degree" if k == "trafo" else "shift_mv_degree") for k, i in suspects[1:6]],
        }

    # Closed loops around which the vector groups do not add up to zero.
    loops, on_loops = [], set()
    for u, v, key, left_over in conflicts:
        trafos = [k for k in dict.fromkeys(_loop_edges(parent, u, v, key)) if _is_trafo(k)]
        if trafos:
            loops.append((trafos, left_over))
            on_loops.update(_loop_nodes(parent, u, v))
    if loops:
        suspects = _suspects(net, [trafos for trafos, _ in loops])
        left_over = loops[0][1]
        diagnostic = Diagnostic(
            "PU0301", "error",
            f"transformer vector groups do not close around {len(loops)} loop(s): {abs(left_over):.0f} degrees are left over",
            **located(suspects),
            evidence=["on the loop(s): " + _shifts_text(net, suspects),
                      "going once around a loop the vector-group shifts (multiples of 30 degrees) have to add up to "
                      "zero; otherwise the difference drives a circulating current limited only by the transformer impedances"],
            cause="parallel transformers with different vector groups, or a ring closed across them",
            fixes=_shift_fixes(net, suspects, left_over), confidence=0.9,
        )
        diagnostic.loop_buses = sorted(on_loops)
        found.append(diagnostic)

    # Two external grids in one island whose angles ignore the shifts between them.
    for position, (i, a) in enumerate(grids.iterrows()):
        for j, b in list(grids.iterrows())[position + 1:]:
            if island[int(a.bus)] != island[int(b.bus)]:
                continue
            expected = potential[int(b.bus)] - potential[int(a.bus)]
            excess = _wrap(float(b.va_degree) - float(a.va_degree) - expected)
            if abs(excess) <= 20.0:
                continue
            suspects = _suspects(net, [[k for k in _loop_edges(parent, int(a.bus), int(b.bus), None) if _is_trafo(k)]])
            aligned = float(_wrap(float(a.va_degree) + expected))
            found.append(Diagnostic(
                "PU0302", "error", f"two external grids in one island are {abs(excess):.0f} degrees apart",
                Location("ext_grid", int(j), "va_degree"), value=float(b.va_degree), unit="degree",
                related=[Location("ext_grid", int(i), "va_degree")]
                + [Location(kind, int(k), "shift_degree") for kind, k in suspects[:5]],
                evidence=[f"ext_grid[{i}] is set to {a.va_degree:g} degrees; transformer vector groups between the two buses "
                          f"account for {expected:g} degrees" + (" (" + _shifts_text(net, suspects) + ")" if suspects else ""),
                          "the remaining angle is forced across the network between them and drives a large power transfer"],
                cause="va_degree of one of them is wrong, or a transformer between them has the wrong vector group",
                fixes=[f for f in _shift_fixes(net, suspects, excess) if "as its standard type" in f.summary]
                + [Fix(f"set va_degree of ext_grid {j} to {aligned:g}", [Edit("ext_grid", int(j), "va_degree", aligned)])],
                confidence=0.8,
            ))

    # Open switches whose two sides are far apart in angle at no load: the
    # power flow does not notice, closing the switch would.
    apart = []
    for index, switch in net.switch[~net.switch.closed.astype(bool)].iterrows():
        if switch.et == "b":
            a, b = int(switch.bus), int(switch.element)
        elif switch.et == "l" and switch.element in net.line.index and bool(net.line.in_service.at[switch.element]):
            a, b = int(net.line.from_bus.at[switch.element]), int(net.line.to_bus.at[switch.element])
        else:
            continue
        if a not in potential or b not in potential:
            continue
        if island[a] == island[b]:
            gap, limit, ends = _wrap(potential[a] - potential[b]), 1.0, None
            trafos = [k for k in _loop_edges(parent, a, b, None) if _is_trafo(k)]
        elif island[a] in reference and island[b] in reference:
            gap, limit = _wrap(reference[island[a]] + potential[a] - reference[island[b]] - potential[b]), 20.0
            trafos = [k for k in _chain(parent, a) + _chain(parent, b) if _is_trafo(k)]
            ends = (island[a], island[b])
        else:
            continue
        if abs(gap) > limit:
            apart.append((int(index), gap, trafos, a, b, ends))
    if apart:
        index, gap, _, a, b, ends = apart[0]
        suspects = _suspects(net, [trafos for _, _, trafos, _, _, _ in apart if trafos]) if any(t for _, _, t, _, _, _ in apart) else []
        odd = [key for key in suspects if key[0] == "trafo" and _agreed_shift(net, key[1]) is not None]
        fixes = [f for f in _shift_fixes(net, odd, gap) if "as its standard type" in f.summary]
        switches = [Location("switch", i, "closed") for i, *_ in apart[:5]]
        if odd or ends is None:
            place = located(odd or suspects)
            place["related"] = place["related"] + switches
            cause = "transformers feeding the two sides have different vector groups (shift_degree)"
        else:
            # No transformer is at odds with its type or its siblings: what
            # differs is the angle the two external grids are given.
            lower = min(ends, key=lambda root: _level(net, root))
            other = ends[0] if lower == ends[1] else ends[1]
            change = gap if lower == ends[1] else -gap
            target = float(_wrap(reference[lower] + change))
            place = {"location": Location("ext_grid", grid_at[lower], "va_degree"), "value": reference[lower], "unit": "degree",
                     "related": [Location("ext_grid", grid_at[other], "va_degree")] + switches
                     + [Location(kind, int(k), "shift_degree") for kind, k in suspects[:4]]}
            cause = "va_degree of an external grid does not account for the vector groups of the transformers between the grids"
            fixes = [Fix(f"set va_degree of ext_grid {grid_at[lower]} to {target:g}",
                         [Edit("ext_grid", grid_at[lower], "va_degree", target)])]
        found.append(Diagnostic(
            "PU0304", "warning", f"{len(apart)} open switch(es) separate voltages {abs(gap):.0f} degrees apart",
            **place,
            evidence=[f"at no load, bus {a} and bus {b} on the two sides of switch {index} differ by {abs(gap):.0f} degrees"]
            + (["transformers on the two feeding paths: " + _shifts_text(net, suspects)] if suspects else [])
            + ["the power flow does not notice while the switches stay open: magnitudes are right, the angles "
               "of one section are rotated; closing any of these switches would short the difference"],
            cause=cause, fixes=fixes, confidence=0.7,
        ))
    return found
