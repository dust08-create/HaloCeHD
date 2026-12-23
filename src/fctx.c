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
fc_pred_t fc_pred;
static uint32_t fc_pred_last_us, fc_pred_r_fno;
static uint8_t  fc_pred_have, fc_pred_r_have;
#ifdef TELEM
uint32_t fc_wnd, fc_fills, fc_stale;
uint32_t fc_pred_updates, fc_pred_cuts;
#endif

#define FC_PRED_CUT_COS   0.90f     /* dot(cur_fwd, prev_fwd) < 0.90 (~25.8 deg) -> cut */
#define FC_PRED_TELE_SQ   16.0f     /* dist^2(cur_pos, prev_pos) > 16 (> 4.0 u/frame) -> teleport */
#define FC_PRED_KF_DEF    7.5f      /* default 0.25 s multiplier at 30 FPS before frame_us is supplied */
#define FC_PRED_KF_MAX    12.0f

static float fc_pred_dot3(const float a[3], const float b[3])
{
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

static float fc_pred_kf(uint32_t frame_us)
{
    float kf = 250000.0f / (float)(frame_us > 1000u ? frame_us : 33333u);
    if (kf > FC_PRED_KF_MAX) kf = FC_PRED_KF_MAX;
    if (kf < 0.0f) kf = 0.0f;
    return kf;
}

static void fc_pred_norm3(const float src[3], float dst[3])
{
    float l2 = fc_pred_dot3(src, src);
    if (l2 > 1e-8f) {
        float inv;
#ifdef H7_FCTX_HOSTTEST
        inv = 1.0f / __builtin_sqrtf(l2);
#else
        float s;
        __asm__("sqrtss %1, %0" : "=x"(s) : "x"(l2));
        inv = 1.0f / s;
#endif
        dst[0] = src[0] * inv; dst[1] = src[1] * inv; dst[2] = src[2] * inv;
    } else {
        dst[0] = fc_pred.fwd[0]; dst[1] = fc_pred.fwd[1]; dst[2] = fc_pred.fwd[2];
    }
}

static void fc_pred_update(void)
{
    const float *cp = fc_w.pv.pos, *cf = fc_w.pv.fwd;
    uint32_t df = fc_w.frame - fc_pred.frame;
    uint32_t j;
    if (fc_w.split) {
        for (j = 0u; j < 3u; j++) {
            fc_pred.pos[j] = fc_pred.pos_n1[j] = fc_pred.pos_n2[j] = fc_pred.pos_med[j] = cp[j];
            fc_pred.fwd[j] = fc_pred.fwd_med[j] = cf[j];
            fc_pred.vel_pos[j] = fc_pred.vel_fwd[j] = 0.0f;
        }
        fc_pred.seq = fc_w.seq; fc_pred.frame = fc_w.frame;
        fc_pred.valid = 0u; fc_pred.cut = 0u; fc_pred.reserved = 0u; fc_pred.kf_med = 0.0f;
        fc_pred_have = 0u;
        return;
    }
    if (fc_pred_have && (df == 1u || df == 2u)) {
        float dpx = cp[0] - fc_pred.pos[0], dpy = cp[1] - fc_pred.pos[1], dpz = cp[2] - fc_pred.pos[2];
        float d2 = dpx * dpx + dpy * dpy + dpz * dpz;
        float dot = fc_pred_dot3(cf, fc_pred.fwd);
        if (!(dot >= FC_PRED_CUT_COS) || !(d2 <= FC_PRED_TELE_SQ)) {
            for (j = 0u; j < 3u; j++) {
                fc_pred.vel_pos[j] = fc_pred.vel_fwd[j] = 0.0f;
                fc_pred.pos_n1[j] = fc_pred.pos_n2[j] = fc_pred.pos_med[j] = cp[j];
                fc_pred.fwd_med[j] = cf[j];
            }
            fc_pred.valid = 0u; fc_pred.cut = 1u; fc_pred.kf_med = 0.0f;
#ifdef TELEM
            fc_pred_cuts++;
#endif
        } else {
            float inv_df = (df == 2u) ? 0.5f : 1.0f;
            float kf = fc_pred_last_us ? fc_pred_kf(fc_pred_last_us) : FC_PRED_KF_DEF;
            float fm[3];
            for (j = 0u; j < 3u; j++) {
                float vp = (cp[j] - fc_pred.pos[j]) * inv_df;
                float vf = (cf[j] - fc_pred.fwd[j]) * inv_df;
                fc_pred.vel_pos[j] = vp;
                fc_pred.vel_fwd[j] = vf;
                fc_pred.pos_n1[j] = cp[j] + vp;
                fc_pred.pos_n2[j] = cp[j] + 2.0f * vp;
                fc_pred.pos_med[j] = cp[j] + kf * vp;
                fm[j] = cf[j] + kf * vf;
            }
            fc_pred_norm3(fm, fc_pred.fwd_med);
            fc_pred.valid = 1u; fc_pred.cut = 0u; fc_pred.kf_med = kf;
        }
    } else {
        uint8_t is_cut = fc_pred_have ? 1u : 0u;
        for (j = 0u; j < 3u; j++) {
            fc_pred.vel_pos[j] = fc_pred.vel_fwd[j] = 0.0f;
            fc_pred.pos_n1[j] = fc_pred.pos_n2[j] = fc_pred.pos_med[j] = cp[j];
            fc_pred.fwd_med[j] = cf[j];
        }
        fc_pred.valid = 0u; fc_pred.cut = is_cut; fc_pred.kf_med = 0.0f;
#ifdef TELEM
        if (is_cut) fc_pred_cuts++;
#endif
    }
    for (j = 0u; j < 3u; j++) { fc_pred.pos[j] = cp[j]; fc_pred.fwd[j] = cf[j]; }
    fc_pred.seq = fc_w.seq; fc_pred.frame = fc_w.frame; fc_pred.reserved = 0u;
    fc_pred_have = 1u;
#ifdef TELEM
    fc_pred_updates++;
#endif
}

uint32_t fc_pred_extrap_rows(const float cur_R[4][4], uint32_t frame_no, uint32_t frame_us, float out_R[4][4])
{
    uint32_t i, j, df = frame_no - fc_pred_r_fno;
    float kf = fc_pred_kf(frame_us);
    float kf_r;
    float dot = fc_pred_dot3(cur_R[3], fc_pred.world_R_prev[3]);
    float nn = fc_pred_dot3(cur_R[3], cur_R[3]);
    uint8_t is_cut = (!fc_pred_r_have || (df != 1u && df != 2u) || !(dot > FC_PRED_CUT_COS * nn) || (fc_pred_have && fc_pred.cut)) ? 1u : 0u;
    fc_pred_last_us = frame_us;
    if (is_cut) {
        kf = 0.0f;
        fc_pred.kf_med = 0.0f;
        if (fc_pred_r_have) {
            fc_pred.valid = 0u;
            fc_pred.cut = 1u;
        }
    }
    kf_r = is_cut ? 0.0f : ((df == 2u) ? (0.5f * kf) : kf);
    for (i = 0u; i < 16u; i++) {
        float w = cur_R[i >> 2][i & 3u];
        float o = w + kf_r * (w - fc_pred.world_R_prev[i >> 2][i & 3u]);
        out_R[i >> 2][i & 3u] = o;
        fc_pred.world_R_med[i >> 2][i & 3u] = o;
        fc_pred.world_R_prev[i >> 2][i & 3u] = w;
    }
    fc_pred_r_fno = frame_no;
    fc_pred_r_have = 1u;
    if (!is_cut) {
        fc_pred.kf_med = kf;
        for (j = 0u; j < 3u; j++)
            fc_pred.pos_med[j] = fc_pred.pos[j] + kf * fc_pred.vel_pos[j];
    }
    return is_cut ? 0u : 1u;
}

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
    if (!fc_w.mirror && !fc_w.idx && fc_w.ok)
        fc_pred_update();
}
#pragma GCC pop_options
