#include <assert.h>
#include <stdint.h>

typedef unsigned __int128 U;
typedef __int128 I;
#define DECL(width, bits) \
    extern I signed##width(bits); \
    extern U unsigned##width(bits)
DECL(16, uint16_t);
DECL(32, uint32_t);
DECL(64, uint64_t);
DECL(128, U);

#define CHECK(width, bits, s, u) do { \
    assert(signed##width(bits) == (s)); \
    assert(unsigned##width(bits) == (u)); \
} while (0)

#define CHECK_COMMON(width, frac, exp) do { \
    const U sign = (U)1 << ((width) - 1); \
    const U inf = (((U)1 << (exp)) - 1) << (frac); \
    const U two_half = ((U)1 << ((width) - 2)) | ((U)1 << ((frac) - 2)); \
    CHECK(width, inf, hi, all); \
    CHECK(width, sign | inf, lo, 0); \
    CHECK(width, inf | 1, 0, 0); \
    CHECK(width, sign | inf | 1, 0, 0); \
    CHECK(width, two_half, 2, 2); \
    CHECK(width, sign | two_half, -2, 0); \
    CHECK(width, sign, 0, 0); \
} while (0)

int main(void) {
    const U all = ~(U)0;
    const I hi = (I)(all >> 1);
    const I lo = -hi - 1;
    CHECK_COMMON(16, 10, 5);
    CHECK_COMMON(32, 23, 8);
    CHECK_COMMON(64, 52, 11);
    CHECK_COMMON(128, 112, 15);
    CHECK(32, UINT32_C(0x7f000000), hi, (U)1 << 127);
    CHECK(64, UINT64_C(0x47e0000000000000), hi, (U)1 << 127);
    CHECK(64, UINT64_C(0xc7e0000000000000), lo, 0);
    CHECK(64, UINT64_C(0x47f0000000000000), hi, all);
    CHECK(64, UINT64_C(0x47efffffffffffff), hi, all - (((U)1 << 75) - 1));
    return 0;
}
