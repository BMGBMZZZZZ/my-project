//! Rows of a table by what refers to them, looked up in a map that is built
//! once and not by a search per reference: 4000 transformers with 27 steps
//! each make 108 000 rows, and a search of them for every transformer took
//! more than twenty times as long as everything else.

use std::collections::HashMap;

/// The rows of a characteristic table by characteristic and step.
#[derive(Debug, Default)]
pub(crate) struct ByStep(HashMap<(u64, u64), Rows>);

/// The rows for one step of one characteristic.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Rows {
    None,
    One(usize),
    /// More than one: which of them counts would be a matter of their order.
    Several,
}

/// A number as a key: numbers that compare equal give the same one.
fn key(value: f64) -> Option<u64> {
    // -0.0 + 0.0 is 0.0; NaN equals nothing
    (!value.is_nan()).then(|| (value + 0.0).to_bits())
}

impl ByStep {
    pub fn new(characteristics: &[f64], steps: &[f64]) -> Self {
        let mut rows = HashMap::with_capacity(steps.len());
        for (row, (&id, &step)) in characteristics.iter().zip(steps).enumerate() {
            if let (Some(id), Some(step)) = (key(id), key(step)) {
                rows.entry((id, step))
                    .and_modify(|found| *found = Rows::Several)
                    .or_insert(Rows::One(row));
            }
        }
        Self(rows)
    }

    pub fn rows(&self, characteristic: f64, step: f64) -> Rows {
        match (key(characteristic), key(step)) {
            (Some(id), Some(step)) => self.0.get(&(id, step)).copied().unwrap_or(Rows::None),
            _ => Rows::None,
        }
    }
}

/// The positions of the rows of a table by their labels.
pub(crate) fn positions(index: &[i64]) -> HashMap<i64, usize> {
    (index.iter().enumerate())
        .map(|(position, &label)| (label, position))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_map_finds_what_a_search_finds() {
        let nan = f64::NAN;
        let characteristics = [0.0, 0.0, 1.0, 1.0, nan, 1.0, -0.0, 2.0, 0.5];
        let steps = [-1.0, 0.0, 0.0, 1.0, 0.0, 1.0, 2.0, nan, 1.0];
        let map = ByStep::new(&characteristics, &steps);
        let values = [-1.0, -0.0, 0.0, 0.5, 1.0, 2.0, 3.0, nan];
        for id in values {
            for step in values {
                let found: Vec<usize> = (0..steps.len())
                    .filter(|&row| characteristics[row] == id && steps[row] == step)
                    .collect();
                let expected = match found[..] {
                    [] => Rows::None,
                    [row] => Rows::One(row),
                    _ => Rows::Several,
                };
                assert_eq!(map.rows(id, step), expected, "{id} {step}");
            }
        }
        assert_eq!(map.rows(1.0, 1.0), Rows::Several);
    }
}
