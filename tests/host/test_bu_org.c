#include <stdio.h>
#include <string.h>
#include <math.h>

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef int s32;

static u32 bu_w, bu_h, bu_x, bu_y;

#include "fut.inc"

static int check(u32 rw, u32 rh, u32 x, u32 y, u32 exp_ret, u32 exp_x, u32 exp_y) {
    u32 rx, ry;
    u32 ret = bu_org(rw, rh, &rx, &ry);
    if (ret != exp_ret) {
        printf("FAIL: bu_org(%u, %u, x=%u, y=%u) returned %u, expected %u\n", rw, rh, x, y, ret, exp_ret);
        return 1;
    }
    if (ret != 0) {
        if (rx != exp_x) {
            printf("FAIL: bu_org(%u, %u, x=%u, y=%u) x=%u, expected %u\n", rw, rh, x, y, rx, exp_x);
            return 1;
        }
        if (ry != exp_y) {
            printf("FAIL: bu_org(%u, %u, x=%u, y=%u) y=%u, expected %u\n", rw, rh, x, y, ry, exp_y);
            return 1;
        }
    }
    return 0;
}

int main(void) {
    int fail = 0;

    /* Case 1: bu_w > rw (boundary: bu_w = rw + 1) */
    bu_w = 10; bu_h = 10; bu_x = 0; bu_y = 0;
    fail |= check(9, 10, 0, 0, 0, 0, 0);

    /* Case 2: bu_h > rh (boundary: bu_h = rh + 1) */
    bu_w = 10; bu_h = 10; bu_x = 0; bu_y = 0;
    fail |= check(10, 9, 0, 0, 0, 0, 0);

    /* Case 3: bu_w == rw, bu_h == rh (exact fit) */
    bu_w = 10; bu_h = 10; bu_x = 0; bu_y = 0;
    fail |= check(10, 10, 0, 0, 1, 0, 0);

    /* Case 4: bu_w < rw, bu_h < rh (fits with room) */
    bu_w = 5; bu_h = 5; bu_x = 0; bu_y = 0;
    fail |= check(10, 10, 0, 0, 1, 0, 0);

    /* Case 5: bu_x = 0xFFFFFFFF (centered), bu_w < rw */
    bu_w = 4; bu_h = 4; bu_x = 0xFFFFFFFFu; bu_y = 0;
    fail |= check(10, 10, 0xFFFFFFFFu, 0, 1, (10 - 4) / 2, 0);

    /* Case 6: bu_y = 0xFFFFFFFF (centered), bu_h < rh */
    bu_w = 4; bu_h = 4; bu_x = 0; bu_y = 0xFFFFFFFFu;
    fail |= check(10, 10, 0, 0xFFFFFFFFu, 1, 0, (10 - 4) / 2);

    /* Case 7: both centered */
    bu_w = 4; bu_h = 4; bu_x = 0xFFFFFFFFu; bu_y = 0xFFFFFFFFu;
    fail |= check(10, 10, 0xFFFFFFFFu, 0xFFFFFFFFu, 1, (10 - 4) / 2, (10 - 4) / 2);

    /* Case 8: centered with odd remainder */
    bu_w = 3; bu_h = 3; bu_x = 0xFFFFFFFFu; bu_y = 0xFFFFFFFFu;
    fail |= check(10, 10, 0xFFFFFFFFu, 0xFFFFFFFFu, 1, (10 - 3) / 2, (10 - 3) / 2);

    /* Case 9: bu_x + bu_w > rw (off by one on x) */
    bu_w = 5; bu_h = 5; bu_x = 6; bu_y = 0;
    fail |= check(10, 10, 6, 0, 0, 0, 0);

    /* Case 10: bu_y + bu_h > rh (off by one on y) */
    bu_w = 5; bu_h = 5; bu_x = 0; bu_y = 6;
    fail |= check(10, 10, 0, 6, 0, 0, 0);

    /* Case 11: bu_x + bu_w == rw (boundary: just fits) */
    bu_w = 5; bu_h = 5; bu_x = 5; bu_y = 0;
    fail |= check(10, 10, 5, 0, 1, 5, 0);

    /* Case 12: bu_y + bu_h == rh (boundary: just fits) */
    bu_w = 5; bu_h = 5; bu_x = 0; bu_y = 5;
    fail |= check(10, 10, 0, 5, 1, 0, 5);

    /* Case 13: centered, exactly fits (bu_w == rw) */
    bu_w = 10; bu_h = 10; bu_x = 0xFFFFFFFFu; bu_y = 0xFFFFFFFFu;
    fail |= check(10, 10, 0xFFFFFFFFu, 0xFFFFFFFFu, 1, 0, 0);

    /* Case 14: centered, does not fit (bu_w > rw) */
    bu_w = 11; bu_h = 10; bu_x = 0xFFFFFFFFu; bu_y = 0xFFFFFFFFu;
    fail |= check(10, 10, 0xFFFFFFFFu, 0xFFFFFFFFu, 0, 0, 0);

    /* Case 15: zero dimensions */
    bu_w = 0; bu_h = 0; bu_x = 0; bu_y = 0;
    fail |= check(10, 10, 0, 0, 1, 0, 0);

    /* Case 16: zero source dimensions, non-zero bu */
    bu_w = 1; bu_h = 1; bu_x = 0; bu_y = 0;
    fail |= check(0, 0, 0, 0, 0, 0, 0);

    /* Case 17: large values */
    bu_w = 1000; bu_h = 1000; bu_x = 500; bu_y = 500;
    fail |= check(2000, 2000, 500, 500, 1, 500, 500);

    /* Case 18: large values, does not fit */
    bu_w = 1000; bu_h = 1000; bu_x = 1500; bu_y = 500;
    fail |= check(2000, 2000, 1500, 500, 0, 0, 0);

    /* Case 19: centered with rw=1, bu_w=1 */
    bu_w = 1; bu_h = 1; bu_x = 0xFFFFFFFFu; bu_y = 0xFFFFFFFFu;
    fail |= check(1, 1, 0xFFFFFFFFu, 0xFFFFFFFFu, 1, 0, 0);

    /* Case 20: centered with rw=2, bu_w=1 */
    bu_w = 1; bu_h = 1; bu_x = 0xFFFFFFFFu; bu_y = 0xFFFFFFFFu;
    fail |= check(2, 2, 0xFFFFFFFFu, 0xFFFFFFFFu, 1, (2 - 1) / 2, (2 - 1) / 2);

    /* Case 21: bu_x=0, bu_y=0, small source */
    bu_w = 1; bu_h = 1; bu_x = 0; bu_y = 0;
    fail |= check(1, 1, 0, 0, 1, 0, 0);

    /* Case 22: bu_x=0, bu_y=0, source too small */
    bu_w = 1; bu_h = 1; bu_x = 0; bu_y = 0;
    fail |= check(0, 1, 0, 0, 0, 0, 0);

    /* Case 23: off by one on both */
    bu_w = 5; bu_h = 5; bu_x = 6; bu_y = 6;
    fail |= check(10, 10, 6, 6, 0, 0, 0);

    /* Case 24: centered, x fits but y doesn't */
    bu_w = 4; bu_h = 8; bu_x = 0xFFFFFFFFu; bu_y = 0xFFFFFFFFu;
    fail |= check(10, 10, 0xFFFFFFFFu, 0xFFFFFFFFu, 1, (10 - 4) / 2, (10 - 8) / 2);

    /* Case 25: x=0, y=0, max u32 source */
    bu_w = 1; bu_h = 1; bu_x = 0; bu_y = 0;
    fail |= check(0xFFFFFFFFu, 0xFFFFFFFFu, 0, 0, 1, 0, 0);

    if (fail) {
        printf("FAILED\n");
        return 1;
    }
    printf("PASSED\n");
    return 0;
}
