// Real SysV YMM/ZMM register ownership at a C boundary.
#include <stdint.h>

typedef uint64_t Vec __attribute__((vector_size(WIDTH)));
typedef struct __attribute__((aligned(64))) { uint64_t a, b; } Line;
extern Vec rust_swap(double, Vec, Line, Vec, uint64_t);
typedef struct { Vec lane; } Wrapped;
extern Wrapped rust_identity(Wrapped);

Wrapped c_wrapped(Wrapped input) { return rust_identity(input); }

Vec c_roundtrip(double x, Vec a, Line line, Vec b, uint64_t n) {
    a[0] += line.a + (uint64_t)x;
    b[WIDTH / 8 - 1] += n + line.b;
    Vec r = rust_swap(x, a, line, b, n);
    // Force the ABI to preserve r through another vector call.
    return r + rust_identity((Wrapped){a}).lane;
}

extern Vec rust_spill(Vec, Vec, Vec, Vec, Vec, Vec, Vec, Vec, Vec, uint64_t);
Vec c_spill(Vec a, Vec b, Vec c, Vec d, Vec e, Vec f, Vec g, Vec h, Vec i, uint64_t n) {
    return rust_spill(i, h, g, f, e, d, c, b, a, n);
}
