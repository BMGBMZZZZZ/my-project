"""The breaking current of three-phase faults by hand: IEC 60909-0:2016, clauses 9 and 10, on dense matrices.

Everything is worked from the tables of the network without a line of perunit: the impedances of the sources with their
correction factors, one matrix, its inverse, the factors ``mu`` and ``q``, and both sums the standard has. The d.c.
component is there twice: as the standard approximates it, and as the exact transient of the network has it. It is
written for networks of lines, two-winding transformers, network feeders, generators and motors whose tables are filled.
"""

import math

import numpy as np
import scipy.linalg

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


class ByHand:
    """The network for the highest currents, per unit of 1 MVA and the nominal voltages."""

    def __init__(self, net, c=1.1):
        self.c, self.vn, self.f_hz = c, net.bus.vn_kv.to_numpy(), net.f_hz
        at = {bus: position for position, bus in enumerate(net.bus.index)}
        self.branches, self.sources = [], []  # (from, to, z at the to side, ratio); (element, index, row, z, rated kA, MW per pair)
        for row in net.line.itertuples():
            a, b = at[row.from_bus], at[row.to_bus]
            z = complex(row.r_ohm_per_km, row.x_ohm_per_km) * row.length_km / row.parallel
            self.branches.append((a, b, z / self.vn[b] ** 2, 1.0))
        for row in net.trafo.itertuples():
            a, b = at[row.hv_bus], at[row.lv_bus]
            r = row.vkr_percent / 100.0
            x = math.sqrt((row.vk_percent / 100.0) ** 2 - r**2)
            k_t = 0.95 * c / (1.0 + 0.6 * x)
            z = k_t * complex(r, x) * row.vn_lv_kv**2 / row.sn_mva / row.parallel
            self.branches.append((a, b, z / self.vn[b] ** 2, (row.vn_hv_kv / self.vn[a]) / (row.vn_lv_kv / self.vn[b])))
        for row in net.ext_grid.itertuples():
            bus = at[row.bus]
            self.sources.append(("ext_grid", row.Index, bus, split(c / row.s_sc_max_mva, row.rx_max), None, None))
        for row in net.gen.itertuples():
            bus = at[row.bus]
            k_g = self.vn[bus] / row.vn_kv * c / (1.0 + row.xdss_pu * math.sqrt(1.0 - row.cos_phi**2))
            z = k_g * complex(row.rdss_ohm, row.xdss_pu * row.vn_kv**2 / row.sn_mva)
            rated = row.sn_mva / (SQRT3 * row.vn_kv)
            self.sources.append(("gen", row.Index, bus, z / self.vn[bus] ** 2, rated, None))
        for row in net.motor.itertuples():
            bus = at[row.bus]
            power = row.pn_mech_mw / (row.efficiency_n_percent / 100.0 * row.cos_phi_n)
            z = split(row.vn_kv**2 / (row.lrc_pu * power), row.rx)
            pairs = getattr(row, "pole_pairs", math.nan)
            pairs = 1.0 if math.isnan(pairs) else pairs
            rated = power / (SQRT3 * row.vn_kv)
            self.sources.append(("motor", row.Index, bus, z / self.vn[bus] ** 2, rated, row.pn_mech_mw / pairs))
        self.z = np.linalg.inv(self.admittance(1.0))

    def admittance(self, ratio):
        """The admittance matrix at ``ratio`` times the frequency of the network."""
        at = lambda z: 1.0 / complex(z.real, z.imag * ratio)  # noqa: E731
        y = np.zeros((len(self.vn),) * 2, complex)
        for a, b, z, turns in self.branches:
            y[a, a] += at(z) / turns**2
            y[b, b] += at(z)
            y[a, b] -= at(z) / turns
            y[b, a] -= at(z) / turns
        for _, _, bus, z, _, _ in self.sources:
            y[bus, bus] += at(z)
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

    def meshed(self, bus):
        """Whether two sources reach the fault at ``bus`` by a common way: some part of the network without that bus
        holds more than one."""
        part = {k: k for k in range(len(self.vn))}

        def find(k):
            while part[k] != k:
                k = part[k]
            return k

        for a, b, _, _ in self.branches:
            if bus not in (a, b):
                part[find(a)] = find(b)
        held = [find(source[2]) for source in self.sources if source[2] != bus]
        return len(held) != len(set(held))

    def fault(self, bus, tmin_s, z_ohm=0j):
        """The fault at ``bus`` through ``z_ohm``: ``ikss``, and by the topology ``ib`` and ``idc``, ``"radial"`` the sums
        for sources that reach the fault on their own, ``"meshed"`` the formula for meshed networks and method C, and
        ``"auto"`` by the rule that chooses; the breaking currents of the sources. In kA."""
        zf = z_ohm / self.vn[bus] ** 2
        whole = self.c / (self.z[bus, bus] + zf)
        ka = 1.0 / (SQRT3 * self.vn[bus])
        angle = 2.0 * math.pi * self.f_hz * tmin_s
        voltage = self.without_load(bus)
        alone, meshed, dc_alone, of_sources = 0.0, whole, 0.0, {}
        for element, index, row, z, rated, mw_per_pair in self.sources:
            current = self.z[row, bus] * whole / z
            in_ka = abs(current) / (SQRT3 * self.vn[row])
            keeps = 1.0
            if rated is not None and in_ka > 2.0 * rated:
                keeps = mu(in_ka / rated, tmin_s) * (1.0 if mw_per_pair is None else q(mw_per_pair, tmin_s))
            of_sources[element, index] = keeps * in_ka
            share = abs(current) * voltage.get(row, 0.0)
            alone += keeps * share
            meshed -= 1j * z.imag * current / self.c * (1.0 - keeps) * current
            if share:
                # the impedance between source and fault; in a meshed network it can have a negative part
                way = 1.0 / current
                dc_alone += share * math.exp(-angle * way.real / way.imag) if min(way.real, way.imag) > 0.0 else math.nan
        periods = self.f_hz * tmin_s * (1.0 + 1e-12)
        ratio = 0.27 if periods < 1.0 else 0.15 if periods < 2.5 else 0.092 if periods < 5.0 else 0.055
        z = np.linalg.inv(self.admittance(ratio))[bus, bus] + complex(zf.real, zf.imag * ratio)
        dc_meshed = abs(whole) * math.exp(-angle * z.real / z.imag * ratio)
        chosen = "meshed" if self.meshed(bus) or zf and len(self.sources) > 1 else "radial"
        most = abs(whole)
        ib = {"radial": min(alone, most) * ka, "meshed": min(abs(meshed), most) * ka}
        dc_alone = dc_meshed if math.isnan(dc_alone) else min(dc_alone, most)
        idc = {"radial": math.sqrt(2.0) * dc_alone * ka, "meshed": math.sqrt(2.0) * dc_meshed * ka}
        ib["auto"], idc["auto"] = ib[chosen], idc[chosen]
        return {"ikss": most * ka, "ib": ib, "idc": idc, "chosen": chosen, "sources": of_sources}

    def exact_dc(self, bus, tmin_s):
        """The d.c. component of the fault at ``bus`` in kA after ``tmin_s``, at the worst instant for a fault to begin:
        the exact transient of the network of resistances and inductances.

        With the currents of a set of loops as unknowns the network is ``(R + s L) i = u v``; its generalized eigenvalues
        are the reciprocals of its time constants. A voltage ``sin(w t + phi)`` that starts at the fault leaves the part
        ``h exp(-w lam t) (cos(phi) - lam sin(phi)) / (1 + lam^2)`` of each to decay.
        """
        ways = list(self.branches) + [(None, row, z, 1.0) for _, _, row, z, _, _ in self.sources]
        ways.append((bus, None, 0j, 1.0))  # the fault
        into = np.zeros((len(self.vn), len(ways)))
        for k, (a, b, _, ratio) in enumerate(ways):
            if a is not None:
                into[a, k] -= 1.0 / ratio
            if b is not None:
                into[b, k] += 1.0
        loops = scipy.linalg.null_space(into)
        r, x = (loops.T @ np.diag([part(z) for _, _, z, _ in ways]) @ loops for part in (np.real, np.imag))
        lam, w = scipy.linalg.eigh(r, x)
        share = (w.T @ loops[-1]) ** 2 * np.exp(-2.0 * math.pi * self.f_hz * tmin_s * lam) / (1.0 + lam**2)
        return math.sqrt(2.0) * self.c * math.hypot(share.sum(), (share * lam).sum()) / (SQRT3 * self.vn[bus])
