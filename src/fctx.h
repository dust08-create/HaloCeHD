/* fctx.h - the window context of the frame module (#139, parent #135): what the current render window looks like, computed ONCE
 * per window by fc_window() and read by everything that needs the camera view (shadows, the shadow LOD, the zoom test).
 * Consumers read fc_w directly; fc_window() is the only caller of hal proj_view. */
#ifndef H720_FCTX_H
#define H720_FCTX_H
#include <stdint.h>
#include "hal/proj.h"

struct fc_win {
    uint32_t seq;            /* window serial (TELEM: the window-begin count at fill; release: fill count, never 0 once filled); 0 = never filled */
    uint32_t frame;          /* g_frame_count at the fill */
    uint16_t mirror;         /* g_rasterizer_window +0 (0x2FC6C0): 1 = mirror window, 0 = screen */
    uint16_t idx;            /* render_window_index (0x2FC6C2): 0 = first screen, 1.. = split-screen players */
    uint8_t ok;              /* proj_view's verdict: 0 = mirror camera / < 4 frustum corners in front / degenerate view (pv is not usable) */
    uint8_t split;           /* the local player count (players_globals +0x24) is above 1 */
    uint16_t pad;
    proj_view_t pv;          /* the window's view (camera, basis, tangent box, screen bounds); valid when ok. pos / fwd also on a mirror camera */
    float htan;              /* tangent of the half screen width from the frustum corners; 0 = bad */
    float htan_scr;          /* htan of the last non-mirror window 0 (hy_zoomed asks at window begin, before this window's fill) */
};
extern struct fc_win fc_w;

/* once per window, at window start (occ_restore_win, after stock 0x800E0 has copied the window params) */
void fc_window(void);

#ifdef TELEM
extern uint32_t fc_wnd;      /* windows begun (gm_wb -> mm_window) */
extern uint32_t fc_fills, fc_stale;   /* fills done; consumer reads whose fc_w was not filled for the current window (must stay 0) */
#define FC_USE() do { if (fc_w.seq != fc_wnd) fc_stale++; } while (0)
#else
#define FC_USE() ((void)0)
#endif
#endif
