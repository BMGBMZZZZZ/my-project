# ADR-0010: Tables of perunit's own, beside pandapower's

- Status: Accepted; amended 2026-12-29 (see below, to be confirmed by the
  project lead)
- Date: 2026-12-18
- Deciders: project lead

## Context

The model layer mirrors pandapower's tables: same names, same columns, same
units ([ADR-0004](0004-model-data-layout.md)). That is what makes every
result checkable against pandapower ([ADR-0003](0003-conformance-strategy.md)).

Sequence networks and unbalanced faults (framework 7.3 and 9.2, stages K1
and K2) need the connections to earth of a network. pandapower 3.5.6 holds
part of them:

| What | Where pandapower has it |
|---|---|
| Zero-sequence data of lines | `line.r0_ohm_per_km`, `x0_ohm_per_km`, `c0_nf_per_km`, `g0_us_per_km` |
| Zero-sequence data of transformers, earthed neutrals | `trafo.vector_group`, `vk0_percent`, `vkr0_percent`, `mag0_percent`, `mag0_rx`, `si0_hv_partial`; `xn_ohm`, `rn_ohm` between an earthed neutral and earth (`pd2ppc_zero.py`) |
| Zero-sequence data of a feeder | `ext_grid.x0x_max`, `r0x0_max` and the same for `min` |
| An earthing transformer on its own at a bus | nowhere |
| The neutral of a generator | nowhere: every generator is given the admittance `1 / (1e3 + 1e3j)` in the zero sequence (`pd2ppc_zero.py`) |

The first study that uses the kernel turns on the last two: its 35 kV level
is earthed through one of two zigzag earthing transformers with a neutral
resistor, switched in off grid and out when grid connected; its generators'
neutrals are a design decision (framework 7.4).

The question: where does data live that pandapower has no place for?

## Options

1. **A table of perunit's own**, read from the network like any other.
   Explicit, typed, validated; visible in `net` and in a saved file. The
   cost: no conformance test against pandapower for what it describes.
2. **A two-winding transformer with a zigzag vector group to an auxiliary
   bus**, which pandapower can compute. Conformance stays possible. The
   cost: an auxiliary bus and a transformer with made-up positive-sequence
   data in every power flow, a switching state expressed through a switch
   at that transformer, and still no place for a generator's neutral.
3. **Extra columns on pandapower's tables** (`bus.earthing_rn_ohm`, ...).
   No new table. The cost: one earthing transformer per bus at most, no
   row to switch or to report results for, and names that a later version
   of pandapower may take for something else.
4. **Options of the function call.** Nothing in the model. The cost: the
   earthing of a network is then not part of the network, and a saved file
   does not carry it.

## Decision

Option 1, with rules that keep it from becoming a second schema:

- **pandapower first.** What pandapower has a column for is read from that
  column, with pandapower's meaning. A table of perunit's own holds only
  what pandapower has no place for. So the neutral of a transformer is
  earthed by `vector_group`, `xn_ohm` and `rn_ohm`, not by a row of
  `earthing`.
- **Same form.** Such a table is a pandas `DataFrame` in `net` under a
  fixed name, with an integer index; it is defined with the same `table!`
  macro, read by the same reader and listed by `perunit.schema()`. A
  network that carries it still loads and runs in pandapower, which
  ignores it.
- **Nobody else checks it.** A column that is not one of its own is
  refused, not ignored, and so is a flag without a value: a misspelt
  `rn_ohm` makes an earth-fault current eight times as high, an empty
  `closed` made it a quarter (both found by the audit of 2026-12-29).
  `perunit.create_earthing` makes a row with the right names and types.
- **pandapower's tables keep pandapower's values.** No new value in a
  column pandapower interprets (`switch.et`, `vector_group`): a state that
  belongs to a row of such a table is a column of that table.
- **Absent means none.** Without the table nothing changes. No default
  makes something exist that the data do not name: a generator without a
  row has an isolated neutral.
- **No effect on what is checked against pandapower.** A table of
  perunit's own must not change a result that has a conformance test. A
  test holds this for each such table.
- **Evidence of its own.** What such a table adds is checked by hand
  calculation and against another program, and the report of the stage
  says which.
- **One ADR per table**, or an amendment here.

The first such table is `earthing`:

| Column | Meaning |
|---|---|
| `element_type`, `element` | `"bus"`: an earthing transformer at that bus. `"gen"`: the neutral of that generator. (`"trafo3w"`: amendment 1) |
| `vn_kv` | nominal voltage of its bus, to notice a renumbering (see Consequences); not checked if it is not given (added 2026-12-29) |
| `r0_ohm`, `x0_ohm` | zero-sequence impedance per phase, of the earthing transformer or of the generator itself. `x0_ohm` has to be given (since 2026-12-30: left out it counted as zero, and the current of an earth fault came out too high without a word, by 14.5 % for a 10 MVA generator with 1 ohm at its neutral; tables made before that hold a zero there, which for a generator is worth a warning whatever `r0_ohm` is, since no machine has none); `r0_ohm` is zero if left out |
| `rn_ohm`, `xn_ohm` | impedance between the neutral and earth |
| `closed` | the disconnector: the switching state, which an interlock may change with the mode of operation |
| `in_service` | whether it is in service |

A row in effect is a path for zero-sequence current of `Z0 + 3 ZN` per
phase at its bus, and nothing else
(`perunit_compile::earthing::read`).

## Evidence

- pandapower 3.5.6, `pandapower/pd2ppc_zero.py`: the vector groups it
  models, `xn_ohm` and `rn_ohm` at lines 149 and 283 to 289, the fixed
  admittance of generators at line 489; `pandapower/shortcircuit/calc_sc.py`
  line 108: the faults are `"3ph"`, `"2ph"` and `"1ph"`.
- `cargo test -p perunit-compile earthing`: with the table and all
  zero-sequence columns filled, the power-flow problem and the three-phase
  fault problem of a network are equal, field by field, to those without.
- `cargo test -p perunit-io earthing`: the table is read from a pandapower
  file and is reported neither as unknown nor as unsupported.

## Consequences

- **pandapower's toolbox does not carry the table along.** Functions that
  renumber buses leave `element` with the old number, and `merge_nets`
  leaves the rows of the second network with buses of the first; the
  earthing is then at another bus, and the other network has none.
  `calc_sc` refuses a row whose `vn_kv` is not that of its bus, which
  catches a move to another voltage and nothing else. The docstring of
  `perunit.create_earthing` has the lines that map `element` through the
  lookup these functions return. `select_subnet` drops the table unless
  told to keep everything else.
- An unbalanced fault that depends on a row of `earthing` has no
  pandapower result to be compared with. For the study this is the
  line-to-earth fault at 35 kV off grid, which is the one its earth-fault
  protection is set by.
- pandapower has no line-to-line-to-earth fault. That fault type is in
  the same position, with or without the table.
- The model layer is no longer "pandapower's tables and nothing else".
  `Kind::ALL` lists perunit's own tables after pandapower's.
- A later version of pandapower that gains an earthing element supersedes
  the table: perunit then reads pandapower's, and this ADR is superseded.
- Three-winding transformers have zero-sequence columns in pandapower
  too. They are read since 2026-12-29; pandapower has none for what lies
  between their neutrals and earth (amendment 1).

## Amendment 1 (2026-12-29): neutrals of three-winding transformers

Status: applied in the code, to be confirmed by the project lead.

pandapower's `trafo3w` has the zero-sequence short-circuit voltages and a
`vector_group`, and no `xn_ohm` or `rn_ohm`: a neutral that the group brings
out is earthed directly. A 110/35/10 kV transformer whose 35 kV neutral has an
arc suppression coil or a resistor, or whose 110 kV neutral is not earthed in
the present state of the network, cannot be described. By the first rule
above that is what a table of perunit's own is for.

`earthing` has rows for it:

| Column | Meaning |
|---|---|
| `element_type`, `element` | `"trafo3w"`: a neutral of that three-winding transformer |
| `side` | which one: `"hv"`, `"mv"` or `"lv"`; not for the other kinds of row |
| `rn_ohm`, `xn_ohm` | impedance between the neutral and earth, counted three times in series with that winding, without `K_T`; both zero: earthed directly |
| `closed`, `in_service` | the disconnector of the neutral; a neutral that has rows of which none is in effect is isolated |
| `r0_ohm`, `x0_ohm` | have to be zero or not given: the impedance of the winding is in `trafo3w` |

- **Without a row nothing changes**: the neutral is what the group says, as
  in pandapower. That is unlike a generator, whose neutral is isolated
  without a row, because there pandapower has no column that says otherwise.
- A row at a winding that the group gives no neutral (`y`, `d`) is refused:
  one of the two is wrong.
- Two rows in effect for one neutral are refused.
- **Two-winding transformers keep their columns.** `vector_group`, `xn_ohm`
  and `rn_ohm` of `trafo` say what lies at the neutral; an open disconnector
  there is a group without the `n`.
- Results: `res_earthing_sc` and `res_earthing_fault` have the current
  through the neutral, three times the zero-sequence current of the winding,
  and the voltage of the neutral.

Evidence: with the coils on the core, for all 27 combinations of windings, and
by hand for a resistor at 35 kV
(`python/tests/test_three_windings.py`); with tap changers in
`python/tests/test_calc_fault.py`. No second program.
