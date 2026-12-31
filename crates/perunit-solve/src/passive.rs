//! A passive network factorized for faults, and what rounding makes of it.
//!
//! A diagonal entry of an admittance matrix is the sum of the admittances at
//! a row, and double precision holds no more than 1e-16 of it. Beside an
//! impedance of next to nothing that is what the others amount to: 3 MVA at
//! 110 kV for one of 1e-12 ohm. The network that is solved is another one
//! then, with a shunt of that size at the row. What such shunts at all rows
//! change of the voltages, `x` with `Y x = shunts` where the voltage is one,
//! is the share by which the impedances are off.
//!
//! With `4 eps` of its diagonal entry as the shunt of a row, the error in
//! 12 779 random networks with up to 380 such impedances, in chains, stars and
//! meshes, was a twentieth of that share in the median and 0.72 of it at the
//! most. Up to [`LARGEST_ROUNDING`] is accepted ([`Factorized::new`]).
//!
//! In the zero sequence a network can have next to no connection to earth:
//! its neutral is isolated, or a coil takes what the lines charge. Connections
//! of 1e-6 ohm, which are in use, make a hundredth there. But all that rounding
//! loses is what goes to earth, and that is known by itself. With it every
//! solution is improved until nothing is left of the error, but for what a
//! transformer of next to no impedance off its nominal ratio makes of it
//! ([`Factorized::of_a_sequence`]).

use perunit_numeric::{Complex64, CscMatrix, LARGEST_ROUNDING, SequenceMatrix};

use crate::fault::{ComplexLu, FaultError, is_nothing_beside};
use crate::linear::{LinearError, SparseLu};

/// The matrix of a network factorized, and where rounding spoils it.
#[derive(Debug)]
pub(crate) struct Factorized<L> {
    lu: ComplexLu<L>,
    /// For every row the one to blame if rounding decides what a fault there
    /// sees: a row of the same part of the network, at an impedance that is as
    /// good as zero. Empty if that is so nowhere.
    spoilt: Vec<Option<usize>>,
    /// What to improve the solutions with.
    exact: Option<Exact>,
    /// The parts of the network that nothing joins to earth, if there are any.
    open: Option<Open>,
}

impl<L: SparseLu> Factorized<L> {
    /// The usual impedances are so far from all this that one solve more would
    /// be a waste. It is made if a shunt is worth a volt-ampere.
    pub(crate) fn new(matrix: &CscMatrix<Complex64>, base_mva: f64) -> Result<Self, FaultError> {
        Self::after(None, matrix, base_mva)
    }

    /// The same with the analysis that was made for `before`, a matrix with the
    /// same pattern.
    ///
    /// An impedance that is far too small makes the matrix singular as a whole.
    /// With the shunts that rounding amounts to it is not, and the part of the
    /// network with the impedance is spoilt like that with a larger one.
    pub(crate) fn after(
        before: Option<Self>,
        matrix: &CscMatrix<Complex64>,
        base_mva: f64,
    ) -> Result<Self, FaultError> {
        /// What a shunt may take at the nominal voltage in any network, in MVA.
        const LEAST_MVA: f64 = 1e-6;
        let mut shunts = shunts_of_rounding(matrix);
        for shunt in &mut shunts {
            if *shunt * base_mva < LEAST_MVA {
                *shunt = 0.0;
            }
        }
        let any = shunts.iter().any(|&shunt| shunt > 0.0);
        let lu = match before {
            Some(Self { mut lu, .. }) => lu.factorize(matrix).map(|()| lu),
            None => ComplexLu::new(matrix),
        };
        let lu = match lu {
            Err(LinearError::Singular { .. }) if any => {
                ComplexLu::new(&with_shunts(matrix, &mut shunts))
            }
            other => other,
        };
        let mut new = Self {
            lu: lu.map_err(FaultError::Singular)?,
            spoilt: Vec::new(),
            exact: None,
            open: None,
        };
        if any {
            let change = new.raised_by(&shunts)?;
            let fine = |row: usize| change[row] <= LARGEST_ROUNDING;
            if !(0..change.len()).all(fine) {
                new.spoilt = blamed(&parts(matrix), &shunts, &change, fine);
            }
        }
        Ok(new)
    }

    /// The matrix of a sequence in which little may go to earth, or nothing.
    ///
    /// Where nothing returns a current the voltages that go without one are all
    /// there is to find. They are those that a source holds behind an
    /// admittance at one row, as large as those that are there: it has nothing
    /// to deliver, and with it the matrix is one like any other. That takes a
    /// row that has one of these voltages. At one that has next to none beside
    /// the others the matrix is as good as singular still, but it shows where
    /// they are.
    pub(crate) fn of_a_sequence(
        network: &SequenceMatrix,
        base_mva: f64,
    ) -> Result<Self, FaultError> {
        /// The share of the largest voltage of a part that is enough.
        const ENOUGH: f64 = 0.1;
        if !network.none_returns.contains(&true) {
            return Self::with_a_way_to_earth(network, base_mva);
        }
        let part = parts(&network.y);
        // at the first row of every part to begin with, which stands for it
        let is_first = |row: usize| part[row] == row && network.none_returns[row];
        let mut at: Vec<bool> = (0..part.len()).map(is_first).collect();
        let (mut new, mut v) = Self::held(network, base_mva, &at)?;
        let mut largest: Vec<usize> = (0..part.len()).collect();
        for (row, &part) in part.iter().enumerate() {
            if v[row].norm() > v[largest[part]].norm() {
                largest[part] = row;
            }
        }
        let has_next_to_none =
            |&row: &usize| is_first(row) && v[row].norm() < ENOUGH * v[largest[row]].norm();
        let elsewhere: Vec<usize> = (0..part.len()).filter(has_next_to_none).collect();
        if !elsewhere.is_empty() {
            for row in elsewhere {
                (at[row], at[largest[row]]) = (false, true);
            }
            (new, v) = Self::held(network, base_mva, &at)?;
        }
        let here = network.none_returns.clone();
        new.open = Some(Open { here, part, v });
        Ok(new)
    }

    /// The network with a source of one behind an admittance `at` some rows,
    /// and the voltages that these make.
    fn held(
        network: &SequenceMatrix,
        base_mva: f64,
        at: &[bool],
    ) -> Result<(Self, Vec<Complex64>), FaultError> {
        let n = at.len();
        let mut sources = vec![Complex64::ZERO; n];
        for (row, col, y) in network.y.entries() {
            if row == col && at[row] {
                sources[row] += y.norm();
            }
        }
        let with_them = sources.iter().enumerate().map(|(row, &y)| (row, row, y));
        let entries: Vec<_> = network.y.entries().chain(with_them).collect();
        let to_earth = network
            .to_earth
            .iter()
            .zip(&sources)
            .map(|(y, own)| y + own);
        let with_them = SequenceMatrix {
            y: CscMatrix::from_triplets(n, n, &entries),
            to_earth: to_earth.collect(),
            ..network.clone()
        };
        let mut new = Self::with_a_way_to_earth(&with_them, base_mva)?;
        let mut v = sources;
        new.solve_in_place(&mut v).map_err(FaultError::Singular)?;
        Ok((new, v))
    }

    /// The matrix of a sequence in which something goes to earth from every row.
    ///
    /// Rounding is all that a fault sees of a network that a coil compensates
    /// exactly: its matrix is singular or as good as that. What it leaves for
    /// the fault is nothing beside what the coil and the lines carry, and is
    /// taken as it comes where rounding is less than a thousandth of these.
    fn with_a_way_to_earth(network: &SequenceMatrix, base_mva: f64) -> Result<Self, FaultError> {
        /// The share that rounding may have without more ado.
        const NOTHING: f64 = 1e-9;
        /// The share up to which every solution can be improved, by a digit
        /// at least each time.
        const LARGEST: f64 = 0.1;
        /// The share of what coils and lines carry that is nothing.
        const TUNED: f64 = 1e-3;
        /// What goes to earth at the nominal voltage that is as good as
        /// nothing, in MVA.
        const LEAST_MVA: f64 = 1e-9;

        let mut shunts = shunts_of_rounding(&network.y);
        let lu = match ComplexLu::new(&network.y) {
            // A loss that is no less than what rounding does makes it regular.
            Err(LinearError::Singular { .. }) => {
                ComplexLu::new(&with_shunts(&network.y, &mut shunts))
            }
            other => other,
        };
        let mut new = Self {
            lu: lu.map_err(FaultError::Singular)?,
            spoilt: Vec::new(),
            exact: None,
            open: None,
        };
        let change = new.raised_by(&shunts)?;
        if change.iter().all(|&share| share <= NOTHING) {
            return Ok(new);
        }
        // what no improvement takes away
        let stays = new.raised_by(&network.unsure)?;
        let fine = |row: usize, nothing: f64| {
            change[row] <= nothing.max(LARGEST) && stays[row] <= nothing.max(LARGEST_ROUNDING)
        };
        if !(0..change.len()).all(|row| fine(row, 0.0)) {
            // As many times what is left of them do all currents to earth
            // come to if none cancels another; without those rows at which
            // the ratio of a transformer looks like one.
            let ways = network.to_earth.iter().zip(&network.unsure);
            let earth: Vec<f64> = ways
                .map(|(y, &unsure)| if unsure > 0.0 { 0.0 } else { y.norm() })
                .collect();
            let cancelled = new.raised_by(&earth)?;
            let part = parts(&network.y);
            let mut in_part = vec![0.0; shunts.len()];
            for (&part, shunt) in part.iter().zip(&shunts) {
                in_part[part] += shunt * base_mva;
            }
            new.spoilt = blamed(&part, &shunts, &change, |row| {
                fine(row, TUNED * cancelled[row]) || in_part[part[row]] <= LEAST_MVA
            });
        }
        new.exact = Some(Exact {
            y: network.y.clone(),
            to_earth: network.to_earth.clone(),
        });
        Ok(new)
    }

    /// The column `row` of the inverse: the voltages that a current of one fed
    /// in there raises.
    ///
    /// # Errors
    ///
    /// Rounding decides what a fault at this row sees.
    pub(crate) fn column(&mut self, row: usize) -> Result<Vec<Complex64>, FaultError> {
        let mut out = vec![Complex64::ZERO; self.lu.n()];
        self.column_into(row, &mut out)?;
        Ok(out)
    }

    /// Writes the column `row` of the inverse into `out`.
    pub(crate) fn column_into(
        &mut self,
        row: usize,
        out: &mut [Complex64],
    ) -> Result<(), FaultError> {
        if let Some(&Some(row)) = self.spoilt.get(row) {
            return Err(FaultError::AsGoodAsZero { row });
        }
        self.column_all_the_same_into(row, out)
    }

    /// The column `row` of the inverse for a source: what it is good for is
    /// for the fault to say, in its part of the network.
    pub(crate) fn column_of_a_source(&mut self, row: usize) -> Result<Vec<Complex64>, FaultError> {
        let mut out = vec![Complex64::ZERO; self.lu.n()];
        self.column_all_the_same_into(row, &mut out)?;
        Ok(out)
    }

    fn column_all_the_same_into(
        &mut self,
        row: usize,
        out: &mut [Complex64],
    ) -> Result<(), FaultError> {
        if let Some(open) = self.open.as_ref().filter(|open| open.here[row]) {
            return open.column_into(row, out);
        }
        out.fill(Complex64::ZERO);
        out[row] = Complex64::ONE;
        self.solve_in_place(out).map_err(FaultError::Singular)
    }

    /// The magnitudes of the voltages that such currents raise.
    fn raised_by(&mut self, currents: &[f64]) -> Result<Vec<f64>, FaultError> {
        let mut x: Vec<Complex64> = currents.iter().map(|&i| i.into()).collect();
        self.lu
            .solve_in_place(&mut x)
            .map_err(FaultError::Singular)?;
        Ok(x.into_iter().map(|x| x.norm()).collect())
    }

    /// Solves `Y x = b` in place, again and again for what is left of `b`
    /// where rounding matters.
    fn solve_in_place(&mut self, x: &mut [Complex64]) -> Result<(), LinearError> {
        let Some(exact) = &self.exact else {
            return self.lu.solve_in_place(x);
        };
        let b = x.to_vec();
        self.lu.solve_in_place(x)?;
        let size = |x: &[Complex64]| x.iter().map(|x| x.norm()).fold(0.0, f64::max);
        // Every step is about as many times smaller than the one before, so
        // that the last one that counts is known without another solve.
        let (mut last, mut next) = (1.0, 1.0);
        while next > 1e-13 {
            let mut step = exact.left(&b, x);
            self.lu.solve_in_place(&mut step)?;
            let share = size(&step) / size(x);
            // No more to be had: for one that is tuned exactly from the start,
            // where every step is as large as the one before.
            if share.is_nan() || share > 0.5 * last {
                break;
            }
            for (x, step) in x.iter_mut().zip(step) {
                *x += step;
            }
            (last, next) = (share, share * share / last);
        }
        Ok(())
    }
}

/// The parts of a network that nothing joins to earth.
#[derive(Debug)]
struct Open {
    /// Which rows are in one.
    here: Vec<bool>,
    /// For every row the one that stands for its part.
    part: Vec<usize>,
    /// The voltages that go without a current from outside, to one factor for
    /// each part.
    v: Vec<Complex64>,
}

impl Open {
    /// What a fault sees there, per unit. It is infinite; beside this every
    /// other impedance is nothing, and what it draws is none.
    const IMPEDANCE: f64 = 1e20;

    /// Writes into `out` the voltages that a current of one raises that is fed
    /// in at `row`.
    ///
    /// # Errors
    ///
    /// The voltages that go without a current are none at this row, of all.
    /// Whatever they are, a fault does not get the voltage there that it needs.
    fn column_into(&self, row: usize, out: &mut [Complex64]) -> Result<(), FaultError> {
        let one = Self::IMPEDANCE / self.v[row];
        let mut largest: f64 = 0.0;
        for ((out, v), &part) in out.iter_mut().zip(&self.v).zip(&self.part) {
            *out = match part == self.part[row] {
                true => v * one,
                false => Complex64::ZERO,
            };
            if part == self.part[row] {
                largest = largest.max(v.norm());
            }
        }
        match is_nothing_beside(self.v[row], largest) {
            true => Err(FaultError::Unlimited { row }),
            false => Ok(()),
        }
    }
}

/// A network with what goes to earth known by itself.
#[derive(Debug)]
struct Exact {
    y: CscMatrix<Complex64>,
    to_earth: Vec<Complex64>,
}

impl Exact {
    /// What `x` leaves of `b`: `b - Y x`, by the differences of the voltages
    /// between two rows and without the diagonal of the matrix.
    fn left(&self, b: &[Complex64], x: &[Complex64]) -> Vec<Complex64> {
        let to_earth = self.to_earth.iter().zip(x).map(|(y, x)| y * x);
        let mut left: Vec<Complex64> = b.iter().zip(to_earth).map(|(b, i)| b - i).collect();
        for (row, col, y) in self.y.entries() {
            if row != col {
                left[row] -= y * (x[col] - x[row]);
            }
        }
        left
    }
}

/// For every row the admittance to earth that the rounding of the matrix may
/// amount to there.
fn shunts_of_rounding(matrix: &CscMatrix<Complex64>) -> Vec<f64> {
    let mut shunts = vec![0.0; matrix.nrows()];
    // beside the diagonal entry stand as large ones for the same branches
    for (row, _, y) in matrix.entries() {
        shunts[row] += 2.0 * f64::EPSILON * y.norm();
    }
    shunts
}

/// The matrix with the shunts of its rounding in it. That there may be as much
/// again is what the `shunts` say then.
fn with_shunts(matrix: &CscMatrix<Complex64>, shunts: &mut [f64]) -> CscMatrix<Complex64> {
    let mut entries: Vec<_> = matrix.entries().collect();
    for (row, shunt) in shunts.iter_mut().enumerate() {
        if *shunt > 0.0 {
            entries.push((row, row, (*shunt).into()));
        }
        *shunt *= 2.0;
    }
    CscMatrix::from_triplets(shunts.len(), shunts.len(), &entries)
}

/// For every row of a part of the network in which one is not `fine` the one
/// to blame: where a large shunt meets a network that it changes.
fn blamed(
    part: &[usize],
    shunts: &[f64],
    change: &[f64],
    fine: impl Fn(usize) -> bool,
) -> Vec<Option<usize>> {
    let mut spoilt = vec![false; part.len()];
    for (row, &part) in part.iter().enumerate() {
        spoilt[part] |= !fine(row);
    }
    let mut worst: Vec<Option<usize>> = vec![None; part.len()];
    let blame = |row: usize| shunts[row] * change[row];
    for (row, &part) in part.iter().enumerate() {
        let worse = |so_far: usize| blame(row).total_cmp(&blame(so_far)).is_ge();
        if spoilt[part] && worst[part].is_none_or(worse) {
            worst[part] = Some(row);
        }
    }
    part.iter().map(|&part| worst[part]).collect()
}

/// The matrix of the negative or the zero sequence factorized, for the rows of
/// the problem.
#[derive(Debug)]
pub(crate) struct Sequence<L> {
    /// For every row of the problem its row in the matrix, if it has one.
    row: Vec<Option<usize>>,
    /// `None` if there is no row in it.
    network: Option<Factorized<L>>,
}

impl<L: SparseLu> Sequence<L> {
    pub(crate) fn new(network: &SequenceMatrix, base_mva: f64) -> Result<Self, FaultError> {
        let row = network.row.clone();
        let network = match row.iter().any(Option::is_some) {
            true => {
                let network = Factorized::of_a_sequence(network, base_mva);
                Some(network.map_err(|err| of_the_problem(err, &row))?)
            }
            false => None,
        };
        Ok(Self { row, network })
    }

    /// The column `row` of the inverse at every row of the problem, zero at
    /// one that is not in the matrix; `None` if `row` itself is not.
    ///
    /// # Errors
    ///
    /// Rounding decides what a fault at this row sees.
    pub(crate) fn column(&mut self, row: usize) -> Result<Option<Vec<Complex64>>, FaultError> {
        self.at_all_rows(row, Factorized::column)
    }

    /// The same for a source: see [`Factorized::column_of_a_source`].
    pub(crate) fn column_of_a_source(
        &mut self,
        row: usize,
    ) -> Result<Option<Vec<Complex64>>, FaultError> {
        self.at_all_rows(row, Factorized::column_of_a_source)
    }

    fn at_all_rows(
        &mut self,
        row: usize,
        column: fn(&mut Factorized<L>, usize) -> Result<Vec<Complex64>, FaultError>,
    ) -> Result<Option<Vec<Complex64>>, FaultError> {
        let (Some(network), Some(own)) = (&mut self.network, self.row[row]) else {
            return Ok(None);
        };
        let column = column(network, own).map_err(|err| of_the_problem(err, &self.row))?;
        let at = |row: &Option<usize>| row.map_or(Complex64::ZERO, |row| column[row]);
        Ok(Some(self.row.iter().map(at).collect()))
    }
}

/// The error of a matrix that holds some rows of a problem only, `rows`
/// saying which row of the problem is which of the matrix: with the row of
/// the problem.
fn of_the_problem(err: FaultError, rows: &[Option<usize>]) -> FaultError {
    let there = |row: usize| rows.iter().position(|&there| there == Some(row));
    match err {
        FaultError::Singular(LinearError::Singular { column }) => {
            FaultError::Singular(LinearError::Singular {
                column: column.and_then(there),
            })
        }
        FaultError::AsGoodAsZero { row } => FaultError::AsGoodAsZero {
            row: there(row).expect("every row of the matrix is one of the problem"),
        },
        other => other,
    }
}

/// The part of the network every row is in, as the smallest row of it.
pub(crate) fn parts(y: &CscMatrix<Complex64>) -> Vec<usize> {
    let mut part: Vec<usize> = (0..y.ncols()).collect();
    fn find(part: &mut [usize], mut x: usize) -> usize {
        while part[x] != x {
            part[x] = part[part[x]];
            x = part[x];
        }
        x
    }
    for (row, col, y) in y.entries() {
        if row != col && y != Complex64::ZERO {
            let (a, b) = (find(&mut part, row), find(&mut part, col));
            part[a.max(b)] = a.min(b);
        }
    }
    (0..part.len()).map(|row| find(&mut part, row)).collect()
}

#[cfg(all(test, any(feature = "faer", feature = "klu")))]
pub(crate) mod tests {
    use super::*;
    use crate::linear::DefaultLu;

    /// A sequence with what its matrix says goes to earth, which is right
    /// where no impedance is as good as zero.
    pub(crate) fn sequence(y: CscMatrix<Complex64>, row: Vec<Option<usize>>) -> SequenceMatrix {
        let mut to_earth = vec![Complex64::ZERO; y.nrows()];
        for (row, _, y) in y.entries() {
            to_earth[row] += y;
        }
        let unsure = vec![0.0; y.nrows()];
        let none_returns = vec![false; y.nrows()];
        SequenceMatrix {
            y,
            row,
            to_earth,
            unsure,
            none_returns,
        }
    }

    /// Numbers between 0 and 1, the same ones every time.
    fn numbers(mut state: u64) -> impl FnMut() -> f64 {
        move || {
            state = state
                .wrapping_mul(6_364_136_223_846_793_005)
                .wrapping_add(1_442_695_040_888_963_407);
            (state >> 33) as f64 / (1u64 << 31) as f64
        }
    }

    /// What joins two rows, by its admittance, and what one has to earth.
    #[derive(Default, Clone)]
    struct Drawn {
        between: Vec<(usize, usize, Complex64)>,
        to_earth: Vec<Complex64>,
    }

    impl Drawn {
        fn matrix(&self) -> SequenceMatrix {
            let n = self.to_earth.len();
            let own = self.to_earth.iter().enumerate();
            let mut entries: Vec<_> = own.map(|(row, &y)| (row, row, y)).collect();
            for &(a, b, y) in &self.between {
                entries.extend([(a, a, y), (b, b, y), (a, b, -y), (b, a, -y)]);
            }
            SequenceMatrix {
                y: CscMatrix::from_triplets(n, n, &entries),
                row: (0..n).map(Some).collect(),
                to_earth: self.to_earth.clone(),
                unsure: vec![0.0; n],
                none_returns: vec![false; n],
            }
        }

        /// The same with the rows as one that are one `at`.
        fn joined(&self, at: &[usize]) -> Self {
            let mut to_earth = vec![Complex64::ZERO; at.iter().max().unwrap() + 1];
            for (&at, y) in at.iter().zip(&self.to_earth) {
                to_earth[at] += y;
            }
            let between = self.between.iter().map(|&(a, b, y)| (at[a], at[b], y));
            let between = between.filter(|&(a, b, _)| a != b).collect();
            Self { between, to_earth }
        }
    }

    #[test]
    fn beside_next_to_no_impedance_a_network_without_a_neutral_is_right_or_refused() {
        // 110 kV on a base of 1 MVA: overhead lines at random with what they
        // charge, a coil that takes nearly all of it or none, and joints of
        // next to no impedance, some of which charge as well: right is what
        // comes out with the rows that they join as one.
        let mut random = numbers(7);
        let (mut right, mut refused, mut improved, mut worst) = (0, 0, 0, 0.0_f64);
        for round in 0..2000 {
            let n = 3 + 10f64.powf(1.8 * random()) as usize;
            let joint_ohm = 10f64.powf(-4.0 - 8.0 * random());
            let share = 0.2 + 0.7 * random();
            let mut drawn = Drawn {
                between: Vec::new(),
                to_earth: vec![Complex64::ZERO; n],
            };
            let mut at = vec![0];
            for k in 1..n {
                let to = (random() * k as f64) as usize;
                if k > 1 && random() < share {
                    let ohm = Complex64::from_polar(joint_ohm * (0.3 + random()), 1.57 * random());
                    drawn.between.push((k, to, 12_100.0 / ohm));
                    if random() < 0.5 {
                        // it charges a little itself
                        drawn.to_earth[k] += Complex64::new(0.0, 0.01 * random());
                    }
                    at.push(at[to]);
                } else {
                    let km = 1.0 + 20.0 * random();
                    let ohm = Complex64::new(0.3, 1.2) * km;
                    drawn.between.push((k, to, 12_100.0 / ohm));
                    for end in [k, to] {
                        drawn.to_earth[end] += Complex64::new(0.0, 12_100.0 * 0.8e-6 * km);
                    }
                    at.push(at.iter().max().unwrap() + 1);
                }
            }
            if round % 2 == 0 {
                let charged: Complex64 = drawn.to_earth.iter().sum();
                let left = 10f64.powf(-3.5 * random());
                drawn.to_earth[0] -= charged * Complex64::new(1.0 - left, left);
            }
            let network = drawn.matrix();
            let as_one = drawn.joined(&at);
            // without joints no more than the rounding of the solution is in it
            let mut expected =
                Factorized::<DefaultLu>::of_a_sequence(&as_one.matrix(), 1.0).unwrap();
            let mut found = Factorized::<DefaultLu>::of_a_sequence(&network, 1.0).unwrap();
            improved += usize::from(found.exact.is_some());
            for row in 0..n {
                let expected = expected.column(at[row]).unwrap();
                match found.column(row) {
                    Ok(column) => {
                        right += 1;
                        for (z, &at_one) in column.iter().zip(&at) {
                            let off = (z - expected[at_one]).norm();
                            worst = worst.max(off / expected[at[row]].norm());
                        }
                    }
                    Err(FaultError::AsGoodAsZero { row }) => {
                        refused += 1;
                        let joints = at.iter().filter(|&&other| other == at[row]).count();
                        assert!(joints > 1 && joint_ohm < 1e-5, "{joint_ohm}");
                    }
                    Err(other) => panic!("{other}"),
                }
            }
        }
        assert!(right > 10_000 && refused > 1000, "{right}, {refused}");
        assert!(improved > 1000, "{improved}");
        // the impedance of the joints is all that they differ by
        assert!(worst < 1e-5, "{worst}");
    }

    #[test]
    fn what_a_ratio_leaves_to_earth_is_not_improved_and_no_way_to_earth() {
        // Behind a transformer 5 % off its nominal ratio is all that goes to
        // earth, 1e-3; the two ends of it seem to have fifty times its
        // admittance to earth.
        let network = |between: f64, unsure: f64| {
            let y = Complex64::new(0.0, -between);
            let ratio = 1.05;
            let there = Complex64::new(0.0, 1e-3);
            let [own, transfer] = [y / (ratio * ratio), -y / ratio];
            let entries = [
                (0, 0, own),
                (0, 1, transfer),
                (1, 0, transfer),
                (1, 1, y + there),
            ];
            SequenceMatrix {
                y: CscMatrix::from_triplets(2, 2, &entries),
                row: vec![Some(0), Some(1)],
                to_earth: vec![own + transfer, y + transfer + there],
                unsure: vec![unsure * f64::EPSILON * between; 2],
                none_returns: vec![false; 2],
            }
        };
        let column = |between: f64, unsure: f64| {
            Factorized::<DefaultLu>::of_a_sequence(&network(between, unsure), 1.0)
                .unwrap()
                .column(0)
        };
        let expected = 1.05 * 1.05 / 1e-3;
        for between in [1.0, 1e3, 1e6, 1e8] {
            let z = column(between, 4.0).unwrap()[0].im;
            assert!((z / -expected - 1.0).abs() < 1.1e-3, "{between}: {z}");
        }
        // beside this one rounding makes a tenth of what goes to earth
        assert!(matches!(
            column(1e11, 4.0),
            Err(FaultError::AsGoodAsZero { .. })
        ));
        // which only he knows who made the matrix
        assert!((column(1e11, 0.0).unwrap()[0].im / -expected - 1.0).abs() > 1e-3);
    }

    #[test]
    fn where_nothing_returns_a_current_its_voltages_go_without_one() {
        // Rows 1 and 2 are joined by an impedance and by another one that has
        // `ratio` times the voltage at 2 on its side of 1; rows 0 and 3 hang on
        // them, 3 by next to no impedance. Row 4 is another network, with a way
        // to earth. What goes in comes out, and 1 is lifted by as much as
        // leaves no current: y (v1 - v2) + z (v1 - ratio v2) = 0.
        let (y, beside) = (Complex64::new(0.3, -1.1), Complex64::new(0.5, -2.0));
        let ratio = Complex64::from_polar(1.05, 0.1);
        let network = |ratio: Complex64, joint: f64| {
            let joint = Complex64::new(0.0, -joint);
            let mut entries = vec![(4, 4, Complex64::new(0.0, -2.0))];
            let mut to_earth = vec![Complex64::ZERO; 5];
            to_earth[4] = entries[0].2;
            for (a, b, y) in [(0, 1, y), (1, 2, y), (2, 3, joint)] {
                entries.extend([(a, a, y), (b, b, y), (a, b, -y), (b, a, -y)]);
            }
            let transfer = -beside * ratio;
            entries.extend([(1, 1, beside), (1, 2, transfer), (2, 1, -beside)]);
            entries.push((2, 2, -transfer));
            to_earth[1] = beside + transfer;
            to_earth[2] = -beside - transfer;
            SequenceMatrix {
                y: CscMatrix::from_triplets(5, 5, &entries),
                row: (0..5).map(Some).collect(),
                to_earth,
                unsure: vec![0.0; 5],
                none_returns: vec![true, true, true, true, false],
            }
        };
        let lifted = (y + beside * ratio) / (y + beside);
        for joint in [1.0, 1e6, 1e10, 1e13] {
            let mut found =
                Factorized::<DefaultLu>::of_a_sequence(&network(ratio, joint), 1.0).unwrap();
            for (row, at_one) in [
                (0, lifted),
                (1, lifted),
                (2, Complex64::ONE),
                (3, Complex64::ONE),
            ] {
                let column = found.column(row).unwrap();
                assert_eq!(column[4], Complex64::ZERO);
                for (z, v) in column
                    .iter()
                    .zip([lifted, lifted, Complex64::ONE, Complex64::ONE])
                {
                    assert!((z / 1e20 - v / at_one).norm() < 1e-12, "{joint}: {z}");
                }
            }
            // the other network is what it was
            let own = found.column(4).unwrap();
            assert!((own[4] - Complex64::new(0.0, 0.5)).norm() < 1e-15);
            assert!(own[..4].iter().all(|&z| z == Complex64::ZERO));
        }
        // beside this one rounding decides
        let mut spoilt =
            Factorized::<DefaultLu>::of_a_sequence(&network(ratio, 1e16), 1.0).unwrap();
        assert!(matches!(
            spoilt.column(0),
            Err(FaultError::AsGoodAsZero { .. })
        ));
        assert!(spoilt.column(4).is_ok());
        // With this ratio the voltages that go without a current are none at 0
        // and 1. A fault needs one there, and it can only be had with others
        // that nothing limits. Elsewhere it is one like any other, and so are
        // those in a network beside this one.
        let beside_the_usual = |first: SequenceMatrix, joint: f64| {
            let usual = network(ratio, joint);
            let there = usual.y.entries().map(|(row, col, y)| (row + 5, col + 5, y));
            let entries: Vec<_> = first.y.entries().chain(there).collect();
            SequenceMatrix {
                y: CscMatrix::from_triplets(10, 10, &entries),
                row: (0..10).map(Some).collect(),
                to_earth: [first.to_earth, usual.to_earth].concat(),
                unsure: vec![0.0; 10],
                none_returns: [first.none_returns, usual.none_returns].concat(),
            }
        };
        for joint in [1.0, 1e6, 1e10] {
            for (off, is_there) in [(0.0, false), (1e-12, false), (1e-3, true)] {
                let odd = network(-y / beside * (1.0 + off), joint);
                let both = beside_the_usual(odd, joint);
                let mut found = Factorized::<DefaultLu>::of_a_sequence(&both, 1.0).unwrap();
                for row in [0, 1] {
                    match found.column(row) {
                        Ok(column) => assert!(is_there && column[row].norm() > 0.999e20),
                        Err(err) => {
                            assert!(!is_there && err == FaultError::Unlimited { row }, "{err}");
                        }
                    }
                }
                let column = found.column(2).unwrap();
                assert!(column[0].norm() / 1e20 < 1.1 * off + 1e-12, "{}", column[0]);
                assert!((column[3] / 1e20 - Complex64::ONE).norm() < 1e-12);
                let column = found.column(8).unwrap();
                assert!((column[5] / 1e20 - lifted).norm() < 1e-12, "{}", column[5]);
                assert!((column[7] / 1e20 - Complex64::ONE).norm() < 1e-12);
            }
        }
    }
}
