#!/usr/bin/env bash
# Requires AArch64 GNU as with faminmax and fp8, plus QEMU user mode with FEAT_FAMINMAX and FEAT_FP8.
set -euo pipefail
plugin=$(realpath -e "${1:?expected a Cranelift plugin path}")
root=$(rustc +nightly-2026-11-13 --print sysroot)
src=$(dirname "$0")/test-aarch64-neon-ext.rs
export LD_LIBRARY_PATH="$root/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
loader="${QEMU_AARCH64_LD_PREFIX:-${QEMU_LD_PREFIX:-/usr/aarch64-linux-gnu}}"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
for level in 0 3; do
    for backend in llvm "$plugin"; do
        "$root/bin/rustc" --edition=2024 --target aarch64-unknown-linux-gnu \
            -Clinker=aarch64-linux-gnu-gcc -Zunstable-options -Clinker-features=-lld \
            -Clink-arg=-fuse-ld=bfd "-Zcodegen-backend=$backend" "-Copt-level=$level" \
            "$src" -o "$work/probe"
        timeout 60 qemu-aarch64 -cpu max -L "$loader" "$work/probe" >"$work/${backend##*/}.out"
    done
    test "$(wc -l <"$work/llvm.out")" -eq 605
    diff -u "$work/llvm.out" "$work/${plugin##*/}.out"
    echo "AArch64 O$level passed 7,260 FAMIN/FAMAX/FSCALE lane comparisons"
done
