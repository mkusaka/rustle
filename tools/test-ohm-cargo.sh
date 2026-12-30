#!/usr/bin/env bash
# Exercise ordinary Cargo using an Ohm driver with its target std installed.
set -euo pipefail
fail() { echo "$1" >&2; exit 1; }
(( $# == 3 || $# == 4 )) || fail 'Usage: tools/test-ohm-cargo.sh DRIVER PLUGIN CARGO [--cli]'
tools=$(cd "$(dirname "$0")" && pwd -P)
driver=$(realpath -e "$1")
plugin=$(realpath -e "$2")
cargo=$(realpath -e "$3")
check_cli=0
if (( $# == 4 )); then
    [[ $4 == --cli ]] || fail "Expected --cli"
    check_cli=1
    [[ -x $driver/bin/cargo && ! -L $driver/bin/cargo && -x $driver/bin/cargo-rustle &&
       -x $driver/bin/rustle-rustc && -f $driver/rustle-sysroot.json &&
       -x $driver/bin/rustle-cli.py && -x $driver/bin/rustle-driver ]] || fail 'Incomplete Ohm Cargo CLI installation'
fi
source "$tools/host-seed.sh"
target=$(rustle_host_triple)
libs="$driver/lib/rustlib/$target"
clif=("$libs"/codegen-backends/librustc_codegen_cranelift*.so)
[[ -x $driver/bin/rustc && -x $cargo && -f $plugin && ${#clif[@]} == 1 &&
   -f ${clif[0]}.rustc-version ]] || fail 'Missing Ohm compiler, plugin, Cargo or backend stamp'
for crate in core std test proc_macro; do
    files=("$libs/lib/lib$crate"-*.rlib)
    [[ ${#files[@]} == 1 && -f ${files[0]} ]] || fail 'Expected installed Ohm target libraries'
done
tmp=$(realpath -e "$(mktemp -d)")
trap 'rm -rf -- "$tmp"' EXIT
cd "$tmp"
mkdir -p project/{src,tests,bonus/src,helper/src} home cargo
cat >project/Cargo.toml <<'TOML'
[package]
name = "ohm-app"
version = "0.1.0"
edition = "2024"

[dependencies]
ohm-helper = { path = "helper" }
ohm-bonus = { path = "bonus" }
TOML
for dep in helper bonus; do
    printf '[package]\nname="ohm-%s"\nversion="0.1.0"\nedition="2024"\n' "$dep" >"project/$dep/Cargo.toml"
done
printf '[lib]\nproc-macro=true\n' >>project/bonus/Cargo.toml
cat >project/helper/src/lib.rs <<'RS'
pub fn base() -> u32 { 39 }

#[cfg(not(panic = "unwind"))]
compile_error!("expected an unwinding path dependency");

pub struct Cleanup<'a>(pub &'a std::sync::atomic::AtomicUsize, pub usize);

impl Drop for Cleanup<'_> {
    fn drop(&mut self) {
        let score = if std::thread::panicking() { self.1 } else { 1000 };
        self.0.fetch_add(score, std::sync::atomic::Ordering::SeqCst);
    }
}

#[inline(never)]
pub fn invoke(log: &std::sync::atomic::AtomicUsize, callback: extern "C-unwind" fn()) {
    let _cleanup = Cleanup(log, 1);
    callback();
}
RS
cat >project/bonus/src/lib.rs <<'RS'
extern crate proc_macro;
use proc_macro::TokenStream;
#[proc_macro]
pub fn bonus(_: TokenStream) -> TokenStream {
    "2_u32".parse().unwrap()
}
RS
cat >project/build.rs <<'RS'
use std::process::Command;

fn main() {
    let selected = Command::new(std::env::var_os("RUSTC").unwrap()).arg("-vV").output().unwrap();
    let bare = Command::new("rustc").arg("-vV").output().unwrap();
    assert!(selected.status.success() && bare.status.success());
    assert_eq!(selected.stdout, bare.stdout);
    // A version probe alone never exercises the backend used by nested
    // compilations. Keep the host objects in Cargo's private output directory.
    let out = std::path::PathBuf::from(std::env::var_os("OUT_DIR").unwrap());
    let src = out.join("nested.rs");
    std::fs::write(&src, "#![no_std]\n#[unsafe(no_mangle)] pub fn nested(v: u32) -> u32 { v ^ 7 }\n").unwrap();
    for (tool, file) in [(std::env::var_os("RUSTC").unwrap(), "selected.o"), ("rustc".into(), "bare.o")] {
        let compile = Command::new(tool)
            .args(["--edition=2024", "--crate-type=lib", "--emit=obj", "-Cpanic=abort"])
            .arg(&src).arg("-o").arg(out.join(file)).output().unwrap();
        assert!(compile.status.success());
    }
    if let Some(expected) = std::env::var_os("EXPECTED_INSTALLED_CARGO") {
        let cargo = std::env::var_os("CARGO").unwrap();
        assert_eq!(std::fs::canonicalize(&cargo).unwrap(), std::fs::canonicalize(expected).unwrap());
        let selected = Command::new(cargo).arg("--version").output().unwrap();
        let bare = Command::new("cargo").arg("--version").output().unwrap();
        assert!(selected.status.success() && bare.status.success());
        assert_eq!(selected.stdout, bare.stdout);
    }
    let version = String::from_utf8(selected.stdout).unwrap();
    let revision = version.lines().find_map(|line| line.strip_prefix("commit-hash: ")).unwrap();
    println!("cargo:rustc-env=BUILD_COMPILER_REVISION={revision}");
    println!("cargo:rustc-env=APP_OFFSET=1");
}
RS
cat >project/src/main.rs <<'RS'
fn answer() -> u32 {
    ohm_helper::base() + ohm_bonus::bonus!() + env!("APP_OFFSET").parse::<u32>().unwrap()
}
fn main() {
    println!("{}", answer());
}
#[test]
fn unit_answer() {
    assert_eq!(answer(), 42);
}
RS
cat >project/tests/cli.rs <<'RS'
#[test]
fn installed_cli() {
    let out = std::process::Command::new(env!("CARGO_BIN_EXE_ohm-app")).output().unwrap();
    assert!(out.status.success());
    assert_eq!(out.stdout, b"42\n");
}

#[test]
fn cross_crate_unwind() {
    use std::panic::{catch_unwind, panic_any, resume_unwind};
    use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};

    extern "C-unwind" fn raise() { panic_any(42_u32); }

    assert!(cfg!(panic = "unwind"));
    let log = AtomicUsize::new(0);
    let payload = catch_unwind(|| {
        let _outer = ohm_helper::Cleanup(&log, 10);
        let inner = catch_unwind(|| ohm_helper::invoke(&log, raise)).unwrap_err();
        assert_eq!(log.load(SeqCst), 1);
        assert_eq!(inner.downcast_ref::<u32>(), Some(&42));
        resume_unwind(inner);
    }).unwrap_err();
    assert_eq!(payload.downcast_ref::<u32>(), Some(&42));
    assert_eq!(log.load(SeqCst), 11);
    assert!(!std::thread::panicking());

    let payload = std::thread::scope(|scope| {
        scope.spawn(|| ohm_helper::invoke(&log, raise)).join().unwrap_err()
    });
    assert_eq!(payload.downcast_ref::<u32>(), Some(&42));
    assert_eq!(log.load(SeqCst), 12);
}
RS

# Keep child diagnostics and glibc loader paths private.
cd project
# env -i also removes the outer bootstrap guard. Reinstall it after the
# staged binaries so failed or ignored PATH fallbacks remain observable.
guard="$tmp/guard"
PATH="$driver/bin:/usr/bin:/bin" python3 "$tools/audit-native.py" --guard-path "$guard"
clean=(env -i HOME="$tmp/home" PATH="$driver/bin:$guard:/usr/bin:/bin" LC_ALL=C
       LD_LIBRARY_PATH="$driver/lib:$libs/lib" RUSTC_BOOTSTRAP=1)
"${clean[@]}" "$driver/bin/rustc" -vV >../version 2>../errors || fail 'Ohm identity probe failed'
cmp -s ../version "${clif[0]}.rustc-version" || fail 'Ohm backend stamp mismatch'
grep -Fxq 'commit-hash: 0b38077174b1df40ae83c6f02897361f5af1d321' ../version ||
    fail 'Unexpected Ohm compiler revision'
version=$(grep '^Cranelift version: 0\.135\.0 ' ../version) || fail 'Missing Ohm Cranelift version'

# Use separate fresh targets so Cargo cannot reuse any products of the
# wrapper build when checking the installed public CLI.
run_suite() (
    route=$1
    out="$tmp/$route"
    mkdir -p "$out/logs"
    if [[ $route == cli ]]; then
        envs=(EXPECTED_INSTALLED_CARGO="$driver/bin/cargo")
        command=("$driver/bin/cargo" rustle)
    else
        envs=(RUSTLE_CLIF_BACKEND="${clif[0]}" RUSTLE_ENGINE=cranelift
              RUSTC="$driver/bin/rustc" RUSTC_WRAPPER="$tools/clif-rustc"
              RUSTLE_BUILD_CLIF="$plugin" RUSTLE_CLIF_VERSION="$version" RUSTLE_HOSTED=1)
        command=("$cargo")
    fi
    for action in run test; do
        mkdir "$out/logs/$action"
        opts=(--offline --message-format=json-render-diagnostics -j 2)
        if [[ $route != cli ]]; then opts+=(--target "$target"); fi
        if [[ $action == test ]]; then opts+=(--tests --locked); fi
        "${clean[@]}" LD_DEBUG=libs LD_DEBUG_OUTPUT="$out/logs/$action/loader" \
            CARGO_HOME="$tmp/cargo" CARGO_TARGET_DIR="$out/target" CARGO_PROFILE_DEV_DEBUG=0 \
            RUSTLE_TRACE=1 \
            "${envs[@]}" "${command[@]}" "$action" "${opts[@]}" >"$out/$action.out" 2>"$out/$action.err" ||
            fail "Ohm $route cargo $action failed"
    done
    [[ ! -e $guard/called && ! -e $guard/llvm-called ]] || fail 'Ohm child tool fallback detected'
    cd "$out"
    grep -Fxq 42 run.out || fail 'Unexpected Ohm Cargo program output'
    for name in unit_answer installed_cli cross_crate_unwind; do
        grep -Fxq "test $name ... ok" test.out || fail 'Missing Ohm Cargo test result'
    done
    python3 - "$tools" "$plugin" "${clif[0]}" "$route" "$driver/bin/cargo-rustle" "$target" <<'PY'
from collections import Counter
import json
from pathlib import Path
import runpy
import sys

tools, plugin, clif = map(Path, sys.argv[1:4])
route, cli, host_triple = sys.argv[4:]
audit = runpy.run_path(str(tools / "verify-cranelift.py"))["audit_loader"]
inspect = runpy.run_path(str(tools / "audit-native.py"))["_inspect"]
for action in ("run", "test"):
    logs = Path("logs") / action
    audit(logs, strict=True)
    loaded = set()
    programs = set()
    for log in logs.glob("loader.*"):
        with log.open(errors="replace") as lines:
            for line in lines:
                if "initialize program:" in line:
                    programs.add(Path(line.split("initialize program:", 1)[1].strip()))
                if "calling init:" in line:
                    loaded.add(Path(line.split("calling init:", 1)[1].strip()).resolve())
    if route == "cli":
        expected = Path(cli).with_name("cargo")
        observed = {p for p in programs if p.name == "cargo"}
        if expected not in observed or observed - {expected, Path("cargo")}:
            raise SystemExit("Expected only the installed Cargo during the CLI test")
    if route == "cli" and not ({Path(cli), Path("cargo-rustle")} & programs):
        raise SystemExit("Installed cargo-rustle was not observed")
    if not {plugin.resolve(), clif.resolve()} <= loaded:
        raise SystemExit("Expected both supplied Ohm plugins to load")
    stderr = Path(action + ".err").read_text().splitlines()
    if route == "cli" and "rustle: Cranelift only, Quick disabled" not in stderr:
        raise SystemExit("Expected automatic Cranelift-only selection")
    if route == "cli" and action == "run" and stderr.count("rustle-clif: host") < 2:
        raise SystemExit("Expected Cranelift host routing for build script and procedural macro")
    traces = [json.loads(line[8:]) for line in stderr
              if line.startswith("rustle: {")]
    if not traces or not all(t["backend"] == "cranelift" and t["llvm"] is False and
                             t["llvm_items"] == 0 and t["rattle_functions"] == 0 for t in traces):
        raise SystemExit("Expected only hosted Cranelift code generation")
    count = sum(t["cranelift_items"] for t in traces)
    if count <= 0:
        raise SystemExit("No Cranelift code generation observed")
    print(f"Ohm {route} {action} compiled {count} Cranelift items, zero LLVM or Quick items")
    artifacts = {}
    build_env = {}
    host_objects = set()
    for line in Path(action + ".out").read_text().splitlines():
        if not line.startswith("{"):
            continue
        item = json.loads(line)
        if item.get("reason") == "build-script-executed":
            build_env.update(item["env"])
            if any(key == "BUILD_COMPILER_REVISION" for key, _ in item["env"]):
                host_objects.update(Path(item["out_dir"]) / name for name in ("selected.o", "bare.o"))
        if item.get("reason") != "compiler-artifact":
            continue
        target = item["target"]
        for kind in target["kind"]:
            for filename in item["filenames"]:
                path = Path(filename)
                if not path.is_file() or not path.resolve().is_relative_to(Path("target").resolve()):
                    raise SystemExit("Unexpected Ohm Cargo artifact location")
                artifacts.setdefault((target["name"], kind), []).append(path)
    # Compiler launch traces cannot identify embedded bitcode. Inspect
    # build-script, proc-macro, target and nested host outputs themselves.
    problems = Counter()
    outputs = {path for paths in artifacts.values() for path in paths}
    for path in outputs | host_objects:
        if (not path.is_file() or not path.resolve().is_relative_to(Path("target").resolve())
                or (path in host_objects and path.stat().st_size == 0)):
            raise SystemExit("Missing or misplaced Ohm Cargo output")
        inspect(path, problems, target=host_triple)
    if problems:
        raise SystemExit("Invalid Ohm Cargo artifacts: " + ", ".join(sorted(problems)))
    if action == "run":
        if len(host_objects) != 2:
            raise SystemExit("Missing nested compiler outputs")
        if build_env.get("BUILD_COMPILER_REVISION") != "0b38077174b1df40ae83c6f02897361f5af1d321":
            raise SystemExit("Build script did not observe the pinned Ohm compiler")
        if not any(p.suffix == ".rlib" for p in artifacts.get(("ohm_helper", "lib"), [])):
            raise SystemExit("Missing Ohm path dependency")
        if not any(p.resolve() in loaded for p in artifacts.get(("ohm_bonus", "proc-macro"), [])):
            raise SystemExit("Ohm procedural macro was not loaded")
        if not {("ohm-app", "bin"), ("build-script-build", "custom-build")} <= artifacts.keys():
            raise SystemExit("Missing Ohm executable or build script")
    elif ("cli", "test") not in artifacts:
        raise SystemExit("Missing Ohm integration test executable")
PY
)

run_suite wrapper
if (( check_cli )); then
    # Explicit broken paths must not fall back to the packaged components.
    reject_override() {
        if "${clean[@]}" CARGO_HOME="$tmp/cargo" CARGO_TARGET_DIR="$tmp/rejected" \
            "$1=$tmp/nonexistent" "$driver/bin/cargo" rustle check --offline >../bad.out 2>../bad.err; then
            fail "Ignored $1 override"
        fi
        grep -Fq "$2" ../bad.err || fail "Missing $1 diagnostic"
    }
    reject_override RUSTLE_BACKEND "build crates/backend first or set RUSTLE_BACKEND"
    reject_override RUSTLE_CLIF_BACKEND "set RUSTLE_CLIF_BACKEND"
    reject_override RUSTLE_SYSROOT "invalid RUSTLE_SYSROOT"
    # Direct installed launches have no CARGO from an invoking Cargo.
    # Force metadata before backend validation and put a sentinel first
    # on PATH without hiding the staged rustc or the system linker.
    fixture_home="$tmp/home"
    mkdir "$tmp/shadow"
    printf '%s\n' '#!/bin/sh' 'touch "$HOME/unexpected-cargo"' 'exit 101' >"$tmp/shadow/cargo"
    chmod +x "$tmp/shadow/cargo"
    if "${clean[@]}" PATH="$tmp/shadow:$driver/bin:/usr/bin:/bin" CARGO_HOME="$tmp/cargo" \
        CARGO_BUILD_TARGET_DIR="$tmp/metadata" RUSTLE_BACKEND="$tmp/nonexistent" \
        "$driver/bin/cargo-rustle" check --offline >../direct.out 2>../direct.err; then
        fail 'Direct launcher ignored the explicit backend'
    fi
    [[ ! -e $fixture_home/unexpected-cargo ]] || fail 'Direct metadata used PATH Cargo'
    grep -Fq 'build crates/backend first or set RUSTLE_BACKEND' ../direct.err ||
        fail 'Direct launcher failed before backend validation'
    if "${clean[@]}" CARGO="$tmp/shadow/cargo" CARGO_HOME="$tmp/cargo" \
        CARGO_BUILD_TARGET_DIR="$tmp/metadata" RUSTLE_BACKEND="$tmp/nonexistent" \
        "$driver/bin/cargo-rustle" check --offline >../override.out 2>../override.err; then
        fail 'Direct launcher ignored failing metadata override'
    fi
    [[ -f $fixture_home/unexpected-cargo ]] || fail 'Direct metadata ignored explicit CARGO'
    run_suite cli
fi
echo 'Ohm Cargo run and test passed with hosted Cranelift, build script and procedural macro.'
