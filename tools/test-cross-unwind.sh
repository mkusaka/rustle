#!/usr/bin/env bash
# Check cleanup and panic payloads across Rust frames and a thread boundary.
set -euo pipefail
plugin=$(realpath -e "${1:?expected a Cranelift plugin path}")
case "${2:?expected aarch64, riscv64 or s390x}" in
    aarch64) target=aarch64-unknown-linux-gnu ;;
    riscv64) target=riscv64gc-unknown-linux-gnu ;;
    s390x) target=s390x-unknown-linux-gnu ;;
    *) echo 'expected aarch64, riscv64 or s390x' >&2; exit 2 ;;
esac
arch=$2
libc=${3:-gnu}
flags=()
loader_var="QEMU_${arch^^}_LD_PREFIX"
loader="${!loader_var:-${QEMU_LD_PREFIX:-/usr/$arch-linux-gnu}}"
runner=("qemu-$arch" -L "$loader")
case "$arch:$libc" in
    *:gnu) ;;
    aarch64:musl|riscv64:musl)
        target="${target%-gnu}-musl"
        flags=(-Clink-self-contained=yes -Ctarget-feature=+crt-static)
        runner=("qemu-$arch")
        ;;
    *) echo 'musl is supported on aarch64 and riscv64 only' >&2; exit 2 ;;
esac
run() {
    local headers
    if [[ $libc == musl ]]; then
        headers=$(readelf -lW "$1")
    fi
    if [[ ${headers:-} == *INTERP* ]]; then
        echo 'expected a statically linked musl program' >&2
        return 1
    fi
    timeout 60 "${runner[@]}" "$1"
}
root=$(rustc +nightly-2026-11-13 --print sysroot)
export LD_LIBRARY_PATH="$root/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
# std defines its own personality. Force a cleanup into the same CGU to
# catch mismatched ABI extensions between that definition and the CIE.
"$root/bin/rustc" --edition=2024 --target "$target" "${flags[@]}" --emit=obj -Ccodegen-units=1 \
    -Cpanic=unwind -Crelocation-model=pic "-Zcodegen-backend=$plugin" \
    "$(dirname "$0")/test-cross-personality.rs" -o "$work/personality.o"
readelf -wf "$work/personality.o" >"$work/frames"
grep -Fq 'zLPR' "$work/frames"
for backend in llvm "$plugin"; do
    for level in 0 3; do
        "$root/bin/rustc" --edition=2024 --target "$target" "${flags[@]}" "-Clinker=$arch-linux-gnu-gcc" \
            -Zunstable-options -Clinker-features=-lld -Clink-arg=-fuse-ld=bfd \
            "-Zcodegen-backend=$backend" "-Copt-level=$level" -Cpanic=unwind \
            "$(dirname "$0")/test-cross-unwind.rs" -o "$work/probe"
        run "$work/probe" >"$work/out"
        grep -Fxq ok "$work/out"
        "$root/bin/rustc" --edition=2024 --target "$target" "${flags[@]}" "-Clinker=$arch-linux-gnu-gcc" \
            -Clink-arg=-fuse-ld=bfd "-Zcodegen-backend=$backend" "-Copt-level=$level" \
            "$(dirname "$0")/test-cross-labels.rs" -o "$work/labels"
        run "$work/labels"
        if [[ $arch == s390x ]]; then
            "$root/bin/rustc" --edition=2024 --target "$target" "${flags[@]}" "-Clinker=$arch-linux-gnu-gcc" \
                -Clink-arg=-fuse-ld=bfd "-Zcodegen-backend=$backend" "-Copt-level=$level" \
                "$(dirname "$0")/test-s390x-asm.rs" -o "$work/facilities"
            run \
                "$work/facilities" >"$work/facilities.$level.${backend##*/}"
            cmp "$work/facilities.$level.llvm" "$work/facilities.$level.${backend##*/}"
        fi
        echo "$target ${backend##*/} opt-level=$level unwind and asm labels passed"
    done
done
if [[ $arch == aarch64 || $arch == riscv64 ]]; then
    python3 "$(dirname "$0")/test-cross-variadic-unwind.py" "$root/bin/rustc" "$plugin" "$arch" "$libc"
fi
