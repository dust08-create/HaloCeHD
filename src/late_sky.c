/* late_sky.c - #1192: late skybox rendering with NV2A Early-Z rejection (module: fx).
 *
 * #included at the tail of src/occ_hyb.c (all flavours).
 * Pure integer / no-SSE / no-MMX (safe to call from ASM hooks without occ_xsave/occ_xrest).
 *
 * Stock render_window (0x05D410) draws the skybox (0x17FCC0) EARLY before any opaque world
 * geometry, disabling Z-test (ZENABLE=0 at 0x066890, 0x06F8B0, 0x070314), so NV2A shades
 * every multi-layer sky pixel even where opaque terrain/cliffs/vehicles/weapon cover it.
 *
 * Lossless two-phase reordering (#1192):
 *   Phase 1 (at gm_sky 0x05D4DE, before lights_visibility_update 0x092890):
 *     - When gated ON (g_late_sky != 0, [0x2FEDC9] sky visible, [0x2FC6C0] == 0 not mirror,
 *       [0x2E3198] == 0 no Bink video): run 0x17FCC0 with g_late_sky_mode = LSKY_DEFER (1).
 *     - 0x17FCC0 advances sky animations once and submits sky lights via 0x091BE0 into
 *       0x2FC52C/0x2FC66C for 0x092890, then sky_draw_hook (@0x18014D) defers 0x0A26B0.
 *   Phase 2 (at gm_bsp1e 0x05D4FC, after opaque OBJ 0x05B760 + BSP1 0x054740, strictly
 *     before lens_flares_issue_tests 0x060560, gm_trs 0x05D787, weather/particles 0x10C300,
 *     gm_tr1 0x05E270, water 0x054C10, gm_tr2, fog 0x073FD0, camo, and sun_glow 0x0606B0):
 *     - Temporarily saves & zeroes render_dt ([0x2FEB8C] = 0.0f) and saturates sky-light
 *       count ([0x2FC66C] = 8) so 0x17FCC0 builds identical node matrices with zero duplicate
 *       animation advance or light submission.
 *     - Sets g_late_sky_mode = LSKY_DRAW (2): sky_draw_hook forces Z_clip == W_clip
 *       (Row 2 = Row 3 in programmable VS constants c-96..c-93 via 0x183F90, and in-place
 *       inside vsm_hook_c for 0x066889's 0x07E2F0 sky-range upload) so every skybox vertex
 *       produces bit-exact Z_ndc = Z_clip / W_clip == 1.0f (0x00FFFFFF; NV2A programmable VS
 *       ignores D3DDevice_SetViewport MinZ/MaxZ). The 3 sky ZEnable hooks (0x066891,
 *       0x06F8B1, 0x070315) set ZENABLE=TRUE, ZWRITEENABLE=FALSE, ZFUNC=LESSEQUAL (0x203).
 *     - Untouched background pixels hold Clear Z=1.0f (0x00FFFFFF); opaque world pixels hold
 *       Z<1.0f (even distant cliffs/boulders/trees) and are rejected by NV2A Early-Z/Z-cull
 *       before pixel shading, preserving depth intact.
 *     - Restores exact c-96..c-89 view constants, [0x2FEB8C], [0x2FC66C], [0x1F99CF], [0x2E352A].
 */
#ifndef H7_LATE_SKY_HOSTTEST
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#define LSKY_STD                  __attribute__((stdcall))
#define LSKY_SKY_ON               (*(volatile const u8 *)0x2FEDC9u)
#define LSKY_IS_MIRROR            (*(volatile const u16 *)0x2FC6C0u)
#define LSKY_BINK_HANDLE          (*(volatile const u32 *)0x2E3198u)
#define LSKY_RENDER_DT_U32        (*(volatile u32 *)0x2FEB8Cu)
#define LSKY_LIGHT_COUNT          (*(volatile s16 *)0x2FC66Cu)
#define LSKY_FLAG_1F99CF          (*(volatile u8 *)0x1F99CFu)
#define LSKY_FLAG_2E352A          (*(volatile u8 *)0x2E352Au)
#define LSKY_VSM_DST              ((u32 *)&g_vsm[0][0])
#define LSKY_SET_VSC(rows)        gpu_vsc_set(-96, (rows), 8u)
#define LSKY_CALL_STOCK_SKY()     ((void (*)(void))0x0017FCC0u)()
#define LSKY_CLRFIX()             do { if (gown_clr_pend) (void)gown_clrfix(); } while (0)
#define LSKY_MARK_LATE()          lsky_gmark_now()
#endif

enum {
    LSKY_STOCK = 0u,
    LSKY_DEFER = 1u,
    LSKY_DRAW  = 2u
};

#define LSKY_LIGHT_CAP      ((s16)8)

/* Runtime A/B toggle: 1 = late skybox w/ NV2A Early-Z (default), 0 = stock early skybox.
 * #1381: Option B stencil seam-clear permanently removed (stencil is banned in mod code;
 * gown_clrfix() clears only culler open tiles cleanly with zero stencil). */
u8  g_late_sky = 1u;
u8  g_late_sky_mode;
u8  g_late_sky_pend;
u8  g_late_sky_drawn; /* 1 iff Phase 1 actually deferred a 0xA26B0 skybox draw */
u8  g_sky_enclosed;   /* #1406: 1 iff active skybox modl analytically covers 100% of 6x16x16 cubemap */
float g_sky_gap_max_z = 2.0f; /* #1406: max normalized Z of any uncovered sky ray (+margin); -2.0 if 4-pi enclosed */

/* Lightweight telemetry counters (readable via xbx peek / hosttest). */
#if defined(TELEM) || defined(H7_LATE_SKY_HOSTTEST)
u32 g_lsky_deferred;
u32 g_lsky_drawn;
u32 g_lsky_bypassed;
u32 g_farz_clr_draws;
u32 g_farz_clr_skips;
u32 g_farz_clr_rects;
u32 g_farz_clr_pruned; /* #1406: open-tile rects analytically proven covered by sky dome */
u32 g_sky_cov_cnt;     /* #1406: covered rays out of 1536 (6x16x16) on active skybox */
#endif

static u32 lsky_saved_dt;
static s16 lsky_saved_lcnt;
static u8  lsky_saved_1f99cf;
static u8  lsky_saved_2e352a;
static u8  lsky_z_pushed;
static u32 lsky_saved_vsm[32];
#ifndef H7_LATE_SKY_HOSTTEST
static struct gpu_ctx lsky_ctx;
#endif

static inline u32 late_sky_gate_eval(u8 enable, u8 sky_on, u16 is_mirror, u32 bink_handle, u8 bsp1_en)
{
    if (!enable) return 0u;
    if (!sky_on) return 0u;
    if (is_mirror != 0u) return 0u;
    if (bink_handle != 0u) return 0u;
    if (!bsp1_en) return 0u;
    return 1u;
}

/* Force Z_clip == W_clip (exact Z_ndc = 1.0f = 0xFFFFFF) in programmable VS constants c-96..c-93. */
void late_sky_clamp_vsm(u32 *rows)
{
    rows[8]  = rows[12];
    rows[9]  = rows[13];
    rows[10] = rows[14];
    rows[11] = rows[15];
}

/* #1406: compute 3 screen-space vertices of a single oversized far-Z triangle covering [x0,x1]x[y0,y1]. */
static inline void late_sky_farz_tri_verts(s32 x0, s32 y0, s32 x1, s32 y1, float out[6])
{
    float fx0 = (float)x0, fy0 = (float)y0;
    float dw = (float)(x1 - x0) * 2.0f;
    float dh = (float)(y1 - y0) * 2.0f;
    out[0] = fx0;      out[1] = fy0;
    out[2] = fx0 + dw; out[3] = fy0;
    out[4] = fx0;      out[5] = fy0 + dh;
}

/* #1406: analytical 6x16x16 cubemap solid-angle enclosure test (192 B stack, 0 B heap/BSS).
 * Tests every cell-center ray D on 6 cube faces against opaque triangle (A, B, C) via exact
 * origin-wedge triple products (no division, no sqrt, no cube-edge clipping, winding-invariant). */
#define LSKY_CUBE_N     16u
#define LSKY_CUBE_RAYS  (6u * LSKY_CUBE_N * LSKY_CUBE_N) /* 1536 rays */

static void late_sky_cube_mark_tri(u32 cube[6][8], u32 *cov_cnt,
                                   const float *a, const float *b, const float *c)
{
    float n0x, n0y, n0z, n1x, n1y, n1z, n2x, n2y, n2z, vol;
    u32 f, y, x;
    if (*cov_cnt >= LSKY_CUBE_RAYS) return;
    /* n0 = B x C, n1 = C x A, n2 = A x B */
    n0x = b[1] * c[2] - b[2] * c[1]; n0y = b[2] * c[0] - b[0] * c[2]; n0z = b[0] * c[1] - b[1] * c[0];
    vol = a[0] * n0x + a[1] * n0y + a[2] * n0z;
    if (vol == 0.0f) return;
    n1x = c[1] * a[2] - c[2] * a[1]; n1y = c[2] * a[0] - c[0] * a[2]; n1z = c[0] * a[1] - c[1] * a[0];
    n2x = a[1] * b[2] - a[2] * b[1]; n2y = a[2] * b[0] - a[0] * b[2]; n2z = a[0] * b[1] - a[1] * b[0];
    if (vol < 0.0f) {
        n0x = -n0x; n0y = -n0y; n0z = -n0z;
        n1x = -n1x; n1y = -n1y; n1z = -n1z;
        n2x = -n2x; n2y = -n2y; n2z = -n2z;
    }
    for (f = 0u; f < 6u; f++) {
        u32 axis = f >> 1, neg = f & 1u, full = 0xFFFFFFFFu, w;
        /* Fast axis-hemisphere reject: skip face if all 3 vertices lie on the opposite side. */
        if (!neg) {
            if (a[axis] <= 0.0f && b[axis] <= 0.0f && c[axis] <= 0.0f) continue;
        } else {
            if (a[axis] >= 0.0f && b[axis] >= 0.0f && c[axis] >= 0.0f) continue;
        }
        for (w = 0u; w < 8u; w++) full &= cube[f][w];
        if (full == 0xFFFFFFFFu) continue;
        for (y = 0u; y < LSKY_CUBE_N; y++) {
            float v = ((float)y + 0.5f) * 0.125f - 1.0f;
            for (x = 0u; x < LSKY_CUBE_N; x++) {
                u32 idx = (y << 4) | x, wi = idx >> 5, bm = 1u << (idx & 31u);
                float u, dx, dy, dz;
                if (cube[f][wi] & bm) continue;
                u = ((float)x + 0.5f) * 0.125f - 1.0f;
                if (axis == 0u)      { dx = neg ? -1.0f : 1.0f; dy = u; dz = v; }
                else if (axis == 1u) { dx = u; dy = neg ? -1.0f : 1.0f; dz = v; }
                else                 { dx = u; dy = v; dz = neg ? -1.0f : 1.0f; }
                if (dx * n0x + dy * n0y + dz * n0z >= 0.0f &&
                    dx * n1x + dy * n1y + dz * n1z >= 0.0f &&
                    dx * n2x + dy * n2y + dz * n2z >= 0.0f) {
                    cube[f][wi] |= bm;
                    (*cov_cnt)++;
                }
            }
        }
    }
}

/* #1406: compute max normalized Z across all uncovered rays in cube[6][8] (+conservative margin).
 * Returns -2.0f if all 1536 rays are covered (4-pi enclosed). Uses pure float mul/add + tiny Newton rsqrt. */
static float late_sky_cube_gap_max_z(const u32 cube[6][8], u32 cov)
{
    float max_z = -2.0f;
    u32 f, y, x;
    if (cov >= LSKY_CUBE_RAYS) return -2.0f;
    for (f = 0u; f < 6u; f++) {
        u32 axis = f >> 1, neg = f & 1u, full = 0xFFFFFFFFu, w;
        for (w = 0u; w < 8u; w++) full &= cube[f][w];
        if (full == 0xFFFFFFFFu) continue;
        for (y = 0u; y < LSKY_CUBE_N; y++) {
            float v = ((float)y + 0.5f) * 0.125f - 1.0f;
            for (x = 0u; x < LSKY_CUBE_N; x++) {
                u32 idx = (y << 4) | x;
                float u, dx, dy, dz, d2, inv;
                if (cube[f][idx >> 5] & (1u << (idx & 31u))) continue;
                u = ((float)x + 0.5f) * 0.125f - 1.0f;
                if (axis == 0u)      { dx = neg ? -1.0f : 1.0f; dy = u; dz = v; }
                else if (axis == 1u) { dx = u; dy = neg ? -1.0f : 1.0f; dz = v; }
                else                 { dx = u; dy = v; dz = neg ? -1.0f : 1.0f; }
                d2 = dx * dx + dy * dy + dz * dz;
                /* 3-step Newton-Raphson 1/sqrt(d2) for d2 in [1, 3] -> < 1e-6 error, 0 libm */
                inv = 0.70710678f;
                inv = inv * (1.5f - 0.5f * d2 * inv * inv);
                inv = inv * (1.5f - 0.5f * d2 * inv * inv);
                inv = inv * (1.5f - 0.5f * d2 * inv * inv);
                {
                    float zn = dz * inv;
                    if (zn > max_z) max_z = zn;
                }
            }
        }
    }
    return max_z + 0.10f; /* +~5.7 deg conservative half-cell safety margin */
}

/* Exact sqrt-free test: is world ray (dx,dy,dz) strictly above elevation threshold cap_z? */
static inline u32 late_sky_ray_above_cap(float dx, float dy, float dz, float cap_z)
{
    float d2 = dx * dx + dy * dy + dz * dz;
    float c2 = cap_z * cap_z * d2;
    if (cap_z >= 0.0f) return (dz > 0.0f && dz * dz > c2) ? 1u : 0u;
    return (dz >= 0.0f || dz * dz < c2) ? 1u : 0u;
}

/* Returns 1 iff all 4 corners + center of screen rect [x0,y0,x1,y1] point strictly into
 * the analytically-proven covered sky dome (z > cap_z). Zero sqrt, zero division per corner. */
static u32 late_sky_rect_in_dome(s32 x0, s32 y0, s32 x1, s32 y1,
                                 float vx, float vy, float inv_vw, float inv_vh,
                                 const float *cf, const float *cr, const float *cu,
                                 float cam_tx0, float cam_ty1, float span_x, float span_y,
                                 float cap_z)
{
    float px[5], py[5];
    u32 i;
    if (cap_z <= -1.5f) return 1u;
    if (cap_z >= 0.95f) return 0u;
    px[0] = (float)x0; py[0] = (float)y0;
    px[1] = (float)x1; py[1] = (float)y0;
    px[2] = (float)x0; py[2] = (float)y1;
    px[3] = (float)x1; py[3] = (float)y1;
    px[4] = (float)(x0 + x1) * 0.5f; py[4] = (float)(y0 + y1) * 0.5f;
    for (i = 0u; i < 5u; i++) {
        float nx = (px[i] - vx) * inv_vw * span_x + cam_tx0;
        float ny = cam_ty1 - (py[i] - vy) * inv_vh * span_y;
        float dx = cf[0] + nx * cr[0] + ny * cu[0];
        float dy = cf[1] + nx * cr[1] + ny * cu[1];
        float dz = cf[2] + nx * cr[2] + ny * cu[2];
        if (!late_sky_ray_above_cap(dx, dy, dz, cap_z)) return 0u;
    }
    return 1u;
}

#ifndef H7_LATE_SKY_HOSTTEST
static u32 lsky_enc_mapgen = 0xFFFFFFFFu;
static s32 lsky_enc_skyidx = -2;

/* Re-verified via re/export/decomp/0017fcc0.c + 000a2380.c + src/seam_model.c:
 * Checks whether the active skybox modl's opaque geometry (shader type 3=senv / 4=soso)
 * encloses all 6x16x16 cubemap directions. Cached per (occ_map_gen, sky_idx) -> 0.00 ms/frame. */
static void late_sky_update_enclosed(void)
{
    s32 sky_idx = (s32)*(volatile const s16 *)0x2FEDCAu;
    u32 mg = pbc_mapgen;
    u32 cube[6][8];
    u32 cov = 0u, f, w, g, gcnt, p, pcnt, k;
    const u8 *scen, *tag_arr, *sky_tag, *modl, *garr, *sarr;
    u32 sky_ref, mod_ref;
    if (lsky_enc_mapgen == mg && lsky_enc_skyidx == sky_idx) return;
    lsky_enc_mapgen = mg;
    lsky_enc_skyidx = sky_idx;
    g_sky_enclosed = 0u;
    g_sky_gap_max_z = 2.0f;
#ifdef TELEM
    g_sky_cov_cnt = 0u;
#endif
    if (sky_idx < 0) return;
    scen = *(const u8 *volatile *)0x39BE5Cu;
    tag_arr = *(const u8 *volatile *)0x39CE24u;
    if (!scen || !tag_arr) return;
    if (sky_idx >= *(const s32 *)(scen + 0x30u)) return;
    sky_ref = *(const u32 *)(*(const u32 *)(scen + 0x34u) + (u32)sky_idx * 0x10u + 0x0Cu);
    if (sky_ref == 0xFFFFFFFFu) return;
    sky_tag = *(const u8 *const *)(tag_arr + (sky_ref & 0xFFFFu) * 0x20u + 0x14u);
    if (!sky_tag) return;
    mod_ref = *(const u32 *)(sky_tag + 0x0Cu);
    if (mod_ref == 0xFFFFFFFFu) return;
    modl = *(const u8 *const *)(tag_arr + (mod_ref & 0xFFFFu) * 0x20u + 0x14u);
    if (!modl) return;
    gcnt = *(const u32 *)(modl + 0xD0u);
    garr = *(const u8 *const *)(modl + 0xD4u);
    sarr = *(const u8 *const *)(modl + 0xE0u);
    if (!gcnt || gcnt > 64u || !garr || !sarr) return;
    for (f = 0u; f < 6u; f++) for (w = 0u; w < 8u; w++) cube[f][w] = 0u;

    for (g = 0u; g < gcnt && cov < LSKY_CUBE_RAYS; g++) {
        const u8 *geom = garr + g * 0x30u;
        const u8 *parr = *(const u8 *const *)(geom + 0x28u);
        pcnt = *(const u32 *)(geom + 0x24u);
        if (!pcnt || pcnt > 64u || !parr) continue;
        for (p = 0u; p < pcnt && cov < LSKY_CUBE_RAYS; p++) {
            const u8 *part = parr + p * 0x68u;
            s32 sh_idx = (s32)*(const s16 *)(part + 4u);
            u32 sh_ref, prim, ni, nv, ib_hdr, vb, vaddr;
            const u8 *sh_tag, *vdata;
            const u16 *ib;
            s16 sh_type;
            if ((part[0] & 1u) != 0u || sh_idx < 0) continue;
            sh_ref = *(const u32 *)(sarr + (u32)sh_idx * 0x20u + 0x0Cu);
            if (sh_ref == 0xFFFFFFFFu) continue;
            sh_tag = *(const u8 *const *)(tag_arr + (sh_ref & 0xFFFFu) * 0x20u + 0x14u);
            if (!sh_tag) continue;
            sh_type = *(const s16 *)(sh_tag + 0x24u);
            /* Accept opaque senv/soso (3/4) and non-alpha-tested alpha_blend sky shaders (5/6/7: sotr/schi/scex). */
            if (sh_type == 3 || sh_type == 4) {
                /* opaque */
            } else if (sh_type >= 5 && sh_type <= 7) {
                if ((*(const u16 *)(sh_tag + 0x28u) & 1u) != 0u) continue; /* skip alpha-tested cutouts */
                if (*(const u16 *)(sh_tag + 0x2Au) != 0u) continue;        /* skip non-opaque/additive blends */
            } else {
                continue;
            }
            prim   = (u32)*(const u16 *)(part + 0x44u);  /* Xbox modl: 0=trilist, 1=tristrip (src/seam_model.c:915) */
            ni     = *(const u32 *)(part + 0x48u);       /* triangle count */
            ib_hdr = *(const u32 *)(part + 0x50u);       /* 12 B index-buffer descriptor -> +4 = u16* indices */
            if (prim > 1u || *(const u32 *)(part + 0x54u) != 5u) continue;
            nv     = *(const u32 *)(part + 0x58u);
            vb     = *(const u32 *)(part + 0x64u);
            if (!ib_hdr || !vb || !nv || !ni || ni > 20000u) continue;
            ib = *(const u16 *const *)(ib_hdr + 4u);
            vaddr = *(const u32 *)(vb + 4u) & 0x7FFFFFFFu;
            if (!ib || vaddr < 0x10000u) continue;
            vdata = (const u8 *)(vaddr | 0x80000000u);
            if (prim == 1u) {                            /* triangle strip: ni triangles = ni + 2 indices */
                for (k = 0u; k < ni && cov < LSKY_CUBE_RAYS; k++) {
                    u32 i0 = ib[k], i1 = ib[k + 1u], i2 = ib[k + 2u];
                    if (i0 == i1 || i1 == i2 || i0 == i2 || i0 >= nv || i1 >= nv || i2 >= nv) continue;
                    late_sky_cube_mark_tri(cube, &cov,
                                           (const float *)(vdata + i0 * 32u),
                                           (const float *)(vdata + i1 * 32u),
                                           (const float *)(vdata + i2 * 32u));
                }
            } else {                                     /* triangle list: ni triangles = ni * 3 indices */
                for (k = 0u; k < ni && cov < LSKY_CUBE_RAYS; k++) {
                    u32 i0 = ib[k * 3u], i1 = ib[k * 3u + 1u], i2 = ib[k * 3u + 2u];
                    if (i0 == i1 || i1 == i2 || i0 == i2 || i0 >= nv || i1 >= nv || i2 >= nv) continue;
                    late_sky_cube_mark_tri(cube, &cov,
                                           (const float *)(vdata + i0 * 32u),
                                           (const float *)(vdata + i1 * 32u),
                                           (const float *)(vdata + i2 * 32u));
                }
            }
        }
    }
#ifdef TELEM
    g_sky_cov_cnt = cov;
#endif
    g_sky_gap_max_z = late_sky_cube_gap_max_z(cube, cov);
    g_sky_enclosed = (cov >= LSKY_CUBE_RAYS) ? 1u : 0u;
}
#endif

/* #1406: post-opaque, pre-skybox zero-stencil far-Z clear.
 * Draws at Z=1.0f with ZFUNC=LESSEQUAL (0x203), ZWRITE=0, OCULL=1 so NV2A Early-Z / ZCULL
 * rejects every opaque OBJ/BSP1 pixel (Z < 1.0f) in hardware before any color ROP write. */
#ifndef H7_LATE_SKY_HOSTTEST
void late_sky_farz_clr(void)
{
    u32 use_tiles, saved_col;
    s32 n, i;
    if (!gown_clr_farz_pend) return;
    gown_clr_farz_pend = 0u;
    use_tiles = (g_clr_mode != 2u) ? 1u : 0u;
    n = gown_clr_collect_rects(gown_rc, use_tiles);
    /* #1406 Mode 3: prune open tile rects proven inside the active skybox dome's solid-angle cap. */
    if (n > 0 && g_clr_mode == 3u && g_late_sky_drawn != 0u && occ_valid && g_sky_gap_max_z < 0.95f && sxk > 0.0f && syk > 0.0f) {
        const volatile u32 *dev = *(u32 *volatile *)0x192390u;
        float vx = dev ? (float)dev[(0xB00u >> 2) + 0u] : 0.0f;
        float vy = dev ? (float)dev[(0xB00u >> 2) + 1u] : 0.0f;
        float vw = (dev && dev[(0xB00u >> 2) + 2u]) ? (float)dev[(0xB00u >> 2) + 2u] : (float)g_res_W;
        float vh = (dev && dev[(0xB00u >> 2) + 3u]) ? (float)dev[(0xB00u >> 2) + 3u] : (float)g_res_H;
        float inv_vw = 1.0f / vw, inv_vh = 1.0f / vh;
        float span_x = (float)OW / sxk, span_y = (float)OH / syk;
        s32 kept = 0;
        for (i = 0; i < n; i++) {
            s32 rx0 = gown_rc[i * 4 + 0], ry0 = gown_rc[i * 4 + 1];
            s32 rx1 = gown_rc[i * 4 + 2], ry1 = gown_rc[i * 4 + 3];
            if (late_sky_rect_in_dome(rx0, ry0, rx1, ry1, vx, vy, inv_vw, inv_vh,
                                      cF, cR, cU, tx0, ty1, span_x, span_y, g_sky_gap_max_z)) {
#ifdef TELEM
                g_farz_clr_pruned++;
#endif
                continue;
            }
            if (kept != i) {
                gown_rc[kept * 4 + 0] = rx0; gown_rc[kept * 4 + 1] = ry0;
                gown_rc[kept * 4 + 2] = rx1; gown_rc[kept * 4 + 3] = ry1;
            }
            kept++;
        }
        n = kept;
    }
    if (n <= 0) {
#ifdef TELEM
        g_farz_clr_skips++;
#endif
        return;
    }
    if (!GC_D(0x40C)) return;
    gown_begin(GOR_CLRFIX);
    gpu_ctx_save(&lsky_ctx);
    saved_col = se_ps_mask[10];
    se_ps_mask[10] = gown_clr_color;
    gpu_ps_program(se_ps_mask);
    GC_SETVS(0x004u);                                /* D3DFVF_XYZRHW passthrough (0 texcoords) */
    GC_SETRS(TF_RS_ZEN, 1u);
    GC_SETRS(TF_RS_ZWRITE, 0u);
    GC_SETRS(TF_RS_ZFUNC, 0x203u);                   /* LESSEQUAL: keeps NV2A ZCULL direction */
    GC_SETRS(TF_RS_OCULL, 1u);
    GC_SETRS(TF_RS_ABLEND, 0u);
    GC_SETRS(TF_RS_ATEST, 0u);
    GC_SETRS(TF_RS_FOG, 0u);
    GC_SETRS(TF_RS_CULL, 0u);
    GC_SETRS(TF_RS_SEN, 0u);                         /* zero stencil (#1382 no-stencil compliant) */
    GC_SETRS(TF_RS_CWRITE, 0x01010101u);
    if (n == 1 && !use_tiles) {
        float tv[6];
        late_sky_farz_tri_verts(gown_rc[0], gown_rc[1], gown_rc[2], gown_rc[3], tv);
        ((void (LSKY_STD *)(u32))0x1846C0u)(7u);     /* D3DPT_TRIANGLEFAN: 1 oversized triangle */
        ((void (LSKY_STD *)(s32, float, float, float, float))0x184580u)(-1, tv[0], tv[1], 1.0f, 1.0f);
        ((void (LSKY_STD *)(s32, float, float, float, float))0x184580u)(-1, tv[2], tv[3], 1.0f, 1.0f);
        ((void (LSKY_STD *)(s32, float, float, float, float))0x184580u)(-1, tv[4], tv[5], 1.0f, 1.0f);
        ((void (LSKY_STD *)(void))0x184700u)();
    } else {
        ((void (LSKY_STD *)(u32))0x1846C0u)(5u);     /* D3DPT_TRIANGLELIST: 2 tris per open tile rect */
        for (i = 0; i < n; i++) {
            float x0 = (float)gown_rc[i * 4 + 0], y0 = (float)gown_rc[i * 4 + 1];
            float x1 = (float)gown_rc[i * 4 + 2], y1 = (float)gown_rc[i * 4 + 3];
            ((void (LSKY_STD *)(s32, float, float, float, float))0x184580u)(-1, x0, y0, 1.0f, 1.0f);
            ((void (LSKY_STD *)(s32, float, float, float, float))0x184580u)(-1, x1, y0, 1.0f, 1.0f);
            ((void (LSKY_STD *)(s32, float, float, float, float))0x184580u)(-1, x1, y1, 1.0f, 1.0f);
            ((void (LSKY_STD *)(s32, float, float, float, float))0x184580u)(-1, x0, y0, 1.0f, 1.0f);
            ((void (LSKY_STD *)(s32, float, float, float, float))0x184580u)(-1, x1, y1, 1.0f, 1.0f);
            ((void (LSKY_STD *)(s32, float, float, float, float))0x184580u)(-1, x0, y1, 1.0f, 1.0f);
        }
        ((void (LSKY_STD *)(void))0x184700u)();
    }
    se_ps_mask[10] = saved_col;
    gpu_ctx_restore(&lsky_ctx);
    gown_end(GOR_CLRFIX, GO_KEEPRT);
    gown_clrfix_n++;
#ifdef TELEM
    g_farz_clr_draws++;
    g_farz_clr_rects += (u32)n;
#endif
}
#endif

void late_sky_on_wb(void)
{
    g_late_sky_pend  = 0u;
    g_late_sky_drawn = 0u;
    g_late_sky_mode  = LSKY_STOCK;
    lsky_z_pushed    = 0u;
#ifndef H7_LATE_SKY_HOSTTEST
    gown_clr_farz_pend = 0u;
#endif
}

void late_sky_begin_early(void)
{
    if (late_sky_gate_eval(g_late_sky, LSKY_SKY_ON, LSKY_IS_MIRROR, LSKY_BINK_HANDLE,
#ifdef H7_LATE_SKY_HOSTTEST
                           1u
#else
                           *(volatile const u8 *)0x2D2B80u
#endif
                           )) {
#ifndef H7_LATE_SKY_HOSTTEST
        late_sky_update_enclosed();
#endif
        g_late_sky_mode = LSKY_DEFER;
        g_late_sky_pend = 1u;
#if defined(TELEM) || defined(H7_LATE_SKY_HOSTTEST)
        g_lsky_deferred++;
#endif
    } else {
        g_late_sky_mode = LSKY_STOCK;
        g_late_sky_pend = 0u;
#if defined(TELEM) || defined(H7_LATE_SKY_HOSTTEST)
        g_lsky_bypassed++;
#endif
    }
}

void late_sky_end_early(void)
{
    g_late_sky_mode = LSKY_STOCK;
}

u32 late_sky_begin_late(void)
{
    if (!g_late_sky_pend) return 0u;
    g_late_sky_pend    = 0u;
    lsky_saved_dt      = LSKY_RENDER_DT_U32;
    lsky_saved_lcnt    = LSKY_LIGHT_COUNT;
    lsky_saved_1f99cf  = LSKY_FLAG_1F99CF;
    lsky_saved_2e352a  = LSKY_FLAG_2E352A;
    LSKY_RENDER_DT_U32 = 0u;              /* 0.0f: keep sky animation timers identical to Phase 1 */
    LSKY_LIGHT_COUNT   = LSKY_LIGHT_CAP;  /* 0x091BE0 early-returns when count >= 8 (no dup lights) */
    g_late_sky_mode    = LSKY_DRAW;
#ifndef H7_LATE_SKY_HOSTTEST
    gpu_ctx_save(&lsky_ctx);              /* #1287: isolate 0x17FCC0 sky PS/VS/combiner/RS mutations from 0x05E270 */
    GC_SETRS(TF_RS_ZEN, 1u);              /* #1381: arm Early-Z LESSEQUAL (0x203; NV2A RCP can land 1 LSB below 0xFFFFFF) */
    GC_SETRS(TF_RS_ZWRITE, 0u);
    GC_SETRS(TF_RS_ZFUNC, 0x203u);
#endif
    return 1u;
}

void late_sky_end_late(void)
{
    g_late_sky_mode    = LSKY_STOCK;
    LSKY_RENDER_DT_U32 = lsky_saved_dt;
    LSKY_LIGHT_COUNT   = lsky_saved_lcnt;
    LSKY_FLAG_1F99CF   = lsky_saved_1f99cf;
    LSKY_FLAG_2E352A   = lsky_saved_2e352a;
#ifndef H7_LATE_SKY_HOSTTEST
    gpu_ctx_restore(&lsky_ctx);
    GC_SETTEXTURE(1u, 0u);
    GC_SETTEXTURE(2u, 0u);
    GC_SETTEXTURE(3u, 0u);
    GC_SETRS(TF_RS_ZWRITE, 1u);
    GC_SETRS(TF_RS_ZFUNC, 0x203u);
    ((void (LSKY_STD *)(u32, u32))0x0007E2F0u)(0u, 0u); /* re-upload clean VS view constants c-96..-89 */
#endif
#if defined(TELEM) || defined(H7_LATE_SKY_HOSTTEST)
    g_lsky_drawn++;
#endif
}

void late_sky_vp_push(void)
{
    u32 i;
    if (lsky_z_pushed) return;
    for (i = 0u; i < 32u; i++) lsky_saved_vsm[i] = LSKY_VSM_DST[i];
    late_sky_clamp_vsm(LSKY_VSM_DST);
    lsky_z_pushed = 1u;
    LSKY_SET_VSC(LSKY_VSM_DST);
}

void late_sky_vp_pop(void)
{
    u32 i;
    if (!lsky_z_pushed) return;
    lsky_z_pushed = 0u;
    for (i = 0u; i < 32u; i++) LSKY_VSM_DST[i] = lsky_saved_vsm[i];
    LSKY_SET_VSC(LSKY_VSM_DST);
}

/* #1455: Phase 1 entry (replaces 40_gpu_timing.asm gm_sky_wrap + 41_clear.asm clr_fix).
 * Stock/fallback clears BEFORE early skybox; deferred late skybox runs 0x17FCC0 for anim/lights
 * first, then clears only culler-open tiles via gown_clrfix(). */
void late_sky_early_pass(void)
{
    late_sky_begin_early();
    if (!g_late_sky_pend) {
        LSKY_CLRFIX();
        LSKY_CALL_STOCK_SKY();
        late_sky_end_early();
        return;
    }
    LSKY_CALL_STOCK_SKY();
    late_sky_end_early();
    LSKY_CLRFIX();
}

/* #1455: Phase 2 entry (replaces inline ASM late_sky_draw + 49_gpu_markers.asm lsky_gmark).
 * Runs in gm_bsp1e after occ_cull and strictly before GM_FLR / flr_issue_entry: stamps
 * GM_LSKY_SLOT0 via lsky_gmark_now() so [lsky_ts..GM_FLR] books cleanly into GM_SKY (PRE). */
void late_sky_draw(void)
{
    if (!g_late_sky_drawn && !gown_clr_farz_pend) return;
    late_sky_farz_clr();
    if (!g_late_sky_drawn || !g_late_sky_pend) return;
    LSKY_MARK_LATE();
    if (!late_sky_begin_late()) return;
    LSKY_CALL_STOCK_SKY();
    late_sky_end_late();
}

#ifndef H7_LATE_SKY_HOSTTEST
/* #55 Wave 2A: retired src/asm/46_sky.asm trampolines into owning late_sky.c. */
__asm__(".text\n"
        ".globl sky_draw_hook\n"
        "sky_draw_hook:\n"
        "    cmpb $1, g_late_sky_mode\n"
        "    je   3f\n"
        "    cmpb $2, g_late_sky_mode\n"
        "    jne  2f\n"
        "    pushal\n"
        "    call late_sky_vp_push\n"
        "    popal\n"
        "    .rept 11\n"
        "    pushl 44(%esp)\n"
        "    .endr\n"
        "    call 0x0A26B0\n"
        "    pushal\n"
        "    call late_sky_vp_pop\n"
        "    popal\n"
        "    ret  $0x2C\n"
        "2:  jmp  0x0A26B0\n"
        "3:  movb $1, g_late_sky_drawn\n"
        "    ret  $0x2C\n"
        ".globl sky_zenable_hook\n"
        "sky_zenable_hook:\n"
        "    cmpb $2, g_late_sky_mode\n"
        "    jne  6f\n"
        "    pushl $1\n"
        "    call 0x182D50\n"
        "    xorl %edx, %edx\n"
        "    movl $0x4035C, %ecx\n"
        "    movl %edx, 0x18F480\n"
        "    call 0x1820A0\n"
        "    movl $0x203, %edx\n"
        "    movl $0x40354, %ecx\n"
        "    movl %edx, 0x18F464\n"
        "    call 0x1820A0\n"
        "    ret  $4\n"
        "6:  jmp  0x182D50\n");

#pragma GCC pop_options
#endif
