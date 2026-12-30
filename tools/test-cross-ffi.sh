#!/usr/bin/env bash
# Verify both directions of the GNU C variadic ABI under user-mode QEMU.
set -euo pipefail
plugin=$(realpath -e "${1:?expected a Cranelift plugin path}")
case "${2:?expected aarch64, riscv64 or s390x}" in
    aarch64) target=aarch64-unknown-linux-gnu ;;
    riscv64) target=riscv64gc-unknown-linux-gnu ;;
    s390x) target=s390x-unknown-linux-gnu ;;
    *) echo 'expected aarch64, riscv64 or s390x' >&2; exit 2 ;;
esac
arch=$2
loader_var="QEMU_${arch^^}_LD_PREFIX"
loader="${!loader_var:-${QEMU_LD_PREFIX:-/usr/$arch-linux-gnu}}"
tools=$(dirname "$0")
root=$(rustc +nightly-2026-11-13 --print sysroot)
export LD_LIBRARY_PATH="$root/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
# GCC may reference the loader stack guard. Revisit the GNU libc linker
# script after ffi.o so its AS_NEEDED loader is considered for this object.
for level in 0 3; do
    "$arch-linux-gnu-gcc" -std=c11 -Wall -Wextra -Werror "-O$level" -fPIC -fstack-protector-strong \
        -c "$tools/test-cross-ffi.c" -o "$work/ffi.o"
    for backend in llvm "$plugin"; do
        "$root/bin/rustc" --edition=2024 --target "$target" "-Clinker=$arch-linux-gnu-gcc" \
            -Zunstable-options -Clinker-features=-lld -Clink-arg=-fuse-ld=bfd \
            "-Zcodegen-backend=$backend" "-Copt-level=$level" "-Clink-arg=$work/ffi.o" -Clink-arg=-lc \
            "$tools/test-cross-ffi.rs" -o "$work/probe"
        timeout 60 "qemu-$arch" -L "$loader" "$work/probe" >"$work/out"
        grep -Fxq ok "$work/out"
        echo "$arch ${backend##*/} opt-level=$level GCC FFI passed"
    done
done
if [[ $arch == aarch64 || $arch == riscv64 ]]; then
    python3 "$tools/test-cross-quad-varargs.py" "$root/bin/rustc" "$plugin" "$arch"
fi
