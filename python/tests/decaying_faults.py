"""The initial and the breaking current of three-phase faults by hand: IEC 60909-0:2016 on dense matrices.

Everything is worked from the tables of the network without a line of perunit: the impedances of the sources with their
correction factors, one matrix, its inverse, the factors ``mu`` and ``q``, and both sums the standard has. The d.c.
component is that of the exact transient of the network, from its time constants, for the fault and for every source;
beside it is the one exponential that the standard's method C has. From the same transient the peak and the heat of a
source are read and given to one loop of a resistance and an inductance, whose ``R/X`` goes into the standard's factors.
It is written for networks of lines, two-winding transformers, network feeders, generators and motors whose tables are
filled, and for power station units that ``gen.power_station_trafo`` names.
"""

import math

import numpy as np
import pandas as pd
import scipy.integrate
import scipy.linalg
import scipy.optimize

SQRT3 = math.sqrt(3.0)
#: a, b, c of ``mu = a + b exp(-c I"kG/IrG)`` and d, e of ``q = d + e ln(m)`` by the minimum time delay in s
MU = {0.02: (0.84, 0.26, 0.26), 0.05: (0.71, 0.51, 0.30), 0.10: (0.62, 0.72, 0.32), 0.25: (0.56, 0.94, 0.38)}
Q = {0.02: (1.03, 0.12), 0.05: (0.79, 0.12), 0.10: (0.57, 0.12), 0.25: (0.26, 0.10)}


def between(curve, tmin_s):
    """The value of ``curve(delay)`` at ``tmin_s``, linear between the delays the standard has."""
    delays = sorted(MU)
    return float(np.interp(tmin_s, delays, [curve(delay) for delay in delays]))


def mu(ratio, tmin_s):
    """The decay of a machine that feeds ``ratio`` times its rated current."""
    if ratio <= 2.0:
        return 1.0
    return between(lambda t: min(1.0, MU[t][0] + MU[t][1] * math.exp(-MU[t][2] * ratio)), tmin_s)


def q(mw_per_pair, tmin_s):
    """The further decay of an asynchronous motor of ``mw_per_pair`` MW per pair of poles."""
    return between(lambda t: min(1.0, max(0.0, Q[t][0] + Q[t][1] * math.log(mw_per_pair))), tmin_s)


def split(z, rx):
    """The magnitude ``z`` with the ratio ``rx`` of resistance to reactance."""
    x = z / math.hypot(1.0, rx)
    return complex(rx * x, x)


def kappa(r_over_x):
    """The factor of the peak current."""
    return 1.02 + 0.98 * math.exp(-3.0 * r_over_x)


def heat(factor, f_hz, tk_s):
    """``m``, the heat of the d.c. component within ``tk_s`` that goes with a factor of the peak current."""
    if factor <= 1.0:
        return 0.0
    decay = 2.0 * f_hz * tk_s * math.log(factor - 1.0)
    return math.expm1(2.0 * decay) / decay if decay else 2.0


def over_the_loops(n, ways):
    """A set of loops of a network and the matrices of the resistances and the reactances over them, for the ``ways`` of
    :func:`transient`."""
    into = np.zeros((n, len(ways)), complex)
    for k, (a, b, _, ratio) in enumerate(ways):
        if a is not None:
            into[a, k] -= 1.0 / np.conj(ratio)
        if b is not None:
            into[b, k] += 1.0
    loops = scipy.linalg.null_space(into)
    r, x = (loops.conj().T @ np.diag([part(z) for _, _, z, _ in ways]) @ loops for part in (np.real, np.imag))
    return loops, r, x


def has_only_decays(n, ways):
    """Whether every d.c. component of a network decays, whatever single branches have: whether both matrices over its loops
    are positive definite."""
    _, r, x = over_the_loops(n, ways)
    return np.linalg.eigvalsh(r)[0] > 0.0 and np.linalg.eigvalsh(x)[0] > 0.0


def transient(n, ways):
    """The exact transient of a network of resistances and inductances after a voltage is put into the last of ``ways``. Each is
    ``(from, to, z, ratio)`` between two of ``n`` buses, one of them ``None`` for a way to earth, with an ideal transformer at
    its beginning, whose ratio is complex if it turns the phases. The currents are space vectors, on which such a turn is a
    factor at every instant.

    With the currents of a set of loops as unknowns the network is ``(R + s L) i = u v``; its generalized eigenvalues ``lam``
    are the reciprocals of its time constants, in parts of ``w``. The voltage ``exp(j (w t + phi))`` drives ``sum of part
    (exp(j w t) - exp(-w lam t))`` in every way: an alternating current, and what is there to decay because no current begins
    at once. Returns ``lam`` and the parts, a row for every way. What has a negative ``lam`` grows; that takes a negative
    resistance or reactance, and with the latter ``lam`` can be complex.
    """
    loops, r, x = over_the_loops(n, ways)
    if np.linalg.eigvalsh(x)[0] > 0.0:
        lam, w = scipy.linalg.eigh(r, x)
        return lam, (loops @ w) * (w.conj().T @ loops[-1].conj()) / (lam + 1j)
    lam, left, right = scipy.linalg.eig(r, x, left=True, right=True)
    norm = np.einsum("ij,ik,kj->j", left.conj(), x, right)
    return lam, (loops @ right) * (left.conj().T @ loops[-1].conj()) / norm / (lam + 1j)


def dc_left(lam, part, turned):
    """What is left of a d.c. component when the network has turned by the angle ``turned``, as a share of its first peak."""
    return abs(np.exp(-turned * lam) @ part) / abs(part.sum())


def highest_peak(lam, part, turns=20):
    """The highest peak of a current within ``turns`` turns of the network, at the worst instant for a fault to begin, as a
    multiple of the peak of its alternating part. It can be over within a hundredth of the first turn."""
    turned = 2.0 * math.pi * np.concatenate([np.geomspace(1e-5, 0.125, 600), np.linspace(0.125, turns, math.ceil(400 * turns))])
    course = np.exp(1j * turned) * part.sum() - np.exp(-np.outer(turned, lam)) @ part
    return np.abs(course).max() / abs(part.sum())


def mean_square(lam, part, turned):
    """The mean square of a d.c. component while the network turns by the angle ``turned``, in terms of its alternating
    current."""
    decays = (lam[:, None] + lam) * turned
    mean = np.array([[-math.expm1(-y) / y if y > 1e-12 else 1.0 for y in row] for row in decays])
    return (part.conj() @ mean @ part).real / abs(part.sum()) ** 2


def of_one_loop(quantity, value):
    """``R/X`` of the one resistance and inductance for whose current ``quantity(lam, part)`` is ``value``: 0 if it has no more
    without a resistance, infinity if it has more with any."""
    loop = lambda r_over_x: quantity(np.array([r_over_x]), np.array([1.0 / (r_over_x + 1j)])) - value  # noqa: E731
    if loop(0.0) <= 0.0:
        return 0.0
    return scipy.optimize.brentq(loop, 0.0, 1e3, xtol=1e-14, rtol=1e-12) if loop(1e3) < 0.0 else math.inf


def factors(lam, part, f_hz, tk_s):
    """The factor of the peak and ``m`` for ``tk_s`` of a current with this transient: the standard's for the loop whose
    current has the same peak, and for that whose d.c. component makes the same heat. A peak or a heat that no loop has,
    because the d.c. component is larger than the alternating current, is its own factor."""
    turned = 2.0 * math.pi * f_hz * tk_s
    peak, square = highest_peak(lam, part), mean_square(lam, part, turned)
    m = heat(kappa(of_one_loop(lambda *loop: mean_square(*loop, turned), square)), f_hz, tk_s) if square < 1.0 else 2.0 * square
    return kappa(of_one_loop(highest_peak, peak)) if peak < 2.0 else peak, m


def filled(value, otherwise=0.0):
    """``value`` as a number, or ``otherwise`` where the table has none."""
    return otherwise if pd.isna(value) else float(value)


def unit_factors(gen, trafo, vn_kv, c=1.1):
    """``K_S`` and ``K_G,S`` of a unit with an on-load tap changer, ``K_SO`` and ``K_G,SO`` of one without, from the rows of its
    generator and transformer and the nominal voltage at the high-voltage side."""
    sin_phi = math.sqrt(1.0 - gen.cos_phi**2)
    own = 1.0 + gen.xdss_pu * sin_phi
    regulated = 1.0 + filled(getattr(gen, "pg_percent", None)) / 100.0
    if trafo.get("oltc", False):
        x_t = math.sqrt(trafo.vk_percent**2 - trafo.vkr_percent**2) / 100.0
        k_s = (vn_kv / gen.vn_kv) ** 2 * (trafo.vn_lv_kv / trafo.vn_hv_kv) ** 2 * c / (1.0 + abs(gen.xdss_pu - x_t) * sin_phi)
        return k_s, c / own
    k_so = vn_kv / (gen.vn_kv * regulated) * trafo.vn_lv_kv / trafo.vn_hv_kv * (1.0 - filled(trafo.get("pt_percent")) / 100.0) * c / own
    return k_so, c / (regulated * own)


def unit_at(net, bus):
    """The transformer of the power station unit whose generator is at the voltage level of ``bus``, or ``None``."""
    level, new = {bus}, [bus]
    while new:
        here = new.pop()
        for a, b in zip(net.line.from_bus, net.line.to_bus):
            for near, there in ((a, b), (b, a)):
                if near == here and there not in level:
                    level.add(there)
                    new.append(there)
    named = {int(k) for g, k in zip(net.gen.bus, net.gen.get("power_station_trafo", [])) if g in level and not pd.isna(k)}
    assert len(named) <= 1
    return named.pop() if named else None


class ByHand:
    """The network for the highest currents, per unit of 1 MVA and the nominal voltages.

    ``inside`` is the transformer of the power station unit at the voltage of whose generator the faults are, for which that
    unit has other factors; :meth:`at` finds it.
    """

    @classmethod
    def at(cls, net, bus, c=1.1):
        """The network for faults at ``bus``."""
        return cls(net, c, unit_at(net, bus))

    def __init__(self, net, c=1.1, inside=None):
        self.c, self.vn, self.f_hz = c, net.bus.vn_kv.to_numpy(), net.f_hz
        naming = net.gen[net.gen.power_station_trafo.notna()] if "power_station_trafo" in net.gen else net.gen.iloc[:0]
        #: by the transformer: the factor of the generators and that of the transformer itself
        units = {}
        for gen in naming.itertuples():
            trafo = net.trafo.loc[int(gen.power_station_trafo)]
            whole, alone = unit_factors(gen, trafo, net.bus.vn_kv[trafo.hv_bus], c)
            units[int(gen.power_station_trafo)] = (alone, 1.0) if trafo.name == inside else (whole, whole)
            if trafo.name == inside:
                # the equivalent voltage source is that of the rated voltage of the generator
                self.c = c * gen.vn_kv / net.bus.vn_kv[gen.bus]
        at = {bus: position for position, bus in enumerate(net.bus.index)}
        self.branches, self.sources = [], []  # (from, to, z at the to side, ratio); (element, index, row, z, rated kA, MW per pair)
        #: the impedances of the generators for the peak current, whose resistance is no real one
        self.for_peak = {}
        for row in net.line.itertuples():
            a, b = at[row.from_bus], at[row.to_bus]
            z = complex(row.r_ohm_per_km, row.x_ohm_per_km) * row.length_km / row.parallel
            self.branches.append((a, b, z / self.vn[b] ** 2, 1.0))
        for row in net.trafo.itertuples():
            a, b = at[row.hv_bus], at[row.lv_bus]
            r = row.vkr_percent / 100.0
            x = math.sqrt((row.vk_percent / 100.0) ** 2 - r**2)
            k_t = units[row.Index][1] if row.Index in units else 0.95 * c / (1.0 + 0.6 * x)
            z = k_t * complex(r, x) * row.vn_lv_kv**2 / row.sn_mva / row.parallel
            self.branches.append((a, b, z / self.vn[b] ** 2, (row.vn_hv_kv / self.vn[a]) / (row.vn_lv_kv / self.vn[b])))
        for row in net.ext_grid.itertuples():
            bus = at[row.bus]
            self.sources.append(("ext_grid", row.Index, bus, split(c / row.s_sc_max_mva, row.rx_max), None, None))
        for row in net.gen.itertuples():
            bus = at[row.bus]
            unit = getattr(row, "power_station_trafo", None)
            if pd.isna(unit):
                k = self.vn[bus] / (row.vn_kv * (1.0 + filled(getattr(row, "pg_percent", None)) / 100.0))
                k *= c / (1.0 + row.xdss_pu * math.sqrt(1.0 - row.cos_phi**2))
            else:
                k = units[int(unit)][0]
            z = k * complex(row.rdss_ohm, row.xdss_pu * row.vn_kv**2 / row.sn_mva)
            rated = row.sn_mva / (SQRT3 * row.vn_kv)
            self.sources.append(("gen", row.Index, bus, z / self.vn[bus] ** 2, rated, None))
            share = 0.15 if row.vn_kv <= 1.0 else 0.05 if row.sn_mva >= 100.0 else 0.07
            self.for_peak["gen", row.Index] = complex(share * z.imag, z.imag) / self.vn[bus] ** 2
        for row in net.motor.itertuples():
            bus = at[row.bus]
            power = row.pn_mech_mw / (row.efficiency_n_percent / 100.0 * row.cos_phi_n)
            z = split(row.vn_kv**2 / (row.lrc_pu * power), row.rx)
            pairs = getattr(row, "pole_pairs", math.nan)
            pairs = 1.0 if math.isnan(pairs) else pairs
            rated = power / (SQRT3 * row.vn_kv)
            self.sources.append(("motor", row.Index, bus, z / self.vn[bus] ** 2, rated, row.pn_mech_mw / pairs))
        self.z = np.linalg.inv(self.admittance(1.0))

    def admittance(self, ratio, for_peak=False):
        """The admittance matrix at ``ratio`` times the frequency of the network, for the peak current or the others."""
        at = lambda z: 1.0 / complex(z.real, z.imag * ratio)  # noqa: E731
        y = np.zeros((len(self.vn),) * 2, complex)
        for a, b, z, turns in self.branches:
            y[a, a] += at(z) / turns**2
            y[b, b] += at(z)
            y[a, b] -= at(z) / turns
            y[b, a] -= at(z) / turns
        for element, index, bus, z, _, _ in self.sources:
            y[bus, bus] += at(self.for_peak.get((element, index), z) if for_peak else z)
        return y

    def without_load(self, bus):
        """The voltages before the fault at ``bus``, as multiples of that there: the ratios on the way."""
        voltage, new = {bus: 1.0}, [bus]
        while new:
            here = new.pop()
            for a, b, _, ratio in self.branches:
                for near, there, times in ((a, b, 1.0 / ratio), (b, a, ratio)):
                    if near == here and there not in voltage:
                        voltage[there] = voltage[here] * times
                        new.append(there)
        return voltage

    def part(self, start, without, less=()):
        """The rows that the branches join ``start`` to if the row ``without`` is taken out, and the branches ``less``."""
        rows, new = {start}, [start]
        while new:
            here = new.pop()
            for k, (a, b, _, _) in enumerate(self.branches):
                for near, there in ((a, b), (b, a)):
                    if near == here and k not in less and there != without and there not in rows:
                        rows.add(there)
                        new.append(there)
        return rows

    def common_ways(self, bus, zf, shares):
        """Whether several sources reach the fault at ``bus`` through ``zf`` by a common way: some part of the network without
        that row holds more than one of them. ``shares`` has what each feeds into the fault as ``(row, magnitude)``. A
        hundredth of the current does not count, nor does a common way of a hundredth of the impedance of the fault."""
        whole = 1.0 / (self.z[bus, bus] + zf)
        matters, long = 0.01 * abs(whole) * self.c, 0.01 / abs(whole)

        def several(shares):
            return bool(shares) and sum(shares) - max(shares) > matters

        def by_own_ways(here, way, came):
            if way > long:
                return False
            around = {there for a, b, _, _ in self.branches for near, there in ((a, b), (b, a)) if near == here}
            if not any(several([share for row, share in shares if row in self.part(there, here)]) for there in around):
                return True
            # or from the next row on, if these branches are the only way there and little feeds in on this side of them
            for there in around - {came}:
                between = [k for k, (a, b, _, _) in enumerate(self.branches) if {a, b} == {here, there}]
                near = self.part(here, None, between)
                if there not in near and sum(share for row, share in shares if row in near) <= matters:
                    # per unit of either side, whose ratio differs from one by some per cent at the most
                    z = 1.0 / sum(1.0 / self.branches[k][2] / self.branches[k][3] for k in between)
                    if by_own_ways(there, way + abs(z), here):
                        return True
            return False

        return several([share for _, share in shares]) and not by_own_ways(bus, abs(zf), None)

    def fault(self, bus, tmin_s, z_ohm=0j):
        """The fault at ``bus`` through ``z_ohm``, in kA: ``ikss``; by the topology ``ib``, for ``"radial"`` the sum for sources
        that reach the fault on their own, for ``"meshed"`` the formula for meshed networks, and for ``"auto"`` by the rule
        that chooses (``chosen``); ``idc``, of the exact transient and for ``"meshed"`` by method C; and what every source
        has of ``ikss``, ``ib`` and ``idc``."""
        zf = z_ohm / self.vn[bus] ** 2
        whole = self.c / (self.z[bus, bus] + zf)
        ka = 1.0 / (SQRT3 * self.vn[bus])
        voltage = self.without_load(bus)
        dc, dc_of = self.dc(bus, tmin_s, z_ohm)
        alone, meshed, shares, of_sources = 0.0, whole, [], {}
        for element, index, row, z, rated, mw_per_pair in self.sources:
            current = self.z[row, bus] * whole / z
            in_ka = abs(current) / (SQRT3 * self.vn[row])
            keeps = 1.0
            if rated is not None and in_ka > 2.0 * rated:
                keeps = mu(in_ka / rated, tmin_s) * (1.0 if mw_per_pair is None else q(mw_per_pair, tmin_s))
            of_sources[element, index] = {"ikss": in_ka, "ib": keeps * in_ka, "idc": dc_of[element, index]}
            share = abs(current) * voltage.get(row, 0.0)
            shares.append((row, share))
            alone += keeps * share
            meshed -= 1j * z.imag * current / self.c * (1.0 - keeps) * current
        chosen = "meshed" if self.common_ways(bus, zf, shares) else "radial"
        ib = {"radial": min(alone, abs(whole)) * ka, "meshed": min(abs(meshed), abs(whole)) * ka}
        ib["auto"] = ib[chosen]
        periods = self.f_hz * tmin_s * (1.0 + 1e-12)
        fc = 0.27 if periods < 1.0 else 0.15 if periods < 2.5 else 0.092 if periods < 5.0 else 0.055
        z = np.linalg.inv(self.admittance(fc))[bus, bus] + complex(zf.real, zf.imag * fc)
        method_c = math.sqrt(2.0) * abs(whole) * ka * math.exp(-2.0 * math.pi * self.f_hz * tmin_s * z.real / z.imag * fc)
        idc = {"auto": dc, "radial": dc, "meshed": method_c}
        return {"ikss": abs(whole) * ka, "ib": ib, "idc": idc, "chosen": chosen, "sources": of_sources}

    def transient(self, bus, z_ohm=0j, for_peak=False):
        """That of a fault at ``bus`` through ``z_ohm``, for the peak current or the others: ``lam``, and the parts in kA, times
        ``sqrt(2)``, of the fault and of every source."""
        ways = [*self.branches]
        ways += [(None, row, self.for_peak.get((element, k), z) if for_peak else z, 1.0) for element, k, row, z, _, _ in self.sources]
        lam, parts = transient(len(self.vn), [*ways, (bus, None, z_ohm / self.vn[bus] ** 2, 1.0)])
        parts = math.sqrt(2.0) * self.c / SQRT3 * parts
        of_sources = zip(self.sources, parts[len(self.branches) : -1])
        return lam, parts[-1] / self.vn[bus], {(element, k): part / self.vn[row] for (element, k, row, *_), part in of_sources}

    def dc(self, bus, tmin_s, z_ohm=0j):
        """The d.c. component in kA ``tmin_s`` after the beginning of the fault at ``bus`` through ``z_ohm``, and that of every
        source, each at the worst instant for a fault to begin."""
        lam, whole, of_sources = self.transient(bus, z_ohm)
        left = lambda part: abs(np.exp(-2.0 * math.pi * self.f_hz * tmin_s * lam) @ part)  # noqa: E731
        return left(whole), {source: left(part) for source, part in of_sources.items()}

    def exact_peaks(self, bus, tk_s, z_ohm=0j):
        """The highest peak and the thermal equivalent current over ``tk_s`` of the fault and of every source, each at the
        worst instant for a fault to begin, as multiples of the peak and of the r.m.s. value of its alternating part."""
        lam, whole, of_sources = self.transient(bus, z_ohm, for_peak=True)
        w, t = 2.0 * math.pi * self.f_hz, np.linspace(0.0, tk_s, int(tk_s * self.f_hz) * 200 + 1)

        def both(part):
            # at the angle phi the current is the real part of exp(j phi) current
            current = np.exp(1j * w * t) * part.sum() - np.exp(-w * np.outer(t, lam)) @ part
            square, twice = (scipy.integrate.trapezoid(value, t) for value in (np.abs(current) ** 2, current**2))
            return highest_peak(lam, part), math.sqrt((square + abs(twice)) / tk_s) / abs(part.sum())

        return both(whole), {source: both(part) for source, part in of_sources.items()}

    def peaks(self, bus, tk_s, z_ohm=0j):
        """The factor ``kappa`` and ``ith`` in kA for a duration of ``tk_s``: of the fault at ``bus`` through ``z_ohm`` by method
        C, and of what every source has of it by the loop that has the same (:func:`factors`). With those of a source is how
        far off they may be found, as shares: the engine solves for every exponential of a d.c. component to 1.5e-4, and for
        its mean square to 2.8e-4, which counts the more, the more its parts are than what they add up to."""
        fault_z = lambda ratio: complex(z_ohm.real, ratio * z_ohm.imag) / self.vn[bus] ** 2  # noqa: E731
        at_50 = self.z[bus, bus] + fault_z(1.0)
        seen = np.linalg.inv(self.admittance(0.4, for_peak=True))[bus, bus] + fault_z(0.4)
        factor = kappa(0.4 * seen.real / seen.imag)
        ka = lambda current, row: abs(current) / (SQRT3 * self.vn[row])  # noqa: E731
        lam, _, parts = self.transient(bus, z_ohm, for_peak=True)
        of_sources = {}
        for element, index, row, z, _, _ in self.sources:
            part = parts[element, index]
            of_peak, m = factors(lam, part, self.f_hz, tk_s)
            ikss, times = ka(self.z[row, bus] * self.c / (at_50 * z), row), abs(part).sum() / abs(part.sum())
            of_sources[element, index] = (of_peak, ikss * math.sqrt(1.0 + m)), (3e-4 * times, 6e-4 * times**2)
        return (factor, ka(self.c / at_50, bus) * math.sqrt(1.0 + heat(factor, self.f_hz, tk_s))), of_sources
