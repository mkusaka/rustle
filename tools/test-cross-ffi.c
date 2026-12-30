#include <stdarg.h>
#include <stdint.h>

typedef struct { uint64_t a, b, c; } Record;

extern Record rust_list(Record, double, va_list);
extern Record rust_receive(Record, double, ...);

Record c_send(void) {
    Record seed = {9, 8, 7};
    return rust_receive(seed, 1.0, 1, 9.0, 2, 8.0, 3, 7.0, 4, 6.0, 5, 5.0,
                        6, 4.0, 7, 3.0, 8, 2.0, 9, 1.0, 0, 0.0, -5,
                        UINT64_C(0xdeadbeef01234567));
}

Record c_list(Record seed, double first, va_list args) {
    seed.a += (uint64_t)first;
    for (int i = 0; i < 10; ++i) {
        seed.a = seed.a * 10 + va_arg(args, int);
        seed.b = seed.b * 10 + (uint64_t)va_arg(args, double);
    }
    seed.c += va_arg(args, int);
    seed.c ^= va_arg(args, uint64_t);
    return seed;
}

Record c_receive(Record seed, double first, ...) {
    va_list args, copy;
    va_start(args, first);
    va_copy(copy, args);
    Record other = rust_list(seed, first, copy);
    va_end(copy);
    Record result = c_list(seed, first, args);
    va_end(args);
    if (other.a != result.a || other.b != result.b || other.c != result.c)
        return (Record){0, 0, 0};
    return result;
}

#ifdef __s390x__
extern uint64_t rust_spilled(int, int, int, int, int, int,
                             double, double, double, double, double, ...);

uint64_t c_spilled(void) {
    uint64_t value = UINT64_C(0xf00d12345678abcd);
    return rust_spilled(1, 2, 3, 4, 5, 6, 7., 8., 9., 10., 11.,
                        -12, 13., &value);
}
#endif
