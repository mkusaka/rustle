#!/usr/bin/env bash
# Compare the baseline and native-half FMA paths on a CPU with FP16.
set -euo pipefail
loader="${QEMU_AARCH64_LD_PREFIX:-${QEMU_LD_PREFIX:-/usr/aarch64-linux-gnu}}"
plugin=$(realpath -e "${1:?expected a Cranelift plugin path}")
root=$(rustc +nightly-2026-11-13 --print sysroot)
export LD_LIBRARY_PATH="$root/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
exact='3001 [3001, b001, 8000] [3001, b001, 0000, 4200]'
double='3000 [3000, b000, 8000] [3000, b000, 0000, 4200]'
for backend in llvm "$plugin"; do
    for mode in baseline fp16; do
        flags=()
        if [[ $mode == fp16 ]]; then flags=(-Ctarget-feature=+fp16); fi
        for level in 0 3; do
            "$root/bin/rustc" --edition=2024 --target aarch64-unknown-linux-gnu \
                -Clinker=aarch64-linux-gnu-gcc -Zunstable-options -Clinker-features=-lld \
                -Clink-arg=-fuse-ld=bfd "-Zcodegen-backend=$backend" "-Copt-level=$level" "${flags[@]}" \
                "$(dirname "$0")/test-arm64-f16-fma.rs" -o "$work/probe"
            bits=$(timeout 60 qemu-aarch64 -cpu max -L "$loader" "$work/probe")
            echo "AArch64 ${backend##*/} $mode O$level f16 mul_add (scalar, x3, x4): $bits"
            if [[ $backend == llvm && $mode == baseline && $level == 0 && $bits == "$double" ]]; then
                echo 'Known LLVM baseline double rounding. The exact magnitude rounds to 0x3001.'
            else
                test "$bits" = "$exact"
            fi
        done
    done
done
