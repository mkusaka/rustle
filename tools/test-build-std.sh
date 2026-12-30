#!/usr/bin/env bash
# Optional full rebuild, considerably slower than test-toolchain.sh's unit graphs.
# Usage: bash tools/test-build-std.sh [host directory] [portable directory]
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd -P)
if ! source "$repo/tools/activate-portable.sh" "$@" 2>/dev/null; then
    echo 'build-std: portable activation failed' >&2
    exit 1
fi
if [[ ! -f $RUSTLE_SYSROOT/lib/rustlib/src/rust/library/Cargo.lock ]]; then
    echo 'build-std: staged library sources missing' >&2
    exit 1
fi
unset CARGO_BUILD_BUILD_DIR CARGO_BUILD_TARGET CARGO_BUILD_TARGET_DIR \
      RUSTFLAGS RUSTDOCFLAGS CARGO_ENCODED_RUSTFLAGS CARGO_ENCODED_RUSTDOCFLAGS \
      CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUSTFLAGS CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUSTFLAGS \
      CARGO_BUILD_RUSTFLAGS
python3 - <<'PYTHON'
from collections import Counter
import hashlib
import os
from pathlib import Path
import runpy
import subprocess
import tempfile

tools = Path(os.environ["RUSTLE_ROOT"]) / "tools"
verify = runpy.run_path(str(tools / "verify-cranelift.py"))
triple = verify["HOST_TARGET"]
arm = triple == verify["NATIVE"]["ARM64"]
if arm:
    prefix = b"R_AARCH64_"
    kinds = runpy.run_path(str(tools / "test-cpu-cfg.py"))["ARM_TLS_MODELS"]
    models = {name: {prefix + kind.encode() for kind in entries} for name, entries in kinds.items()}
    print("build-std: ARM64 checks the four native TLS models here. See test-emutls.py for the libgcc ABI.")
else:
    prefix = b"R_X86_64_"
    models = {
        "global-dynamic": {b"R_X86_64_TLSGD"},
        "local-dynamic": {b"R_X86_64_TLSLD", b"R_X86_64_DTPOFF32"},
        "initial-exec": {b"R_X86_64_GOTTPOFF"},
        "local-exec": {b"R_X86_64_TPOFF32"},
        "emulated": set(),
    }
native = set.union(*models.values())


def sysroot_snapshot():
    lib = Path(os.environ["RUSTLE_SYSROOT"]) / "lib/rustlib" / triple / "lib"
    hashes = {}
    for path in lib.iterdir():
        if path.is_file():
            with path.open("rb") as stream:
                hashes[path.name] = hashlib.file_digest(stream, "sha256").digest()
    if not hashes:
        raise SystemExit("build-std: empty installed library directory")
    return hashes


def check_relocations(archive, model, *, standard=False):
    # Inspect unlinked rlibs. BFD can relax every native model to LE in a PIE.
    kinds = set()
    descriptor = resolver = False
    with tempfile.TemporaryFile() as out:
        subprocess.run(["readelf", "-Wr", archive], stdout=out, stderr=subprocess.DEVNULL,
                       check=True, timeout=120)
        out.seek(0)
        for line in out:
            if prefix not in line:
                continue
            if b"__emutls_get_address" in line:
                resolver = True
            if not standard and b"RUSTLE_SLOT" not in line:
                continue
            if b"__emutls_v." in line:
                descriptor = True
            kinds.update(native.intersection(line.split()))
    emulated = model == "emulated"
    if kinds != models[model] or descriptor != emulated or resolver != emulated:
        unit = "rebuilt std" if standard else "path dependency"
        raise SystemExit(f"build-std: unexpected {model} TLS references in {unit}")


phase = "setup"
try:
    run = verify["run"]
    inspect = runpy.run_path(str(tools / "audit-native.py"))["_inspect"]
    with tempfile.TemporaryDirectory() as tmp:
        installed = sysroot_snapshot()
        root = Path(tmp).resolve()
        (root / "src").mkdir()
        (root / "Cargo.toml").write_text("""[workspace]
[package]
name = "std_smoke"
version = "0.1.0"
edition = "2024"
[dependencies]
maker = { path = "maker" }
tls_slot = { path = "tls_slot" }
[profile.dev.package.tls_slot]
codegen-units = 1
[profile.test.package.tls_slot]
codegen-units = 1
""")
        (root / "Cargo.lock").write_text("""version = 4
[[package]]
name = "maker"
version = "0.1.0"

[[package]]
name = "std_smoke"
version = "0.1.0"
dependencies = ["maker", "tls_slot"]

[[package]]
name = "tls_slot"
version = "0.1.0"
""")
        (root / "maker/src").mkdir(parents=True)
        (root / "maker/Cargo.toml").write_text("""[package]
name = "maker"
version = "0.1.0"
edition = "2024"
[lib]
proc-macro = true
""")
        # The explicit target must keep both compiler flags off build scripts
        # and proc macros even when the host and target triples are identical.
        guard = """#![allow(unexpected_cfgs)]
#[cfg(rustle_target_tls)]
compile_error!("target rustflags reached a host tool");
"""
        (root / "build.rs").write_text(guard + "fn main() {}")
        (root / "maker/src/lib.rs").write_text(guard + """use proc_macro::TokenStream;
thread_local! { static HOST_SLOT: std::cell::Cell<usize> = std::cell::Cell::new(6); }
#[proc_macro]
pub fn six(_: TokenStream) -> TokenStream {
    HOST_SLOT.with(|slot| format!("{}usize", slot.get()).parse().unwrap())
}
""")
        (root / "tls_slot/src").mkdir(parents=True)
        (root / "tls_slot/Cargo.toml").write_text("""[package]
name = "tls_slot"
version = "0.1.0"
edition = "2024"
""")
        (root / "tls_slot/src/lib.rs").write_text("""#![feature(thread_local)]
#![allow(unexpected_cfgs)]
#[cfg(not(rustle_target_tls))]
compile_error!("target rustflags missing");
use std::cell::Cell;
use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
static INIT: AtomicUsize = AtomicUsize::new(0);
static DROP: AtomicUsize = AtomicUsize::new(0);
struct State(Cell<usize>);
impl Drop for State {
    fn drop(&mut self) { DROP.fetch_add(1, SeqCst); }
}
thread_local! {
    static STATE: State = {
        INIT.fetch_add(1, SeqCst);
        State(Cell::new(9))
    };
}
// Give the unlinked relocation audit a private, non-interposable symbol.
#[thread_local]
static mut RUSTLE_SLOT: usize = 17;
#[inline(never)]
pub fn replace(value: usize) -> (usize, usize) {
    let old = unsafe { std::ptr::replace(&raw mut RUSTLE_SLOT, value) };
    (old, STATE.with(|s| s.0.replace(value)))
}
pub fn counts() -> (usize, usize) { (INIT.load(SeqCst), DROP.load(SeqCst)) }
""")
        (root / "src/main.rs").write_text("""fn check_tls() {
    assert_eq!(tls_slot::counts(), (0, 0));
    assert_eq!(tls_slot::replace(41), (17, 9));
    let workers: Vec<_> = (1..=3).map(|n| std::thread::spawn(move || {
        assert_eq!(tls_slot::replace(n), (17, 9));
        assert_eq!(tls_slot::replace(n + 3), (n, n));
    })).collect();
    for worker in workers { worker.join().unwrap(); }
    assert_eq!(tls_slot::replace(42), (41, 41));
    assert_eq!(tls_slot::counts(), (4, 3));
}
fn main() {
    check_tls();
    assert_eq!([2usize, 3].into_iter().product::<usize>(), maker::six!());
    println!("six={}", maker::six!());
}
#[test]
fn works() {
    check_tls();
    assert_eq!([1, 2, 3].iter().sum::<usize>(), maker::six!());
}
""")
        # The installed std is never replaced. Exercise a regular build-std
        # baseline and, on x86-64, an emulated rebuild with libtest. The four
        # native models link against the installed std so local-exec never
        # has to be forced onto std's shared-library output.
        for model in ("default", *models):
            rebuild = model in ("default", "emulated")
            flags = ["--cfg=rustle_target_tls"]
            if model != "default":
                flags.append(f"-Ztls-model={model}")
            with tempfile.TemporaryDirectory(dir=root) as out:
                target = Path(out)
                env = dict(os.environ, AUDIT_CARGO="cargo", CI="1", RUSTLE_TRACE="1",
                           CARGO_HOME=str(root / "home"), CARGO_TARGET_DIR=str(target),
                           CARGO_PROFILE_DEV_DEBUG="0", CARGO_PROFILE_TEST_DEBUG="0",
                           CARGO_INCREMENTAL="0", CARGO_TERM_COLOR="never",
                           CARGO_ENCODED_RUSTFLAGS="\x1f".join(flags))
                for action, expected in (("run", "six=6"), ("test", "1 passed; 0 failed")):
                    if not rebuild and action == "test":
                        continue
                    phase = f"{model} {action}"
                    print(f"build-std: auditing {phase}", flush=True)
                    args = [action, "--target", triple, "-j2"]
                    if rebuild:
                        args.append("-Zbuild-std")
                    try:
                        output, row = run(root, env, args, strict=True, timeout=3600)
                        if arm and (row["quick"] or not row["cranelift_items"]):
                            raise RuntimeError("expected Cranelift-only ARM64 output")
                    except RuntimeError as error:
                        raise SystemExit(f"build-std: {phase}: {error}") from None
                    if expected not in output:
                        raise SystemExit(f"build-std: unexpected {phase} output")

                phase = f"{model} artifact audit"
                archives = list(target.rglob("*.rlib"))
                names = {path.stem.split("-", 1)[0] for path in archives}
                required = {"libtls_slot"}
                if rebuild:
                    required.update({"libcore", "libcompiler_builtins", "libstd", "libtest"})
                missing = required - names
                if missing:
                    raise SystemExit(f"build-std: {model} missing " + ", ".join(sorted(missing)))
                for path in archives:
                    name = path.stem.split("-", 1)[0]
                    if name == "libtls_slot":
                        check_relocations(path, "global-dynamic" if model == "default" else model)
                    elif name == "libstd" and model == "emulated":
                        check_relocations(path, model, standard=True)

                macros = list(target.rglob("libmaker-*.so"))
                if not macros:
                    raise SystemExit(f"build-std: {model} missing host proc macro")
                for path in macros:
                    symbols = subprocess.check_output(["readelf", "-Ws", path],
                                                      stderr=subprocess.DEVNULL, timeout=60)
                    if b"__emutls_" in symbols:
                        raise SystemExit("build-std: emulated TLS leaked into the host proc macro")
                programs = [path for path in target.rglob("std_smoke*")
                            if path.is_file() and os.access(path, os.X_OK)]
                if not any(path.name == "std_smoke" for path in programs) or (
                        rebuild and not any(path.name.startswith("std_smoke-") for path in programs)):
                    raise SystemExit(f"build-std: {model} missing executable outputs")
                problems = Counter()
                for path in archives + programs + macros:
                    inspect(path, problems, target=triple)
                if problems:
                    raise SystemExit(f"build-std: {model} rejected artifacts: " + ", ".join(sorted(problems)))
                print(f"build-std: {model} checked {len(archives)} archives and {len(programs)} executables")
        if sysroot_snapshot() != installed:
            raise SystemExit("build-std: installed sysroot libraries changed")
except Exception:
    raise SystemExit(f"build-std: {phase} failed") from None
PYTHON
