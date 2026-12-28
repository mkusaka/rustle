#!/usr/bin/env bash
# Isolated, offline target library build from the pinned rust-src component.
set -euo pipefail
toolchain=nightly-2026-11-13
target=x86_64-unknown-linux-gnu
repo=$(cd "$(dirname "$0")/.." && pwd)
if (( $# > 1 )); then
    echo 'Usage: tools/build-sysroot.sh [new directory]' >&2
    exit 2
fi
dest=$(realpath -m "${1:-$repo/target/sysroot}")
if [[ -e "$dest" ]]; then
    echo 'Choose a new sysroot directory to avoid mixing library versions' >&2
    exit 1
fi
if [[ -n ${RUSTLE_STD_RUSTC:-} ]]; then
    RUSTC=$(realpath -e "$RUSTLE_STD_RUSTC")
else
    RUSTC=$(rustup which --toolchain "$toolchain" rustc)
fi
export RUSTC
host=$("$RUSTC" --print sysroot)
src=$host/lib/rustlib/src/rust/library
if [[ ! -f "$src/sysroot/Cargo.toml" || ! -d "$src/vendor" || ! -x "$host/bin/cargo" ]]; then
    echo 'Expected cargo and vendored rust-src in the selected compiler sysroot' >&2
    exit 1
fi
backend="${RUSTLE_CLIF_BACKEND:-cranelift}"
if [[ "$backend" == cranelift ]]; then
    candidates=("$host/lib/rustlib/$target/codegen-backends"/librustc_codegen_cranelift*.so)
    if [[ ${#candidates[@]} != 1 || ! -f "${candidates[0]}" ]]; then
        echo 'Install rustc-codegen-cranelift-preview or set RUSTLE_CLIF_BACKEND' >&2
        exit 1
    fi
    backend=${candidates[0]}
fi
backend=$(realpath -e "$backend")
if [[ ${backend##*/} != librustc_codegen_cranelift*.so || ! -f $backend ]]; then
    echo 'Expected a Cranelift dylib for the selected compiler' >&2
    exit 1
fi
if [[ -f "$backend.rustc-version" ]]; then
    cmp -s "$backend.rustc-version" <("$RUSTC" -vV) || {
        echo 'Cranelift and rustc versions do not match' >&2
        exit 1
    }
    panic=unwind
elif [[ $(dirname "$backend") == "$host/lib/rustlib/$target/codegen-backends" ]]; then
    panic=abort
else
    echo 'Missing matching .rustc-version stamp for external Cranelift' >&2
    exit 1
fi
"$RUSTC" -Zcodegen-backend="$backend" -vV | grep -q '^Cranelift version:' || {
    echo 'The selected codegen backend does not report Cranelift' >&2
    exit 1
}
backend_hash=$(sha256sum < "$backend")
mkdir -p "$(dirname "$dest")"
tmp=$(mktemp -d "$(dirname "$dest")/.sysroot.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
export CARGO_TARGET_DIR="$tmp/build" CARGO_BUILD_BUILD_DIR="$tmp/build"
export RUSTC_WRAPPER="$repo/tools/clif-rustc" RUSTLE_BUILD_CLIF="$backend"
export __CARGO_DEFAULT_LIB_METADATA=rustle-clif CARGO_INCREMENTAL=0
unset CARGO_ENCODED_RUSTFLAGS RUSTC_WORKSPACE_WRAPPER
# The host's tools bootstrap build scripts. No target units may use their std.
export RUSTFLAGS="-Zforce-unstable-if-unmarked --sysroot=/dev/null -Zinline-mir -Zdisable-incr-comp-backend-caching"
if [[ $panic == abort ]]; then
    RUSTFLAGS+=" -Cpanic=abort"
fi
cd "$src"
# Optimizing the proc_macro bridge takes several minutes on debug Cranelift.
# Keep runtime libraries optimized and lower the compiler-only bridge at O0.
"$host/bin/cargo" build --locked --offline --quiet --release -j "${JOBS:-2}" \
    --config 'profile.release.package.proc_macro.opt-level=0' \
    --manifest-path sysroot/Cargo.toml --features backtrace,panic-unwind \
    --target "$target" -Zembed-metadata=no --message-format=json-render-diagnostics > "$tmp/artifacts"
cd "$tmp"
if [[ $(sha256sum < "$backend") != "$backend_hash" ]]; then
    echo 'Cranelift backend changed during the build' >&2
    exit 1
fi
python3 - "$target" "$panic" "${backend_hash%% *}" <<'PY'
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

target, panic, digest = sys.argv[1:]
root = Path("staged")
lib = root / "lib/rustlib" / target / "lib"
lib.mkdir(parents=True)
artifacts = set()
for line in Path("artifacts").read_text().splitlines():
    item = json.loads(line)
    if item["reason"] != "compiler-artifact" or item["target"]["name"] == "sysroot":
        continue
    for name in item["filenames"]:
        path = Path(name)
        if path.suffix not in (".rlib", ".rmeta"):
            continue
        if not path.resolve().is_relative_to(Path("build").resolve() / target):
            raise SystemExit("Unexpected artifact outside the isolated target build")
        if path.suffix == ".rlib":
            artifacts.add(item["target"]["name"])
        shutil.copyfile(path, lib / path.name)
required = {"core", "compiler_builtins", "alloc", "std", "proc_macro", "test",
            "panic_unwind", "panic_abort", "unwind"}
if missing := required - artifacts:
    raise SystemExit(f"Missing target libraries: {sorted(missing)}")
manifest = dict(version=subprocess.check_output([os.environ["RUSTC"], "-vV"], text=True).rstrip(),
                backend="cranelift", backend_sha256=digest, target=target,
                panic=panic, crates=sorted(artifacts))
(root / "rustle-sysroot.json").write_text(json.dumps(manifest, indent=2) + "\n")
PY
# Validate the staged tree before exposing it to Cargo.
cat > smoke.rs <<'RUST'
extern crate proc_macro;
#[test]
fn storage() {
    let mut values = vec![Box::new(11)];
    values.push(Box::new(31));
    assert_eq!(values.iter().map(|v| **v).sum::<u32>(), 42);
}
#[test]
#[should_panic(expected = "expected panic")]
fn expected_panic() { panic!("expected panic"); }
#[test]
#[cfg(panic = "unwind")]
fn catches_panics() {
    struct Guard<'a>(&'a mut bool);
    impl Drop for Guard<'_> {
        fn drop(&mut self) { *self.0 = true; }
    }
    let mut dropped = false;
    let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        let _guard = Guard(&mut dropped);
        panic!("caught");
    }));
    assert!(dropped && result.is_err());
}
RUST
flags=("-Cpanic=$panic")
if [[ $panic == abort ]]; then
    flags+=(-Zpanic-abort-tests)
fi
"$RUSTC_WRAPPER" "$RUSTC" --sysroot "$tmp/staged" "${flags[@]}" --test smoke.rs -o smoke
./smoke
mv -T "$tmp/staged" "$dest"
echo "Installed Cranelift target libraries (panic=$panic). Set RUSTLE_SYSROOT to that directory."
