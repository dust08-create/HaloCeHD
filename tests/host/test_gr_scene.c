#include <stdio.h>
#include <string.h>
#include <math.h>

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef int s32;

#define GR_STEP 100u

static float gr_hyf = 5000.0f;
static float gr_hynow = 0.0f;

u32 gov_res_maxH = 1080u;
u32 gov_res_steps = 10u;

static float gr_p(u32 lv)
{
    float h = (float)(gov_res_maxH - (lv > gov_res_steps ? gov_res_steps : lv) * GR_STEP) / (float)gov_res_maxH;
    return h * h;
}

static float gr_hy(u32 lv) { return lv ? gr_hyf + 6000.0f * gr_p(lv) : 0.0f; }

#include "fut.inc"

static int check(const char *name, float got, float expected)
{
    if (fabsf(got - expected) > 1e-4f) {
        printf("FAIL %s: got %f expected %f\n", name, got, expected);
        return 1;
    }
    return 0;
}

int main(void)
{
    int fails = 0;

    /* Test lv=0 cases */
    fails |= check("lv=0 g=0", gr_scene(0, 0), 0.0f);
    fails |= check("lv=0 g=100", gr_scene(100, 0), 100.0f);
    fails |= check("lv=0 g=1000", gr_scene(1000, 0), 1000.0f);
    fails |= check("lv=0 g=1", gr_scene(1, 0), 1.0f);

    /* Test lv>0, hynow>0 */
    gr_hynow = 100.0f;
    fails |= check("lv=1 g=1000 hynow=100", gr_scene(1000, 1), 900.0f); /* 1000-100=900 > 200 */
    fails |= check("lv=1 g=100 hynow=100", gr_scene(100, 1), 20.0f);     /* 100-100=0 !> 20 -> 20 */
    fails |= check("lv=1 g=50 hynow=100", gr_scene(50, 1), 10.0f);      /* 50-100=-50 !> 10 -> 10 */
    fails |= check("lv=1 g=200 hynow=100", gr_scene(200, 1), 100.0f);   /* 200-100=100 > 40 -> 100 */

    /* Test lv>0, hynow=0 (uses gr_hy) */
    gr_hynow = 0.0f;
    
    /* lv=1:
       gr_p(1) = ((1080 - 1*100)/1080)^2 = (980/1080)^2 = (0.9074074)^2 = 0.82338828
       gr_hy(1) = 5000 + 6000 * 0.82338828 = 5000 + 4940.3297 = 9940.3297
       g=10000: s = 10000 - 9940.3297 = 59.6703
       thresh = 10000 * 0.2 = 2000
       s < thresh -> return 2000
    */
    fails |= check("lv=1 g=10000 hynow=0", gr_scene(10000, 1), 2000.0f);

    /* lv=1, g=100000:
       s = 100000 - 9940.3297 = 90059.6703
       thresh = 100000 * 0.2 = 20000
       s > thresh -> return 90059.6703
    */
    float expected_100000 = 100000.0f - (5000.0f + 6000.0f * ((980.0f/1080.0f)*(980.0f/1080.0f)));
    fails |= check("lv=1 g=100000 hynow=0", gr_scene(100000, 1), expected_100000);

    /* lv=10 (max steps):
       gr_p(10) = ((1080 - 10*100)/1080)^2 = (80/1080)^2 = (0.074074)^2 = 0.005487
       gr_hy(10) = 5000 + 6000 * 0.005487 = 5000 + 32.922 = 5032.922
       g=10000: s = 10000 - 5032.922 = 4967.078
       thresh = 2000
       s > thresh -> return 4967.078
    */
    float expected_lv10 = 10000.0f - (5000.0f + 6000.0f * ((80.0f/1080.0f)*(80.0f/1080.0f)));
    fails |= check("lv=10 g=10000 hynow=0", gr_scene(10000, 10), expected_lv10);

    /* lv=11 (clamped to 10):
       Should be same as lv=10
    */
    fails |= check("lv=11 g=10000 hynow=0", gr_scene(10000, 11), expected_lv10);

    /* Boundary test: s == thresh
       We want g - hy = 0.2 * g
       0.8 * g = hy
       Let's find g such that this holds for lv=1, hynow=0.
       hy = 9940.3297
       0.8 * g = 9940.3297
       g = 12425.412
       This is not an integer, but gr_scene takes u32.
       Let's just test a case very close to boundary.
       
       Actually, let's test with hynow > 0 to make it easier.
       gr_hynow = 0.8 * g
       If g = 1000, hynow = 800.
       s = 1000 - 800 = 200.
       thresh = 200.
       s > 200 is false.
       return 200.
    */
    gr_hynow = 800.0f;
    fails |= check("boundary g=1000 hynow=800", gr_scene(1000, 1), 200.0f);

    if (fails) {
        printf("FAILED\n");
        return 1;
    }
    printf("PASSED\n");
    return 0;
}
