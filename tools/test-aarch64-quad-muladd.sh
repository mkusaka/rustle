#!/usr/bin/env bash
# Exercise the Rust intrinsic with no fallback body, C library or libm.
set -euo pipefail
compiler=$(realpath "${1:?expected compiler and plugin paths}")
plugin=$(realpath "${2:?expected plugin path}")
cc=${AARCH64_CC:-aarch64-linux-gnu-gcc}
runner=${QEMU_AARCH64:-qemu-aarch64}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
cat > probe.rs <<'RS'
#![feature(no_core, lang_items, f128, intrinsics)]
#![no_core]
#[lang = "pointee_sized"] pub trait PointeeSized {}
#[lang = "meta_sized"] pub trait MetaSized: PointeeSized {}
#[lang = "sized"] pub trait Sized: MetaSized {}
#[lang = "copy"] pub trait Copy {}
#[rustc_intrinsic] fn fmuladd<T>(x: T, y: T, z: T) -> T;
#[unsafe(no_mangle)] pub extern "C" fn check(x: f128, y: f128, z: f128) -> f128 {
    fmuladd(x, y, z)
}
RS
cat > oracle.c <<'C'
typedef long double Quad;
typedef unsigned __int128 Bits;
typedef union { Bits bits; Quad value; } Number;
_Static_assert(__LDBL_MANT_DIG__ == 113, "binary128 required");
extern Quad check(Quad, Quad, Quad);
static const Quad sample[] = {
    0.L, -0.L, 1.L, -1.L, 0.5L, -0.5L, 1.5L, -1.5L,
    0x1.0000000000000000000000000001p0L, 0x1.fffffffffffffffffffffffffffep-1L,
    0x1p-16494L, 0x1p-16382L, __LDBL_MAX__, -__LDBL_MAX__,
    __builtin_infl(), __builtin_nanl("")
};
static int test(void) {
    for (unsigned i = 0; i < 16; ++i)
    for (unsigned j = 0; j < 16; ++j)
    for (unsigned k = 0; k < 16; ++k) {
        Quad x = sample[i], y = sample[j], z = sample[k];
        volatile Quad product = x * y;
        Number expected = {.value = product + z}, actual = {.value = check(x, y, z)};
        if (actual.bits != expected.bits &&
            !(__builtin_isnan(actual.value) && __builtin_isnan(expected.value)))
            return 1;
    }
    return 0;
}
void _start(void) {
    register long result __asm__("x0") = test();
    register long exit_nr __asm__("x8") = 93;
    __asm__ volatile("svc 0" :: "r"(result), "r"(exit_nr) : "memory");
    __builtin_unreachable();
}
C
"$cc" -O2 -ffreestanding -fno-stack-protector -ffp-contract=off -c oracle.c
for target in aarch64-unknown-none aarch64-unknown-linux-gnu aarch64-unknown-linux-musl; do
    for level in 0 3; do
        "$compiler" -Zcodegen-backend="$plugin" --target="$target" --crate-type=lib \
            -Cpanic=abort -Copt-level="$level" -Awarnings --emit=obj -o probe.o probe.rs
        "$cc" -nostdlib -static -Wl,-e,_start -o probe oracle.o probe.o -lgcc
        "$runner" ./probe
        echo "$target O$level passed 4,096 binary128 fmuladd triples"
    done
done
