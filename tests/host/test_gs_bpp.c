#include <stdio.h>
#include <string.h>
#include <math.h>

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef int s32;

#define GS_SURFACE        0x00050000u
#define GS_TEXTURE        0x00040000u
#define GS_REF            0x100u
#define GS_LIN_R5G6B5     0x11u
#define GS_LIN_A8R8G8B8   0x12u
#define GS_LIN_X8R8G8B8   0x1Eu
#define GS_LIN_D24S8      0x2Eu
#define GS_LIN_D16        0x30u
#define GS_FMT(code)      (0x00010029u | ((code) << 8))
#define GS_HIGHEST        0x07FFAFFFu
#define GS_NMODE          8u

#include "fut.inc"

static int failures = 0;

static void check(u32 code, u32 expected, const char *name) {
    u32 result = gs_bpp(code);
    if (result != expected) {
        printf("FAIL: gs_bpp(0x%08X) = %u, expected %u (%s)\n", code, result, expected, name);
        failures++;
    }
}

int main(void) {
    check(GS_LIN_A8R8G8B8, 4, "GS_LIN_A8R8G8B8");
    check(GS_LIN_X8R8G8B8, 4, "GS_LIN_X8R8G8B8");
    check(GS_LIN_D24S8, 4, "GS_LIN_D24S8");
    check(GS_LIN_R5G6B5, 2, "GS_LIN_R5G6B5");
    check(GS_LIN_D16, 2, "GS_LIN_D16");
    
    check(0, 0, "zero");
    check(1, 0, "one");
    check(0x10, 0, "below R5G6B5");
    check(0x13, 0, "between R5G6B5 and A8R8G8B8");
    check(0x1D, 0, "below X8R8G8B8");
    check(0x1F, 0, "above X8R8G8B8");
    check(0x2D, 0, "below D24S8");
    check(0x2F, 0, "above D24S8");
    check(0x31, 0, "above D16");
    check(GS_HIGHEST, 0, "GS_HIGHEST");
    check(0xFFFFFFFFu, 0, "max u32");
    
    if (failures > 0) {
        printf("%d failures\n", failures);
        return 1;
    }
    printf("All tests passed\n");
    return 0;
}
