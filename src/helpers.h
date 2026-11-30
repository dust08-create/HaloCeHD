/* Shared helpers for the single C translation unit built from occ.c.
 * Include after its u8/u32 typedefs; users include this header directly. */
#ifndef H720_HELPERS_H
#define H720_HELPERS_H

static inline u32 rdtsc32(void)
{
    u32 lo, hi;
    __asm__ volatile("rdtsc" : "=a"(lo), "=d"(hi));
    return lo;
}

/* Short IF-off regions are shared by the recorder and dev ledger on this
 * single-CPU console. No kernel call, send, FP operation or spin while locked. */
#if defined(FLIGHTREC) || defined(TELEM) || defined(PLAYTEST)
static inline u32 fr_lock(void) { u32 f; __asm__ volatile("pushfl; popl %0; cli" : "=r"(f) :: "memory"); return f; }
static inline void fr_unlock(u32 f) { __asm__ volatile("pushl %0; popfl" :: "r"(f) : "memory", "cc"); }
#endif

/* one dev CPU ledger, shared with the asm waits. All storage and
 * clocks disappear from release. Scopes may nest: waits (including inner dev
 * scopes) are removed before booking, so a capture's GPU wait is never doubled.
 * Keep snapshots/updates indivisible against the recorder/network DPCs. */
#if defined(TELEM) || defined(PLAYTEST)
u32 *dev_wait_all, *dev_pw_wait, *dev_wait_run, *dev_tsc_us;
volatile u32 dev_total, dev_depth;   /* / 152: dev allocations; no region burn inside dev CPU */
u32 dev_last, dev_overhead_us, dev_sum_us, dev_n, dev_max_us;
struct dev_scope { u32 t, wait; };
#define DEV_GR __attribute__((target("general-regs-only"), noinline, optimize("Os")))
DEV_GR void dev_begin(struct dev_scope *s)
{
    u32 f = fr_lock();
    s->t = rdtsc32(); s->wait = dev_wait_all ? *dev_wait_all : 0; dev_depth++;
    fr_unlock(f);
}
DEV_GR void dev_end(struct dev_scope *s)
{
    u32 f = fr_lock(), dt, w;
    if (dev_depth) dev_depth--;
    dt = rdtsc32() - s->t;
    w = dev_wait_all ? *dev_wait_all - s->wait : 0;
    if (dt > w) {
        dt -= w; dev_total += dt;
        if (dev_wait_all) *dev_wait_all += dt;
        if (dev_pw_wait) *dev_pw_wait += dt;
        if (dev_wait_run) *dev_wait_run += dt;
    }
    fr_unlock(f);
}
/* A section's wall clock without dev CPU (including nested memory accounting).
 * GPU waits and cpu_slow burns remain in the section that incurred them. */
DEV_GR u32 dev_clock(void)
{
    u32 f = fr_lock(), t = rdtsc32() - dev_total;
    fr_unlock(f);
    return t;
}
/* Independently sampled at the governor's frame boundary (cumulative wrap is
 * intentional). The burn points already subtract the booked waits. */
DEV_GR u32 dev_frame(void)
{
    static u32 prev;
    u32 now = dev_total, dt = now - prev;
    prev = now; dev_last = dt;
    dev_overhead_us = dt / ((dev_tsc_us && *dev_tsc_us) ? *dev_tsc_us : 733u);
    if (dev_n == 512u) dev_sum_us = dev_n = dev_max_us = 0;
    dev_sum_us += dev_overhead_us; dev_n++;
    if (dev_overhead_us > dev_max_us) dev_max_us = dev_overhead_us;
    return dt;
}
struct dev_cond_scope { struct dev_scope s; u32 on; };
static inline __attribute__((always_inline)) void dev_cond_end(struct dev_cond_scope *s) { if (s->on) dev_end(&s->s); }
#define DEV_SCOPE_IF(c) struct dev_cond_scope dev_cs_ __attribute__((cleanup(dev_cond_end))) = { {0, 0}, !!(c) }; if (dev_cs_.on) dev_begin(&dev_cs_.s)
#define DEV_SCOPE() struct dev_scope dev_s_ __attribute__((cleanup(dev_end))); dev_begin(&dev_s_)
#define DEV_WORK(x) do { DEV_SCOPE(); x; } while (0)
#else
#define dev_clock rdtsc32
#define DEV_SCOPE_IF(c)
#define DEV_SCOPE()
#define DEV_WORK(x) do { x; } while (0)
#endif

/* REGION CLOCK. rt_tsc = the TSC read of a metered region's start / end (culler, SEAM, governor scope; asm:
 * RT_RDTSC, fa.c thunks). TELEM: first a slow-down region point (62_telem.asm slow_rpt, via slw_fn: every register and
 * EFLAGS kept; a plain ret until telem_boot) burns the busy time since the last point, so a region's interval contains
 * the burn of its own work and meters read stock-speed time. Not for waits or dev scopes (raw rdtsc32 there). Release: rdtsc32. */
#ifdef TELEM
/* gw_book's cumulative union of BlockOnTime, W3 and W10.
 * g_ld_gpu includes W3/W10 too and is reset by stats: never sum those three.
 * Wired at telem_boot; u32 differences intentionally wrap. */
volatile const u32 *gpu_wait_src;
u32 cull_time[2]; /* cumulative culler wall / GPU-wait cycles, exclusive CV scopes */
extern volatile u32 gocc_wait_cyc; /* older GOCC study's disjoint report spin (normally disabled) */
static inline u32 gpu_wait_clock(void) { return (gpu_wait_src ? *gpu_wait_src : 0u) + gocc_wait_cyc; }
#define GPU_WAIT(x) x
__asm__(".text\nslw_nop:\n    ret\n");
void slw_nop(void);
void *slw_fn = (void *)slw_nop;
static inline __attribute__((always_inline)) u32 rt_tsc(void)
{
    __asm__ volatile("call *%0" :: "m"(slw_fn) : "memory");
    return rdtsc32();
}
#else
#define GPU_WAIT(x) do { } while (0)
#define rt_tsc() rdtsc32()
#endif

static inline __attribute__((always_inline)) float sse_sqrt(float x)
{
    float r;
    __asm__("sqrtss %1, %0" : "=x"(r) : "x"(x));
    return r;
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
static u32 kx_has(u32 ord) { return (u32)kx_export(ord) != 0x80010000u; }   /* the export exists (an absent one has RVA 0) */
static u32 str_cat(char *d, u32 k, const char *s) { while (*s) d[k++] = *s++; d[k] = 0; return k; }
#pragma GCC pop_options

/* stock game helpers (retail addresses, game-thread only): src/game_helpers.h */
#include "game_helpers.h"

#endif
