#include <stdarg.h>
#include <stdint.h>

typedef struct { int64_t a, b, c; } Triple;

extern Triple rust_large(Triple, int, int, int, int, int, int, ...);
extern int64_t rust_consume(va_list);
extern void rust_throw(int, ...);

// Both a hidden return pointer and the by-value Triple affect the location
// of the first stack argument. Reject any permutation of the scalar pairs.
Triple c_large(Triple t, int a, int b, int c, int d, int e, int f, ...) {
    va_list ap;
    va_start(ap, f);
    t.a += a + 2*b + 3*c + 4*d + 5*e + 6*f;
    for (int i = 1; i <= 10; i++) {
        t.b += i * va_arg(ap, int64_t);
        t.c += i * va_arg(ap, double);
    }
    va_end(ap);
    return t;
}

Triple call_rust(void) {
    return rust_large((Triple){100, 200, 300}, 1, 2, 3, 4, 5, 6,
                      INT64_C(1), 2., INT64_C(2), 4., INT64_C(3), 6.,
                      INT64_C(4), 8., INT64_C(5), 10., INT64_C(6), 12.,
                      INT64_C(7), 14., INT64_C(8), 16., INT64_C(9), 18.,
                      INT64_C(10), 20.);
}

// Hand an actual GCC va_list to Rust with both register banks still live.
int64_t forward_list(int first, ...) {
    va_list ap;
    va_start(ap, first);
    int64_t result = rust_consume(ap);
    va_end(ap);
    return first + result;
}

void c_bridge(int first, ...) {
    va_list ap;
    va_start(ap, first);
    double x = va_arg(ap, double);
    va_end(ap);
    rust_throw(first, x);
}

// Two independent C cleanup handlers surround an assembly callback.
typedef uintptr_t (*Callback)(uintptr_t);
extern void rust_record(uintptr_t);
static void record(uintptr_t *n) { rust_record(*n); }

uintptr_t nested_bridge(Callback f, uintptr_t flag, uintptr_t n) {
    uintptr_t marker __attribute__((cleanup(record))) = n;
    return f(flag) + 1;
}

// R9 is still available to the final scalar when a two-register integer
// cannot fit. By-value aligned pairs must skip the slot after the 7th word.
typedef struct __attribute__((aligned(16))) { uint64_t lo, hi; } Pair;
typedef struct __attribute__((packed)) { uint8_t hi; uint64_t lo; } Packed;
#define FIVE uint64_t a, uint64_t b, uint64_t c, uint64_t d, uint64_t e
#define SEVEN FIVE, uint64_t f, uint64_t g

extern __uint128_t rust_wide(FIVE, __uint128_t, uint64_t);
extern uint64_t rust_pair(SEVEN, Pair, uint64_t);
extern uint64_t rust_packed(SEVEN, Packed, uint64_t);

__uint128_t c_wide(FIVE, __uint128_t x, uint64_t z) {
    return x + a + 2*b + 3*c + 4*d + 5*e + z;
}

uint64_t c_pair(SEVEN, Pair x, uint64_t z) {
    return a + 2*b + 3*c + 4*d + 5*e + 6*f + 7*g + x.lo + 11*x.hi + z;
}

uint64_t c_packed(SEVEN, Packed x, uint64_t z) {
    return a + 2*b + 3*c + 4*d + 5*e + 6*f + 7*g + x.lo + 11*x.hi + z;
}

int check_stack_args(void) {
    __uint128_t x = ((__uint128_t)0x12345678 << 64) + 0x600;
    Pair pair = {10, 11};
    Packed packed = {11, 10};
    if (rust_wide(1, 2, 3, 4, 5, x, 8) != x + 63) return 1;
    if (rust_pair(1, 2, 3, 4, 5, 6, 7, pair, 8) != 279) return 2;
    if (rust_packed(1, 2, 3, 4, 5, 6, 7, packed, 8) != 279) return 3;
    return 0;
}
