/* wldn_opt.c - #1316 (#1297 S1): zero-density BSP Pass 6 atmospheric fog skip (module: gpu).
 *
 * #included by occ.c (or compiled standalone under -DH7_WLDN_OPT_HOSTTEST).
 * render_window (0x5D7B8..0x5D7D6) runs environment_fog_begin (0x74D10) and full-BSP
 * structure_render_pass (0x54010, cb 0x62270) whenever [0x2D2B80] != 0, even on zero-fog
 * clusters where global_render_fog.atmospheric_maximum_density ([0x2FC8B8]) == 0.0f and
 * planar_maximum_density ([0x2FC8E4]) == 0.0f (burning ~2.14 ms/frame GPU on b30_warthog).
 *
 * In 0x74D10, both combiner constants C0 ([0x2FCE88]) and C1 ([0x2FCEA8]) scale linearly
 * by those densities, with ALPHATESTENABLE=1 ALPHAREF=0 ZWRITEENABLE=0 SRCBLEND=ONE
 * DESTBLEND=INVSRCALPHA, and stock 0x5D7B6: je 0x5D7DB already skips both calls cleanly.
 * Skipping both calls when both density floats are exact IEEE-754 zero (+0.0f / -0.0f)
 * is bit-exact zero pixel change (Visual=0, Gameplay=0).
 */
#ifndef H7_WLDN_OPT_C
#define H7_WLDN_OPT_C

#ifdef H7_WLDN_OPT_HOSTTEST
#include <stdint.h>
typedef uint8_t  u8;
typedef uint32_t u32;
#define WLDN_LINK
#else
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")
#define WLDN_LINK static
#endif

/* Integer-only IEEE-754 exact-zero test (handles +0.0f and -0.0f; rejects NaN/Inf/nonzero). */
WLDN_LINK u32 wldn_p6_should_skip(u32 atm_dens_bits, u32 pln_dens_bits)
{
    return (u32)((((atm_dens_bits | pln_dens_bits) & 0x7FFFFFFFu) == 0u) ? 1u : 0u);
}

#ifndef H7_WLDN_OPT_HOSTTEST
u8  g_wldn_p6_skip;
u32 g_wldn_p6_skipped;
u32 g_wldn_p6_drawn;

static __attribute__((used, noinline)) u32 wldn_p6_check(void)
{
    u32 atm = *(const volatile u32 *)0x002FC8B8u; /* g_render_fog.atmospheric_maximum_density */
    u32 pln = *(const volatile u32 *)0x002FC8E4u; /* g_render_fog.planar_maximum_density */
    u32 sk = wldn_p6_should_skip(atm, pln);
    g_wldn_p6_skip = (u8)sk;
    g_wldn_p6_skipped += sk;
    g_wldn_p6_drawn += sk ^ 1u;
    return sk;
}

/* Flag- and register-safe trampolines for 0x5D7B8 (0x74D10, void) and 0x5D7D6 (0x54010, ret 0x14). */
__asm__(".text\n"
        ".globl wldn_p6_setup\n"
        "wldn_p6_setup:\n"
        "    pushal\n"
        "    pushfl\n"
        "    call wldn_p6_check\n"
        "    testl %eax, %eax\n"
        "    jnz  1f\n"
        "    popfl\n"
        "    popal\n"
        "    jmp  0x074D10\n"
        "1:  popfl\n"
        "    popal\n"
        "    ret\n"
        ".globl wldn_p6_draw\n"
        "wldn_p6_draw:\n"
        "    cmpb $0, g_wldn_p6_skip\n"
        "    jne  2f\n"
        "    jmp  0x054010\n"
        "2:  ret  $0x14\n");

#pragma GCC pop_options
#endif
#endif
