pandapower 3.5.6. Voltage magnitudes in p.u.; "outside" counts buses outside 0.8 to 1.2 p.u.; a difference is the largest difference in voltage magnitude over all buses, against the MATPOWER solution of the second column.

| case | buses | MATPOWER file solved with MATPOWER's branch model and perunit's kernel | its difference from the voltages stored in the file | pandapower's library network as shipped; difference | off-nominal tap changers not at MATPOWER's from-bus | difference after moving them there | transformers with a negative i0_percent | difference after also modelling those as line charging |
|---|---:|---|---:|---|---:|---:|---:|---:|
| case4gs | 4 | 0.969 to 1.020, 0 outside | 3e-02 | 0.969 to 1.020, 0 outside; 2.2e-11 | 0 of 0 | 2.2e-11 | 0 of 0 | 2.2e-11 |
| case5 | 5 | 0.989 to 1.000, 0 outside | 1e-02 | 0.989 to 1.000, 0 outside; 5.4e-13 | 0 of 0 | 5.4e-13 | 0 of 0 | 5.4e-13 |
| case6ww | 6 | 0.985 to 1.070, 0 outside | 1e-02 | 0.985 to 1.070, 0 outside; 2.0e-11 | 0 of 0 | 2.0e-11 | 0 of 0 | 2.0e-11 |
| case9 | 9 | 0.996 to 1.040, 0 outside | 4e-02 | 0.958 to 1.003, 0 outside; 4.0e-02 | 0 of 0 | 4.0e-02 | 0 of 0 | 4.0e-02 |
| case14 | 14 | 1.010 to 1.090, 0 outside | 1e-03 | 1.010 to 1.090, 0 outside; 2.1e-12 | 0 of 3 | 2.1e-12 | 0 of 5 | 2.1e-12 |
| case33bw | skipped: the file converts units in code, which is not executed here | | | | | | | |
| case30 | 30 | 0.961 to 1.000, 0 outside | 4e-02 | 0.961 to 1.000, 0 outside; 8.8e-11 | 0 of 0 | 8.8e-11 | 0 of 0 | 8.8e-11 |
| case_ieee30 | 30 | 0.992 to 1.082, 0 outside | 2e-03 | 0.992 to 1.082, 0 outside; 2.3e-10 | 0 of 4 | 2.3e-10 | 0 of 7 | 2.3e-10 |
| case24_ieee_rts | 24 | 0.978 to 1.050, 0 outside | 5e-02 | 0.952 to 1.050, 0 outside; 3.9e-02 | 5 of 5 | 5.4e-11 | 0 of 5 | 5.4e-11 |
| case39 | 39 | 0.982 to 1.064, 0 outside | 5e-08 | 0.982 to 1.064, 0 outside; 7.0e-11 | 0 of 11 | 7.0e-11 | 0 of 11 | 7.0e-11 |
| case57 | 57 | 0.936 to 1.060, 0 outside | 1e-02 | 0.720 to 1.040, 7 outside; 2.2e-01 | 15 of 15 | 2.1e-13 | 0 of 17 | 2.1e-13 |
| case89pegase | 89 | 0.968 to 1.087, 0 outside | 2e-06 | 0.968 to 1.087, 0 outside; 1.6e-10 | 0 of 32 | 1.6e-10 | 0 of 50 | 1.6e-10 |
| case118 | 118 | 0.943 to 1.050, 0 outside | 2e-02 | 0.943 to 1.050, 0 outside; 1.4e-02 | 0 of 9 | 1.4e-02 | 4 of 13 | 9.5e-11 |
| case_ACTIVSg200 | 200 | 1.010 to 1.055, 0 outside | 4e-03 | 0.986 to 1.040, 0 outside; 2.8e-02 | 0 of 0 | 2.8e-02 | 0 of 66 | 2.8e-02 |
| case145 | 145 | 0.915 to 1.213, 1 outside | 4e-02 | 0.915 to 1.211, 1 outside; 1.3e-02 | 0 of 52 | 1.3e-02 | 14 of 75 | 3.8e-14 |
| case300 | 300 | 0.929 to 1.073, 0 outside | 9e-03 | 0.889 to 1.073, 0 outside; 1.1e-01 | 16 of 62 | 2.1e-02 | 12 of 128 | 3.7e-05 |
| case1354pegase | 1354 | 0.982 to 1.108, 0 outside | 4e-03 | 0.982 to 1.108, 0 outside; 3.2e-14 | 0 of 234 | 3.2e-14 | 0 of 240 | 3.2e-14 |
| case1888rte | 1888 | 0.843 to 1.101, 0 outside | 4e-05 | 0.848 to 1.301, 1 outside; 4.6e-01 | 166 of 405 | 1.5e-04 | 2 of 555 | 4.2e-05 |
| case3120sp | 3120 | 0.937 to 1.108, 0 outside | 1e-01 | 0.952 to 1.264, 7 outside; 2.6e-01 | 193 of 206 | 6.5e-05 | 2 of 206 | 3.3e-06 |
| case2848rte | 2848 | 0.892 to 1.116, 0 outside | 5e-04 | 0.892 to 1.200, 1 outside; 2.7e-01 | 356 of 558 | 1.4e-04 | 11 of 783 | 5.1e-05 |
| case2869pegase | 2869 | 0.964 to 1.141, 0 outside | 9e-03 | 0.964 to 1.141, 0 outside; 2.2e-11 | 0 of 496 | 2.2e-11 | 0 of 531 | 2.2e-11 |
| case6470rte | 6470 | 0.557 to 1.183, 5 outside | 3e-04 | 0.557 to 1.183, 5 outside; 7.6e-04 | 0 of 1333 | 7.6e-04 | 13 of 1579 | 1.1e-04 |
| case6495rte | 6495 | 0.560 to 1.175, 5 outside | 6e-05 | 0.560 to 1.175, 5 outside; 7.4e-04 | 0 of 1359 | 7.4e-04 | 12 of 1603 | 2.0e-05 |
| case6515rte | 6515 | 0.559 to 1.176, 5 outside | 4e-04 | 0.559 to 1.176, 5 outside; 7.7e-04 | 0 of 1367 | 7.7e-04 | 11 of 1615 | 1.4e-04 |
| case9241pegase | 9241 | 0.823 to 1.178, 0 outside | 3e-02 | 0.823 to 1.178, 0 outside; 5.4e-02 | 3 of 1319 | 2.2e-11 | 0 of 2252 | 2.2e-11 |
