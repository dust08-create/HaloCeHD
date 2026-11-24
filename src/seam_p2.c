/* seam_p2.c - item 3: THE P2 PROBE, the gate of the SEAM GPU paths (docs/modules/geaa.md). TELEM builds only
 * (#included by seam.c under TELEM; release / playtest have none of it: no code, no data).
 *
 * Question : what does the NV2A charge for doing SEAM's per-edge silhouette / crease test in the vertex program on a
 * static per-part edge VB (S-HYB / S-GPU), what does such a VB cost in memory, and what CPU is left for submitting the draws?
 *
 * `hw.py seam p2 [v=EDGES] [x=DRAWS]` pokes seam_p2d (draws per frame, default 64 = "nodes") and seam_p2 (edges, default 10000);
 * the hook (seam_post, after the model lines, SEAM's line state still set) then runs SEP_NV variants one after the other, SEP_K
 * measured frames each, on ONE synthetic edge VB (a cube-sphere of radius 1 m, 3 m in front of the camera: real face normals, a
 * closed silhouette, every 16th edge a crease), 2 vertices per edge, non-indexed line lists (DrawVertices 0x184230), split into
 * DRAWS ranges with one constant upload each (as a node would get):
 *   0 EMPTY  no draw: the span's own cost (subtracted by hw.py)
 *   1 REF    today's LV-R program (16 instructions) on FLOAT3 positions, 12 B / vertex: the vertex cost SEAM pays today per line end
 *   2 F2     P2B (29 instructions): own position NORMSHORT4 (16-bit quantised, .w = crease) + two NORMPACKED3 face normals,
 *            16 B / vertex = 32 B / edge; the axis is the draw's
 *   3 F1     P2A (47 instructions): both ends NORMSHORT4 (A.w = which end, B.w = crease) + two NORMPACKED3 normals, 24 B / vertex =
 *            48 B / edge; the mask is the same for both ends, the axis is decided per edge in the program
 *   4 F0     P2A on floats (FLOAT4, FLOAT4, FLOAT3, FLOAT3), 56 B / vertex = 112 B / edge: the same program, only the fetch differs
 *   5 F1N    F1 with keep = 1: the silhouette and the front creases are really drawn (rasterised: the sphere's outline shows on
 *            screen for SEP_K frames; the visual check of the fold)
 * Variants 0..4 fold EVERY edge (c39.w = 0: position x 0 -> both ends on one point, a zero-length line, no pixel; REF: a clip matrix
 * that maps every vertex to one point), so the GPU span is vertex fetch + program + setup of a degenerate line - the vertex cost.
 * Measured: the GPU span around the draws (gpu_span.c id GSPAN_AA1(2), read two frames later by sep_frame) and the CPU cycles of the
 * constant uploads + draws. seam_p2r: [0] state (1 running, 2 done, 3 failed: no memory / no shader), [1] edges, [2] draws, [3]
 * variants, [4] VB bytes, [5] frames per variant, [6] grid, [7] spans missed; then per variant 8 words: stride, instructions, GPU
 * span n / sum / min / max us, CPU sum / max us (n = SEP_K).
 *
 * Memory: ONE contiguous write-combined buffer of 112 B x edges (10000 edges: 1.07 MB), allocated at the start, refilled between
 * variants (3 idle frames first: the GPU is done with the old contents), freed 8 frames after the last draw. Not charged to the SEAM
 * arena (a telem transient); on a 64 MB console poke fewer edges (v=4000: 0.43 MB). */
#include "helpers.h"
#define SEP_NV   6u
#define SEP_K    24u
#define SEP_MAXE 20000u
#define SEP_DRAWV SEMH_DRAWV                     /* D3D DrawVertices(type, first, count) (seam_hyb.h) */
enum { SEP_EMPTY, SEP_REF, SEP_F2, SEP_F1, SEP_F0, SEP_F1N };
u32 seam_p2, seam_p2d = 64u, seam_p2r[8u + 8u * SEP_NV];
static struct { u32 st, var, fr, n, nd, buf, bytes, g, hvs[3]; struct se_vbh vbh; u8 set[GSPAN_SETS]; } sep;
/* D3DVSD_STREAM(0), D3DVSD_REG(reg, type) = 0x40000000 | type << 16 | reg: NORMSHORT4 0x41, NORMPACKED3 0x16, FLOAT4 0x42, FLOAT3 0x32 */
static const u32 sep_decl_f2[] = { 0x20000000u, 0x40410000u, 0x40160002u, 0x40160003u, 0xFFFFFFFFu };
static const u32 sep_decl_f1[] = { 0x20000000u, 0x40410000u, 0x40410001u, 0x40160002u, 0x40160003u, 0xFFFFFFFFu };
static const u32 sep_decl_f0[] = { 0x20000000u, 0x40420000u, 0x40420001u, 0x40320002u, 0x40320003u, 0xFFFFFFFFu };
static const u8 sep_stride[SEP_NV] = { 0, 12, 16, 24, 56, 24 };
static const u8 sep_ins[SEP_NV] = { 0, 16, SE_P2B_N, SE_P2A_N, SE_P2A_N, SE_P2A_N };

/* the cube-sphere: face fc (0..5), grid point (a, b) / g in [-1, 1]^2 (in halves: a2 = 2 a, so quad centres are odd), normalised */
SE_NI void sep_pt(u32 fc, s32 a2, s32 b2, float *o)
{
    u32 k = fc >> 1; float g2 = (float)(2u * sep.g), v[3], l;
    v[k] = (fc & 1u) ? -1.0f : 1.0f; v[(k + 1u) % 3u] = (float)a2 * 2.0f / g2 - 1.0f; v[(k + 2u) % 3u] = (float)b2 * 2.0f / g2 - 1.0f;
    l = 1.0f / sse_sqrt(se_dot3(v, v));
    o[0] = v[0] * l; o[1] = v[1] * l; o[2] = v[2] * l;
}
/* edge e: its ends, its two faces' normals (the quad centres' directions), crease flag */
SE_NI u32 sep_edge(u32 e, float *A, float *B, float *n1, float *n2)
{
    u32 g = sep.g, per = 2u * g * (g - 1u), fc = e / per % 6u, q = e % per, dir = q & 1u, t = q >> 1; s32 i = (s32)(t % g), l = (s32)(t / g) + 1;
    if (!dir) { sep_pt(fc, 2 * i, 2 * l, A); sep_pt(fc, 2 * i + 2, 2 * l, B); sep_pt(fc, 2 * i + 1, 2 * l - 1, n1); sep_pt(fc, 2 * i + 1, 2 * l + 1, n2); }
    else { sep_pt(fc, 2 * l, 2 * i, A); sep_pt(fc, 2 * l, 2 * i + 2, B); sep_pt(fc, 2 * l - 1, 2 * i + 1, n1); sep_pt(fc, 2 * l + 1, 2 * i + 1, n2); }
    return !(e & 15u);
}
#define sep_q semh_q                                    /* the quantisers are seam_hyb.c's (shared) */
#define sep_np3 semh_np3
SE_AI void sep_s4(s16 *o, const float *p, u32 w) { o[0] = (s16)sep_q(p[0], 32767.0f); o[1] = (s16)sep_q(p[1], 32767.0f); o[2] = (s16)sep_q(p[2], 32767.0f); o[3] = (s16)(w ? 32767 : 0); }
SE_NI void sep_fill(u32 var)
{
    u32 e, k; u8 *o = (u8 *)sep.buf; float A[3], B[3], n1[3], n2[3];
    if (var == SEP_EMPTY) return;
    for (e = 0; e < sep.n; e++) {
        u32 cr = sep_edge(e, A, B, n1, n2);
        for (k = 0; k < 2u; k++, o += sep_stride[var]) {
            const float *own = k ? B : A;
            if (var == SEP_REF) { se_cp3((float *)o, own); }
            else if (var == SEP_F2) { sep_s4((s16 *)o, own, cr); ((u32 *)o)[2] = sep_np3(n1); ((u32 *)o)[3] = sep_np3(n2); }
            else if (var == SEP_F1) { sep_s4((s16 *)o, A, k); sep_s4((s16 *)o + 4, B, cr); ((u32 *)o)[4] = sep_np3(n1); ((u32 *)o)[5] = sep_np3(n2); }
            else {
                float *fo = (float *)o;
                se_cp3(fo, A); fo[3] = (float)k; se_cp3(fo + 4, B); fo[7] = (float)cr; se_cp3(fo + 8, n1); se_cp3(fo + 11, n2);
            }
        }
    }
}
/* one measured frame of variant v: the constants and the draws (the CPU cycles of this are the submit cost) */
SE_NI void sep_draws(const struct se_fr *f, u32 v)
{
    float c[11][4], fw[3], ctr[3], l; struct se_fr g; u32 i, d, e0, e1, fmt = v == SEP_F1N ? SEP_F1 : v;
    se_cp3(fw, f->R[3]); l = se_dot3(fw, fw); l = l > 1e-12f ? 1.0f / sse_sqrt(l) : 0.0f;
    if (l == 0.0f) { fw[0] = fw[1] = 0.0f; fw[2] = 1.0f; l = 1.0f; }
    for (i = 0; i < 3u; i++) { fw[i] *= l; ctr[i] = f->cam[i] + 3.0f * fw[i]; }
    GC_SETSTREAM(0, (u32)&sep.vbh, sep_stride[fmt]); se_strm = 0;
    if (v == SEP_REF) {                                     /* today's program; a clip matrix that puts every vertex on one point */
        g = *f; se_zero32((u32 *)g.R, 16u); g.R[3][3] = 1.0f;
        GC_SETVS(se_hr); se_lvs = 0;
    } else {
        GC_SETVS(sep.hvs[fmt - SEP_F2]);
        se_zero32((u32 *)c, 44u);
        c[7][0] = f->sx; c[7][1] = -f->sy; c[7][2] = f->ox; c[7][3] = f->oy;                 /* c46 screen rows */
        c[8][0] = 1.0f; c[8][1] = 1.0f;                                                       /* c47 x-major select */
        c[9][0] = -1.0f; c[9][1] = -1.0f; c[9][2] = 1.0f; c[9][3] = 1.0f;                     /* c48 y-major - x-major */
        c[10][1] = 1.0f;                                                                      /* c49 (0, 1, 0, 0) */
        se_c(46u, &c[7][0], 4u);
        for (i = 0; i < 3u; i++) c[0][i] = -3.0f * fw[i];                                     /* c39 the camera in node space, keep */
        c[0][3] = v == SEP_F1N ? 1.0f : 0.0f;
        for (i = 0; i < 4u; i++) { se_cp3(c[1u + i], f->R[i]); c[1u + i][3] = se_dot3(f->R[i], ctr) + f->R[i][3]; }   /* c40..c43 */
        c[5][0] = c[5][1] = c[5][2] = 1.0f; c[6][3] = 1.0f;                                   /* c44 scale, c45 centre */
    }
    for (d = 0; d < sep.nd; d++) {
        e0 = sep.n * d / sep.nd; e1 = sep.n * (d + 1u) / sep.nd;   /* (<= 20000 x 1024: no overflow) */
        if (e1 == e0) continue;
        if (v == SEP_REF) se_cfull(&g, 0, 0.0f); else se_c(39u, &c[0][0], 7u);   /* (per "node": 9 rows today, 7 for S-HYB) */
        SEP_DRAWV(SE_LINELIST, 2u * e0, 2u * (e1 - e0));
    }
    GC_SETVS(se_hr); se_strm = 0;
}
SE_NI void sep_run(const struct se_fr *f)
{ DEV_SCOPE();
    u32 n = seam_p2, v, t0, us, *r, h;
    if (!sep.st) {
        if (!n) return;
        n = n > SEP_MAXE ? SEP_MAXE : n < 64u ? 64u : n;
        se_zero32(seam_p2r, sizeof seam_p2r >> 2); seam_p2r[0] = 3u;
        if (!sep.hvs[0]) { h = 0; if (!SE_CREATEVS(sep_decl_f2, se_vs_p2b, &h, 0)) sep.hvs[0] = h; }
        if (!sep.hvs[1]) { h = 0; if (!SE_CREATEVS(sep_decl_f1, se_vs_p2a, &h, 0)) sep.hvs[1] = h; }
        if (!sep.hvs[2]) { h = 0; if (!SE_CREATEVS(sep_decl_f0, se_vs_p2a, &h, 0)) sep.hvs[2] = h; }
        sep.bytes = (112u * n + 0xFFFu) & ~0xFFFu;
        if (!sep.hvs[0] || !sep.hvs[1] || !sep.hvs[2] || !(sep.buf = se_kalloc(sep.bytes, 0x404u))) { seam_p2 = 0; return; }
        sep.vbh.common = 0x100u; sep.vbh.data = sep.buf & 0x0FFFFFFFu; sep.vbh.lock = 0;
        sep.n = n; sep.nd = seam_p2d < 1u ? 1u : seam_p2d > 1024u ? 1024u : seam_p2d;
        if (sep.nd > n) sep.nd = n;
        for (sep.g = 2u; 12u * sep.g * (sep.g - 1u) < n; sep.g++) { }
        sep.st = 1; sep.var = 0; sep.fr = 0; sep.set[0] = sep.set[1] = sep.set[2] = 0;
        seam_p2r[0] = 1u; seam_p2r[1] = n; seam_p2r[2] = sep.nd; seam_p2r[3] = SEP_NV; seam_p2r[4] = sep.bytes; seam_p2r[5] = SEP_K; seam_p2r[6] = sep.g;
    }
    if (sep.st == 2u) {                                     /* the GPU is done with the buffer: free it, publish */
        if (++sep.fr >= 8u) { GS_KFREE(sep.buf); sep.buf = 0; sep.st = 0; seam_p2 = 0; seam_p2r[0] = 2u; }
        return;
    }
    v = sep.var; r = seam_p2r + 8u + 8u * v;
    if (sep.fr < 3u) {                                      /* idle frames, then this variant's contents (F1N: F1's again, F0 overwrote them) */
        if (sep.fr == 2u) { sep_fill(v == SEP_F1N ? SEP_F1 : v); r[0] = sep_stride[v]; r[1] = sep_ins[v]; }
        sep.fr++; return;
    }
    gspan_begin(GSPAN_AA1(2)); sep.set[gs_set] = (u8)(v + 1u);
    t0 = rdtsc32();
    if (v != SEP_EMPTY) sep_draws(f, v);
    us = (rdtsc32() - t0) / (gov_tsc_us ? gov_tsc_us : 733u);
    gspan_end(GSPAN_AA1(2));
    r[6] += us; if (us > r[7]) r[7] = us;
    if (++sep.fr == 3u + SEP_K) { sep.fr = 0; if (++sep.var == SEP_NV) sep.st = 2u; }
}
/* seam_frame, after gspan_frame: the probe span of two frames ago */
SE_NI void sep_frame(void)
{ DEV_SCOPE();
    u32 v = sep.set[gs_set], us = gspan_us[GSPAN_AA1(2)], *r;
    sep.set[gs_set] = 0;
    if (!v) return;
    if (!(gspan_valid >> GSPAN_AA1(2) & 1u) || us == 0xFFFFFFFFu) { seam_p2r[7]++; return; }
    r = seam_p2r + 8u * v;                                  /* (v is the variant + 1) */
    if (!r[2]++ || us < r[4]) r[4] = us;
    r[3] += us; if (us > r[5]) r[5] = us;
}
