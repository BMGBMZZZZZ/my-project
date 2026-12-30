//! What is left of a d.c. component after some time.
//!
//! No current in an inductance begins at once. What the alternating current
//! of a fault is short of in the first moment flows beside it as a d.c.
//! component and decays. In a network it is a sum of exponentials, one for
//! every loop, and no single ratio `R/X` describes it: that of one source can
//! stay when the others are gone, and beside a reactor a cable takes over the
//! first tenth of a second. Here it is solved for, in the network of
//! resistances and inductances that the impedances at the frequency of the
//! network stand for.

use perunit_numeric::{Complex64, FaultProblem, LARGEST_ROUNDING, at_frequency, r_over_x};

use crate::shares::Seen;

/// The rational function `sum c / (x - z)` of eight poles `z` that comes
/// closest to `exp(x)` for every `x <= 0`, nowhere off by more than 2.4e-8:
/// the poles above the real axis with their residues `c`. Those below it are
/// the conjugates.
const POLES: [(Complex64, Complex64); 4] = [
    (
        Complex64::new(-3.408_539_501_504, 8.773_034_564_448),
        Complex64::new(0.028_129_757_160, 0.011_577_384_569),
    ),
    (
        Complex64::new(0.269_490_987_346, 6.082_032_592_715),
        Complex64::new(-0.632_588_053_716, -0.443_923_102_703),
    ),
    (
        Complex64::new(2.292_249_147_814, 3.600_771_496_083),
        Complex64::new(2.436_240_732_887, 3.716_755_640_865),
    ),
    (
        Complex64::new(3.220_945_245_053, 1.193_619_605_421),
        Complex64::new(-1.831_771_710_610, -9.525_608_129_951),
    ),
];

/// The complex frequencies, as multiples of that of the network, from which
/// [`remains`] tells what is left of a d.c. component when the network has
/// turned by `angle`, `2 pi f t`: those above the real axis, one for every
/// pole, and with `both` their conjugates after them.
pub(crate) fn decay_frequencies(angle: f64, both: bool) -> Vec<Complex64> {
    let of = |pole: Complex64| pole / Complex64::new(0.0, angle);
    let above = POLES.iter().map(|&(pole, _)| of(pole));
    let below = POLES.iter().map(|&(pole, _)| of(pole.conj()));
    above.chain(below.filter(|_| both)).collect()
}

/// What is left of the d.c. component that goes with a current when the
/// network has turned by `angle`: per unit of the voltage that drives it, as
/// is `now`, that current itself. In the beginning it is `-now`.
/// `then` gives for every pole what the same current is at its complex
/// frequency and at the conjugate one ([`decay_frequencies`]).
///
/// The d.c. component of a network of resistances and inductances is a sum
/// of exponentials, one for every loop, with as many time constants. Its
/// Laplace transform is known without them. A voltage `E exp(j omega t)`
/// that begins at once drives `I(s) = E Y(s) / (s - j omega)`, with the
/// admittance `Y(s)` that the network has at the complex frequency `s`, and
/// what is no alternating current of it is
/// `F(s) = E (Y(s) - Y(j omega)) / (s - j omega)`. The exponentials are of
/// real numbers that are not positive, and there `exp` is as good as a
/// rational function with a few poles `z` and residues `c`:
/// `i(t) = - sum c F(z / t) / t`, to the same share of the first peak (L. N.
/// Trefethen, J. A. C. Weideman and T. Schmelzer, Talbot quadratures and
/// rational approximations, BIT Numerical Mathematics 46, 2006,
/// doi:10.1007/s10543-006-0077-9).
fn remains(now: Complex64, angle: f64, then: impl Fn(usize) -> [Complex64; 2]) -> Complex64 {
    let turned = Complex64::new(0.0, angle);
    let term = |pole: Complex64, residue: Complex64, there: Complex64| {
        residue * (there - now) / (pole - turned)
    };
    let both = POLES.iter().enumerate().map(|(k, &(pole, residue))| {
        let [above, below] = then(k);
        term(pole, residue, above) + term(pole.conj(), residue.conj(), below)
    });
    -both.sum::<Complex64>()
}

/// Whether a network of resistances and inductances can have the impedance
/// `z` at the complex frequency of `pole`: its angle is between nothing and
/// that of the frequency, as at the frequency of the network it is between
/// nothing and a right one. Without any resistance, or any inductance, it is
/// at an edge, on either side of which rounding may put it.
pub(crate) fn has_a_decay(z: Complex64, pole: Complex64) -> bool {
    let rounding = LARGEST_ROUNDING * z.norm();
    z.im >= -rounding && (z * pole.conj()).im <= rounding * pole.norm()
}

/// The d.c. components of faults when the network has turned by some angle.
pub(crate) struct Decay<'a> {
    problem: &'a FaultProblem,
    angle: f64,
    /// Where the frequencies for this angle ([`decay_frequencies`]) begin
    /// among the others of the problem.
    first: usize,
    /// Whether the conjugate ones are there too.
    both: bool,
}

impl<'a> Decay<'a> {
    pub(crate) fn of(problem: &'a FaultProblem, angle: f64, first: usize, both: bool) -> Self {
        Self {
            problem,
            angle,
            first,
            both,
        }
    }

    /// Whether a fault has a d.c. component that decays: whether what it sees
    /// can be a network of resistances and inductances.
    pub(crate) fn is_defined(&self, seen: Seen<'_>) -> bool {
        let mut at = seen.at[self.first..].iter().zip(POLES);
        !r_over_x(seen.z).is_nan()
            && at.all(|(there, (pole, _))| has_a_decay(there.impedance, pole))
    }

    /// What is left of the d.c. component of a fault, as a share of its first
    /// peak. NaN where it is not [defined](Self::is_defined).
    pub(crate) fn of_the_fault(&self, seen: Seen<'_>) -> f64 {
        if !self.is_defined(seen) {
            return f64::NAN;
        }
        let now = seen.z.inv();
        // What a fault sees is at the conjugate frequency the conjugate, also
        // where a phase shifter turns what the sources have of it.
        let left = remains(now, self.angle, |k| {
            let there = seen.at[self.first + k].impedance.inv();
            [there, there.conj()]
        });
        left.norm() / now.norm()
    }

    /// The same of what the source at `row` with the impedance `own` has of
    /// the fault, which is `now` per unit of the driving voltage.
    ///
    /// For a source elsewhere than at the fault the
    /// [flows](crate::short_circuit::ShortCircuitOptions::flows) have to be
    /// asked for.
    pub(crate) fn of_a_source(
        &self,
        seen: Seen<'_>,
        row: usize,
        own: Complex64,
        now: Complex64,
    ) -> f64 {
        if !self.is_defined(seen) && !with_a_way_of_its_own(self.problem, seen, row, own) {
            return f64::NAN;
        }
        if now == Complex64::ZERO {
            return 0.0;
        }
        // Without the conjugate frequencies nothing in the network turns the
        // phases, and what a source has there is the conjugate.
        let share = |k| share_of_a_source(self.problem, seen, row, own, k);
        let left = remains(now, self.angle, |k| {
            let above = share(self.first + k);
            let below = match self.both {
                true => share(self.first + POLES.len() + k),
                false => above.conj(),
            };
            [above, below]
        });
        left.norm() / now.norm()
    }
}

/// Whether nothing of the network is on the way of the source at `row`, with
/// the impedance `own`, to the fault: what it feeds in decays by its own
/// resistance and inductance then, whatever the rest of the network is.
pub(crate) fn with_a_way_of_its_own(
    problem: &FaultProblem,
    seen: Seen<'_>,
    row: usize,
    own: Complex64,
) -> bool {
    row == seen.row && problem.fault_impedance[row] == Complex64::ZERO && !r_over_x(own).is_nan()
}

/// What the source at `row` with the impedance `own` at the frequency of the
/// network has of a fault at another frequency, number `k` of the problem, per
/// unit of the driving voltage.
pub(crate) fn share_of_a_source(
    problem: &FaultProblem,
    seen: Seen<'_>,
    row: usize,
    own: Complex64,
    k: usize,
) -> Complex64 {
    let (there, ratio) = (&seen.at[k], problem.other_frequencies[k].ratio);
    let observed = &problem.observed_at_other_frequencies;
    let transfer = match observed.binary_search(&row) {
        Ok(position) => there.transfer[position],
        Err(_) => {
            assert_eq!(row, seen.row, "the rows of the sources are observed");
            there.impedance - at_frequency(problem.fault_impedance[row], ratio)
        }
    };
    transfer / (there.impedance * at_frequency(own, ratio))
}

#[cfg(test)]
mod tests {
    use std::f64::consts::TAU;

    use super::*;

    #[test]
    fn the_rational_function_is_the_exponential_one_for_all_that_decays() {
        let rational = |x: f64| {
            let term = |&(pole, residue): &(Complex64, Complex64)| 2.0 * (residue / (x - pole)).re;
            POLES.iter().map(term).sum::<f64>()
        };
        let mut worst = rational(0.0) - 1.0;
        for k in -8000..8000 {
            let x = -(10.0_f64.powf(f64::from(k) / 1000.0));
            worst = f64::max(worst.abs(), (rational(x) - x.exp()).abs());
        }
        assert!((2.3e-8..2.4e-8).contains(&worst), "{worst}");
    }

    #[test]
    fn what_remains_of_two_loops_is_the_sum_of_theirs() {
        // two resistances and inductances in parallel, R/X = 0.05 and 1.5
        let loops = [Complex64::new(0.02, 0.4), Complex64::new(1.5, 1.0)];
        let admittance = |ratio: Complex64| -> Complex64 {
            loops.iter().map(|&z| at_frequency(z, ratio).inv()).sum()
        };
        for periods in [0.2, 1.0, 2.5, 5.0, 25.0] {
            let angle = TAU * periods;
            let frequencies = decay_frequencies(angle, true);
            let (above, below) = frequencies.split_at(POLES.len());
            let left = remains(admittance(Complex64::ONE), angle, |k| {
                [admittance(above[k]), admittance(below[k])]
            });
            // no current begins at once: the d.c. component of each is at
            // first the negative of the other, and decays with its own time
            // constant
            let decay = |z: Complex64| -z.inv() * (-angle * z.re / z.im).exp();
            let expected: Complex64 = loops.map(decay).iter().sum();
            let first = admittance(Complex64::ONE).norm();
            assert!((left - expected).norm() < 1e-7 * first, "{periods}");
            // the impedance that they are together says the same of itself
            let z = |ratio: Complex64| admittance(ratio).inv();
            let poles = POLES.iter().zip(above);
            assert!({ poles }.all(|(&(pole, _), &ratio)| has_a_decay(z(ratio), pole)));
        }
        // a pure inductance and a pure resistance are at the edge
        let (pole, _) = POLES[0];
        let [x, r] = [Complex64::new(0.0, 0.3), Complex64::new(0.3, 0.0)];
        let ratio = decay_frequencies(5.0, false)[0];
        assert!(
            [x, r]
                .iter()
                .all(|&z| has_a_decay(at_frequency(z, ratio), pole))
        );
        // a negative resistance or a capacitance is beyond
        for z in [Complex64::new(-0.01, 0.3), Complex64::new(0.01, -0.3)] {
            assert!(!has_a_decay(at_frequency(z, ratio), pole));
        }
    }
}
