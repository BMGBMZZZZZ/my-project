//! Developer tasks. Every CI job is one of these steps, so a check has one
//! definition and can be run locally.
//!
//! ```text
//! cargo xtask check          format, lints, tests, docs, wasm build (Rust toolchain only)
//! cargo xtask check --all    the above plus every step that needs other tools
//! cargo xtask <step>...      run individual steps, in the order given
//! cargo xtask bench          feasibility numbers and criterion benches into benches/results/
//! ```
//!
//! Steps and what they need beyond the pinned Rust toolchain:
//!
//! | step        | needs                                                        |
//! |-------------|--------------------------------------------------------------|
//! | `fmt`, `clippy`, `test`, `doc`, `wasm` | nothing                            |
//! | `klu`       | a C compiler (not available on Windows)                      |
//! | `wasm-run`  | Node                                                         |
//! | `python`    | an active virtualenv with maturin, pytest, numpy and scipy   |
//! | `reference` | the same virtualenv with pandapower (`validation/requirements.lock`) |
//! | `deny`      | cargo-deny                                                   |
//! | `msrv`      | the toolchain named by `rust-version` in Cargo.toml          |

use std::env;
use std::ffi::OsString;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode, Stdio};
use std::time::Instant;

/// Steps that need only the pinned Rust toolchain.
const CORE_STEPS: &[&str] = &["fmt", "clippy", "test", "doc", "wasm"];
/// Steps that need a C compiler, Node, Python, cargo-deny or another toolchain.
const EXTRA_STEPS: &[&str] = &["klu", "wasm-run", "python", "reference", "deny", "msrv"];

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
        "clippy" => cargo(&["clippy", "--locked"])
            .args(WORKSPACE)
            .args(["--all-targets", "--", "-D", "warnings"])
            .run(),
        "test" => cargo(&["test", "--locked"]).args(WORKSPACE).run(),
        "doc" => cargo(&["doc", "--locked", "--no-deps"])
            .args(WORKSPACE)
            .env("RUSTDOCFLAGS", "-D warnings")
            .run(),
        "wasm" => cargo(&[
            "build",
            "--locked",
            "--release",
            "--target",
            "wasm32-unknown-unknown",
            "-p",
            "perunit-wasm-smoke",
        ])
        .run(),
        "wasm-run" => {
            run_step("wasm")?;
            let module =
                target_dir()?.join("wasm32-unknown-unknown/release/perunit_wasm_smoke.wasm");
            Task::new("node")
                .arg("experiments/wasm-smoke/run.mjs")
                .arg(&module.to_string_lossy())
                .run()
        }
        "klu" => klu(),
        "python" => python_step(),
        "reference" => python()
            .args(["validation/generate_reference.py", "--check"])
            .run(),
        "deny" => cargo(&[
            "deny",
            "--workspace",
            "check",
            "licenses",
            "bans",
            "sources",
        ])
        .run(),
        "msrv" => msrv(),
        "bench" => bench(),
        other => Err(format!("unknown step `{other}`")),
    }
}

/// The feature sets beyond the default one: both backends together, KLU
/// alone, and no backend at all (the trait and the solver for a backend of
/// the caller's own).
fn klu() -> Result<(), String> {
    let lint = ["--all-targets", "--", "-D", "warnings"];
    let both = ["--features", "klu"];
    let klu_only = ["--no-default-features", "--features", "klu"];

    cargo(&["clippy", "--locked", "-p", "perunit", "-p", "perunit-solve"])
        .args(both)
        .args(lint)
        .run()?;
    cargo(&["test", "--locked", "-p", "perunit-solve"])
        .args(both)
        .run()?;
    cargo(&["clippy", "--locked", "-p", "perunit", "-p", "perunit-solve"])
        .args(klu_only)
        .args(lint)
        .run()?;
    cargo(&["test", "--locked", "-p", "perunit-solve"])
        .args(klu_only)
        .run()?;
    cargo(&[
        "clippy",
        "--locked",
        "-p",
        "perunit-solve",
        "--no-default-features",
    ])
    .args(lint)
    .run()
}

/// Builds the wheel, installs that wheel and tests it: what is tested is the
/// file that would be shipped, not an editable install.
fn python_step() -> Result<(), String> {
    cargo(&[
        "clippy",
        "--locked",
        "-p",
        "perunit-py",
        "--",
        "-D",
        "warnings",
    ])
    .run()?;

    let wheels = target_dir()?.join("wheels");
    match fs::remove_dir_all(&wheels) {
        Err(err) if err.kind() != std::io::ErrorKind::NotFound => return Err(err.to_string()),
        _ => {}
    }
    Task::new("maturin")
        .args(["build", "--release", "--locked", "--out"])
        .arg(&wheels.to_string_lossy())
        .dir("python")
        .run()?;
    let wheel = fs::read_dir(&wheels)
        .map_err(|err| err.to_string())?
        .filter_map(Result::ok)
        .map(|entry| entry.path())
        .find(|path| path.extension().is_some_and(|ext| ext == "whl"))
        .ok_or_else(|| format!("maturin wrote no wheel into {}", wheels.display()))?;
    let wheel = wheel.to_string_lossy().into_owned();

    // pip where the environment has it (`python -m venv`), uv otherwise
    // (`uv venv` creates environments without pip).
    let install = ["install", "--force-reinstall", "--no-deps"];
    if python().args(["-m", "pip", "--version"]).succeeds_quietly() {
        python()
            .args(["-m", "pip"])
            .args(install)
            .arg(&wheel)
            .run()?;
    } else {
        Task::new("uv").arg("pip").args(install).arg(&wheel).run()?;
    }
    python().args(["-m", "pytest", "python/tests", "-q"]).run()
}

/// Builds every target with the minimum supported Rust version.
fn msrv() -> Result<(), String> {
    let manifest = fs::read_to_string(root().join("Cargo.toml")).map_err(|err| err.to_string())?;
    let version = manifest
        .lines()
        .find_map(|line| line.strip_prefix("rust-version = \""))
        .and_then(|rest| rest.split('"').next())
        .ok_or("no rust-version in Cargo.toml")?;
    // "1.88" means "1.88.0 or newer"; the oldest release it admits is the one to test.
    let version = if version.matches('.').count() == 1 {
        format!("{version}.0")
    } else {
        version.to_owned()
    };
    let target = target_dir()?.join("msrv");
    let target = target.to_string_lossy().into_owned();
    let check = |extra: &[&str]| {
        Task::new("rustup")
            .args([
                "run",
                &version,
                "cargo",
                "check",
                "--locked",
                "--target-dir",
                &target,
            ])
            .args(extra.iter().copied())
            .run()
    };
    check(&["--workspace", "--exclude", "perunit-py", "--all-targets"])?;
    if cfg!(windows) {
        return Ok(());
    }
    check(&["-p", "perunit-solve", "--features", "klu"])
}

/// Writes the feasibility tables to `benches/results/` and runs the criterion
/// benches in quick mode.
fn bench() -> Result<(), String> {
    let results = root().join("benches/results");
    fs::create_dir_all(&results).map_err(|err| err.to_string())?;
    let report = cargo(&[
        "run",
        "--locked",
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

    // Start from a clean slate: a cache may restore the directory tree of an
    // earlier run without its files, which criterion reports as an error for
    // every benchmark.
    match fs::remove_dir_all(target_dir()?.join("criterion")) {
        Err(err) if err.kind() != std::io::ErrorKind::NotFound => return Err(err.to_string()),
        _ => {}
    }
    cargo(&[
        "bench",
        "--locked",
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

/// Where cargo puts build output, asked from cargo itself: the directory can
/// be moved by an environment variable or by a configuration file.
fn target_dir() -> Result<PathBuf, String> {
    let metadata = cargo(&["metadata", "--format-version", "1", "--no-deps"]).capture_quietly()?;
    let key = "\"target_directory\":\"";
    let start = metadata
        .find(key)
        .ok_or("cargo metadata reports no target_directory")?
        + key.len();
    let mut path = String::new();
    let mut chars = metadata[start..].chars();
    while let Some(c) = chars.next() {
        match c {
            '"' => return Ok(PathBuf::from(path)),
            // JSON escapes: only the backslash and the quote occur in paths.
            '\\' => path.extend(chars.next()),
            c => path.push(c),
        }
    }
    Err("cargo metadata: unterminated target_directory".to_owned())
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

    /// Whether the command can be started and succeeds; prints nothing.
    fn succeeds_quietly(mut self) -> bool {
        self.command
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .is_ok_and(|status| status.success())
    }

    /// Runs the command and returns what it wrote to standard output.
    fn capture(self) -> Result<String, String> {
        eprintln!("    $ {}", self.display);
        self.capture_quietly()
    }

    fn capture_quietly(mut self) -> Result<String, String> {
        let output = self
            .command
            .stderr(Stdio::inherit())
            .output()
            .map_err(|err| format!("could not start `{}`: {err}", self.display))?;
        if !output.status.success() {
            return Err(format!("`{}` exited with {}", self.display, output.status));
        }
        String::from_utf8(output.stdout).map_err(|err| err.to_string())
    }
}
