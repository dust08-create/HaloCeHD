/* occ_scenery.c - scenery occluder cache + raster, debug dump header, particles (the decals moved to fx_decal.c, #542).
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
#define SC_TRIMAX 16384u                  /* Indexed cache per object: world vertices (12 B, transformed once/frame)
 * and u16 object-local index triples (6 B). */
#define SC_VMAX 12288u                    /* world vertices */
#define SC_OVMAX 6144u                    /* vertices of one object (frame scratch: view xyz + screen xyz) */
#define SC_POOL (SC_TRIMAX * 6u + SC_VMAX * 12u + SC_OVMAX * 24u)   /* asm OCC_SCTRI_BYTES */
typedef char sc_pool_check[(SC_POOL == 16384 * 6 + 12288 * 12 + 6144 * 24) ? 1 : -1];
#define SC_IDX  ((u16 *)occ_sctri)
#define SC_VERT ((float *)((u8 *)occ_sctri + SC_TRIMAX * 6u))
#define SC_SCR  ((float *)((u8 *)occ_sctri + SC_TRIMAX * 6u + SC_VMAX * 12u))
#define SC_BUDGET 6000u
#define SC_MINPX 4.0f                     /* scenery whose sphere is < 4 texels radius on screen: not an occluder */
struct scen { const float *datum; float sph[4]; u32 sig, sig_pend, need, drawn, tri0, ntri, v0, nv; };
static struct scen sc[SC_N];
#define DBG(i) ((void)0)                   /* Diagnostics compile to no-ops. */
float *occ_sctri;                          /* pool (asm) */
static u32 sc_used, sv_used;               /* triangles / vertices allocated in the pool */
static struct scen *sc_cur;                /* object being drawn (render_objects) */
static u32 sc_cur_sig, sc_cur_build, sc_cur_tri0, sc_cur_n, sc_cur_ok, sc_cur_v0, sc_cur_nv;
/* build: part vertex index -> object vertex, open hash of (key << 16 | value), ~0 = empty;
 * lives in the raster scratch (SC_SCR: only used inside occ_scen_raster, builds run during render_objects) */
#define SH_N 4096u
#define SH_MAP ((u32 *)SC_SCR)
static u32 sh_cnt;
static void sh_clear(void) { u32 i, *m = SH_MAP; for (i = 0; i < SH_N; i++) m[i] = 0xFFFFFFFFu; sh_cnt = 0; }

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
static const u8 *so_sh[128];
static u8 so_res[128];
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
u32 so_dbgfmt, so_dbgdata, so_dbgblk;
static int shader_opaque(const u8 *sh)
{
    u32 k = ((u32)sh >> 4) & 127, m, id, te, bt, el, fmt, r = 0;
    const char *nm;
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
    if (sc_cur_build) {
        if (sc_used > SC_TRIMAX - 4096u || sv_used > SC_VMAX - SC_OVMAX) {   /* pool full: start over */
            for (i = 0; i < SC_N; i++) { sc[i].ntri = 0; if (sc[i].datum) sc[i].need = 1; }
            sc_used = 0; sv_used = 0;
        }
        sc_cur_tri0 = sc_used; sc_cur_v0 = sv_used; sc_cur_nv = 0;
    }
}

extern u8 g_seam_on;
void seam_rec_part(const u32 *ctx, const u8 *part, const u8 *shader);

#ifdef TELEM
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
#ifdef TELEM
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
        u32 cnt = prim ? ni + 2 : ni * 3, t;
        for (t = 0; t + 2 < cnt; t += prim ? 1 : 3) {
            u16 a = ix[t], b = ix[t + 1], c = ix[t + 2], ov[3];
            u32 k, j;
            u16 *o;
            const float *w[3];
            if (a == b || b == c || a == c) continue;             /* strip restarts */
            if (prim && (t & 1)) { u16 x = b; b = c; c = x; }      /* odd strip tris: winding (were back-face skipped) */
            if (a >= n || b >= n || c >= n) { sc_cur_ok = 0; return; }
            if (sc_used >= SC_TRIMAX) { sc_cur_ok = 0; return; }
            for (k = 0; k < 3; k++) {                          /* each part vertex once */
                u16 pv = k == 0 ? a : k == 1 ? b : c;
                u32 h = ((u32)pv * 2654435761u) >> 20, *mp = SH_MAP;   /* (12 bits) */
                while (mp[h] != 0xFFFFFFFFu && (mp[h] >> 16) != pv) h = (h + 1) & (SH_N - 1);
                if (mp[h] == 0xFFFFFFFFu) {
                    const u8 *v = vd + 32u * pv;
                    const float *p = (const float *)v, *M;
                    float *wv;
                    u32 nd = v[28];
                    if (nd % 3 || nd / 3 >= nn || v[29] < 0x80) { sc_cur_ok = 0; return; }   /* rigid only */
                    if (sc_cur_nv >= SC_OVMAX || sv_used >= SC_VMAX) { sc_cur_ok = 0; return; }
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
            e->tri0 = sc_cur_tri0; e->ntri = sc_cur_n; e->v0 = sc_cur_v0; e->nv = sc_cur_nv; e->sig = sc_cur_sig; e->need = 0; occ_st.sc_built++;
        } else { DBG(sc_cur_ok ? 13 : 11); sc_used = sc_cur_tri0; sv_used = sc_cur_v0; e->need = sc_cur_ok ? 1 : 2; e->sig_pend = sc_cur_sig; e->ntri = 0; }
        return;
    }
    if (sc_cur_sig != e->sig || e->need) { DBG(14); e->need = 1; e->sig_pend = sc_cur_sig; e->ntri = 0; }
    else DBG(15);
}

/* occ_fhook, after the BSP walk: rasterize the cached scenery drawn last frame, nearest first */
void occ_scen_raster(void)
{
    CV_SCOPE(CV_SCN);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    u32 t0 = PF_R0(CULL), i, k, order[SC_N], m = 0, budget = SC_BUDGET, ts_save;
    float key[SC_N];
    T0D_EV(3);
#ifdef TELEM
    DEV_WORK(t0d_scn = 0);
#endif
    if (!occ_valid) return;
#ifdef TELEM
    { extern u32 gocc_used; if (gocc_used) { occ_hiz_build(); return; } }   /* governor scenery is in the GPU depth */
#endif
    if (!occ_sctri) { occ_hiz_build(); return; }   /* (always enabled; independent of governor pressure) */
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
    ts_save = occ_twosided; occ_twosided = 1;        /* back faces culled here in world space (cached
                                                      * order follows the vertex normal), tris < 1 texel skipped */
    occ_tiny_min = 2.0f;
    for (k = 0; k < m; k++) {
        struct scen *e = &sc[order[k]];
        const u16 *t = SC_IDX + 3u * e->tri0;
        const float *wv = SC_VERT + 3u * e->v0;
        float *sv = SC_SCR;
        if (e->ntri > budget) break;
        budget -= e->ntri;
        occ_st.sc_obj++; occ_st.sc_tris += e->ntri;
#ifdef TELEM
        DEV_WORK(t0d_sco[t0d_scn++] = (u8)order[k]);             /* this window's scenery occluders (k < SC_N) */
#endif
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
    occ_hiz_build();                                  /* all occluders are in */
}

/* debug dump image: header + depth buffer + hi-Z + test records (asm writes it) */
struct odump { u32 magic, ow, oh, nrec, frame, front; float tx0, ty1, sxk, syk; u32 stats[40]; };
struct odump occ_dumphdr;
void occ_dump_prep(void)
{
    u32 i;
    occ_dumphdr.magic = 0x44434F4F;   /* 'OOCD' */
    occ_dumphdr.ow = OW; occ_dumphdr.oh = OH; occ_dumphdr.nrec = occ_rec_n; occ_dumphdr.frame = occ_frame_no;
    occ_dumphdr.front = front > 0.0f ? 1u : 2u;
    occ_dumphdr.tx0 = tx0; occ_dumphdr.ty1 = ty1; occ_dumphdr.sxk = sxk; occ_dumphdr.syk = syk;
    for (i = 0; i < 40 && i < sizeof(occ_last) / 4; i++) occ_dumphdr.stats[i] = ((const u32 *)&occ_last)[i];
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
