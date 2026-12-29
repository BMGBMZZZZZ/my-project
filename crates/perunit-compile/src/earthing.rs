//! The connections to earth of `net.earthing` (ADR-0010): which of them are
//! in effect, at which bus, and with what impedance.
//!
//! A row is a path for zero-sequence current and nothing else. Neither
//! [`compile`](crate::compile) nor
//! [`compile_short_circuit`](crate::short_circuit::compile_short_circuit)
//! reads the table: a power flow and a three-phase fault are the same with
//! it and without it.
//!
//! The rules:
//!
//! * a row is in effect if it is in service, its disconnector is closed,
//!   and what it is connected to is in service;
//! * it carries `Z0 + 3 ZN` per phase: its own zero-sequence impedance and
//!   three times what lies between its neutral and earth;
//! * that impedance must not be zero: a bus bolted to earth is a fault, not
//!   a way of earthing;
//! * a generator has at most one row in effect, and none means that its
//!   neutral is isolated; a bus may have several earthing transformers,
//!   which is for whoever judges the state of the network to object to.

use std::collections::HashMap;

use perunit_model::{ElementRef, Kind, Network};
use perunit_numeric::Complex64;

use crate::CompileError;

/// A connection to earth that is in effect.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct EarthPath {
    /// The row of `net.earthing`.
    pub element: ElementRef,
    /// The generator whose neutral it earths, if it is one.
    pub generator: Option<ElementRef>,
    /// Row label of the bus the zero-sequence current leaves the network at.
    pub bus: i64,
    /// Its own zero-sequence impedance `Z0` per phase in ohm.
    pub z0_ohm: Complex64,
    /// What lies between its neutral and earth, `ZN`, in ohm.
    pub zn_ohm: Complex64,
}

impl EarthPath {
    /// `Z0 + 3 ZN` in ohm, at the nominal voltage of its bus.
    pub fn z_ohm(&self) -> Complex64 {
        self.z0_ohm + self.zn_ohm * 3.0
    }
}

/// The connections to earth of `net.earthing` that are in effect, in the
/// order of the table.
///
/// # Errors
///
/// A row that names neither `"bus"` nor `"gen"`, a bus or a generator that
/// does not exist, or a `vn_kv` that is not that of its bus, whether the row
/// is in effect or not; for a row in effect, an impedance that is not finite, a negative resistance, no
/// impedance at all, or a generator that another row earths already.
pub fn earth_paths(net: &Network) -> Result<Vec<EarthPath>, CompileError> {
    let t = &net.earthings;
    let position = |index: &[i64]| -> HashMap<i64, usize> {
        index
            .iter()
            .enumerate()
            .map(|(i, &label)| (label, i))
            .collect()
    };
    let buses = position(&net.buses.index);
    let gens = position(&net.gens.index);
    let mut earthed: HashMap<i64, ElementRef> = HashMap::new();
    let mut paths = Vec::new();
    for i in 0..t.index.len() {
        let element = ElementRef::new(Kind::Earthing, t.index[i]);
        let (generator, bus, connected) = match t.element_type[i].as_deref() {
            Some("bus") => (None, t.element[i], true),
            Some("gen") => {
                let Some(&g) = gens.get(&t.element[i]) else {
                    return Err(CompileError::BadValue {
                        element,
                        column: "element",
                        problem: "names a generator that does not exist",
                    });
                };
                (
                    Some(ElementRef::new(Kind::Gen, t.element[i])),
                    net.gens.bus[g],
                    net.gens.in_service[g],
                )
            }
            _ => {
                return Err(CompileError::BadValue {
                    element,
                    column: "element_type",
                    problem: "has to be \"bus\" or \"gen\"",
                });
            }
        };
        let Some(&b) = buses.get(&bus) else {
            return Err(CompileError::MissingBus {
                element: generator.unwrap_or(element),
                column: if generator.is_some() {
                    "bus"
                } else {
                    "element"
                },
                bus,
            });
        };
        let vn_kv = net.buses.vn_kv[b];
        if (t.vn_kv[i] - vn_kv).abs() > 1e-6 * vn_kv {
            return Err(CompileError::BadValue {
                element,
                column: "vn_kv",
                problem: "is not the nominal voltage of its bus: if the buses have been renumbered, element still names the old one",
            });
        }
        if !(t.in_service[i] && t.closed[i] && connected && net.buses.in_service[b]) {
            continue;
        }
        for (column, value, signed) in [
            ("r0_ohm", t.r0_ohm[i], false),
            ("x0_ohm", t.x0_ohm[i], true),
            ("rn_ohm", t.rn_ohm[i], false),
            ("xn_ohm", t.xn_ohm[i], true),
        ] {
            if !value.is_finite() {
                return Err(CompileError::MissingValue { element, column });
            }
            if !signed && value < 0.0 {
                return Err(CompileError::BadValue {
                    element,
                    column,
                    problem: "has to be zero or positive",
                });
            }
        }
        let z0_ohm = Complex64::new(t.r0_ohm[i], t.x0_ohm[i]);
        let zn_ohm = Complex64::new(t.rn_ohm[i], t.xn_ohm[i]);
        if z0_ohm + zn_ohm * 3.0 == Complex64::ZERO {
            return Err(CompileError::ZeroImpedance { element });
        }
        if let Some(generator) = generator
            && earthed.insert(generator.index, element).is_some()
        {
            return Err(CompileError::BadValue {
                element,
                column: "element",
                problem: "names a generator whose neutral another row in effect earths already",
            });
        }
        paths.push(EarthPath {
            element,
            generator,
            bus,
            z0_ohm,
            zn_ohm,
        });
    }
    Ok(paths)
}

#[cfg(test)]
mod tests {
    use super::*;
    use perunit_model::{Bus, Earthing, Gen, Table};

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

    /// Two 35 kV bus sections with an earthing transformer each, the first
    /// with its disconnector open, and a 10 kV bus with a generator.
    fn station() -> Network {
        Network {
            buses: filled(Bus {
                index: vec![1, 2, 3],
                vn_kv: vec![35.0, 35.0, 10.5],
                ..Bus::default()
            }),
            gens: filled(Gen {
                index: vec![4],
                bus: vec![3],
                p_mw: vec![1.0],
                vm_pu: vec![1.0],
                ..Gen::default()
            }),
            earthings: filled(Earthing {
                index: vec![10, 11],
                element_type: vec![Some("bus".into()), Some("bus".into())],
                element: vec![1, 2],
                r0_ohm: vec![0.5, 0.5],
                x0_ohm: vec![6.0, 6.0],
                rn_ohm: vec![50.5, 50.5],
                closed: vec![false, true],
                ..Earthing::default()
            }),
            ..Network::default()
        }
    }

    #[test]
    fn a_path_is_z0_and_three_times_the_neutral_impedance() {
        let net = station();
        assert_eq!(net.validate(), Ok(()));
        let paths = earth_paths(&net).unwrap();
        assert_eq!(paths.len(), 1);
        assert_eq!(paths[0].element.to_string(), "earthing[11]");
        assert_eq!((paths[0].bus, paths[0].generator), (2, None));
        assert_eq!(paths[0].z_ohm(), Complex64::new(0.5 + 3.0 * 50.5, 6.0));
    }

    #[test]
    fn what_is_open_or_out_of_service_is_no_path() {
        let mut net = station();
        net.earthings.closed = vec![true, true];
        assert_eq!(earth_paths(&net).unwrap().len(), 2);
        net.earthings.in_service[0] = false;
        net.buses.in_service[1] = false;
        assert!(earth_paths(&net).unwrap().is_empty());
        // nothing in the table: nothing is earthed through it
        net.earthings = Earthing::default();
        assert!(earth_paths(&net).unwrap().is_empty());
    }

    #[test]
    fn a_generator_is_earthed_by_its_row_and_by_one_only() {
        let mut net = station();
        net.earthings = filled(Earthing {
            index: vec![0],
            element_type: vec![Some("gen".into())],
            element: vec![4],
            x0_ohm: vec![0.8],
            rn_ohm: vec![15.0],
            ..Earthing::default()
        });
        let paths = earth_paths(&net).unwrap();
        assert_eq!(paths[0].bus, 3);
        assert_eq!(paths[0].generator.unwrap().to_string(), "gen[4]");
        assert_eq!(paths[0].z_ohm(), Complex64::new(45.0, 0.8));

        net.gens.in_service[0] = false;
        assert!(earth_paths(&net).unwrap().is_empty());
        net.gens.in_service[0] = true;

        net.earthings = filled(Earthing {
            index: vec![0, 1],
            element_type: vec![Some("gen".into()), Some("gen".into())],
            element: vec![4, 4],
            rn_ohm: vec![15.0, 15.0],
            ..Earthing::default()
        });
        assert_eq!(
            earth_paths(&net).unwrap_err().to_string(),
            CompileError::BadValue {
                element: ElementRef::new(Kind::Earthing, 1),
                column: "element",
                problem: "names a generator whose neutral another row in effect earths already",
            }
            .to_string()
        );
        // with one of the two open, the other earths it
        net.earthings.closed[0] = false;
        assert_eq!(earth_paths(&net).unwrap().len(), 1);
    }

    #[test]
    fn rows_that_say_nothing_usable_are_named() {
        let mut net = station();
        net.earthings.element_type[0] = Some("trafo".into());
        assert!(matches!(
            earth_paths(&net),
            Err(CompileError::BadValue { element, column: "element_type", .. })
                if element == ElementRef::new(Kind::Earthing, 10)
        ));
        // also for a row that is not in effect: the first one is open
        let mut net = station();
        net.earthings.element[0] = 99;
        assert!(matches!(
            earth_paths(&net),
            Err(CompileError::MissingBus {
                bus: 99,
                column: "element",
                ..
            })
        ));
        let mut net = station();
        net.earthings.element_type[1] = Some("gen".into());
        assert!(matches!(
            earth_paths(&net),
            Err(CompileError::BadValue {
                column: "element",
                ..
            })
        ));

        let mut net = station();
        net.earthings.rn_ohm[1] = -1.0;
        assert!(matches!(
            earth_paths(&net),
            Err(CompileError::BadValue {
                column: "rn_ohm",
                ..
            })
        ));
        net.earthings.rn_ohm[1] = f64::NAN;
        assert!(matches!(
            earth_paths(&net),
            Err(CompileError::MissingValue {
                column: "rn_ohm",
                ..
            })
        ));
        (
            net.earthings.rn_ohm[1],
            net.earthings.r0_ohm[1],
            net.earthings.x0_ohm[1],
        ) = (0.0, 0.0, 0.0);
        assert!(matches!(
            earth_paths(&net),
            Err(CompileError::ZeroImpedance { element })
                if element == ElementRef::new(Kind::Earthing, 11)
        ));
    }
}
