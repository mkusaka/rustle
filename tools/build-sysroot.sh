#!/usr/bin/env bash
# Isolated, offline target library build from the pinned rust-src component.
set -euo pipefail
toolchain=nightly-2026-11-13
target=x86_64-unknown-linux-gnu
repo=$(cd "$(dirname "$0")/.." && pwd)
mode=target
if [[ ${1:-} == --host-std ]]; then
    mode=host
    shift
fi
if (( $# > 1 )); then
    echo 'Usage: tools/build-sysroot.sh [--host-std] [new directory]' >&2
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
if [[ ( ${backend##*/} != librustc_codegen_cranelift.so &&
        ${backend##*/} != librustc_codegen_cranelift-*.so ) || ! -f $backend ]]; then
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
if [[ $mode == host && $panic != unwind ]]; then
    echo "Host standard libraries require an unwinding backend" >&2
    exit 1
fi
backend_hash=$(sha256sum < "$backend")
mkdir -p "$(dirname "$dest")"
tmp=$(mktemp -d "$(dirname "$dest")/.sysroot.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
export CARGO_TARGET_DIR="$tmp/build" CARGO_BUILD_BUILD_DIR="$tmp/build"
export RUSTC_WRAPPER="$repo/tools/clif-rustc" RUSTLE_BUILD_CLIF="$backend"
export __CARGO_DEFAULT_LIB_METADATA=rustle-clif CARGO_INCREMENTAL=0
unset RUSTFLAGS RUSTC_WORKSPACE_WRAPPER
# Keep host build scripts on their own std. Target source spans, panic
# locations and metadata should not record the install or staging directory.
# Cargo decodes unit separators, so a destination containing spaces is safe.
target_flags=(-Zforce-unstable-if-unmarked --sysroot=/dev/null -Zinline-mir
              -Zdisable-incr-comp-backend-caching
              "--remap-path-prefix=$host=/rustle/compiler"
              "--remap-path-prefix=$src=/rustle/library"
              "--remap-path-prefix=$tmp=/rustle")
if [[ $panic == abort ]]; then
    target_flags+=(-Cpanic=abort)
fi
CARGO_ENCODED_RUSTFLAGS=$(IFS=$'\x1f'; printf '%s' "${target_flags[*]}")
export CARGO_ENCODED_RUSTFLAGS
# Give Cargo a separate workspace, retaining read-only access to rust-src.
# Only the staged copy of core needs a source change.
python3 - "$src" "$tmp/library" <<'STAGE'
from pathlib import Path
import shutil
import sys

src, dst = map(Path, sys.argv[1:])
unit = Path("core/src/cmp/bytewise.rs")
def stage(path, out):
    if Path(path).relative_to(src) == unit or Path(path).name in ("Cargo.toml", "Cargo.lock"):
        shutil.copyfile(path, out)
    else:
        Path(out).symlink_to(path)

shutil.copytree(src, dst, copy_function=stage, ignore=lambda path, names: ["vendor"] if Path(path) == src else [])
(dst / "vendor").symlink_to(src / "vendor", target_is_directory=True)
# Only the root vendor contains Cargo dependencies. The SIMD vendor
# directory holds ordinary Rust modules that must remain in the overlay.
simd = Path("portable-simd/crates/core_simd/src/vendor/x86.rs")
if not (dst / simd).is_file() or not (dst / simd).samefile(src / simd):
    raise SystemExit("Missing staged core_simd x86 vendor module")
source = dst / unit
text = source.read_text()
marker = "is_bytewise_comparable!(bool, char, super::Ordering, crate::ascii::Char);"
if text.count(marker) != 1 or "is_bytewise_comparable!(());" in text:
    raise SystemExit("Unexpected core BytewiseEq definitions")
source.write_text(text.replace(marker, marker + """

// SAFETY: Unit has one value, identical layout on both sides, zero bytes,
// no padding and no provenance. Its equality is exactly bytewise equality.
// Other zero-sized types may have observable PartialEq implementations.
is_bytewise_comparable!(());"""))
STAGE
cd "$tmp/library"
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
python3 - "$target" "$panic" "${backend_hash%% *}" "$mode" <<'PY'
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

target, panic, digest, mode = sys.argv[1:]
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
        shared_std = mode == "host" and item["target"]["name"] == "std" and path.suffix == ".so"
        if not shared_std and path.suffix not in (".rlib", ".rmeta"):
            continue
        if not path.resolve().is_relative_to(Path("build").resolve() / target):
            raise SystemExit("Unexpected artifact outside the isolated target build")
        if path.suffix == ".rlib":
            artifacts.add(item["target"]["name"])
        dest = lib / path.name
        if shared_std:
            # Cargo can leave the dylib unhashed even though its metadata
            # and archive share a hash. rustc discovers those by basename.
            archive, = [Path(f) for f in item["filenames"] if f.endswith(".rlib")]
            dest = lib / archive.with_suffix(".so").name
        shutil.copyfile(path, dest)
required = {"core", "compiler_builtins", "alloc", "std", "proc_macro", "test",
            "panic_unwind", "panic_abort", "unwind"}
if missing := required - artifacts:
    raise SystemExit(f"Missing target libraries: {sorted(missing)}")
if mode == "host":
    std, = lib.glob("libstd-*.so")
    if not std.with_suffix(".rlib").is_file():
        raise SystemExit("Expected a matching libstd shared library and archive")
manifest = dict(version=subprocess.check_output([os.environ["RUSTC"], "-vV"], text=True).rstrip(),
                backend="cranelift", backend_sha256=digest, target=target,
                panic=panic, crates=sorted(artifacts), unit_bytewise_eq=True)
(root / "rustle-sysroot.json").write_text(json.dumps(manifest, indent=2) + "\n")
PY
# Validate the staged tree before exposing it to Cargo.
flags=("-Cpanic=$panic" --cfg rustle_unit_bytewise_eq)
if [[ $panic == abort ]]; then
    flags+=(-Zpanic-abort-tests)
fi
"$RUSTC_WRAPPER" "$RUSTC" --sysroot "$tmp/staged" "${flags[@]}" --test "$repo/tools/sysroot-smoke.rs" -o smoke
timeout 60 ./smoke
if [[ $mode == host ]]; then
    lib="$tmp/staged/lib/rustlib/$target/lib"
    "$RUSTC_WRAPPER" "$RUSTC" --sysroot "$tmp/staged" "${flags[@]}" -Cprefer-dynamic \
        --test "$repo/tools/sysroot-smoke.rs" -o dynamic
    export LD_LIBRARY_PATH="$lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    ldd ./dynamic >deps
    grep -Fq "=> $lib/libstd-" deps
    source "$repo/tools/host-seed.sh"
    if rustle_unexpected_libraries deps; then
        echo "Unexpected dependency in the new host libraries" >&2
        exit 1
    fi
    timeout 60 ./dynamic
fi
mv -T "$tmp/staged" "$dest"
echo "Installed Cranelift target libraries (panic=$panic). Set RUSTLE_SYSROOT to that directory."
