/* task 201 D7 verifier trial (owner 11-20 18:42 'try it once'): CBMC bounded model check of hal/scis + hal/rt.
 * Properties  D7):
 *   (a) no scissor is left set across a render-target change made through hal (rt_bind);
 *   (b) a rect_rt_t never exceeds its target: rect_rt_from_fb's output, and every window D3D / the NV2A hold after any hal call.
 * Plus the layer's own contracts: every D3D scissor write inside a gpu_own region, never nested (T6 / R2); count <= 8.
 * The model below stands in for L0 stock/ (-DSTOCK_MODEL): D3D's scissor store as 0x181D50 does it (count 0 = ONE rect = the
 * viewport), the NV2A's 8 PERSISTENT window registers (a count-n write leaves windows n..7 as they were: why scis_n rewrites all 8),
 * SetViewport ending in SetScissors(0) (0x181922), and a SetRenderTarget that does NOT touch the scissor (worst case).
 * Run: tests/cbmc/run.sh (cbmc 5.95). Not in the gate: the gate decision is the owner's (D7). */
#include <stdint.h>
#include "../../src/stock/stock.h"
#include "../../src/hal/rt.h"
#include "../../src/hal/scis.h"
#include "../../src/hal/gown.h"

int32_t nondet_s32(void);
uint32_t nondet_u32(void);
#ifndef STEPS
#define STEPS 3                         /* hal calls in sequence (any order of the four ops) */
#endif
#define DEV 0x80E00000u
#define NSURF 3u                        /* 0 = the back buffer (window), 1..2 = other targets (RT 2 / RT 3 class) */
static const uint32_t surf_va[NSURF] = { DEV + STK_DEV_BACKBUF, 0x80F00000u, 0x80F10000u };
static uint32_t sw[NSURF], sh[NSURF];  /* surface sizes (nondet) */
static uint32_t m_rt;                   /* bound colour surface */
static struct stock_d3d_vp m_vp;
static struct stock_d3d_scis m_sc;      /* D3D's stored state */
static int32_t hw[8][4];                /* NV2A window registers */
static int gown_open, writes;

static int surf_of(uint32_t va) { for (int i = 0; i < (int)NSURF; i++) if (surf_va[i] == va) return i; return -1; }
uint32_t stk_rd32(stock_ptr_t p)
{
    int i;
    if (p.va == DEV + STK_DEV_RT) return m_rt;
    if (p.va == DEV + STK_DEV_BACKBUF_LOG + STK_SURF_SIZE) return (sw[0] - 1u) | (sh[0] - 1u) << 12;
    /* Format of a LINEAR surface: log2 size fields 0 (CBMC trial finding 1: a 1x1 linear surface has Size 0, which rt_dims reads
     * as 'swizzled' and decodes from Format: right only because these fields are 0 for linear surfaces) */
    if (p.va == DEV + STK_DEV_BACKBUF_LOG + STK_SURF_FORMAT) return 0u;
    for (i = 0; i < (int)NSURF; i++) {
        if (p.va == surf_va[i] + STK_SURF_SIZE) return (sw[i] - 1u) | (sh[i] - 1u) << 12;
        if (p.va == surf_va[i] + STK_SURF_FORMAT) return 0u;
    }
    __CPROVER_assert(0, "hal reads only modelled stock memory");
    return 0u;
}
uint16_t stk_rd16(stock_ptr_t p) { (void)p; __CPROVER_assert(0, "unmodelled"); return 0; }
float stk_rdf(stock_ptr_t p) { (void)p; __CPROVER_assert(0, "unmodelled"); return 0; }
stock_ptr_t stk_dev(void) { return stk_ptr(DEV); }
uint32_t stk_frame(void) { return 7u; }
void stk_dev_scis(stock_ptr_t dev, struct stock_d3d_scis *o) { (void)dev; *o = m_sc; }
void stk_dev_vp(stock_ptr_t dev, struct stock_d3d_vp *o) { (void)dev; *o = m_vp; }
void stk_d3d_set_scissors(uint32_t n, uint32_t exclusive, const int32_t (*rects)[4])
{
    uint32_t i, k;
    __CPROVER_assert(gown_open == 1, "T6: every scissor write inside a gpu_own region");
    __CPROVER_assert(n <= 8u, "count <= 8");
    __CPROVER_assert(exclusive == 0u, "inclusive windows only");
    writes++;
    if (n == 0u) {
        m_sc.rect[0][0] = (int32_t)m_vp.x; m_sc.rect[0][1] = (int32_t)m_vp.y;
        m_sc.rect[0][2] = (int32_t)(m_vp.x + m_vp.w); m_sc.rect[0][3] = (int32_t)(m_vp.y + m_vp.h);
        for (k = 0; k < 4u; k++) hw[0][k] = m_sc.rect[0][k];
        m_sc.count = 1u;
    } else {
        for (i = 0; i < n; i++) for (k = 0; k < 4u; k++) { m_sc.rect[i][k] = rects[i][k]; hw[i][k] = rects[i][k]; }
        m_sc.count = n;
    }
    m_sc.exclusive = exclusive;
}
void stk_d3d_set_rt(stock_ptr_t colour, stock_ptr_t depth) { (void)depth; m_rt = colour.va; }
void stk_d3d_set_vp(const struct stock_d3d_vp *vp)
{
    m_vp = *vp;
    gown_open++; stk_d3d_set_scissors(0u, 0u, 0); gown_open--;   /* (D3D's own call, 0x181922: not a mod region) */
}
void stk_dev_vp_unused(void);
void stk_shadow(stock_ptr_t p, struct stock_shadow *o) { (void)p; (void)o; }
void stk_cam(struct stock_cam *o) { (void)o; }
stock_ptr_t stk_bsp_ib(void) { return stk_ptr(0u); }
uint32_t stk_slot_base(uint32_t list) { (void)list; return 0u; }
int32_t stk_vtype_stride(uint32_t t) { (void)t; return 0; }
void gown_begin(uint32_t region) { __CPROVER_assert(gown_open == 0, "R2: no nested region"); __CPROVER_assert(region == GOR_SCIS, "region id"); gown_open = 1; }
void gown_end(uint32_t region, uint32_t cls) { __CPROVER_assert(gown_open == 1 && region == GOR_SCIS && cls == GO_SCIS, "region end"); gown_open = 0; }

static int filler(const int32_t *r) { return r[0] == 0 && r[1] == 0 && r[2] == 1 && r[3] == 1; }
static int is_vp(const int32_t *r) { return r[0] == (int32_t)m_vp.x && r[1] == (int32_t)m_vp.y && r[2] == (int32_t)(m_vp.x + m_vp.w) && r[3] == (int32_t)(m_vp.y + m_vp.h); }
static int bound(void) { int i = surf_of(m_rt); __CPROVER_assume(i >= 0); return i; }
/* (b) observable: every window the NV2A holds lies inside the bound target */
static void windows_inside(void)
{
    int b = surf_of(m_rt);
    for (int i = 0; i < 8; i++)
        __CPROVER_assert(hw[i][0] >= 0 && hw[i][1] >= 0 && hw[i][2] <= (int32_t)sw[b] && hw[i][3] <= (int32_t)sh[b], "(b) no window exceeds the bound target");
}

int main(void)
{
    int i, k, step;
    for (i = 0; i < (int)NSURF; i++) {
        sw[i] = nondet_u32(); sh[i] = nondet_u32();
        __CPROVER_assume(sw[i] >= 1u && sw[i] <= 4096u && sh[i] >= 1u && sh[i] <= 4096u);
    }
    i = (int)(nondet_u32() % NSURF); m_rt = surf_va[i];
    /* initial state of the hal world: viewport inside the target; D3D's rects = windows 0..count-1, inside the target;
     * windows count..7 = the filler (what D3D's defaults and scis_n leave there) */
    m_vp.x = nondet_u32(); m_vp.y = nondet_u32(); m_vp.w = nondet_u32(); m_vp.h = nondet_u32();
    __CPROVER_assume(m_vp.w >= 1u && m_vp.h >= 1u && m_vp.x <= sw[i] && m_vp.y <= sh[i] && m_vp.w <= sw[i] - m_vp.x && m_vp.h <= sh[i] - m_vp.y);
    m_sc.count = nondet_u32(); __CPROVER_assume(m_sc.count >= 1u && m_sc.count <= 8u); m_sc.exclusive = 0u;
    for (k = 0; k < 8; k++) {
        if ((uint32_t)k < m_sc.count) {
            for (int j = 0; j < 4; j++) hw[k][j] = m_sc.rect[k][j] = nondet_s32();
            __CPROVER_assume(hw[k][0] >= 0 && hw[k][1] >= 0 && hw[k][0] < hw[k][2] && hw[k][1] < hw[k][3] &&
                             hw[k][2] <= (int32_t)sw[i] && hw[k][3] <= (int32_t)sh[i]);
        } else { hw[k][0] = 0; hw[k][1] = 0; hw[k][2] = 1; hw[k][3] = 1; }
    }
    for (step = 0; step < STEPS; step++) {
        uint32_t op = nondet_u32() % 4u;
        if (op == 0u) {                                     /* a framebuffer rect through the typed conversion */
            rect_fb_t fb = { nondet_s32(), nondet_s32(), nondet_s32(), nondet_s32() };
            rt_desc_t t; rect_rt_t r;
            if (rt_current(&t) && rect_rt_from_fb(&fb, &t, &r)) {
                int b = bound();
                __CPROVER_assert(r.x0 >= 0 && r.y0 >= 0 && r.x0 < r.x1 && r.y0 < r.y1 && r.x1 <= (int32_t)sw[b] && r.y1 <= (int32_t)sh[b] && r.rt == m_rt,
                                 "(b) rect_rt_from_fb stays inside its target");
                (void)scis_set(&r, 1u);
            }
        } else if (op == 1u) {                              /* anything a caller could hand in */
            rect_rt_t r[8];
            uint32_t n = nondet_u32();
            __CPROVER_assume(n <= 9u);
            for (k = 0; k < 8; k++) { r[k].x0 = nondet_s32(); r[k].y0 = nondet_s32(); r[k].x1 = nondet_s32(); r[k].y1 = nondet_s32(); r[k].rt = nondet_u32(); }
            if (scis_set(r, n))                             /* (c) T2: a rect made for another target is never applied */
                for (k = 0; k < (int)n && k < 8; k++) __CPROVER_assert(r[k].rt == m_rt, "(c) scis_set applies only rects of the bound target");
        } else if (op == 2u) {
            scis_reset();
        } else {                                            /* (a) a render-target change through hal */
            uint32_t s = nondet_u32() % NSURF;
            scis_view_t v;
            rt_bind(stk_ptr(surf_va[s]), stk_ptr(0u));
            for (k = 0; k < 8; k++) __CPROVER_assert(is_vp(hw[k]) || filler(hw[k]), "(a) no scissor left set after rt_bind (all 8 windows)");
            __CPROVER_assert(m_vp.x == 0u && m_vp.y == 0u && m_vp.w == sw[s] && m_vp.h == sh[s], "(a) viewport = the whole new target");
            scis_query(&v);
            __CPROVER_assert(v.kind == SCIS_NONE, "(a) scis_query agrees: nothing set");
        }
        windows_inside();
        __CPROVER_assert(gown_open == 0, "no region left open");
    }
#ifdef DETCTR
    scis_verify(SCS_RDRAW, 0u);
#endif
    return 0;
}
