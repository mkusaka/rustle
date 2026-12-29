#!/usr/bin/env bash
# Build from the staged Ohm rustdoc workspace with the matching stage driver.
set -euo pipefail
if (( $# != 3 )) || [[ ! -d $1 || ! -x $2/bin/rustc || ! -x $3 ]]; then
    echo "Usage: tools/build-ohm-rustdoc.sh STAGED_DOCS DRIVER_ROOT CARGO_PATH" >&2
    exit 2
fi
tools=$(realpath -e "$(dirname "$0")")
source "$tools/host-seed.sh"
docs=$(realpath -e "$1")
root=$(realpath -e "$2")
cargo=$(realpath -e "$3")
host=x86_64-unknown-linux-gnu
seed=
stage0=
if [[ -n ${RUSTLE_HOST_SEED:-} ]]; then
    seed=$(realpath -e "$RUSTLE_HOST_SEED")
    host_std=$(realpath -e "${RUSTLE_OHM_HOST_STD:-$seed/lib/rustlib/$host/lib}")
    seed_libs="$seed/lib:$seed/lib/rustlib/$host/lib"
    private=$(realpath -e "${RUSTLE_OHM_PRIVATE:-$root/lib/rustlib/$host/lib}")
    if [[ -n ${RUSTLE_STAGE0_CLIF:-} ]]; then
        deps=$(LD_LIBRARY_PATH="$seed_libs" ldd "$seed/bin/rustc")
        # An inherited plugin setting cannot exempt a clean seed from tracing.
        if grep -Eq '(^|[[:space:]/])libLLVM[^/[:space:]]*[[:space:]]+=>' <<<"$deps"; then
            stage0=$(realpath -e "$RUSTLE_STAGE0_CLIF")
        fi
    fi
fi
target="$root/lib/rustlib/$host"
revision=0b38077174b1df40ae83c6f02897361f5af1d321
seed_revision=8eb778d04094d3af4b26580cab327e0413eb1e02

fail() { echo "$1" >&2; exit 1; }
cmp -s "$tools/ohm-rustdoc.lock" "$docs/Cargo.lock" || fail "Expected the pinned Ohm rustdoc lock"
[[ ! -e $root/bin/rustdoc && ! -L $root/bin/rustdoc ]] || fail "Rustdoc already installed"
plugins=("$target"/codegen-backends/librustc_codegen_cranelift*.so)
[[ ${#plugins[@]} == 1 && -f ${plugins[0]} ]] || fail "Expected one staged Cranelift backend"

# Mirror the final layout for sysroot discovery. Keep the installed bin
# directory unchanged until the candidate has compiled and run a doctest.
work=$(mktemp -d "$root/.rustdoc.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
cd "$work"
mkdir bin logs logs/doctest
ln -s "$root/lib" lib
ln -s "$cargo" bin/cargo
ln -s "$root/bin/rustc" bin/rustc
export LC_ALL=C
python3 "$tools/audit-native.py" --guard-path "$work/guard"
export PATH="$work/bin:$work/guard:$PATH"
rustle_pending_rustdoc
# The driver may require its own host libstd. Compile against the installed
# target metadata and let the loader resolve both by their actual sonames.
export LD_LIBRARY_PATH="$root/lib:$target/lib"
export RUSTC="$root/bin/rustc" RUSTC_WRAPPER="$tools/host-seed.sh"
export RUSTLE_SEED_LIB="$root/lib" RUSTLE_BUILD_CLIF="${plugins[0]}"
unset RUSTFLAGS RUSTC_WORKSPACE_WRAPPER CARGO_BUILD_TARGET CARGO_BUILD_RUSTDOC RUSTDOCFLAGS
unset CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER CARGO_BUILD_RUSTDOCFLAGS
export CARGO_ENCODED_RUSTDOCFLAGS='' CARGO_INCREMENTAL=0
export CARGO_TARGET_DIR="$work/target" CARGO_BUILD_BUILD_DIR="$work/target"
export CARGO_ENCODED_RUSTFLAGS="-Awarnings"$'\x1f'"--sysroot=$root"
export RUSTC_BOOTSTRAP=1 DOC_RUST_LANG_ORG_CHANNEL=nightly
export CFG_RELEASE=1.100.0-dev CFG_RELEASE_CHANNEL=dev CFG_VER_HASH="$revision"
export CFG_VERSION='1.100.0-dev (0b3807717 2026-12-13) (ohm-1.100.0-18)' CFG_VER_DATE=2026-12-13
export CFG_COMPILER_HOST_TRIPLE="$host" CFG_DEFAULT_CODEGEN_BACKEND=cranelift

check_deps() {
    local deps
    deps=$(ldd "$1") || fail "Could not inspect runtime dependencies of ${1##*/}"
    if rustle_unexpected_libraries <<<"$deps"; then
        fail "Unexpected runtime dependency of ${1##*/}"
    fi
    if [[ ${1##*/} == rustc || ${1##*/} == rustdoc ]]; then
        grep -Fq "=> $root/lib/librustc_driver" <<<"$deps" ||
            fail "Expected the staged Ohm driver for ${1##*/}"
    fi
}
check_version() {
    local version
    version=$("$1" -vV)
    grep -Fxq "binary: ${1##*/}" <<<"$version" &&
        grep -Fxq "host: $host" <<<"$version" &&
        grep -Fxq "commit-hash: $revision" <<<"$version" &&
        grep -Fxq "release: $CFG_RELEASE" <<<"$version" &&
        grep -q '^Cranelift version:' <<<"$version" ||
        fail "Expected the pinned Ohm Cranelift ${1##*/}"
    printf '%s\n' "$version"
}
for exe in gcc g++ gcc-ar gcc-nm gcc-ranlib as ld.bfd; do
    check_deps "$(command -v "$exe")"
done
check_deps "$cargo"
check_deps "$RUSTC"
check_deps "$RUSTLE_BUILD_CLIF"

export LD_DEBUG=libs LD_DEBUG_OUTPUT="$work/logs/loader"
[[ $(gcc -v 2>&1) == *'gcc version '* && $(ld.bfd --version) == 'GNU ld '* ]] ||
    fail "Expected GNU GCC and ld.bfd"
check_version "$RUSTC"
if [[ -n $stage0 ]]; then
    # Audit Cargo itself under the same loader as the staged tools. Its
    # compiler subprocesses below intentionally use the stock seed instead.
    "$work/bin/cargo" --version
fi
# A stage1 driver and its private libraries were compiled by the seed.
# Only the seed can consume that metadata. Use the exact host std from
# that build, never the target std installed later for Ohm programs.
(
    sysroot="$root"
    if [[ -n $seed ]]; then
        # Set the seed loader path before even the helper's first -vV.
        # Seed and staged compiler can share a driver soname.
        export LD_LIBRARY_PATH="$seed_libs"
        if [[ -n $stage0 ]]; then
            echo "Stock LLVM-linked stage0 compiles rustdoc. Loader audit covers the staged driver, Cargo version, rustdoc and doctest only." >&2
            unset LD_DEBUG LD_DEBUG_OUTPUT
            rustle_use_stage0_clif "$seed" "$stage0"
            "$RUSTC" -vV | grep -Fx "commit-hash: $seed_revision" >/dev/null ||
                fail "Expected the pinned stage0 compiler for rustdoc"
        else
            rustle_use_host_seed "$seed" "$seed_revision" --building-rustdoc
        fi
        sysroot="$work/compile"
        libs="$sysroot/lib/rustlib/$host/lib"
        mkdir -p "$libs"
        rustle_copy_host_std "$host_std" "$libs"
        for file in "$libs"/libstd-*.so; do
            cmp -s "$file" "$root/lib/${file##*/}" || fail "Ohm driver requires its original host std"
        done
        # The staged target has paired rlibs and metadata. Compiler-private
        # metadata is installed without rlibs alongside the driver's dylibs.
        for file in "$private"/*.rmeta; do
            [[ -f $file && ! -f ${file%.rmeta}.rlib ]] || continue
            ln -s "$file" "$libs/"
        done
        ln -s "$root/lib"/librustc_driver*.so "$libs/"
        for file in "$private"/*.so; do
            [[ -f $file && ${file##*/} != libstd-*.so && ${file##*/} != librustc_driver*.so ]] || continue
            ln -s "$file" "$libs/"
        done
        export CARGO_ENCODED_RUSTFLAGS="-Awarnings"$'\x1f'"--sysroot=$sysroot"
        export LD_LIBRARY_PATH="$LD_LIBRARY_PATH:$libs"
    fi
    "$RUSTC_WRAPPER" "$RUSTC" --sysroot "$sysroot" --crate-name probe --emit=metadata - <<'RS'
#![feature(rustc_private, test)]
extern crate rustc_driver;
extern crate rustc_interface;
extern crate rustc_macros;
extern crate test;
fn main() {}
RS

    rustle_with_gnu_tools "$host" "$work/bin/cargo" build --manifest-path "$docs/Cargo.toml" \
        --locked -p rustdoc-tool --bin rustdoc-tool-binary -j "${JOBS:-3}"
)
candidate="$work/bin/rustdoc"
ln "$work/target/debug/rustdoc-tool-binary" "$candidate"
check_deps "$candidate"
check_version "$candidate"

cat > smoke.rs <<'RS'
#![doc(test(no_crate_inject))]
//! ```
//! assert_eq!(std::hint::black_box(6) * 7, 42);
//! std::fs::write(std::env::var_os("OHM_TEST_MARKER").unwrap(), std::process::id().to_string()).unwrap();
//! ```
RS
export OHM_TEST_MARKER="$work/ran"
# A version check must not substitute for tracing the actual doctest.
export LD_DEBUG_OUTPUT="$work/logs/doctest/loader"
timeout 120 "$candidate" --test --edition=2021 --sysroot "$root" \
    -Zunstable-options --test-builder "$RUSTC" "-Zcodegen-backend=$RUSTLE_BUILD_CLIF" \
    -Clinker=gcc -Clinker-features=-lld -Clink-arg=-fuse-ld=bfd smoke.rs | tee results
unset LD_DEBUG LD_DEBUG_OUTPUT
grep -Fq '1 passed; 0 failed' results && [[ -f ran && $(<ran) =~ ^[1-9][0-9]*$ ]] ||
    fail "Expected a successful executable Ohm doctest"
[[ ! -e guard/called && ! -e guard/llvm-called ]] || fail "Unexpected build tool fallback"
python3 - "$tools/verify-cranelift.py" "$work/logs" "$(<ran)" <<'PY'
from pathlib import Path
import runpy
import sys

try:
    audit = runpy.run_path(sys.argv[1])["audit_loader"]
    logs = Path(sys.argv[2])
    audit(logs, strict=True, rebuilding=True)
    audit(logs / "doctest", strict=True, doctest_pid=int(sys.argv[3]))
except RuntimeError as error:
    raise SystemExit(str(error)) from None
PY
ln -T "$candidate" "$root/bin/rustdoc"
