#!/usr/bin/env python3
"""Compare Cargo's edit graph with the installed Ohm compiler held constant."""
import argparse
import json
from pathlib import Path
import runpy
import subprocess
import tempfile

TOOLS = Path(__file__).resolve().parent
AUDIT = runpy.run_path(str(TOOLS / "verify-cranelift.py"))["audit_loader"]
GUARD = runpy.run_path(str(TOOLS / "audit-native.py"))["guard_path"]
TARGET = runpy.run_path(str(Path(__file__).resolve().with_name("audit-native.py")))["native_triple"]()
OHM = "0b38077174b1df40ae83c6f02897361f5af1d321"
FORK = "3abfb697692377d6b9228c1581127155f88e2ff2"


def require(value, message):
    if not value:
        raise SystemExit(message)


def project(root):
    (root / "Cargo.toml").write_text("""[workspace]
resolver = "3"
members = ["editor", "basis", "delta", "runtime"]
default-members = ["editor"]
""")
    for name in ("editor", "basis", "delta", "runtime"):
        (root / name / "src").mkdir(parents=True)
        (root / name / "Cargo.toml").write_text(
            f'[package]\nname="{name}"\nversion="0.1.0"\nedition="2024"\n')
    with (root / "editor/Cargo.toml").open("a") as manifest:
        manifest.write("""
[features]
boost = ["runtime/boost"]
[dependencies]
runtime = { path = "../runtime" }
delta = { path = "../delta" }
[build-dependencies]
basis = { path = "../basis", features = ["host"] }
""")
    with (root / "runtime/Cargo.toml").open("a") as manifest:
        manifest.write("""
[features]
boost = ["basis/boost"]
[dependencies]
basis = { path = "../basis" }
""")
    (root / "runtime/src/lib.rs").write_text("pub use basis::value;\n")
    with (root / "basis/Cargo.toml").open("a") as manifest:
        manifest.write("[features]\nhost=[]\nboost=[]\n")
    with (root / "delta/Cargo.toml").open("a") as manifest:
        manifest.write("[lib]\nproc-macro=true\n")
    (root / "basis/src/lib.rs").write_text("""
#[cfg(all(feature="host", feature="boost"))]
compile_error!("build features leaked into the target or vice versa");
pub fn value() -> u32 {
    if cfg!(feature="host") { 100 } else if cfg!(feature="boost") { 20 } else { 10 }
}
""")
    (root / "delta/src/lib.rs").write_text("""
extern crate proc_macro;
use proc_macro::TokenStream;
#[proc_macro]
pub fn delta(_: TokenStream) -> TokenStream { "3u32".parse().unwrap() }
""")
    (root / "editor/offset").write_text("4\n")
    (root / "editor/build.rs").write_text(r"""
use std::{env, fs, process::Command};
fn main() {
    println!("cargo::rerun-if-changed=offset");
    let cargo = fs::canonicalize(env::var_os("CARGO").unwrap()).unwrap();
    assert_eq!(cargo, fs::canonicalize(env::var_os("EXPECTED_CARGO").unwrap()).unwrap());
    let version = Command::new(env::var_os("RUSTC").unwrap()).arg("-vV").output().unwrap();
    assert!(version.status.success());
    assert!(String::from_utf8(version.stdout).unwrap().lines()
        .any(|l| l == format!("commit-hash: {}", env::var("EXPECTED_OHM").unwrap())));
    let offset: u32 = fs::read_to_string("offset").unwrap().trim().parse().unwrap();
    println!("cargo::rustc-env=HOST_VALUE={}", basis::value() + offset);
}
""")
    (root / "editor/src/main.rs").write_text(r"""
fn answer() -> u32 {
    env!("HOST_VALUE").parse::<u32>().unwrap() + runtime::value() + delta::delta!()
}
fn main() { println!("value={}", answer()); }

#[test]
fn edited_result() { assert_eq!(answer(), 145); }
""")


def invoke(command, env, root, phase):
    proc = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True, timeout=150)
    require(proc.returncode == 0, f"Ohm Cargo {phase} failed")
    return proc


def exercise(driver, cargo, root, cli, fork):
    route = "installed" if cli else "reference"
    for directory in ("logs", "home", "cargo"):
        (root / directory).mkdir(parents=True)
    project(root)
    GUARD(root / "guard")
    lib = driver / "lib/rustlib" / TARGET
    plugin = driver / "lib/rustle/librustc_codegen_rustle.so"
    clif, = (lib / "codegen-backends").glob("librustc_codegen_cranelift*.so")
    env = dict(HOME=str(root / "home"), CARGO_HOME=str(root / "cargo"),
               PATH=f"{driver}/bin:{root}/guard:/usr/bin:/bin", LC_ALL="C",
               LD_LIBRARY_PATH=f"{driver}/lib:{lib}/lib", RUSTC_BOOTSTRAP="1",
               CARGO_INCREMENTAL="1", CARGO_TARGET_DIR=str(root / "target"),
               CARGO_PROFILE_DEV_DEBUG="0", RUSTLE_TRACE="1",
               EXPECTED_CARGO=str(cargo), EXPECTED_OHM=OHM, LD_DEBUG="libs",
               LD_DEBUG_OUTPUT=str(root / "logs/loader.version"))
    version = invoke([cargo, "-vV"], env, root, route).stdout
    require((f"commit-hash: {FORK}" in version.splitlines()) == fork, "Unexpected Cargo revision")
    command = [cargo]
    if cli:
        command.append("rustle")
    else:
        # Same driver and plugins, bypassing Rustle's CLI and Cargo routing.
        stamp = Path(str(clif) + ".rustc-version").read_text().splitlines()
        env.update(RUSTC=str(driver / "bin/rustc"), RUSTC_WRAPPER=str(TOOLS / "clif-rustc"),
                   RUSTLE_BUILD_CLIF=str(plugin), RUSTLE_CLIF_BACKEND=str(clif),
                   RUSTLE_HOSTED="1", RUSTLE_ENGINE="cranelift",
                   RUSTLE_CLIF_VERSION=next(s for s in stamp if s.startswith("Cranelift version: ")))
    history = []
    stages = {}
    for phase, value, dirty in (
        ("cold", 117, {"editor", "host", "target", "delta", "script", "runtime"}),
        ("fresh", 117, set()),
        ("feature", 127, {"editor", "target", "script", "runtime"}),
        ("input", 134, {"editor"}),
        ("macro", 145, {"editor", "delta"}),
        ("test", 145, {"editor"}),
    ):
        if phase == "input":
            (root / "editor/offset").write_text("11\n")
        elif phase == "macro":
            source = root / "delta/src/lib.rs"
            source.write_text(source.read_text().replace("3u32", "14u32"))
        boost = phase not in ("cold", "fresh")
        opts = ["--offline", "--message-format=json-render-diagnostics", "-j2"]
        if phase != "cold":
            opts.append("--locked")
        if not cli:
            opts.extend(["--target", TARGET])
        if boost:
            opts.extend(["--features", "boost"])
        if phase == "test":
            opts.append("--tests")
        action = "test" if phase == "test" else "run"
        env["LD_DEBUG_OUTPUT"] = str(root / f"logs/loader.{phase}")
        label = f"{route} {phase}"
        proc = invoke([*command, action, *opts], env, root, label)
        expected = "test edited_result ... ok" if phase == "test" else f"value={value}"
        require(expected in proc.stdout.splitlines(), f"Unexpected {label} result")
        seen = {}
        for line in proc.stdout.splitlines():
            if not line.startswith("{"):
                continue
            event = json.loads(line)
            if event["reason"] != "compiler-artifact":
                continue
            target = event["target"]
            name = target["name"]
            features = tuple(sorted(event["features"]))
            if name == "basis":
                name = "host" if "host" in features else "target"
            if target["kind"] == ["custom-build"]:
                name = "script"
            require(name not in seen, f"Duplicate {label} compilation unit")
            seen[name] = (features, event["fresh"])
        require(set(seen) == {"editor", "host", "target", "delta", "script", "runtime"} and
                seen["host"][0] == ("host",) and seen["target"][0] == (("boost",) if boost else ()),
                f"Unexpected {label} feature resolution")
        changed = {k for k, (_, fresh) in seen.items() if not fresh}
        # Test profiles can add units. Compare the complete graph to the seed below.
        require(dirty <= changed if phase == "test" else dirty == changed,
                f"Unexpected {label} invalidation ({','.join(sorted(changed))})")
        traces = [json.loads(line[8:]) for line in proc.stderr.splitlines() if line.startswith("rustle: {")]
        require(all(t["backend"] == "cranelift" and not t["llvm"] and t["llvm_items"] == 0
                    and t["rattle_functions"] == 0 for t in traces), f"Unexpected {label} backend")
        stages[phase] = {"cargo": ()}
        if cli:
            stages[phase]["cargo-rustle"] = ()
        if dirty:
            stages[phase]["rustc"] = ("librustc_driver", "librustc_codegen_rustle", "librustc_codegen_cranelift")
            require(sum(t["cranelift_items"] for t in traces) > 0, f"Missing {label} codegen")
        history.append((expected, seen))
    require(not any((root / "guard" / f).exists() for f in ("called", "llvm-called")),
            "Unexpected compiler fallback")
    AUDIT(root / "logs", strict=True, stages=stages)
    return history, version


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("driver", type=Path)
    parser.add_argument("seed_cargo", type=Path)
    parser.add_argument("--fork", action="store_true", help="require installed Ohm Cargo")
    args = parser.parse_args()
    driver = args.driver.resolve(strict=True)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        reference, seed = exercise(driver, args.seed_cargo.resolve(strict=True), root / "reference", False, False)
        installed, current = exercise(driver, driver / "bin/cargo", root / "installed", True, args.fork)
        require(args.fork or current == seed, "Installed Cargo differs from the seed")
        require(reference == installed, "Installed Cargo changed the edit graph or output")
    print("Ohm Cargo edits matched on both routes, including feature isolation and incremental reuse")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
    except (OSError, ValueError, KeyError, StopIteration, subprocess.TimeoutExpired):
        raise SystemExit("Could not verify Ohm Cargo edits") from None
