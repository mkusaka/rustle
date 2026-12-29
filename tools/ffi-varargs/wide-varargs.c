#include <stdarg.h>
#include <stdint.h>

typedef uint64_t Vec __attribute__((vector_size(WIDTH)));
typedef struct __attribute__((aligned(64))) { uint64_t a, b; } Line;
extern Vec rust_variadic(Vec, Line, ...);

Vec c_variadic(Vec x, uint64_t n, ...) {
    va_list ap;
    va_start(ap, n);
    Vec result = x + va_arg(ap, Vec);
    result[0] += n;
    result[1] += (uint64_t)va_arg(ap, double);
    result[WIDTH / 8 - 1] += va_arg(ap, uint64_t);
    va_end(ap);
    return result;
}

#define PAIR(i) UINT64_C(i), (double)(i)
Vec c_fixed(void) {
    Vec x = {1, 2, 3, 4};
    Line line = {6, 9};
    return rust_variadic(x, line, PAIR(1), PAIR(2), PAIR(3), PAIR(4), PAIR(5),
                         PAIR(6), PAIR(7), PAIR(8), PAIR(9), PAIR(10));
}

typedef struct { double x; uint64_t y; } Mixed;

// The unnamed vector lives on the stack. The following aggregate
// still gets XMM7 and RDI. Only the final double has to spill.
int c_after_vector(double a, double b, double c, double d,
                   double e, double f, double g, ...) {
    va_list ap;
    va_start(ap, g);
    Vec v = va_arg(ap, Vec);
    Mixed m = va_arg(ap, Mixed);
    double last = va_arg(ap, double);
    va_end(ap);
    return a == 1. && b == 2. && c == 3. && d == 4. && e == 5. && f == 6. && g == 7.
        && v[0] == 31 && v[WIDTH / 8 - 1] == 31 && m.x == 8. && m.y == 9 && last == 10.;
}
