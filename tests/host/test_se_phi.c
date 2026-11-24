#include <stdio.h>
#include <string.h>
#include <math.h>

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef int s32;

#define SE_NI static inline

/* Stub for fabsf_ */
static inline float fabsf_(float x) {
    return x < 0.0f ? -x : x;
}

/* Stub for se_expn */
static inline float se_expn(float y) {
    float u = y * (1.0f / 1024.0f), r = 1.0f - u * (1.0f - u * (0.5f - u * (1.0f / 6.0f)));
    u32 k;
    for (k = 0; k < 10u; k++) r *= r;
    return r;
}

#include "fut.inc"

static int failures = 0;

#define CHECK_NEAR(a, b, eps, msg) \
    do { \
        float _a = (a), _b = (b); \
        if (fabsf(_a - _b) > (eps)) { \
            printf("FAIL: %s (got %f, expected %f)\n", msg, _a, _b); \
            failures++; \
        } \
    } while(0)

int main(void) {
    /* Test 1: x = 0.0 */
    CHECK_NEAR(se_phi(0.0f), 0.5f, 1e-6f, "se_phi(0.0)");

    /* Test 2: x = 1.0 */
    CHECK_NEAR(se_phi(1.0f), 0.841345f, 1e-4f, "se_phi(1.0)");

    /* Test 3: x = -1.0 */
    CHECK_NEAR(se_phi(-1.0f), 0.158655f, 1e-4f, "se_phi(-1.0)");

    /* Test 4: x = 6.0 (boundary) */
    CHECK_NEAR(se_phi(6.0f), 1.0f, 1e-6f, "se_phi(6.0)");

    /* Test 5: x = -6.0 */
    CHECK_NEAR(se_phi(-6.0f), 0.0f, 1e-6f, "se_phi(-6.0)");

    /* Test 6: x = 6.000001 (just above 6.0) */
    CHECK_NEAR(se_phi(6.000001f), 1.0f, 1e-6f, "se_phi(6.000001)");

    /* Test 7: x = 8.0 (z > 6.0) */
    CHECK_NEAR(se_phi(8.0f), 1.0f, 1e-6f, "se_phi(8.0)");

    /* Test 8: x = -8.0 */
    CHECK_NEAR(se_phi(-8.0f), 0.0f, 1e-6f, "se_phi(-8.0)");

    /* Test 9: x = 10.0 (z > 6.0) */
    CHECK_NEAR(se_phi(10.0f), 1.0f, 1e-6f, "se_phi(10.0)");

    /* Test 10: x = -10.0 */
    CHECK_NEAR(se_phi(-10.0f), 0.0f, 1e-6f, "se_phi(-10.0)");

    /* Test 11: x = 0.5 (z = 0.353553) */
    CHECK_NEAR(se_phi(0.5f), 0.691467f, 1e-4f, "se_phi(0.5)");

    /* Test 12: x = -0.5 */
    CHECK_NEAR(se_phi(-0.5f), 0.308533f, 1e-4f, "se_phi(-0.5)");

    /* Test 13: x = 2.0 (z = 1.4142135) */
    CHECK_NEAR(se_phi(2.0f), 0.977250f, 1e-4f, "se_phi(2.0)");

    /* Test 14: x = -2.0 */
    CHECK_NEAR(se_phi(-2.0f), 0.022750f, 1e-4f, "se_phi(-2.0)");

    /* Test 15: x = 3.0 (z = 2.1213203) */
    CHECK_NEAR(se_phi(3.0f), 0.998650f, 1e-5f, "se_phi(3.0)");

    /* Test 16: x = -3.0 */
    CHECK_NEAR(se_phi(-3.0f), 0.001350f, 1e-5f, "se_phi(-3.0)");

    /* Test 17: x = 0.1 (z = 0.070710678) */
    CHECK_NEAR(se_phi(0.1f), 0.539827f, 1e-4f, "se_phi(0.1)");

    /* Test 18: x = -0.1 */
    CHECK_NEAR(se_phi(-0.1f), 0.460173f, 1e-4f, "se_phi(-0.1)");

    /* Test 19: x = 5.0 (z = 3.5355339) */
    CHECK_NEAR(se_phi(5.0f), 1.0f, 1e-6f, "se_phi(5.0)");

    /* Test 20: x = -5.0 */
    CHECK_NEAR(se_phi(-5.0f), 0.0f, 1e-6f, "se_phi(-5.0)");

    if (failures > 0) {
        return 1;
    }
    return 0;
}
