# S: unbalanced faults by sequence networks — state of the evidence

Written with package S5, 2026-12-18. This is the record of what was
compared with what; the closing report of the line (S7) is still open, as
is a comparison with PowerFactory.

## What is calculated

Line-to-earth, line-to-line and line-to-line-to-earth faults by the method
of the equivalent voltage source (IEC 60909-0:2016) from three sequence
networks, through `perunit.calc_sc(fault="1ph" | "2ph" | "2ph-g")`. Scope
and model: [roadmap](../ROADMAP.md#kernel-line-sequence-networks-and-unbalanced-faults),
[ADR-0005, amendment 4](../adr/0005-numeric-contract-v1.md),
[ADR-0010](../adr/0010-extension-tables.md).

## Evidence

All of it is in `python/tests/test_calc_sc_unbalanced.py`, `tests/sequence_results.rs`
and `tests/sequence_faults.rs`, and runs with the test suites. pandapower
is 3.5.6. Random networks are those of `python/tests/random_sequence_networks.py`:
110, 20 and 0.4 kV, a 20 kV tree with loops, one or two feeding
transformers, eleven vector groups drawn per transformer, neutral
impedances, motors, an asynchronous generator, switches, lines out of
service; fault, case, fault impedance and the method of the peak factor
drawn with the network.

| Quantity | Compared with | Networks | Result |
|---|---|---|---|
| `ikss_ka`, `rk_ohm`, `xk_ohm`, `rk0_ohm`, `xk0_ohm`, `skss_mw`, `ip_ka`, `ith_ka` at every bus, `"1ph"` and `"2ph"` | pandapower | 150 random; 56 combinations on a network built for it | equal; largest relative difference 6.5e-12 (limit of the test 1e-8) |
| Positive-sequence current at both ends of every line and transformer | pandapower's branch currents, which are that current times 3 (`"1ph"`) or sqrt(3) (`"2ph"`) | 49 of 60 random (pandapower fails on 11) | equal to 1e-8 |
| Currents of the three lines and `3 I0` in branches; phase shift of vector groups | hand calculation | Dyn: line-to-earth, line-to-line, line-to-line-to-earth; a resistance-earthed and an isolated 35 kV station | equal to 1e-9 |
| `"2ph-g"`: currents of the three lines, current into earth | the formulas of symmetrical components in the test, fed with the impedances of the `"1ph"` result and the source voltage of the `"2ph"` result; equation for `I"kE2E` with `Z2 = Z1` | 60 random, every bus | equal to 1e-9 |
| A row of `net.earthing` at a bus (earthing transformer with neutral impedance) | pandapower with a YNd transformer to an empty bus in its place | 40 random, both cases | equal to 1e-8 |
| Angles of the currents; voltages of the three lines and the three sequences at every bus (`res_bus_v_sc`) | hand calculation: sound-line voltages `a^2 E - I0 (Z0 - Z1)`, `U = R I` across a fault resistance, the neutral of an isolated network at `c`, `3 I0` against `-U0` by the angle of the zero-sequence impedance behind | three built for it | equal to 1e-9, the isolated network within 1 % |
| Capacitive earth-fault current of an isolated network | `sqrt(3) c Un omega C0` | two built for it | within 1 % (the estimate neglects the series impedances) |

## What the evidence does not cover

- **No value in this line comes from outside pandapower and arithmetic.**
  There is no comparison with PowerFactory, with IEC TR 60909-4 or with a
  measured network. The comparison with pandapower shows that the same
  model was built twice, not that the model is the standard's.
- **A row of `net.earthing` at a generator**: unit tests of the admittance
  only. pandapower gives every generator a fixed zero-sequence admittance
  and cannot be compared.
- **How the zero sequence spreads over a meshed network** in the branch
  tables: by hand on radial networks only. pandapower does not calculate
  it.
- **Synchronous generators** are not in the random networks, for the
  reason above; where they are, perunit's negative sequence equals its
  positive one (`x2 = xd''`), which is an approximation.
- **`ip_ka`, `ith_ka` of `"1ph"` and `"2ph-g"`**: with the factors of the
  three-phase fault. That the standard allows it is not checked against
  its text.

## Where perunit differs from pandapower, measured

On the same random networks with the difference switched on
(`random_net(seed, what)`), 150 networks each:

| Difference | Networks that differ | Largest relative difference of a column |
|---|---|---|
| Neutral impedance of a YNyn transformer at the high-voltage neutral (pandapower: split by `si0_hv_partial`) | 9 | 0.74 (`rk0_ohm`) |
| Earthed zigzag at a high-voltage side rated 5 % off the nominal voltage (pandapower refers it with the other side's ratio) | 24 | 0.11 (`rk0_ohm`) |
| Feeder with an isolated neutral, `x0x = inf` | all with `"1ph"` | pandapower fails (NaN in its matrix); perunit calculates |
| Branch tables | all | pandapower writes the positive-sequence current scaled, see above |
| Converters (static generators as sources of current) | — | left out by perunit with a warning; not compared |

## Not modelled

Three-winding transformers and impedance elements in the zero sequence,
an earthed zigzag at a low-voltage side (all refused by name); the mutual
coupling of the zero sequences of parallel lines; what converters feed
into an unbalanced fault; voltages where a transformer is off its nominal
ratio, and where the neutral floats without any capacitance.
