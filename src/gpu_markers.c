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
 * and do NOT save XMM/MMX state around these hooks (except gov_gpu_busy, which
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
    u32 *gov_ovl_us;                      /* 0x178: OCC_gov_ovl_us */
    u32 *gov_hy_us;                       /* 0x17C: OCC_gov_hy_us */
    u32 *gov_pp_us;                       /* 0x180: OCC_gov_pp_us */
    u32 *gov_lm_ok;                       /* 0x184: OCC_gov_lm_ok */
    u32 *gov_lm_g;                        /* 0x188: OCC_gov_lm_g */
    u32 *gov_lm_c;                        /* 0x18C: OCC_gov_lm_c */
    u32 *gov_ph;                          /* 0x190: OCC_gov_ph */
    u32 *gov_ph_new;                      /* 0x194: OCC_gov_ph_new */
    u32 *gov_gm_g;                        /* 0x198: OCC_gov_gm_g */
    u32 *gov_gm_c;                        /* 0x19C: OCC_gov_gm_c */
    u32 *gov_gm_mask;                     /* 0x1A0: OCC_gov_gm_mask */
    u32 *gov_gpu_busy_last;               /* 0x1A4: OCC_gov_gpu_busy_last */
    u32 *gov_gpu_span_last;               /* 0x1A8: OCC_gov_gpu_span_last */
    u32 *gov_gpu_meas;                    /* 0x1AC: OCC_gov_gpu_meas */
    u32 *gown_ck;                         /* 0x1B0: OCC_gown_ck */

    /* Thin ASM/D3D callbacks */
    void (*end_begin_vis)(u32 slot);      /* 0x1B4 */
    u32  (*gown_stamp)(u32 slot, u32 r);  /* 0x1B8 */
    void (*kickoff)(void);                /* 0x1BC */
    void (*ld_frame)(void);               /* 0x1C0 */
    u32  (*get_vis_res)(u32 slot, u32 *cnt, u32 *ts); /* 0x1C4 */
    void (*gov_gpu_busy)(void);           /* 0x1C8 */
};

#if defined(__i386__)
_Static_assert(sizeof(struct gm_ctx) == 0x1BC, "gm_ctx ABI size mismatch");
#endif

/* Set once by kernel_init (10_core_hooks.asm) so C callers (gpu_hybrid.c) invoke hy_gmark_c directly. */
const struct gm_ctx *g_gm_ctx;

static inline u32 gm_xchg_zero(u32 *p)
{
    u32 v = *p;
    *p = 0u;
    return v;
}

/* Multi-window pre-window GPU time + real D3D_PRESENT flip wait (#1171):
 * - GM_WB0_SLOT0 (0x454..0x456): FIRST GM_WB of each frame (keeps Window 1 out of FLIP).
 * - GM_FL0_SLOT0 (0x458..0x45A): right BEFORE D3D_PRESENT so FLIP = pp_ts - fl0_ts. */
#define GM_WB0_SLOT0 0x454u
#define GM_FL0_SLOT0 0x458u
#define GM_PTIMER    (*(volatile const u32 *)0xFD009400u)
static u8 gm_wb0_iss[3], gm_wb_cnt[3], gm_fl0_iss[3];
static u32 gm_wb_pt[3], gm_prev_pp_ts;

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
    if ((*(volatile const u8 *)(uintptr_t)(c->d3d_dev + 0xDu) & 8u) != 0u) {
        c->g_gm_mask[set] &= ~(1u << marker);
        c->gown_ck[9]++; /* GOK_REFUSED */
        return;
    }
    if (*c->g_gm_cheap != 0u) {
        if (c->gown_stamp(slot, c->gor_mark) != 0u && *c->g_gm_kick != 0u)
            c->kickoff();
    } else {
        c->end_begin_vis(slot);
    }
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

void GM_ATTR gpu_mark_c(const struct gm_ctx *c, u32 marker)
{
    u32 t0, set;
#ifdef TELEM
    gm_sub_step(c, marker);
#endif
    gov_la_step(marker, c->gm_wb, c->gm_lgt, c->gm_present);
    if (*c->g_gmark == 0u)
        return;
    t0 = pf_now();
    *c->g_gm_t0 = t0;
    set = *c->g_gm_set;
    if (marker == c->gm_wb) {
        if (gm_wb_cnt[set] == 0u &&
            (c->gm_sets[*c->g_gm_sel] & (1u << c->gm_wb)) != 0u &&
            (*(volatile const u8 *)(uintptr_t)(c->d3d_dev + 0xDu) & 8u) == 0u) {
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
        gov_prewin_us = 0u;
        gov_inter_us = 0u;
        if (gm_wb0_iss[set] != 0u) {
            gm_wb0_iss[set] = 0u;
            if (c->get_vis_res(GM_WB0_SLOT0 + set, c->gt_cnt, c->gt_ts) == 0u) {
                wb0_ts = c->gt_ts[0];
                if (gm_wb_cnt[set] > 1u) {
                    u32 pw = gns_us_c(c, c->gt_tsa[0] - wb0_ts);
                    if (pw > 50u && pw < 200000u)
                        gov_prewin_us = pw;
                }
            }
        }
        if (gm_prev_pp_ts != 0u && (s32)(wb0_ts - gm_prev_pp_ts) > 0) {
            u32 ig = gns_us_c(c, wb0_ts - gm_prev_pp_ts);
            if (ig < 200000u) gov_inter_us = ig;
        }
    }

    /* Overlay GPU time */
    *c->gov_ovl_us = 0u;
    if (c->g_ovl_iss[set] != 0u) {
        c->g_ovl_iss[set] = 0u;
        if (c->get_vis_res(set + c->ovl_slot0, c->gt_cnt, c->gt_ts) == 0u) {
            us = gns_us_c(c, c->gt_ts[0] - c->gt_tsa[gm_pres]);
            if (us < 200000u) {
                *c->pf_s_ovlg += us;
                (*c->pf_p_ovlg)++;
                *c->gov_ovl_us = us;
            }
        }
    }

    /* Dynamic-resolution upscale GPU time */
    *c->gov_hy_us = 0u;
    if (c->g_hy_iss[set] != 0u) {
        c->g_hy_iss[set] = 0u;
        if (c->get_vis_res(set * 2u + c->hy_slot0, c->gt_cnt, c->g_hy_ts0) == 0u &&
            c->get_vis_res(set * 2u + c->hy_slot0 + 1u, c->gt_cnt, c->gt_ts) == 0u) {
            us = gns_us_c(c, c->gt_ts[0] - c->g_hy_ts0[0]);
            if (us < 200000u) {
                *c->gov_hy_us = us;
                *c->g_hy_te = c->gt_ts[0];
            }
        }
    }

    /* Pre-Present (overlay/upscale/AA) vs real D3D_PRESENT flip wait (#1171) */
    *c->gov_pp_us = 0u;
    gov_flip_us = 0u;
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
            if (pre_us < 200000u) *c->gov_pp_us = pre_us;
            if (fl_us < 200000u) gov_flip_us = fl_us;
        } else if (pp_ok) {
            us = gns_us_c(c, pp_ts - c->gt_tsa[gm_pres]);
            if (us < 200000u) *c->gov_pp_us = us;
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
    *c->gov_lm_ok = 0u;
    if (c->g_lm_iss[set] != 0u) {
        c->g_lm_iss[set] = 0u;
        if (c->get_vis_res(set + c->lm_slot0, c->gt_cnt, c->gt_ts) == 0u) {
            us = gns_us_c(c, c->gt_ts[0] - c->gt_tsa[0]);
            if (us < 200000u) {
                *c->gov_lm_g = us;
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
                        *c->gov_lm_c = lm_c;
                        *c->gov_lm_ok = 1u;
                    }
                }
            }
        }
    }

    tpu = *c->g_tsc_per_us;
    if (tpu == 0u)
        tpu = 1u;
    *c->gt_tpu = tpu;

    /* Per-phase GPU and net CPU accumulation */
    for (i = 0u; i < gm_ph; i++) {
        u32 gpu_us = gns_us_c(c, c->gt_tsa[i + 1u] - c->gt_tsa[i]);
        u32 dt = c->gt_tsc[i + 1u] - c->gt_tsc[i];
        u32 dw = c->gt_wts[i + 1u] - c->gt_wts[i];
        c->pf_gph_us[i] += gpu_us;
        if ((issued & (1u << c->gm_lgt)) != 0u)
            c->gov_ph[i] = gpu_us;
        if (dw > dt)
            dw = dt;
        c->pf_gph_cpu[i] += (dt - dw) / tpu;
    }

    /* #1225: always subtract upscale, GPU culler, and limiter PACE overlap from raw phase deltas
     * so Detailed (lv=2) and release builds report clean HUD/phase timings (never hiding PACE inside HUD). */
    {
        u32 wb_ts = c->gt_tsa[0];
        c->pf_gph_us[gm_ph + 0u] += *c->gov_hy_us;
        c->pf_gph_us[gm_ph + 1u] += *c->g_lm_us;
        for (i = 0u; i < gm_ph; i++) {
            s32 p_lo = (s32)(c->gt_tsa[i] - wb_ts);
            s32 p_hi = (s32)(c->gt_tsa[i + 1u] - wb_ts);
            u32 sub_ns = 0u;
            if (*c->gov_hy_us != 0u)
                sub_ns += gm_ovlap(c->g_hy_ts0[0], *c->g_hy_te, wb_ts, p_lo, p_hi);
            if (gspan_cull_us != 0u)
                sub_ns += gm_ovlap(gspan_cull_t0, gspan_cull_t1, wb_ts, p_lo, p_hi);
            if (*c->g_lm_us != 0u)
                sub_ns += gm_ovlap(*c->g_lm_ts, c->gt_tsa[gm_pres], wb_ts, p_lo, p_hi);
            if (sub_ns != 0u) {
                u32 sub_us = gns_us_c(c, sub_ns);
                if (sub_us > c->pf_gph_us[i])
                    sub_us = c->pf_gph_us[i];
                c->pf_gph_us[i] -= sub_us;
                if ((issued & (1u << c->gm_lgt)) != 0u) {
                    u32 gs = gns_us_c(c, sub_ns);
                    c->gov_ph[i] = gs < c->gov_ph[i] ? c->gov_ph[i] - gs : 0u;
                }
            }
        }
    }
    if (*c->set_pstats != 0u) {
        c->pf_gph_cpu[gm_ph + 2u] += gm_xchg_zero(c->g_xs_cull) / tpu;
        {
            u32 upsc_us = gm_xchg_zero(c->g_xs_upsc) / tpu;
            *c->pf_u_upsc = upsc_us;
            c->pf_gph_cpu[gm_ph + 0u] += upsc_us;
        }
    }

    if ((issued & (1u << c->gm_lgt)) != 0u)
        *c->gov_ph_new = 1u;

    /* GPU BUSY estimate inputs (relative to window begin) */
    for (i = 0u; i < gm_n; i++) {
        c->gov_gm_g[i] = gns_us_c(c, c->gt_tsa[i] - c->gt_tsa[0]);
        c->gov_gm_c[i] = (c->gt_tsc[i] - c->gt_tsc[0]) / tpu;
    }
    *c->gov_gm_mask = issued;
    {
        u32 lag_ns = c->gt_tsa[0] - gm_wb_pt[set];
        gov_gm_lag_us = (lag_ns < 250000000u) ? gns_us_c(c, lag_ns) : 0u;
    }
    c->gov_gpu_busy();

    if (*c->gov_gpu_busy_last != 0u) {
        if (gov_prewin_us != 0u)
            *c->gov_gpu_busy_last += gov_prewin_us;
        pf_ps[PQ_GPU_MIRR] += gov_prewin_us;
        pf_pn[PQ_GPU_MIRR]++;
    }
    us = gns_us_c(c, c->gt_tsa[gm_pres] - c->gt_tsa[0]) + gov_prewin_us;
    *c->gov_gpu_span_last = us;
    if (*c->set_pstats != 0u)
        *c->pf_s_span += us;
    if (*c->gov_gpu_meas != 0u && *c->gov_gpu_busy_last != 0u)
        us = *c->gov_gpu_busy_last;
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
}
