#!/usr/bin/env bash
# Build Rustle and the target sysroot using a matching Cranelift-only host.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
host=$(realpath -e "${1:-$repo/target/host}")
out=$(realpath -m "${2:-$repo/target/portable}")
target=x86_64-unknown-linux-gnu
if (( $# > 2 )) || [[ -e "$out" || -L "$out" ]]; then
    echo 'Usage: tools/build-portable.sh [host directory] [new output directory]' >&2
    exit 2
fi
if [[ -n ${RUSTLE_BOOTSTRAP_SYSROOT:-} || -n ${RUSTLE_BOOTSTRAP_CLIF:-} ]]; then
    seed=$(realpath -e "${RUSTLE_BOOTSTRAP_SYSROOT:?Supply both the seed sysroot and its Cranelift backend}")
    producer=$(realpath -e "${RUSTLE_BOOTSTRAP_CLIF:?Supply both the seed sysroot and its Cranelift backend}")
fi
export LD_LIBRARY_PATH="$host/lib:$host/lib/rustlib/$target/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export RUSTC="$host/bin/rustc" RUSTDOC="$host/bin/rustdoc"
candidates=("$host/lib/rustlib/$target/codegen-backends"/librustc_codegen_cranelift*.so)
if [[ ${#candidates[@]} != 1 || ! -f "${candidates[0]}" ]]; then
    echo 'Expected the host to contain exactly one Cranelift backend' >&2
    exit 1
fi
clif=${candidates[0]}
source "$repo/tools/host-seed.sh"
audit(){
    local deps
    deps=$(ldd "$1")
    if rustle_unexpected_libraries <<<"$deps"; then
        echo "Unexpected runtime dependency of $(basename "$1")" >&2
        exit 1
    fi
}
for f in "$RUSTC" "$RUSTDOC" "$host/bin/cargo" "$clif"; do audit "$f"; done
mkdir -p "$(dirname "$out")"
tmp=$(mktemp -d "$(dirname "$out")/.portable.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
unset RUSTC_WORKSPACE_WRAPPER CARGO_ENCODED_RUSTFLAGS RUSTFLAGS
export RUSTC_WRAPPER="$repo/tools/clif-rustc" RUSTLE_BUILD_CLIF="$clif"
export CARGO_TARGET_DIR="$tmp/build" CARGO_BUILD_BUILD_DIR="$tmp/build"
export CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0
mkdir "$tmp/product"
for crate in backend cli; do
    features=()
    if [[ $crate == cli ]]; then features=(--features resident); fi
    "$host/bin/cargo" build --locked --no-default-features "${features[@]}" --manifest-path "$repo/crates/$crate/Cargo.toml" \
        -j "${JOBS:-2}"
done
for f in librustc_codegen_rustle.so cargo-rustle rustle-rustc; do
    audit "$tmp/build/debug/$f"
    cp "$tmp/build/debug/$f" "$tmp/product/"
done
if [[ -n ${RUSTLE_BOOTSTRAP_SYSROOT:-} ]]; then
    "$repo/tools/pair-sysroot.sh" "$seed" "$producer" "$host" "$tmp/product/sysroot"
else
    RUSTLE_STD_RUSTC="$RUSTC" RUSTLE_CLIF_BACKEND="$clif" \
        "$repo/tools/build-sysroot.sh" "$tmp/product/sysroot"
fi
mv -T "$tmp/product" "$out"
