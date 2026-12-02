/* seam_skin.c - included by seam_model.c: SEAM stage 4, skinned parts (docs/modules/geaa.md, seam2 design 2.3
 * LV-S / 4.2 items 4-6). A part with blended vertices, or rigid vertices bound to several nodes inside one triangle, gets a skinned table:
 *  - bind space (Halo's VB positions), welded by position AND the four skinning bytes 28..31 (vertices that deform identically);
 *  - per face the unit plane and its DOMINANT node (the largest summed weight of its three vertices); per edge the two faces' planes and
 *    dominant nodes (d1 | d2 << 8 in sem_edge.node). A flat edge (< 1 deg) is dropped only when both faces have the same dominant node
 *    and neither deforms (all its vertices on one node: they stay coplanar); open boundary edges are kept and always drawn. Edges of
 *    deforming faces (SEMS_DEF) also keep their opposite vertices: the per-frame test adds the exact clip-space facing of the skinned
 *    triangles there (the bind planes can be off by more than the margin at a bend);
 *  - BATCHES: every kept edge touches <= 4 nodes (two per vertex); the edges are grouped into node sets of <= 4 (sems_group: greedy,
 *    largest sets first, the group whose union grows least), because LV-S holds 4 node blocks of 3 rows in the R-C free constants.
 *    Edges are stored sorted by batch; the batch table is nb x 4 node bytes (ascending, 0xFF pad) then nb + 1 u16 edge starts.
 * Per frame (sems_draw): every node the part uses gets its camera position in its bind space and a composed (node x world_to_clip)
 * matrix (CPU projection of the endpoints for the line guard / axis / bias class: the exact blend of the two nodes, as the GPU does);
 * per edge the face test with the dominant node's plane and a 2 deg margin (a face within 2 deg of grazing counts as both front and back:
 * false positives only blend along smooth shading); per batch the LV-S constants (its 4 node blocks in Halo's own row layout, the rank
 * thresholds) and the usual P1 lists / bias classes / LUT through se_lines (se_lvs selects the LV-S constant layout).
 * Memory: CPU tables in the model table pool (sem_talloc chunks, as rigid; ); per draw nothing new but the shared node copy. Nothing here is read by the
 * GPU except Halo's own VB (static tag data) and inline constants / indices. */
#include "helpers.h"
typedef unsigned long long u64;
#define SEMS_MAXB     255u                    /* batches per part (u8 batch id at build) */
#define SEMS_K2       0.0012179748f           /* sin^2(2 deg): the face test's margin */

SE_AI u32 sems_pc(u64 m) { u32 a = (u32)m, b = (u32)(m >> 32), n = 0; while (a) { a &= a - 1u; n++; } while (b) { b &= b - 1u; n++; } return n; }
/* one vertex's skinning: nodes a, b (b = 0xFF: one node) and the first node's weight w (s16, 32767 = 1); 0 = a format Halo cannot draw */
SE_AI u32 sems_vsk(const u8 *sk, u32 *na, u32 *nb, s32 *w)   /* (sk: the four skinning bytes: VB + 28, or the table's vertex copy + 12) */
{
    u32 a = sk[0], b = sk[1]; s32 x = *(const s16 *)(sk + 2);
    if (a % 3u || a / 3u >= 64u) return 0;
    *na = a / 3u; *w = x;
    if (b >= 0x80u) { *nb = 0xFFu; return x == 32767; }       /* no second node: Halo's GPU reads garbage unless the weight is 1 */
    if (b % 3u || b / 3u >= 64u) return 0;
    *nb = b == a || x == 32767 ? 0xFFu : b / 3u;
    if (x == 0 && *nb != 0xFFu) { *na = *nb; *nb = 0xFFu; *w = 32767; }
    return 1;
}
SE_AI u32 sems_vtx(const u8 *v, u32 *na, u32 *nb, s32 *w) { return sems_vsk(v + 28, na, nb, w); }
SE_AI u64 sems_vmask(const u8 *v)
{
    u32 a, b; s32 w;
    if (!sems_vtx(v, &a, &b, &w)) return 0;
    return (1ull << a) | (b < 64u ? 1ull << b : 0ull);
}

/* ---- Shared helpers ------------------------------------------------- */
/* Halo's node block (0x7E530 -> 0x278258, H): the 13-float real_matrix4x3 {s, fwd, left, up, pos} as three constant rows
 * (s fwd.k, s left.k, s up.k, pos.k), k = 0..2. One single-rounded product per word: bit-identical to Halo's x87 conversion. */
SE_NI void sems_rows(const float *m, float *o)
{
    u32 k;
    for (k = 0; k < 3u; k++) { o[4u * k] = m[0] * m[1u + k]; o[4u * k + 1u] = m[0] * m[4u + k]; o[4u * k + 2u] = m[0] * m[7u + k]; o[4u * k + 3u] = m[10u + k]; }
}
/* the composed clip matrix C = R x node (rows) and the camera in the node's bind space; 0 = not a usable node matrix. m = the
 * record's node block (seam_model.c SEM_NB: Halo's three rows, s folded in, then s) */
SE_NI u32 sems_comp(const float R[4][4], const float *cam, const float *m, float C[4][4], float *cb)
{
    u32 i, j; float v[3], s = m[12], s2;
    if (!(s > 1e-4f && s < 1e4f)) return 0;
    for (j = 0; j < 3u; j++) v[j] = cam[j] - m[4u * j + 3u];
    s2 = s * s;
    for (j = 0; j < 3u; j++) {
        cb[j] = (v[0] * m[j] + v[1] * m[4u + j] + v[2] * m[8u + j]) / s2;
        if (!(cb[j] > -1e8f && cb[j] < 1e8f)) return 0;
    }
    for (i = 0; i < 4u; i++) {
        for (j = 0; j < 3u; j++) C[i][j] = R[i][0] * m[j] + R[i][1] * m[4u + j] + R[i][2] * m[8u + j];
        C[i][3] = R[i][3] + R[i][0] * m[3] + R[i][1] * m[7] + R[i][2] * m[11];
        for (j = 0; j < 4u; j++) if (!(C[i][j] > -1e10f && C[i][j] < 1e10f)) return 0;
    }
    return 1;
}
/* The batch split: n node sets (bit masks, nodes < 64, each <= 4 nodes) into groups of <= 4 nodes. Largest sets first; a set joins the
 * group whose union grows least (ties: the first), else opens a group. gid[i] = the group of set i; grp[] = the groups' masks.
 * Returns the group count, or 0 when a set has more than 4 nodes or more than maxg groups would be needed. */
SE_NI u32 sems_group(const u64 *set, u32 n, u8 *gid, u64 *grp, u32 maxg)
{
    u32 i, g, ng = 0, pc;
    for (pc = 4u; pc >= 1u; pc--)
        for (i = 0; i < n; i++) {
            u32 best = 0xFFFFFFFFu, bg = 0, c, k = sems_pc(set[i]);
            if (k > 4u || !k) return 0;
            if (k != pc) continue;
            for (g = 0; g < ng; g++) {
                u64 u = grp[g] | set[i];
                c = sems_pc(u);
                if (c <= 4u && c - sems_pc(grp[g]) < best) { best = c - sems_pc(grp[g]); bg = g; if (!best) break; }
            }
            if (best == 0xFFFFFFFFu) { if (ng == maxg) return 0; bg = ng++; grp[bg] = 0; }
            grp[bg] |= set[i]; gid[i] = (u8)bg;
        }
    return ng;
}
/* the batch node sets are sem_bn, the batch edge starts sem_er, the opposite vertices sem_op (the compact table, seam_model.c) */
SE_NI void sems_mask(struct sem_part *p)
{
    const struct sem_f *F; const u8 *bn; u64 m = 0; u32 i;
    if (p->tab) {
        F = sem_fa(p); bn = sem_bn(p);
        for (i = 0; i < 4u * p->nn; i++) if (bn[i] < 64u) m |= 1ull << bn[i];
        for (i = 0; i < p->nf; i++) m |= 1ull << (F[i].dom & 63u);
    }
    p->nmask[0] = (u32)m; p->nmask[1] = (u32)(m >> 32);
}

/* ---- build (first draw; the scratch is one transient allocation) ----------------------------------------------------------------- */
SE_NI u32 sems_build(struct sem_part *p, const struct sem_rec *r)
{
    u32 nv = *(const u32 *)(r->part + 0x58), ni = *(const u32 *)(r->part + 0x48);
    u32 prim = *(const u16 *)(r->part + 0x44), ib = *(const u32 *)(r->part + 0x50);
    u32 whn = 1, ehn = 1, shn = 1, bytes, scratch = 0, t, k, ne = 0, keep = 0, reason = 3, ns = 0, ng, start = se_tsc(), hash = 0, nf = 0;
    const u8 *vd = (const u8 *)(r->data | 0x80000000u); const u16 *ix;
    u16 *weld, *wh; u32 *eh, *sh, *eset, *eopp; struct sem_re *raw; struct sem_e *dst; struct sem_rf *rf; u64 *sets, *grp; u8 *gid; u16 cnt[SEMS_MAXB + 1u], at[SEMS_MAXB + 1u];
    u32 am = sem_bamap + 1u > 1u ? sem_bamap : 0u; struct sem_as as;
    if (!nv || nv > SE_MAXV || !ni || ni > 20000u || prim > 1u || !se_readable(ib, 8u)) goto out;
    if (am && !sem_asetup(sem_bsh, &as)) { seam_rst[SR_ANR]++; sem_bfail = 1; reason = 0; goto out; }
    ix = (const u16 *)*(const u32 *)(ib + 4u);
    if (!se_readable((u32)ix, (prim ? ni + 2u : ni * 3u) * 2u) ||
        r->data + nv * 32u > 0x8000000u || !se_readable((u32)vd, nv * 32u)) goto out;
    while (whn < 2u * nv) whn <<= 1;
    while (ehn < 6u * ni) ehn <<= 1;
    while (shn < 6u * ni) shn <<= 1;
    /* weld u16[nv] | wh u16[whn] | eh u32[ehn] | raw edges | per raw edge its set id u32 | set hash u32[shn] | sets u64[3 ni] | gid u8[3 ni] | groups | raw faces */
    bytes = ((2u * nv + 2u * whn + 3u) & ~3u) + 4u * ehn + ni * 3u * (sizeof(struct sem_re) + 8u) + 4u * shn + ni * 3u * 8u + ((ni * 3u + 7u) & ~7u) + 8u * SEMS_MAXB + ni * sizeof(struct sem_rf);
    scratch = se_kalloc(bytes, 4u); if (!scratch) { seam_kst[SK_SCR]++; seam_rst[SR_SCR]++; reason = 0; goto out; }
    if (bytes > seam_bst[SB_SCRPEAK]) seam_bst[SB_SCRPEAK] = bytes;
    se_zero32((u32 *)scratch, (bytes + 3u) >> 2);
    weld = (u16 *)scratch; wh = weld + nv; eh = (u32 *)(scratch + ((2u * nv + 2u * whn + 3u) & ~3u));
    raw = (struct sem_re *)(eh + ehn); eset = (u32 *)(raw + 3u * ni); eopp = eset + 3u * ni; sh = eopp + 3u * ni; sets = (u64 *)(sh + shn);
    gid = (u8 *)(sets + 3u * ni); grp = (u64 *)((u32)gid + ((ni * 3u + 7u) & ~7u)); rf = (struct sem_rf *)(grp + SEMS_MAXB);
    for (t = 0; t < nv; t++) {
        const u32 *v = (const u32 *)(vd + 32u * t); u32 h, i, a, b; s32 w;
        if (!sems_vtx((const u8 *)v, &a, &b, &w)) { reason = 3; goto out; }
        for (k = 0; k < 3u; k++) if (!(se_f(v[k]) > -1e5f && se_f(v[k]) < 1e5f)) goto out;
        hash = se_sum(hash, v, 32u);
        h = (v[0] * 73856093u ^ v[1] * 19349663u ^ v[2] * 83492791u ^ v[7]) & (whn - 1u);
        while ((i = wh[h])) {
            const u32 *q = (const u32 *)(vd + 32u * (i - 1u));
            if (q[7] == v[7] && !se_ne32(q, v, 3)) break;
            h = (h + 1u) & (whn - 1u);
        }
        if (!i) wh[h] = (u16)(t + 1u), i = t + 1u;
        weld[t] = (u16)(i - 1u);
    }
    for (t = 0; t < ni; t++) {
        u32 j = prim ? t : 3u * t, a = ix[j], b = ix[j + 1u], c = ix[j + 2u], v[3], dom = 0, o[3];
        float n[3], d, normal[3], wt[6] = { 0 }; u32 nd[6], nn = 0, def = 0;
        if (a >= nv || b >= nv || c >= nv) goto out;
        if (prim && (t & 1u)) { k = b; b = c; c = k; }
        o[0] = a; o[1] = b; o[2] = c;                                 /* (the face's own vertices: their UVs) */
        a = weld[a]; b = weld[b]; c = weld[c];
        if (a == b || a == c || b == c) continue;
        if (!se_plane((const float *)(vd + 32u * a), (const float *)(vd + 32u * b), (const float *)(vd + 32u * c), n, &d)) continue;
        dec_normal(*(const u32 *)(vd + 32u * a + 12u), normal);
        if (se_dot3(n, normal) < 0.0f) { k = b; b = c; c = k; k = o[1]; o[1] = o[2]; o[2] = k; for (k = 0; k < 3u; k++) n[k] = -n[k]; d = -d; }
        v[0] = a; v[1] = b; v[2] = c;
        for (k = 0; k < 3u; k++) {                                    /* the dominant node: the largest summed weight */
            u32 x, y, q; s32 w; float fw;
            x = y = 0; w = 0; sems_vtx(vd + 32u * v[k], &x, &y, &w); fw = (float)w * (1.0f / 32767.0f);
            for (q = 0; q < nn && nd[q] != x; q++) ;
            if (q == nn) { nd[nn] = x; wt[nn++] = 0.0f; }
            wt[q] += y < 64u ? fw : 1.0f;
            if (y < 64u) {
                for (q = 0; q < nn && nd[q] != y; q++) ;
                if (q == nn) { nd[nn] = y; wt[nn++] = 0.0f; }
                wt[q] += 1.0f - fw;
            }
        }
        for (k = 1; k < nn; k++) if (wt[k] > wt[dom] || (wt[k] == wt[dom] && nd[k] < nd[dom])) dom = k;
        dom = nd[dom];
        def = nn > 1u ? SEMS_DEF : 0u;                                /* (the face's vertices are not all on one node) */
        se_cp3(rf[t].n, n); rf[t].d = d; rf[t].v0 = (u16)a; rf[t].dom = (u8)dom; rf[t].def = (u8)(def != 0u);
        for (k = 0; k < 3u; k++) {
            u32 x = v[k], y = v[(k + 1u) % 3u], lo = x < y ? x : y, hi = x ^ y ^ lo;
            u32 h = ((lo | hi << 16) * 2654435761u) & (ehn - 1u), i, af = am ? sem_aedge(&as, vd, o[k], o[(k + 1u) % 3u]) : 0u;
            struct sem_re *e;
            while ((i = eh[h])) {
                u32 ab = raw[i - 1u].ab;
                if (ab == (x | y << 16) || ab == (y | x << 16)) break;
                h = (h + 1u) & (ehn - 1u);
            }
            if (!i) {
                eh[h] = ++ne; e = &raw[ne - 1u]; e->ab = x | y << 16;
                e->fl = (u8)(SE_OPEN | def | af); e->f1 = e->f2 = (u16)t;
                eopp[ne - 1u] = v[(k + 2u) % 3u];
            } else {
                e = &raw[i - 1u]; e->fl |= (u8)af;
                if (!(e->fl & SE_OPEN)) { e->fl = (e->fl & ~SE_FLAT) | SE_NONMAN | SE_CREASE; continue; }
                e->fl &= ~SE_OPEN; e->fl |= (u8)def; e->f2 = (u16)t;
                eopp[i - 1u] |= v[(k + 2u) % 3u] << 16;
                if (rf[e->f1].dom != dom) e->fl |= SEMS_DEF;
                if ((e->ab & 0xFFFFu) == x) e->fl |= SE_INCONS | SE_CREASE;
                else if (se_dot3(rf[e->f1].n, n) > 0.99985f && rf[e->f1].dom == dom && !(e->fl & SEMS_DEF)) e->fl |= SE_FLAT;   /* (deforming faces fold: kept) */
                else if (se_dot3(rf[e->f1].n, n) < 0.8660254f) e->fl |= SE_CREASE;
            }
        }
    }
    sem_cvx(raw, ne, rf, vd);                                         /* concave plain edges dropped, concave creases marked */
    if (am) sem_afin(raw, ne);                                        /* alpha-failed edges dropped */
    /* distinct node sets of the kept edges */
    for (t = 0; t < ne; t++) {
        u64 m; u32 h, i;
        if (raw[t].fl & SE_FLAT) continue;
        m = sems_vmask(vd + 32u * (raw[t].ab & 65535u)) | sems_vmask(vd + 32u * (raw[t].ab >> 16));
        h = ((u32)m * 2654435761u ^ (u32)(m >> 32) * 40503u) & (shn - 1u);
        while ((i = sh[h]) && sets[i - 1u] != m) h = (h + 1u) & (shn - 1u);
        if (!i) { sets[ns++] = m; sh[h] = i = ns; }
        eset[t] = i - 1u; keep++; rf[raw[t].f1].used = rf[raw[t].f2].used = 1;
    }
    if (keep > SE_MAXE) { reason = 3; goto out; }
    for (t = 0; t < ni; t++) if (rf[t].used) rf[t].idx = (u16)nf++;       /* (the faces the kept edges name, in triangle order) */
    if (nf > SEM_MAXF) { seam_rst[SR_BIG]++; reason = 3; goto out; }
    sem_tfree(&p->tab); p->disk = p->wq = 0; sem_wbad(p);               /* keep S-HYB slots / kx through the entire rebuild */
    if (!p->kind) p->kx = (p->h.hyb | p->h.hvb) != 0u;                /* (a rigid part's fence-deferred edge VB stays tracked in h) */
    p->kind = 1; p->nn = 0; p->ne = 0; p->nf = 0; p->emax = 0.0f;     /* (no kept edge: a valid empty table, no chunk, nothing drawn) */
    if (!p->kx) p->bs[3] = 0.0f;                                      /* (the bind sphere is computed again at the next draw; unless
                                                                       * h holds S-HYB slots - their header's sphere is stale (DEAD): none) */
    if (keep) {
        u8 *bn; u16 *bs; struct sem_f *F; u32 g, *op;
        if (!(ng = sems_group(sets, ns, gid, grp, SEMS_MAXB))) { reason = 3; goto out; }
        for (g = 0; g < ng; g++) cnt[g] = 0;
        for (t = 0; t < ne; t++) if (!(raw[t].fl & SE_FLAT)) cnt[gid[eset[t]]]++;
        p->nv = nv;
        if (!sem_talloc(&p->tab, sem_pbytes(1, ng, nf, keep, nv, 0u))) { seam_rst[SR_ARF]++; reason = 0; goto out; }
        p->nn = (u16)ng; p->nf = (u16)nf; p->ne = keep; bn = sem_bn(p); bs = sem_er(p); F = sem_fa(p); dst = sem_ea(p); op = sem_op(p);
        for (g = k = 0; g < ng; g++) {
            u32 q = 0, x;
            bs[g] = (u16)k; at[g] = (u16)k; k += cnt[g];
            for (x = 0; x < 64u; x++) if (grp[g] >> x & 1u) bn[4u * g + q++] = (u8)x;
            while (q < 4u) bn[4u * g + q++] = 0xFFu;
        }
        bs[ng] = (u16)k;
        for (t = 0; t < ni; t++) if (rf[t].used) sem_fq(&F[rf[t].idx], &rf[t], vd);
        for (g = 0; g < 2u; g++)                                       /* (per batch the interior edges last - a silhouette-only prefix) */
            for (t = 0; t < ne; t++) if (!(raw[t].fl & SE_FLAT) && raw[t].cv == g) {
                u32 j = at[gid[eset[t]]]++; dst[j].ab = raw[t].ab; dst[j].fw = sem_fw(&raw[t], rf); op[j] = eopp[t];
            }
        sem_elen(p, vd); sem_vcopy(p, vd);
    }
    p->kind = 1; p->nv = nv; sem_hash(r, &p->hash); sems_mask(p); semh_drop(p); p->state = 1; p->amap = am;
    sem_serial++; sem_dirty = 1; SEM_SK(SK_BUILD);
    if (p->had == 1u) seam_rst[SR_RBLD]++;
    if (SE_COUNT) { DEV_SCOPE(); seam_kst[SK_EDGES] += keep; seam_kst[SK_NBAT] += p->nn; }
    reason = 1;
out:
    if (scratch) GS_KFREE(scratch);
    sem_buildus += (se_tsc() - start) / (gov_tsc_us ? gov_tsc_us : 733u);
    if (reason != 1u) { p->state = reason; if (reason == 3u) SEM_SK(SK_BAD); }
    (void)hash;
    return reason;
}
/* ---- per frame: selection (stage 3) and the LV-S draw (stage 4) ------------------------------------------------------------------ */
/* per node of the drawn part: the composed clip matrix as COLUMNS (K[j] = column j of C = R x node, so a projection is 3 packed
 * multiply-adds, as se_projx; same products and sums per lane as the row form, bit for bit), the camera in bind space */
struct sems_nd { se_v4 K[4]; float cam[3]; u32 ok; float hi, lo, pad[2]; };   /* hi / lo : the margin bounds of the node's camera, sems_draw */
static struct sems_nd *sems_nd;                            /* 64 entries (the block sem_lists), 16-byte aligned */
/* the clip position of skinned vertex id: the blend of its nodes' composed rows, as LV-S blends the node rows (CPU: the line guard,
 * the axis, the bias class); the memo entry and the outcode as se_projx */
SE_HOT SE_NI u32 sems_projx(const struct se_fr *f, const u8 *vd, u32 id, struct se_mc *mc, u32 key, u32 stamp)
{
    S291_SCOPE(S9_PROJ);                                   /* #291 S0 (SK_PROJ) */
    const u8 *v = vd + SEM_VSS * id; const float *p = (const float *)v; u32 a = 0, b = 0, oc; s32 w = 32767;
    const struct sems_nd *na;
    se_v4 cv, t, W;
    sems_vsk(v + 12, &a, &b, &w);
    na = sems_nd + a;
    cv = na->K[0] * p[0] + na->K[1] * p[1] + na->K[2] * p[2] + na->K[3];
    if (b < 64u) {
        const struct sems_nd *nb = sems_nd + b;
        float wf = (float)w * (1.0f / 32767.0f);
        cv = wf * cv + (1.0f - wf) * (nb->K[0] * p[0] + nb->K[1] * p[1] + nb->K[2] * p[2] + nb->K[3]);
    }
    t = __builtin_shufflevector(cv, -cv, 0, 1, 4, 5); W = __builtin_shufflevector(cv, cv, 3, 3, 3, 3);
    oc = (u32)__builtin_ia32_movmskps((se_v4)(t > W));
    if (__builtin_ia32_movmskps(__builtin_ia32_cmpnleps(t, W * SE_GB)) || !(cv[3] >= SE_WMIN && cv[2] >= f->zlo && cv[2] <= cv[3])) oc |= 16u;
    *(se_v4 *)mc->c = cv;
    mc->v = key; mc->st = stamp | oc;
    SEM_SK(SK_PROJ);
    return oc;
}
SE_AI u32 sems_oc(const struct se_fr *f, const u8 *vd, u32 id, u32 stamp, se_v4 *c)
{
    struct se_mc *m = se_mc + (id & (SE_MCN - 1u));
    u32 key = id | 0x80000000u;
    u32 oc = m->v != key || ((m->st ^ stamp) & ~255u) ? sems_projx(f, vd, id, m, key, stamp) : m->st & 255u;
    *c = *(se_v4 *)m->c; return oc;
}
/* the homogeneous determinant of three clip positions' (x, y, w): its sign is the screen winding of the triangle (all w > 0) */
SE_AI float sems_det(se_v4 a, se_v4 b, se_v4 c)
{
    return a[0] * (b[1] * c[3] - b[3] * c[1]) - a[1] * (b[0] * c[3] - b[3] * c[0]) + a[3] * (b[0] * c[1] - b[1] * c[0]);
}
/* D = -det(rows x, y, w of world_to_clip) |n| (plane side of the camera): a face is front when D x hs > 0, hs = -sign det */
SE_NI float sems_hs(const struct se_fr *f)
{
    const float *x = f->R[0], *y = f->R[1], *w = f->R[3];
    float d = x[0] * (y[1] * w[2] - y[2] * w[1]) - x[1] * (y[0] * w[2] - y[2] * w[0]) + x[2] * (y[0] * w[1] - y[1] * w[0]);
    return d < 0.0f ? 1.0f : -1.0f;
}
/* the exact facing test of a deforming edge whose bind planes agree (both surely front or both surely back): the bind planes
 * may be wrong by more than the margin at a bend, so the skinned triangles are tested as the GPU gets them: the homogeneous (x, y, w)
 * determinant of each face's three clip positions, sign x hs = front. 1 = a silhouette after all; else, for a crease seen edge-on from
 * behind in bind space with a face front in the pose, *pb1 is cleared (the crease is drawn). Out of the select's loop so the loop's
 * registers are not spent on it (it runs for most edges of a character: its vertices get projected here, memoised per part).
 * the facing is a property of the FACE (a stored face is one triangle; an edge names its two faces: ), so it is computed
 * once per face per part and frame and kept in sem_fx (1 B per face, cleared by sems_draw): 1 known | 2 front | 4 all three w > 0; an edge
 * whose two faces are known with all w > 0 is decided in the select's loop (sems_exv) without a call. A face
 * has three edges: two of three determinants (and their twelve memo reads) go. The first edge that asks computes the determinant with ITS
 * winding of the face (a, b, opposite: a cyclic rotation of the triangle); the other edges of the face used their own rotation before,
 * which is the same determinant up to rounding: a face can now be judged differently only when it is edge-on on screen to within float
 * rounding (|D| ~ 1e-7 of its terms), and then it is judged the same way for all of its edges (before: possibly front for one edge and
 * back for another). The w test of the edge's two ends is implied when both faces have all w > 0; else the ends are read. */
#define SEMS_FX_FRONT 2u
#define SEMS_FX_POS   4u
SE_AI u32 sems_fxm(se_v4 ca, se_v4 cb, se_v4 co, float hs)
{
    return 1u | (sems_det(ca, cb, co) * hs > 0.0f ? SEMS_FX_FRONT : 0u) | (ca[3] > 0.0f && cb[3] > 0.0f && co[3] > 0.0f ? SEMS_FX_POS : 0u);
}
/* the memo's verdict for an edge whose two faces are known (m1, m2): 1 = a silhouette; else *pb1 may be cleared (see above). pos = both
 * ends' w > 0 (implied when both faces have all w > 0) */
SE_AI u32 sems_exv(u32 m1, u32 m2, u32 pos, u32 w, u32 b2, u32 *pb1)
{
    if (((m1 ^ m2) & SEMS_FX_FRONT) && pos) { SEM_SK(SK_EXACT); return 1; }
    if ((w & SEM_E_CREASE) && *pb1 && b2 && ((m1 | m2) & SEMS_FX_FRONT)) *pb1 = 0;
    return 0;
}
/* a face of the edge is not known yet (or a w is not positive): the ends once, the opposite vertex of each unknown face */
SE_NI u32 sems_exact(const struct se_fr *f, const u8 *vd, u32 ab, u32 o, u32 w, u32 b2, u32 stamp, float hs, u32 *pb1)
{
    S291_SCOPE(S9_FACEX);                                  /* #291 S0: inclusive of the projections it triggers */
    se_v4 ca, cb, co; u8 *x1 = sem_fx + SEM_E_F1(w), *x2 = sem_fx + SEM_E_F2(w); u32 m1 = *x1, m2 = *x2;   /* (bits 8 / 16 / 32: the bind classes, kept) */
    sems_oc(f, vd, ab & 65535u, stamp, &ca); sems_oc(f, vd, ab >> 16, stamp, &cb);
    if (!(m1 & 1u)) { sems_oc(f, vd, o & 65535u, stamp, &co); *x1 = (u8)(m1 |= sems_fxm(ca, cb, co, hs)); SEM_SK(SK_FACEX); S291_X(S9X_FACEX); }
    if (!(m2 & 1u)) { sems_oc(f, vd, o >> 16, stamp, &co); m2 = *x2; *x2 = (u8)(m2 |= sems_fxm(cb, ca, co, hs)); SEM_SK(SK_FACEX); S291_X(S9X_FACEX); }
    return sems_exv(m1, m2, ca[3] > 0.0f && cb[3] > 0.0f, w, b2, pb1);
}
/* the margin classes of a face, set once per face by sems_draw's face pass (sem_fx bits, beside the exact memo's 1 / 2 / 4):
 * SEMS_FX_F / _B = surely front / surely back by the 2 deg margin for EVERY vertex of the part, SEMS_FX_AMB = the margin depends on the
 * edge's vertex (computed per edge, as before), none = within the margin for every vertex (neither front nor back).
 * The margin test of is s^2 > K2 |c - pa|^2 with pa the edge's first end; every bind position lies in the part's bounding
 * sphere (p->bs), so |c - pa| is within [D - R, D + R] of the node camera's distance D to the centre: s^2 above K2 (D + R)^2 passes for
 * any pa, s^2 at or under K2 (D - R)^2 fails for any pa (0.1% slack for the rounding of D / R / the per-edge sum). Only faces within
 * about 2 deg x (1 +- R / D) of grazing are left to the per-edge test: the decisions are those of , edge for edge, without the
 * two view vectors (and the vertex read) per tested edge. */
#define SEMS_FX_F     8u
#define SEMS_FX_B     16u
#define SEMS_FX_AMB   32u
SE_AI u32 sems_marg(const float *c, const float *pa, float s)
{
    float v[3], vv; u32 k;
    for (k = 0; k < 3u; k++) v[k] = c[k] - pa[k];
    vv = se_dot3(v, v);
    return s * s > SEMS_K2 * vv ? (s > 0.0f ? SEMS_FX_F : s < 0.0f ? SEMS_FX_B : 0u) : 0u;
}
/* the bounding sphere of the part's bind positions (once per table, at its first draw): centre of the box, the largest distance */
SE_NI void sems_bsph(struct sem_part *p, const u8 *vd)
{
    float lo[3] = { 1e30f, 1e30f, 1e30f }, hi[3] = { -1e30f, -1e30f, -1e30f }, d[3], r2 = 0.0f, q; u32 i, k;
    for (i = 0; i < p->nv; i++) {
        const float *v = (const float *)(vd + SEM_VSS * i);
        for (k = 0; k < 3u; k++) { if (v[k] < lo[k]) lo[k] = v[k]; if (v[k] > hi[k]) hi[k] = v[k]; }
    }
    p->bs[3] = -1.0f;
    for (k = 0; k < 3u; k++) { p->bs[k] = 0.5f * (lo[k] + hi[k]); if (!(lo[k] >= -1e6f && hi[k] <= 1e6f)) return; }
    for (i = 0; i < p->nv; i++) {
        const float *v = (const float *)(vd + SEM_VSS * i);
        for (k = 0; k < 3u; k++) d[k] = v[k] - p->bs[k];
        q = se_dot3(d, d); if (q > r2) r2 = q;
    }
    p->bs[3] = sse_sqrt(r2) * 1.001f + 1e-4f;
}
/* the face pass of sems_draw: every face once against its dominant node's camera, + its margin class (see sems_marg), which also clears the exact memo.
 * #304: four faces at a time, the three steps of each (dot, class, store) written as one step over all four. The old one-face loop was bound by its own
 * dependency chain (about 40 cycles per face on hardware, the same for a branchless or an MMX body: #304 measurements), and the core's window (40 uops) holds
 * one face, so the faces never overlapped; four independent chains side by side do. The arithmetic per face is exactly the old one (bit-identical fs / fx). */
SE_AI u32 sems_fcls(float s, float q, const struct sems_nd *nd)
{
    return q > nd->hi ? (s > 0.0f ? SEMS_FX_F : SEMS_FX_B) : q > nd->lo ? SEMS_FX_AMB : 0u;
}
SE_AI void sems_fpass4(u32 nf, const struct sem_f *F)
{
    u32 x = 0; float *fs = sem_fs; u8 *fx = sem_fx;
    for (; x + 4u <= nf; x += 4u) {
        const struct sem_f *g = F + x;
        const struct sems_nd *n0 = sems_nd + (g[0].dom & 63u), *n1 = sems_nd + (g[1].dom & 63u), *n2 = sems_nd + (g[2].dom & 63u), *n3 = sems_nd + (g[3].dom & 63u);
        float s0, s1, s2, s3, q0, q1, q2, q3;
        if (!SE_NOPF) { __builtin_prefetch(g + 12); __builtin_prefetch(g + 16); }   /* (the face stream, 12 B faces) */
        s0 = sem_fd(g, n0->cam); s1 = sem_fd(g + 1, n1->cam); s2 = sem_fd(g + 2, n2->cam); s3 = sem_fd(g + 3, n3->cam);
        q0 = s0 * s0; q1 = s1 * s1; q2 = s2 * s2; q3 = s3 * s3;
        fs[x] = s0; fs[x + 1u] = s1; fs[x + 2u] = s2; fs[x + 3u] = s3;
        fx[x] = (u8)sems_fcls(s0, q0, n0); fx[x + 1u] = (u8)sems_fcls(s1, q1, n1); fx[x + 2u] = (u8)sems_fcls(s2, q2, n2); fx[x + 3u] = (u8)sems_fcls(s3, q3, n3);
    }
    for (; x < nf; x++) {
        const struct sems_nd *nd = sems_nd + (F[x].dom & 63u); float s = sem_fd(&F[x], nd->cam);
        fs[x] = s; fx[x] = (u8)sems_fcls(s, s * s, nd);
    }
}
#ifdef TELEM
/* #304 S1 (dev only, TELEM): the face pass of sems_draw split out. The cold pass is timed in S9_CAL; S304_WARM runs it a second time (S9_S7E) and counts,
 * per frame, faces / faces read by sems_select (bit 64 of sem_fx, set by S304_TOUCH) per margin class, packed 16 + 16 bits in the free S9X_SITE0..4
 * (0x7E530's per-site counts are dropped in src/dev/s291.c): SITE0 all, SITE1 front, SITE2 back, SITE3 ambiguous, SITE4 none (lo = faces, hi = read). */
#define S304_TOUCH(i) do { if (s291_on) sem_fx[i] |= 64u; } while (0)
/* #304 A/B (dev only, after the real pass so the face stream is warm for both): the OLD one-face loop (cycles summed in S9X_S7ENODES) and the new pass again (S9_S7E) */
static __attribute__((noinline)) void s304_warm(const struct sem_part *p, const struct sem_f *F)
{
    u32 t0, x, nf = p->nf; float *fs = sem_fs; u8 *fx = sem_fx;
    t0 = rdtsc32();
    for (x = 0; x < nf; x++) {
        const struct sems_nd *nd = sems_nd + (F[x].dom & 63u); float s, q;
        if (!SE_NOPF && !(x & 1u)) __builtin_prefetch(&F[x + 12u]);
        s = sem_fd(&F[x], nd->cam); q = s * s;
        fs[x] = s;
        fx[x] = (u8)(q > nd->hi ? (s > 0.0f ? SEMS_FX_F : SEMS_FX_B) : q > nd->lo ? SEMS_FX_AMB : 0u);
    }
    s291_x[S9X_S7ENODES] += rdtsc32() - t0;
    t0 = rdtsc32();
    sems_fpass4(nf, F);
    s291_n[S9_S7E]++; s291_c[S9_S7E] += rdtsc32() - t0;
}
static __attribute__((noinline)) void s304_end(u32 nf)
{
    u32 x, c[5] = { 0, 0, 0, 0, 0 }, t[5] = { 0, 0, 0, 0, 0 };
    for (x = 0; x < nf; x++) {
        u32 b = sem_fx[x], k = b & SEMS_FX_F ? 1u : b & SEMS_FX_B ? 2u : b & SEMS_FX_AMB ? 3u : 4u;
        c[k]++; t[k] += b >> 6 & 1u; c[0]++; t[0] += b >> 6 & 1u;
    }
    for (x = 0; x < 5u; x++) s291_x[S9X_SITE0 + x] += c[x] | t[x] << 16;
}
#define S304_WARM(p, F) do { if (s291_on) s304_warm(p, F); } while (0)
#define S304_END(nf) do { if (s291_on) s304_end(nf); } while (0)
#else
#define S304_TOUCH(i) do { } while (0)
#define S304_WARM(p, F) do { } while (0)
#define S304_END(nf) do { } while (0)
#endif
/* one batch's edges into the 8 lists: the face test on each face's dominant node with the 2 deg margin (a face is front / back only when
 * it is more than 2 deg from grazing; a silhouette candidate = not both surely front and not both surely back), creases while a face may
 * be front, open boundary edges always; then the line guard, the axis and the bias class as the rigid select.
 * the edge stream is prefetched, the exact test is sems_exact, the class-3 threshold and the transparent flag are read once.
 * the faces' margin classes and exact facings come from sem_fx (per face, once); the view vector / the vertex are read only for
 * an ambiguous face and for the edges kept. The decisions are those of / 061, edge for edge. */
SE_HOT SE_NI u32 sems_select(const struct sem_part *p, const struct se_fr *f, const u8 *vd, u32 b, u32 stamp, float hs)
{
    u32 k, n = 0, nv = p->nv, tr = sem_tr, ls = sem_lsil, lq = sem_lq, nsk = 0, so = tr || ls; const u16 *bs = sem_er(p); const u32 *opp = sem_op(p) + bs[b];
    const u8 *el = lq ? sem_el(p) + bs[b] : 0;
    const struct sem_e *e = sem_ea(p) + bs[b], *end = sem_ea(p) + bs[b + 1u];
    const struct sem_f *F = sem_fa(p); const float *fs = sem_fs;   /* (the part's face distances, sems_draw's pass) */
    const u8 *fx = sem_fx; u32 ns = 0, *lab = sem_lab; u8 *ltg = sem_ltg;
    float k3th = SE_K3TH;
    for (k = 0; k < SE_NL; k++) se_cnt[k] = se_cnt2[k] = 0;
    se_mgd = 0;
    for (; e < end; e++, opp++) {
        const float *c1, *pa;
        u32 sil, a, bb, oa, ob, ax, cls, B1, B2 = 0, w, i1, i2, x1, x2;
        float s1, s2, dx, dy, v[3], vv, best;
        se_v4 ca, cb;
        if (el && *el++ < lq) { nsk++; continue; }                    /* (the length LOD, before the edge record is touched) */
        if (!SE_NOPF && e + 8 < end) __builtin_prefetch(e + 8);
        w = e->fw; i1 = SEM_E_F1(w); x1 = fx[i1]; S304_TOUCH(i1);
        if (so && (w & SEM_E_INT)) { SEM_T(seam_kst[SK_LODI] += (u32)(end - e)); break; }   /* the batch's interior
                                                                      * edges (stored last): a silhouette-only selection never draws them */
        a = e->ab & 65535u; bb = e->ab >> 16;
        if (a >= nv || bb >= nv) continue;
        pa = (const float *)(vd + SEM_VSS * a);
        if (x1 & SEMS_FX_AMB) x1 = (x1 & 7u) | sems_marg(sems_nd[F[i1].dom].cam, pa, fs[i1]);
        B1 = x1 & SEMS_FX_B;
        if (SEM_E_OPEN(w)) { if (tr) continue; sil = 0; i2 = i1; }    /* open: always kept (not on a transparent draw) */
        else {
            i2 = SEM_E_F2(w); x2 = fx[i2]; S304_TOUCH(i2);
            if (x2 & SEMS_FX_AMB) x2 = (x2 & 7u) | sems_marg(sems_nd[F[i2].dom].cam, pa, fs[i2]);
            B2 = x2 & SEMS_FX_B;
            sil = !(w & SEM_E_NOSIL) && !(x1 & x2 & SEMS_FX_F) && !(B1 && B2);
            if (!sil && (w & (SEM_E_DEF | SEM_E_NOSIL)) == SEM_E_DEF) {   /* the faces' exact facing, once per face (sem_fx) */
                SEM_SK(SK_EXACTT);
                sil = x1 & x2 & SEMS_FX_POS ? sems_exv(x1, x2, 1u, w, B2, &B1) : sems_exact(f, vd, e->ab, *opp, w, B2, stamp, hs, &B1);
            }
            if (!sil && (tr || ls || !((w & SEM_E_CREASE) && (!B1 || !B2)))) continue;   /* (transparent: silhouettes only; ls) */
        }
        oa = sems_oc(f, vd, a, stamp, &ca); ob = sems_oc(f, vd, bb, stamp, &cb);
        if (oa & ob & 15u) continue;
        if ((oa | ob) & 16u) { SEM_SK(SK_NEAR); continue; }          /* (not clipped: a skinned end is no position lerp) */
        dx = f->sx * (cb[0] * ca[3] - ca[0] * cb[3]); dy = f->sy * (cb[1] * ca[3] - ca[1] * cb[3]);
        ax = fabsf_(dx) < fabsf_(dy);
        c1 = sems_nd[F[i1].dom].cam; s1 = fs[i1]; s2 = fs[i2];
        for (k = 0; k < 3u; k++) v[k] = c1[k] - pa[k];
        vv = se_dot3(v, v); best = vv;
        if (!B1 && s1 * s1 < best) best = s1 * s1;
        if (!SEM_E_OPEN(w) && !B2 && s2 * s2 < best) best = s2 * s2;
        cls = SEM_CLS(best, vv, k3th);
        k = SE_LIST(ax, cls);
        if (se_cnt[k] + se_cnt2[k] >= SE_CAP) continue;
        if (sil) se_cnt[k]++; else se_cnt2[k]++;
        lab[ns] = e->ab; ltg[ns++] = (u8)(k | sil << 3); n++;   /* (staged in edge order, sem_lpack makes the lists) */
    }
    sem_lpack(ns);
    if (SE_COUNT) { DEV_SCOPE(); seam_kst[SK_TEST] += bs[b + 1u] - bs[b] - nsk; seam_kst[SK_LODS] += nsk; }
    return n;
}
static u32 sems_stamp;
static const float sems_nob[4] = { 0.0f, 0.0f, 0.0f, -1.0f };   /* no bind sphere (sems_draw: every face per edge) */
/* one skinned record: node states, then per batch the select, the LV-S constants (node blocks, ranks) and se_lines (se_lvs: LV-S rows) */
SE_NI u32 sems_draw(const struct sem_rec *r, const struct sem_part *p, const struct se_fr *f, u32 cap)
{
    const float *mats = (const float *)(sem_frame->nodes + r->nodes); const u8 *vd, *bn;   /* (vd, the table's vertex copy) */
    u64 m = (u64)p->nmask[0] | (u64)p->nmask[1] << 32; u32 n = 0, b, k, x, stamp, nn = 0; float hs; const float *bs;
#ifdef TELEM
    u32 cs = rdtsc32(), put0;                             /* the spike explainer's sections (5 setup, 3 select, 4 draw) */
#endif
    u32 s9t;                                               /* #291 S0 */
    if (!p->ne || !sems_nd) return 0;
    s9t = S291_T0();
    vd = sem_vp(p);
    hs = sems_hs(f);                                       /* (once per record, not per batch) */
    if (p->kx) bs = p->h.hbytes & SEMH_DEAD ? sems_nob : (const float *)p->h.hyb;   /* the sphere is in the S-HYB header (semh_n.sp;
                                                           * a stale header: none - every face per edge) */
    else { if (p->bs[3] == 0.0f) sems_bsph((struct sem_part *)p, vd); bs = p->bs; }   /* once per table (runtime only: not in the .smm) */
    for (x = 0; x < 64u; x++) {
        float C[4][4]; u32 i, j;
        if (!(m >> x & 1u)) continue;
        if (x >= r->nn || !sems_comp(f->R, f->cam, mats + SEM_NB * x, C, sems_nd[x].cam)) { SEM_SK(SK_BSKIP); return 0; }
        for (j = 0; j < 4u; j++) for (i = 0; i < 4u; i++) sems_nd[x].K[j][i] = C[i][j];   /* (the columns, for sems_projx) */
        {   /* the margin bounds of this node's camera over the part's bind sphere (no sphere: every face per edge) */
            float d[3], D, R = bs[3], lo;
            sems_nd[x].hi = 3e38f; sems_nd[x].lo = 0.0f;
            if (R > 0.0f) {
                for (j = 0; j < 3u; j++) d[j] = sems_nd[x].cam[j] - bs[j];
                D = sse_sqrt(se_dot3(d, d)); lo = D > R ? D - R : 0.0f;
                sems_nd[x].hi = SEMS_K2 * 1.001f * (D + R) * (D + R); sems_nd[x].lo = SEMS_K2 * 0.999f * lo * lo;
            }
        }
        nn++;
    }
    if (SE_COUNT) { DEV_SCOPE(); seam_kst[SK_NODES] += nn; seam_kst[SK_PARTS]++; seam_kst[SK_LODN] += sem_lsil; }
    S291_MEMO(mats, f->R, p->nmask[0], p->nmask[1]);       /* #291 S0 (A2): the part order's node-block memo hit rate */
    stamp = (++sems_stamp & 0xFFFFFFu) << 8;
    {                                                      /* every face once against its dominant node's camera; + its
                                                            * margin class (see sems_marg), which also clears the exact memo */
        const struct sem_f *F = sem_fa(p);
        u32 s304 = S291_T0();                              /* #304 S1: the face pass alone */
        sems_fpass4(p->nf, F);
        S291_T1(S9_CAL, s304);                             /* #304 S1 (S9_CAL: free while recording; the arm-time calibration is zeroed) */
    }
    bn = sem_bn(p);
    SEH(cs = rdtsc32() - cs; seh_f[SW_KSET] += cs; seh_seg(5u, cs, 0));
    S291_T1(S9_KSET, s9t);                                 /* #291 S0: sems_draw's setup (the node compositions + the face pass) */
    S304_WARM(p, sem_fa(p));                               /* #304 S1: the same pass again, cache-warm (S9_S7E), + the class counts */
    for (b = 0; b < p->nn && n < cap; b++) {
        float rows[12][4]; u32 q = 0, c0, sel;
        GPU_WAIT(u32 wc0 = gpu_wait_clock());
        SEM_PM0(); c0 = SE_COUNT ? dev_clock() : 0; sel = sems_select(p, f, vd, b, stamp, hs);
        if (SE_COUNT) { u32 c1 = dev_clock(); GPU_WAIT(sems_wcs += gpu_wait_clock() - wc0); DEV_SCOPE(); sems_cys += c1 - c0; SEH(seh_seg(3u, c1 - c0, 0); put0 = SEH_PUT());
#if !defined(TELEM) && !defined(PLAYTEST)
            c0 = c1;   /* release retains its original raw-TSC split (no dev scopes) */
#endif
        }
        SEM_PM1(10u);   /* (the selection's / the draws' cycles) */
        if (!sel) continue;
#if defined(TELEM) || defined(PLAYTEST)
        GPU_WAIT(wc0 = gpu_wait_clock());
        c0 = SE_COUNT ? dev_clock() : 0;
#endif
        sems_T[0] = sems_T[1] = sems_T[2] = 2.0f; sems_T[3] = 3.0f;   /* (2.0: no such node, above every PBYTE value) */
        for (k = 0; k < 4u; k++) {
            u32 nd = bn[4u * b + k];
            if (nd >= 64u) break;
            se_cpy32((u32 *)&rows[3u * q][0], (const u32 *)(mats + SEM_NB * nd), 12u); q++;   /* (the block holds Halo's rows already) */
            if (k) sems_T[k - 1u] = (3.0f * (float)nd - 1.5f) * (1.0f / 255.0f);
        }
        se_c(SE_HW_SN, &rows[0][0], 3u * q); se_lvsrows += 3u * q; se_rows_n += 3u * q;
        se_lvs = 1; n += se_lines(f, cap - n); se_lvs = 0;   /* (the stream is set once per record by sem_draw) */
        if (SE_COUNT) { c0 = dev_clock() - c0; GPU_WAIT(sems_wcd += gpu_wait_clock() - wc0); DEV_SCOPE(); sems_cyd += c0; SEH(seh_seg(4u, c0, put0)); }
        SEM_SK(SK_BATCH);
    }
    S304_END(p->nf);
    return n;
}
/* stage 5: the frame of a first-person record: its own rows (0x6F757's depth-hack upload) with a / b / zlo / the memo columns
 * recomputed; the x / y rows must still put the far frustum corners on the NDC corners (only depth may differ), else 0 (FPBAD) */
SE_NI u32 sem_fpframe(const struct se_fr *w, const float *rows, struct se_fr *f)
{
    float c[4], ex = 0.0f, d33, km; u32 i;
    *f = *w; memcpy(f->R, rows, sizeof f->R);
    for (i = 0; i < 16u; i++) if (!(rows[i] > -1e10f && rows[i] < 1e10f)) return 0;
    d33 = se_dot3(f->R[3], f->R[3]);
    if (!(d33 > 1e-20f)) return 0;
    f->a = se_dot3(f->R[2], f->R[3]) / d33; f->b = f->R[2][3] - f->a * f->R[3][3];
    for (i = 0; i < 4u; i++) {
        se_xf(f->R, FR_VERTS + 3 * i, c);
        if (!(c[3] > 0.0f)) return 0;
        ex = maxf(ex, maxf(fabsf_(fabsf_(c[0] / c[3]) - 1.0f), fabsf_(fabsf_(c[1] / c[3]) - 1.0f)));
    }
    if (!(ex < 0.01f)) return 0;
    km = SE_KOV ? se_f(SE_KOV) : SE_K3 > se_k[2] ? SE_K3 : se_k[2];
    f->zlo = km > 0.0f && km < 0.5f ? -f->b * km / (1.0f - km) : 0.0f;
    if (!(f->zlo > 0.0f)) f->zlo = 0.0f;
    se_frnorms(f);                                                    /* (+ the memo columns f->C) */
    return 1;
}
