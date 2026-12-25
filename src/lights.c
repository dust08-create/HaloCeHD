/* lights.c - dynamic-light scissor / cone / triangle-clip decisions (fx module;
 * #included by occ.c after gov.c, was src/asm/43_lights.asm, #55). C owns the
 * light state below; the asm keeps equ aliases (43_lights.asm) for the other
 * asm users (42 governor glue, 45 sphere_scissor, 46 sky, 49 markers) and only
 * the entry stubs, which bracket the float phases with occ_xsave/occ_xrest,
 * make the sphere_scissor call C cannot make, and tail-call the stock target.
 * sphere_scissor itself (45_occ_glue.asm) is unchanged and reads/writes the
 * aliased state. Float compares keep the asm's NaN behaviour. */
#pragma GCC push_options
#pragma GCC optimize("Os")

#define POPT_LSC   0x02u
#define POPT_CONE  0x10u
#define POPT_LTRI  0x40u
#define LIGHT_TAB   0x2FCF64u            /* rendered lights, 0x38 each: +0 tag, +4 pos, +0x10 dir, +0x34 radius */
#define LIGHT_TAB_N 0x2FCF60u
#define CAM_POS     ((const float *)0x2FC6C8)

u8  g_popts_eff;                         /* effective PERF OPTS (42 popts_update writes) */
u32 g_gov_lv;                            /* governor level (42 writes) */
float g_gov_rs = 1.0f;                   /* governor omni radius scale (42 writes) */
u32 gov_clip_budget = 0x7FFFFFFFu;       /* per-frame triangle-clip TSC budget (42 writes) */
u32 g_clip_frame;                        /* clip TSC used this frame */
u8  g_cpu_bound;                         /* CPU-bound this frame: no per-draw clips (42 writes) */

u32 lsc_cone_e;                          /* rendered-light entry for the cone bound (0 = sphere only; sphere_scissor reads) */
s32 lsc_tidx, lsc_tn, lsc_tvb, lsc_tstr; /* per-draw triangle clip inputs (sphere_scissor mode 4 reads) */
u8  lsc_tskip, lsc_tcur, lsc_omni;
u32 lsc_rent, lsc_rsave;                 /* governor-scaled entry + its saved radius bits */
u8  g_lgt_nst = 1, lsc_mused, g_lgt_cur, g_lgt_live = 1;
u32 g_lgt_near;                          /* spot-light draws left stock (camera at the light) */
u8  lsc_lst[0x44];                       /* light clip volume (shadow-struct layout; sphere_scissor mode 4 reads) */
struct lsc_plane lsc_ltab[6] = {         /* #1252: IEEE-754 float signs (-1.0f/+1.0f), NOT integer -1 (NaN) / +1 (denormal) */
    { 0u, -1.0f, 0.0f }, { 0u,  1.0f, 0.0f },
    { 4u, -1.0f, 0.0f }, { 4u,  1.0f, 0.0f },
    { 8u,  1.0f, 0.0f }, { 8u, -1.0f, 0.0f },
};
_Static_assert(sizeof(lsc_ltab) == 72u, "lsc_ltab 6x12 layout");
u32 lsc_lc;                              /* light centre for the clip volume */
float lsc_lr;                            /* light radius (after governor scaling) */
u32 lsc_ck0;                             /* g_lsc_cone when the pass began */
float lsc_csin;                          /* cone sin (sphere_scissor writes) */
u32 g_lgt_tn, g_lgt_skipd, g_lgt_tcyc;   /* receiver-clip counters (49 markers read) */
u8  lsc_vact, lsc_oact;
s32 lsc_vrect[4];                        /* the light (volume) rect, restored after a triangle rect */
u32 lsc_t0;
u8  lsc_box;                             /* sphere_scissor mode: 0 sphere, 1 AABB, 4 light triangle clip */
float lsc_cu[3], lsc_cv[3];              /* cone basis (sphere_scissor writes) */
u32 g_lsc_cone;                          /* spot lights cone-bounded this frame (sphere_scissor increments) */
s32 lsc_rect[4];                         /* current scissor rect (sphere_scissor writes) */
u8  g_lsc_active;
static s32 lsc_sbuf[32];                 /* 8 hardware windows (was asm_bss lsc_sbuf) */

typedef void (__attribute__((stdcall)) *set_scissors_fn)(u32 count, u32 exclusive, const s32 *rects);
#define D3D_SetScissors ((set_scissors_fn)0x181D50)

#define LSC_RSTK_N 4u
static u32 lsc_rstk_e[LSC_RSTK_N], lsc_rstk_r[LSC_RSTK_N], lsc_rsp;

static void lsc_restore_radius(void)
{
    if (lsc_rsp) {
        u32 e = lsc_rstk_e[--lsc_rsp];
        u32 r = lsc_rstk_r[lsc_rsp];
        if (e) *(u32 *)(e + 0x34) = r;
        lsc_rent = lsc_rsp ? lsc_rstk_e[lsc_rsp - 1u] : 0u;
        lsc_rsave = lsc_rsp ? lsc_rstk_r[lsc_rsp - 1u] : 0u;
    } else if (lsc_rent) {
        *(u32 *)(lsc_rent + 0x34) = lsc_rsave;
        lsc_rent = 0;
    }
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
        lat = r * lsc_csin * 1.02f;
        far = r * 1.02f;
        near = far * 0.02f;              /* a little behind the apex */
    } else {
        const u32 *c = (const u32 *)lsc_lc;
        if (!lsc_lc) return;
        memcpy(lst + 0x34 / 4, c, 12);
        memset(lst + 0x10 / 4, 0, 36);              /* world axes */
        lst[0x10 / 4] = lst[0x20 / 4] = lst[0x30 / 4] = 0x3F800000u;
        lat = far = near = lsc_lr * 1.02f;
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
    float dx = p[0] - CAM_POS[0], dy = p[1] - CAM_POS[1], dz = p[2] - CAM_POS[2];
    return dx * dx + dy * dy + dz * dz;
}

/* light pass entry (0x544D0 / 0x547A0 stdcall args, ebx = sphere centre).
 * Returns 0 = call the target untouched, 1 = skip the pass, 2 = draw with
 * the scissor (stub calls sphere_scissor, then lsc_post_c, then the target). */
u32 lsc_pre_c(const float *centre, u32 *args)
{
    u32 lent = 0;
    float *radius = (float *)&args[1];
    if (!(g_popts_eff & POPT_LSC))       /* culling without PERF OPTS: hidden light skipped, else stock */
        return occ_valid && occ_light(centre, *radius) ? 1 : 0;
    if (args[0] < 0x80u && args[0] < *(const u32 *)LIGHT_TAB_N)
        lent = LIGHT_TAB + args[0] * 0x38u;
    lsc_cone_e = (g_popts_eff & POPT_CONE) ? lent : 0u;
    lsc_omni = 1;
    if (lent && *(const u32 *)lent &&
        !(*(const float *)(*(const u32 *)lent + 0x14) > 1.59f)) {   /* spot / hemi tag (NaN counts, as comiss/ja) */
        lsc_omni = 0;
        /* a spot light with the camera inside its sphere or within 6 units of
         * its origin fills the screen: draw it fully stock (the own
         * flashlight lost its centre beam / hard-cut on our path) */
        if (g_lgt_nst && (lsc_dist2(centre) < *radius * *radius ||
                          lsc_dist2((const float *)(lent + 4)) < 36.0f)) {
            g_lgt_near++;
            return 0;
        }
    }
    {
        u32 push_e = 0, push_r = 0;
        if (g_gov_lv && lsc_omni) {          /* governor shrinks omni lights: sphere arg + entry radius, restored after */
            float rs = g_gov_rs;
            if (rs < 0.5f) rs = 0.5f;        /* #1252: strict 50% radius floor */
            else if (rs > 1.0f) rs = 1.0f;
            *radius *= rs;
            if (lent && lsc_rsp < LSC_RSTK_N) {
                u32 k, dup = 0;
                for (k = 0; k < lsc_rsp; k++)
                    if (lsc_rstk_e[k] == lent) { dup = 1; break; }
                if (!dup) {
                    push_e = lent;
                    push_r = *(u32 *)(lent + 0x34);
                    *(float *)(lent + 0x34) *= rs;
                }
            }
        }
        if (lsc_rsp < LSC_RSTK_N) {
            lsc_rstk_e[lsc_rsp] = push_e;
            lsc_rstk_r[lsc_rsp] = push_r;
            lsc_rsp++;
            if (push_e) { lsc_rent = push_e; lsc_rsave = push_r; }
        }
    }
    if (occ_valid && occ_light(centre, *radius)) { lsc_restore_radius(); return 1; }   /* hidden: skip */
    lsc_lc = (u32)centre;
    lsc_lr = *radius;
    lsc_ck0 = g_lsc_cone;
    return 2;
}

/* after sphere_scissor: omni/spot area accounting for the governor, save the
 * light rect, and arm the per-draw triangle clip volume. */
void lsc_post_c(void)
{
    u32 area = 1024;                     /* pixels / 1024 (a 720p viewport = 900) */
    if (g_lsc_active) {
        area = (u32)(lsc_rect[2] - lsc_rect[0]) * (u32)(lsc_rect[3] - lsc_rect[1]) >> 10;
        if (area > 1024) area = 1024;
    }
    if (lsc_omni) { gov_omni++; gov_oarea += area; } else gov_sarea += area;
    lsc_tcur = 0;
    lsc_vact = g_lsc_active;
    memcpy(lsc_vrect, lsc_rect, 16);
    if ((g_popts_eff & POPT_LTRI) && g_lgt_live) lgt_volume_c();
}

static __attribute__((noinline)) u32 lsc_rdtsc(void) { return rt_tsc(); }

#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")   /* integer-only below: callers do not save xmm */
/* scis_n: count rects (0 = viewport). After a multi-rect scissor the 8
 * hardware windows are rewritten (unused = the 1-px (0,0) default window) so
 * no stale window widens a later one. Integer-only: callers do not save xmm. */
void scis_n_c(u32 count, const s32 *rects)
{
    u32 n;
    if (!lsc_mused) { D3D_SetScissors(count, 0, rects); return; }
    lsc_mused = 0;
    if (!count) {                        /* viewport rect from the D3D device */
        const s32 *dev = *(s32 *const *)0x192390;
        lsc_sbuf[0] = dev[0xB00 / 4]; lsc_sbuf[2] = lsc_sbuf[0] + dev[0xB08 / 4];
        lsc_sbuf[1] = dev[0xB04 / 4]; lsc_sbuf[3] = lsc_sbuf[1] + dev[0xB0C / 4];
        n = 1;
    } else {
        memcpy(lsc_sbuf, rects, count * 16);
        n = count;
    }
    for (; n < 8; n++) { lsc_sbuf[n * 4] = 0; lsc_sbuf[n * 4 + 1] = 0; lsc_sbuf[n * 4 + 2] = 1; lsc_sbuf[n * 4 + 3] = 1; }
    D3D_SetScissors(8, 0, lsc_sbuf);
}

/* after the target: receivers done, entry radius back, scissor to viewport. */
void lsc_done_c(void)
{
    g_lgt_cur = 0;
    lsc_restore_radius();
    if (g_lsc_active) { g_lsc_active = 0; scis_n_c(0, 0); }
}

/* receiver draw of a scissored light (fr = pushad frame: [7] triangles,
 * [9] id, [10] first, [11] vb desc). Returns 0 = draw (o3_sub), 1 = skip,
 * 2 = stub runs sphere_scissor mode 4, then lgt_rdraw_post_c decides. */
static u32 lgt_volume_rect(void)
{
    if (lsc_tcur) {                      /* a triangle rect is current: back to the volume rect (or none) */
        lsc_tcur = 0;
        if (lsc_vact) { scis_n_c(1, lsc_vrect); g_lsc_active = 1; }
        else { scis_n_c(0, 0); g_lsc_active = 0; }
    }
    return 0;
}

u32 lgt_rdraw_c(u32 *fr)
{
    s32 tn = (s32)fr[7], stride;
    u32 vb, dev;
    if (g_cpu_bound || g_clip_frame >= gov_clip_budget) return lgt_volume_rect();
    lsc_tn = tn;
    if ((u32)tn > 1024u || tn <= 0) return lgt_volume_rect();   /* big / empty list: volume scissor */
    if (fr[9] == 0xFFFFFFFFu) return lgt_volume_rect();
    dev = *(const u32 *)0x27FBB0;        /* BSP index buffer (previous draw's until SetIndices) */
    if (!dev) return lgt_volume_rect();
    lsc_tidx = (*(const s32 *)(0x27CBA8u + fr[9] * 12u) + (s32)fr[10]) * 6 + *(const s32 *)(dev + 4);
    vb = fr[11];
    if (!vb) return lgt_volume_rect();
    stride = *(const s16 *)vb;           /* vertex type -> stride */
    if ((u32)stride > 11u) return lgt_volume_rect();
    stride = *(const s16 *)(0x1E0AB4u + (u32)stride * 2u);
    if ((u32)stride < 12u) return lgt_volume_rect();
    lsc_tstr = stride;
    dev = *(const u32 *)(vb + 0x10);     /* D3D vertex buffer */
    if (!dev || !*(const u32 *)(dev + 4)) return lgt_volume_rect();
    lsc_tvb = (s32)(*(const u32 *)(dev + 4) | 0x80000000u);   /* Data (physical) -> cached view */
    lsc_tskip = 0;
    lsc_oact = g_lsc_active;
    g_lsc_active = 0;
    lsc_box = 4;
    lsc_t0 = lsc_rdtsc();
    return 2;
}

u32 lgt_rdraw_post_c(void)
{
    u32 dt = lsc_rdtsc() - lsc_t0;
    g_clip_frame += dt;
    g_lgt_tcyc += dt;
    lsc_box = 0;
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
#pragma GCC pop_options
#pragma GCC pop_options
