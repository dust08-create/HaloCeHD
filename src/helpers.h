/* Shared helpers for the single C translation unit built from occ.c.
 * Include after its u8/u32 typedefs; users include this header directly. */
#ifndef H720_HELPERS_H
#define H720_HELPERS_H

/* Short IF-off regions of the dev ledger on this single-CPU console (dev_lock / dev_unlock). No kernel call, send, FP operation or spin while locked. */
#if defined(TELEM) || defined(PLAYTEST)
static inline u32 dev_lock(void) { u32 f; __asm__ volatile("pushfl; popl %0; cli" : "=r"(f) :: "memory"); return f; }
static inline void dev_unlock(u32 f) { __asm__ volatile("pushl %0; popfl" :: "r"(f) : "memory", "cc"); }
/* (dv_mem.c, memory module) every dev / playtest allocation goes through these; dv_mem = their live bytes, dv_img = the dev image's extra bytes,
 * dv_refused = allocations refused at the DV_CAP bytes of the dev region (D-arch-237; the cap counts dv_img) */
extern u32 dv_mem, dv_img, dv_refused;
u32 dv_pool_sz(u32 n);
void *__attribute__((stdcall)) dv_pool_alloc(u32 n);
u32 __attribute__((stdcall)) dv_contig_alloc(u32 n, u32 lo, u32 hi, u32 align, u32 prot);
void __attribute__((stdcall)) dv_contig_free(u32 va, u32 n);
#endif

#include "pf.h"   /* the profiling module: rdtsc32, HL_*, DEV_*, rt_tsc, GPU_WAIT, S291_* live there (#326) */


static inline __attribute__((always_inline)) float sse_sqrt(float x)
{
    float r;
    __asm__("sqrtss %1, %0" : "=x"(r) : "x"(x));
    return r;
}

/* #292 S1: the culler's per-node bound radius sqrt(d) for a squared distance d (replaces a 24-step Newton loop of divides). sqrtss is correctly rounded
 * (<= 2^-24 relative) and the multiply adds <= 2^-24 more, so the 1.0000005f round-up (5e-7 > 2^-21 + slack) keeps the result >= the exact root: bounds only grow, no false cull.
 * d < 1e-6 gives 0 (the old Newton start), NaN stays NaN (its compare is false at the caller). Host test: the retired test_occ_sqrt (#379) compiles this header. */
static inline __attribute__((always_inline)) float occ_node_r(float d)
{
    return d < 1e-6f ? 0.0f : sse_sqrt(d) * 1.0000005f;
}

/* 1/sqrt(x), rsqrtss + one Newton step (#174, D-arch-31): relative error <= 2^-22. x = 0 gives inf and a denormal x gives
 * inf or -inf (the estimate overflows): a caller guards its zero case first. Replaces `1.0f / sse_sqrt(x)` at per-element sites. */
static inline __attribute__((always_inline)) float sse_rsqrt(float x)
{
    float r;
    __asm__("rsqrtss %1, %0" : "=x"(r) : "x"(x));
    return r + (0.5f * r) * (1.0f - x * r * r);
}

static inline u32 fbits(float f) { union { float f; u32 u; } x; x.f = f; return x.u; }

/* The file layer's cold helpers retain its size-oriented compilation. */
#pragma GCC push_options
#pragma GCC optimize("Os")
static void *kx_export(u32 ord)             /* xboxkrnl export by ordinal (PE export table at 0x80010000) */
{
    u8 *b = (u8 *)0x80010000u; u32 nt = *(u32 *)(b + 0x3C), ed = *(u32 *)(b + nt + 0x78);
    u32 *fn = (u32 *)(b + *(u32 *)(b + ed + 0x1C));
    return b + fn[ord - *(u32 *)(b + ed + 0x10)];
}
static u32 kx_has(u32 ord)                  /* the export exists: inside the function table (NumberOfFunctions) and not RVA 0 (an absent one); #770: a stock table ends before 445 */
{
    u8 *b = (u8 *)0x80010000u; u32 nt = *(u32 *)(b + 0x3C), ed = *(u32 *)(b + nt + 0x78);
    u32 i = ord - *(u32 *)(b + ed + 0x10);
    return i < *(u32 *)(b + ed + 0x14) && *(u32 *)(b + *(u32 *)(b + ed + 0x1C) + 4u * i) != 0;
}
static u32 str_cat(char *d, u32 k, const char *s) { while (*s) d[k++] = *s++; d[k] = 0; return k; }
#pragma GCC pop_options

/* stock game helpers (retail addresses, game-thread only): src/game_helpers.h */
#include "game_helpers.h"

#endif
