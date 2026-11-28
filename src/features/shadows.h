/* L3 features/shadows: the object-shadow cost reduction (design docs/modules/shadows.md; manifest shadows.json).
 * ALWAYS ON (D-arch-8): no option, no release runtime switch. Entries are cdecl, called only from the L0 thunks in
 * src/stock/thunks_shadows.asm (one per patch-table row owned by 'shadows'); each thunk saves the integer registers, EFLAGS and
 * xmm0-7 (occ_xsave) around the call. */
#ifndef H720_FEATURES_SHADOWS_H
#define H720_FEATURES_SHADOWS_H
#include <stdint.h>

/* 0x5B151, before the stock receiver walk 0x54430: shadow = the shadow struct (EBX - 0x34) */
void shd_walk_begin(uint32_t shadow);
/* 0x5B151, after the walk returned */
void shd_walk_end(void);
/* 0x6AB70: 1 = run the stock blur 0x6A630 (RT 2 -> RT 3), 0 = skip it */
uint32_t shd_blur_wanted(void);
/* 0x6AB78: the texture index the receivers sample (stock MOV ECX, 3): 3 = the blurred RT 3, 2 = RT 2 when the blur was skipped */
uint32_t shd_tex_index(void);
/* 0x6B04B: receiver draw 0x7A3D0 (EAX = triangles, stdcall(list id, first, vb descriptor)): 1 = draw (the thunk chains to the
 * culler's o3_sub), 0 = skip (no triangle reaches the shadow volume: no pixel would change) */
uint32_t shd_rdraw(uint32_t tris, uint32_t list, uint32_t first, uint32_t desc);
/* task 215 (S3 shadow batch, src/shd_batch.c): rank (volume rect's larger side, window px; 0xFFFF = not a plain rect) | bit 16 blur
 * skipped, for a shadow struct whose r is set; no state change */
uint32_t shd_rank(uint32_t shadow);

/* cost / outcome counters (cumulative, wrap): the module's report to the cost model (shadows.md 4); read through shd_stats */
enum shd_stat { SST_BLUR_SKIP, SST_BLUR_KEPT, SST_RCV_SKIP, SST_RCV_CLIP, SST_RCV_PM, SST_VOL_PM, SST_VOL_N, SST_CLIP_CYC, SST_N };
#endif
