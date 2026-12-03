# How pandapower computes unbalanced faults

Groundwork for S2 ([ADR-0009](../../docs/adr/0009-unbalanced-faults-and-converter-models.md)),
2026-12-03.

## Question

`pandapower.shortcircuit.calc_sc(fault="1ph" | "2ph")` is the reference for
perunit's unbalanced faults. Which models and conventions does it use, element
by element, where they are not the obvious reading of IEC 60909-0:2016?

## Method

Outputs only. [`probe.py`](probe.py) builds a small network per question, runs
pandapower 3.5.6 and compares what it writes with a closed form; a closed form
that agrees to 1e-9 is taken as the convention. pandapower's source was not
read. The documentation pages were not reachable from the sandbox in which this
was done.

```bash
python experiments/unbalanced-conventions/probe.py   # 68 checks, exits with 1 if one fails
```

## Conclusion

The fault currents, `Z2 = Z1` for every element:

| | pandapower 3.5.6 |
|---|---|
| line-to-line | `Ik2 = c Un / |Z1 + Z2|`; `skss_mw = Un Ik2 / sqrt(3)`; `ip` and `ith` by the three-phase formulas with `Ik2` |
| line-to-earth | `Ik1 = sqrt(3) c Un / |Z1 + Z2 + Z0|`; `rk0_ohm`, `xk0_ohm` written; no `skss`, `ip`, `ith` (NaN) |
| fault impedance `Zf` | added to every sequence impedance at the fault: `3 Zf` in a line-to-earth fault, **`2 Zf` in a line-to-line fault** (the physics of one impedance between two phases gives `Zf`); `rk`, `xk`, `rk0`, `xk0` include it once |
| full-size converters | added by magnitude, for the highest currents only: `|sum_j Z1_kj I_j| / |Z1_kk + Zf|`. In a three-phase fault every current has its own angle, `-arg Z1_jj` or `current_angle_degree`; **in an unbalanced fault all of them are in phase**, the angles left aside. In a part without a path to earth a line-to-earth fault draws nothing from the voltage source, but the converters' term is still added |
| voltage factor | as for three-phase faults |

The zero-sequence network (`K_T` from the positive-sequence data, `z0` from
`vk0_percent` and `vkr0_percent` on the transformer's rating,
`Zm0 = mag0_percent/100 |z0| (mag0_rx + j)/sqrt(1 + mag0_rx^2)`, `ZN = rn_ohm + j xn_ohm`):

| Element | Zero sequence |
|---|---|
| external grid | `X0 = x0x X1`, `R0 = r0x0 X0`; `x0x_max`, `r0x0_max`, and `x0x_min`, `r0x0_min` in the minimum case (pandapower raises without them) |
| line | `(r0 + j x0) L / parallel`, `R0` corrected for temperature in the minimum case as `R1` is; `c0 L parallel` as a pi section, half at each end (also at an end a switch has opened), while the positive-sequence capacitance is left out; `g0_us_per_km` is not used |
| `YNd` / `Dyn` | `K_T z0 + 3 ZN` to earth at the star side |
| `YNy` / `Yyn` | `K_T z0 + Zm0 + 3 ZN` to earth at the earthed side; `si0_hv_partial` not used |
| `YNyn` | a T: `si0 (K_T z0 + 3 ZN/Zb_hv)` at the high-voltage side, `(1 - si0)(...)` at the low-voltage side, `Zm0` across; `ZN` taken on the base of the high-voltage side and split as the leakage is; with rated voltages other than the nominal ones, `3 ZN t^2` (see below) |
| `ZNd` | `si0 K_T z0 + 3 ZN` at the high-voltage side |
| `Yy`, `Yd`, `Dy`, `Dd` | no path; a fault behind them has `Z0` infinite and no line-to-earth current |
| `Yzn` | accepted by pandapower; no closed form found, so perunit refuses it |
| transformers in parallel | `z0` and `Zm0` divided by `parallel`, `3 ZN` not: one neutral impedance for all of them |
| lowest currents | `K_T` not on `z0`, as not on `z1` |
| switch with an impedance | the same impedance as in the positive sequence (`R/X = 2`) |
| vector group with a clock number (`Dyn11`) | refused by pandapower |
| synchronous generator | `(1 + j) 1000 Un^2` ohm to earth at its bus, `Un` the bus's nominal voltage (not the machine's), whatever the base power of the network: an open path in effect, which shows in the sixth digit |
| asynchronous machines | open |
| loads, shunts | left out |

Rated voltages other than the buses' nominal voltages: the shunt of `YNd`,
`Dyn`, `YNy`, `Yyn` and `ZNd` is `K_T z0` on the rating of its own side
(`Ur^2 / Sr`) plus `3 ZN` in ohm. `YNyn` is the T on the rating with the ideal
transformer at the rated ratio, but its neutral impedance counts as
`3 ZN t^2`, with `t = (Ur_hv / Un_hv) / (Ur_lv / Un_lv)` the off-nominal ratio
of the branch: in the network's per unit, `3 ZN / Zb_hv` (on the nominal
voltage of the high-voltage bus) is added to legs that are referred to the
low-voltage side, inside the ideal transformer. Physically the neutral
impedance is `ZN` whatever the ratings; the factor is pandapower's.
`ZNd` is the exception to "its own side": its leakage is
`si0 K_T z0 (Ur_lv / Un_lv)^2 Un_hv^2 / Sr`, the per-unit value of the
low-voltage side put at the high-voltage bus as it is.

Missing data: a transformer without `vk0_percent`, `vkr0_percent`,
`mag0_percent`, `mag0_rx` or `si0_hv_partial` is refused with the column
named; one without `vector_group` gives nonsense (a negative `xk0`); an
external grid with `x0x_max` infinite is refused (NaN in the matrix).

pandapower's branch results for unbalanced faults are marked beta. They carry
no angles, and on the high-voltage side of a `Dyn` transformer they show the
current of the low-voltage side. They are not a reference.
