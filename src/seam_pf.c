/* seam_pf.c - PREDICTIVE TABLE PREFETCH (#included by seam_model.c before sem_draw; every flavour, counters telem only).
 * A part gets its table only once Halo DRAWS it (sem_record -> sem_find). Here the parts of objects ABOUT to be drawn
 * are built / streamed first, with what the drawn parts left of the frame's 067 build / stream budget (sem_draw calls this after sem_bqrun)
 * and never by evicting (102's admission rules):
 *  - candidates (sem_pf: SEM_PFSL object slots a frame, round robin over Halo's object array [0x2FC6AC]; reused: the object's bounding
 *    sphere +0x50 / +0x5C (the culler's test input), Halo's own velocity +0x18 (world units per tick: object_reset_velocities 0x8CA80 zeroes
 *    it; root objects only - a child's is parent-relative), SEAM's world frame rows and its sphere cull sem_vis (frustum only, sem_cq)):
 *      class 4 = heading into view: the sphere moved SEM_PFT ticks along its velocity, inside the world rows EXTRAPOLATED the same time
 *                ahead (rows + kf x their change since the last frame: camera turn and move; kf = 0.25 s in frames, <= 12; a cut -
 *                forward rows > ~25 deg apart - is not extrapolated);
 *      class 3 = about to be visible: inside the current view cone SEM_PFK wider (x / y tangents 1 / 0.77 = 1.3 x);
 *      class 2 = spawned since the last frame (the array's next salt +0x32 moved: datum_new 0xA9330 under object_new 0x8FC90), anywhere;
 *      class 1 = inside the wide cone of the extrapolated rows.
 *    Objects under 2 px on screen are skipped (SEAM's floor sheds them anyway). interp.c's prev / cur state is NOT usable for motion: it holds
 *    only objects seen in the last 2 renders (ip_seen_on) and nothing at a steady 30 fps (ip_lazy) - exactly the objects not yet in view.
 *    REUSED instead (sem_pfdrawn): interp.c's seen table (obj_wrap -> ip_mark: Halo's render list this render) + the culler's verdict table
 *    (vt, occ_tests.c: visible verdicts only). In the render list and visible (or the culler off) = DRAWN this render: its parts went
 *    through sem_record already - skipped (else the frame's biggest drawn objects took every SEM_PFN slot), unless the predicted centre picks
 *    another LOD (the look-ahead below: class 4). In the render list but hidden by the culler = the culler's JUST-OCCLUDED set (in Halo's
 *    view, behind an occluder: it arrives when the occluder moves): class 3. (A partly occluded object, drawn with a scissor, has no visible
 *    verdict either: it counts as occluded - its walk finds nothing to do.)
 *  - the parts (sem_pfobj): render_model_parts 0xA2380's walk - each region's permutation (datum +0x130), the LOD Halo picks for the size
 *    (render_model 0xA26B0: 0x5A430's 2 K r / depth, K [0x2FED6C], depth the render camera's row 0x2FEC00.., x gov_lod_k as the asm lever
 *    does; the model's cutoffs +8..; under cutoff 0 nothing is drawn), and the LOD of the PREDICTED centre when it differs (an approaching
 *    object's next LOD part: each Halo LOD switch is a first-appearance build), the geometry's parts (0x68 B, flags bit 0 = not drawn),
 *    the part's shader under sem_record's own rule (sem_shk). Each part goes through sem_find in PREFETCH mode (sem_pfm = the class): no
 *    wait stamp, no queue offer, LRU / priority untouched, no S-HYB conversion; admitted only if the table fits leaving 1/4 of the pool free
 *    (sem_pfok; the build's allocation never evicts: sem_talk); the frame's one over-budget first-appearance build slot only for class 4.
 *  - map warm-up (sem_pfwarm): the .smm's tables (state 4 after sem_load: the parts this map drew in earlier sessions) stream while the pool
 *    is under half full, one per frame, leaving 2 read slots to drawn parts; a table never drawn (last 0) is the first to go - by the LRU, and
 *    here one per frame while the pool has less than 1/4 free (S-HYB conversions need their 1/8: sem_pfdrop).
 * GPU occlusion queries for predicted objects (step 2) are not done: optional, not cheap here (the culler has no per-object query
 * path to reuse). */
/* (PF_CO, pf.c: noinline + Os - once-per-frame code, release tight) */
#define SEM_PFK   0.7692308f                  /* 1 / 1.3: the wide cone */
#define SEM_PFT   7.5f                        /* the look-ahead in ticks (0.25 s) */
#define SEM_PFSL  128u                        /* object slots tested per frame */
#define SEM_PFN   6u                          /* the frame's best candidates served */
#define SEM_PFOPS 3u                          /* prefetch builds / streams per frame at most */
u32 seam_pf_on = 1u;                           /* every flavour (a word like seam_bnew): 0 = no prefetch / warm-up (A / B: tests/emu_gpu.py 104, HW) */
static float sem_pfr[4][4]; static u32 sem_pff, sem_pfi, sem_pfsalt, sem_pfwn;
/* p's table may come now without evicting: it fits (sem_cfits) and 1/4 of the cap stays free */
PF_CO u32 sem_pfok(const struct sem_part *p, const struct sem_rec *r)
{
    u32 cap = sem_pcap(), t = (p->state == 4u ? sem_pb(p) : 40u * *(const u32 *)(r->part + 0x48) + 1024u) + 16u;
    if (sem_cfits(t) && sem_live + t + (cap >> 2) <= cap) return 1;
    SEM_T(seam_pfc[PF_REF]++);
    return 0;
}
PF_CO void sem_pfrows(struct se_fr *f, const float R[4][4], float k)
{
    u32 i;
    se_cpy32((u32 *)f->R, (const u32 *)R, 16u);
    for (i = 0; i < 4u; i++) { f->R[0][i] *= k; f->R[1][i] *= k; }
    f->sx = f->sy = 0.0f; se_frnorms(f);
}
/* render_model's LOD for a sphere (c, r) of model mdl: 0..4, 5 = not drawn */
PF_CO u32 sem_pflod(u32 mdl, const float *c, float r)
{
    const float *v = (const float *)0x2FEBF4;   /* Halo's render camera (node layout: scale, 3 x 3, translation): depth = column 2 */
    float d = v[3] * c[0] + v[6] * c[1] + v[9] * c[2] + v[12], e = *(const float *)0x1F0AC4, sz; u32 i;
    if (d < 0.0f) d = -d;
    if (d <= e) d = e;
    sz = 2.0f * (*(const float *)0x2FED6C / d) * r * gov_lod_k;
    if (!(*(const float *)(mdl + 8u) <= sz)) return 5u;
    for (i = 4u; i && !(*(const float *)(mdl + 8u + 4u * i) <= sz); i--) ;
    return i;
}
/* one part of a candidate: 0 nothing to do, 1 built / streaming, 2 refused (budget / pool: stop) */
PF_CO u32 sem_pfpart(const u8 *part, const u8 *sh, u32 cl, const float *sc)
{
    struct sem_rec r; struct sem_part *p; u32 ty = *(const u16 *)(sh + 0x24), fl = ty >= 5u ? SEM_FL_TR : 0u, am, vb;
    if (ty < 3u || ty > 10u || (fl && (SE_FLAGS & SE_FL_NOTR)) || sem_shk(sh, fl, &am) || *(const u32 *)(part + 0x54) != 5u ||
        !(vb = *(const u32 *)(part + 0x64)) || !se_readable(vb, 12u)) return 0;
    r.part = part; r.vb = vb; r.data = *(const u32 *)(vb + 4u) & 0x7FFFFFFFu;
    if (!r.data || r.data >= 0x8000000u) return 0;
    sem_bamap = am; sem_bsh = sh; sem_bctx = sc; sem_bfail = 0; sem_bsmall = 0; sem_bpri = cl; sem_bpen = 0;
    sem_pfres = 0; sem_pfm = cl; p = sem_find(&r, 1); sem_pfm = 0;
    SEM_T(if (p && sem_pfres == 1u) seam_pfc[p->state == 5u ? PF_STREAM : PF_BUILD]++);
    return p ? sem_pfres : 0u;
}
PF_CO u32 sem_pfmdl(const u8 *o)                /* the object's model tag (0 none) */
{
    u32 def = ip_tag(*(const u32 *)o);
    return def ? ip_tag(*(const u32 *)(def + 0x34u)) : 0u;
}
/* a candidate object's parts (Halo's walk); 0x80000000 = stop (refused), else the parts started */
PF_CO u32 sem_pfobj(const u8 *o, u32 cl, const float *sp)
{
    u32 mdl = sem_pfmdl(o), nr, k, j, l, g, np, gp, hs, sh, res, n = 0, lod[2];
    if (!mdl) return 0;
    nr = *(const u32 *)(mdl + 0xC4u); if (nr > 8u) nr = 8u;
    lod[0] = sem_pflod(mdl, (const float *)(o + 0x50u), sp[3]); lod[1] = sem_pflod(mdl, sp, sp[3]);
    for (l = 0; l < 2u; l++) {
        if (lod[l] > 4u || (l && lod[1] == lod[0])) continue;
        for (k = 0; k < nr; k++) {
            const u8 *reg = (const u8 *)(*(const u32 *)(mdl + 0xC8u) + 0x4Cu * k); u32 pm = (u32)(s32)(signed char)o[0x130u + k];
            if (pm >= *(const u32 *)(reg + 0x40u)) continue;                     /* (-1: none) */
            g = (u32)(s32)*(const s16 *)(*(const u32 *)(reg + 0x44u) + 0x58u * pm + 0x40u + 2u * lod[l]);
            if (g >= *(const u32 *)(mdl + 0xD0u)) continue;
            gp = *(const u32 *)(mdl + 0xD4u) + 0x30u * g; np = *(const u32 *)(gp + 0x24u);
            for (j = 0; j < np && j < 64u; j++) {
                const u8 *pa = (const u8 *)(*(const u32 *)(gp + 0x28u) + 0x68u * j);
                hs = (u32)(s32)*(const s16 *)(pa + 4u);
                if ((pa[0] & 1u) || hs >= *(const u32 *)(mdl + 0xDCu) || !(sh = ip_tag(*(const u32 *)(*(const u32 *)(mdl + 0xE0u) + 0x20u * hs + 0xCu)))) continue;
                /* alpha builds need the same UV scale as render_model's ctx +0xBC / +0xC0 (gbxmodel +0x30 / +0x34).
                 * Prefetch has no draw ctx; supply it from this candidate's model, never a null / previous draw's scale. */
                if ((res = sem_pfpart(pa, (const u8 *)sh, cl, (const float *)(mdl + 0x30u))) == 2u) return 0x80000000u;
                n += res;
            }
        }
    }
    return n;
}
/* the warm-up's other half: under 1/4 free, a table never drawn (warm-up / prefetch) leaves, one per frame */
SE_AI void sem_pfdrop(void)
{
    struct sem_part *p; u32 cap = sem_pcap();
    if (!sem_pfwn || sem_live + (cap >> 2) <= cap) return;
    for (p = sem_all; p; p = p->all)
        if (p->state == 1u && p->tab && !p->last && p->disk && p != sem_wpart()) { sem_tfree(&p->tab); p->state = 4u; sem_pfwn--; SEM_T(seam_pfc[PF_WASTE]++; p->arb &= 1u); return; }
    sem_pfwn = 0;
}
SE_AI void sem_pfwarm(void)
{
    struct sem_part *p = sem_pfwg ? sem_pfw : sem_all; u32 k;
    if (!sem_loaded || sem_pfwg > 1u || sem_buildus >= sem_bcap() >> 1 || sem_abusy() >= 2u || sem_live > sem_pcap() >> 1) return;
    for (k = 0; p && p->state != 4u && k < 256u; k++) p = p->all;
    sem_pfwg = p || k == 256u ? 1u : 2u; sem_pfw = p;
    if (!p || p->state != 4u) return;
    sem_pfw = p->all;
    if (!sem_pfok(p, 0)) return;
    sem_stream(p);
    if (p->state != 5u && p->state != 1u) return;                                 /* (1: the read completed at once - r1 lost these: never counted / dropped) */
    sem_pfwn++; SEM_T(seam_pfc[PF_WARM]++; p->arb |= 2u);
}
/* drawn this render (1), or the culler's just-occluded set (*oc = 1): see the header */
SE_AI u32 sem_pfdrawn(const u8 *o, u32 *oc)
{
    u32 h = ((u32)o * 0x9E3779B1u) >> (32 - IP_SEEN_BITS), k; const struct vte *e;
    *oc = 0;
    if (!ip_seen || ip_seen[2u * h] != (u32)o || ip_seen[2u * h + 1u] != ip_frame) return 0;
    if (!occ_valid || !occ_rbc) return 1;                                     /* (the culler off: nothing hidden; occ_vt_on 0, a test poke: all look occluded - harmless) */
    k = vt_key(1, (u32)o, 0); e = VT_TAB + ((k ^ (k >> 15)) & (VT_N - 1));   /* (vt_recent's lookup without its counter) */
    if (e->key == k && (s32)(e->until - occ_frame_no) > 0) return 1;
    *oc = 1; return 0;
}
/* an object's sphere moved SEM_PFT ticks along its velocity (root objects; a child's position is parent-relative) */
PF_CO void sem_pfq(const u8 *o, float *q)
{
    u32 k;
    se_cpy32((u32 *)q, (const u32 *)(o + 0x50u), 4u);
    if (*(const u32 *)(o + 0xCCu) == ~0u)
        for (k = 0; k < 3u; k++) { float v = *(const float *)(o + 0x18u + 4u * k); if (v > -10.0f && v < 10.0f) q[k] += v * SEM_PFT; }
}
PF_CO void sem_pf(const struct se_fr *world)
{
    HL_SCOPE(HL_G_PF);                             /* #315: predictive table prefetch */
    struct se_fr f[3]; u32 arr = *(const u32 *)0x2FC6AC, hdr, hw, i, j, k, n, d, lo, lo0, cl, nw, oc, key[SEM_PFN], res, ops = 0;
    const u8 *h, *o, *ob[SEM_PFN]; float R[4][4], q[4], w, kf;
    SEM_T(seam_pfc[PF_FRAMES]++);
    if (!seam_pf_on) return;
    sem_pfdrop();
    if (sem_buildus < sem_bcap() && arr && (hdr = *(const u32 *)(arr + 0x34u)) != 0u) {
        kf = 250000.0f / (float)(gov_fr_us > 1000u ? gov_fr_us : 33333u); if (kf > 12.0f) kf = 12.0f;
        if (sem_pff != occ_frame_no - 1u || !(se_dot3(world->R[3], sem_pfr[3]) > 0.9f * se_dot3(world->R[3], world->R[3]))) kf = 0.0f;   /* (camera cut: not extrapolated) */
        for (i = 0; i < 16u; i++) { w = world->R[i >> 2][i & 3u]; R[i >> 2][i & 3u] = w + kf * (w - sem_pfr[i >> 2][i & 3u]); sem_pfr[i >> 2][i & 3u] = w; }
        sem_pff = occ_frame_no;
        sem_pfrows(&f[0], (const float (*)[4])R, 1.0f); sem_pfrows(&f[1], world->R, SEM_PFK); sem_pfrows(&f[2], (const float (*)[4])R, SEM_PFK);
        hw = *(const u16 *)(arr + 0x2Eu); if (hw > 2048u) hw = 2048u;
        k = *(const u16 *)(arr + 0x32u); d = (k - sem_pfsalt) & 0x7FFFu; lo = sem_pfsalt; sem_pfsalt = k;
        if (d > 256u) d = 0;                                                      /* (the first frame, another map: no spawn pass) */
        n = hw < SEM_PFSL ? hw : SEM_PFSL; if (sem_pfi >= hw) sem_pfi = 0;
        for (k = 0; k < SEM_PFN; k++) key[k] = 0;
        for (j = 0; j < (d ? hw : n); j++) {
            i = d ? j : (sem_pfi + j) % hw;
            h = (const u8 *)(hdr + 12u * i);
            if (!*(const u16 *)h) continue;
            nw = d && ((*(const u16 *)h - lo) & 0x7FFFu) < d;                  /* (salts count up from lo: created since the last frame) */
            if (d && !nw && (i + hw - sem_pfi) % hw >= n) continue;              /* (the spawn pass walks every slot; the rest: this frame's slice) */
            o = *(const u8 * const *)(h + 8u);
            if (!o || h[3] == 5u || h[3] > 7u || (*(const u32 *)(o + 4u) & 0x40000u)) continue;   /* (projectiles, controls, lights, placeholders, sound; not drawn) */
            q[3] = *(const float *)(o + 0x5Cu);
            if (!(q[3] > 0.0f && q[3] < 1000.0f)) continue;
            w = se_dot3(world->R[3], (const float *)(o + 0x50u)) + world->R[3][3];
            if (w > q[3] && q[3] * world->pn[5] < 2.0f * w) continue;             /* (under 2 px) */
            sem_pfq(o, q);
            if (sem_pfdrawn(o, &oc)) {                                            /* (drawn: only an imminent LOD switch) */
                if (!(lo0 = sem_pfmdl(o)) || sem_pflod(lo0, (const float *)(o + 0x50u), q[3]) == sem_pflod(lo0, q, q[3])) continue;
                cl = 4u;
            } else {
                sem_cq = 1;
                cl = sem_vis(&f[0], q) ? 4u : oc || sem_vis(&f[1], (const float *)(o + 0x50u)) ? 3u : nw ? 2u : sem_vis(&f[2], q) ? 1u : 0u;
                sem_cq = 0;
            }
            SEM_T(seam_pfc[PF_SCAN]++; seam_pfc[PF_SPAWN] += nw);
            res = cl << 24 | (u32)(s32)((w > q[3] ? q[3] / w : 1.0f) * 16777215.0f);   /* (the class, then the size on screen; < 2^24: the s32 conversion) */
            for (k = 0, i = 1; i < SEM_PFN; i++) if (key[i] < key[k]) k = i;   /* (the frame's best SEM_PFN: replace the least) */
            if (cl && res > key[k]) { key[k] = res; ob[k] = o; }
        }
        sem_pfi += n;
        while (ops < SEM_PFOPS && sem_buildus < sem_bcap()) {                         /* best first */
            for (k = 0, i = 1; i < SEM_PFN; i++) if (key[i] > key[k]) k = i;
            if (!key[k]) break;
            sem_pfq(ob[k], q); q[3] = *(const float *)(ob[k] + 0x5Cu);
            res = sem_pfobj(ob[k], key[k] >> 24, q); key[k] = 0;
            SEM_T(seam_pfc[PF_CAND]++);
            if (res & 0x80000000u) break;
            ops += res;
        }
    }
    sem_pfwarm();
}
#ifdef TELEM
/* a record's part (sem_record, after sem_find): arrivals, and the no-data runs of the arrivals that had no data */
SE_NI void sem_pfnv(struct sem_part *p, u32 ok)
{
    u32 k, j = SEM_PFRUN, now = occ_frame_no, w;
    if (!p) return;
    for (k = 0; k < SEM_PFRUN; k++) {
        if (sem_pfru[k].p == p) {
            sem_pfru[k].f1 = now;
            if (ok) { w = now - sem_pfru[k].f0; seam_pfc[PF_NA] += w; if (w > seam_pfc[PF_NAX]) seam_pfc[PF_NAX] = w; sem_pfru[k].p = 0; }
            return;
        }
        if (j == SEM_PFRUN && (!sem_pfru[k].p || now - sem_pfru[k].f1 > 8u)) j = k;
    }
    if (!sem_pfg) return;
    seam_pfc[PF_NV]++;
    if (p->arb & 2u) { seam_pfc[ok ? PF_HIT : PF_LATE]++; p->arb &= 1u; }
    if (ok) { seam_pfc[PF_NV0]++; return; }
    if (j == SEM_PFRUN) { seam_pfc[PF_RUNF]++; return; }
    if (sem_pfru[j].p) {                                                          /* (a stale run: it left the view without data) */
        w = sem_pfru[j].f1 - sem_pfru[j].f0 + 1u; seam_pfc[PF_NAB]++; seam_pfc[PF_NA] += w; if (w > seam_pfc[PF_NAX]) seam_pfc[PF_NAX] = w;
    }
    sem_pfru[j].p = p; sem_pfru[j].f0 = sem_pfru[j].f1 = now;
}
#endif
