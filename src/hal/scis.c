/* L1 hal/scis (B1): the one mod scissor setter / clearer. Integer-only (-mgeneral-regs-only). Release: no mutable state;
 * TELEM: one state struct (the live-check counters, T4). Callers today: none in the ship state (SHD_RCV_SCIS 0); lights / sky keep
 * 43_lights' scis_n until the D6 routing slice. */
#include "scis.h"
#include "rt.h"
#include "gown.h"
#include "../stock/stock.h"
#ifdef DETCTR            /* (#796: no caller in the ship state; the live check scis_verify, a --det-ctr build's, was the only code that reached this module. CBMC: compile with -DDETCTR) */

static const int32_t scis_fill[4] = { 0, 0, 1, 1 };       /* the 1-px window D3D leaves unused windows at (scis_n .fl) */

static uint32_t scis_same(const int32_t *a, const int32_t *b) { return a[0] == b[0] && a[1] == b[1] && a[2] == b[2] && a[3] == b[3]; }
static void scis_vp_rect(stock_ptr_t dev, int32_t *o)
{
    struct stock_d3d_vp vp;
    stk_dev_vp(dev, &vp);
    o[0] = (int32_t)vp.x; o[1] = (int32_t)vp.y; o[2] = (int32_t)(vp.x + vp.w); o[3] = (int32_t)(vp.y + vp.h);
}
/* D3D's count now: > 1 = the hardware holds a multi-rect window set that a count-1 write would leave partly stale */
static uint32_t scis_count(stock_ptr_t dev) { struct stock_d3d_scis s; stk_dev_scis(dev, &s); return s.count; }

static void scis_write(uint32_t n, const int32_t (*rects)[4])
{
    gown_begin(GOR_SCIS);
    stk_d3d_set_scissors(n, 0u, rects);
    gown_end(GOR_SCIS, GO_SCIS);
}

uint32_t scis_set(const rect_rt_t *r, uint32_t n)
{
    int32_t buf[SCIS_MAX][4];
    rt_desc_t t;
    uint32_t i, k;
    if (!n || n > SCIS_MAX || !rt_current(&t)) return 0u;
    for (i = 0; i < n; i++) {
        if (r[i].rt != t.rt) return 0u;                                  /* made for another target (T2: the 197 class) */
        if (r[i].x0 < 0 || r[i].y0 < 0 || r[i].x0 >= r[i].x1 || r[i].y0 >= r[i].y1 ||
            r[i].x1 > (int32_t)t.w || r[i].y1 > (int32_t)t.h) return 0u;  /* leaves the bound target */
        buf[i][0] = r[i].x0; buf[i][1] = r[i].y0; buf[i][2] = r[i].x1; buf[i][3] = r[i].y1;
    }
    k = n;
    if (n < SCIS_MAX && scis_count(stk_dev()) > 1u)                     /* rewrite all 8 windows after a multi-rect set */
        for (; k < SCIS_MAX; k++) for (i = 0; i < 4u; i++) buf[k][i] = scis_fill[i];
    scis_write(k, (const int32_t (*)[4])buf);
    return 1u;
}

void scis_reset(void)
{
    int32_t buf[SCIS_MAX][4];
    stock_ptr_t dev = stk_dev();
    uint32_t i, k;
    if (!dev.va) return;
    if (scis_count(dev) <= 1u) { scis_write(0u, 0); return; }          /* count 0: D3D stores the viewport */
    scis_vp_rect(dev, buf[0]);
    for (k = 1; k < SCIS_MAX; k++) for (i = 0; i < 4u; i++) buf[k][i] = scis_fill[i];
    scis_write(SCIS_MAX, (const int32_t (*)[4])buf);
}

void scis_query(scis_view_t *out)
{
    struct stock_d3d_scis s;
    stock_ptr_t dev = stk_dev();
    int32_t vp[4];
    uint32_t i, k;
    out->kind = SCIS_NONE; out->n = 0;
    if (!dev.va) return;
    stk_dev_scis(dev, &s);
    scis_vp_rect(dev, vp);
    out->n = s.count > SCIS_MAX ? SCIS_MAX : s.count;
    for (i = 0; i < out->n; i++) {
        for (k = 0; k < 4u; k++) out->r[i][k] = s.rect[i][k];
        if (!scis_same(s.rect[i], vp) && !scis_same(s.rect[i], scis_fill)) out->kind = SCIS_SET;
    }
}

#ifdef DETCTR
/* live check (--det-ctr only, #796): ck[site][0] checks, [1] EXC, [2] SET; first violation of each kind latched with its frame */
struct scis_chk { uint32_t ck[SCS_N][3]; uint32_t first[2][8]; };
static struct scis_chk scis_C;
void scis_verify(enum scis_site site, uint32_t expect_none)
{
    scis_view_t v;
    rt_desc_t t = { 0u, 0u, 0u, 0u };
    uint32_t i, bad[2] = { 0u, 0u }, j;
    if ((uint32_t)site >= SCS_N) return;
    scis_query(&v);
    scis_C.ck[site][0]++;
    if (rt_current(&t))
        for (i = 0; i < v.n; i++) if (v.r[i][2] > (int32_t)t.w || v.r[i][3] > (int32_t)t.h) bad[0] = 1u;
    if (expect_none && v.kind != SCIS_NONE) bad[1] = 1u;
    for (j = 0; j < 2u; j++) {
        if (!bad[j]) continue;
        scis_C.ck[site][1u + j]++;
        if (!scis_C.first[j][0]) {
            scis_C.first[j][0] = 0x80000000u | (uint32_t)site | v.n << 8;
            scis_C.first[j][1] = stk_frame();
            scis_C.first[j][2] = (uint32_t)t.w | (uint32_t)t.h << 16;
            for (i = 0; i < 4u; i++) scis_C.first[j][3u + i] = (uint32_t)v.r[0][i];
        }
    }
}
#endif
#else
enum { H720_HAL_SCIS_UNUSED };                  /* (an empty translation unit without --det-ctr) */
#endif
