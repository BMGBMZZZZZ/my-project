"""Whether the tables ``perunit.calc_fault(..., branch_results=True)`` wrote
are a state that the network can be in: Kirchhoff's current law at every
bus, the law of every element, and what the fault joins, in the three
sequences, from the input tables and the power flow before the fault.

Nothing here comes from perunit but the tables it is about. A state that
passes solves the equations of the fault, however it was found.
"""

import numpy as np
from windings import Winding, group, line_currents, neutrals, star

A = np.exp(2j * np.pi / 3)
ROOT3 = np.sqrt(3.0)


def phasor(magnitude, degree):
    return np.asarray(magnitude, dtype=float) * np.exp(1j * np.radians(np.asarray(degree, dtype=float)))


def lines_of(zero, positive, negative):
    """The quantities of the lines a, b, c of those of the sequences."""
    return zero + positive + negative, zero + positive * A**2 + negative * A, zero + positive * A + negative * A**2


class State:
    """The tables of one fault as phasors: voltages in kV to earth, currents in kA."""

    def __init__(self, net, bus, fault, case, r_fault_ohm=0.0, x_fault_ohm=0.0):
        self.net, self.bus, self.fault, self.case = net, bus, fault, case
        self.z_fault = complex(r_fault_ohm, x_fault_ohm)
        self.kv = net.bus.vn_kv / ROOT3
        self.before = phasor(net.res_bus.vm_pu, net.res_bus.va_degree) * self.kv
        v = net.res_bus_v_fault
        # a sequence without a way back has no voltage of its own
        per_unit = [np.nan_to_num(phasor(v[f"vm_{s}_pu"], v[f"va_{s}_degree"])) for s in (0, 1, 2)]
        self.v = [dict(zip(net.bus.index, values * self.kv)) for values in per_unit]
        self.off = []  # (what, how far) for everything that is not as it should be

    def check(self, what, value, expected, scale):
        """Takes down how far two currents in kA, or voltages in kV, are apart."""
        if not np.isfinite(value) or not np.isfinite(expected):
            self.off.append((what, np.inf))
        else:
            self.off.append((what, abs(value - expected) / scale))

    def worst(self):
        return max(self.off, key=lambda entry: entry[1])

    def branch_ends(self):
        """(table, label, bus or None for an open end, sequence, current into the branch)."""
        net = self.net
        for name, letter, sides in (
            ("line", "l", ("from", "to")), ("trafo", "t", ("hv", "lv")), ("trafo3w", "t3", ("hv", "mv", "lv")),
        ):  # fmt: skip
            table, result = net[name], net[f"res_{name}_fault"]
            open_at = {(int(s.element), int(s.bus)) for s in net.switch.itertuples() if s.et == letter and not s.closed}
            for label in table.index:
                for side in sides:
                    bus = int(table.at[label, f"{side}_bus"])
                    r = result.loc[label]
                    currents = [phasor(r[f"ikss_{s}_{side}_ka"], r[f"ikss_{s}_{side}_degree"]) for s in ("e", 1, 2)]
                    currents[0] /= 3.0
                    yield name, label, side, None if (label, bus) in open_at else bus, currents

    def sources(self):
        """(table, label, bus, currents fed into the network by sequence)."""
        for name in ("ext_grid", "gen", "sgen", "storage", "motor"):
            result = self.net[f"res_{name}_fault"]
            for label in result.index:
                r = result.loc[label]
                currents = [phasor(r[f"ikss_{s}_ka"], r[f"ikss_{s}_degree"]) for s in ("e", 1, 2)]
                currents[0] /= 3.0
                yield name, label, int(self.net[name].at[label, "bus"]), currents


def groups(net):
    """For every bus the first of those that closed switches join it with."""
    first = {bus: bus for bus in net.bus.index}

    def find(bus):
        while first[bus] != bus:
            bus = first[bus]
        return bus

    for s in net.switch.itertuples():
        if s.et == "b" and s.closed:
            a, b = find(int(s.bus)), find(int(s.element))
            first[max(a, b)] = min(a, b)
    return {bus: find(bus) for bus in net.bus.index}


def _taken_before(state):
    """(bus, admittance in S) of everything that counts as an impedance."""
    net = state.net
    for name in ("load", "ward", "shunt") + (("motor",) if state.case == "min" else ()):
        table, result = net[name], net[f"res_{name}"]
        for label in table.index:
            bus = int(table.at[label, "bus"])
            v = state.before[bus]
            if table.at[label, "in_service"] and np.isfinite(v):
                s = complex(result.at[label, "p_mw"], result.at[label, "q_mvar"])
                yield bus, s.conjugate() / (3.0 * abs(v) ** 2)


def _no_load(sn_mva, i0_percent, pfe_kw):
    """The magnetising admittance in MVA at the rated voltage."""
    p = pfe_kw / 1e3
    return p - 1j * np.sqrt(max((i0_percent * sn_mva / 100.0) ** 2 - p**2, 0.0))


def _coils_of_two(trafo):
    """The windings of a two-winding transformer and what magnetises its core
    (positive, zero sequence); ``None`` if one is a zigzag."""
    letters = group(trafo.vector_group)
    if letters[0][0] == "z" or letters[1][0] == "z":
        return None
    ratio, shift = _ratio(trafo)
    if abs(shift / 30.0 - round(shift / 30.0)) > 1e-9:
        return None
    n = trafo.parallel
    per_mva = lambda vk, vkr: complex(vkr, np.sqrt(vk**2 - vkr**2)) / 100.0 / trafo.sn_mva / n  # noqa: E731
    z1, z0 = per_mva(trafo.vk_percent, trafo.vkr_percent), per_mva(trafo.vk0_percent, trafo.vkr0_percent)
    y0, shares = 0.0, (0.5, 0.5)
    if "d" not in letters and "yn" in letters:
        # the core is a way for zero-sequence current, or the only one
        zm = trafo.mag0_percent / 100.0 * trafo.vk0_percent / 100.0 / trafo.sn_mva / n
        xm = zm / np.sqrt(1.0 + trafo.mag0_rx**2)
        y0 = 1.0 / complex(xm * trafo.mag0_rx, xm)
        s = trafo.si0_hv_partial
        shares = (s, 1.0 - s) if letters == ["yn", "yn"] else (1.0, 0.0) if letters[0] == "yn" else (0.0, 1.0)
    neutral = complex(trafo.rn_ohm, trafo.xn_ohm)
    at_high = letters[0] == "yn"
    hours = int(round(shift / 30.0)) % 12
    high = Winding(letters[0], 0, trafo.vn_hv_kv * ratio[0], z1 / 2, z0 * shares[0], neutral if at_high else 0.0)
    low = Winding(letters[1], hours, trafo.vn_lv_kv * ratio[1], z1 / 2, z0 * shares[1], 0.0 if at_high else neutral)
    return [high, low], _no_load(trafo.sn_mva * n, trafo.i0_percent, trafo.pfe_kw * n), y0


def _coils_of_three(trafo, connected, neutral_ohm):
    """The windings of a three-winding transformer; ``connected`` says which
    of its terminals are, ``neutral_ohm`` what is at their neutrals."""
    sides = ("hv", "mv", "lv")
    sn = [trafo[f"sn_{s}_mva"] for s in sides]
    z1 = star(sn, *([trafo[f"{name}_{s}_percent"] for s in sides] for name in ("vk", "vkr")))
    z0 = star(sn, *([trafo[f"{name}_{s}_percent"] for s in sides] for name in ("vk0", "vkr0")))
    hours = [0] + [int(round(trafo[f"shift_{s}_degree"] / 30.0)) % 12 for s in sides[1:]]
    turns = [1.0, 1.0, 1.0]
    if trafo.get("tap_side") in sides and np.isfinite(trafo.tap_pos):
        assert not trafo.tap_at_star_point and not np.nan_to_num(trafo.tap_step_degree)
        turns[sides.index(trafo.tap_side)] += (trafo.tap_pos - trafo.tap_neutral) * trafo.tap_step_percent / 100.0
    return [
        Winding(letter, hours[k], trafo[f"vn_{s}_kv"] * turns[k], z1[k], z0[k], neutral_ohm[k], connected[k])
        for k, (letter, s) in enumerate(zip(group(trafo.vector_group), sides))
    ]


def _source_impedance(net, name, label, case):
    """In ohm: of the feeder by its short-circuit power, of machines by their data."""
    row = net[name].loc[label]
    vn = net.bus.vn_kv[row.bus]
    if name == "ext_grid":
        assert vn > 1.0, "a feeder at low voltage has another factor"
        c = {"max": 1.1, "min": 1.0}[case]
        z, rx = c * vn**2 / row[f"s_sc_{case}_mva"], row[f"rx_{case}"]
        x = z / np.sqrt(1.0 + rx**2)
        return complex(rx * x, x)
    if name == "gen":
        return complex(row.rdss_ohm, row.xdss_pu * row.vn_kv**2 / row.sn_mva)
    if name == "motor":
        rated = row.pn_mech_mw / (row.cos_phi_n * row.efficiency_n_percent / 100.0)
    else:
        rated = row.sn_mva
        vn = net.bus.vn_kv[row.bus]
    z = (row.vn_kv if name == "motor" else vn) ** 2 / (row.lrc_pu * rated)
    x = z / np.sqrt(1.0 + row.rx**2)
    return complex(row.rx * x, x)


def _into_a_neutral(net, gen, v0):
    """The zero-sequence current that a generator feeds in by its row of ``net.earthing``."""
    if "earthing" not in net:
        return 0.0
    rows = net.earthing[(net.earthing.element_type == "gen") & (net.earthing.element == gen)]
    return -sum(v0 / complex(row.r0_ohm + 3.0 * row.rn_ohm, row.x0_ohm + 3.0 * row.xn_ohm) for row in rows.itertuples())


def _converter_current(net, c, before, i0, v1, v2):
    """What a converter feeds in at the voltages ``v1``, ``v2`` in kV by the
    words of ``net.converter``; and whether the limit has a say."""
    row = net.converter.loc[c]
    element = net[row.element_type].loc[row.element]
    vn = net.bus.vn_kv[element.bus]
    rated = row.sn_mva if np.isfinite(row.sn_mva) else element.sn_mva
    nominal, z_nominal = rated / (ROOT3 * vn), vn**2 / rated
    limit = row.k * nominal
    if abs(v1) < row.vm_block_pu * vn / ROOT3:
        return 0.0, 0.0, False

    def largest(i1, i2):
        return max(abs(i) for i in lines_of(0.0, i1, i2))

    i2 = -v2 / (1j * row.x2_pu * z_nominal) if np.isfinite(row.x2_pu) else 0.0
    if row.control == "grid_forming":
        z = complex(row.r1_pu, row.x1_pu) * z_nominal
        i1 = (before + z * i0 - v1) / z
        if largest(i1, i2) > limit:
            share = limit / largest(i1, i2)
            return i1 * share, i2 * share, True
        return i1, i2, False
    per_unit = ROOT3 / vn
    direction = before / abs(before)
    reactive = -(i0 * direction.conjugate()).imag
    power = (i0 * direction.conjugate()).real * abs(before)
    if row.angle_reference == "terminal" and abs(v1) * per_unit > 1e-9:
        direction = v1 / abs(v1)
    below = min(row.vm_support_pu, abs(before) * per_unit)
    if abs(v1) * per_unit < below:
        reactive += row.k_factor * nominal * (below - abs(v1) * per_unit)
    limited = abs(reactive) >= limit
    reactive = np.clip(reactive, -limit, limit)
    i1 = -1j * reactive * direction
    if largest(i1, i2) > limit:
        share = limit / largest(i1, i2)
        i1, i2, limited = i1 * share, i2 * share, True
    if power:
        # over a hundredth of the nominal voltage at least
        wanted = abs(power) / max(abs(v1), 0.01 / per_unit)
        # as much as fits, found by halving
        along = direction * np.sign(power)
        if largest(i1 + wanted * along, i2) <= limit:
            i1 = i1 + wanted * along
        else:
            low, high = 0.0, 2.0 * limit
            for _ in range(200):
                middle = 0.5 * (low + high)
                low, high = (middle, high) if largest(i1 + middle * along, i2) <= limit else (low, middle)
            i1, limited = i1 + low * along, True
    return i1, i2, limited


def check(net, bus, fault, case, r_fault_ohm=0.0, x_fault_ohm=0.0):
    """Every law at every element; ``State.off`` holds how far each is from
    being kept, currents as a share of the largest at that voltage."""
    state = State(net, bus, fault, case, r_fault_ohm, x_fault_ohm)
    v = state.v
    omega = 2.0 * np.pi * net.f_hz
    group_of = groups(net)
    sequences = (1,) if fault == "3ph" else (0, 1, 2)
    known = {b for b in net.bus.index if np.isfinite(state.before[b])}
    # what a current is compared with: the largest anywhere, by its power
    through = [net.res_bus_fault.ikss_ka[bus] * net.bus.vn_kv[bus]]
    for name, label, at, currents in state.sources():
        through.append(np.nan_to_num(np.abs(currents)).max() * net.bus.vn_kv[at])
    scale = dict(zip(net.bus.index, max(through) / net.bus.vn_kv))
    residual = {(group_of[b], s): 0.0 for b in known for s in (0, 1, 2)}

    # branches: into them
    ends = {}
    for name, label, side, at, currents in state.branch_ends():
        ends[name, label, side] = (at, currents)
        if at in known:
            for s in (0, 1, 2):  # NaN: takes no part, which the laws below find out if it does
                residual[group_of[at], s] += np.nan_to_num(currents[s])
    for label, line in net.line.iterrows():
        (f, i_f), (t, i_t) = ends["line", label, "from"], ends["line", label, "to"]
        if not line.in_service or (f not in known and t not in known) or (f is None and t is None):
            assert not np.any(np.nan_to_num(i_f + i_t)), f"line {label} carries a current"
            continue
        for s in sequences:
            suffix = "0" if s == 0 else ""
            z = complex(line[f"r{suffix}_ohm_per_km"], line[f"x{suffix}_ohm_per_km"]) * line.length_km / line.parallel
            half = 0.5j * omega * line[f"c{suffix}_nf_per_km"] * 1e-9 * line.length_km * line.parallel
            if s:
                half += 0.5 * line.g_us_per_km * 1e-6 * line.length_km * line.parallel
            if f is None or t is None:  # open at one end
                at, current, other = (t, i_t, i_f) if f is None else (f, i_f, i_t)
                expected = v[s][at] * (half + 1.0 / (z + 1.0 / half)) if half else 0.0
                state.check(("line", label, s), current[s], expected, scale[at])
                state.check(("line", label, "open"), other[s], 0.0, scale[at])
                continue
            through = (v[s][f] - v[s][t]) / z
            state.check(("line", label, "from", s), i_f[s], through + v[s][f] * half, scale[f])
            state.check(("line", label, "to", s), i_t[s], -through + v[s][t] * half, scale[t])
    for label, trafo in net.trafo.iterrows():
        (h, i_h), (l, i_l) = ends["trafo", label, "hv"], ends["trafo", label, "lv"]
        if not trafo.in_service or h not in known or l not in known:
            continue
        ratio, shift = _ratio(trafo)
        z_nominal = trafo.vn_lv_kv**2 / trafo.sn_mva * (ratio[1] ** 2)
        z = trafo.vk_percent / 100.0
        r = trafo.vkr_percent / 100.0
        z = complex(r, np.sqrt(z**2 - r**2)) * z_nominal / trafo.parallel
        conductance = trafo.pfe_kw / 1e3 / trafo.sn_mva
        no_load = trafo.i0_percent / 100.0
        y = (conductance - 1j * np.sqrt(max(no_load**2 - conductance**2, 0.0))) / z_nominal * trafo.parallel
        n = trafo.vn_hv_kv * ratio[0] / (trafo.vn_lv_kv * ratio[1])
        for s in (1, 2) if fault != "3ph" else (1,):
            turn = np.exp(1j * np.radians(shift if s == 1 else -shift))
            # the T equivalent circuit at the low-voltage side
            inner = v[s][h] / n / turn
            middle = (inner / (z / 2) + v[s][l] / (z / 2)) / (4 / z + y)
            into_hv, into_lv = (inner - middle) / (z / 2), (v[s][l] - middle) / (z / 2)
            state.check(("trafo", label, "hv", s), i_h[s], into_hv * turn / n, scale[h])
            state.check(("trafo", label, "lv", s), i_l[s], into_lv, scale[l])
        if fault == "3ph":
            continue
        # the same of its coils, and the zero sequence with it
        coils = _coils_of_two(trafo)
        if coils is not None:
            windings, y1, y0 = coils
            volts = [lines_of(*(v[s][at] for s in (0, 1, 2))) for at in (h, l)]
            for side, at, currents, expected in zip(("hv", "lv"), (h, l), (i_h, i_l), line_currents(windings, volts, y1, y0)):
                for line, value, other in zip("abc", lines_of(*currents), expected):
                    state.check(("trafo", label, side, line), value, other, scale[at])
    for label, trafo in net.trafo3w.iterrows():
        sides = [ends["trafo3w", label, side] for side in ("hv", "mv", "lv")]
        connected = [at in known for at, _ in sides]
        if not trafo.in_service or not any(connected):
            continue
        volts = [lines_of(*(v[s][at] if s in sequences else 0.0 for s in (0, 1, 2))) if live else None for (at, _), live in zip(sides, connected)]
        between = neutrals(net, label)
        expected = line_currents(_coils_of_three(trafo, connected, between), volts)
        for k, (side, (at, currents), live, others) in enumerate(zip(("hv", "mv", "lv"), sides, connected, expected)):
            if not live:
                continue
            for line, value, other in zip("abc", lines_of(*currents), others):
                state.check(("trafo3w", label, side, line), value, other, scale[at])
            if fault == "3ph" or not between[k]:
                continue
            row = net.earthing[(net.earthing.element_type == "trafo3w") & (net.earthing.element == label) & (net.earthing.side == side)]
            r = net.res_earthing_fault.loc[row.index[0]]
            state.check(("neutral", label, side), phasor(r.ikss_e_ka, r.ikss_e_degree), sum(others), scale[at])
            state.check(("neutral", label, side, "kV"), r.vm_n_kv, abs(sum(others) * between[k]), net.bus.vn_kv[at])
    for label, z in net.impedance.iterrows():
        f, t = int(z.from_bus), int(z.to_bus)
        if not z.in_service or f not in known or t not in known:
            continue
        for s in sequences:
            suffix = "0" if s == 0 else ""
            value = lambda name: z[f"{name}{suffix}_pu"]  # noqa: E731
            ohm = [net.bus.vn_kv[at] ** 2 / z.sn_mva for at in (f, t)]
            forth, back = complex(value("rft"), value("xft")), complex(value("rtf"), value("xtf"))
            to_earth = [complex(value(f"g{end}"), value(f"b{end}")) for end in "ft"]
            own = 1.0 / forth + to_earth[0], 1.0 / back + to_earth[1]
            # What one end sees of the other. Coils are reciprocal phase by
            # phase, so two unlike values change places in the negative sequence.
            other = (1.0 / back, 1.0 / forth) if s == 2 else (1.0 / forth, 1.0 / back)
            # per unit of the rated power at either bus
            uf, ut = v[s][f] / net.bus.vn_kv[f], v[s][t] / net.bus.vn_kv[t]
            residual[group_of[f], s] += (uf * own[0] - ut * other[0]) * net.bus.vn_kv[f] / ohm[0]
            residual[group_of[t], s] += (ut * own[1] - uf * other[1]) * net.bus.vn_kv[t] / ohm[1]

    # what counts as an impedance
    for at, y in _taken_before(state):
        for s in (1, 2):
            residual[group_of[at], s] += y * v[s][at]
    if "earthing" in net and len(net.earthing):
        for label, row in net.earthing.iterrows():
            r = net.res_earthing_fault.loc[label]
            if np.isfinite(r.ikss_e_ka) and row.element_type == "bus":
                into_earth = phasor(r.ikss_e_ka, r.ikss_e_degree) / 3.0
                residual[group_of[row.element], 0] += into_earth
                neutral = complex(row.rn_ohm, row.xn_ohm)
                z = complex(row.r0_ohm, row.x0_ohm) + 3.0 * neutral
                state.check(("earthing", label), into_earth, v[0][row.element] / z, scale[row.element])
                state.check(("earthing", label, "kV"), r.vm_n_kv, abs(3.0 * into_earth * neutral), net.bus.vn_kv[row.element])

    # sources
    in_table = {}
    if "converter" in net:
        rows = net.converter[net.converter.in_service.astype(bool)]
        in_table = {(row.element_type, row.element): label for label, row in rows.iterrows()}
    for name, label, at, currents in state.sources():
        if at not in known or not net[name].at[label, "in_service"] or (name == "motor" and case == "min"):
            assert not np.any(np.nan_to_num(currents)), f"{name} {label} feeds a current"
            continue
        for s in (0, 1, 2):
            residual[group_of[at], s] -= currents[s]
        flow = net[f"res_{name}"].loc[label]
        power = complex(flow.p_mw, flow.q_mvar) * (-1.0 if name in ("storage", "motor") else 1.0)
        i0 = (power / (3.0 * state.before[at])).conjugate()
        if (name, label) in in_table:
            c = in_table[name, label]
            i1, i2, limited = _converter_current(net, c, state.before[at], i0, v[1][at], v[2][at])
            result = net.res_converter_fault.loc[c]
            k = result.i_pu / result.k
            if limited != bool(result.limited) and abs(k - 1.0) > 1e-9:
                state.off.append((("converter", c, "limited"), np.inf))
            if k > 1.0 + 1e-9:
                state.off.append((("converter", c, "above its limit"), k))
        elif name == "sgen" and case == "min":
            i1 = i2 = 0.0
        else:
            z = _source_impedance(net, name, label, case)
            i1, i2 = i0 + (state.before[at] - v[1][at]) / z, -v[2][at] / z
        if fault != "3ph" and name == "gen":
            state.check((name, label, 0), np.nan_to_num(currents[0]), _into_a_neutral(net, label, v[0][at]), scale[at])
        state.check((name, label, 1), currents[1], i1, scale[at])
        state.check((name, label, 2), currents[2], i2, scale[at])

    # what is left over at a bus goes into the fault
    into_fault = [-residual.get((group_of[bus], s), 0.0) for s in (0, 1, 2)]
    for (at, s), current in residual.items():
        if at != group_of[bus]:
            state.check(("bus", at, s), current, 0.0, scale[at])
    lines = lines_of(*into_fault)
    row = net.res_bus_fault.loc[bus]
    for value, current in zip((row.ikss_a_ka, row.ikss_b_ka, row.ikss_c_ka), lines):
        state.check(("current into the fault",), abs(current), value, scale[bus])
    state.check(("current into earth",), abs(3.0 * into_fault[0]), row.ikss_e_ka, scale[bus])
    a, b, c = lines
    va, vb, vc = lines_of(*(v[s][bus] for s in (0, 1, 2)))
    z, volt = state.z_fault, max(abs(state.before[bus]), 1e-9)
    if fault == "3ph":
        conditions = [(v[1][bus], z * into_fault[1], volt)]
    elif fault == "1ph":
        conditions = [(b, 0.0, scale[bus]), (c, 0.0, scale[bus])]
        if row.zero_path:
            conditions.append((va, z * a, volt))
    elif fault == "2ph":
        conditions = [(a, 0.0, scale[bus]), (b, -c, scale[bus]), (vb - vc, z * (b - c), volt)]
    else:
        conditions = [(a, 0.0, scale[bus]), (vb - vc, z * (b - c), volt)]
        if row.zero_path:
            conditions.append((vb, z * b, volt))
    if fault != "3ph" and np.isnan(net.res_bus_v_fault.vm_2_pu[bus]):
        # no way back for the negative sequence: its voltage is anything
        conditions = [(into_fault[2], 0.0, scale[bus])]
    for value, expected, by in conditions:
        state.check(("condition of the fault",), value, expected, by)
    return state


def _ratio(trafo):
    """What the tap changer makes of the rated voltages, and the vector group with it."""
    ratio, shift = [1.0, 1.0], trafo.shift_degree
    if trafo.get("tap_changer_type") in ("Ratio", "Symmetrical") and np.isfinite(trafo.tap_pos):
        steps = trafo.tap_pos - trafo.tap_neutral
        side = 0 if trafo.tap_side == "hv" else 1
        step = steps * trafo.tap_step_percent / 100.0 * np.exp(1j * np.radians(np.nan_to_num(trafo.tap_step_degree)))
        ratio[side] = abs(1.0 + step)
        turned = np.degrees(np.angle(1.0 + step))
        shift += turned if side == 0 else -turned
    return ratio, shift
