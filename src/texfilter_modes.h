/* SPDX-License-Identifier: MIT
 * texfilter_modes.h - #1124 / #1286 / #1353 Texture Filtering: verified NV2A 7-rung diffuse-only ladder.
 *
 * Verified via re asm 0x1862B0 (D3D_FlushTextureStates):
 *   d[14] MINFILTER     (2=LINEAR, 3=ANISOTROPIC)
 *   d[15] MIPFILTER     (0=NONE, 1=POINT stock, 2=LINEAR trilinear)
 *   d[16] MIPMAPLODBIAS (raw IEEE-754 float bits: 0.0f, +0.5f, +1.0f; NOT d[17]!)
 *   d[18] MAXANISOTROPY (1-based enum: 1=1X, 2=2X, 3=4X, 4=8X; NEVER write 8 -> corrupts ALPHAKILL!)
 */
#ifndef H7_TEXFILTER_MODES_H
#define H7_TEXFILTER_MODES_H

#include <stdint.h>

typedef uint8_t  tfl_u8;
typedef uint32_t tfl_u32;

typedef struct {
    tfl_u8 s0;       /* stage 0 (diffuse) d[18] enum: 1=1X, 2=2X, 3=4X, 4=8X */
    tfl_u8 s1;       /* stage 1 (detail) always 1=1X stock (#1353; kept for 4B layout) */
    tfl_u8 tri;      /* 0=bilinear (stock POINT mip), 1=trilinear (LINEAR mip) */
    tfl_u8 bias_idx; /* 0=+0.0, 1=+0.5, 2=+1.0 (no negative bias steps) */
} tfl_rung_t;

_Static_assert(sizeof(tfl_rung_t) == 4u, "tfl_rung_t must be 4 bytes");

#define TFL_RUNG_COUNT 7u
#define TFL_RUNG_STOCK 3u /* #1374: stock Halo sets d[15]=2 (TRI); rung 3 (1X TRI) is stock bypass */

static const tfl_u32 g_tfl_bias_bits[3] = {
    0x00000000u, /* +0.0f */
    0x3F000000u, /* +0.5f */
    0x3F800000u  /* +1.0f */
};

static const tfl_u8 g_tfl_tap_label[5] = { 1u, 1u, 2u, 4u, 8u }; /* d[18] 1..4 -> 1X/2X/4X/8X */

/* Relative textured-phase GPU cost in Q8 (floor = rung 6, #1341/#1353).
 * Diffuse-only Stage 0 AF/TRI steps (0..3) + stock (4) + mip bias (5..6). */
static const tfl_u8 g_tfl_cost_q8[TFL_RUNG_COUNT] = {
    96u, 78u, 60u, 46u, 36u, 18u, 0u
};

/* Owner-ratified 7-rung diffuse-only ladder (#1353; Stage 1 always stock 1X): */
static const tfl_rung_t g_tfl_rungs[TFL_RUNG_COUNT] = {
    { 4u, 1u, 1u, 0u }, /* 0: AF 8X TRI (Stage 0 = 8X + trilinear, Stage 1 = stock) */
    { 3u, 1u, 1u, 0u }, /* 1: AF 4X TRI */
    { 2u, 1u, 1u, 0u }, /* 2: AF 2X TRI */
    { 1u, 1u, 1u, 0u }, /* 3: TRI (1X + trilinear) */
    { 1u, 1u, 0u, 0u }, /* 4: BIL +0.0 (stock) */
    { 1u, 1u, 0u, 1u }, /* 5: BIL +0.5 */
    { 1u, 1u, 0u, 2u }, /* 6: BIL +1.0 */
};

#endif /* H7_TEXFILTER_MODES_H */
