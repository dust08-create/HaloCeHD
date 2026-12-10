/* occ.c - CPU occlusion buffer (MEASUREMENT prototype).
 *
 * Built by tools/build.py with gcc -m32 -march=pentium3 (MMX + SSE1 only, checked by
 * tools/check_isa.py), linked flat at OCC_VA inside the cave and called from
 * src/halo720.asm (cdecl; the asm side saves xmm0-7 around every call).
 *
 * Per rendered window:
 *   occ_frame      before BSP1: camera basis + tangent extents from Halo's frustum,
 *                    clear the 256x144 16-bit depth buffer (72 KB: fits L2)
 *   occ_draw(..., 0) every opaque BSP1 draw (0x7A2F0 @0x78654): rasterize its triangles
 *                    (alpha-tested draws are skipped: holes must not occlude)
 *   occ_objects    after BSP1: test every object's bounding sphere
 *   occ_draw(..., 1) every later env pass draw (0x7A2F0 elsewhere): test its triangles
 * Nothing is culled yet: the counts and CPU time go to the overlay.
 *
 * Depth key q = QK / z (view distance), 16 bit, LARGER = NEARER. 1/z is affine in screen
 * space so it interpolates exactly. Occluders write q - bias (never nearer than real);
 * a test is "occluded" only if every buffer texel of its screen box is nearer than the
 * test's nearest point (+ margin), so the surfaces BSP1 itself wrote do not hide
 * themselves. */
typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef int s32;
typedef short s16;
#include "helpers.h"
#include "stock/stock.h"                 /* STK_MAP_TYPE (occ_on_tick) */
#include "fr_state.c"
#include "dw/dw.h"                       /* the dw arena layout and the ring feed prototypes (dev / playtest only; nothing in release) */
#ifdef TELEM
#define OCC_HYB                  /* culler hybrid V1 (src/dev/occ_hyb.c), dev flavours only (release / playtest: none) */
#endif

#define OW 256
#define OH 144
#define ZN 0.05f                 /* near limit for occluders / tests (world units) */
#define QK (0.02f * 65535.0f)    /* q = QK / z, saturates below z = 0.02 */

#define CAM_POS  ((const float *)0x2FC6C8)
#define CAM_FWD  ((const float *)0x2FC6D4)
#define CAM_UP   ((const float *)0x2FC6E0)
#define FR_VERTS ((const float *)0x2FC7FC)
#define OBJ_N    (*(const short *)0x2D1FD8)
#define OBJ_LIST ((const u32 *)0x2D1FDC)
#define OBJ_TAB  (*(const u32 *)0x2FC6AC)

struct occ_stats {
    u32 rdraws, rtris, rpix;       /* rasterized occluders (draws, triangles, pixels) */
    u32 askip;                     /* alpha-tested draws skipped as occluders */
    u32 otests, occl;              /* objects tested / occluded */
    u32 pdraws, pdocc;             /* later-pass draws tested / fully occluded */
    u32 ptris, ptocc;              /* later-pass triangles tested / occluded */
    u32 cyc_rsv0, cyc_rsv1;        /* (was cyc_r / cyc_t, the culler CPU total: it is pf_cull_cyc() now, #339; the slots keep the offsets the asm uses) */
    u32 windows;
    u32 ppart, pkeep;              /* objects drawn with a visible-part scissor, sum of kept per mille */
    u32 sky_tex, sky_n, sky_keep;  /* sky: texels open, rect count, kept per mille */
    u32 sdraws, sskip, ssaved;     /* env draws redirected / skipped, triangles saved */
    u32 shdocc;                    /* shadows culled before their caster */
    u32 fxn, fxh, fxcb;            /* transparent entries / centre hidden / callback (effect) entries */
    u32 ptest, pocc, pbad;         /* model parts tested / culled / no usable bounds */
    u32 pbadm, pbads;              /* of the bad: matrix scale / outside the object sphere */
    u32 sc_obj, sc_tris, sc_built; /* scenery occluders rasterized (objects, triangles), rebuilt */
    u32 wpos, wneg, bfs, tiny, front; /* windings, back faces / tiny skipped, front sign */
    u32 frust;                     /* tests answered 'outside the view frustum' */
    u32 fxsub, fxpart, fxcull;     /* transparent model parts: spheres stored / tested / culled */
    u32 decn, decocc, decstack;    /* decals drawn-tested / hidden / skipped as stacked */
    u32 fptris, fprecull;          /* first-person weapon occluder triangles, env tris culled by it */
    u32 decrej;                    /* decal draws not understood (drawn as is) */
    u32 ptln, ptlocc;              /* particles (quads) tested / removed as hidden */
    u32 l3draws, l3skip, l3saved;  /* single-stream env draws (0x7A3D0: light / shadow receivers) redirected / skipped / tris saved */
    u32 c_bsp, c_scn, c_fp, c_hiz, c_env;   /* TSC per part: BSP occluders, scenery occluders, FP weapon, hi-Z, env-triangle cull */
    u32 rhid, rvis;                /* env ranges decided whole: hidden / certainly visible (no per-triangle tests) */
    u32 fpreuse, fpparts;          /* first-person parts whose cached image was used / parts */
    u32 zclr;                      /* buffer texels cleared (written spans of the last window) */
    u32 tskip;                     /* level triangle tests skipped: visible in a recent frame (temporal) */
    u32 rbmiss;                    /* range bounds (re)built (cache misses) */
    u32 chid, cvis;                /* 32-triangle chunks decided whole: hidden / certainly visible */
    u32 oskip;                     /* level occluder triangles skipped (hidden last frame) */
    u32 scsmall;                   /* scenery objects too small on screen to be occluders */
    u32 shid;                      /* (sub-chunks, dropped) */
    u32 vtskip;                    /* object / part / light / shadow tests skipped (visible recently) */
    u32 ltest, lhid;               /* dynamic light spheres tested / hidden (overlay LGT h/t) */
    u32 shdlod;                    /* shadows skipped by the shadow LOD this frame (overlay SHD LOD) */
    u32 flrn, flrhid;              /* retired flare counters; kept at zero for the stats ABI (158c uses real GPU depth) */
};
struct occ_stats occ_st;           /* running (this frame) */
struct occ_stats occ_last;         /* last finished frame, for the overlay */

/* the stats overlay (src/asm/61_stats.asm) reads these occ_last fields through absolute symbols
 * OCC_ovf_<field> = &occ_last.<field>, generated here from offsetof: no byte offsets in the asm, so adding or moving
 * a counter in struct occ_stats can't shift the display, and a renamed field fails to compile. The function is never
 * called; the directives only define symbols (build_c.py exports them like any other global). */
#define OVSYM(f) __asm__ volatile(".globl ovf_" #f "\n\t.set ovf_" #f ", occ_last + %c0" :: "i"(__builtin_offsetof(struct occ_stats, f)))
void occ_ov_syms(void)
{
    __asm__ volatile(".globl pf_cull_us\n\t.set pf_cull_us, pf_us + %c0" :: "i"(PQ_CULL * 4));   /* the culler's one value (src/pf.c pf_us[PQ_CULL]) for the stats asm, #339 */
    /* the stats page rows the asm writes (S5b, #350): the symbol is the cell of the row in the array (the ids are per flavour, so no byte offsets in the asm) */
#define PFSYM(sym, arr, q) __asm__ volatile(".globl " #sym "\n\t.set " #sym ", " #arr " + %c0" :: "i"((q) * 4))
    PFSYM(pf_c_pace, pf_cyc, PQ_PACE_WAIT);   /* cycles of the limiter / Sleep waits this frame (47_waits_limiter.asm) */
    PFSYM(pf_c_ovl, pf_cyc, PQ_OVL_CPU);      /* cycles of the overlay draw this frame (31_present_pacing.asm present_hook) */
    PFSYM(pf_s_vbl, pf_ps, PQ_VBL_WAIT);      /* the vertical-blank wait sum (cycles; 47_waits_limiter.asm adds at the wait, the old page's g_ld_vbl; pf_frame derives pf_us[VBL_WAIT]) */
    PFSYM(pf_n_tear, pf_cnt, PQ_TEAR);        /* late frames flipped at once (31_present_pacing.asm) */
    PFSYM(pf_u_mk, pf_us, PQ_MK);             /* the markers' CPU of the last frame, us (49_gpu_markers.asm gpu_frame) */
    PFSYM(pf_u_upsc, pf_us, PQ_UPSC);         /* the upscale's CPU of the last sample, us (49_gpu_markers.asm gpu_frame) */
    PFSYM(pf_s_pace, pf_ps, PQ_PACE_WAIT);    /* the page's period sums (cycles): zeroed while the overlay is off (47_waits_limiter.asm ld_frame) */
    PFSYM(pf_s_ovl, pf_ps, PQ_OVL_CPU);
    PFSYM(pf_s_tear, pf_ps, PQ_TEAR);         /* the tears of this second (61_stats.asm stats_tick latches and clears it) */
    PFSYM(pf_s_busy, pf_ps, PQ_GPU_BUSY);     /* sample rows (49_gpu_markers.asm gpu_frame): us sums and the sample counts */
    PFSYM(pf_p_busy, pf_pn, PQ_GPU_BUSY);
    PFSYM(pf_s_span, pf_ps, PQ_GPU_SPAN);
    PFSYM(pf_s_per, pf_ps, PQ_GPU_PERIOD);
    PFSYM(pf_p_per, pf_pn, PQ_GPU_PERIOD);
    PFSYM(pf_s_ovlg, pf_ps, PQ_OVL_GPU);
    PFSYM(pf_p_ovlg, pf_pn, PQ_OVL_GPU);
    OVSYM(windows); OVSYM(c_bsp); OVSYM(c_scn); OVSYM(c_env);
    OVSYM(otests); OVSYM(occl); OVSYM(ptest); OVSYM(pocc); OVSYM(ptris); OVSYM(ptocc);
    OVSYM(ltest); OVSYM(lhid); OVSYM(shdlod); OVSYM(shdocc); OVSYM(fxpart); OVSYM(fxcull); OVSYM(ptln); OVSYM(ptlocc);
    OVSYM(decn); OVSYM(decocc); OVSYM(decstack); OVSYM(sky_n); OVSYM(sky_keep); OVSYM(flrn); OVSYM(flrhid);
}

u16 *occ_zb;                       /* set by the asm side (ExAllocatePool, 72 KB) */
/* (governor M0, occ_gl, the governor's culler level, is gone - the culler is never shed; GL_OCC is reserved) */
u32 occ_valid;                     /* camera usable this window */

static float cR[3], cU[3], cF[3], cP[3];
static float tx0, ty1, sxk, syk;   /* tangent origin and pixels per tangent unit */

void *memset(void *d, int c, u32 n) { u8 *p = d; while (n--) *p++ = (u8)c; return d; }
void *memcpy(void *d, const void *s, u32 n) { u8 *p = d; const u8 *q = s; while (n--) *p++ = *q++; return d; }

#ifdef TELEM
/* governor culler study (TELEM, cumulative): [0/1] raster-pass vproj misses / calls, [2/3] cull-pass misses / calls,
 * [4] tri_hidden calls, [5] near / frustum, [6] hidden by tiles, [7] exact hidden, [8] exact visible, [9] cyc tri_exact,
 * [10] cyc tri_hidden, [11] raster calls, [12] raster set up (past back face / tiny), [13] chunk classes, [14] cyc chunk
 * classes, [15] rows rasterized */
u32 ocs[20], ocs_ph;   /* [16] cyc env cull pass, [17] cyc scenery raster, [18] texels scanned in tri_exact, [19] rows in tri_exact */
#define OCS(i, v) DEV_WORK(ocs[i] += (v))
#else
#define OCS(i, v) ((void)0)
#endif
#ifdef TELEM
/* (governor T0d, src/dev/t0d.c): consumer-order events and upside counters, only while the PC poke t0d_on asks */
extern u32 t0d_on;
static void t0d_ev(u32 id);
void t0d_test(u32 kind, u32 t0, u32 f0, u32 hidden);
void t0d_chunk(u32 ccls, u32 nvis, u32 ntest, u32 cyc, u32 ntri, u32 nfrust);
#define T0D_EV(id) do { if (t0d_on & 1u) t0d_ev(id); } while (0)
#define T0D_UPON (t0d_on & 8u)
extern u8 t0d_ra[], t0d_sco[];                  /* per range: alpha-tested (not an occluder); scenery occluders rasterized */
extern u32 t0d_scn;
/* (culler v2 V0, src/dev/cv0.c): exclusive-time cost split, only while the PC poke cv0_on != 0. Categories (cv0_st V_CAT
 * index; APPEND ONLY, the PC reader's category list): */
enum { CV_OUT, CV_FRAME, CV_RESTORE, CV_WALK, CV_BSP, CV_SCN, CV_HIZ, CV_SCREC, CV_EARLY, CV_RANGES, CV_ENVD, CV_SUB, CV_CHK,
       CV_OBJ, CV_PART, CV_DECAL, CV_PTL, CV_FX, CV_LIGHT, CV_SHADOW, CV_SKY, CV_HYB, CV_NCAT };
extern u32 cv0_on;
u32 cv_enter(u32 c);
void cv_leave(u32 *p);
static inline void cv_leave_i(u32 *p) { if (*p != 0xFFu) cv_leave(p); }   /* (off: one compare) */
#define CV_SCOPE(c) u32 cv_p_ __attribute__((cleanup(cv_leave_i))) = cv0_on ? cv_enter(c) : 0xFFu; HL_SCOPE(HL_CV0 + (c))   /* (#315: the same entry points open a hot-loop region) */
#else
#define T0D_EV(id) ((void)0)
#define CV_SCOPE(c)
#endif
extern u32 occ_pf;                       /* governor prefetch bits (below) */
#ifndef EXALLOC_OCC
#ifdef FLIGHTREC
#define EXALLOC_OCC(n) fr_pool_alloc(n)
#else
#define EXALLOC_OCC(n) ((*(void *(__attribute__((stdcall)) **)(u32))0x1D66A0)(n))
#endif
#endif
static inline int clampi(int v, int lo, int hi) { return v < lo ? lo : (v > hi ? hi : v); }
#include "hal/fmath.h"                   /* minf / maxf (one body, shared with src/hal/proj.c) */
#include "hal/fctx.h"                    /* fc_w: occ_frame reads the window's camera basis (#196) */
static inline float fabsf_(float a) { return a < 0.0f ? -a : a; }
/* floor for |v| < 2^30 without libm */
static inline int floori(float v) { int i = (int)v; return (v < (float)i) ? i - 1 : i; }

static inline void view(const float *w, float *o)
{
    float dx = w[0] - cP[0], dy = w[1] - cP[1], dz = w[2] - cP[2];
    o[0] = dx * cR[0] + dy * cR[1] + dz * cR[2];
    o[1] = dx * cU[0] + dy * cU[1] + dz * cU[2];
    o[2] = dx * cF[0] + dy * cF[1] + dz * cF[2];
}

/* compressed model normal (type 5 vertex +12: x 11 bits, y 11 bits, z 10 bits, signed) */
static inline void dec_normal(u32 w, float *n)
{
    int x = (int)(w << 21) >> 21, y = (int)(w << 10) >> 21, z = (int)w >> 22;
    n[0] = (float)x * (1.0f / 1023.0f); n[1] = (float)y * (1.0f / 1023.0f); n[2] = (float)z * (1.0f / 511.0f);
}

/* view -> screen x, y (buffer pixels) and q */
static inline void proj(const float *v, float *s)
{
    float iz = 1.0f / v[2];
    s[0] = (v[0] * iz - tx0) * sxk;
    s[1] = (ty1 - v[1] * iz) * syk;
    s[2] = QK * iz;
}

/* returns 1 when the frustum gives a usable projection */
static u32 hiz_ok;                        /* tile hi-Z valid this window */
extern u32 occ_rec_n;
u32 occ_win_id;
void occ_restore(void);
extern u32 occ_chk_i, occ_mism;
static u32 occ_mism0;
u32 occ_vcount;                    /* vertex count of the current range (0 = unknown) */
static inline void rt_reset(void);
/* written span per buffer row (zx0 > zx1 = row untouched): occ_frame clears only what the last
 * window wrote, hi-Z / sky rects skip the untouched texels (the buffer stays all-zero outside the spans) */
static u8 zx0[OH], zx1[OH];
static u16 *zb_clr;                       /* buffer the spans describe (other / first -> full clear) */
static inline void zspan(int y, int xl, int xr)
{
    if (xl < zx0[y]) zx0[y] = (u8)xl;
    if (xr > zx1[y]) zx1[y] = (u8)xr;
}
static void proj_setup(void);
static void gocc_calib(void);
static void gocc_fill(void);
#ifdef OCC_HYB
extern u32 hyb_used;                      /* (occ_hyb.c): this window's occ_zb is the GPU depth */
static u32 hy_primary;                    /* window 0, not the mirror pass (occ_frame) */
void hyb_snap(void);
void hyb_late_poll(void);
void hyb_frame(void);
#endif
u32 occ_frame(void)
{
    FR_SCOPE(occ_frame);
    CV_SCOPE(CV_FRAME);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    u32 i;
    float tmin = 1e30f, tmax = -1e30f, umin = 1e30f, umax = -1e30f;
    u32 *z = (u32 *)occ_zb;
    T0D_EV(1);
    occ_st.windows++;
    occ_valid = 0;
    hiz_ok = 0;
    occ_rec_n = 0;
    rt_reset();                           /* raster target = the occluder buffer */
    occ_win_id++;                         /* never repeats (occ_st.windows restarts per frame) */
    if (!occ_win_id) occ_win_id = 1;
    occ_mism0 = occ_mism;
#ifdef OCC_HYB
    hyb_used = 0;
    hy_primary = *(volatile const s16 *)0x2FC6C0 == 0 && *(volatile const s16 *)0x2FC6C2 == 0;
#endif
    if (!occ_zb) return 0;
#ifdef TELEM
    { gocc_calib(); }   /* governor stage 3: last frame's CPU buffer vs the GPU depth */
#endif
    FC_USE();                                          /* fc_window (occ_restore_win) filled fc_w for this window; the basis is valid for mirrors too */
    for (i = 0; i < 3; i++) { cP[i] = fc_w.pv.pos[i]; cF[i] = fc_w.pv.fwd[i]; cU[i] = fc_w.pv.up[i]; cR[i] = fc_w.pv.right[i]; }
    for (i = 0; i < 5; i++) {
        float v[3];
        view(FR_VERTS + 3 * i, v);
        if (v[2] < 0.0001f) continue;
        v[0] /= v[2]; v[1] /= v[2];
        tmin = minf(tmin, v[0]); tmax = maxf(tmax, v[0]);
        umin = minf(umin, v[1]); umax = maxf(umax, v[1]);
    }
    if (!(tmax - tmin > 0.0001f) || !(umax - umin > 0.0001f)) return 0;
    tx0 = tmin; ty1 = umax;
    sxk = (float)OW / (tmax - tmin);
    syk = (float)OH / (umax - umin);
    proj_setup();
    if (zb_clr != occ_zb) {                             /* q 0 = infinitely far */
        for (i = 0; i < OW * OH / 2; i++) z[i] = 0;
        zb_clr = occ_zb;
        occ_st.zclr += OW * OH;
    } else
        for (i = 0; i < OH; i++)                        /* last window's spans only */
            if (zx0[i] <= zx1[i]) {
                u32 a = zx0[i] >> 1, b = zx1[i] >> 1, *zr = z + i * (OW / 2);   /* (u32 pairs) */
                occ_st.zclr += (b - a + 1) * 2;
                for (; a <= b; a++) zr[a] = 0;
            }
    for (i = 0; i < OH; i++) { zx0[i] = 0xFF; zx1[i] = 0; }
    occ_valid = 1;
#ifdef TELEM
    { gocc_fill(); }     /* governor stage 4: the buffer from last frame's GPU depth */
#endif
    return 1;
}

/* end of a frame (Present): publish the counters */
float front = 1.0f;                       /* +1: area > 0 is front facing */
extern u32 occ_bf_skip, occ_tiny_skip;
u32 occ_frame_no;
static void t0d_frame(void);
void cv0_frame(void);
void occ_publish(void)
{
    FR_SCOPE(occ_publish);
    extern u32 occ_pdbg_n;
#ifdef TELEM
    { t0d_frame(); }             /* T0d end of frame (nothing while t0d_on = 0) */
    { cv0_frame(); }             /* culler v2 V0 end of frame (nothing while cv0_on = 0) */
#endif
#ifdef OCC_HYB
    { hyb_frame(); }             /* hybrid V1 end of frame (nothing while hyb_on = 0) */
#endif
    {   /* the winding most level triangles in view have is the front face (the
         * GPU culls the other); switch only on a clear 2:1 majority over >= 200 triangles */
        extern u32 occ_wpos, occ_wneg;
        if (occ_wpos + occ_wneg >= 200) {
            if (front > 0.0f && occ_wneg > 2u * occ_wpos) front = -1.0f;
            else if (front < 0.0f && occ_wpos > 2u * occ_wneg) front = 1.0f;
        }
        occ_st.wpos = occ_wpos; occ_st.wneg = occ_wneg; occ_st.bfs = occ_bf_skip; occ_st.tiny = occ_tiny_skip;
        occ_st.front = front > 0.0f ? 1u : 2u;
        occ_wpos = occ_wneg = occ_bf_skip = occ_tiny_skip = 0;
    }
    occ_frame_no++;
    occ_pdbg_n = 0;
    occ_last = occ_st;
    memset(&occ_st, 0, sizeof occ_st);
}

/* Textual includes retain one translation unit and share the types/statics above.
 * Include order is part of the compiler input and cave layout. */
#include "occ_raster.c"
#include "occ_draw.c"
#include "occ_cull.c"
#include "occ_tests.c"
#include "occ_level.c"
#include "occ_objects.c"
#include "occ_scenery.c"
#include "occ_pbj.c"
u32 cbsp_sse = 1;                         /* governor (asm/52_cbsp.asm): SSE node test in the collision BSP vector recursion */
#include "interp.c"
#include "tick.c"                       /* governor tick work (node-matrix skip) */
#include "pf.c"                         /* the profiling module's frame core (#327: quantities, thunks, frame close, windows, GPU idle split; was fa.c) */
#include "gov.c"
#include "gpu_ctx.c"                    /* D3D state save / restore for mod GPU passes */
#include "fb_pool.c"                    /* the frame-buffer pool (memory module; was 51_fb_pool.asm, #397) */
#include "gpu_res.c"                    /* resolution-switch state, screen-alias sync, loading-screen override (was 51_fb_pool.asm, #397) */
#include "gpu_surf.c"                   /* own surfaces / views (per-mode frees at res_switch) */
#include "gpu_arena.c"                  /* offscreen arena S2 (quarter + RT 2..6 in one block; knob arena_on) */
#include "gpu_push.c"                   /* bounded-chunk push writer on MakeSpace */
#include "gpu_own.c"                    /* D3D ownership layer (regions, dirtying, generations, CHECK) */
#include "gpu_resolve.c"                /* the MSAA resolve surface, per-frame resolve, 1x composite, 1080I tiling (was 34_msaa_resolve.asm, #403) */
#include "gpu_hybrid.c"                 /* the hybrid UI state (480P WIDE / DYN HUD at 720p, the ANA viewport map; hy_at asm_tab; was 35_hybrid_480w.asm, #408) */
#include "shd_batch.c"                  /* arena S3 shadow batch (MEM v0 client in gpu_arena.c; knob shb_on, default 0) */
#include "gpu_span.c"                   /* GPU span meter on registry report slots */
#include "gpu_quad.c"                   /* screen quad via Begin / SetVertexData / End (every flavour; used by seam_ctr.c downsample and burst.c) */
#include "gpu_rs.c"                     /* render-state / pixel-shader encodings shared by seam.c and burst.c (every flavour) */
#if !defined(TELEM) && !defined(PLAYTEST)
#include "crash_rel.c"                  /* release only (#290, D-arch-78): a kernel stop ends in the SMC cold reboot */
#endif
#include "fsx.c"                        /* the shared file layer, the Z: cache home, the ini and the crash / debug log writers (every flavour) */
#include "ui_opts.c"                    /* the ui module: the MOD OPTIONS registry and settings (was 20_menu.asm data, #411) */
#include "ui_inject.c"                  /* the ui module: the MOD OPTIONS tag injection at every map load (was 20_menu.asm code, #412) */
#include "ui_menu.c"                    /* the ui module: the MOD OPTIONS menu events, the AA skip (was 20_menu.asm code, #413) */
#include "shotfs.c"                     /* screenshot / bug snapshot folders: scan once, limits, oldest-delete, free space, tmp + rename (every flavour) */
#if defined(TELEM) || defined(PLAYTEST)
#include "dev/hang.c"                       /* boot guard + hang watchdog (dev flavours only) */
#endif
#if defined(TELEM)
#include "dev/apic_probe.c"                 /* #599: read-only local APIC / NMI facts into globals, once (telem / study / ptagent) */
#include "dev/ep_probe.c"                   /* #660: EP watchdog probe, CPU-side lock drills poked by xbx (telem / study / ptagent) */
#include "dev/devdir.c"                     /* #700: the dev root D:\h720dev, its owning folders, caps and rotation (before telem.c, burst.c and the asm telem file) */
#include "dev/telem.c"                      /* debug builds only (-DTELEM) */
#include "dev/camo.c"                       /* BACK+L3 active-camo test switch (#51; debug builds) */
#endif
#include "seam.c"                       /* SEAM (every flavour; the AA menu entry SEAM, ) */
#ifdef TELEM
#include "dev/gocc.c"                       /* governor GPU occluder study (debug builds) */
#include "dev/gpu_pass.c"                   /* (6): empty pass at gm_post behind the gpass_on poke (debug builds) */
#include "dev/t0d.c"                        /* governor stage T0d measurements behind the t0d_on poke (debug builds) */
#include "dev/cv0.c"                        /* culler v2 V0 meters behind the cv0_on poke (debug builds) */
#ifdef OCC_HYB
#include "dev/occ_hyb.c"                    /* culler hybrid V1 behind the hyb_on poke (dev builds) */
#endif
#include "dev/ea_skin.c"                    /* hardware edge AA for far skinned characters behind the ea_skin poke (debug builds) */
#include "dev/burst.c"                      /* frame burst capture behind the burst_cmd poke (telem, study, ptagent) */
#ifdef FLIGHTREC
#include "dev/trap163.c"                    /* camera-cluster trap behind the t163_on poke (telem / study) */
#endif
#endif
#ifdef PLAYTEST
#include "playtest/playtest.c"                   /* playtest flavour (frame-time ring, state.txt formatter) */
#endif
#include "pf_ov.c"                       /* the stats overlay text formatter (#349; was 61_stats.asm stats_build; reads the C sources, last of the subsystems) */

#if defined(TELEM) || defined(PLAYTEST)
#include "dev/dv_mem.c"                     /* dev / playtest-only memory: the dv_* allocators and the dv_mem counter (memory module; before fr.c, which reads its allocation table) */
#include "dw/dw_trace.c"                    /* #670 (#659 S1): the dw arena's trace rings (dev / playtest only; before fr.c, whose fr_enter / fr_exit feed the scope ring) */
#include "dw/dw_arena.c"                    /* #670: the fixed 4 MB arena, its control block and the boot cost meter */
#include "dw/dw_kpatch.c"                   /* #683 (#659 S14): the kernel patch module: every kernel write behind a signature, the originals in the arena, restored on exit (before dw_detect.c, whose arm / unhook call it) */
#include "dw/dw_detect.c"                   /* #671 (#659 S2): the detectors armed from boot (KeBugCheck patch, exception, fatal HalReturnToFirmware, hang) */
#include "dw/dw_pool.c"                     /* #698: the DSOUND page-pool canary (the two hooks of the boot crash at 0x19B633; dev / playtest only) */
#include "dw/dw_fire.c"                     /* #671: the one fatal path: sealed record, quick reboot / SMC reset; the drills */
#include "dw/dw_screen.c"                   /* #674 (#659 S5): the crash notice in the playtest overlay (before dw_boot.c, which arms it) */
#include "dw/dw_boot.c"                   /* #671: the next boot's report, crash ids, the rotated D:\crashes folders */
#include "dw/dw_dump.c"                     /* #673 (#659 S4): the page hash, the stash and the next boot's full RAM dump (dev builds) */
#include "dw/dw_snap.c"                     /* #681 (#659 S12): the rolling scene snapshot on Z:, two fixed slots (the core_save hook + the per-frame drip) */
#include "dw/dw_input.c"                    /* #682 (#659 S13): the controller input log and the dev replay (after dw_snap.c: it reads the restore state; hooked from telem_input / asm dw_xin, dw_frame, dw_snap_cs) */
#endif
#if defined(FLIGHTREC)
#include "dev/fr.c"                         /* telem-only flight recorder, after subsystem statics */
#endif
#if defined(FLIGHTREC)
#include "dev/mem64.c"                      /* stock 64 MB memory simulation (FLIGHTREC only; after hang.c / burst.c helpers) */
#endif
