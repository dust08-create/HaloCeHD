/* L1 hal/rt: the bound render target, read from D3D at use (T1: never a copy), and the one hal render-target setter. */
#ifndef H720_HAL_RT_H
#define H720_HAL_RT_H
#include <stdint.h>
#include "../stock/stock.h"
#include "rect.h"

/* the bound colour target: logical size (what D3D's viewport / scissor coordinates mean), window = the back buffer */
typedef struct { uint16_t w, h; uint8_t window; uint32_t rt; } rt_desc_t;

/* 1 and *out filled when a device and a colour target exist, else 0 */
uint32_t rt_current(rt_desc_t *out);
/* framebuffer rect -> the bound target's pixels: only when the window target is bound (fb space IS its space); clamped to the
 * target, x0 < x1 and y0 < y1 guaranteed on success. 0 = no rect (another target bound, empty after clamping). */
uint32_t rect_rt_from_fb(const rect_fb_t *r, const rt_desc_t *t, rect_rt_t *out);
/* the one hal render-target change: SetRenderTarget, the viewport = the whole new target, and no mod scissor survives it
 * (CBMC-proved property (a), tests/cbmc/). No mod path uses it yet (stock binds its own targets through 0x7E8A0). */
void rt_bind(stock_ptr_t colour, stock_ptr_t depth);
#endif
