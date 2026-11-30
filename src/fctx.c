/* fctx.c - fc_window(): the window context, filled once per window (#139). Part of the C module: #included by src/occ_cull.c
 * (one translation unit with occ.c); the host test (tests/host/test_fctx.py) builds it alone with FC_RD16 / FC_RD32 redirected.
 * proj_view and the old half_tan did the same camera work about 2N + 2 times per window; now once, here. */
#include "fctx.h"
#include "hal/fmath.h"

#ifndef FC_RD16
#define FC_RD16(a) (*(volatile const uint16_t *)(uintptr_t)(a))
#define FC_RD32(a) (*(volatile const uint32_t *)(uintptr_t)(a))
#endif
#define FC_WIN_WORDS   0x2FC6C0u    /* g_rasterizer_window: +0 mirror kind, +2 window index (render_window_index 0x2FC6C2) */
#define FC_PLAYERS     0x2FAD20u    /* g_local_player_info_ptr: [ptr + 0x24] = local player count */
#define FC_FRAME_COUNT 0x1F8C70u    /* g_frame_count */

struct fc_win fc_w;
#ifdef TELEM
uint32_t fc_wnd, fc_fills, fc_stale;
#endif

/* tangent of the half screen width: the far-plane corners (0 = the apex) against the camera basis; operations and order exactly the
 * retired half_tan of occ_objects.c (the host test compares bits) */
static float fc_half_tan(const struct stock_cam *c)
{
    float rt[3], tmax = 0.0f;
    uint32_t k;
    rt[0] = c->fwd[1] * c->up[2] - c->fwd[2] * c->up[1];
    rt[1] = c->fwd[2] * c->up[0] - c->fwd[0] * c->up[2];
    rt[2] = c->fwd[0] * c->up[1] - c->fwd[1] * c->up[0];
    for (k = 1; k < 5u; k++) {
        float a = 0.0f, b = 0.0f, ab;
        uint32_t j;
        for (j = 0; j < 3u; j++) { float v = c->frv[k][j] - c->pos[j]; a += v * c->fwd[j]; b += v * rt[j]; }
        ab = b < 0.0f ? -b : b;
        if (a > 0.0001f) tmax = maxf(tmax, ab / a);
    }
    return (tmax > 0.01f && tmax < 100.0f) ? tmax : 0.0f;
}

void fc_window(void)
{
    struct stock_cam c;
    uint32_t pg, i;
    stk_cam(&c);
    fc_w.mirror = FC_RD16(FC_WIN_WORDS);
    fc_w.idx = FC_RD16(FC_WIN_WORDS + 2u);
    pg = FC_RD32(FC_PLAYERS);
    fc_w.split = pg && FC_RD16(pg + 0x24u) > 1u;
    fc_w.frame = FC_RD32(FC_FRAME_COUNT);
    fc_w.htan = fc_half_tan(&c);
    if (!fc_w.mirror && !fc_w.idx) fc_w.htan_scr = fc_w.htan;
    if (c.mirrored) for (i = 0; i < 3u; i++) { fc_w.pv.pos[i] = c.pos[i]; fc_w.pv.fwd[i] = c.fwd[i]; }   /* the LOD reads these on a mirror camera too */
    fc_w.ok = (uint8_t)proj_view(&fc_w.pv);
#ifdef TELEM
    fc_w.seq = fc_wnd;
    fc_fills++;
#else
    if (!++fc_w.seq) fc_w.seq = 1u;
#endif
}
