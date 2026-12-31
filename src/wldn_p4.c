/* wldn_p4.c - #1297 BSP Pass 4 (0x75C10) lossless sub-1-LSB reflection skip (gpu module).
 *
 * #included inside src/occ.c after gpu_rs.c (or standalone under -DH7_WLDN_P4_HOSTTEST).
 * Stock 0x75C10 (render_bsp_env_reflection_pass4) binds cubemap + normal map + combiner for every senv material
 * with a reflection tag, even when both perpendicular (senv+0x2F4) and parallel (senv+0x2F8) brightness are < 1/255
 * (contributes 0 to an 8-bit color buffer).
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

u32 g_wldn_p4_skips;

/* Branchless integer IEEE-754 positive-threshold eval (0 FPU/XMM use, 100% hosttestable).
 * Signed int compare against positive IEEE-754 float bits (1/255 = 0x3B808081) handles <= 0.0f and < 1/255 in one cmp.
 * Returns 1 if material reflection contributes 0 to an 8-bit buffer (skip), else 0. */
u32 wldn_p4_eval(u32 perp_bits, u32 para_bits)
{
    u32 skip = (u32)(((s32)perp_bits < (s32)0x3B808081u) & ((s32)para_bits < (s32)0x3B808081u));
    g_wldn_p4_skips += skip;
    return skip;
}

#ifndef H7_WLDN_P4_HOSTTEST
/* Hooked via src/recipe/image.tsv (0x75C1C: call OCC_wldn_p4_mat; nop; nop). Early-exit target 0x761F3
 * verified via re.exe (0x75C1C runs before push edi at 0x75C26 -> epilogue pops esi, ebp, ebx, add esp 0x3c, ret 0x10). */
__asm__(
    ".text\n\t"
    ".globl wldn_p4_mat\n\t"
    "wldn_p4_mat:\n\t"
    "movw  0x2d2(%esi), %bx\n\t"
    "pushl %eax\n\t"
    "pushl %ecx\n\t"
    "pushl %edx\n\t"
    "pushl 0x2f8(%esi)\n\t"
    "pushl 0x2f4(%esi)\n\t"
    "call  wldn_p4_eval\n\t"
    "addl  $8, %esp\n\t"
    "testl %eax, %eax\n\t"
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
