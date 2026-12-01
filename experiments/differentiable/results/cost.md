# What a gradient costs

| network | buses | parameters | losses, ms | losses and their gradient with respect to all parameters, ms | of which: Newton solve | of which: Jacobian, factorization, transposed solve | the latter with factors at hand | `pandapower.runpp`, ms | the same gradient by central differences of `pandapower.runpp`, s (computed: 2 x parameters x one run) | gradient through 8 unrolled dense Newton steps in JAX, ms | largest difference between the two gradients, per column, over the largest entry |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| case9 | 9 | 62 | 1.1 | 3.2 | 0.1 | 1.7 | 1.0 | 23.0 | 3 | 1 | 8e-13 |
| case14 | 14 | 175 | 1.4 | 5.2 | 0.2 | 2.1 | 1.0 | 28.2 | 10 | 1 | 2e-11 |
| case30 | 30 | 288 | 1.5 | 4.7 | 0.4 | 3.3 | 1.9 | 28.5 | 16 | 3 | 5e-12 |
| case118 | 118 | 1495 | 2.1 | 6.3 | 0.7 | 2.7 | 1.5 | 36.4 | 109 | 27 | 8e-12 |
| case300 | 300 | 3591 | 3.2 | 8.1 | 2.1 | 3.2 | 1.3 | 34.7 | 249 | 319 | 2e-11 |
| case1354pegase | 1354 | 17199 | 12.1 | 22.4 | 12.8 | 7.9 | 2.6 | 48.5 | 1668 | not run | |
