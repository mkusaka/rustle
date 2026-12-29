#!/usr/bin/env bash
# Build Rustle and the target sysroot using a matching Cranelift-only host.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
host=$(realpath -e "${1:-$repo/target/host}")
out=$(realpath -m "${2:-$repo/target/portable}")
target=x86_64-unknown-linux-gnu
if [[ -e "$out" || -L "$out" ]] || { (( $# > 2 )) && [[ $# != 4 || $3 != --benchmark-sysroot ]]; }; then
    echo 'Usage: tools/build-portable.sh [host directory] [new output directory] [--benchmark-sysroot DIR]' >&2
    exit 2
fi
if (( $# == 4 )); then
    shared=$(realpath -e "$4")
    [[ -f $shared/rustle-sysroot.json ]]
elif [[ -n ${RUSTLE_BOOTSTRAP_SYSROOT:-} || -n ${RUSTLE_BOOTSTRAP_CLIF:-} ]]; then
    seed=$(realpath -e "${RUSTLE_BOOTSTRAP_SYSROOT:?Supply both the seed sysroot and its Cranelift backend}")
    producer=$(realpath -e "${RUSTLE_BOOTSTRAP_CLIF:?Supply both the seed sysroot and its Cranelift backend}")
fi
# Build scripts can invoke bare compiler names and native tools. Use the
# same pinned driver, loader search path and GNU tools as a host rebuild.
tools=$repo/tools
source "$tools/host-seed.sh"
rustle_use_host_seed "$host" 8eb778d04094d3af4b26580cab327e0413eb1e02
audit(){
    local deps
    deps=$(ldd "$1")
    if rustle_unexpected_libraries <<<"$deps"; then
        echo "Unexpected runtime dependency of $(basename "$1")" >&2
        exit 1
    fi
}
mkdir -p "$(dirname "$out")"
tmp=$(mktemp -d "$(dirname "$out")/.portable.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
unset CARGO RUSTFLAGS RUSTUP_TOOLCHAIN CARGO_BUILD_TARGET CARGO_BUILD_RUSTC CARGO_BUILD_RUSTDOC
unset CARGO_BUILD_RUSTC_WRAPPER CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER
export CARGO_ENCODED_RUSTFLAGS=''
export CARGO_TARGET_DIR="$tmp/build" CARGO_BUILD_BUILD_DIR="$tmp/build"
export CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0
mkdir "$tmp/product"
for crate in backend cli; do
    features=()
    if [[ $crate == cli ]]; then features=(--features resident); fi
    rustle_with_gnu_tools "$target" "$host/bin/cargo" build --locked --no-default-features \
        "${features[@]}" --manifest-path "$repo/crates/$crate/Cargo.toml" \
        -j "${JOBS:-2}"
done
for f in librustc_codegen_rustle.so cargo-rustle rustle-rustc; do
    audit "$tmp/build/debug/$f"
    cp "$tmp/build/debug/$f" "$tmp/product/"
done
# Temporary paired benchmarks must use the same already-staged libraries.
if (( $# == 4 )); then
    ln -s "$shared" "$tmp/product/sysroot"
elif [[ -n ${RUSTLE_BOOTSTRAP_SYSROOT:-} ]]; then
    "$repo/tools/pair-sysroot.sh" "$seed" "$producer" "$host" "$tmp/product/sysroot"
else
    RUSTLE_STD_RUSTC="$RUSTC" RUSTLE_CLIF_BACKEND="$RUSTLE_BUILD_CLIF" \
        rustle_with_gnu_tools "$target" "$repo/tools/build-sysroot.sh" --shared-std "$tmp/product/sysroot"
fi
if (( $# != 4 )); then
    python3 "$tools/stage-build-std.py" "$host" "$tmp/product/sysroot"
fi
python3 "$tools/audit-native.py" --portable "$tmp/product"
mv -T "$tmp/product" "$out"
