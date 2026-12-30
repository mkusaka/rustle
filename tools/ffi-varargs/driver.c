#include <stdarg.h>
#include <stdint.h>

typedef struct { int64_t a, b, c; } Triple;

extern Triple rust_large(Triple, int, int, int, int, int, int, ...);
extern int64_t rust_consume(va_list);
extern void rust_throw(int, ...);

// Win64 reserves RCX for the hidden result pointer. The named argument
// takes XMM1, with the first two unnamed doubles in R8/R9 and one on stack.
__attribute__((ms_abi)) Triple win_large(double named, ...) {
    __builtin_ms_va_list args;
    __builtin_ms_va_start(args, named);
    Triple out;
    out.a = named + __builtin_va_arg(args, double);
    out.b = __builtin_va_arg(args, double);
    out.c = __builtin_va_arg(args, double);
    __builtin_ms_va_end(args);
    return out;
}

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

// Nine doubles leave an eight-byte stack argument before the i128. Its
// padding does not consume an integer register or advance the va_list.
#define FLOATS double f0, double f1, double f2, double f3, double f4, \
               double f5, double f6, double f7, double f8
extern __uint128_t rust_mixed(FIVE, FLOATS, __uint128_t, ...);
__uint128_t c_mixed(FIVE, FLOATS, __uint128_t x, ...) {
    va_list ap;
    va_start(ap, x);
    uint64_t first = va_arg(ap, uint64_t);
    uint64_t second = va_arg(ap, uint64_t);
    va_end(ap);
    return x + a + 2*b + 3*c + 4*d + 5*e
             + (uint64_t)(f0+f1+f2+f3+f4+f5+f6+f7+f8) + first + 2*second;
}
__uint128_t check_mixed(__uint128_t x) {
    return rust_mixed(1, 2, 3, 4, 5, 1., 2., 3., 4., 5., 6., 7., 8., 9., x,
                      UINT64_C(7), UINT64_C(8));
}

typedef struct __attribute__((aligned(32))) { uint64_t lo, hi; } Aligned;
typedef struct __attribute__((aligned(64))) { uint64_t lo, hi; } CacheLine;
extern uint64_t rust_aligned(SEVEN, Aligned, uint64_t);

uint64_t c_aligned(SEVEN, Aligned x, uint64_t z) {
    return a + 2*b + 3*c + 4*d + 5*e + 6*f + 7*g + x.lo + 11*x.hi + z;
}

uint64_t check_aligned(void) {
    Aligned pair = {10, 11};
    return rust_aligned(1, 2, 3, 4, 5, 6, 7, pair, 8);
}

uint64_t c_cacheline(CacheLine x, Callback callback) {
    return callback(x.lo + 11*x.hi);
}

// Measure the incoming frame itself. Taking &x in C may instead observe
// an aligned local copy made by the compiler.
__asm__(".pushsection .text\n"
        ".globl c_stack_mask\n"
        ".type c_stack_mask,@function\n"
        "c_stack_mask:\n"
        "lea 8(%rsp), %rax\n"
        "and $63, %eax\n"
        "ret\n"
        ".popsection\n");

// One fixed XMM argument, one over-aligned stack argument, a hidden
// return pointer and two different unnamed register classes.
typedef int64_t Vec2 __attribute__((vector_size(16)));
extern Triple rust_vector(Vec2, CacheLine, ...);

Triple c_vector(Vec2 v, CacheLine line, ...) {
    va_list ap;
    va_start(ap, line);
    int64_t n = va_arg(ap, int64_t);
    double f = va_arg(ap, double);
    CacheLine extra = va_arg(ap, CacheLine);
    va_end(ap);
    return (Triple){v[0] + v[1], line.lo + 2*line.hi, n + (int64_t)f + extra.hi};
}

Triple call_vector(void) {
    Vec2 v = {2, 4};
    CacheLine line = {5, 6};
    return rust_vector(v, line, INT64_C(7), 8.0);
}

// Rust forwards its va_list to C. All 128 bits must survive, including
// the last register and the first two vectors in the overflow area.
extern int64_t rust_forward_vectors(int, ...);
int64_t collect_vectors(va_list ap) {
    int64_t sum = 0;
    for (int i = 1; i <= 10; ++i) {
        Vec2 v = va_arg(ap, Vec2);
        sum += i * (v[0] + 2 * v[1]);
    }
    return sum;
}

int64_t call_forward_vectors(void) {
    return rust_forward_vectors(0,
        (Vec2){1, 2}, (Vec2){2, 4}, (Vec2){3, 6}, (Vec2){4, 8}, (Vec2){5, 10},
        (Vec2){6, 12}, (Vec2){7, 14}, (Vec2){8, 16}, (Vec2){9, 18}, (Vec2){10, 20});
}

typedef struct { long double x; } Wrapped;
typedef struct { _Float16 x; } Half;
typedef struct { __float128 x; } Quad;
extern long double rust_extended(long double);
extern Wrapped rust_wrapped(Wrapped);
extern Half rust_half(Half);
extern Quad rust_quad(Quad);

long double ext_add(uint64_t n, ...) {
    va_list ap;
    va_start(ap, n);
    long double x = 1.25L;
    for (uint64_t i = 0; i < n; ++i) {
        x += va_arg(ap, long double);
    }
    va_end(ap);
    return x;
}

long double ext_roundtrip(long double x) {
    return rust_wrapped((Wrapped){rust_extended(x + 0.25L)}).x + 1.5L;
}

__float128 ext_total(_Float16 x, __float128 y) {
    return rust_half((Half){x}).x + rust_quad((Quad){y}).x;
}

#ifdef __BFLT16_MANT_DIG__
typedef __bf16 BrainWord;
#else
// Older GCC has the same 16-bit SSE calling convention via _Float16.
// These values are only copied, never converted or evaluated.
typedef _Float16 BrainWord;
#endif
typedef struct { BrainWord bits; } Brain;
extern Brain rust_flip(BrainWord);

uint16_t c_flip(uint16_t bits) {
    BrainWord input;
    __builtin_memcpy(&input, &bits, sizeof(bits));
    Brain value = rust_flip(input);
    __builtin_memcpy(&bits, &value.bits, sizeof(bits));
    return bits;
}

typedef struct { uint8_t a[3]; } Odd3;
typedef struct { uint8_t a[11]; } Odd11;
typedef struct { uint8_t a[19]; } Odd19;
extern Odd3 rust_three(Odd3, Odd11, Odd19);

Odd11 c_odd(Odd3 a, Odd11 b, Odd19 c) {
    Odd3 low = rust_three(a, b, c);
    return (Odd11){{low.a[0], low.a[1], low.a[2], [9] = b.a[9], [10] = c.a[17]}};
}

extern int32_t rust_va128(uint64_t, __float128, ...);
#define WIDE(n) ((((unsigned __int128)(n)) << 96) + (n))
#define Q(n) ((__float128)(n))
int32_t call_va128(void) {
    return rust_va128(7, Q(3), WIDE(1), -(__int128)WIDE(2), WIDE(3),
                      UINT64_C(4), UINT64_C(5), WIDE(6), UINT64_C(7),
                      Q(1), Q(2), Q(3), Q(4), Q(5), Q(6), Q(7), Q(8), Q(9),
                      UINT64_C(10));
}

int32_t check_va128(uint64_t tag, ...) {
    va_list args;
    va_start(args, tag);
    int valid = tag == 7;
    valid &= va_arg(args, unsigned __int128) == WIDE(1);
    valid &= va_arg(args, __int128) == -(__int128)WIDE(2);
    valid &= va_arg(args, unsigned __int128) == WIDE(3);
    valid &= va_arg(args, uint64_t) == 4;
    valid &= va_arg(args, uint64_t) == 5;
    for (int i = 1; i <= 9; ++i)
        valid &= va_arg(args, __float128) == Q(i);
    valid &= va_arg(args, uint64_t) == 10;
    va_end(args);
    return valid;
}

// A short vector and a double occupy XMM0 and XMM1. The seventh fixed
// integer uses the stack before the first optional integer appears.
typedef float ShortVec __attribute__((vector_size(8)));
extern int32_t rust_short(ShortVec, double, SEVEN, ...);
extern int32_t rust_spilled(SEVEN, double, double, double, double, double,
                           double, double, double, double, ...);

int32_t check_named(void) {
    return rust_short((ShortVec){1.f, 2.f}, 3., 1, 2, 3, 4, 5, 6, 7,
                      4., UINT64_C(8), 5., 6., 7., 8., 9., 10.)
        && rust_spilled(1, 2, 3, 4, 5, 6, 7, 1., 2., 3., 4., 5., 6., 7., 8., 9.,
                        10., WIDE(11), UINT64_C(12));
}

// rustc passes a bare Simd<u64, 1> in a GPR, unlike GCC's vector_size(8).
// Its repr(C) wrapper is SSE-class on both sides. Check both in one call.
typedef uint64_t One __attribute__((vector_size(8)));
typedef struct { One v; } Single;
extern uint64_t rust_one(uint64_t, Single, uint64_t);
extern uint64_t rust_one_args(uint64_t, ...);

uint64_t c_one(uint64_t a, Single b, uint64_t n) {
    return rust_one(a + n, b, n + 1) ^ UINT64_C(0x8000000000000000);
}

uint64_t check_one_args(void) {
    return rust_one_args(UINT64_C(0xfff8000000000021), UINT64_C(45), 7.);
}

extern Single rust_single(Single, Single);
Single c_single(Single a, Single b) {
    return rust_single(b, a);
}
