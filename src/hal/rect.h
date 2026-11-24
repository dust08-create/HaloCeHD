/* L1 rectangles carry their coordinate space in the type. Conversion requires
 * the bound target: rect_rt_from_fb rejects a 1280x720 window rectangle when
 * the 128x128 RT 2 is bound. See docs/modules/shadows.md. */
#ifndef H720_HAL_RECT_H
#define H720_HAL_RECT_H
#include <stdint.h>

/* fractions of the view (projection output, target-free); u to the right, v downward */
typedef struct { float u0, v0, u1, v1; } rect_ndc_t;
/* pixels of the window framebuffer (the window viewport, stock screen bounds), x1 / y1 exclusive */
typedef struct { int32_t x0, y0, x1, y1; } rect_fb_t;
/* pixels of ONE render target: made only by rect_rt_from_fb against the target bound then (rt = its colour surface), consumed
 * only by hal/scis, which refuses it when another target is bound or it leaves the target */
typedef struct { int32_t x0, y0, x1, y1; uint32_t rt; } rect_rt_t;
/* the window viewport in framebuffer pixels */
typedef struct { int32_t x, y, w, h; } view_fb_t;

_Static_assert(sizeof(rect_ndc_t) == 16u, "rect_ndc_t");
_Static_assert(sizeof(rect_fb_t) == 16u, "rect_fb_t");
_Static_assert(sizeof(rect_rt_t) == 20u, "rect_rt_t");

#define RECT_PAD_LO 2                   /* Projection padding: 2 px before, 3 px after */
#define RECT_PAD_HI 3

/* ndc -> framebuffer pixels: clamp(-1..2) * size (truncated), padded, clamped to the viewport; an empty result becomes 1 px at
 * the nearest edge (sphere_scissor .pix / .clamp2). Returns the area per mille of the viewport, or -1 if the viewport is empty. */
int32_t rect_fb_from_ndc(const rect_ndc_t *r, const view_fb_t *vp, rect_fb_t *out);
#endif
