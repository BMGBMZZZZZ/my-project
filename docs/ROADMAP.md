# Roadmap

**Archived on 2026-12-01.** M0, M1, M2 and M2S are complete, each reviewed
independently, and merged into `main` (reports [M0](reports/M0.md),
[M1](reports/M1.md), [M2](reports/M2.md), [M2S](reports/M2S.md)). The
project lead accepted M2S (three-phase short-circuit currents,
[ADR-0008](adr/0008-short-circuit-before-archiving.md)) and archived the
project, as decided beforehand. M3 to M5 are not started.

To pick it up: the tables below say what each milestone was to deliver;
"Carried over" in the M2 report and "What it does not do" and "Open against
the standard" in the M2S report say what is known to be missing or
doubtful; the two prototypes in `experiments/` and
[ADR-0007](adr/0007-signature-features.md) say what M4 was to build.

Acceptance criteria are fixed; how to meet them is not. This file is updated
at the end of every working session.

## Kernel line: sequence networks and unbalanced faults

Opened 2026-12-18 (framework 9.2, stages K1 and K2), on the branch
`claude/nifty-keller-y1e5db`. Scope: steady-state phasors only.

| # | Package | State |
|---|---|---|
| S0 | ADRs: tables of perunit's own ([ADR-0010](adr/0010-extension-tables.md)); the contract for three sequence networks ([ADR-0005, amendment 4](adr/0005-numeric-contract-v1.md)) | **accepted** by the project lead, 2026-12-18 |
| S1 | Model and reader: zero-sequence columns of lines, transformers and feeders, with pandapower's names; the table `earthing`; which of its rows are in effect (`perunit_compile::earthing::earth_paths`) | **done**; a power flow and a three-phase fault are unchanged by them (test) |
| S2 | `perunit_compile::sequence::compile_sequence`: the three admittance matrices, which rows zero-sequence current can return from (earthed, through capacitances only, not at all), the angle of the vector groups per row | **done**. Positive and negative sequence equal the three-phase network entry by entry. The zero sequence is checked by hand in the unit tests, and its reading of the data against pandapower in `validation/zero_sequence_model.py`: equal to round-off for seven vector groups, with two differences (below) |
| S3 | `SequenceFaultProblem` and `FaultKind` in the contract; `perunit_solve::fault::solve_unbalanced`: sequence currents of line-to-earth, line-to-line and line-to-line-to-earth faults, the impedances seen, the columns of the three impedance matrices | **done**. Unit tests on the limits (equal sequence impedances: a three-phase fault; no way back: no current to earth; equation 9 of the standard for the current to earth). `tests/sequence_faults.rs`, from the network to the current, by hand: a 35 kV line-to-earth fault behind an earthing transformer with 50.5 ohm (0.43 kA), and the same with its disconnector open (26 A, the capacitive current) |
| S4 | Result tables in phase quantities, `res_earthing_sc`; the Python entry | **done**. `perunit_compile::sequence_results`; `perunit.calc_sc(fault="1ph" \| "2ph" \| "2ph-g")`. `res_bus_sc` has pandapower's columns, then the currents of the three lines, the current into earth and `zero_path` (0 none, 1 through capacitances only, 2 earthed). The branch tables are perunit's own: per end the currents of the three lines with the vector groups applied, `3 I0`, `I1`, `I2`; `res_earthing_sc` has the current and the voltage of every earthing. By hand in `tests/sequence_results.rs`: a line-to-earth fault behind Dyn is in two lines before it at `1/sqrt(3)`, a line-to-line fault in three at `1 : 1 : 2`; the division of an earth-fault current between resistor and cable. `python/tests/test_calc_sc_unbalanced.py`: the columns pandapower has agree with it to 1e-9 for seven vector groups, both cases, with and without fault impedance (a first comparison on one network; the random one is S5). Added after S5: the angle of every current, and `res_bus_v_sc` with the voltages of the three lines and of the three sequences at every bus; by hand in `tests/sequence_results.rs` (the sound-line voltages of a line-to-earth fault, the displaced neutral of an isolated network, the angle a directional earth-fault relay sees) |
| S5 | Against pandapower (`"1ph"`, `"2ph"`) through the Python entry; by hand and against PowerFactory where pandapower has nothing: line-to-line-to-earth, everything that depends on `earthing` | **done but for PowerFactory** ([report](reports/S.md)). 150 random networks equal pandapower at every bus (6.1e-12); the positive-sequence branch currents equal pandapower's; `"2ph-g"` equals the formulas fed with the impedances of the other faults; an earthing transformer equals pandapower's YNd transformer to an empty bus. Open: any value from outside pandapower and arithmetic; the project lead has PowerFactory |
| S6 | Capacitive earth-fault current of parts without an earthed neutral | **in S3**: the capacitances are in the zero-sequence matrix, so a line-to-earth fault in such a part is that current. `zero_path` = 1 in `res_bus_sc` marks it |
| S7 | Report | **done** ([report](reports/S.md)), with an independent review: no wrong result for consistent data; six findings fixed (among them: a phase shift that contradicts the vector group is refused; a line-to-line fault reads no zero-sequence data), four doubts about the standard recorded. Open: a third program, the text of the standard |

| S8 | Three-winding transformers and impedance elements in the zero sequence (2026-12-22, branch `claude/optimistic-brown-b78vx9`); the neutral of a winding of a three-winding transformer in `earthing` ([ADR-0010, amendment 1](adr/0010-extension-tables.md#amendment-1-accepted-2026-12-22-the-neutral-of-a-winding-of-a-three-winding-transformer)) | **done, reviewed by two reviewers; what they found is fixed or listed ([review](reports/S.md#review-of-the-addendum)); amendment 1 was accepted by the project lead on 2026-12-22** ([addendum of the report](reports/S.md#addendum-three-winding-transformers-and-impedance-elements-in-the-zero-sequence)). One rule per winding (an earthed star joins the star point to its bus, a delta joins it to earth, a star does nothing) gives all 27 combinations; pandapower has 17. Equal to pandapower at every bus for the nine vector groups it models, on a network built for it (largest relative difference measured 4.9e-15) and on 80 random networks with such transformers and impedance elements (measured 8.5e-11); the other combinations, impedances and open disconnectors at neutrals, and `"2ph-g"` by a nodal calculation in ohm, by hand in `tests/sequence_trafo3w.rs`, and against pandapower's two-winding transformer where the third winding carries nothing. `res_trafo3w_sc` for unbalanced faults. No zero-sequence magnetising impedance, as in pandapower |
| S9 | Power station units (`K_S`, `K_SO`; `K_G,S`, `K_G,SO` and the generator's voltage for a fault at the generator's bus) in three-phase and unbalanced faults, by one network per kind of fault location ([ADR-0011](adr/0011-a-network-per-fault-location.md)); the complete network of IEC TR 60909-4 (2026-12-22, branch `claude/optimistic-brown-b78vx9`) | **done, reviewed independently by two reviewers (2026-12-22 and 23), corrected, and the corrections verified by a third party (2026-12-23); ADR-0011 is proposed and awaits the project lead** ([report](reports/G.md)). Equal to pandapower where both calculate the same: three-phase and line-to-line faults at every bus, line-to-earth faults but at the generators' buses, on a network built for it and on 60 + 40 + 60 random networks with units (below 1e-8), whose unit transformers are YNd or Yd; the other vector groups (YNy, Dd, Yy, Dy, ZNd, Dyn, Yyn, YNyn, ZNyn) on one network, where an earthed star at the low-voltage side of a unit transformer is a declared difference. By hand in `tests/power_station_units.rs`. Of 138 values that pandapower's test file quotes for the network of IEC TR 60909-4 and its smaller variants, 130 are reproduced within 1e-4 kA or 1e-2 MW, among them 0.0634 and 0.0633 kA for a line-to-earth fault at the 10 kV buses behind the 100 ohm at a neutral of a three-winding transformer; the eight others are named in the report. What the quoted values are worth: the file names no source for the 88 of the complete network, and the 68 of them for three-phase and line-to-line faults are pandapower's own output, rounded or cut off to the digits quoted (66 and 2); 50 of the smaller networks are in lists named `_pf`, which is all that says they are another program's. No value is shown to be a third program's, and the technical report itself was not at hand. Ten differences from pandapower, six doubts about the standard. Open: `K_T,S`, a fault in the auxiliaries of a unit, a feeder or a motor at the bus of a unit's generator, the text of the standard; and, found when the work was closed and not fixed, that a value of a unit which is absurd by ten or more orders of magnitude and not yet refused by name (`xdss_pu` between 1e10 and 3e153 in the example) gives numbers that are not those of the formulas, as such a value does in any element and in pandapower |
| S10 | The factor `m` of the thermal equivalent current (2026-12-23, branch `claude/optimistic-brown-b78vx9`), in three-phase and unbalanced faults: it follows its formula up to a peak factor of 2, and under method B for meshed networks it is found with the factor of `R/X` at the fault, without the 1.15 | **done on 2026-12-23 by decision of the project lead ([Decisions](#decisions)); reviewed the same day by two reviewers, corrected, and the corrections verified by a third party ([M2S report](reports/M2S.md#review-of-the-differences-14-and-15)).** Declared differences 14 and 15 of the [M2S report](reports/M2S.md#where-perunit-differs-from-pandapower-on-purpose), with sizes: without resistance `Ith` is `sqrt(3) I"k` where pandapower writes `I"k`; under method B `Ith` is that of `topology="radial"` bit for bit, between 30 % below and 39 % above pandapower's for `R/X` from 0.03 to 0.5 in the table there. `ip` is unchanged. By hand in `tests/thermal_current.rs` and `python/tests/test_thermal_current.py`; the comparisons with pandapower go on in every column, with pandapower's thermal currents put right first (`python/tests/thermal_current.py`). Open: which factor the standard means for `m` under method B (row 8 of [Open against the standard](reports/M2S.md#open-against-the-standard)); in a mesh of branches with different `R/X` the thermal current of method B is too low (7 % at 0.1 s for two feeders of `R/X` 0.05 and 1), and method C, the default, is closer and too low as well (2.5 % there). And what `m` should be where the reactance at the fault is below zero, behind a series capacitor (row 9 there): "a factor above 2 is taken as 2" gives `sqrt(3) I"k` there, a convention that is neither the heat of that circuit nor a bound of it, with a step of 73 % where the reactance changes its sign |

Not in this line: the zero-sequence magnetising impedance of a
three-winding transformer; a zigzag or an auto-connected winding of one,
and an earthed zigzag at the low-voltage side of a two-winding
transformer (these are refused by name); the mutual coupling of parallel
lines; what converters feed into an unbalanced fault (stage K4).

Where the zero sequence differs from pandapower's, on purpose:

- **Missing data are an error, not a default.** pandapower takes the
  positive-sequence short-circuit voltage where `vk0_percent` is zero
  throughout, and gives every generator the admittance `1 / (1e3 + 1e3j)`.
  perunit names the element and the column; a generator without a row in
  `earthing` has an isolated neutral.
  *Measured on 2026-12-23: that admittance is per unit on 1 MVA and the
  nominal voltage of the bus, an impedance of `Un² · 1000 (1 + j)` ohm
  to earth (400 kilohm (1 + j) at 20 kV), and it is not there where a
  feeder is at the generator's bus ([G report](reports/G.md)).*
- **A part of the network without any path to earth has no rows** in the
  zero-sequence matrix. pandapower keeps it connected through branches of
  1e20 p.u. That can cost pandapower the result: with a three-winding
  transformer in YNyy whose 110 kV bus has nothing else in the zero
  sequence it gave 16.6 kA where 13.9 kA flow at 20 kV (S8; rounding,
  measured on one machine).
- **A three-winding transformer in any combination of earthed star, star
  and delta**, with clock numbers in its vector group if it has them, and
  with an impedance or a disconnector at the neutral of a winding through
  `earthing`. pandapower has 17 of the 27 combinations, compares the
  vector group as a string without clock numbers, and earths every
  neutral solidly.
- **The neutral impedance of a YNyn transformer** is at the high-voltage
  neutral. pandapower adds it to the short-circuit impedance and splits
  the sum by `si0_hv_partial`. One column cannot describe two neutrals;
  1 to 13 % at a bus in the check. Decided by the project lead on
  2026-12-18: at the high-voltage neutral.
- **An earthed zigzag at the high-voltage side** is referred with the
  ratio of that side; pandapower uses the ratio of the low-voltage side
  (1.3 % in the check, nothing where both sides are rated at their
  nominal voltages).
- **Open in the zero sequence, by assumption**: loads, shunts, motors,
  static generators, ward equivalents. pandapower does the same.
- **The branch tables of an unbalanced fault are perunit's own.**
  pandapower writes one current per end: the fault's current by the
  ratio, which behind a delta winding is the current of no line (for a
  line-to-earth fault behind Dyn it writes `I k`, where two lines carry
  `I k / sqrt(3)` and the third nothing; `k` the ratio). perunit writes
  the three lines.
- **`ip_ka` and `ith_ka` of a line-to-earth fault** are written, with the
  factors of the three-phase fault; pandapower leaves them NaN at the
  bus. That the standard allows the factor of the three-phase fault for
  unbalanced faults is from memory of clause 8, not yet checked against
  the text. *Since 2026-12-23 `ith_ka` of every kind of fault has the
  factor `m` of row S10: continuous up to a factor of 2, and under
  method B that of `R/X` at the fault.*
- **`fault="2ph-g"`** is not in pandapower.
- **A `shift_degree` that contradicts `vector_group`** is refused for an
  unbalanced fault; pandapower reads neither for it. The currents of the
  lines behind a transformer follow the angle.

## Main line

| | Milestone | Acceptance | Status |
|---|---|---|---|
| M0 | Foundation: repository, CI, docs, ADRs, conformance and benchmark framework | one command runs every check | **done** ([report](reports/M0.md)) |
| M1 | Trustworthy power flow: pandapower JSON import, basic elements, Newton-Raphson | standard cases agree with pandapower | **done** ([report](reports/M1.md)): the six transmission cases agree with pandapower from the network to the result tables, largest difference of any column 3e-9; reviewed independently, findings fixed |
| M2 | Real networks: switches, bus merging, multiple islands, FDPF and DC | pandapower's network library passes as a regression suite | **work done and reviewed, awaiting the project lead** ([report](reports/M2.md)): 56 of 57 library networks equal pandapower; the one left is one pandapower does not solve either |
| M2S | Three-phase short-circuit currents, IEC 60909-0:2016 ([ADR-0008](adr/0008-short-circuit-before-archiving.md)) | equal to `pandapower.shortcircuit.calc_sc` on networks built for it and on random networks | **done and accepted** ([report](reports/M2S.md), [plan](#m2s-plan-and-state)); the project is archived |
| M3 | Batch engine: time series, N-1, scenarios; factorization reuse, warm start, parallelism | a public, reproducible performance benchmark | |
| M4 | Signature features: one or two directions taken deep | can be demonstrated, reproduced and compared | |
| M5 | Release and ecosystem: PyPI, docs site, tutorials; state estimation, short circuit, OPF as needed | `pip install` and go | |

### M0: what exists

- [x] Cargo workspace, one crate per layer ([ADR-0001](adr/0001-layered-architecture.md)); `cargo xtask check`
- [x] CI workflow: format, lints, tests on Linux, macOS and Windows, docs, wasm build, KLU feature, Python wheel, reference drift, licences, MSRV, benchmark artifact. Every step run by hand on Linux; for the runs on GitHub see the M0 report
- [x] pandapower reference for seven networks and its generator ([ADR-0003](adr/0003-conformance-strategy.md))
- [x] Solve layer: Newton-Raphson kernel, `SparseLu` trait, faer backend, optional KLU backend ([ADR-0002](adr/0002-linear-solver.md)); agrees with pandapower on all seven networks
- [x] Feasibility: faer sparse LU performance ([experiment](../experiments/faer-sparse-lu/README.md)); kernel on wasm32 in Node and Chromium ([experiment](../experiments/wasm-smoke/README.md))
- [x] Python package skeleton with a kernel-level entry point; kernel comparison against pandapower and lightsim2grid
- [x] Pushed to `BMGBMZZZZZ/my-project`, branch `m0-foundation`
- [x] CI green on GitHub: all nine jobs, on the second run (see the M0 report)

### M1: what was planned, and done

Goal: `perunit.runpp(net)` gives the same `res_*` tables as pandapower on the
six transmission reference cases (case9 to case1354pegase).

| # | Work package | Layer | Done when |
|---|---|---|---|
| 1 | ~~ADR-0004: data layout of the model layer~~ **done**: struct-of-arrays tables that mirror pandapower's ([ADR-0004](adr/0004-model-data-layout.md)) | model | accepted |
| 2 | ~~pandapower JSON reader~~ **done**: format 3.x; unknown tables and columns tolerated and listed, element tables that are not modelled reported by name with their rows in service | API | all seven `net.json` files load with the row counts pandapower recorded; `LoadReport::check_supported` is an error that names `switch (322 rows)` for `mv_oberrhein` |
| 3 | ~~Tables for bus, line, trafo, load, sgen, gen, ext_grid, shunt~~ **done** | model | the columns are checked against pandapower's values on three networks here; the full check of every value that is used is the compile-level conformance of package 4. A round trip through a writer is not part of M1 (see ADR-0004) |
| 4 | ~~Element models in per-unit~~ **done**, aligned with pandapower: line pi model with `parallel` and `df`; transformer T model with ratio tap changer, tap side, phase shift; shunt; `gen` and `ext_grid` bus types and setpoints | compile | **compile-level conformance**: our Ybus and Sbus equal pandapower's (`kernel.json`) entry by entry, to 1e-10, on the six cases |
| 5 | ~~Start vector that carries transformer phase shifts~~ **done**: `DcProblem` in the contract, `solve_dc` in the solve layer | compile, solve | same start vector as `kernel.json`, to 1e-10 |
| 6 | ~~Result tables~~ **done**: `res_bus`, `res_line`, `res_trafo`, `res_ext_grid`, `res_gen`, `res_load`, `res_sgen`, `res_shunt` | compile, API | **end-to-end conformance** against `results.json`: voltages within 1e-6 p.u. and 1e-4 degree; flows and losses within tolerances to be fixed in the M1 report |
| 7 | ~~`perunit.runpp(net)`~~ **done**: read a live pandapower network, write `net.res_*` | API | the three-line quick start in the README runs; pytest compares with `pandapower.runpp` live |
| 8 | ~~Numeric contract v1~~ **done** ([ADR-0005](adr/0005-numeric-contract-v1.md)): what the M1 element set needs, frozen; what is not in it yet, and when | contract | ADR |
| 9 | ~~`docs/reports/M1.md`~~ **done** | | written |
| 10 | ~~Provenance in the compile output~~ **done for M1's elements**: for every row and branch entry of the numeric problem the user elements behind it, and for everything left out, what and why (asked for by the [diagnostics prototype](../experiments/diagnostics/README.md#what-it-means-for-the-engine)) | compile, contract | the result tables of package 6 are written through it; a test names the elements behind a given row |

Not in M1: switches and auxiliary buses (so `mv_oberrhein` stays a
kernel-level case until M2), three-winding transformers, reactive limits,
voltage-dependent loads, anything asymmetric.

Risks known today:

- The transformer model is where pandapower compatibility is usually lost: T
  versus pi equivalent, on which side the tap acts, `tap_changer_type`,
  `vkr_percent` and `pfe_kw` conventions. Work package 4 isolates it with the
  compile-level comparison before any solve is involved.
- pandapower's JSON is not specified anywhere but in its code and changes with
  format versions. The reader pins the versions it accepts and says so.
- pandapower's library copies of MATPOWER cases are not a reference for a
  MATPOWER reader: of 24 compared with the originals, 7 have their tap
  changers at the other bus, and in 3 the line charging of branches between
  voltage levels acts as an inductance because the sign of `i0_percent` is
  not applied; 2 more differ for a reason not identified
  ([table](../experiments/diagnostics/results/upstream_cases.md)). Both
  causes are known upstream (e2nIEE/pandapower#3185, #3110). The
  conformance reference of M0 is unaffected, since it compares on pandapower's
  own data. A MATPOWER reader is checked against MATPOWER's model;
  `experiments/diagnostics/upstream_cases.py` has an independent
  implementation of it.
- ~~The kernel has no step control.~~ Since M2 it has, and a continuation
  in the load level that tells a failed iteration from a missing solution
  as far as a path can; `case11_iwamoto` stays unsolved, at 99.8 % of its
  injections.
- Whatever a diagnosis is to cover has to be in the numeric contract. The
  diagnostics prototype had to withhold its solver evidence wherever
  pandapower models something inside its iteration (voltage-dependent loads,
  SVC, reactive limits); ADR-0005 says for each of these that it is not in
  version 1, and which milestone brings it in.

### M2S: plan and state

Decided 2026-12-01: short circuit now, then the archive. Work is on
`m2s-short-circuit`, from `main`.

| # | Package | State |
|---|---|---|
| 1 | Model and reader: the columns short circuit needs (`s_sc_max_mva`, `rx_max`, `xdss_pu`, `k`, `lrc_pu`, `endtemp_degree`, ...); networks built for the purpose, with pandapower's results |**done** |
| 2 | Compile: the network as admittances for a fault, with voltage factors, the correction factors `K_T` and `K_G`, and what feeds the fault as an impedance or as a current |**done** (`compile_short_circuit`); power station units refused (calculated since 2026-12-22: S9 above) |
| 3 | Solve: a complex solve on the real LU backends; equivalent impedance and `I"k` at every bus; `perunit.calc_sc` writing `res_bus_sc` |**done** (`solve_faults`, `perunit.calc_sc`) |
| 4 | `ip` (method C, radial, method B without the search for paths) and `Ith` |**done**; method B with `topology="auto"` refused. `Ith` since 2026-12-23: S10 above |
| 5 | Converters as current sources; asynchronous machines; the minimum case |**done** |
| 6 | Branch results for a fault (`res_line_sc`, `res_trafo_sc`, ...) |**done** for a fault at one bus: `res_line_sc`, `res_trafo_sc`, `res_trafo3w_sc` |
| 7 | Random networks against pandapower, in the test suite; a worked example of IEC TR 60909-4 if its data can be had |**done**: 60 + 60 random networks in the test suite (300 and 400 outside it). The network of IEC TR 60909-4 without generators agrees with PowerFactory's values (*2026-12-23: with the values of lists that pandapower's test file names `ikss_pf` and `ip_pf`; the file does not say what `pf` stands for, and pandapower gives the same values, rounded or cut off to the digits quoted: [G report](reports/G.md#where-the-quoted-values-come-from)*); ported by decision of the project lead (`python/tests/test_iec60909_4.py`, with pandapower's licence beside it). The complete network since 2026-12-22: S9 above |
| 8 | Report `docs/reports/M2S.md`; README and roadmap for the archive |**done**: [report](reports/M2S.md), reviewed; README and roadmap say that the project is archived |

### M2: plan and state

Acceptance: pandapower's network library as a regression suite
(`python benches/python/library_sweep.py`): no network different, none
refused except on purpose.

| # | Work package | State |
|---|---|---|
| 0 | Element models generic over the number type ([ADR-0006](adr/0006-generic-element-models.md)) | **done** |
| 1 | Switches: buses joined by closed bus-bus switches share a row; an open switch at a line or transformer leaves that end open; `res_switch` | **done** |
| 2 | Islands: what no branch joins to a reference takes no part, as in pandapower (no voltage, no power), instead of an error | **done** |
| 3 | `mv_oberrhein` at all three conformance levels; the library sweep as a script | **done**: 3e-11 end to end |
| 4 | Three-winding transformers, impedances, wards and extended wards | **done**: `example_multivoltage` equals pandapower to 7e-9 and is a reference case of the reader and end-to-end levels; a three-winding transformer keeps the sides whose buses are in service, as in pandapower. Refused by name: a tap changer at the star point, a switch at a three-winding transformer |
| 5 | Storage, motors, DC lines; voltage-dependent loads | **done**. The numeric contract gained the constant-current injection ([ADR-0005, amendment](adr/0005-numeric-contract-v1.md#amendments)). pandapower applies the shares of loads per bus, to everything of constant power there; perunit applies them per load by default and reproduces pandapower with `voltage_dependent_loads="pandapower"` |
| 6a | Reactive limits (`enforce_q_lims`) | **done**, in the controller layer (`perunit_control::solve_with_reactive_limits`): a voltage-controlled row whose machines would exceed their limits gives up its voltage; the numeric contract did not have to grow. As in pandapower, static generators are held within their limits too, and a row does not take its voltage back. With limits enforced, 54 of 57 library networks equal pandapower (`library_sweep.py --enforce-q-lims`); the other three are ones pandapower does not solve then. Not modelled, refused: capability curves |
| 6b | Tap changers that shift the angle; a second tap changer; characteristic tables | **done**: `"Ratio"` and `"Symmetrical"` add a voltage per step at the angle `tap_step_degree`, `"Ideal"` turns the angle only; `tap2_*`; `trafo_characteristic_table` for two- and three-winding transformers, `shunt_characteristic_table`. The models stay generic over the number type (ADR-0006). A position without a row in its table is an error that names the element; pandapower then computes with a ratio of 1 and a shift of 1 degree, or stops. Still refused: a tap changer at a star point |
| 7 | Switches with an impedance (`z_ohm`) | **done**: a closed bus-bus switch with an impedance is a branch, twice as much resistance as reactance, as in pandapower; `res_switch` carries its flows |
| 8 | Fast-decoupled and DC power flow | **done**. `perunit.rundcpp(net)`: all 57 library networks equal `pandapower.rundcpp` (`library_sweep.py --dc`). `runpp(algorithm="fdxb" or "fdbx")`: a solver in the solve layer steered by two constant matrices the compile layer builds (`DecoupledMatrices` joins the numeric contract); it reaches Newton's result on the reference cases in 9 to 19 iterations, and does not converge on four small networks on which pandapower's does not either (the M2 report lists them; before the review this said two). Reactive limits are enforced with Newton's method only |
| 9 | A damped Newton step and a continuation in the load level | **done**, with a sober result. `NewtonSolver::solve_damped` halves a step that does not bring the mismatch down; `solve_by_continuation` raises all injections from nothing, each level from the solution before. In Python: `algorithm="nr_damped"`, `init="continuation"`. **The damped iteration solved nothing that the plain one did not** in 48 trials (12 networks, loads scaled, flat starts); it stops where the plain one wanders, which is its use. **The continuation** found the solution of case1888rte from a flat start, where both iterations fail, and for a network without a solution it says how far one was found (`solved up to 46.0 % of the scheduled injections`). `case11_iwamoto` is not solved: the continuation reaches 99.8 % of its injections, which suggests the case has no solution at full load; pandapower's `nr` and `iwamoto_nr` do not solve it either. The level is where this path ends, not a proof that nothing lies beyond |
| 10 | A MATPOWER reader, checked against MATPOWER's model | **done** (`perunit_io::matpower`, `examples/matpower.rs`). A branch without ratio or shift between buses of one voltage becomes a line; any other becomes an impedance element that holds the branch's four admittances exactly, so that what is compiled is MATPOWER's model. A test compares the admittance matrix of a case written for it with MATPOWER's formulas, entry by entry. On 24 case files of MATPOWER, from 4 to 9 241 buses, the voltages agree with an independent implementation of MATPOWER's model (`experiments/diagnostics/upstream_cases.py`) to 5e-10 p.u. and 7e-8 degrees (a reviewer's own implementation measured 6.2e-8 on case2848rte). Bus types are worked out as MATPOWER's `bustypes` does; a ratio of exactly 1 is no ratio. A file that computes its data with statements (`case33bw`) is refused with the reason. Not read: costs, DC lines (reported). The case files themselves are not in the repository; no Python entry point yet |
| 11 | `docs/reports/M2.md`; decision on the signature features | **done**: [report](reports/M2.md); directions 2 and 4 chosen ([ADR-0007](adr/0007-signature-features.md)) |

The sweep on 2026-11-30, pandapower 3.5.6, 57 networks (every constructor of
`pandapower.networks` that returns a balanced network, with the variants
listed in the script; the seven largest MATPOWER cases are left out for
time): **56 equal** to 1e-6 in every column of sixteen result tables
(largest difference 8e-8), **1 that pandapower itself does not solve**
(`case11_iwamoto`), none refused, none different. The library has few of
the rarer elements, so each of them is also compared on networks built for
the purpose (`python/tests/test_runpp.py`).

What the first three packages changed in behaviour: a network with
unsupplied buses was an error in M1 and is solved now, those buses holding
NaN; `res_bus` adds up the results of the elements at each bus, so that
buses joined by a switch each show their own.

Behaviour of pandapower found in M2. The second and third are reproduced;
for the first the default is the physical reading:

- **Voltage-dependent loads act per bus.** The shares of the loads at a bus
  are averaged without regard to their size, and the average applies to
  everything of constant power at the bus: a static generator, a storage or
  a motor next to such a load follows the voltage with it. The powers
  pandapower then writes for generators and external grids are those for
  the demand at rated voltage, so its tables do not add up where such loads
  sit at a generator's bus. **Decided by the project lead on 2026-11-30:
  here perunit does not follow pandapower by default.** Each load follows
  its own shares, nothing else does, and the tables add up
  (`voltage_dependent_loads="per_load"`, the default);
  `voltage_dependent_loads="pandapower"` reproduces pandapower and is what
  the conformance tests use. Not reported upstream.
- **`res_bus` leaves out the ends of DC lines.**
- **A DC run leaves the reactive power of an earlier AC run in the result
  tables.** perunit writes NaN there; this is the one place where its DC
  tables differ from pandapower's, and only on a network that carries old
  results.
- **Where a slack generator shares a bus with external grids**, the split
  of the active power between them in an AC run depends on the start, as
  with different slack weights (M1 report): pandapower adds the losses, by
  weight, to an equal split of the DC result. perunit splits by weight. In a
  DC run both split equally. The sum is the same.
- **A three-winding transformer with one bus out of service keeps its other
  two sides.**

### Carried over from M1

- ~~Switches, bus fusion, more than one island, `mv_oberrhein` end to end.~~
  Done in M2, packages 1 to 3.
- `net.user_pf_options`: refused by name. Everything else of this list
  (voltage-dependent loads, reactive limits, three-winding transformers,
  phase-shifting tap changers, characteristic tables, a second tap
  changer): done in M2.
- A damped Newton step and a continuation in the load level in the solve
  layer.
- A MATPOWER reader, checked against MATPOWER's model.
- ~~An independent review of the M1 code~~ **done 2026-11-30**: three
  reviewers, 14 groups of findings, all reproduced, fixed or listed as left
  on purpose in the M1 report.
- A notice when a network carries a negative `i0_percent` (proposed, not
  decided).

### Carried over from M0

- A refactorization path for the pure-Rust LU backend (ADR-0002, decision 4): M3.
- Jacobian assembly is not optimised (about 0.1 ms per iteration on 1 354
  buses, a tenth of the faer factorization, half of a KLU refactorization): M3.
- Wheels for all platforms through `maturin-action`; today CI builds one Linux
  wheel: M5.
- The KLU feature is refused on Windows (ADR-0002); lifting that needs a fix
  in, or a replacement for, the `klu_sys` bindings.
- Independent review covered the Newton kernel and CI. Still to be reviewed:
  LU backends and the KLU FFI, the Python binding, the reference generator,
  the factual claims in the docs, benchmark methodology, the crate structure.
- A reference tolerance that scales with the size of the injections, so that
  networks with a higher round-off floor can join the reference set: M2.
- A third-party notices file for the crates linked into the wheel: before the
  first wheel is published (M5).
- Packaging for crates.io: the facade is the workspace's root package, so what goes into its crate file has to be listed explicitly: M5.
- No demo recording or benchmark chart in the README yet; both need M1.

## Exploration line

Runs alongside the main line.

- **Prototype sprints (M0 to M2):** at most one week per direction, in
  `experiments/`, each ending in a written conclusion.
- **Decision point (end of M2):** one or two signature features are chosen on
  the evidence from the prototypes, recorded as an ADR, and built in M4.
- **Everything else stays** in `experiments/` with its conclusion. A negative
  result is a result.

Each direction is judged on four questions: whose problem does it solve, what
already exists, can it be shown, can it be built now.

| # | Direction | Layer | Status | Where existing work stands (survey of 2026-11-29, see the M0 report for sources and caveats) |
|---|---|---|---|---|
| 1 | Browser as the lab: drop a pandapower file on a page, compute locally | API | feasibility done: kernel runs in Chromium | tellegen already does in-browser AC power flow with local files; not a differentiator on its own |
| 2 | Explainable diagnostics: data check-up before solving, localisation of non-convergence, compiler-style and JSON output | model, solve | **prototype done 2026-11-30**: [write-up](../experiments/diagnostics/README.md). On 424 distinct injected faults the first finding names the changed row in 74 % (`pandapower.diagnostic`, scored the same way: 50 %); 93 % against 50 % where `runpp` raises or returns implausible results, 39 % against 51 % where the result looks normal. No message of 248 exceptions raised by `runpp` contains the element. Two earlier runs gave 85 %; an unseen test set and an independent review corrected the rules and the scoring. A candidate for M4, with the claim narrowed to failures that show; asks for provenance in the compile layer from M1 on | pandapower's `diagnostic` runs 22 checks, mostly static or "does it converge if I change X", and is good at values that are invalid on their own; powerio has coded diagnostics for reading and converting files. No open-source solver was found that localises a failed solve and proposes fixes |
| 3 | Reuse across topology changes: one sparsity pattern for all switch states | compile | idea | fixed-pattern outage handling is common (RustPower, gridoxide, lightsim2grid); a superset pattern across bus splits and merges was not found |
| 4 | Differentiable power flow: adjoint sensitivities from the Jacobian's factors, as a PyTorch / JAX operator | solve | **prototype done 2026-11-30**: [write-up](../experiments/differentiable/README.md). Gradients with respect to 29 columns of pandapower's tables by one transposed solve; 1 475 of 1 508 comparisons with a reliable finite difference of `pandapower.runpp` agree to 1e-4; 22 ms for all 17 199 parameters of a 1 354-bus network; three uses checked against pandapower. Limits: nothing discrete, no batch, no GPU. The solve layer has what it needs; the compile layer would need element models written generically over the number type | adjoint sensitivities with LU reuse ship in gridoxide and tellegen; what was not found is gradients with respect to pandapower-level parameters, through full element models, as a framework operator |
| 5 | Ten thousand scenarios: PTDF / LODF, low-rank AC updates, screening | batch | idea | crowded: lightsim2grid, RustPower and gridoxide publish numbers; any claim needs those baselines |
| 6 | Controls inside Newton: reactive limits and regulation (taps, inverter Volt-VAR) in the iteration, not around it | controller | **approved for a prototype 2026-11-29**; needs reactive limits and tap changers to exist first (M2) | PowSyBl Open Load Flow is the reference; in the Rust and pandapower space only outer loops and bus-type switching were found |

Open to additions: an agent-facing interface (MCP), GPU batches, three-phase
unbalanced networks, hybrid AC/DC.

## Decisions

Taken by the project lead on 2026-11-29:

- M0 goes to the `m0-foundation` branch; `main` is merged by the project lead.
- Licence: `MIT OR Apache-2.0`, as in the project brief.
- Prototype order: direction 2 first, direction 4 after M1; direction 6 is
  approved as a further prototype.

Taken by the project lead on 2026-11-30:

- The sign of `i0_percent`: first (2026-11-30) read as pandapower does by
  default, the capacitive reading as an option ([M1 report](reports/M1.md));
  **since 2026-12-01 the other way round**: a negative value is a
  capacitance by default, `negative_i0="pandapower"`
  (`NoLoadCurrent::Magnitude`) reproduces pandapower. With
  voltage-dependent loads this makes two places where the default follows
  the physics; `CompileOptions::pandapower()` sets both to pandapower's
  reading, and the conformance tests and the library sweep use it.
- **Signature features** (2026-12-01,
  [ADR-0007](adr/0007-signature-features.md)): directions 2 (diagnostics)
  and 4 (sensitivities), for M4, direction 2 first. Direction 6 is not
  chosen.
- **After M2S** (2026-12-01): `K_T` for the lowest currents is an option
  (`kt_at_min`, off by default as in pandapower), since what the standard
  says could not be checked; the network of IEC TR 60909-4 is ported from
  pandapower's tests; M2S is accepted and the project archived.
- An independent review of the M2 code before it is merged (2026-12-01):
  **done** the same day, 39 findings, fixed or listed as differences
  ([M2 report, Review](reports/M2.md#review)). Decided after it (2026-12-01): a
  comparison with pandapower on random networks becomes part of the test
  suite in M3; the differences 9 to 16 of the M2 report stay declared and
  are not reproduced.
- The table of pandapower's library networks against the MATPOWER originals
  is not passed on to pandapower's maintainers for now.
- Order of work: an independent review of the M1 code (done), then the
  prototype of direction 4 (done).
- Element models are written once, over any number type, so that they can
  be differentiated without a second implementation
  ([ADR-0006](adr/0006-generic-element-models.md)). Applied to the models
  of M1 on the branch `m2-generic-elements`; the rule for every model M2
  adds.

Taken by the project lead on 2026-12-23, on the factor `m` of the thermal
equivalent current `Ith = I"k sqrt(m + n)`, each in answer to a question
that showed the sizes ([M2S report](reports/M2S.md#decided-by-the-project-lead-2026-12-23)):

- **`m` is continuous** ("改为连续公式"): the formula is followed up to a
  peak factor of 2, where pandapower 3.5.6 and perunit until then wrote
  `m = 0` above 1.99.
- **Under method B for meshed networks `m` is found with the peak factor
  without the 1.15** ("不含 1.15 的峰值系数"): with the factor of `R/X` at
  the fault.

What follows from them is the orchestrator's reading, which the project
lead has not confirmed point by point: the limits of method B (1.8
and 2.0) are not applied to that factor either; `ip` is unchanged;
`ith_ka` of method B is that of `topology="radial"` bit for bit; a factor
above 2 is taken as 2; the factor that a doubly-fed machine gives its bus
is used for `ip` and `m` in every method; `m` stays that of the network's
frequency; unbalanced faults take the factors of the three-phase fault
for `m` too. No option was added and no ADR written: one function holds
the decision. Row S10 above.

Still open:

1. Project name. `perunit` is a working name, free on crates.io and PyPI on
   2026-11-29; the GitHub repository is called `my-project`. Renaming either
   is mechanical now and gets more expensive with every published artifact.
2. Language of `docs/`: English today; a Chinese mirror is possible.
3. The copyright line in `LICENSE-MIT` reads "B and the perunit contributors",
   carrying over the name from the repository's initial `LICENSE`. Reword as
   you see fit.
4. [ADR-0011](adr/0011-a-network-per-fault-location.md), a network per kind
   of fault location for power station units: proposed with S9 on
   2026-12-22 and in use on the branch; it awaits the project lead.
5. Values that are absurd by ten or more orders of magnitude give numbers
   that are not those of the formulas, in any element and in pandapower
   too (found on 2026-12-23,
   [G report](reports/G.md#absurd-values-of-a-unit)). Three ways: leave it
   as documented, which is the state; bound the correction factor of a
   power station unit from below; or guard every calculation (refuse a
   result that is not finite, estimate the digits the solution has left),
   which touches the solve layer or the numeric contract and needs an ADR.
6. Which factor the standard means for `m` under method B. Decided on
   2026-12-23 without its text: the factor of `R/X` at the fault. The
   other reading, 1.15 times it with the limits of the method and `m`
   continuous, gives a higher thermal current (table under difference 15
   of the [M2S report](reports/M2S.md#where-perunit-differs-from-pandapower-on-purpose)).
   An option that selects it could be added; none was. Neither reading
   is on the safe side in a mesh whose branches differ in `R/X` (second
   table there).
7. What `m` is where the reactance at the fault is below zero with a
   positive resistance (a series capacitor that outweighs the reactance
   in front of it). By the reading of the decisions of 2026-12-23 the
   factor, which is above 2 there, is taken as 2, and `Ith` is
   `sqrt(3) I"k`: a convention, not the heat of that circuit and no bound
   of it, and with a step of 73 % at `X = 0` (difference 14 of the
   M2S report, with the circuit worked out). The alternatives: the factor
   1.02 of a circuit without reactance for every reactance at or below
   zero, which removes the step and is nearer the circuit for a capacitor
   that just outweighs the reactance; or to refuse `ith` at such a bus.
   Found by the review of 2026-12-23; not decided.
