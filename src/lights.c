/* lights.c - dynamic-light scissor / cone / triangle-clip / sphere_scissor (fx module;
 * #included by occ.c after cbsp.c, was src/asm/43_lights.asm + sphere_scissor in
 * 45_occ_glue.asm, #55 / #1428). C owns all light scissor state, projection, cone
 * hulling, receiver triangle clipping, and NV2A multi-rect scissor emission;
 * src/asm/43_lights.asm keeps only thin ABI trampolines (occ_xsave/occ_xrest +
 * tail-call to stock 0x544D0 / 0x547A0 / o3_sub) and equ aliases for 45/49/61. */
#pragma GCC push_options
#pragma GCC optimize("Os")

#define LSC_MK     8u
#define LSC_RAD_PAD 1.0625f              /* #42: +6.25% conservative attenuation-tail / #95 interp pad (17/16 exact) */
#define LSC_ZNEAR   0.0625f              /* #42: conservative near-plane guard for omni point lights */
#ifndef H7_LIGHTS_HOSTTEST
typedef u32 lsc_addr_t;
#define LIGHT_TAB   0x2FCF64u            /* rendered lights, 0x38 each: +0 tag, +4 pos, +0x10 dir, +0x34 radius */
#define LIGHT_TAB_N 0x2FCF60u
#define LSC_LIGHT_TAB_N (*(const u32 *)LIGHT_TAB_N)
#define LSC_CAM_POS     ((const float *)0x2FC6C8)
#define LSC_CAM_FWD     ((const float *)0x2FC6D4)
#define LSC_CAM_UP      ((const float *)0x2FC6E0)
#define LSC_CAM_MIRROR  (*(const u8 *)0x2FC6EC)
#define LSC_FR_VERTS    ((const float *)0x2FC7FC)
#define LSC_D3D_DEV     (*(s32 *const *)0x192390)
extern u32 g_res_cur;
#define LSC_RES_CUR     g_res_cur
#define LSC_LIGHT_TAG(lent) ((lent) ? (const u8 *)(*(const u32 *)(lent)) : (const u8 *)0)
#define LSC_IS_SPOT(lent)   ((lent) && *(const u32 *)(lent) && !(*(const float *)(*(const u32 *)(lent) + 0x14) > 1.59f))
#endif

#ifndef H7_LIGHTS_HOSTTEST
u8  g_lgt_mr = 1u;                       /* exact multi-rect light scissor (always on) */
#endif
lsc_addr_t lsc_cone_e;                   /* rendered-light entry for the cone bound (0 = sphere only) */
lsc_addr_t lsc_tidx, lsc_tvb;            /* per-draw triangle clip inputs (mode 4) */
s32 lsc_tn, lsc_tstr;
u8  lsc_tskip, lsc_tcur, lsc_omni;
u8  g_lgt_nst = 1, lsc_mused, g_lgt_cur, g_lgt_live = 1;
u32 g_lgt_near;                          /* spot/omni light draws left stock (camera inside/near light) */
u8  lsc_lst[0x44];                       /* light clip volume (shadow-struct layout; mode 4) */
/* Light-scissor helper slice (#606): moved from excised occ_cull.c into lights.c. */
struct lsc_plane { u32 axis_off; float sign; float off_scale; };

static s32 lsc_pix(float f, s32 org, s32 sz)
{
    f = minf(maxf(f, -1.0f), 2.0f);
    return org + (s32)(f * (float)sz);
}

static void lsc_clamp2(s32 *lo, s32 *hi, s32 a, s32 b)
{
    s32 x0 = clampi(*lo, a, b), x1 = clampi(*hi, a, b);
    if (x1 <= x0) {
        if (x0 >= b) x0 = b - 1;
        x1 = x0 + 1;
    }
    *lo = x0;
    *hi = x1;
}

s32 lsc_conv_rect(const float *bbox, const float *frust, const s32 *vp, s32 *rect)
{
    u32 area;
    rect[0] = lsc_pix((bbox[0] - frust[0]) / frust[4], vp[0], vp[2]) - 2;
    rect[2] = lsc_pix((bbox[1] - frust[0]) / frust[4], vp[0], vp[2]) + 3;
    rect[1] = lsc_pix((frust[3] - bbox[3]) / frust[5], vp[1], vp[3]) - 2;
    rect[3] = lsc_pix((frust[3] - bbox[2]) / frust[5], vp[1], vp[3]) + 3;
    lsc_clamp2(&rect[0], &rect[2], vp[0], vp[0] + vp[2]);
    lsc_clamp2(&rect[1], &rect[3], vp[1], vp[1] + vp[3]);
    area = (u32)(vp[2] * vp[3]);
    if (!area) return -1;
    return (s32)(((u32)(rect[2] - rect[0]) * (u32)(rect[3] - rect[1]) * 1000u) / area);
}

void lsc_box_add(float *mb, u32 *mn, const float *cbox, u32 max_k)
{
    u32 n = *mn, i, j, bi = 0, bj = 1;
    float best = 3.40282347e+38f;
    float *dst = mb + n * 4u;
    dst[0] = cbox[0]; dst[1] = cbox[2]; dst[2] = cbox[1]; dst[3] = cbox[3];
    n++;
    if (n <= max_k) { *mn = n; return; }
    for (i = 0; i < max_k; i++) {
        const float *a = mb + i * 4u;
        float aa = (a[2] - a[0]) * (a[3] - a[1]);
        for (j = i + 1u; j <= max_k; j++) {
            const float *b = mb + j * 4u;
            float ux0 = minf(a[0], b[0]), uy0 = minf(a[1], b[1]);
            float ux1 = maxf(a[2], b[2]), uy1 = maxf(a[3], b[3]);
            float g = (ux1 - ux0) * (uy1 - uy0) - aa - (b[2] - b[0]) * (b[3] - b[1]);
            if (g < best) { best = g; bi = i; bj = j; }
        }
    }
    {
        float *a = mb + bi * 4u, *b = mb + bj * 4u, *last = mb + max_k * 4u;
        a[0] = minf(a[0], b[0]); a[1] = minf(a[1], b[1]);
        a[2] = maxf(a[2], b[2]); a[3] = maxf(a[3], b[3]);
        for (i = 0; i < 4u; i++) b[i] = last[i];
    }
    *mn = max_k;
}

u32 lsc_clip_poly(float *pa, float *pb, const struct lsc_plane *ltab, float rr)
{
    u32 n = 3u, p;
    float *in = pa, *out = pb;
    for (p = 0; p < 6u; p++) {
        u32 ax = ltab[p].axis_off >> 2, i, no = 0;
        float cs = ltab[p].sign, co = ltab[p].off_scale * rr;
        const float *prev = in + (n - 1u) * 3u;
        float fp = prev[ax] * cs + co;
        for (i = 0; i < n; i++) {
            const float *cur = in + i * 3u;
            float fc = cur[ax] * cs + co;
            if ((fc >= 0.0f) != (fp >= 0.0f)) {
                float t = fp / (fp - fc);
                float *dst = out + no * 3u;
                u32 q;
                for (q = 0; q < 3u; q++) dst[q] = prev[q] + t * (cur[q] - prev[q]);
                no++;
            }
            if (fc >= 0.0f) {
                float *dst = out + no * 3u;
                dst[0] = cur[0]; dst[1] = cur[1]; dst[2] = cur[2];
                no++;
            }
            prev = cur;
            fp = fc;
        }
        n = no;
        if (!n) return 0u;
        { float *tmp = in; in = out; out = tmp; }
    }
    return n;
}

struct lsc_plane lsc_ltab[6] = {         /* #1252: IEEE-754 float signs (-1.0f/+1.0f), NOT integer -1 / +1 */
    { 0u, -1.0f, 0.0f }, { 0u,  1.0f, 0.0f },
    { 4u, -1.0f, 0.0f }, { 4u,  1.0f, 0.0f },
    { 8u,  1.0f, 0.0f }, { 8u, -1.0f, 0.0f },
};
_Static_assert(sizeof(lsc_ltab) == 72u, "lsc_ltab 6x12 layout");
lsc_addr_t lsc_lc;                       /* light centre for the clip volume */
float lsc_lr;                            /* light radius (+ conservative pad) */
u32 lsc_ck0;                             /* g_lsc_cone when the pass began */
float lsc_csin;                          /* cone sin */
u32 g_lgt_tn, g_lgt_skipd, g_lgt_tcyc;   /* receiver-clip counters (49 markers read) */
u32 g_lgt_tc, g_lgt_multi;               /* receiver-clip area / multi-rect count (was 45_occ_glue.asm) */
s32 g_lgt_last_t = -1;                   /* last-frame receiver-clip counters (49/61 read) */
u32 g_lgt_last_k, g_lgt_last_m, g_lgt_last_n;
u32 g_lsc_calls, g_lsc_sc, g_lsc_cov;    /* light scissor counters (was 45_occ_glue.asm) */
u32 g_lsc_last_n, g_lsc_last_c, g_lsc_last_k, g_lsc_hemi;
u8  lsc_vact, lsc_oact;
s32 lsc_vrect[4];                        /* the light (volume) rect, restored after a triangle rect */
u32 lsc_t0;
float lsc_cu[3], lsc_cv[3];              /* cone world basis */
u32 g_lsc_cone;                          /* spot lights cone-bounded this frame */
s32 lsc_rect[4];                         /* current scissor rect */
u8  g_lsc_active;
static s32 lsc_sbuf[32];                 /* 8 hardware windows (was asm_bss lsc_sbuf) */

#ifndef H7_LIGHTS_HOSTTEST
typedef void (__attribute__((stdcall)) *set_scissors_fn)(u32 count, u32 exclusive, const s32 *rects);
typedef void (__attribute__((stdcall)) *set_tss_fn)(u32 stage, u32 state, u32 val);
#define D3D_SetScissors ((set_scissors_fn)0x181D50)
#define D3D_SetTSS      ((set_tss_fn)0x182800)
#define LSC_SET_SCISSORS(cnt, excl, rc) D3D_SetScissors((cnt), (excl), (rc))
#define LSC_DIFF_BEGIN()    ((void (*)(void))0x00077D80u)()
#define LSC_SET_TSS(s,st,v) D3D_SetTSS((s), (st), (v))
#endif

static inline float lsc_sqrtf(float x)
{
#if defined(__i386__) && defined(__SSE__)
    float r;
    __asm__("sqrtss %1, %0" : "=x"(r) : "x"(x));
    return r;
#else
    return sqrtf(x);
#endif
}

/* #42: returns 1 when an omni point light must bypass scissoring (full viewport):
 * non-positive/NaN radius, camera inside padded sphere (d2 <= rp^2), or sphere
 * intersecting near plane in front of camera (cz - rp <= z_near && cz + rp >= 0).
 * Wholly behind-camera spheres (cz + rp < 0) return 0 so occ_light can cull them. */
static inline u32 lsc_omni_bypass(float d2, float cz, float r)
{
    float rp = r * LSC_RAD_PAD;
    u32 bad_r = (u32)!(r > 0.0f);
    u32 inside = (u32)(d2 <= rp * rp);
    u32 near_hit = (u32)(cz - rp <= LSC_ZNEAR) & (u32)(cz + rp >= 0.0f);
    return bad_r | inside | near_hit;
}

/* clip volume for the receivers: cone-bounded spot -> box along its axis
 * (u/v lateral +-R sin, axial -near..R); else the sphere's cube. Sets
 * g_lgt_cur while the receivers draw. */
static void lgt_volume_c(void)
{
    u32 *lst = (u32 *)lsc_lst;
    float lat, far, near;
    if (g_lsc_cone != lsc_ck0 && lsc_cone_e) {
        const u32 *e = (const u32 *)lsc_cone_e;
        float r = *(const float *)(lsc_cone_e + 0x34);
        memcpy(lst + 0x10 / 4, lsc_cu, 12);
        memcpy(lst + 0x1C / 4, lsc_cv, 12);
        memcpy(lst + 0x28 / 4, e + 0x10 / 4, 12);   /* axis d */
        memcpy(lst + 0x34 / 4, e + 0x04 / 4, 12);   /* apex */
        lat = r * lsc_csin * LSC_RAD_PAD;
        far = r * LSC_RAD_PAD;
        near = far * 0.02f;              /* a little behind the apex */
    } else {
        const u32 *c = (const u32 *)lsc_lc;
        if (!lsc_lc) return;
        memcpy(lst + 0x34 / 4, c, 12);
        memset(lst + 0x10 / 4, 0, 36);              /* world axes */
        lst[0x10 / 4] = lst[0x20 / 4] = lst[0x30 / 4] = 0x3F800000u;
        lat = far = near = lsc_lr;       /* #42: lsc_lr already carries LSC_RAD_PAD from lsc_pre_c */
    }
    if (lat < 0.0001f || far < 0.0001f) return;   /* degenerate (NaN: proceeds, as comiss/jb) */
    lsc_ltab[0].off_scale = lsc_ltab[1].off_scale = lsc_ltab[2].off_scale = lsc_ltab[3].off_scale = lat;
    lsc_ltab[4].off_scale = near;
    lsc_ltab[5].off_scale = far;
    lst[0x40 / 4] = 0x3F800000u;         /* plane offsets absolute (r = 1) */
    g_lgt_cur = 1;
}

static float lsc_dist2(const float *p)
{
    float dx = p[0] - LSC_CAM_POS[0], dy = p[1] - LSC_CAM_POS[1], dz = p[2] - LSC_CAM_POS[2];
    return dx * dx + dy * dy + dz * dz;
}

/* Forward declarations for integer-only NV2A scissor writers below. */
void scis_n_c(u32 count, const s32 *rects);
static void scis_multi_c(u32 mn, const s32 *mrect);

/* ---- sphere_scissor (migrated from src/asm/45_occ_glue.asm, #1428) ---- */
static const float k_lsc_cone_oct[16] = {
     1.0f,  0.0f,  0.70710678f,  0.70710678f,  0.0f,  1.0f, -0.70710678f,  0.70710678f,
    -1.0f,  0.0f, -0.70710678f, -0.70710678f,  0.0f, -1.0f,  0.70710678f, -0.70710678f,
};
static const u8 k_lsc_cone_edges[64] = {
    0,1, 1,2, 1,9,  9,10,  0,2, 2,3, 2,10, 10,11,
    0,3, 3,4, 3,11, 11,12, 0,4, 4,5, 4,12, 12,13,
    0,5, 5,6, 5,13, 13,14, 0,6, 6,7, 6,14, 14,15,
    0,7, 7,8, 7,15, 15,16, 0,8, 8,1, 8,16, 16,9,
};

static void lsc_to_view_dir(const float *d, const float *r, float *out)
{
    const float *fwd = LSC_CAM_FWD, *up = LSC_CAM_UP;
    out[0] = d[0] * r[0]   + d[1] * r[1]   + d[2] * r[2];
    out[1] = d[0] * up[0]  + d[1] * up[1]  + d[2] * up[2];
    out[2] = d[0] * fwd[0] + d[1] * fwd[1] + d[2] * fwd[2];
}

static void lsc_to_view_pt(const float *p, const float *r, float *out)
{
    float d[3];
    const float *cam = LSC_CAM_POS;
    d[0] = p[0] - cam[0]; d[1] = p[1] - cam[1]; d[2] = p[2] - cam[2];
    lsc_to_view_dir(d, r, out);
}

static void lsc_cadd(float x, float y, float z, float *cbox, u32 *cn)
{
    float tx = x / z, ty = y / z;
    cbox[0] = minf(cbox[0], tx);
    cbox[1] = maxf(cbox[1], tx);
    cbox[2] = minf(cbox[2], ty);
    cbox[3] = maxf(cbox[3], ty);
    (*cn)++;
}

/* Project nv view-space verts (3 floats each) + ne edge pairs clipped at z >= 0.002f. */
static u32 lsc_proj_hull(const float (*cvt)[3], u32 nv, const u8 *edges, u32 ne, float *cbox)
{
    const float zc = 0.002f;
    u32 i, cn = 0u;
    cbox[0] =  1e30f; cbox[1] = -1e30f;
    cbox[2] =  1e30f; cbox[3] = -1e30f;
    for (i = 0; i < nv; i++) {
        if (cvt[i][2] >= zc) lsc_cadd(cvt[i][0], cvt[i][1], cvt[i][2], cbox, &cn);
    }
    for (i = 0; i < ne; i++) {
        const float *a = cvt[edges[i * 2u]], *b = cvt[edges[i * 2u + 1u]];
        float da = a[2] - zc, db = b[2] - zc;
        if (da * db < 0.0f) {
            float t = -da / (db - da);
            lsc_cadd(a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]), zc, cbox, &cn);
        }
    }
    return cn;
}

static inline void lsc_stat_rec(u32 mode, u32 pm)
{
    if (mode == 4u) {
        g_lgt_tc += pm;
        g_lgt_tn++;
    } else {
        g_lsc_cov += pm / 10u;
        g_lsc_sc++;
    }
}

/* Spot/hemi cone hull intersection with tangent box bbox = {bx0, bx1, by0, by1}. */
static __attribute__((noinline)) void lsc_cone_intersect(const float *r_axis, float *bbox, u32 *bnd)
{
    const u8 *ent = (const u8 *)lsc_cone_e;
    const u8 *tag = LSC_LIGHT_TAG(lsc_cone_e);
    float cutoff, c_cos, c_sin, cr, h1, h2, rho;
    const float *d;
    float d2, inv, vd[3], vu[3], vv[3], c1[3], c2[3], cvt[17][3], cbox[4];
    u32 i;
    if (!ent || !tag) return;
    cutoff = *(const float *)(tag + 0x14);
    if (!(cutoff == cutoff)) return; /* NaN */
    if (cutoff < 1.5707964f) {
        if (!(cutoff > 0.0f)) return;
        c_cos = *(const float *)(tag + 0x20);
        c_sin = *(const float *)(tag + 0x28);
        if (!(c_cos >= 0.0f) || !(c_sin > 0.0f)) return;
    } else if (cutoff <= 1.5900f) {
        c_cos = 0.0f;
        c_sin = 1.0f;
        g_lsc_hemi++;
    } else {
        return;
    }
    lsc_csin = c_sin;
    cr = *(const float *)(ent + 0x34);
    if (!(cr >= 0.0001f)) return;
    h1 = c_cos * cr;
    rho = c_sin * cr * 1.1040f;
    h2 = cr * 1.02f;
    d = (const float *)(ent + 0x10);
    d2 = d[0] * d[0] + d[1] * d[1];
    if (d2 >= 0.01f) {
        inv = 1.0f / lsc_sqrtf(d2);
        lsc_cu[0] = -d[1] * inv; lsc_cu[1] = d[0] * inv; lsc_cu[2] = 0.0f;
    } else {
        d2 = d[2] * d[2] + d[1] * d[1];
        if (!(d2 >= 0.01f)) return;
        inv = 1.0f / lsc_sqrtf(d2);
        lsc_cu[0] = 0.0f; lsc_cu[1] = -d[2] * inv; lsc_cu[2] = d[1] * inv;
    }
    lsc_cv[0] = d[1] * lsc_cu[2] - d[2] * lsc_cu[1];
    lsc_cv[1] = d[2] * lsc_cu[0] - d[0] * lsc_cu[2];
    lsc_cv[2] = d[0] * lsc_cu[1] - d[1] * lsc_cu[0];
    lsc_to_view_pt((const float *)(ent + 4), r_axis, cvt[0]);
    lsc_to_view_dir(d, r_axis, vd);
    lsc_to_view_dir(lsc_cu, r_axis, vu);
    lsc_to_view_dir(lsc_cv, r_axis, vv);
    for (i = 0; i < 3u; i++) {
        c1[i] = cvt[0][i] + vd[i] * h1;
        c2[i] = cvt[0][i] + vd[i] * h2;
    }
    for (i = 0; i < 8u; i++) {
        float ox = k_lsc_cone_oct[i * 2u], oy = k_lsc_cone_oct[i * 2u + 1u];
        u32 k;
        for (k = 0; k < 3u; k++) {
            float off = (vu[k] * ox + vv[k] * oy) * rho;
            cvt[1u + i][k] = c1[k] + off;
            cvt[9u + i][k] = c2[k] + off;
        }
    }
    if (!lsc_proj_hull(cvt, 17u, k_lsc_cone_edges, 32u, cbox)) return;
    bbox[0] = maxf(bbox[0], cbox[0]);
    bbox[1] = minf(bbox[1], cbox[1]);
    bbox[2] = maxf(bbox[2], cbox[2]);
    bbox[3] = minf(bbox[3], cbox[3]);
    *bnd = 1u;
    g_lsc_cone++;
}

/* mode == 0: sphere (+ optional spot/hemi cone) at ptr=(const float *centre), radius.
 * mode == 4: per-draw receiver triangle clip against light clip volume ptr=lsc_lst. */
static __attribute__((noinline)) void lsc_sphere_scissor_c(const void *ptr, float radius, u32 mode)
{
    float r_axis[3], frust[6], bbox[4];
    float mb[(LSC_MK + 1u) * 4u];
    u32 valid = 0u, i, bnd = 0u, mn = 0u;
    const float *fwd = LSC_CAM_FWD, *up = LSC_CAM_UP, *frv = LSC_FR_VERTS;
    const s32 *vp = LSC_D3D_DEV + 0xB00 / 4;

    g_lsc_calls++;
    if (LSC_CAM_MIRROR) return;

    /* right = forward x up */
    r_axis[0] = fwd[1] * up[2] - fwd[2] * up[1];
    r_axis[1] = fwd[2] * up[0] - fwd[0] * up[2];
    r_axis[2] = fwd[0] * up[1] - fwd[1] * up[0];

    /* frustum corner tangents -> frust = {tx0, tx1, ty0, ty1, tw, th} */
    frust[0] =  3.40282347e+38f; frust[1] = -3.40282347e+38f;
    frust[2] =  3.40282347e+38f; frust[3] = -3.40282347e+38f;
    for (i = 0; i < 5u; i++) {
        float v[3];
        lsc_to_view_pt(frv + i * 3u, r_axis, v);
        if (v[2] >= 0.0001f) {
            float tx = v[0] / v[2], ty = v[1] / v[2];
            frust[0] = minf(frust[0], tx); frust[1] = maxf(frust[1], tx);
            frust[2] = minf(frust[2], ty); frust[3] = maxf(frust[3], ty);
            valid++;
        }
    }
    if (valid < 4u) return;
    frust[4] = frust[1] - frust[0];
    frust[5] = frust[3] - frust[2];
    if (!(frust[4] >= 0.0001f) || !(frust[5] >= 0.0001f)) return;

    bbox[0] = -1e30f; bbox[1] = 1e30f;
    bbox[2] = -1e30f; bbox[3] = 1e30f;

    if (mode == 4u) {
        const u8 *ss = (const u8 *)ptr;
        const float *u_ax = (const float *)(ss + 0x10);
        const float *v_ax = (const float *)(ss + 0x1C);
        const float *w_ax = (const float *)(ss + 0x28);
        const float *orig = (const float *)(ss + 0x34);
        float rr = *(const float *)(ss + 0x40);
        float ux0 = 1e30f, ux1 = -1e30f, uy0 = 1e30f, uy1 = -1e30f;
        u32 un = 0u;
        s32 ti;
        for (ti = 0; ti < lsc_tn; ti++) {
            const u16 *tri = (const u16 *)(lsc_tidx + (lsc_addr_t)ti * 6u);
            float pa[12 * 3], pb[12 * 3], cvt[12][3], cbox[4];
            u8 tedge[12 * 2];
            u32 c, pn;
            for (c = 0; c < 3u; c++) {
                const float *vp0 = (const float *)(lsc_tvb + (lsc_addr_t)tri[c] * (lsc_addr_t)lsc_tstr);
                float dx = vp0[0] - orig[0], dy = vp0[1] - orig[1], dz = vp0[2] - orig[2];
                pa[c * 3u + 0u] = dx * u_ax[0] + dy * u_ax[1] + dz * u_ax[2];
                pa[c * 3u + 1u] = dx * v_ax[0] + dy * v_ax[1] + dz * v_ax[2];
                pa[c * 3u + 2u] = dx * w_ax[0] + dy * w_ax[1] + dz * w_ax[2];
            }
            pn = lsc_clip_poly(pa, pb, lsc_ltab, rr);
            if (!pn) continue;
            for (c = 0; c < pn; c++) {
                float wp[3];
                float a = pa[c * 3u + 0u], b = pa[c * 3u + 1u], cc = pa[c * 3u + 2u];
                wp[0] = a * u_ax[0] + b * v_ax[0] + cc * w_ax[0] + orig[0];
                wp[1] = a * u_ax[1] + b * v_ax[1] + cc * w_ax[1] + orig[1];
                wp[2] = a * u_ax[2] + b * v_ax[2] + cc * w_ax[2] + orig[2];
                lsc_to_view_pt(wp, r_axis, cvt[c]);
                tedge[c * 2u + 0u] = (u8)c;
                tedge[c * 2u + 1u] = (u8)(c + 1u < pn ? c + 1u : 0u);
            }
            if (!lsc_proj_hull(cvt, pn, tedge, pn, cbox)) continue;
            un++;
            ux0 = minf(ux0, cbox[0]); ux1 = maxf(ux1, cbox[1]);
            uy0 = minf(uy0, cbox[2]); uy1 = maxf(uy1, cbox[3]);
            if (g_lgt_mr) {
                lsc_box_add(mb, &mn, cbox, LSC_MK);
            }
        }
        if (!un) { lsc_tskip = 1u; return; }
        bbox[0] = ux0; bbox[1] = ux1; bbox[2] = uy0; bbox[3] = uy1;
        bnd = 1u;
    } else {
        float vc[3], zn;
        lsc_to_view_pt((const float *)ptr, r_axis, vc);
        zn = vc[2] - radius;
        if (zn >= 0.05f) {
            float zf = vc[2] + radius;
            float ax = vc[0] - radius, bx = vc[0] + radius;
            float ay = vc[1] - radius, by = vc[1] + radius;
            bbox[0] = ax / (ax < 0.0f ? zn : zf);
            bbox[1] = bx / (bx > 0.0f ? zn : zf);
            bbox[2] = ay / (ay < 0.0f ? zn : zf);
            bbox[3] = by / (by > 0.0f ? zn : zf);
            bnd = 1u;
        }
    }

    if (lsc_cone_e && mode == 0u) {
        lsc_cone_intersect(r_axis, bbox, &bnd);
    }
    if (!bnd) { lsc_stat_rec(mode, 1000u); return; }

    {
        s32 uarea = lsc_conv_rect(bbox, frust, vp, lsc_rect);
        if (uarea < 0) return;
        if (uarea >= 1000) { lsc_stat_rec(mode, 1000u); return; }
        if (mn > 1u) {
            s32 mrect[8 * 4];
            u32 marea = 0u;
            for (i = 0; i < mn; i++) {
                float b1[4];
                s32 a1;
                b1[0] = mb[i * 4u + 0u]; b1[1] = mb[i * 4u + 2u];
                b1[2] = mb[i * 4u + 1u]; b1[3] = mb[i * 4u + 3u];
                a1 = lsc_conv_rect(b1, frust, vp, mrect + i * 4u);
                if (a1 < 0) return;
                marea += (u32)a1;
            }
            if (marea * 20u < (u32)uarea * 19u) {
                lsc_stat_rec(mode, marea);
                scis_multi_c(mn, mrect);
                lsc_mused = 1u;
                g_lsc_active = 1u;
                g_lgt_multi++;
                return;
            }
        }
        lsc_stat_rec(mode, (u32)uarea);
        scis_n_c(1u, lsc_rect);
        g_lsc_active = 1u;
    }
}

/* light pass entry (0x544D0 / 0x547A0 stdcall args, ebx = sphere centre).
 * Returns 0 = call the target untouched, 1 = skip the pass, 2 = draw with
 * scissor/volume, 3 = full-viewport draw (near-bypass). Always full stock radius (1.0x). */
u32 lsc_pre_c(const float *centre, u32 *args)
{
    lsc_addr_t lent = 0;
    u32 near_bypass;
    float *radius = (float *)&args[1];
    float dx, dy, dz, d2, cz, rp;
    if (args[0] < 0x80u && args[0] < LSC_LIGHT_TAB_N)
        lent = (lsc_addr_t)LIGHT_TAB + (lsc_addr_t)(args[0] * 0x38u);
    lsc_cone_e = lent;
    dx = centre[0] - LSC_CAM_POS[0];
    dy = centre[1] - LSC_CAM_POS[1];
    dz = centre[2] - LSC_CAM_POS[2];
    d2 = dx * dx + dy * dy + dz * dz;
    cz = dx * LSC_CAM_FWD[0] + dy * LSC_CAM_FWD[1] + dz * LSC_CAM_FWD[2];
    lsc_omni = 1;
    if (LSC_IS_SPOT(lent)) {             /* spot / hemi tag (NaN counts, as comiss/ja) */
        lsc_omni = 0;
    }
    rp = *radius * LSC_RAD_PAD;
    /* #42: omni point light (Covenant plasma bolts, grenades, muzzle flashes):
     * full-viewport bypass when camera is inside padded sphere, crosses near plane, or bad radius.
     * Spot/hemi branch overrides near_bypass with the spot-origin check. */
    near_bypass = lsc_omni_bypass(d2, cz, *radius);
    if (!lsc_omni) {
        /* a spot light with the camera inside its sphere or within 6 units of
         * its origin fills the screen: draw it fully stock (the own
         * flashlight lost its centre beam / hard-cut on our path) */
        near_bypass = (u32)(d2 <= rp * rp) | (u32)(lsc_dist2((const float *)(lent + 4)) < 36.0f);
    }
    if (near_bypass & (u32)(g_lgt_nst != 0u)) {
        g_lgt_near++;
        return 3u;
    }
    *radius *= LSC_RAD_PAD;              /* #42: conservative +6.25% scissor/gather/cull radius (shader reads LIGHT_TAB+0x34) */
    lsc_lc = (lsc_addr_t)centre;
    lsc_lr = *radius;
    lsc_ck0 = g_lsc_cone;
    return 2;
}

/* after sphere_scissor: save the light rect, and arm the per-draw triangle clip volume. */
void lsc_post_c(void)
{
    lsc_tcur = 0;
    lsc_vact = g_lsc_active;
    memcpy(lsc_vrect, lsc_rect, 16);
    if (g_lgt_live) lgt_volume_c();
}

/* Single C entry point called by 43_lights.asm lsc_common (#1428):
 * returns 0 = stock untouched, 1 = skip, 2/3 = call stock target + lsc_done_c. */
u32 lsc_enter_c(const float *centre, u32 *args)
{
    u32 r = lsc_pre_c(centre, args);
    if (r == 2u) {
        float rad;
        memcpy(&rad, &args[1], 4u);
        lsc_sphere_scissor_c(centre, rad, 0u);
        lsc_post_c();
    }
    return r;
}

#ifndef H7_LIGHTS_HOSTTEST
static __attribute__((noinline)) u32 lsc_rdtsc(void) { return rt_tsc(); }
#endif

#ifndef H7_LIGHTS_HOSTTEST
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")   /* integer-only below: scis_n / lsc_done_c callers do not save xmm */
#endif
/* #42: branchless integer viewport clamp + 1920x540 1080I FIELD 2:1 vertical
 * guardband widening (+2 px top/bottom -> pad_y=4 vs 2). Integer-only for scis_n_c. */
static inline s32 lsc_clamp_i32(s32 v, s32 lo, s32 hi)
{
    v += (lo - v) & -(s32)(v < lo);
    v += (hi - v) & -(s32)(v > hi);
    return v;
}

static inline void lsc_clamp_pad_rect(s32 *rc, s32 vx0, s32 vy0, s32 vx1, s32 vy1, u32 is_field_1080i)
{
    s32 ey = (s32)(is_field_1080i != 0u) << 1;
    rc[0] = lsc_clamp_i32(rc[0],      vx0, vx1);
    rc[2] = lsc_clamp_i32(rc[2],      vx0, vx1);
    rc[1] = lsc_clamp_i32(rc[1] - ey, vy0, vy1);
    rc[3] = lsc_clamp_i32(rc[3] + ey, vy0, vy1);
}

/* Multi-rect NV2A inclusive scissor (mn in 2..8): applies 1080I FIELD guardband
 * widening & viewport clamp to each rect, pads unused slots mn..7 with rect 0
 * so the inclusive union stays exact, and emits all 8 NV2A windows. */
static void scis_multi_c(u32 mn, const s32 *mrect)
{
    const s32 *dev = LSC_D3D_DEV;
    s32 vx0 = dev[0xB00 / 4], vy0 = dev[0xB04 / 4];
    s32 vx1 = vx0 + dev[0xB08 / 4], vy1 = vy0 + dev[0xB0C / 4];
    u32 n, field = (u32)(LSC_RES_CUR == 7u);
    if (mn > 8u) mn = 8u;
    for (n = 0; n < mn; n++) {
        s32 *d = lsc_sbuf + n * 4u;
        const s32 *s = mrect + n * 4u;
        d[0] = s[0]; d[1] = s[1]; d[2] = s[2]; d[3] = s[3];
        lsc_clamp_pad_rect(d, vx0, vy0, vx1, vy1, field);
    }
    for (; n < 8u; n++) {
        s32 *d = lsc_sbuf + n * 4u;
        d[0] = lsc_sbuf[0]; d[1] = lsc_sbuf[1]; d[2] = lsc_sbuf[2]; d[3] = lsc_sbuf[3];
    }
    LSC_SET_SCISSORS(8u, 0u, lsc_sbuf);
}

/* scis_n: count rects (0 = viewport). Widens Y by +2 px top/bottom in 1080I
 * FIELD (g_res_cur == 7) clamped to viewport; keeps compact 1-rect pushbuffer
 * updates when lsc_mused == 0 and branchlessly expands to all 8 NV2A windows
 * (unused = 1-px (0,0) filler) whenever lsc_mused != 0 so stale multi-rect /
 * POPT_LTRI windows 1..7 never leak without inflating pushbuffer traffic (#42).
 * Integer-only: callers do not save xmm. */
void scis_n_c(u32 count, const s32 *rects)
{
    const s32 *dev = LSC_D3D_DEV;
    s32 vx0 = dev[0xB00 / 4], vy0 = dev[0xB04 / 4];
    s32 vx1 = vx0 + dev[0xB08 / 4], vy1 = vy0 + dev[0xB0C / 4];
    u32 n, sc_n, field = (u32)(LSC_RES_CUR == 7u);
    if (!count) {                        /* viewport rect from the D3D device */
        lsc_sbuf[0] = vx0; lsc_sbuf[1] = vy0;
        lsc_sbuf[2] = vx1; lsc_sbuf[3] = vy1;
        n = 1;
    } else {
        for (n = 0; n < count; n++) {
            s32 *d = lsc_sbuf + n * 4u;
            const s32 *s = rects + n * 4u;
            d[0] = s[0]; d[1] = s[1]; d[2] = s[2]; d[3] = s[3];
            lsc_clamp_pad_rect(d, vx0, vy0, vx1, vy1, field);
        }
    }
    sc_n = n + ((8u - n) & -(u32)(lsc_mused != 0u));
    lsc_mused = 0;
    for (; n < 8; n++) { lsc_sbuf[n * 4] = 0; lsc_sbuf[n * 4 + 1] = 0; lsc_sbuf[n * 4 + 2] = 1; lsc_sbuf[n * 4 + 3] = 1; }
    LSC_SET_SCISSORS(sc_n, 0, lsc_sbuf);
}

/* after the target: receivers done, scissor to viewport. */
void lsc_done_c(void)
{
    g_lgt_cur = 0;
    if (g_lsc_active | lsc_mused) { g_lsc_active = 0; scis_n_c(0, 0); }
}

/* #1427: stock environment_diffuse_lights_begin (0x77D80, sole caller 0x93C06)
 * sets Stage 2 ([0x2E3608]+0x0C distance_attenuation) and Stage 3 ([0x2E3608]+0x1C
 * vector_normalization) MINFILTER (14) & MIPFILTER (15) to 1 (D3DTEXF_POINT),
 * unlike 0x78770/0x769D0/0x78660 which set 2 (D3DTEXF_LINEAR) on the same textures.
 * Past the minification distance (especially at 1920x540 1080I FIELD or shrunk light
 * radii), POINT minfilter snaps the 3D attenuation volume into blocky floor squares.
 * Upgrade Stage 2 & Stage 3 MIN/MIP to LINEAR (2) right after stock setup runs
 * (zero extra RAM, 4 deferred SetTSS calls once per frame). Integer-only. */
void lgt_diff_begin(void)
{
    LSC_DIFF_BEGIN();
    LSC_SET_TSS(2u, 14u, 2u);
    LSC_SET_TSS(2u, 15u, 2u);
    LSC_SET_TSS(3u, 14u, 2u);
    LSC_SET_TSS(3u, 15u, 2u);
}

#ifndef H7_LIGHTS_HOSTTEST
/* receiver draw of a scissored light (fr = pushad frame: [7] triangles,
 * [9] id, [10] first, [11] vb desc). */
static u32 lgt_volume_rect(void)
{
    if (lsc_tcur) {                      /* a triangle rect is current: back to the volume rect (or none) */
        lsc_tcur = 0;
        if (lsc_vact) { scis_n_c(1, lsc_vrect); g_lsc_active = 1; }
        else { scis_n_c(0, 0); g_lsc_active = 0; }
    }
    return 0;
}

static u32 lgt_rdraw_c(u32 *fr)
{
    s32 tn = (s32)fr[7], stride;
    u32 vb, dev;
    lsc_tn = tn;
    if ((u32)tn > 1024u || tn <= 0) return lgt_volume_rect();   /* big / empty list: volume scissor */
    if (fr[9] == 0xFFFFFFFFu) return lgt_volume_rect();
    dev = *(const u32 *)0x27FBB0;        /* BSP index buffer (previous draw's until SetIndices) */
    if (!dev) return lgt_volume_rect();
    lsc_tidx = (lsc_addr_t)((*(const s32 *)(0x27CBA8u + fr[9] * 12u) + (s32)fr[10]) * 6 + *(const s32 *)(dev + 4));
    vb = fr[11];
    if (!vb) return lgt_volume_rect();
    stride = *(const s16 *)vb;           /* vertex type -> stride */
    if ((u32)stride > 11u) return lgt_volume_rect();
    stride = *(const s16 *)(0x1E0AB4u + (u32)stride * 2u);
    if ((u32)stride < 12u) return lgt_volume_rect();
    lsc_tstr = stride;
    dev = *(const u32 *)(vb + 0x10);     /* D3D vertex buffer */
    if (!dev || !*(const u32 *)(dev + 4)) return lgt_volume_rect();
    lsc_tvb = (lsc_addr_t)(*(const u32 *)(dev + 4) | 0x80000000u);   /* Data (physical) -> cached view */
    lsc_tskip = 0;
    lsc_oact = g_lsc_active;
    g_lsc_active = 0;
    lsc_t0 = lsc_rdtsc();
    return 2;
}

static u32 lgt_rdraw_post_c(void)
{
    u32 dt = lsc_rdtsc() - lsc_t0;
    g_lgt_tcyc += dt;
    if (lsc_tskip) {                     /* no triangle inside the volume: no pixel would change */
        g_lsc_active = lsc_oact;
        g_lgt_skipd++;
        g_lgt_tn += (u32)lsc_tn;
        return 1;
    }
    if (g_lsc_active) { lsc_tcur = 1; return 0; }   /* triangle rect is current now */
    g_lsc_active = lsc_oact;
    return lgt_volume_rect();
}
#endif
#ifndef H7_LIGHTS_HOSTTEST
#pragma GCC pop_options

/* Single C entry point called by 43_lights.asm lgt_rdraw (#1428):
 * returns 0 = draw (o3_sub), 1 = skip. Called under occ_xsave/occ_xrest. */
u32 lgt_rdraw_enter_c(u32 *fr)
{
    u32 r = lgt_rdraw_c(fr);
    if (r == 2u) {
        lsc_sphere_scissor_c(lsc_lst, 0.0f, 4u);
        r = lgt_rdraw_post_c();
    }
    return r;
}
#endif
#pragma GCC pop_options
