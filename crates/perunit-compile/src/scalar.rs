//! The numbers element models compute with.
//!
//! An element model is written once, over any [`Real`]. Evaluated on `f64` it
//! gives the admittances of the power-flow problem; evaluated on [`Dual`]
//! numbers it gives, in the same pass and from the same formulas, their
//! derivatives with respect to the element's parameters
//! ([ADR-0006](../../../docs/adr/0006-generic-element-models.md)).

use std::fmt::Debug;
use std::ops::{Add, Div, Mul, Neg, Sub};

use perunit_numeric::Complex64;

/// A real number an element model can compute with.
pub trait Real:
    Copy
    + Debug
    + PartialEq
    + Add<Output = Self>
    + Sub<Output = Self>
    + Mul<Output = Self>
    + Div<Output = Self>
    + Neg<Output = Self>
{
    /// A number that does not depend on any parameter.
    fn constant(value: f64) -> Self;
    /// The value, without derivatives.
    fn value(self) -> f64;
    /// The square root.
    fn sqrt(self) -> Self;
    /// Sine and cosine.
    fn sin_cos(self) -> (Self, Self);
    /// The angle of the point `(x, self)`, in radians.
    fn atan2(self, x: Self) -> Self;
    /// The arc sine, in radians.
    fn asin(self) -> Self;

    /// The square root of a number that is positive, and 0, as a constant,
    /// of one that is not.
    fn sqrt_or_zero(self) -> Self {
        if self.value() > 0.0 {
            self.sqrt()
        } else {
            Self::constant(0.0)
        }
    }
}

impl Real for f64 {
    fn constant(value: f64) -> Self {
        value
    }
    fn value(self) -> f64 {
        self
    }
    fn sqrt(self) -> Self {
        f64::sqrt(self)
    }
    fn sin_cos(self) -> (Self, Self) {
        f64::sin_cos(self)
    }
    fn atan2(self, x: Self) -> Self {
        f64::atan2(self, x)
    }
    fn asin(self) -> Self {
        f64::asin(self)
    }
}

/// A value together with its derivatives with respect to `N` parameters
/// (forward-mode automatic differentiation).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Dual<const N: usize> {
    /// The value.
    pub value: f64,
    /// Its derivative with respect to each parameter.
    pub derivative: [f64; N],
}

impl<const N: usize> Dual<N> {
    /// Parameter number `index`, at `value`.
    ///
    /// # Panics
    ///
    /// Panics if `index` is not below `N`.
    pub fn variable(value: f64, index: usize) -> Self {
        let mut derivative = [0.0; N];
        derivative[index] = 1.0;
        Self { value, derivative }
    }

    fn map(self, value: f64, slope: f64) -> Self {
        Self {
            value,
            derivative: self.derivative.map(|d| d * slope),
        }
    }

    fn zip(self, other: Self, value: f64, with: impl Fn(f64, f64) -> f64) -> Self {
        let mut derivative = [0.0; N];
        for (out, (a, b)) in derivative
            .iter_mut()
            .zip(self.derivative.into_iter().zip(other.derivative))
        {
            *out = with(a, b);
        }
        Self { value, derivative }
    }
}

impl<const N: usize> Add for Dual<N> {
    type Output = Self;
    fn add(self, other: Self) -> Self {
        self.zip(other, self.value + other.value, |a, b| a + b)
    }
}

impl<const N: usize> Sub for Dual<N> {
    type Output = Self;
    fn sub(self, other: Self) -> Self {
        self.zip(other, self.value - other.value, |a, b| a - b)
    }
}

#[allow(clippy::suspicious_arithmetic_impl, reason = "the product rule adds")]
impl<const N: usize> Mul for Dual<N> {
    type Output = Self;
    fn mul(self, other: Self) -> Self {
        let (x, y) = (self.value, other.value);
        self.zip(other, x * y, |a, b| a * y + x * b)
    }
}

#[allow(
    clippy::suspicious_arithmetic_impl,
    reason = "the quotient rule subtracts and multiplies"
)]
impl<const N: usize> Div for Dual<N> {
    type Output = Self;
    fn div(self, other: Self) -> Self {
        let (x, y) = (self.value, other.value);
        self.zip(other, x / y, |a, b| (a * y - x * b) / (y * y))
    }
}

impl<const N: usize> Neg for Dual<N> {
    type Output = Self;
    fn neg(self) -> Self {
        self.map(-self.value, -1.0)
    }
}

impl<const N: usize> Real for Dual<N> {
    fn constant(value: f64) -> Self {
        Self {
            value,
            derivative: [0.0; N],
        }
    }
    fn value(self) -> f64 {
        self.value
    }
    fn sqrt(self) -> Self {
        let root = self.value.sqrt();
        self.map(root, 0.5 / root)
    }
    fn sin_cos(self) -> (Self, Self) {
        let (sin, cos) = self.value.sin_cos();
        (self.map(sin, cos), self.map(cos, -sin))
    }
    fn atan2(self, x: Self) -> Self {
        let (y, x0) = (self.value, x.value);
        let norm = x0 * x0 + y * y;
        self.zip(x, y.atan2(x0), |dy, dx| (x0 * dy - y * dx) / norm)
    }
    fn asin(self) -> Self {
        self.map(
            self.value.asin(),
            1.0 / (1.0 - self.value * self.value).sqrt(),
        )
    }
}

/// A complex number over any [`Real`].
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Cx<T> {
    /// Real part.
    pub re: T,
    /// Imaginary part.
    pub im: T,
}

impl<T: Real> Cx<T> {
    /// `re + j im`.
    pub fn new(re: T, im: T) -> Self {
        Self { re, im }
    }

    /// Zero.
    pub fn zero() -> Self {
        Self::new(T::constant(0.0), T::constant(0.0))
    }

    /// `magnitude * exp(j angle)`, the angle in radians.
    pub fn from_polar(magnitude: T, angle: T) -> Self {
        let (sin, cos) = angle.sin_cos();
        Self::new(magnitude * cos, magnitude * sin)
    }

    /// The complex conjugate.
    pub fn conj(self) -> Self {
        Self::new(self.re, -self.im)
    }

    /// The reciprocal.
    pub fn inv(self) -> Self {
        let norm = self.re * self.re + self.im * self.im;
        Self::new(self.re / norm, -self.im / norm)
    }

    /// The number times a real factor.
    pub fn scale(self, factor: T) -> Self {
        Self::new(self.re * factor, self.im * factor)
    }

    /// The value as a plain complex number, without derivatives.
    pub fn value(self) -> Complex64 {
        Complex64::new(self.re.value(), self.im.value())
    }
}

impl<T: Real> Add for Cx<T> {
    type Output = Self;
    fn add(self, other: Self) -> Self {
        Self::new(self.re + other.re, self.im + other.im)
    }
}

impl<T: Real> Sub for Cx<T> {
    type Output = Self;
    fn sub(self, other: Self) -> Self {
        Self::new(self.re - other.re, self.im - other.im)
    }
}

impl<T: Real> Mul for Cx<T> {
    type Output = Self;
    fn mul(self, other: Self) -> Self {
        Self::new(
            self.re * other.re - self.im * other.im,
            self.re * other.im + self.im * other.re,
        )
    }
}

#[allow(
    clippy::suspicious_arithmetic_impl,
    reason = "division is multiplication by the reciprocal"
)]
impl<T: Real> Div for Cx<T> {
    type Output = Self;
    fn div(self, other: Self) -> Self {
        self * other.inv()
    }
}

impl<T: Real> Neg for Cx<T> {
    type Output = Self;
    fn neg(self) -> Self {
        Self::new(-self.re, -self.im)
    }
}
