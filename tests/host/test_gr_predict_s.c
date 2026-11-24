#include <stdio.h>
#include <string.h>
#include <math.h>

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef int s32;

#define GBIT(x) (1u << (x))
#define GL_RES 0
#define GR_STEP 100u

static u32 gov_policy = 1u;
static u32 gov_allow = 1u;
static u32 gov_res_steps = 10u;
static u32 gov_res_maxH = 1080u;
static float gr_F = 0.8f;
static float gr_hyf = 5000.0f;
static float gr_hynow = 0.0f;
#define GR_HYV 6000.0f

static float gr_p(u32 lv)
{
    float h = (float)(gov_res_maxH - (lv > gov_res_steps ? gov_res_steps : lv) * GR_STEP) / (float)gov_res_maxH;
    return h * h;
}

static float gr_hy(u32 lv)
{
    return lv ? gr_hyf + GR_HYV * gr_p(lv) : 0.0f;
}

#include "fut.inc"

static int check(float expected, float actual, const char *name)
{
    if (fabsf(expected - actual) > 1e-2f) {
        printf("FAIL: %s expected %.6f got %.6f\n", name, expected, actual);
        return 1;
    }
    return 0;
}

int main(void)
{
    int fail = 0;

    /* Case 1: lv_from = 0, lv_to = 0 */
    /* p0 = 1.0, p1 = 1.0, f = 0.8, hy(0) = 0 */
    /* result = s * (1 - 0.8 + 0.8*1/1) + 0 = s */
    fail |= check(1000.0f, gr_predict_s(1000.0f, 0, 0), "case1");

    /* Case 2: lv_from = 1, lv_to = 1 */
    /* p0 = p1, f = f, result = s * (1 - f + f) + hy(1) = s + hy(1) */
    float hy1 = gr_hy(1);
    fail |= check(1000.0f + hy1, gr_predict_s(1000.0f, 1, 1), "case2");

    /* Case 3: lv_from = 0, lv_to = 1 */
    /* p0 = 1.0, p1 = gr_p(1), f = 0.8 */
    /* result = s * (0.2 + 0.8 * p1) + hy(1) */
    float p1v = gr_p(1);
    float hy1v = gr_hy(1);
    float exp3 = 1000.0f * (0.2f + 0.8f * p1v) + hy1v;
    fail |= check(exp3, gr_predict_s(1000.0f, 0, 1), "case3");

    /* Case 4: lv_from = 1, lv_to = 0 */
    /* p0 = gr_p(1), p1 = 1.0, f = 0.8*p0/(0.8*p0+0.2) */
    /* result = s * (1 - f + f / p0) + 0 */
    float p0v = gr_p(1);
    float f4 = 0.8f * p0v / (0.8f * p0v + 0.2f);
    float exp4 = 1000.0f * (1.0f - f4 + f4 / p0v);
    fail |= check(exp4, gr_predict_s(1000.0f, 1, 0), "case4");

    /* Case 5: lv_from = 10, lv_to = 10 */
    float hy10 = gr_hy(10);
    fail |= check(1000.0f + hy10, gr_predict_s(1000.0f, 10, 10), "case5");

    /* Case 6: lv_from = 11 (clamped), lv_to = 10 */
    fail |= check(1000.0f + hy10, gr_predict_s(1000.0f, 11, 10), "case6");

    /* Case 7: lv_from = 0, lv_to = 10 */
    float p10 = gr_p(10);
    float hy10v = gr_hy(10);
    float exp7 = 1000.0f * (0.2f + 0.8f * p10) + hy10v;
    fail |= check(exp7, gr_predict_s(1000.0f, 0, 10), "case7");

    /* Case 8: s = 0 */
    fail |= check(gr_hy(5), gr_predict_s(0.0f, 0, 5), "case8");

    /* Case 9: distinct levels */
    float p5 = gr_p(5);
    float p3 = gr_p(3);
    float f9 = 0.8f * p5 / (0.8f * p5 + 0.2f);
    float hy3 = gr_hy(3);
    float exp9 = 1000.0f * (1.0f - f9 + f9 * p3 / p5) + hy3;
    fail |= check(exp9, gr_predict_s(1000.0f, 5, 3), "case9");

    /* Case 10: reverse levels */
    float f10 = 0.8f * p3 / (0.8f * p3 + 0.2f);
    float hy5 = gr_hy(5);
    float exp10 = 1000.0f * (1.0f - f10 + f10 * p5 / p3) + hy5;
    fail |= check(exp10, gr_predict_s(1000.0f, 3, 5), "case10");

    /* Case 11: gr_hynow non-zero (should not affect gr_predict_s) */
    gr_hynow = 100.0f;
    fail |= check(exp9, gr_predict_s(1000.0f, 5, 3), "case11");
    gr_hynow = 0.0f;

    if (fail) {
        printf("FAILED\n");
        return 1;
    }
    printf("PASSED\n");
    return 0;
}
