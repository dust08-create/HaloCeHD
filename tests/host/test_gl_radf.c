#include <stdio.h>
#include <string.h>
#include <math.h>

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef int s32;


static float gl_radf(u32 lv);

int main(void)
{
    struct {
        int ok;
        const char *name;
        u32 lv;
        float expected;
    } cases[] = {
        { 1, "lv=0", 0, 1.0f - (7.0f*7.0f)/(8.0f*8.0f) },
        { 1, "lv=1", 1, 1.0f - (6.0f*6.0f)/(7.0f*7.0f) },
        { 1, "lv=2", 2, 1.0f - (5.0f*5.0f)/(6.0f*6.0f) },
        { 1, "lv=3", 3, 1.0f - (4.0f*4.0f)/(5.0f*5.0f) },
        { 1, "lv=4", 4, 1.0f - (3.0f*3.0f)/(4.0f*4.0f) },
        { 1, "lv=5", 5, 1.0f - (2.0f*2.0f)/(3.0f*3.0f) },
        { 1, "lv=6", 6, 1.0f - (1.0f*1.0f)/(2.0f*2.0f) },
        { 1, "lv=7", 7, 1.0f },
        { 1, "lv=8", 8, 0.0f },
        { 1, "lv=9", 9, 0.0f },
        { 1, "lv=100", 100, 0.0f },
        { 1, "lv=UINT_MAX", 0xFFFFFFFFu, 0.0f }
    };
    int n = (int)(sizeof(cases)/sizeof(cases[0]));
    int i;
    int failed = 0;

    for (i = 0; i < n; i++) {
        float got = gl_radf(cases[i].lv);
        float exp = cases[i].expected;
        float diff = fabsf(got - exp);
        if (diff > 1e-6f) {
            printf("FAIL %s: lv=%u expected=%.9f got=%.9f diff=%.9f\n",
                   cases[i].name, cases[i].lv, exp, got, diff);
            failed = 1;
        }
    }

    if (failed) return 1;
    printf("PASS\n");
    return 0;
}

#include "fut.inc"
