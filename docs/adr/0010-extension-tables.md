# ADR-0010: Tables of perunit's own, beside pandapower's

- Status: Accepted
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
| `element_type`, `element` | `"bus"`: an earthing transformer at that bus. `"gen"`: the neutral of that generator |
| `r0_ohm`, `x0_ohm` | zero-sequence impedance per phase, of the earthing transformer or of the generator itself |
| `rn_ohm`, `xn_ohm` | impedance between the neutral and earth |
| `closed` | the disconnector: the switching state, which an interlock may change with the mode of operation |
| `in_service` | whether it is in service |

A row in effect is a path for zero-sequence current of `Z0 + 3 ZN` per
phase at its bus, and nothing else
(`perunit_compile::earthing::earth_paths`).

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
  too: `vector_group`, `vk0_hv_percent`, `vkr0_hv_percent` and the same
  for `mv` and `lv`. They are read since 2026-12-22, from pandapower's
  columns and with pandapower's meaning. What pandapower has no column
  for, an impedance or a disconnector between the neutral of one of
  their windings and earth, is the subject of
  [amendment 1](#amendment-1-accepted-2026-12-22-the-neutral-of-a-winding-of-a-three-winding-transformer).

## Amendment 1 (accepted 2026-12-22): the neutral of a winding of a three-winding transformer

- Status: Accepted by the project lead, 2026-12-22 (proposed the same day)
- Report: [S, addendum](../reports/S.md#addendum-three-winding-transformers-and-impedance-elements-in-the-zero-sequence)

### Context

A two-winding transformer has `trafo.rn_ohm`, `xn_ohm` for what lies
between its earthed neutral and earth. `trafo3w` has no such column in
pandapower 3.5.6: `vector_group` says which windings are earthed stars,
and each of them is earthed solidly
(`pd2ppc_zero.py`, `_add_trafo3w_sc_impedance_zero`). A reactor or a
resistor at a neutral, and a neutral disconnector that is open, cannot be
said.

It decides currents by orders of magnitude. The test network of
IEC TR 60909-4, as pandapower's test suite holds it, has a transformer in
`"Yynd"`, 115/10.5/10.5 kV, with the remark that a reactor of 100 ohm is
at its neutral, and 0.0634 kA as the expected line-to-earth current at
its 10 kV bus; that test is skipped there. `sqrt(3) * 1.1 * 10 kV / 300 ohm`
is 0.0635 kA. A transformer of that kind in a network of our own
(`tests/sequence_trafo3w.rs`) has 0.063 kA with the reactor and more than
a hundred times that with the neutral bolted to earth.

By the rules above this is data pandapower has no place for, so it
belongs in a table of perunit's own, and by "one ADR per table, or an
amendment here" the place to say so is this one.

### Options

1. **Rows of `earthing`** with `element_type = "trafo3w"` and a new column
   `side` (`"hv"`, `"mv"`, `"lv"`) that names the winding. This is the
   form pandapower itself uses where a row refers to one side of an
   element (`measurement.side`).
2. **Three more values of `element_type`**: `"trafo3w_hv"`, `"trafo3w_mv"`,
   `"trafo3w_lv"`. No new column; the side is then read out of a string,
   and `element_type` no longer names a table.
3. **Columns on `trafo3w`** (`rn_hv_ohm`, ...). That is a column on one of
   pandapower's tables, which the rules above keep free of perunit's
   names, and it has no place for a disconnector.

### Decision

Option 1. `earthing` gains the column `side`, a string, empty for the two
kinds of row it had. A row with `element_type = "trafo3w"` means:

| Column | Meaning for such a row |
|---|---|
| `element`, `side` | the three-winding transformer, and its winding: `"hv"`, `"mv"` or `"lv"` |
| `rn_ohm`, `xn_ohm` | the impedance between the neutral of that winding and earth, in ohm at that winding. The zero-sequence branch of the winding has three times it in series; `K_T` does not apply to it |
| `r0_ohm`, `x0_ohm` | have to be zero or empty: the impedance of the winding itself is in `vk0_hv_percent` and the like |
| `closed` | `false`: the neutral is open, and the winding is a star with an isolated neutral |
| `in_service` | `false`: the row is as if it were not there, and the neutral is earthed as `vector_group` says |

Unlike the other two kinds, such a row is no path of its own: it changes
the branch of a winding that `vector_group` earths. So:

- **The vector group stays pandapower's.** The row has to name a winding
  that is an earthed star (`YN`, `yn`). A row for a delta or for a star
  with an isolated neutral is refused: earthing a winding is said in
  `vector_group`, where pandapower reads it, and not here.
- **When a row is checked.** `element` and `side` are checked for every
  row, in service or not, whenever the table is read: for `"1ph"` and
  `"2ph-g"`. Against the vector group a row is checked only where the
  zero sequence of its transformer is compiled: the row in service, the
  transformer in service, the same two kinds of fault. A row at a delta
  of a transformer that is out of service is therefore accepted. A
  three-phase fault, `"2ph"` and a power flow read none of the table.
- **Without a row nothing changes**: the neutral is earthed solidly, as in
  pandapower.
- Refused by name, with row and column: a transformer that does not
  exist, a `side` that is none of the three, `r0_ohm` or `x0_ohm` other
  than zero, a second row in service for the same winding, a `side` in a
  row for a bus or a generator.
- `res_earthing_sc` has the row like any other: the current through the
  neutral into earth, three times the zero-sequence current of the
  winding, and the voltage across the impedance.

The fallback, option 2, was not needed: the `table!` macro and the reader
take a further string column as they take any other.

### Evidence

- `cargo test -p perunit-compile earthing`: what the rows mean, and every
  refusal.
- `cargo test -p perunit-compile zero_sequence_data_of_three_winding`:
  with such rows, and with all zero-sequence columns of three-winding
  transformers and impedance elements filled, the power-flow problem and
  the three-phase fault problem of a network are equal, field by field,
  to those without. `python/tests/test_calc_sc_trafo3w.py` holds the same
  for the result tables of `runpp` and of a three-phase `calc_sc`.
- `cargo test -p perunit-io zero_sequence_columns`: the column `side` is
  read from a pandapower file and not reported as unknown.
- What the rows do to the currents has no pandapower result to be
  compared with. It is checked by hand calculation
  (`tests/sequence_trafo3w.rs`; a nodal calculation in ohm in
  `python/tests/test_calc_sc_trafo3w.py`), against pandapower's
  two-winding transformer with `rn_ohm`, `xn_ohm` where the third winding
  carries nothing, and, for an open neutral, against pandapower's vector
  group with a star in place of the earthed star. The addendum of the S
  report lists it case by case.

### Consequences

- A network with such rows still loads and runs in pandapower, which
  ignores the table and earths those neutrals solidly: its line-to-earth
  currents are then not those of the network that was described.
- `earthing` now holds rows that are no path to earth of their own.
  `perunit_compile::earthing::earth_paths` skips them;
  `winding_neutrals` reads them.
- The neutral of a two-winding transformer stays in `trafo.rn_ohm`,
  `xn_ohm`, by "pandapower first". Two transformers of the same station
  then have their neutral impedances in two places. A neutral
  disconnector of a two-winding transformer still has no place; it could
  take the same form (`element_type = "trafo"`, `side`), which is not
  proposed here.

## Notes

**2026-12-23, from the [G report](../reports/G.md): two places of the
text above are not exact.** The text stands as it was accepted; this says
what was found since.

- *Context, the row "The neutral of a generator".* The admittance
  `1 / (1e3 + 1e3j)` that pandapower 3.5.6 gives a generator in the zero
  sequence is per unit on 1 MVA and the nominal voltage of the
  generator's bus, whatever `net.sn_mva` is: an impedance of
  `Un² · 1000 (1 + j)` ohm between the bus and earth with `Un` in kV,
  100 kilohm (1 + j) at 10 kV and 400 kilohm (1 + j) at 20 kV. Not every
  generator has it: there is none where a feeder (`ext_grid`) is at the
  generator's bus. Measured for the G report: given to perunit as rows
  of `earthing`, the two programs agree below 1e-9
  (`test_pandapowers_impedance_at_a_generator_in_the_zero_sequence` in
  `python/tests/test_power_station_units.py`); see "Known before and
  showing here" in the
  [G report](../reports/G.md#where-perunit-differs-from-pandapower-on-purpose)
  and the note of the same date in the [S report](../reports/S.md).
- *Decision, "Same form".* There is no `perunit.schema()`, and there was
  none when this was written. The tables and columns the reader knows
  are listed by `perunit._native.schema()`, a function of the private
  module; `earthing` is in that list (`python/tests/test_calc_sc.py`).
