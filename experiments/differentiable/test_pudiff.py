"""Tests of the differentiable power-flow prototype. Run with pytest in the
project's virtualenv; needs pandapower, jax and torch."""

import copy
import warnings

import numpy as np
import pytest

warnings.filterwarnings("ignore")

jax = pytest.importorskip("jax")
pp = pytest.importorskip("pandapower")
pn = pytest.importorskip("pandapower.networks")

import pudiff  # noqa: E402
from demos import campus  # noqa: E402


@pytest.mark.parametrize("make", [pn.case14, pn.case118, campus], ids=["case14", "case118", "campus"])
def test_the_model_gives_pandapowers_results(make):
    net = make()
    model = pudiff.from_pandapower(net)
    pp.runpp(net, tolerance_mva=1e-10)
    vm, va = model.solve(model.params)
    res = model.results(model.params, vm, va)
    assert np.abs(np.asarray(vm) - net.res_bus.vm_pu.to_numpy()).max() < 1e-8
    assert np.abs(np.rad2deg(np.asarray(va)) - net.res_bus.va_degree.to_numpy()).max() < 1e-6
    assert abs(float(res["losses_mw"]) - net.res_line.pl_mw.sum() - net.res_trafo.pl_mw.sum()) < 1e-7
    for ours, theirs in [("line", net.res_line), ("trafo", net.res_trafo)]:
        for column, values in res[ours].items():
            reference = theirs[column].to_numpy()
            assert np.nanmax(np.abs(np.asarray(values) - reference) / np.maximum(1.0, np.abs(reference))) < 1e-7, column


def kernel_problem(net):
    model = pudiff.from_pandapower(net, start="flat")
    return model, [np.asarray(x) for x in model.assemble(model.params)]


def test_the_pull_back_equals_finite_differences_for_everything_that_is_given():
    model, given = kernel_problem(pn.case9())
    s = model.structure
    rng = np.random.default_rng(0)
    vm_bar, va_bar = rng.normal(size=s.n), rng.normal(size=s.n)

    def scalar(args):
        v = pudiff.solve(s, *args, tolerance_pu=1e-13).v
        return vm_bar @ np.abs(v) + va_bar @ np.angle(v)

    solution = pudiff.solve(s, *given, tolerance_pu=1e-13)
    bars = pudiff.vjp(s, given[0], given[1], solution, vm_bar, va_bar)
    names = ["g", "b", "p", "q", "vm_set", "va_ref"]
    used = {"vm_set": np.concatenate([s.ref, s.pv]), "va_ref": s.ref, "p": s.angle_unknowns, "q": s.pq}
    for position, name in enumerate(names):
        entries = used.get(name, np.arange(len(given[position])))
        for k in rng.choice(entries, size=min(5, len(entries)), replace=False):
            h = 1e-6
            up, down = [x.copy() for x in given], [x.copy() for x in given]
            up[position][k] += h
            down[position][k] -= h
            fd = (scalar(up) - scalar(down)) / (2 * h)
            assert bars[position][k] == pytest.approx(fd, rel=1e-5, abs=1e-7), (name, k)
        # what the solver does not read has no influence
        unused = np.setdiff1d(np.arange(len(given[position])), entries)
        assert not np.any(bars[position][unused])


def test_gradients_reach_pandapowers_columns():
    net = campus()
    model = pudiff.from_pandapower(net)
    hall = len(net.bus) - 1

    def voltage(params):
        vm, _ = model.solve(params)
        return vm[hall]

    gradient = jax.grad(voltage)(model.params)
    for table, column, k in [("trafo", "tap_pos", 0), ("trafo", "vk_percent", 1), ("line", "length_km", 6),
                             ("load", "q_mvar", 4), ("shunt", "q_mvar", 0), ("ext_grid", "vm_pu", 0), ("sgen", "p_mw", 0)]:
        label = model.index[table][k]
        x = float(net[table].at[label, column])
        h = 1e-4 * max(abs(x), 1.0)
        sides = []
        for sign in (1, -1):
            changed = copy.deepcopy(net)
            changed[table][column] = changed[table][column].astype(float)
            changed[table].at[label, column] = x + sign * h
            pp.runpp(changed, tolerance_mva=1e-11)
            sides.append(changed.res_bus.vm_pu.iloc[hall])
        fd = (sides[0] - sides[1]) / (2 * h)
        assert float(gradient[table][column][k]) == pytest.approx(fd, rel=1e-4, abs=1e-9), (table, column)


def test_it_works_under_jit_and_with_a_warm_start():
    model = pudiff.from_pandapower(pn.case30(), warm_start=True)

    def losses(params):
        vm, va = model.solve(params)
        return model.results(params, vm, va)["losses_mw"]

    plain = jax.grad(losses)(model.params)
    compiled = jax.jit(jax.grad(losses))(model.params)
    for table in plain:
        for column in plain[table]:
            assert np.allclose(plain[table][column], compiled[table][column], rtol=1e-9, atol=1e-12)


def test_the_torch_operator_gives_the_same_gradients():
    torch = pytest.importorskip("torch")
    from pudiff import torch_op

    model, given = kernel_problem(pn.case14())
    s = model.structure
    rng = np.random.default_rng(1)
    weights = rng.normal(size=(2, s.n))
    tensors = [torch.tensor(x, dtype=torch.float64, requires_grad=True) for x in given]
    vm, va = torch_op.power_flow(s)(*tensors)
    (vm @ torch.from_numpy(weights[0]) + va @ torch.from_numpy(weights[1])).backward()
    solution = pudiff.solve(s, *given)
    bars = pudiff.vjp(s, given[0], given[1], solution, weights[0], weights[1])
    for tensor, bar in zip(tensors, bars):
        assert np.allclose(tensor.grad.numpy(), bar, rtol=1e-12, atol=1e-14)
    # and through torch's own autograd, into something upstream of the operator
    scale = torch.tensor(1.0, dtype=torch.float64, requires_grad=True)
    vm, _ = torch_op.power_flow(s)(tensors[0].detach(), tensors[1].detach(), tensors[2].detach() * scale,
                                   tensors[3].detach() * scale, tensors[4].detach(), tensors[5].detach())
    vm[s.pq].min().backward()
    assert scale.grad.item() < 0  # more load, lower voltage


def test_no_convergence_is_an_error_not_a_gradient():
    model = pudiff.from_pandapower(pn.case14())
    heavy = {**model.params, "load": {**model.params["load"], "scaling": model.params["load"]["scaling"] * 50.0}}
    with pytest.raises(Exception, match="no convergence"):
        model.solve(heavy)


def test_what_is_not_modelled_is_refused():
    import perunit

    # what perunit refuses
    net = campus()
    pp.create_svc(net, 2, 1.0, -10.0, 1.0, 90.0)
    with pytest.raises(perunit.NetworkError, match="svc"):
        pudiff.from_pandapower(net)
    # what perunit models since M2 and the prototype's own model does not
    with pytest.raises(NotImplementedError, match="switch"):
        pudiff.from_pandapower(pn.mv_oberrhein())
    with pytest.raises(NotImplementedError, match="trafo3w, impedance, xward"):
        pudiff.from_pandapower(pn.example_multivoltage())
    net = campus()
    net.load["const_z_p_percent"] = 50.0
    with pytest.raises(NotImplementedError, match="voltage-dependent loads"):
        pudiff.from_pandapower(net)
