/* SPDX-License-Identifier: MIT
 * texfilter_modes.h - #1124 Texture Filtering Slice 1: 6-mode packed descriptor header.
 *
 * Pure freestanding C99/C11 header (0 B release/playtest until wired by later slices).
 * 1 byte per mode descriptor:
 *   bits 0..1: aniso_shift (0 = 1x/stock, 1 = 2x, 2 = 4x -> max_aniso = 1u << shift)
 *   bit  2:    trilinear (0 = stock/bilinear, 1 = linear mip filtering)
 *   bit  3:    adaptive (1 = gated by #477 governor rung and planar-normal gate)
 *   bit  4:    hud_unmipped_skip (1 = fall back to DEFAULT on HUD or unmipped textures)
 *   bits 5..7: stage_mask (bitmask of NV2A texture stages 0..2 eligible for override)
 */
#ifndef H7_TEXFILTER_MODES_H
#define H7_TEXFILTER_MODES_H

typedef unsigned char texfilter_desc_t;
_Static_assert(sizeof(texfilter_desc_t) == 1u, "texfilter_desc_t must be 1 byte");

enum {
    H7_TEXFILTER_DEFAULT      = 0u, /* stock Halo filtering */
    H7_TEXFILTER_ANISO_2X     = 1u, /* 2x anisotropic, stage 0 */
    H7_TEXFILTER_ANISO_4X     = 2u, /* 4x anisotropic, stage 0 */
    H7_TEXFILTER_TRI_ANISO_2X = 3u, /* trilinear + 2x anisotropic, stages 0-1 */
    H7_TEXFILTER_TRI_ANISO_4X = 4u, /* trilinear + 4x anisotropic, stages 0-1 */
    H7_TEXFILTER_ADAPTIVE     = 5u, /* #477 governor-rung + planar-normal gated */
    H7_TEXFILTER_MODE_COUNT   = 6u
};

#define H7_TF_ANISO_MASK  0x03u
#define H7_TF_TRILINEAR   (1u << 2)
#define H7_TF_ADAPTIVE    (1u << 3)
#define H7_TF_HUD_SKIP    (1u << 4)
#define H7_TF_STAGE_SHIFT 5u
#define H7_TF_STAGE_MASK  0x07u

#define H7_TF_PACK(aniso_shift, tri, adapt, hud_skip, stages) \
    ((texfilter_desc_t)( \
        (((aniso_shift) & H7_TF_ANISO_MASK)) | \
        ((tri) ? H7_TF_TRILINEAR : 0u) | \
        ((adapt) ? H7_TF_ADAPTIVE : 0u) | \
        ((hud_skip) ? H7_TF_HUD_SKIP : 0u) | \
        ((((stages) & H7_TF_STAGE_MASK) << H7_TF_STAGE_SHIFT))))

static const texfilter_desc_t g_texfilter_modes[H7_TEXFILTER_MODE_COUNT] = {
    /* DEFAULT      */ H7_TF_PACK(0u, 0u, 0u, 0u, 0x0u),
    /* ANISO_2X     */ H7_TF_PACK(1u, 0u, 0u, 1u, 0x1u),
    /* ANISO_4X     */ H7_TF_PACK(2u, 0u, 0u, 1u, 0x1u),
    /* TRI_ANISO_2X */ H7_TF_PACK(1u, 1u, 0u, 1u, 0x3u),
    /* TRI_ANISO_4X */ H7_TF_PACK(2u, 1u, 0u, 1u, 0x3u),
    /* ADAPTIVE     */ H7_TF_PACK(2u, 1u, 1u, 1u, 0x3u)
};

_Static_assert(sizeof(g_texfilter_modes) == 6u, "6-mode table must be 6 bytes");

static inline unsigned int texfilter_max_aniso(texfilter_desc_t d)
{
    unsigned int sh = (unsigned int)d & H7_TF_ANISO_MASK;
    return 1u << (sh <= 2u ? sh : 0u);
}

static inline unsigned int texfilter_trilinear(texfilter_desc_t d)
{
    return ((unsigned int)d & H7_TF_TRILINEAR) != 0u;
}

static inline unsigned int texfilter_is_adaptive(texfilter_desc_t d)
{
    return ((unsigned int)d & H7_TF_ADAPTIVE) != 0u;
}

static inline unsigned int texfilter_skips_hud(texfilter_desc_t d)
{
    return ((unsigned int)d & H7_TF_HUD_SKIP) != 0u;
}

static inline unsigned int texfilter_stage_mask(texfilter_desc_t d)
{
    return ((unsigned int)d >> H7_TF_STAGE_SHIFT) & H7_TF_STAGE_MASK;
}

/* Pure inline descriptor lookup:
 *   - Clamps out-of-range mode safely to H7_TEXFILTER_DEFAULT.
 *   - Skips aniso/trilinear on HUD or unmipped textures.
 *   - For H7_TEXFILTER_ADAPTIVE, enforces planar-normal gate and #477 governor rung:
 *       rung 0 -> TRI_ANISO_4X, rung 1 -> TRI_ANISO_2X, rung 2 -> ANISO_2X, rung >= 3 -> DEFAULT.
 */
static inline texfilter_desc_t texfilter_desc(unsigned int mode,
                                              unsigned int gov_rung,
                                              unsigned int is_hud_or_unmipped,
                                              unsigned int normal_dot_ok)
{
    texfilter_desc_t d;
    if (mode >= H7_TEXFILTER_MODE_COUNT)
        return g_texfilter_modes[H7_TEXFILTER_DEFAULT];
    d = g_texfilter_modes[mode];
    if (is_hud_or_unmipped && texfilter_skips_hud(d))
        return g_texfilter_modes[H7_TEXFILTER_DEFAULT];
    if (texfilter_is_adaptive(d)) {
        if (!normal_dot_ok)
            return g_texfilter_modes[H7_TEXFILTER_DEFAULT];
        if (gov_rung == 0u)
            return g_texfilter_modes[H7_TEXFILTER_TRI_ANISO_4X];
        if (gov_rung == 1u)
            return g_texfilter_modes[H7_TEXFILTER_TRI_ANISO_2X];
        if (gov_rung == 2u)
            return g_texfilter_modes[H7_TEXFILTER_ANISO_2X];
        return g_texfilter_modes[H7_TEXFILTER_DEFAULT];
    }
    return d;
}

#endif /* H7_TEXFILTER_MODES_H */
