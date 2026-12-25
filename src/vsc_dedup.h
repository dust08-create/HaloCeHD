/* vsc_dedup.h - static vertex shader constant upload dedup at 0x183F90 (#1271).
 * Integer-only shadow for hw slots 0..59 (StartReg c-96..-37; skinning bones live at
 * StartReg -36..+95 = hw 60..191 and bypass in a single unsigned compare).
 * Included by src/gpu_rs.c (every flavour) and tools/hosttest/vsc_dedup_test.go. */
#ifndef H7_VSC_DEDUP_H
#define H7_VSC_DEDUP_H

#define VSC_SLOTS   60u /* hw 0..59 (c-96..-37); hw 60..191 (bones) bypass */
#define VSC_MAX_CNT 8u

static u32 vsc_sh[VSC_SLOTS][4];
static u32 vsc_val[2];
#ifdef TELEM
u8  g_vsc_dedup = 1u;
u32 g_vsc_total;
u32 g_vsc_skipped;
#endif

__attribute__((target("general-regs-only"), optimize("Os")))
void vsc_dedup_invalidate(void)
{
    vsc_val[0] = 0u;
    vsc_val[1] = 0u;
}

/* Returns 1 to skip stock 0x183F90 pushbuffer write, 0 to forward to stock 0x183F90. */
__attribute__((target("general-regs-only"), optimize("O2")))
u32 vsc_dedup_check(s32 start_reg, const u32 *data, u32 count)
{
    u32 idx = (u32)(start_reg + 96);
    u32 i, diff = 0u;
#ifdef TELEM
    g_vsc_total++;
    if (!g_vsc_dedup) return 0u;
#endif
    if (idx >= VSC_SLOTS) return 0u;
    if (((count - 1u) >= VSC_MAX_CNT) | (idx + count > VSC_SLOTS)) {
        vsc_val[0] = 0u;
        vsc_val[1] = 0u;
        return 0u;
    }
    for (i = 0u; i < count; i++) {
        u32 s = idx + i;
        u32 w = s >> 5;
        u32 bit = 1u << (s & 31u);
        const u32 *src = data + (i << 2);
        u32 *dst = vsc_sh[s];
        u32 neq = (dst[0] ^ src[0]) | (dst[1] ^ src[1]) | (dst[2] ^ src[2]) | (dst[3] ^ src[3]);
        if (((vsc_val[w] & bit) == 0u) | (neq != 0u)) {
            dst[0] = src[0];
            dst[1] = src[1];
            dst[2] = src[2];
            dst[3] = src[3];
            vsc_val[w] |= bit;
            diff = 1u;
        }
    }
    if (!diff) {
#ifdef TELEM
        g_vsc_skipped++;
#endif
        return 1u;
    }
    return 0u;
}

#endif /* H7_VSC_DEDUP_H */
