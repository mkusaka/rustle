#!/usr/bin/env bash
# Bootstrap libstd and libtest for the pinned Ohm driver. Only Cargo and
# native build units may consume the 1.102 seed's standard library.
set -euo pipefail
if (( $# != 3 )); then
    echo 'Usage: tools/build-ohm-sysroot.sh DRIVER_DIR SEED_DIR OUTPUT' >&2
    exit 2
fi
tools=$(cd "$(dirname "$0")" && pwd)
source "$tools/host-seed.sh"
driver=$(realpath -e "$1")
seed=$(realpath -e "$2")
target=$(rustle_host_triple)
pin=8eb778d04094d3af4b26580cab327e0413eb1e02
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
unset RUSTFLAGS RUSTC_WORKSPACE_WRAPPER CARGO_BUILD_TARGET CARGO_BUILD_RUSTC \
      CARGO_BUILD_RUSTC_WRAPPER CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER CARGO_BUILD_RUSTFLAGS
export RUSTC_BOOTSTRAP=1 CARGO_HOME="$work/cargo-home"
if [[ -n ${RUSTLE_STAGE0_CLIF:-} ]]; then
    # Development-only: the official nightly driver itself links libLLVM.
    export LD_LIBRARY_PATH="$seed/lib:$seed/lib/rustlib/$target/lib"
    # Read the full report before matching. grep -q may close a pipe
    # while the compiler is still printing, which fails with pipefail.
    if ! seed_version=$("$seed/bin/rustc" -vV); then
        echo 'Could not query the bootstrap compiler' >&2
        exit 1
    fi
    if ! grep -Fxq "commit-hash: $pin" <<<"$seed_version"; then
        echo 'Expected the pinned 1.102 bootstrap compiler' >&2
        exit 1
    fi
    rustle_use_stage0_clif "$seed" "$(realpath -e "$RUSTLE_STAGE0_CLIF")"
else
    rustle_use_host_seed "$seed" "$pin" --building-rustdoc
fi
export RUSTLE_OHM_STD_SEED="$seed" RUSTLE_OHM_SEED_BACKEND="$RUSTLE_BUILD_CLIF"
export RUSTLE_OHM_SEED_LIBS="$LD_LIBRARY_PATH"
# The driver and the seed can share the same librustc_driver.so SONAME.
# Never let dynamic loader search order choose between these compilers.
export LD_LIBRARY_PATH="$driver/lib"
plugins=("$driver/lib/rustlib/$target/codegen-backends"/librustc_codegen_cranelift*.so)
if [[ ${#plugins[@]} != 1 || ! -f ${plugins[0]}.rustc-version ]]; then
    echo 'Expected a single stamped Ohm backend' >&2
    exit 1
fi
version=$("$driver/bin/rustc" -vV)
if ! grep -Fxq "host: $target" <<<"$version" ||
   ! grep -Eq '^release: 1\.100\.0(-|$)' <<<"$version" ||
   ! grep -Eq '^Cranelift version: 0\.135\.' <<<"$version"; then
    echo 'Expected Ohm 1.100.0 with Cranelift 0.135 on the native GNU/Linux host' >&2
    exit 1
fi
for file in "$driver/bin/rustc" "${plugins[0]}"; do
    deps=$(ldd "$file")
    if rustle_unexpected_libraries <<<"$deps"; then
        echo 'Unexpected dependency in Ohm compiler or backend' >&2
        exit 1
    fi
done
mkdir "$work/bin"
ln -s "$tools/ohm-std-rustc" "$work/bin/rustc"
export RUSTLE_OHM_STD_PROXY="$work/bin/rustc" RUSTLE_OHM_STD_DRIVER="$driver"
export RUSTLE_OHM_STD_TOOLS="$tools"
export RUSTLE_STD_RUSTC="$driver/bin/rustc" RUSTLE_CLIF_BACKEND="${plugins[0]}"
"$tools/build-sysroot.sh" --shared-std "$3"
