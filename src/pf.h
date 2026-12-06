/* pf.h - the profiling module (#317, D-arch-86; docs/modules/profiling.md). The ONLY C home of rdtsc / rdpmc / wrmsr (the gate check "meter"
 * lists every other site; the frozen asm files are on its asm-only list until their C migration, D-arch-93 q1).
 *
 * Feature code places one-line SITE MACROS and never touches a counter: PF_SPAN / PF_T0 + PF_T1 / PF_SWITCH / PF_THUNK / PF_ADD / PF_COUNT / PF_LEAF / PF_REGION.
 * A quantity is one row of src/pf_q.h (id, tier, kind, parent, lever) and has ONE value, pf_cyc[q] (cycles), turned into us by pf_to_us (ONE measured rate,
 * D-arch-94: no 733 MHz literal). TIERS are compile-time: PFT_REL (every flavour), PFT_PLAY (playtest and up), PFT_DEV (telem, ptagent, study), PFT_STUDY
 * (study). A site whose quantity tier is above the build level is a constant-false branch (nothing emitted at -O1 and up; release bytes are gate-checked +0).
 * S0 (#326) skeleton: the macros and the storage declarations. S1 (#327): src/pf.c (the old fa.c) defines the storage (pf_cyc, pf_cnt, pf_tsc_us; pf_cur / pf_tcur: the first PF_REGION user)
 * and the frame close; the thunks, the governor scope and the stats line use it. Include after the u8 / u32 typedefs. */
#ifndef H720_PF_H
#define H720_PF_H

/* ---- tiers (compile-time) -------------------------------------------------------------------------------------------------------------------- */
#define PFT_REL   0
#define PFT_PLAY  1
#define PFT_DEV   2
#define PFT_STUDY 3
#if defined(TICKSTUDY)
#define PF_LEVEL PFT_STUDY
#elif defined(TELEM)
#define PF_LEVEL PFT_DEV
#elif defined(PLAYTEST)
#define PF_LEVEL PFT_PLAY
#else
#define PF_LEVEL PFT_REL
#endif

#include "pf_q.h"

/* ---- the clock ------------------------------------------------------------------------------------------------------------------------------ */
/* pf_now: the low 32 bits of the TSC. Plain clocks (pacing, limiter, timeouts, capture stamps) use this too (D-arch-93 q5). rdtsc32 stays as the old name. */
static inline u32 pf_now(void)
{
    u32 lo, hi;
    __asm__ volatile("rdtsc" : "=a"(lo), "=d"(hi));
    return lo;
}
#define rdtsc32 pf_now
/* pf_clk: the REGION clock the meters read (rt_tsc is its old name). TELEM: first a slow-down region point (62_telem.asm slow_rpt, via slw_fn: every register and EFLAGS kept; a plain
 * ret until telem_boot) burns the busy time since the last point, so a span contains the burn of its own work and meters read stock-speed time; the stamp is counted for Q_PFOVH.
 * Release: pf_now. The span macros PF_R0 / PF_R1 / PF_CLOSE read it; PF_T0 / PF_T1 / PF_SPAN / PF_LEAF / PF_REGION stay on the raw pf_now (hot leaves are not perturbed). */
#ifdef TELEM
extern void *slw_fn;
extern u32 pf_stamps;       /* dev (pf_stamps_rect: the stamps of the sampled leaf, set by the frame close): the stamps (rdtsc) the meters took this frame: pf_clk here, 2 per thunk call in pf.c (Q_PFOVH = stamps x the cost of one) */
static inline __attribute__((always_inline)) u32 pf_clk(void)
{
    __asm__ volatile("call *%0" :: "m"(slw_fn) : "memory");
    pf_stamps++;
    return pf_now();
}
#else
#define pf_clk pf_now
#endif

/* ---- the quantity store (defined by pf.c, S1; PQ_LIVE long: only the quantities of the flavour that have a writer; an id of an off tier is 0 and never indexed) ---- */
extern u32 pf_cyc[];              /* cycles booked to the quantity this frame (a SPAN / REGION / LEAF: the elapsed time; an ADD: the value); pf_frame turns it into pf_us and clears it */
extern u32 pf_cnt[];              /* events (calls, spans) this frame: exact, also for a sampled LEAF */
extern u32 pf_cur, pf_tcur;       /* the open exclusive REGION (PQ_NONE = none) and its start (defined by the first slice that uses PF_REGION / PF_SWITCH) */
extern u32 pf_tsc_us;             /* the measured TSC per us (one variable with asm g_tsc_per_us, which tsc_calibrate measures over >= 1 s; 733 from boot) */
extern u32 pf_us[], pf_mean[], pf_max[];   /* per quantity, us: the last finished frame, the last closed governor window's mean and maximum (pf_jit: the window-to-window noise) */
extern u16 pf_jit[];
/* pf_to_us: cycles -> us on the ONE measured rate (D-arch-94: no 733 MHz literal; 0 only if the rate were ever 0: it starts at 733 and tsc_calibrate keeps it). pf_k: the rate as a divisor / factor, never 0 (an unmeasured
 * rate reads as 1: a value is too big, never a trap; the variable is valid from boot: asm g_tsc_per_us is an alias of it). */
static inline u32 pf_to_us(u32 cyc) { return pf_tsc_us ? cyc / pf_tsc_us : 0u; }
static inline u32 pf_k(void) { return pf_tsc_us ? pf_tsc_us : 1u; }

/* A sampled LEAF counts every call (pf_cnt[q]) and times call 0, 8, 16 ... : the timed calls are (pf_cnt + 7) / 8, so no second store is needed. The reader scales: the cycles of the
 * timed calls scaled to all the calls (pf_cyc * pf_cnt / timed: one 64-bit mull / divl, the quotient fits u32; pf.c). pf_cull_cyc() = the culler's CPU of this frame so far, in cycles = the one
 * value behind pf_us[PQ_CULL] (the spans + the scaled obj_rect0 leaf); every reader of the culler's cost reads it (both defined in pf.c: out of line, once per reader). */
#ifdef TELEM
u32 pf_cull_cyc(void);
extern u32 pf_cull_last_cyc, pf_ras_last;
#endif
/* GEAA (#341 S3): pf_rec_cyc() = the SEAM model record path's CPU of this frame so far, in cycles: the sampled sem_record leaf (GEAA_REC: 1 call in 8) scaled by its exact
 * count + the contrast poll (GEAA_CTR). It is inside the one SEAM value (the hook + REC, booked by the frame close); readers that run in the frame (the dev split of the hook, the stats) call it. */
#define PF_REC_SH   3u                /* 1 call in 8 in EVERY flavour (a dev flavour that timed every call would measure a different, dearer meter than release; D-arch-93 q3's rule for a hot leaf) */
#define PF_REC_MASK ((1u << PF_REC_SH) - 1u)
u32 pf_rec_cyc(void);
extern u32 *pf_wait;              /* &g_wait_all once the asm governor runs (every wait booked this frame: GPU waits, in dev the dev scopes); a net span subtracts its delta, as cpu_us does */
extern u32 pf_seam_ovl;           /* the SEAM hook ran with an overlay on screen: the frame close books the stats readout from pf_us[PQ_SEAM] (seam_cpu_us / seam_cpu_n) and clears it */

#define PF_ON(q)   ((int)PQT_##q <= PF_LEVEL)
/* PF_CHK(q): a site of a quantity whose tier is on but which has no store yet (its row is below the PQ_LIVE marker of pf_q.h) does not compile: the slice that writes it
 * moves the marker. (The stores are PQ_LIVE long; an off quantity has id 0 and is never indexed.) */
#define PF_OK(q)   (!PF_ON(q) || PQ_##q < PQ_LIVE)
#define PF_CHK(q)  _Static_assert(PF_OK(q), "pf.h: this quantity has no store yet: move the PQ_LIVE marker of src/pf_q.h below its row")
#define PF_CAT_(a, b) a##b
#define PF_CAT(a, b) PF_CAT_(a, b)

/* PF_ADD(q, v) books v (cycles or a plain amount) to q; PF_COUNT(q) counts one event. */
#define PF_ADD(q, v)  do { PF_CHK(q); if (PF_ON(q)) pf_cyc[PQ_##q] += (v); } while (0)
#define PF_COUNT(q)   do { PF_CHK(q); if (PF_ON(q)) pf_cnt[PQ_##q]++; } while (0)

/* PF_T0(q) / PF_T1(q, t0): a start stamp and the close (u32 t = PF_T0(Q); ...; PF_T1(Q, t);), for a span that crosses a goto or a return. */
#define PF_T0(q)      ((void)sizeof(char[PF_OK(q) ? 1 : -1]), PF_ON(q) ? pf_now() : 0u)
#define PF_T1(q, t0)  do { PF_CHK(q); if (PF_ON(q)) { pf_cyc[PQ_##q] += pf_now() - (t0); pf_cnt[PQ_##q]++; } } while (0)
/* PF_R0 / PF_R1: the same on the REGION clock pf_clk (TELEM: the slow-down region point, so the span reads stock-speed time; a region span of the culler, SEAM, governor). PF_T0 / PF_T1 are NATIVE (a hot leaf that must not be perturbed). */
#define PF_R0(q)      ((void)sizeof(char[PF_OK(q) ? 1 : -1]), PF_ON(q) ? pf_clk() : 0u)
#define PF_R1(q, t0)  do { PF_CHK(q); if (PF_ON(q)) pf_cyc[PQ_##q] += pf_clk() - (t0); } while (0)   /* (no event count: a region span is booked once per scope) */
/* PF_CLOSE(q, t0): the close of a PF_R0 span that also needs the elapsed cycles (a site that books the same time to a part counter): books them to q (no count) and evaluates to them. */
#define PF_CLOSE(q, t0) ({ u32 pf_d_ = PF_ON(q) ? pf_clk() - (t0) : 0u; PF_CHK(q); if (PF_ON(q)) pf_cyc[PQ_##q] += pf_d_; pf_d_; })

/* PF_SPAN(q): the rest of the enclosing block is one span of q (a cleanup scope; every exit books it). */
struct pf_sp { u32 t, q; };
static inline __attribute__((always_inline)) void pf_sp_leave(struct pf_sp *s)
{
    if (s->t) { pf_cyc[s->q] += pf_now() - s->t; pf_cnt[s->q]++; }
}
#define PF_SPAN_(q, n) PF_CHK(q); struct pf_sp PF_CAT(pf_sp_, n) __attribute__((cleanup(pf_sp_leave))) = { PF_ON(q) ? (pf_now() | 1u) : 0u, PQ_##q }
#define PF_SPAN(q) PF_SPAN_(q, __COUNTER__)                   /* (__COUNTER__: two scopes on one line do not collide) */

/* PF_REGION(q): an EXCLUSIVE region (a stack: the time between two switches goes to the region on top; a child pauses its parent). Successor of HL_SCOPE. */
struct pf_rg { u32 prev, on; };
static inline __attribute__((always_inline)) u32 pf_rg_enter(u32 q, u32 *prev)
{
    u32 t = pf_now();
    if (pf_cur) pf_cyc[pf_cur] += t - pf_tcur;
    *prev = pf_cur; pf_cur = q; pf_tcur = t; pf_cnt[q]++;
    return 1u;
}
static inline __attribute__((always_inline)) void pf_rg_leave(struct pf_rg *s)
{
    u32 t;
    if (!s->on) return;
    t = pf_now(); pf_cyc[pf_cur] += t - pf_tcur; pf_cur = s->prev; pf_tcur = t;
}
#define PF_REGION_(q, n) PF_CHK(q); struct pf_rg PF_CAT(pf_rg_, n) __attribute__((cleanup(pf_rg_leave))) = { 0u, 0u }; \
    PF_CAT(pf_rg_, n).on = PF_ON(q) ? pf_rg_enter(PQ_##q, &PF_CAT(pf_rg_, n).prev) : 0u
#define PF_REGION(q) PF_REGION_(q, __COUNTER__)

/* PF_SWITCH(q): end the open exclusive region and open q in its place, no nesting (one-lever code paths: governor, culler phases). A q whose tier is off leaves the open region running. */
#define PF_SWITCH(q) do { PF_CHK(q); if (PF_ON(q)) { u32 pf_t_ = pf_now(); if (pf_cur) pf_cyc[pf_cur] += pf_t_ - pf_tcur; pf_cur = PQ_##q; pf_tcur = pf_t_; pf_cnt[PQ_##q]++; } } while (0)

/* PF_LEAF(q): a hot leaf timed on 1 call in 8 with EXACT counts (D-arch-93 q3: the culler's obj_rect0, ~5 us instead of ~30-40 us per frame). pf_cyc[q] covers the
 * timed calls only (calls 0, 8, 16 ...: (pf_cnt + 7) / 8 of them); the reader scales (pf_leaf_cyc). */
struct pf_lf { u32 t, q; };
static inline __attribute__((always_inline)) u32 pf_lf_enter(u32 q)
{
    u32 k = pf_cnt[q]++;
    return (k & 7u) ? 0u : pf_now() | 1u;
}
static inline __attribute__((always_inline)) void pf_lf_leave(struct pf_lf *s)
{
    if (s->t) pf_cyc[s->q] += pf_now() - s->t;
}
#define PF_LEAF_(q, n) PF_CHK(q); struct pf_lf PF_CAT(pf_lf_, n) __attribute__((cleanup(pf_lf_leave))) = { PF_ON(q) ? pf_lf_enter(PQ_##q) : 0u, PQ_##q }
#define PF_LEAF(q) PF_LEAF_(q, __COUNTER__)

/* PF_LEAFW(q, mask): a LEAF that is NET of the waits booked inside it (pf_wait delta: the dev scopes and GPU waits inside the leaf, as cpu_us and the thunks do), timed on the calls
 * whose count has no bit of mask set (mask 7: 1 call in 8, mask 0: every call). Exact counts in pf_cnt[q]; the reader scales (pf_rec_cyc). */
struct pf_lw { u32 t, w, q; };
static __attribute__((noinline, optimize("Os"))) u32 pf_lw_t0(u32 *w) { *w = *pf_wait; return pf_now() | 1u; }   /* (the timed call's start, out of line: the untimed calls cost a count and a test) */
static __attribute__((noinline, optimize("Os"))) void pf_lw_t1(struct pf_lw *s) { u32 d = pf_now() - s->t, w = *pf_wait - s->w; pf_cyc[s->q] += d > w ? d - w : 0u; }
static inline __attribute__((always_inline)) u32 pf_lw_enter(u32 q, u32 mask, u32 *w)
{
    u32 k = pf_cnt[q]++;
    return (k & mask) ? 0u : pf_lw_t0(w);
}
static inline __attribute__((always_inline)) void pf_lw_leave(struct pf_lw *s)
{
    if (s->t) pf_lw_t1(s);
}
#define PF_LEAFW_(q, mask, n) PF_CHK(q); struct pf_lw PF_CAT(pf_lw_, n) __attribute__((cleanup(pf_lw_leave))) = { 0u, 0u, PQ_##q }; \
    PF_CAT(pf_lw_, n).t = PF_ON(q) ? pf_lw_enter(PQ_##q, (mask), &PF_CAT(pf_lw_, n).w) : 0u
#define PF_LEAFW(q, mask) PF_LEAFW_(q, mask, __COUNTER__)

/* PF_THUNK(name, idx, target): the stub of a stock call site (a CALL rel32 re-pointed at it; the bracket thunks pf_pre / pf_post of src/pf.c book the net cycles to
 * pf_cyc[idx]; idx is the NUMBER of the quantity (the PFI_ constants of pf.c, a static assert ties them to PQ_*: an asm string cannot read an enumerator)).
 * PF_ASM_TSC / PF_ASM_RPT are the two asm template pieces a thunk needs (the stamp, and TELEM's slow-down region point before it): no other file spells rdtsc. */
#define PF_STR_(x) #x
#define PF_STR(x)  PF_STR_(x)
#define PF_ASM_TSC "    rdtsc\n"
#ifdef TELEM
#define PF_ASM_RPT "    call *slw_fn\n"
#else
#define PF_ASM_RPT ""
#endif
#define PF_THUNK(name, idx, target) \
    __asm__(".text\n.globl " #name "\n" #name ":\n    pushl $" PF_STR(idx) "\n    call pf_pre\n    call " #target "\n    pushl $" PF_STR(idx) "\n    jmp pf_post\n")

/* ---- moved from helpers.h (#326), text unchanged; the old names stay (compatibility): rdtsc32 (above), HL_*, dev_* / DEV_*, rt_tsc, GPU_WAIT, S291_* ------------------- */
/* #315: HOT-LOOP PROFILE of the culler and the GEAA passes. HLPROF (the H720_HL=1 build of telem / study) only: every macro below is empty otherwise (0 bytes).
 * HL_SCOPE(id) opens an EXCLUSIVE region (a stack: the time, and the two P6 counters, between two switches go to the region on top; a child pauses its parent),
 * with the raw TSC and RDPMC 0 / 1 (native time, no slow-down point). The events on the counters rotate per frame (src/dev/hl315.c). Off (hl_on 0): one load and a branch.
 * HL_DEV is the dev ledger itself: dev_begin opens it, dev_end closes it, so the ledger (cli, rdtsc, the telemetry counters inside DEV_SCOPE / DEV_WORK)
 * is a region of its own and no culler / GEAA region contains it.
 * HL_GATE(g) decides once per call of a hot function whether its nested HL_SCOPE_G(id, g) leaf scopes measure (every (hl_gmask[g] + 1)-th call: the leaf then
 * costs ~1/8 of the scope overhead; the host scales the leaf by calls / sampled calls and takes the same time out of the parent). */
#ifdef HLPROF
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
#ifdef HLPROF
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
#ifdef HLPROF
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
#ifdef HLPROF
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
    dev_overhead_us = pf_to_us(dt);                    /* (the one measured rate: D-arch-94) */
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
static inline __attribute__((always_inline)) u32 rt_tsc(void) { return pf_clk(); }   /* (the old name) */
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

/* ---- the P6 counter lease (#426 S4a; D-arch-86): PMC0 / PMC1 have ONE owner at a time. TELEM only (every counter user is a dev build); release / playtest: constant 0, no bytes. ---------------------------- */
#ifdef TELEM
#define PMO_NONE  0u
#define PMO_BOOT  1u
#define PMO_SEAM  2u
#define PMO_S291  3u
#define PMO_HL315 4u
#define PMC_SEL_BOOT0 0x00430024u   /* EvtSel0: L2_LINES_IN, USR | OS | EN (EN in sel0 enables both counters) */
#define PMC_SEL_BOOT1 0x00030060u   /* EvtSel1: BUS_REQ_OUTSTANDING, USR | OS */
struct pf_pmc {                     /* 64 B (`peek pf_pmc 64`) */
    u32 own, gen;                   /* the holder (PMO_*); bumped at every event change */
    u32 ev0, ev1;                   /* the EvtSel values written last */
    u32 rd0, rd1;                   /* the EvtSel values read back after the write */
    u32 ref, nref;                  /* gen at the last burn-point read; acquires refused */
    u32 seen[6];                    /* found at boot: EvtSel0, EvtSel1, PMC0, PMC1, TSC lo, TSC hi (a cold boot reads 0 / 0 / small / small TSC) */
    u32 brd0, brd1;                 /* the counters at the last burn-point read */
};
extern struct pf_pmc pf_pmc;
extern u8 pf_pmc_ok;                /* 1 once the boot pair is programmed */
void pf_pmc_boot(void);
u32 pf_pmc_acquire(u32 owner, u32 ev0, u32 ev1);   /* 1 = granted (holder is BOOT or the caller); a refusal writes nothing */
void pf_pmc_release(u32 owner);
u32 pf_pmc_rd(u32 i);
u32 pf_tsc(void);                   /* asm entry for the frozen asm: rdtsc; ret (EDX:EAX) */
unsigned long long pf_tl_pmc(void);                /* EDX:EAX = the PMC0 : PMC1 deltas since the last call; 0 : 0 when the owner is not BOOT or the event changed */
#else
#define pf_pmc_ok 0u
static inline u32 pf_pmc_acquire(u32 owner, u32 ev0, u32 ev1) { (void)owner; (void)ev0; (void)ev1; return 0u; }
static inline void pf_pmc_release(u32 owner) { (void)owner; }
#endif

#endif
