/* wldn_p4.c - #1297 BSP Pass 4 (0x75C10) lossless sub-1-LSB reflection skip + live-pokable step 0..3 (gpu module).
 *
 * #included inside src/occ.c after gpu_rs.c (or standalone under -DH7_WLDN_P4_HOSTTEST).
 * Stock 0x75C10 (render_bsp_env_reflection_pass4) binds cubemap + normal map + combiner for every senv material
 * with a reflection tag, even when both perpendicular (senv+0x2F4) and parallel (senv+0x2F8) brightness are < 1/255
 * (contributes 0 to an 8-bit color buffer).
 *
 * g_wldn_p4_step (live-pokable for TV visual inspection):
 *   0 = stock + lossless sub-1-LSB (< 1/255) skip (Visual=0, Gameplay=0)
 *   1 = downgrade bumped cubemap (bx 0 -> 1 flat cubemap)
 *   2 = Step 1 + dim reflection skip (max(perp, para) < 0.18f)
 *   3 = full Pass 4 skip at 0x5D77A (stdcall 5 args -> ret $0x14)
 */
#ifndef H7_WLDN_P4_C
#define H7_WLDN_P4_C

#ifdef H7_WLDN_P4_HOSTTEST
#include <stdint.h>
typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int32_t  s32;
#else
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")
#endif

u8 g_wldn_p4_step = 0u;
#ifdef TELEM
u8 g_wldn_p4_force = 0u; /* dev-only poke override: 0=governor, 1..3=forced (0 B release) */
#endif
u32 g_wldn_p4_skips;

/* #1297 S3: governor-driven Step 1 clamp (0=stock+lossless, 1=flat cubemap; NO Step 2/3) */
void wldn_p4_set_gov(u8 lv)
{
    u8 st = lv ? 1u : 0u;
#ifdef TELEM
    if (g_wldn_p4_force) st = g_wldn_p4_force;
#endif
    g_wldn_p4_step = st;
}

/* Branchless integer IEEE-754 positive-threshold eval (0 FPU/XMM use, 100% hosttestable).
 * Signed int compare against positive IEEE-754 float bits handles <= 0.0f and < thr in one cmp.
 * Returns packed (skip << 16) | new_bx. */
u32 wldn_p4_eval(u8 step, u16 bx, u32 perp_bits, u32 para_bits)
{
    s32 thr = (s32)(0x3B808081u + ((0x3E3851ECu - 0x3B808081u) & (0u - (u32)(step >= 2u))));
    u32 skip = (u32)(((s32)perp_bits < thr) & ((s32)para_bits < thr));
    u32 down = (u32)((step >= 1u) & (bx == 0u) & (skip == 0u));
    g_wldn_p4_skips += skip;
    return (skip << 16) | ((u32)bx | down);
}

#ifndef H7_WLDN_P4_HOSTTEST
/* Hooked via 40_gpu_timing.asm (GM_THUNK gm_p4 -> OCC_wldn_p4_pass) and src/recipe/image.tsv
 * (0x75C1C: call OCC_wldn_p4_mat; nop; nop). Early-exit target 0x761F3 verified via re.exe
 * (0x75C1C runs before push edi at 0x75C26 -> epilogue pops esi, ebp, ebx, add esp 0x3c, ret 0x10). */
__asm__(
    ".text\n\t"
    ".globl wldn_p4_pass\n\t"
    "wldn_p4_pass:\n\t"
    "cmpb $3, g_wldn_p4_step\n\t"
    "jae  1f\n\t"
    "pushl $0x054010\n\t"
    "ret\n\t"
    "1:\n\t"
    "ret  $0x14\n\t"

    ".globl wldn_p4_mat\n\t"
    "wldn_p4_mat:\n\t"
    "pushl %eax\n\t"
    "pushl %ecx\n\t"
    "pushl %edx\n\t"
    "pushl 0x2f8(%esi)\n\t"
    "pushl 0x2f4(%esi)\n\t"
    "movzwl 0x2d2(%esi), %eax\n\t"
    "pushl %eax\n\t"
    "movzbl g_wldn_p4_step, %eax\n\t"
    "pushl %eax\n\t"
    "call  wldn_p4_eval\n\t"
    "addl  $16, %esp\n\t"
    "movw  %ax, %bx\n\t"
    "testl $0x10000, %eax\n\t"
    "popl  %edx\n\t"
    "popl  %ecx\n\t"
    "popl  %eax\n\t"
    "jnz   2f\n\t"
    "ret\n\t"
    "2:\n\t"
    "addl  $4, %esp\n\t"
    "pushl $0x0761F3\n\t"
    "ret\n\t"
);
#pragma GCC pop_options
#endif
#endif
