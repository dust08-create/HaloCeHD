/* wldn_opt.c - #1316 (Parent: #1297) bit-exact BSP Pass 6 zero-fog skip (gpu module).
 *
 * #included inside src/gpu_timing.c (in occ.c unity TU; or standalone under -DH7_WLDN_HOSTTEST).
 *
 * Stock render_window (0x5D7B0..0x5D7DB) calls environment_fog_begin (0x74D10) and
 * structure_render_pass (0x54010, cb 0x62270) unconditionally whenever g_bsp1_enabled
 * ([0x2D2B80]) != 0, even on fog-free outdoor scenes (e.g. b30_warthog) where both
 * g_render_fog.atmospheric_maximum_density ([0x2FC8B8]) and planar_maximum_density
 * ([0x2FC8E4]) are 0.0f.
 *
 * RE proof (0x74D10): PSConstant0[0] (0x2FCE88) scales strictly by [0x2FC8B8] (even when
 * g_render_fog.flags bit 1 forces local_18 = 1.0f), and PSConstant1[0] (0x2FCEA8) scales
 * strictly by [0x2FC8E4]. When both densities are exact 0.0f, the 2-stage NV2A combiner
 * outputs RGB=0 and alpha=0 under ONE/INVSRCALPHA with ZWRITE=0 (bit-exact zero pixel
 * change). Stock 0x5D7B6 already skips both calls together when [0x2D2B80]==0, proving
 * zero downstream D3D8/renderer state dependency.
 */
#ifndef H7_WLDN_OPT_C
#define H7_WLDN_OPT_C

#ifdef H7_WLDN_HOSTTEST
#include <stdint.h>
typedef uint8_t  u8;
typedef uint32_t u32;
#define WLDN_GR
#else
#define WLDN_GR __attribute__((target("general-regs-only"), noinline, optimize("Os")))
#endif

#define WLDN_FOG_ATM_ADDR 0x2FC8B8u  /* g_render_fog.atmospheric_maximum_density (f32) */
#define WLDN_FOG_PLN_ADDR 0x2FC8E4u  /* g_render_fog.planar_maximum_density (f32) */

static u8 g_wldn_p6_skip;            /* transient per-window latch (cleared on draw/wb) */
u32       wldn_p6_skips;             /* exported as OCC_wldn_p6_skips for telemetry/verification */

/* Integer-only IEEE-754 exact-zero test: returns 1 iff BOTH densities are +0.0f or -0.0f.
 * Subnormals, NaN, Inf, and any non-zero density return 0 (fail-safe: run stock Pass 6). */
static inline u8 wldn_p6_should_skip(u32 atm_bits, u32 pln_bits)
{
    return (u8)(((atm_bits | pln_bits) & 0x7FFFFFFFu) == 0u);
}

WLDN_GR u32 wldn_p6_setup_eval(u32 atm_bits, u32 pln_bits)
{
    u8 skip = wldn_p6_should_skip(atm_bits, pln_bits);
    g_wldn_p6_skip = skip;
    return (u32)skip;
}

#ifndef H7_WLDN_HOSTTEST
WLDN_GR u32 wldn_p6_setup_c(void)
{
    u32 atm = *(volatile const u32 *)WLDN_FOG_ATM_ADDR;
    u32 pln = *(volatile const u32 *)WLDN_FOG_PLN_ADDR;
    return wldn_p6_setup_eval(atm, pln);
}
#endif

WLDN_GR u32 wldn_p6_draw_c(void)
{
    u32 skip = (u32)g_wldn_p6_skip;
    g_wldn_p6_skip = 0u;             /* unconditionally clear: never leaks across windows */
    wldn_p6_skips += skip;
    return skip;
}

WLDN_GR void wldn_p6_win_reset(void)
{
    g_wldn_p6_skip = 0u;
}

#endif
