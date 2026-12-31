"""Network-level entry point: a power flow on a pandapower network."""

from __future__ import annotations

import functools
import inspect
import math
import numbers
import operator
import sys
import warnings
from collections.abc import Iterable
from typing import Any

import numpy as np

from . import _native, _options
from ._native import NetworkError, SolverError


class PowerFlowNotConverged(SolverError):
    """The iteration did not reach the tolerance.

    Attributes
    ----------
    iterations : int or None
        The steps it took, those of all solves together with reactive limits
        or a continuation. Of parts that are solved one by one it is the most
        that one took of those that are not solved.
    mismatch_pu : float or None
        The largest power mismatch it left, per unit of ``net.sn_mva``;
        infinite where it diverged. At a bus below half its nominal voltage
        it is what is missing of the current: without a voltage no power is
        missing.
    buses : tuple of int
        Labels of the buses to look at first: where the mismatch stays
        largest when every step is controlled, and where it is largest at the
        start. For one gross error in the data one of them is mostly a bus of
        the element with the error; the bus with the largest mismatch after
        the last step is mostly not. If it is only a part of the network that
        is not solved, one that shares nothing but buses of external grids
        with the rest, both are in that part, and if there are several in the
        one that is the hardest to solve. Where it has a solution without
        reactive limits, or in another way, the second stands for it. The
        star point of a transformer and the open end of a line are no buses:
        one beside them stands for them, that of an external grid if there is
        no other.
    level : float or None
        With ``init="continuation"``, the share of the scheduled injections
        up to which a solution was found; NaN if none was found without any.
        Of several parts it is that of the part with the smallest share, and
        ``buses`` are in that one.
    """

    def __init__(
        self,
        *args: Any,
        iterations: int | None = None,
        mismatch_pu: float | None = None,
        buses: tuple[int, ...] = (),
        level: float | None = None,
    ) -> None:
        super().__init__(*args)
        self.iterations = iterations
        self.mismatch_pu = mismatch_pu
        self.buses = buses
        self.level = level


def _not_solved(error: SolverError) -> SolverError:
    """``error`` as it is to be raised: if pandapower is loaded, one that is its ``LoadflowNotConverged`` as well.

    By that its loops over controllers and time steps know a step without a
    solution, after which they go on if told to. perunit does not load
    pandapower itself.
    """
    theirs = getattr(sys.modules.get("pandapower.auxiliary"), "LoadflowNotConverged", None)
    if not (isinstance(theirs, type) and issubclass(theirs, Exception)) or isinstance(error, theirs):
        return error
    raised = _of_both_kinds(type(error), theirs)(*error.args)
    raised.__dict__.update(error.__dict__)
    return raised.with_traceback(error.__traceback__)


@functools.lru_cache(maxsize=8)
def _of_both_kinds(ours: type[SolverError], theirs: type[Exception]) -> type[SolverError]:
    def reduce(self: SolverError) -> tuple:  # a class made here cannot be found by its name
        return _as_raised, (ours, self.args), self.__dict__

    return type(ours.__name__, (ours, theirs), {"__doc__": ours.__doc__, "__module__": ours.__module__, "__reduce__": reduce})


def _as_raised(ours: type[SolverError], args: tuple) -> SolverError:
    return _not_solved(ours(*args))


def runpp(
    net: Any,
    *,
    init: str = "dc",
    tolerance_mva: float = 1e-8,
    max_iteration: int | str = "auto",
    negative_i0: str = "capacitive",
    voltage_dependent_loads: str = "per_load",
    enforce_q_lims: bool | str = False,
    algorithm: str = "nr",
    **pandapower_options: Any,
) -> None:
    """Run an AC power flow on a pandapower network.

    Reads the element tables of ``net``, solves, and writes pandapower's
    result tables (``net.res_bus``, ``net.res_line``, ...) back into it, as
    ``pandapower.runpp`` does. ``net.converged`` says whether it worked. If it
    did not, for whatever reason, the result tables are set to NaN, so that
    no result of an earlier run is left standing.

    What is covered: buses, switches, lines, two- and three-winding
    transformers with tap changers of pandapower's kinds (``"Ratio"``,
    ``"Symmetrical"``, ``"Ideal"``, a second tap changer, characteristic
    tables), impedances, loads with shares of constant power, current and
    impedance, static generators, storages, motors, generators with or
    without reactive limits, external grids, DC lines, shunts, wards and
    extended wards. Buses that no line or transformer joins to an external
    grid or a slack generator take no part, as in pandapower: their voltage
    is NaN. Anything else that takes part in pandapower's power flow raises
    :class:`NetworkError` with the name of the table or element: FACTS
    devices, asymmetric elements, a tap changer at a star point, options
    stored in ``net.user_pf_options``. So does a network made by pandapower
    2 and not converted, and a line between buses whose
    nominal voltages differ by more than 10 %, which pandapower takes as it
    is; for less there is a ``UserWarning``. Columns
    that pandapower's power flow does not read (names, geodata, types, cost
    data) are not read here either.

    Parameters
    ----------
    net
        A ``pandapowerNet``. Only its tables are read; no pandapower code runs.
    init
        The equations of a power flow have more than one solution, and the
        start decides which is found. ``"flat"``: start from the network in
        which no power flows: the voltage setpoints with what lies between
        them, and the angle of the external grid, turned by the vector
        groups on the way. ``"dc"``: the same with the angles of a DC power
        flow. ``"continuation"``: raise all injections from nothing to their
        full value, each level starting from the solution of the one before;
        slower, and it arrives where a direct solve does not. If it does not
        arrive, the error says up to what share of the injections a solution
        was found; that is where this path ends, not a proof that no
        solution lies beyond it. What has nothing in common but external
        grids and slack generators is taken through its levels by itself.
        ``"auto"``, pandapower's default, is taken as ``"dc"``.

        A network in operation comes to one solution as its injections rise.
        Others lie beyond a limit at which a machine falls out of step or a
        voltage collapses, and need not look odd: at the end of a cable with
        much resistance a machine can feed in the same real power at two
        angles below 90 degrees, both times at its setpoint and within its
        reactive limits. They are told by the sign of the determinant of the
        Jacobian, which changes at such a limit. A ``UserWarning`` names the
        buses, and the solution before the limit if a continuation finds it.
        ``"continuation"`` itself goes past a limit only where it finds no
        solution before it. These are limits of the static equations: whether
        the controls of machines and converters are stable they do not tell.

        pandapower starts the magnitudes at 1 p.u. (``"dc"``, ``"flat"``) or
        at the mean of the setpoints (``"auto"``), and its flat start leaves
        out the vector groups and the angle of the external grid. Next to a
        generator that holds another voltage over a small impedance either
        can end at a solution at which no network is operated: with the far
        side of a transformer turned by half a turn, and a multiple of its
        rated current. A ``UserWarning`` tells of a solution like that.
    tolerance_mva
        Stop when the largest power mismatch, in per-unit of ``net.sn_mva``,
        is below this; at a bus below half its nominal voltage that is what
        is missing of the current, since without a voltage no power can be.
        pandapower applies the number to the powers everywhere. Next to a
        very small impedance (0.1 milliohm of a coupler at 380 kV, on a base
        of 1 MVA) no voltages in double precision bring the mismatch below
        1e-8: what is left at a bus then counts as nothing if rounding
        explains it and it is below 100 W. pandapower reports such a network
        as not converged.
    max_iteration
        Largest number of steps; ``"auto"`` is 10 for Newton's method and
        30 for the fast-decoupled one, as in pandapower.
    negative_i0
        How a negative ``trafo.i0_percent`` is read. ``"capacitive"`` (the
        default): as a capacitance, which is what older MATPOWER
        conversions meant by it (eleven networks of pandapower's library
        carry such values, ``case118``, ``case300`` and ``GBnetwork`` among
        them). ``"pandapower"``: as
        pandapower does, the sign is not applied and the magnetising branch
        is inductive; use it to compare results with pandapower's. The two
        agree where no transformer has a negative value.

    voltage_dependent_loads
        To what the shares of a load that follow the voltage
        (``const_i_p_percent``, ``const_z_p_percent`` and those of Q) apply.
        ``"per_load"`` (the default): each load follows the voltage by its
        own shares and nothing else does. ``"pandapower"``: as pandapower
        does, per bus. The shares of the loads at a bus are averaged, each
        load counting the same whatever its size, and the average applies to
        everything of constant power at that bus: static generators,
        storages, motors and the constant power of wards follow the voltage
        with the loads, and the powers written for generators and external
        grids are those for the demand at rated voltage. Use it to compare
        results with pandapower's. The two agree where a load is alone at
        its bus and no generator is. Where the comparison does not hold:
        with ``enforce_q_lims``, once a generator at a bus with such loads
        is held at a limit (pandapower then applies the shares to the
        generator's own power); loads at buses joined by a switch; loads at
        buses without voltage, for which pandapower writes NaN.

    algorithm
        ``"nr"``: Newton's method. ``"nr_damped"``: the same with step
        control: a step that does not bring the mismatch down is halved
        until it does, which helps from a poor start or near the limit of
        the network and changes nothing where every step of ``"nr"`` brings
        it down. What has nothing in common but external grids and slack
        generators takes its steps by itself. ``"fdxb"`` and ``"fdbx"``: the
        fast-decoupled method in its two variants, which factorizes two
        constant matrices once and takes more, cheaper steps; ``"fdxb"`` is
        the usual one, ``"fdbx"`` suits networks with much resistance. All
        stop at the same tolerance, and where they end at the same solution
        they give the same result; the fast-decoupled ones hold the mismatch
        divided by the voltage magnitude against it, as pandapower's do.
    enforce_q_lims
        Whether reactive limits (``min_q_mvar``, ``max_q_mvar``) are kept.
        Generators and the ends of DC lines: a bus whose machines would have to
        exceed their limits together gives up its voltage setpoint, and they
        feed in the limit. Static generators: ``q_mvar`` is held within their
        limits, and ``scaling`` goes for the result, as in pandapower; with 1.5
        they feed in half as much again as the limit. External grids and slack
        generators are not limited: something has to balance the network. A
        solve on the way that does not converge is followed by the next as long
        as machines exceed limits, as in pandapower. The reactive power written
        for a machine that is held is the one at the voltages found, within the
        tolerance of its limit. Capability curves
        (``net.q_capability_characteristic``) are not modelled and are refused.

        ``True``: machines held at a limit take their voltage back when the
        others have settled and the limit is no longer what keeps them from
        holding it, as a voltage controller does. In the result every bus
        with limits is at its setpoint within the limits, or at the highest
        reactive power with the voltage not above the setpoint, or at the
        lowest with the voltage not below. Several states can be like that,
        since more reactive power does not always give more voltage: at the
        end of a line with much resistance it does so only up to
        ``X U^2 / R^2``, 92 kvar behind 0.457 + j0.12 ohm at 0.4 kV. Of those
        that are found at which a network is operated (no voltage below half
        the nominal one, no more than 90 degrees across a branch, and not
        beyond a limit as described at ``init``) the one with the smallest
        losses is the result. Where there is none, or none that was found, a
        ``UserWarning`` says what is wrong with the one that is given, with the
        names of the machines that would leave their limits, or the power flow
        is not solved (:class:`PowerFlowNotConverged`). Feeders that have
        nothing in common but external grids and slack generators are each
        solved as if they were alone.

        ``"pandapower"``: as in pandapower a machine stays at the limit it once
        reached. All that exceed a limit are held at once, so with two or more
        machines that regulate different voltages next to each other the result
        can have one that takes in reactive power at a voltage below its
        setpoint; use it to compare results with pandapower's. The two agree
        where no machine has to be let go again.
    pandapower_options
        The other options of ``pandapower.runpp``. One whose value says what
        perunit does anyway is taken (``calculate_voltage_angles=True``,
        ``trafo_model="t"``, ``numba=...``), so this function can be the
        ``run`` of ``pandapower.control.run_control`` and of
        ``pandapower.timeseries.run_timeseries(..., recycle=False)``. Any
        other value would change the result and is a ``ValueError``.

    Raises
    ------
    NetworkError
        The network cannot be turned into a power-flow problem. A subclass of
        ``ValueError``.
    ValueError, TypeError
        An option has a value it cannot take. The network is left as it was.
    PowerFlowNotConverged
        The iteration did not converge. A subclass of :class:`SolverError`.
    SolverError
        The solver had to stop: a singular Jacobian, or non-finite values.
        This one and the one above are pandapower's ``LoadflowNotConverged``
        too if pandapower is loaded.
    """
    out = _solve(
        "runpp",
        net,
        None,
        init=init,
        algorithm=algorithm,
        tolerance_mva=tolerance_mva,
        max_iteration=max_iteration,
        negative_i0=negative_i0,
        voltage_dependent_loads=voltage_dependent_loads,
        enforce_q_lims=enforce_q_lims,
        pandapower_options=pandapower_options,
    )
    _warn(out["caveats"])


def _solve(
    function: str,
    net: Any,
    faults: tuple[Any, ...] | None,
    *,
    init: str,
    algorithm: str,
    tolerance_mva: float,
    max_iteration: int | str,
    negative_i0: str,
    voltage_dependent_loads: str,
    enforce_q_lims: bool | str,
    pandapower_options: dict[str, Any],
) -> dict[str, Any]:
    """The power flow of :func:`runpp`, written into ``net``, and what
    ``faults`` asks for on top of it. Returns what the extension module says,
    of which the caveats and the faults are left to ``function``."""
    _options.take(function, _options.NETWORK, pandapower_options)
    if negative_i0 not in ("pandapower", "capacitive"):
        raise ValueError(f'negative_i0 has to be "pandapower" or "capacitive", not {negative_i0!r}')
    if voltage_dependent_loads not in ("pandapower", "per_load"):
        raise ValueError(f'voltage_dependent_loads has to be "pandapower" or "per_load", not {voltage_dependent_loads!r}')
    init, algorithm, tolerance_mva, max_iteration, reactive_limits = _solver_options(
        init, algorithm, tolerance_mva, max_iteration, enforce_q_lims
    )

    try:
        _refuse_what_is_not_modelled(net, bool(enforce_q_lims))
        out = _native.run_network(
            _tables(net),
            _base(net, "f_hz"),
            _base(net, "sn_mva"),
            init,
            tolerance_mva,
            max_iteration,
            negative_i0 == "capacitive",
            voltage_dependent_loads == "pandapower",
            reactive_limits,
            algorithm,
            faults,
        )
        if not out["converged"]:
            # what is worth a word about the data may be why
            _warn(out["caveats"], above=1)
            if out["failure"] is not None:
                raise SolverError(out["failure"])
            raise _not_converged(out, init, algorithm, max_iteration, reactive_limits)
        _write(net, out["tables"])
        _blank_results_of_other_tables(net)
        net["converged"] = True
    except SolverError as error:
        _forget_results(net)
        raise _not_solved(error) from None
    except BaseException:  # an interrupt too leaves nothing of an earlier run
        _forget_results(net)
        raise
    return out


def _solver_options(
    init: Any, algorithm: Any, tolerance_mva: Any, max_iteration: Any, enforce_q_lims: Any
) -> tuple[str, str, float, int, str]:
    """The options of a power flow as the extension module takes them, or an
    error that names the one it cannot take: ``init``, ``algorithm``, the
    tolerance, the number of steps and what is to be done with reactive
    limits."""
    if init == "auto":
        init = "dc"
    if init not in ("dc", "flat", "continuation"):
        raise ValueError(f'init has to be "dc", "flat", "continuation" or "auto", not {init!r}')
    if isinstance(tolerance_mva, bool) or not isinstance(tolerance_mva, numbers.Real):
        raise TypeError(f"tolerance_mva has to be a number, not {tolerance_mva!r}")
    if not (math.isfinite(tolerance_mva) and tolerance_mva > 0):
        raise ValueError(f"tolerance_mva has to be a positive number, not {tolerance_mva!r}")
    if algorithm not in ("nr", "nr_damped", "fdxb", "fdbx"):
        raise ValueError(f'algorithm has to be "nr", "nr_damped", "fdxb" or "fdbx", not {algorithm!r}')
    reactive_limits = _reactive_limits(enforce_q_lims)
    if algorithm != "nr" and enforce_q_lims:
        raise ValueError('reactive limits are enforced with algorithm="nr" only')
    if init == "continuation" and (enforce_q_lims or algorithm.startswith("fd")):
        raise ValueError('init="continuation" goes with Newton\'s method and without reactive limits')
    if isinstance(max_iteration, str) and max_iteration == "auto":
        max_iteration = 30 if algorithm.startswith("fd") else 10
    try:
        if isinstance(max_iteration, (bool, np.bool_)):
            raise TypeError
        max_iteration = operator.index(max_iteration)
    except TypeError:
        raise TypeError(f'max_iteration has to be an integer or "auto", not {max_iteration!r}') from None
    if not 1 <= max_iteration <= 1_000_000:
        raise ValueError(f"max_iteration has to be between 1 and 1000000, not {max_iteration}")
    return init, algorithm, float(tolerance_mva), max_iteration, reactive_limits


def _not_converged(
    out: dict[str, Any], init: str, algorithm: str, max_iteration: int, reactive_limits: str
) -> PowerFlowNotConverged:
    """What a run that did not converge tells: how far it came, and where to look."""
    limited = out["has_limits"]
    without_limits = (
        "the limits of the generators that hold a voltage left out, but not those of static generators,"
        if out["limits_static"]
        else "the limits of the generators left out"
    )
    steps = "fast-decoupled iterations" if algorithm.startswith("fd") else "Newton steps"
    iterations, mismatch, level = out["iterations"], out["mismatch_pu"], out["level"]
    left = f"largest mismatch {mismatch:.3g} p.u."
    if init == "continuation":
        text = (
            "the power flow was not solved: a continuation in the load level has nothing to begin with, neither the "
            "network without any injections nor with a sixteenth or a quarter of them"
            if math.isnan(level)
            else "the power flow has no solution that a continuation in the load level reaches: it is solved up to "
            f"{100 * level:.1f} % of the scheduled injections and not beyond"
        )
    elif math.isinf(mismatch):
        text = f"the power flow diverged: after {iterations} {steps} the mismatch is not a finite number"
    elif algorithm == "nr_damped" and iterations < max_iteration:
        text = f"the power flow did not converge: after {iterations} Newton steps no fraction of the next one brings the mismatch down; {left}"
    else:
        text = f"the power flow did not converge within {max_iteration} {steps}; {left}"
    stuck, start = out["stuck_at"], out["at_start"]
    # another way than a continuation does not begin with one
    begin = {"flat": 'init="flat", ', "continuation": 'init="dc", '}.get(init, "")
    buses: tuple[int, ...] = ()
    with_limits = f" and {without_limits}" if limited else ""
    ends_elsewhere = (
        "ends at a solution at which no network is operated: a voltage below half the nominal one, or more than 90 "
        "degrees between the ends of a branch"
    )
    if out["solved_in"] is not None:
        # in another way than the one asked for, which is what matters then
        text += "; "
        if out["is_a_part"]:
            name, bus, _ = start
            buses = (bus,)
            text += f"the part of the network with {name} is not solved: "
        steps = max(out["solved_in"], 10)
        if out["at_another_state"]:
            text += f"with step control{with_limits} it {ends_elsewhere}"
        elif limited:
            more_steps = "more steps and " if out["solved_in"] > max_iteration else ""
            text += f"with {more_steps}{without_limits} it has a solution"
        elif out["is_no_way_for_all"]:
            text += "with step control it has a solution"
        elif reactive_limits == "return":
            # which controls its steps when it has to
            text += f"with more steps it is solved: {begin}max_iteration={steps}"
        elif reactive_limits == "stay":
            # which does not go with step control, but the other way with limits does
            text += f"with step control it is solved: {begin}enforce_q_lims=True, max_iteration={steps}"
        else:
            text += f'with step control it is solved: {begin}algorithm="nr_damped", max_iteration={steps}'
    elif stuck is not None and not out["rounding_is_all"]:
        name, bus, most = stuck
        buses = (bus,)
        if out["out_of_reach"]:
            text += (
                f"; the voltage at {name} goes to nothing: loads of a constant current take more there than the network "
                "can bring"
            )
        elif not math.isfinite(most):
            text += f"; look at {name} first, where the mismatch overflows at the start already"
        else:
            text += f"; look at {name} first, where the mismatch stays largest ({most:.3g} p.u.) with every step controlled"
            if start is not None and start[0] != name:
                buses += (start[1],) if start[1] != bus else ()
                text += f", and at {start[0]}, where it is largest at the start"
            if limited and reactive_limits == "stay" and not out["by_continuation"]:
                text += (
                    "; enforce_q_lims=True may find a solution all the same, since it does not need one with every "
                    "voltage held to begin with"
                )
        if out["by_continuation"]:
            text += f"; with the injections raised step by step{with_limits} it "
            if out["at_another_state"]:
                text += ends_elsewhere
            elif limited or out["is_no_way_for_all"]:
                text += "has a solution"
            elif reactive_limits == "off":
                text += 'is solved: init="continuation", algorithm="nr", max_iteration=10'
            else:
                text += f"is solved: {begin}enforce_q_lims=True, max_iteration=10"
    if out["as_good_as_zero"] is not None:
        why, bus = out["as_good_as_zero"]
        text += f"; {'besides, ' if buses else ''}{why}, or raise tolerance_mva above that"
        buses += (bus,) if bus not in buses else ()
    return PowerFlowNotConverged(
        text,
        iterations=iterations,
        mismatch_pu=mismatch,
        buses=buses,
        level=level if init == "continuation" else None,
    )


def _reactive_limits(enforce_q_lims: Any) -> str:
    """What the solver calls a value of ``enforce_q_lims``."""
    if isinstance(enforce_q_lims, (bool, np.bool_)):
        return "return" if enforce_q_lims else "off"
    if enforce_q_lims == "pandapower" and isinstance(enforce_q_lims, str):
        return "stay"
    raise TypeError(f'enforce_q_lims has to be True, False or "pandapower", not {enforce_q_lims!r}')


def _warn(caveats: Iterable[str], above: int = 0) -> None:
    """What a result does not say by itself, to whoever called the function
    that calls this, or the one ``above`` it."""
    for caveat in caveats:
        warnings.warn(caveat, UserWarning, stacklevel=3 + above)


def rundcpp(net: Any, *, negative_i0: str = "capacitive", **pandapower_options: Any) -> None:
    """Run a DC power flow on a pandapower network.

    The linear approximation of the power flow: voltage angles from active
    power and branch reactances, in one solve. Writes pandapower's result
    tables the way ``pandapower.rundcpp`` does: voltage magnitudes are the
    setpoints where there are any and 1 p.u. elsewhere, reactive power is NaN
    for what sits at a bus (motors have theirs) and zero for branches,
    branches have no losses, and loads, shunts and wards count with what they
    take at rated voltage.

    What is covered and what is refused is as for :func:`runpp`, and so is
    ``negative_i0``: the magnetising branch enters the reactance of a
    transformer, so the reading of a negative ``i0_percent`` changes the
    angles slightly (4e-3 degrees in case118, 0.1 in case300). An impedance
    element has one reactance here, ``xft_pu``, for both directions, as in
    pandapower: where ``xtf_pu`` is another there is a ``UserWarning``.
    pandapower's other options are taken as :func:`runpp` takes them.

    Being linear it has a result for any power and any setpoint. There is a
    ``UserWarning`` where a branch would have to carry more than its reactance
    lets through at nominal voltage (``U**2 / X``), and where a setpoint is
    below half the nominal voltage or above one and a half times of it.

    Raises
    ------
    ValueError
        An option has a value that is not offered.
    NetworkError
        The network cannot be turned into a power-flow problem, or it has a
        reactance as good as zero, beside which the flows would be the
        rounding of double precision: for example below 1e-12 ohm at 110 kV.
        A closed switch without ``z_ohm`` joins two buses.
    SolverError
        A part of the network has no path of finite reactance to a
        reference bus. pandapower's ``LoadflowNotConverged`` too if
        pandapower is loaded.
    """
    _options.take("rundcpp", _options.NETWORK, pandapower_options)
    if negative_i0 not in ("pandapower", "capacitive"):
        raise ValueError(f'negative_i0 has to be "pandapower" or "capacitive", not {negative_i0!r}')
    try:
        _refuse_what_is_not_modelled(net)
        tables, caveats = _native.run_dc(
            _tables(net), _base(net, "f_hz"), _base(net, "sn_mva"), negative_i0 == "capacitive"
        )
        _write(net, tables)
        _blank_results_of_other_tables(net)
        net["converged"] = True
    except SolverError as error:
        _forget_results(net)
        raise _not_solved(error) from None
    except BaseException:
        _forget_results(net)
        raise
    _warn(caveats)


def _has(net: Any, name: str) -> bool:
    try:
        return name in net
    except TypeError:
        return False


def _base(net: Any, name: str) -> float:
    """``net.sn_mva`` or ``net.f_hz`` as a number."""
    if not _has(net, name):
        raise NetworkError(f"the network has no {name}")
    value = net[name]
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise NetworkError(f"the network's {name} is {value!r}, not a number")
    return float(value)


def _refuse_elements(net: Any, names: Iterable[str]) -> None:
    """Raise if one of these tables has a row in service."""
    import pandas as pd

    if not _has(net, "bus"):
        raise NetworkError("this is not a pandapower network: it has no bus table")
    unsupported = []
    for name in names:
        table = net[name] if name in net else None
        if isinstance(table, pd.DataFrame) and len(table):
            rows = int(table["in_service"].fillna(True).astype(bool).sum()) if "in_service" in table.columns else len(table)
            if rows:
                unsupported.append(f"{name} ({rows} {'row' if rows == 1 else 'rows'})")
    if unsupported:
        raise NetworkError("the network has elements that perunit does not model yet: " + ", ".join(unsupported))


_CONVERT = "convert the network with a current pandapower (pandapower.convert_format)"


def _refuse_another_format(net: Any) -> None:
    """Raise if another major version of pandapower gave the tables their form.

    pandapower converts a file when it loads it. A network made with an older
    pandapower and never saved, or loaded without converting, still has the
    names and rules of that version, and what perunit does not find under the
    names of today would count as absent.
    """
    version = next((net[name] for name in ("format_version", "version") if _has(net, name)), None)
    if version is not None and str(version).partition(".")[0] != str(_native.FORMAT_MAJOR):
        raise NetworkError(
            f"the network is in version {version} of pandapower's format and perunit reads version "
            f"{_native.FORMAT_MAJOR}; {_CONVERT}"
        )


def _refuse_what_is_not_modelled(net: Any, enforce_q_lims: bool = False) -> None:
    """Raise if the network has what would change a power flow and is not modelled."""
    import pandas as pd

    _refuse_elements(net, _native.NOT_MODELLED)
    _refuse_another_format(net)
    # Names that format version 3.0 still has
    for name, column, now in _native.RENAMED_COLUMNS:
        table = net[name] if name in net else None
        if isinstance(table, pd.DataFrame) and column in table.columns:
            values = table[column].dropna()
            if not (values == _DEFAULTS[name][now]).all():
                raise NetworkError(
                    f"net.{name} has data in the column {column}, a name from an earlier version of the format; {_CONVERT}"
                )
    for name in _native.CAPABILITY_CURVES if enforce_q_lims else ():
        curves = net[name] if name in net else None
        if isinstance(curves, pd.DataFrame) and len(curves):
            raise NetworkError(
                f"net.{name} holds capability curves, from which pandapower takes reactive "
                "limits when they are enforced; perunit does not model them yet"
            )
    # Columns of older versions of the format that pandapower still acts on
    # and that have no place in perunit's tables.
    for name in ("trafo", "trafo3w"):
        table = net[name] if name in net else None
        if not isinstance(table, pd.DataFrame):
            continue

        def switched_on(column: str) -> bool:
            return column in table.columns and bool(table[column].fillna(False).astype(bool).any())

        if "tap_dependency_table" not in table.columns and switched_on("tap_dependent_impedance"):
            raise NetworkError(
                f"net.{name} uses tap_dependent_impedance with spline characteristics, the form before "
                "trafo_characteristic_table; pandapower still applies it and perunit does not read it"
            )
        # A tap changer without a type does nothing today; with the flag of
        # old, off or on, it did.
        for tap in ("tap", "tap2"):
            if len(table) and f"{tap}_phase_shifter" in table.columns and f"{tap}_changer_type" not in table.columns:
                raise NetworkError(
                    f"net.{name} has {tap}_phase_shifter and no {tap}_changer_type: the format of an older "
                    f"pandapower, which perunit does not read; {_CONVERT}"
                )
    stored = net["user_pf_options"] if "user_pf_options" in net else None
    if stored:
        raise NetworkError(
            "net.user_pf_options stores power-flow options ("
            + ", ".join(sorted(map(str, stored)))
            + "), which pandapower.runpp would apply and perunit does not read; "
            "empty it and pass what perunit.runpp takes as arguments"
        )


def _forget_results(net: Any) -> None:
    """After a failure: no result of an earlier run is left standing."""
    import pandas as pd

    try:
        if not _has(net, "bus"):
            return  # not a network: nothing of ours to leave in it
        net["converged"] = False
        for name, element, columns in _native.result_schema():
            frame = net[element] if element in net else None
            if isinstance(frame, pd.DataFrame):
                net[name] = pd.DataFrame(np.nan, index=frame.index.copy(), columns=columns)
        _blank_results_of_other_tables(net)
    except Exception:  # the failure that brought us here is the one to report
        pass


def _blank_results_of_other_tables(net: Any) -> None:
    """Result tables of elements perunit does not model: pandapower left them
    there, and every row of such an element is out of service or we would not
    be here. They are set to NaN rather than left to look like results."""
    import pandas as pd

    for element in _native.NOT_MODELLED:
        name = f"res_{element}"
        result = net[name] if name in net else None
        frame = net[element] if element in net else None
        if isinstance(result, pd.DataFrame) and isinstance(frame, pd.DataFrame) and (len(result) or len(frame)):
            net[name] = pd.DataFrame(np.nan, index=frame.index.copy(), columns=result.columns)


OWN_TABLES = ("earthing", "converter")
"""Tables pandapower does not have (ADR-0010, ADR-0011)."""

_SCHEMA = _native.schema()
_DEFAULTS = _native.defaults()


def schema() -> dict[str, Any]:
    """The tables and columns perunit reads, pandapower's and its own.

    Returns
    -------
    dict of str to pandas.DataFrame
        For every table one row per column: ``kind`` (``"float"``,
        ``"int"``, ``"bool"``, ``"text"``), ``required``, and ``default``,
        what the column holds where the table does not have it (none for a
        required one). Tables of perunit's own, which pandapower neither
        reads nor checks: ``earthing`` and ``converter``. A column of theirs
        that is not in this list is refused; one of pandapower's tables is
        ignored.
    """
    import pandas as pd

    tables = {}
    for name, columns in _SCHEMA.items():
        index = pd.Index([column for column, _, _ in columns], name="column")
        table = pd.DataFrame(index=index)
        table["kind"] = [kind for _, kind, _ in columns]
        table["required"] = [required for _, _, required in columns]
        table["default"] = pd.Series([_DEFAULTS[name].get(column) for column in index], index=index, dtype=object)
        tables[name] = table
    return tables


def _labels(name: str, index: Any) -> np.ndarray:
    """The row labels of a table as 64-bit integers.

    Labels are integers. Where they are held as something else (floats after
    two tables were put together, objects after one was transposed, nothing
    at all in an empty table) they are taken as what they are, as values in a
    column of integers would be."""
    import pandas as pd

    if isinstance(index, pd.MultiIndex):
        raise NetworkError(f"the row labels of table {name} are not integers but have several levels")
    if not len(index):
        return np.empty(0, dtype=np.int64)
    if index.dtype == np.int64:
        return np.ascontiguousarray(index.to_numpy())
    for label in index:
        if isinstance(label, numbers.Integral) and not isinstance(label, bool):
            if abs(int(label)) >= 2**63:
                raise NetworkError(f"table {name} has a row label too large for a 64-bit integer")
        # beyond 2**53 a float stands for more than one integer
        elif not (isinstance(label, (float, np.floating)) and float(label).is_integer() and abs(label) <= 2**53):
            shown = label.item() if isinstance(label, np.generic) else label
            raise NetworkError(f"the row labels of table {name} are not integers: {shown!r} is among them")
    return np.array([int(label) for label in index], dtype=np.int64)


_FLOWS_OF_A_FAULT = ("line", "trafo", "trafo3w", "earthing", "ext_grid", "gen", "sgen", "storage", "motor", "converter")

_SOURCES_OF_A_FAULT = ("ext_grid", "gen", "motor", "sgen")

_ELEMENT_OF = (
    {result: element for result, element, _ in _native.result_schema()}
    | {f"res_{element}_sc": element for element in ("line", "trafo", "trafo3w", *_SOURCES_OF_A_FAULT)}
    | {f"res_{element}_fault": element for element in _FLOWS_OF_A_FAULT}
)


def _write(net: Any, tables: dict[str, dict[str, Any]]) -> None:
    """Puts result tables into ``net``. Their rows have the labels of the
    element tables, in the type and under the name they have there."""
    import pandas as pd

    for name, table in tables.items():
        index = pd.Index(table["index"])
        element = net[_ELEMENT_OF[name]] if _ELEMENT_OF.get(name) in net else None
        if element is not None and len(element) and np.array_equal(_labels(name, element.index), table["index"]):
            index = element.index.copy()
        net[name] = pd.DataFrame(table["columns"], index=index)


_NO_NUMBERS = (str, bytes, bool, np.bool_, complex, np.complexfloating)


def _text(value: Any) -> str | None:
    """A cell of a column of text: none if it is empty, or a word that stands for that."""
    if value is None:
        return None
    if not isinstance(value, str):
        import pandas as pd

        if pd.api.types.is_scalar(value) and pd.isna(value):
            return None
        value = str(value)
    if not value.isascii():
        # what was read in the wrong encoding holds halves of characters
        value = value.encode("utf-8", "replace").decode("utf-8")
    return None if value in _native.MISSING_TEXT else value


def _tables(net: Any) -> dict[str, dict[str, Any]]:
    """The tables and columns perunit reads, as arrays of the types it expects.

    Values are converted only where nothing is lost: text in a numeric
    column, a fraction where a row label or a count belongs, text where a
    flag belongs are errors that name the column."""
    import pandas as pd

    tables: dict[str, dict[str, Any]] = {}
    for name, columns in _SCHEMA.items():
        if name not in net:
            continue
        frame = net[name]
        if not isinstance(frame, pd.DataFrame):
            raise NetworkError(f"net.{name} is not a table (a pandas DataFrame)")
        if not frame.columns.is_unique:
            raise NetworkError(f"table {name} has the column {frame.columns[frame.columns.duplicated()][0]!r} more than once")
        labels = _labels(name, frame.index)
        if name in OWN_TABLES:
            # no other program reads it: nobody else would notice the name
            known = [column for column, _, _ in columns]
            unknown = [column for column in frame.columns if column not in known]
            if unknown:
                raise NetworkError(f"net.{name} has a column {unknown[0]!r}, which is none of its own: {', '.join(known)}")
        entry: dict[str, Any] = {"index": labels}

        def shown(value: Any) -> str:
            return repr(value.item() if isinstance(value, np.generic) else value)

        def bad(column: str, mask: Any, problem: str) -> NetworkError:
            label = frame.index[np.asarray(mask, dtype=bool)][0]
            return NetworkError(f"{name}[{label}].{column} {problem}")

        for column, kind, required in columns:
            # what a name holds is no part of a calculation
            if column not in frame.columns or column == "name":
                continue
            values = frame[column]
            # The usual case first: a column that already has the right type.
            dtype = values.dtype
            if isinstance(dtype, np.dtype):
                whole = dtype.kind == "i" or (dtype.kind == "u" and dtype.itemsize < 8)
                if (kind == "bool" and dtype.kind == "b") or (kind == "int" and whole):
                    entry[column] = np.ascontiguousarray(values.to_numpy(), dtype=np.bool_ if kind == "bool" else np.int64)
                    continue
                if kind == "float" and dtype.kind in "fiu":
                    entry[column] = np.ascontiguousarray(values.to_numpy(), dtype=np.float64)
                    continue
            if kind == "text":
                entry[column] = [_text(value) for value in values]
                continue
            if kind == "bool":
                missing = values.isna().to_numpy()
                if missing.any():
                    # A flag that is on unless it says otherwise decides
                    # whether an element counts, and has to be given; one
                    # that switches something on is off.
                    if _DEFAULTS[name].get(column) is not False:
                        raise bad(column, missing, "has no value")
                    values = values.astype(object).where(~missing, False)
                if values.dtype == object:
                    flags = values.map(lambda value: isinstance(value, (bool, np.bool_)))
                    if not flags.all():
                        raise bad(column, ~flags.to_numpy(), f"is {shown(values[~flags].iloc[0])}; the column holds True or False")
                elif not (pd.api.types.is_bool_dtype(values.dtype) or pd.api.types.is_numeric_dtype(values.dtype)):
                    raise NetworkError(f"column {name}.{column} holds {values.dtype}, not True or False")
                elif not values.isin([0, 1]).all():
                    neither = ~values.isin([0, 1])
                    raise bad(column, neither, f"is {shown(values[neither].iloc[0])}; the column holds True or False")
                entry[column] = np.ascontiguousarray(values.to_numpy(dtype=np.bool_))
                continue
            # Only numbers are numbers: text that reads as one, flags, dates,
            # categories and complex numbers are not converted.
            if values.dtype == object:
                other = values.map(lambda value: isinstance(value, _NO_NUMBERS))
                if other.any():
                    raise bad(column, other.to_numpy(), f"is {shown(values[other].iloc[0])}, not a number")
            elif not pd.api.types.is_numeric_dtype(values.dtype) or pd.api.types.is_complex_dtype(values.dtype):
                raise NetworkError(f"column {name}.{column} holds {values.dtype}, not numbers")
            numbers_ = pd.to_numeric(values, errors="coerce")
            lost = (numbers_.isna() & ~values.isna()).to_numpy()
            if lost.any() or pd.api.types.is_bool_dtype(values.dtype):
                mask = lost if lost.any() else np.ones(len(values), dtype=bool)
                raise bad(column, mask, f"is {shown(values[mask].iloc[0])}, not a number")
            array = numbers_.to_numpy(dtype=np.float64, na_value=np.nan)
            if kind == "float":
                entry[column] = np.ascontiguousarray(array)
                continue
            missing = np.isnan(array)
            if missing.any():
                raise bad(column, missing, "has no value")
            # beyond 2**53 a float stands for more than one integer
            whole = [isinstance(value, numbers.Integral) for value in values]
            fraction = (array != np.floor(array)) | (np.abs(array) > np.where(whole, np.inf, 2.0**53))
            if fraction.any():
                raise bad(column, fraction, f"is {shown(values[fraction].iloc[0])}, not an integer")
            exact = [int(value) for value in values]
            beyond = [not -(2**63) <= value < 2**63 for value in exact]
            if any(beyond):
                raise bad(column, beyond, f"is {shown(values[beyond].iloc[0])}, too large for a 64-bit integer")
            entry[column] = np.array(exact, dtype=np.int64)
        tables[name] = entry
    return tables


def _faulted(function: str, net: Any, bus: Any, branch_results: bool) -> list[int]:
    """The labels of the buses that ``function`` is to fault."""
    if not _has(net, "bus"):
        raise NetworkError("this is not a pandapower network: it has no bus table")
    if bus is None:
        buses = _labels("bus", net["bus"].index).tolist()
    else:
        labels = np.atleast_1d(bus).tolist()
        if not all(isinstance(label, numbers.Integral) and not isinstance(label, bool) for label in labels):
            raise TypeError(f"bus has to be a row label of net.bus or several, not {bus!r}")
        buses = [operator.index(label) for label in labels]
        unknown = [label for label in buses if label not in net["bus"].index]
        if unknown:
            raise ValueError(f"bus {unknown[0]} is not in net.bus")
    if branch_results and len(buses) != 1:
        raise NotImplementedError(
            "branch results are written for a fault at one bus: name it with bus=...; "
            f"for several faults, run {function} for each"
        )
    return buses


def _what_fault(fault: Any, case: Any, lv_tol_percent: Any, ohms: dict[str, Any], flags: dict[str, Any]) -> None:
    """Raise for what a fault cannot be."""
    if fault not in ("3ph", "1ph", "2ph", "2ph-g"):
        raise ValueError(f'fault has to be "3ph", "1ph", "2ph" or "2ph-g", not {fault!r}')
    if case not in ("max", "min"):
        raise ValueError(f'case has to be "max" or "min", not {case!r}')
    if lv_tol_percent not in (6, 10) or isinstance(lv_tol_percent, bool):
        raise ValueError(f"lv_tol_percent has to be 6 or 10, as IEC 60909 has it, not {lv_tol_percent!r}")
    for name, flag in flags.items():
        if not isinstance(flag, (bool, np.bool_)):
            raise TypeError(f"{name} has to be True or False, not {flag!r}")
    for name, value in ohms.items():
        if isinstance(value, bool) or not isinstance(value, numbers.Real) or not math.isfinite(value):
            raise TypeError(f"{name} has to be a number, not {value!r}")
        if value < 0:
            raise ValueError(f"{name} has to be zero or positive, not {value!r}")


_SC_TABLES = (
    "res_bus_sc",
    "res_line_sc",
    "res_trafo_sc",
    "res_trafo3w_sc",
    *(f"res_{element}_sc" for element in _SOURCES_OF_A_FAULT),
    "res_earthing_sc",
    "res_bus_v_sc",
)
# written by pandapower's calc_sc and not by perunit's
_SC_TABLES_OF_PANDAPOWER = ("res_switch_sc",)


def calc_sc(
    net: Any,
    bus: Any = None,
    *,
    fault: str = "3ph",
    case: str = "max",
    lv_tol_percent: int = 10,
    topology: str = "auto",
    ip: bool = False,
    ith: bool = False,
    tk_s: float = 1.0,
    ib: bool = False,
    tmin_s: float | None = None,
    kappa_method: str = "C",
    r_fault_ohm: float = 0.0,
    x_fault_ohm: float = 0.0,
    branch_results: bool = False,
    kt_at_min: bool = False,
    **pandapower_options: Any,
) -> None:
    """Short-circuit currents by IEC 60909-0:2016.

    The method of the equivalent voltage source at the fault location: a
    fault at every bus (or at ``bus``, one label or several), each on its
    own. Writes ``net.res_bus_sc`` as ``pandapower.shortcircuit.calc_sc``
    does: ``ikss_ka``, ``skss_mw``, ``ip_ka`` and ``ith_ka`` if asked for,
    ``rk_ohm``, ``xk_ohm``; and, which pandapower does not have, ``ib_ka``
    and ``idc_ka`` if asked for, the breaking current and its d.c.
    component.

    What feeds a fault: external grids (``s_sc_max_mva``, ``rx_max`` or
    their ``_min``), generators (``vn_kv``, ``sn_mva``, ``xdss_pu``,
    ``rdss_ohm``, ``cos_phi``), motors, and static generators by their
    ``generator_type``: asynchronous ones through an impedance, full-size
    converters (the default) as sources of the current ``k`` times their
    rated current. Rated data count: the powers of a power flow and their
    ``scaling`` are not read, and a row is one machine whatever its
    ``scaling``. Motors, asynchronous generators and converters count for
    the highest currents only, and so do the correction factors ``K_G`` of
    generators and ``K_T`` of transformers (see ``kt_at_min``). A generator
    that names its transformer in ``power_station_trafo`` forms a power
    station unit with it, and the two have the factor ``K_S`` or ``K_SO``,
    by ``oltc`` and ``pt_percent`` of the transformer and ``pg_percent`` of
    the generator; for a fault at the voltage of the generator that is
    ``K_G,S`` or ``K_G,SO``, and the source has the rated voltage of the
    generator, for the lowest currents too. Loads,
    shunts, line capacitances and wards are left out, as the standard
    prescribes for the positive-sequence system, and what impedances have
    to earth with them; one that stands for a transformer (the pi section
    of one off its nominal ratio, or that turns the phases) stays one, its
    angle being taken like a vector group.

    A ``UserWarning`` says what the result does not show, as far as it
    concerns the buses asked for. For the highest currents: storages,
    extended wards and static generators that are neither a source of
    current nor asynchronous can feed a fault and are left out (enter a
    storage as a static generator with ``sn_mva``, ``k`` and
    ``current_source=True`` to have it counted); a generator that one
    transformer joins to the network and that does not name it is corrected
    with ``K_G``, and the transformer with ``K_T`` (said where no other source
    is at that voltage, and no more consumption than a tenth of the rating of
    the generators); one that names it, in service or not, has an external
    grid or another transformer to a higher voltage at its busbar; and a
    transformer taken for that of a unit has a generator beside it that does
    not name it.
    For either case: a part of the network that only converters or motors
    supply has no source the method can calculate with, and its results are
    NaN, which is not zero; ``topology="radial"`` gives a peak factor below
    that of method C; a negative resistance or reactance makes a part of the
    d.c. component of a fault grow, whose ``idc_ka`` is NaN then, as are
    ``ip_ka`` and ``ith_ka`` of the sources that it reaches, and of the fault
    itself where the ``R/X`` they go by is negative; the d.c. component is
    so large when a breaker opens that the current has no zero, that of the
    fault or that of a source by itself; a line joins
    two nominal voltages; the buses of a transformer look exchanged; the
    vector groups of transformers in a loop do not add up; an impedance
    element can be a line or a transformer; transformers in parallel
    (``parallel`` above 1) share one neutral impedance; and converters are
    counted with their full current in an unbalanced fault that leaves the
    positive-sequence voltage where it was, as a fault to earth does if the
    neutral is earthed through a resistor or a coil, or not at all.

    The breaking current ``ib_ka`` is what is left of the symmetrical
    current ``tmin_s`` seconds after the fault began (clause 9). The current
    of a generator near the fault decays, by the factor ``mu``, which goes
    by its initial current in terms of the rated one, and that of an
    asynchronous machine by ``mu q``, where ``q`` goes by its rated active
    power per pair of poles. A machine that feeds in twice its rated current
    or less keeps it, and so do network feeders, converters and doubly-fed
    generators. How that adds up at the fault goes by ``topology``; where it
    comes to more than ``ikss_ka``, that is written. The d.c. component
    ``idc_ka`` is the instantaneous value at the same moment, for a fault
    that begins at the worst one (clause 10); converters have none.
    It is solved for in the network of resistances and inductances, in which
    every loop has a time constant of its own, and not estimated from one
    ``R/X`` as in the standard (which ``topology="meshed"`` does). A negative
    reactance is a negative inductance there and not a series capacitor,
    behind which a current swings instead.
    ``idc_ka / (sqrt(2) * ib_ka)`` is the share of it that the rating of a
    circuit breaker is about. For an unbalanced fault the standard neglects
    the decay: ``ib_ka`` is ``ikss_ka``, and the d.c. component decays as
    that of the three-phase fault. The factors hold for machines with
    rotating exciters, and with static ones for a delay below 0.25 s; where
    the excitation is another or not known, take ``ikss_ka``. The text of
    the standard was not at hand: ``docs/reports/M2S.md`` ("Breaking
    current") says where the factors come from.

    Unbalanced faults (``fault`` other than ``"3ph"``) are calculated from
    the three sequence networks. The zero-sequence network is made of
    ``r0_ohm_per_km``, ``x0_ohm_per_km``, ``c0_nf_per_km`` of the lines (the
    capacitance counts: in a network with an isolated neutral a
    line-to-earth fault has the capacitive earth-fault current),
    ``vector_group``, ``vk0_percent``, ``vkr0_percent``, ``mag0_percent``,
    ``mag0_rx``, ``si0_hv_partial``, ``rn_ohm``, ``xn_ohm`` of the
    transformers, ``vector_group``, ``vk0_hv_percent``, ``vkr0_hv_percent``
    and those of the two other pairs (``_mv_``, ``_lv_``) of three-winding
    transformers (of a pair with an isolated star none), ``rft0_pu``, ``xft0_pu``, .. of impedances,
    ``x0x_max``, ``r0x0_max`` (or ``_min``) of the external
    grids, where an infinite ``x0x`` is an isolated neutral (JSON files of
    pandapower do not keep it: set it again after loading one), and the
    table ``net.earthing``, which pandapower does not have: earthing
    transformers at buses and what lies between earth and the neutral of a
    generator or of a winding of a three-winding transformer
    (:func:`perunit.create_earthing`). Data are asked for only
    where the zero-sequence current of a fault can flow, and none of them
    for ``"2ph"``; what is missing is named. A generator without a row in
    ``net.earthing`` has an isolated neutral. An earthed star of a
    transformer stays when the bus at its other winding is out of service. ``shift_degree`` of every
    transformer is read as well: it decides which lines carry the current
    behind the transformer, and in the part of the network with the fault it
    is refused where it contradicts
    ``vector_group`` (the clock number if the group has one; a star against
    a delta or a zigzag turns by an odd multiple of 30 degrees, any other
    pair by an even one) or where the shifts around a loop do not add up. Transformers are at their rated ratio, as the
    standard has it; ``tap_pos`` is not read.

    What the model assumes, where a result depends on it: converters feed
    positive-sequence current only, their part added by magnitude as for a
    three-phase fault; the negative-sequence impedance of every machine is
    its positive-sequence one; the neutral impedance ``rn_ohm``, ``xn_ohm`` of a transformer in
    YNyn is at its high-voltage neutral (pandapower splits it between the
    sides), and with ``parallel`` above 1 it is one impedance for all
    units, as in pandapower; an earthed neutral of a three-winding
    transformer is earthed directly unless ``net.earthing`` has a row for
    it, and what the core of one without a delta winding lets through is
    left out (no column describes it); the zero sequences of parallel lines
    are not coupled. The current of a line-to-earth fault where ``zero_path`` is 1
    is the capacitive current with the voltage factor ``c`` of the method
    in it, and without any capacitance that the data do not have: of
    busbars, of machines, of a cable given as an impedance without
    ``bf0_pu`` and ``bt0_pu``.

    ``res_bus_sc`` then holds, with pandapower's names, ``ikss_ka`` (the
    current of the faulted line, of two faulted lines the larger),
    ``rk_ohm``, ``xk_ohm`` and ``rk0_ohm``, ``xk0_ohm`` (for ``"2ph"``:
    ``skss_mw``), ``ip_ka`` and ``ith_ka`` if asked for; and of perunit's
    own ``ib_ka`` and ``idc_ka`` if asked for, ``ikss_a_ka``,
    ``ikss_b_ka``, ``ikss_c_ka``, the currents of the
    three lines into the fault, ``ikss_e_ka``, the current into earth
    (three times the zero-sequence current), and ``zero_path``: 0 where
    zero-sequence current has no way back from the bus, 1 where it returns
    through capacitances only, 2 where through an earthed neutral or a
    resistance or a winding that an impedance has to earth. A line-to-earth fault is in phase ``a``, a fault of two lines
    in ``b`` and ``c``.

    Parameters
    ----------
    fault
        ``"3ph"``; ``"1ph"``, a line to earth; ``"2ph"``, two lines;
        ``"2ph-g"``, two lines and earth, which pandapower does not offer.
    case
        ``"max"`` or ``"min"``: the highest or the lowest currents (voltage
        factor, data of the feeders, conductor temperature
        ``endtemp_degree``, correction factors, and which sources count).
    lv_tol_percent
        6 or 10: the voltage tolerance of low-voltage systems, which decides
        their voltage factor.
    ip, ith, tk_s
        Whether the peak current and the thermal equivalent current for a
        fault of ``tk_s`` seconds are written. Both are those of a fault far
        from generators.
    ib, tmin_s
        Whether the breaking current and its d.c. component are written, for
        a circuit breaker whose contacts part ``tmin_s`` seconds after the
        fault began: the minimum time delay, the shortest time of the relay
        plus the opening time of the breaker. It has no default, and it is
        0.02 s or more, from where on the standard has factors; between
        0.02, 0.05, 0.1 and 0.25 s they are linear, and from 0.25 s on the
        last ones hold. The number of pairs of poles of a motor is read from
        ``net.motor.pole_pairs``, a column of perunit's own; where it is
        missing or NaN it is one, with which the current decays the slowest.
        So it is for asynchronous static generators, with ``sn_mva`` for
        their active power.
    topology, kappa_method
        How the factor of the peak current is found: ``topology="radial"``
        from R/X at the fault, which holds where one path leads from one
        source to the fault; otherwise method ``"C"`` (the equivalent
        frequency) or ``"B"`` with ``topology="meshed"``.

        And how the breaking current adds up. ``"radial"``: every source has
        a way of its own to the fault, and what is left of its current there
        is added by magnitude, ``ib = sum mu q ikss``, but to no more than
        ``ikss_ka``. ``"meshed"``: the sources have common ones,
        and where a machine gives less, the others give more: the standard's
        formula for meshed networks, with the voltages across the reactances
        of the machines. ``"auto"`` takes for every fault what the
        network has: the second if some part of the network without the
        faulted bus holds more than one source, or if several feed a fault
        with an impedance of its own; what is less than a hundredth of the
        fault does not decide. Neither is the larger one throughout:
        the first adds magnitudes, the second phasors.

        The d.c. component is that of the network with ``"auto"`` and
        ``"radial"``. With ``"meshed"`` it is the standard's estimate for
        meshed networks, method C at the frequency that belongs to
        ``tmin_s``, which can be far too high, and too low at long delays
        beside large generators.
    r_fault_ohm, x_fault_ohm
        The impedance of the fault itself, in every faulted line. For
        ``"2ph"`` the two lines are joined through twice the value: an arc
        of R ohm between them is ``r_fault_ohm = R / 2``. For ``"2ph-g"``
        it is in each of the two lines, with nothing between their joint
        and earth; an impedance in the path to earth cannot be given.
    kt_at_min
        Whether the impedance correction factor ``K_T`` of network
        transformers is applied to the lowest currents too. ``False`` (the
        default): for the highest currents only, which is how others quote
        IEC 60909-0:2016 (6.3.3 and 7.1.2; the text itself was not at hand)
        and what pandapower does. ``True``: in both cases, for a comparison
        with calculations by the edition of 2001, whose conditions for the
        lowest currents do not mention the factor. It changes nothing for
        ``case="max"``.
    branch_results
        For a fault at one bus (``bus`` has to name it): what flows in every
        line and transformer during that fault, in ``res_line_sc``,
        ``res_trafo_sc`` and ``res_trafo3w_sc``; nothing where no branch
        joins a part of the network to the fault. The voltages, and the
        powers with them, are those of the method: before the fault no
        load flows, the faulted bus has its voltage factor ``c``, and the
        others have what the ratios of the transformers on the way make of
        it. Behind a loop around which these ratios do not multiply to one, as
        behind unlike transformers in parallel, they are NaN; pandapower
        leaves them out as soon as one transformer is off its nominal
        ratio. In a part of the network that no branch joins to the fault
        they are ``c`` if all its ratios are nominal, and NaN if not. For
        faults at several buses pandapower writes, per branch and per column,
        the largest value over all faults (for the lowest currents the
        smallest ``ikss`` that flows, but the largest ``ip`` and ``ith``),
        which mixes faults in one row; perunit does not: run it per fault.

        What every source feeds in during that fault, in
        ``res_ext_grid_sc``, ``res_gen_sc``, ``res_motor_sc`` and
        ``res_sgen_sc``: ``ikss_ka`` and ``ikss_degree`` at the bus of the
        source, in the network of its own voltage, with ``ip_ka``,
        ``ith_ka``, ``ib_ka`` and ``idc_ka`` if asked for. These are what a
        circuit breaker of the source has to do with, by the d.c. component
        of its own share and what is left of its own current, not by the
        factors of the fault as for a line or a transformer; the peaks of
        all sources add to more than that of the fault, which goes by one
        factor. What converters feed in has no d.c. component: where they
        turn the current of a source or a line round, its peak is that of
        the higher half-wave, and where they make it smaller, its thermal
        current has the heat of the whole d.c. component all the same. It
        does not decay either, so that ``ib_ka`` of a machine whose current
        they make smaller is mostly less than ``mu q`` times its ``ikss_ka``.
        (``ib_ka`` and ``idc_ka`` of lines and transformers are not
        written.)
        The angles are against the voltage at the fault before it; the
        current of a source counts into the network. As phasors the currents
        of all sources and branches at a bus add to nothing, and at the
        faulted one to the current of the fault, but for what converters add
        there: ``res_bus_sc`` has their shares added by magnitude, as the
        standard writes it. For a three-phase fault these angles, those of
        the sources and of the branches, leave the vector groups of the
        transformers out: behind a Dyn5 they are 150 degrees off what would
        be measured. NaN for a source that the calculation leaves out:
        out of service, or a motor, an asynchronous generator or a converter
        for the lowest currents; and in ``ip_ka``, ``ith_ka`` and ``idc_ka``
        for one whose d.c. component a negative resistance or reactance in
        the network makes grow, with a warning.
        pandapower writes three of these tables without a column, and none
        for motors.

        For an unbalanced fault the tables are perunit's own, since one
        current per end, as pandapower writes it, is that of no line behind
        a delta winding. Each end (``from``, ``to``; ``hv``, ``lv``; ``hv``,
        ``mv``, ``lv``) has
        ``ikss_a_.._ka``, ``ikss_b_.._ka``, ``ikss_c_.._ka``, the currents
        of its lines with the vector groups applied; ``ikss_e_.._ka``, three
        times the zero-sequence current (the residual current; at an earthed
        star winding the current in the neutral); ``ikss_1_.._ka`` and
        ``ikss_2_.._ka``, the positive- and negative-sequence currents;
        ``ikss_ka`` is the largest current of a line at any end.
        Every current has its angle beside it (``.._degree``). A current
        is counted into the branch at its end, and that of an earthing from
        the bus into earth, which is against ``3 I0`` at the fault; the angles are against the
        equivalent voltage source at the fault, the voltage to earth of
        phase ``a`` there, and the vector groups turn them elsewhere.
        ``res_earthing_sc`` has for every row of ``net.earthing`` the
        current through it into earth, ``ikss_e_ka``, ``ikss_e_degree``,
        and the voltage across what lies between neutral and earth,
        ``vm_n_kv``: 0 where the current of the fault does not get, for
        ``"2ph"`` everywhere, and NaN for a row that is not in effect.
        The tables of the sources have the same columns without a side,
        ``ikss_a_ka``, .. ``ikss_2_degree``, with ``ikss_ka`` the largest
        current of a line; ``ikss_e_ka`` of a generator flows through its
        neutral.
        ``res_bus_v_sc`` has for every bus the voltages to
        earth of the three lines, ``vm_a_pu``, ``va_a_degree``, .., the
        zero-sequence voltage ``vm_0_pu`` (the displacement of the neutral;
        an open delta measures three times it) and the positive- and
        negative-sequence voltages, per unit of the nominal voltage to
        earth. They are the voltages of the method, as for three-phase
        faults. Behind a loop around which the ratios of the transformers do
        not multiply to one, the positive-sequence and line voltages are NaN;
        the two others are not, since the fault alone makes them. Where
        nothing joins the network of a fault with earth to earth, no
        capacitance either, no current flows to earth and the fault itself
        holds the neutral: it puts a line at the voltage of the earth. An
        impedance element whose zero-sequence values in its two directions
        differ can make a current circulate there all the same.
    pandapower_options
        ``check_connectivity`` and ``inverse_y``, which change nothing here,
        and ``return_all_currents``, ``use_pre_fault_voltage`` if they are
        ``False``.

    Not modelled in unbalanced faults: what converters feed into the
    negative sequence, which is up to their control; the coupling of the
    zero sequences of parallel lines; and in the zero sequence an earthed
    zigzag at the low-voltage side or in a three-winding transformer: a
    fault with earth that reaches one is refused, any other fault is
    calculated.

    Not modelled, refused: the superposition method
    (``use_pre_fault_voltage``), which is what :func:`perunit.calc_fault`
    does; method B with ``topology="auto"``, which needs a search of paths;
    and beside a generator with a ``power_station_trafo`` another one at its
    busbar that is not of the same unit.

    Differences from pandapower are listed in ``docs/reports/M2S.md``, for
    unbalanced faults in ``docs/reports/S.md``.

    Raises
    ------
    ValueError, TypeError
        An option has a value that is not offered.
    NotImplementedError
        What pandapower offers and this function does not: ``branch_results``
        for faults at several buses; method B with ``topology="auto"`` if
        ``ip`` or ``ith`` is asked for.
    NetworkError
        The network cannot be compiled for a fault; the message names the
        element and the column.
    SolverError
        The impedances cancel, as an inductance and a capacitance in
        resonance do: those a fault sees, so that nothing limits a current,
        or some in the network, so that nothing determines a voltage. Or one
        that the fault sees is as good as zero, below about 2e-12 of all it
        sees, so that the rounding of double precision beside it decides the
        current; a closed switch without ``z_ohm`` joins two buses. The message
        names the bus.
    """
    import pandas as pd

    _options.take("calc_sc", _options.SHORT_CIRCUIT, pandapower_options)
    _what_fault(
        fault,
        case,
        lv_tol_percent,
        {"r_fault_ohm": r_fault_ohm, "x_fault_ohm": x_fault_ohm},
        {"ip": ip, "ith": ith, "ib": ib, "branch_results": branch_results, "kt_at_min": kt_at_min},
    )
    if topology not in ("auto", "radial", "meshed"):
        raise ValueError(f'topology has to be "auto", "radial" or "meshed", not {topology!r}')
    if kappa_method not in ("B", "C"):
        raise ValueError(f'kappa_method has to be "B" or "C", not {kappa_method!r}')
    if isinstance(tk_s, bool) or not isinstance(tk_s, numbers.Real) or not math.isfinite(tk_s):
        raise TypeError(f"tk_s has to be a number, not {tk_s!r}")
    if tk_s <= 0:
        raise ValueError(f"tk_s has to be positive, not {tk_s!r}")
    if ib and tmin_s is None:
        raise ValueError(
            "ib=True needs tmin_s, the minimum time delay in seconds: the shortest time of the relay plus the "
            "opening time of the circuit breaker"
        )
    if tmin_s is not None:
        if not ib:
            raise ValueError("tmin_s is the delay of the breaking current, which is written with ib=True")
        if isinstance(tmin_s, bool) or not isinstance(tmin_s, numbers.Real) or not math.isfinite(tmin_s):
            raise TypeError(f"tmin_s has to be a number, not {tmin_s!r}")
        # what single precision or a difference leaves of 0.02 s is 0.02 s
        if float(tmin_s) < 0.02 * (1.0 - 1e-6):
            raise ValueError(
                f"tmin_s has to be 0.02 s or more, from where on the standard has factors for the decay, not {tmin_s!r}"
            )
        tmin_s = max(float(tmin_s), 0.02)
    if topology == "radial":
        peak = "radial"
    elif kappa_method == "C" or not (ip or ith):
        peak = "c"
    elif topology == "meshed":
        peak = "meshed_b"
    else:
        raise NotImplementedError(
            'kappa_method="B" with topology="auto" searches the paths from every bus to every source, '
            'which perunit does not do; say topology="meshed" or "radial", or use kappa_method="C"'
        )
    buses = _faulted("calc_sc", net, bus, branch_results)
    # method B has the thermal equivalent current go by method C
    by_method_c = (ip or ith) and peak == "c" or ith and peak == "meshed_b"
    if (by_method_c or ib) and _has(net, "f_hz") and net["f_hz"] not in (50, 60):
        what = "method C is defined" if by_method_c else "the factors of the breaking current are"
        raise ValueError("%s for 50 and 60 Hz; the network has %r Hz" % (what, net["f_hz"]))
    # No table of an earlier call stays, whatever happens now: they are
    # empty, as pandapower leaves them, until this call has written them.
    for name in _SC_TABLES:
        net[name] = pd.DataFrame()
    for name in _SC_TABLES_OF_PANDAPOWER:
        if name in net:
            net[name] = pd.DataFrame()
    # asymmetric loads are left out like any other load
    _refuse_elements(net, (name for name in _native.NOT_MODELLED if name != "asymmetric_load"))
    _refuse_another_format(net)
    arguments = (
        case == "max",
        int(lv_tol_percent),
        bool(kt_at_min),
        float(r_fault_ohm),
        float(x_fault_ohm),
        peak,
        bool(ip),
        float(tk_s) if ith else None,
        (tmin_s, topology) if ib else None,
        bool(branch_results),
    )
    base = (_tables(net), _base(net, "f_hz"), _base(net, "sn_mva"), buses)
    if fault == "3ph":
        tables, caveats = _native.run_short_circuit(*base, *arguments)
    else:
        tables, caveats = _native.run_unbalanced_short_circuit(*base, fault, *arguments)
    _write(net, tables)
    _warn(caveats)


_FAULT_TABLES = ("res_bus_fault", "res_bus_v_fault", *(f"res_{element}_fault" for element in _FLOWS_OF_A_FAULT))


def calc_fault(
    net: Any,
    bus: Any = None,
    *,
    fault: str = "3ph",
    case: str = "max",
    lv_tol_percent: int = 10,
    r_fault_ohm: float = 0.0,
    x_fault_ohm: float = 0.0,
    branch_results: bool = False,
    **power_flow: Any,
) -> None:
    """Faults from the operating point of the network, with converters whose
    current is limited.

    :func:`calc_sc` follows IEC 60909-0: a voltage source at the fault, no
    load, a converter as a source of a current that does not depend on the
    voltage. It is the method to rate equipment by, and it has nothing to
    calculate with in a network that converters alone supply. This function
    calculates what a fault does to the network as it runs: the power flow
    first, and from its voltages the state during the fault by
    superposition, with what ``net.converter`` says of every converter
    (:func:`perunit.create_converter`): the voltage it holds behind its
    impedance, or the current it adds when the voltage drops, and the limit
    of its current. An island on grid-forming storage, a grid-connected
    microgrid with a fault behind a long cable, or the voltages that the
    protection sees are what it is for.

    It is no method of a standard. The currents are the symmetrical ones
    after the controls of the converters have settled and before those of
    machines act; a peak or a thermal equivalent current is not derived from
    them.

    What the elements do during the fault:

    ============================ ==============================================
    lines, transformers, shunts  as in the power flow, tap changers where they
                                 stand
    loads, wards                 the impedance that takes their power at the
                                 voltage before the fault
    motors                       ``case="max"``: a voltage behind the
                                 locked-rotor impedance (the data
                                 :func:`calc_sc` needs); ``"min"``: like loads
    external grids               a voltage behind ``c Un**2 / S"k``
    generators                   a voltage behind ``rdss_ohm`` and ``xdss_pu``
    asynchronous static          ``case="max"``: a voltage behind the impedance
    generators                   of :func:`calc_sc`; ``"min"``: nothing
    storages, other static       a row of ``net.converter``, which has to be
    generators                   there
    ============================ ==============================================

    ``scaling`` changes the power before the fault, as in the power flow, and
    not the rating: a motor scaled to three times its power is one motor under
    load, not three.

    No voltage factor ``c`` drives the fault and no correction factor
    ``K_T``, ``K_G`` is applied: they stand for an operating point that
    IEC 60909 does not know. A result can therefore lie above or below that
    of :func:`calc_sc`, and is right for this operating point only.

    A converter in an island: enter the grid-forming one that sets voltage
    and frequency of the power flow as an external grid, or as a generator
    with ``slack=True``, and give that element a row in ``net.converter``.
    Its limit then counts and no short-circuit data of a machine are asked
    for.

    ``net.res_bus_fault`` holds for every fault ``ikss_ka``, the current of
    the faulted line, of two faulted lines the larger; the currents of the
    three lines ``ikss_a_ka``, ``ikss_b_ka``, ``ikss_c_ka`` and the one into
    earth ``ikss_e_ka``; for faults with earth ``zero_path`` as
    :func:`calc_sc` writes it; ``limited`` and ``blocked``, how many
    converters ask for more current than their limit allows and how many have
    stopped because the voltage is below their ``vm_block_pu``; and
    ``converged``, 1 or 0. Where no solution was found the currents are NaN
    and a ``UserWarning`` names the buses: with a converter whose angle
    refers to its terminal voltage during the fault there may be none.

    More than one state can agree with what ``net.converter`` says, above all
    with converters behind long lines. The results are those of the state whose
    voltages at the converters are nearest to those before the fault, by the
    sum of the squares of the differences of their magnitudes in per unit, and
    a ``UserWarning`` gives the currents of the others that were found, without
    the converters that are below their ``vm_block_pu`` there. In which one the
    network ends depends on the dynamics of the controls, which are not
    calculated: for the sensitivity of a protection the smallest counts.

    The tables of the power flow are written as by :func:`runpp`.

    Parameters
    ----------
    bus
        One label or several; every bus if not given. Each fault is on its
        own.
    fault
        ``"3ph"``; ``"1ph"``, line ``a`` to earth; ``"2ph"``, lines ``b``
        and ``c``; ``"2ph-g"``, these two and earth. The data of the zero
        sequence are those of :func:`calc_sc`. What a converter does in the
        negative sequence is ``x2_pu`` in ``net.converter``; without it no
        negative-sequence current flows through it. In an island in which
        nothing else carries that current but loads and capacitances, or
        nothing at all, a ``UserWarning`` says so.
    case
        ``"max"`` or ``"min"``: which data of the external grids are read
        (``s_sc_max_mva``, ``rx_max``, or their ``_min``), and whether
        motors and asynchronous generators feed the fault. Converters count
        in both.
    lv_tol_percent
        6 or 10: sets the factor ``c`` in the impedance of an external grid
        at low voltage.
    r_fault_ohm, x_fault_ohm
        The impedance of the fault itself, in every faulted line.
    branch_results
        For a fault at one bus: what flows everywhere during it, the load
        current included. ``res_line_fault``, ``res_trafo_fault``,
        ``res_trafo3w_fault``, ``res_earthing_fault``, ``res_bus_v_fault``
        have the columns of the
        tables of an unbalanced fault by :func:`calc_sc`, also for
        ``"3ph"``. ``res_ext_grid_fault``, ``res_gen_fault``,
        ``res_sgen_fault``, ``res_storage_fault``, ``res_motor_fault`` hold
        what each source feeds into the network, magnitude and angle of the
        three lines and of the three sequences. ``res_converter_fault``
        holds for every row of ``net.converter`` its largest line current as
        a multiple of the rated one, ``i_pu``, beside the limit ``k``;
        whether it is ``limited`` or ``blocked``; the positive- and
        negative-sequence voltage at its bus; and the power it feeds in with
        the positive sequence. The angles are those of the power flow.
        Where nothing lets the zero- or the negative-sequence current flow, the
        fault sets the voltage of that sequence: lines that it joins have
        one. A line-to-earth fault without a way for either sets the sum of
        the two only, and the voltages of the lines are NaN, as is a current
        that circulates between a line and an impedance element beside it
        whose values in its two directions differ.
    power_flow
        Options of :func:`runpp`, except
        ``voltage_dependent_loads="pandapower"``.

    Not modelled, refused: extended wards and DC lines in service, and in
    the zero sequence what :func:`calc_sc` refuses there.

    Raises
    ------
    ValueError, TypeError
        An option has a value that is not offered.
    NetworkError
        The network cannot be compiled, for the power flow or for the fault:
        a converter without a row in ``net.converter``, one that carries
        more than its limit before the fault, missing short-circuit data.
        The message names the element. In the second case the tables of the
        power flow are written.
    PowerFlowNotConverged, SolverError
        As for :func:`runpp`, and for the fault as for :func:`calc_sc`.
    """
    import pandas as pd

    _what_fault(
        fault,
        case,
        lv_tol_percent,
        {"r_fault_ohm": r_fault_ohm, "x_fault_ohm": x_fault_ohm},
        {"branch_results": branch_results},
    )
    arguments = inspect.signature(runpp).bind(net, **power_flow)
    arguments.apply_defaults()
    options = arguments.arguments
    del options["net"]
    if options["voltage_dependent_loads"] == "pandapower":
        raise ValueError(
            'calc_fault does not take voltage_dependent_loads="pandapower": the powers written for the elements at a bus '
            "are then not what each of them takes, and the fault starts from what each takes"
        )
    buses = _faulted("calc_fault", net, bus, branch_results)
    for name in _FAULT_TABLES:
        net[name] = pd.DataFrame()
    faults = (buses, fault, case == "max", int(lv_tol_percent), float(r_fault_ohm), float(x_fault_ohm), bool(branch_results))
    out = _solve("calc_fault", net, faults, **options)
    if out["fault_failure"] is None:
        _write(net, out["fault_tables"])
    # those of the power flow too where the fault fails: its tables are written
    _warn(out["caveats"])
    if out["fault_failure"] is not None:
        raise out["fault_failure"]
