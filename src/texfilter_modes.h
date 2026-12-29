/* SPDX-License-Identifier: MIT
 * texfilter_modes.h - #1124 / #1286 / #1353 / #1374 / #1393 All-Mode Surgical Texture Filtering.
 *
 * Verified via re asm 0x1862B0 (D3D_FlushTextureStates):
 *   d[14] MINFILTER     (2=LINEAR, 3=ANISOTROPIC)
 *   d[15] MIPFILTER     (0=NONE, 1=POINT, 2=LINEAR trilinear stock)
 *   d[16] MIPMAPLODBIAS (raw IEEE-754 float bits; NOT d[17]!)
 *   d[18] MAXANISOTROPY (1-based enum: 1=1X, 2=2X, 3=4X, 4=8X; NEVER write 8 -> corrupts ALPHAKILL!)
 *   re 0x1863C5: fadd [edx+0x50c] adds GC_DEV+0x50C (TFL_DEV_LODBIAS) ON TOP of d[16].
 *   Therefore Stage 1 writes exact precomputed delta (B1 - B0) into d1[16] -> 0.0f error, 0 FPU ops!
 */
#ifndef H7_TEXFILTER_MODES_H
#define H7_TEXFILTER_MODES_H

#include <stdint.h>

typedef uint8_t  tfl_u8;
typedef uint32_t tfl_u32;

typedef struct {
    tfl_u8 s0;       /* stage 0 (diffuse) d[18] enum: 1=1X, 2=2X, 3=4X, 4=8X */
    tfl_u8 s1;       /* stage 1 (detail) always 1=1X stock (#1353; kept for 4B layout) */
    tfl_u8 tri;      /* always 1=trilinear (#1374: global BIL retired due to grazing mip-band seams) */
    tfl_u8 bias_idx; /* 0=AF(2-8X), 1=1X(stock), 2=gov R4(+0.5), 3=gov R5(+1.0) */
} tfl_rung_t;

_Static_assert(sizeof(tfl_rung_t) == 4u, "tfl_rung_t must be 4 bytes");

#define TFL_RUNG_COUNT     6u
#define TFL_RUNG_STOCK     3u /* stock 1X TRI */

/* #1393: 5 resolution aspect/pixel-shape buckets (keyed on g_res_cur, never g_res_H == 540!) */
#define TFL_RB_480P            0u /* mode 0: 640x480 4:3 */
#define TFL_RB_480P_ANA        1u /* modes 1,5: 640x480 16:9 anamorphic */
#define TFL_RB_720P_PROG       2u /* modes 2,3,6: 480P WIDE / 720P / DYN square-px */
#define TFL_RB_1080I_FULL      3u /* mode 4: 1920x1080 interlaced (also 1080I FIELD square-px W < 1120) */
#define TFL_RB_1080I_FIELD     4u /* modes 7,8: 1920x540 @ 60Hz (2:1 non-square px, W >= 1600) */
#define TFL_RB_1080I_FIELD_MID 5u /* #1190: 1080I FIELD mid horizontal DynRes (1120 <= W < 1600) */
#define TFL_RB_COUNT           6u

/* 3 runtime shader classes: Stage-0 BASE & ATEST in g_tfl_bias[][2][4], Stage-1 DETAIL via g_tfl_s1_delta[][4] */
#define TFL_CLS_BASE       0u /* Stage 0 world diffuse / base */
#define TFL_CLS_ATEST      1u /* Alpha-tested grates / foliage (worst 30 Hz interline twitter) */
#define TFL_CLS_S0_COUNT   2u

/* Branchless 16-entry LUT covering g_res_cur & 15u (mode 7 & 8 = 1080I_FIELD, DynRes 6 = 720P_PROG; 0 dead branches) */
static const tfl_u8 g_tfl_res_lut[16] = {
    TFL_RB_480P,        /* 0: 480P */
    TFL_RB_480P_ANA,    /* 1: 480P ANA */
    TFL_RB_720P_PROG,   /* 2: 480P WIDE */
    TFL_RB_720P_PROG,   /* 3: 720P */
    TFL_RB_1080I_FULL,  /* 4: 1080I FULL */
    TFL_RB_480P_ANA,    /* 5: ANA UI */
    TFL_RB_720P_PROG,   /* 6: DYN */
    TFL_RB_1080I_FIELD, /* 7: 1080I FIELD */
    TFL_RB_1080I_FIELD, /* 8: 1080I FIELD UI */
    TFL_RB_720P_PROG, TFL_RB_720P_PROG, TFL_RB_720P_PROG,
    TFL_RB_720P_PROG, TFL_RB_720P_PROG, TFL_RB_720P_PROG, TFL_RB_720P_PROG
};
static inline tfl_u8 tfl_res_bucket(tfl_u32 res_cur)
{
    return g_tfl_res_lut[res_cur & 15u];
}

/* #1190: Branchless width-aware bucket for 1080I FIELD horizontal-first DynRes (0 FPU, 0 __udivdi3).
 *   res_cur 7/8: W >= 1600 -> FIELD (full 2:1 bias), 1120 <= W < 1600 -> FIELD_MID,
 *                W < 1120 (960x540 square px) -> 1080I_FULL (BASE 0.0, DETAIL 0.0, ATEST +0.25 kept).
 *   Regular 1080I (4) and 720P/DYN (3/6): stay 1080I_FULL / 720P_PROG across all isotropic steps. */
static inline tfl_u8 tfl_res_bucket_w(tfl_u32 res_cur, tfl_u32 res_w)
{
    tfl_u32 base = (tfl_u32)g_tfl_res_lut[res_cur & 15u];
    tfl_u32 is_f = (tfl_u32)(base == TFL_RB_1080I_FIELD);
    tfl_u32 hi   = (tfl_u32)(res_w >= 1600u);
    tfl_u32 lo   = (tfl_u32)(res_w < 1120u);
    tfl_u32 mid  = (hi | lo) ^ 1u;
    tfl_u32 fb   = (TFL_RB_1080I_FIELD & (0u - hi))
                 | (TFL_RB_1080I_FIELD_MID & (0u - mid))
                 | (TFL_RB_1080I_FULL & (0u - lo));
    return (tfl_u8)((fb & (0u - is_f)) | (base & ~(0u - is_f)));
}

/* #1393: Exact IEEE-754 dyadic Stage-0 LOD bias table [res_bucket][BASE|ATEST][tier] (160 B .rodata; 0 dead rows)
 * tier: 0 = AF(2X/4X/8X), 1 = 1X(stock/manual), 2 = gov R4(+0.5), 3 = gov R5(+1.0)
 * 1080I FIELD values:
 *   BASE:   -0.375f (AF), -0.25f (1X), +0.125f (R4), +0.5f (R5) — stops distant horizon 30Hz strobe!
 *   DETAIL: -0.625f (AF), -0.50f (1X), -0.50f  (R4),  0.0f (R5) — applied via exact Stage-1 delta below!
 *   ATEST:  +0.25f  (AF/1X), +0.50f (R4), +1.0f (R5) — protects distant horizontal grates/foliage! */
static const tfl_u32 g_tfl_bias[TFL_RB_COUNT][TFL_CLS_S0_COUNT][4] = {
    { /* 0: 480P (640x480 4:3) */
      { 0xBE000000u, 0x00000000u, 0x3F000000u, 0x3F800000u }, /* BASE:   -0.125,  0.0,  +0.5, +1.0 */
      { 0x00000000u, 0x00000000u, 0x3F000000u, 0x3F800000u } }, /* ATEST: 0.0,    0.0,  +0.5, +1.0 */
    { /* 1: 480P_ANA (640x480 16:9 anamorphic) */
      { 0xBE800000u, 0xBE800000u, 0x3EC00000u, 0x3F600000u }, /* BASE:   -0.25,  -0.25, +0.375,+0.875 */
      { 0x00000000u, 0x00000000u, 0x3F000000u, 0x3F800000u } }, /* ATEST */
    { /* 2: 720P_PROG (480P WIDE / 720P / DYN square-px) */
      { 0x00000000u, 0x00000000u, 0x3F000000u, 0x3F800000u }, /* BASE:    0.0,    0.0,  +0.5, +1.0 */
      { 0x00000000u, 0x00000000u, 0x3F000000u, 0x3F800000u } }, /* ATEST */
    { /* 3: 1080I_FULL (1920x1080 interlaced) */
      { 0x00000000u, 0x00000000u, 0x3F000000u, 0x3F800000u }, /* BASE:    0.0,    0.0,  +0.5, +1.0 */
      { 0x3E800000u, 0x3E800000u, 0x3F000000u, 0x3F800000u } }, /* ATEST:  +0.25,  +0.25, +0.5, +1.0 */
    { /* 4: 1080I_FIELD (1920x540 @ 60Hz, 2:1 non-square px, W >= 1600) */
      { 0xBEC00000u, 0xBE800000u, 0x3E000000u, 0x3F000000u }, /* BASE:   -0.375, -0.25, +0.125,+0.5 */
      { 0x3E800000u, 0x3E800000u, 0x3F000000u, 0x3F800000u } }, /* ATEST:  +0.25,  +0.25, +0.5, +1.0 */
    { /* 5: 1080I_FIELD_MID (#1190: 1120 <= W < 1600 mid-anamorphic 540-line field) */
      { 0xBE800000u, 0xBE000000u, 0x3E800000u, 0x3F200000u }, /* BASE:   -0.25,  -0.125,+0.25, +0.625 */
      { 0x3E800000u, 0x3E800000u, 0x3F000000u, 0x3F800000u } }, /* ATEST:  +0.25,  +0.25, +0.5, +1.0 */
};

#ifdef H7_TFL_HOSTTEST
/* Target Stage-1 DETAIL LOD biases verified against BASE + g_tfl_s1_delta == DETAIL (0 B in Xbox XBE) */
static const tfl_u32 g_tfl_detail_target[TFL_RB_COUNT][4] = {
    { 0xBE800000u, 0xBE800000u, 0xBE800000u, 0x3F000000u }, /* 480P:     -0.25,  -0.25, -0.25, +0.5 */
    { 0xBEC00000u, 0xBE800000u, 0xBE800000u, 0x3EC00000u }, /* 480ANA:   -0.375, -0.25, -0.25, +0.375 */
    { 0xBE000000u, 0x00000000u, 0x00000000u, 0x3F000000u }, /* 720P:     -0.125,  0.0,   0.0,  +0.5 */
    { 0x00000000u, 0x00000000u, 0x00000000u, 0x3F000000u }, /* 1080I:     0.0,    0.0,   0.0,  +0.5 */
    { 0xBF200000u, 0xBF000000u, 0xBF000000u, 0x00000000u }, /* 1080F:    -0.625, -0.50, -0.50,  0.0 */
    { 0xBEC00000u, 0xBE800000u, 0xBE800000u, 0x00000000u }, /* 1080FMID: -0.375, -0.25, -0.25,  0.0 */
};
#endif

/* Exact Stage-1 additive delta (B1 - B0) for re 0x1863C5 fadd [edx+0x50c] (0.0f error, 0 FPU ops) */
static const tfl_u32 g_tfl_s1_delta[TFL_RB_COUNT][4] = {
    { 0xBE000000u, 0xBE800000u, 0xBF400000u, 0xBF000000u }, /* 480P:     -0.125, -0.25,  -0.75,  -0.50 */
    { 0xBE000000u, 0x00000000u, 0xBF200000u, 0xBF000000u }, /* 480ANA:   -0.125,  0.00,  -0.625, -0.50 */
    { 0xBE000000u, 0x00000000u, 0xBF000000u, 0xBF000000u }, /* 720P:     -0.125,  0.00,  -0.50,  -0.50 */
    { 0x00000000u, 0x00000000u, 0xBF000000u, 0xBF000000u }, /* 1080I:     0.00,   0.00,  -0.50,  -0.50 */
    { 0xBE800000u, 0xBE800000u, 0xBF200000u, 0xBF000000u }, /* 1080F:    -0.25,  -0.25,  -0.625, -0.50 */
    { 0xBE000000u, 0xBE000000u, 0xBF000000u, 0xBF200000u }, /* 1080FMID: -0.125, -0.125, -0.50,  -0.625 */
};

static const tfl_u8 g_tfl_tap_label[5] = { 1u, 1u, 2u, 4u, 8u }; /* d[18] 1..4 -> 1X/2X/4X/8X */

/* Relative textured-phase GPU cost in Q8 (floor = rung 5). */
static const tfl_u8 g_tfl_cost_q8[TFL_RUNG_COUNT] = {
    96u, 78u, 60u, 40u, 24u, 4u
};

/* Owner-ratified 6-rung seam-free Trilinear-only diffuse ladder (#1353/#1374/#1393): */
static const tfl_rung_t g_tfl_rungs[TFL_RUNG_COUNT] = {
    { 4u, 1u, 1u, 0u }, /* 0: AF 8X TRI */
    { 3u, 1u, 1u, 0u }, /* 1: AF 4X TRI */
    { 2u, 1u, 1u, 0u }, /* 2: AF 2X TRI */
    { 1u, 1u, 1u, 1u }, /* 3: 1X TRI (stock tier) */
    { 1u, 1u, 1u, 2u }, /* 4: 1X TRI +0.5 */
    { 1u, 1u, 1u, 3u }, /* 5: 1X TRI +1.0 */
};

/* #1190: Branchless map of menu set_aniso (0=ADAPTIVE->1X fallback if AQ off, 1=1X, 2=2X, 3=4X, 4=8X static override) -> rung 3..0. */
static inline tfl_u8 tfl_aniso_to_rung(tfl_u8 set_aniso)
{
    tfl_u32 ok = (tfl_u32)(set_aniso >= 1u) & (tfl_u32)(set_aniso <= 4u);
    tfl_u32 ai = (tfl_u32)(set_aniso - 1u) & (0u - ok);
    return (tfl_u8)(3u - ai);
}

#endif /* H7_TEXFILTER_MODES_H */
