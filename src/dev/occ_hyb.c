/* occ_hyb.c - culler v2 HYBRID V1 (docs/modules/culler.md). #included by occ.c under
 * OCC_HYB (= TELEM: dev; release and playtest have none of it: 0 bytes, 0xBCCC9 stock there). Nothing runs
 * while the PC poke hyb_on is 0 (the asm points test it first; no memory is allocated before the first enabled frame).
 *
 * The GPU rasterises the culler's BSP occluders (last frame's window-0 ranges, this frame's camera) into an own 256x144 LIN_D16
 * target; the CPU reads it back into occ_zb at the culler's deadline (occ_depth, gm_sky) and skips its own BSP occluder raster.
 * Three insertion / fallback points (owner D1 / D3):
 *   (a) SLOT  a reserved push-buffer word in frame N just before gm_post (after TR2 / fog). The state bracket (target, viewport,
 *             Z clear, states, shader, a degenerate dummy draw that makes D3D push our vertex-array setup) is written there in
 *             N in ordinary D3D order around ONE ring dword = JUMP(word + 4) (a no-op jump). At E of N+1 (camera known), if GET is
 *             still at least hyb_margin bytes before the word, a state-free BODY (hw 0..3 = our matrix, per range attr-0 array
 *             offset / format + BEGIN / inline indices / END, WAIT_FOR_IDLE + fence report, end JUMP back to word + 4) is
 *             written to a contiguous WC buffer below 64 MB and the word is patched to JUMP(body) (sfence, aligned dword store,
 *             sfence), then GET is read again: still before -> committed; else the race may be lost (counted) and (b) runs too.
 *             JUMP, never CALL: NV2A RETURN is broken (HW , occ_pbj.c). Everything the body touches is re-sent by the
 *             bracket's gpu_ctx_restore after the word (hw 0..3 always; vertex arrays: the restored stream source / shader make
 *             D3D re-push them at Halo's next draw), so the state after the word is the same whether the GPU took it or not.
 *   (b) HEAD  otherwise the pass at the head of N+1: at E (CALL render_windows @0xBCCC9, the exact N+1 camera: desc 0 + Halo's
 *             frustum builders 0x5BCB0 / 0x5C5E0) through D3D setters, DrawIndexedVertices per range, fence, KickOff.
 *             D-STALL (design F2 / D2): present_hook binds our colour target right before D3D Present, so D3D defers its
 *             FLIP_STALL to N+1's window-begin bind of the back buffer, i.e. behind this pass.
 *   (c) CPU   the fence is not ready at the deadline (occ_depth): the CPU raster runs now, same frame. Never a wait.
 * Generic slots (hs_*: a small table of reserved words, the patch, the GET re-check, the 'GET inside a body' mapping for D3D's
 * readers in occ_pbj.c pbj_gpos_at): The scheduler can use several slots at phase boundaries.
 *
 * Depth encoding: hw screen x = 128 ndc + 128.53125, y = -72 ndc + 72.53125, z = 65535 z_c / w (D3D's viewport registers 0x0A20 /
 * 0x0AF0 for 256x144, read in the emulator, emu_hyb); our rows map the CPU raster's texel coordinates onto the hardware's
 * pixel centres, z_c = w - c with c = Halo's near plane (so nothing Halo near-clips becomes an occluder, r1 I7; w < c is clipped),
 * D16 d = 65535 (1 - c / w), Z LESS, cleared to 1.0; polygon offset slope 1.0 (>= the CPU's half-texel slope bias) + 2 units, both
 * farther. Readback: q = floor((65535 - d) x 0.995 x 0.02 / c) (= 0.995 x QK / w: the CPU's scale), then (hyb_fl HF_ERODE) a 3x3
 * min (one texel of coverage slack for the sub-texel mapping / fill-rule differences), into occ_zb; the CPU scenery raster and the
 * hi-Z then run as on the CPU path (scenery stays on the CPU in V1). Hybrid frames take the stock full clear / sky (D5).
 * Cull: the CPU raster's front-face sign (front) -> D3DCULL_CCW / CW (emulator: FRONT_FACE CW + CULL_FACE BACK for 0x901).
 *
 * Pokes: hyb_on 0 off | 1 VERIFY (pass + readback compared per texel with the CPU buffer, the CPU raster still culls) | 2 HYBRID with
 * per-frame path selection | 3 HYBRID forced whenever eligible (A/B). hyb_fl bits HF_* below. hyb_margin (bytes, slot), hyb_gain
 * (us: the CPU raster estimate must beat the hybrid estimate by this). Memory (dev only, on the first enabled frame): depth 0 / 1 =
 * hyb_va, 144 KB cached contiguous; the slot body = hyb_bva, 128 KB WC < 64 MB; the colour target is a header over the quarter.
 * Results: hyb_st[H_N] (APPEND ONLY; read with xbx peek), hyb_ring[64] per-frame codes (HC_*), hyb_ri. */
#include "../helpers.h"
#define HY_W            256u
#define HY_H            144u
#define HY_BYTES        (HY_W * HY_H * 2u)             /* 72 KB per surface */
#define HY_SLOT0        0x690u                          /* fences (registry 40_gpu_timing.asm): 0x690 + k head, 0x692 + k slot */
#define HY_BODY         0x20000u                        /* the slot body (one, WC, contiguous, < 64 MB; ~60K occluder indices) */
#define HY_QSURF        (*(volatile const u32 *)0x2E35B4u)   /* Halo's quarter texture's level-0 surface (docs/modules/memory.md RT 1) */
#define HY_CREATEVS     ((u32 (GC_STD *)(const u32 *, const u32 *, u32 *, u32))0x183990)
#define HY_DRAWIDX      ((void (GC_STD *)(u32, u32, const u16 *))0x1842D0)
#define HY_PTIMER       (*(volatile const u32 *)0xFD009400u)
#define HY_DESC0        0x2E3A40u                       /* render_windows' desc array: +0 s16 player, +2 overlay, +0x58 camera */
#define HF_DSTALL       0x01u                           /* bind our target before Present (D-STALL) */
#define HF_ERODE        0x02u                           /* 3x3 min on readback */
#define HF_RES4         0x04u                           /* Reserved counter; depth readback uses cached memory. */
#define HF_SLOT         0x08u                           /* insertion point (a): the slot in N before gm_post */
#define HF_SLOTALL      0x10u                           /* arm the slot every eligible frame (else: predicted / probing) */
enum {  /* hyb_st[]: APPEND ONLY (PC readers by index) */
    H_FRAMES, H_ELIG, H_NE = H_ELIG + 1,                /* [8] not eligible: see hy_elig */
    H_PCPU = H_NE + 8, H_PHYB, H_PVER,                  /* path chosen at E */
    H_PT_HEAD, H_PT_SLOT, H_PT_BOTH,                    /* insertion point used */
    H_S_ARM, H_S_PASSED, H_S_LOST, H_S_NOBODY, H_S_STALE,   /* slot: armed, GET already past at E, race lost, no body, gen / front changed */
    H_SUBFAIL, H_READY, H_LATE, H_RDY_LATER, H_CAMMIS, H_USED, H_DSTALL,
    H_LOCKOUT, H_SWITCH, H_SUB_US, H_RB_US, H_RB_N, H_LAT_SUM, H_LAT_N,
    H_LAT = H_LAT_N + 1,                                /* [20] fence latency (stamp - submit PTIMER), 1 ms bins (late ones too) */
    H_EST_CPU = H_LAT + 20, H_EST_HYB, H_TRIS, H_RANGES, H_STALE_TEX, H_STALE_FR,
    H_V_FR, H_V_TEX, H_V_UNSAFE, H_V_UTILE, H_V_MAXDQ, H_V_LOST, H_V_AGREE,
    H_FILL_US, H_BODY_DW,
    H_N
};
typedef char hyb_layout_check[(H_NE == 2 && H_PCPU == 10 && H_LAT == 35 && H_EST_CPU == 55 && H_N == 70) ? 1 : -1];
enum { HC_HEAD = 1u, HC_SLOT = 2u, HC_READY = 4u, HC_LATE = 8u, HC_LOST = 0x10u, HC_USED = 0x20u, HC_VERIFY = 0x40u, HC_ELIG = 0x80u };

u32 hyb_on;                                             /* PC poke, 0 = off */
u32 hyb_fl = HF_DSTALL | HF_ERODE | HF_SLOT;
u32 hyb_margin = 512u, hyb_gain = 100u;
u32 hyb_st[H_N];
u8 hyb_ring[64];
u32 hyb_ri;
u32 hyb_used;                                           /* this window's occ_zb came from the GPU (occ_draw mode 0 skips) */
u32 hyb_va, hyb_bva;                                    /* depth 0 + 1 (144 KB CACHED) / the slot body (128 KB WC < 64 MB); 0 = not allocated */

/* ---- generic push-buffer slots (reusable: ) ---- */
#define HS_N 4u
struct hslot { u32 va, lin, frame, gen, used; };       /* ring VA of the reserved word, its linear position, arm frame, gown gen */
struct hslot hs_tab[HS_N];
u32 pbj_rgn[HS_N][3];                                   /* body regions for pbj_gpos_at: { phys | 0x80000000 start, end, rva } */
static u32 hs_glin(void)                                /* the GPU's linear read position now (one MMIO read) */
{
    const u32 *dev = PBJ_DEV;
    u32 g;
    pbj_track(dev);
    g = pbj_gpos();
    if (g < dev[4] || g >= dev[5]) return pbj_plast;    /* (inside no known region: the last known one) */
    return pbj_lin(dev, g);
}
/* the caller pushed the slot word (a one-dword reservation = HS_NOP(word), inside its own gown region); record slot id there */
#define HS_NOP(va) ((((u32)(va) + 4u) & 0x0FFFFFFFu) | 1u)   /* JUMP(word + 4): a no-op jump */
static void hs_record(u32 id, u32 va)
{
    pbj_track(PBJ_DEV);
    hs_tab[id].va = va; hs_tab[id].lin = pbj_lin(PBJ_DEV, va); hs_tab[id].frame = occ_frame_no;
    hs_tab[id].gen = gown_gen_all; hs_tab[id].used = 0;
    pbj_rgn[id][2] = 0;
}
/* patch slot id to JUMP(body) if the GPU is still >= margin bytes before it: 0 = not patched (passed / too close), 1 = committed,
 * 2 = patched but GET reached the margin meanwhile (the race may be lost: the caller submits elsewhere too) */
static u32 hs_fill(u32 id, u32 body, u32 bend, u32 margin)
{
    struct hslot *s = &hs_tab[id];
    const u32 *dev = PBJ_DEV;
    u32 ring = dev[0x3E8u / 4u] ? dev[0x3E8u / 4u] : dev[5] - dev[4];
    if (*(volatile const u32 *)s->va != HS_NOP(s->va)) return 0;   /* the word was reused by D3D: never patch */
    pbj_track(dev);
    if (pbj_lin(dev, dev[0]) - s->lin + margin >= ring) return 0;   /* Put lapped (close to) the word: its memory may be reused */
    if ((s32)(s->lin - hs_glin()) < (s32)margin) return 0;
    pbj_rgn[id][0] = (body & 0x0FFFFFFFu) | 0x80000000u; pbj_rgn[id][1] = (bend & 0x0FFFFFFFu) | 0x80000000u; pbj_rgn[id][2] = s->va + 4u;
    __asm__ volatile ("sfence" ::: "memory");          /* the body is in memory before the word that points at it */
    *(volatile u32 *)s->va = (body & 0x0FFFFFFFu) | 1u;
    __asm__ volatile ("sfence" ::: "memory");          /* (WC: the word leaves the write-combining buffer now) */
    s->used = 1;
    return (s32)(s->lin - hs_glin()) < (s32)margin ? 2u : 1u;
}
/* occ_pbj.c pbj_gpos_at: a GET inside a slot body = the slot word (as a pbj copy maps to its JUMP word); integer only */
PBJ_GR u32 hs_gmap(u32 g)
{
    u32 k;
    for (k = 0; k < HS_N; k++) if (pbj_rgn[k][2] && g >= pbj_rgn[k][0] && g < pbj_rgn[k][1]) return pbj_rgn[k][2] - 4u;
    return 0;
}
#ifdef TELEM
/* gpu_own.c CHECK frame scan: a JUMP at a reserved slot word is ours (no-op or body) - 1 = skip it */
GO_GR u32 hs_slotword(u32 p)
{
    u32 k;
    for (k = 0; k < HS_N; k++) if (hs_tab[k].va == p && hs_tab[k].frame + 2u >= occ_frame_no) return 1;
    return 0;
}
#endif

/* ---- surfaces, shader, camera ---- */
static struct gsurf hy_col, hy_z[2];
static struct se_vbh hy_vbh[2];
static u32 hy_vsh;
static struct gpu_ctx hy_ctx;
static const u16 hy_dummy[3] = { 0, 0, 0 };
struct hy_cam { float R[3], U[3], F[3], P[3], tx0, ty1, sxk, syk, nearc; };
static struct hy_cam hy_ecam;                           /* the camera of the pending pass */
static u8 hy_fr[0x190] __attribute__((aligned(16)));    /* Halo frustum out (0x18C) */
static float hy_bounds[4];
static float hy_rows[16] __attribute__((aligned(16)));

/* the occ_frame math (same operation order) for a camera / frustum world_vertices[5] */
static u32 hy_cam_from(const float *pos, const float *fwd, const float *up, const float *verts, struct hy_cam *c)
{
    u32 i;
    float tmin = 1e30f, tmax = -1e30f, umin = 1e30f, umax = -1e30f;
    for (i = 0; i < 3; i++) { c->P[i] = pos[i]; c->F[i] = fwd[i]; c->U[i] = up[i]; }
    c->R[0] = c->F[1] * c->U[2] - c->F[2] * c->U[1];
    c->R[1] = c->F[2] * c->U[0] - c->F[0] * c->U[2];
    c->R[2] = c->F[0] * c->U[1] - c->F[1] * c->U[0];
    for (i = 0; i < 5; i++) {
        const float *w = verts + 3 * i;
        float dx = w[0] - c->P[0], dy = w[1] - c->P[1], dz = w[2] - c->P[2], v[3];
        v[0] = dx * c->R[0] + dy * c->R[1] + dz * c->R[2];
        v[1] = dx * c->U[0] + dy * c->U[1] + dz * c->U[2];
        v[2] = dx * c->F[0] + dy * c->F[1] + dz * c->F[2];
        if (v[2] < 0.0001f) continue;
        v[0] /= v[2]; v[1] /= v[2];
        tmin = minf(tmin, v[0]); tmax = maxf(tmax, v[0]);
        umin = minf(umin, v[1]); umax = maxf(umax, v[1]);
    }
    if (!(tmax - tmin > 0.0001f) || !(umax - umin > 0.0001f)) return 0;
    c->tx0 = tmin; c->ty1 = umax;
    c->sxk = (float)OW / (tmax - tmin);
    c->syk = (float)OH / (umax - umin);
    return 1;
}
static int hy_feq(float a, float b) { float d = a - b; if (d < 0.0f) d = -d; return d <= 1e-5f * (fabsf_(a) + fabsf_(b)) + 1e-7f; }
static u32 hy_cam_match(const struct hy_cam *c)         /* the E camera == this window's culler camera (occ_frame's) */
{
    u32 i;
    for (i = 0; i < 3; i++) if (!hy_feq(c->P[i], cP[i]) || !hy_feq(c->F[i], cF[i]) || !hy_feq(c->U[i], cU[i])) return 0;
    return hy_feq(c->tx0, tx0) && hy_feq(c->ty1, ty1) && hy_feq(c->sxk, sxk) && hy_feq(c->syk, syk);
}
/* desc 0's rasterizer camera + Halo's own frustum (side-effect free: render_camera_frustum_bounds 0x5BCB0 EAX = camera,
 * ECX = out; render_camera_build_frustum 0x5C5E0 ECX = camera, EAX = bounds, ESI = frustum, push 1, ret 4; verts at +0xE0) */
static u32 hy_cam_e(struct hy_cam *c)
{
    u32 cam = HY_DESC0 + 0x58u, a, cx, s;
    float nr;
    a = cam; cx = (u32)hy_bounds;
    __asm__ volatile ("call *%2" : "+a"(a), "+c"(cx) : "D"(0x5BCB0u) : "edx", "memory", "cc");
    a = (u32)hy_bounds; cx = cam; s = (u32)hy_fr;
    __asm__ volatile ("push $1\n\tcall *%3" : "+a"(a), "+c"(cx), "+S"(s) : "D"(0x5C5E0u) : "edx", "memory", "cc");
    if (!hy_cam_from((const float *)cam, (const float *)(cam + 0xCu), (const float *)(cam + 0x18u), (const float *)(hy_fr + 0xE0), c)) return 0;
    nr = *(const float *)(cam + 0x3Cu);                 /* Halo's near (0.0625 on b30 / a30 / c10, live check 2) */
    c->nearc = nr > 0.0625f ? nr : 0.0625f;
    if (!(c->nearc < 1.0f)) return 0;
    return 1;
}
/* hw 0..3 rows for shader 0 (DPH oPos.{x,y,z,w}, v0, c[0..3]) - see the header for the mapping */
static void hy_rows_of(const struct hy_cam *c)
{
    float r[4][3], t[4];
    u32 i, k;
    for (i = 0; i < 3; i++) {
        r[0][i] = (c->sxk * c->R[i] + (-c->tx0 * c->sxk - 128.53125f) * c->F[i]) * (1.0f / 128.0f);
        r[1][i] = (c->syk * c->U[i] + (72.53125f - c->ty1 * c->syk) * c->F[i]) * (1.0f / 72.0f);
        r[2][i] = c->F[i];
        r[3][i] = c->F[i];
    }
    for (k = 0; k < 4; k++) t[k] = -(r[k][0] * c->P[0] + r[k][1] * c->P[1] + r[k][2] * c->P[2]);
    t[2] -= c->nearc;
    for (k = 0; k < 4; k++) { hy_rows[4 * k] = r[k][0]; hy_rows[4 * k + 1] = r[k][1]; hy_rows[4 * k + 2] = r[k][2]; hy_rows[4 * k + 3] = t[k]; }
}

/* ---- the occluder snapshot (occ_restore, end of a window, Halo's lists restored, before nrng = 0). No copy: rng[] (occ_cull.c)
 * is not touched again until the next frame's walk, which runs after E and after the collection (occ_depth); a range's
 * occluder triangles = its compact list (the drawn, visible ones) when cull_early made one, else its whole list. ---- */
static u32 hy_n, hy_snap_fno, hy_snap_ib, hy_snap_map, hy_snap_win, hy_snap_ok, hy_ntri;
static inline u32 hy_use(u32 r) { return !occ_rng_alpha[r] && rng[r].vb && (rng[r].cidx ? rng[r].cn : rng[r].ntri); }   /* (holes never occlude) */
static inline const u16 *hy_ix(u32 r) { return rng[r].cidx ? rng[r].cidx : rng[r].idx; }
static inline u32 hy_nt(u32 r) { return rng[r].cidx ? rng[r].cn : rng[r].ntri > 20000u ? 20000u : rng[r].ntri; }
void hyb_snap(void)
{
    CV_SCOPE(CV_HYB); /* existing culler cost scopes include GPU submit/readback */
    u32 r, nt = 0;
    if (!hyb_on || !nrng) return;
    hy_snap_ok = 0;
    if (!hy_primary || !log_ib || DYN_IB != log_ib) return;
    for (r = 0; r < nrng; r++) if (hy_use(r)) nt += hy_nt(r);
    hy_n = nrng; hy_ntri = nt; hy_snap_fno = occ_frame_no; hy_snap_ib = DYN_IB; hy_snap_map = pbc_mapgen;
    hy_snap_win = occ_st.windows;
    hy_snap_ok = nt != 0;
}

/* ---- per-frame state ---- */
struct hy_pend { u32 on, fno, k, e_head, e_slot, g0, verify, done, late, lat_done, code; };
static struct hy_pend hp;
static u32 hy_est_cpu, hy_est_hyb, hy_lock, hy_late_w, hy_late_n, hy_probe, hy_last_path, hy_slot_hits, hy_sub_cyc, hy_rb_cyc;
static u32 hy_body_rlin, hy_body_inuse;
static u32 hy_e_fno = 0xFFFFFFFFu, hy_gcal = 1024u, hy_ds_frame = 0xFFFFFFFFu, hy_slot_k, hy_slot_e, hy_slot_front;
static float hy_front_e;
#define hy_us tl_us                                     /* (telem.c) */

/* depth 0 / 1: our own 144 KB, CACHED (the GPU renders into it, the CPU reads it with plain loads + prefetchnta: lines stay out
 * of L2 and the 72 KB read evicts its own L1 lines, so nothing is cached two frames later when the GPU writes it again).
 * Colour (never written: mask 0; also the D-STALL target): a header over Halo's quarter texture (D6, 0 KB;
 * re-made when res_switch re-creates the quarter). Everything else is BSS. */
static u32 hy_qdata;
static u32 hy_qbytes(u32 q)
{
    u32 sz = *(volatile const u32 *)(q + 0x10u), f = *(volatile const u32 *)(q + 0xCu);
    if (sz) return ((sz >> 24) + 1u) * 64u * (((sz >> 12) & 0xFFFu) + 1u);
    return 4u << ((f >> 20 & 0xFu) + (f >> 24 & 0xFu));
}
static u32 hy_alloc(void)
{
    u32 q = HY_QSURF, d, k;
    if (!q || !(d = *(volatile const u32 *)(q + 4u) & 0x0FFFFFFFu) || hy_qbytes(q) < HY_BYTES) return 0;
    if (!hyb_va) {
        hyb_va = dv_contig_alloc(2u * HY_BYTES, 0, GS_HIGHEST, 0x1000, 0x04);   /* PAGE_READWRITE: cached; dev memory (dv_mem) */
        if (!hyb_va) return 0;
        for (k = 0; k < 2u; k++) gsurf_depth16(&hy_z[k], hyb_va + k * HY_BYTES, HY_W, HY_H);
        for (k = 0; k < 2u; k++) { hy_vbh[k].common = 0x100u; hy_vbh[k].lock = 0; }
    }
    if (d != hy_qdata) { hy_qdata = d; gsurf_hdr(&hy_col, GS_SURFACE, GS_LIN_R5G6B5, d | 0x80000000u, HY_W, HY_H, HY_W * 2u); }
    return 1;
}
static u32 hy_body_alloc(void)
{
    if (hyb_bva) return 1;                              /* push-fetched: contiguous WC BELOW 64 MB (above = hard lock) */
    hyb_bva = dv_contig_alloc(HY_BODY, 0, 0x03FFAFFFu, 0x1000, 0x404);
    return hyb_bva != 0;
}
/* eligibility of this frame at E (count = render_windows' 2nd argument: player windows + the overlay); 8 reason counters */
static u32 hy_elig(u32 count)
{
    u32 why = 0xFFu;
    const s16 *d = (const s16 *)HY_DESC0;
    if (!occ_last.windows) why = 0;                     /* no culler window last frame (culler off, menus, cinematics) */
    else if (!hy_snap_ok || hy_snap_fno + 1u != occ_frame_no) why = 1;
    else if (count != 2u || d[0] == -1 || ((const u8 *)HY_DESC0)[2] || hy_snap_win != 1u) why = 2;   /* one 3D window only */
    else if (TF_MSTYPE & 0x3000u) why = 3;
    else if (hy_snap_ib != DYN_IB || hy_snap_map != pbc_mapgen) why = 4;
    else if (!hy_alloc()) why = 6;
    else if (!hy_vsh) { u32 h = 0; if (HY_CREATEVS(se_decl_r, (const u32 *)0x1E1468u, &h, 0) || !h) why = 7; else hy_vsh = h; }
    if (why != 0xFFu) { hyb_st[H_NE + why]++; return 0; }
    hyb_st[H_ELIG]++;
    return 1;
}
/* path at E: 1 = hybrid (or verify), 0 = CPU. Measured: the CPU BSP raster (CPU-path frames) vs the hybrid cost (submit + fill
 * + readback + the raster again when late), EMAs in us; probes the other path every 32 eligible frames; a late rate >= 8 of the
 * last 32 hybrid frames locks hybrid out for 300 frames */
static u32 hy_select(void)
{
    u32 p;
    if (hyb_on == 1u || hyb_on == 3u) return 1;
    if (hy_lock) { hy_lock--; return 0; }
    if (!hy_est_cpu) p = 0;
    else if (!hy_est_hyb) p = 1;
    else p = hy_est_cpu > hy_est_hyb + hyb_gain;
    if (++hy_probe >= 32u) { hy_probe = 0; p ^= 1u; }
    return p;
}
/* the shared D3D state of both insertion points (inside gown_begin + gpu_ctx_save): target k, viewport, Z clear, states, shader */
static u32 hy_state(u32 k, float fr)                   /* 0 = the Z clear was refused (fail closed): do not use the pass */
{
    static const u32 vp[6] = { 0, 0, HY_W, HY_H, 0x00000000u, 0x3F800000u };
    s32 rc[4] = { 0, 0, 65536, 65536 }, n;
    GC_SETRT((u32)&hy_col, (u32)&hy_z[k]);
    GC_SETVIEWPORT(vp);
    n = gown_clamp_rects(rc, 1);                        /* Clear clips to the viewport, not zeta (131d): the colour / zeta intersection */
    if (n != 1) return 0;
    GO_CLEAR(1u, rc, 0x01u, 0, 0x3F800000u, 0);        /* Z only (no colour: LIMIT_ZETA) */
    gpu_ps_program(se_ps_mask);                         /* seam_tab.h: no texture (its colour is masked off here) */
    GC_SETRS(TF_RS_ZEN, 1); GC_SETRS(TF_RS_ZWRITE, 1); GC_SETRS(TF_RS_ZFUNC, 0x201u);   /* LESS */
    GC_SETRS(TF_RS_CWRITE, 0); GC_SETRS(TF_RS_ABLEND, 0); GC_SETRS(TF_RS_ATEST, 0); GC_SETRS(TF_RS_FOG, 0);
    GC_SETRS(TF_RS_SEN, 0); GC_SETRS(TF_RS_OCULL, 0); GC_SETRS(TF_RS_SCULL, 0); GC_SETRS(0x83u, 0);
    GC_SETRS(0x7Eu, 0x900u);                            /* FRONTFACE CW */
    GC_SETRS(TF_RS_CULL, fr > 0.0f ? 0x901u : 0x900u);  /* the CPU raster's back faces: CCW (front +1) / CW */
    GC_SETRS(77u, 0x3F800000u); GC_SETRS(78u, 0x40000000u); GC_SETRS(81u, 1u);   /* offset slope 1.0, bias 2, solid offset on */
    GC_SETVS(hy_vsh);
    GC_SETINDICES(0, 0);
    return 1;
}
/* (b) HEAD: the pass now through D3D, kicked */
static u32 hy_submit_head(u32 k)
{
    u32 r, i, e;
    gown_begin(GOR_HYB);
    gpu_ctx_save(&hy_ctx);
    e = 0;
    if (!hy_state(k, hy_front_e)) goto out;
    GC_SETVSCONST(-96, hy_rows, 4);
    for (r = 0, i = 0; r < hy_n; r++) {
        struct se_vbh *h = &hy_vbh[i++ & 1u];        /* alternate headers: SetStreamSource never sees an unchanged pointer */
        if (!hy_use(r)) continue;
        h->data = (u32)rng[r].vb & 0x0FFFFFFFu;
        GC_SETSTREAM(0, (u32)h, rng[r].stride);
        HY_DRAWIDX(5u, 3u * hy_nt(r), hy_ix(r));
    }
    e = gown_report(HY_SLOT0 + k);                      /* the fence: WAIT_FOR_IDLE + GET_REPORT in one reservation */
    if (e && push_begin(4)) {
        PUSH_HDR(0x0110u, 1); PUSH_EMIT(0);
        PUSH_HDR(0x17D0u, 1); PUSH_EMIT((e & 0x2FFFFFFu) | 0x1000000u);
        if (!push_end()) e = 0;
    } else if (e) { push_end(); e = 0; }
out:
    gpu_ctx_restore(&hy_ctx);
    hp.g0 = HY_PTIMER;
    push_kick();                                        /* (the GPU starts now, not at window begin) */
    gown_end(GOR_HYB, GO_RS | GO_REPORT | GO_KEEPRT);
    if (e) { hyb_st[H_TRIS] += hy_ntri; hyb_st[H_RANGES] += hy_n; }
    return e;
}
/* (a) the body for slot 0: state-free (header). Returns the end VA, 0 = does not fit */
static u32 hy_body(u32 e)
{
    u32 *p = (u32 *)hyb_bva, *lim = (u32 *)(hyb_bva + HY_BODY) - 8, r, i, st = 0;
    *p++ = 0x00041EA4u; *p++ = 0;                       /* constant load pointer hw 0 (= SetVertexShaderConstant(-96)) */
    *p++ = 0x00400B80u;
    for (i = 0; i < 16u; i++) { union { float f; u32 u; } x; x.f = hy_rows[i]; *p++ = x.u; }
    for (r = 0; r < hy_n; r++) {
        const u16 *ix = hy_ix(r);
        u32 n = 3u * hy_nt(r), j = 0;
        if (!hy_use(r)) continue;
        if (p + 8 + n / 2u + 2u * (n / 0x3FEu + 1u) > lim) return 0;
        if (rng[r].stride != st) { st = rng[r].stride; *p++ = 0x00041760u; *p++ = (st << 8) | 0x32u; }   /* attr 0: FLOAT3 */
        *p++ = 0x00041720u; *p++ = (u32)rng[r].vb & 0x0FFFFFFFu;
        *p++ = 0x000417FCu; *p++ = 5u;                  /* BEGIN triangle list */
        while (n - j >= 2u) {
            u32 c = (n - j) / 2u, q;
            if (c > 0x1FFu) c = 0x1FFu;
            *p++ = 0x40000000u | (c << 18) | 0x1800u;  /* ARRAY_ELEMENT16, two indices a dword */
            for (q = 0; q < c; q++, j += 2u) *p++ = (u32)ix[j] | ((u32)ix[j + 1u] << 16);
        }
        if (j < n) { *p++ = 0x00041808u; *p++ = ix[j]; }   /* odd last index: ARRAY_ELEMENT32 */
        *p++ = 0x000417FCu; *p++ = 0;                   /* END */
    }
    *p++ = 0x00040110u; *p++ = 0;                       /* WAIT_FOR_IDLE */
    *p++ = 0x000417D0u; *p++ = (e & 0x2FFFFFFu) | 0x1000000u;   /* fence (armed in N's bracket) */
    *p++ = ((hs_tab[0].va + 4u) & 0x0FFFFFFFu) | 1u;   /* back behind the slot word */
    hyb_st[H_BODY_DW] += (u32)(p - (u32 *)hyb_bva);
    return (u32)p;
}
static void hy_code(u32 c) { hp.code |= c; }
static u32 hy_pop(u32 v) { u32 n = 0; while (v) { v &= v - 1u; n++; } return n; }   /* (no libgcc) */

/* E = CALL render_windows @0xBCCC9 (40_gpu_timing.asm t0d_rw), once a frame */
void hyb_e(u32 count, u32 gcal)
{
    CV_SCOPE(CV_HYB); /* existing culler cost scopes include GPU submit/readback */
    u32 t0 = PF_R0(CULL_HYB), k = occ_frame_no & 1u, path = 0, e = 0, pt = 0;
    gov_occ_path = OCC_PATH_CPU;
    if (gcal) hy_gcal = gcal;
    hp.on = 0; hp.code = 0; hp.done = 0; hp.late = 0; hp.e_head = 0; hp.e_slot = 0; hp.lat_done = 0;
    hy_e_fno = occ_frame_no;                            /* (hyb_frame folds only frames whose E ran) */
    if (!hyb_on) return;
    hyb_st[H_FRAMES]++;
    if (!hy_elig(count)) { hyb_st[H_PCPU]++; return; }
    hy_code(HC_ELIG);
    path = hy_select();
    if (path != hy_last_path) hyb_st[H_SWITCH]++;
    hy_last_path = path;
    if (!path) { hyb_st[H_PCPU]++; return; }
    if (!hy_cam_e(&hy_ecam)) { hyb_st[H_NE + 7]++; hyb_st[H_PCPU]++; return; }
    hy_rows_of(&hy_ecam);
    hy_front_e = front;
    /* (a) the slot reserved in N's gm_post */
    if ((hyb_fl & HF_SLOT) && hs_tab[0].va && hs_tab[0].frame + 1u == occ_frame_no && !hs_tab[0].used && hy_slot_k == k && hy_slot_e) {
        if (hs_tab[0].gen != gown_gen_all || hy_slot_front != (front > 0.0f ? 1u : 0u)) hyb_st[H_S_STALE]++;
        else if (!hy_body_alloc()) hyb_st[H_S_NOBODY]++;
        else {
            u32 t1 = rdtsc32(), end = 0, f;
            if (!hy_body_inuse || (s32)(hs_glin() - hy_body_rlin) >= 0) end = hy_body(hy_slot_e);   /* the GPU is past its last use (pbj rule) */
            if (!end) { hyb_st[H_S_NOBODY]++; f = 0; }
            else {                                      /* the patch of a live ring word: its own GOR_HYB region (GO_PB) */
                gown_begin(GOR_HYB);
                f = hs_fill(0, hyb_bva, end, hyb_margin);
                gown_end(GOR_HYB, GO_PB);
                if (!f) hyb_st[H_S_PASSED]++;
            }
            if (f) {
                hy_body_inuse = 1; hy_body_rlin = hs_tab[0].lin + 4u;
                e = hy_slot_e; pt |= HC_SLOT; hp.e_slot = e; hp.g0 = HY_PTIMER;
                if (f == 2u) { hyb_st[H_S_LOST]++; hy_code(HC_LOST); }
                else hy_slot_hits++;
                hyb_st[H_TRIS] += hy_ntri; hyb_st[H_RANGES] += hy_n;
            }
            hyb_st[H_FILL_US] += hy_us(rdtsc32() - t1);
        }
    }
    /* (b) the head of N+1, unless the slot is committed */
    if (!(pt & HC_SLOT) || (hp.code & HC_LOST)) {
        u32 eh = hy_submit_head(k);
        if (eh) { hp.e_head = eh; pt |= HC_HEAD; if (!e) e = eh; }
    }
    if (!e) { hyb_st[H_SUBFAIL]++; hyb_st[H_PCPU]++; return; }
    hy_code(pt);
    hyb_st[pt == (HC_HEAD | HC_SLOT) ? H_PT_BOTH : pt == HC_SLOT ? H_PT_SLOT : H_PT_HEAD]++;
    hyb_st[hyb_on == 1u ? H_PVER : H_PHYB]++;
    hp.on = 1; hp.fno = occ_frame_no; hp.k = k;
#ifdef DETCTR                                           /* (#796: the VERIFY mode, hyb_on 1, is a --det-ctr build's) */
    hp.verify = hyb_on == 1u;
    if (hp.verify) hy_code(HC_VERIFY);
#endif
    hy_ds_frame = occ_frame_no;                         /* D-STALL may bind at this frame's Present */
    gov_occ_path = OCC_PATH_GPU;                        /* (gov.c: value 1 = the hybrid depth source) */
    hy_sub_cyc = PF_CLOSE(CULL_HYB, t0);
    hyb_st[H_SUB_US] += hy_us(hy_sub_cyc);
}

/* (a) reservation: gm_post of window 0 (after TR2 / fog), frame N, for N+1 (buffer k of N+1) */
void hyb_slot_arm(void)
{
    CV_SCOPE(CV_HYB); /* existing culler cost scopes include GPU submit/readback */
    u32 k = (occ_frame_no + 1u) & 1u, want, r, *p;
    hy_slot_e = 0;
    if (!hyb_on || !(hyb_fl & HF_SLOT) || !occ_valid || !hy_primary || !hyb_va || !hy_vsh || !nrng) return;
    if (occ_st.windows != 1u || (TF_MSTYPE & 0x3000u) || hy_lock || (hyb_on == 2u && hy_last_path == 0)) return;
    if (!gown_rawok()) return;                          /* (never inside a draw) */
    for (r = 0; r < nrng && !hy_use(r); r++) { }       /* this frame's ranges (the walk of N): any valid VB for the dummy draw */
    if (r >= nrng) return;
    want = (hyb_fl & HF_SLOTALL) || hy_slot_hits || hp.late || (occ_frame_no & 7u) == 0;   /* predicted / probing */
    if (!want) return;
    gown_begin(GOR_HYB);
    gpu_ctx_save(&hy_ctx);
    if (!hy_state(k, front)) goto out;
    hy_vbh[0].data = (u32)rng[r].vb & 0x0FFFFFFFu;     /* (any valid VB: the body sets every range's own) */
    GC_SETSTREAM(0, (u32)&hy_vbh[0], rng[r].stride);
    HY_DRAWIDX(5u, 3u, hy_dummy);                       /* D3D pushes our vertex-array setup + every deferred state now */
    hy_slot_e = gown_report(HY_SLOT0 + 2u + k);         /* (D3D call: before the reservation) */
    if (hy_slot_e && (p = push_begin(1)) != 0) {        /* the slot word: one reservation, a no-op JUMP */
        PUSH_EMIT(HS_NOP(p));
        if (push_end()) hs_record(0, (u32)p); else hy_slot_e = 0;
    } else { if (hy_slot_e) push_end(); hy_slot_e = 0; }
out:
    gpu_ctx_restore(&hy_ctx);
    gown_end(GOR_HYB, GO_RS | GO_REPORT | GO_KEEPRT);
    if (hy_slot_e) { hy_slot_k = k; hy_slot_front = front > 0.0f ? 1u : 0u; hyb_st[H_S_ARM]++; }
    if (hy_slot_hits) hy_slot_hits--;
}

/* D-STALL: right before D3D Present (31_present_pacing.asm): our colour target bound -> Present defers FLIP_STALL. res_pending =
 * the asm's g_res_pending (-1 none): a mode switch right after this Present re-creates the quarter our colour header points at */
void hyb_present(u32 res_pending)
{
    CV_SCOPE(CV_HYB); /* existing culler cost scopes include GPU submit/readback */
    if (!hyb_on || !(hyb_fl & HF_DSTALL) || hy_ds_frame != occ_frame_no || !hyb_va || res_pending != 0xFFFFFFFFu) return;
    if (GC_D(0x40C) != GC_DEV + 0x2150u || (TF_MSTYPE & 0x3000u) || !gown_rawok()) return;   /* back buffer bound, no MSAA */
    gown_begin(GOR_HYB);
    GC_SETRT((u32)&hy_col, 0);
    gown_end(GOR_HYB, 0);
    hyb_st[H_DSTALL]++;
}

/* ---- readback ---- */
static u16 hr_q[OW], hr_h[3][OW], hr_out[OW];
static u32 hy_F;                                       /* q = ((65535 - d) * F) >> 16 */
static void hy_fetch(u32 k, u32 y, u16 *q)              /* row y of depth k (cached): plain loads, the next row prefetched NTA */
{
    const u32 *src = (const u32 *)(hyb_va + k * HY_BYTES + y * HY_W * 2u);
    u32 x;
    for (x = 0; x < HY_W * 2u; x += 32u) __builtin_prefetch((const u8 *)src + HY_W * 2u + x, 0, 0);
    for (x = 0; x < HY_W / 2u; x++) {
        u32 v = src[x];
        q[2u * x] = (u16)(((65535u - (v & 0xFFFFu)) * hy_F) >> 16);
        q[2u * x + 1u] = (u16)(((65535u - (v >> 16)) * hy_F) >> 16);
    }
}
static void hy_herode(const u16 *q, u16 *h)
{
    u32 x;
    h[0] = q[0] < q[1] ? q[0] : q[1];
    for (x = 1; x < OW - 1u; x++) { u16 a = q[x - 1u] < q[x] ? q[x - 1u] : q[x]; h[x] = a < q[x + 1u] ? a : q[x + 1u]; }
    h[OW - 1u] = q[OW - 2u] < q[OW - 1u] ? q[OW - 2u] : q[OW - 1u];
}
/* row y of the converted (and eroded) GPU depth -> hr_out; rows are produced in order 0..OH-1 */
static const u16 *hy_row(u32 k, u32 y)
{
    u32 x, er = hyb_fl & HF_ERODE;
    const u16 *a, *b, *c;
    if (!er) { hy_fetch(k, y, hr_out); return hr_out; }
    if (y == 0) { hy_fetch(k, 0, hr_q); hy_herode(hr_q, hr_h[0]); }
    if (y + 1u < OH) { hy_fetch(k, y + 1u, hr_q); hy_herode(hr_q, hr_h[(y + 1u) % 3u]); }
    a = hr_h[(y ? y - 1u : 0u) % 3u]; b = hr_h[y % 3u]; c = hr_h[(y + 1u < OH ? y + 1u : y) % 3u];
    for (x = 0; x < OW; x++) { u16 m = a[x] < b[x] ? a[x] : b[x]; hr_out[x] = m < c[x] ? m : c[x]; }
    return hr_out;
}
#define hy_landed gown_landed                           /* (gpu_own.c) */
static void hy_lat(u32 e)                              /* fence latency once (stamp - PTIMER at submit) */
{
    u32 l;
    if (hp.lat_done || !hy_landed(e)) return;
    l = gs_ns_us(((volatile const u32 *)e)[0] - hp.g0, hy_gcal);
    hp.lat_done = 1; hyb_st[H_LAT_SUM] += l; hyb_st[H_LAT_N]++;
    cv_hist(hyb_st + H_LAT, l, 1000u, 20u);             /* (cv0.c) */
}
static u32 hy_which(void) { return hy_landed(hp.e_slot) ? hp.e_slot : hy_landed(hp.e_head) ? hp.e_head : 0; }

/* the deadline (45_occ_glue.asm occ_depth, gm_sky, before the walk): 1 = occ_zb holds the GPU depth (the BSP raster is skipped) */
u32 hyb_collect(void)
{
    CV_SCOPE(CV_HYB); /* existing culler cost scopes include GPU submit/readback */
    u32 t0, y, e;
    hyb_used = 0;
    if (!hp.on || hp.done || hp.fno != occ_frame_no || !occ_valid || !hy_primary) return 0;
    hp.done = 1;
    if (!hy_cam_match(&hy_ecam)) { hyb_st[H_CAMMIS]++; return 0; }
    if (!(e = hy_which())) { hp.late = 1; hyb_st[H_LATE]++; hy_code(HC_LATE); return 0; }   /* never wait: the CPU raster now */
    hyb_st[H_READY]++; hy_code(HC_READY);
    hy_lat(e);
#ifdef DETCTR
    if (hp.verify) return 0;                            /* VERIFY: compared after the CPU raster (hyb_verify) */
#endif
    t0 = PF_R0(CULL_HYB);
    hy_F = (u32)(0.995f * 0.02f / hy_ecam.nearc * 65536.0f);
    for (y = 0; y < OH; y++) {
        const u16 *q = hy_row(hp.k, y);
        u32 *d = (u32 *)(occ_zb + y * OW), x, any = 0;
        for (x = 0; x < OW / 2u; x++) { u32 v = (u32)q[2u * x] | ((u32)q[2u * x + 1u] << 16); d[x] = v; any |= v; }
        if (any) { zx0[y] = 0; zx1[y] = OW - 1u; }
    }
    zb_clr = occ_zb; hiz_ok = 0;
    hyb_used = 1; hyb_st[H_USED]++; hy_code(HC_USED);
    hy_rb_cyc = PF_CLOSE(CULL_HYB, t0);
    hyb_st[H_RB_US] += hy_us(hy_rb_cyc); hyb_st[H_RB_N]++;
    return 1;
}
#ifdef DETCTR
/* VERIFY (hyb_on 1), after the CPU raster + scenery + hi-Z of the same window: per texel GPU q vs CPU q (tolerance 1 + q / 64) */
void hyb_verify(void)
{
    CV_SCOPE(CV_HYB); /* existing culler cost scopes include GPU submit/readback */
    DEV_SCOPE();
    u32 y, x, un = 0, ag = 0, lo = 0, tex = 0, mx = 0, t0 = rdtsc32();
    static u8 ut[(OH / 8u) * (OW / 8u)];
    if (!hp.on || !hp.verify || !(hp.code & HC_READY) || hp.fno != occ_frame_no || !occ_valid) return;
    hp.verify = 2;
    for (x = 0; x < sizeof ut; x++) ut[x] = 0;
    hy_F = (u32)(0.995f * 0.02f / hy_ecam.nearc * 65536.0f);
    for (y = 0; y < OH; y++) {
        const u16 *q = hy_row(hp.k, y), *c = occ_zb + y * OW;
        for (x = 0; x < OW; x++) {
            u32 g = q[x], v = c[x], tol = 1u + v / 64u;
            if (!g && !v) continue;
            tex++;
            if (g > v + tol) { un++; ut[(y >> 3) * (OW / 8u) + (x >> 3)] = 1; if (g - v > mx) mx = g - v; }
            else if (g + tol < v) lo++;
            else ag++;
        }
    }
    for (x = 0; x < sizeof ut; x++) hyb_st[H_V_UTILE] += ut[x];
    hyb_st[H_V_FR]++; hyb_st[H_V_TEX] += tex; hyb_st[H_V_UNSAFE] += un; hyb_st[H_V_LOST] += lo; hyb_st[H_V_AGREE] += ag;
    if (mx > hyb_st[H_V_MAXDQ]) hyb_st[H_V_MAXDQ] = mx;
    hyb_st[H_RB_US] += hy_us(rdtsc32() - t0); hyb_st[H_RB_N]++;
}
#endif
/* occ_cull_ranges (after BSP1): a late frame's fence landed by now? (sizes V3's progressive collection) */
void hyb_late_poll(void)
{
    CV_SCOPE(CV_HYB); /* existing culler cost scopes include GPU submit/readback */
    u32 e;
    if (!hp.on || !hp.late || hp.late == 2u) return;
    hp.late = 2;
    if ((e = hy_which())) { hyb_st[H_RDY_LATER]++; hy_lat(e); }
}
/* occ_publish (end of frame, before occ_last = occ_st): estimates, lateness window, the per-frame code */
void hyb_frame(void)
{
    u32 e, cpu_us;
    if (!hyb_on) return;
    if (hy_e_fno != occ_frame_no) { hyb_ring[hyb_ri++ & 63u] = 0; return; }   /* no E this frame (loading, no render_windows) */
    if (hp.on && (e = hy_which())) hy_lat(e);
    cpu_us = hy_us(occ_st.c_bsp);
    if (hp.code & HC_ELIG) {
        if (!hp.on) { if (occ_st.windows == 1u) hy_est_cpu = hy_est_cpu ? hy_est_cpu + (s32)(cpu_us - hy_est_cpu) / 8 : cpu_us + 1u; }
#ifdef DETCTR
        else if (!hp.verify)
#else
        else
#endif
        {
            u32 c = hy_us(hy_sub_cyc) + (hyb_used || (hp.code & HC_USED) ? hy_us(hy_rb_cyc) : cpu_us);
            hy_est_hyb = hy_est_hyb ? hy_est_hyb + (s32)(c - hy_est_hyb) / 8 : c + 1u;
            hy_late_w = (hy_late_w << 1) | (hp.late ? 1u : 0u);
            if (hy_pop(hy_late_w) >= 8u && !hy_lock && hyb_on == 2u) { hy_lock = 300u; hy_late_w = 0; hyb_st[H_LOCKOUT]++; }
        }
    }
    hyb_st[H_EST_CPU] = hy_est_cpu; hyb_st[H_EST_HYB] = hy_est_hyb;
    hyb_ring[hyb_ri++ & 63u] = (u8)hp.code;
}

/* ---- #1171 experiment: BSP opaque Z-prepass (TELEM / dev only, 0 B release/playtest) ----
 * Runs right after occ_fhook + clr_fix (before SKY / OBJ / BSP1) on non-mirror windows when
 * zpre_on != 0. Uses Halo's exact hw 0..3 matrix (g_vsm) + shader 0x1E1468 (DPH oPos, v0, c[0..3])
 * with color writes masked off and 0-texture pixel shader (se_ps_mask) so NV2A populates Z/Z-cull
 * at 2x Z-only rate; environment_first_pass (0x78660) uses ZFUNC = LESSEQUAL (0x203), so bit-exact
 * frontmost opaque BSP pixels pass seamlessly while occluded SKY/OBJ/BSP1 pixels early-Z reject. */
#define ZPRE_SLOT0   0x458u                             /* 3 sets x 2 (begin/end), registry 40_gpu_timing.asm */
#define ZPRE_ENDVIS  ((void (GC_STD *)(u32))0x181C30)
#define ZPRE_BEGVIS  ((void (GC_STD *)(void))0x181C00)
#define ZPRE_GETVIS  ((u32 (GC_STD *)(u32, u32 *, u32 *))0x1810F0)
u32 zpre_on;                                            /* PC poke: 0 off, 1 opaque BSP Z-prepass */
u32 zpre_gpu_us, zpre_cpu_us, zpre_tris, zpre_draws;
static struct se_vbh zpre_vbh[2];
static u8 zpre_iss[3];
static u32 zpre_set;
void zpre_run(void)
{
    u32 r, i = 0, tris = 0, draws = 0, t0, s, rs;
    if (!zpre_on || !occ_valid || !nrng || fc_w.mirror) return;
    if (!hy_vsh) {
        u32 h = 0;
        if (HY_CREATEVS(se_decl_r, (const u32 *)0x1E1468u, &h, 0) || !h) return;
        hy_vsh = h;
    }
    if (!zpre_vbh[0].common) {
        zpre_vbh[0].common = 0x100u; zpre_vbh[0].lock = 0;
        zpre_vbh[1].common = 0x100u; zpre_vbh[1].lock = 0;
    }
    t0 = pf_now();
    s = zpre_set;
    rs = (s + 1u) % 3u;
    if (zpre_iss[rs]) {
        u32 cnt = 0, ts0[2] = { 0, 0 }, ts1[2] = { 0, 0 };
        zpre_iss[rs] = 0;
        if (ZPRE_GETVIS(ZPRE_SLOT0 + rs * 2u, &cnt, ts0) == 0u &&
            ZPRE_GETVIS(ZPRE_SLOT0 + rs * 2u + 1u, &cnt, ts1) == 0u) {
            u32 dns = ts1[0] - ts0[0];
            if (dns < 200000000u) zpre_gpu_us = gs_ns_us(dns, hy_gcal);
        }
    }
    gown_begin(GOR_HYB);
    gpu_ctx_save(&hy_ctx);
    ZPRE_ENDVIS(ZPRE_SLOT0 + s * 2u); ZPRE_BEGVIS();
    gpu_ps_program(se_ps_mask);
    GC_SETRS(TF_RS_ZEN, 1); GC_SETRS(TF_RS_ZWRITE, 1); GC_SETRS(TF_RS_ZFUNC, 0x201u);  /* LESS */
    GC_SETRS(TF_RS_CWRITE, 0); GC_SETRS(TF_RS_ABLEND, 0); GC_SETRS(TF_RS_ATEST, 0); GC_SETRS(TF_RS_FOG, 0);
    GC_SETRS(TF_RS_SEN, 0); GC_SETRS(TF_RS_OCULL, 0); GC_SETRS(TF_RS_SCULL, 0); GC_SETRS(0x83u, 0);
    GC_SETRS(TF_RS_CULL, 0x901u);                       /* D3DCULL_CCW (matches 0x78660) */
    GC_SETRS(77u, 0); GC_SETRS(78u, 0); GC_SETRS(81u, 0);   /* zero polygon offset: bit-exact Z */
    GC_SETVS(hy_vsh);
    GC_SETVSCONST(-96, g_vsm, 4);
    GC_SETINDICES(0, 0);
    for (r = 0; r < nrng; r++) {
        u32 nt;
        const u16 *ix;
        struct se_vbh *h;
        if (occ_rng_alpha[r] || !rng[r].vb) continue;
        nt = rng[r].cidx ? rng[r].cn : rng[r].ntri;
        if (!nt || nt > 20000u) continue;
        ix = rng[r].cidx ? rng[r].cidx : rng[r].idx;
        h = &zpre_vbh[i++ & 1u];
        h->data = (u32)rng[r].vb & 0x0FFFFFFFu;
        GC_SETSTREAM(0, (u32)h, rng[r].stride);
        HY_DRAWIDX(5u, 3u * nt, ix);
        tris += nt; draws++;
    }
    ZPRE_ENDVIS(ZPRE_SLOT0 + s * 2u + 1u); ZPRE_BEGVIS();
    zpre_iss[s] = 1; zpre_set = rs;
    gpu_ctx_restore(&hy_ctx);
    gown_end(GOR_HYB, GO_RS | GO_REPORT | GO_KEEPRT);
    zpre_tris = tris; zpre_draws = draws;
    zpre_cpu_us = pf_to_us(pf_now() - t0);
}
