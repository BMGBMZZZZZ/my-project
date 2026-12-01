# M2S report: three-phase short-circuit currents

- Date: 2026-12-01
- Branch: `m2s-short-circuit`, from `main` after M2
- Decision behind it: [ADR-0008](../adr/0008-short-circuit-before-archiving.md)
- Standard: IEC 60909-0:2016, the equivalent voltage source at the fault
  location
- Compared against: `pandapower.shortcircuit.calc_sc`, pandapower 3.5.6

## Summary

- `perunit.calc_sc(net)` computes, for a three-phase fault at every bus or
  at given buses: the initial symmetrical current `I"k` and power `S"k`,
  the peak current `ip`, the thermal equivalent current `Ith`, and the
  impedance at the fault; for a fault at one bus also what flows in every
  line and transformer.
- **Equal to pandapower** on everything that was compared: 35 situations
  built for the purpose, each for the highest and the lowest currents; 300
  random networks for the currents at the buses; 400 random networks for
  the branches, of which pandapower itself failed on 62 and the other 338
  were equal. Differences are below 1e-8 relative, most below 1e-13.
- **Seven deliberate differences** from pandapower, listed below, four of
  them pinned by tests.
- **One check that does not go through pandapower's code**: the meshed
  network of IEC TR 60909-4 without its generators, against values from
  PowerFactory. Agreement to the four decimals given.
- **Not done**: unbalanced faults, power station units, the superposition
  method, the breaking current. See [What it does not do](#what-it-does-not-do).
- An independent review was run on the code; see [Review](#review).

## What was built

| Layer | What | Where |
|---|---|---|
| Model | Columns for short circuit on external grids, generators, static generators, motors, lines, transformers | `perunit-model` |
| Compile | `compile_short_circuit`: the network as admittances for a fault. Lines and transformers go through the same generic models as for the power flow, with the parameters the standard prescribes. Sources become impedances to earth or sources of current. A second matrix holds the network at the equivalent frequency of method C | `perunit-compile/src/short_circuit.rs` |
| Numeric contract | `FaultProblem`: two admittance matrices, the voltage factor and the fault impedance of every row, current sources | `perunit-numeric/src/fault.rs` |
| Solve | `solve_faults`: one factorization, one solve per fault; complex systems as real ones of twice the size, so every LU backend serves | `perunit-solve/src/fault.rs` |
| Results | `res_bus_sc`; for one fault `res_line_sc`, `res_trafo_sc`, `res_trafo3w_sc` | `perunit-compile/src/short_circuit.rs` |
| Python | `perunit.calc_sc` | `python/perunit/_network.py` |

The layers hold: the solve layer sees matrices and rows and nothing of
feeders or transformers; the compile layer does not depend on the solve
layer (whoever calls both carries the numbers across).

What the element models do for a fault:

| Element | For a fault |
|---|---|
| Network feeder | `Z_Q = c Un² / S"kQ`, split by `R/X`; `c`, `S"kQ` and `R/X` of the case asked for |
| Line | series impedance only; for the lowest currents the resistance at `endtemp_degree`, 0.004 per kelvin from 20 °C |
| Two-winding transformer | short-circuit impedance, rated ratio, no magnetising branch, no vector group, no tap position; times `K_T = 0.95 c_max / (1 + 0.6 x_T)` for the highest currents |
| Three-winding transformer | the same for each pair of windings |
| Synchronous generator | `K_G (R_G + jX"d)` with `K_G = Un / (U_rG (1 + p_G)) · c_max / (1 + x"d sin φ_rG)`; for the peak current by method C the fictitious resistance 0.05, 0.07 or 0.15 `X"d` |
| Asynchronous motor | `Z_M = U_rM² / (I_LR/I_rM · S_rM)`, for the highest currents only |
| Asynchronous generator, doubly-fed generator | an impedance, by `generator_type` |
| Full-size converter | a source of the current `k` times its rated current, for the highest currents only |
| Impedance, switch with an impedance | as they are |
| Load, shunt, storage, ward | left out |

Reproduce:

```bash
cargo xtask check
```

```bash
cargo xtask python
```

## Where perunit differs from pandapower, on purpose

1. **Two generators at one bus each have their own `K_G`.** pandapower
   applies the factor of the last generator of a bus to all of them. In the
   test network the current differs by 0.4 %.
2. **Method C scales the reactance of every source by itself.** At a bus
   with a generator pandapower's second matrix keeps the generator alone,
   with its fictitious resistance, and drops what else is connected there;
   at other buses it scales the sum of what is connected. The initial
   current is the same; the peak current differed by up to 20 % in a test
   with a generator at the bus of a feeder.
3. **Ward and extended ward equivalents are left out**, as loads and
   shunts are: the standard neglects passive shunt admittances in the
   positive-sequence system. pandapower adds their `pz_mw` and `qz_mvar`,
   the reactive part with the sign of a capacitor where the power flow has
   an inductor.
4. **The factor `m` of the thermal current uses the network's frequency.**
   pandapower's is that of 50 Hz whatever the network's is.
5. **An impedance element that differs by direction** has both of its
   reactances scaled in method C; pandapower scales one.
6. **Branch results are for one fault.** For faults at several buses
   pandapower writes per branch and per column the largest value over all
   faults, so that a row mixes faults; perunit asks for one bus. Where no
   current flows pandapower writes 1e10 for the lowest currents; perunit
   writes 0.
7. **`K_T` of a two-winding transformer is that of its rated values**, as
   in pandapower, also where a characteristic gives another short-circuit
   voltage for the tap position: this one is the same as pandapower and is
   listed because it was a choice.

Refused by name where pandapower computes something or fails obscurely: a
DC line in service (pandapower stops with an internal error); a
`generator_type` it does not know; data that is missing for a source in
service.

## What it does not do

- **Unbalanced faults** (line-to-earth, line-to-line, with earth). They
  need zero-sequence data that the model does not hold: lines, the vector
  groups and earthing of transformers, neutral earthing. Earth-fault
  protection cannot be set with this.
- **Power station units** (`K_S`, `K_SO`): refused.
- **The superposition method** with the voltages of a power flow
  (`use_pre_fault_voltage`).
- **The breaking current `Ib` and the steady-state current `Ik`**, which
  pandapower does not compute either. `ip` and `Ith` are those of a fault
  far from generators: near a generator the decay of its contribution is
  not modelled, and `Ith` is then too high rather than too low.
- **Method B with `topology="auto"`**, which needs a search of all paths
  from a bus to the sources.
- **`res_ext_grid_sc`, `res_gen_sc`, `res_sgen_sc`, `res_switch_sc`**: what
  each source feeds is not written.

## Limits of the method, whatever the implementation

- **Converters.** IEC 60909-0:2016 gives a full-size converter as a source
  of a current of given size, `k` times the rated current, to be had from
  the manufacturer. It does not model fault ride-through control or the
  current limiting of a specific converter, and a grid-forming converter
  does not fit the model. In a network dominated by converters (a data
  centre with storage and PV, a microgrid in island operation) the result
  is what the standard prescribes and may be far from what flows. In
  island operation without a feeder or a synchronous machine there is no
  impedance source at all and the method has nothing to compute.
- **Lowest currents.** Converters are left out of them, as in pandapower.
  For protection that has to pick up on the lowest fault current in a
  network fed mainly by converters, this is the case that matters and the
  one the method says least about.
- **Currents of current sources add by magnitude** to that of the voltage
  source, as in pandapower: an upper bound, not a phasor sum.

## Evidence

| What | Compared with | Result |
|---|---|---|
| Feeder, lines, two transformers; highest and lowest; `ip` by three methods; `Ith`; fault impedance; 6 % tolerance | pandapower | equal, 2e-14 |
| 35 situations of sources, branches, switches, islands | pandapower | equal |
| 300 random networks, `res_bus_sc` | pandapower | no difference |
| 400 random networks, branch tables for one fault | pandapower | 338 equal, 62 on which pandapower fails |
| Network of IEC TR 60909-4 without generators, `I"k` and `ip` by method C at five buses | values from PowerFactory, as given in pandapower's test file | largest difference 9e-5 kA in 40 kA |
| The feeder alone | its own short-circuit power | exact |
| A fault's branch currents | sum to the fault current; voltage zero at the fault | to 1e-9 |

Tests: `python/tests/test_calc_sc.py`, 105 tests, 60 of the random
networks for buses and 60 for branches among them; unit tests of the
solver and of the standard's factors in the crates.

The check against PowerFactory's values is not in the test suite: the
network is written out in pandapower's test file
(`test_iec60909_4.py`, BSD-3-Clause), and taking it over is a port that
the project lead decides on. The script is kept outside the repository.

What the evidence does not cover: no result was compared with a hand
calculation from the standard itself or with its worked examples directly;
the generators' factor `K_G` and the asynchronous machines are checked
against pandapower only.

## Review

An independent reviewer has the code, the means to run it against
pandapower, and no account of it from its author. Its findings and what was
done about them are recorded here when it has reported; until then this
report is the author's own account.
