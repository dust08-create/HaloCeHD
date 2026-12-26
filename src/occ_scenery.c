/* occ_scenery.c - scenery occluder cache + raster, debug dump header, decals, particles.
 * Part of the C module: #included by src/occ.c (one translation unit; the shared types, globals and
 * helpers are declared there and in the files included before this one). */
#include "helpers.h"
/* ------------------------------------------------------------------------------------
 * SCENERY OCCLUDERS. Big rocks / structures on outdoor maps are scenery
 * OBJECTS (datum +0x64 type 6), not level geometry, so the BSP-only buffer saw straight through
 * them. Static scenery does not move, so its world-space triangles are cached once, from the
 * parts render_objects actually drew (same LOD), and rasterized with the level occluders on
 * later frames:
 *   - only opaque, non-alpha-tested parts (model shader type 4: flags +0x28 bit 2 'not alpha
 *     tested' set, bit 3 decal clear; environment shader type 3: bit 0 clear), rigid vertices
 *     (one node), objects with radius >= SC_MINR;
 *   - an entry is used only if the object was DRAWN the previous frame (passed Halo's own PVS /
 *     LOD-size checks and our culling) and its datum still holds the same type + sphere;
 *   - the set of parts drawn is the signature: an LOD change rebuilds the cache (next frame);
 *   - nearest first, at most SC_BUDGET triangles a frame.
 * ------------------------------------------------------------------------------------ */
#define SC_N 64
#define SC_MINR 0.5f                       /* (b30 boulders are 0.76-1.19) */
/* #1206 Slice 3: occ_sctri (64/240/384 KB Z_LRU) holds ONLY indices (40%) + world verts (60%);
 * per-object raster/build scratch lives in occ_sc_scr (16/48/64 KB MEM_LIFE_FRAME ARENA; SC_OVMAX <= 2048 at 48 KB). */
enum { SC_ST_EMPTY = 0, SC_ST_RAM = 1, SC_ST_ON_DISK = 2, SC_ST_IN_FLIGHT = 3, SC_ST_BAD = 4 };
#define SC_TRIMAX sc_trimax
#define SC_VMAX   sc_vmax
#define SC_OVMAX  sc_ovmax
#define SC_IDX    ((u16 *)occ_sctri)
#define SC_VERT   ((float *)((u8 *)occ_sctri + sc_vert_off))
#define SC_SCR    occ_sc_scr
#define SC_BUDGET 6000u
#define SC_MINPX 4.0f                     /* scenery whose sphere is < 4 texels radius on screen: not an occluder */
struct scen { const float *datum; float sph[4]; u32 sig, sig_pend, drawn; u16 tri0, ntri, v0, nv; u8 need, state; };
/* GCC pads every array of 32 B or more to 32 B on x86 unless an alignment is stated (as ui_opts.c): the arrays below ask for
 * their element alignment only; none of them is touched by an aligned SSE load or store. */
static struct scen sc[SC_N] __attribute__((aligned(4)));
#define DBG(i) ((void)0)                   /* Diagnostics compile to no-ops. */
float *occ_sctri;                          /* occ_sctri contract (64/240/384 KB, Z_LRU) */
float *occ_sc_scr;                         /* occ_sctri_scr contract (16/48/64 KB, MEM_LIFE_FRAME ARENA) */
static u32 sc_trimax, sc_vmax, sc_vert_off, sc_ovmax, sc_tri_bytes, sc_scr_peak;
static u32 sc_used, sv_used;               /* triangles / vertices allocated in the pool */
u32 sc_lru_evicts, sc_lru_compacts;        /* RAM LRU stats */
static mem_handle_t sc_h_tri, sc_h_scr, sc_h_dch;
static struct scen *sc_cur;                /* object being drawn (render_objects) */
static u32 sc_cur_sig, sc_cur_build, sc_cur_tri0, sc_cur_n, sc_cur_ok, sc_cur_v0, sc_cur_nv;
/* build: part vertex index -> object vertex, open hash of (key << 16 | value), ~0 = empty;
 * lives in occ_sc_scr (16 KB; fits even at min_kb=16 KB) */
#define SH_N 4096u
#define SH_MAP ((u32 *)SC_SCR)
static u32 sh_cnt;
static void sh_clear(void) { u32 i, *m = SH_MAP; for (i = 0; i < SH_N; i++) m[i] = 0xFFFFFFFFu; sh_cnt = 0; }

static int sc_same(const struct scen *e, const float *d);
static void dch_shrink_poll(void);
static void sc_calc_layout(u32 bytes, u32 *out_tmax, u32 *out_voff, u32 *out_vmax)
{
    u32 tmax = ((bytes * 2u) / 5u) / 6u;
    u32 voff = (tmax * 6u + 15u) & ~15u;
    u32 vmax = bytes > voff ? (bytes - voff) / 12u : 0u;
    if (tmax > 65535u) tmax = 65535u;
    if (vmax > 65535u) vmax = 65535u;
    *out_tmax = tmax; *out_voff = voff; *out_vmax = vmax;
}
/* RAM LRU eviction + in-place compaction (#1206 Slice 3): evicts oldest-drawn cold scenery first
 * instead of wiping all 64 slots; keeps surviving entries monotonic in (tri0, v0) for downward-safe copy. */
static void sc_lru_compact(u32 target_tri, u32 target_vert, u32 new_voff)
{
    u32 i, j, m = 0, ltri = 0, lvert = 0, nt = 0, nv = 0, mt0;
    u8 ord[SC_N];
    if (!occ_sctri) return;
    mt0 = PF_T0(CULL_SC_MISS);
    for (i = 0; i < SC_N; i++) {
        struct scen *e = &sc[i];
        if (!e->datum || !e->ntri || e->need || !sc_same(e, e->datum) || ((((const u8 *)e->datum)[0x64]) & 0x1F) != 6) {
            if (e->ntri) { e->ntri = 0; e->nv = 0; e->state = SC_ST_EMPTY; if (e->datum) e->need = 1; }
            continue;
        }
        ltri += e->ntri; lvert += e->nv;
    }
    while (ltri > target_tri || lvert > target_vert) {
        u32 best = SC_N, ot = 0xFFFFFFFFu;
        for (i = 0; i < SC_N; i++) {
            if (&sc[i] == sc_cur || !sc[i].ntri) continue;
            if (sc[i].drawn < ot) { ot = sc[i].drawn; best = i; }
        }
        if (best >= SC_N) break;
        ltri -= sc[best].ntri; lvert -= sc[best].nv;
        sc[best].ntri = 0; sc[best].nv = 0; sc[best].need = 1; sc[best].state = SC_ST_EMPTY;
        sc_lru_evicts++;
    }
    for (i = 0; i < SC_N; i++) if (sc[i].ntri) ord[m++] = (u8)i;
    for (i = 1; i < m; i++) {
        u8 k = ord[i]; int p = (int)i - 1;
        while (p >= 0 && sc[ord[p]].tri0 > sc[k].tri0) { ord[p + 1] = ord[p]; p--; }
        ord[p + 1] = k;
    }
    {
        u16 *idx_base = SC_IDX;
        float *v_src = SC_VERT;
        float *v_dst = (float *)((u8 *)occ_sctri + new_voff);
        for (i = 0; i < m; i++) {
            struct scen *e = &sc[ord[i]];
            if (e->tri0 != nt) {
                u16 *d = idx_base + 3u * nt; const u16 *s = idx_base + 3u * e->tri0;
                for (j = 0; j < 3u * e->ntri; j++) d[j] = s[j];
                e->tri0 = (u16)nt;
            }
            if (v_dst + 3u * nv != v_src + 3u * e->v0) {
                float *d = v_dst + 3u * nv; const float *s = v_src + 3u * e->v0;
                for (j = 0; j < 3u * e->nv; j++) d[j] = s[j];
            }
            e->v0 = (u16)nv;
            nt += e->ntri; nv += e->nv;
        }
    }
    sc_vert_off = new_voff;
    sc_used = nt; sv_used = nv;
    sc_lru_compacts++;
    PF_T1(CULL_SC_MISS, mt0);
}
static void occ_scenery_arena_end(void)
{
    occ_sc_scr = 0; sc_ovmax = 0;
    mem_release(&sc_h_scr);
}
static __attribute__((unused)) void occ_scenery_mem_release(void)
{
    mem_release(&sc_h_tri);
    mem_release(&sc_h_scr);
    mem_release(&sc_h_dch);
    occ_sctri = 0; occ_sc_scr = 0; sc_trimax = 0; sc_vmax = 0; sc_ovmax = 0; sc_used = 0; sv_used = 0;
}
static void occ_scenery_mem_init(void)
{
    dch_shrink_poll();                  /* #1206 Slice D: the decal box cache follows a pending shrink (defined with the decals) */
    if (sc_h_tri.id && mem_pending_shrink(&sc_h_tri)) {
        u32 want = mem_pending_shrink(&sc_h_tri), nt, nvoff, nv;
        sc_calc_layout(want, &nt, &nvoff, &nv);
        sc_lru_compact(nt, nv, nvoff);
        if (mem_ack_shrink(&sc_h_tri, (u16)MEM_REPORT_NONE) == (u32)MEM_ST_DEGRADED) {
            sc_calc_layout(sc_h_tri.granted_bytes, &sc_trimax, &sc_vert_off, &sc_vmax);
            sc_tri_bytes = sc_h_tri.granted_bytes;
        }
    }
    if (occ_sctri && ((u32)(uintptr_t)occ_sctri != sc_h_tri.base_addr || sc_tri_bytes != sc_h_tri.granted_bytes)) {
        u32 i;
        occ_sctri = (float *)(uintptr_t)sc_h_tri.base_addr;
        sc_tri_bytes = sc_h_tri.granted_bytes;
        sc_calc_layout(sc_tri_bytes, &sc_trimax, &sc_vert_off, &sc_vmax);
        for (i = 0; i < SC_N; i++) { sc[i].ntri = 0; sc[i].nv = 0; sc[i].state = SC_ST_EMPTY; if (sc[i].datum) sc[i].need = 1; }
        sc_used = 0; sv_used = 0;
    }
    if (!occ_sctri) {
        mem_contract_t c = {
            .req = { 0xC104u, 64u, 64u << 10, 240u << 10, 384u << 10, MEM_FLAG_BACK_Z_LRU | 115u, (u8)MEM_LIFE_MAP, (u8)MEM_CLASS_CPU, (u8)MEM_OOM_DEGRADE, 0 },
            .step_bytes = 0u, .profile = (u8)MEM_PROFILE_CONTINUOUS, .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0
        };
        if (mem_acquire(&c, &sc_h_tri) <= (u32)MEM_ST_DEGRADED && sc_h_tri.base_addr) {
            occ_sctri = (float *)(uintptr_t)sc_h_tri.base_addr;
            sc_tri_bytes = sc_h_tri.granted_bytes;
            sc_calc_layout(sc_tri_bytes, &sc_trimax, &sc_vert_off, &sc_vmax);
            sc_used = 0; sv_used = 0;
            gov_cache_register(&sc_h_tri, 0xC104u, GOV_DOM_CPU_CACHE, 115u,
                               64u << 10, 384u << 10, 32u << 10, PQ_CULL_SC_MISS);
        }
    }
    /* occ_sc_scr (frame scratch) is NOT acquired here any more (#1206 Slice C): sc_scr_ensure() takes it lazily, only on a cache-build miss or a CPU raster */
}
/* #1206 Slice C: lazy per-frame scratch (16/48/64 KB MEM_LIFE_FRAME ARENA, same contract as before). Steady-state GPU frames (0 misses, raster skipped) never call it = 0 B. */
static void sc_scr_ensure(void)
{
    mem_contract_t c = {
        .req = { 0xC103u, 64u, 16u << 10, 48u << 10, 64u << 10, 0u, (u8)MEM_LIFE_FRAME, (u8)MEM_CLASS_ARENA, (u8)MEM_OOM_DEGRADE, 0 },
        .step_bytes = 0u, .profile = (u8)MEM_PROFILE_ARENA, .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0
    };
    if (occ_sc_scr) return;
    if (mem_acquire(&c, &sc_h_scr) <= (u32)MEM_ST_DEGRADED && sc_h_scr.base_addr) {
        occ_sc_scr = (float *)(uintptr_t)sc_h_scr.base_addr;
        sc_ovmax = sc_h_scr.granted_bytes / 24u;
    }
}

static int sc_same(const struct scen *e, const float *d)
{
    return e->datum == d && e->sph[0] == d[0x50 / 4] && e->sph[1] == d[0x54 / 4] && e->sph[2] == d[0x58 / 4] && e->sph[3] == d[0x5C / 4];
}

/* is a model shader (soso, type 4) really opaque? Its flags +0x28 bit 2 'not alpha
 * tested' is clear on nearly every scenery shader (rocks, crates), so the base map (ref +0xA4,
 * tag id +0xB0 -> tag array [0x39CE24] entry 0x20: +0x10 name, +0x14 data -> bitm +0x60/+0x64
 * element 0x30: format u16 +0xC) decides: Y8 / R5G6B5 / X8R8G8B8 = no alpha; DXT1 ('color-key
 * transparency') = opaque, EXCEPT the bitmaps an offline scan of every retail map found with
 * transparent DXT1 texels in scenery models: pelican_bay (Pelican bay / floor / cargo net, also
 * the crashed-Pelican scenery), halo_closeup (cinematic planet), marine helmet hud; anything
 * else (DXT3 / DXT5 = foliage, A8R8G8B8 ...) = not an occluder. (-55 read the pixels from
 * the texture cache: never resident by that path on hardware.) Cached per shader. */
#define G_TAGS (*(const u32 *)0x39CE24)
static const u8 *so_sh[128] __attribute__((aligned(4)));
static u8 so_res[128] __attribute__((aligned(1)));
static int has_sub(const char *s, const char *sub)
{
    u32 i, j;
    if ((u32)s < 0x80000000u) return 0;
    for (i = 0; s[i] && i < 256; i++) {
        for (j = 0; sub[j] && s[i + j] == sub[j]; j++) ;
        if (!sub[j]) return 1;
    }
    return 0;
}
u32 so_dbgfmt;
static u32 so_gen = 0xFFFFFFFFu;               /* #1206 Slice D: pbc_mapgen the shader cache belongs to (a map change reuses shader addresses) */
extern u32 pbc_mapgen;
static int shader_opaque(const u8 *sh)
{
    u32 k = ((u32)sh >> 4) & 127, m, id, te, bt, el, fmt, r = 0;
    const char *nm;
    if (so_gen != pbc_mapgen) { for (m = 0; m < 128; m++) so_sh[m] = 0; so_gen = pbc_mapgen; }
    for (m = 0; m < 128; m++, k = (k + 1) & 127) {
        if (so_sh[k] == sh) return so_res[k];
        if (!so_sh[k]) break;
    }
    if (sh[0x28] & 4) { r = 1; goto done; }                               /* not alpha tested */
    id = *(const u32 *)(sh + 0xB0);
    if (id == 0xFFFFFFFFu || !G_TAGS) { DBG(28); goto done; }
    te = G_TAGS + (id & 0xFFFF) * 0x20;
    bt = *(const u32 *)(te + 0x14);
    if (bt < 0x80000000u || *(const u32 *)(bt + 0x60) == 0) { DBG(28); goto done; }
    el = *(const u32 *)(bt + 0x64);
    if (el < 0x80000000u) { DBG(28); goto done; }
    fmt = *(const u16 *)(el + 0xC);
    so_dbgfmt = fmt;
    if (fmt == 1 || fmt == 6 || fmt == 10) { r = 1; goto done; }
    if (fmt != 14) { DBG(29); goto done; }
    nm = (const char *)*(const u32 *)(te + 0x10);
    if (has_sub(nm, "pelican_bay") || has_sub(nm, "halo_closeup") || has_sub(nm, "hud")) { DBG(31); goto done; }
    r = 1;
done:
    so_sh[k] = sh; so_res[k] = (u8)r;
    return r;
}

/* obj_draw: an object of the render list is about to be drawn */
const float *g_sem_datum;                     /* skip log (telem): the object whose parts follow */
void occ_scen_begin(const float *datum)
{
    CV_SCOPE(CV_SCREC);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    u32 i, freei = SC_N, oldest = 0, ot = 0xFFFFFFFFu;
    g_sem_datum = datum;
    sc_cur = 0;
    DBG(0);
    if (!datum || !occ_sctri) { DBG(1); return; }
    if ((((const u8 *)datum)[0x64] & 0x1F) != 6) { DBG(2); return; }  /* scenery only */
    if (!(datum[0x5C / 4] >= SC_MINR && datum[0x5C / 4] < 1000.0f)) { DBG(3); return; }
    DBG(4);
    for (i = 0; i < SC_N; i++) {
        if (sc[i].datum == datum) {
            if (sc_same(&sc[i], datum)) { sc_cur = &sc[i]; break; }
            sc[i].datum = 0; sc[i].ntri = 0;                           /* moved / reused */
        }
        if (!sc[i].datum && freei == SC_N) freei = i;
        if (sc[i].datum && sc[i].drawn < ot) { ot = sc[i].drawn; oldest = i; }
    }
    if (!sc_cur) {
        i = freei < SC_N ? freei : oldest;
        sc_cur = &sc[i];
        sc_cur->datum = datum; sc_cur->sph[0] = datum[0x50 / 4]; sc_cur->sph[1] = datum[0x54 / 4];
        sc_cur->sph[2] = datum[0x58 / 4]; sc_cur->sph[3] = datum[0x5C / 4];
        sc_cur->sig = 0; sc_cur->need = 1; sc_cur->sig_pend = 0; sc_cur->ntri = 0;
    }
    sc_cur_sig = 0; sc_cur_n = 0; sc_cur_ok = 1;
    if (sc_cur->need == 2) { sc_cur = 0; return; }                      /* (not usable: non-rigid etc.) */
    sc_cur_build = sc_cur->need == 1 && sc_cur->sig_pend != 0;          /* signature known: build now */
    if (sc_cur_build) { sc_scr_ensure(); if (!occ_sc_scr) sc_cur_build = 0; }   /* #1206 Slice C: scratch only on an actual cache miss */
    if (sc_cur_build) {
        u32 tri_guard = SC_TRIMAX > 2048u ? SC_TRIMAX - 2048u : 0u;
        u32 v_guard = SC_VMAX > SC_OVMAX ? SC_VMAX - SC_OVMAX : 0u;
        if (sc_used > tri_guard || sv_used > v_guard) {                 /* #1206 Slice 3: RAM LRU compact instead of full wipe */
#ifdef TELEM
            occ_hwm[13]++;
#endif
            sc_lru_compact((SC_TRIMAX * 5u) >> 3, (SC_VMAX * 5u) >> 3, sc_vert_off);
        }
        sc_cur_tri0 = sc_used; sc_cur_v0 = sv_used; sc_cur_nv = 0;
    }
}

extern u8 g_seam_on;
void seam_rec_part(const u32 *ctx, const u8 *part, const u8 *shader);

#ifdef DETCTR
u32 ea_sel(const u32 *ctx);                         /* (ea_skin.c) */
#endif
/* part_wrap: one opaque part of the current object (ctx = render_model's, shader = arg 1) */
void occ_scen_part(const u32 *ctx, const u8 *part, const u8 *shader)
{
    const float *mats, *oc;
    u32 nn, prim, ni, n, i, vb, vphys, ib;
    const u16 *ix;
    const u8 *vd;
    short st;
    u8 fl;
#ifdef DETCTR
    if (ea_sel(ctx) != 2u)                          /* (ea_skin.c; sets ea_cur for part_wrap): 2 = a wrapped far biped part, no GEAA record */
#endif
    if (g_seam_on) seam_rec_part(ctx, part, shader); /* before scenery-only / sphere / culler filters */
    CV_SCOPE(CV_SCREC);                 /* Charge recording to the model-record CPU meter, independently of the
 * culler's scenery rasterization. */
    if (!sc_cur || !ctx || !part || !shader) return;
    DBG(5);
    oc = (const float *)(ctx + 0xAC / 4);                 /* (attachments are drawn with their own ctx) */
    if (oc[0] != sc_cur->datum[0x50 / 4] || oc[1] != sc_cur->datum[0x54 / 4] || oc[2] != sc_cur->datum[0x58 / 4]) { DBG(6); return; }
    st = *(const short *)(shader + 0x24); fl = shader[0x28];
    if (st == 3) { if (fl & 1) { DBG(7); return; } }        /* environment shader: alpha tested */
    else if (st != 4 || (fl & 8)) { DBG(7); return; }
    else if (!shader_opaque(shader)) { DBG(8); return; }
    DBG(9);
    sc_cur_sig = sc_cur_sig * 31u + (u32)part;
    if (!sc_cur_build) return;
    DBG(10);
    mats = (const float *)ctx[0];
    nn = (u32)(int)*(const short *)(ctx + 1);
    prim = (u32)*(const short *)(part + 0x44);
    ni = *(const u32 *)(part + 0x48);
    ib = *(const u32 *)(part + 0x50);
    vb = *(const u32 *)(part + 0x64);
    n = *(const u32 *)(part + 0x58);
    if (!mats || nn == 0 || nn > 64 || prim > 1 || ni == 0 || ni > 20000 || ib < 0x80000000u || vb < 0x80000000u || *(const u32 *)(part + 0x54) != 5) { sc_cur_ok = 0; return; }
    ix = (const u16 *)*(const u32 *)(ib + 4);
    vphys = *(const u32 *)(vb + 4);
    if ((u32)ix < 0x80000000u || !vphys || (vphys & 0x7FFFFFFFu) >= 0x08000000u) { sc_cur_ok = 0; return; }
    vd = (const u8 *)(vphys | 0x80000000u);
    sh_clear();                                                     /* new part: empty map */
    {
        u32 cnt = prim ? ni + 2 : ni * 3, t, mt0 = PF_T0(CULL_SC_MISS);
        for (t = 0; t + 2 < cnt; t += prim ? 1 : 3) {
            u16 a = ix[t], b = ix[t + 1], c = ix[t + 2], ov[3];
            u32 k, j;
            u16 *o;
            const float *w[3];
            if (a == b || b == c || a == c) continue;             /* strip restarts */
            if (prim && (t & 1)) { u16 x = b; b = c; c = x; }      /* odd strip tris: winding (were back-face skipped) */
            if (a >= n || b >= n || c >= n) { sc_cur_ok = 0; PF_T1(CULL_SC_MISS, mt0); return; }
            if (sc_used >= SC_TRIMAX) { sc_cur_ok = 0; PF_T1(CULL_SC_MISS, mt0); return; }
            for (k = 0; k < 3; k++) {                          /* each part vertex once */
                u16 pv = k == 0 ? a : k == 1 ? b : c;
                u32 h = ((u32)pv * 2654435761u) >> 20, *mp = SH_MAP;   /* (12 bits) */
                while (mp[h] != 0xFFFFFFFFu && (mp[h] >> 16) != pv) h = (h + 1) & (SH_N - 1);
                if (mp[h] == 0xFFFFFFFFu) {
                    const u8 *v = vd + 32u * pv;
                    const float *p = (const float *)v, *M;
                    float *wv;
                    u32 nd = v[28];
                    if (nd % 3 || nd / 3 >= nn || v[29] < 0x80) { sc_cur_ok = 0; PF_T1(CULL_SC_MISS, mt0); return; }   /* rigid only */
                    if (sc_cur_nv >= SC_OVMAX || sv_used >= SC_VMAX) { sc_cur_ok = 0; PF_T1(CULL_SC_MISS, mt0); return; }
                    if (sh_cnt >= SH_N * 3 / 4) { sh_clear(); h = ((u32)pv * 2654435761u) >> 20; }   /* (map full: a new
                                                               * one, later repeats of older vertices duplicate) */
                    M = mats + 13 * (nd / 3);
                    wv = SC_VERT + 3u * sv_used;
                    for (j = 0; j < 3; j++) wv[j] = M[10 + j] + M[0] * (M[1 + j] * p[0] + M[4 + j] * p[1] + M[7 + j] * p[2]);
                    mp[h] = ((u32)pv << 16) | sc_cur_nv; sh_cnt++;
                    sv_used++; sc_cur_nv++;
                }
                ov[k] = (u16)mp[h];
                w[k] = SC_VERT + 3u * (sc_cur_v0 + ov[k]);
            }
            {   /* order the cached triangle so its cross product points along the vertex
                 * normal (outward) -> the raster pass can back-face cull without knowing the winding */
                const u8 *v = vd + 32u * a;
                const float *M = mats + 13 * (v[28] / 3);
                float nr[3], nw[3], e1[3], e2[3], cx, cy, cz;
                dec_normal(*(const u32 *)(v + 12), nr);
                for (j = 0; j < 3; j++) nw[j] = M[1 + j] * nr[0] + M[4 + j] * nr[1] + M[7 + j] * nr[2];
                for (j = 0; j < 3; j++) { e1[j] = w[1][j] - w[0][j]; e2[j] = w[2][j] - w[0][j]; }
                cx = e1[1] * e2[2] - e1[2] * e2[1]; cy = e1[2] * e2[0] - e1[0] * e2[2]; cz = e1[0] * e2[1] - e1[1] * e2[0];
                if (cx * nw[0] + cy * nw[1] + cz * nw[2] < 0.0f) { u16 x = ov[1]; ov[1] = ov[2]; ov[2] = x; }
            }
            o = SC_IDX + 3u * sc_used;
            o[0] = ov[0]; o[1] = ov[1]; o[2] = ov[2];
            sc_used++; sc_cur_n++;
        }
        if (sc_cur_nv * 24u > sc_scr_peak) sc_scr_peak = sc_cur_nv * 24u;
        PF_T1(CULL_SC_MISS, mt0);
    }
}

/* obj_draw after the stock draw */
void occ_scen_end(void)
{
    CV_SCOPE(CV_SCREC);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    struct scen *e = sc_cur;
    sc_cur = 0;
    if (!e) return;
    e->drawn = occ_frame_no;
    if (sc_cur_build) {
        if (sc_cur_ok && sc_cur_n && sc_cur_sig == e->sig_pend) {
            DBG(12);
#ifdef TELEM
            if (sc_cur_nv > occ_hwm[4]) occ_hwm[4] = sc_cur_nv;
#endif
            e->tri0 = (u16)sc_cur_tri0; e->ntri = (u16)sc_cur_n; e->v0 = (u16)sc_cur_v0; e->nv = (u16)sc_cur_nv; e->sig = sc_cur_sig; e->need = 0; e->state = SC_ST_RAM; occ_st.sc_built++;
        } else { DBG(sc_cur_ok ? 13 : 11); sc_used = sc_cur_tri0; sv_used = sc_cur_v0; e->need = sc_cur_ok ? 1 : 2; e->sig_pend = sc_cur_sig; e->ntri = 0; }
        return;
    }
    if (sc_cur_sig != e->sig || e->need) { DBG(14); e->need = 1; e->sig_pend = sc_cur_sig; e->ntri = 0; }
    else DBG(15);
}

OCC_HOT_BEGIN                              /* #1206 Slice D: the per-frame scenery raster at -O2 */
/* occ_fhook, after the BSP walk: rasterize the cached scenery drawn last frame, nearest first */
void occ_scen_raster(void)
{
    CV_SCOPE(CV_SCN);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    u32 t0 = PF_R0(CULL), i, k, order[SC_N], m = 0, budget = SC_BUDGET, ts_save;
    float key[SC_N];
    T0D_EV(3);
    DET_WORK(t0d_scn = 0);
    if (!occ_valid) return;
#ifdef OCC_HYB
    if (hyb_used && hyb_scn_used) { if (!hiz_ok) occ_hiz_build(); return; }   /* #1206 Slice B: the GPU pass already drew these occluders (same set, same camera); Slice D: hyb_collect built the hi-Z with the buffer */
#endif
    if (!occ_sctri) { if (!hiz_ok) occ_hiz_build(); return; }   /* (always enabled; independent of governor pressure) */
    for (i = 0; i < SC_N; i++) {
        struct scen *e = &sc[i];
        float v[3], z;
        if (!e->datum || !e->ntri || e->need) continue;
        if (e->drawn + 1 != occ_frame_no) continue;                         /* drawn last frame only */
        if (!sc_same(e, e->datum) || ((((const u8 *)e->datum)[0x64]) & 0x1F) != 6) { e->datum = 0; e->ntri = 0; continue; }
        view(e->sph, v);
        z = v[2] + e->sph[3];
        if (z < ZN) continue;                                               /* behind the camera */
        if (v[2] - e->sph[3] > ZN && e->sph[3] * sxk < SC_MINPX * (v[2] - e->sph[3])) { occ_st.scsmall++; continue; }
                                                                            /* < SC_MINPX texels radius on screen */
        key[m] = v[2] - e->sph[3]; order[m++] = i;
    }
    for (i = 1; i < m; i++) {                                               /* nearest first */
        float kk = key[i]; u32 oo = order[i]; int j = (int)i - 1;
        while (j >= 0 && key[j] > kk) { key[j + 1] = key[j]; order[j + 1] = order[j]; j--; }
        key[j + 1] = kk; order[j + 1] = oo;
    }
    if (m) { sc_scr_ensure(); if (!occ_sc_scr) { if (!hiz_ok) occ_hiz_build(); return; } }   /* #1206 Slice C: CPU raster needs the scratch; GPU-drawn frames returned above with 0 B */
    if (m) ZB_NEED();                                 /* #1206 Slice D: the buffer clear is lazy */
    ts_save = occ_twosided; occ_twosided = 1;        /* back faces culled here in world space (cached
                                                      * order follows the vertex normal), tris < 1 texel skipped */
    occ_tiny_min = 2.0f;
    for (k = 0; k < m; k++) {
        struct scen *e = &sc[order[k]];
        const u16 *t = SC_IDX + 3u * e->tri0;
        const float *wv = SC_VERT + 3u * e->v0;
        float *sv = SC_SCR;
        if (e->nv > sc_ovmax) continue;                  /* built when a larger scratch was granted */
        if (e->ntri > budget) break;
        budget -= e->ntri;
        occ_st.sc_obj++; occ_st.sc_tris += e->ntri;
        DET_WORK(t0d_sco[t0d_scn++] = (u8)order[k]);             /* this window's scenery occluders (k < SC_N) */
        for (i = 0; i < e->nv; i++, wv += 3, sv += 6) {    /* every vertex once: view xyz, screen xyz */
            v4f x = { wv[0], wv[0], wv[0], wv[0] }, y = { wv[1], wv[1], wv[1], wv[1] }, z = { wv[2], wv[2], wv[2], wv[2] };
            v4f v = pv_c0 * x + pv_c1 * y + pv_c2 * z + pv_t;   /* SSE */
            sv[0] = v[0]; sv[1] = v[1]; sv[2] = v[2];
            if (v[2] >= ZN) {
                float iz = 1.0f / v[2];
                v4f vi = { iz, iz, iz, iz }, p = (v * pv_k + pv_kq) * vi + pv_o;
                sv[3] = p[0]; sv[4] = p[1]; sv[5] = p[2];
            }
        }
        sv = SC_SCR;
        for (i = 0; i < e->ntri; i++, t += 3) {
            const float *a = sv + 6u * t[0], *b = sv + 6u * t[1], *c = sv + 6u * t[2];
            /* facing: world (b-a)x(c-a).(cam-a) > 0  <=>  det[a b c] of the view-space vertices > 0 (view rows
             * R = F x U, U, F: determinant -|F x U|^2 < 0, and det[a-cam b-cam c-cam] = -(that world value)) */
            if (a[0] * (b[1] * c[2] - b[2] * c[1]) + a[1] * (b[2] * c[0] - b[0] * c[2]) + a[2] * (b[0] * c[1] - b[1] * c[0]) <= 0.0f) { occ_bf_skip++; continue; }
            if (a[2] < ZN || b[2] < ZN || c[2] < ZN) { raster_clip(a, b, c); continue; }
            raster(a + 3, b + 3, c + 3);
        }
    }
    occ_twosided = ts_save; occ_tiny_min = occ_tiny_bsp;
    {   u32 dt = PF_CLOSE(CULL, t0); occ_st.c_scn += dt; OCS(17, dt); }
    if (!hiz_ok) occ_hiz_build();                     /* all occluders are in (#1206 Slice D: unless nothing wrote and the GPU readback already built the tiles) */
}

OCC_HOT_END
/* debug dump image: header + depth buffer + hi-Z + test records (asm writes it) */
struct odump { u32 magic, ow, oh, nrec, frame, front; float tx0, ty1, sxk, syk; u32 stats[40]; };
struct odump occ_dumphdr __attribute__((aligned(4)));
void occ_dump_prep(void)
{
    u32 i;
    occ_dumphdr.magic = 0x44434F4F;   /* 'OOCD' */
    occ_dumphdr.ow = OW; occ_dumphdr.oh = OH; occ_dumphdr.nrec = occ_rec_n; occ_dumphdr.frame = occ_frame_no;
    occ_dumphdr.front = front > 0.0f ? 1u : 2u;
    occ_dumphdr.tx0 = tx0; occ_dumphdr.ty1 = ty1; occ_dumphdr.sxk = sxk; occ_dumphdr.syk = syk;
    for (i = 0; i < 40 && i < sizeof(occ_last) / 4; i++) occ_dumphdr.stats[i] = ((const u32 *)&occ_last)[i];
}

/* ------------------------------------------------------------------------------------
 * DECALS (0x7BFE0, per cluster; CALL DrawVertices(QUADLIST, first, 4n) @0x7C1BE,
 * ESI = decal datum 0x38 B: +0x24 ARGB, +0x2A quads, +0x2C tag). Vertices in the decal vertex
 * buffer [0x2E3588] (16 B: position float3 first). Per decal: world box of its vertices ->
 *   hidden (occlusion / frustum) -> skipped;
 *   STACKED: blood etc. keeps piling up on the same spot (meleeing a body: hundreds of decals,
 *   single-digit fps) -> at most DEC_STACK decals of the same tag whose centres are within a
 *   quarter of their size are drawn per frame, the rest skipped.
 * ------------------------------------------------------------------------------------ */
OCC_HOT_BEGIN                              /* #1206 Slice D: decals and particles at -O2 (flr() is floori(): one SSE1 helper) */
#define DEC_VB (*(const u32 *)0x2E3588)
#define DEC_MAXD 512
#define DEC_STACK 2                       /* 2 layers (/64: 4) */
static float (*dec_c)[4];                 /* carved inside sc_h_dch (dch_apply) */
#define DEC_GB 10u                                 /* governor stacking grid: 1024 buckets, 2-unit cells */
#define DEC_GS 2.0f                                /* decals up to this size are grid members */
#define DEC_GQ 1.3333f                             /* ... and up to this size are queried through the grid */
static u16 *dec_ghead, *dec_gnext;                 /* (pool: allocated with the box cache - the C module is full) */
static u32 *dec_gst, dec_gstamp = 1;
u32 dec_goff;                                      /* PC poke 1 = linear pass (A/B) */
#define flr floori                            /* (was a second, duplicate x87 floor) */
static inline u32 dec_ghash(u32 tag, int x, int y, int z)
{ return ((u32)x * 73856093u ^ (u32)y * 19349663u ^ (u32)z * 83492791u ^ tag * 2654435761u) >> (32u - DEC_GB); }
static u32 *dec_tag, dec_n, dec_win;
static u16 *dec_salt;
static struct dch **dec_ce;
#define DCH_AUX_BYTES ((4u << DEC_GB) + (2u << DEC_GB) + 2u * DEC_MAXD + DEC_MAXD * (16u + 4u + 2u + 4u)) /* 20,480 B */
static inline u32 dec_match(u32 i, u32 tag, const float *c, float sz)
{
    float dx, dy, dz, t;
    if (dec_tag[i] != tag) return 0;
    if (dec_c[i][3] > sz * 1.5f || sz > dec_c[i][3] * 1.5f) return 0;
    dx = dec_c[i][0] - c[0]; dy = dec_c[i][1] - c[1]; dz = dec_c[i][2] - c[2];
    t = 0.5f * maxf(sz, dec_c[i][3]);               /* overlapping layers (0.25) */
    return dx * dx + dy * dy + dz * dz <= t * t;
}
/* flags 1 = occlusion test (occlusion on + valid buffer), 2 = stacking limit (PERF OPTS on;
 * needs no buffer: works with culling off too). Window id = Halo's render-window counter 0x2FEB84. */
#define DEC_WIN (*(const u32 *)0x2FEB84)
extern u32 gov_lv[];                      /* governor (gov.c): [4] = GL_DEC decal LOD level */
u32 occ_declod;                           /* governor decals skipped by the governor's decal LOD (frame sum) */
static const float dec_lod_k[5] __attribute__((aligned(4))) = { 0.0f, 0.004f, 0.008f, 0.016f, 0.03f };   /* min size / distance (~2.5 .. 20 px at 720p) */
/* governor (profile, b30 battle at stock speed: occ_decal = 15% of all CPU work, 2/3 of it stalled on the
 * vertex reads - the decal VB is uncached memory, ~60 cycles per read). A decal's vertices never change while it
 * lives, so its world box is cached per decal datum index (decals data array [0x2FAB34]: 2048 x 0x38 B) and
 * reused while the datum's identity matches: salt + flags dword, tag, world position (+0x08) and the vertex range.
 * A new decal in the slot changes the salt (and almost surely the position), a checkpoint revert restores the
 * old decal (whose cached entry, if any, was keyed on its own salt + position). */
#define DCH_N 1024u
struct dch { u32 k[7]; float b[6]; };     /* #1206/#1342: 52 B. k[6] = count | st<<16: 1=valid, 2=rejected, 3=permanently stack-culled */
#define DCH_ST(c)       ((c)->k[6] >> 16)
#define DCH_SETST(c, v) ((c)->k[6] = ((c)->k[6] & 0xFFFFu) | ((u32)(v) << 16))
typedef char dch_size_check[(sizeof(struct dch) == 52) ? 1 : -1];
static struct dch *dch_t;
static u32 dch_mask;
u32 dch_hit, dch_miss, dch_off;                    /* dch_off: PC poke 1 = cache bypassed (A/B) */
static void dch_apply(void)                        /* lay the cache out in the granted bytes (cold: every box is rebuilt on its first miss) */
{
    u8 *p; u32 i, n;
    u32 avail = sc_h_dch.granted_bytes > DCH_AUX_BYTES ? sc_h_dch.granted_bytes - DCH_AUX_BYTES : 0u;
    n = avail >= 1024u * (u32)sizeof(struct dch) ? 1024u :
        (avail >= 512u * (u32)sizeof(struct dch) ? 512u : 256u);
    dch_mask = n - 1u;
    p = (u8 *)(uintptr_t)sc_h_dch.base_addr;
    dch_t     = (struct dch *)p;     p += n * (u32)sizeof(struct dch);
    dec_gst   = (u32 *)p;            p += (4u << DEC_GB);
    dec_ghead = (u16 *)p;            p += (2u << DEC_GB);
    dec_gnext = (u16 *)p;            p += 2u * DEC_MAXD;
    dec_c     = (float (*)[4])p;     p += DEC_MAXD * 16u;
    dec_tag   = (u32 *)p;            p += DEC_MAXD * 4u;
    dec_ce    = (struct dch **)p;    p += DEC_MAXD * 4u;
    dec_salt  = (u16 *)p;
    for (i = 0; i < (1u << DEC_GB); i++) dec_gst[i] = 0;
    for (i = 0; i < n; i++) dch_t[i].k[6] = 0;
    dec_n = 0; dec_gstamp++; /* #1342: drop any dec_ce[] pointers to prior layout */
}
static void dch_shrink_poll(void)
{
    if (sc_h_dch.id && dch_t && mem_pending_shrink(&sc_h_dch)) {          /* the decal box cache is only a cache: take the smaller grant, rebuild cold */
        if (mem_ack_shrink(&sc_h_dch, (u16)MEM_REPORT_NONE) == (u32)MEM_ST_DEGRADED) dch_apply();
    }
}
static u32 dch_alloc(void)
{
    if (dch_t) return 1;
    {
        mem_contract_t c = {
            .req = { 0xC109u, 64u, 34u << 10, 48u << 10, 76u << 10, 120u, (u8)MEM_LIFE_MAP, (u8)MEM_CLASS_CPU, (u8)MEM_OOM_DEGRADE, 0 },
            .step_bytes = 0u, .profile = (u8)MEM_PROFILE_CONTINUOUS, .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0
        };
        if (mem_acquire(&c, &sc_h_dch) > (u32)MEM_ST_DEGRADED || !sc_h_dch.base_addr) return 0;
    }
    dch_apply();
    return 1;
}
static struct dch *dch_slot(const u8 *d)
{
    u32 hdr = *(const u32 *)0x2FAB34, base, idx;
    if (hdr < 0x10000u || *(const u16 *)(hdr + 0x22) != 0x38u) return 0;
    base = *(const u32 *)(hdr + 0x34);
    if ((u32)d < base || ((u32)d - base) % 0x38u) return 0;
    idx = ((u32)d - base) / 0x38u;
    if (!dch_t && !dch_alloc()) return 0;
    return &dch_t[idx & dch_mask];
}
u32 occ_decal(const u8 *d, u32 first, u32 count, u32 flags)
{
    CV_SCOPE(CV_DECAL);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    u32 vb = DEC_VB, data, i, tag, stack = 0, dverts, key[7];
    float b[6] = { 1e30f, -1e30f, 1e30f, -1e30f, 1e30f, -1e30f }, c[3], sz;
    const float *v;
    struct dch *ce = 0;
    T0D_EV(12);
    if (!d || !(flags & 3)) return 0;
    if (!occ_valid) flags &= ~1u;
    if (!flags) return 0;
    key[0] = (u32)(*(const u16 *)d); key[1] = *(const u32 *)(d + 0x2C); key[2] = *(const u32 *)(d + 0x08);
    key[3] = *(const u32 *)(d + 0x0C); key[4] = *(const u32 *)(d + 0x10); key[5] = first; key[6] = count;
    if (!dch_off) ce = dch_slot(d);
    if (ce && count <= 4096u && DCH_ST(ce) && ce->k[0] == key[0] && ce->k[1] == key[1] && ce->k[2] == key[2]
        && ce->k[3] == key[3] && ce->k[4] == key[4] && ce->k[5] == key[5] && (ce->k[6] & 0xFFFFu) == key[6]) {
        dch_hit++;
        if (DCH_ST(ce) == 2u) { occ_st.decrej++; return 0; }
        if (DCH_ST(ce) == 3u && (flags & 2u)) { occ_st.decstack++; return 1; }
        for (i = 0; i < 6; i++) b[i] = ce->b[i];
        goto have_box;
    }
    dch_miss++;
    if (ce) { for (i = 0; i < 6; i++) ce->k[i] = key[i]; ce->k[6] = key[6] & 0xFFFFu; }   /* st 0 */
    /* The decal vertex buffer is a D3D object in the title heap; validating it
 * against the physical vertex-data range would reject valid decals. */
    if (count == 0 || count > 4096 || vb < 0x10000u || vb >= 0x84000000u || (vb & 3)) { occ_st.decrej++; return 0; }
    data = *(const u32 *)(vb + 4);
    if (data >= 0x80000000u) data &= 0x7FFFFFFFu;                  /* (physical either way) */
    if (!data || data >= 0x08000000u || first > 0x100000u || data + (first + count) * 16u > 0x08000000u) { occ_st.decrej++; return 0; }
    v = (const float *)((data | 0x80000000u) + first * 16u);
    dverts = count;
    for (i = 0; i < dverts; i++, v += 4) {
        if (!(v[0] > -1e5f && v[0] < 1e5f && v[1] > -1e5f && v[1] < 1e5f && v[2] > -1e5f && v[2] < 1e5f)) { occ_st.decrej++; if (ce) DCH_SETST(ce, 2u); return 0; }
        if (v[0] < b[0]) b[0] = v[0]; if (v[0] > b[1]) b[1] = v[0];
        if (v[1] < b[2]) b[2] = v[1]; if (v[1] > b[3]) b[3] = v[1];
        if (v[2] < b[4]) b[4] = v[2]; if (v[2] > b[5]) b[5] = v[2];
    }
    if (b[1] - b[0] > 200.0f || b[3] - b[2] > 200.0f || b[5] - b[4] > 200.0f) { occ_st.decrej++; if (ce) DCH_SETST(ce, 2u); return 0; }
    if (ce) { for (i = 0; i < 6; i++) ce->b[i] = b[i]; DCH_SETST(ce, 1u); }
have_box:
    occ_st.decn++;
    c[0] = 0.5f * (b[0] + b[1]); c[1] = 0.5f * (b[2] + b[3]); c[2] = 0.5f * (b[4] + b[5]);   /* shared centre / extent for governor LOD and stacking */
    sz = maxf(b[1] - b[0], maxf(b[3] - b[2], b[5] - b[4]));
    if ((flags & 2) && gov_lv[4]) {                 /* governor DECAL LOD (governor GPU lever, ADAPTIVE QUALITY): decals smaller than k x their distance. #1206 Slice D:
                                                     * ahead of the box test (6 floats vs an 8-corner box8 + hi-Z); the verdict is the same, a decal both LOD-culled and occluded is just counted as LOD */
        u32 lv = gov_lv[4];
        const float *cam = (const float *)0x2FC6C8;
        float dx = c[0] - cam[0], dy = c[1] - cam[1], dz = c[2] - cam[2], k = dec_lod_k[lv > 4u ? 4u : lv];
        if (sz * sz < k * k * (dx * dx + dy * dy + dz * dz)) { occ_declod++; return 1; }
    }
    if (flags & 1) {                              /* governor decals visible recently are not re-tested (as lights / shadows) */
        u32 vk = vt_key(6, (u32)d ^ (fbits(b[0]) << 3), fbits(b[2]) ^ (fbits(b[4]) << 7) ^ first);
        if (!vt_recent(vk)) {
#ifdef TELEM
            u32 t_ = T0D_UPON ? rdtsc32() : 0, f_ = occ_st.frust;     /* M4b upside */
            u32 h = occ_aabb(b);
            if (t_) t0d_test(2, t_, f_, h != 0);
#else
            u32 h = occ_aabb(b);
#endif
            vt_mark(vk, h != 0);
            if (h) { occ_st.decocc++; return 1; }
        }
    }
    if (!(flags & 2)) return 0;
    if (!dec_c && !dch_alloc()) return 0;
    /* stacking. governor same-tag neighbours are found through a hash grid (2-unit cells) instead of a pass over every
     * decal drawn so far in this window (O(n^2): ~60% of the remaining occ_decal time with ~475 decals). A decal of
     * size sz only matches decals of size <= 1.5 sz within 0.75 sz, so for sz <= 4/3 all matches are grid members
     * (size <= 2) inside the 1-2 cells per axis around it; bigger decals keep the linear pass. Same verdicts. */
    if (dec_win != DEC_WIN) { dec_win = DEC_WIN; dec_n = 0; dec_gstamp++; }
    tag = *(const u32 *)(d + 0x2C);
    {
        u32 lim = gov_lv[4] ? 1u : (u32)DEC_STACK;
        u16 salt = (u16)key[0];
        u32 old_i = DEC_MAXD;
        if (sz <= DEC_GQ && !dec_goff && dec_gst) {
            float tq = 0.75f * sz;
            int x0 = flr(0.5f * (c[0] - tq)), x1 = flr(0.5f * (c[0] + tq)), y0 = flr(0.5f * (c[1] - tq)), y1 = flr(0.5f * (c[1] + tq));
            int z0 = flr(0.5f * (c[2] - tq)), z1 = flr(0.5f * (c[2] + tq)), x, y, z;
            for (x = x0; x <= x1 && stack < lim; x++) for (y = y0; y <= y1 && stack < lim; y++) for (z = z0; z <= z1 && stack < lim; z++) {
                u32 h = dec_ghash(tag, x, y, z), j;
                if (dec_gst[h] != dec_gstamp) continue;
                for (j = dec_ghead[h]; j && stack < lim; j = dec_gnext[j - 1]) {
                    u32 idx = j - 1u;
                    if (dec_match(idx, tag, c, sz)) {
                        stack++;
                        if (old_i == DEC_MAXD || (s16)(dec_salt[old_i] - dec_salt[idx]) > 0) old_i = idx;
                    }
                }
            }
        } else {
            for (i = 0; i < dec_n && stack < lim; i++) {
                if (dec_match(i, tag, c, sz)) {
                    stack++;
                    if (old_i == DEC_MAXD || (s16)(dec_salt[old_i] - dec_salt[i]) > 0) old_i = i;
                }
            }
        }
        if (stack >= lim) {
            /* #1342: keep newest overlapping decal; permanently cull older so culled decals never resurrect */
            if (old_i < DEC_MAXD && (s16)(salt - dec_salt[old_i]) > 0) {
                if (dec_ce[old_i] && (u16)dec_ce[old_i]->k[0] == dec_salt[old_i] && dec_ce[old_i]->k[1] == tag)
                    DCH_SETST(dec_ce[old_i], 3u);
                dec_c[old_i][0] = c[0]; dec_c[old_i][1] = c[1]; dec_c[old_i][2] = c[2]; dec_c[old_i][3] = sz;
                dec_salt[old_i] = salt; dec_ce[old_i] = ce; /* stays in old_i's grid cell (|c - old_c| < 0.75*sz <= 1.0) */
                occ_st.decstack++;
                return 0;
            }
            if (ce) DCH_SETST(ce, 3u);
            occ_st.decstack++;
            return 1;
        }
    }
    if (dec_n < DEC_MAXD) {
        dec_c[dec_n][0] = c[0]; dec_c[dec_n][1] = c[1]; dec_c[dec_n][2] = c[2]; dec_c[dec_n][3] = sz; dec_tag[dec_n] = tag;
        dec_salt[dec_n] = (u16)key[0]; dec_ce[dec_n] = ce;
        if (sz <= DEC_GS && dec_gst) {
            u32 h = dec_ghash(tag, flr(0.5f * c[0]), flr(0.5f * c[1]), flr(0.5f * c[2]));
            if (dec_gst[h] != dec_gstamp) { dec_gst[h] = dec_gstamp; dec_ghead[h] = 0; }
            dec_gnext[dec_n] = dec_ghead[h]; dec_ghead[h] = (u16)(dec_n + 1u);
        }
        dec_n++;
    }
    return 0;
}



/* Particles: 0x59550 appends each sprite (thiscall, callee pops). Callers include
 * particles_render 0x59D80 and seven weather/contrail/particle-system sites.
 * The batch is queued as one transparent entry at 0x79020, so culling must occur
 * per sprite at append time. Only site 0 culls; sites 1..7 use the stock call. */
/* Cull particles_render site 0x5A35B before append. Billboard vertices are VIEW
 * space: 0x59200 transforms positions through view matrix 0x2FEBF4 unless flag 1;
 * 0x59260 supplies axes (1,0,0)/(0,1,0). Use the caller's WORLD position (arg3,
 * also used for its distance/size test) and sprite size (arg6 = 2*r*k; vertex
 * offset magnitude <= 1) to construct a world sphere. Hidden = skip the call,
 * matching Halo's too-small-to-see skip. Returns 1 to skip. */
u32 occ_ptl_pre(const float *pos, float size, float rad)
{
    CV_SCOPE(CV_PTL);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    float r;
    T0D_EV(14);
    if (!occ_valid || (u32)pos < 0x10000u) return 0;
    if (!(pos[0] > -1e5f && pos[0] < 1e5f && pos[1] > -1e5f && pos[1] < 1e5f && pos[2] > -1e5f && pos[2] < 1e5f)) return 0;
    size = fabsf_(size); rad = fabsf_(rad);
    if (!(size < 500.0f) || !(rad < 500.0f)) return 0;
    r = 1.42f * size + rad + 0.02f;
    occ_st.ptln++;
    rtype_sph = 8;
    if (!occ_sphere(pos, r)) { rtype_sph = 3; return 0; }
    rtype_sph = 3;
    occ_st.ptlocc++;
    return 1;
}
OCC_HOT_END
