#!/usr/bin/env bash
# Requires GNU as and user-mode QEMU supporting the BF16 instruction set.
set -euo pipefail
plugin=$(realpath -e "${1:?expected a Cranelift plugin path}")
root=$(rustc +nightly-2026-11-13 --print sysroot)
src=$(dirname "$0")/test-aarch64-bf16-cvt.rs
export LD_LIBRARY_PATH="$root/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
loader="${QEMU_AARCH64_LD_PREFIX:-${QEMU_LD_PREFIX:-/usr/aarch64-linux-gnu}}"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
for level in 0 3; do
    for backend in llvm "$plugin"; do
        "$root/bin/rustc" --edition=2024 --target aarch64-unknown-linux-gnu \
            -Clinker=aarch64-linux-gnu-gcc -Zunstable-options -Clinker-features=-lld \
            -Clink-arg=-fuse-ld=bfd "-Zcodegen-backend=$backend" "-Copt-level=$level" \
            -Ctarget-feature=+fp8 "$src" -o "$work/probe"
        timeout 60 qemu-aarch64 -cpu max -L "$loader" "$work/probe" >"$work/${backend##*/}.out"
    done
    grep -Fxq "327680 binary32 to bfloat16 conversions passed" "$work/llvm.out"
    cmp "$work/llvm.out" "$work/${plugin##*/}.out"
    echo "AArch64 O$level passed 327,680 bfloat16 conversions with +fp8"
done
