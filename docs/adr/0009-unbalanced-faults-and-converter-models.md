# ADR-0009: Unbalanced faults and converter models (S2)

- Status: Accepted
- Date: 2026-12-03
- Deciders: project lead

## Context

M2S ([ADR-0008](0008-short-circuit-before-archiving.md)) computes
three-phase faults and left unbalanced faults to "a second stage (S2), not
decided". The project was archived after it.

The lead now needs unbalanced faults for the protection of microgrids and
data-centre networks: line-to-earth and line-to-line currents, negative-
and zero-sequence voltages and currents at the relays, the earth-fault
current of resonant-earthed systems. These networks are dominated by
converters. Some have no voltage source at all: an island fed by
grid-forming storage and grid-following PV. IEC 60909-0:2016 and pandapower
do not compute a fault in such a network (no equivalent voltage source
applies, and a current source alone gives no unbalanced fault). The lead
decided on 2026-12-03 to reopen the project for this stage. There are no
manufacturer data for the converters' behaviour in unbalanced faults, so
the results have to be ranges over assumptions about it.

## Options

1. **IEC 60909 only, as pandapower computes it** (`calc_sc(fault="1ph" |
   "2ph")`). Conformance against pandapower is possible. It does not
   compute a network without an external grid or a synchronous machine, and
   it gives no relay quantities: pandapower's branch results for
   unbalanced faults are marked beta, carry no angles, and on the
   high-voltage side of a Dyn transformer show the low-voltage current.
2. **A model of the network as it behaves, only.** Sequence networks with
   the phase shifts of vector groups, sources behind their internal
   voltages, converters with current limits and a strategy for the
   negative sequence, solved by iteration. It answers the questions; it has
   no reference to be compared with.
3. **Both, as two products.** The IEC calculation where a reference exists,
   the model of the behaviour where one does not, and the first used to
   check the second where they meet.

## Decision

Option 3.

**The IEC calculation** (`perunit.calc_sc(fault="1ph" | "2ph")`) equals
`pandapower.shortcircuit.calc_sc` of pandapower 3.5.6, including its
conventions where they are its own. The conventions were found by
comparing outputs only (`experiments/unbalanced-conventions/`):

- `Ik2 = c Un / |Z1 + Z2|`, `Ik1 = sqrt(3) c Un / |Z1 + Z2 + Z0|`, `Z2 = Z1`
  for every element pandapower models. The fault impedance is added to
  every sequence impedance at the fault, which makes `2 Zf` for a
  line-to-line fault.
- Full-size converters add `|sum Z1_kj I_j| / |Z1_kk + Zf|` to every fault
  type, for the highest currents only, as in the three-phase fault; but
  where a three-phase fault gives every current its own angle, an
  unbalanced fault adds them in phase.
- The zero-sequence network: external grids by `x0x` and `r0x0` (`_max`,
  `_min`); lines with `r0`, `x0` and their zero-sequence capacitance `c0`
  as a pi section (the positive-sequence capacitance stays out); `R0`
  corrected for temperature in the minimum case; two-winding transformers
  by vector group (`YNd`, `Dyn`, `YNyn`, `YNy`, `Yyn`, `ZNd`; `Yy`, `Yd`,
  `Dy`, `Dd` block it) with `K_T` on `z0` but not on the magnetising
  impedance nor on `3 Z_N`; generators as `(1 + j) 1000 Un^2` ohm to earth;
  machines open. With rated voltages other than the nominal ones, the
  neutral impedance of a `YNyn` transformer counts as `t^2 Z_N`, `t` the
  off-nominal ratio of the branch, and the leakage of a `ZNd` transformer
  is taken on the base of its low-voltage side; transformers in parallel
  share one neutral impedance.
- Not modelled, refused by name: the vector group `Yzn` (its model could
  not be established from pandapower's outputs), three-winding
  transformers and impedance elements in a line-to-earth fault, branch
  results for unbalanced faults. An external grid with `x0x_max` infinite
  has no zero-sequence path; pandapower rejects that value.

**The model of the behaviour** (`perunit.fault_study`): one fault at a
time, three-phase, line-to-line, line-to-line-to-earth or line-to-earth,
through an impedance in every faulted phase.

- Sequence networks with the phase shift of every transformer, positive
  and negative in opposite senses; the zero sequence by vector group and
  neutral impedance, as above but without `K_T` unless asked for.
- External grids, generators and machines are voltages `c` behind their
  impedances, at the angles of the network at no load. Loads and shunts are
  impedances in the positive and negative sequence if asked for.
- Converters, by a model the caller chooses for each, since the network
  data do not say how a converter behaves:
  - grid-forming: an internal voltage behind a virtual impedance; above its
    limit the current keeps its angle and is cut to the limit;
  - grid-following: a current that follows the terminal voltage, reactive
    by a gain below a threshold voltage, active as before the fault, within
    the limit;
  - a fixed current source (the IEC model), for comparison;
  - the negative sequence either suppressed or answered by an admittance,
    the current of which may use at most a given share of the limit; the
    positive sequence keeps what is left. No zero-sequence current.
- The nonlinear part is solved by a damped fixed-point iteration on the
  converters' currents. A fault that does not converge is reported as such,
  with its residual, not dropped.
- For resonant-earthed and isolated systems: the capacitive earth-fault
  current of every part of the network that is connected in the zero
  sequence, from the capacitances in it, at the nominal voltage.

This model has no reference result. It is checked by closed forms on small
networks, by an independent implementation with dense matrices in the
Python tests, against the IEC calculation where both apply (sources with an
impedance only, at no load), and, downstream, against the model of the
project that asked for it.

**The numeric contract** gains, as an amendment to
[ADR-0005](0005-numeric-contract-v1.md): the zero-sequence admittance
matrix of a fault problem, and a problem of its own for the model of the
behaviour (three admittance matrices, the injections of the sources with an
internal voltage, the converters).

**The model layer** gains pandapower's zero-sequence columns: `r0_ohm_per_km`,
`x0_ohm_per_km`, `c0_nf_per_km` of lines (pandapower does not use `g0_us_per_km`); `vector_group`,
`vk0_percent`, `vkr0_percent`, `mag0_percent`, `mag0_rx`, `si0_hv_partial`,
`xn_ohm`, `rn_ohm` of transformers; `r0x0_max`, `x0x_max`, `r0x0_min`,
`x0x_min` of external grids. The converters' models are options of the
study, not columns: they are assumptions, varied from one run to the next.

## Evidence

- pandapower's conventions: `experiments/unbalanced-conventions/`, one
  script per element, each comparing pandapower with a closed form; its
  README lists what was found and what was not.
- Conformance of the IEC calculation: built networks and random networks
  against pandapower, in the test suite, at the tolerances of
  [ADR-0003](0003-conformance-strategy.md).

## Consequences

- The project leaves the archive for S2; README and roadmap say so.
- The model of the behaviour is perunit's own and is labelled so wherever
  it is offered. Its converter models are generic: a converter that limits
  or controls its negative sequence otherwise gives other currents, and
  results meant for settings are ranges over the assumptions, not values.
- A three-winding transformer, an impedance element and the `Yzn` group
  in a line-to-earth fault, and pandapower's branch results for unbalanced
  faults, remain to be done.

## Amendment 1 (2026-12-03): the model of the behaviour as built

Where the decision above left a choice open, or the implementation
differs from it:

- **Solution.** One factorisation per sequence network; per fault, the
  converters' currents are the unknowns (two complex values each) and the
  rest follows from the columns of the impedance matrices at the fault
  and at the converters. A damped fixed-point iteration first, then
  Newton's method with a finite-difference Jacobian and a backtracking
  step, then a fixed point with smaller damping for whatever budget is
  left. Tolerance and budget are options; a fault that does not converge
  is reported with `converged` false and its residual.
- **Before the fault.** No load flow: every internal voltage is `c` at the
  angle the network has without load, from the external grids'
  `va_degree` carried through the transformers' phase shifts (zero at the
  first row of an island without an external grid). A loop whose phase
  shifts do not add up to a whole turn is refused, since the sources then
  have no common angle; phase shifters in loops are therefore not covered.
- **Branches** are those of IEC 60909 (no capacitance of lines and no
  magnetising branch in the positive and negative sequence), with the
  phase shifts; `K_T` only if asked for. In the zero sequence the
  conventions are perunit's, not pandapower's: `ZNd` on the rating of its
  high-voltage side, the neutral impedance of `YNyn` inside the ideal
  transformer, generators with isolated star points.
- **Machines.** Generators behind `R + j X"d` without `K_G`; motors and
  asynchronous generators behind their locked-rotor impedance; the
  negative-sequence impedance of every machine is its positive-sequence
  one. Which sources are in service is the network's, in both cases.
- **Converters** are static generators, with a model per label or a
  default; a full-size converter in service without one is an error, so is
  a doubly-fed generator without one. Grid-forming converters supply the
  part of the network they are in, as external grids do; a part with only
  grid-following converters is not supplied. A grid-following converter
  whose terminal voltage falls below 0.02 p.u. keeps the angle it had.
  Storages, ward equivalents and DC lines in service are refused: their
  behaviour in a fault is not modelled.
- **Earthing.** Capacitances to earth at buses, in nF per phase, are an
  option. An arc-suppression coil sits at the star point of a two-winding
  transformer earthed at one side (an earthing transformer), takes the
  place of the transformer's path to earth and is tuned to the capacitance
  of its part of the zero-sequence network by a detuning and a damping;
  two coils in one part are refused, and so is a coil without detuning and
  without damping (resonance without loss). The table of earth-fault
  currents gives, per bus, the capacitive current of its part at nominal
  voltage, the coil's currents and the residual current, series
  impedances neglected; NaN where the part is earthed otherwise.
- **An unbalanced fault where nothing carries negative-sequence current**
  (only suppressed converters, no load, no machine) is refused as
  undetermined rather than given a current of zero.

Checks in the test suite: closed forms of the four kinds of fault on a
feeder, KCL at every row with converters at their limits (Rust); the
compile layer's matrices, angles, coils and refusals (Rust); against the
IEC calculation on 25 random networks for `3ph`, `2ph` and `1ph` at 1e-9,
with every source at `c` and no load, generators and converters removed
and phase shifts set to zero; against a model of an island with a
grid-forming and a grid-following converter written independently with
numpy and solved simultaneously by `scipy.optimize.fsolve`, 12 cases at
1e-7; residual earth-fault currents of a compensated and an isolated
system against the closed form within 2 percent; the 2-1-1 distribution
of a line-to-line fault behind a `Dyn` transformer (Python).
