/* hal/fctx.h - the READ side of the window context (#139, parent #135): what the current render window looks like. fc_w is defined and
 * filled once per window by fc_window() (src/fctx.c, declared in src/fctx.h); features read it here and never write it. */
#ifndef H720_HAL_FCTX_H
#define H720_HAL_FCTX_H
#include <stdint.h>
#include "proj.h"

struct fc_win {
    uint32_t seq;            /* window serial (TELEM: the window-begin count at the fill; release: the fill count, unread); 0 = never filled */
    uint32_t frame;          /* g_frame_count at the fill */
    uint16_t mirror;         /* g_rasterizer_window +0 (0x2FC6C0): 1 = mirror window, 0 = screen */
    uint16_t idx;            /* render_window_index (0x2FC6C2): 0 = first screen, 1.. = split-screen players */
    uint8_t ok;              /* proj_view's verdict: 0 = mirror camera / < 4 frustum corners in front / degenerate view (pv is not usable) */
    uint8_t split;           /* the local player count (players_globals +0x24) is above 1 */
    uint16_t pad;
    proj_view_t pv;          /* pv.pos/fwd/up/right (the camera basis) are valid for every window whose camera is not mirrored, ok or not
                              * (proj_view fills them before its n < 4 / degenerate returns; occ_frame, #196, only runs for such windows:
                              * occ_active.pre skips CAM_MIRROR). pv.tx0/ty1/tw/th/vp (tangent box, screen bounds) only when ok: test ok first */
    float htan;              /* tangent of the half screen width from the frustum corners; 0 = bad */
    float htan_scr;          /* htan of the last non-mirror window 0 (hy_zoomed asks at window begin, before this window's fill) */
};
extern struct fc_win fc_w;

/* Shared multi-horizon camera & player-movement predictor (#1206 Slice 6a).
 * Updated once per primary non-mirror screen window by fc_window() in src/fctx.c;
 * features read fc_pred and never duplicate camera history or extrapolation math. */
typedef struct fc_pred_s {
    uint32_t seq;                /* matches fc_w.seq when updated for the current primary window (staleness guard) */
    uint32_t frame;              /* fc_w.frame (g_frame_count) of the latest sample */
    uint8_t  valid;              /* 1 = continuous motion observed; 0 = cut/teleport/map switch/split-screen */
    uint8_t  cut;                /* 1 = latest step triggered cut/teleport suppression */
    uint16_t reserved;           /* always 0 */
    float pos[3];                /* current primary camera position (fc_w.pv.pos) */
    float vel_pos[3];            /* per-frame camera/player translation delta (pos - prev_pos; 0 on cut) */
    float fwd[3];                /* current primary camera forward vector (fc_w.pv.fwd) */
    float vel_fwd[3];            /* per-frame forward turn delta (fwd - prev_fwd; 0 on cut) */
    float pos_n1[3];             /* short horizon (N+1, +1 frame) predicted camera position */
    float pos_n2[3];             /* short horizon (N+2, +2 frames) predicted camera position */
    float pos_med[3];            /* medium horizon (0.25 s, kf_med <= 12) predicted camera position */
    float fwd_med[3];            /* normalized medium-horizon predicted forward vector */
    float kf_med;                /* 0.25 s frame multiplier (250000 / frame_us, clamped [0, 12]; 0 on cut) */
    float world_R_prev[4][4];    /* previous frame's world->clip rows for fc_pred_extrap_rows() */
    float world_R_med[4][4];     /* extrapolated medium-horizon world->clip rows */
} fc_pred_t;
extern fc_pred_t fc_pred;

#ifdef TELEM
extern uint32_t fc_wnd;      /* windows begun (gm_wb -> mm_window) */
extern uint32_t fc_fills, fc_stale;   /* fills done; consumer reads whose fc_w was not filled for the current window (must stay 0) */
extern uint32_t fc_pred_updates, fc_pred_cuts;   /* primary fc_pred updates; cut/teleport suppressions */
#define FC_USE() do { if (fc_w.seq != fc_wnd) fc_stale++; } while (0)
#else
#define FC_USE() ((void)0)
#endif
#endif
