#!/usr/bin/env bash
# Test no_core Rust intrinsics against C libm for every half input.
set -euo pipefail
compiler=$(realpath "${1:?expected compiler and plugin paths}")
plugin=$(realpath "${2:?expected plugin path}")
src=$(dirname "$(realpath "$0")")/test-aarch64-half-math.rs
cc=${AARCH64_CC:-aarch64-linux-gnu-gcc}
runner=${QEMU_AARCH64:-qemu-aarch64}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
cat > half.c <<'C'
typedef union { unsigned short bits; _Float16 value; } Half;
#define UNARY(op) extern _Float16 send_##op(_Float16); extern float op##f(float);
UNARY(exp) UNARY(exp2) UNARY(log) UNARY(log2) UNARY(log10) UNARY(sin) UNARY(cos)
extern _Float16 send_powf(_Float16, _Float16);
extern float powf(float, float);
extern int printf(const char *, ...);

static int check(const char *op, unsigned raw, _Float16 result, float reference) {
    Half got = {.value = result}, expected = {.value = (_Float16)reference};
    if (got.bits == expected.bits ||
        ((got.bits & 0x7fff) > 0x7c00 && (expected.bits & 0x7fff) > 0x7c00))
        return 0;
    printf("%s(%04x) returned %04x, expected %04x\n", op, raw, got.bits, expected.bits);
    return 1;
}
int main(void) {
    const _Float16 powers[] = {-3, -1, -0.5, 0, 0.5, 1, 2, 3};
    for (unsigned i = 0; i < 65536; ++i) {
        Half x = {.bits = i};
#define TEST(op) if (check(#op, i, send_##op(x.value), op##f(x.value))) return 1;
        TEST(exp) TEST(exp2) TEST(log) TEST(log2) TEST(log10) TEST(sin) TEST(cos)
        for (unsigned j = 0; j < 8; ++j)
            if (check("powf", i, send_powf(x.value, powers[j]), powf(x.value, powers[j])))
                return 1;
    }
    return 0;
}
C
"$cc" -std=gnu11 -O2 -fno-builtin -fno-stack-protector -c half.c -o half.o
for libc in gnu musl; do
    target=aarch64-unknown-linux-$libc
    for level in 0 3; do
        "$compiler" -Zcodegen-backend="$plugin" --target="$target" --crate-type=lib -Awarnings \
            -Cpanic=abort -Copt-level="$level" --emit=obj -o probe.o "$src"
        if [[ $libc == gnu ]]; then
            "$cc" -static -o check half.o probe.o -lm
        else
            runtime=$("$compiler" --print target-libdir --target="$target")/self-contained
            "$cc" -nostdlib -static -o check "$runtime"/{crt1,crti,crtbegin}.o half.o probe.o \
                -Wl,--start-group "$runtime/libc.a" -lgcc -Wl,--end-group "$runtime"/{crtend,crtn}.o
        fi
        "$runner" ./check
        echo "$target O$level passed 983,040 binary16 libm checks"
    done
done
