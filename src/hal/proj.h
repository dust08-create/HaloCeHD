/* L1 projection: world volumes/triangles to screen rectangles for shadows.
 * View setup uses the camera basis and frustum tangent box; volume projection,
 * receiver-triangle clipping and NDC/framebuffer conversion share that setup.
 * Light spheres/cones/unions and mode-4 light clips remain in sphere_scissor.
 * Float/SSE is allowed; callers save xmm0-7 in L0 thunks. No writable state. */
#ifndef H720_HAL_PROJ_H
#define H720_HAL_PROJ_H
#include <stdint.h>
#include "rect.h"
#include "../stock/stock.h"

typedef struct { float pos[3], fwd[3], up[3], right[3]; float tx0, ty1, tw, th; view_fb_t vp; } proj_view_t;
typedef enum { PROJ_NONE, PROJ_RECT, PROJ_FULL, PROJ_EMPTY } proj_res_t;
/* NONE: no projection (mirrored camera, < 4 frustum corners in front, degenerate view); RECT: *out is the bound;
 * FULL: nothing bounds it (the volume is behind the camera plane); EMPTY: no receiver triangle reaches the volume */

/* the window's view now (stock camera + frustum + screen bounds) */
uint32_t proj_view(proj_view_t *pv);
/* the shadow volume's 8 corners -> near-clipped hull box  */
proj_res_t proj_obb(const proj_view_t *pv, const struct stock_shadow *s, rect_ndc_t *out);
/* receiver triangles (u16 indices at idx, n triangles, positions at vb + i * stride) clipped to the shadow volume, union of the
 * projected pieces  */
proj_res_t proj_tris(const proj_view_t *pv, const struct stock_shadow *s, stock_ptr_t idx, uint32_t n, stock_ptr_t vb,
                     uint32_t stride, rect_ndc_t *out);
#endif
