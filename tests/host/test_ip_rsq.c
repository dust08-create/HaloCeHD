#include <stdio.h>
#include <string.h>
#include <math.h>

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef int s32;

#include "fut.inc"

static int test_ip_rsq(float x, float expected) {
    float result = ip_rsq(x);
    /* Allow a small tolerance for floating point differences */
    float diff = fabsf(result - expected);
    if (diff > 1e-5f) {
        printf("FAIL: ip_rsq(%f) = %f, expected %f\n", x, result, expected);
        return 1;
    }
    return 0;
}

int main(void) {
    int failures = 0;

    /* Test 1: x = 1.0
       rsqrtss(1.0) = 1.0
       r = 1.0
       return 1.0 * (1.5 - 0.5 * 1.0 * 1.0 * 1.0) = 1.0 * (1.5 - 0.5) = 1.0
    */
    failures += test_ip_rsq(1.0f, 1.0f);

    /* Test 2: x = 4.0
       rsqrtss(4.0) = 0.5
       r = 0.5
       return 0.5 * (1.5 - 0.5 * 4.0 * 0.5 * 0.5) = 0.5 * (1.5 - 0.5) = 0.5 * 1.0 = 0.5
    */
    failures += test_ip_rsq(4.0f, 0.5f);

    /* Test 3: x = 0.25
       rsqrtss(0.25) = 2.0
       r = 2.0
       return 2.0 * (1.5 - 0.5 * 0.25 * 2.0 * 2.0) = 2.0 * (1.5 - 0.5) = 2.0 * 1.0 = 2.0
    */
    failures += test_ip_rsq(0.25f, 2.0f);

    /* Test 4: x = 16.0
       rsqrtss(16.0) = 0.25
       r = 0.25
       return 0.25 * (1.5 - 0.5 * 16.0 * 0.25 * 0.25) = 0.25 * (1.5 - 0.5) = 0.25 * 1.0 = 0.25
    */
    failures += test_ip_rsq(16.0f, 0.25f);

    /* Test 5: x = 0.01
       rsqrtss(0.01) = 10.0
       r = 10.0
       return 10.0 * (1.5 - 0.5 * 0.01 * 10.0 * 10.0) = 10.0 * (1.5 - 0.5) = 10.0 * 1.0 = 10.0
    */
    failures += test_ip_rsq(0.01f, 10.0f);

    /* Test 6: x = 100.0
       rsqrtss(100.0) = 0.1
       r = 0.1
       return 0.1 * (1.5 - 0.5 * 100.0 * 0.1 * 0.1) = 0.1 * (1.5 - 0.5) = 0.1 * 1.0 = 0.1
    */
    failures += test_ip_rsq(100.0f, 0.1f);

    /* Test 7: x = 2.0
       rsqrtss(2.0) = 1/sqrt(2) ≈ 0.70710678
       r ≈ 0.70710678
       x * r * r = 2.0 * (1/2) = 1.0
       return r * (1.5 - 0.5 * 1.0) = r * 1.0 = r ≈ 0.70710678
       Exact value: 1/sqrt(2)
    */
    float expected7 = 1.0f / sqrtf(2.0f);
    failures += test_ip_rsq(2.0f, expected7);

    /* Test 8: x = 0.5
       rsqrtss(0.5) = 1/sqrt(0.5) = sqrt(2) ≈ 1.41421356
       r ≈ 1.41421356
       x * r * r = 0.5 * 2.0 = 1.0
       return r * (1.5 - 0.5 * 1.0) = r * 1.0 = r ≈ 1.41421356
       Exact value: sqrt(2)
    */
    float expected8 = sqrtf(2.0f);
    failures += test_ip_rsq(0.5f, expected8);

    if (failures > 0) {
        printf("Total failures: %d\n", failures);
        return 1;
    }

    printf("All tests passed\n");
    return 0;
}
