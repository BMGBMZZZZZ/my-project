//! Faults from an operating point, from the tables to the tables, against
//! what is known without a program: a converter at its limit feeds in that
//! limit whatever is behind it, one below it is a voltage behind its
//! reactance, and what flows on the two sides of a delta-star transformer
//! hangs together as its windings do.

#![cfg(any(feature = "faer", feature = "klu"))]

use perunit::compile::superposition::{SuperpositionOptions, compile_superposition};
use perunit::compile::{CompileError, CompileOptions, ResultTable, compile_with, results};
use perunit::model::{
    Bus, Converter, ElementRef, ExtGrid, Kind, Line, Load, Network, Storage, Table, Trafo,
};
use perunit::numeric::{Complex64, FaultKind};
use perunit::solve::limited::{LimitedFaultSolver, LimitedOptions};
use perunit::solve::linear::DefaultLu;
use perunit::solve::newton::{NewtonOptions, NewtonSolver};

fn filled<T: Table>(mut table: T) -> T {
    let rows = table.len();
    for spec in T::COLUMNS {
        if table
            .column(spec.name)
            .is_some_and(|column| column.len() != rows)
        {
            let column = spec.fill.column(rows).unwrap();
            table.set_column(spec.name, column).unwrap();
        }
    }
    table
}

/// The table of the fault and those of what flows, for a fault at `bus`.
fn tables(net: &Network, kind: FaultKind, bus: i64) -> Result<Vec<ResultTable>, CompileError> {
    let compiled = compile_with(net, &CompileOptions::default())?;
    let mut solver: NewtonSolver = NewtonSolver::new(&compiled.problem).unwrap();
    let options = NewtonOptions {
        tolerance_pu: 1e-12,
        max_iterations: 20,
    };
    assert!(solver.solve(&compiled.problem, &options).unwrap().converged);
    let flows = results(net, &compiled, solver.voltages());
    let options = SuperpositionOptions {
        kind,
        maximum: true,
        lv_tolerance_percent: 10,
        r_fault_ohm: 0.0,
        x_fault_ohm: 0.0,
    };
    let faulted =
        compile_superposition(net, &compiled, solver.voltages(), &flows, &[bus], &options)?;
    let mut solver: LimitedFaultSolver<'_, DefaultLu> =
        LimitedFaultSolver::new(&faulted.problem).unwrap();
    let row = faulted.rows_of(&[bus])[0];
    let fault = solver.solve(kind, row, &LimitedOptions::default()).unwrap();
    assert!(fault.converged);
    let mut tables = vec![faulted.bus_results(&[bus], &|_| Some(&fault))];
    tables.extend(faulted.flows(Some(&fault)));
    Ok(tables)
}

fn value(tables: &[ResultTable], table: &str, column: &str) -> f64 {
    let table = tables.iter().find(|t| t.name == table).unwrap();
    table.column(column).unwrap()[0]
}

fn phasor(tables: &[ResultTable], table: &str, column: &str) -> Complex64 {
    let degrees = value(tables, table, &column.replace("_ka", "_degree"));
    Complex64::from_polar(value(tables, table, column), degrees.to_radians())
}

fn close(found: f64, expected: f64) {
    assert!(
        (found - expected).abs() <= 1e-9 * expected.abs().max(1.0),
        "{found} is not {expected}"
    );
}

const RATED_MVA: f64 = 5.0;
const SQRT3: f64 = 1.732_050_807_568_877_2;

/// A converter of 5 MVA with a reactance of 0.1 per unit that forms a 10 kV
/// island, a load of 2 MW and 0.5 Mvar beside it, and a line of
/// 0.4 + j 0.2 ohm to bus 1.
fn island(k: f64, x2_pu: f64) -> Network {
    Network {
        sn_mva: 10.0,
        buses: filled(Bus {
            index: vec![0, 1],
            vn_kv: vec![10.0, 10.0],
            ..Bus::default()
        }),
        ext_grids: filled(ExtGrid {
            index: vec![0],
            bus: vec![0],
            vm_pu: vec![1.0],
            ..ExtGrid::default()
        }),
        converters: filled(Converter {
            index: vec![0],
            element_type: vec![Some("ext_grid".into())],
            element: vec![0],
            control: vec![Some("grid_forming".into())],
            sn_mva: vec![RATED_MVA],
            k: vec![k],
            x1_pu: vec![0.1],
            x2_pu: vec![x2_pu],
            ..Converter::default()
        }),
        loads: filled(Load {
            index: vec![0],
            bus: vec![0],
            p_mw: vec![2.0],
            q_mvar: vec![0.5],
            ..Load::default()
        }),
        lines: filled(Line {
            index: vec![0],
            from_bus: vec![0],
            to_bus: vec![1],
            length_km: vec![2.0],
            r_ohm_per_km: vec![0.2],
            x_ohm_per_km: vec![0.1],
            c_nf_per_km: vec![0.0],
            ..Line::default()
        }),
        ..Network::default()
    }
}

#[test]
fn a_converter_at_its_limit_feeds_the_load_and_the_fault_with_it() {
    let tables = tables(&island(1.5, f64::NAN), FaultKind::ThreePhase, 1).unwrap();
    let limit = 1.5 * RATED_MVA / (SQRT3 * 10.0);
    let line = Complex64::new(0.4, 0.2);
    // the load as the impedance that took its power at 10 kV
    let beside = (Complex64::new(2.0, -0.5) / 100.0 + line.inv()).inv();
    let current = limit * beside.norm() / line.norm();
    close(value(&tables, "res_bus_fault", "ikss_ka"), current);
    close(value(&tables, "res_line_fault", "ikss_ka"), current);
    close(value(&tables, "res_ext_grid_fault", "ikss_ka"), limit);
    close(value(&tables, "res_converter_fault", "i_pu"), 1.5);
    close(value(&tables, "res_converter_fault", "limited"), 1.0);
    let volts = limit * beside.norm() * SQRT3 / 10.0;
    close(value(&tables, "res_bus_v_fault", "vm_a_pu"), volts);
}

#[test]
fn a_converter_below_its_limit_is_a_voltage_behind_its_reactance() {
    let tables = tables(&island(100.0, 0.2), FaultKind::LineToLine, 1).unwrap();
    let y_load = Complex64::new(2.0, -0.5) / 100.0;
    let (line, volts) = (Complex64::new(0.4, 0.2), 10.0 / SQRT3);
    let base = 100.0 / RATED_MVA;
    let held = volts + Complex64::new(0.0, 0.1 * base) * y_load * volts;
    // what is seen from the fault: the load beside the reactance, the line
    let seen = |x: f64| (y_load + Complex64::new(0.0, x * base).inv()).inv() + line;
    let open = held / (1.0 + Complex64::new(0.0, 0.1 * base) * y_load);
    let current = open / (seen(0.1) + seen(0.2));
    close(
        value(&tables, "res_bus_fault", "ikss_ka"),
        SQRT3 * current.norm(),
    );
    close(value(&tables, "res_bus_fault", "ikss_a_ka"), 0.0);
    close(value(&tables, "res_bus_fault", "limited"), 0.0);
    let line = phasor(&tables, "res_line_fault", "ikss_1_from_ka");
    close(line.norm(), current.norm());
    close(line.arg(), current.arg());
}

/// The island behind a transformer of 20/10 kV in Dyn11, whose neutral is
/// earthed.
fn behind_a_transformer() -> Network {
    let mut net = island(1.5, 0.2);
    net.buses = filled(Bus {
        index: vec![0, 1, 2],
        vn_kv: vec![20.0, 10.0, 10.0],
        ..Bus::default()
    });
    net.loads.bus = vec![1];
    net.lines.from_bus = vec![1];
    net.lines.to_bus = vec![2];
    net.lines.r0_ohm_per_km = vec![0.8];
    net.lines.x0_ohm_per_km = vec![0.35];
    net.lines.c0_nf_per_km = vec![0.0];
    net.trafos = filled(Trafo {
        index: vec![0],
        hv_bus: vec![0],
        lv_bus: vec![1],
        sn_mva: vec![6.3],
        vn_hv_kv: vec![20.0],
        vn_lv_kv: vec![10.0],
        vk_percent: vec![6.0],
        vkr_percent: vec![0.5],
        pfe_kw: vec![0.0],
        i0_percent: vec![0.0],
        shift_degree: vec![330.0],
        vector_group: vec![Some("Dyn".into())],
        vk0_percent: vec![6.0],
        vkr0_percent: vec![0.5],
        ..Trafo::default()
    });
    net
}

#[test]
fn a_fault_to_earth_behind_a_delta_is_in_two_lines_before_it_and_no_line_is_above_the_limit() {
    let tables = tables(&behind_a_transformer(), FaultKind::LineToEarth, 2).unwrap();
    let limit = 1.5 * RATED_MVA / (SQRT3 * 20.0);
    close(value(&tables, "res_converter_fault", "limited"), 1.0);
    // the limit is one of the largest line current
    close(value(&tables, "res_ext_grid_fault", "ikss_ka"), limit);
    let of = |column: &str| phasor(&tables, "res_trafo_fault", column);
    let [a, b, c] =
        ["ikss_a_lv_ka", "ikss_b_lv_ka", "ikss_c_lv_ka"].map(|column| of(column) * 0.5 / SQRT3);
    // Dyn11: phase a behind the delta is wound with the winding from line a to
    // line b before it (that voltage is 30 degrees ahead of line a), so line a
    // carries what windings ab and ca do, a less c. Both sides count currents
    // into the transformer, hence the other sign.
    for (line, expected) in [
        ("ikss_a_hv_ka", c - a),
        ("ikss_b_hv_ka", a - b),
        ("ikss_c_hv_ka", b - c),
    ] {
        assert!((of(line) - expected).norm() < 1e-9, "{line}");
    }
    // no current of the neutral before the delta, all of it behind
    close(value(&tables, "res_trafo_fault", "ikss_e_hv_ka"), 0.0);
    close(
        value(&tables, "res_trafo_fault", "ikss_e_lv_ka"),
        value(&tables, "res_bus_fault", "ikss_e_ka"),
    );
    // so that nothing displaces the neutral before the delta either, though
    // nothing ties it to earth: the lines have what the two others make
    close(value(&tables, "res_bus_v_fault", "vm_0_pu"), 0.0);
    let v = |s: &str| {
        let angle = value(&tables, "res_bus_v_fault", &format!("va_{s}_degree"));
        let size = value(&tables, "res_bus_v_fault", &format!("vm_{s}_pu"));
        Complex64::from_polar(size, angle.to_radians())
    };
    assert!((v("a") - v("1") - v("2")).norm() < 1e-9 && v("1").norm() > 0.1);
}

#[test]
fn what_is_missing_is_named() {
    let mut net = island(1.5, f64::NAN);
    net.storages = filled(Storage {
        index: vec![4],
        bus: vec![1],
        p_mw: vec![-1.0],
        ..Storage::default()
    });
    let element = ElementRef::new(Kind::Storage, 4);
    assert_eq!(
        tables(&net, FaultKind::ThreePhase, 1).unwrap_err(),
        CompileError::NoConverterRow { element }
    );
    // a converter that carries 2.06 of 5 MVA cannot be limited to 0.3
    let net = island(0.3, f64::NAN);
    match tables(&net, FaultKind::ThreePhase, 1).unwrap_err() {
        CompileError::AboveCurrentLimit { before, limit, .. } => {
            close(before, (4.25_f64).sqrt() / RATED_MVA);
            close(limit, 0.3);
        }
        other => panic!("{other}"),
    }
}
