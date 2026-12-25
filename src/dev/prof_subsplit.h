/* SPDX-License-Identifier: MIT
 * prof_subsplit.h - #1058 Slice 1: CPU REST & GPU pass sub-split bucket layout + overlay labels.
 *
 * TELEM-only pure header (0 B release/playtest). Zero libgcc 64-bit divides under -m32 -ffreestanding.
 * Aligns with docs/modules/profiling.md (overlay draw cost scales with glyph count, keep labels short).
 */
#ifdef TELEM
#ifndef H7_PROF_SUBSPLIT_H
#define H7_PROF_SUBSPLIT_H

typedef unsigned int h7_ps_u32;

/* Sub-split buckets for CPU REST (active render-submission CPU inside render_window). */
enum h7_prof_rest_bucket {
    H7_PR_OBJ   = 0,  /* GM_OBJ (3): render_objects 0x05B760 */
    H7_PR_BSP1  = 1,  /* GM_BSP1 (4): render_bsp 0x054740 */
    H7_PR_LIT   = 2,  /* GM_LIT (5..10): flares, lights, decals, env shadows, spec */
    H7_PR_WLDN  = 3,  /* GM_WLDN (11..16): multi-pass BSP, mirrors, reflections, fog */
    H7_PR_FX    = 4,  /* GM_FX..HUD (17..24): particles, water, transparents, post, HUD */
    H7_PR_OTHER = 5,  /* unaccounted remainder of REST (pre-window / misc) */
    H7_PR_COUNT = 6
};

/* Sub-split GPU pass buckets (matches profiling.md GPU line grouping). */
enum h7_prof_gpu_pass {
    H7_PG_PRE   = 0,  /* CLR + SKY + PREP */
    H7_PG_OBJ   = 1,
    H7_PG_BSP1  = 2,
    H7_PG_LIT   = 3,
    H7_PG_BSPN  = 4,
    H7_PG_FX    = 5,
    H7_PG_GLOW  = 6,  /* GLOW + SCOPE */
    H7_PG_UPSC  = 7,
    H7_PG_HUD   = 8,
    H7_PG_COUNT = 9
};

struct h7_prof_subsplit {
    h7_ps_u32 rest_cyc[H7_PR_COUNT];
    h7_ps_u32 gpu_us[H7_PG_COUNT];
    h7_ps_u32 rest_unaccounted_us;
};

/* Short ASCII overlay labels (<= 5 chars each to keep glyph draw cost minimal). */
static inline const char *h7_prof_rest_label(h7_ps_u32 idx)
{
    static const char *const k_labels[H7_PR_COUNT] = {
        "OBJ", "BSP1", "LIT", "WLDN", "FX", "OTH"
    };
    return (idx < H7_PR_COUNT) ? k_labels[idx] : "?";
}

/* Map a GM_* render-window phase index to its CPU REST sub-split bucket (H7_PR_COUNT = none). */
static inline h7_ps_u32 h7_prof_sub_mark_bucket(h7_ps_u32 marker)
{
    if (marker == 3u)
        return H7_PR_OBJ;
    if (marker == 4u)
        return H7_PR_BSP1;
    if (marker >= 5u && marker <= 10u)
        return H7_PR_LIT;
    if (marker >= 11u && marker <= 16u)
        return H7_PR_WLDN;
    if (marker >= 17u && marker <= 24u)
        return H7_PR_FX;
    return H7_PR_COUNT;
}

/* Accumulate net render-submission cycles for prev_mk, excluding GPU waits (dw) and
 * separately-bucketed mod CPU spans such as CULL/SEAM (de). */
static inline void h7_prof_sub_record(struct h7_prof_subsplit *s,
                                      h7_ps_u32 prev_mk,
                                      h7_ps_u32 dt,
                                      h7_ps_u32 dw,
                                      h7_ps_u32 de)
{
    h7_ps_u32 b, sub, net;
    if (!s)
        return;
    b = h7_prof_sub_mark_bucket(prev_mk);
    if (b >= H7_PR_OTHER)
        return;
    sub = (0xFFFFFFFFu - dw < de) ? 0xFFFFFFFFu : (dw + de);
    net = (dt > sub) ? (dt - sub) : 0u;
    if (0xFFFFFFFFu - s->rest_cyc[b] < net)
        s->rest_cyc[b] = 0xFFFFFFFFu;
    else
        s->rest_cyc[b] += net;
}

static inline const char *h7_prof_gpu_label(h7_ps_u32 idx)
{
    static const char *const k_labels[H7_PG_COUNT] = {
        "PRE", "OBJ", "BSP1", "LIT", "BSPN", "FX", "GLW", "UPS", "HUD"
    };
    return (idx < H7_PG_COUNT) ? k_labels[idx] : "?";
}

/* Pure 32-bit saturating cycle -> microsecond conversion using calibrated pf_tsc_us (300..4000). */
static inline h7_ps_u32 h7_prof_sub_cyc_to_us(h7_ps_u32 cyc, h7_ps_u32 tsc_per_us)
{
    if (tsc_per_us == 0u)
        return 0u;
    return cyc / tsc_per_us;
}

/* Pure 32-bit frame percentage in tenths (0..1000 = 0.0%..100.0%), zero 64-bit divide. */
static inline h7_ps_u32 h7_prof_sub_pct_x10(h7_ps_u32 part_us, h7_ps_u32 total_us)
{
    if (total_us == 0u)
        return 0u;
    if (part_us >= total_us)
        return 1000u;
    if (total_us <= 0xFFFFFFFFu / 1000u)
        return (part_us * 1000u) / total_us;
    return part_us / (total_us / 1000u);
}

/* Compute unaccounted remainder of REST without underflow. */
static inline void h7_prof_sub_close(struct h7_prof_subsplit *s,
                                     h7_ps_u32 total_rest_us,
                                     h7_ps_u32 tsc_per_us)
{
    h7_ps_u32 i, sum = 0u;
    if (!s)
        return;
    for (i = 0u; i < H7_PR_COUNT - 1u; i++) {
        h7_ps_u32 us = h7_prof_sub_cyc_to_us(s->rest_cyc[i], tsc_per_us);
        if (0xFFFFFFFFu - sum < us) {
            sum = 0xFFFFFFFFu;
            break;
        }
        sum += us;
    }
    s->rest_unaccounted_us = (total_rest_us > sum) ? (total_rest_us - sum) : 0u;
}

static inline void h7_prof_sub_reset(struct h7_prof_subsplit *s)
{
    h7_ps_u32 i;
    if (!s)
        return;
    for (i = 0u; i < H7_PR_COUNT; i++)
        s->rest_cyc[i] = 0u;
    for (i = 0u; i < H7_PG_COUNT; i++)
        s->gpu_us[i] = 0u;
    s->rest_unaccounted_us = 0u;
}

#endif /* H7_PROF_SUBSPLIT_H */
#endif /* TELEM */
