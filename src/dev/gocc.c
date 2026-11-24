/* gocc.c - governor GPU OCCLUDER BUFFER (study, debug builds; included from occ.c under TELEM).
 *
 * Goal : when the CPU is the bottleneck, the GPU renders the culler's 256x144 depth buffer and the CPU
 * reads it back (UMA) instead of rasterizing the occluders itself. Staged so each HW step can be enabled from the PC
 * (gocc_stage) and the lock risk of each new GPU element is isolated:
 *   1 = at the culler's frame hook: switch to our 256x144 R5G6B5 + LIN_D16 targets, clear Z, report fence, restore
 *       Halo's state, kick; then wait for the fence and read the buffer back (timing: GPU latency + readback)
 *   2 = + our vertex program + one test triangle (later)
 *   3 = + last frame's level occluder ranges (later)
 * Depth encoding plan: oPos.z = QK x w, oPos.w = view distance -> the D16 value IS the culler's q (no conversion). */
#include "../helpers.h"
#define GD_DEV            0x18F800u
#define GD_SAVE           ((void (WS_STDCALL *)(void *))0x184E50)
#define GD_RESTORE        ((void (WS_STDCALL *)(void *))0x184FE0)
#define GD_SETRT          ((void (WS_STDCALL *)(void *, void *))0x1812C0)
#define GD_CLEAR          ((void (WS_STDCALL *)(u32, void *, u32, u32, float, u32))0x1830A0)
#define GD_STARTPUSH      ((u32 *(WS_STDCALL *)(u32))0x188660)
#define GD_VIS_ENTRY      ((u32 (WS_STDCALL *)(u32))0x181080)
#define GOCC_SLOT         0x730u      /* report slot registry: src/asm/40_gpu_timing.asm */
#define GOCC_W            256u
#define GOCC_H            144u
#define GOCC_BYTES        (GOCC_W * GOCC_H * 2u)          /* 72 KB per surface (R5G6B5 / D16) */

u32 gocc_stage;                           /* PC poke: 0 off */
u32 gocc_va;                              /* asm (occ_fhook): 2 x 72 KB contiguous, colour then depth */
float gocc_clear_z = 0.25f;               /* stage 1 check value (D16: 0x3FFF) */
volatile u32 gocc_wait_cyc;
u32 gocc_n, gocc_read_cyc, gocc_timeout_n, gocc_v0, gocc_v1, gocc_bad, gocc_sum;
static u32 gocc_col[6], gocc_zs[6], gocc_ready;
static u8 gocc_state[0x300] __attribute__((aligned(16)));
static struct gpu_vsk gocc_vsk;           /* Halo's shader / hw 0-1 around D3D's save / restore (gpu_ctx.c) */
u16 *gocc_copy;                           /* asm: ExAllocatePool 72 KB (cached copy the culler will read) */

static void gocc_kick(void) { u32 c = GD_DEV; __asm__ volatile ("call *%1" : "+c"(c) : "r"(0x188180u) : "eax", "edx", "memory"); }
static void gocc_surf(u32 *s, const u32 *tmpl, u32 code, u32 phys)
{
    u32 i;
    for (i = 0; i < 6; i++) s[i] = tmpl[i];
    s[0] = (tmpl[0] & 0xFFFF0000u) | 0x100u;                       /* refcount high (D3D AddRef / Release safe) */
    s[1] = phys; s[2] = 0;
    s[3] = (tmpl[3] & 0xFFFF00FFu) | (code << 8);                  /* format code */
    s[4] = ((GOCC_W * 2u / 64u - 1u) << 24) | ((GOCC_H - 1u) << 12) | (GOCC_W - 1u);
    s[5] = 0;
}
static void gocc_init(void)
{
    u32 phys = gocc_va & 0x0FFFFFFFu;
    gocc_surf(gocc_col, (const u32 *)(GD_DEV + 0x2150u), 0x11u, phys);               /* LIN_R5G6B5 */
    gocc_surf(gocc_zs, (const u32 *)(GD_DEV + 0x219Cu), 0x30u, phys + GOCC_BYTES);   /* LIN_D16 */
    gocc_ready = 1;
}
static u32 gocc_entry;
/* the culler's frame hook, before occ_frame (GPU state: Halo's window begin + clear done) */
void gocc_frame_pass(void)
{ DEV_SCOPE();
    CV_SCOPE(CV_HYB); /* legacy GPU culler study attribution */
    FR_SCOPE(gocc_frame_pass);
    u32 *p;
    if (gocc_stage != 1u || !gocc_va) return;
    if (!gocc_ready) gocc_init();
    gown_begin(GOR_GOCC);                                          /* one gpu_own.c region (D3D save / restore bracket) */
    gpu_vs_keep(&gocc_vsk);
    GD_SAVE(gocc_state);
    GD_SETRT(gocc_col, gocc_zs);
    GD_CLEAR(0, 0, 1u, 0, gocc_clear_z, 0);                        /* Xbox D3DCLEAR_ZBUFFER = 1 (0x1830A0 tests 1 / 0xF0) */
    gocc_entry = gown_report(GOCC_SLOT);
    if (gocc_entry) {
        p = GD_STARTPUSH(GD_DEV);
        p[0] = 0x00040110u; p[1] = 0;                              /* WAIT_FOR_IDLE (writes landed) */
        p[2] = 0x000417D0u; p[3] = (gocc_entry & 0x2FFFFFFu) | 0x1000000u;   /* GET_REPORT -> status */
        *(u32 **)GD_DEV = p + 4;
    }
    GD_RESTORE(gocc_state);
    gpu_vs_fix(&gocc_vsk);
    gown_end(GOR_GOCC, GO_DEFER | GO_REPORT | GO_KEEPRT);
    gocc_kick();
}
/* right after: wait for the fence, read the buffer back (stage 1: check the clear value) */
void gocc_frame_read(void)
{ DEV_SCOPE();
    CV_SCOPE(CV_HYB); /* legacy GPU culler study attribution */
    u32 t0, t1, i, s = 0, hi;
    volatile u32 *st;
    const u16 *z;
    if (gocc_stage != 1u || !gocc_va || !gocc_entry || !gocc_copy) return;
    st = (volatile u32 *)(gocc_entry + 12u);
    __asm__ volatile ("rdtsc" : "=a"(t0), "=d"(hi));
    for (;;) {
        __asm__ volatile ("rdtsc" : "=a"(t1), "=d"(hi));
        if (*st != 0xFFFFFFFFu) break;
        if (t1 - t0 > 1400u * 20000u) { gocc_wait_cyc += t1 - t0; gocc_timeout_n++; gocc_entry = 0; return; }   /* 20 ms: give up this frame; book the existing wait meter on timeout too */
    }
    gocc_wait_cyc += t1 - t0;
    {   /* WC memory: 8-byte MOVQ reads into a cached copy (HW u16 reads of WC = 4.9 ms for 72 KB) */
        const u8 *src = (const u8 *)(gocc_va + GOCC_BYTES); u8 *dst = (u8 *)gocc_copy;
        for (i = 0; i < GOCC_BYTES; i += 32)
            __asm__ volatile ("movq (%0), %%mm0\n\tmovq 8(%0), %%mm1\n\tmovq 16(%0), %%mm2\n\tmovq 24(%0), %%mm3\n\t"
                              "movq %%mm0, (%1)\n\tmovq %%mm1, 8(%1)\n\tmovq %%mm2, 16(%1)\n\tmovq %%mm3, 24(%1)"
                              :: "r"(src + i), "r"(dst + i) : "memory");
        __asm__ volatile ("emms");
    }
    z = gocc_copy;
    for (i = 0; i < GOCC_W * GOCC_H; i += 4) s += (u32)z[i] + z[i + 1] + z[i + 2] + z[i + 3];
    __asm__ volatile ("rdtsc" : "=a"(t0), "=d"(hi));
    gocc_read_cyc += t0 - t1;
    gocc_v0 = z[0]; gocc_v1 = z[GOCC_W * GOCC_H - 1]; gocc_sum = s;
    if (z[0] != z[GOCC_W * GOCC_H - 1]) gocc_bad++;
    gocc_n++; gocc_entry = 0;
}

/* ---- stage 2 : last frame's REAL depth, downsampled by the GPU ----
 * SDK (depth-compression white paper): tiling + Z compression live in the memory controller - GPU / CPU reads return
 * plain values (Hardware: CPU reads of Halo's LIN_D24S8 depth = clean values, sky 0xFFFFFF). A depth FORMAT bound
 * as a texture means shadow compare (0/1), so the depth memory is read through an A8R8G8B8 header (same data / pitch).
 * At the post phase (3D done): point-sample the W x H view into our 256x144 A8R8G8B8 target (D3D's copy path, as the
 * hybrid upscale), fence. Next frame's culler hook reads it only if the fence passed (no wait). */
#define GD_AACOPY_SETUP   ((void (WS_STDCALL *)(void *, void *, void *, u32))0x184D80)
#define GD_AA_QUAD        ((u32 *(WS_STDCALL *)(u32 *, u32, u32, void *))0x185100)
#define GOCC_SLOT2        0x731u
static u32 gocc_dsrc[6], gocc_dst[6], gocc_entry2, gocc_tgt, gocc_rd;
u32 gocc_cva;                             /* asm: 2 x 147 KB CACHED contiguous targets (0 = use gocc_va, WC) */
u32 gocc2_conv_cyc;
static u32 gocc_have, gocc_have_frame, gocc_post_frame;
struct gocc_cam { float P[3], F[3], R[3], U[3], tx0, ty1, sxk, syk; u32 ok; };
static struct gocc_cam gpc, gdc;          /* camera at post (pending) / of the data read this frame */
static const u32 *gocc_raw;
u32 gocc2_posted, gocc2_ready, gocc2_late, gocc2_read_cyc, gocc2_sky, gocc2_mid, gocc2_min, gocc2_w, gocc2_h;
void gocc_post(u32 W, u32 H)
{ DEV_SCOPE();
    CV_SCOPE(CV_HYB); /* legacy GPU culler study attribution */
    const u32 *z = (const u32 *)(GD_DEV + 0x219Cu);
    u32 *p, *q, k;
    float su, sv;
    if (gocc_stage < 2u || !gocc_va || !z[1] || !W || !H) return;
    if (gocc_entry2) { gocc2_late++; return; }                     /* last copy not consumed yet */
    for (k = 0; k < 6; k++) gocc_dsrc[k] = z[k];
    gocc_dsrc[0] = (z[0] & 0xFFFF0000u) | 0x100u; gocc_dsrc[2] = 0;
    gocc_dsrc[3] = (z[3] & 0xFFFF00FFu) | (0x12u << 8);            /* LIN_A8R8G8B8 view of LIN_D24S8 */
    for (k = 0; k < 6; k++) gocc_dst[k] = gocc_dsrc[k];
    gocc_tgt = gocc_cva ? gocc_cva + (gocc2_posted & 1u) * (GOCC_W * GOCC_H * 4u) : gocc_va;
    gocc_dst[1] = gocc_tgt & 0x0FFFFFFFu;
    gocc_dst[4] = ((GOCC_W * 4u / 64u - 1u) << 24) | ((GOCC_H - 1u) << 12) | (GOCC_W - 1u);
    gown_begin(GOR_GOCC);                                          /* one gpu_own.c region (D3D's AA-copy protocol) */
    gpu_vs_keep(&gocc_vsk);
    GD_SAVE(gocc_state);
    GD_AACOPY_SETUP(gocc_state, gocc_dst, gocc_dsrc, 1u);          /* filter 1 = point */
    p = GD_STARTPUSH(GD_DEV);
    q = GD_AA_QUAD(p, 1u, 1u, 0);
    if (q == p + 0x26) {                                           /* {x, y, u, v} x 3 at dwords 0x18..0x23 */
        su = (float)W / (float)GOCC_W; sv = (float)H / (float)GOCC_H;
        for (k = 0x18; k < 0x24; k += 4) { ((float *)p)[k + 2] *= su; ((float *)p)[k + 3] *= sv; }
    }
    *(u32 **)GD_DEV = q;
    GD_RESTORE(gocc_state);
    gpu_vs_fix(&gocc_vsk);
    gocc_entry2 = gown_report(GOCC_SLOT2);
    if (gocc_entry2) {
        p = GD_STARTPUSH(GD_DEV);
        p[0] = 0x00040110u; p[1] = 0;
        p[2] = 0x000417D0u; p[3] = (gocc_entry2 & 0x2FFFFFFu) | 0x1000000u;
        *(u32 **)GD_DEV = p + 4;
    }
    gown_end(GOR_GOCC, GO_DEFER | GO_REPORT | GO_KEEPRT);
    gocc2_posted++; gocc2_w = W; gocc2_h = H; gocc_rd = gocc_tgt; gocc_post_frame = occ_frame_no;
    {   /* governor stage 4: the view this depth belongs to (this frame's culler camera) */
        u32 j; for (j = 0; j < 3; j++) { gpc.P[j] = cP[j]; gpc.F[j] = cF[j]; gpc.R[j] = cR[j]; gpc.U[j] = cU[j]; }
        gpc.tx0 = tx0; gpc.ty1 = ty1; gpc.sxk = sxk; gpc.syk = syk; gpc.ok = occ_valid;
    }
}
/* culler hook: the copy of last frame if the GPU is done (else nothing - the CPU raster runs as before) */
void gocc_frame_read2(void)
{ DEV_SCOPE();
    CV_SCOPE(CV_HYB); /* legacy GPU culler study attribution */
    u32 t0, t1, hi, i, sky = 0, mn = 0xFFFFFFu;
    const u8 *src; u8 *dst; const u32 *d;
    gocc_have = 0;
    if (gocc_stage < 2u || !gocc_entry2 || !gocc_copy) return;
    if (*(volatile u32 *)(gocc_entry2 + 12u) == 0xFFFFFFFFu) return;   /* not done yet: try next frame */
    __asm__ volatile ("rdtsc" : "=a"(t0), "=d"(hi));
    src = (const u8 *)gocc_rd; dst = (u8 *)gocc_copy;
    if (gocc_rd == gocc_va) {                                      /* WC target: MOVQ copy into the cached staging */
        for (i = 0; i < GOCC_W * GOCC_H * 4u; i += 32)
            __asm__ volatile ("movq (%0), %%mm0\n\tmovq 8(%0), %%mm1\n\tmovq 16(%0), %%mm2\n\tmovq 24(%0), %%mm3\n\t"
                              "movq %%mm0, (%1)\n\tmovq %%mm1, 8(%1)\n\tmovq %%mm2, 16(%1)\n\tmovq %%mm3, 24(%1)"
                              :: "r"(src + i), "r"(dst + i) : "memory");
        __asm__ volatile ("emms");
        d = (const u32 *)gocc_copy;
    } else {                                                       /* cached target: prefetch, read in place */
        for (i = 0; i < GOCC_W * GOCC_H * 4u; i += 32) __asm__ volatile ("prefetchnta (%0)" :: "r"(src + i));
        d = (const u32 *)src;
    }
    for (i = 0; i < GOCC_W * GOCC_H; i++) { u32 v = d[i] >> 8; if (v == 0xFFFFFFu) sky++; else if (v < mn) mn = v; }   /* (= the read) */
    gocc2_sky = sky; gocc2_min = mn; gocc2_mid = d[GOCC_W * (GOCC_H / 2u) + GOCC_W / 2u] >> 8;
    __asm__ volatile ("rdtsc" : "=a"(t1), "=d"(hi));
    gocc2_read_cyc += t1 - t0;
    gocc_raw = d; gocc_have = 1; gocc_have_frame = gocc_post_frame; gdc = gpc;
    if (gocc_stage == 2u) {   /* the culler's q (placeholder scale until calibrated): (0xFFFFFF - depth) -> u16, into the first half of gocc_copy */
        u16 *qo = gocc_copy;
        for (i = 0; i < GOCC_W * GOCC_H; i++) { u32 v = 0xFFFFFFu - (d[i] >> 8); qo[i] = (u16)(v > 0xFFFFu ? 0xFFFFu : v); }
        __asm__ volatile ("rdtsc" : "=a"(t0), "=d"(hi));
        gocc2_conv_cyc += t0 - t1;
    }
    gocc2_ready++; gocc_entry2 = 0;
}

/* ---- stage 3: calibrate + validate against the CPU buffer (no use yet) ----
 * At occ_frame (before its clear) occ_zb still holds LAST frame's CPU occluder buffer; the GPU copy read this frame is
 * last frame's depth (same camera when it was posted the frame before). D24: z ~ 1 - n/d -> q = K (0xFFFFFF - depth).
 * K = peak of the per-texel ratio histogram (1/32 octave bins); agreement stats with that K. */
#define GC_OCT  48u
static u16 gc_hist[GC_OCT * 32u];
float gocc_K;
u32 gocc_K1000, gocc3_n, gocc3_tex, gocc3_agree, gocc3_gpu_near, gocc3_cpu_near, gocc3_cyc, gocc3_skip;
static u32 gc_bin(float r)
{
    union { float f; u32 u; } x; s32 e;
    x.f = r; e = (s32)((x.u >> 23) & 255u) - 127 + 24;               /* octaves 2^-24 .. 2^23 */
    if (e < 0 || e >= (s32)GC_OCT) return 0xFFFFFFFFu;
    return (u32)e * 32u + ((x.u >> 18) & 31u);
}
static float gc_val(u32 b) { union { float f; u32 u; } x; x.u = ((b / 32u + 127u - 24u) << 23) | ((b & 31u) << 18) | (1u << 17); return x.f; }
static void gocc_calib(void)
{ DEV_SCOPE();
    CV_SCOPE(CV_HYB); /* legacy GPU culler study attribution */
    u32 t0 = rdtsc32(), i, best = 0, bn = 0, n = 0, ag = 0, gn = 0, cn = 0;
    const u16 *q = occ_zb;
    if (gocc_stage != 3u || !gocc_have || !q) return;
    gocc_have = 0;
    if (gocc_have_frame + 1u != occ_frame_no || zb_clr != occ_zb) { gocc3_skip++; return; }   /* not the last frame's data */
    for (i = 0; i < GC_OCT * 32u; i++) gc_hist[i] = 0;
    for (i = 0; i < GOCC_W * GOCC_H; i++) {
        u32 v = gocc_raw[i] >> 8, b;
        if (q[i] < 64u || v >= 0xFFFFFFu) continue;
        b = gc_bin((float)q[i] / (float)(0xFFFFFFu - v));
        if (b != 0xFFFFFFFFu && gc_hist[b] < 0xFFFFu) gc_hist[b]++;
        n++;
    }
    for (i = 0; i < GC_OCT * 32u; i++) if (gc_hist[i] > bn) { bn = gc_hist[i]; best = i; }
    if (n >= 256u) {
        float k = gc_val(best);
        gocc_K = gocc_K > 0.0f ? 0.9f * gocc_K + 0.1f * k : k;
        gocc_K1000 = (u32)(gocc_K * 1e9f);                         /* (x 1e9 for the peek) */
        for (i = 0; i < GOCC_W * GOCC_H; i++) {
            u32 v = gocc_raw[i] >> 8; float g, c;
            if (q[i] < 64u || v >= 0xFFFFFFu) continue;
            g = gocc_K * (float)(0xFFFFFFu - v); c = (float)q[i];
            if (g > c * 1.06f) gn++; else if (g < c * 0.94f) cn++; else ag++;
        }
        gocc3_tex = n; gocc3_agree = ag; gocc3_gpu_near = gn; gocc3_cpu_near = cn; gocc3_n++;
    }
    gocc3_cyc += rdtsc32() - t0;
}

/* ---- stage 4: USE it. occ_frame (after its clear) fills the occluder buffer from last frame's GPU depth:
 * same view (early out) -> q = K (0xFFFFFF - depth) x (1 - bias); moved -> forward reprojection: each texel back to a
 * world point (old view), into the new view, min-combined (farthest = conservative) per texel; texels nothing lands
 * on stay 0 (no occlusion). The CPU occluder raster (BSP + scenery) is skipped for the frame (gocc_used). */
u32 gocc_used, gocc4_n, gocc4_same, gocc4_reproj, gocc4_cyc, gocc4_nodata, gocc4_written;
float gocc_bias = 0.97f, gocc_pos_eps = 0.002f, gocc_dir_eps = 0.99999f;
u32 gocc_K_fixed;                         /* PC poke: K x 1e9 (0 = stage 3's calibrated value) */
static void gocc_fill(void)
{ DEV_SCOPE();
    CV_SCOPE(CV_HYB); /* legacy GPU culler study attribution */
    u32 t0 = rdtsc32(), x, y, n = 0;
    u16 *zb = occ_zb;
    float K, dp0, dp1, dp2;
    gocc_used = 0;
    if (gocc_stage != 4u || !zb) return;
    if (!gocc_have || !gdc.ok || gocc_have_frame + 2u < occ_frame_no) { gocc4_nodata++; gocc_have = 0; return; }
    gocc_have = 0;
    K = gocc_K_fixed ? (float)gocc_K_fixed * 1e-9f : gocc_K;
    if (!(K > 0.0f)) { gocc4_nodata++; return; }
    dp0 = cP[0] - gdc.P[0]; dp1 = cP[1] - gdc.P[1]; dp2 = cP[2] - gdc.P[2];
    if (dp0 * dp0 + dp1 * dp1 + dp2 * dp2 < gocc_pos_eps * gocc_pos_eps &&
        cF[0] * gdc.F[0] + cF[1] * gdc.F[1] + cF[2] * gdc.F[2] > gocc_dir_eps &&
        cU[0] * gdc.U[0] + cU[1] * gdc.U[1] + cU[2] * gdc.U[2] > gocc_dir_eps &&
        tx0 == gdc.tx0 && ty1 == gdc.ty1 && sxk == gdc.sxk && syk == gdc.syk) {
        float kb = K * gocc_bias;                               /* early out: same view */
        for (x = 0; x < GOCC_W * GOCC_H; x++) {
            u32 v = gocc_raw[x] >> 8; float q;
            if (v >= 0xFFFFFFu) continue;
            q = kb * (float)(0xFFFFFFu - v);
            zb[x] = (u16)(q > 65535.0f ? 65535u : (u32)q); n++;
        }
        gocc4_same++;
    } else {
        for (y = 0; y < GOCC_H; y++) {
            float u = gdc.ty1 - ((float)y + 0.5f) / gdc.syk;
            for (x = 0; x < GOCC_W; x++) {
                u32 v = gocc_raw[y * GOCC_W + x] >> 8;
                float t, d, w[3], r[3], z, sx, sy, q; int ix, iy; u16 *p;
                if (v >= 0xFFFFFFu) continue;
                d = QK / (K * (float)(0xFFFFFFu - v));           /* old view distance along F */
                t = gdc.tx0 + ((float)x + 0.5f) / gdc.sxk;
                w[0] = gdc.P[0] + d * (gdc.F[0] + t * gdc.R[0] + u * gdc.U[0]);
                w[1] = gdc.P[1] + d * (gdc.F[1] + t * gdc.R[1] + u * gdc.U[1]);
                w[2] = gdc.P[2] + d * (gdc.F[2] + t * gdc.R[2] + u * gdc.U[2]);
                r[0] = w[0] - cP[0]; r[1] = w[1] - cP[1]; r[2] = w[2] - cP[2];
                z = r[0] * cF[0] + r[1] * cF[1] + r[2] * cF[2];
                if (z < ZN) continue;
                sx = ((r[0] * cR[0] + r[1] * cR[1] + r[2] * cR[2]) / z - tx0) * sxk;
                sy = (ty1 - (r[0] * cU[0] + r[1] * cU[1] + r[2] * cU[2]) / z) * syk;
                if (!(sx >= 0.0f && sx < (float)OW && sy >= 0.0f && sy < (float)OH)) continue;
                ix = (int)sx; iy = (int)sy;
                q = QK / z * gocc_bias; if (q > 65535.0f) q = 65535.0f;
                p = zb + iy * OW + ix;
                if (!*p || (u16)q < *p) *p = (u16)q;            /* farthest wins (conservative) */
                n++;
            }
        }
        gocc4_reproj++;
    }
    for (y = 0; y < OH; y++) { zx0[y] = 0; zx1[y] = OW - 1; }      /* whole rows written (next clear) */
    zb_clr = occ_zb; hiz_ok = 0;
    gocc_used = 1; gocc4_n++; gocc4_written = n;
    gocc4_cyc += rdtsc32() - t0;
}
