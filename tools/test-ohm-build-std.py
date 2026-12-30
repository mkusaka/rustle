#!/usr/bin/env python3
"""Rebuild std and libtest offline through the actual installed Ohm CLI."""
import argparse
from collections import Counter
import os
from pathlib import Path
import runpy
import subprocess
import tempfile

TOOLS = Path(__file__).resolve().parent
TARGET = runpy.run_path(str(Path(__file__).resolve().with_name("audit-native.py")))["native_triple"]()


def probe(driver, root, fork):
    prepare = runpy.run_path(str(TOOLS / "prepare-ohm-build-std.py"))
    prepare["check"](driver, prepared=True)
    native = runpy.run_path(str(TOOLS / "audit-native.py"))
    native["guard_path"](root / "guard")
    run = runpy.run_path(str(TOOLS / "verify-cranelift.py"))["run"]
    (root / "home").mkdir()
    cargo = driver / "bin/cargo"
    target = root / "target"
    env = dict(HOME=str(root / "home"), PATH=f"{driver}/bin:{root}/guard:/usr/bin:/bin",
               LD_LIBRARY_PATH=f"{driver}/lib:{driver}/lib/rustlib/{TARGET}/lib",
               RUSTC_BOOTSTRAP="1", CARGO_HOME=str(root / "cargo"), CARGO_INCREMENTAL="0",
               CARGO_TARGET_DIR=str(target), CARGO_PROFILE_DEV_DEBUG="0", CARGO_PROFILE_TEST_DEBUG="0",
               LC_ALL="C", CI="1", AUDIT_CARGO=str(cargo), RUSTLE_TRACE="1")
    version = subprocess.check_output([cargo, "-vV"], env=env, cwd=root, text=True,
                                      stderr=subprocess.PIPE, timeout=30)
    revision = runpy.run_path(str(TOOLS / "stage-ohm-cargo.py"))["REVISION"]
    if (f"commit-hash: {revision}" in version.splitlines()) != fork:
        raise SystemExit("Unexpected Cargo frontend for Ohm build-std")
    (root / "src").mkdir()
    (root / "maker/src").mkdir(parents=True)
    (root / "Cargo.toml").write_text("""[workspace]
[package]
name = "rebuild"
edition = "2024"
version = "0.1.0"
[dependencies]
maker = { path = "maker" }
""")
    (root / "Cargo.lock").write_text("""version = 4
[[package]]
name = "maker"
version = "0.1.0"
[[package]]
name = "rebuild"
version = "0.1.0"
dependencies = ["maker"]
""")
    (root / "maker/Cargo.toml").write_text("""[package]
name = "maker"
edition = "2024"
version = "0.1.0"
[lib]
proc-macro = true
""")
    (root / "maker/src/lib.rs").write_text("""extern crate proc_macro;
use proc_macro::TokenStream;
#[proc_macro]
pub fn values(_: TokenStream) -> TokenStream {
    "vec![1u32, 2, 3]".parse().unwrap()
}
""")
    (root / "src/main.rs").write_text("""fn total() -> u32 {
    std::thread::spawn(|| maker::values!().into_iter().sum()).join().unwrap()
}
fn main() { println!("rebuilt={}", total()); }
#[test]
fn rebuilt_std() {
    assert_eq!(total(), 6);
    assert!(std::panic::catch_unwind(|| panic!("expected")).is_err());
}
""")
    for phase, expected in (("run", "rebuilt=6"), ("test", "test rebuilt_std ... ok")):
        print(f"Ohm build-std: auditing {phase}", flush=True)
        stdout, report = run(root, env, [phase, "-Zbuild-std", "-j2"], strict=True, timeout=3600)
        if expected not in stdout.splitlines() or report["quick"] or report["cranelift_items"] <= 0:
            raise SystemExit(f"Unexpected Ohm build-std {phase} result")
    if any((root / "guard" / name).exists() for name in ("called", "llvm-called")):
        raise SystemExit("Unexpected build-std tool fallback")
    archives = list(target.rglob("*.rlib"))
    rebuilt = {p.stem.split("-", 1)[0] for p in archives if TARGET in p.relative_to(target).parts}
    if missing := {"libcore", "libcompiler_builtins", "liballoc", "libstd", "libtest"} - rebuilt:
        raise SystemExit("Missing rebuilt target libraries: " + ", ".join(sorted(missing)))
    macros = list(target.rglob("libmaker-*.so"))
    programs = [p for p in target.rglob("rebuild*") if p.is_file() and os.access(p, os.X_OK)]
    if not macros or not any(p.name == "rebuild" for p in programs) or not any(
            p.name.startswith("rebuild-") for p in programs):
        raise SystemExit("Missing rebuilt application, macro or test")
    problems = Counter()
    for path in archives + macros + programs:
        native["_inspect"](path, problems, target=TARGET)
    if problems:
        raise SystemExit("Rejected Ohm build-std artifacts: " + ", ".join(sorted(problems)))
    prepare["check"](driver, prepared=True)
    print(f"Ohm build-std verified {len(archives)} archives, procedural macro and libtest")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("driver", type=Path)
    parser.add_argument("--fork", action="store_true", help="require the pinned Ohm Cargo frontend")
    args = parser.parse_args()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            probe(args.driver.resolve(strict=True), Path(tmp).resolve(), args.fork)
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
    except (KeyError, ValueError, OSError, subprocess.SubprocessError):
        raise SystemExit("Failed to verify the staged Ohm build-std installation") from None
