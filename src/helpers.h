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

/* #315: HOT-LOOP PROFILE of the culler and the GEAA passes. FLIGHTREC (telem / study) only: every macro below is empty in the other flavours (0 release bytes).
 * HL_SCOPE(id) opens an EXCLUSIVE region (a stack: the time, and the two P6 counters, between two switches go to the region on top; a child pauses its parent),
 * with the raw TSC and RDPMC 0 / 1 (native time, no slow-down point). The events on the counters rotate per frame (src/dev/hl315.c). Off (hl_on 0): one load and a branch.
 * HL_DEV is the dev ledger itself: dev_begin opens it, dev_end closes it, so the ledger (cli, rdtsc, the telemetry counters inside DEV_SCOPE / DEV_WORK)
 * is a region of its own and no culler / GEAA region contains it.
 * HL_GATE(g) decides once per call of a hot function whether its nested HL_SCOPE_G(id, g) leaf scopes measure (every (hl_gmask[g] + 1)-th call: the leaf then
 * costs ~1/8 of the scope overhead; the host scales the leaf by calls / sampled calls and takes the same time out of the parent). */
#ifdef FLIGHTREC
enum { HL_CV0 = 0,                           /* + the culler's CV_* category (occ.c CV_NCAT = 22, 24 reserved): its CV_SCOPE */
       HL_TRIPRE = 24, HL_TRIEX, HL_TRIEXR, HL_RAS,                                         /* culler leaves: tri_hidden0 (box + tile test), tri_exact setup, its row loop, raster () */
       HL_G_DRAW, HL_G_RSEL, HL_G_FPASS, HL_G_LPACK, HL_G_RLINES, HL_G_COMPOSE, HL_G_TCLOOK, HL_G_HNODE, HL_G_KDRAW, HL_G_SDRAW,
       HL_G_SPROJ, HL_G_SEXACT, HL_G_REC, HL_G_BUILD, HL_G_PF, HL_G_PSCHED, HL_G_BQ, HL_G_POST, HL_G_HFRAME, HL_DEV,
       HL_CAL, HL_N };
enum { HLG_TRI, HLG_RAS, HLG_PROJ, HLG_NODE, HLG_N };
extern u32 hl_on, hl_gate[HLG_N];
extern u32 hl_gmask[HLG_N], hl_gc[HLG_N], hl_gs[HLG_N];
u32 hl_push(u32 id);
void hl_pop(void);
struct hl_sc { u32 on; };
static inline __attribute__((always_inline)) void hl_leave(struct hl_sc *s) { if (s->on) hl_pop(); }
#define HL_CAT_(a, b) a##b
#define HL_CAT(a, b) HL_CAT_(a, b)
#define HL_SCOPE(id) struct hl_sc HL_CAT(hl_s_, __LINE__) __attribute__((cleanup(hl_leave))) = { hl_on ? hl_push(id) : 0u }
#define HL_SCOPE_G(id, g) struct hl_sc HL_CAT(hl_s_, __LINE__) __attribute__((cleanup(hl_leave))) = { hl_gate[g] ? hl_push(id) : 0u }
#define HL_GATE(g) do { if (hl_on) { u32 k_ = hl_gc[g]++; hl_gate[g] = !(k_ & hl_gmask[g]); hl_gs[g] += hl_gate[g]; } } while (0)
#else
#define HL_SCOPE(id)
#define HL_SCOPE_G(id, g)
#define HL_GATE(g) do { } while (0)
#endif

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
struct dev_scope { u32 t, wait; };   /* (8 B: asm stubs reserve it on their stack; #315 keeps its HL_DEV flag in t's bit 0) */
#define DEV_GR __attribute__((target("general-regs-only"), noinline, optimize("Os")))
DEV_GR void dev_begin(struct dev_scope *s)
{
#ifdef FLIGHTREC
    u32 h = hl_on ? hl_push(HL_DEV) : 0u;      /* #315: the ledger is a region of its own (dev_end pops it when bit 0 of t says it was opened) */
    u32 f = fr_lock();
    s->t = (rdtsc32() & ~1u) | h; s->wait = dev_wait_all ? *dev_wait_all : 0; dev_depth++;
#else
    u32 f = fr_lock();
    s->t = rdtsc32(); s->wait = dev_wait_all ? *dev_wait_all : 0; dev_depth++;
#endif
    fr_unlock(f);
}
DEV_GR void dev_end(struct dev_scope *s)
{
    u32 f = fr_lock(), dt, w;
    if (dev_depth) dev_depth--;
#ifdef FLIGHTREC
    dt = rdtsc32() - (s->t & ~1u);
#else
    dt = rdtsc32() - s->t;
#endif
    w = dev_wait_all ? *dev_wait_all - s->wait : 0;
    if (dt > w) {
        dt -= w; dev_total += dt;
        if (dev_wait_all) *dev_wait_all += dt;
        if (dev_pw_wait) *dev_pw_wait += dt;
        if (dev_wait_run) *dev_wait_run += dt;
    }
    fr_unlock(f);
#ifdef FLIGHTREC
    if (s->t & 1u) hl_pop();
#endif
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

/* #291 (#218 S0): per-frame call counts and time of every consumer of the node matrices. TELEM only (every macro below is empty
 * in the other flavours: 0 release bytes); recorded one row per Present by src/dev/s291.c while the PC pokes s291_run = 1. The sites:
 * S291_SCOPE(id) (a cleanup scope: raw rdtsc at entry and exit = NATIVE time, no slow-down region point, so a hot site (a vertex projection)
 * is not perturbed; the job multiplies by g_slow_pm / 1000 for the stock-CPU estimate, as the culler V0 split does), S291_X(i) a plain count.
 * Off (s291_on 0) a scope costs one load and a branch. */
#ifdef TELEM
enum { S9_NMPRE, S9_NMC, S9_NMPOST, S9_IPT, S9_IPB, S9_IPE, S9_CVP, S9_CVSQ, S9_KSET, S9_PROJ, S9_FACEX, S9_S7E, S9_CAL, S9_N };
enum { S9X_NOGRAPH, S9X_NMSKIP, S9X_IPVIS, S9X_IPNODES, S9X_IPNG, S9X_IPST, S9X_IPSTN, S9X_IPCMP, S9X_IPBAD, S9X_IPALPHA,
       S9X_SDCALL, S9X_SDSAME, S9X_SDNODES, S9X_SDHITL, S9X_SDHITF, S9X_FACEX, S9X_CVSQN,
       S9X_SITE0, S9X_SITE1, S9X_SITE2, S9X_SITE3, S9X_SITE4, S9X_S7ENODES, S9X_GOVCPU, S9X_GOVGPU, S9X_GOVTGT, S9X_N };
u32 s291_on;                                /* recording (s291_run, polled once per Present) */
u32 s291_n[S9_N], s291_c[S9_N], s291_x[S9X_N];   /* this frame: calls, region-clock cycles, plain counts */
u8 s291_mod[2048];                          /* object index: 0x8DDF0 ran for it since the last render (A3: 0 = its nodes are what the last render saw) */
struct s291_sc { u32 t, id; };
static inline __attribute__((always_inline)) void s291_leave(struct s291_sc *s)
{
    if (s->t) { u32 d = rdtsc32() - s->t; s291_n[s->id]++; s291_c[s->id] += d; }
}
#define S291_SCOPE(id) struct s291_sc s291_s_ __attribute__((cleanup(s291_leave))) = { s291_on ? (rdtsc32() | 1u) : 0u, (id) }
#define S291_X(i) do { if (s291_on) s291_x[i]++; } while (0)
#define S291_XADD(i, v) do { if (s291_on) s291_x[i] += (v); } while (0)
#define S291_T0() (s291_on ? (rdtsc32() | 1u) : 0u)
#define S291_T1(id, t0) do { if (t0) { s291_n[id]++; s291_c[id] += rdtsc32() - (t0); } } while (0)
/* sems_draw's composed node memo (A2): key = node block + window (the 16 floats of the clip matrix), one 16 B entry per key and frame, 32 keys,
 * the nodes composed so far as a mask. hit_last = nodes the previous call's key already had, hit_full = nodes any earlier call of the frame had. */
static inline u32 s291_pc(u32 v) { v = v - ((v >> 1) & 0x55555555u); v = (v & 0x33333333u) + ((v >> 2) & 0x33333333u); return (((v + (v >> 4)) & 0x0F0F0F0Fu) * 0x01010101u) >> 24; }
struct s291_mk { u32 blk, win, m0, m1; };
struct s291_mk s291_mt[32];
u32 s291_mn, s291_mlast = 0xFFFFFFFFu;
static inline __attribute__((noinline)) void s291_memo(u32 blk, const float *r, u32 m0, u32 m1)
{
    u32 w = 0x811C9DC5u, i, k, hit;
    struct s291_mk *e = 0;
    for (i = 0; i < 16u; i++) w = (w ^ ((const u32 *)r)[i]) * 0x01000193u;
    s291_x[S9X_SDCALL]++;
    for (i = 0; i < s291_mn; i++) if (s291_mt[i].blk == blk && s291_mt[i].win == w) { e = &s291_mt[i]; break; }
    if (i == s291_mlast) s291_x[S9X_SDSAME]++;
    if (!e) {
        if (s291_mn >= 32u) { s291_x[S9X_SDNODES] += s291_pc(m0) + s291_pc(m1); return; }
        e = &s291_mt[s291_mn]; e->blk = blk; e->win = w; e->m0 = e->m1 = 0; i = s291_mn++;
    }
    k = s291_pc(m0) + s291_pc(m1);
    hit = s291_pc(m0 & e->m0) + s291_pc(m1 & e->m1);
    s291_x[S9X_SDNODES] += k; s291_x[S9X_SDHITF] += hit;
    if (i == s291_mlast) s291_x[S9X_SDHITL] += hit;
    e->m0 |= m0; e->m1 |= m1; s291_mlast = i;
}
#define S291_MEMO(blk, r, m0, m1) do { if (s291_on) s291_memo((u32)(blk), (const float *)(r), (m0), (m1)); } while (0)
#else
#define S291_SCOPE(id)
#define S291_X(i) do { } while (0)
#define S291_XADD(i, v) do { } while (0)
#define S291_T0() 0u
#define S291_T1(id, t0) do { (void)(t0); } while (0)
#define S291_MEMO(blk, r, m0, m1) do { } while (0)
#endif


static inline __attribute__((always_inline)) float sse_sqrt(float x)
{
    float r;
    __asm__("sqrtss %1, %0" : "=x"(r) : "x"(x));
    return r;
}

/* #292 S1: the culler's per-node bound radius sqrt(d) for a squared distance d (replaces a 24-step Newton loop of divides). sqrtss is correctly rounded
 * (<= 2^-24 relative) and the multiply adds <= 2^-24 more, so the 1.0000005f round-up (5e-7 > 2^-21 + slack) keeps the result >= the exact root: bounds only grow, no false cull.
 * d < 1e-6 gives 0 (the old Newton start), NaN stays NaN (its compare is false at the caller). Host test: tests/host/test_occ_sqrt.py compiles this header. */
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
static u32 kx_has(u32 ord) { return (u32)kx_export(ord) != 0x80010000u; }   /* the export exists (an absent one has RVA 0) */
static u32 str_cat(char *d, u32 k, const char *s) { while (*s) d[k++] = *s++; d[k] = 0; return k; }
#pragma GCC pop_options

/* stock game helpers (retail addresses, game-thread only): src/game_helpers.h */
#include "game_helpers.h"

#endif
