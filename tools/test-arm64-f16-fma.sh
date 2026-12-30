#!/usr/bin/env bash
# Compare the baseline and native-half FMA paths on a CPU with FP16.
set -euo pipefail
plugin=$(realpath -e "${1:?expected a Cranelift plugin path}")
root=$(rustc +nightly-2026-11-13 --print sysroot)
export LD_LIBRARY_PATH="$root/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
for backend in llvm "$plugin"; do
    for mode in baseline fp16; do
        flags=()
        if [[ $mode == fp16 ]]; then flags=(-Ctarget-feature=+fp16); fi
        "$root/bin/rustc" --edition=2024 --target aarch64-unknown-linux-gnu \
            -Clinker=aarch64-linux-gnu-gcc -Zunstable-options -Clinker-features=-lld \
            -Clink-arg=-fuse-ld=bfd "-Zcodegen-backend=$backend" -Copt-level=0 "${flags[@]}" \
            "$(dirname "$0")/test-arm64-f16-fma.rs" -o "$work/probe"
        bits=$(timeout 60 qemu-aarch64 -cpu max -L "${QEMU_LD_PREFIX:-/usr/aarch64-linux-gnu}" "$work/probe")
        echo "AArch64 ${backend##*/} $mode f16::mul_add returned 0x$bits"
        if [[ $backend == llvm && $mode == baseline && $bits == 3000 ]]; then
            echo 'Known LLVM baseline double rounding at O0. The exact result rounds to 0x3001.'
        else
            test "$bits" = 3001
        fi
    done
done
