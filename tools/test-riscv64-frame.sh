#!/usr/bin/env bash
# Reproduce the large-frame epilogue from the pinned coretests suite.
set -euo pipefail
plugin=$(realpath -e "${1:?expected a Cranelift plugin path}")
root=$(rustc +nightly-2026-11-13 --print sysroot)
export LD_LIBRARY_PATH="$root/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
src="$root/lib/rustlib/src/rust/library/coretests/tests/num/wrapping.rs"
# At O0 the assertions generate a large stack frame and enough branches
# for an island between the frame-size constant and the final sp update.
# Only change the entry point, preserving the upstream assertions.
sed -n '/^fn wrapping_int_api() {$/,/^}$/p' "$src" >"$work/upstream.rs"
sed '1s/wrapping_int_api/main/' "$work/upstream.rs" >"$work/frame.rs"
grep -Fq 'wrapping_neg()' "$work/frame.rs"
# Also exercise the complete upstream module under libtest, together with copies
# that reserve more stack and cross additional immediate and page boundaries.
{
    cat "$src"
    for size in 2048 4096 8192 65536; do
        echo '#[test]'
        echo "fn wrapping_frame_$size() {"
        echo "    let mut padding = [0u8; $size];"
        echo '    std::hint::black_box(&mut padding);'
        tail -n +2 "$work/upstream.rs"
    done
} >"$work/harness.rs"
compile() {
    local backend=$1 opt=$2
    shift 2
    "$root/bin/rustc" --edition=2024 --target riscv64gc-unknown-linux-gnu \
        -Clinker=riscv64-linux-gnu-gcc -Zunstable-options -Clinker-features=-lld \
        -Clink-arg=-fuse-ld=bfd "-Zcodegen-backend=$backend" -Copt-level="$opt" \
        -Ccodegen-units=1 "$@" -o "$work/probe"
}
for backend in llvm "$plugin"; do
    compile "$backend" 0 "$work/frame.rs"
    timeout 60 qemu-riscv64 -L "${QEMU_LD_PREFIX:-/usr/riscv64-linux-gnu}" "$work/probe"
    compile "$backend" 0 --test "$work/harness.rs"
    timeout 60 qemu-riscv64 -L "${QEMU_LD_PREFIX:-/usr/riscv64-linux-gnu}" "$work/probe" --test-threads=1
    echo "RV64 ${backend##*/} wrapping_int_api passed"
    for level in 2 3; do
        compile "$backend" "$level" "$(dirname "$0")/test-forward-fill.rs"
        timeout 60 qemu-riscv64 -L "${QEMU_LD_PREFIX:-/usr/riscv64-linux-gnu}" "$work/probe"
        echo "RV64 ${backend##*/} O$level forward fill passed"
    done
done
