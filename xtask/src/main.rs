//! Developer tasks. `cargo xtask check` runs what CI runs.
//!
//! ```text
//! cargo xtask check          format, lints, tests, docs, wasm build (Rust toolchain only)
//! cargo xtask check --all    the above plus every step that needs other tools
//! cargo xtask <step>...      run individual steps, in the order given
//! cargo xtask bench          feasibility numbers and criterion benches into benches/results/
//! ```
//!
//! Steps: `fmt`, `clippy`, `test`, `doc`, `wasm` need nothing but rustup.
//! `klu` needs a C compiler, `wasm-run` needs Node, `python` needs an active
//! virtualenv with maturin and pytest, `reference` needs pandapower
//! (`validation/requirements.txt`).

use std::env;
use std::ffi::OsString;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};
use std::time::Instant;

/// Steps that need only the pinned Rust toolchain.
const CORE_STEPS: &[&str] = &["fmt", "clippy", "test", "doc", "wasm"];
/// Steps that need a C compiler, Node or Python.
const EXTRA_STEPS: &[&str] = &["klu", "wasm-run", "python", "reference"];

/// Every workspace command leaves the Python extension out: building it needs
/// a Python interpreter, which the `python` step takes care of.
const WORKSPACE: &[&str] = &["--workspace", "--exclude", "perunit-py"];

fn main() -> ExitCode {
    let args: Vec<String> = env::args().skip(1).collect();
    let steps: Vec<&str> = match args
        .iter()
        .map(String::as_str)
        .collect::<Vec<_>>()
        .as_slice()
    {
        [] | ["help" | "--help" | "-h"] => {
            print_usage();
            return ExitCode::SUCCESS;
        }
        ["check"] => CORE_STEPS.to_vec(),
        ["check", "--all"] => CORE_STEPS.iter().chain(EXTRA_STEPS).copied().collect(),
        ["bench"] => vec!["bench"],
        steps => steps.to_vec(),
    };

    let known =
        |step: &&str| CORE_STEPS.contains(step) || EXTRA_STEPS.contains(step) || *step == "bench";
    if let Some(unknown) = steps.iter().find(|step| !known(step)) {
        eprintln!("unknown step `{unknown}`\n");
        print_usage();
        return ExitCode::FAILURE;
    }

    let mut timings = Vec::new();
    for step in steps {
        let start = Instant::now();
        eprintln!("\n==> {step}");
        if let Err(message) = run_step(step) {
            eprintln!("\nxtask: step `{step}` failed: {message}");
            return ExitCode::FAILURE;
        }
        timings.push((step, start.elapsed()));
    }
    eprintln!();
    for (step, elapsed) in timings {
        eprintln!("ok  {step:<10} {:>6.1} s", elapsed.as_secs_f64());
    }
    ExitCode::SUCCESS
}

fn print_usage() {
    eprintln!(
        "usage: cargo xtask check [--all] | bench | <step>...\n\n\
         core steps  (Rust toolchain only): {}\n\
         extra steps (other tools needed):  {}",
        CORE_STEPS.join(", "),
        EXTRA_STEPS.join(", "),
    );
}

fn run_step(step: &str) -> Result<(), String> {
    match step {
        "fmt" => cargo(&["fmt", "--all", "--check"]).run(),
        "clippy" => cargo(&["clippy"])
            .args(WORKSPACE)
            .args(["--all-targets", "--", "-D", "warnings"])
            .run(),
        "test" => cargo(&["test"]).args(WORKSPACE).run(),
        "doc" => cargo(&["doc", "--no-deps"])
            .args(WORKSPACE)
            .env("RUSTDOCFLAGS", "-D warnings")
            .run(),
        "wasm" => cargo(&[
            "build",
            "--release",
            "--target",
            "wasm32-unknown-unknown",
            "-p",
            "perunit-wasm-smoke",
        ])
        .run(),
        "wasm-run" => {
            run_step("wasm")?;
            // Tell the runner where cargo put the module: the target
            // directory is not always `target/` in the workspace root.
            let target_dir = env::var_os("CARGO_TARGET_DIR")
                .map_or_else(|| root().join("target"), PathBuf::from);
            let module = target_dir.join("wasm32-unknown-unknown/release/perunit_wasm_smoke.wasm");
            Task::new("node")
                .arg("experiments/wasm-smoke/run.mjs")
                .arg(&module.to_string_lossy())
                .run()
        }
        "klu" => {
            cargo(&[
                "clippy",
                "-p",
                "perunit",
                "-p",
                "perunit-solve",
                "--features",
                "klu",
            ])
            .args(["--all-targets", "--", "-D", "warnings"])
            .run()?;
            cargo(&["test", "-p", "perunit-solve", "--features", "klu"]).run()
        }
        "python" => {
            cargo(&["clippy", "-p", "perunit-py", "--", "-D", "warnings"]).run()?;
            Task::new("maturin")
                .args(["develop", "--release"])
                .dir("python")
                .run()?;
            python().args(["-m", "pytest", "python/tests", "-q"]).run()
        }
        "reference" => python()
            .args(["validation/generate_reference.py", "--check"])
            .run(),
        "bench" => bench(),
        other => Err(format!("unknown step `{other}`")),
    }
}

/// Writes the feasibility tables to `benches/results/` and runs the criterion
/// benches in quick mode.
fn bench() -> Result<(), String> {
    let results = root().join("benches/results");
    fs::create_dir_all(&results).map_err(|err| err.to_string())?;
    let report = cargo(&[
        "run",
        "--release",
        "--example",
        "exp-faer-sparse-lu",
        "--features",
        "klu",
    ])
    .capture()?;
    let path = results.join("faer-sparse-lu.md");
    fs::write(&path, &report).map_err(|err| err.to_string())?;
    eprintln!("wrote {}", path.display());
    // Also into the log: on CI the log is readable where the artifact may not be.
    println!("{report}");
    cargo(&[
        "bench",
        "--features",
        "klu",
        "--bench",
        "newton",
        "--bench",
        "sparse_lu",
        "--",
        "--quick",
    ])
    .run()
}

/// The workspace root.
///
/// Asked from cargo at run time (`cargo run` sets `CARGO_MANIFEST_DIR` for the
/// program it starts). The path known at compile time is only the fallback: it
/// goes stale when a checkout is moved or copied together with its `target/`.
fn root() -> PathBuf {
    let manifest_dir = env::var_os("CARGO_MANIFEST_DIR")
        .map_or_else(|| PathBuf::from(env!("CARGO_MANIFEST_DIR")), PathBuf::from);
    manifest_dir
        .parent()
        .expect("xtask lives in the workspace root")
        .to_path_buf()
}

fn cargo(args: &[&str]) -> Task {
    let cargo = env::var_os("CARGO").unwrap_or_else(|| OsString::from("cargo"));
    Task::new(cargo).args(args.iter().copied())
}

/// The interpreter of the active environment: `$PYTHON`, else `python`.
fn python() -> Task {
    Task::new(env::var_os("PYTHON").unwrap_or_else(|| OsString::from("python")))
}

struct Task {
    command: Command,
    display: String,
}

impl Task {
    fn new(program: impl Into<OsString>) -> Self {
        let program = program.into();
        let display = Path::new(&program).file_stem().map_or_else(
            || program.to_string_lossy().into_owned(),
            |s| s.to_string_lossy().into_owned(),
        );
        let mut command = Command::new(&program);
        command.current_dir(root());
        Self { command, display }
    }

    fn arg(self, arg: &str) -> Self {
        self.args([arg])
    }

    fn args(mut self, args: impl IntoIterator<Item = impl AsRef<str>>) -> Self {
        for arg in args {
            let arg = arg.as_ref();
            self.command.arg(arg);
            self.display.push(' ');
            self.display.push_str(arg);
        }
        self
    }

    fn env(mut self, key: &str, value: &str) -> Self {
        self.command.env(key, value);
        self
    }

    fn dir(mut self, dir: &str) -> Self {
        self.command.current_dir(root().join(dir));
        self
    }

    fn run(mut self) -> Result<(), String> {
        eprintln!("    $ {}", self.display);
        match self.command.status() {
            Ok(status) if status.success() => Ok(()),
            Ok(status) => Err(format!("`{}` exited with {status}", self.display)),
            Err(err) => Err(format!("could not start `{}`: {err}", self.display)),
        }
    }

    /// Runs the command and returns what it wrote to standard output.
    fn capture(mut self) -> Result<String, String> {
        eprintln!("    $ {}", self.display);
        let output = self
            .command
            .stderr(std::process::Stdio::inherit())
            .output()
            .map_err(|err| format!("could not start `{}`: {err}", self.display))?;
        if !output.status.success() {
            return Err(format!("`{}` exited with {}", self.display, output.status));
        }
        String::from_utf8(output.stdout).map_err(|err| err.to_string())
    }
}
