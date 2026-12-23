"""The thermal equivalent short-circuit current of perunit.calc_sc where it
is perunit's own.

``Ith = I"k sqrt(m + n)`` with ``n = 1`` (a fault far from generators) and

    m = (exp(2 x) - 1) / x,    x = 2 f Tk ln(kappa - 1)

the heat of the decaying aperiodic component over the duration ``Tk`` of the
fault, ``kappa`` the factor of the peak current. The formula is written from
memory of IEC 60909-0: the text of the standard was not at hand. What
supports it is that it is the closed form of the integral of that
component, which the tests of crates/perunit-compile work out numerically,
and that pandapower 3.5.6 has the same formula.

pandapower differs from perunit in three things, which docs/reports/M2S.md
declares:

* difference 14: above a factor of 1.99 pandapower writes ``m = 0``, so that
  its thermal current falls to the initial current where the formula has
  its largest values. perunit follows the formula up to a factor of 2,
  where ``m = 2``, and takes a factor above 2 as 2;
* difference 15: under method B for meshed networks pandapower finds ``m``
  with the factor of the peak current, 1.15 times that of ``R/X`` at the
  fault with a limit of 1.8 or 2.0. perunit finds it with the factor of
  ``R/X`` at the fault itself, so that the thermal current of method B is
  that of ``topology="radial"`` bit for bit. The peak current is not
  touched;
* difference 4: pandapower's ``m`` is that of 50 Hz whatever the network's
  frequency.

Every expected value here is the formula written out in this file
(``m_of``, ``kappa_of``) or a number worked out in the comment beside it.
pandapower's own value is pinned where it shows the size of a difference.

Two things are measured against a circuit and not against a formula of the
standard, with calculations that are written out here and are this file's
own: a fault behind a series capacitor, where the reactance at the fault is
below zero and "a factor above 2 is taken as 2" is a convention
(``heat_of_a_series_circuit``), and a fault fed through two branches that
differ in ``R/X``, where the thermal current of method B is too low
(``heat_of_two_branches``).

The comparisons of every column with pandapower are in the other test
files, which put pandapower's thermal currents right with
``thermal_current.put_right`` first; the Rust side of this is
tests/thermal_current.rs.
"""

import copy
import logging
import math
import types
import warnings

import numpy as np
import pandapower as pp
import pandapower.shortcircuit as sc
import pytest

import perunit
import thermal_current

warnings.filterwarnings("ignore")
logging.getLogger("pandapower").setLevel(logging.ERROR)

SQRT2, SQRT3 = math.sqrt(2.0), math.sqrt(3.0)

#: The three ways to the factor of the peak current.
METHODS = {"C": dict(kappa_method="C"), "B": dict(kappa_method="B", topology="meshed"), "radial": dict(topology="radial")}

#: I"k of a feeder of 5000 MVA at 110 kV: 5000 / (sqrt(3) 110), in kA.
IKSS_FEEDER = 26.2431940540739


def m_of(kappa, f_hz=50.0, tk_s=1.0):
    """``m``, the formula written out; where ``x`` is 0 (a factor of 2) its
    limit, 2."""
    x = 2.0 * f_hz * tk_s * math.log(kappa - 1.0)
    return 2.0 if x == 0.0 else math.expm1(2.0 * x) / x


def kappa_of(rx):
    """The factor of the peak current of a ratio ``R/X``."""
    return 1.02 + 0.98 * math.exp(-3.0 * rx)


def heat(kappas, f_hz=50.0, tk_s=1.0):
    """``sqrt(m + 1)`` for every factor: the thermal over the initial current."""
    return np.array([math.sqrt(m_of(min(kappa, 2.0), f_hz, tk_s) + 1.0) for kappa in kappas])


def row_kappas(table):
    """The factor of ``R/X`` at the fault of every row of a bus table."""
    return np.array([kappa_of(r / x) for r, x in zip(table.rk_ohm, table.xk_ohm)])


def ours(net, *args, **options):
    net = copy.deepcopy(net)
    perunit.calc_sc(net, *args, **options)
    return net


def pandapowers(net, **options):
    net = copy.deepcopy(net)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sc.calc_sc(net, **options)
    return net


def feeder(rx, vn_kv=110.0, s_sc_mva=5000.0, sn_mva=100.0):
    """A feeder alone at its bus."""
    net = pp.create_empty_network(sn_mva=sn_mva)
    bus = pp.create_bus(net, vn_kv)
    pp.create_ext_grid(net, bus, s_sc_max_mva=s_sc_mva, rx_max=rx, s_sc_min_mva=0.6 * s_sc_mva, rx_min=rx)
    return net


def grid():
    from test_calc_sc import grid

    return grid()


def same_bits(a, b):
    """Whether two columns are the same numbers bit for bit, no number where
    the other has none."""
    a, b = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    return a.shape == b.shape and a.tobytes() == b.tobytes()


# --- the formula itself -----------------------------------------------------------


def test_the_formula_by_hand():
    # kappa = 1.8, 50 Hz, 1 s: x = 100 ln(0.8) = -22.314355, exp(2x) is
    # nothing, m = 1 / 22.314355 = 0.044814
    assert m_of(1.8) == pytest.approx(0.04481420117724551, rel=1e-12)
    assert m_of(1.8) == pytest.approx(1.0 / 22.314355131420976, rel=1e-12)
    # kappa = 1.99: x = 100 ln(0.99) = -1.0050336,
    # m = (exp(-2.0100672) - 1) / -1.0050336 = (0.1339797 - 1) / -1.0050336 = 0.8616830
    assert m_of(1.99) == pytest.approx(0.8616829703659349, rel=1e-12)
    # 0.1 s: x = -0.10050336, m = (0.8179069 - 1) / -0.10050336 = 1.8118107
    assert m_of(1.99, tk_s=0.1) == pytest.approx(1.8118107201296128, rel=1e-12)
    # kappa = 1.995, above pandapower's 1.99: x = 100 ln(0.995) = -0.5012542,
    # m = (exp(-1.0025084) - 1) / -0.5012542 = (0.3669578 - 1) / -0.5012542 = 1.2629165
    assert m_of(1.995) == pytest.approx(1.262916501365419, rel=1e-12)
    # the same x from 60 Hz and 1 s as from 50 Hz and 1.2 s
    assert m_of(1.7, 60.0, 1.0) == pytest.approx(m_of(1.7, 50.0, 1.2), rel=1e-15)
    # the limit at a factor of 2, and how it is approached: m = 2 (1 + x) for a small x
    assert m_of(2.0) == 2.0
    assert m_of(2.0 - 1e-9) == pytest.approx(2.0 * (1.0 - 100.0 * 1e-9), rel=1e-12)
    # the helper of the other test files has the same formula, and pandapower's
    assert float(thermal_current.thermal_m(1.995, 50.0, 1.0)) == pytest.approx(m_of(1.995), rel=1e-15)
    assert float(thermal_current.thermal_m(2.4, 50.0, 1.0)) == 2.0
    assert float(thermal_current.pandapowers_m(1.995, 1.0)) == 0.0
    assert float(thermal_current.pandapowers_m(1.99, 1.0)) == pytest.approx(m_of(1.99), rel=1e-15)


# --- up to a factor of 2 (difference 14) -------------------------------------------


@pytest.mark.parametrize("method", list(METHODS))
@pytest.mark.parametrize("tk_s", [0.1, 1.0, 3.0])
def test_without_resistance_the_thermal_current_is_sqrt_3_times_the_initial_current(method, tk_s):
    # A feeder of 5000 MVA at 110 kV: I"k = 5000 / (sqrt(3) 110) = 26.243194 kA.
    # Without resistance the aperiodic component does not decay: R/X = 0,
    # kappa = 2, x = 0 and m = 2 for any duration, so that
    # Ith = sqrt(3) I"k = 5000 / 110 = 45.454545 kA. pandapower writes the
    # initial current, 42.3 % less.
    net = feeder(0.0)
    options = dict(ip=True, ith=True, tk_s=tk_s, **METHODS[method])
    a, b = ours(net, **options).res_bus_sc, pandapowers(net, **options).res_bus_sc
    assert a.ikss_ka[0] == pytest.approx(IKSS_FEEDER, rel=1e-12)
    assert a.ith_ka[0] == pytest.approx(5000.0 / 110.0, rel=1e-12)
    assert a.ith_ka[0] == pytest.approx(45.4545454545, abs=1e-9)
    assert a.ip_ka[0] == pytest.approx(2.0 * SQRT2 * IKSS_FEEDER, rel=1e-12)
    assert b.ikss_ka[0] == pytest.approx(IKSS_FEEDER, rel=1e-12)
    assert b.ip_ka[0] == pytest.approx(a.ip_ka[0], rel=1e-12)
    assert b.ith_ka[0] == pytest.approx(IKSS_FEEDER, rel=1e-12)
    assert b.ith_ka[0] / a.ith_ka[0] - 1 == pytest.approx(1.0 / SQRT3 - 1.0, rel=1e-9)


@pytest.mark.parametrize("method", list(METHODS))
def test_above_a_factor_of_1_99_the_thermal_current_follows_the_formula(method):
    # R/X = 0.002: kappa = 1.02 + 0.98 exp(-0.006) = 1.9941376.
    # Tk = 1 s: x = 100 ln(0.9941376) = -0.5879646,
    #   m = (exp(-1.1759292) - 1) / -0.5879646 = (0.3085321 - 1) / -0.5879646 = 1.1760365,
    #   Ith = 26.243194 sqrt(2.1760365) = 38.712371 kA
    # Tk = 0.1 s: x = -0.05879646, m = (0.8890579 - 1) / -0.05879646 = 1.8868841,
    #   Ith = 26.243194 sqrt(2.8868841) = 44.589373 kA
    # pandapower: the initial current, 26.243194 kA, for both.
    net = feeder(0.002)
    assert kappa_of(0.002) == pytest.approx(1.9941376047728565, rel=1e-15)
    assert m_of(kappa_of(0.002)) == pytest.approx(1.1760364696600958, rel=1e-12)
    assert m_of(kappa_of(0.002), tk_s=0.1) == pytest.approx(1.886884053633743, rel=1e-12)
    for tk_s, pinned in ((1.0, 38.712371490), (0.1, 44.589372704)):
        options = dict(ip=True, ith=True, tk_s=tk_s, **METHODS[method])
        a, b = ours(net, **options).res_bus_sc, pandapowers(net, **options).res_bus_sc
        assert a.ikss_ka[0] == pytest.approx(IKSS_FEEDER, rel=1e-12)
        assert a.ith_ka[0] == pytest.approx(IKSS_FEEDER * math.sqrt(m_of(kappa_of(0.002), 50.0, tk_s) + 1.0), rel=1e-12)
        assert a.ith_ka[0] == pytest.approx(pinned, abs=1e-8)
        assert b.ith_ka[0] == pytest.approx(IKSS_FEEDER, rel=1e-12)
        # the peak current is pandapower's: with the factor itself, and under
        # method B with 1.15 times it, which is above the limit of 2
        factor = 2.0 if method == "B" else kappa_of(0.002)
        assert a.ip_ka[0] == pytest.approx(factor * SQRT2 * IKSS_FEEDER, rel=1e-12)
        assert a.ip_ka[0] == pytest.approx(b.ip_ka[0], rel=1e-12)


def test_the_thermal_current_has_no_step_at_a_factor_of_1_99():
    # The factor is 1.99 at R/X = -ln(0.97 / 0.98) / 3 = 0.0034188. With
    # less resistance than that pandapower's thermal current is the initial
    # current, with more it is 1.364 times it (sqrt(1 + 0.8617), Tk = 1 s):
    # a step of 36 % from one side to the other. perunit's falls steadily
    # from sqrt(3) at R/X = 0 as the resistance grows.
    assert -math.log(0.97 / 0.98) / 3.0 == pytest.approx(0.0034188, abs=1e-7)
    ratios = [0.0, 0.001, 0.002, 0.003, 0.0034, 0.003418, 0.003420, 0.0035, 0.004, 0.005, 0.01]
    for method in ("C", "radial"):
        found, theirs = [], []
        for rx in ratios:
            options = dict(ip=True, ith=True, **METHODS[method])
            a, b = ours(feeder(rx), **options).res_bus_sc, pandapowers(feeder(rx), **options).res_bus_sc
            assert a.ith_ka[0] / a.ikss_ka[0] == pytest.approx(math.sqrt(m_of(kappa_of(rx)) + 1.0), rel=1e-12)
            found.append(a.ith_ka[0] / a.ikss_ka[0])
            theirs.append(b.ith_ka[0] / b.ikss_ka[0])
        steps = np.diff(found)
        assert found[0] == pytest.approx(SQRT3, rel=1e-12) and (steps < 0).all()
        # no step: over the two parts in a million of R/X around the
        # threshold the ratio falls by 0.000127, as the formula has it
        # (1.364488 at 0.003418, 1.364361 at 0.003420)
        assert found[5] == pytest.approx(1.364488, abs=1e-6) and found[6] == pytest.approx(1.364361, abs=1e-6)
        assert (np.abs(steps) < 0.2).all() and abs(steps[5]) < 2e-4
        # pandapower: the initial current up to the threshold, 1.364 times it after
        assert theirs[:6] == pytest.approx([1.0] * 6, rel=1e-12)
        assert theirs[6] == pytest.approx(1.364361, abs=1e-6)
        assert theirs[6:] == pytest.approx(found[6:], rel=1e-12)


def test_the_thermal_current_of_method_b_has_no_step_either():
    # Under method B for meshed networks pandapower's factor is 1.15 times
    # that of R/X, limited to 2: it is 2 up to R/X = 0.10317 and falls
    # below 1.99 at R/X = 0.107225, where pandapower's thermal current
    # steps from the initial current to 1.364 times it. perunit's is that of
    # the factor of R/X itself, 1.016 times the initial current around
    # there, and has neither threshold in it.
    assert -math.log((2.0 / 1.15 - 1.02) / 0.98) / 3.0 == pytest.approx(0.10317, abs=1e-5)
    assert -math.log((1.99 / 1.15 - 1.02) / 0.98) / 3.0 == pytest.approx(0.107225, abs=1e-6)
    ratios = [0.09, 0.10, 0.10316, 0.10318, 0.105, 0.10722, 0.10724, 0.11, 0.12]
    found, theirs, peaks = [], [], []
    for rx in ratios:
        options = dict(ip=True, ith=True, **METHODS["B"])
        a, b = ours(feeder(rx), **options).res_bus_sc, pandapowers(feeder(rx), **options).res_bus_sc
        assert a.ith_ka[0] / a.ikss_ka[0] == pytest.approx(math.sqrt(m_of(kappa_of(rx)) + 1.0), rel=1e-12)
        assert a.ip_ka[0] == pytest.approx(min(1.15 * kappa_of(rx), 2.0) * SQRT2 * a.ikss_ka[0], rel=1e-12)
        assert a.ip_ka[0] == pytest.approx(b.ip_ka[0], rel=1e-12)
        found.append(a.ith_ka[0] / a.ikss_ka[0])
        theirs.append(b.ith_ka[0] / b.ikss_ka[0])
        peaks.append(a.ip_ka[0] / (SQRT2 * a.ikss_ka[0]))
    steps = np.diff(found)
    assert (steps < 0).all() and (np.abs(steps) < 2e-3).all()
    # 1.0164079 at 0.10316, 1.0164047 at 0.10318; 1.0157938 at 0.10722, 1.0157908 at 0.10724
    assert found[2:4] == pytest.approx([1.0164079, 1.0164047], abs=1e-7)
    assert found[5:7] == pytest.approx([1.0157938, 1.0157908], abs=1e-7)
    assert peaks[:3] == pytest.approx([2.0] * 3, rel=1e-12) and peaks[3] < 2.0 and peaks[5] > 1.99 > peaks[6]
    # pandapower: the initial current as long as its factor is above 1.99
    assert theirs[:6] == pytest.approx([1.0] * 6, rel=1e-12)
    assert theirs[6] == pytest.approx(math.sqrt(m_of(1.15 * kappa_of(0.10724)) + 1.0), rel=1e-12)
    assert theirs[6] == pytest.approx(1.3636, abs=1e-4)


def test_a_factor_above_2_is_taken_as_2():
    # Nothing in a network of the standard has a negative resistance, but
    # the tables can hold one: a feeder with R/X = 0.1 (Z = 1.1 * 110^2 /
    # 5000 = 2.662 ohm, X = 2.662 / sqrt(1.01) = 2.648789 ohm, R = 0.264879
    # ohm) and behind it 10 km of a line with -0.05 and 0.1 ohm/km. At the
    # far bus R = -0.235121 ohm, X = 3.648789 ohm, R/X = -0.064438, a factor
    # of 1.02 + 0.98 exp(0.193314) = 2.208999: a component that grows. The
    # formula of m is none for that; perunit takes the factor as 2, so that
    # Ith = sqrt(3) I"k, the largest the formula gives, and a number.
    # I"k = 1.1 * 110 / (sqrt(3) |Z|) = 69.859382 / 3.656357 = 19.106283 kA.
    from test_calc_sc import branch_difference

    net = feeder(0.1)
    far = pp.create_bus(net, 110.0)
    pp.create_line_from_parameters(net, 0, far, 10.0, r_ohm_per_km=-0.05, x_ohm_per_km=0.1, c_nf_per_km=0.0, max_i_ka=1.0)
    ikss = 1.1 * 110.0 / (SQRT3 * math.hypot(-0.235121, 3.648789))
    assert ikss == pytest.approx(19.106283, abs=1e-5)
    for method, options in METHODS.items():
        a, b = ours(net, ip=True, ith=True, **options).res_bus_sc, pandapowers(net, ip=True, ith=True, **options).res_bus_sc
        assert a.rk_ohm[far] / a.xk_ohm[far] == pytest.approx(-0.064438, abs=1e-6)
        assert a.ikss_ka[far] == pytest.approx(ikss, rel=1e-6)
        assert a.ith_ka[far] == pytest.approx(SQRT3 * a.ikss_ka[far], rel=1e-12)
        assert a.ith_ka[far] == pytest.approx(33.093053, abs=1e-5)
        # the peak current is what it was, and pandapower's: with the
        # factor above 2 as it is, under method B with the limit of 2
        factor = 2.0 if method == "B" else kappa_of(a.rk_ohm[far] / a.xk_ohm[far])
        assert method == "B" or factor == pytest.approx(2.208999, abs=1e-5)
        assert a.ip_ka[far] == pytest.approx(factor * SQRT2 * a.ikss_ka[far], rel=1e-9)
        assert a.ip_ka[far] == pytest.approx(b.ip_ka[far], rel=1e-9)
        assert b.ith_ka[far] == pytest.approx(b.ikss_ka[far], rel=1e-12)
        # the line carries the fault's current and has the heat of the faulted bus
        with_branches = dict(bus=far, branch_results=True, ip=True, ith=True, **options)
        line = ours(net, **with_branches).res_line_sc.loc[0]
        assert line.ikss_ka == pytest.approx(a.ikss_ka[far], rel=1e-9)
        assert line.ith_ka == pytest.approx(SQRT3 * line.ikss_ka, rel=1e-12)
        assert branch_difference(net, with_branches) is None
        # the feeder's own bus is as ever: 26.243194 sqrt(1.034127) = 26.687232 kA
        assert a.ith_ka[0] == pytest.approx(26.68723198755873, rel=1e-12)


def behind_a_series_capacitor(x_at_fault):
    """The feeder with R/X = 0.1 (Z = 1.1 * 110^2 / 5000 = 2.662 ohm,
    X = 2.662 / sqrt(1.01) = 2.648789 ohm, R = 0.264879 ohm) and behind it
    a line without resistance whose reactance leaves ``x_at_fault`` ohm at
    its far bus: a series capacitor of ``2.648789 - x_at_fault`` ohm. The
    network and the far bus."""
    net = feeder(0.1)
    far = pp.create_bus(net, 110.0)
    x_feeder = 1.1 * 110.0**2 / 5000.0 / math.sqrt(1.01)
    pp.create_line_from_parameters(net, 0, far, 1.0, r_ohm_per_km=0.0, x_ohm_per_km=x_at_fault - x_feeder, c_nf_per_km=0.0, max_i_ka=1.0)
    return net, far


@pytest.mark.parametrize("method", list(METHODS))
def test_where_the_reactance_at_the_fault_changes_its_sign_the_thermal_current_steps(method):
    # R/X below zero is also what a reactance below zero gives, the
    # resistance being positive: a series capacitor that outweighs what is
    # in front of it. The decision "a factor above 2 is taken as 2" holds
    # there too, and makes a step of the thermal current where the
    # reactance at the fault changes its sign:
    #   X = +1e-8 ohm: R/X = 2.6e7, kappa = 1.02, x = 100 ln(0.02) = -391.2023,
    #                  m = 1 / 391.2023 = 0.0025562, Ith = 1.0012773 I"k
    #   X = -1e-8 ohm: R/X = -2.6e7, the factor is without bound and is taken
    #                  as 2: m = 2, Ith = sqrt(3) I"k, 73 % more
    # for the same current, 1.1 * 110 / (sqrt(3) * 0.264879) = 263.7408 kA,
    # through the same resistance. It is the step that the factor itself
    # has at X = 0 and the peak current had before (1.02 on one side, no
    # bound on the other). pandapower has it in the peak current and writes
    # the initial current for the thermal one where X is below zero.
    # With 1 ohm left on either side:
    #   X = +1 ohm: R/X = 0.264879, kappa = 1.02 + 0.98 exp(-0.794637) = 1.462710,
    #               x = 100 ln(0.462710) = -77.0654, m = 0.012976, Ith = 1.006467 I"k
    #   X = -1 ohm: kappa = 1.02 + 0.98 exp(0.794637) = 3.189364 for the peak
    #               current, taken as 2 for the heat: Ith = sqrt(3) I"k
    assert math.sqrt(m_of(1.02) + 1.0) == pytest.approx(1.0012773, abs=1e-7)
    assert math.sqrt(m_of(kappa_of(0.264879)) + 1.0) == pytest.approx(1.006467, abs=1e-6)
    ratios = {}
    for x_at_fault, ikss, pinned in ((1.0, 67.5305, 1.462710), (1e-8, 263.7408, 1.02), (-1e-8, 263.7408, math.inf), (-1.0, 67.5305, 3.189364)):
        # the factor of R/X, without bound where exp() has no number for it
        exponent = -3.0 * 0.1 * (1.1 * 110.0**2 / 5000.0 / math.sqrt(1.01)) / x_at_fault
        kappa = 1.02 + 0.98 * math.exp(exponent) if exponent < 700.0 else math.inf
        assert kappa == pinned if math.isinf(pinned) else kappa == pytest.approx(pinned, abs=1e-6)
        net, far = behind_a_series_capacitor(x_at_fault)
        options = dict(ip=True, ith=True, **METHODS[method])
        a, b = ours(net, **options).res_bus_sc, pandapowers(net, **options).res_bus_sc
        assert a.rk_ohm[far] == pytest.approx(0.264879, abs=1e-6) and a.xk_ohm[far] == pytest.approx(x_at_fault, abs=1e-12)
        assert a.ikss_ka[far] == pytest.approx(ikss, abs=1e-4) and b.ikss_ka[far] == pytest.approx(a.ikss_ka[far], rel=1e-12)
        ratios[x_at_fault] = a.ith_ka[far] / a.ikss_ka[far]
        expected = SQRT3 if x_at_fault < 0 else math.sqrt(m_of(kappa) + 1.0)
        assert ratios[x_at_fault] == pytest.approx(expected, rel=1e-12), (method, x_at_fault)
        # the peak current is what it was, and pandapower's: the factor of
        # R/X as the formula gives it, under method B 1.15 times it up to 2
        factor = min(1.15 * kappa, 2.0) if method == "B" else kappa
        found = a.ip_ka[far] / (SQRT2 * a.ikss_ka[far])
        assert found == factor if math.isinf(factor) else found == pytest.approx(factor, abs=1e-6)
        assert a.ip_ka[far] == b.ip_ka[far] if math.isinf(factor) else a.ip_ka[far] == pytest.approx(b.ip_ka[far], rel=1e-9)
        # pandapower's thermal current: the initial current where the
        # factor is above 1.99, else that of the factor of its peak current
        theirs = 1.0 if factor > 1.99 else math.sqrt(m_of(factor) + 1.0)
        assert b.ith_ka[far] / b.ikss_ka[far] == pytest.approx(theirs, rel=1e-12)
    assert ratios[-1e-8] / ratios[1e-8] == pytest.approx(1.729841, abs=1e-6)
    # Where the capacitor cancels the reactance exactly, X at the fault is
    # what rounding leaves of it (some 1e-16 ohm), and its sign decides
    # between the two values: an accident. With the base power of this
    # network the reactance in the table comes out below zero, and the one
    # at the equivalent frequency of method C above.
    net, far = behind_a_series_capacitor(0.0)
    table = ours(net, ip=True, ith=True, **METHODS[method]).res_bus_sc
    assert abs(table.xk_ohm[far]) < 1e-12
    ratio = table.ith_ka[far] / table.ikss_ka[far]
    assert ratio == pytest.approx(1.0012773, abs=1e-7) or ratio == pytest.approx(SQRT3, abs=1e-7)


def heat_of_a_series_circuit(r, x_l, x_c, tk_s, f_hz=50.0, angles=360):
    """``Ith / I`` of a resistance, an inductance and a capacitor in series
    that are switched on to a sinusoidal voltage, the capacitor without
    charge: the root of the mean square of the current over ``tk_s``, over
    the steady-state current, the largest over the switching angles.

    The current is the steady state and the free oscillation that cancels
    it and the capacitor's voltage at the first instant: four exponentials
    ``a_k exp(s_k t)``, whose products are integrated in closed form. The
    reactances are those at ``f_hz``."""
    w = 2.0 * math.pi * f_hz
    inductance, capacitance = x_l / w, 1.0 / (w * x_c)
    z = complex(r, x_l - x_c)
    # the free oscillation: eigenvalues of d/dt (i, v) = [[-R/L, -1/L], [1/C, 0]] (i, v)
    lam, vec = np.linalg.eig(np.array([[-r / inductance, -1.0 / inductance], [1.0 / capacitance, 0.0]], dtype=complex))
    worst = 0.0
    for n in range(angles):
        # steady state of the current per sqrt(2) I, as the imaginary part of i_ss exp(j w t)
        i_ss = np.exp(1j * math.pi * n / angles) * abs(z) / z
        v_ss = i_ss / (1j * w * capacitance)
        k = np.linalg.solve(vec, np.array([-i_ss.imag, -v_ss.imag], dtype=complex))
        # i(t) = sum of a exp(s t): the steady state as two conjugate terms, the free part as two
        terms = [(i_ss / 2j, 1j * w), (-np.conj(i_ss) / 2j, -1j * w), (vec[0, 0] * k[0], lam[0]), (vec[0, 1] * k[1], lam[1])]
        square = 0.0
        for a, s in terms:
            for b, t in terms:
                square += a * b * (tk_s if abs(s + t) < 1e-12 else np.expm1((s + t) * tk_s) / (s + t))
        # the current is per sqrt(2) I: twice the mean square is (Ith / I)^2
        worst = max(worst, math.sqrt(2.0 * square.real / tk_s))
    return worst


def test_with_a_series_capacitor_the_factor_2_is_a_convention_and_not_the_heat_of_the_circuit():
    # What the circuit of the test above does, worked out exactly: the
    # feeder's R = 0.264879 ohm and X_L = 2.648789 ohm and the capacitor in
    # series, switched on at the worst angle. Nothing in it grows: the free
    # part is an oscillation that dies out with 2 L / R = 64 ms. Ith over
    # the steady-state current, and what perunit writes:
    #
    #   X at the fault   X_C / X_L   0.02 s   0.1 s    1 s     perunit
    #   +1 ohm             0.622     0.748    1.112    1.013   1.272, 1.063, 1.006
    #   -1e-8 ohm          1.000     0.165    0.544    0.951   1.732
    #   -1 ohm             1.378     0.675    1.185    1.018   1.732
    #   -2 ohm             1.755     1.236    1.242    1.027   1.732
    #   -7.946 ohm         4         1.992    1.489    1.062   1.732
    #   -21.190 ohm        9         2.772    1.934    1.134   1.732
    #
    # Where X is below zero perunit writes sqrt(3) I"k for every duration.
    # With a capacitor up to 1.76 times the feeder's reactance that is 39 %
    # to 218 % above the circuit at 0.1 s and 69 % to 82 % above at 1 s. It
    # is no bound either: with a capacitor of four and of nine times the
    # reactance the circuit has more over 0.02 s, the free oscillation
    # being three times the steady state at nine. pandapower writes the
    # initial current in every row below zero. And where the capacitor
    # leaves an inductive reactance (the first row) the factor of R/X is
    # not the circuit's either, in both programs. The factors describe a
    # resistance and an inductance; a series capacitor is outside what
    # they describe.
    x_l = 1.1 * 110.0**2 / 5000.0 / math.sqrt(1.01)
    r = 0.1 * x_l
    # the calculation itself, where it is known: without a capacitor to
    # speak of (1e-9 ohm) it is the R-L circuit, whose heat the formula of
    # the standard follows within 1 %: 1.1477 against sqrt(1 + m) = 1.1577
    assert heat_of_a_series_circuit(r, x_l, 1e-9, 0.1) == pytest.approx(1.1477, abs=1e-4)
    assert math.sqrt(m_of(kappa_of(0.1), tk_s=0.1) + 1.0) == pytest.approx(1.1577, abs=1e-4)
    durations = (0.02, 0.1, 1.0)
    table = (
        (1.0, (0.7475, 1.1121, 1.0131)),
        (-1e-8, (0.1649, 0.5443, 0.9511)),
        (-1.0, (0.6754, 1.1847, 1.0175)),
        (-2.0, (1.2355, 1.2421, 1.0265)),
        (-3.0 * x_l, (1.9918, 1.4889, 1.0617)),
        (-8.0 * x_l, (2.7717, 1.9341, 1.1342)),
    )
    assert (-3.0 * x_l, -8.0 * x_l) == pytest.approx((-7.946, -21.190), abs=1e-3)
    for x_at_fault, circuit in table:
        net, far = behind_a_series_capacitor(x_at_fault)
        for tk_s, expected in zip(durations, circuit):
            assert heat_of_a_series_circuit(r, x_l, x_l - x_at_fault, tk_s) == pytest.approx(expected, abs=1.5e-4), (x_at_fault, tk_s)
            a, b = ours(net, ith=True, tk_s=tk_s).res_bus_sc, pandapowers(net, ith=True, tk_s=tk_s).res_bus_sc
            if x_at_fault < 0:
                assert a.ith_ka[far] / a.ikss_ka[far] == pytest.approx(SQRT3, rel=1e-12)
                assert b.ith_ka[far] / b.ikss_ka[far] == pytest.approx(1.0, rel=1e-12)
            else:
                # the factor of R/X = 0.264879, in both programs
                written = math.sqrt(m_of(kappa_of(0.264879), tk_s=tk_s) + 1.0)
                assert written == pytest.approx({0.02: 1.2724, 0.1: 1.0629, 1.0: 1.0065}[tk_s], abs=1e-4)
                assert a.ith_ka[far] / a.ikss_ka[far] == pytest.approx(written, abs=1e-6)
                assert b.ith_ka[far] / b.ikss_ka[far] == pytest.approx(written, abs=1e-6)
    # the sizes said above
    assert SQRT3 / 1.2421 - 1.0 == pytest.approx(0.394, abs=1e-3) and SQRT3 / 0.5443 - 1.0 == pytest.approx(2.182, abs=1e-3)
    assert SQRT3 / 1.0265 - 1.0 == pytest.approx(0.687, abs=1e-3) and SQRT3 / 0.9511 - 1.0 == pytest.approx(0.821, abs=1e-3)
    assert 1.9918 > SQRT3 and 2.7717 > SQRT3


@pytest.mark.parametrize("method", list(METHODS))
def test_a_fault_of_almost_no_duration_has_the_whole_decaying_component_at_every_factor(method):
    # As the duration goes to nothing, x goes to 0 and m to 2 whatever the
    # factor: the component has not decayed yet. For a small x,
    # m = 2 + 2x + 4/3 x^2, so e.g. R/X = 0.1 (kappa = 1.7460019) at 1 ns:
    # x = 1e-7 ln(0.7460019) = -2.930272e-8, m = 2 - 5.860544e-8,
    # Ith = sqrt(3 - 5.860544e-8) I"k = 1.7320507906 I"k.
    # No duration gives more than sqrt(3) I"k, and none a step at a factor
    # of 1.99 (R/X = 0.0034188): written as exp(2x) - 1, the expression of
    # the longer faults, m would be 0 below 1.99 at 1e-17 s and above 2 at
    # 1e-12 s.
    assert math.sqrt(3.0 - 5.860544e-8) == pytest.approx(1.7320507906, abs=1e-10)
    assert kappa_of(0.00341) > 1.99 > kappa_of(0.00343)
    for tk_s in (1e-300, 1e-17, 1e-15, 1e-12, 1e-9, 1e-6, 1e-4):
        ratios = []
        for rx in (0.0, 0.002, 0.00341, 0.00343, 0.02, 0.1, 0.5, 2.0):
            table = ours(feeder(rx), ip=True, ith=True, tk_s=tk_s, **METHODS[method]).res_bus_sc
            ratio = table.ith_ka[0] / table.ikss_ka[0]
            assert ratio == pytest.approx(math.sqrt(m_of(kappa_of(rx), 50.0, tk_s) + 1.0), rel=1e-12), (tk_s, rx)
            assert ratio <= SQRT3 * (1.0 + 2.3e-16), (tk_s, rx, ratio)
            ratios.append(ratio)
        steps = np.diff(ratios)
        # it falls with the resistance, or stays where the difference is below the last digit
        assert (steps <= 0).all(), (tk_s, ratios)
        # across 1.99: the two feeders differ by 2e-5 in R/X
        assert abs(steps[2]) < 1e-5, (tk_s, ratios)
        if tk_s <= 1e-15:
            assert ratios == pytest.approx([SQRT3] * len(ratios), rel=1e-12)
    table = ours(feeder(0.1), ith=True, tk_s=1e-9, **METHODS[method]).res_bus_sc
    assert table.ith_ka[0] / table.ikss_ka[0] == pytest.approx(1.7320507906, abs=1e-10)


# --- method B for meshed networks (difference 15) -----------------------------------


@pytest.mark.parametrize("case", ["max", "min"])
@pytest.mark.parametrize("tk_s", [1.0, 0.25])
def test_under_method_b_the_thermal_current_is_that_of_a_radial_network_and_the_peak_current_is_not(case, tk_s):
    net = grid()
    options = dict(case=case, ip=True, ith=True, tk_s=tk_s)
    meshed, radial = ours(net, **options, **METHODS["B"]).res_bus_sc, ours(net, **options, **METHODS["radial"]).res_bus_sc
    assert same_bits(meshed.ith_ka, radial.ith_ka)
    for column in ("ikss_ka", "skss_mw", "rk_ohm", "xk_ohm"):
        assert same_bits(meshed[column], radial[column])
    # by the formula, from the impedance at the fault that the row has
    kappas = row_kappas(radial)
    assert np.allclose(radial.ith_ka, radial.ikss_ka * heat(kappas, tk_s=tk_s), rtol=1e-12, atol=0.0)
    assert np.allclose(radial.ip_ka, kappas * SQRT2 * radial.ikss_ka, rtol=1e-12, atol=0.0)
    # the peak current of method B: 1.15 times the factor, up to 1.8 at the
    # bus of 0.4 kV and up to 2.0 at the others
    limits = np.where(net.bus.vn_kv.to_numpy() <= 1.0, 1.8, 2.0)
    assert list(limits) == [2.0] * 5 + [1.8, 2.0]
    by_b = np.minimum(1.15 * kappas, limits)
    assert np.allclose(meshed.ip_ka, by_b * SQRT2 * meshed.ikss_ka, rtol=1e-12, atol=0.0)
    assert (meshed.ip_ka > 1.09 * radial.ip_ka).all()
    # and it is pandapower's peak current, whose thermal current has the
    # factor of the peak current in it, and nothing of the heat above 1.99
    theirs = pandapowers(net, **options, **METHODS["B"]).res_bus_sc
    assert np.allclose(meshed.ip_ka, theirs.ip_ka, rtol=1e-9, atol=0.0)
    pandapowers_heat = np.array([1.0 if kappa > 1.99 else math.sqrt(m_of(kappa, 50.0, tk_s) + 1.0) for kappa in by_b])
    assert np.allclose(theirs.ith_ka, theirs.ikss_ka * pandapowers_heat, rtol=1e-9, atol=0.0)
    if case == "max" and tk_s == 1.0:
        # R/X at the seven buses, the factors, and what perunit's thermal
        # current is of pandapower's. At the feeder's bus and at the 20 kV
        # bus behind the transformer 1.15 times the factor is above 1.99
        # (2.008 and 2.099), where pandapower has the initial current:
        # sqrt(1 + m(1.7460)) = sqrt(1.034127) = 1.016920, 1.69 % more.
        # At the others pandapower's factor is the larger and its thermal
        # current with it, e.g. bus 3: sqrt(1 + m(1.6506)) / sqrt(1 + m(1.8982))
        # = sqrt(1.023262) / sqrt(1.093115) = 1.011564 / 1.045521 = 0.967521.
        assert (radial.rk_ohm / radial.xk_ohm).to_numpy() == pytest.approx([0.1, 0.326707, 0.065357, 0.146969, 0.191182, 0.204353, 0.185122], abs=1e-6)
        assert kappas == pytest.approx([1.746002, 1.387760, 1.825516, 1.650584, 1.572253, 1.550857, 1.582385], abs=1e-6)
        sizes = (meshed.ith_ka / theirs.ith_ka - 1).to_numpy()
        assert sizes == pytest.approx([0.016920, -0.004308, 0.025745, -0.032479, -0.013955, -0.011698, -0.015261], abs=1e-6)
        assert math.sqrt(1.023262) / math.sqrt(1.093115) == pytest.approx(1 + sizes[3], abs=1e-6)


@pytest.mark.parametrize("vn_kv, limit, pandapowers_limit", [(0.4, 1.8, 1.8), (1.0, 1.8, 2.0), (1.001, 2.0, 2.0)])
def test_at_low_voltage_the_limit_of_method_b_is_for_the_peak_current_only(vn_kv, limit, pandapowers_limit):
    # A feeder with R/X = 0.05: the factor is 1.02 + 0.98 exp(-0.15) =
    # 1.863494, above the 1.8 that method B allows a peak current at low
    # voltage. The heat is that of the factor as it is:
    # x = 100 ln(0.863494) = -14.676854, m = 1 / 14.676854 = 0.068134,
    # Ith = 1.033506 I"k at every voltage. pandapower finds m with the
    # limited factor: at 0.4 kV with 1.8 (m = 0.044814, 1.022162 I"k, so
    # that perunit's is 1.11 % more), at 1 kV, which it takes for high
    # voltage, and above with 2.0 (the initial current, 3.35 % more).
    net = feeder(0.05, vn_kv=vn_kv, s_sc_mva=50.0, sn_mva=10.0)
    assert kappa_of(0.05) == pytest.approx(1.863494, abs=1e-6) and m_of(kappa_of(0.05)) == pytest.approx(0.068134, abs=1e-6)
    meshed, radial = ours(net, ip=True, ith=True, **METHODS["B"]).res_bus_sc, ours(net, ip=True, ith=True, **METHODS["radial"]).res_bus_sc
    assert same_bits(meshed.ith_ka, radial.ith_ka)
    assert meshed.ith_ka[0] == pytest.approx(meshed.ikss_ka[0] * math.sqrt(m_of(kappa_of(0.05)) + 1.0), rel=1e-12)
    assert meshed.ith_ka[0] / meshed.ikss_ka[0] == pytest.approx(1.033506, abs=1e-6)
    assert meshed.ip_ka[0] == pytest.approx(limit * SQRT2 * meshed.ikss_ka[0], rel=1e-12)
    assert radial.ip_ka[0] == pytest.approx(kappa_of(0.05) * SQRT2 * radial.ikss_ka[0], rel=1e-12)
    theirs = pandapowers(net, ip=True, ith=True, **METHODS["B"]).res_bus_sc
    assert theirs.ip_ka[0] == pytest.approx(pandapowers_limit * SQRT2 * theirs.ikss_ka[0], rel=1e-12)
    expected = math.sqrt(m_of(1.8) + 1.0) if pandapowers_limit == 1.8 else 1.0
    assert theirs.ith_ka[0] / theirs.ikss_ka[0] == pytest.approx(expected, rel=1e-12)
    assert meshed.ith_ka[0] / theirs.ith_ka[0] - 1 == pytest.approx(0.011098 if pandapowers_limit == 1.8 else 0.033506, abs=1e-6)


def test_the_network_s_frequency_and_the_duration_are_in_the_heat_of_every_method():
    # At 60 Hz the same component decays over more periods in the same
    # time: x has the frequency in it. At the feeder's bus (R/X = 0.1,
    # kappa = 1.7460019, I"k = 26.243194 kA), Tk = 0.5 s:
    # x = 2 * 60 * 0.5 ln(0.7460019) = 60 * -0.2930272 = -17.581631,
    # m = 1 / 17.581631 = 0.0568775, Ith = 26.243194 sqrt(1.0568775) = 26.979197 kA;
    # at 50 Hz: x = -14.651360, m = 0.0682531, Ith = 27.124002 kA.
    assert m_of(kappa_of(0.1), 60.0, 0.5) == pytest.approx(1.0 / 17.581631429187218, rel=1e-12)
    assert IKSS_FEEDER * math.sqrt(m_of(kappa_of(0.1), 60.0, 0.5) + 1.0) == pytest.approx(26.979197, abs=1e-6)
    assert IKSS_FEEDER * math.sqrt(m_of(kappa_of(0.1), 50.0, 0.5) + 1.0) == pytest.approx(27.124002, abs=1e-6)
    for f_hz, pinned in ((60.0, 26.979197), (50.0, 27.124002)):
        net = grid()
        net.f_hz = f_hz
        for method, options in METHODS.items():
            for tk_s in (0.5, 0.1, 3.0):
                table = ours(net, ip=True, ith=True, tk_s=tk_s, **options).res_bus_sc
                # the factor the heat is of: that of R/X at the fault under
                # method B and in a radial network, that of the peak current
                # under method C (the network has no converter)
                kappas = (table.ip_ka / (SQRT2 * table.ikss_ka)).to_numpy() if method == "C" else row_kappas(table)
                assert np.allclose(table.ith_ka, table.ikss_ka * heat(kappas, f_hz, tk_s), rtol=1e-12, atol=0.0), (f_hz, method, tk_s)
                if tk_s == 0.5:
                    assert table.ith_ka[0] == pytest.approx(pinned, abs=1e-6)
            # the longer the fault, the less the decaying component counts
            longer = [ours(net, ith=True, tk_s=tk_s, **options).res_bus_sc.ith_ka.to_numpy() for tk_s in (0.1, 0.5, 3.0)]
            assert (longer[0] > longer[1]).all() and (longer[1] > longer[2]).all()
    # under method B the thermal current is that of a radial network at 60 Hz too
    net = grid()
    net.f_hz = 60.0
    assert same_bits(ours(net, ith=True, tk_s=0.2, **METHODS["B"]).res_bus_sc.ith_ka, ours(net, ith=True, tk_s=0.2, **METHODS["radial"]).res_bus_sc.ith_ka)


@pytest.mark.parametrize("method", list(METHODS))
def test_a_doubly_fed_machine_at_the_faulted_bus_prescribes_the_factor_of_the_heat_too(method):
    # The factor of a doubly-fed asynchronous generator is given with the
    # machine (sgen.kappa, here 1.7) and stands for the peak current at its
    # bus in every method: under method B it is not multiplied by 1.15.
    # The heat at that bus is of the same factor:
    # x = 100 ln(0.7) = -35.667494, m = 1 / 35.667494 = 0.028037,
    # Ith = sqrt(1.028037) I"k = 1.013921 I"k. pandapower has the same.
    from test_calc_sc import assert_same_currents, branch_difference, converter

    net = grid()
    converter(net, generator_type="async_doubly_fed", kappa=1.7, max_ik_ka=0.6, rx=0.1, current_source=False)
    at = 6
    for tk_s in (1.0, 0.1):
        options = dict(ip=True, ith=True, tk_s=tk_s, **METHODS[method])
        table = ours(net, **options).res_bus_sc
        assert table.ip_ka[at] == pytest.approx(1.7 * SQRT2 * table.ikss_ka[at], rel=1e-12)
        assert table.ith_ka[at] == pytest.approx(table.ikss_ka[at] * math.sqrt(m_of(1.7, 50.0, tk_s) + 1.0), rel=1e-12)
        if tk_s == 1.0:
            assert table.ith_ka[at] / table.ikss_ka[at] == pytest.approx(1.013921, abs=1e-6)
        # every column of every bus against pandapower, whose thermal
        # currents of the other buses are put right for method B
        assert_same_currents(net, **options)
        theirs = pandapowers(net, **options).res_bus_sc
        assert theirs.ith_ka[at] == pytest.approx(table.ith_ka[at], rel=1e-12)
    # at the other buses method B has its own peak current and the heat of a radial network
    meshed, radial = ours(net, ip=True, ith=True, **METHODS["B"]).res_bus_sc, ours(net, ip=True, ith=True, **METHODS["radial"]).res_bus_sc
    assert same_bits(meshed.ith_ka, radial.ith_ka)
    assert meshed.ip_ka[at] == pytest.approx(radial.ip_ka[at], rel=1e-12) and (meshed.ip_ka.drop(at) > 1.09 * radial.ip_ka.drop(at)).all()
    # The lines of a fault at the machine's bus have the machine's factor
    # too, for the peak and for the heat: 1.013921 times their initial
    # current. The factor of R/X at that bus (0.180857: 1.589627) would
    # give 1.009421. Every table and column is pandapower's.
    options = dict(bus=at, branch_results=True, ip=True, ith=True, **METHODS[method])
    tables = ours(net, **options)
    assert tables.res_bus_sc.rk_ohm[at] / tables.res_bus_sc.xk_ohm[at] == pytest.approx(0.180857, abs=1e-6)
    assert kappa_of(0.180857) == pytest.approx(1.589627, abs=1e-6) and math.sqrt(m_of(kappa_of(0.180857)) + 1.0) == pytest.approx(1.009421, abs=1e-6)
    lines = tables.res_line_sc
    carrying = lines.ikss_ka > 1e-9
    assert carrying.sum() >= 4
    assert np.allclose(lines.ith_ka[carrying] / lines.ikss_ka[carrying], math.sqrt(m_of(1.7) + 1.0), rtol=1e-12, atol=0.0)
    assert np.allclose(lines.ith_ka[carrying] / lines.ikss_ka[carrying], 1.013921, rtol=0.0, atol=1e-6)
    assert np.allclose(lines.ip_ka[carrying], 1.7 * SQRT2 * lines.ikss_ka[carrying], rtol=1e-12, atol=0.0)
    assert branch_difference(net, options) is None
    # the lines of a fault at another bus have the factor of that bus
    options = dict(options, bus=4)
    tables = ours(net, **options)
    kappa = (tables.res_bus_sc.ip_ka / (SQRT2 * tables.res_bus_sc.ikss_ka)).iloc[0] if method == "C" else row_kappas(tables.res_bus_sc)[0]
    lines = tables.res_line_sc
    carrying = lines.ikss_ka > 1e-9
    assert carrying.sum() >= 4 and abs(kappa - 1.7) > 0.05
    assert np.allclose(lines.ith_ka[carrying] / lines.ikss_ka[carrying], math.sqrt(m_of(kappa) + 1.0), rtol=1e-12, atol=0.0)
    assert branch_difference(net, options) is None


@pytest.mark.parametrize("fault", ["2ph", "1ph", "2ph-g"])
def test_a_doubly_fed_machine_prescribes_the_factor_of_the_heat_of_an_unbalanced_fault_at_its_bus(fault):
    # The feeder, the transformer and the line of the tests of unbalanced
    # faults, with a doubly-fed generator of the factor 1.7 at the end of
    # the line, bus 2. An unbalanced fault there takes the factor of the
    # three-phase fault, which is the machine's: Ith = 1.013921 I"k at the
    # bus and in the line, by every method, where R/X of the fault (0.172776,
    # a factor of 1.603605) would give 1.009856. At the two other buses the
    # factor is that of R/X.
    from test_calc_sc_unbalanced import difference
    from test_calc_sc_unbalanced import grid as with_zero_sequence

    net = with_zero_sequence("Dyn")
    at = pp.create_sgen(net, 2, p_mw=2.0, sn_mva=2.5, generator_type="async_doubly_fed", kappa=1.7, max_ik_ka=0.6, rx=0.1, current_source=False)
    at = int(net.sgen.bus[at])
    assert at == 2 and list(net.bus.index) == [0, 1, 2]
    assert kappa_of(0.172776) == pytest.approx(1.603605, abs=1e-6) and math.sqrt(m_of(kappa_of(0.172776)) + 1.0) == pytest.approx(1.009856, abs=1e-6)
    for method, how in METHODS.items():
        options = dict(fault=fault, ip=True, ith=True, **how)
        table = ours(net, **options).res_bus_sc
        assert table.rk_ohm[at] / table.xk_ohm[at] == pytest.approx(0.172776, abs=1e-6)
        assert table.ip_ka[at] == pytest.approx(1.7 * SQRT2 * table.ikss_ka[at], rel=1e-12)
        assert table.ith_ka[at] / table.ikss_ka[at] == pytest.approx(math.sqrt(m_of(1.7) + 1.0), rel=1e-12)
        assert table.ith_ka[at] / table.ikss_ka[at] == pytest.approx(1.013921, abs=1e-6)
        if method != "C":
            others = table.drop(at)
            assert np.allclose(others.ith_ka, others.ikss_ka * heat(row_kappas(others)), rtol=1e-12, atol=0.0)
            assert (np.abs(row_kappas(others) - 1.7) > 0.04).all()
        # the line, during the fault at the machine's bus
        tables = ours(net, at, branch_results=True, **options)
        lines = tables.res_line_sc
        assert len(lines) == 1 and (lines.ikss_ka > 1.0).all()
        assert np.allclose(lines.ith_ka, lines.ikss_ka * math.sqrt(m_of(1.7) + 1.0), rtol=1e-12, atol=0.0)
        assert np.allclose(lines.ip_ka, 1.7 * SQRT2 * lines.ikss_ka, rtol=1e-12, atol=0.0)
        if fault != "2ph-g":
            # pandapower has the machine's factor there too (and no thermal
            # current at all for the line-to-earth fault)
            size, where = difference(net, options)
            assert size < 1e-9, f"{method}: {where} differs by {size:.2e}"


@pytest.mark.parametrize("method", list(METHODS))
def test_at_60_hz_the_lines_of_a_fault_have_the_heat_of_60_hz(method):
    # The frequency of the network is in the heat of the branch tables as
    # it is in that of the bus table. A fault at bus 2 of the network at
    # 60 Hz, 0.5 s: R/X = 0.065357, kappa = 1.825516 (method C finds the
    # same there: all of the fault's current comes through the transformer),
    #   x = 2 * 60 * 0.5 ln(0.825516) = 60 * -0.191747 = -11.50480,
    #   m = 1 / 11.50480 = 0.086920, Ith = sqrt(1.086920) I"k = 1.042555 I"k
    # where 50 Hz has x = -9.58733, m = 0.104304, Ith = 1.050859 I"k.
    from test_calc_sc import branch_difference

    assert math.sqrt(m_of(1.825516, 60.0, 0.5) + 1.0) == pytest.approx(1.042555, abs=1e-6)
    assert math.sqrt(m_of(1.825516, 50.0, 0.5) + 1.0) == pytest.approx(1.050859, abs=1e-6)
    net = grid()
    net.f_hz = 60.0
    for bus in (2, 4, 5):
        options = dict(bus=bus, branch_results=True, ip=True, ith=True, tk_s=0.5, **METHODS[method])
        tables = ours(net, **options)
        row = tables.res_bus_sc
        kappa = (row.ip_ka / (SQRT2 * row.ikss_ka)).iloc[0] if method == "C" else row_kappas(row)[0]
        expected = math.sqrt(m_of(kappa, 60.0, 0.5) + 1.0)
        assert row.ith_ka.iloc[0] / row.ikss_ka.iloc[0] == pytest.approx(expected, rel=1e-12)
        lines = tables.res_line_sc
        carrying = lines.ikss_ka > 1e-9
        assert carrying.sum() >= (1 if bus == 2 else 4)
        assert np.allclose(lines.ith_ka[carrying] / lines.ikss_ka[carrying], expected, rtol=1e-12, atol=0.0), bus
        # with 50 Hz in the formula it would be 0.2 % to 0.8 % more
        assert math.sqrt(m_of(kappa, 50.0, 0.5) + 1.0) > 1.002 * expected
        if bus == 2:
            assert kappa == pytest.approx(1.825516, abs=1e-6)
            assert (lines.ith_ka[carrying] / lines.ikss_ka[carrying]).to_numpy() == pytest.approx([1.042555], abs=1e-6)
        # every table and column against pandapower, whose thermal
        # currents are those of 50 Hz and are put right for the frequency
        assert branch_difference(net, options) is None
        theirs = pandapowers(net, **options).res_line_sc
        if method != "B":
            assert np.allclose(theirs.ith_ka[carrying] / theirs.ikss_ka[carrying], math.sqrt(m_of(kappa, 50.0, 0.5) + 1.0), rtol=1e-9, atol=0.0)


@pytest.mark.parametrize("fault", ["2ph", "1ph", "2ph-g"])
def test_at_60_hz_unbalanced_faults_have_the_heat_of_60_hz(fault):
    # And in the heat of unbalanced faults, at the buses and in the line.
    # At the end of the line, bus 2, the three-phase fault has R/X =
    # 0.182411 and kappa = 1.586978; 60 Hz and 0.5 s:
    #   x = 60 ln(0.586978) = 60 * -0.532768 = -31.96608, m = 1 / 31.96608 =
    #   0.031283, Ith = sqrt(1.031283) I"k = 1.015521 I"k
    # where 50 Hz has x = -26.63840, m = 0.037540, Ith = 1.018597 I"k.
    from test_calc_sc_unbalanced import difference
    from test_calc_sc_unbalanced import grid as with_zero_sequence

    assert math.sqrt(m_of(1.586978, 60.0, 0.5) + 1.0) == pytest.approx(1.015521, abs=1e-6)
    assert math.sqrt(m_of(1.586978, 50.0, 0.5) + 1.0) == pytest.approx(1.018597, abs=1e-6)
    net = with_zero_sequence("Dyn")
    net.f_hz = 60.0
    for method, how in METHODS.items():
        options = dict(fault=fault, ip=True, ith=True, tk_s=0.5, **how)
        table = ours(net, **options).res_bus_sc
        kappas = (table.ip_ka / (SQRT2 * table.ikss_ka)).to_numpy() if method == "C" else row_kappas(table)
        assert kappas == pytest.approx([1.746002, 1.878015, 1.586978], abs=1e-6)
        assert np.allclose(table.ith_ka, table.ikss_ka * heat(kappas, 60.0, 0.5), rtol=1e-12, atol=0.0), method
        assert (table.ith_ka / table.ikss_ka).to_numpy() == pytest.approx([1.028045, 1.062127, 1.015521], abs=1e-6)
        # 50 Hz would give 1.033563, 1.074122 and 1.018597
        assert (heat(kappas, 50.0, 0.5) > 1.003 * heat(kappas, 60.0, 0.5)).all()
        # the line, during a fault at its end
        lines = ours(net, 2, branch_results=True, **options).res_line_sc
        assert len(lines) == 1 and (lines.ikss_ka > 1.0).all()
        assert np.allclose(lines.ith_ka, lines.ikss_ka * heat(kappas[2:], 60.0, 0.5), rtol=1e-12, atol=0.0), method
        if fault != "2ph-g":
            # every column pandapower has, its thermal currents of the
            # line-to-line fault put right for the frequency
            size, where = difference(net, options)
            assert size < 1e-9, f"{method}: {where} differs by {size:.2e}"


# --- faults that are not three-phase ---------------------------------------------


@pytest.mark.parametrize("case", ["max", "min"])
@pytest.mark.parametrize("fault", ["2ph", "1ph", "2ph-g"])
def test_unbalanced_faults_under_method_b_have_the_heat_of_the_three_phase_factor_of_the_fault(fault, case):
    # The factor of an unbalanced fault is that of the three-phase fault at
    # the same bus (the positive-sequence R/X that the row has), for the
    # peak current and for the heat. Under method B the peak current has
    # 1.15 times it, limited to 2; the heat has the factor itself.
    from test_calc_sc_unbalanced import grid as with_zero_sequence

    net = with_zero_sequence("Dyn")
    options = dict(fault=fault, case=case, ip=True, ith=True, tk_s=0.4)
    tables = {method: ours(net, **options, **METHODS[method]).res_bus_sc for method in METHODS}
    meshed, radial = tables["B"], tables["radial"]
    assert same_bits(meshed.ith_ka, radial.ith_ka)
    assert same_bits(meshed.ikss_ka, radial.ikss_ka)
    kappas = row_kappas(radial)
    assert np.isfinite(radial.ith_ka).all() and len(kappas) == 3
    assert np.allclose(radial.ith_ka, radial.ikss_ka * heat(kappas, tk_s=0.4), rtol=1e-12, atol=0.0)
    assert np.allclose(radial.ip_ka, kappas * SQRT2 * radial.ikss_ka, rtol=1e-12, atol=0.0)
    assert np.allclose(meshed.ip_ka, np.minimum(1.15 * kappas, 2.0) * SQRT2 * meshed.ikss_ka, rtol=1e-12, atol=0.0)
    assert (meshed.ip_ka > 1.06 * radial.ip_ka).all()
    # method C: the factor of its peak current
    by_c = tables["C"]
    assert np.allclose(by_c.ith_ka, by_c.ikss_ka * heat((by_c.ip_ka / (SQRT2 * by_c.ikss_ka)).to_numpy(), tk_s=0.4), rtol=1e-12, atol=0.0)
    if case == "max":
        # the three-phase fault at the same buses has the same factors:
        # R/X = 0.1, 0.044310, 0.182411 and 1.746002, 1.878015, 1.586978
        three = ours(net, case=case, ip=True, ith=True, tk_s=0.4, **METHODS["radial"]).res_bus_sc
        assert row_kappas(three) == pytest.approx(kappas, rel=1e-12)
        assert kappas == pytest.approx([1.746002, 1.878015, 1.586978], abs=1e-6)
        assert np.allclose(three.ith_ka / three.ikss_ka, radial.ith_ka / radial.ikss_ka, rtol=1e-12, atol=0.0)
    if fault == "2ph":
        # pandapower has a thermal current for this fault; put right, it is perunit's
        from test_calc_sc_unbalanced import difference

        for method in METHODS.values():
            size, where = difference(net, dict(options, **method))
            assert size < 1e-9, f"{where} differs by {size:.2e}"
        theirs = pandapowers(net, **options, **METHODS["B"]).res_bus_sc
        assert np.allclose(theirs.ip_ka, meshed.ip_ka, rtol=1e-9, atol=0.0)
        assert (np.abs(theirs.ith_ka / meshed.ith_ka - 1) > 0.01).all()


# --- the branches of a fault -------------------------------------------------------


@pytest.mark.parametrize("bus", [2, 4, 5])
def test_under_method_b_the_lines_of_a_fault_have_the_heat_of_the_faulted_bus(bus):
    from test_calc_sc import branch_difference

    net = grid()
    options = dict(bus=bus, branch_results=True, ip=True, ith=True, tk_s=0.5)
    meshed, radial = ours(net, **options, **METHODS["B"]), ours(net, **options, **METHODS["radial"])
    kappa = row_kappas(radial.res_bus_sc)[0]
    limit = 1.8 if net.bus.vn_kv[bus] <= 1.0 else 2.0
    for table in ("res_bus_sc", "res_line_sc"):
        a, b = meshed[table], radial[table]
        assert list(a.columns) == list(b.columns) and "ith_ka" in a and "ip_ka" in a and len(a) > 0
        for column in a.columns:
            if column != "ip_ka":
                assert same_bits(a[column], b[column]), f"{table}.{column}"
        # the heat and the peak of every line are those of the fault: the
        # line's largest current times the factors of the faulted bus
        assert np.allclose(b.ith_ka, b.ikss_ka * heat([kappa], tk_s=0.5)[0], rtol=1e-12, atol=1e-15)
        assert np.allclose(b.ip_ka, kappa * SQRT2 * b.ikss_ka, rtol=1e-12, atol=1e-15)
        assert np.allclose(a.ip_ka, min(1.15 * kappa, limit) * SQRT2 * a.ikss_ka, rtol=1e-12, atol=1e-15)
    carrying = radial.res_line_sc.ikss_ka > 1e-9
    assert carrying.sum() >= 1 and (meshed.res_line_sc.ip_ka[carrying] > 1.09 * radial.res_line_sc.ip_ka[carrying]).all()
    # against pandapower: every table and column, the thermal currents put right
    for method in METHODS.values():
        assert branch_difference(net, dict(options, **method)) is None
    theirs = pandapowers(net, **options, **METHODS["B"])
    assert np.allclose(theirs.res_line_sc.ip_ka, meshed.res_line_sc.ip_ka, rtol=1e-8, atol=1e-12)
    assert (np.abs(theirs.res_line_sc.ith_ka[carrying] / meshed.res_line_sc.ith_ka[carrying] - 1) > 0.01).all()


@pytest.mark.parametrize("fault", ["2ph", "1ph", "2ph-g"])
def test_the_lines_of_an_unbalanced_fault_under_method_b(fault):
    from test_calc_sc_unbalanced import grid as with_zero_sequence

    net = with_zero_sequence("Dyn")
    options = dict(fault=fault, branch_results=True, ip=True, ith=True)
    meshed, radial = ours(net, 2, **options, **METHODS["B"]), ours(net, 2, **options, **METHODS["radial"])
    kappa = row_kappas(radial.res_bus_sc)[0]
    assert kappa == pytest.approx(1.586978, abs=1e-6) and 1.15 * kappa < 2.0
    for table in ("res_bus_sc", "res_line_sc"):
        a, b = meshed[table], radial[table]
        assert same_bits(a.ith_ka, b.ith_ka) and same_bits(a.ikss_ka, b.ikss_ka)
        assert np.allclose(b.ith_ka, b.ikss_ka * heat([kappa])[0], rtol=1e-12, atol=0.0)
        assert np.allclose(a.ip_ka, 1.15 * b.ip_ka, rtol=1e-12, atol=0.0)
        assert (b.ith_ka > b.ikss_ka).all() and (b.ikss_ka > 1.0).all()


# --- what else is in a network -----------------------------------------------------


def situations():
    from test_calc_sc import SITUATIONS

    return list(SITUATIONS)


@pytest.mark.parametrize("situation", situations())
def test_every_situation_under_method_b_and_in_a_radial_network(situation):
    # What feeds a fault and what carries it, as in test_calc_sc.py, with
    # the thermal current asked for under the two methods that have the
    # factor of R/X at the fault: the heat is the same bit for bit, the
    # initial current with what converters add times the formula, and every
    # column is pandapower's with its thermal currents put right.
    from test_calc_sc import SITUATIONS, assert_same_currents

    for case, extra in (("max", {}), ("min", {}), ("max", dict(r_fault_ohm=0.05, x_fault_ohm=0.1, tk_s=0.3))):
        net = grid()
        SITUATIONS[situation](net)
        options = dict(case=case, ip=True, ith=True, **extra)
        meshed = assert_same_currents(net, **options, **METHODS["B"]).res_bus_sc
        radial = assert_same_currents(net, **options, **METHODS["radial"]).res_bus_sc
        assert same_bits(meshed.ith_ka, radial.ith_ka)
        # no current where nothing feeds the fault, and no thermal current then
        known = radial.ikss_ka.notna().to_numpy()
        assert known.sum() >= 6 and radial.ith_ka.isna().to_numpy().tolist() == (~known).tolist()
        # the factor of R/X at the fault, the fault's own impedance in it;
        # a doubly-fed machine prescribes its own at its bus
        kappas = row_kappas(radial[known])
        if situation == "a doubly-fed generator":
            kappas[list(radial.index[known]).index(6)] = 1.7
        expected = radial.ikss_ka[known] * heat(kappas, tk_s=extra.get("tk_s", 1.0))
        assert np.allclose(radial.ith_ka[known], expected, rtol=1e-9, atol=0.0), situation


def test_power_station_units_under_method_b():
    # The buses of a unit's generator included (3 and 4): R/X = 0.0367 at
    # bus 3, a factor of 1.898, which method B raises to its limit of 2 for
    # the peak current. pandapower's thermal current is the initial current
    # there; perunit's is sqrt(1 + m(1.898)) = 1.045 times it.
    from test_power_station_units import GENERATOR_BUSES, difference, station

    net = station()
    for fault in ("3ph", "2ph"):
        for case in ("max", "min"):
            options = dict(fault=fault, case=case, ip=True, ith=True)
            meshed, radial = ours(net, **options, **METHODS["B"]).res_bus_sc, ours(net, **options, **METHODS["radial"]).res_bus_sc
            assert same_bits(meshed.ith_ka, radial.ith_ka)
            kappas = row_kappas(radial)
            assert np.allclose(radial.ith_ka, radial.ikss_ka * heat(kappas), rtol=1e-12, atol=0.0)
            assert np.allclose(meshed.ip_ka, np.minimum(1.15 * kappas, 2.0) * SQRT2 * meshed.ikss_ka, rtol=1e-12, atol=0.0)
            for method in ("B", "radial"):
                size, where = difference(net, dict(options, **METHODS[method]))
                assert size < 1e-9, f"{fault}, {case}, {method}: {where} differs by {size:.2e}"
            if fault == "3ph" and case == "max":
                assert GENERATOR_BUSES == (3, 4)
                assert kappas[3] == pytest.approx(1.898, abs=1e-3)
                assert meshed.ith_ka[3] / meshed.ikss_ka[3] == pytest.approx(1.045, abs=1e-3)
                theirs = pandapowers(net, **options, **METHODS["B"]).res_bus_sc
                assert theirs.ith_ka[3] == pytest.approx(theirs.ikss_ka[3], rel=1e-12)
                assert theirs.ip_ka[3] == pytest.approx(meshed.ip_ka[3], rel=1e-9)


# --- what is open about method B: a mesh of branches that differ in R/X -----------------


def heat_of_two_branches(rx_1, rx_2, tk_s, f_hz=50.0, angles=3600):
    """``Ith / I"k`` of a fault that one voltage feeds through two branches
    of the same reactance and the ratios ``R/X`` given, with the heat of
    the two decaying components as they are, each with its own time
    constant ``X / (omega R)``.

    Branch k carries ``sqrt(2) I_k [sin(w t + a - phi_k) - sin(a - phi_k)
    exp(-t / tau_k)]`` with the phasor ``I_k = 1 / (R_k / X_k + j)``. The
    decaying parts add; the mean of the square of their sum over ``tk_s``,
    in units of the square of the initial current ``|I_1 + I_2|``, is what
    ``m`` stands for. It is integrated in closed form and taken at the
    switching angle ``a`` that makes it largest. Derived here, not read
    from the standard."""
    w = 2.0 * math.pi * f_hz
    currents = [1.0 / complex(rx, 1.0) for rx in (rx_1, rx_2)]
    rates = [w * rx for rx in (rx_1, rx_2)]  # 1 / tau
    largest = 0.0
    for a in np.linspace(0.0, math.pi, angles + 1):
        parts = [-SQRT2 * abs(i) * math.sin(a + math.atan2(i.imag, i.real)) for i in currents]
        integral = sum(p * q * -math.expm1(-(r + s) * tk_s) / (r + s) for p, r in zip(parts, rates) for q, s in zip(parts, rates))
        largest = max(largest, integral / tk_s / abs(sum(currents)) ** 2)
    return math.sqrt(1.0 + largest)


def two_feeders(rx_1, rx_2):
    """Two feeders at one bus of 110 kV, each with a reactance of
    1.1 * 110^2 / 2500 = 5.324 ohm and the ratio ``R/X`` given."""
    net = pp.create_empty_network(sn_mva=100.0)
    bus = pp.create_bus(net, 110.0)
    for rx in (rx_1, rx_2):
        power = 2500.0 / math.sqrt(1.0 + rx * rx)
        pp.create_ext_grid(net, bus, s_sc_max_mva=power, rx_max=rx, s_sc_min_mva=0.6 * power, rx_min=rx)
    return net


def test_two_feeders_that_differ_in_r_over_x_give_the_caveat_of_method_b_its_size():
    # The simplest mesh: a fault fed by two feeders of the same reactance,
    # one with R/X = 0.05 and one with R/X = 1. The component of the first
    # decays with 64 ms, that of the second with 3 ms. Integrated as they
    # are (heat_of_two_branches), Ith = 1.1260 I"k at 0.1 s and 1.0138 I"k
    # at 1 s. What the factors make of it:
    #
    # R/X at the fault, of the two in parallel:
    #   Y = 1 / (0.05 + j) + 1 / (1 + j) = (0.049875 - 0.997506j) + (0.5 - 0.5j),
    #   R/X = 0.549875 / 1.497506 = 0.367194, kappa = 1.02 + 0.98 exp(-1.101582) = 1.345698
    #   0.1 s: x = 10 ln(0.345698) = -10.62190, m = 1 / 10.62190 = 0.094145,
    #          Ith = 1.046014 I"k: 7.1 % below the integrated heat
    #   1 s:   m = 0.0094145, Ith = 1.004696 I"k: 0.9 % below
    # That is perunit's thermal current under method B and for
    # topology="radial". R/X at the fault is nearer the branch that
    # carries less of the heat.
    #
    # 1.15 times that factor, 1.547553, which pandapower's method B has:
    #   0.1 s: x = 10 ln(0.547553) = -6.02297, m = (1 - e^-12.046) / 6.02297 = 0.166030,
    #          Ith = 1.079829 I"k: 4.1 % below; 1 s: 1.008267 I"k: 0.5 % below
    #
    # Method C, each reactance times 0.4 and the ratio times 0.4:
    #   Y = 1 / (0.05 + 0.4j) + 1 / (1 + 0.4j) = (0.307692 - 2.461538j) + (0.862069 - 0.344828j),
    #   R/X = 0.4 * 1.169761 / 2.806366 = 0.166730, kappa = 1.02 + 0.98 exp(-0.500189) = 1.614288
    #   0.1 s: x = 10 ln(0.614288) = -4.87292, m = (1 - e^-9.746) / 4.87292 = 0.205204,
    #          Ith = 1.097818 I"k: 2.5 % below; 1 s: 1.010209 I"k: 0.4 % below
    #
    # So in such a mesh the thermal current of method B is too low, that of
    # method C is closer and too low as well. (pandapower's own method C
    # treats the two feeders of one bus as one impedance and finds the
    # factor of R/X again: difference 2 of docs/reports/M2S.md.)
    assert heat_of_two_branches(0.05, 1.0, 0.1) == pytest.approx(1.1260, abs=1e-4)
    assert heat_of_two_branches(0.05, 1.0, 1.0) == pytest.approx(1.0138, abs=1e-4)
    # the calculation itself, where it is known: two branches of one R/X
    # are one branch, whose heat the formula follows within 1 %
    assert heat_of_two_branches(0.1, 0.1, 0.1) == pytest.approx(1.1479, abs=1e-4)
    assert math.sqrt(m_of(kappa_of(0.1), tk_s=0.1) + 1.0) == pytest.approx(1.1577, abs=1e-4)
    net = two_feeders(0.05, 1.0)
    for tk_s, by_ratio, by_product, by_c, sizes in ((0.1, 1.046014, 1.079829, 1.097818, (-0.071, -0.041, -0.025)), (1.0, 1.004696, 1.008267, 1.010209, (-0.009, -0.005, -0.004))):
        integrated = heat_of_two_branches(0.05, 1.0, tk_s)
        found = {}
        for method, how in METHODS.items():
            table = ours(net, ip=True, ith=True, tk_s=tk_s, **how).res_bus_sc
            assert table.rk_ohm[0] / table.xk_ohm[0] == pytest.approx(0.367194, abs=1e-6)
            found[method] = table.ith_ka[0] / table.ikss_ka[0]
            peak = table.ip_ka[0] / (SQRT2 * table.ikss_ka[0])
            assert peak == pytest.approx({"radial": 1.345698, "B": 1.547553, "C": 1.614288}[method], abs=1e-6)
        assert found["radial"] == found["B"] == pytest.approx(by_ratio, abs=1e-6)
        assert found["C"] == pytest.approx(by_c, abs=1e-6)
        theirs = pandapowers(net, ip=True, ith=True, tk_s=tk_s, **METHODS["B"]).res_bus_sc
        assert theirs.ith_ka[0] / theirs.ikss_ka[0] == pytest.approx(by_product, abs=1e-6)
        # pandapower's method C takes the two feeders of the bus as one impedance
        theirs = pandapowers(net, ip=True, ith=True, tk_s=tk_s, **METHODS["C"]).res_bus_sc
        assert theirs.ith_ka[0] / theirs.ikss_ka[0] == pytest.approx(by_ratio, abs=1e-6)
        assert (by_ratio / integrated - 1.0, by_product / integrated - 1.0, by_c / integrated - 1.0) == pytest.approx(sizes, abs=5e-4)
    # Further apart, R/X = 0.03 beside 3 (R/X at the fault 0.300221): method
    # B 1.0558 and method C 1.1900 for 1.2986 at 0.1 s, 18.7 % and 8.4 %
    # below; 1.0057 and 1.0208 for 1.0396 at 1 s, 3.3 % and 1.8 % below.
    # pandapower's method B, 1.15 times the factor: 1.1032 and 1.0108,
    # 15.0 % and 2.8 % below.
    net = two_feeders(0.03, 3.0)
    for tk_s, integrated, values, sizes in ((0.1, 1.2986, (1.0558, 1.1900, 1.1032), (-0.187, -0.084, -0.150)), (1.0, 1.0396, (1.0057, 1.0208, 1.0108), (-0.033, -0.018, -0.028))):
        assert heat_of_two_branches(0.03, 3.0, tk_s) == pytest.approx(integrated, abs=1e-4)
        found = [ours(net, ith=True, tk_s=tk_s, **METHODS[method]).res_bus_sc for method in ("B", "C")]
        found.append(pandapowers(net, ip=True, ith=True, tk_s=tk_s, **METHODS["B"]).res_bus_sc)
        assert found[0].rk_ohm[0] / found[0].xk_ohm[0] == pytest.approx(0.300221, abs=1e-6)
        ratios = [table.ith_ka[0] / table.ikss_ka[0] for table in found]
        assert ratios == pytest.approx(values, abs=1e-4)
        assert [ratio / integrated - 1.0 for ratio in ratios] == pytest.approx(sizes, abs=5e-4)
    # Where the branches agree there is nothing to understate: both
    # methods have the formula of one branch, 0.9 % above the integrated
    # heat at 0.1 s, and 1.15 times the factor would be at its limit of 2
    # and give sqrt(3), 51 % above.
    net = two_feeders(0.1, 0.1)
    for method in ("B", "C"):
        table = ours(net, ith=True, tk_s=0.1, **METHODS[method]).res_bus_sc
        assert table.ith_ka[0] / table.ikss_ka[0] == pytest.approx(1.157710, abs=1e-6)
    assert 1.157710 / 1.1479 - 1.0 == pytest.approx(0.009, abs=5e-4) and SQRT3 / 1.1479 - 1.0 == pytest.approx(0.509, abs=5e-4)
    assert min(1.15 * kappa_of(0.1), 2.0) == 2.0
    # pandapower's method B writes the initial current there (a factor above 1.99)
    theirs = pandapowers(net, ip=True, ith=True, tk_s=0.1, **METHODS["B"]).res_bus_sc
    assert theirs.ith_ka[0] / theirs.ikss_ka[0] == pytest.approx(1.0, rel=1e-12)


# --- the helper of the other test files --------------------------------------------


def test_what_is_put_right_in_pandapowers_tables_is_what_is_declared_and_nothing_else():
    # At 50 Hz, outside method B and up to a factor of 1.99 the helper
    # leaves every number of pandapower as it is, bit for bit.
    net = grid()
    for method in ("C", "radial"):
        for extra in ({}, dict(case="min", tk_s=0.3), dict(fault="2ph"), dict(bus=4, branch_results=True)):
            options = dict(ip=True, ith=True, **extra, **METHODS[method])
            theirs = pandapowers(net, **options)
            before = {table: theirs[table].copy() for table in ("res_bus_sc", "res_line_sc")}
            assert thermal_current.put_right(theirs, net, **options) is theirs
            for table, was in before.items():
                assert theirs[table].equals(was) and all(same_bits(theirs[table][c], was[c]) for c in was.columns), (method, extra, table)
    # Under method B it changes the thermal currents and nothing else; of a
    # network at 60 Hz also; above 1.99 also.
    hz60 = grid()
    hz60.f_hz = 60.0
    for network, options in ((net, dict(ip=True, ith=True, **METHODS["B"])), (hz60, dict(ip=True, ith=True)), (feeder(0.002), dict(ip=True, ith=True))):
        theirs = pandapowers(network, **options)
        was = theirs.res_bus_sc.copy()
        thermal_current.put_right(theirs, network, **options)
        for column in was.columns:
            assert same_bits(theirs.res_bus_sc[column], was[column]) == (column != "ith_ka"), column
        assert (theirs.res_bus_sc.ith_ka != was.ith_ka).all()
    # Without a thermal current asked for, and for a line-to-earth fault,
    # for which pandapower writes none, it does nothing.
    from test_calc_sc_unbalanced import grid as with_zero_sequence

    for network, options in ((net, dict(ip=True, **METHODS["B"])), (with_zero_sequence("Dyn"), dict(fault="1ph", ip=True, ith=True, **METHODS["B"]))):
        theirs = pandapowers(network, **options)
        was = theirs.res_bus_sc.copy()
        thermal_current.put_right(theirs, network, **options)
        assert theirs.res_bus_sc.equals(was)
    # It reads nothing of perunit: the module has pandapower and numpy and no more.
    modules = {value.__name__.split(".")[0] for value in vars(thermal_current).values() if isinstance(value, types.ModuleType)}
    assert modules == {"copy", "warnings", "numpy", "pandapower"}
