# ADR-0011: A network per fault location, for power station units

- Status: Proposed — awaiting the project lead
- Date: 2026-12-22; evidence and consequences completed after the review, 2026-12-23
- Deciders: project lead

## Context

IEC 60909-0:2016 corrects the impedances of a power station unit (a
generator with its unit transformer) by where the fault is. As recalled,
the text not being at hand: for a fault outside the unit, generator and
transformer together have the factor `K_S`, or `K_SO` without an on-load
tap changer; for a fault at the terminals of the generator, the generator
has `K_G,S` (`K_G,SO`), the transformer none, and the voltage source is
that of the generator's rated voltage.

Until now a short-circuit calculation was one network: the compile layer
made one `FaultProblem`, the solve layer factorized it once and solved it
once per fault ([ADR-0005, amendment 3](0005-numeric-contract-v1.md)).
With units the admittance matrix itself depends on the faulted bus. A
network with units was refused.

The question: where does the dependence on the fault location live, given
that the compile layer does not depend on the solve layer
([ADR-0001](0001-layered-architecture.md)) and the solve layer knows
nothing of generators or transformers?

## Options

1. **Variants in the compile layer; whoever calls both layers loops.**
   The compile layer makes the problem of one variant and says which
   variant the fault at each bus needs. The caller compiles and solves
   every variant that is needed and puts the rows together.
   For: contract and solve layer stay as they are; every variant is an
   ordinary problem that the existing checks and tests apply to.
   Against: one more compilation and factorization for every generator
   bus of a unit among the faulted buses; every caller has to hold the
   loop.
2. **One problem with corrections of low rank in the solve layer.** The
   variants differ in a few entries: the generator's admittance and the
   transformer's four. A solver could keep one factorization and correct
   each fault by the Woodbury identity.
   For: no second factorization.
   Against: the contract would have to carry "for a fault at this row,
   change these entries", which is the fault location leaking into a
   layer that is meant to see matrices only; the correction has to be
   carried through method C's second matrix and through three sequence
   networks; a new kind of numerical error to test. The saving is one
   factorization per unit.
3. **The loop inside the compile layer.** Not possible without a
   dependency from compile to solve, which ADR-0001 forbids.
4. **A function in the facade crate that holds the loop**, so that
   callers do not. The facade re-exports today and holds no code; this
   would be its first. It can be added later on top of option 1 without
   changing it.

## Decision

Option 1.

- `perunit_compile::short_circuit::Variant`: `Outside`, the network for a
  fault anywhere but at the bus of the generator of a unit, and
  `AtGenerator(bus)`, the network for a fault at that bus.
  `ShortCircuitOptions` gains the field `variant`, `Outside` by default.
  A variant that the network does not have (a bus at which no generator
  of a unit is) gives the network for faults outside, and the compiled
  network says which one it is.
- In `AtGenerator(bus)` one voltage drives the fault at that bus, that
  of the rated voltage of the unit's generator. What that means for
  whatever else is at the bus is the compile layer's to say, and is said
  in the [G report](../reports/G.md): difference 8 there for a generator
  that is no unit, row 6 of "Open against the standard" for a feeder or
  a motor.
- `ShortCircuit::variants_of(buses)` gives the variants that faults at
  those buses need, each once; `variant_of(bus)` that of one bus. Every
  network of a calculation gives the same answer.
- `ShortCircuit::rows_of(buses)` gives a compiled network the rows it
  serves and no others, and its result tables write no row of a fault
  that is not its own: a caller who compiles one network and forgets the
  others gets rows without values at the generators' buses, not wrong
  values.
- `ResultTable::fill_from` puts the tables of the networks together.
- The same holds for the three sequence networks
  (`SequenceNetworks::variants_of`): all kinds of fault at a bus use the
  same variant.
- The numeric contract, `solve_faults` and `solve_unbalanced` are
  unchanged.
- The loop is in the Python binding (`run_short_circuit`,
  `run_unbalanced_short_circuit`) and in the Rust integration tests.
  Option 4 is left to the project lead.

## Evidence

- A network without units has one variant and compiles to the same
  problem whatever is asked for (`a_network_without_units_is_one_network`
  in `tests/power_station_units.rs`); 2310 calculations on the random
  networks of the test suite were compared bit for bit before and after
  the change, again after the corrections of the review and again after
  the closing of 2026-12-23, and do not differ.
- The rows of a run over several buses are those of a run per bus
  (`test_every_fault_is_calculated_on_its_own` in
  `python/tests/test_power_station_units.py`), and a fault solved in a
  network that is not its own is written as NaN
  (`every_network_writes_the_rows_of_its_own_faults`).
- With the variants, perunit equals pandapower on networks with units,
  at the two generator buses of the network of IEC TR 60909-4 too. The
  values quoted for those buses are pandapower's own output and add
  nothing to that ([G report](../reports/G.md)).
- A reviewer's reference of its own, in ohm, with one network per fault
  location and derived neither from this code nor from pandapower's,
  agreed on 600 random networks with units, at the generators' buses and
  elsewhere, with the code as it was before the corrections of the
  review. Correction 1 of the review (difference 8 of the G report)
  departs from that reference by design: at the bus of a unit's
  generator where a generator that names no transformer sits and the
  unit generator's rated voltage is not the nominal voltage of the bus,
  which is 76 of the 1036 generator buses of units in those networks,
  in 71 of them. The verifier of the corrections ran the 600 networks
  again against the final code with that one rule put into the
  reference: 442 334 comparisons, the same counts, and no worst value
  above the reviewer's beyond rounding. The rule put into the reference
  is the rule the code has, so for difference 8 itself this is no
  evidence; that remains the hand calculations (G report, "Review" and
  "Verification").
- Sixteen changes of the compile layer, one at a time, each make a test
  fail (G report, "Review"): among them the rows a network serves, the
  branch tables of a fault that is not this network's, and `fill_from`
  for a row that holds values in both tables. So do the three that the
  verifier found no Rust test for, since the closing of 2026-12-23
  (G report, "Verification").
- Cost, measured through `perunit.calc_sc` on one machine whose timings
  vary by tens of percent between runs, faults at all buses: about 0.5 ms
  for each generator bus of a unit in a network of 200 buses, 4 to 9 ms
  in one of 2000 buses, where the whole run takes 200 to 240 ms; with 20
  units there, half as much again. The table is in the G report.

## Consequences

- **A public field more in `ShortCircuitOptions`**, `variant`, and one
  more in `ShortCircuit`, `variant`. Rust code that builds either struct
  by naming every field has to name it.
- **`rows_of` means something else in a network with units.**
  `ShortCircuit::rows_of` and `SequenceNetworks::rows_of` gave the row of
  every bus asked for; now they give the rows the compiled network
  serves, and the result tables hold NaN at the others. Code that
  compiles one network and reads every row gets no values at the buses
  of units' generators. Without units nothing changes.
- **Every caller of both layers holds the loop.** There are two today.
  The batch layer, when it calculates faults, will be the third; that is
  the time to decide on option 4.
- **The cost grows with the number of units whose generator buses are
  faulted.** For a network with hundreds of units and faults at all
  buses, option 2 is what would be looked at again; a variant differs
  from the network for faults outside in a handful of entries of the
  matrix.
- **More kinds of network fit the mechanism.** If the text of the
  standard asks for a network of its own for a fault in the auxiliaries
  of a unit (rows 1 and 2 of "Open against the standard" in the G
  report), it is a third variant and nothing else changes.
- **What a variant means is the compile layer's knowledge.** A caller
  sees names of networks and rows; the solve layer sees neither.
