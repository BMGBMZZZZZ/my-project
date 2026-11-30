# Experiment: a differentiable power flow on pandapower networks

Second prototype of the exploration line (direction 4 of the
[roadmap](../../docs/ROADMAP.md)). Date: 2026-11-30. Branch:
`exp-differentiable`, on top of `m1-power-flow`.

## Question

Can perunit give the derivative of anything a power flow computes with
respect to **the columns of pandapower's tables** (a cable length, a tap
position, a short-circuit voltage, a setpoint), exactly, at the cost of
about one more power flow, and hand it to PyTorch and JAX as an operator?
And is that worth building into the engine?

## Conclusion

**Yes, and the engine is closer to it than expected.** The prototype
(`pudiff`, 483 lines of Python on top of perunit's Newton kernel) does
it, and three independent checks agree with it.

| What | Result |
|---|---|
| Correct? | Against central finite differences of `pandapower.runpp` itself: 1 508 comparisons with a reliable reference on six networks and 29 columns; 1 475 agree to 1e-4, the 800 with a gradient of at least 1e-3 all to 2.4e-4. Against automatic differentiation through unrolled Newton steps: all parameters of five networks to 2e-11. |
| Cost? | Losses and their gradient with respect to all 17 199 parameters of a 1 354-bus network: 22 ms, less than two power flows. The same by finite differences of `pandapower.runpp`: about 28 minutes (computed, not run). |
| Useful? | Three demonstrations, each checked: reactive setpoints equal to pandapower's OPF to 2e-6 Mvar; a wrong tap position recovered from eight voltage measurements; the columns that matter most for a voltage and a transformer loading, ranked, confirmed by pandapower. |
| New? | Not the method: implicit differentiation of a power flow is in the literature and in research code (below). What the searches did not find is gradients for networks in pandapower's format, down to the columns of its tables, through its element models. |
| Limits | Derivatives hold while nothing discrete changes: no generator reaching a reactive limit, no tap step, no switch. A power flow that does not converge has no gradient. Data that do not contain an answer do not yield one faster (second demonstration). |

**Recommendation**: a candidate for a signature feature in M4, in this
shape: sensitivities with respect to pandapower's columns as a function of
the engine (`vjp`), with PyTorch and JAX operators as thin optional layers.
One part of it should be decided before M2 rather than after, because it
touches how element models are written ([below](#what-it-means-for-the-engine)).

## Prior work

Three web searches on 2026-11-30, titles and abstracts only; this is a
sample, not a survey.

- Implicit differentiation of the power-flow equations (one transposed solve
  with the Jacobian instead of differentiating through the iteration) is
  established: ExaPF.jl and Argos.jl use it for reduced-space optimal power
  flow on GPUs ([arXiv:2201.00241](https://ar5iv.labs.arxiv.org/html/2201.00241),
  [Argos.jl documentation](https://exanauts.github.io/Argos.jl/dev/man/reducedspace)); recent
  papers describe implicit power-flow layers for learning (SABLE,
  [arXiv:2606.07099](https://arxiv.org/html/2606.07099v1); UNION,
  [arXiv:2608.25784](https://arxiv.org/pdf/2608.25784)); an earlier one
  embeds the power flow in parameter and state estimation
  ([arXiv:2103.14251](https://arxiv.org/pdf/2103.14251)).
- Research code in the frameworks: Differentiable Power-Flow in PyTorch,
  which differentiates through a gradient-descent solve
  ([arXiv:2603.28203](https://arxiv.org/pdf/2603.28203)); a batched
  Newton-Raphson in JAX ([arXiv:2605.14103](https://arxiv.org/html/2605.14103v1)).
- For pandapower networks the searches found finite differences only
  (`diff_loadflow` by jurasofish, marginal loss factors).
- The roadmap's earlier note stands: adjoint sensitivities with reuse of the
  LU factors ship in gridoxide and tellegen.

So the claim is narrow: not "a differentiable power flow", but gradients
with respect to what an engineer edits, in the units they edit it in, on the
networks they already have. Whether that exists somewhere the searches did
not reach is not known.

## How it works

```
columns of the tables          g, b, p, q, vm_set, va_ref          vm, va            anything
(length_km, tap_pos, ...) ---> (what the solver is given)  ---> (bus voltages) ---> (losses, loadings, a loss function)
     element models, in JAX        the solver: perunit's Newton kernel     results, in JAX
     differentiated by JAX         differentiated by one transposed solve  differentiated by JAX
```

- `pudiff/adjoint.py` (no framework): `solve` calls `perunit.newton_pf`;
  `vjp` builds the Jacobian at the solution, factorizes it and does one
  transposed solve, whatever the number of parameters. It returns the
  derivatives with respect to every admittance entry, every scheduled
  injection and every setpoint.
- `pudiff/model.py`: pandapower's element models (line, two-winding
  transformer with ratio tap changer, shunt, load, static generator,
  generator, external grid) as JAX functions of 29 columns, and the result
  formulas (flows, losses, currents, loadings).
- `pudiff/jax_op.py`, `pudiff/torch_op.py`: the solver as an operator of
  either framework, about 50 lines each.

```python
model = pudiff.from_pandapower(net)

def losses(params):
    vm, va = model.solve(params)
    return model.results(params, vm, va)["losses_mw"]

gradient = jax.grad(losses)(model.params)
gradient["trafo"]["tap_pos"]      # MW per tap step, for every transformer
gradient["line"]["length_km"]     # MW per km, for every line
```

## Is it correct?

Reproduce: `python evaluate.py gradients` (six minutes). Full table:
[results/gradients.md](results/gradients.md).

**Against pandapower.** For up to six elements per column on case9, case14,
case30, case118, case300 and case1354pegase, three outputs (total losses,
the lowest PQ-bus voltage, the highest line loading): the adjoint gradient
against a central difference of `pandapower.runpp`, 2 088 comparisons. The
reference is another program, so this checks the element models and the
adjoint together.

A finite difference is a poor reference where the gradient is tiny (the
solver's tolerance divided by the step is larger than the gradient) or the
function is curved over the step. The first version of this check used one
step size and showed errors up to 100 %; all of them were the reference's.
The check now takes two step sizes and counts a comparison only where the
two agree to 1e-3:

| | comparisons |
|---|---:|
| all | 2 088 |
| with a reliable finite difference | 1 508 |
| of these, agreeing to 1e-6 | 1 085 |
| agreeing to 1e-4 | 1 475 |
| largest relative error | 9.8e-3, at a gradient of 2.8e-10 |
| largest relative error among the 800 with a gradient of at least 1e-3 | 2.4e-4 |
| not reliable: largest absolute difference | 2.1e-6 |

The remaining differences sit at gradients so small that the finite
difference has few digits left. No column stands out.

**Against automatic differentiation through the iteration.** Eight dense
Newton steps written in JAX, differentiated by JAX: the gradient of the
losses with respect to all parameters agrees with the adjoint one to 2e-11
of the largest entry per column, on the five networks up to 300 buses. This
shares the element models, so it checks the adjoint only, but for every
parameter.

**Against plain finite differences of the kernel** for all six kinds of
input (`test_pudiff.py`), and the PyTorch operator against the same numbers
to 1e-12.

## What does it cost?

Reproduce: `python evaluate.py cost`. Development container (Intel Xeon at
2.1 GHz, 4 virtual CPUs, Linux), Python 3.13.18, numpy 2.4.6, scipy 1.18.1,
jax 0.12.1, pandapower 3.5.6; median of 7 calls after one for compilation;
every solve from a flat start; milliseconds unless noted.

| network | buses | parameters | losses | losses and their gradient with respect to all parameters | of which Newton solve | of which Jacobian, factorization, transposed solve | the latter with the factors at hand | `pandapower.runpp` | the same gradient by central differences of `pandapower.runpp` (computed: 2 x parameters x one run) | gradient through 8 unrolled dense Newton steps in JAX |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| case9 | 9 | 62 | 1.1 | 3.2 | 0.1 | 1.7 | 1.0 | 23.0 | 3 s | 1 |
| case14 | 14 | 175 | 1.4 | 5.2 | 0.2 | 2.1 | 1.0 | 28.2 | 10 s | 1 |
| case30 | 30 | 288 | 1.5 | 4.7 | 0.4 | 3.3 | 1.9 | 28.5 | 16 s | 3 |
| case118 | 118 | 1 495 | 2.1 | 6.3 | 0.7 | 2.7 | 1.5 | 36.4 | 109 s | 27 |
| case300 | 300 | 3 591 | 3.2 | 8.1 | 2.1 | 3.2 | 1.3 | 34.7 | 249 s | 319 |
| case1354pegase | 1 354 | 17 199 | 12.1 | 22.4 | 12.8 | 7.9 | 2.6 | 48.5 | 1 668 s | not run |

- A gradient with respect to everything costs between one and four times
  the value alone, and the ratio falls with size: 1.9 at 1 354 buses.
- On small networks the fixed cost dominates: crossing between JAX and
  Python twice, and SciPy building the Jacobian. The dense unrolled version
  is faster up to 30 buses and 40 times slower at 300; a sparse unrolled
  version would do better than the dense one and was not written.
- The engine would save the factorization: after `NewtonSolver::linearize`
  the factors are there. The column "with the factors at hand" is that part
  of the time without SciPy's factorization (it still builds the Jacobian in
  Python).
- The finite-difference column is arithmetic, not a measurement, and it
  assumes one wants all parameters. For ten parameters finite differences
  cost twenty power flows and are a reasonable tool.

## What is it for?

Reproduce: `python demos.py all`. Numbers:
[results/demos.json](results/demos.json).

**1. Setpoints without formulating an optimal power flow.** case33bw with
six inverters of 0.4 MW; their reactive power, within ±0.3 Mvar each, is to
minimise the losses. L-BFGS-B from SciPy with the gradient from `pudiff`.

| | losses, kW | setpoints, Mvar | time |
|---|---:|---|---:|
| before (all at 0) | 79.46 | | |
| gradient, 16 power flows | 28.2368 | 0.3, 0.3, 0.2037, 0.1242, 0.3, 0.3 | 0.06 s after 1 to 2 s of compilation by JAX |
| `pandapower.runopp`, default tolerances | 29.3346 | 0.2824, 0.2557, 0.2097, 0.1113, 0.2635, 0.2936 | 0.28 s |
| `pandapower.runopp`, tolerances at 1e-10 | 28.2368 | the same as the gradient's, to 2e-6 | |

Losses in every row are those of `pandapower.runpp` at the setpoints. The
two methods find the same optimum; pandapower's interior-point solver stops
1 kW short of it at its default tolerances, which is what those tolerances
are for. The point is not the kilowatt but that the objective was written
in four lines of Python and could have been anything computed from the
results. Constraints other than bounds were not needed here; an OPF solver
handles them and this does not.

**2. Fitting a model to measurements.** A synthetic 110/10 kV supply (two
lines, two 63 MVA transformers with a vector group of 150 degrees, five
cable feeders; `demos.campus`, not a real plant). The "plant" has the tap
at -4 and two cables that are not as drawn; the model has the tap at -2 and
the drawn lengths. Measured: eight voltage magnitudes with 0.05 % noise.

| | tap | cable lengths, km |
|---|---:|---|
| drawn | -2 | 1.2, 1.8, 2.4, 3.0, 3.6 |
| true | -4 | 1.2, 2.3, 2.4, 2.2, 3.6 |
| fitted, 46 power flows in all | -3.994, rounded to -4 | 1.32, 2.36, 2.53, 2.19, 3.24 |

The tap position is found. Of the two wrong lengths both are found (2.36
for 2.3, 2.19 for 2.2), and a correct one is moved by 0.36 km: voltage
magnitudes at this noise do not pin down the length of four parallel cables
that drop a fraction of a percent. The fit is as good as the data allow
(misfit 0.15 for eight measurements); the gradient makes the fit cheap, not
the data informative. A real use would add flows and state the uncertainty
of each estimate, which the same Jacobian gives.

**3. What matters.** The same supply with one transformer out. Two
gradients give the sensitivity of the farthest hall's voltage and of the
remaining transformer's loading to all 68 parameters; ranked by percent of
change per percent of change, the top of each list checked by changing the
value by 1 % in pandapower.

| output | column | predicted, % per % | pandapower after +1 %, % |
|---|---|---:|---:|
| voltage of hall 5 | `ext_grid[0].vm_pu` | 1.173 | 1.171 |
| | `trafo[0].vn_hv_kv` | -1.161 | -1.151 |
| | `trafo[0].vn_lv_kv` | 1.076 | 1.077 |
| | `trafo[0].sn_mva` | 0.0424 | 0.0418 |
| | `trafo[0].vk_percent` | -0.0401 | -0.0402 |
| | `trafo[0].tap_pos` | 0.0359 | 0.0359 |
| loading of the transformer | `ext_grid[0].vm_pu` | -1.252 | -1.235 |
| | `trafo[0].vn_hv_kv` | 1.240 | 1.244 |
| | `trafo[0].sn_mva` | -1.045 | -1.034 |
| | `load[3].scaling` | 0.2544 | 0.2545 |

The predictions are first-order; the differences in the last digits are the
curvature over 1 %. An engineer reads from this that the grid voltage and
the transformer's ratio decide both outputs, the short-circuit voltage
matters thirty times less, and no cable is among the first eight of either
list, without running a study per parameter.

## What does not work, and what was not tested

- **Discrete behaviour.** The derivative describes the network as it is
  configured. A generator that would hit a reactive limit, a tap that would
  step, a switch: the gradient does not see them. `tap_pos` is treated as a
  real number; an optimiser has to round, as the second demonstration does.
- **No convergence, no gradient.** `NotConverged` is raised. Near voltage
  collapse the Jacobian is nearly singular and the gradients are large and
  correct, which optimisers do not like.
- **What perunit does not model yet** is refused: switches, three-winding
  transformers, voltage-dependent loads. All networks here are transmission
  test cases, case33bw and one synthetic supply. No real distribution
  network was run.
- **Buses out of service, switches and the elements added in M2**
  (three-winding transformers, impedances, wards, storages, motors, DC
  lines, voltage-dependent loads) are not in the prototype's own model;
  the engine models them, the prototype refuses them by name.
- **No batch and no GPU.** One network, one operating point per call. The
  learning papers above are about thousands of solves in parallel.
- **Second derivatives** were not tried.
- The gradient check samples six elements per column; the comparison with
  unrolled differentiation covers every parameter but shares the element
  models.
- The prototype has not been reviewed by anyone but its author.

## What it means for the engine

1. **Solve layer: nearly nothing to add.** The numeric contract already has
   what the adjoint needs: `NewtonSolver::linearize` puts the Jacobian and
   its factors at the solution, and `SparseLu::solve_transpose_in_place`
   exists in both backends since M0. What is missing is one
   function that turns the multipliers into derivatives with respect to the
   fields of `PfProblem` (admittance values, scheduled injections, setpoint
   voltages): 30 lines in the prototype. It stays inside the contract: the
   solver sees numbers only.
2. **Compile layer: the real work, and a decision.** The derivative has to
   travel from `PfProblem` back to the columns. The prototype does it by
   writing the element models a second time, in JAX. Two implementations of
   the same formulas drift apart; that is acceptable in a prototype and not
   in the engine. Three ways:

   | | how | cost | risk |
   |---|---|---|---|
   | A | element models generic over the number type, evaluated on dual numbers to get each element's small Jacobian (a line: 8 outputs, 5 inputs) | every model is written once; models added in M2 are written generically from the start | compile-layer code becomes generic; a little slower to compile, not to run |
   | B | hand-written derivatives next to every model | none up front | every new element costs twice; errors are easy and silent |
   | C | keep a second implementation in a framework | none in Rust | drift; depends on a framework; what the prototype does |

   Recommended: A. It is cheap now, with eight element models, and
   expensive after M2 has added switches, three-winding transformers and
   voltage-dependent loads. This is the part that should not wait for the
   decision at the end of M2.
3. **Results** (flows, losses, loadings as functions of voltages and
   columns) need the same treatment as the element models, and get it with A.
4. **API.** A function that takes the derivative of a scalar with respect to
   the result tables and returns its derivative with respect to the element
   tables, as tables. The PyTorch and JAX operators are thin layers over
   it, optional dependencies of the Python package, about 50 lines each here.
5. **Other directions.** The diagnostics prototype asked the solver "which
   value, if changed, would make this converge"; a gradient of the mismatch
   answers that without trying edits one by one. State estimation and a
   continuation power flow need the same derivatives.

## For the project lead

Decided on 2026-11-30: way A. See
[ADR-0006](../../docs/adr/0006-generic-element-models.md); lines,
transformers and shunts are written that way on the branch
`m2-generic-elements`.

- **To decide now or at the start of M2**: whether new element models are
  written generically over the number type (way A above). It is the one
  piece of this direction that gets more expensive by waiting.
- **To decide at the end of M2**, with direction 2: whether sensitivities
  become a signature feature. Evidence for: exact, cheap, three checked
  uses, and the solve layer is ready. Evidence against: the method is known,
  users who need gradients at scale (learning) want batches and GPUs, which
  this does not address; discrete behaviour limits what an optimiser can do
  with it.

## Files

| | |
|---|---|
| `pudiff/` | the prototype |
| `evaluate.py` | gradient check and cost |
| `demos.py` | the three demonstrations and the synthetic network |
| `test_pudiff.py` | 9 tests; `python -m pytest experiments/differentiable` |
| `results/` | what the scripts wrote for the numbers above |

Needs, besides the project's virtualenv: `jax` (from PyPI), and `torch` for
one test. Neither is a dependency of perunit.
