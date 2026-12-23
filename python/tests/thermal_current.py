"""pandapower's thermal equivalent current, as perunit has it on purpose.

perunit's ``ith_ka`` is pandapower's but for three things, each a declared
difference of docs/reports/M2S.md:

* the factor ``m`` follows its formula up to a factor of the peak current of
  2, where pandapower 3.5.6 writes ``m = 0`` above 1.99 (difference 14);
* under method B for meshed networks ``m`` is found with the factor of
  ``R/X`` at the fault, without the 1.15 that the method has for the peak
  current and without the limits that go with it (difference 15);
* ``m`` is that of the network's frequency, pandapower's that of 50 Hz
  (difference 4).

``put_right`` rewrites the thermal currents in pandapower's result tables
accordingly, so that a test goes on comparing every column with pandapower.
It reads pandapower's numbers and the network and nothing of perunit: the
initial current of every row is pandapower's, the factor is pandapower's
(``ip / (sqrt(2) ikss)`` of a run of pandapower without the currents of
converters, which add to both without the factor, and for method B with
``topology="radial"``, which is the factor of ``R/X`` at the fault), and
``m`` is the formula written out here.

Before it changes a value it checks that it understands the one it
replaces: pandapower's own thermal current has to be its initial current
times ``sqrt(m + 1)`` with ``m`` of the factor of its peak current at 50 Hz,
to 1e-12, and the initial current itself above a factor of 1.99.
"""

import copy
import warnings

import numpy as np
import pandapower.shortcircuit as sc


def thermal_m(kappa, f_hz, tk_s):
    """The factor ``m`` of the heat of the decaying component:
    ``(exp(2x) - 1) / x`` with ``x = 2 f Tk ln(kappa - 1)`` (IEC 60909-0 as
    it is recalled); 2, the limit of it, at a factor of 2, and at any factor
    above."""
    kappa = np.minimum(np.asarray(kappa, dtype=float), 2.0)
    with np.errstate(divide="ignore", invalid="ignore"):
        x = 2.0 * f_hz * tk_s * np.log(kappa - 1.0)
        m = np.expm1(2.0 * x) / x
    return np.where(x == 0.0, 2.0, m)


def pandapowers_m(kappa, tk_s):
    """``m`` as pandapower 3.5.6 has it: that of 50 Hz, and 0 above a factor
    of 1.99."""
    return np.where(np.asarray(kappa, dtype=float) > 1.99, 0.0, thermal_m(kappa, 50.0, tk_s))


def method_b(options):
    """Whether ``options`` ask for method B for meshed networks."""
    return options.get("kappa_method", "C") == "B" and options.get("topology", "auto") == "meshed"


def peak_factors(net, **options):
    """pandapower's factor of the peak current at every faulted bus:
    ``ip / (sqrt(2) ikss)`` of a run without the currents of converters. A
    series with the index of pandapower's ``res_bus_sc``."""
    options = {key: value for key, value in options.items() if key not in ("branch_results", "return_all_currents", "ith")}
    options["ip"] = True
    quiet = copy.deepcopy(net)
    if len(quiet.sgen) and "k" in quiet.sgen:
        quiet.sgen["k"] = 0.0  # no current of a converter: ip = sqrt(2) kappa ikss
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sc.calc_sc(quiet, **options)
    table = quiet.res_bus_sc
    with np.errstate(divide="ignore", invalid="ignore"):
        return table.ip_ka / (np.sqrt(2.0) * table.ikss_ka)


def heat_factors(net, **options):
    """The factor perunit finds ``m`` with at every faulted bus, from
    pandapower: its factor of the peak current, and for method B for meshed
    networks its factor of ``topology="radial"``."""
    if method_b(options):
        options = dict(options, topology="radial")
    return peak_factors(net, **options)


def put_right(theirs, net, **options):
    """Rewrites ``ith_ka`` in pandapower's result tables ``theirs``, which
    were calculated from ``net`` with ``options``, to what perunit gives on
    purpose, and returns ``theirs``. A value that no declared difference
    touches stays pandapower's, bit for bit: at 50 Hz, outside method B for
    meshed networks, up to a factor of 1.99. Does nothing where no thermal
    current was asked for, and for a line-to-earth fault, for which
    pandapower writes none."""
    if not options.get("ith") or options.get("fault", "3ph") == "1ph":
        return theirs
    bus = theirs.res_bus_sc
    tk_s, f_hz = float(options.get("tk_s", 1.0)), float(net.f_hz)
    ikss, ith = bus.ikss_ka.to_numpy(dtype=float), bus.ith_ka.to_numpy(dtype=float)
    peak = peak_factors(net, **options)
    heat = heat_factors(net, **options) if method_b(options) else peak
    assert list(peak.index) == list(bus.index) and list(heat.index) == list(bus.index)
    peak, heat = peak.to_numpy(dtype=float), heat.to_numpy(dtype=float)
    live = np.isfinite(ikss) & (ikss > 0.0) & np.isfinite(ith) & ~np.isnan(peak) & ~np.isnan(heat)

    # pandapower's own value, understood: the formula at 50 Hz with the
    # factor of its peak current, and the initial current above 1.99
    zeroed = live & (ith == ikss)
    assert (peak[zeroed] > 1.99 - 1e-12).all(), peak[zeroed]
    assert (peak[live & ~zeroed] < 1.99 + 1e-12).all(), peak[live & ~zeroed]
    theirs_m = np.where(zeroed, 0.0, thermal_m(peak, 50.0, tk_s))
    assert np.allclose(ith[live], ikss[live] * np.sqrt(1.0 + theirs_m[live]), rtol=1e-12, atol=0.0), (ith, ikss, peak)

    ours_m = thermal_m(heat, f_hz, tk_s)
    declared = live & (zeroed | (f_hz != 50.0) | ~np.isclose(heat, peak, rtol=1e-12, atol=0.0))
    theirs.res_bus_sc["ith_ka"] = np.where(declared, ikss * np.sqrt(1.0 + ours_m), ith)

    # The lines of one fault have the factor of the faulted bus.
    lines = theirs.res_line_sc if "res_line_sc" in theirs else None
    if options.get("branch_results") and lines is not None and len(lines) and "ith_ka" in lines:
        assert len(bus) == 1, "the thermal currents of branches are put right for one fault"
        if declared[0]:
            line_ikss, line_ith = lines.ikss_ka.to_numpy(dtype=float), lines.ith_ka.to_numpy(dtype=float)
            # pandapower writes 1e10 for the lowest thermal current of no
            # current, which stays what it is
            known = np.isfinite(line_ikss) & np.isfinite(line_ith) & (np.abs(line_ith) < 1e9)
            assert np.allclose(line_ith[known], line_ikss[known] * np.sqrt(1.0 + theirs_m[0]), rtol=1e-12, atol=1e-15), (line_ith, line_ikss)
            theirs.res_line_sc["ith_ka"] = np.where(known, line_ikss * np.sqrt(1.0 + ours_m[0]), line_ith)
    return theirs
