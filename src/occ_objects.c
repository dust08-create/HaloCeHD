/* occ_objects.c - shadow test, objects front to back, transparent entries, per-part culling, transparent model parts.
 * Part of the C module: #included by src/occ.c (one translation unit; the shared types, globals and
 * helpers are declared there and in the files included before this one).
 * Note: the per-frame driver occ_objects itself lives in occ_draw.c. */
#include "helpers.h"
OCC_HOT_BEGIN                              /* #1206 Slice D: shadow / sort / transparent-entry tests at -O2 */
/* shadow before its caster is drawn (CALL 0x6A910 @0x5A98E): entry = Halo's
 * shadow struct (u +0x10, v +0x1C, w +0x28, centre +0x34), r = the radius 0x6A910 stores at
 * +0x40. Volume |u.d| <= r, |v.d| <= r, -0.5r <= w.d <= 4r (the receivers' 6 planes). */
static u32 shadow0(const float *e, float r);
static u32 occ_shadow(const float *e, float r)
{   /* key = the shadow's centre (the entry slots are reused per frame) */
    u32 k, h;
    if (!occ_valid || !e) return 0;
    k = vt_key(3, fbits(e[0x34 / 4]) ^ (fbits(e[0x38 / 4]) << 9), fbits(e[0x3C / 4]));
    if (vt_recent(k)) return 0;
    h = shadow0(e, r);
    vt_mark(k, h != 0);
    return h;
}
/* governor SHADOW LOD (governor GPU lever GL_SHD, ADAPTIVE QUALITY; works with the culler off too): an object shadow
 * whose radius covers less than k[lv] of the half screen width is skipped (shd_pre: 0x6A910 not called -> no caster,
 * blur or receivers). Zoom-aware: the half-width tangent comes from Halo's frustum points, once per window (fctx.c). Level 4 = all. */
extern u32 gov_lv[];
extern u32 gov_shd_lv;                    /* governor (gov.c) */
static const float shd_lod_k[5] = { 0.0f, 0.015f, 0.03f, 0.06f, 1e9f };   /* ~10 / 19 / 38 px radius at 720p */
/* governor render-to-temp breaks the zoom (scope convolution 0x6C460 reads the back buffer, not the temp - Hardware: pistol
 * 2x: ghosted last frame + offset circle). hy_rtt_begin asks this at window begin: zoomed = the half-width tangent
 * < 85% of the widest seen lately, or the scope pass had GPU work in the last sample. Debug: t / ref x 1000. */
u32 hy_zoom_t, hy_zoom_ref, hy_zoom_n;
extern u32 gov_ph[];
u32 hy_zoomed(void)
{
    u32 t = (u32)(fc_w.htan_scr * 1000.0f), z;
    hy_zoom_t = t;
    if (t > hy_zoom_ref) hy_zoom_ref = t;
    else if (hy_zoom_ref) hy_zoom_ref -= (hy_zoom_ref - t + 1023u) >> 10;   /* slow decay (FOV / aspect changes) */
    z = (t && t * 100u < hy_zoom_ref * 85u) || gov_ph[23] > 300u;
    hy_zoom_n += z;
    return z;
}
static u32 shd_lod_skip(const float *e, float r)
{
    u32 lv = gov_shd_lv, k;
    float f[3], tmax, d[3], z, dd;
    if (!lv || !e) return 0;
    if (lv >= 4u) return 1;
    if (!(r > 0.0f && r < 1000.0f)) return 0;
    FC_USE();
    tmax = fc_w.htan;
    for (k = 0; k < 3; k++) f[k] = CAM_FWD[k];
    if (tmax == 0.0f) return 0;
    for (k = 0; k < 3; k++) d[k] = e[0x34 / 4 + k] - CAM_POS[k];
    z = d[0] * f[0] + d[1] * f[1] + d[2] * f[2];
    dd = d[0] * d[0] + d[1] * d[1] + d[2] * d[2];
    if (z < r) return 0;                              /* near / around the camera: keep */
    /* screen fraction ~ r / (dist x tan) */
    return r * r < shd_lod_k[lv] * shd_lod_k[lv] * tmax * tmax * dd;
}
u32 occ_shadow_gate(const float *e, float r)      /* shd_pre: 2 = LOD skip, 1 = hidden (culler), 0 = draw */
{
    CV_SCOPE(CV_SHADOW);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    T0D_EV(9);
    if (shd_lod_skip(e, r)) { occ_st.shdlod++; return 2; }
    return occ_valid ? occ_shadow(e, r) : 0;
}
static u32 shadow0(const float *e, float r)
{
    float b[24];
    float x0 = 1e30f, y0 = 1e30f, x1 = -1e30f, y1 = -1e30f, qn = 0.0f;
    u32 k, j, nb = 0, nz = 0;
    rtype = 4;
    if (!occ_valid || !(r > 0.0f && r < 1000.0f)) return 0;
    for (k = 0; k < 8; k++) {
        float a = (k & 1) ? r : -r, bb = (k & 2) ? r : -r, c = (k & 4) ? 4.0f * r : -0.5f * r, v[3], s[3];
        for (j = 0; j < 3; j++) b[3 * k + j] = e[0x34 / 4 + j] + a * e[0x10 / 4 + j] + bb * e[0x1C / 4 + j] + c * e[0x28 / 4 + j];
        view(b + 3 * k, v);
        if (v[2] < ZN) { nb += v[2] < 0.0f; nz++; continue; }
        proj(v, s);
        x0 = minf(x0, s[0]); x1 = maxf(x1, s[0]); y0 = minf(y0, s[1]); y1 = maxf(y1, s[1]); qn = maxf(qn, s[2]);
    }
    if (nb == 8) { occ_st.frust++; return 1; }        /* wholly behind the camera */
    if (nz) return 0;                                 /* crosses the near plane */
    return box_hidden(x0, y0, x1, y1, qn);
}

/* ------------------------------------------------------------------------------------
 * OBJECTS FRONT TO BACK: render_objects (0x5B760) draws the render list
 * 0x2D1FDC (u32 handles, two groups collected by 0x5A7B0: [0, n1) and [n1, n)) in
 * collection order. Each group is sorted by view depth of the bounding-sphere centre
 * (nearest surface first: z - r), so the GPU's early depth test rejects the hidden pixels
 * of objects behind other objects. Opaque pass only (Halo sorts transparents itself).
 * ------------------------------------------------------------------------------------ */
#ifdef DETCTR
float ea_key(const float *o, float z);              /* (ea_skin.c) */
#endif
static void sort_range(u32 *l, int n, float *key)
{
    int i, j;
    for (i = 1; i < n; i++) {
        u32 h = l[i]; float k = key[i];
        for (j = i - 1; j >= 0 && key[j] > k; j--) { l[j + 1] = l[j]; key[j + 1] = key[j]; }
        l[j + 1] = h; key[j + 1] = k;
    }
}
u32 occ_sorted, occ_v2_vis_live;
void occ_obj_sort(u32 n1)
{
    CV_SCOPE(CV_OBJ);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    float sort_key[256];              /* #1206 Slice D: a stack local (1 KB of BSS gone); the second group sorts in place at key + n1 */
    u32 *l = (u32 *)OBJ_LIST, tab;
    int n = OBJ_N, i;
    float p[3], f[3];
    if (n <= 1 || n > 256 || !OBJ_TAB) return;
    tab = *(const u32 *)(OBJ_TAB + 0x34);
    if (!tab) return;
    if (n1 > (u32)n) n1 = (u32)n;
    for (i = 0; i < 3; i++) { p[i] = CAM_POS[i]; f[i] = CAM_FWD[i]; }
    for (i = 0; i < n; i++) {
        const float *o = (const float *)(*(const u32 *)(tab + 8 + (l[i] & 0xFFFF) * 12));
        float z = 1e30f;
        if (o) {
            float r = o[0x5C / 4];
            z = (o[0x50 / 4] - p[0]) * f[0] + (o[0x54 / 4] - p[1]) * f[1] + (o[0x58 / 4] - p[2]) * f[2];
            if (r > 0.0f && r < 1000.0f) z -= r;
            if (!(z > -1e30f && z < 1e30f)) z = 1e30f;   /* NaN: last */
#ifdef DETCTR
            z = ea_key(o, z);                           /* (ea_skin 1 | 8): far bipeds back to front behind the rest */
#endif
        }
        sort_key[i] = z;
    }
    sort_range(l, (int)n1, sort_key);
    sort_range(l + n1, n - (int)n1, sort_key + n1);   /* second group: keys are positions n1.. */
    occ_sorted += (u32)n;
    if (occ_valid) {
        const hiz_v2_pyr_t *pyr = hiz_v2_cur_pyr();
        u32 vis_cnt = 0u;
        for (i = 0; i < n; i += 4) {
            hiz_v2_aabb4_t batch;
            u32 k, rem = (u32)(n - i) > 4u ? 4u : (u32)(n - i), mask;
            for (k = 0u; k < 4u; k++) {
                const float *o = (k < rem) ? (const float *)(*(const u32 *)(tab + 8u + (l[i + (int)k] & 0xFFFFu) * 12u)) : 0;
                batch.x0[k] = 0.0f; batch.y0[k] = 0.0f; batch.x1[k] = 63.0f; batch.y1[k] = 31.0f;
                batch.min_z[k] = 0u; batch.near_clip[k] = 1u;
                if (o) {
                    float r = o[0x5C / 4], v[3];
                    if (r > 0.0f && r < 1000.0f) {
                        view(o + 0x50 / 4, v);
                        if (v[2] + r < 0.0f) {
                            batch.x0[k] = 64.0f; batch.x1[k] = 64.0f; batch.min_z[k] = 0xFFFFu; batch.near_clip[k] = 0u;
                        } else if (v[2] - r >= ZN) {
                            float iz = 1.0f / v[2], ix = v[0] * iz, iy = v[1] * iz;
                            float izn = 1.0f / (v[2] - r), t = r * izn;
                            float qn = QK * izn * 1.02f + 2.0f;
                            if (qn < 65535.0f && qn >= 0.0f) {
                                batch.x0[k] = ((ix - t - tx0) * sxk - 1.0f) * 0.25f;
                                batch.x1[k] = ((ix + t - tx0) * sxk + 1.0f) * 0.25f;
                                batch.y0[k] = ((ty1 - iy - t) * syk - 1.0f) * (32.0f / 144.0f);
                                batch.y1[k] = ((ty1 - iy + t) * syk + 1.0f) * (32.0f / 144.0f);
                                batch.min_z[k] = (u16)(65535u - (u32)(int)qn);
                                batch.near_clip[k] = 0u;
                            }
                        }
                    }
                }
            }
            mask = hiz_v2_aabb_visible4(pyr, &batch);
            for (k = 0u; k < rem; k++) {
                u32 id = l[i + (int)k] & (HIZ_VIS_MAX_OBJS - 1u);
                hiz_v2_vis_set(id, (mask >> k) & 1u);
                vis_cnt += hiz_v2_vis_bit(id);
            }
        }
        occ_v2_vis_live = vis_cnt;
    }
}

/* TRANSPARENT LIST MEASUREMENT: Halo's sorted transparent entries (0x2E34B8,
 * 0xA0 each, drawn by 0x66510) carry only a reference point (+0x74, the sort key's point),
 * no extent. Count the entries whose point - with a guessed radius FX_R - is hidden. The
 * asm skips them only in the BACK+L3 experiment (not conservative: a big effect whose
 * centre is behind a wall can still show). */
#define FX_R 1.0f
#define FX_N 384
#define TR_BASE (*(const u32 *)0x2E34B8)
_Static_assert(FX_N * 4u * sizeof(float) <= HIZ_CACHE_PRIORS_OFF - HIZ_CACHE_FXS_OFF, "fxs fits occ_v2_cache");
static float (*fxs)[4];
static u16 fxs_stamp[FX_N];                       /* #1206 Slice D: u16 (window id & 0xFFFF; occ_fx_stamps_wrap zeroes them when the id wraps) */
static __attribute__((target("no-sse,no-mmx"))) void occ_fx_stamps_wrap(void) { u32 i; for (i = 0; i < FX_N; i++) fxs_stamp[i] = 0; }
static __attribute__((target("no-sse,no-mmx"))) void occ_objects_bind_fxs(void *p)
{
    if (!p) { fxs = 0; occ_fx_stamps_wrap(); return; }
    fxs = (float (*)[4])p;
}
u32 occ_fx(const u8 *e)
{
    CV_SCOPE(CV_FX);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    u32 h = 0, i, base = TR_BASE;
    T0D_EV(13);
    if (!e) return 0;
    occ_st.fxn++;
    if (*(const u32 *)(e + 0xC) == 0) occ_st.fxcb++;
#ifdef TELEM
    rtype_sph = 6;                                     /* the point + 1 test is measurement / the BACK+L3 experiment only: dev builds */
    h = occ_sphere((const float *)(e + 0x74), FX_R);
    occ_st.fxh += h;
#endif
    i = base && (u32)e >= base ? ((u32)e - base) / 0xA0u : FX_N;
    if (fxs && i < FX_N && fxs_stamp[i] && fxs_stamp[i] == (u16)occ_win_id && occ_valid) {   /* exact part sphere (unique window id) */
        rtype_sph = 7;
        h = occ_sphere(fxs[i], fxs[i][3]);
        rtype_sph = 3;
        occ_st.fxpart++;
        occ_st.fxcull += h;
        return h ? 2u : 0u;                            /* 2 = cull for real */
    }
    rtype_sph = 3;
    return h;                                          /* TELEM: 1 = hidden point (experiment only); release: 0 */
}

OCC_HOT_END
/* ------------------------------------------------------------------------------------
 * PER-PART CULLING. render_model 0xA26B0 builds one world matrix per model node
 * (local_d00: Halo real_matrix4x3 = scale, forward, left, up, translation; 0x34 B) and calls
 * 0xA2380 with ctx = { matrices*, node count (short), lighting copy (+8, 0x74 B) ..., object centre
 * (+0xAC, = 0x70110's [0x2E3520]+0xB4), radius (+0xB8) }. Each opaque part is drawn by 0x70110 with
 * part+0x44 (indices) / part+0x54 (vertices): part (0x68 B) +0x54 vertex type, +0x58 count,
 * +0x60 physical address of the vertex data. Type 5 = compressed model vertex (32 B):
 * position float3 @0 (bind pose, model space), node0 @28, node1 @29 (index * 3), node0
 * weight s16 @30. Per part, once: bind-space sphere + the set of nodes it uses. Per draw: that
 * sphere through every used node matrix -> a world sphere containing all of them (a blend of
 * two nodes lies between the two transformed points, so it is inside too). Parts that fail
 * any check (type, ranges, NaN, world sphere not inside the object's) are never culled.
 * ------------------------------------------------------------------------------------ */
/* #1206 Slice D: 32 B (a power of two: no imul 36 per probe). ok = bit 31 of vp; vp = the part's vertex data's physical address (bit 31 of the raw
 * value is an alias bit and is not part of the key). */
struct pinfo { const u8 *part; u32 vp; float c[3], r; u32 m0, m1; };
#define PI_OK(e) ((e)->vp >> 31)
typedef char pinfo_size_check[(sizeof(struct pinfo) == 32) ? 1 : -1];
#ifdef TELEM
static u32 occ_pc_live;                /* slots claimed since the last apply (occ_hwm_pc) */
#endif
struct pinfo *occ_pcache;              /* #1206 Slice 3/D: occ_pcache contract (16/16/64 KB, Z_LRU; 22k-frame b30 peak: 253/512) */
u32 occ_pc_bits = 9u;
static mem_handle_t occ_h_pcache;
static u32 occ_pc_bytes;
#define pcache occ_pcache
static void occ_pcache_apply(void)
{
    u32 n = occ_h_pcache.granted_bytes / (u32)sizeof(struct pinfo);
    occ_pc_bits = n >= 2048u ? 11u : (n >= 1024u ? 10u : (n >= 512u ? 9u : 8u));
    occ_pc_bytes = occ_h_pcache.granted_bytes;
    occ_pcache = (struct pinfo *)(uintptr_t)occ_h_pcache.base_addr;
#ifdef TELEM
    occ_pc_live = 0;
#endif
    memset(occ_pcache, 0, sizeof(struct pinfo) << occ_pc_bits);
}
MEM_CLIENT_CHECK(MEM_PROFILE_CONTINUOUS, MEM_LIFE_MAP, 16u << 10, 16u << 10, 64u << 10, 0u, MEM_FLAG_BACK_Z_LRU | 100u, 0u, PQ_CULL_PC_MISS);

static void occ_pcache_rebind(void *base, uint32_t granted, void *ctx)
{
    (void)ctx;
    if (!base || !granted) { occ_pcache = 0; occ_pc_bytes = 0; return; }
    occ_pcache_apply();
}
static __attribute__((unused)) void occ_objects_mem_release(void)
{
    mem_release(&occ_h_pcache);
    occ_pcache = 0;
}
static void occ_objects_mem_init(void)
{
    if (!occ_pcache) {
        static const mem_client_desc_t d = {
            .contract = {
                .req = { 0xC107u, 64u, 16u << 10, 16u << 10, 64u << 10, MEM_FLAG_BACK_Z_LRU | 100u, (u8)MEM_LIFE_MAP, (u8)MEM_CLASS_CPU, (u8)MEM_OOM_DEGRADE, 0 },
                .step_bytes = 0u, .profile = (u8)MEM_PROFILE_CONTINUOUS, .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0
            },
            .fixed_hdr_bytes = 0u, .elem_bytes = 1u, .grow_quantum = 8u << 10, .disk_max_bytes = 64u << 10,
            .on_rebind = occ_pcache_rebind, .ctx = 0, .client_id = 0xC107u,
            .pf_stage = PQ_CULL_PC_MISS, .domain = GOV_DOM_CPU_CACHE, .base_prio = 100u, .reserved = { 0, 0, 0 }
        };
        (void)mem_bind_client(&occ_h_pcache, &d);
    } else (void)mem_need(&occ_h_pcache, occ_pc_bytes);
}
OCC_HOT_BEGIN                              /* #1206 Slice D: per-part tests at -O2 (also strength-reduces the u8 / 3 and % 3 node-index divides) */
static struct pinfo *part_info(const u8 *part, u32 nn)
{
    u32 mask = (1u << occ_pc_bits) - 1u, k = ((u32)part >> 3) * 2654435761u >> (32u - occ_pc_bits), m;
    struct pinfo *e = 0;
    u32 vb = *(const u32 *)(part + 0x64), vphys;   /* the D3D vertex buffer (+0x60 is a
                                                       map-file offset, not loaded memory: crash) */
    if (vb < 0x80000000u) return 0;
    vphys = *(const u32 *)(vb + 4);                  /* Data: physical address, as the BSP buffers */
    for (m = 0; m < 8; m++, k = (k + 1) & mask) {
        if (pcache[k].part == part && ((pcache[k].vp ^ vphys) & 0x7FFFFFFFu) == 0) return &pcache[k];
        if (!pcache[k].part) {
            e = &pcache[k];
#ifdef TELEM
            if (++occ_pc_live > occ_hwm_pc) occ_hwm_pc = occ_pc_live;
#endif
            break;
        }
    }
    if (!e) e = &pcache[k];                               /* full: overwrite the last probed */
    e->part = part; e->vp = vphys & 0x7FFFFFFFu; e->m0 = e->m1 = 0;
    {
        u32 mt0 = PF_T0(CULL_PC_MISS);
        u32 type = *(const u32 *)(part + 0x54), n = *(const u32 *)(part + 0x58), i;
        const u8 *v;
        float lo[3] = { 1e30f, 1e30f, 1e30f }, hi[3] = { -1e30f, -1e30f, -1e30f }, r2 = 0.0f;
        if (type != 5 || n == 0 || n > 65535 || (vphys & 0x7FFFFFFFu) >= 0x08000000u || vphys == 0 || nn == 0 || nn > 64) { PF_T1(CULL_PC_MISS, mt0); return e; }
        v = (const u8 *)(vphys | 0x80000000u);   /* (as occ_vbdesc) */
        for (i = 0; i < n; i++, v += 32) {
            const float *p = (const float *)v;
            u32 a = v[28], b = v[29], j;
            for (j = 0; j < 3; j++) {
                if (!(p[j] > -1000.0f && p[j] < 1000.0f)) { PF_T1(CULL_PC_MISS, mt0); return e; }
                if (p[j] < lo[j]) lo[j] = p[j];
                if (p[j] > hi[j]) hi[j] = p[j];
            }
            if (a % 3 || a / 3 >= nn) { PF_T1(CULL_PC_MISS, mt0); return e; }
            a /= 3; if (a < 32) e->m0 |= 1u << a; else e->m1 |= 1u << (a - 32);
            if (b < 0x80) {                                   /* (signed: -3 = no second node; BAD) */
                if (b % 3 || b / 3 >= nn) { PF_T1(CULL_PC_MISS, mt0); return e; }
                b /= 3; if (b < 32) e->m0 |= 1u << b; else e->m1 |= 1u << (b - 32);
            }
        }
        for (i = 0; i < 3; i++) e->c[i] = 0.5f * (lo[i] + hi[i]);
        v = (const u8 *)(vphys | 0x80000000u);   /* (as occ_vbdesc) */
        for (i = 0; i < n; i++, v += 32) {
            const float *p = (const float *)v;
            float dx = p[0] - e->c[0], dy = p[1] - e->c[1], dz = p[2] - e->c[2], d2 = dx * dx + dy * dy + dz * dz;
            if (d2 > r2) r2 = d2;
        }
        /* one sqrtss (was a 30-step Newton loop, ~30 divss): this runs inside occ_part's xmm save (D-arch-31) */
        e->r = sse_sqrt(r2) * 1.001f + 0.001f;
        e->vp |= 0x80000000u;                                /* ok */
        PF_T1(CULL_PC_MISS, mt0);
    }
    return e;
}

s32 occ_pdbg[8];
u32 occ_pdbg_n;
static u32 ps_mode;
static float ps_c[3], ps_r;
static u32 part0(const u32 *ctx, const u8 *part);
u32 occ_part(const u32 *ctx, const u8 *part)
{
    CV_SCOPE(CV_PART);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    S291_SCOPE(S9_CVP);                /* #291 S0 */
    u32 h;
    T0D_EV(11);
    if (!occ_valid || !ctx || !part || !occ_pcache) return 0;
    if (!ps_mode) {                                       /* part of this object visible recently */
        u32 k = vt_key(2, (u32)part, fbits(((const float *)ctx)[0xAC / 4]) ^ (fbits(((const float *)ctx)[0xB0 / 4]) << 7));
        if (vt_recent(k)) { occ_st.ptest++; return 0; }
#ifdef TELEM
        {   u32 t_ = T0D_UPON ? rdtsc32() : 0, f_ = occ_st.frust;   /* M4b upside */
            h = part0(ctx, part);
            if (t_) t0d_test(1, t_, f_, h == 1); }
#else
        h = part0(ctx, part);
#endif
        vt_mark(k, h != 0);
        return h;
    }
    return part0(ctx, part);
}
static u32 part0(const u32 *ctx, const u8 *part)
{
    struct pinfo *e;
    const float *mats, *oc;
    float lo[3] = { 1e30f, 1e30f, 1e30f }, hi[3] = { -1e30f, -1e30f, -1e30f }, c[3], r = 0.0f, orad, d2, t;
    u32 nn, i, j, h;
    mats = (const float *)ctx[0];
    nn = (u32)(int)*(const short *)(ctx + 1);
    if (!mats || nn == 0 || nn > 64) return 0;
    if (!ps_mode) occ_st.ptest++;
    e = part_info(part, nn);
    if (!e || !PI_OK(e)) { occ_st.pbad++; return 0; }
    {   /* each used node's sphere (centre wc[k], radius wr[k]); merged sphere = centre of
         * the centres' box, radius = max distance + own radius (exact for one node; took the
         * box of the spheres -> sqrt(3) too big, many parts failed the sanity check) */
        float wc[64][3], wr[64];
        u32 k = 0, q, mm;
        for (mm = e->m0; mm; mm &= mm - 1u) {               /* #1206 Slice D: only the set node bits, ascending (as the 0..nn-1 scan found them) */
            const float *M;
            float sc;
            i = (u32)__builtin_ctz(mm);
            if (i >= nn) break;
            M = mats + 13 * i;
            sc = M[0];
            if (!(sc > 0.0f && sc < 100.0f)) { occ_st.pbad++; occ_st.pbadm++; return 0; }
            for (j = 0; j < 3; j++) {
                wc[k][j] = M[10 + j] + sc * (M[1 + j] * e->c[0] + M[4 + j] * e->c[1] + M[7 + j] * e->c[2]);
                if (wc[k][j] < lo[j]) lo[j] = wc[k][j];
                if (wc[k][j] > hi[j]) hi[j] = wc[k][j];
            }
            wr[k] = e->r * sc * 1.01f;                    /* (axes unit length; small slack) */
            k++;
        }
        for (mm = e->m1; mm; mm &= mm - 1u) {
            const float *M;
            float sc;
            i = 32u + (u32)__builtin_ctz(mm);
            if (i >= nn) break;
            M = mats + 13 * i;
            sc = M[0];
            if (!(sc > 0.0f && sc < 100.0f)) { occ_st.pbad++; occ_st.pbadm++; return 0; }
            for (j = 0; j < 3; j++) {
                wc[k][j] = M[10 + j] + sc * (M[1 + j] * e->c[0] + M[4 + j] * e->c[1] + M[7 + j] * e->c[2]);
                if (wc[k][j] < lo[j]) lo[j] = wc[k][j];
                if (wc[k][j] > hi[j]) hi[j] = wc[k][j];
            }
            wr[k] = e->r * sc * 1.01f;
            k++;
        }
        if (!k) { occ_st.pbad++; return 0; }
        if (k == 1u) {                                    /* one node (rigid part): its sphere is the merged sphere (no box average, no occ_node_r(0)) */
            c[0] = wc[0][0]; c[1] = wc[0][1]; c[2] = wc[0][2]; r = wr[0];
        } else {
        for (j = 0; j < 3; j++) c[j] = 0.5f * (lo[j] + hi[j]);
        {   u32 s9t = S291_T0();                          /* #291 S0: the Newton sqrt loop alone (S1's saving) */
        for (q = 0; q < k; q++) {
            float dx = wc[q][0] - c[0], dy = wc[q][1] - c[1], dz = wc[q][2] - c[2], d = dx * dx + dy * dy + dz * dz, x;
            /* #292 S1: occ_node_r (helpers.h) */
            x = occ_node_r(d);
            if (x + wr[q] > r) r = x + wr[q];
        }
        S291_T1(S9_CVSQ, s9t); S291_XADD(S9X_CVSQN, k); }
        }
    }
    /* sanity: inside the object's own bounding sphere (+ slack) */
    oc = (const float *)(ctx + 0xAC / 4);                /* centre +0xAC, radius +0xB8 (ctx+8 */
    orad = *(const float *)(ctx + 0xB8 / 4);              /* is the lighting copy: BAD = all) */
    if (!(orad > 0.0f && orad < 1000.0f)) { occ_st.pbad++; return 0; }
    d2 = (c[0] - oc[0]) * (c[0] - oc[0]) + (c[1] - oc[1]) * (c[1] - oc[1]) + (c[2] - oc[2]) * (c[2] - oc[2]);
    t = orad * 1.5f + 0.5f;                               /* (catches garbage matrices, not real overlap) */
    if (d2 > t * t || r > orad * 2.0f + 0.5f) {                            /* (not sticky) */
        if (!occ_pdbg_n++) {                              /* first failure per frame -> overlay */
            occ_pdbg[0] = (s32)(c[0] * 100.0f); occ_pdbg[1] = (s32)(c[1] * 100.0f); occ_pdbg[2] = (s32)(c[2] * 100.0f); occ_pdbg[3] = (s32)(r * 100.0f);
            occ_pdbg[4] = (s32)(oc[0] * 100.0f); occ_pdbg[5] = (s32)(oc[1] * 100.0f); occ_pdbg[6] = (s32)(oc[2] * 100.0f); occ_pdbg[7] = (s32)(orad * 100.0f);
        }
        occ_st.pbad++; occ_st.pbads++; return 0;
    }
    if (ps_mode) { ps_c[0] = c[0]; ps_c[1] = c[1]; ps_c[2] = c[2]; ps_r = r; return 2; }
    rtype_sph = 5; h = occ_sphere(c, r); rtype_sph = 3;
    occ_st.pocc += h;
    return h;
}

/* ------------------------------------------------------------------------------------
 * TRANSPARENT MODEL PARTS. render_model_parts queues a model's transparent parts
 * (shields, glass, plasma, energy effects on models) into the sorted transparent list with
 * 0x6EFC0 (CALL @0xA2509); the entry itself has no extent. At that call the node matrices and
 * the part are known, so the part's world sphere (as per-part culling) is stored for the entry
 * (index = (entry - [0x2E34B8]) / 0xA0, window stamp); when TR1/TR2 draw the entry (fx_wrap),
 * a hidden sphere skips it. Entries without a stored sphere (other effects) are not culled.
 * ------------------------------------------------------------------------------------ */
void occ_fx_submit(const u32 *ctx, const u8 *partp44, u32 entry)
{
    CV_SCOPE(CV_FX);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    u32 i, base = TR_BASE;
    if (!occ_valid || !entry || !base || entry < base || !fxs) return;
    i = (entry - base) / 0xA0u;
    if (i >= FX_N || base + i * 0xA0u != entry) return;
    fxs_stamp[i] = 0;
    if (!ctx || (u32)partp44 < 0x80000044u) return;
    ps_mode = 1;
    if (occ_part(ctx, partp44 - 0x44) == 2) {
        fxs[i][0] = ps_c[0]; fxs[i][1] = ps_c[1]; fxs[i][2] = ps_c[2]; fxs[i][3] = ps_r * 1.2f + 0.1f;   /* (shields: shell pushed out in the vertex shader) */
        fxs_stamp[i] = (u16)occ_win_id;
        occ_st.fxsub++;
    }
    ps_mode = 0;
}
OCC_HOT_END
