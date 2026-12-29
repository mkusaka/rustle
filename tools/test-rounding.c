// Exercise the generated GNU x86-64 baseline libcalls from a C caller.
// Nearbyint follows the environment. Roundeven always rounds ties to even.
#include <fenv.h>
#include <math.h>

extern float ties32(float);
extern double ties64(double);
extern float ambient32(float);
extern double ambient64(double);

int main(void) {
    const int modes[] = {FE_TONEAREST, FE_UPWARD, FE_DOWNWARD, FE_TOWARDZERO};
    const int saved = fegetround();
    if (saved < 0) return 1;
    int failed = 0;
    for (unsigned i = 0; i < sizeof(modes) / sizeof(modes[0]); ++i) {
        if (fesetround(modes[i])) {
            failed = 1;
            break;
        }
        failed |= ties32(2.5f) != 2.0f || ties64(-2.5) != -2.0;
        failed |= ties32(-3.5f) != -4.0f || ties64(3.5) != 4.0;
        failed |= !signbit(ties32(-0.5f)) || !signbit(ties64(-0.5));
        failed |= ambient32(2.5f) != (modes[i] == FE_UPWARD ? 3.0f : 2.0f);
        failed |= ambient64(-2.5) != (modes[i] == FE_DOWNWARD ? -3.0 : -2.0);
        failed |= fegetround() != modes[i];
    }
    return fesetround(saved) || failed;
}
