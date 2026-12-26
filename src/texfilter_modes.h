/* SPDX-License-Identifier: MIT
 * texfilter_modes.h - #1124 / #1286 Texture Filtering: verified NV2A 10-rung ladder.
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
    tfl_u8 s0;       /* stage 0 d[18] enum: 1=1X, 2=2X, 3=4X, 4=8X */
    tfl_u8 s1;       /* stage 1 d[18] enum: 1=1X, 2=2X, 3=4X, 4=8X */
    tfl_u8 tri;      /* 0=bilinear (stock POINT mip), 1=trilinear (LINEAR mip) */
    tfl_u8 bias_idx; /* 0=+0.0, 1=+0.5, 2=+1.0 (no negative bias steps) */
} tfl_rung_t;

_Static_assert(sizeof(tfl_rung_t) == 4u, "tfl_rung_t must be 4 bytes");

#define TFL_RUNG_COUNT 10u
#define TFL_RUNG_STOCK 7u

static const tfl_u32 g_tfl_bias_bits[3] = {
    0x00000000u, /* +0.0f */
    0x3F000000u, /* +0.5f */
    0x3F800000u  /* +1.0f */
};

static const tfl_u8 g_tfl_tap_label[5] = { 1u, 1u, 2u, 4u, 8u }; /* d[18] 1..4 -> 1X/2X/4X/8X */

/* Relative textured-phase GPU cost in Q8 (floor = rung 9, #1341).
 * Gives ~7% tex-phase delta per AF/TRI rung (0..6) and per +0.5 mip bias (7..9). */
static const tfl_u8 g_tfl_cost_q8[TFL_RUNG_COUNT] = {
    142u, 124u, 106u, 88u, 70u, 58u, 46u, 36u, 18u, 0u
};

/* Owner-ratified 10-rung asymmetric ladder (highest quality rung 0 -> floor rung 9): */
static const tfl_rung_t g_tfl_rungs[TFL_RUNG_COUNT] = {
    { 4u, 4u, 1u, 0u }, /* 0: 8X/8X TRI +0.0 */
    { 3u, 4u, 1u, 0u }, /* 1: 4X/8X TRI +0.0 */
    { 3u, 3u, 1u, 0u }, /* 2: 4X/4X TRI +0.0 */
    { 2u, 3u, 1u, 0u }, /* 3: 2X/4X TRI +0.0 */
    { 2u, 2u, 1u, 0u }, /* 4: 2X/2X TRI +0.0 */
    { 1u, 2u, 1u, 0u }, /* 5: 1X/2X TRI +0.0 */
    { 1u, 1u, 1u, 0u }, /* 6: 1X    TRI +0.0 */
    { 1u, 1u, 0u, 0u }, /* 7: 1X    BIL +0.0 (stock) */
    { 1u, 1u, 0u, 1u }, /* 8: 1X    BIL +0.5 */
    { 1u, 1u, 0u, 2u }, /* 9: 1X    BIL +1.0 */
};

#endif /* H7_TEXFILTER_MODES_H */
