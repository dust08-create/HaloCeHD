#include <stdio.h>
#include <string.h>
#include <math.h>

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef int s32;

#include "fut.inc"

static int failures = 0;

#define CHECK(expr, expected) \
    do { \
        int _got = (expr); \
        int _exp = (expected); \
        if (_got != _exp) { \
            printf("FAIL: %s -> got %d, expected %d\n", #expr, _got, _exp); \
            failures++; \
        } \
    } while (0)

int main(void) {
    /* Test 0: zero */
    CHECK(floori(0.0f), 0);

    /* Test 1: positive integer */
    CHECK(floori(1.0f), 1);

    /* Test 2: positive fraction */
    CHECK(floori(1.5f), 1);

    /* Test 3: negative integer */
    CHECK(floori(-1.0f), -1);

    /* Test 4: negative fraction */
    CHECK(floori(-1.5f), -2);

    /* Test 5: small positive fraction */
    CHECK(floori(0.5f), 0);

    /* Test 6: small negative fraction */
    CHECK(floori(-0.5f), -1);

    /* Test 7: large positive value */
    CHECK(floori(1000000.0f), 1000000);

    /* Test 8: large positive fraction */
    CHECK(floori(1000000.5f), 1000000);

    /* Test 9: large negative value */
    CHECK(floori(-1000000.0f), -1000000);

    /* Test 10: large negative fraction */
    CHECK(floori(-1000000.5f), -1000001);

    /* Test 11: exact integer near max */
    CHECK(floori(1073741824.0f), 1073741824);

    /* Test 12: fraction near max */
    CHECK(floori(1073741824.5f), 1073741824);

    /* Test 13: off by one positive */
    CHECK(floori(2.9f), 2);

    /* Test 14: off by one negative */
    CHECK(floori(-2.9f), -3);

    /* Test 15: exact integer positive */
    CHECK(floori(42.0f), 42);

    /* Test 16: exact integer negative */
    CHECK(floori(-42.0f), -42);

    /* Test 17: very small positive */
    CHECK(floori(0.0001f), 0);

    /* Test 18: very small negative */
    CHECK(floori(-0.0001f), -1);

    /* Test 19: mid-range positive */
    CHECK(floori(12345.678f), 12345);

    /* Test 20: mid-range negative */
    CHECK(floori(-12345.678f), -12346);

    if (failures > 0) {
        printf("Total failures: %d\n", failures);
        return 1;
    }
    printf("All tests passed\n");
    return 0;
}
