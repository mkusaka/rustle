#!/usr/bin/env bash
# Compare Rust methods and direct intrinsics against the musl binary128 ABI.
set -euo pipefail
plugin=$(realpath -e "${1:?expected a Cranelift plugin path}")
case "${2:?expected aarch64 or riscv64}" in
    aarch64) target=aarch64-unknown-linux-musl ;;
    riscv64) target=riscv64gc-unknown-linux-musl ;;
    *) echo 'expected aarch64 or riscv64' >&2; exit 2 ;;
esac
arch=$2
src=$(dirname "$0")/test-musl-f128.rs
root=$(rustc +nightly-2026-11-13 --print sysroot)
export LD_LIBRARY_PATH="$root/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
flags=(--edition=2024 --target "$target" -Ctarget-feature=+crt-static -Clink-self-contained=yes
       "-Clinker=$arch-linux-gnu-gcc" -Zunstable-options -Clinker-features=-lld -Clink-arg=-fuse-ld=bfd)
for level in 0 3; do
    # The pinned LLVM backend can crash compiling v2f128 math at O3.
    # Check scalar intrinsics on both and compare Rustle's vector lanes
    # directly with the corresponding C long double functions.
    for backend in llvm "$plugin"; do
        extra=()
        if [[ $backend != llvm ]]; then extra=(--cfg vectors); fi
        "$root/bin/rustc" "${flags[@]}" "-Copt-level=$level" "-Zcodegen-backend=$backend" \
            "${extra[@]}" "$src" -o "$work/probe"
        timeout 60 "qemu-$arch" "$work/probe" >"$work/${backend##*/}.out"
    done
    diff -u "$work/llvm.out" "$work/${plugin##*/}.out"
    echo "$arch musl O$level passed 19 binary128 scalar/vector intrinsics and 11 Rust methods"
done
