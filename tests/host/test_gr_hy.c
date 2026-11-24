#include <stdio.h>
#include <string.h>
#include <math.h>

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef int s32;

#define GR_STEP 100u
#define GR_HYV 6000.0f

static u32 gov_res_steps = 10;
static u32 gov_res_maxH = 1080;
static float gr_hyf = 5000.0f;

static float gr_p(u32 lv)
{
    float h = (float)(gov_res_maxH - (lv > gov_res_steps ? gov_res_steps : lv) * GR_STEP) / (float)gov_res_maxH;
    return h * h;
}

#include "fut.inc"

static int check(float expected, float actual, const char *name) {
    if (fabsf(expected - actual) > 1e-5f) {
        printf("FAIL: %s expected %f got %f\n", name, expected, actual);
        return 1;
    }
    return 0;
}

int main(void) {
    int fail = 0;

    /* Test lv = 0 */
    fail |= check(0.0f, gr_hy(0), "gr_hy(0)");

    /* Test lv = 1 */
    /* h = (1080 - 1*100) / 1080 = 980/1080 = 0.907407... */
    /* h^2 = 0.823386... */
    /* result = 5000 + 6000 * 0.823386... = 5000 + 4940.31... = 9940.31... */
    float h1 = (float)(1080 - 1 * GR_STEP) / (float)1080;
    float exp1 = 5000.0f + 6000.0f * h1 * h1;
    fail |= check(exp1, gr_hy(1), "gr_hy(1)");

    /* Test lv = 10 (max steps) */
    /* h = (1080 - 10*100) / 1080 = 80/1080 = 0.074074... */
    /* h^2 = 0.005486... */
    /* result = 5000 + 6000 * 0.005486... = 5000 + 32.91... = 5032.91... */
    float h10 = (float)(1080 - 10 * GR_STEP) / (float)1080;
    float exp10 = 5000.0f + 6000.0f * h10 * h10;
    fail |= check(exp10, gr_hy(10), "gr_hy(10)");

    /* Test lv = 11 (off by one, clamped to steps) */
    /* lv > gov_res_steps (11 > 10), so uses 10 */
    /* Same as lv = 10 */
    fail |= check(exp10, gr_hy(11), "gr_hy(11)");

    /* Test lv = 100 (large, clamped to steps) */
    fail |= check(exp10, gr_hy(100), "gr_hy(100)");

    /* Test lv = 5 */
    /* h = (1080 - 5*100) / 1080 = 580/1080 = 0.537037... */
    /* h^2 = 0.288408... */
    /* result = 5000 + 6000 * 0.288408... = 5000 + 1730.45... = 6730.45... */
    float h5 = (float)(1080 - 5 * GR_STEP) / (float)1080;
    float exp5 = 5000.0f + 6000.0f * h5 * h5;
    fail |= check(exp5, gr_hy(5), "gr_hy(5)");

    if (fail) {
        return 1;
    }
    return 0;
}
