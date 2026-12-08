/* occ_cull.c - level culling: BSP occluder ranges, undo log (occ_restore), tri_exact / tri_hidden, occ_cull_ranges.
 * Part of the C module: #included by src/occ.c (one translation unit; the shared types, globals and
 * helpers are declared there and in the files included before this one). */
#include "helpers.h"
#include "fctx.c"                    /* the window context fc_w, filled at window start (occ_restore_win) */
/* ------------------------------------------------------------------------------------
 * CULLING
 *   occ_bsp_range  early occluder pass (asm walks BSP1's surface lists with 0x54010 at the
 *                    start of render_objects): rasterize + remember the range
 *   occ_cull_ranges after BSP1 was submitted (its indices are copied into the push buffer):
 *                    every remembered triangle that is hidden becomes degenerate (i,i,i) in
 *                    Halo's dynamic index buffer, so the later env passes skip its pixels;
 *                    the originals are logged and put back by occ_restore (end of frame /
 *                    next window), never left behind
 *   occ_sphere, occ_aabb: hidden tests for objects, lights, shadow volumes
 * ------------------------------------------------------------------------------------ */
#define MAXR 1024
struct range { u16 *idx; u32 ntri; const u8 *vb; u32 stride; u32 vcount; u16 *cidx; u32 cn; };
static struct range rng[MAXR];
static u32 nrng;
static u8 occ_rng_alpha[MAXR];            /* the range's shader is alpha tested (SEAM leaves those to stage 5) */
struct ulog { u16 *p; u16 a, b, c, pad; };
struct ulog *occ_log;                 /* set by asm (pool), occ_log_cap entries */
u32 occ_log_cap, occ_log_n;

static const u8 *range_hidbytes(const struct range *g);
void occ_bsp_range(u16 *idx, u32 ntri, const u8 *vb, u32 stride, u32 alpha)
{
    CV_SCOPE(CV_WALK);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    T0D_EV(2);
    if (!occ_valid || !idx || !vb) return;
    if (nrng < MAXR) {
        rng[nrng].idx = idx; rng[nrng].ntri = ntri; rng[nrng].vb = vb; rng[nrng].stride = stride; rng[nrng].vcount = occ_vcount; rng[nrng].cidx = 0; rng[nrng].cn = 0;
        occ_rng_alpha[nrng] = alpha != 0;
#ifdef TELEM
        DEV_WORK(t0d_ra[nrng] = alpha ? 1 : 0);
#endif
        if (!alpha) d_osk = range_hidbytes(&rng[nrng]);
        nrng++;
    }
    occ_draw(idx, ntri, vb, stride, alpha ? 2 : 0);
    d_osk = 0;
}

/* safety: Halo's dynamic index buffer the log points into */
#define DYN_IB ((*(const u32 *)0x27FBB0) ? *(const u32 *)(*(const u32 *)0x27FBB0 + 4) : 0)
static u32 log_ib;
u32 occ_restore_drop;
u32 occ_early;                        /* early cull + compact lists valid */
void occ_restore(void)
{
    CV_SCOPE(CV_RESTORE);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    u32 i;
    occ_chk_i = 0;
    occ_early = 0;
    if (occ_log_n && (log_ib == 0 || DYN_IB != log_ib)) {   /* buffer replaced (map change): */
        occ_restore_drop++;                                  /* never write into it */
        occ_log_n = 0;
    }
    for (i = 0; i < occ_log_n; i++) { u16 *p = occ_log[i].p; p[0] = occ_log[i].a; p[1] = occ_log[i].b; p[2] = occ_log[i].c; }
    occ_log_n = 0;
#ifdef OCC_HYB
    hyb_snap();                           /* the window's occluder ranges (Halo's lists restored) for the next frame's GPU pass */
#endif
    nrng = 0;
}
/* window start (occ_collect, asm; its FIRST call, before any of occ_collect's gates, so it runs for every rendered window, BSP or not): the window
 * context first (stock 0x800E0 has copied the window params), then SEAM's window snapshot (#305: occ_frame, which used to take it, is skipped
 * for a BSP-less shot), then the undo of the last window. Not occ_restore itself: the Present call (occ_pub) restores too and must not fill. */
void occ_restore_win(void)
{
    extern void seam_frame_begin(void);
    fc_window();
    seam_frame_begin();                   /* (one byte compare while g_seam_on is 0) */
    occ_restore();
}

/* exact triangle test, for level triangles whose BOX was not hidden (long thin ones
 * have boxes far bigger than themselves): every texel the triangle can touch, grown by one texel
 * (as the box rule: occluder texels are written from their centre), must be nearer than need.
 * Texel centre p belongs to the grown triangle when every edge E_i(p) >= -1.5 (|A_i| + |B_i|)
 * (half a texel to touch the texel's square + one texel of growth). Rows are solved as spans;
 * tiles whose hi-Z min is nearer are skipped. */
u32 occ_tri_exact;
static int tri_exact(const float *a, const float *b, const float *c, float qn, int bx0, int bx1, int by0, int by1)
{
    float A[3], B[3], C[3], IA[3], area;
    int y0, y1, y, k;
    u32 need;
    HL_SCOPE_G(HL_TRIEX, HLG_TRI);                /* #315: setup (edge equations, the divide, the y range) */
    area = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
    if (area > -1e-6f && area < 1e-6f) return 0;
    A[0] = b[1] - c[1]; B[0] = c[0] - b[0]; C[0] = b[0] * c[1] - b[1] * c[0];
    A[1] = c[1] - a[1]; B[1] = a[0] - c[0]; C[1] = c[0] * a[1] - c[1] * a[0];
    A[2] = a[1] - b[1]; B[2] = b[0] - a[0]; C[2] = a[0] * b[1] - a[1] * b[0];
    if (A[0] * a[0] + B[0] * a[1] + C[0] < 0.0f) for (k = 0; k < 3; k++) { A[k] = -A[k]; B[k] = -B[k]; C[k] = -C[k]; }
    for (k = 0; k < 3; k++) C[k] += 1.5f * (fabsf_(A[k]) + fabsf_(B[k]));     /* grow */
    {   /* no divides per row; one divide for all three (1 / (A0 A1 A2)) when none is ~0 */
        float p01 = A[0] * A[1], p = p01 * A[2];
        if (fabsf_(A[0]) > 1e-9f && fabsf_(A[1]) > 1e-9f && fabsf_(A[2]) > 1e-9f && fabsf_(p) > 1e-30f) {
            float ip = 1.0f / p;
            IA[0] = A[1] * A[2] * ip; IA[1] = A[0] * A[2] * ip; IA[2] = p01 * ip;
        } else
            for (k = 0; k < 3; k++) IA[k] = (A[k] > 1e-9f || A[k] < -1e-9f) ? 1.0f / A[k] : 0.0f;
    }
    qn = qn * 1.02f + 2.0f;
    if (qn >= 65535.0f) return 0;
    need = (u32)(int)qn;
    y0 = clampi(floori(minf(a[1], minf(b[1], c[1]))) - 2, 0, OH - 1);
    y1 = clampi(floori(maxf(a[1], maxf(b[1], c[1]))) + 2, 0, OH - 1);
    if (y0 < by0) y0 = by0;                       /* only inside the box rule's texels (bbox +-1): */
    if (y1 > by1) y1 = by1;                       /* every texel the triangle can touch is in there */
    {
    HL_SCOPE_G(HL_TRIEXR, HLG_TRI);               /* #315: the row loop (span solve + the texel / tile scan) */
    for (y = y0; y <= y1; y++) {
        float py = (float)y + 0.5f, lo = 0.0f, hi = (float)OW - 1.0f;
        int xl, xr, x;
        const u16 *row;
        for (k = 0; k < 3; k++) {                 /* A (x + 0.5) + B py + C >= 0 */
            float r = B[k] * py + C[k];
            if (A[k] > 1e-9f) { float t = -r * IA[k] - 0.5f - 2e-4f; if (t > lo) lo = t; }     /* (2e-4 slack, */
            else if (A[k] < -1e-9f) { float t = -r * IA[k] - 0.5f + 2e-4f; if (t < hi) hi = t; }   /* product reciprocal) */
            else if (r < 0.0f) { lo = 1.0f; hi = 0.0f; }
        }
        OCS(19, 1);
        if (lo > hi) continue;
        xl = floori(lo); if ((float)xl < lo) xl++;
        xr = floori(hi);
        if (xl < bx0) xl = bx0;
        if (xr > bx1) xr = bx1;
        row = occ_zb + y * OW;
        if (!hiz_ok) {
            for (x = xl; x <= xr; x++) if (row[x] <= need) return 0;
            continue;
        }
        {   /* per tile of the span: all nearer -> skip, nearest not nearer -> open texel: visible */
            const u16 *hz = hiz + (y >> 3) * TW, *hx = hizx + (y >> 3) * TW;
            for (x = xl; x <= xr; ) {
                int t = x >> 3, e = (t << 3) + 7;
                if (e > xr) e = xr;
                if (hz[t] > need) { x = e + 1; continue; }
                if (hx[t] <= need) return 0;
                OCS(18, (u32)(e - x + 1));
                for (; x <= e; x++) if (row[x] <= need) return 0;
            }
        }
    }
    }
    occ_tri_exact++;
    return 1;
}

static int tri_hidden0(const u16 *t, const u8 *vb, u32 stride);
static int tri_hidden(const u16 *t, const u8 *vb, u32 stride)
{
#ifdef TELEM
    u32 c0 = PF_T0(CULL_TRI); int h; DEV_WORK(ocs_ph = 1; ocs[4]++);
    HL_GATE(HLG_TRI);                             /* #315: every 8th triangle is measured (the nested leaves obey the gate) */
    h = tri_hidden0(t, vb, stride);
    DEV_WORK(PF_ADD(CULL_TRI, pf_now() - c0));
    return h;
#else
    return tri_hidden0(t, vb, stride);
#endif
}
static int tri_hidden0(const u16 *t, const u8 *vb, u32 stride)
{
    HL_SCOPE_G(HL_TRIPRE, HLG_TRI);               /* #315: projection of the 3 vertices, the bbox, the tile test (tri_exact is its child) */
    rtype = 1;
    const float *s0 = vproj(vb, stride, t[0]), *s1 = vproj(vb, stride, t[1]), *s2 = vproj(vb, stride, t[2]);
    v4f va = *(const v4f *)s0, vb_ = *(const v4f *)s1, vc = *(const v4f *)s2;   /* (x, y, q, vz) rows, SSE */
    v4f mn = __builtin_ia32_minps(va, __builtin_ia32_minps(vb_, vc)), mx = __builtin_ia32_maxps(va, __builtin_ia32_maxps(vb_, vc));
    if (mn[2] < 0.0f) {
        OCS(5, 1);
        if (mx[3] < 0.0f) { occ_st.frust++; return 1; }   /* behind the camera (all view z < 0) */
        return 0;
    }
    {   /* the exact (grown) triangle test ALONE, limited to the box rule's texels (bbox +- 1): the box
         * test first cost ~200 instructions per triangle; restricted this way the exact test hides whenever the box
         * test would (its texels are a subset) and is as safe (they contain every texel the triangle can touch) */
        float qn = mx[2], x0 = mn[0], y0 = mn[1], x1 = mx[0], y1 = mx[1];
        int h;
        if (x1 < -2.0f || y1 < -2.0f || x0 > (float)OW + 2.0f || y0 > (float)OH + 2.0f) { occ_st.frust++; h = 1; OCS(5, 1); }
        else {
            /* floor via +64 truncation (values clamped to >= -8 first; the frustum test bounds the rest) */
            int bx0 = clampi((int)(maxf(x0, -8.0f) + 64.0f) - 65, 0, OW - 1), bx1 = clampi((int)(minf(x1, 2048.0f) + 64.0f) - 63, 0, OW - 1);
            int by0 = clampi((int)(maxf(y0, -8.0f) + 64.0f) - 65, 0, OH - 1), by1 = clampi((int)(minf(y1, 2048.0f) + 64.0f) - 63, 0, OH - 1);
            float qm = qn * 1.02f + 2.0f;
            h = 0;
            if (hiz_ok && qm < 65535.0f) {               /* tiles only: every tile of the box all nearer -> hidden */
                u32 need = (u32)(int)qm;
                int tx, ty;
                h = 1;
                for (ty = by0 >> 3; ty <= by1 >> 3 && h; ty++)
                    for (tx = bx0 >> 3; tx <= bx1 >> 3; tx++)
                        if (hiz[ty * TW + tx] <= need) { h = 0; break; }
            }
            if (h) OCS(6, 1);
            else {
#ifdef TELEM
                u32 e0 = rdtsc32();
#endif
                h = tri_exact(s0, s1, s2, qn, bx0, bx1, by0, by1);
                OCS(9, rdtsc32() - e0);
                OCS(h ? 7 : 8, 1);
            }
        }
        if (occ_rec_on) rec(1, (u32)h, x0, y0, x1, y1, qn);
        return h;
    }
}

void occ_cull_ranges(void)
{
    FR_SCOPE(occ_cull_ranges);
    CV_SCOPE(CV_RANGES);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    u32 t0 = PF_R0(CULL), r, i;
    T0D_EV(15);
#ifdef OCC_HYB
    hyb_late_poll();                      /* a late GPU depth landed by now? (telemetry) */
#endif
    if (!occ_valid || !occ_log || occ_early) return;          /* done before BSP1 */
    if (occ_mism != occ_mism0 || occ_chk_i != nrng) return;   /* BSP1 drew other ranges: don't touch */
    if (occ_log_n == 0) log_ib = DYN_IB;
    else if (DYN_IB != log_ib) return;
    if (!log_ib) return;
    for (r = 0; r < nrng; r++) {
        u16 *ix = rng[r].idx;
        u32 n = rng[r].ntri > 20000 ? 20000 : rng[r].ntri;
        vc_cur++;
        occ_st.ptris += n;
        for (i = 0; i < n; i++, ix += 3) {
            if (ix[0] == ix[1] && ix[1] == ix[2]) continue;      /* already degenerate */
            if (rng[r].vcount && (ix[0] >= rng[r].vcount || ix[1] >= rng[r].vcount || ix[2] >= rng[r].vcount)) continue;
            if (!tri_hidden(ix, rng[r].vb, rng[r].stride)) continue;
            if (occ_log_n >= occ_log_cap) goto done;
            occ_log[occ_log_n].p = ix; occ_log[occ_log_n].a = ix[0]; occ_log[occ_log_n].b = ix[1]; occ_log[occ_log_n].c = ix[2];
            occ_log_n++;
            ix[1] = ix[0]; ix[2] = ix[0];
            occ_st.ptocc++;
        }
    }
done:
    PF_R1(CULL, t0);
}

/* ---- occ_on_tick (#511, D-arch-156): popts_hotkey's one call per Present that decides g_occ_on. The main menu (map type 2) never runs the culler;
 * GEAA selected forces it on (as FRINGE: SEAM grows its edge set from the culler's walk); else the menu's OCCLUSION CULLING is applied when it changes
 * (so a telemetry poke of g_occ_on sticks) and once more when GEAA or the menu was just left. Inside popts_hotkey's pushad frame: no SSE / MMX. ---- */
u8 g_occ_on = 2;                                  /* 0 off, 1 cull, 2 cull + partial scissor (asm readers: 45_occ_glue, 46_sky, 61_stats, 62_telem) */
u8 g_occ_last = 1;                                /* set_occ last applied (0xFF on the menu: re-apply on the way out) */
u8 g_seam_occ;                                    /* the GEAA force was applied: re-apply set_occ when GEAA is left */
extern u8 set_occ, g_seam_menu;
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
void occ_on_tick(void)
{
    if (*(volatile u16 *)STK_MAP_TYPE == 2u) { g_occ_on = 0; g_occ_last = 0xFFu; return; }
    if (g_seam_menu) { g_occ_on = 2; g_seam_occ = 1; g_occ_last = set_occ; return; }
    if (set_occ != g_occ_last || g_seam_occ) { g_occ_last = set_occ; g_seam_occ = 0; g_occ_on = set_occ ? 2u : 0u; }
}
#pragma GCC pop_options

/* ---- the per-window / per-frame glue (was 45_occ_glue.asm occ_active .. occ_pub, #606 slice O1 of #55; D-arch-132, D-arch-158). The asm keeps three
 * stubs (occ_fhook, occ_cull, occ_pub: HOOK_ENTER, pushad, occ_xsave, call C, occ_xrest, popad) that call these three entries, so everything below
 * runs inside one xmm save (scalar SSE is fine). ORDER IS PART OF THE CONTRACT: occ_restore_win before any gate; occ_valid = 0 before the gate;
 * g_occ_early = 1 before Halo's collection 0x542F0 and the BSP1 flag (0x2D2B80) test after it; the pool allocations in this order. ---- */
#define OCC_ZB_BYTES_C   (256u * 144u * 2u)               /* occ_zb */
#define OCC_LOG_N        32768u                            /* undo log entries (struct ulog, 12 B) */
#define OCC_CBUF_BYTES   ((32768u * 3u + 8u) * 2u)         /* compact lists (occ_level.c CMAX + 8 u16) */
#define OCC_PCACHE_BYTES (2048u * 40u)                     /* part cache (occ_objects.c PC_BITS, struct pinfo) */
#define OCC_SCTRI_BYTES  (16384u * 6u + 12288u * 12u + 6144u * 24u)   /* Indexed scenery cache (occ_scenery.c SC_POOL) */
#define OCC_RBC_BYTES    (2048u * 60u + 262144u + 4096u * 8u)         /* env range bounds cache + visible bytes (occ_level.c RB_POOL) */
#define OCC_REC_BYTES    (16384u * 24u)                    /* debug test records (occ_raster.c OREC_N, struct orec) */
#define OCC_BSP1_ON      (*(volatile const u8 *)0x2D2B80)  /* BSP1 is drawn this window (written by Halo's 0x542F0) */
#define OCC_CAM_MIRROR   (*(volatile const u8 *)0x2FC6EC)
extern u16 *occ_cbuf;
extern float *occ_sctri;
extern struct pinfo *occ_pcache;
extern struct rbox *occ_rbc;
extern u8 set_pstats;
extern u32 gov_occ_path;                                   /* gov.c: OCC_PATH_*; 1 = GPU */
void occ_cull_early(void);
void occ_scen_raster(void);
/* KickOff (0x188180, ECX = the device 0x18F800): hand the GPU what is queued (the inline-asm form of src/dev's old gocc_kick, as gpu_push.c push_kick) */
static inline __attribute__((always_inline)) void occ_kick(void)
{
    u32 c = 0x18F800u;
    __asm__ volatile ("call *%1" : "+c"(c) : "r"(0x188180u) : "eax", "edx", "memory", "cc");
}
void gres_vis_latch(void);                                 /* gpu_resolve.c: late-read counter latch */
void pf_cull_sum(u32 c_bsp, u32 c_scn, u32 c_env);         /* pf.c: the stats page's per-second culler sums */
#ifdef OCC_HYB
u32 hyb_collect(void);
void hyb_verify(void);
#endif
#ifdef TELEM
void t0d_msp_begin(void);
void t0d_msp_end(u32 which);
void t0d_col_begin(void);
void t0d_col_end(void);
void cv0_walk(u32 on);
#define OCC_M0_BEGIN() do { if (t0d_on & 64u) t0d_msp_begin(); } while (0)   /* governor M0 meter cross-check (src/dev/t0d.c) */
#define OCC_M0_END(k) do { if (t0d_on & 64u) t0d_msp_end(k); } while (0)     /* 0 occ_win_begin, 1 occ_cull_win, 2 occ_present's restore */
#else
#define OCC_M0_BEGIN() ((void)0)
#define OCC_M0_END(k) ((void)0)
#endif

u8 g_occ_early;                                    /* occ_win_begin collected this window's BSP1 surfaces: occ_bsp_collect skips Halo's own call */
u32 g_occ_mm_l;                                    /* last frame's BSP1 draw mismatch count (occ_present latches; occ_finish gates on it) */
/* the patch row 0x5D4F2 (CALL 0x542F0 @0x5D4F1, render_window between render_objects and BSP1) points here (D-arch-121). 0x542F0 takes no inputs; it is
 * called only when occ_win_begin did not already run it for this window. General registers only (no xmm save around it); ebx / esi / edi / ebp are kept
 * by this compiler and by 0x542F0. */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
void occ_bsp_collect(void)
{
    FR_SCOPE(occ_bsp_collect);
    if (!g_occ_early) __asm__ volatile ("call *%0" :: "r"(0x0542F0u) : "eax", "ecx", "edx", "memory", "cc");
    g_occ_early = 0;
}
#pragma GCC pop_options

static void occ_nop(void) { }
/* the BSP walk's draw callback (Halo 0x54010 calls it as draw_cb: ECX = shader, EDX = the run's lightmap word (unused), stack id, first, count, desc;
 * the callee pops them = fastcall). Halo keeps only EBX / EBP / ESI live across the call (read at 0x541C0 -> 0x54225 -> 0x5423A), all callee-saved here;
 * EAX / ECX / EDX are reloaded. Runs inside occ_win_begin's xmm save. Replaces occ_cb + occ_vbdesc. */
static void __attribute__((fastcall, used)) occ_walk_cb(const u32 *shader, u32 lm, s32 id, s32 first, s32 count, const u32 *desc)
{
    u32 alpha = shader[0x28 / 4] & 1u, dyn, vc, p;
    s32 type, stride;
    const u16 *idx;
    (void)lm;
    if (count <= 0 || id == -1) return;
    dyn = *(volatile const u32 *)0x27FBB0;
    if (!dyn) return;
    idx = (const u16 *)((((u32)*(volatile const s32 *)(0x27CBA8u + (u32)id * 12u) + (u32)first) * 6u) + *(volatile const u32 *)(dyn + 4u));
    if (!desc) return;                                                    /* (the vertex buffer desc, as the old occ_vbdesc) */
    type = *(const s16 *)desc;
    if ((u32)type > 11u) return;
    stride = *(volatile const s16 *)(0x1E0AB4u + (u32)type * 2u);
    if ((u32)stride < 12u) return;
    vc = desc[1];
    if (vc > 0x10000u) vc = 0;
    occ_vcount = vc;
    p = desc[4];
    if (!p) return;
    p = *(const u32 *)(p + 4u);
    if (!p) return;
    occ_bsp_range((u16 *)idx, (u32)count, (const u8 *)(p | 0x80000000u), (u32)stride, alpha);
}
/* Halo's 0x542F0 (BSP1 surface collection; no inputs) */
static inline void occ_halo_collect(void)
{
    __asm__ volatile ("call *%0" :: "r"(0x0542F0u) : "eax", "ecx", "edx", "memory", "cc", "xmm0", "xmm1", "xmm2", "xmm3", "xmm4", "xmm5", "xmm6", "xmm7");
}
/* the CPU depth source: this window's BSP1 surfaces through Halo's 0x54010 (ECX = surface ids 0x38BE14, EAX = their count 0x38BE10; stack: list k =
 * [0x2D2B84], begin cb, draw cb, end cb, transparent cb; ret 0x14), our callbacks rasterize and draw nothing */
static void occ_walk(void)
{
    u32 n = *(volatile const u32 *)0x38BE10, ids = 0x38BE14u, k = *(volatile const u32 *)0x2D2B84;
    __asm__ volatile ("push $0\n\tpush %[nop]\n\tpush %[cb]\n\tpush %[nop]\n\tpush %[k]\n\tcall *%[fn]"
                      : "+a"(n), "+c"(ids)
                      : [nop] "i"(occ_nop), [cb] "i"(occ_walk_cb), [k] "r"(k), [fn] "r"(0x054010u)
                      : "edx", "memory", "cc", "xmm0", "xmm1", "xmm2", "xmm3", "xmm4", "xmm5", "xmm6", "xmm7");
}
static inline __attribute__((always_inline)) void occ_src_cpu(void)   /* (inlined: a standalone copy exists in the dev flavours only: reldev) */
{
#ifdef TELEM
    if (cv0_on) cv0_walk(1);                       /* the range walk's own time (src/dev/cv0.c CV_WALK) */
#endif
    occ_walk();
#ifdef TELEM
    if (cv0_on) cv0_walk(0);
#endif
    occ_scen_raster();                             /* + the scenery drawn last frame, then the hi-Z */
}
/* the window's depth source -> occ_zb + hi-Z (governor M0, OCC_PATH_*: append-only values): the CPU raster, or with the hybrid path the GPU depth if its
 * fence passed (never a wait), then the walk always (SEAM's ranges, the env cull's input) */
static void occ_depth(void)
{
#ifdef OCC_HYB
    if (gov_occ_path == 1u) { hyb_collect(); occ_src_cpu(); hyb_verify(); return; }
#endif
    occ_src_cpu();                                 /* (M0: nothing selects the GPU path; there was no producer: occ_src_gpu always answered 'not ready') */
}
/* one pool: allocated once, kept (a failed ExAllocatePool leaves the slot 0 and the next window tries again) */
static u32 occ_pools(void)
{
    if (!occ_zb) { occ_zb = EXALLOC_OCC(OCC_ZB_BYTES_C); if (!occ_zb) return 0; }
    if (!occ_log) {
        occ_log = EXALLOC_OCC(OCC_LOG_N * 12u);
        if (!occ_log) return 0;
        occ_log_cap = OCC_LOG_N;
        if (!occ_cbuf) occ_cbuf = EXALLOC_OCC(OCC_CBUF_BYTES);       /* (0 = no compaction, culling still works) */
    }
    if (!occ_sctri) occ_sctri = EXALLOC_OCC(OCC_SCTRI_BYTES);
    if (!occ_rbc) occ_rbc = EXALLOC_OCC(OCC_RBC_BYTES);
    if (!occ_pcache) {
        u32 i;
        occ_pcache = EXALLOC_OCC(OCC_PCACHE_BYTES);
        if (occ_pcache) for (i = 0; i < OCC_PCACHE_BYTES / 4u; i++) ((u32 *)occ_pcache)[i] = 0;   /* (zeroed) */
    }
    occ_rec_on = set_pstats;                       /* test recorder (FULL stats only) */
    if (occ_rec_on && !occ_rec) occ_rec = EXALLOC_OCC(OCC_REC_BYTES);
    return 1;
}
/* window start: undo the last window's degenerate triangles, Halo's BSP1 collection (moved ahead of render_objects), the pools, the camera and the
 * buffer clear (occ_frame). Returns 1 when this window has a depth buffer to fill (occ_valid) */
static u32 occ_collect(void)
{
    occ_restore_win();                             /* the window context (fctx.c) + SEAM's snapshot + the undo: for every rendered window, BSP or not */
    occ_valid = 0;
    if (!g_occ_on || OCC_CAM_MIRROR) return 0;     /* OCCLUSION CULLING off / the mirror pass (the BSP1 flag is not known yet) */
    g_occ_early = 1;                               /* collect this window's BSP1 surfaces */
#ifdef TELEM
    if (t0d_on) t0d_col_begin();
#endif
    occ_halo_collect();                            /* before render_objects; stock collects afterward, leaving the list for BSP1 */
#ifdef TELEM
    if (t0d_on) t0d_col_end();
#endif
    if (!OCC_BSP1_ON) return 0;                    /* a BSP-less shot: no list, no buffer (#305) */
    if (!occ_pools()) return 0;
    occ_kick();                                    /* hand the GPU what is queued before ms of CPU work (no idle bubble) */
    occ_frame();                                   /* shared core: camera from Halo's render camera, buffer clear */
    return occ_valid != 0;
}
void occ_win_begin(void)
{
    FR_SCOPE(occ_win_begin);
    OCC_M0_BEGIN();
    if (occ_collect()) {
        occ_depth();
        if (g_occ_mm_l == 0) occ_cull_early();     /* env triangles culled NOW (BSP1 included), unless last frame's BSP1 drew other ranges */
    }
    OCC_M0_END(0);
}
/* after BSP1 (gm_bsp1e) */
void occ_cull_win(void)
{
    FR_SCOPE(occ_cull_win);
    OCC_M0_BEGIN();
    if (occ_valid) {
        occ_kick();                                /* BSP1's draws to the GPU first (it idled during the cull: BSP1 +0.5 ms) */
        occ_cull_ranges();
    }
    OCC_M0_END(1);
}
/* per frame (present tick, dbg_present_tick) */
void occ_present(void)
{
    FR_SCOPE(occ_present);
    gres_vis_latch();
    OCC_M0_BEGIN();
    occ_restore();                                 /* Halo's index lists back as they were */
    OCC_M0_END(2);
    occ_publish();
    occ_valid = 0;
    if (set_pstats) pf_cull_sum(occ_last.c_bsp, occ_last.c_scn, occ_last.c_env);   /* the overlay's culler CPU: the average over its second (FULL only) */
    g_occ_mm_l = occ_mism;
    occ_mism = 0;
    g_occ_early = 0;
}
