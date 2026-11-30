//! The kernel's memory promise, checked: once a solver has sized its LU
//! factors, solving again allocates nothing.
//!
//! Only meaningful for the pure-Rust backend; KLU allocates in C, where this
//! counter does not see it.
#![cfg(feature = "faer")]
#![allow(unsafe_code)]

use std::alloc::{GlobalAlloc, Layout, System};
use std::cell::Cell;
use std::sync::atomic::{AtomicUsize, Ordering};

use perunit_solve::linear::FaerLu;
use perunit_solve::newton::{NewtonOptions, NewtonSolver};
use perunit_testkit::load_case;

/// Counts allocations made by the thread that asked for it.
struct Counting;

static ALLOCATIONS: AtomicUsize = AtomicUsize::new(0);

thread_local! {
    static WATCHED: Cell<bool> = const { Cell::new(false) };
}

fn count() {
    if WATCHED.try_with(Cell::get).unwrap_or(false) {
        ALLOCATIONS.fetch_add(1, Ordering::Relaxed);
    }
}

// SAFETY: every method forwards to the system allocator unchanged; the only
// addition is a counter.
unsafe impl GlobalAlloc for Counting {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        count();
        unsafe { System.alloc(layout) }
    }
    unsafe fn alloc_zeroed(&self, layout: Layout) -> *mut u8 {
        count();
        unsafe { System.alloc_zeroed(layout) }
    }
    unsafe fn realloc(&self, ptr: *mut u8, layout: Layout, new_size: usize) -> *mut u8 {
        count();
        unsafe { System.realloc(ptr, layout, new_size) }
    }
    unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
        unsafe { System.dealloc(ptr, layout) }
    }
}

#[global_allocator]
static GLOBAL: Counting = Counting;

#[test]
fn a_repeated_solve_does_not_allocate() {
    // The instrument first: a watched allocation has to be counted.
    let before = ALLOCATIONS.load(Ordering::Relaxed);
    WATCHED.set(true);
    let probe = std::hint::black_box(vec![0u8; 4096]);
    WATCHED.set(false);
    drop(probe);
    assert!(
        ALLOCATIONS.load(Ordering::Relaxed) > before,
        "the counter does not count"
    );

    for name in ["case118", "case1354pegase", "mv_oberrhein"] {
        let case = load_case(name);
        let options = NewtonOptions::default();
        let mut solver = NewtonSolver::<FaerLu>::new(&case.problem).unwrap();
        // The first solve sizes the LU factors.
        assert!(solver.solve(&case.problem, &options).unwrap().converged);

        let before = ALLOCATIONS.load(Ordering::Relaxed);
        WATCHED.set(true);
        let report = solver.solve(&case.problem, &options);
        WATCHED.set(false);
        let allocations = ALLOCATIONS.load(Ordering::Relaxed) - before;

        assert!(report.unwrap().converged);
        assert_eq!(allocations, 0, "{name}: the second solve allocated");
    }
}
