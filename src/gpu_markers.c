/* gpu_markers.c - GPU phase markers, frame readback, and GPU clock calibration.
 *
 * Migrated from src/asm/49_gpu_markers.asm (#55, pure ASM->C port).
 * Included into the src/occ.c single translation unit inside #pragma GCC optimize("Os").
 *
 * Uses pf_now() from src/pf.h for all 6 cycle-counter reads previously in
 * 49_gpu_markers.asm, allowing src/asm/49_gpu_markers.asm to be removed from
 * tools/h7/data/meter_exceptions.tsv.
 *
 * All ASM-owned globals, equates, and D3D/overlay thunks are bridged through
 * struct gm_ctx populated statically by 49_gpu_markers.asm (zero fragile extern
 * links to ASM-only labels).
 *
 * Calling safety: callers in 49_gpu_markers.asm preserve GPRs via pushad/popad
 * and do NOT save XMM/MMX state around these hooks (except pf_gpu_busy, which
 * keeps its own occ_xsave/occ_xrest wrapper in ASM), so every entry point uses
 * target("no-sse,no-mmx") on __i386__.
 */

#ifndef GM_ATTR
#if defined(__i386__)
#define GM_ATTR __attribute__((target("no-sse,no-mmx")))
#else
#define GM_ATTR
#endif
#endif

/* 64-bit unsigned multiply then divide by u32, matching ASM `mul ecx; cmp edx, d; jae`.
 * Returns 0 on overflow if ok != 0 (and sets *ok = 0), or ~0u if ok == 0. */
static inline u32 gm_muldiv_u32(u32 a, u32 b, u32 d, u32 *ok)
{
#if defined(__i386__)
    u32 lo, hi;
    __asm__("mull %2" : "=a"(lo), "=d"(hi) : "r"(b), "a"(a));
    if (hi >= d) {
        if (ok) *ok = 0u;
        return ~0u;
    }
    __asm__("divl %2" : "=a"(lo), "=d"(hi) : "r"(d), "a"(lo), "d"(hi));
    if (ok) *ok = 1u;
    return lo;
#else
    u64 prod = (u64)a * (u64)b;
    if ((u32)(prod >> 32) >= d) {
        if (ok) *ok = 0u;
        return ~0u;
    }
    if (ok) *ok = 1u;
    return (u32)(prod / (u64)d);
#endif
}

static inline u32 gm_ovlap(u32 start, u32 end, u32 base, s32 p_lo, s32 p_hi)
{
    s32 a = (s32)(start - base);
    s32 b = (s32)(end - base);
    if (a < p_lo) a = p_lo;
    if (b > p_hi) b = p_hi;
    return (b > a) ? (u32)(b - a) : 0u;
}

/* Bridge table populated statically in src/asm/49_gpu_markers.asm.
 * Field order is ABI-locked with gm_ctx in 49_gpu_markers.asm (111 x u32 = 0x1BC B). */
struct gm_ctx {
    /* Constants / equates */
    u32 d3d_dev;                          /* 0x000: D3D_DEV */
    u32 gm_n;                             /* 0x004: GM_N */
    u32 gm_ph;                            /* 0x008: GM_PH */
    u32 gm_slot0;                         /* 0x00C: GM_SLOT0 */
    u32 ovl_slot0;                        /* 0x010: OVL_SLOT0 */
    u32 hy_slot0;                         /* 0x014: HY_SLOT0 */
    u32 pp_slot0;                         /* 0x018: PP_SLOT0 */
    u32 lm_slot0;                         /* 0x01C: LM_SLOT0 */
    u32 gm_wb;                            /* 0x020: GM_WB */
    u32 gm_sky;                           /* 0x024: GM_SKY */
    u32 gm_lgt;                           /* 0x028: GM_LGT */
    u32 gm_scopea;                        /* 0x02C: GM_SCOPEA */
    u32 gm_scopeb;                        /* 0x030: GM_SCOPEB */
    u32 gm_present;                       /* 0x034: GM_PRESENT */
    u32 gor_mark;                         /* 0x038: GOR_MARK */

    /* Byte flags & per-set issued arrays */
    u8 *set_pstats;                       /* 0x03C */
    u8 *g_gmark;                          /* 0x040 */
    u8 *g_gm_cheap;                       /* 0x044 */
    u8 *g_gm_kick;                        /* 0x048 */
    u8 *g_ovl_iss;                        /* 0x04C */
    u8 *g_hy_iss;                         /* 0x050 */
    u8 *hy_open;                          /* 0x054 */
    u8 *g_pp_iss;                         /* 0x058 */
    u8 *g_lm_iss;                         /* 0x05C */

    /* Local marker/calibration state in 49_gpu_markers.asm */
    u32 *hy_c0;                           /* 0x060 */
    u32 *hy_w0;                           /* 0x064 */
    u32 *g_lm_tsc;                        /* 0x068 */
    u32 *g_hy_ts0;                        /* 0x06C */
    u32 *g_hy_te;                         /* 0x070 */
    u32 *g_lm_ts;                         /* 0x074 */
    u32 *gm_sets;                         /* 0x078 */
    u32 *g_gm_sel;                        /* 0x07C */
    u32 *g_gm_set;                        /* 0x080 */
    u32 *g_gm_mask;                       /* 0x084 */
    u32 *gt_issued;                       /* 0x088 */
    u32 *gt_ts;                           /* 0x08C */
    u32 *gt_cnt;                          /* 0x090 */
    u32 *gt_tpu;                          /* 0x094 */
    u32 *g_wait_run;                      /* 0x098 */
    u32 *g_gt_frames;                     /* 0x09C */
    u32 *g_gt_prev;                       /* 0x0A0 */
    u32 *g_gt_cprev;                      /* 0x0A4 */
    u32 *g_gcal;                          /* 0x0A8 */
    u32 *gcal_c;                          /* 0x0AC */
    u32 *gcal_g;                          /* 0x0B0 */

    /* External ASM-owned globals & BSS */
    u32 *g_gm_t0;                         /* 0x0B4 */
    u32 *g_gm_cyc;                        /* 0x0B8 */
    u32 *g_gm_tsc;                        /* 0x0BC */
    u32 *g_gm_wts;                        /* 0x0C0 */
    u32 *gt_tsa;                          /* 0x0C4 */
    u32 *gt_tsc;                          /* 0x0C8 */
    u32 *gt_wts;                          /* 0x0CC */
    u32 *g_tsc_per_us;                    /* 0x0D0 */
    u32 *g_xs_upsc;                       /* 0x0D4 */
    u32 *g_xs_cull;                       /* 0x0D8 */
    u32 *g_lm_us;                         /* 0x0DC */
    u32 *g_gpu_fr_us;                     /* 0x0E0 */
    u32 *g_clr_n;                         /* 0x0E4 */
    u32 *g_clr_skip;                      /* 0x0E8 */
    u32 *g_clr_last_n;                    /* 0x0EC */
    u32 *g_clr_last_s;                    /* 0x0F0 */
    u32 *g_lsc_sc;                        /* 0x0F4 */
    u32 *g_lsc_cov;                       /* 0x0F8 */
    u32 *g_lsc_calls;                     /* 0x0FC */
    u32 *g_lsc_cone;                      /* 0x100 */
    u32 *g_lsc_last_n;                    /* 0x104 */
    u32 *g_lsc_last_c;                    /* 0x108 */
    u32 *g_lsc_last_k;                    /* 0x10C */
    u32 *g_lgt_tn;                        /* 0x110 */
    u32 *g_lgt_tc;                        /* 0x114 */
    u32 *g_lgt_skipd;                     /* 0x118 */
    u32 *g_lgt_tcyc;                      /* 0x11C */
    u32 *g_lgt_multi;                     /* 0x120 */
    u32 *g_lgt_near;                      /* 0x124 */
    u32 *g_lgt_last_t;                    /* 0x128 */
    u32 *g_lgt_last_k;                    /* 0x12C */
    u32 *g_lgt_last_us;                   /* 0x130 */
    u32 *g_lgt_last_m;                    /* 0x134 */
    u32 *g_lgt_last_n;                    /* 0x138 */

    /* C globals exported with OCC_ prefix */
    u32 *pf_u_mk;                         /* 0x14C: OCC_pf_u_mk */
    u32 *pf_u_upsc;                       /* 0x150: OCC_pf_u_upsc */
    u32 *pf_s_ovlg;                       /* 0x154: OCC_pf_s_ovlg */
    u32 *pf_p_ovlg;                       /* 0x158: OCC_pf_p_ovlg */
    u32 *pf_s_span;                       /* 0x15C: OCC_pf_s_span */
    u32 *pf_s_busy;                       /* 0x160: OCC_pf_s_busy */
    u32 *pf_p_busy;                       /* 0x164: OCC_pf_p_busy */
    u32 *pf_s_per;                        /* 0x168: OCC_pf_s_per */
    u32 *pf_p_per;                        /* 0x16C: OCC_pf_p_per */
    u32 *pf_gph_us;                       /* 0x170: OCC_pf_gph_us */
    u32 *pf_gph_cpu;                      /* 0x174: OCC_pf_gph_cpu */
    u32 *pf_ovl_us;                       /* 0x178: OCC_pf_ovl_us */
    u32 *pf_hy_us;                        /* 0x17C: OCC_pf_hy_us */
    u32 *pf_pp_us;                        /* 0x180: OCC_pf_pp_us */
    u32 *pf_lm_ok;                        /* 0x184: OCC_pf_lm_ok */
    u32 *pf_lm_g;                         /* 0x188: OCC_pf_lm_g */
    u32 *pf_lm_c;                         /* 0x18C: OCC_pf_lm_c */
    u32 *pf_ph;                           /* OCC_pf_ph */
    u32 *pf_gm_g;                         /* OCC_pf_gm_g */
    u32 *pf_gm_c;                         /* OCC_pf_gm_c */
    u32 *pf_gpu_busy_last;                /* OCC_pf_gpu_busy_last */
    u32 *pf_gpu_span_last;                /* OCC_pf_gpu_span_last */
    u32 *pf_gpu_meas;                     /* OCC_pf_gpu_meas */
    u32 *gown_ck;                         /* OCC_gown_ck */

    /* Thin ASM/D3D callbacks */
    void (*end_begin_vis)(u32 slot);
    u32  (*gown_stamp)(u32 slot, u32 r);
    void (*kickoff)(void);
    void (*ld_frame)(void);
    u32  (*get_vis_res)(u32 slot, u32 *cnt, u32 *ts);
    void (*pf_gpu_busy)(void);
};

#if defined(__i386__)
_Static_assert(sizeof(struct gm_ctx) == 0x1B4, "gm_ctx ABI size mismatch");
#endif

/* Set once by kernel_init (10_core_hooks.asm) so C callers (gpu_hybrid.c) invoke hy_gmark_c directly. */
const struct gm_ctx *g_gm_ctx;

static inline u32 gm_xchg_zero(u32 *p)
{
    u32 v = *p;
    *p = 0u;
    return v;
}

/* Multi-window pre-window GPU time, real D3D_PRESENT flip wait (#1171), and late-sky / object-shadow / GEAA splits (#1455):
 * - GM_WB0_SLOT0   (0x454..0x456): FIRST GM_WB of each frame (keeps Window 1 out of FLIP).
 * - GM_FL0_SLOT0   (0x458..0x45A): right BEFORE D3D_PRESENT so FLIP = pp_ts - fl0_ts.
 * - GM_LSKY_SLOT0  (0x45C..0x45E): right BEFORE late_sky_draw so [lsky_ts..GM_FLR] books to GM_SKY.
 * - GM_OSH_SLOT0   (0x460..0x462): right BEFORE 0x5B710 object shadows so [GM_FLR..osh_ts] = pure FLR and [osh_ts..GM_LGT] = SHD.
 * - GM_GEAA0_SLOT0 (0x464..0x466): right BEFORE seam_post so [GM_POST..geaa0_ts] = pure SUN (0x606B0).
 * - GM_GEAA1_SLOT0 (0x467..0x469): right AFTER seam_post so [geaa0_ts..geaa1_ts] = pure GEAA and [geaa1_ts..GM_SCOPEA] -> HUD. */
#define GM_WB0_SLOT0    0x454u
#define GM_FL0_SLOT0    0x458u
#define GM_LSKY_SLOT0   0x45Cu
#define GM_OSH_SLOT0    0x460u
#define GM_GEAA0_SLOT0  0x464u
#define GM_GEAA1_SLOT0  0x467u
#define GM_BSP1_IDX     4u
#define GM_FLR_IDX      5u
#define GM_LGT_IDX      6u
#define GM_POST_IDX     22u
#define GM_SCOPEA_IDX   23u
#define GM_HUD_IDX      24u
#define GM_OSH_GPH_IDX  28u
#define GM_GEAA_GPH_IDX 29u
#ifndef GM_PTIMER
#define GM_PTIMER    (*(volatile const u32 *)0xFD009400u)
#endif
#ifndef GM_IN_DRAW
#define GM_IN_DRAW(c) ((*(volatile const u8 *)(uintptr_t)((c)->d3d_dev + 0xDu) & 8u) != 0u)
#endif
static u8 gm_wb0_iss[3], gm_wb_cnt[3], gm_fl0_iss[3], gm_lsky_iss[3], gm_osh_iss[3], gm_geaa_iss[3];
static u32 gm_wb_pt[3], gm_prev_pp_ts;
static u32 gm_lsky_tsc[3], gm_lsky_wts[3], gm_osh_tsc[3], gm_osh_wts[3];
static u32 gm_geaa_tsc[3][2], gm_geaa_wts[3][2];
static const struct gm_ctx *gm_ctx_cur;   /* #1455: cached gm_ctx so C callers (late_sky_draw) need no ASM trampoline */
#ifdef TELEM
u32 tl_dc_phase;                          /* #1455: draw-call counter phase (62_telem.asm equ OCC_tl_dc_phase) */
#endif

/* Calibrated GPU ns -> us. Returns 0xFFFFFFFF on overflow. */
u32 GM_ATTR gns_us_c(const struct gm_ctx *c, u32 ns)
{
    return gm_muldiv_u32(ns, *c->g_gcal, 1024000u, 0);
}

/* GPU clock calibration over 2 s windows. */
void GM_ATTR gcal_feed_c(const struct gm_ctx *c, u32 gpu_ns, u32 cpu_tsc)
{
    u32 tpu, cpu_us, gpu_us, ok, ratio;
    if (gpu_ns >= 1000000000u)
        return;
    tpu = *c->g_tsc_per_us;
    if (tpu == 0u)
        return;
    cpu_us = cpu_tsc / tpu;
    if (cpu_us >= 1000000u)
        return;
    gpu_us = gpu_ns / 1000u;
    if (gpu_us == 0u)
        return;
    *c->gcal_c += cpu_us;
    *c->gcal_g += gpu_us;
    if (*c->gcal_c < 2000000u)
        return;
    ratio = gm_muldiv_u32(*c->gcal_c, 1024u, *c->gcal_g, &ok);
    if (ok && ratio >= 512u && ratio <= 4096u)
        *c->g_gcal = ratio;
    *c->gcal_c = 0u;
    *c->gcal_g = 0u;
}

void GM_ATTR ovl_gmark_c(const struct gm_ctx *c)
{
    u32 set;
    if (*c->set_pstats == 0u)
        return;
    set = *c->g_gm_set;
    if ((c->g_gm_mask[set] & (1u << c->gm_present)) == 0u)
        return;
    c->g_ovl_iss[set] = 1u;
    c->end_begin_vis(set + c->ovl_slot0);
}

void GM_ATTR hy_gmark_c(const struct gm_ctx *c, u32 is_end)
{
    u32 set, slot;
    if (*c->g_gmark == 0u)
        return;
    set = *c->g_gm_set;
    slot = set * 2u + is_end + c->hy_slot0;
    c->g_hy_iss[set] |= 1u;
    if (*c->set_pstats != 0u) {
        if (is_end == 0u) {
            *c->hy_c0 = pf_now();
            *c->hy_w0 = *c->g_wait_run;
            *c->hy_open = 1u;
        } else if (*c->hy_open != 0u) {
            u32 dt, dw;
            *c->hy_open = 0u;
            dt = pf_now() - *c->hy_c0;
            dw = *c->g_wait_run - *c->hy_w0;
            if (dw > dt)
                dw = dt;
            dt -= dw;
            *c->g_xs_upsc += dt;
            *c->g_wait_run += dt;
        }
    }
    c->end_begin_vis(slot);
}

void GM_ATTR fl0_gmark_c(const struct gm_ctx *c)
{
    u32 set;
    if (*c->g_gmark == 0u)
        return;
    set = *c->g_gm_set;
    if ((c->g_gm_mask[set] & (1u << c->gm_present)) == 0u)
        return;
    gm_fl0_iss[set] = 1u;
    c->end_begin_vis(GM_FL0_SLOT0 + set);
}

void GM_ATTR pp_gmark_c(const struct gm_ctx *c)
{
    u32 set;
    if (*c->g_gmark == 0u)
        return;
    set = *c->g_gm_set;
    if ((c->g_gm_mask[set] & (1u << c->gm_present)) == 0u)
        return;
    c->g_pp_iss[set] = 1u;
    c->end_begin_vis(set + c->pp_slot0);
}

void GM_ATTR lm_gmark_c(const struct gm_ctx *c)
{
    u32 set;
    if (*c->g_gmark == 0u)
        return;
    set = *c->g_gm_set;
    if ((c->g_gm_mask[set] & (1u << c->gm_wb)) == 0u)
        return;
    if (c->g_lm_iss[set] != 0u)
        return;
    c->g_lm_iss[set] = 1u;
    c->g_lm_tsc[set] = pf_now();
    c->end_begin_vis(set + c->lm_slot0);
}

static void GM_ATTR __attribute__((noinline)) gm_emit_slot(const struct gm_ctx *c, u32 slot)
{
    if (*c->g_gm_cheap != 0u) {
        if (c->gown_stamp(slot, c->gor_mark) != 0u && *c->g_gm_kick != 0u)
            c->kickoff();
    } else {
        c->end_begin_vis(slot);
    }
}

static void GM_ATTR __attribute__((noinline)) gm_stamp_aux(
    const struct gm_ctx *c, u32 min_gm, u32 req, u32 slot, u8 *iss, u8 clr_mask, u8 set_bit, u32 *tsc, u32 *wts)
{
    if (*c->g_gmark < min_gm)
        return; /* #1455: lsky at g_gmark>=1 (1 report, 0 kickoff); osh/geaa at g_gmark>=2 */
    if ((c->gm_sets[*c->g_gm_sel] & req) != req)
        return;
    if (GM_IN_DRAW(c)) {
        *iss &= clr_mask;
        c->gown_ck[9]++; /* GOK_REFUSED */
        return;
    }
    *iss = (u8)((*iss & clr_mask) | set_bit);
    *tsc = pf_now();
    *wts = *c->g_wait_run;
    if (*c->g_gm_cheap != 0u)
        c->gown_stamp(slot, c->gor_mark); /* mid-frame aux stamp: match GM_WB0_SLOT0, no extra kickoff() */
    else
        c->end_begin_vis(slot);
}

static inline u32 GM_ATTR gm_span_net_us(
    const struct gm_ctx *c, u32 wb_ts, u32 gm_pres, u32 t0, u32 t1)
{
    s32 p_lo = (s32)(t0 - wb_ts);
    s32 p_hi = (s32)(t1 - wb_ts);
    u32 span_ns = t1 - t0;
    u32 sub_ns = 0u;
    if (*c->pf_hy_us != 0u)
        sub_ns += gm_ovlap(c->g_hy_ts0[0], *c->g_hy_te, wb_ts, p_lo, p_hi);
    if (gspan_cull_us != 0u)
        sub_ns += gm_ovlap(gspan_cull_t0, gspan_cull_t1, wb_ts, p_lo, p_hi);
    if (*c->g_lm_us != 0u)
        sub_ns += gm_ovlap(*c->g_lm_ts, c->gt_tsa[gm_pres], wb_ts, p_lo, p_hi);
    return gns_us_c(c, span_ns > sub_ns ? (span_ns - sub_ns) : 0u);
}

static inline u32 GM_ATTR gm_net_cpu_us(u32 c0, u32 c1, u32 w0, u32 w1, u32 tpu)
{
    u32 dt = c1 - c0;
    u32 dw = w1 - w0;
    if (dw > dt)
        dw = dt;
    return (dt - dw) / tpu;
}

static void GM_ATTR gm_mark_one(const struct gm_ctx *c, u32 marker, u32 set)
{
    u32 idx, slot;
    if ((c->gm_sets[*c->g_gm_sel] & (1u << marker)) == 0u)
        return;
    c->g_gm_mask[set] |= (1u << marker);
    idx = set * c->gm_n + marker;
    c->g_gm_tsc[idx] = pf_now();
    c->g_gm_wts[idx] = *c->g_wait_run;
    if (marker == c->gm_wb)
        gm_wb_pt[set] = GM_PTIMER;
    slot = idx + c->gm_slot0;
    /* gpu_own.c rule R1: never issue a report inside a D3D draw (dev+0xC & 0x800). */
    if (GM_IN_DRAW(c)) {
        c->g_gm_mask[set] &= ~(1u << marker);
        c->gown_ck[9]++; /* GOK_REFUSED */
        return;
    }
    gm_emit_slot(c, slot);
}

#ifdef TELEM
/* #1058: sub-split render-submission CPU REST across GM_OBJ / GM_BSP1 / GM_LIT / GM_WLDN / GM_FX
 * on every frame (even when set_pstats == 0), net of GPU waits and separately-bucketed CULL/SEAM. */
static u32 gm_sub_mk = 0xFFu;
static u32 gm_sub_tsc, gm_sub_wait, gm_sub_excl;

static inline void GM_ATTR gm_sub_step(const struct gm_ctx *c, u32 marker)
{
    u32 now = pf_now();
    u32 wait = *c->g_wait_run;
    u32 excl = pf_sub_excl_cyc();
    if (gm_sub_mk != 0xFFu) {
        u32 de = (excl >= gm_sub_excl) ? (excl - gm_sub_excl) : 0u;
        h7_prof_sub_record(&pf_sub, gm_sub_mk, now - gm_sub_tsc, wait - gm_sub_wait, de);
    }
    gm_sub_tsc = now;
    gm_sub_wait = wait;
    gm_sub_excl = excl;
    gm_sub_mk = (marker == c->gm_present) ? 0xFFu : marker;
}
#endif

/* #1455: stamp before late_sky_draw (between GM_BSP1 and GM_FLR) so gpu_frame_c
 * moves [lsky_ts..GM_FLR] GPU + CPU time out of GM_BSP1 and into GM_SKY (SKY). */
void GM_ATTR lsky_gmark_c(const struct gm_ctx *c)
{
    u32 set = *c->g_gm_set;
#ifdef TELEM
    tl_dc_phase = c->gm_sky;
    if (*c->g_gmark > 1u)
        gm_sub_step(c, c->gm_sky);
#endif
    gm_stamp_aux(c, 1u, (1u << c->gm_sky) | (1u << GM_BSP1_IDX) | (1u << GM_FLR_IDX),
                 GM_LSKY_SLOT0 + set, &gm_lsky_iss[set], 0u, 1u,
                 &gm_lsky_tsc[set], &gm_lsky_wts[set]);
}

void GM_ATTR lsky_gmark_now(void)
{
    if (gm_ctx_cur)
        lsky_gmark_c(gm_ctx_cur);
}

/* #1455: stamp after 0x060560 flares and strictly before 0x05B710 object shadows (between GM_FLR and GM_LGT)
 * so gpu_frame_c splits [GM_FLR..osh_ts] -> pure FLR and [osh_ts..GM_LGT] -> SHD (PF_GPH_OSH / PQ_SHD_GPU). */
void GM_ATTR osh_gmark_c(const struct gm_ctx *c)
{
    u32 set = *c->g_gm_set;
    gm_stamp_aux(c, 1u, (1u << GM_FLR_IDX) | (1u << GM_LGT_IDX),
                 GM_OSH_SLOT0 + set, &gm_osh_iss[set], 0u, 1u,
                 &gm_osh_tsc[set], &gm_osh_wts[set]);
}

void GM_ATTR osh_gmark_now(void)
{
    if (gm_ctx_cur)
        osh_gmark_c(gm_ctx_cur);
}

/* #1455: bracket seam_post (GEAA) with GM_GEAA0_SLOT0 (is_end=0) and GM_GEAA1_SLOT0 (is_end=1)
 * between GM_POST (0x606B0 sun glow) and GM_SCOPEA (0x6C460) so SUN measures 0x606B0 only,
 * GEAA measures seam_post only (never absorbing HUD/UI when GM_SCOPEA is skipped), and any
 * post-GEAA residual before GM_SCOPEA books to HUD. */
void GM_ATTR geaa_gmark_c(const struct gm_ctx *c, u32 is_end)
{
    u32 set = *c->g_gm_set;
    u32 idx = is_end ? 1u : 0u;
    gm_stamp_aux(c, 1u, (1u << GM_POST_IDX) | (1u << GM_SCOPEA_IDX),
                 (idx ? GM_GEAA1_SLOT0 : GM_GEAA0_SLOT0) + set,
                 &gm_geaa_iss[set], idx ? (u8)~2u : 0u, idx ? 2u : 1u,
                 &gm_geaa_tsc[set][idx], &gm_geaa_wts[set][idx]);
}

void GM_ATTR geaa_gmark_now(u32 is_end)
{
    if (gm_ctx_cur)
        geaa_gmark_c(gm_ctx_cur, is_end);
}

#ifndef H7_GM_HOSTTEST
extern u8 g_seam_on;
extern void fa_s_seam(u32 W, u32 H, u32 gcal, u32 vis);
#ifdef TELEM
extern u32 burst_hook;
extern void burst_post(u32 W, u32 H, u32 gcal);
#endif

/* #1455: C replacement for 40_gpu_timing.asm gm_post.after.
 * Runs 0x0606B0 sun glow, then brackets GEAA (fa_s_seam -> seam_post) with GM_GEAA0/GM_GEAA1,
 * then runs TELEM burst_post last so burst captures GEAA's output without charging GEAA's span. */
void GM_ATTR gm_post_entry(void)
{
    u32 gcal;
    ((void (*)(void))0x000606B0u)();
    if (g_seam_on != 0u) {
        gcal = gm_ctx_cur ? *gm_ctx_cur->g_gcal : 1024u;
        geaa_gmark_now(0u);
        fa_s_seam((u32)g_res_W, (u32)g_res_H, gcal, gm_seam_vis_c());
        geaa_gmark_now(1u);
    }
#ifdef TELEM
    if (burst_hook != 0u) {
        gcal = gm_ctx_cur ? *gm_ctx_cur->g_gcal : 1024u;
        burst_post((u32)g_res_W, (u32)g_res_H, gcal);
    }
#endif
}
#endif

void GM_ATTR gpu_mark_c(const struct gm_ctx *c, u32 marker)
{
    u32 t0, set;
    gm_ctx_cur = c;
#ifdef TELEM
    tl_dc_phase = marker;
    gm_sub_step(c, marker);
#endif
    if (*c->g_gmark == 0u)
        return;
    t0 = pf_now();
    *c->g_gm_t0 = t0;
    set = *c->g_gm_set;
    if (marker == c->gm_wb) {
        gm_lsky_iss[set] = 0u; /* #1455: reset per-window so a later window without late sky never reuses Window 0's stamp */
        gm_osh_iss[set] = 0u;  /* #1455: reset per-window so a later window without shadows never reuses Window 0's stamp */
        gm_geaa_iss[set] = 0u; /* #1455: reset per-window so a later window without GEAA never reuses Window 0's stamp */
        if (gm_wb_cnt[set] == 0u &&
            (c->gm_sets[*c->g_gm_sel] & (1u << c->gm_wb)) != 0u &&
            !GM_IN_DRAW(c)) {
            gm_wb0_iss[set] = 1u;
            if (*c->g_gm_cheap != 0u)
                c->gown_stamp(GM_WB0_SLOT0 + set, c->gor_mark);
            else
                c->end_begin_vis(GM_WB0_SLOT0 + set);
        }
        if (gm_wb_cnt[set] < 255u) gm_wb_cnt[set]++;
    }
    if (marker == c->gm_present &&
        (c->g_gm_mask[set] & (1u << c->gm_scopea)) == 0u) {
        gm_mark_one(c, c->gm_scopea, set);
        gm_mark_one(c, c->gm_scopeb, set);
    }
    gm_mark_one(c, marker, set);
    *c->g_gm_cyc += pf_now() - t0;
}

void GM_ATTR gpu_frame_c(const struct gm_ctx *c)
{
    u32 tn, tc, tpu, set, issued, base, i, us;
    u32 gm_n = c->gm_n;
    u32 gm_ph = c->gm_ph;
    u32 gm_pres = c->gm_present;

    c->ld_frame();

    /* Clear stats (always) */
    *c->g_clr_last_n = *c->g_clr_n;
    *c->g_clr_last_s = *c->g_clr_skip;
    *c->g_clr_n = 0u;
    *c->g_clr_skip = 0u;

    /* Light scissor stats */
    *c->g_lsc_last_n = gm_xchg_zero(c->g_lsc_sc);
    *c->g_lsc_last_c = gm_xchg_zero(c->g_lsc_cov);
    *c->g_lsc_calls = 0u;
    *c->g_lsc_last_k = gm_xchg_zero(c->g_lsc_cone);

    /* Light triangle clip stats */
    tn = gm_xchg_zero(c->g_lgt_tn);
    tc = gm_xchg_zero(c->g_lgt_tc);
    *c->g_lgt_last_t = tn ? (tc / tn) : 0xFFFFFFFFu;
    *c->g_lgt_last_k = gm_xchg_zero(c->g_lgt_skipd);
    tpu = *c->g_tsc_per_us;
    *c->g_lgt_last_us = tpu ? (gm_xchg_zero(c->g_lgt_tcyc) / tpu) : gm_xchg_zero(c->g_lgt_tcyc);
    *c->g_lgt_last_m = gm_xchg_zero(c->g_lgt_multi);
    *c->g_lgt_last_n = gm_xchg_zero(c->g_lgt_near);

    /* Marker CPU cost per frame (MK) */
    tpu = *c->g_tsc_per_us;
    *c->pf_u_mk = tpu ? (gm_xchg_zero(c->g_gm_cyc) / tpu) : gm_xchg_zero(c->g_gm_cyc);

    if (*c->g_gmark == 0u)
        return;

    (*c->g_gt_frames)++;
    set = *c->g_gm_set + 1u;
    if (set >= 3u)
        set = 0u;
    *c->g_gm_set = set;

    issued = c->g_gm_mask[set];
    *c->gt_issued = issued;
    if ((issued & (1u << gm_pres)) == 0u ||
        (issued & ((1u << c->gm_wb) | (1u << c->gm_sky))) == 0u) {
        gm_prev_pp_ts = 0u;
        goto clr;
    }

    base = set * gm_n;
    for (i = 0u; i < gm_n; i++) {
        if ((issued & (1u << i)) == 0u)
            continue;
        if (c->get_vis_res(base + i + c->gm_slot0, c->gt_cnt, c->gt_ts) != 0u) {
            gm_prev_pp_ts = 0u;
            goto clr; /* not written yet: skip this set */
        }
        c->gt_tsa[i] = c->gt_ts[0];
        c->gt_tsc[i] = c->g_gm_tsc[base + i];
        c->gt_wts[i] = c->g_gm_wts[base + i];
    }

    /* Pre-window GPU time (mirror / earlier split-screen windows) + inter-frame GPU gap */
    {
        u32 wb0_ts = c->gt_tsa[0];
        pf_prewin_us = 0u;
        pf_inter_us = 0u;
        if (gm_wb0_iss[set] != 0u) {
            gm_wb0_iss[set] = 0u;
            if (c->get_vis_res(GM_WB0_SLOT0 + set, c->gt_cnt, c->gt_ts) == 0u) {
                wb0_ts = c->gt_ts[0];
                if (gm_wb_cnt[set] > 1u) {
                    u32 pw = gns_us_c(c, c->gt_tsa[0] - wb0_ts);
                    if (pw > 50u && pw < 200000u)
                        pf_prewin_us = pw;
                }
            }
        }
        if (gm_prev_pp_ts != 0u && (s32)(wb0_ts - gm_prev_pp_ts) > 0) {
            u32 ig = gns_us_c(c, wb0_ts - gm_prev_pp_ts);
            if (ig < 200000u) pf_inter_us = ig;
        }
    }

    /* Overlay GPU time */
    *c->pf_ovl_us = 0u;
    if (c->g_ovl_iss[set] != 0u) {
        c->g_ovl_iss[set] = 0u;
        if (c->get_vis_res(set + c->ovl_slot0, c->gt_cnt, c->gt_ts) == 0u) {
            us = gns_us_c(c, c->gt_ts[0] - c->gt_tsa[gm_pres]);
            if (us < 200000u) {
                *c->pf_s_ovlg += us;
                (*c->pf_p_ovlg)++;
                *c->pf_ovl_us = us;
            }
        }
    }

    /* Dynamic-resolution upscale GPU time */
    *c->pf_hy_us = 0u;
    if (c->g_hy_iss[set] != 0u) {
        c->g_hy_iss[set] = 0u;
        if (c->get_vis_res(set * 2u + c->hy_slot0, c->gt_cnt, c->g_hy_ts0) == 0u &&
            c->get_vis_res(set * 2u + c->hy_slot0 + 1u, c->gt_cnt, c->gt_ts) == 0u) {
            us = gns_us_c(c, c->gt_ts[0] - c->g_hy_ts0[0]);
            if (us < 200000u) {
                *c->pf_hy_us = us;
                *c->g_hy_te = c->gt_ts[0];
            }
        }
    }

    /* Pre-Present (overlay/upscale/AA) vs real D3D_PRESENT flip wait (#1171) */
    *c->pf_pp_us = 0u;
    pf_flip_us = 0u;
    {
        u32 fl0_ok = 0u, fl0_ts = 0u, pp_ok = 0u, pp_ts = 0u;
        if (gm_fl0_iss[set] != 0u) {
            gm_fl0_iss[set] = 0u;
            if (c->get_vis_res(GM_FL0_SLOT0 + set, c->gt_cnt, c->gt_ts) == 0u) {
                fl0_ok = 1u;
                fl0_ts = c->gt_ts[0];
            }
        }
        if (c->g_pp_iss[set] != 0u) {
            c->g_pp_iss[set] = 0u;
            if (c->get_vis_res(set + c->pp_slot0, c->gt_cnt, c->gt_ts) == 0u) {
                pp_ok = 1u;
                pp_ts = c->gt_ts[0];
            }
        }
        gm_prev_pp_ts = pp_ok ? pp_ts : 0u;
        if (fl0_ok && pp_ok) {
            u32 pre_us = gns_us_c(c, fl0_ts - c->gt_tsa[gm_pres]);
            u32 fl_us = gns_us_c(c, pp_ts - fl0_ts);
            if (pre_us < 200000u) *c->pf_pp_us = pre_us;
            if (fl_us < 200000u) pf_flip_us = fl_us;
        } else if (pp_ok) {
            us = gns_us_c(c, pp_ts - c->gt_tsa[gm_pres]);
            if (us < 200000u) *c->pf_pp_us = us;
        }
    }

    /* Back-fill skipped markers from the next issued marker (PRESENT always issued) */
    *c->g_lm_us = 0u;
    for (s32 k = (s32)gm_n - 2; k >= 0; k--) {
        if ((issued & (1u << (u32)k)) == 0u) {
            c->gt_tsa[k] = c->gt_tsa[k + 1];
            c->gt_tsc[k] = c->gt_tsc[k + 1];
            c->gt_wts[k] = c->gt_wts[k + 1];
        }
    }

    /* Limiter-point GPU/CPU times relative to window begin */
    *c->pf_lm_ok = 0u;
    if (c->g_lm_iss[set] != 0u) {
        c->g_lm_iss[set] = 0u;
        if (c->get_vis_res(set + c->lm_slot0, c->gt_cnt, c->gt_ts) == 0u) {
            us = gns_us_c(c, c->gt_ts[0] - c->gt_tsa[0]);
            if (us < 200000u) {
                *c->pf_lm_g = us;
                {
                    u32 idle_us = gns_us_c(c, c->gt_tsa[gm_pres] - c->gt_ts[0]);
                    if (idle_us < 200000u) {
                        *c->g_lm_us = idle_us;
                        *c->g_lm_ts = c->gt_ts[0];
                    }
                }
                tpu = *c->g_tsc_per_us;
                if (tpu != 0u) {
                    u32 lm_c = (c->g_lm_tsc[set] - c->gt_tsc[0]) / tpu;
                    if (lm_c < 200000u) {
                        *c->pf_lm_c = lm_c;
                        *c->pf_lm_ok = 1u;
                    }
                }
            }
        }
    }

    /* #1455: Read deferred late-sky start stamp (strictly within [GM_BSP1 .. GM_FLR]). */
    u32 lsky_ok = 0u, lsky_ts = 0u, lsky_c0 = 0u, lsky_w0 = 0u;
    if (gm_lsky_iss[set] != 0u) {
        u32 req = (1u << c->gm_sky) | (1u << GM_BSP1_IDX) | (1u << GM_FLR_IDX);
        gm_lsky_iss[set] = 0u;
        if ((issued & req) == req &&
            c->get_vis_res(GM_LSKY_SLOT0 + set, c->gt_cnt, c->gt_ts) == 0u) {
            u32 ts = c->gt_ts[0];
            u32 c0 = gm_lsky_tsc[set];
            if ((s32)(ts - c->gt_tsa[GM_BSP1_IDX]) >= 0 &&
                (s32)(c->gt_tsa[GM_FLR_IDX] - ts) >= 0 &&
                (s32)(c0 - c->gt_tsc[GM_BSP1_IDX]) >= 0 &&
                (s32)(c->gt_tsc[GM_FLR_IDX] - c0) >= 0) {
                lsky_ts = ts;
                lsky_c0 = c0;
                lsky_w0 = gm_lsky_wts[set];
                lsky_ok = 1u;
            }
        }
    }

    /* #1455: Read object-shadow start stamp (strictly within [GM_FLR .. GM_LGT]). */
    u32 osh_ok = 0u, osh_ts = 0u, osh_c0 = 0u, osh_w0 = 0u, osh_gpu_us = 0u;
    if (gm_osh_iss[set] != 0u) {
        u32 req = (1u << GM_FLR_IDX) | (1u << GM_LGT_IDX);
        gm_osh_iss[set] = 0u;
        if ((issued & req) == req &&
            c->get_vis_res(GM_OSH_SLOT0 + set, c->gt_cnt, c->gt_ts) == 0u) {
            u32 ts = c->gt_ts[0];
            u32 c0 = gm_osh_tsc[set];
            if ((s32)(ts - c->gt_tsa[GM_FLR_IDX]) >= 0 &&
                (s32)(c->gt_tsa[GM_LGT_IDX] - ts) >= 0 &&
                (s32)(c0 - c->gt_tsc[GM_FLR_IDX]) >= 0 &&
                (s32)(c->gt_tsc[GM_LGT_IDX] - c0) >= 0) {
                osh_ts = ts;
                osh_c0 = c0;
                osh_w0 = gm_osh_wts[set];
                osh_ok = 1u;
            }
        }
    }

    /* #1455: Read GEAA begin/end stamps (strictly within [GM_POST .. GM_SCOPEA]). */
    u32 geaa_ok = 0u, geaa0_ts = 0u, geaa1_ts = 0u;
    u32 geaa0_c = 0u, geaa1_c = 0u, geaa0_w = 0u, geaa1_w = 0u;
    if (gm_geaa_iss[set] != 0u) {
        u32 iss_g = gm_geaa_iss[set];
        u32 req = (1u << GM_POST_IDX) | (1u << GM_SCOPEA_IDX);
        gm_geaa_iss[set] = 0u;
        if (iss_g == 3u && (issued & req) == req &&
            c->get_vis_res(GM_GEAA0_SLOT0 + set, c->gt_cnt, c->gt_ts) == 0u) {
            u32 t0 = c->gt_ts[0];
            if (c->get_vis_res(GM_GEAA1_SLOT0 + set, c->gt_cnt, c->gt_ts) == 0u) {
                u32 t1 = c->gt_ts[0];
                u32 c0 = gm_geaa_tsc[set][0];
                u32 c1 = gm_geaa_tsc[set][1];
                if ((s32)(t0 - c->gt_tsa[GM_POST_IDX]) >= 0 &&
                    (s32)(t1 - t0) >= 0 &&
                    (s32)(c->gt_tsa[GM_SCOPEA_IDX] - t1) >= 0 &&
                    (s32)(c0 - c->gt_tsc[GM_POST_IDX]) >= 0 &&
                    (s32)(c1 - c0) >= 0 &&
                    (s32)(c->gt_tsc[GM_SCOPEA_IDX] - c1) >= 0) {
                    geaa0_ts = t0;
                    geaa1_ts = t1;
                    geaa0_c = c0;
                    geaa1_c = c1;
                    geaa0_w = gm_geaa_wts[set][0];
                    geaa1_w = gm_geaa_wts[set][1];
                    geaa_ok = 1u;
                }
            }
        }
    }

    tpu = *c->g_tsc_per_us;
    if (tpu == 0u)
        tpu = 1u;
    *c->gt_tpu = tpu;

    /* Per-phase GPU and net CPU accumulation (#1225 overlap subtraction + #1455 late-sky/SHD/GEAA splits). */
    {
        u32 wb_ts = c->gt_tsa[0];
        u32 have_lgt = (issued & (1u << c->gm_lgt)) != 0u;
        c->pf_gph_us[gm_ph + 0u] += *c->pf_hy_us;
        c->pf_gph_us[gm_ph + 1u] += *c->g_lm_us;
        for (i = 0u; i < gm_ph; i++) {
            u32 t0 = c->gt_tsa[i];
            u32 t1 = (lsky_ok && i == GM_BSP1_IDX) ? lsky_ts
                   : (osh_ok  && i == GM_FLR_IDX)  ? osh_ts
                   : (geaa_ok && i == GM_POST_IDX) ? geaa0_ts
                   : c->gt_tsa[i + 1u];
            u32 c0 = c->gt_tsc[i];
            u32 c1 = (lsky_ok && i == GM_BSP1_IDX) ? lsky_c0
                   : (osh_ok  && i == GM_FLR_IDX)  ? osh_c0
                   : (geaa_ok && i == GM_POST_IDX) ? geaa0_c
                   : c->gt_tsc[i + 1u];
            u32 w0 = c->gt_wts[i];
            u32 w1 = (lsky_ok && i == GM_BSP1_IDX) ? lsky_w0
                   : (osh_ok  && i == GM_FLR_IDX)  ? osh_w0
                   : (geaa_ok && i == GM_POST_IDX) ? geaa0_w
                   : c->gt_wts[i + 1u];
            u32 gpu_us = gm_span_net_us(c, wb_ts, gm_pres, t0, t1);
            c->pf_gph_us[i] += gpu_us;
            if (have_lgt)
                c->pf_ph[i] = gpu_us;
            c->pf_gph_cpu[i] += gm_net_cpu_us(c0, c1, w0, w1, tpu);
        }
        if (lsky_ok != 0u) {
            u32 gpu_us = gm_span_net_us(c, wb_ts, gm_pres, lsky_ts, c->gt_tsa[GM_FLR_IDX]);
            c->pf_gph_us[c->gm_sky] += gpu_us;
            if (have_lgt)
                c->pf_ph[c->gm_sky] += gpu_us;
            c->pf_gph_cpu[c->gm_sky] += gm_net_cpu_us(lsky_c0, c->gt_tsc[GM_FLR_IDX], lsky_w0, c->gt_wts[GM_FLR_IDX], tpu);
        }
        if (osh_ok != 0u) {
            osh_gpu_us = gm_span_net_us(c, wb_ts, gm_pres, osh_ts, c->gt_tsa[GM_LGT_IDX]);
            if (osh_gpu_us >= 200000u) osh_gpu_us = 0u;
            c->pf_gph_us[GM_OSH_GPH_IDX] += osh_gpu_us;
            c->pf_gph_cpu[GM_OSH_GPH_IDX] += gm_net_cpu_us(osh_c0, c->gt_tsc[GM_LGT_IDX], osh_w0, c->gt_wts[GM_LGT_IDX], tpu);
        }
        if (geaa_ok != 0u) {
            /* [geaa0_ts .. geaa1_ts] -> pure GEAA (PF_GPH_GEAA); [geaa1_ts .. GM_SCOPEA] -> HUD (0 on gameplay, UI/menu when GM_SCOPEA skipped) */
            u32 gpu_us = gm_span_net_us(c, wb_ts, gm_pres, geaa0_ts, geaa1_ts);
            if (gpu_us >= 200000u) gpu_us = 0u;
            c->pf_gph_us[GM_GEAA_GPH_IDX] += gpu_us;
            c->pf_gph_cpu[GM_GEAA_GPH_IDX] += gm_net_cpu_us(geaa0_c, geaa1_c, geaa0_w, geaa1_w, tpu);

            gpu_us = gm_span_net_us(c, wb_ts, gm_pres, geaa1_ts, c->gt_tsa[GM_SCOPEA_IDX]);
            if (gpu_us < 200000u) {
                c->pf_gph_us[GM_HUD_IDX] += gpu_us;
                if (have_lgt)
                    c->pf_ph[GM_HUD_IDX] += gpu_us;
            }
            c->pf_gph_cpu[GM_HUD_IDX] += gm_net_cpu_us(geaa1_c, c->gt_tsc[GM_SCOPEA_IDX], geaa1_w, c->gt_wts[GM_SCOPEA_IDX], tpu);
        }
        pf_us[PQ_SHD_GPU] = osh_gpu_us;
        pf_r3_push(PQ_SHD_GPU, osh_gpu_us);
        pf_ps[PQ_SHD_GPU] += osh_gpu_us;
        pf_pn[PQ_SHD_GPU]++;
    }
    if (*c->set_pstats != 0u) {
        c->pf_gph_cpu[gm_ph + 2u] += gm_xchg_zero(c->g_xs_cull) / tpu;
        {
            u32 upsc_us = gm_xchg_zero(c->g_xs_upsc) / tpu;
            *c->pf_u_upsc = upsc_us;
            c->pf_gph_cpu[gm_ph + 0u] += upsc_us;
        }
    }

    /* GPU BUSY estimate inputs (relative to window begin) */
    for (i = 0u; i < gm_n; i++) {
        c->pf_gm_g[i] = gns_us_c(c, c->gt_tsa[i] - c->gt_tsa[0]);
        c->pf_gm_c[i] = (c->gt_tsc[i] - c->gt_tsc[0]) / tpu;
    }
    pf_lsky_ok = lsky_ok;
    if (lsky_ok != 0u) {
        pf_lsky_g = gns_us_c(c, lsky_ts - c->gt_tsa[0]);
        pf_lsky_c = (lsky_c0 - c->gt_tsc[0]) / tpu;
    }
    pf_osh_ok = osh_ok;
    if (osh_ok != 0u) {
        pf_osh_g = gns_us_c(c, osh_ts - c->gt_tsa[0]);
        pf_osh_c = (osh_c0 - c->gt_tsc[0]) / tpu;
    }
    pf_geaa_ok = geaa_ok;
    if (geaa_ok != 0u) {
        pf_geaa0_g = gns_us_c(c, geaa0_ts - c->gt_tsa[0]);
        pf_geaa0_c = (geaa0_c - c->gt_tsc[0]) / tpu;
        pf_geaa1_g = gns_us_c(c, geaa1_ts - c->gt_tsa[0]);
        pf_geaa1_c = (geaa1_c - c->gt_tsc[0]) / tpu;
    }
    {
        u32 lag_ns = c->gt_tsa[0] - gm_wb_pt[set];
        pf_gm_lag_us = (lag_ns < 250000000u) ? gns_us_c(c, lag_ns) : 0u;
    }
    c->pf_gpu_busy();

    if (*c->pf_gpu_busy_last != 0u) {
        if (pf_prewin_us != 0u)
            *c->pf_gpu_busy_last += pf_prewin_us;
        pf_ps[PQ_GPU_MIRR] += pf_prewin_us;
        pf_pn[PQ_GPU_MIRR]++;
    }
    us = gns_us_c(c, c->gt_tsa[gm_pres] - c->gt_tsa[0]) + pf_prewin_us;
    *c->pf_gpu_span_last = us;
    if (*c->set_pstats != 0u)
        *c->pf_s_span += us;
    if (*c->pf_gpu_meas != 0u && *c->pf_gpu_busy_last != 0u)
        us = *c->pf_gpu_busy_last;
    *c->g_gpu_fr_us = us;
    *c->pf_s_busy += us;

    /* Present -> Present GPU/CPU frame period and calibration */
    {
        u32 cur_g = c->gt_tsa[gm_pres];
        u32 cur_c = c->gt_tsc[gm_pres];
        u32 prev_c = *c->g_gt_cprev;
        u32 prev_g = *c->g_gt_prev;
        *c->g_gt_cprev = cur_c;
        *c->g_gt_prev = cur_g;
        if (prev_g != 0u) {
            u32 dg = cur_g - prev_g;
            u32 dc = cur_c - prev_c;
            gcal_feed_c(c, dg, dc);
            us = gns_us_c(c, dg);
            if (us <= 1000000u) {
                *c->pf_s_per += us;
                (*c->pf_p_per)++;
            }
        }
    }
    (*c->pf_p_busy)++;

clr:
    c->g_gm_mask[set] = 0u;
    c->g_lm_iss[set] = 0u;
    gm_wb0_iss[set] = 0u;
    gm_wb_cnt[set] = 0u;
    gm_fl0_iss[set] = 0u;
    gm_lsky_iss[set] = 0u;
    gm_osh_iss[set] = 0u;
    gm_geaa_iss[set] = 0u;
}
