/* fctx.h - the filler of the window context (#139, parent #135): fc_window() computes fc_w ONCE per window; fc_w itself (struct,
 * extern, FC_USE) is the read-only view in hal/fctx.h, which every consumer reads. fc_window() is the only caller of hal proj_view. */
#ifndef H720_FCTX_H
#define H720_FCTX_H
#include "hal/fctx.h"

/* once per window, at window start (occ_restore_win, after stock 0x800E0 has copied the window params) */
void fc_window(void);

/* the local player count word read live (guard 0: as the stock code reads it, with no NULL test, so without the players block it is the word at
 * 0x24; guard 1: 0 without the block): one read. fc_w.split is per window and stale at the HUD / cinematic hooks (gpu_hybrid.c); the cell 0x2FAD20 is
 * spelled only here (docs/modules/pure.tsv). */
int32_t fc_players(int guard);

/* cut-guarded medium-horizon row extrapolation (out_R = cur_R + kf * (cur_R - prev_R)); returns 1 if continuous, 0 on cut/first frame */
uint32_t fc_pred_extrap_rows(const float cur_R[4][4], uint32_t frame_no, uint32_t frame_us, float out_R[4][4]);
#endif
