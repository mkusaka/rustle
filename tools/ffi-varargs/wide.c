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

// A single vector union consumes one vector register. The ninth union
// spills to the stack, adjacent to a memory-class pair of vectors.
typedef union { Vec bits; double first; } Overlay;
typedef struct { Vec x, y; } Pair;
extern Overlay rust_aggregate(Overlay, Overlay, Overlay, Overlay, Overlay,
                              Overlay, Overlay, Overlay, Overlay, Pair);
Overlay c_aggregate(Overlay a, Overlay b, Overlay c, Overlay d, Overlay e,
                    Overlay f, Overlay g, Overlay h, Overlay i, Pair pair) {
    return (Overlay){a.bits + b.bits + c.bits + d.bits + e.bits + f.bits +
                     g.bits + h.bits + i.bits * 2 + pair.x * 3 + pair.y * 4};
}
uint64_t c_check_aggregate(void) {
    Overlay lanes[9] = {0};
    for (int i = 0; i < 9; ++i) lanes[i].bits[WIDTH / 8 - 1] = i + 1;
    Pair pair = {lanes[0].bits, lanes[8].bits};
    Overlay r = rust_aggregate(lanes[0], lanes[1], lanes[2], lanes[3], lanes[4],
                               lanes[5], lanes[6], lanes[7], lanes[8], pair);
    return r.bits[WIDTH / 8 - 1];
}
