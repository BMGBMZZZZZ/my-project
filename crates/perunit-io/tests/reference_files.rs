//! The reader against the files pandapower wrote: the network of every
//! reference case.

use perunit_io::pandapower::{TableRows, read_file};
use perunit_model::{Kind, Table};

/// Rows per table, as pandapower counted them when the reference was written.
fn counted_by_pandapower(case: &str) -> serde_json::Map<String, serde_json::Value> {
    let path = perunit_testkit::reference_dir()
        .join(case)
        .join("meta.json");
    let meta: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
    meta["elements"].as_object().unwrap().clone()
}

#[test]
fn every_reference_network_loads_with_the_rows_pandapower_counted() {
    let cases = perunit_testkit::case_names();
    assert_eq!(cases.len(), 7);
    for case in cases {
        let (net, report) = read_file(
            perunit_testkit::reference_dir()
                .join(&case)
                .join("net.json"),
        )
        .unwrap_or_else(|error| panic!("{case}: {error}"));
        let name = if case == "mv_oberrhein" {
            "MV Oberrhein"
        } else {
            case.as_str()
        };
        assert_eq!(net.name.as_deref(), Some(name), "{case}");
        assert_eq!(report.format_version, "3.3.0", "{case}");
        let counted = counted_by_pandapower(&case);
        for kind in Kind::ALL {
            let expected = counted
                .get(kind.table_name())
                .and_then(serde_json::Value::as_u64)
                .unwrap_or(0);
            assert_eq!(net.len(kind) as u64, expected, "{case}: rows of {kind}");
        }
        assert_eq!(net.validate(), Ok(()), "{case}");
        assert!(report.unknown.is_empty(), "{case}: {:?}", report.unknown);
        if case == "mv_oberrhein" {
            // Switches arrive in M2: the file loads, and says what was left out.
            assert_eq!(
                report.unsupported,
                [TableRows {
                    table: "switch".to_owned(),
                    rows: 322
                }]
            );
            assert!(
                report
                    .check_supported()
                    .unwrap_err()
                    .to_string()
                    .ends_with("switch (322 rows)")
            );
        } else {
            assert_eq!(
                report.check_supported().map_err(|error| error.to_string()),
                Ok(()),
                "{case}"
            );
        }
    }
}

#[test]
fn values_arrive_as_pandapower_has_them() {
    let (net, report) = read_file(
        perunit_testkit::reference_dir()
            .join("case9")
            .join("net.json"),
    )
    .unwrap();
    assert_eq!((net.f_hz, net.sn_mva), (60.0, 100.0));
    assert_eq!(net.buses.vn_kv, [345.0; 9]);
    assert_eq!(net.buses.name[0].as_deref(), Some("1"));
    assert_eq!(
        (
            net.lines.from_bus[0],
            net.lines.to_bus[0],
            net.lines.length_km[0]
        ),
        (0, 3, 1.0)
    );
    assert!((net.lines.x_ohm_per_km[0] - 68.5584).abs() < 1e-12);
    assert_eq!(
        (
            net.ext_grids.bus[0],
            net.ext_grids.vm_pu[0],
            net.ext_grids.va_degree[0]
        ),
        (0, 1.0, 0.0)
    );
    assert_eq!(net.gens.p_mw, [163.0, 85.0]);
    assert_eq!(net.loads.bus, [4, 6, 8]);
    assert!(net.trafos.is_empty() && net.shunts.is_empty());
    assert!(
        report
            .ignored_columns
            .iter()
            .any(|(table, columns)| *table == "bus" && columns.contains(&"geo".to_owned()))
    );

    let (net, _) = read_file(
        perunit_testkit::reference_dir()
            .join("case118")
            .join("net.json"),
    )
    .unwrap();
    assert_eq!(
        (
            net.trafos.hv_bus[0],
            net.trafos.lv_bus[0],
            net.trafos.tap_pos[0]
        ),
        (7, 4, -1.0)
    );
    assert_eq!(net.trafos.tap_side[0].as_deref(), Some("hv"));
    assert_eq!(net.trafos.tap_changer_type[0].as_deref(), Some("Ratio"));
    assert!(net.trafos.tap_min[0].is_nan());
    assert_eq!(
        (net.shunts.bus[0], net.shunts.q_mvar[0], net.shunts.step[0]),
        (4, 40.0, 1.0)
    );

    let (net, _) = read_file(
        perunit_testkit::reference_dir()
            .join("mv_oberrhein")
            .join("net.json"),
    )
    .unwrap();
    assert_eq!(net.buses.len(), 179);
    assert_eq!(
        net.buses.index.iter().max(),
        Some(&319),
        "row labels have gaps and are kept"
    );
    assert_eq!(net.trafos.shift_degree, [150.0, 150.0]);
}
