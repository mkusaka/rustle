#!/usr/bin/env bash
# Require explicit compiler-builtins declarations and implicit f128
# comparison calls to agree in the same Cranelift object module.
set -euo pipefail
plugin=$(realpath -e "${1:?expected a Cranelift plugin path}")
shift
root=${RUSTLE_TEST_SYSROOT:-$(rustc +nightly-2026-11-13 --print sysroot)}
if (($# == 0)); then
    set -- x86_64-unknown-linux-gnu aarch64-unknown-linux-gnu riscv64gc-unknown-linux-gnu
fi
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cat >"$work/compare.rs" <<'RS'
#![feature(f128)]
#![no_std]

#[cfg(target_arch = "aarch64")]
type Cmp = i32;
#[cfg(not(target_arch = "aarch64"))]
type Cmp = isize;

unsafe extern "C" {
    fn __eqtf2(a: f128, b: f128) -> Cmp;
    fn __netf2(a: f128, b: f128) -> Cmp;
    fn __lttf2(a: f128, b: f128) -> Cmp;
    fn __letf2(a: f128, b: f128) -> Cmp;
    fn __gttf2(a: f128, b: f128) -> Cmp;
    fn __getf2(a: f128, b: f128) -> Cmp;
}

#[unsafe(no_mangle)]
pub fn explicit(a: f128, b: f128) -> [Cmp; 6] {
    unsafe { [__eqtf2(a,b), __netf2(a,b), __lttf2(a,b), __letf2(a,b), __gttf2(a,b), __getf2(a,b)] }
}

#[unsafe(no_mangle)]
pub fn implicit(a: f128, b: f128) -> [bool; 6] {
    [a == b, a != b, a < b, a <= b, a > b, a >= b]
}
RS
for target; do
    "$root/bin/rustc" --target "$target" -Zcodegen-backend="$plugin" \
        --crate-type=lib --edition=2024 -Cpanic=abort -Ccodegen-units=1 \
        --emit=obj="$work/compare.o" "$work/compare.rs"
    echo "$target f128 comparison signatures agree"
done
