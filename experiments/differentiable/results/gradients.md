# Adjoint gradients against central finite differences of `pandapower.runpp`

2088 comparisons on case9, case14, case30, case118, case300, case1354pegase: up to 6 elements per column, three outputs each (total losses, the lowest PQ-bus voltage, the highest line loading). pandapower at `tolerance_mva=1e-11`. Central differences at two steps, 0.0001 and 1e-05 of the value (of 1 for a value of 0). A finite difference counts as reliable if the two agree to 0.001 of the gradient; relative error is the difference over the larger of the two gradients.

| table | column | comparisons | with a reliable finite difference | largest relative error | median | others: largest absolute difference | others: largest spread of the finite difference itself |
|---|---|---:|---:|---:|---:|---:|---:|
| line | length_km | 108 | 89 | 9.1e-04 | 1.3e-08 | 2.4e-07 | 3.1e-06 |
| line | r_ohm_per_km | 108 | 89 | 5.9e-05 | 2.4e-08 | 1.2e-07 | 1.1e-06 |
| line | x_ohm_per_km | 108 | 95 | 1.4e-04 | 4.2e-08 | 2.1e-06 | 4.9e-06 |
| line | c_nf_per_km | 108 | 48 | 1.2e-04 | 9.0e-07 | 2.5e-07 | 3.3e-06 |
| line | g_us_per_km | 108 | 68 | 9.8e-03 | 1.2e-06 | 7.7e-09 | 1.4e-07 |
| load | p_mw | 99 | 93 | 6.5e-05 | 6.2e-09 | 1.3e-12 | 2.6e-11 |
| load | q_mvar | 99 | 63 | 5.9e-05 | 2.3e-08 | 1.6e-07 | 1.4e-06 |
| load | scaling | 99 | 92 | 2.9e-05 | 4.3e-09 | 4.9e-11 | 5.4e-10 |
| gen | p_mw | 87 | 81 | 8.4e-06 | 9.1e-09 | 4.0e-11 | 2.6e-10 |
| gen | vm_pu | 87 | 81 | 9.1e-06 | 2.1e-08 | 4.0e-11 | 4.6e-10 |
| gen | scaling | 87 | 60 | 1.1e-05 | 3.5e-09 | 0.0e+00 | 0.0e+00 |
| ext_grid | vm_pu | 18 | 17 | 6.8e-07 | 1.7e-08 | 2.6e-11 | 1.9e-10 |
| ext_grid | va_degree | 18 | 0 |  |  | 1.1e-07 | 2.6e-06 |
| trafo | sn_mva | 69 | 54 | 1.9e-03 | 9.5e-08 | 9.7e-11 | 1.1e-10 |
| trafo | vn_hv_kv | 69 | 57 | 9.3e-04 | 1.1e-07 | 1.5e-10 | 2.7e-09 |
| trafo | vn_lv_kv | 69 | 56 | 7.0e-05 | 1.6e-07 | 5.4e-10 | 1.7e-08 |
| trafo | vk_percent | 69 | 58 | 6.1e-04 | 1.2e-07 | 8.2e-13 | 1.3e-11 |
| trafo | vkr_percent | 69 | 50 | 1.2e-03 | 1.7e-06 | 2.7e-08 | 3.6e-07 |
| trafo | pfe_kw | 69 | 27 | 2.4e-04 | 5.0e-06 | 4.0e-07 | 3.8e-06 |
| trafo | i0_percent | 69 | 6 | 3.4e-05 | 2.5e-06 | 3.8e-10 | 4.0e-09 |
| trafo | shift_degree | 69 | 38 | 3.5e-04 | 7.3e-07 | 8.2e-08 | 2.5e-06 |
| trafo | tap_pos | 51 | 39 | 2.0e-04 | 1.6e-07 | 2.4e-09 | 1.2e-07 |
| trafo | tap_step_percent | 54 | 42 | 4.0e-05 | 2.4e-07 | 1.8e-11 | 3.1e-10 |
| shunt | p_mw | 63 | 45 | 3.3e-04 | 7.8e-07 | 1.4e-08 | 6.8e-08 |
| shunt | q_mvar | 63 | 36 | 3.4e-04 | 4.4e-07 | 5.0e-07 | 1.6e-05 |
| shunt | step | 63 | 31 | 1.5e-04 | 2.0e-06 | 5.4e-08 | 2.5e-07 |
| sgen | p_mw | 36 | 34 | 3.8e-05 | 1.7e-07 | 2.1e-12 | 1.5e-11 |
| sgen | q_mvar | 36 | 24 | 5.6e-04 | 3.6e-06 | 8.6e-08 | 3.0e-06 |
| sgen | scaling | 36 | 35 | 1.0e-04 | 6.1e-07 | 5.3e-12 | 1.3e-11 |

Of 2088 comparisons, 1508 have a reliable finite difference. Of these, 1085 agree to 1e-6, 1475 to 1e-4; the largest relative error is 9.8e-03. Among the 800 of them whose gradient is at least 1e-3 in the units of the output per unit of the column, the largest relative error is 2.4e-04; the larger errors belong to gradients so small that the finite difference has few significant digits left. Where the finite difference is not reliable (mostly gradients that are zero or nearly so, such as those with respect to the angle of the reference), the two differ by at most 2.1e-06 in absolute terms.
