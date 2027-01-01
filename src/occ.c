/* occ.c - Halo720 C module unity-build root (#1507: legacy occlusion culler & memory manager excised).
 * Built by tools/h7 build with gcc -m32 -march=pentium3 (MMX + SSE1 only), linked flat at OCC_VA inside the cave. */
#include <stddef.h>
#include <stdint.h>
typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef unsigned long long u64;
typedef int s32;
typedef short s16;
#include "helpers.h"
#include "stock/stock.h"
#ifdef TELEM
#include "dev/dbg_flight.h"
#include "dev/dbg_nv2a.h"
#else
#define H7_FLIGHT_LOG(cat, ev, a0, a1, tsc) ((void)0)
#endif

#define OCC_HOT_BEGIN _Pragma("GCC push_options") _Pragma("GCC optimize(\"O2\")")
#define OCC_HOT_END   _Pragma("GCC pop_options")

#define CAM_POS  ((const float *)0x2FC6C8)
#define CAM_FWD  ((const float *)0x2FC6D4)
#define CAM_UP   ((const float *)0x2FC6E0)
#define FR_VERTS ((const float *)0x2FC7FC)
#define DYN_IB   (*(const u32 *)0x2E35ECu)
#define EXALLOC_OCC(n) ((*(void *(__attribute__((stdcall)) **)(u32))0x1D66A0u)(n))

u32 h7_frame_no;
const float *g_sem_datum;

void occ_ov_syms(void)
{
#define PFSYM(sym, arr, q) __asm__ volatile(".globl " #sym "\n\t.set " #sym ", " #arr " + %c0" :: "i"((q) * 4))
    PFSYM(pf_c_pace, pf_cyc, PQ_PACE_WAIT);
    PFSYM(pf_c_ovl, pf_cyc, PQ_OVL_CPU);
    PFSYM(pf_s_vbl, pf_ps, PQ_VBL_WAIT);
    PFSYM(pf_n_tear, pf_cnt, PQ_TEAR);
    PFSYM(pf_u_mk, pf_us, PQ_MK);
    PFSYM(pf_u_upsc, pf_us, PQ_UPSC);
    PFSYM(pf_s_pace, pf_ps, PQ_PACE_WAIT);
    PFSYM(pf_s_ovl, pf_ps, PQ_OVL_CPU);
    PFSYM(pf_s_tear, pf_ps, PQ_TEAR);
    PFSYM(pf_s_busy, pf_ps, PQ_GPU_BUSY);
    PFSYM(pf_p_busy, pf_pn, PQ_GPU_BUSY);
    PFSYM(pf_s_span, pf_ps, PQ_GPU_SPAN);
    PFSYM(pf_s_per, pf_ps, PQ_GPU_PERIOD);
    PFSYM(pf_p_per, pf_pn, PQ_GPU_PERIOD);
    PFSYM(pf_s_ovlg, pf_ps, PQ_OVL_GPU);
    PFSYM(pf_p_ovlg, pf_pn, PQ_OVL_GPU);
}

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

#define CV_SCOPE(id) ((void)0)

static inline float minf(float a, float b) { return a < b ? a : b; }
static inline float maxf(float a, float b) { return a > b ? a : b; }
static inline float fabsf_(float a) { return a < 0.0f ? -a : a; }
static inline int clampi(int v, int lo, int hi) { return v < lo ? lo : v > hi ? hi : v; }
static inline int floori(float x) { int i = (int)x; return (float)i > x ? i - 1 : i; }
static inline int ceili(float x)  { int i = (int)x; return (float)i < x ? i + 1 : i; }

#if defined(TELEM) || defined(PLAYTEST)
void dv_avail_sample(void);
#endif

u32 cbsp_sse = 1;
#pragma GCC push_options
#pragma GCC optimize("Os")
#include "occ_pbj.c"
#include "interp.c"
#include "tick.c"
#include "present_pacing.c"
#include "pf.c"
#include "fctx.c"
#include "cbsp.c"
#include "lights.c"
#include "frame_waits.c"
#include "gpu_ctx.c"
#include "kern.c"
#include "fb_pool.c"
#include "gpu_res.c"
#include "gpu_surf.c"
#include "gpu_arena.c"
#include "gpu_push.c"
#include "gpu_own.c"
#include "clear_hotkey.c"
#include "gpu_resolve.c"
#include "gpu_hybrid.c"
#include "shd_batch.c"
#include "gpu_span.c"
#include "gpu_timing.c"
#include "gpu_markers.c"
#include "res_switch.c"
#include "res_modes.c"
#include "gpu_quad.c"
#include "gpu_rs.c"
#include "gpu_preempt.h"
#include "gpu_preempt.c"
#include "fsx.c"
#include "diskmode.c"
#include "sv.c"
#include "ui_opts.c"
#include "ui_inject.c"
#include "ui_menu.c"
#include "sv_scan.c"
#include "sv_imp.c"
#include "shotfs.c"
#include "bootsec.c"
#pragma GCC pop_options
#if defined(TELEM)
#include "dev/devdir.c"
#include "dev/telem.c"
#include "dev/camo.c"
#endif
#include "seam.c"
#ifdef DETCTR
#include "dev/gpu_pass.c"
#endif
#ifdef TELEM
#include "dev/burst.c"
#include "dev/hit.c"
#endif
#ifdef PLAYTEST
#include "playtest/playtest.c"
#endif
#if defined(TELEM) || defined(PLAYTEST)
#include "dev/dv_mem.c"
#include "dev/crumb.c"
#include "dev/crash_fs_fatx.h"
#endif
#pragma GCC push_options
#pragma GCC optimize("Os")
#include "pf_ov.c"
#pragma GCC pop_options
#ifdef TELEM
#include "dev/rl.c"
#endif
#if (defined(H7_DBG_ARENA) || defined(H7_DBG_FLIGHT) || defined(H7_DBG_NV2A) || \
     defined(H7_DBG_STACK) || defined(H7_DBG_D3D) || defined(H7_DBG_MEMGUARD)) && !defined(TELEM)
#error "Tier-2 debug probes are dev-only (TELEM required)"
#endif
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os", "no-tree-vectorize")
#if defined(TELEM) && (defined(H7_DBG_ARENA) || defined(H7_DBG_FLIGHT) || defined(H7_DBG_NV2A) || \
     defined(H7_DBG_STACK) || defined(H7_DBG_D3D) || defined(H7_DBG_MEMGUARD))
#include "dev/dbg_arena.c"
#endif
#if defined(TELEM) && defined(H7_DBG_FLIGHT)
#include "dev/dbg_flight.c"
#endif
#if defined(TELEM) && defined(H7_DBG_NV2A)
#include "dev/dbg_nv2a.c"
#endif
#if defined(TELEM) && defined(H7_DBG_STACK)
#include "dev/dbg_stack.c"
#endif
#if defined(TELEM) && defined(H7_DBG_D3D)
#include "dev/dbg_d3d.c"
#endif
#if defined(TELEM) && defined(H7_DBG_MEMGUARD)
#include "dev/dbg_memguard.c"
#endif
#pragma GCC pop_options
