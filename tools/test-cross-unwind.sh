#!/usr/bin/env bash
# Check cleanup and panic payloads across Rust frames and a thread boundary.
set -euo pipefail
plugin=$(realpath -e "${1:?expected a Cranelift plugin path}")
case "${2:?expected aarch64 or riscv64}" in
    aarch64) target=aarch64-unknown-linux-gnu ;;
    riscv64) target=riscv64gc-unknown-linux-gnu ;;
    *) echo 'expected aarch64 or riscv64' >&2; exit 2 ;;
esac
arch=$2
root=$(rustc +nightly-2026-11-13 --print sysroot)
export LD_LIBRARY_PATH="$root/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
# std defines its own personality. Force a cleanup into the same CGU to
# catch mismatched ABI extensions between that definition and the CIE.
"$root/bin/rustc" --edition=2024 --target "$target" --emit=obj -Ccodegen-units=1 \
    -Cpanic=unwind -Crelocation-model=pic "-Zcodegen-backend=$plugin" \
    "$(dirname "$0")/test-cross-personality.rs" -o "$work/personality.o"
readelf -wf "$work/personality.o" >"$work/frames"
grep -Fq 'zLPR' "$work/frames"
for backend in llvm "$plugin"; do
    for level in 0 3; do
        "$root/bin/rustc" --edition=2024 --target "$target" "-Clinker=$arch-linux-gnu-gcc" \
            -Zunstable-options -Clinker-features=-lld -Clink-arg=-fuse-ld=bfd \
            "-Zcodegen-backend=$backend" "-Copt-level=$level" -Cpanic=unwind \
            "$(dirname "$0")/test-cross-unwind.rs" -o "$work/probe"
        timeout 60 "qemu-$arch" -L "${QEMU_LD_PREFIX:-/usr/$arch-linux-gnu}" "$work/probe" >"$work/out"
        grep -Fxq ok "$work/out"
        "$root/bin/rustc" --edition=2024 --target "$target" "-Clinker=$arch-linux-gnu-gcc" \
            -Clink-arg=-fuse-ld=bfd "-Zcodegen-backend=$backend" "-Copt-level=$level" \
            "$(dirname "$0")/test-cross-labels.rs" -o "$work/labels"
        timeout 60 "qemu-$arch" -L "${QEMU_LD_PREFIX:-/usr/$arch-linux-gnu}" "$work/labels"
        echo "$arch ${backend##*/} opt-level=$level unwind and asm labels passed"
    done
done
