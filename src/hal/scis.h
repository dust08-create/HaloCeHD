/* L1 hal/scis: the ONE place in the mod that sets or clears a D3D scissor (D6; docs/modules/shadows.md). It keeps no
 * flag: what is in force is read from D3D (dev+0x22FC count, +0x227C rects; T1). Every write is its own gpu_own region
 * (GOR_SCIS, class GO_SCIS; T6). The NV2A keeps all 8 window rects; D3D writes only `count` of them, so after a multi-rect
 * scissor (D3D count > 1) every later write rewrites all 8 windows (unused ones = the 1-px (0,0) filler), as scis_n does. */
#ifndef H720_HAL_SCIS_H
#define H720_HAL_SCIS_H
#include <stdint.h>
#include "rect.h"

#define SCIS_MAX 8u
typedef enum { SCIS_NONE, SCIS_SET } scis_kind_t;
typedef struct { scis_kind_t kind; uint32_t n; int32_t r[SCIS_MAX][4]; } scis_view_t;

/* set n (1..8) rects of the bound target; 0 = refused, nothing written (n out of range, no target, a rect made for another
 * target, or one that leaves the bound target) */
uint32_t scis_set(const rect_rt_t *r, uint32_t n);
/* back to the viewport (count 0, or the 8-window rewrite after a multi-rect scissor) */
void scis_reset(void);
/* decoded from D3D: kind SCIS_NONE when every rect in force is the viewport or the 1-px filler window */
void scis_query(scis_view_t *out);

#ifdef DETCTR
/* --det-ctr live check (#796); was TELEM (the 197e sct_check generalised; shadows.md 3): expect_none = the caller's phase says no mod rect is in force.
 * Counts EXC (a rect exceeds the bound target) and SET (a rect where none is expected) per site; latches the first of each. */
enum scis_site { SCS_WALK_IN, SCS_BLUR, SCS_RDRAW, SCS_WALK_OUT, SCS_N };
void scis_verify(enum scis_site site, uint32_t expect_none);
#endif
#endif
