# ADR-0008: Short-circuit currents before the project is archived

- Status: Accepted
- Date: 2026-12-01
- Deciders: project lead

## Context

After M2 the project lead asked whether perunit is enough for the
steady-state work of an electrical engineer: power flow and short circuit.
It is not: there was no short-circuit calculation at all. The roadmap had
it in M5, "as needed", after the batch engine (M3) and the signature
features (M4).

The lead's decision: add short circuit now, then archive the project. M3
and M4 are not started.

## Decision

A milestone **M2S** between M2 and the archive: three-phase short-circuit
currents by the method of the equivalent voltage source at the fault
location, IEC 60909-0:2016, compared with `pandapower.shortcircuit.calc_sc`
of pandapower 3.5.6.

In scope (S1):

- initial symmetrical short-circuit current `I"k` and power `S"k`, peak
  current `ip`, thermal equivalent current `Ith`, the equivalent impedance
  at the fault, for a fault at every bus or at given buses;
- maximum and minimum currents (voltage factor `c`, conductor temperature
  in the minimum case, 6 % or 10 % tolerance at low voltage); a fault
  impedance;
- network feeders, lines, two- and three-winding transformers with the
  correction factor `K_T`, impedances, switches; synchronous generators
  with `K_G`; asynchronous motors and generators; **full-size converters as
  current sources**;
- currents and voltages in the branches for a fault.

Amended while it was built (2026-12-01):

- Ward equivalents are left out of the calculation, as the standard leaves
  out passive shunts, and not modelled as pandapower models them.
- Branch results are for a fault at one bus. pandapower's table for
  several faults mixes them in one row.

Out of scope, refused by name where a network asks for it:

- unbalanced faults (line-to-earth, line-to-line): they need zero-sequence
  data the model does not hold. A second stage (S2), not decided;
- power station units (`K_S`, `K_SO`), which pandapower solves with a
  network of its own per unit;
- the superposition method with the voltages of a power flow
  (`use_pre_fault_voltage`, "Type C");
- the breaking current `Ib` and the steady-state current `Ik`, which
  pandapower does not compute either: there would be nothing to compare
  with but the worked examples of IEC TR 60909-4;
- ANSI/IEEE C37.010.

## Why this way

- The same rule as for the power flow: correct against a reference first.
  pandapower is the reference for conventions and numbers; where its own
  results are marked as unreliable (branch results, "beta") or are not the
  standard's, that is said and, where possible, checked against a worked
  example instead.
- The layers stay as they are. The model gains columns; the compile layer
  gains a second product beside the power-flow problem (the network as
  admittances for a fault, with what feeds it); the solve layer gains a
  solver that knows complex matrices and nothing of elements; the result
  tables are written above it.
- Full-size converters are in from the start because the networks the lead
  works on (data centres with storage and PV, microgrids) are dominated by
  them, and because leaving them out gives currents that look complete and
  are not.

## Limits that are the method's, not the implementation's

- IEC 60909 gives a converter's contribution as a current source of a
  given size. It does not model fault ride-through control, and a
  grid-forming converter does not fit the model. The results are what the
  standard prescribes, not what a specific converter does.
- `ip` and `Ith` are, as in pandapower, those for faults far from
  generators.

## Consequences

- The roadmap gains M2S; M3 to M5 stay as they were written and are not
  scheduled.
- The acceptance of M2S cannot be the library sweep: most library networks
  carry no short-circuit data. It is a set of networks built for the
  purpose, random networks against pandapower (the lesson of the M2
  review), and worked examples where they can be had.
- When M2S is accepted the project is archived: README and roadmap say
  what works, what does not, and where to pick up.

## Amendment (2026-12-29): the standard before pandapower

The work went on after the archive: unbalanced faults (out of scope above)
exist since 2026-12-18 ([report S](../reports/S.md)). On 2026-12-29 the
calculation was audited against what could be quoted of IEC 60909-0, against
hand calculation and against PowerFactory's exports in the study. The text of
the standard was still not at hand; the quotations come from previews, copies
and other projects, and M2S.md says for each point what it rests on.

- **Where pandapower and the standard differ, the standard is followed.**
  `K_G` is left out of the lowest currents, and so are asynchronous and
  doubly-fed generators; `m` follows its formula up to `kappa = 2`; what
  converters add is summed by magnitude; the peak factor of a doubly-fed
  unit is not that of the whole current; a transformer has the impedance of
  its principal tap. Differences 7 and 13 to 23 of
  [M2S.md](../reports/M2S.md#where-perunit-differs-from-pandapower-on-purpose)
  are from this audit.
- **`K_T` at the lowest currents stays an option**, off by default. The
  default agrees with PowerFactory's lowest currents and with the 2016
  edition as quoted (all correction factors are for the highest currents
  only); the option is the reading of the 2001 edition, which does not say so.
- **`calc_sc` says what its tables do not show** as warnings: sources left
  out, parts without a source of voltage, units that are power station units
  in all but name.
- Still out of scope: power station units (`K_S`, `K_SO`), `Ib` and `Ik`, the
  superposition method, ANSI/IEEE C37.010.

Editions, as found on 2026-12-29 in catalogue entries: IEC 60909-0:2026
(edition 3.0, 2026-07-23) has replaced the edition of 2016 that this
calculation is written for; GB/T 15544.1-2023 is a modified and not an
identical adoption of IEC 60909-0:2016. Neither is implemented.

## Amendment (2026-12-30): the breaking current

`Ib` was out of scope since there was nothing to compare it with. Whoever
chooses a circuit breaker beside a generator or a bus of large motors needs it,
with the d.c. component at the moment the contacts part, and there are other
means to check it: dense matrices by hand, the exact transient of a network of
resistances and inductances for the d.c. component, and the values for the
network of IEC TR 60909-4 in the tests of pandapower.

- `calc_sc(ib=True, tmin_s=...)` writes `ib_ka` and `idc_ka`. The delay has no
  default: it is that of a relay and a breaker, and the result depends on it.
- The standard adds up what is left of the sources in two ways, and the results
  differ by up to a fifth in either direction. Which one is taken is decided for
  every fault by how the sources reach it, and can be set.
- The factors rest on what others quote, one of them on memory alone:
  [M2S.md](../reports/M2S.md#breaking-current) says which.
- Still out of scope: the steady-state current `Ik`, ANSI/IEEE C37.010.

## Amendment (2026-12-30): power station units

`K_S` and `K_SO` were out of scope, and a network with a unit was refused or, if
the unit was not named, calculated with `K_G` and `K_T` under a warning. Whoever
connects a generator through its own transformer needs them: the factors move the
current by up to a sixth, and the highest current at the generator, which its circuit
breaker is chosen for, has another voltage and other impedances than the network
around it.

- The columns are pandapower's; the name in `gen.power_station_trafo` alone makes
  the unit. Where pandapower goes on in silence with factors that contradict each
  other, or stops, perunit follows what a unit is or refuses by name: differences
  29 to 35 of [M2S.md](../reports/M2S.md#where-perunit-differs-from-pandapower-on-purpose).
- A fault at the generator sees other impedances than one elsewhere. Every unit
  with such a fault has a network of its own beside the common one: one more
  problem of the same kind for the solver, which knows nothing of it, and not a
  switch in the numeric contract.
- What rests on quotations and what is a conclusion (`c_max` of the high-voltage
  side; `K_S` at the busbar of the auxiliaries) is in
  [M2S.md](../reports/M2S.md#power-station-units).
- Still out of scope: a transformer with three windings as that of a unit, the
  steady-state current `Ik`, ANSI/IEEE C37.010.
