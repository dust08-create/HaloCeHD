/* seam_hyb.c - S-HYB, the GEAA GPU HYBRID PATH (docs/modules/geaa.md;
 * "S-HYB format plan"). #included by seam_model.c (before sem_draw); every flavour (the debug colours: TELEM / PLAYTEST).
 *
 * WHAT. The rigid model lines' per-edge silhouette / crease test, bias class (depth pull) and LUT axis run in the vertex program (seam_gen.py
 * H2 / H1, seam_tab.h se_vs_h2 / se_vs_h1) on a static per-part EDGE VB; the CPU keeps the culler verdict, the node sphere test (sem_vis),
 * the screen-size LOD (a range cut: edges sorted by length) and one constant upload + <= 4 DrawVertices per node. skinned parts
 * too (semk_*, below: one VB per part, program HS, Halo's captured node rows in hw 60..183 restored after the frame's draws; design A2.2).
 *
 * FORMAT (per node; the node's quantisation frame: centre c = the node sphere's, R >= the sphere radius and every face plane's distance
 * from c, so positions q = (p - c) / R and plane distances d' = (d + n . c) / R lie in [-1, 1]):
 *   F2 (the default): 24 B / vertex, 48 B / edge = own position FLOAT3 + face normals n1, n2 NORMPACKED3 + (d1', d2')
 *      NORMSHORT2. The test is s = n . c39 + d' (the camera in the frame): the FACE-PLANE test, the same at both ends (no half fold).
 *   F1 (72 B / edge): end A FLOAT4 (A.w = which end), end B FLOAT3 + n1, n2 NORMPACKED3; s = n . (c39 - A).
 *   F1 serves the node size classes in the F1 mask (semh_f1m: default classes 5..7 = R >= 4 units, retained for its shared end-A class / explicit direction test; stores float positions in BOTH formats; telem poke seam_hyf: bit k = class k, 0x100 = every node, 0x200 = none).
 *   Size class = clamp(floor(log2 R) + 3, 0, 7) (R < 0.25 -> 0 .. R >= 16 -> 7).
 *   Edges of a node in four RANGES, each sorted by the table's length el[] descending (the length LOD = a prefix): 0 open (n2 = the edge
 *   direction (F2) / n1 (F1): only face 1 counts), 1 plain edges (silhouette candidates: convex - concave plain edges are not in
 *   the table), 2 convex manifold creases, 3 INTERIOR creases (non-manifold / inconsistent and, , concave: creases only, never a
 *   visible silhouette). Edges that can never be drawn (non-manifold without the crease flag) are not stored. A range row (c44) per draw
 *   enables silhouettes / creases, so a transparent record (silhouettes only), the screen-size levels (sem_lod: L1+ = ranges 0..2, a PREFIX,
 *   with the crease test off) and the budget's interior shed (SEM_FL_SIL) are the same VB with other constants / ranges.
 * MEMORY: the SAME pool and cap as the CPU tables (no new fixed buffer). : a part may hold BOTH
 *   kinds - the table stays after the conversion and the VB after a switch back, so a path switch never restreams / reconverts; the kind not
 *   not in use is not stamped (p->last / p->h.hlast stop) and the LRU drops it only when the pool needs room. The pool is sized for both
 *   (SEM_PBIG 1.5 MB). SAFETY NET when even that is exceeded: a conversion is admitted only if it fits WITHOUT
 *   evicting anything and leaves 1/4 of the cap free (semh_fit, up front, no allocation: CREF); while under 1/8 is free one unused VB
 *   per frame leaves (semh_hyg); after a refusal no other conversion this
 *   frame, then only once the pool freed what it needed (sem_fsum) or SEM_RETRY frames passed, the part itself SEM_RETRY frames later, and
 *   the edge floor semh_mine doubles (the large parts first; halved per quiet SEM_RETRY). A VB chunk may reuse a fence-aged hole of a wc block
 *   (sem_hfit: nothing live moves). Two chunks per part: the header (struct semh_n per node slot + el[] in VB order: CPU-read, a cached
 *   block) and the VB (GPU-read: a write-combined block - one block class per kind, sem_blk[].wc). The part record's rigid-unused bind
 *   sphere bs[4] holds the two slots (p->h: no record growth). GPU FENCE: a VB chunk drawn in frame N is never freed before frame N + 3 and
 *   write-combined blocks are compacted / drained only when no S-HYB draw happened for 3 frames (semh_dfr).
 * PER-PART SWITCH (never blank lines): a part draws S-HYB once its edge VB is resident, S-CPU while only its table is (the conversion is
 *   built FROM the resident table at the record, paced by 1000 us build budget: semh_brate estimates it), and S-HYB while its
 *   table streams back after a switch to S-CPU (both kinds stay; the unused one ages in the LRU).
 * PATH CHOICE (semh_path, every governor window): ADAPTIVE QUALITY off - over the target, the path with the lower predicted frame limit
 *   max(CPU, GPU) (any gain: no visual change; CPU-bound -> S-HYB when it helps, GPU-bound -> S-CPU when S-HYB's vertex work is on the
 *   bottleneck; the GPU span includes the wait for SEAM's CPU - seam_hyb_path). ADAPTIVE QUALITY on - the design
 *   4.3 rule: the path minimising max(CPU, GPU), switched only for a predicted gain > 10 % of the target or > 0.5 ms; and while that switch is
 *   pending / converting (seam_hyb_pend) the governor sheds nothing (gov.c: no lever, GEAA included, steps first). Both: two consecutive
 *   windows above max(0.5 ms, 0.5 % of the current frame), two windows' dwell after a switch (independent of fps);
 *   S-HYB -> S-CPU needs 2 % while CPU >= half the GPU span (hysteresis around the coupled-span boundary);
 *   under the target with S-CPU predicted <= 85 % of it -> back to S-CPU (less pool). The culler dimension of
 *   the design's (culler, SEAM) pair is fixed today (one culler path in the governor). Poke seam_hyb (every flavour): 0 auto, 1 S-CPU, 2 S-HYB.
 *   Cost model (priors from the HW 120 A/B, learned by EMA where measured): S-CPU CPU = semh_kc us per candidate edge (prior 0.424),
 *   S-CPU GPU = 0.104 us per drawn line (S1), S-HYB CPU = semh_kn us per node (prior 8.3), S-HYB GPU = SEMH_KV us per submitted vertex
 *   (prior 0.117 = HW 1060-1275 us / 10k vertices; telem poke seam_hyv = us per 10k vertices).
 * Counters seam_hyc[SH_*] (every flavour; hw.py `seam status` -> hybrid). */
/* / line positions need subpixel accuracy at weapon distance. Keep q in float, even on small parts: 11/11/10-bit packing
 * can shift a near crease 0.13 px, outside the 0.08 px side band. Face data stays packed; programs unchanged. */
static const u32 semh_decl2[] = { 0x20000000u, 0x40320000u, 0x40160001u, 0x40160002u, 0x40210003u, 0xFFFFFFFFu };   /* F2: FLOAT3 q, packed normals / distances; 48 B/edge */
static const u32 semh_decl1[] = { 0x20000000u, 0x40420000u, 0x40320001u, 0x40160002u, 0x40160003u, 0xFFFFFFFFu };   /* F1: FLOAT4 A (w = end), FLOAT3 B, packed normals; 72 B/edge */
static const u32 semk_decl[] = { 0x20000000u, 0x40320000u, 0x40160001u, 0x40160002u, 0x40410003u, 0x40440004u, 0xFFFFFFFFu };   /* F-S: FLOAT3 q, packed normals; 64 B/edge,
                                                                                 * v3 NORMSHORT4, v4 PBYTE4 (Halo's type-5 decl 0x1E1400 codes PBYTE2 0x24) */
/* the quantisers (shared with probe, seam_p2.c): round to nearest, NORMPACKED3 = 11 / 11 / 10 bits signed */
SE_AI s32 semh_q(float x, float k) { return (s32)(x * k + (x < 0.0f ? -0.5f : 0.5f)); }
SE_AI float semh_cl(float x) { return x > 1.0f ? 1.0f : x < -1.0f ? -1.0f : x; }
SE_NI u32 semh_np3(const float *n) { return ((u32)semh_q(semh_cl(n[0]), 1023.0f) & 0x7FFu) | ((u32)semh_q(semh_cl(n[1]), 1023.0f) & 0x7FFu) << 11 | ((u32)semh_q(semh_cl(n[2]), 511.0f) & 0x3FFu) << 22; }
SE_NI u32 semh_ns(float x) { return (u32)semh_q(semh_cl(x), 32767.0f) & 0xFFFFu; }
SE_AI struct semh_n *semh_nd(const struct sem_part *p) { return (struct semh_n *)p->h.hyb; }
SE_AI u8 *semh_el(const struct sem_part *p) { return (u8 *)(p->h.hyb + 48u * p->nn); }
SE_AI u32 semh_live(const struct sem_part *p) { return semh_hv(p) && !(p->h.hbytes & SEMH_DEAD); }
/* the edge VB of p leaves the pool now (fence-aged) or is marked stale and swept later (semh_sweep) */
SE_NI void semh_drop(struct sem_part *p)
{
    if ((p->kind && !p->kx) || (!p->h.hvb && !p->h.hyb)) return;      /* (a skinned part's h is its bind sphere unless kx) */
    if (occ_frame_no - p->h.hlast >= SEMH_AGE && occ_frame_no - p->h.hlast < 0x80000000u) {
        if (p->h.hvb) seam_hyc[SH_VBB] -= ((const u32 *)(p->h.hvb - 8u))[0];   /* (the pool chunks as the cap sees them: head + payload, 8 B rounded) */
        if (p->h.hyb) seam_hyc[SH_HDB] -= ((const u32 *)(p->h.hyb - 8u))[0];
        sem_tfree(&p->h.hvb); sem_tfree(&p->h.hyb); p->h.hbytes = 0; p->kx = 0;   /* (skinned: bs[3] = 0 - sems_bsph again) */
        return;
    }
    if (!(p->h.hbytes & SEMH_DEAD)) { p->h.hbytes |= SEMH_DEAD; semh_ndead++; seam_hyc[SH_DEFER]++; }
}
/* stale edge VBs whose fence passed (once per frame while any) */
SE_NI void semh_sweep(void)
{
    struct sem_part *p; u32 n = 0;
    for (p = sem_all; p; p = p->all)
        if (semh_hv(p) && (p->h.hbytes & SEMH_DEAD)) { semh_drop(p); if (semh_hv(p)) n++; }   /* (semh_hv - a skinned bs[3] = -1 has bit 31 set) */
    semh_ndead = n;
}
/* the range of a stored edge word: 0 open, 1 plain, 2 convex crease, 3 interior crease (non-manifold / concave: ); 4 = never drawn
 * (not stored) */
SE_AI u32 semh_rg(u32 w)
{
    if (SEM_E_OPEN(w)) return 0;
    if (w & SEM_E_INT) return w & SEM_E_CREASE ? 3u : 4u;             /* (SEM_E_CCV is only set on creases) */
    return w & SEM_E_CREASE ? 2u : 1u;
}
/* range rg of a record is not drawn: open edges on a transparent record; interior creases on a silhouette-only one (tr / L1+) */
SE_AI u32 semh_skip(u32 rg, u32 tr, u32 ls) { return (rg == 0u && tr) || (rg == 3u && (tr || ls)); }
SE_AI u32 semh_cls(float r) { union { float f; u32 u; } x = { .f = r }; s32 e = (s32)(x.u >> 23 & 255u) - 127 + 3; return e < 0 ? 0u : e > 7 ? 7u : (u32)e; }
/* one edge's two vertices into the VB (F2 / F1, hn: the node's frame); returns the next write position */
SE_NI u32 *semh_emit(u32 *vo, const struct semh_n *hn, float iR, const float *pa, const float *pb, const struct sem_f *g1, const struct sem_f *g2, u32 op)
{
    float n1v[3], n2v[3], d1, d2, qa[3], qb[3]; u32 kk, N1, N2;
    for (kk = 0; kk < 3u; kk++) {
        n1v[kk] = (float)g1->n[kk] * (1.0f / 32767.0f); n2v[kk] = (float)g2->n[kk] * (1.0f / 32767.0f);
        qa[kk] = (pa[kk] - hn->q[kk]) * iR; qb[kk] = (pb[kk] - hn->q[kk]) * iR;
    }
    d1 = (g1->d + se_dot3(n1v, hn->q)) * iR; d2 = (g2->d + se_dot3(n2v, hn->q)) * iR;
    if (op && !hn->fmt) {                                     /* F2 open edge: n2 = its direction (the axis), d2 unused */
        float l;
        for (kk = 0; kk < 3u; kk++) n2v[kk] = qb[kk] - qa[kk];
        l = se_dot3(n2v, n2v); l = l > 1e-30f ? sse_rsqrt(l) : 0.0f;
        for (kk = 0; kk < 3u; kk++) n2v[kk] *= l;
        d2 = 0.0f;
    }
    N1 = semh_np3(n1v); N2 = semh_np3(n2v);
    if (!hn->fmt) {
        u32 D = semh_ns(d1) | semh_ns(d2) << 16;
        se_cp3((float *)vo, qa); vo[3] = N1; vo[4] = N2; vo[5] = D;
        se_cp3((float *)(vo + 6), qb); vo[9] = N1; vo[10] = N2; vo[11] = D;
        return vo + 12;
    }
    for (kk = 0; kk < 2u; kk++, vo += 9) {
        se_cp3((float *)vo, qa); ((float *)vo)[3] = (float)kk;
        se_cp3((float *)(vo + 4), qb); vo[7] = N1; vo[8] = N2;
    }
    return vo;
}
/* the conversion's two chunks (th: the header, cached; tv: the VB, write-combined; pool sizes) fit WITHOUT evicting anything and
 * leave the free margin (1/4 of the cap: room for tables to build / stream - new parts first). A wc chunk needs room in a wc block (its bump or a hole: no
 * compaction inside the GPU fence) or a new block under the cap; evicting tables would only leave holes in cached blocks. 1 = fits. */
SE_NI u32 semh_fit(u32 th, u32 tv)
{
    u32 cap = sem_pcap(), k, okh = 0, okv = 0, add = 0, nb = 0, b = cap & ~0xFFFu;
    if (b > SEM_BLK) b = SEM_BLK;
    if (sem_live + th + tv + SEMH_MARGIN(cap) > cap) return 0;        /* (the margin stays free: new parts' tables come first) */
    for (k = 0; k < sem_nblk; k++) {
        u32 room = sem_blk[k].end - sem_blk[k].bump;
        if (!sem_blk[k].wc) okh |= room >= th || room + sem_blk[k].hole >= th;
        else okv |= room >= tv || sem_hfit(k, tv, 0);
    }
    if (!okh) { add += b < th ? (th + 0xFFFu) & ~0xFFFu : b; nb++; }
    if (!okv) { add += b < tv ? (tv + 0xFFFu) & ~0xFFFu : b; nb++; }
    return !nb || (sem_nblk + nb <= SEM_NBLK && sem_tblk + add <= cap && se_aused() + add <= se_budget());
}
/* a conversion's cost on the build budget's clock (failures too: ) */
SE_NI u32 semh_us(u32 t0) { u32 us = (se_tsc() - t0) / (gov_tsc_us ? gov_tsc_us : 733u); sem_buildus += us; return us; }
/* the stored edges n0..n1 of E (range < 4) by (range, el descending) into ix: ONE counting sort, the length LOD cut is a prefix of each range;
 * rc[] += the range counts; returns how many (shared by the rigid and the skinned conversion) */
SE_NI u32 semh_sort(const struct sem_e *E, const u8 *el, u32 n0, u32 n1, u32 *ix, u16 *rc)
{
    u16 cnt[1024]; u32 i, j, rg, at = 0;
    for (j = 0; j < 1024u; j++) cnt[j] = 0;
    for (i = n0; i < n1; i++) { rg = semh_rg(E[i].fw); if (rg < 4u) cnt[rg << 8 | (255u - el[i])]++; }
    for (j = 0; j < 1024u; j++) { u32 t = cnt[j]; cnt[j] = (u16)at; at += t; rc[j >> 8] = (u16)(rc[j >> 8] + t); }
    for (i = n0; i < n1; i++) { rg = semh_rg(E[i].fw); if (rg < 4u) ix[cnt[rg << 8 | (255u - el[i])]++] = i; }
    return at;
}
/* #179: a node's S-HYB radius = its stored sphere enlarged to cover every face plane's distance from the centre (q, d' in [-1, 1]).
 * The size pass and the emit pass of semh_build both take it from here, and the 72 / 48 B format is decided ONCE from it (fm[]):
 * the stored radius alone can be < 4 while this one is >= 4 (class 5 = F1), which sized 48 B and wrote 72 B per edge. */
SE_AI float semh_rr(const struct sem_f *F, u32 j0, u32 j1, const float *s)
{
    float R = s[3]; u32 j;
    for (j = j0; j < j1; j++) { float dd = fabsf_(sem_fd(&F[j], s)); if (dd > R) R = dd; }
    return R * 1.0001f + 1e-6f;
}
/* p's edge VB from its resident rigid table (state 1): header + VB chunks; 1 = built. the table STAYS (both kinds;
 * the LRU drops the unused one only when the pool needs room). 0 = not built: refused up front (CREF) or by the pool (CFAIL) - the caller
 * backs off. */
SE_NI u32 semh_build(struct sem_part *p)
{
    HL_SCOPE(HL_G_BUILD);                         /* #315: S-HYB edge VB build */
    u32 k, i, ne = 0, vbb = 0, hb, m = SEMH_F1M, *ix, t0 = se_tsc(); float rr[64];
    if (!p->tab || p->kind || !p->ne || !p->nn || p->nn > 64u || !sem_lfit(p->ne)) return 0;
    {   /* sizes: per node the stored edges x 48 / 72 B */
        const u16 *er = sem_er(p), *fr = sem_fr(p); const struct sem_e *E = sem_ea(p); const struct sem_f *F = sem_fa(p); const float *sp = sem_sp(p);
        for (k = 0; k < p->nn; k++) {
            u32 c = 0;
            for (i = er[k]; i < er[k + 1u]; i++) c += semh_rg(E[i].fw) < 4u;
            ne += c;
            rr[k] = sp[4u * k + 3u] > 0.0f && er[k] != er[k + 1u] ? semh_rr(F, fr[k], fr[k + 1u], sp + 4u * k) : 0.0f;   /* (0: no sphere / NaN / no edges: emits nothing, no bytes) */
            if (rr[k] > 0.0f) vbb += c * (((m >> 8) & 1u) || (m >> semh_cls(rr[k]) & 1u) ? 72u : 48u);
        }
    }
    if (!ne) { semh_us(t0); return 0; }
    hb = 48u * p->nn + ne;
    if (!semh_fit(((hb + 7u) & ~7u) + 8u, ((vbb + 7u) & ~7u) + 8u)) {          /* refused up front, nothing allocated / evicted */
        seam_hyc[SH_CREF]++; semh_rfr = occ_frame_no; semh_rneed = hb + vbb + 16u; semh_rfree = sem_fsum;
        semh_us(t0); return 0;
    }
    if (!sem_talk(&p->h.hyb, hb, 2u) || !sem_talk(&p->h.hvb, vbb, 3u)) {   /* (no eviction: semh_fit; a compaction may move p->tab: re-read below) */
        sem_tfree(&p->h.hyb); sem_tfree(&p->h.hvb); seam_hyc[SH_CFAIL]++;
        semh_rfr = occ_frame_no; semh_rneed = hb + vbb + 16u; semh_rfree = sem_fsum;
        semh_us(t0); return 0;
    }
    {
        const u16 *er = sem_er(p), *fr = sem_fr(p); const struct sem_e *E = sem_ea(p); const struct sem_f *F = sem_fa(p);
        const float *sp = sem_sp(p); const u8 *el = sem_el(p), *vp = sem_vp(p);
        struct semh_n *hn = semh_nd(p); u8 *ho = semh_el(p); u32 *vo = (u32 *)p->h.hvb, eb = 0, vob = 0;
        ix = sem_lab;
        for (k = 0; k < p->nn; k++, hn++) {
            float c[3], R = sp[4u * k + 3u], iR; u32 n0 = er[k], n1 = er[k + 1u], j, at;
            se_zero32((u32 *)hn, 12u);
            hn->eb = (u16)eb; hn->vo = vob;
            if (!(rr[k] > 0.0f)) continue;                                  /* (NaN too: as sized above) */
            se_cp3(c, sp + 4u * k);
            R = rr[k]; iR = 1.0f / R;                                       /* (the radius the size pass used) */
            se_cp3(hn->sp, sp + 4u * k); hn->sp[3] = sp[4u * k + 3u];
            se_cp3(hn->q, c); hn->q[3] = R;
            hn->cls = (u8)semh_cls(R); hn->fmt = (u8)(((m >> 8) & 1u) || (m >> hn->cls & 1u));    /* (same function of the same rr: the sized format) */
            seam_hyc[hn->fmt ? SH_N1 : SH_N2]++;
            at = semh_sort(E, el, n0, n1, ix, hn->rc);
            for (j = 0; j < at; j++) {
                const struct sem_e *e = E + ix[j]; u32 w = e->fw, op = SEM_E_OPEN(w);
                ho[eb + j] = el[ix[j]];
                vo = semh_emit(vo, hn, iR, (const float *)(vp + SEM_VSR * (e->ab & 65535u)), (const float *)(vp + SEM_VSR * (e->ab >> 16)),
                               &F[SEM_E_F1(w)], &F[op ? SEM_E_F1(w) : SEM_E_F2(w)], op);
            }
            eb += at; vob += at * (hn->fmt ? 72u : 48u);
        }
#ifdef TELEM
        if (vob != vbb) seam_hyc[SH_CFAIL]++;                     /* #179: written bytes must equal the allocation (never: counted if it ever does) */
#endif
    }
    p->h.hbytes = vbb; p->h.hlast = occ_frame_no;
    seam_hyc[SH_CONV]++; seam_hyc[SH_VBB] += ((const u32 *)(p->h.hvb - 8u))[0]; seam_hyc[SH_HDB] += ((const u32 *)(p->h.hyb - 8u))[0];
    {   /* the build's cost: the budget's clock , the rate for the next estimate (fast up, slow down) */
        u32 us = semh_us(t0), r = (us << 8) / ne;
        if (r > 8u * semh_brate + 64u) r = 8u * semh_brate + 64u;
        semh_brate = r > semh_brate ? r : semh_brate - ((semh_brate - r) >> 2);
    }
    return 1;                                                         /* Keep the resident table for switching paths without rebuilding. */
}
/* sem_find's part of the switch (record time): which kind this record draws with, conversions under the build budget, the other kind
 * dropped once the wanted one is resident; 1 = p is drawable (a table or a live edge VB) */
SEMK_CO u32 semk_build(struct sem_part *p);
SE_NI u32 semh_find(struct sem_part *p)
{
    if (p->kind && SEMK_OFF) return p->state == 1u;                  /* (telem A / B: skinned parts stay S-CPU) */
    if (semh_want && p->state == 1u && p->tab && !semh_live(p) && !semh_bad && p->ne >= semh_mine) {
        u32 est = (p->ne * semh_brate) >> 8, *rt = p->kind ? &p->rfr : &p->h.hbytes;   /* (the retry frame; a skinned part's h is its sphere:
                                                                      * rfr, unused while its table is resident) */
        if (semh_hv(p)) semh_drop(p);                                 /* (a stale one, fence-aged now or never drawn again) */
        /* never a failing conversion every frame - after a refusal none this frame, then only once the pool freed what it needed
         * (or SEM_RETRY frames passed); per part a SEM_RETRY cool-down (p->h.hbytes holds its retry frame while it has no VB) */
        if (!semh_hv(p) && (s32)(occ_frame_no - *rt) >= 0 && semh_rfr != occ_frame_no && (!sem_wnl || semh_wblk >= 8u) &&   /* (no part waits for its
                                                                      * table - at most 8 frames in a row: a part that waits for good never starves them) */
            (occ_frame_no - semh_rfr >= SEM_RETRY || sem_fsum - semh_rfree >= semh_rneed)) {
            if (sem_buildus < sem_bcap() && est <= sem_bcap() - sem_buildus) {
                u32 ok;
                p->last = occ_frame_no;                               /* (its table: never this frame's eviction victim) */
                RK(RK_CONV, ok = p->kind ? semk_build(p) : semh_build(p));
                if (!ok && !semh_hv(p)) {
                    *rt = (occ_frame_no + SEM_RETRY) & 0x7FFFFFFFu;
                    if (semh_rfr == occ_frame_no) { semh_mfr = occ_frame_no; semh_mine = semh_mine < SEMH_MINE ? SEMH_MINE : semh_mine < 4096u ? semh_mine << 1 : 4096u; }   /* (pool: large parts first) */
                }
            } else SEM_T(seam_hyc[SH_CWAIT]++);
        }
    }
    /*  S-CPU again keeps the edge VB too (both kinds: a switch back to S-HYB needs no conversion; the LRU drops it).
     * The switch back is PACED (cold S-CPU selections all in one frame were the switch-back spike): a part drawn S-HYB last frame keeps
     * drawing its VB until its release slot opens - slot = a hash of its id (0..SEMH_RELF - 1), open once semh_relk (frames since S-HYB
     * was last wanted) passed it: ~1/16 of the parts per frame, every part S-CPU within SEMH_RELF frames (the same answer for
     * every record of the part, no per-frame order dependence); once released it stays S-CPU (its VB ages) */
    if (semh_live(p) && !semh_want && p->state == 1u && p->tab && occ_frame_no - p->h.hlast <= 1u && semh_relk <= ((p->id * 0x9E3779B1u) >> 28)) {
        p->h.hlast = occ_frame_no; return 1;
    }
    if (semh_live(p) && (semh_want || p->state != 1u || !p->tab)) { p->h.hlast = occ_frame_no; return 1; }
    return p->state == 1u;
}
SE_AI u32 semh_use(const struct sem_part *p) { return semh_live(p) && !(p->kind && SEMK_OFF) && (semh_want || p->state != 1u || !p->tab || p->h.hlast == occ_frame_no); }
/* the vertex programs (created at the first S-HYB draw; a failure turns the path off for the session) */
static const u32 *const semh_vsd[3][2] = { { semh_decl2, se_vs_h2 }, { semh_decl1, se_vs_h1 }, { semk_decl, se_vs_hs } };   /* (+ HS) */
SE_NI u32 semh_vsok(void)
{
    u32 h, k;
    if (semh_bad) return 0;
    for (k = 0; k < 3u; k++) if (!semh_vs[k]) { h = 0; if (SE_CREATEVS(semh_vsd[k][0], semh_vsd[k][1], &h, 0) || !h) { semh_bad = 1; return 0; } semh_vs[k] = h; }
    return 1;
}
/* the edges of range rg with el >= lq (the length LOD: a prefix of the range, el descending) */
SE_AI u32 semh_cut(const u8 *el, u32 n, u32 lq)
{
    u32 lo = 0, hi = n;
    if (!lq) return n;
    while (lo < hi) { u32 m = (lo + hi) >> 1; if (el[m] >= lq) lo = m + 1u; else hi = m; }
    return lo;
}
/* the rows both S-HYB programs share, c45..c50 (o = &c45): the screen rows, the axis selects, the class thresholds, the pulls (one copy) */
SE_NI void semh_crow(const struct se_fr *f, float (*o)[4])
{
    float P[4]; u32 i;
    o[0][0] = f->sx; o[0][1] = -f->sy; o[0][2] = f->ox; o[0][3] = f->oy;
    o[1][0] = o[1][1] = 1.0f; o[1][2] = o[1][3] = 0.0f;
    o[2][0] = o[2][1] = -1.0f; o[2][2] = o[2][3] = 1.0f;
    o[3][0] = 0.0364f; o[3][1] = 0.00487f; o[3][2] = 0.000685f; o[3][3] = SE_K3TH;
    for (i = 0; i < 4u; i++) P[i] = f->b * (1.0f / (1.0f - se_kc(i)) - 1.0f);
    o[4][0] = P[0] - P[1]; o[4][1] = P[1] - P[2]; o[4][2] = P[2] - P[0]; o[4][3] = P[0];
    o[5][0] = 0.0f; o[5][1] = 1.0f; o[5][2] = P[3]; o[5][3] = 0.0f;
}
/* one node of an S-HYB part: constants c39..c50 and one DrawVertices per enabled range; dcr (debug) = draw only the ranges whose creases a
 * silhouette-only record skips (the interior shed shown in its colour). The caller composed f, culled the node sphere, ran sem_lod. Returns
 * the edges submitted. */
SE_NI u32 semh_node(const struct sem_part *p, const struct se_fr *f, u32 node, u32 *vs, u32 dcr)
{
    HL_SCOPE(HL_G_HNODE);                         /* #315: S-HYB per node constants + draws */
    const struct semh_n *hn = semh_nd(p) + node; const u8 *el = semh_el(p) + hn->eb;
    float c[12][4], R = hn->q[3]; u32 rg, at = 0, tot = 0, first = 1, tr = sem_tr, ls = sem_lsil, i, stride = hn->fmt ? 36u : 24u;
    static const float rngc[4][4] = { { 0.0f, 1.0f, -1e15f, 1.0f }, { 1.0f, 0.0f, 0.0f, 0.0f }, { 1.0f, 1.0f, 0.0f, 0.0f }, { 0.0f, 1.0f, 0.0f, 0.0f } };
    struct se_vbh *vh;
    if (!semh_vsok()) return 0;
    for (i = 0; i < 3u; i++) c[0][i] = (f->cam[i] - hn->q[i]) / R;
    c[0][3] = 1.0f;
    for (i = 0; i < 4u; i++) {
        c[1u + i][0] = f->R[i][0] * R; c[1u + i][1] = f->R[i][1] * R; c[1u + i][2] = f->R[i][2] * R;
        c[1u + i][3] = f->R[i][0] * hn->q[0] + f->R[i][1] * hn->q[1] + f->R[i][2] * hn->q[2] + f->R[i][3];
    }
    semh_crow(f, c + 6);
    for (rg = 0; rg < 4u; rg++) {
        u32 n = hn->rc[rg], k = semh_cut(el + at, n, sem_lq), j;
        const float *rc = rngc[rg]; float rw[4];
        at += n;
        if (!k) continue;
        if (dcr) { if (rg == 1u || (rg == 0u && tr)) continue; }      /* (debug: the ranges a silhouette-only record skips, creases on) */
        else if (semh_skip(rg, tr, ls)) continue;                     /* open edges: not on a transparent record; interior: no creases */
        for (j = 0; j < 4u; j++) rw[j] = rc[j];
        if (!dcr && rg == 2u && (tr || ls)) rw[1] = 0.0f;             /* creases: silhouettes only */
        if (dcr) { rw[0] = 0.0f; rw[1] = 1.0f; }
        if (first) {
            first = 0;
            if (*vs != semh_vs[hn->fmt]) {                    /* (loaded once per frame at its own slot, then Select only) */
                u32 h = semh_vs[hn->fmt], sl = hn->fmt ? 16u : 68u;
                if (!(semh_ld >> hn->fmt & 1u)) { SEMH_LOADVS(h, sl); semh_ld |= 1u << hn->fmt; }
                SEMH_SELVS(h, sl); *vs = h;
            }
            vh = &semh_vbh[semh_vbi ^= 1u]; vh->common = 0x100u; vh->data = (p->h.hvb + hn->vo) & 0x0FFFFFFFu; vh->lock = 0;
            GC_SETSTREAM(0, (u32)vh, stride); se_strm = 0;
            for (j = 0; j < 4u; j++) c[5][j] = rw[j];
            se_c(39u, &c[0][0], 12u); se_rows_n += 12u;
        } else { se_c(44u, rw, 1u); se_rows_n++; }
        SEMH_DRAWV(SE_LINELIST, 2u * (at - n), 2u * k);
        tot += k; seam_hyc[SH_DRAWS]++; if (SE_COUNT) { DEV_SCOPE(); seam_st[SM_DRAWS]++; }
    }
    if (tot) { seam_hyc[SH_NODES]++; seam_hyc[SH_EDGES] += tot; semh_dfr = occ_frame_no; }
    return tot;
}
/* ---- SKINNED S-HYB (design A2.2, format F-S, program HS: tools/seam_gen.py) ----------------------------------------------------
 * A skinned part's edges (its resident skinned table, seam_skin.c) as ONE edge VB: 32 B per vertex = the own bind position (FLOAT3 in the
 * part's quantisation box: centre c = the bind sphere's, R >= its radius and every face plane's distance from c), the two face normals, Halo's
 * own s16 weight + the two plane distances + the deforming flag (NORMSHORT4), the vertex's two nodes and the two faces' dominant nodes as
 * LOCAL palette indices (PBYTE4, 4 k + 2). Ranges and the length sort as rigid (open / non-manifold crease / crease / plain). The header
 * chunk: one struct semh_n (sp = the bind sphere - S-CPU's margin classes read it there while kx; q = the box; rc = the range counts;
 * cls = the palette size; fmt 2), the palette (Halo node of each local node, 32 B), el[] in VB order. Per frame the CPU only copies Halo's
 * captured rows  and computes each palette node's camera in bind space (no compose, no face / edge pass, no projection): the
 * vertex program skins the edge ends with those rows and tests the faces. hw 60.. hold the palette (4 rows per node) and go back to the
 * mirror after the frame's draws (semk_rest). Format refusals (KREF -> S-CPU for the part): palette > SEMK_NMAX nodes (one batch: the
 * constant room 60..183), R >= 4 units (legacy format guard, retained; only changes endpoint storage). */
SEMK_CO u32 semk_build(struct sem_part *p)
{
    u32 k, i, j, nk = 0, ne = 0, hb, vbb, t0 = se_tsc(), *ix, *vo; u8 lx[64];
    u64 m = (u64)p->nmask[0] | (u64)p->nmask[1] << 32; float sph[4], R;
    const u8 *vd; const struct sem_e *E; const struct sem_f *F;
    if (!p->tab || !p->ne || p->kx || !sem_lfit(p->ne)) return 0;
    vd = sem_vp(p); F = sem_fa(p); E = sem_ea(p);
    if (p->bs[3] == 0.0f) sems_bsph(p, vd);
    se_cpy32((u32 *)sph, (const u32 *)p->bs, 4u);
    for (k = 0; k < 64u; k++) if (m >> k & 1u) lx[k] = (u8)nk++;
    R = sph[3];
    for (j = 0; j < p->nf; j++) { float dd = fabsf_(sem_fd(&F[j], sph)); if (dd > R) R = dd; }   /* (q, d' in [-1, 1]) */
    R = R * 1.0001f + 1e-6f;
    if (nk > SEMK_NMAX || !(sph[3] > 0.0f) || semh_cls(R) >= 5u) { seam_hyc[SH_KREF]++; semh_us(t0); return 0; }
    for (i = 0; i < p->ne; i++) ne += semh_rg(E[i].fw) < 4u;
    if (!ne) { semh_us(t0); return 0; }
    hb = 48u + 32u + ne; vbb = 64u * ne;
    if (!semh_fit(((hb + 7u) & ~7u) + 8u, ((vbb + 7u) & ~7u) + 8u)) {
        seam_hyc[SH_CREF]++; semh_rfr = occ_frame_no; semh_rneed = hb + vbb + 16u; semh_rfree = sem_fsum;
        semh_us(t0); return 0;
    }
    p->h.hyb = p->h.hvb = 0;                                          /* (the slots were the sphere: kept in sph) */
    if (!sem_talk(&p->h.hyb, hb, 2u) || !sem_talk(&p->h.hvb, vbb, 3u)) {
        sem_tfree(&p->h.hyb); sem_tfree(&p->h.hvb); se_cpy32((u32 *)p->bs, (const u32 *)sph, 4u); seam_hyc[SH_CFAIL]++;
        semh_rfr = occ_frame_no; semh_rneed = hb + vbb + 16u; semh_rfree = sem_fsum;
        semh_us(t0); return 0;
    }
    p->kx = 1;
    {
        struct semh_n *hn = semh_nd(p); u8 *pal = (u8 *)(hn + 1), *ho = pal + 32; const u8 *el = sem_el(p); float iR = 1.0f / R;
        vd = sem_vp(p); F = sem_fa(p); E = sem_ea(p); ix = sem_lab; vo = (u32 *)p->h.hvb;   /* (a compaction may have moved the table) */
        se_cpy32((u32 *)hn->sp, (const u32 *)sph, 4u); se_cp3(hn->q, sph); hn->q[3] = R; hn->fmt = 2u; hn->cls = (u8)nk;
        for (k = 0; k < 64u; k++) if (m >> k & 1u) pal[lx[k]] = (u8)k;
        semh_sort(E, el, 0, p->ne, ix, hn->rc);
        for (j = 0; j < ne; j++) {
            const struct sem_e *e = E + ix[j]; u32 w = e->fw, op = SEM_E_OPEN(w), D, x;
            const struct sem_f *g1 = &F[SEM_E_F1(w)], *g2 = op ? g1 : &F[SEM_E_F2(w)];
            const u8 *va = vd + SEM_VSS * (e->ab & 65535u), *vb = vd + SEM_VSS * (e->ab >> 16), *v;
            float n1[3], n2[3], q[2][3], d1, d2; u32 N1, N2;
            ho[j] = el[ix[j]];
            for (k = 0; k < 3u; k++) {
                n1[k] = (float)g1->n[k] * (1.0f / 32767.0f); n2[k] = (float)g2->n[k] * (1.0f / 32767.0f);
                q[0][k] = (((const float *)va)[k] - sph[k]) * iR; q[1][k] = (((const float *)vb)[k] - sph[k]) * iR;
            }
            d1 = sem_fd(g1, sph) * iR; d2 = sem_fd(g2, sph) * iR;
            if (op) {                                                 /* open: n2 = the edge's direction (the axis), only face 1 counts */
                float l;
                for (k = 0; k < 3u; k++) n2[k] = q[1][k] - q[0][k];
                l = se_dot3(n2, n2); l = l > 1e-30f ? sse_rsqrt(l) : 0.0f;
                for (k = 0; k < 3u; k++) n2[k] *= l;
                d2 = 0.0f;
            }
            N1 = semh_np3(n1); N2 = semh_np3(n2);
            D = (4u * lx[g1->dom & 63u] + 2u) << 16 | (4u * lx[g2->dom & 63u] + 2u) << 24;
            for (x = 0, v = va; x < 2u; x++, v = vb, vo += 8) {
                u32 a = 0, b = 0; s32 wt = 32767;
                sems_vsk(v + 12, &a, &b, &wt);
                if (b >= 64u) { b = a; wt = 32767; }                  /* (one node: weight 1) */
                se_cp3((float *)vo, q[x]); vo[3] = N1; vo[4] = N2;
                vo[5] = ((u32)wt & 0xFFFFu) | semh_ns(d1) << 16; vo[6] = semh_ns(d2) | (w & SEM_E_DEF ? 0x7FFFu << 16 : 0u);
                vo[7] = (4u * lx[a] + 2u) | (4u * lx[b] + 2u) << 8 | D;
            }
        }
    }
    p->h.hbytes = vbb; p->h.hlast = occ_frame_no;
    seam_hyc[SH_KCONV]++; seam_hyc[SH_VBB] += ((const u32 *)(p->h.hvb - 8u))[0]; seam_hyc[SH_HDB] += ((const u32 *)(p->h.hyb - 8u))[0];
    {   /* (the build budget's rate: shared with the rigid conversions) */
        u32 us = semh_us(t0), r = (us << 8) / ne;
        if (r > 8u * semh_brate + 64u) r = 8u * semh_brate + 64u;
        semh_brate = r > semh_brate ? r : semh_brate - ((semh_brate - r) >> 2);
    }
    return 1;
}
/* one skinned record on S-HYB (the caller culled it and ran sem_lod; f = its frame: world or first person): the palette's rows in hw 60..
 * (Halo's 3 rows of each node as recorded - captured, - and the camera in the node's bind space in the box frame + its squared
 * length), the shared rows c39..c51, one DrawVertices per enabled range. Returns the edges submitted; 0 and nothing drawn when a palette node
 * has no usable rows (S-CPU's BSKIP rule) */
SE_NI u32 semk_draw(const struct sem_rec *r, const struct sem_part *p, const struct se_fr *f, u32 *vs)
{
    HL_SCOPE(HL_G_KDRAW);                         /* #315: S-HYB skinned record */
    static const float rngk[4][4] = { { 0.0f, 0.0f, -1e15f, 1.0f }, { 1.0f, 0.0f, 0.0f, 0.0f }, { 1.0f, 1.0f, 0.0f, 0.0f }, { 0.0f, 1.0f, 0.0f, 0.0f } };
    const struct semh_n *hn = semh_nd(p); const u8 *pal = (const u8 *)(hn + 1), *el = pal + 32;
    const float *mats = (const float *)(sem_frame->nodes + r->nodes);
    float c[13][4], nb[4u * SEMK_NMAX][4], iR = 1.0f / hn->q[3]; u32 nk = hn->cls, k, j, rg, at = 0, tot = 0, first = 1, tr = sem_tr, ls = sem_lsil, dfm = 0;
    struct se_vbh *vh;
    for (k = 0; k < nk; k++) {                                        /* the palette: 3 rows + (cam_bind - c) / R, |.|^2 */
        const float *mr = mats + SEM_NB * pal[k]; float v[3], s = mr[12], s2, *o = nb[4u * k + 3u];
        if (pal[k] >= r->nn || !(s > 1e-4f && s < 1e4f)) { SEM_SK(SK_BSKIP); return 0; }
        se_cpy32((u32 *)nb[4u * k], (const u32 *)mr, 12u);
        {   /* the pose deforms the part when a node's rotation is > 1 deg from the first node's: tr(Mk^T M0) < (1 + 2 cos 1 deg) sk s0 */
            const float *m0 = mats + SEM_NB * pal[0]; float t = 0.0f;
            for (j = 0; j < 12u; j++) if ((j & 3u) != 3u) t += mr[j] * m0[j];
            dfm |= t < 2.9996954f * s * m0[12];
        }
        for (j = 0; j < 3u; j++) v[j] = f->cam[j] - mr[4u * j + 3u];
        s2 = iR / (s * s);
        for (j = 0; j < 3u; j++) o[j] = (v[0] * mr[j] + v[1] * mr[4u + j] + v[2] * mr[8u + j]) * s2 - hn->q[j] * iR;
        o[3] = se_dot3(o, o);
    }
    se_cpy32((u32 *)c[0], (const u32 *)hn->q, 4u); se_cpy32((u32 *)c[1], (const u32 *)f->R, 16u);
    semh_crow(f, c + 6);
    c[12][0] = SEMK_K2; c[12][1] = dfm ? SEMK_KDEF - SEMK_K2 : 0.0f; c[12][2] = 255.0f; c[12][3] = -1.75f;   /* (the deforming edges' margin only
                                                                      * while the pose deforms: at rest the bind planes are exact) */
    for (rg = 0; rg < 4u; rg++) {
        u32 n = hn->rc[rg], kk = semh_cut(el + at, n, sem_lq); float rw[4];
        at += n;
        if (!kk || semh_skip(rg, tr, ls)) continue;                   /* open edges: not on a transparent record; interior: no creases */
        for (j = 0; j < 4u; j++) rw[j] = rngk[rg][j];
        if (rg == 2u && (tr || ls)) rw[1] = 0.0f;                      /* creases: silhouettes only */
        if (first) {
            first = 0;
            if (!semh_vsok()) return 0;
            if (*vs != semh_vs[2]) { GC_SETVS(semh_vs[2]); *vs = semh_vs[2]; semh_ld = 0; }   /* (HS at 0..87: H2 / H1 gone, ) */
            vh = &semh_vbh[semh_vbi ^= 1u]; vh->common = 0x100u; vh->data = p->h.hvb & 0x0FFFFFFFu; vh->lock = 0;
            GC_SETSTREAM(0, (u32)vh, 32u); se_strm = 0;
            se_cpy32((u32 *)c[5], (const u32 *)rw, 4u);
            se_c(39u, &c[0][0], 13u); se_c(60u, &nb[0][0], 4u * nk); se_rows_n += 13u + 4u * nk;
            if (semk_rw < 4u * nk) semk_rw = 4u * nk;
        } else { se_c(44u, rw, 1u); se_rows_n++; }
        SEMH_DRAWV(SE_LINELIST, 2u * (at - n), 2u * kk);
        tot += kk; seam_hyc[SH_DRAWS]++; if (SE_COUNT) { DEV_SCOPE(); seam_st[SM_DRAWS]++; }
    }
    if (tot) { seam_hyc[SH_KREC]++; seam_hyc[SH_KEDGES] += tot; semh_dfr = occ_frame_no; }
    return tot;
}
/* hw 60.. back to what the GPU held before SEAM's skinned draws (the mirror: g_c36 / sem_c36r / 0x278258, seam_model.c c36_hook): 0x7E530's
 * rows from Halo's buffer, 0x7B742's from the hook's copy; only the rows SEAM wrote. Once per frame, inside GOR_SEAM (constants have no D3D
 * shadow under PUREDEVICE: nothing to dirty) */
SEMK_CO void semk_rest(void)
{
    u32 n = semk_rw, x = g_c36[0] < n ? g_c36[0] : n, y = g_c36[1] < n ? g_c36[1] : n;
    const float *H = (const float *)0x278258u;
    semk_rw = 0;
    if (x) se_c(60u, H, x);
    if (y > x) se_c(60u + x, sem_c36r[x], y - x); else y = x;
    if (n > y) se_c(60u + y, H + 4u * y, n - y);
    seam_hyc[SH_RROWS] += n;
}
/* POOL HYGIENE (once per frame while under 1/8 of the cap is free): the oldest edge VB not drawn for 8 frames (the unused kind)
 * leaves, so a table build rarely has to evict inside its own frame (its build + the evictions were one spike) */
SE_NI void semh_hyg(void)
{
    struct sem_part *p, *q = 0; u32 cap = sem_pcap(), age, best = 7u;
    /* Conversion admission requires reserve + requested bytes. Reclaim one cold chunk per frame for
     * a recent request; never a table/edge VB used in the last 8 frames, never the writer's table. No cap growth,
     * no eviction in the conversion, no bypass of semh_fit. The normal LRU handles bookkeeping for both kinds. */
    if (semh_want && occ_frame_no - semh_rfr < SEM_RETRY && semh_rneed &&
        sem_live + SEMH_MARGIN(cap) + semh_rneed > cap && sem_evf < SEM_EVFR) {
        sem_evf++; RK(RK_EVICT, sem_evict_age(8u));
    }
    /* Freed space permits small parts again (a rigid refusal may have raised the shared floor to 4096). */
    if (semh_rneed && sem_fsum - semh_rfree >= semh_rneed) semh_mine = 1u;
    if (sem_live + (cap >> 3) <= cap) return;
    for (p = sem_all; p; p = p->all)
        if (semh_hv(p) && (age = occ_frame_no - p->h.hlast) > best && age < 0x80000000u) { q = p; best = age; }
    if (q) { RK(RK_EVICT, semh_drop(q)); seam_hyc[SH_EVICT]++; }
}
/* the frame's meters (sem_draw's end): EMA x 16 of the per-frame sums; the learned rates while a path runs */
SE_NI void semh_frame(void)
{
    HL_SCOPE(HL_G_HFRAME);                       /* #315: path meters */
    u32 k, tus = gov_tsc_us ? gov_tsc_us : 733u;
    semh_fc[0] /= tus; semh_fc[3] /= tus;                              /* (cycles -> us) */
    for (k = 0; k < 7u; k++) semh_ec[k] = semh_ec[k] - (semh_ec[k] >> 3) + (semh_fc[k] << 1);   /* (x 16, 1/8 per frame) */
    if (semh_fc[1] >= 64u) {
        /* fit the smoothed totals, not the mean of per-frame ratios. A quiet frame with
         * few cheap parts must not weigh as much as a busy battle frame (HW: rates 2-4x too low). */
        semh_kc = (float)semh_ec[0] / (float)semh_ec[1];
        semh_lr = (float)semh_ec[2] / (float)semh_ec[1];
    }
    if (semh_fc[4] >= 4u) semh_kn = (float)semh_ec[3] / (float)semh_ec[4];
    seam_hyc[SH_CUS] = semh_ec[0] >> 4; seam_hyc[SH_HUS] = semh_ec[3] >> 4;
    seam_hyc[SH_KC] = (u32)(s32)(semh_kc * 1000.0f); seam_hyc[SH_KN] = (u32)(s32)(semh_kn * 1000.0f);
    if (seam_hyb - 1u < 2u) semh_want = seam_hyb >> 1 & (semh_bad ^ 1u);   /* a forced path holds from the next frame, not only from the
                                                                      * governor's next window (gov off: never) */
    seam_hyc[SH_PATH] = semh_want; if (semh_fc[4]) seam_hyc[SH_FRAMES]++;
    seam_hyb_pend = (semh_hold != 0u) | (semh_want && seam_hyc[SH_LEFT] != 0u);
    seam_hyc[SH_PEND] = seam_hyb_pend;
    for (k = 0; k < 7u; k++) semh_fc[k] = 0;
    semh_fn = gov_pf_n;
    semh_hyg();
    if (semh_mine > 1u && occ_frame_no - semh_mfr >= SEM_RETRY) { semh_mine = semh_mine > SEMH_MINE ? semh_mine >> 1 : 1u; semh_mfr = occ_frame_no; }   /* (no refusal for a while) */
#ifdef TELEM
    if (!(occ_frame_no & 63u)) {                                       /* the working set both kinds need (WST + WSH KB) */
        struct sem_part *p; u32 wt = 0, wh = 0;
        for (p = sem_all; p; p = p->all) {
            u32 used = (p->state == 1u && occ_frame_no - p->last < 8u) || (semh_hv(p) && occ_frame_no - p->h.hlast < 8u);
            if (!used) continue;
            wt += sem_pb(p) + 8u;
            if (!p->kind && p->ne >= SEMH_MINE) wh += semh_live(p) ? (p->h.hbytes & ~SEMH_DEAD) + 48u * p->nn + p->ne + 16u : 49u * p->ne + 48u * p->nn + 16u;
        }
        seam_hyc[SH_WST] = wt >> 10; seam_hyc[SH_WSH] = wh >> 10;
    }
#endif
}
/* the CPU slow-down of stock-CPU emulation (telem g_slow_pm, per mille): SEAM's meters are native TSC us, the governor's CPU
 * time is slowed (HW 120: the model under-read the stock gain by ~1.9 x); release: 1. with region points (g_slow_mode bit 2,
 * default) the meters (se_tsc) already read slowed time: 1 (scaling them again would count the slow-down twice) */
#ifdef TELEM
#define SEMH_PM      ((tl_src.slow_pm && *tl_src.slow_pm > 1000u && !(tl_src.slow_mode && (*tl_src.slow_mode & 4u))) ? (float)*tl_src.slow_pm * 1e-3f : 1.0f)
#else
#define SEMH_PM      1.0f
#endif
/* Choose the converging path each 0.5 s governor window. aq is ADAPTIVE QUALITY;
 * cpu/gpu are window means in us, over/under compare limit to 92%/80% of target,
 * nfr is frame count (holds count windows). Return 0 S-CPU or 1 S-HYB.
 * Predict the WHOLE rigid cost of both paths, counting mixed-path parts once.
 * S-HYB CPU = semh_kn * S-CPU node count (semh_fc[6]); S-CPU uses measured
 * rigid us, including edge selection and per-record/node work.
 * Scale CPU delta by SEMH_PM. Include it in GPU span when CPU >= 2/3 GPU:
 * the line pass blends the finished frame and waits for SEAM CPU. Far ahead,
 * the GPU hides CPU work and only S-HYB vertex cost counts (e.g. 21 vs 11 ms).
 * Compare max(CPU,GPU) before/after on the bound resource. Both AQ modes need
 * max(0.5 ms, 0.5% of limit), plus AQ-off's 1% of target, for two consecutive
 * windows; this rejects sub-ms drift in long frames. Reverse hysteresis below
 * handles estimate noise near the coupled-span boundary. */
SE_NI u32 seam_hyb_path(u32 aq, u32 over, u32 under, u32 cpu, u32 gpu, u32 tgt, u32 nfr)
{
    float cus = (float)semh_ec[0] * (1.0f / 16.0f), ce = (float)semh_ec[1] * (1.0f / 16.0f), cl = (float)semh_ec[2] * (1.0f / 16.0f);
    float hus = (float)semh_ec[3] * (1.0f / 16.0f), hn = (float)semh_ec[4] * (1.0f / 16.0f), he = (float)semh_ec[5] * (1.0f / 16.0f);
    float cn = (float)semh_ec[6] * (1.0f / 16.0f);
    float dc, dg, c1, g1, l0, l1, thr; u32 cand = 0, want = semh_want, sw;
    if (semh_lock) semh_lock--;
    if (seam_hyb == 1u || seam_hyb == 2u || semh_bad || !g_seam_on || gov_pf_n - semh_fn > 2u) {   /* forced, or SEAM not drawing rigid parts */
        semh_hold = 0;
        want = seam_hyb == 2u && !semh_bad;
        goto set;
    }
    if (!want) {                                                       /* S-CPU now: every rigid part on S-HYB */
        dc = semh_kn * (hn + cn);
        dg = SEMH_KV * 2.0f * ce - 0.104f * cl;                         /* (the S-HYB parts' vertices are in the GPU time already) */
    } else {                                                           /* S-HYB now: every rigid part on S-CPU */
        dc = semh_kc * (he + ce);
        dg = 0.104f * (semh_lr * (he + ce) - cl) - SEMH_KV * 2.0f * he;
    }
    dc = (dc - cus - hus) * SEMH_PM;
    c1 = (float)cpu + dc; g1 = (float)gpu + dg;
    if (gpu && cpu * 3u >= gpu * 2u) g1 += dc;                         /* (the line pass waits for SEAM's CPU: see above) */
    if (c1 < 0.0f) c1 = 0.0f; if (g1 < 0.0f) g1 = 0.0f;
    l0 = (float)(cpu > gpu ? cpu : gpu); l1 = c1 > g1 ? c1 : g1;
    seam_hyc[SH_GAIN] = (u32)(s32)(l0 - l1);
    /* HW near the coupled-span boundary (CPU/GPU = 2/3), estimate noise
     * can erase the whole CPU delta and claim a reciprocal ~1 ms GPU saving.
     * Keep S-HYB through that ambiguity: returning to S-CPU needs 2% of the
     * frame while CPU is still >= half the GPU span. Far GPU-bound keeps the
     * original floor; real gains and the under-target memory tie still act. */
    thr = (want && cpu * 2u >= gpu ? 0.02f : 0.005f) * l0;
    if (!aq && thr < 0.01f * (float)tgt) thr = 0.01f * (float)tgt;
    if (thr < 500.0f) thr = 500.0f;
    if (over && l0 - l1 > thr) cand = 1;                               /* (AQ on: a significant gain, design 4.3) */
    if (!cand && want && under && l1 * 100.0f <= (float)tgt * 85.0f) cand = 1;   /* (tie-break: lower memory - S-CPU while it fits) */
    if (cand && !semh_lock) {
        semh_hold++;
        if (semh_hold >= SEMH_HOLD) { want ^= 1u; semh_hold = 0; semh_lock = SEMH_LOCK; seam_hyc[SH_SW]++; }
    } else semh_hold = 0;
set:
    sw = want != semh_want;
    semh_want = want;
    seam_hyb_pend = (semh_hold != 0u) | sw | (semh_want && seam_hyc[SH_LEFT] != 0u);   /* (the switch is this window's move: the governor sheds nothing in it) */
    return semh_want;
}
#if defined(TELEM) || defined(PLAYTEST)
static u32 sdb_hcr;                           /* the S-HYB record being drawn is the interior shed: its creases again in ORANGE */
/* the CYAN box (debug): the 12 edges of the cube around a record's world sphere s, through the clip ring with the world rows (LV-R) */
SE_NI u32 sdb_box(const struct se_fr *w, const float *s, u32 *vs)
{ DEV_SCOPE();
    u32 e, k; float pc[6];
    if (!se_cok) return 0;
    if (*vs != se_hr) { GC_SETVS(se_hr); *vs = se_hr; }
    for (k = 0; k < SE_NL; k++) se_ccn[k] = 0;
    for (e = 0; e < 12u; e++) {                                   /* edge e: along axis e / 4, the other two axes' signs from e & 3 */
        u32 ax = e >> 2, b0 = e & 1u, b1 = e >> 1 & 1u;
        for (k = 0; k < 3u; k++) {
            float sg = k == ax ? -1.0f : (k == (ax + 1u) % 3u ? (b0 ? 1.0f : -1.0f) : (b1 ? 1.0f : -1.0f));
            pc[k] = s[k] + sg * s[3]; pc[3u + k] = s[k] + (k == ax ? 1.0f : sg) * s[3];
        }
        se_cput(pc, 0);
    }
    sc_dcol(SDB_CYAN);
    return se_cdraw(w, 12u);
}
#else
#define sdb_hcr 0u
#define sdb_box(w, s, vs) 0u
#endif
#ifdef PLAYTEST
/* Playtest ini adapter: geaa_debug=N (legacy seam_debug=N), N 0..3 -> seam_dbg = N << 2.
 * Kept outside the geometric edge algorithm; ini_save writes only geaa_debug. */
void seam_ini(const u8 *b)
{ DEV_SCOPE();
    static const char k[] = "geaa_debug=", old[] = "seam_debug=";
    u32 i;
    while (*b) {
        for (i = 0; k[i] && b[i] == (u8)k[i]; i++) { }
        if (k[i]) for (i = 0; old[i] && b[i] == (u8)old[i]; i++) { }
        if (i == sizeof k - 1u && b[i] >= '0' && b[i] <= '3') seam_dbg = (u32)(b[i] - '0') << 2;
        while (*b && *b != 10u) b++;
        if (*b) b++;
    }
}
#endif
