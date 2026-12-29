/* occ.c - CPU occlusion buffer (MEASUREMENT prototype).
 *
 * Built by tools/h7 build with gcc -m32 -march=pentium3 (MMX + SSE1 only, checked by
 * the isa check of h7), linked flat at OCC_VA inside the cave and called from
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
typedef unsigned long long u64;   /* crash_rec.h stack_valid_mask (#987 S3); no u64 existed in this TU */
typedef int s32;
typedef short s16;
#include "helpers.h"
#include "memory.h"                      /* L1 memory manager runtime contract (#477) */
#include "occ_hiz_v2.h"                  /* #1376 Slice 1: Tier-3 5-level D16 Max-Z Hi-Z pyramid */
#include "stock/stock.h"                 /* STK_MAP_TYPE (occ_on_tick) */
#ifdef TELEM
#include "dev/dbg_flight.h"              /* #1021: Tier-2 flight macros (0 B unless -DH7_DBG_FLIGHT) */
#include "dev/dbg_nv2a.h"                /* #1022: Tier-2 NV2A macros (0 B unless -DH7_DBG_NV2A) */
#else
#define H7_FLIGHT_LOG(cat, ev, a0, a1, tsc) ((void)0) /* #1021: no dev/ include outside TELEM */
#endif
#define OCC_HYB                  /* #1206 Slice A: culler hybrid V1 in all flavours (src/occ_hyb.c) */
/* #1206 Slice D: the per-object / per-range modules below are included under -Os (size); their hot inner loops are bracketed by
 * OCC_HOT_BEGIN / OCC_HOT_END (-O2). A region (not a per-function attribute) keeps the small helpers inside it at the same optimisation
 * level as their callers, so GCC still inlines them (a size/speed mismatch blocks inlining of non-always_inline callees). */
#define OCC_HOT_BEGIN _Pragma("GCC push_options") _Pragma("GCC optimize(\"O2\")")
#define OCC_HOT_END   _Pragma("GCC pop_options")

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
 * called; the directives only define symbols (h7 build exports them like any other global). */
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

/* #1206 Slice D: dword string ops (rep stosl / movsl + a byte tail) instead of byte loops: the whole cave links these (frame clears, cache wipes,
 * the compact index prefix copy). Forward copy, like the byte loops they replace (an overlapping copy with dst below src is still safe). */
void *memset(void *d, int c, u32 n)
{
    void *p = d;
    u32 w = (u32)(u8)c * 0x01010101u, q = n >> 2;
    __asm__ volatile("rep stosl" : "+D"(p), "+c"(q) : "a"(w) : "memory");
    n &= 3u;
    __asm__ volatile("rep stosb" : "+D"(p), "+c"(n) : "a"(w) : "memory");
    return d;
}
void *memcpy(void *d, const void *s, u32 n)
{
    void *p = d;
    const void *r = s;
    u32 q = n >> 2;
    __asm__ volatile("rep movsl" : "+D"(p), "+S"(r), "+c"(q) :: "memory");
    n &= 3u;
    __asm__ volatile("rep movsb" : "+D"(p), "+S"(r), "+c"(n) :: "memory");
    return d;
}

#ifdef DETCTR
/* governor culler study (--det-ctr builds only, #779; cumulative): [0/1] raster-pass vproj misses / calls, [2/3] cull-pass misses / calls,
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
#ifdef DETCTR                           /* (#779, D-arch-259: the C hooks inside the culler exist only in a --det-ctr build; a normal dev build clamps t0d_on / cv0_on to 0 each frame) */
#define T0D_EV(id) do { if (t0d_on & 1u) t0d_ev(id); } while (0)
#define T0D_UPON (t0d_on & 8u)
#else
#define T0D_EV(id) ((void)0)
#define T0D_UPON 0u
#endif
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
#ifdef DETCTR
#define CV_SCOPE(c) u32 cv_p_ __attribute__((cleanup(cv_leave_i))) = cv0_on ? cv_enter(c) : 0xFFu
#else
#define CV_SCOPE(c)
#endif
#else
#define T0D_EV(id) ((void)0)
#define CV_SCOPE(c)
#endif
extern u32 occ_pf;                       /* governor prefetch bits (below) */
static inline int clampi(int v, int lo, int hi) { return v < lo ? lo : (v > hi ? hi : v); }
#include "hal/fmath.h"                   /* minf / maxf (one body, shared with src/hal/proj.c) */
#include "hal/fctx.h"                    /* fc_w: occ_frame reads the window's camera basis (#196) */
static inline float fabsf_(float a) { return a < 0.0f ? -a : a; }
/* floor for |v| < 2^30 without libm. #1206 Slice D: SSE1 cvttss2si (the x87 `(int)` cast is fnstcw + fldcw + fistp + fldcw, two pipeline flushes
 * per call, thousands of calls a frame). Every caller (the occ_* tests, raster, decals) runs inside occ_xsave / occ_xrest (xmm saved), the same
 * rule the box8 / vproj / raster SSE code already relies on; nothing outside the culler calls floori / flr. Truncation + the same correction as before. */
static inline int floori(float v)
{
    int i;
    __asm__("cvttss2si %1, %0" : "=r"(i) : "x"(v));
    return i - (v < (float)i);
}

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
u32 occ_win_id, occ_frame_no;
void occ_restore(void);
extern u32 occ_chk_i, occ_mism;
static u32 occ_mism0;
u32 occ_vcount;                    /* vertex count of the current range (0 = unknown) */
static inline void rt_reset(void);
/* written span per buffer row (zx0 > zx1 = row untouched): occ_frame clears only what the last
 * window wrote, hi-Z / sky rects skip the untouched texels (the buffer stays all-zero outside the spans) */
static u8 zx0[OH], zx1[OH];
static u16 *zb_clr;                       /* buffer the spans describe (other / first -> full clear) */
static u32 occ_zb_dirty;                  /* #1206 Slice D: occ_frame defers the buffer clear; set until occ_zb_flush ran or hyb_collect rewrote every texel */
static inline void zspan(int y, int xl, int xr)
{
    if (xl < zx0[y]) zx0[y] = (u8)xl;
    if (xr > zx1[y]) zx1[y] = (u8)xr;
}
static void proj_setup(void);
static void occ_fx_stamps_wrap(void);    /* (occ_objects.c) */
#ifdef OCC_HYB
extern u32 hyb_used;                      /* (occ_hyb.c): this window's occ_zb is the GPU depth */
extern u32 hyb_scn_used;                  /* (occ_hyb.c): ... and it already holds the scenery occluders (#1206 Slice B) */
static u32 hy_primary;                    /* window 0, not the mirror pass (occ_frame) */
void hyb_snap(void);
void hyb_snap_flush(void);
void hyb_snap_invalidate(void);
void hyb_late_poll(void);
void hyb_frame(void);
#endif
#pragma GCC push_options
#pragma GCC optimize("Os")
/* #1206 Slice D: the 72 KB buffer clear, run lazily by the first CPU user of the window (occ_draw mode 0 / 1, occ_scen_raster, occ_hiz_build, the
 * texel scans). A window whose depth came from the GPU (hyb_collect) overwrites all 72 KB itself and never pays it. After a full clear (new buffer)
 * or the last window's written spans only; the spans are reset here, after they were used. */
static __attribute__((noinline)) void occ_zb_flush(void)
{
    u32 i, *z = (u32 *)occ_zb;
    occ_zb_dirty = 0;
    if (!occ_zb) return;
    if (zb_clr != occ_zb) {                             /* q 0 = infinitely far */
        u32 n = OW * OH / 2;
        __asm__ volatile("rep stosl" : "+D"(z), "+c"(n) : "a"(0u) : "memory");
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
}
#define ZB_NEED() do { if (__builtin_expect(occ_zb_dirty, 0)) occ_zb_flush(); } while (0)
u32 occ_frame(void)
{
    CV_SCOPE(CV_FRAME);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    u32 i;
    float tmin = 1e30f, tmax = -1e30f, umin = 1e30f, umax = -1e30f;
    T0D_EV(1);
    occ_st.windows++;
    occ_valid = 0;
    hiz_ok = 0;
    occ_rec_n = 0;
    rt_reset();                           /* raster target = the occluder buffer */
    occ_win_id++;                         /* never repeats (occ_st.windows restarts per frame) */
    if (!occ_win_id) occ_win_id = 1;
    if (!(occ_win_id & 0xFFFFu)) occ_fx_stamps_wrap();    /* (the transparent-part stamps are u16) */
    occ_mism0 = occ_mism;
#ifdef OCC_HYB
    hyb_used = 0; hyb_scn_used = 0;
    hy_primary = *(volatile const s16 *)0x2FC6C0 == 0 && *(volatile const s16 *)0x2FC6C2 == 0;
#endif
    if (!occ_zb) return 0;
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
    hiz_v2_frame_begin(cP, cF, occ_frame_no);
    occ_zb_dirty = 1;                                   /* the clear is lazy (occ_zb_flush) */
    occ_valid = 1;
    return 1;
}

/* end of a frame (Present): publish the counters */
float front = 1.0f;                       /* +1: area > 0 is front facing */
extern u32 occ_bf_skip, occ_tiny_skip;
static void t0d_frame(void);
#ifdef OCC_DISK_WIP                           /* #1206 Slice D: the <map>.occ disk LRU is deferred (default OFF), see src/occ_disk.c and culler.md */
static void occ_disk_tick(void);
#else
#define occ_disk_tick() ((void)0)
#endif
void cv0_frame(void);
#ifdef TELEM
/* #1171/#477 culler buffer HWM probes (0 B release):
 * [0] log_n [1] cbuf_u16 [2] sc_tris [3] sc_verts [4] sc_obj_nv [5] rbc_aux_B [6] rbc_slots
 * [7] pcache_slots [8] pbj_B [9] nrng [10] log_full [11] cbuf_full [12] tv_resets [13] sc_resets */
u32 occ_hwm[14], occ_hwm_reset;
/* #1206 Slice D: named, monotonic-per-boot live high-water marks (xbx peek by symbol; zeroed by the occ_hwm_reset poke too). Units:
 * occ_hwm_log bytes of undo log (peak of one frame), occ_hwm_log_drop most triangles one frame could not log (log full), occ_hwm_cbuf bytes of
 * compact index list, occ_hwm_pbc push-cache entries (pbc_e) live, occ_hwm_pbj_c copies (pbj_cp) live, occ_hwm_pc part-info slots live,
 * occ_hwm_dch decal-box slots live, occ_hwm_rbc_ch bytes of static chunk AABBs (occ_rbc_aux CH pool) */
u32 occ_hwm_log, occ_hwm_log_drop, occ_hwm_cbuf, occ_hwm_pbc, occ_hwm_pbj_c, occ_hwm_pc, occ_hwm_dch, occ_hwm_rbc_ch;
static u32 occ_log_drop_f;              /* triangles that found the undo log full this frame */
static void occ_hwm_tick(void);
#endif
void occ_publish(void)
{
    extern u32 occ_pdbg_n;
#ifdef TELEM
#ifndef DETCTR
    t0d_on &= ~0x19u;            /* #779: the bits that need the hooks inside the culler (1 events, 8 M4 upside, 16 transform cost) and cv0_on bit 1 (cost split) work only in a --det-ctr build: */
    cv0_on &= ~1u;               /* they read back 0 here, and xbx poke names the build to use */
#endif
    { t0d_frame(); }             /* T0d end of frame (nothing while t0d_on = 0) */
    { cv0_frame(); }             /* culler v2 V0 end of frame (nothing while cv0_on = 0) */
    { occ_hwm_tick(); }
#endif
#ifdef OCC_HYB
    { hyb_frame(); }             /* hybrid V1 end of frame (nothing while hyb_on = 0) */
#endif
    occ_disk_tick();             /* #1206 Slice 6b (OCC_DISK_WIP only, #1206 Slice D: off by default) */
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
#pragma GCC pop_options

/* Textual includes retain one translation unit and share the types/statics above.
 * Include order is part of the compiler input and cave layout. */
#pragma GCC push_options
#pragma GCC optimize("Os")              /* per-object / per-range / per-frame / setup modules: size over speed */
/* #1206 Slice 4: generic elastic cache priority registration (implemented in src/gov.c) */
enum { GOV_DOM_CPU_CACHE = 0, GOV_DOM_GPU_RT = 1, GOV_DOM_DMA_STREAM = 2, GOV_DOM_IO_LRU = 3 };
void gov_cache_register(mem_handle_t *h, u32 owner_id, u8 domain, u8 base_prio, u32 min_b, u32 max_b, u32 step_b, u8 pf_cost_q);
static void occ_hiz_pyr_sync(u32 active);
#include "occ_raster.c"
#include "occ_draw.c"
#include "occ_cull.c"
#include "occ_tests.c"
#include "occ_level.c"
#include "occ_objects.c"
#include "occ_scenery.c"
#include "occ_pbj.c"
#include "occ_hiz_v2.c"
/* ---- #1206 Slice 3: Culler memory contract lifecycle + occ_pub tail (migrated from 45_occ_glue.asm) ---- */
extern u8 set_pstats;
#if defined(TELEM) || defined(PLAYTEST)
void *__attribute__((stdcall)) dv_pool_alloc(u32 n);
#endif
static mem_handle_t occ_h_zb, occ_h_log, occ_h_cbuf, occ_h_fxs, occ_h_hiz_pyr;
static u32 occ_frame_t0;
MEM_CLIENT_CHECK(MEM_PROFILE_STEPPED, MEM_LIFE_MAP, 0u, HIZ_PYR_ALLOC, HIZ_PYR_ALLOC, HIZ_PYR_ALLOC, 70u, 0u, PQ_CULL);
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
static void occ_hiz_pyr_rebind(void *base, uint32_t granted, void *ctx)
{
    (void)ctx;
    hiz_ok = 0;
    hiz_v2_bind_pyr(0, 0, 0u);
    if (!base || granted < HIZ_PYR_BYTES) {
        hiz_min = 0; hiz_max = 0; hiz = 0; hizx = 0;
        return;
    }
    hiz_min = (u16 *)base;
    hiz_max = hiz_min + HIZ_PYR_TEXELS;
    hiz = hiz_min + HIZ_L3_OFF;
    hizx = hiz_max + HIZ_L3_OFF;
}
static void occ_hiz_pyr_sync(u32 active)
{
    if (!active) {
        if (occ_h_hiz_pyr.id) mem_release(&occ_h_hiz_pyr);
        else occ_hiz_pyr_rebind(0, 0u, 0);
        return;
    }
    if (occ_h_hiz_pyr.id && !hiz_min) mem_release(&occ_h_hiz_pyr);
    if (!occ_h_hiz_pyr.id) {
        static const mem_client_desc_t d = {
            .contract = {
                .req = { HIZ_V2_ID_PYR, 4096u, 0u, HIZ_PYR_ALLOC, HIZ_PYR_ALLOC, 70u,
                         (u8)MEM_LIFE_MAP, (u8)MEM_CLASS_CPU, (u8)MEM_OOM_DEGRADE, 0 },
                .step_bytes = HIZ_PYR_ALLOC, .profile = (u8)MEM_PROFILE_STEPPED,
                .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0
            },
            .fixed_hdr_bytes = 0u, .elem_bytes = 1u, .grow_quantum = HIZ_PYR_ALLOC, .disk_max_bytes = 0u,
            .on_rebind = occ_hiz_pyr_rebind, .ctx = 0, .client_id = (u16)HIZ_V2_ID_PYR,
            .pf_stage = PQ_CULL, .domain = GOV_DOM_CPU_CACHE, .base_prio = 70u, .reserved = { 0, 0, 0 }
        };
        (void)mem_bind_client(&occ_h_hiz_pyr, &d);
    } else {
        (void)mem_need(&occ_h_hiz_pyr, HIZ_PYR_BYTES);
    }
}
#pragma GCC pop_options
/* #1206 Slice D: culler-owned adaptive working buffers. occ_log starts at 128 KB and occ_cbuf starts at 64 KB; the culler itself
 * grows them (64 KB steps, max 384 KB) the frame after one came within 1/8 of full (unless under memory pressure) - BEFORE a triangle is dropped -
 * and decays them back toward their defaults after 120 frames below half full (or at once under memory pressure). */
#define OCC_AB_MIN   (64u << 10)
#define OCC_AB_DEF   (128u << 10)
#define OCC_AB_MAX   (384u << 10)
#define OCC_AB_GRAN  (4u << 10)
#define OCC_AB_STEP  (64u << 10)
#define OCC_AB_WIN   15u
struct occ_ab_win { u32 cur, prev; u8 fr; };
static u32 occ_log_want = OCC_AB_DEF, occ_cbuf_want = OCC_AB_MIN;
static struct occ_ab_win occ_log_w, occ_cbuf_w;
static __attribute__((target("no-sse,no-mmx"))) u32 occ_ab_up4k(u32 b)
{ return (b + OCC_AB_GRAN - 1u) & ~(OCC_AB_GRAN - 1u); }
static __attribute__((target("no-sse,no-mmx"))) u32 occ_ab_adapt(u32 want, u32 min_b, u32 peak, u32 cap, struct occ_ab_win *w)   /* peak / cap in the same unit (entries); integer only */
{
    u32 used_b;
    if (!cap) { w->fr = 0u; return want; }
    used_b = (((want >> 10) * peak) / cap) << 10;
    if (used_b > w->cur) w->cur = used_b;
    if (mem_pressure_active()) {
        u32 tgt = occ_ab_up4k(used_b);
        if (tgt < min_b) tgt = min_b;
        return tgt < want ? tgt : want;                  /* 0% idle margin under pressure */
    }
    if (peak >= cap - (cap >> 3)) {                      /* >= 7/8 full: grow now, for the next frame */
        w->fr = 0u;
        return want + OCC_AB_STEP <= OCC_AB_MAX ? want + OCC_AB_STEP : OCC_AB_MAX;
    }
    if (++w->fr >= OCC_AB_WIN) {
        u32 rmax = w->cur > w->prev ? w->cur : w->prev;
        u32 tight = occ_ab_up4k(rmax + OCC_AB_GRAN);
        w->prev = w->cur; w->cur = used_b; w->fr = 0u;
        if (tight < min_b) tight = min_b;
        if (tight > OCC_AB_MAX) tight = OCC_AB_MAX;
        if (want > tight) return tight;
    }
    return want;
}
u32 g_oc_sum[4], g_oc_n, g_occ_mm_l;      /* culler stats-second TSC sums & mismatch latch (61_stats.asm reads via equ) */
u32 occ_mem_prep(void)
{
    if (!occ_frame_t0) occ_frame_t0 = pf_now();
    if (!occ_zb) {
        mem_contract_t c = {
            .req = { 0xC100u, 64u, (u32)(OW * OH * 2), (u32)(OW * OH * 2), (u32)(OW * OH * 2), 0u, (u8)MEM_LIFE_FRAME, (u8)MEM_CLASS_CPU, (u8)MEM_OOM_REFUSE, 0 },
            .step_bytes = 0u, .profile = (u8)MEM_PROFILE_FIXED, .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0
        };
        if (mem_acquire(&c, &occ_h_zb) != (u32)MEM_ST_GRANTED || !occ_h_zb.base_addr) return 0u;
        occ_zb = (u16 *)(uintptr_t)occ_h_zb.base_addr;
    }
    if (!occ_log) {
        mem_contract_t c = {
            .req = { 0xC101u, 64u, OCC_AB_MIN, occ_log_want, OCC_AB_MAX, 0u, (u8)MEM_LIFE_FRAME, (u8)MEM_CLASS_ARENA, (u8)MEM_OOM_DEGRADE, 0 },
            .step_bytes = 0u, .profile = (u8)MEM_PROFILE_ARENA, .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0
        };
        if (mem_acquire(&c, &occ_h_log) > (u32)MEM_ST_DEGRADED || !occ_h_log.base_addr) return 0u;
        occ_log = (struct ulog *)(uintptr_t)occ_h_log.base_addr;
        occ_log_cap = occ_h_log.granted_bytes / (u32)sizeof(struct ulog);
    }
    if (!occ_cbuf) {
        mem_contract_t c = {
            .req = { 0xC102u, 64u, OCC_AB_MIN, occ_cbuf_want, OCC_AB_MAX, 0u, (u8)MEM_LIFE_FRAME, (u8)MEM_CLASS_ARENA, (u8)MEM_OOM_DEGRADE, 0 },
            .step_bytes = 0u, .profile = (u8)MEM_PROFILE_ARENA, .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0
        };
        if (mem_acquire(&c, &occ_h_cbuf) <= (u32)MEM_ST_DEGRADED && occ_h_cbuf.base_addr) {
            occ_cbuf = (u16 *)(uintptr_t)occ_h_cbuf.base_addr;
            occ_cbuf_max = (occ_h_cbuf.granted_bytes >> 1) - 8u;
        }
    }
    if (!fxs) {
        mem_contract_t c = {
            .req = { HIZ_V2_ID_FXS, 64u, (u32)(FX_N * 16u), (u32)(FX_N * 16u), 8u << 10, 0u, (u8)MEM_LIFE_FRAME, (u8)MEM_CLASS_ARENA, (u8)MEM_OOM_DEGRADE, 0 },
            .step_bytes = 0u, .profile = (u8)MEM_PROFILE_ARENA, .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0
        };
        if (mem_acquire(&c, &occ_h_fxs) <= (u32)MEM_ST_DEGRADED && occ_h_fxs.base_addr && occ_h_fxs.granted_bytes >= (u32)(FX_N * 16u)) {
            occ_objects_bind_fxs((void *)(uintptr_t)occ_h_fxs.base_addr);
        } else if (occ_h_fxs.id) {
            mem_release(&occ_h_fxs);
        }
    }
    occ_scenery_mem_init();
    occ_level_mem_init();
    occ_objects_mem_init();
    {
        u32 occ_active = (u32)(g_occ_on != 0u && *(volatile u16 *)STK_MAP_TYPE != 2u);
        occ_hiz_pyr_sync(occ_active);
        occ_cull_mem_sync(occ_active);
        (void)hiz_v2_mem_sync(occ_active, pbc_mapgen, HIZ_CACHE_TARGET_BYTES);
    }
    pbj_shrink_poll();                    /* #1206 Slice D: once a frame, not on every draw */
    occ_rec_on = (u32)set_pstats;
#if defined(TELEM) || defined(PLAYTEST)
    if (occ_rec_on && !occ_rec) occ_rec = (struct orec *)dv_pool_alloc(OREC_N * (u32)sizeof(struct orec));
#endif
    return 1u;
}
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
static void occ_life_emit(const mem_handle_t *h, u32 owner_id, u32 live_b, u32 dur_us)
{
    pf_lifetime_sample_t s;
    if (!h || !h->id || !h->granted_bytes) return;
    s.buffer_id = h->id;
    s.owner_id = owner_id;
    s.live_bytes = live_b <= h->granted_bytes ? live_b : h->granted_bytes;
    s.high_water_bytes = h->granted_bytes;
    s.first_use_us = 0u;
    s.last_use_us = dur_us;
    s.phase_mask = 0x3u;
    s.flags = 0u;
    s.reserved = 0u;
    pf_life_record(&s);
}
void occ_arena_end_frame(void)
{
    u32 dur_us = occ_frame_t0 ? pf_to_us(pf_now() - occ_frame_t0) : 0u;
    if (occ_log_n) occ_restore();
    /* #1206 Slice D: adapt the two working buffers from this frame's peaks (the undo log's peak is saturated at its cap by a full log, so a drop counts as full) */
    occ_log_want = occ_ab_adapt(occ_log_want, OCC_AB_MIN, occ_log_peak, occ_log_cap, &occ_log_w);
    occ_cbuf_want = occ_ab_adapt(occ_cbuf_want, OCC_AB_MIN, occ_cbuf_peak, occ_cbuf_max, &occ_cbuf_w);
#ifdef OCC_HYB
    hyb_snap_flush();     /* #1206 Slice D (P0): the hybrid snapshot must not keep pointers into occ_cbuf past this frame (see occ_hyb.c) */
#endif
    occ_life_emit(&occ_h_zb, 0xC100u, occ_h_zb.granted_bytes, dur_us);
    occ_life_emit(&occ_h_log, 0xC101u, occ_log_peak * (u32)sizeof(struct ulog), dur_us);
    occ_life_emit(&occ_h_cbuf, 0xC102u, occ_cbuf_peak * 2u, dur_us);
    occ_life_emit(&occ_h_fxs, HIZ_V2_ID_FXS, occ_h_fxs.granted_bytes, dur_us);
    occ_life_emit(&sc_h_scr, 0xC103u, sc_scr_peak, dur_us);
    occ_frame_t0 = 0u; occ_log_peak = 0u; occ_cbuf_peak = 0u; sc_scr_peak = 0u;
    /* #1206 Slice 5 + #1376: requester explicitly releases all MEM_LIFE_FRAME contracts for immediate aliasing */
    occ_zb = 0; zb_clr = 0; occ_zb_dirty = 0;
    occ_log = 0; occ_log_cap = 0; occ_cbuf = 0; occ_cbuf_max = 0;
    occ_objects_bind_fxs(0);
    mem_release(&occ_h_zb);
    mem_release(&occ_h_log);
    mem_release(&occ_h_cbuf);
    mem_release(&occ_h_fxs);
    occ_scenery_arena_end();
}
#pragma GCC pop_options
void occ_pub_tail_c(void)
{
    occ_valid = 0;
    if (set_pstats) {
        g_oc_sum[0] += pf_us[PQ_CULL] * pf_tsc_us;
        g_oc_sum[1] += occ_last.c_bsp; g_oc_sum[2] += occ_last.c_scn; g_oc_sum[3] += occ_last.c_env;
        g_oc_n++;
    }
    g_occ_mm_l = occ_mism; occ_mism = 0;
}
u32 cbsp_sse = 1;                         /* governor (asm/52_cbsp.asm): SSE node test in the collision BSP vector recursion */
#include "interp.c"
#include "tick.c"                       /* governor tick work (node-matrix skip) */
#include "present_pacing.c"             /* present pacing / Present-time frame logic (was 31_present_pacing.asm, #55) */
#include "pf.c"                         /* the profiling module's frame core (#327: quantities, thunks, frame close, windows, GPU idle split; was fa.c) */
#include "gov.c"
#include "cbsp.c"                       /* collision-BSP node tests (was 52_cbsp.asm, #55) */
#include "lights.c"                     /* dynamic-light scissor decisions (was 43_lights.asm, #55) */
#include "gov_waits.c"                  /* frame waits, limiter, CPU levers (was 47/53, #55) */
#include "gpu_ctx.c"                    /* D3D state save / restore for mod GPU passes */
#include "kern.c"                       /* which kernel runs (OXOS by export 445) and a readable stop (memory module, #770) */
#include "fb_pool.c"                   /* the frame-buffer pool (memory module; was 51_fb_pool.asm, #397) */
#include "gpu_res.c"                    /* resolution-switch state, screen-alias sync, loading-screen override (was 51_fb_pool.asm, #397) */
#include "gpu_surf.c"                   /* own surfaces / views (per-mode frees at res_switch) */
#include "gpu_arena.c"                  /* offscreen arena S2 (quarter + RT 2..6 in one block; knob arena_on) */
#include "memory.c"                     /* L1 greedy UMA memory manager runtime (#477) */
#include "gpu_push.c"                   /* bounded-chunk push writer on MakeSpace */
#include "gpu_own.c"                    /* D3D ownership layer (regions, dirtying, generations, CHECK) */
#include "flare.c"                      /* #1213: zero-stall batched NV2A lens-flare visibility (module: fx) */
#include "clear_hotkey.c"               /* clear hook & hotkey combo table (was 41_clear.asm, #55) */
#include "gpu_resolve.c"                /* the MSAA resolve surface, per-frame resolve, 1x composite, 1080I tiling (was 34_msaa_resolve.asm, #403) */
#include "gpu_hybrid.c"                 /* the hybrid UI state (480P WIDE / DYN HUD at 720p, the ANA viewport map; hy_at asm_tab; was 35_hybrid_480w.asm, #408) */
#include "shd_batch.c"                  /* arena S3 shadow batch (MEM v0 client in gpu_arena.c; knob shb_on, default 0) */
#include "gpu_span.c"                   /* GPU span meter on registry report slots */
#include "gpu_timing.c"                 /* GPU phase-marker logic (was 40_gpu_timing.asm; XS bracket, gm_wb, vsm/nup stamps, #55) */
#include "gpu_markers.c"                /* GPU phase markers, frame readback, clock calibration (was 49_gpu_markers.asm, #55) */
#include "dyn_res.c"                    /* dynamic resolution controller / level apply (was 33_dyn_res.asm, #55) */
#include "res_switch.c"                 /* resolution / D3D mode switch and Halo fixups (was 32_res_switch.asm, #55) */
#include "res_modes.c"                  /* resolution mode tables, site patching, res_compute / res_apply_sites / res_request_for_map (was 30_res_modes.asm, #55) */
#include "gpu_quad.c"                   /* screen quad via Begin / SetVertexData / End (every flavour; used by burst.c in dev/telem) */
#include "gpu_rs.c"                     /* render-state / pixel-shader encodings shared by seam.c and burst.c (every flavour) */
#include "gpu_preempt.h"                /* #1171: reusable 64-slot NV2A GPU preemption scheduler (64 bit-packed slots, 2.3 KB BSS) */
#include "gpu_preempt.c"
#include "fsx.c"                        /* the shared file layer, the Z: cache home and the ini (every flavour) */
#ifdef OCC_DISK_WIP
#include "occ_disk.c"                   /* #1206 Slice 6b: culler <map>.occ async Z: LRU backing + fc_pred prefetch (deferred, default OFF: see culler.md) */
#endif
#include "diskmode.c"                   /* DISK SPEED: the drive's transfer mode, tested and kept in the ini (every flavour; #786; called from kern_boot and the ui module) */
#include "sv.c"                         /* the saves folder in the game folder (#778; only a flavour with SAVES_FOLDER; it is called from fx_ini_load) */
#include "ui_opts.c"                    /* the ui module: the MOD OPTIONS registry and settings (was 20_menu.asm data, #411) */
#include "ui_inject.c"                  /* the ui module: the MOD OPTIONS tag injection at every map load (was 20_menu.asm code, #412) */
#include "ui_menu.c"                    /* the ui module: the MOD OPTIONS menu events, the AA skip (was 20_menu.asm code, #413) */
#include "sv_scan.c"                    /* the save scanner (#857; only a flavour with SAVES_FOLDER; called once per Present from telem_net_tick, in the main menu only) */
#include "sv_imp.c"                     /* the staged save import (#867; only a flavour with SAVES_FOLDER; svi_tick from telem_net_tick in the main menu, svi_boot_run from sv_boot) */
#include "shotfs.c"                     /* screenshot / bug snapshot folders: scan once, limits, oldest-delete, free space, tmp + rename (every flavour) */
#include "bootsec.c"                    /* #900, #889 S5e: the stub that loads the boot-only section H7BOOT (XeLoadSection), runs it and frees it (every flavour; release and playtest fail closed to the dashboard); the code itself (the switch: swap.c, in dev also kread.c; #827, #806, #895) is the object src/dev/boot_sec.c at BOOT_VA */
#pragma GCC pop_options
#if defined(TELEM)
#include "dev/devdir.c"                     /* #700: the dev root D:\h720dev, its owning folders, caps and rotation (before telem.c, burst.c and the asm telem file) */
#include "dev/telem.c"                      /* debug builds only (-DTELEM) */
#include "dev/camo.c"                       /* BACK+L3 active-camo test switch (#51; debug builds) */
#endif
#include "seam.c"                       /* SEAM (every flavour; the AA menu entry SEAM, ) */
#ifdef DETCTR
#include "dev/gpu_pass.c"                   /* (6): empty pass at gm_post behind the gpass_on poke (#796: a --det-ctr build's) */
#endif
#ifdef TELEM
#include "dev/t0d.c"                       /* governor stage T0d measurements behind the t0d_on poke (debug builds) */
#include "dev/cv0.c"                        /* culler v2 V0 meters behind the cv0_on poke (debug builds) */
#endif
#ifdef OCC_HYB
#include "occ_hyb.c"                        /* #1206 Slice A: culler hybrid V1 (all flavours; L1 mem_acquire + 4-slot arming) */
#endif
#ifdef TELEM
#ifdef DETCTR
#include "dev/ea_skin.c"                    /* hardware edge AA for far skinned characters behind the ea_skin poke (#796: a --det-ctr build's) */
#endif
#include "dev/burst.c"                      /* frame burst capture behind the burst_cmd poke (dev) */
#include "dev/hit.c"                        /* #964: one-shot entry probes for changed functions (dev only; xbx arms them in the .xbe) */
#endif
#ifdef PLAYTEST
#include "playtest/playtest.c"                   /* playtest flavour (frame-time ring, state.txt formatter) */
#endif
#if defined(TELEM) || defined(PLAYTEST)
#include "dev/dv_mem.c"                     /* dev / playtest-only memory: the dv_* allocators and the dv_mem counter (memory module) */
#include "dev/crumb.c"                   /* #987 S3/PR2: breadcrumb ring + crash-record/H7PK seal (0 B release; before pf_ov.c and rl.c) */
#include "dev/crash_fs_fatx.h"           /* #987 PR 3: FATX atomic write + keep-5 prune ops (0 B release) */
#endif
#pragma GCC push_options
#pragma GCC optimize("Os")
#include "pf_ov.c"                       /* the stats overlay text formatter (#349; was 61_stats.asm stats_build; reads the C sources, last of the subsystems) */
#pragma GCC pop_options
#ifdef TELEM
#include "dev/rl.c"                         /* #764 H0: quick relaunch, register snapshot, drill selector (recovery module, dev only) */
#endif

/* Tier 2 deep-debug probes (#1020-#1025, recovery module): strictly opt-in.
 * With no H7_DBG_* macro defined the preprocessor removes this whole block, so
 * release, playtest, and default dev builds are byte-identical (0 B delta).
 * dbg_arena.c is included whenever ANY probe is on, not only under
 * H7_DBG_ARENA: every probe carves its ring/table from the arena reserve.
 * Include order is the arena first, then the probes in issue order. The
 * #error keeps the headers' fail-closed rule reachable from this TU: a probe
 * macro without TELEM is a compile error, never silently dropped. */
#if (defined(H7_DBG_ARENA) || defined(H7_DBG_FLIGHT) || defined(H7_DBG_NV2A) || \
     defined(H7_DBG_STACK) || defined(H7_DBG_D3D) || defined(H7_DBG_MEMGUARD)) && !defined(TELEM)
#error "Tier-2 debug probes are dev-only (TELEM required)"
#endif
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os", "no-tree-vectorize")
#if defined(TELEM) && (defined(H7_DBG_ARENA) || defined(H7_DBG_FLIGHT) || defined(H7_DBG_NV2A) || \
     defined(H7_DBG_STACK) || defined(H7_DBG_D3D) || defined(H7_DBG_MEMGUARD))
#include "dev/dbg_arena.c"               /* #1020: debug RAM reserve every Tier 2 probe allocates from (dev, opt-in) */
#endif
#if defined(TELEM) && defined(H7_DBG_FLIGHT)
#include "dev/dbg_flight.c"              /* #1021: flight recorder ring in the dbg arena (dev, opt-in) */
#endif
#if defined(TELEM) && defined(H7_DBG_NV2A)
#include "dev/dbg_nv2a.c"                /* #1022: NV2A kick history ring in the dbg arena (dev, opt-in) */
#endif
#if defined(TELEM) && defined(H7_DBG_STACK)
#include "dev/dbg_stack.c"               /* #1023: stack canaries + hang sampler ring in the dbg arena (dev, opt-in) */
#endif
#if defined(TELEM) && defined(H7_DBG_D3D)
#include "dev/dbg_d3d.c"                 /* #1024: D3D leak/double-free table in the dbg arena (dev, opt-in) */
#endif
#if defined(TELEM) && defined(H7_DBG_MEMGUARD)
#include "dev/dbg_memguard.c"            /* #1025: memory guard quarantine ring in the dbg arena (dev, opt-in) */
#endif
#pragma GCC pop_options
