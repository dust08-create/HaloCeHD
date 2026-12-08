/* fx_decal.c - the fx module's decal entry (#542 = S1 of #434, D-arch-131): fx_decal() replaces the old decal entry of occ_scenery.c, one owner per concern.
 * Part of the C module: #included by src/occ.c (one translation unit; the shared types, globals and helpers are declared there and in the files included before this one).
 *   fx        fx_decal (the entry), dec_box (the box cache and the decal's box, centre and size: once per decal), dec_stacked (the stacking limit)
 *   culler    occ_dec_test (occ_tests.c): the occlusion test of the box, meter CULL_DEC under CULL
 *   governor  gov.c: the decal LOD steps (dec_lod_k) and the levels gov_dec_lv / gov_dec_k2 it publishes with gov_pub(); fx_decal only reads them (D-arch-137)
 * SIMD: none. The C module allows SSE (cmod.rs) but a decal costs about 10 scalar operations after its box: nothing to pack.
 * ------------------------------------------------------------------------------------
 * DECALS (0x7BFE0, per cluster; CALL DrawVertices(QUADLIST, first, 4n) @0x7C1BE,
 * ESI = decal datum 0x38 B: +0x24 ARGB, +0x2A quads, +0x2C tag). Vertices in the decal vertex
 * buffer [0x2E3588] (16 B: position float3 first). Per decal, in this order (the same as before the split):
 *   cached reject -> box (cache or vertices) -> hidden (occlusion / frustum) -> skipped -> governor LOD -> STACKED:
 *   blood etc. keeps piling up on the same spot (meleeing a body: hundreds of decals,
 *   single-digit fps) -> at most dec_stack decals of the same tag whose centres are within a
 *   quarter of their size are drawn per frame, the rest skipped.
 * ------------------------------------------------------------------------------------ */
#include "helpers.h"
#define DEC_VB (*(const u32 *)0x2E3588)
#define DEC_MAXD 512
u32 dec_stack = 2;                                 /* knob (opt, D-arch-146): decals of one tag drawn on one spot, 2 layers; the governor's decal LOD level draws 1 */
static float dec_c[DEC_MAXD][4];
#define DEC_GB 10u                                 /* governor stacking grid: 1024 buckets, 2-unit cells */
#define DEC_GS 2.0f                                /* decals up to this size are grid members */
#define DEC_GQ 1.3333f                             /* ... and up to this size are queried through the grid */
static u16 *dec_ghead, *dec_gnext;                 /* (pool: allocated with the box cache - the C module is full) */
static u32 *dec_gst, dec_gstamp = 1;
u32 dec_goff;                                      /* PC poke 1 = linear pass (A/B) */
static inline int flr(float v) { int i = (int)v; return i - (v < (float)i); }
static inline u32 dec_ghash(u32 tag, int x, int y, int z)
{ return ((u32)x * 73856093u ^ (u32)y * 19349663u ^ (u32)z * 83492791u ^ tag * 2654435761u) >> (32u - DEC_GB); }
static u32 dec_tag[DEC_MAXD], dec_n, dec_win;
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
extern u32 gov_dec_lv;                    /* governor (gov.c gov_pub): the decal LOD level, 0 = none */
extern float gov_dec_k2;                  /* governor: the square of that level's minimum size / distance */
u32 occ_declod;                           /* governor decals skipped by the governor's decal LOD (frame sum) */
/* governor (profile, b30 battle at stock speed: the decal entry = 15% of all CPU work, 2/3 of it stalled on the
 * vertex reads - the decal VB is uncached memory, ~60 cycles per read). A decal's vertices never change while it
 * lives, so its world box is cached per decal datum index (decals data array [0x2FAB34]: 2048 x 0x38 B) and
 * reused while the datum's identity matches: salt + flags dword, tag, world position (+0x08) and the vertex range.
 * A new decal in the slot changes the salt (and almost surely the position), a checkpoint revert restores the
 * old decal (whose cached entry, if any, was keyed on its own salt + position). */
#define DCH_N 1024u
#ifdef FLIGHTREC
#define EXALLOC_OCC(n) fr_pool_alloc(n)
#else
#define EXALLOC_OCC(n) ((*(void *(__attribute__((stdcall)) **)(u32))0x1D66A0)(n))
#endif
#define DCH_ST  3u                                /* st & DCH_ST: 0 = empty, 1 = box valid, 2 = rejected (decrej) */
#define DCH_CUT 4u                                /* st bit: reserved for the 4 px cut's hysteresis (S2, D-arch-149); a miss clears it = shown. Not used yet */
struct dch { u32 k[7]; float b[6]; u32 st; };
static struct dch *dch_t;
u32 dch_hit, dch_miss, dch_off;                    /* dch_off: PC poke 1 = cache bypassed (A/B) */
static u32 dch_alloc(void)
{
    u8 *p; u32 i;
    if (dch_t) return 1;
    p = EXALLOC_OCC(DCH_N * sizeof(struct dch) + (4u << DEC_GB) + (2u << DEC_GB) + 2u * DEC_MAXD);
    if (!p) return 0;
    dec_gst = (u32 *)(p + DCH_N * sizeof(struct dch)); dec_ghead = (u16 *)(dec_gst + (1u << DEC_GB)); dec_gnext = dec_ghead + (1u << DEC_GB);
    for (i = 0; i < (1u << DEC_GB); i++) dec_gst[i] = 0;
    dch_t = (struct dch *)p;
    for (i = 0; i < DCH_N; i++) dch_t[i].st = 0;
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
    return &dch_t[idx & (DCH_N - 1u)];
}
/* The decal's world box b (x0 x1 y0 y1 z0 z1), its centre c and its size sz (the largest extent), once per decal: from the cache or from its vertices (the one place
 * that reads them). 0 = the decal is not understood or too big: drawn as is (decrej). Meter DEC_BOX (REL, inside REST; 1 decal in 8 timed, exact counts). */
struct dbox { float b[6], c[3], sz; };
static u32 dec_box(const u8 *d, u32 first, u32 count, struct dbox *o)
{
    PF_LEAF(DEC_BOX);
    u32 vb = DEC_VB, data, i, dverts, key[7];
    float *b = o->b;
    const float *v;
    struct dch *ce = 0;
    for (i = 0; i < 6; i += 2) { b[i] = 1e30f; b[i + 1] = -1e30f; }
    key[0] = *(const u32 *)d; key[1] = *(const u32 *)(d + 0x2C); key[2] = *(const u32 *)(d + 0x08);
    key[3] = *(const u32 *)(d + 0x0C); key[4] = *(const u32 *)(d + 0x10); key[5] = first; key[6] = count;
    if (!dch_off && (ce = dch_slot(d)) != 0 && (ce->st & DCH_ST) && ce->k[0] == key[0] && ce->k[1] == key[1] && ce->k[2] == key[2]
        && ce->k[3] == key[3] && ce->k[4] == key[4] && ce->k[5] == key[5] && ce->k[6] == key[6]) {
        dch_hit++;
        if ((ce->st & DCH_ST) == 2u) { occ_st.decrej++; return 0; }
        for (i = 0; i < 6; i++) b[i] = ce->b[i];
        goto have_box;
    }
    dch_miss++;
    if (ce) { for (i = 0; i < 7; i++) ce->k[i] = key[i]; ce->st = 0; }
    /* The decal vertex buffer is a D3D object in the title heap; validating it
 * against the physical vertex-data range would reject valid decals. */
    if (count == 0 || count > 4096 || vb < 0x10000u || vb >= 0x84000000u || (vb & 3)) { occ_st.decrej++; return 0; }
    data = *(const u32 *)(vb + 4);
    if (data >= 0x80000000u) data &= 0x7FFFFFFFu;                  /* (physical either way) */
    if (!data || data >= 0x08000000u || first > 0x100000u || data + (first + count) * 16u > 0x08000000u) { occ_st.decrej++; return 0; }
    v = (const float *)((data | 0x80000000u) + first * 16u);
    dverts = count;
    for (i = 0; i < dverts; i++, v += 4) {
        if (!(v[0] > -1e5f && v[0] < 1e5f && v[1] > -1e5f && v[1] < 1e5f && v[2] > -1e5f && v[2] < 1e5f)) { occ_st.decrej++; if (ce) ce->st = 2u; return 0; }
        if (v[0] < b[0]) b[0] = v[0]; if (v[0] > b[1]) b[1] = v[0];
        if (v[1] < b[2]) b[2] = v[1]; if (v[1] > b[3]) b[3] = v[1];
        if (v[2] < b[4]) b[4] = v[2]; if (v[2] > b[5]) b[5] = v[2];
    }
    if (b[1] - b[0] > 200.0f || b[3] - b[2] > 200.0f || b[5] - b[4] > 200.0f) { occ_st.decrej++; if (ce) ce->st = 2u; return 0; }
    if (ce) { for (i = 0; i < 6; i++) ce->b[i] = b[i]; ce->st = 1u; }
have_box:
    o->c[0] = 0.5f * (b[0] + b[1]); o->c[1] = 0.5f * (b[2] + b[3]); o->c[2] = 0.5f * (b[4] + b[5]);   /* shared centre / extent for governor LOD and stacking */
    o->sz = maxf(b[1] - b[0], maxf(b[3] - b[2], b[5] - b[4]));
    return 1;
}
/* The stacking limit (governor time, D-arch-126 / D-arch-146: it stays under ADAPTIVE QUALITY). Same-tag neighbours are found through a hash grid (2-unit cells) instead of a pass over every
 * decal drawn so far in this window (O(n^2): ~60% of the remaining decal time with ~475 decals). A decal of
 * size sz only matches decals of size <= 1.5 sz within 0.75 sz, so for sz <= 4/3 all matches are grid members
 * (size <= 2) inside the 1-2 cells per axis around it; bigger decals keep the linear pass. Same verdicts. 1 = skipped (stacked), else the decal is registered. */
static u32 dec_stacked(const u8 *d, const float *c, float sz)
{
    u32 tag, stack = 0, i, lim;
    if (dec_win != DEC_WIN) { dec_win = DEC_WIN; dec_n = 0; dec_gstamp++; }
    tag = *(const u32 *)(d + 0x2C);
    lim = gov_dec_lv ? 1u : dec_stack;
    if (sz <= DEC_GQ && !dec_goff && dec_gst) {
        float tq = 0.75f * sz;
        int x0 = flr(0.5f * (c[0] - tq)), x1 = flr(0.5f * (c[0] + tq)), y0 = flr(0.5f * (c[1] - tq)), y1 = flr(0.5f * (c[1] + tq));
        int z0 = flr(0.5f * (c[2] - tq)), z1 = flr(0.5f * (c[2] + tq)), x, y, z;
        for (x = x0; x <= x1 && stack < lim; x++) for (y = y0; y <= y1 && stack < lim; y++) for (z = z0; z <= z1 && stack < lim; z++) {
            u32 h = dec_ghash(tag, x, y, z), j;
            if (dec_gst[h] != dec_gstamp) continue;
            for (j = dec_ghead[h]; j && stack < lim; j = dec_gnext[j - 1]) stack += dec_match(j - 1, tag, c, sz);
        }
    } else {
        for (i = 0; i < dec_n && stack < lim; i++) stack += dec_match(i, tag, c, sz);
    }
    if (stack >= lim) { occ_st.decstack++; return 1; }   /* governor 1 layer with decal LOD */
    if (dec_n < DEC_MAXD) {
        dec_c[dec_n][0] = c[0]; dec_c[dec_n][1] = c[1]; dec_c[dec_n][2] = c[2]; dec_c[dec_n][3] = sz; dec_tag[dec_n] = tag;
        if (sz <= DEC_GS && dec_gst) {
            u32 h = dec_ghash(tag, flr(0.5f * c[0]), flr(0.5f * c[1]), flr(0.5f * c[2]));
            if (dec_gst[h] != dec_gstamp) { dec_gst[h] = dec_gstamp; dec_ghead[h] = 0; }
            dec_gnext[dec_n] = dec_ghead[h]; dec_ghead[h] = (u16)(dec_n + 1u);
        }
        dec_n++;
    }
    return 0;
}
/* The decal draw gate (45_occ_glue.asm dec_wrap, flags 1 / 2 as above). 1 = skip the draw. */
u32 fx_decal(const u8 *d, u32 first, u32 count, u32 flags)
{
    CV_SCOPE(CV_DECAL);                 /* culler v2 V0 cost split (TELEM, cv0_on) */
    struct dbox bx;
    T0D_EV(12);
    if (!d || !(flags & 3)) return 0;
    if (!occ_valid) flags &= ~1u;
    if (!flags) return 0;
    if (!dec_box(d, first, count, &bx)) return 0;
    occ_st.decn++;
    if ((flags & 1) && occ_dec_test(bx.b, d, first)) { occ_st.decocc++; return 1; }   /* governor decals visible recently are not re-tested (as lights / shadows) */
    if (!(flags & 2)) return 0;
    {
        PF_LEAF(GOV_DEC);               /* governor time (D-arch-126): the decal LOD and the stacking limit, 1 decal in 8 timed */
        if (gov_dec_lv) {               /* governor DECAL LOD (governor GPU lever, ADAPTIVE QUALITY): decals smaller than k x their distance */
            const float *cam = (const float *)0x2FC6C8;
            float dx = bx.c[0] - cam[0], dy = bx.c[1] - cam[1], dz = bx.c[2] - cam[2];
            if (bx.sz * bx.sz < gov_dec_k2 * (dx * dx + dy * dy + dz * dz)) { occ_declod++; return 1; }
        }
        return dec_stacked(d, bx.c, bx.sz);
    }
}
