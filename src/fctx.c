/* fctx.c - fc_window(): the window context, filled once per window (#139). Part of the C module: #included by src/occ_cull.c
 * (one translation unit with occ.c); the host test (the retired test_fctx (#379)) builds it alone with FC_RD16 / FC_RD32 / FC_F redirected.
 * proj_view and the old half_tan did the same camera work about 2N + 2 times per window; now once, here. */
#include "fctx.h"
#pragma GCC push_options
#pragma GCC optimize("Os")


#ifndef FC_RD16
#define FC_RD16(a) (*(volatile const uint16_t *)(uintptr_t)(a))
#define FC_RD32(a) (*(volatile const uint32_t *)(uintptr_t)(a))
#define FC_F(a)    ((const float *)(uintptr_t)(a))
#endif
#define FC_WIN_WORDS   0x2FC6C0u    /* g_rasterizer_window: +0 mirror kind, +2 window index (render_window_index 0x2FC6C2) */
#define FC_CAM_POS     0x2FC6C8u    /* rasterizer_camera: pos, fwd +0xC (0x2FC6D4), up +0x18 (0x2FC6E0) */
#define FC_FR_VERTS    0x2FC7FCu    /* rasterizer_frustum world_vertices[5] */
#define FC_PLAYERS     0x2FAD20u    /* g_local_player_info_ptr: [ptr + 0x24] = local player count */
#define FC_FRAME_COUNT 0x1F8C70u    /* g_frame_count */

struct fc_win fc_w;
#ifdef TELEM
uint32_t fc_wnd, fc_fills, fc_stale;
#endif

/* tangent of the half screen width: the far-plane corners (0 = the apex) against the camera basis; operations and order exactly the
 * retired half_tan of occ_objects.c (the host test compares bits) */
static float fc_half_tan(void)
{
    const float *pos = FC_F(FC_CAM_POS), *f = pos + 3, *u = pos + 6, *fr = FC_F(FC_FR_VERTS);
    float rt[3], tmax = 0.0f;
    uint32_t k;
    __asm__("" : "+r"(f) : : );                 /* keep the camera pointer in a register: disp8 loads, not 25 absolute ones */
    pos = f - 3; u = f + 3;
    rt[0] = f[1] * u[2] - f[2] * u[1]; rt[1] = f[2] * u[0] - f[0] * u[2]; rt[2] = f[0] * u[1] - f[1] * u[0];
    for (k = 1; k < 5u; k++) {
        float a = 0.0f, b = 0.0f, q;
        uint32_t j;
        for (j = 0; j < 3u; j++) { float v = fr[3 * k + j] - pos[j]; a += v * f[j]; b += v * rt[j]; }
        if (a > 0.0001f) { q = (b < 0.0f ? -b : b) / a; tmax = tmax > q ? tmax : q; }
    }
    return (tmax > 0.01f && tmax < 100.0f) ? tmax : 0.0f;
}

/* the player count word. guard = 0: exactly the asm's `mov eax, [0x2FAD20] / cmp word [eax + 0x24], 2 / jge` (signed, no NULL test: without the players
 * block, as on the loading screen, the stock read of the word at 0x24 decides; a 0 here let the hybrid upscale run on the loading screen, #408);
 * guard = 1: 0 without the block (fc_window) */
int32_t fc_players(int guard)
{
    uint32_t pg = FC_RD32(FC_PLAYERS);
    return (guard && !pg) ? 0 : (int16_t)FC_RD16(pg + 0x24u);
}

void fc_window(void)
{
    uint32_t w = FC_RD32(FC_WIN_WORDS);
    fc_w.mirror = (uint16_t)w;                 /* both window words in one read */
    fc_w.idx = (uint16_t)(w >> 16);
    fc_w.split = (uint16_t)fc_players(1) > 1u;
    fc_w.frame = FC_RD32(FC_FRAME_COUNT);
    fc_w.htan = fc_half_tan();
    if (!w) fc_w.htan_scr = fc_w.htan;         /* a screen window 0 */
    fc_w.ok = (uint8_t)proj_view(&fc_w.pv);
#ifdef TELEM
    fc_w.seq = fc_wnd;
    fc_fills++;
#else
    fc_w.seq++;                                /* nothing reads it in release; wraps to 0 after 2^32 windows */
#endif
}
#pragma GCC pop_options
