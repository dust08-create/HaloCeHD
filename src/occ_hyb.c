/* occ_hyb.c - culler v2 HYBRID V1 (docs/modules/culler.md). #included by occ.c under
 * OCC_HYB (all 3 flavours: release, playtest, dev; default hyb_on = 2u auto GPU/CPU).
 * Nothing allocates before the first GPU-path frame (lazy L1 mem_acquire + fence-idle mem_release).
 *
 * The GPU rasterises the culler's BSP occluders (last frame's window-0 ranges, this frame's camera) into an own 256x144 LIN_D16
 * target; the CPU reads it back into occ_zb at the culler's deadline (occ_depth, gm_sky) and skips its own BSP occluder raster.
 * Three insertion / fallback points (owner D1 / D3):
 * (a) SLOT (TELEM-only opt-in via HF_SLOT; HS_N=1 outside TELEM): reserved pre-Present ring dword = JUMP(word + 4) (no-op jump).
 *     At E of N+1 (exact camera known), hyb_e() checks GET >= hyb_margin ahead, builds the state-free BODY (hw 0..3 matrix, Z-clear,
 *     per-range attr-0 array offset/format + BEGIN/inline indices/END, WAIT_FOR_IDLE + fence report, end JUMP back to word + 4) once
 *     into the L1 MEM_ZONE_LOW_DMA (<64 MiB WC) buffer, patches the word to JUMP(body) (sfence, aligned dword store, sfence), and re-checks GET.
 *     JUMP, never CALL: NV2A RETURN is broken (HW, occ_pbj.c). Everything the body touches is re-sent by gpu_ctx_restore.
 * (b) HEAD otherwise the pass at the head of N+1: at E (CALL render_windows @0xBCCC9, exact N+1 camera) via D3D setters,
 *     DrawIndexedVertices per range, fence, KickOff.
 *     D-STALL (design F2 / D2): present_hook binds our colour target right before D3D Present, deferring FLIP_STALL.
 * (c) CPU the fence is not ready at the deadline (occ_depth): the CPU raster runs now, same frame. Never a wait.
 *
 * Depth encoding: hw screen x = 128 ndc + 128.53125, y = -72 ndc + 72.53125, z = 65535 z_c / w; z_c = w - c (near plane c),
 * D16 d = 65535 (1 - c / w), Z LESS, cleared to 1.0; polygon offset slope 1.0 + 2 units, both farther.
 * Readback: q = floor((65535 - d) * 0.995 * 0.02 / c), then (HF_ERODE) 3x3 min into occ_zb; scenery + hi-Z follow as on CPU.
 * Conservative sky scissor is enabled on hyb_used frames (TELEM escape poke hyb_sky_off=0).
 * #1206 Slice B: the active cached scenery occluders (occ_scenery.c sc[], drawn last frame, nearest first, SC_BUDGET) ride the same pass:
 * hy_scn_pack copies their world vertices (12 B, float3) into the TAIL of the WC body buffer (top-down; commands grow bottom-up; one
 * pre-fit, all or nothing -> hp.scn_ok) and draws them after the BSP ranges with NV097 SET_CULL_FACE (0x039C) = FRONT (scenery faces the camera
 * with screen area < 0, the opposite of BSP front = +1, see hy_scn_body). hyb_scn_used = the GPU depth holds the scenery: occ_scen_raster
 * then only builds the hi-Z (TELEM escape poke hyb_scn_off=1 disables it for A/B). 0 extra readback bytes, no extra memory contract.
 *
 * Pokes (TELEM): hyb_on 0 off | 1 VERIFY (DETCTR) | 2 HYBRID auto (default) | 3 HYBRID forced.
 * L1 contracts (tools/h7/data/mem_contracts.tsv):
 *   occ_hyb_depth : FIXED   144 KB (MEM_ZONE_GENERAL, cached WB, 2x 256x144 LIN_D16, owner 0xC10B)
 *   occ_hyb_push  : STEPPED 64..128 KB (MEM_ZONE_LOW_DMA, <64 MiB WC, step 64 KB, owner 0xC10C) */
#include "helpers.h"
#include "memory.h"
#pragma GCC push_options
#pragma GCC optimize("Os")

#define HY_W      256u
#define HY_H      144u
#define HY_BYTES  (HY_W * HY_H * 2u)       /* 72 KB per surface (144 KB ping-pong pair) */
#define HY_SLOT0  0x690u                   /* fences (registry 40_gpu_timing.asm): 0x690 + k head, 0x692 + k slot */
#define HY_BODY_MIN 0x10000u               /* 64 KB minimum stepped WC slot body (~30K indices) */
#define HY_BODY   0x20000u                 /* 128 KB target/max WC slot body (< 64 MiB; ~60K occluder indices) */
#define HY_QSURF  (*(volatile const u32 *)0x2E35B4u) /* Halo's quarter texture's level-0 surface (memory.md RT 1) */
#define HY_CREATEVS ((u32 (GC_STD *)(const u32 *, const u32 *, u32 *, u32))0x183990)
#define HY_DRAWIDX  ((void (GC_STD *)(u32, u32, const u16 *))0x1842D0)
#define HY_PTIMER (*(volatile const u32 *)0xFD009400u)
#define HY_DESC0  0x2E3A40u                /* render_windows' desc array: +0 s16 player, +2 overlay, +0x58 camera */

#define HF_DSTALL  0x01u                   /* bind our target before Present (D-STALL) */
#define HF_ERODE   0x02u                   /* 3x3 min on readback */
#define HF_RES4    0x04u                   /* Reserved; depth readback uses cached memory */
#define HF_SLOT    0x08u                   /* insertion point (a): 4-slot phase arming in N */
#define HF_SLOTALL 0x10u                   /* arm slots every eligible frame (else: predicted / probing) */

#define MEM_OWN_OCC_HYB_DEPTH 0xC10Bu      /* L1 contract owner_id: occ_hyb_depth */
#define MEM_OWN_OCC_HYB_PUSH  0xC10Cu      /* L1 contract owner_id: occ_hyb_push */

#ifdef TELEM
enum { /* hyb_st[]: APPEND ONLY (PC readers by index) */
	H_FRAMES, H_ELIG, H_NE = H_ELIG + 1, /* [8] not eligible: see hy_elig */
	H_PCPU = H_NE + 8, H_PHYB, H_PVER,   /* path chosen at E */
	H_PT_HEAD, H_PT_SLOT, H_PT_BOTH,     /* insertion point used */
	H_S_ARM, H_S_PASSED, H_S_LOST, H_S_NOBODY, H_S_STALE,
	H_SUBFAIL, H_READY, H_LATE, H_RDY_LATER, H_CAMMIS, H_USED, H_DSTALL,
	H_LOCKOUT, H_SWITCH, H_SUB_US, H_RB_US, H_RB_N, H_LAT_SUM, H_LAT_N,
	H_LAT = H_LAT_N + 1, /* [20] fence latency (stamp - submit PTIMER), 1 ms bins */
	H_EST_CPU = H_LAT + 20, H_EST_HYB, H_TRIS, H_RANGES, H_STALE_TEX, H_STALE_FR,
	H_V_FR, H_V_TEX, H_V_UNSAFE, H_V_UTILE, H_V_MAXDQ, H_V_LOST, H_V_AGREE,
	H_FILL_US, H_BODY_DW,
	H_SCN_OBJ, H_SCN_TRIS, H_SCN_USED, H_SCN_FULL, /* #1206 Slice B: objects / triangles staged, frames used, set did not fit the WC buffer */
	H_N
};
typedef char hyb_layout_check[(H_NE == 2 && H_PCPU == 10 && H_LAT == 35 && H_EST_CPU == 55 && H_N == 74) ? 1 : -1];
#endif

enum { HC_HEAD = 1u, HC_SLOT = 2u, HC_READY = 4u, HC_LATE = 8u, HC_LOST = 0x10u, HC_USED = 0x20u, HC_VERIFY = 0x40u, HC_ELIG = 0x80u };

u32 hyb_on = 2u; /* #1206 Slice A: default 2 (auto GPU depth path) in all flavours; TELEM pokes 0/1/2/3 */
u32 hyb_fl = HF_DSTALL | HF_ERODE | HF_SLOT | HF_SLOTALL; /* #1171 Slice 2: 16 zero-cost NOP-JUMP slots armed every eligible frame */
u32 hyb_margin = GP_SAFE_MARGIN;
u32 hyb_used;    /* this window's occ_zb came from the GPU (occ_draw mode 0 skips) */
u32 hyb_scn_used; /* ... and that GPU depth holds the scenery occluders too (occ_scen_raster only builds the hi-Z) */
u32 hyb_va, hyb_bva; /* depth 0+1 (144 KB cached) / slot body (64..128 KB WC < 64 MiB); 0 = released */

#ifdef TELEM
u32 hyb_force_late; /* #1206 Slice 5/7 test poke: 1 = force H_LATE zero-wait CPU fallback */
u32 hyb_sky_off;    /* #1206 Slice A A/B escape poke: 0 = sky scissor enabled on hyb_used, 1 = disabled */
u32 hyb_scn_off;    /* #1206 Slice B A/B escape poke: 0 = scenery in the GPU pass, 1 = CPU occ_scen_raster */
u32 hy_hiz_fast = 1u; /* #1282 (#1261 S1): 1 = fused streaming MMX hy_z -> hiz (0 = legacy occ_zb + erode) */
#define HY_SCN_OFF()      (hyb_scn_off)
u32 hyb_st[H_N];
u8  hyb_ring[64];
u32 hyb_ri;
#define HY_ST_INC(i)      (hyb_st[(i)]++)
#define HY_ST_ADD(i, v)   (hyb_st[(i)] += (v))
#define HY_ST_SET(i, v)   (hyb_st[(i)] = (v))
#define HY_RING_PUSH(v)   (hyb_ring[hyb_ri++ & 63u] = (u8)(v))
#define HY_FORCE_LATE()   (hyb_force_late)
#define hy_us             tl_us      /* dev/telem.c */
#else
#define HY_ST_INC(i)      ((void)0)
#define HY_ST_ADD(i, v)   ((void)0)
#define HY_ST_SET(i, v)   ((void)0)
#define HY_RING_PUSH(v)   ((void)0)
#define HY_FORCE_LATE()   (0u)
#define HY_SCN_OFF()      (0u)
#define hy_hiz_fast       1u /* #1282 (#1261 S1): always on in release/playtest */
#define hy_us             pf_to_us   /* pf.h (all flavours) */
#endif

/* ---- L1 memory manager handles & contracts (tools/h7/data/mem_contracts.tsv) ---- */
static mem_handle_t hy_depth_h, hy_body_h;
static u32 hyb_bbytes;               /* actual granted size of occ_hyb_push (64..128 KB) */
static u32 hy_z_fence[2];            /* last submitted fence per depth surface k=0,1 (0 = landed/idle) */
static u32 hy_z_rlin, hy_z_rlin_valid; /* push-buffer linear pos after latest armed slot dummy draw */

/* ---- #1171 Slice 2: GPU preemption slots delegated to gpu_preempt (64 bit-packed frame-deduped slots, 2.3 KB BSS) ---- */
#define HS_N            GP_MAX_SLOTS
#define HYB_SAFE_MARGIN GP_SAFE_MARGIN
#define HYB_CONFIRM_MIN GP_CONFIRM_MIN
#define HY_TAIL_DW      GP_TAIL_DW
#define HY_SLOT_EN()    (hyb_fl & HF_SLOT)
#define HS_JMP(phys)    GP_JMP(phys)
#define HS_NOP(va)      GP_NOP(va)
#define hs_glin         gp_glin

static u32 hy_vs_slot, hy_vs_n, hy_vs_loaded;
static u32 hy_mirror_fno;
u32 hy_slot_hit_sid = 0xFFu; /* last winning slot: 0..127, 0xFE = HEAD, 0xFF = CPU */
#ifdef TELEM
#define hy_snap_fail gp_snap_fail
#endif

/* ---- surfaces, shader, camera ---- */
static struct gsurf hy_col, hy_z[2];
static struct se_vbh hy_vbh[2];
static u32 hy_vsh;
static struct gpu_ctx hy_ctx;
static const u16 hy_dummy[3] = { 0, 0, 0 };
/* HY_CAM_BEGIN (tools/hosttest/occ_hyb_slicea_test.go compiles these blocks as is) */
struct hy_cam { float R[3], U[3], F[3], P[3], tx0, ty1, sxk, syk, nearc; };
/* HY_CAM_END */
static struct hy_cam hy_ecam; /* the camera of the pending pass */
static u8 hy_fr[0x190] __attribute__((aligned(16))); /* Halo frustum out (0x18C) */
static float hy_bounds[4];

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

static int hy_feq(float a, float b)
{
	float d = a - b;
	if (d < 0.0f) d = -d;
	return d <= 1e-5f * (fabsf_(a) + fabsf_(b)) + 1e-7f;
}

static u32 hy_cam_match(const struct hy_cam *c)
{
	u32 i;
	for (i = 0; i < 3; i++)
		if (!hy_feq(c->P[i], cP[i]) || !hy_feq(c->F[i], cF[i]) || !hy_feq(c->U[i], cU[i]))
			return 0;
	return hy_feq(c->tx0, tx0) && hy_feq(c->ty1, ty1) && hy_feq(c->sxk, sxk) && hy_feq(c->syk, syk);
}

static u32 hy_cam_e(struct hy_cam *c)
{
	u32 cam = HY_DESC0 + 0x58u, a, cx, s;
	float nr;
	a = cam; cx = (u32)hy_bounds;
	__asm__ volatile ("call *%2" : "+a"(a), "+c"(cx) : "D"(0x5BCB0u) : "edx", "memory", "cc");
	a = (u32)hy_bounds; cx = cam; s = (u32)hy_fr;
	__asm__ volatile ("push $1\n\tcall *%3" : "+a"(a), "+c"(cx), "+S"(s) : "D"(0x5C5E0u) : "edx", "memory", "cc");
	if (!hy_cam_from((const float *)cam, (const float *)(cam + 0xCu), (const float *)(cam + 0x18u),
	                 (const float *)(hy_fr + 0xE0), c))
		return 0;
	nr = *(const float *)(cam + 0x3Cu);
	c->nearc = nr > 0.0625f ? nr : 0.0625f;
	if (!(c->nearc < 1.0f)) return 0;
	return 1;
}

/* HY_ROWS_BEGIN */
static float hy_rows[16] __attribute__((aligned(16)));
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
	for (k = 0; k < 4; k++) {
		hy_rows[4 * k]     = r[k][0];
		hy_rows[4 * k + 1] = r[k][1];
		hy_rows[4 * k + 2] = r[k][2];
		hy_rows[4 * k + 3] = t[k];
	}
}
/* HY_ROWS_END */

/* ---- occluder snapshot (occ_restore, before nrng = 0; rng[] untouched until next frame's walk) ---- */
static u32 hy_n, hy_snap_fno, hy_snap_ib, hy_snap_map, hy_snap_win, hy_snap_ok, hy_ntri;
static inline u32 hy_use(u32 r) { return !occ_rng_alpha[r] && rng[r].vb && (rng[r].cidx ? rng[r].cn : rng[r].ntri); }
static inline const u16 *hy_ix(u32 r) { return rng[r].cidx ? rng[r].cidx : rng[r].idx; }
static inline u32 hy_nt(u32 r) { return rng[r].cidx ? rng[r].cn : rng[r].ntri > 20000u ? 20000u : rng[r].ntri; }

void hyb_snap_invalidate(u32 cap)
{
	if (!rng || hy_n > cap) { hy_snap_ok = 0; hy_n = 0; }
}

void hyb_snap(void)
{
	CV_SCOPE(CV_HYB);
	u32 r, nt = 0;
	if (!hyb_on || !nrng || !rng) return;
	hy_snap_ok = 0;
	if (!hy_primary || !log_ib || DYN_IB != log_ib) return;
	for (r = 0; r < nrng; r++) if (hy_use(r)) nt += hy_nt(r);
	hy_n = nrng; hy_ntri = nt; hy_snap_fno = occ_frame_no; hy_snap_ib = DYN_IB; hy_snap_map = pbc_mapgen;
	hy_snap_win = occ_st.windows;
	hy_snap_ok = nt != 0;
}

/* #1206 Slice D (P0): occ_arena_end_frame calls this right before the frame arena (occ_cbuf) is released AND reclaimed by mem_frame_tick (which also
 * drops any still-held MEM_LIFE_FRAME slot, so the block cannot be kept alive for the next frame's hyb_e). The snapshot's compact lists (rng[].cidx)
 * would dangle into aliased memory by the time hy_body packs them: forget them. rng[].idx (Halo's dynamic IB, restored by occ_restore, still the
 * snapshot's DYN_IB) is the list hy_ix falls back to, the culled triangles included (a few % more occluder indices for the GPU, still conservative). */
__attribute__((target("no-sse,no-mmx"))) void hyb_snap_flush(void)
{
	u32 r, nt = 0;
	if (!hy_snap_ok || !rng) return;
	for (r = 0; r < hy_n; r++) { rng[r].cidx = 0; rng[r].cn = 0; }
	for (r = 0; r < hy_n; r++) if (hy_use(r)) nt += hy_nt(r);
	hy_ntri = nt;
	hy_snap_ok = nt != 0;
}

/* ---- per-frame state ---- */
struct hy_pend { u32 on, fno, k, e_head, e_slot, g0, verify, done, late, lat_done, code, scn_ok; };
static struct hy_pend hp;
static u32 hy_est_cpu, hy_est_hyb, hy_lock, hy_late_w, hy_last_path, hy_slot_hits, hy_sub_cyc, hy_rb_cyc;
static u32 hy_body_rlin[2], hy_body_inuse[2], hy_body_fence[2];
static inline u32 hy_bk(u32 k) { return (hyb_bbytes >= 2u * HY_BODY_MIN) ? (k & 1u) : 0u; }
static inline u32 hy_bsz_of(void) { return (hyb_bbytes >= 2u * HY_BODY_MIN) ? (hyb_bbytes >> 1) : hyb_bbytes; }
static inline u32 hy_bva_of(u32 k) { return hyb_bva + hy_bk(k) * hy_bsz_of(); }
static u32 hy_scn_ok, hy_scn_cur;     /* last hy_body: scenery drawn or none eligible / the HEAD JUMP body's value (0 on the D3D path) */
static u32 hy_e_fno = 0xFFFFFFFFu, hy_gcal = 1024u, hy_ds_frame = 0xFFFFFFFFu;
static u32 hy_slot_k, hy_slot_e, hy_slot_front, hy_slot_fno = 0xFFFFFFFFu, hy_slot_mask, hy_slot_want;
static float hy_front_e;

#define hy_landed gown_landed /* (gpu_own.c) */

/* ---- L1 lazy allocation & NV2A-safe fence-idle release ---- */
static u32 hy_qdata;
static u32 hy_qbytes(u32 q)
{
	u32 sz = *(volatile const u32 *)(q + 0x10u), f = *(volatile const u32 *)(q + 0xCu);
	if (sz) return ((sz >> 24) + 1u) * 64u * (((sz >> 12) & 0xFFFu) + 1u);
	return 4u << ((f >> 20 & 0xFu) + (f >> 24 & 0xFu));
}

static u32 hy_qready(u32 *out_d)
{
	u32 q = HY_QSURF, d;
	if (!q || !(d = *(volatile const u32 *)(q + 4u) & 0x0FFFFFFFu) || hy_qbytes(q) < HY_BYTES) return 0;
	if (out_d) *out_d = d;
	return 1;
}

MEM_CLIENT_CHECK(MEM_PROFILE_FIXED, MEM_LIFE_MAP, 2u * HY_BYTES, 2u * HY_BYTES, 2u * HY_BYTES,
		 0u, MEM_FLAG_LOW_64M | MEM_FLAG_FENCE_DEFER, 0u, 0u, MM_FEAT_CULLER);
MEM_CLIENT_CHECK(MEM_PROFILE_STEPPED, MEM_LIFE_MAP, HY_BODY_MIN, HY_BODY, HY_BODY,
		 HY_BODY_MIN, MEM_FLAG_FENCE_DEFER, 0u, PQ_CULL_HYB, MM_FEAT_CULLER);

/* HY_DEPTH_GUARD_BEGIN (tools/hosttest/limit_zeta_1492_test.go compiles this block as is) */
/* #1492: NV2A DMA_ZETA spans only 64 MiB; a ZETA offset + clear extent past 0x04000000 raises
 * NV_PGRAPH_NSOURCE_LIMIT_ZETA (edx=0x20) on 0x1D94 CLEAR_SURFACE. Branchless fail-closed check. */
static inline u32 hy_depth_va_ok(u32 va, u32 granted, u32 need)
{
	u32 pa = va & 0x0FFFFFFFu;
	return (u32)(va != 0u) & (u32)(granted >= need) & (u32)(pa <= 0x04000000u)
	     & (u32)(need <= 0x04000000u - pa);
}
/* HY_DEPTH_GUARD_END */

static void hy_depth_rebind(void *base, uint32_t granted, void *ctx)
{
	u32 k; (void)ctx;
	hyb_va = hy_depth_va_ok((u32)(uintptr_t)base, granted, 2u * HY_BYTES) ? (u32)(uintptr_t)base : 0u;
	if (hyb_va) {
		for (k = 0u; k < 2u; k++) gsurf_depth16(&hy_z[k], hyb_va + k * HY_BYTES, HY_W, HY_H);
		for (k = 0u; k < 2u; k++) { hy_vbh[k].common = 0x100u; hy_vbh[k].lock = 0u; }
	} else {
		gown_flush_frame();
		gp_reset_slots();
		hy_slot_e = 0u; hy_slot_mask = 0u;
		hy_z_fence[0] = 0u; hy_z_fence[1] = 0u; hy_z_rlin_valid = 0u;
		hp.on = 0u;
	}
}

static void hy_body_rebind(void *base, uint32_t granted, void *ctx)
{
	(void)ctx;
	hyb_bva = (base && granted >= HY_BODY_MIN) ? (u32)(uintptr_t)base : 0u;
	hyb_bbytes = hyb_bva ? granted : 0u;
	if (!hyb_bva) {
		gown_flush_frame();
		gp_rgn_clear_all();
		hy_body_inuse[0] = 0u; hy_body_inuse[1] = 0u;
	}
}

static const mem_client_desc_t hy_depth_desc = {
	.contract = {
		.req = { MEM_OWN_OCC_HYB_DEPTH, 0x1000u, 2u * HY_BYTES, 2u * HY_BYTES, 2u * HY_BYTES,
		         MEM_FLAG_LOW_64M | MEM_FLAG_FENCE_DEFER,
		         (u8)MEM_LIFE_MAP, (u8)MEM_CLASS_GPU_CONTIG, (u8)MEM_OOM_REFUSE, 0u },
		.step_bytes = 0u, .profile = (u8)MEM_PROFILE_FIXED, .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0u
	},
	.fixed_hdr_bytes = 0u, .elem_bytes = 2u * HY_BYTES, .grow_quantum = 0u, .disk_max_bytes = 0u,
	.on_rebind = hy_depth_rebind, .ctx = 0, .client_id = (u16)MEM_OWN_OCC_HYB_DEPTH,
	.pf_stage = 0u, .domain = 0u, .parent_feat = (u8)MM_FEAT_CULLER, .reserved = { 0, 0, 0 }
};

static const mem_client_desc_t hy_body_desc = {
	.contract = {
		.req = { MEM_OWN_OCC_HYB_PUSH, 0x1000u, HY_BODY_MIN, HY_BODY, HY_BODY,
		         MEM_FLAG_FENCE_DEFER,
		         (u8)MEM_LIFE_MAP, (u8)MEM_CLASS_GPU_CONTIG, (u8)MEM_OOM_DEGRADE, 0u },
		.step_bytes = HY_BODY_MIN, .profile = (u8)MEM_PROFILE_STEPPED, .zone = (u8)MEM_ZONE_LOW_DMA, .reserved = 0u
	},
	.fixed_hdr_bytes = 0u, .elem_bytes = HY_BODY_MIN, .grow_quantum = HY_BODY_MIN, .disk_max_bytes = 0u,
	.on_rebind = hy_body_rebind, .ctx = 0, .client_id = (u16)MEM_OWN_OCC_HYB_PUSH,
	.pf_stage = (u8)PQ_CULL_HYB, .domain = MEM_DOM_DMA_STREAM, .parent_feat = (u8)MM_FEAT_CULLER, .reserved = { 0, 0, 0 }
};

static u32 hy_alloc(void)
{
	u32 d = 0;
	if (!hy_qready(&d)) return 0;
	if (!hyb_va) {
		if (mem_bind_client(&hy_depth_h, &hy_depth_desc) != (u32)MEM_ST_GRANTED || !hyb_va) return 0;
	}
	if (d != hy_qdata) {
		hy_qdata = d;
		gsurf_hdr(&hy_col, GS_SURFACE, GS_LIN_R5G6B5, d | 0x80000000u, HY_W, HY_H, HY_W * 2u);
	}
	return 1;
}

static u32 hy_body_alloc(void)
{
	if (hyb_bva) {
		if (mem_pending_shrink(&hy_body_h)) return 0u;
		(void)mem_need(&hy_body_h, 2u);
		return 1u;
	}
	if (mem_bind_client(&hy_body_h, &hy_body_desc) > (u32)MEM_ST_DEGRADED || !hyb_bva) return 0;
	return mem_need(&hy_body_h, 2u) != 0;
}

/* #1206 P0 + #1171 ping-pong: two 64 KB halves inside 128 KB occ_hyb_push so Frame N+1 can
 * inject into a mid-frame slot while Frame N's GPU occlusion pass is still in flight. */
static u32 hy_body_idle_k(u32 k)
{
	u32 bk = hy_bk(k), lo, hi;
	s32 past;
	if (hy_z_fence[k] && !hy_landed(hy_z_fence[k])) return 0u;
	if (!hy_body_inuse[bk]) return 1u;
	past = (s32)(hs_glin() - hy_body_rlin[bk]);
	if (past < 0) return 0u;
	/* NV2A PFIFO CACHE1 is 512 B: once DMA_GET is >= 4 KiB past rlin in the main ring,
	 * the slot body either finished or was skipped (HC_LOST / prefetch race) and cannot run again. */
	if (past < 4096 && hy_body_fence[bk] && !hy_landed(hy_body_fence[bk])) return 0u;
	hy_body_inuse[bk] = 0u;
	hy_body_fence[bk] = 0u;
	lo = (hy_bva_of(k) & 0x0FFFFFFFu) | 0x80000000u;
	hi = lo + hy_bsz_of();
	gp_rgn_clear_range(lo, hi);
	return 1u;
}

static u32 hy_res_gen;

static void hy_poll_idle(void)
{
	u32 k;
	if (hy_res_gen != gown_gen[GOG_RES]) {
		/* res_switch drained GPU to 100% idle in res_gpu_idle_c(): retire stale pre-switch fences */
		hy_res_gen = gown_gen[GOG_RES];
		hy_body_inuse[0] = hy_body_inuse[1] = 0u;
		hy_body_fence[0] = hy_body_fence[1] = 0u;
		hy_z_fence[0] = hy_z_fence[1] = 0u;
		hy_z_rlin_valid = 0u;
		hp.on = 0u;
	}
	for (k = 0; k < 2u; k++) {
		if (hy_z_fence[k] && (hy_landed(hy_z_fence[k]) ||
		    (hy_z_rlin_valid && (s32)(hs_glin() - hy_z_rlin) >= 4096)))
			hy_z_fence[k] = 0u;
		(void)hy_body_idle_k(k);
	}
	if (hy_z_rlin_valid && !hy_z_fence[0] && !hy_z_fence[1] && (s32)(hs_glin() - hy_z_rlin) >= 0) hy_z_rlin_valid = 0u;
}

static void hy_try_release(u32 release_depth)
{
	hy_poll_idle();
	if (hyb_bva && !hy_body_inuse[0] && !hy_body_inuse[1]) {
		gown_flush_frame();
		gp_rgn_clear_all();
		hyb_bva = 0u;
		hyb_bbytes = 0u;
		mem_release(&hy_body_h);
	}
	if (release_depth && hyb_va && !hy_body_inuse[0] && !hy_body_inuse[1] && !hy_z_rlin_valid && !hy_z_fence[0] && !hy_z_fence[1]) {
		gown_flush_frame();
		gp_reset_slots();
		hy_slot_e = 0u;
		hy_slot_mask = 0u;
		hyb_va = 0u;
		mem_release(&hy_depth_h);
	}
}

/* eligibility at E (side-effect free on memory: does NOT call mem_acquire) */
static u32 hy_elig(u32 count)
{
	u32 why = 0xFFu;
	const s16 *d = (const s16 *)HY_DESC0;
	if (!occ_last.windows) why = 0;
	else if (!hy_snap_ok || hy_snap_fno + 1u != occ_frame_no) why = 1;
	else if (count != 2u || d[0] == -1 || ((const u8 *)HY_DESC0)[2] || (hy_snap_win != 1u && !(hy_snap_win == 2u && hy_mirror_fno == hy_snap_fno))) why = 2;
	else if (TF_MSTYPE & 0x3000u) why = 3;
	else if (hy_snap_ib != DYN_IB || hy_snap_map != pbc_mapgen) why = 4;
	else if (!hy_qready(0)) why = 6;
	else if (!hy_vsh) {
		u32 h = 0;
		if (HY_CREATEVS(se_decl_r, (const u32 *)0x1E1468u, &h, 0) || !h) why = 7;
		else hy_vsh = h;
	}
	if (why != 0xFFu) { HY_ST_INC(H_NE + why); return 0; }
	HY_ST_INC(H_ELIG);
	return 1;
}

static u32 hy_select(void)
{
	if (hyb_on == 1u || hyb_on == 3u) return 1;
	if (hy_lock) { hy_lock--; return 0; }
	return hyb_on == 2u ? 1u : 0u;
}

static u32 hy_state(u32 k, float fr, u32 do_clear)
{
	static const u32 vp[6] = { 0, 0, HY_W, HY_H, 0x00000000u, 0x3F800000u };
	s32 rc[4] = { 0, 0, 65536, 65536 }, n;
	GC_SETRT((u32)&hy_col, (u32)&hy_z[k]);
	GC_SETVIEWPORT(vp);
	if (do_clear) {
		n = gown_clamp_rects(rc, 1);
		if (n != 1) return 0;
		GO_CLEAR(1u, rc, 0x01u, 0, 0x3F800000u, 0);
	}
	gpu_ps_program(se_ps_mask);
	GC_SETRS(TF_RS_ZEN, 1); GC_SETRS(TF_RS_ZWRITE, 1); GC_SETRS(TF_RS_ZFUNC, 0x201u);
	GC_SETRS(TF_RS_CWRITE, 0); GC_SETRS(TF_RS_ABLEND, 0); GC_SETRS(TF_RS_ATEST, 0); GC_SETRS(TF_RS_FOG, 0);
	GC_SETRS(TF_RS_SEN, 0); GC_SETRS(TF_RS_OCULL, 0); GC_SETRS(TF_RS_SCULL, 0); GC_SETRS(0x83u, 0);
	GC_SETRS(0x7Eu, 0x900u);
	GC_SETRS(TF_RS_CULL, fr > 0.0f ? 0x901u : 0x900u);
	GC_SETRS(77u, 0x3F800000u); GC_SETRS(78u, 0x40000000u); GC_SETRS(81u, 1u);
	GC_SETVS(hy_vsh);
	GC_SETINDICES(0, 0);
	return 1;
}

static u32 hy_body(u32 k, u32 e, u32 ret, u32 gb, u32 ge);

/* (b1) HEAD as one ring JUMP into the WC body (D3D state already flushed by the caller's dummy draw): 0 = nothing committed */
static u32 hy_head_jump(u32 k)
{
	u32 e, gb, ge, *p, bend, bva = hy_bva_of(k), bk = hy_bk(k);
	if (!(e = gown_report(HY_SLOT0 + k))) return 0;
	gb = gspan_slot_ent(GSPAN_G12(1), 0u);   /* D3D calls: before the push group */
	ge = gspan_slot_ent(GSPAN_G12(1), 1u);
	if (!(p = push_begin(1))) return 0;
	bend = hy_body(k, e, (u32)p + 4u, gb, ge);
	if (!bend) { PUSH_EMIT(HS_NOP(p)); push_end(); return 0; } /* overflow: no-op word, caller falls back to D3D */
	gp_rgn_set_head(bva, bend, (u32)p + 4u);
	__asm__ volatile ("sfence" ::: "memory"); /* body + pbj_rgn visible before the ring JUMP word */
	PUSH_EMIT(HS_JMP(bva));
	if (!push_end()) { pbj_rgn[GP_MAX_ACTIVE - 1u][2] = 0u; return 0; }
	pbj_track(PBJ_DEV);
	hy_body_inuse[bk] = 1u;
	hy_body_fence[bk] = e;
	hy_body_rlin[bk] = pbj_lin(PBJ_DEV, (u32)p) + 4u;
	hy_z_rlin = hy_body_rlin[bk];
	hy_z_rlin_valid = 1u;
	hy_scn_cur = hy_scn_ok;
	return e;
}

/* (b) HEAD: pass at head of N+1, kicked: a WC-body JUMP when the body is free, else through D3D */
static u32 hy_submit_head(u32 k)
{
	u32 r, i, e, r0;
	gown_begin(GOR_HYB);
	gp_gate.in_preempt++;
	gpu_ctx_save(&hy_ctx);
	e = 0;
	hy_scn_cur = 0;                      /* only the WC-body JUMP carries the scenery */
	for (r0 = 0; r0 < hy_n && !hy_use(r0); r0++) { }
	if (r0 < hy_n && hy_body_alloc() && hy_body_idle_k(k)) {
		/* state without the clear (hy_body clears Z), then a dummy draw flushes D3D's deferred state before the raw JUMP */
		if (!hy_state(k, hy_front_e, 0u)) goto out;
		hy_vbh[0].data = (u32)rng[r0].vb & 0x0FFFFFFFu;
		GC_SETSTREAM(0, (u32)&hy_vbh[0], rng[r0].stride);
		HY_DRAWIDX(5u, 3u, hy_dummy);
		if ((e = hy_head_jump(k))) goto out;
	}
	/* D3D path: the one and only Z clear is in hy_state (the JUMP path never reaches here with a body pushed) */
	if (!hy_state(k, hy_front_e, 1u)) goto out;
	GC_SETVSCONST(-96, hy_rows, 4);
	gspan_begin(GSPAN_G12(1));
	for (r = 0, i = 0; r < hy_n; r++) {
		struct se_vbh *h = &hy_vbh[i++ & 1u];
		if (!hy_use(r)) continue;
		h->data = (u32)rng[r].vb & 0x0FFFFFFFu;
		GC_SETSTREAM(0, (u32)h, rng[r].stride);
		HY_DRAWIDX(5u, 3u * hy_nt(r), hy_ix(r));
	}
	gspan_end(GSPAN_G12(1));
	e = gown_report(HY_SLOT0 + k);
	if (e && push_begin(4)) {
		PUSH_HDR(0x0110u, 1); PUSH_EMIT(0);
		PUSH_HDR(0x17D0u, 1); PUSH_EMIT((e & 0x2FFFFFFu) | 0x1000000u);
		if (!push_end()) e = 0;
	} else if (e) {
		e = 0;
	}
out:
	gpu_ctx_restore(&hy_ctx);
	gp_gate.in_preempt--;
	hp.g0 = HY_PTIMER;
	push_kick();
	gown_end(GOR_HYB, GO_RS | GO_REPORT | GO_KEEPRT);
	if (e) {
		hy_z_fence[k] = e;
		HY_ST_ADD(H_TRIS, hy_ntri);
		HY_ST_ADD(H_RANGES, hy_n);
	}
	return e;
}

/* HY_SCN_BEGIN (tools/hosttest/occ_hyb_slicea_test.go compiles this block as is) */
typedef u32 __attribute__((may_alias)) hy_u32a;
struct hy_sobj { const u16 *ix; const float *vs; u16 ntri, nv; };   /* one scenery object: local u16 indices, world float3 vertices */

/* BEGIN (5) + inline indices (two u16 per dword, <= 0x1FF dwords a chunk) + odd tail + END */
typedef u32 __attribute__((may_alias, aligned(2))) hy_u32u;   /* two u16 indices as one (possibly 2-aligned) dword */
/* n dwords to write-combined memory: rep movsl when long enough to pay its start-up, else a word loop (ascending, the WC buffer merges them) */
static inline void hy_cpy32(hy_u32a *d, const hy_u32u *s, u32 n)
{
	if (n >= 24u) {
		unsigned long c = n;
		__asm__ volatile("rep movsl" : "+D"(d), "+S"(s), "+c"(c) :: "memory");
	} else {
		u32 q;
		for (q = 0; q < n; q++) d[q] = s[q];
	}
}
__attribute__((optimize("O2"))) static u32 *hy_idx_draw(u32 *p, const u16 *ix, u32 n)
{
	u32 j = 0;
	*p++ = 0x000417FCu; *p++ = 5u;
	while (n - j >= 2u) {
		u32 c = (n - j) / 2u;
		if (c > 0x1FFu) c = 0x1FFu;
		*p++ = 0x40000000u | (c << 18) | 0x1800u;
		hy_cpy32((hy_u32a *)p, (const hy_u32u *)(ix + j), c);   /* little endian: ix[j] | ix[j + 1] << 16 */
		p += c; j += 2u * c;
	}
	if (j < n) { *p++ = 0x00041808u; *p++ = ix[j]; }
	*p++ = 0x000417FCu; *p++ = 0;
	return p;
}

/* upper bound of the dwords of one draw of n indices: stride + array offset + BEGIN/END + chunk headers + odd tail */
static inline u32 hy_draw_dw(u32 n) { return 8u + n / 2u + 2u * (n / 0x3FEu + 1u); }

/* Pack the scenery set behind the BSP words (p, the first free word of the buffer at base, bbytes long) in the ONE WC buffer: commands grow up
 * from p, the vertices (12 B, each object 16-byte aligned; copied here, never read by the GPU from cached memory) grow DOWN from the end;
 * 20 words stay free for the body tail. The fit is checked first for the whole set, nothing is written otherwise (0 = does not fit).
 * NV097 0x039C SET_CULL_FACE = 0x404 FRONT (front face stays CW 0x900 from hy_state): scenery front faces have screen area < 0
 * (hy_scn_body), the BSP front = +1 state (0x405 BACK) would cull them. cull_end restores the BSP value. */
__attribute__((optimize("O2"))) static u32 *hy_scn_pack(u32 *p, u32 *base, u32 bbytes, const struct hy_sobj *o, u32 m, u32 cull_end)
{
	u32 i, dw = (u32)(p - base) + 6u + 20u, vb = 0, vtop = bbytes;
	for (i = 0; i < m; i++) {
		dw += hy_draw_dw(3u * o[i].ntri);
		vb += ((u32)o[i].nv * 12u + 15u) & ~15u;
	}
	if (dw * 4u + vb > bbytes) return 0;
	*p++ = 0x0004039Cu; *p++ = 0x404u;
	*p++ = 0x00041760u; *p++ = (12u << 8) | 0x32u;
	for (i = 0; i < m; i++) {
		u32 nb = (u32)o[i].nv * 12u;
		hy_u32a *d;
		const hy_u32a *s = (const hy_u32a *)o[i].vs;
		vtop -= (nb + 15u) & ~15u;
		d = (hy_u32a *)((u8 *)base + vtop);
		hy_cpy32(d, (const hy_u32u *)s, nb / 4u);
		*p++ = 0x00041720u; *p++ = (u32)(__INTPTR_TYPE__)d & 0x0FFFFFFFu;
		p = hy_idx_draw(p, o[i].ix, 3u * o[i].ntri);
	}
	*p++ = 0x0004039Cu; *p++ = cull_end;
	return p;
}
/* HY_SCN_END */

/* The scenery occluders the CPU occ_scen_raster() would raster for this camera (hy_ecam), same filters, nearest first, SC_BUDGET:
 * drawn LAST frame (at E, frame N+1, occ_frame_no already counts it), valid cache entry, sphere in front, >= SC_MINPX texels radius. */
static u32 hy_scn_sel(u8 *ord)
{
	const struct hy_cam *c = &hy_ecam;
	float key[SC_N];
	u32 i, k, m = 0, budget = SC_BUDGET;
	for (i = 0; i < SC_N; i++) {
		const struct scen *e = &sc[i];
		float dx, dy, dz, z, r;
		if (!e->datum || !e->ntri || e->need || e->drawn + 1u != occ_frame_no) continue;
		if (!sc_same(e, e->datum) || ((((const u8 *)e->datum)[0x64]) & 0x1Fu) != 6u) continue;
		dx = e->sph[0] - c->P[0]; dy = e->sph[1] - c->P[1]; dz = e->sph[2] - c->P[2];
		z = dx * c->F[0] + dy * c->F[1] + dz * c->F[2]; r = e->sph[3];
		if (z + r < ZN) continue;
		if (z - r > ZN && r * c->sxk < SC_MINPX * (z - r)) continue;
		key[m] = z - r; ord[m++] = (u8)i;
	}
	for (i = 1; i < m; i++) {
		float kk = key[i]; u8 oo = ord[i]; int j = (int)i - 1;
		while (j >= 0 && key[j] > kk) { key[j + 1] = key[j]; ord[j + 1] = ord[j]; j--; }
		key[j + 1] = kk; ord[j + 1] = oo;
	}
	for (k = 0; k < m; k++) {
		if (sc[ord[k]].ntri > budget) break;
		budget -= sc[ord[k]].ntri;
	}
	return k;
}

/* hy_scn_ok := 1 when the pass holds exactly the set occ_scen_raster would raster (also none), 0 = the CPU raster must run.
 * Winding (hy_scn_pack): occ_scenery.c orders every cached triangle with (b-a)x(c-a) along the outward vertex normal, so a face the camera
 * sees has world (b-a)x(c-a).(cam-a) > 0 <=> view det[a b c] > 0 (view rows R = F x U, U, F, a left-handed map of the world: det < 0).
 * hy_rows_of gives x = 128 ndc_x + 128.53125, y = -72 ndc_y + 72.53125 (the CPU proj() maps), so the screen area (b-a)x(c-a) of the
 * perspective image is det / (az bz cz) with the y flip: < 0. Level front faces have area * front > 0, GPU state front = +1: FRONT_FACE
 * CW (0x900) + CULL_FACE BACK (0x405) keeps area > 0; the scenery needs the other half: CULL_FACE FRONT (0x404), independent of `front`. */
static u32 *hy_scn_body(u32 *p, u32 *base, u32 bbytes, u32 tail_dw)
{
	struct hy_sobj o[SC_N];
	u8 ord[SC_N];
	u32 m, i, tris = 0, *q, eff_bytes;
	hy_scn_ok = 0;
	if (HY_SCN_OFF() || !occ_sctri) return p;
	if (!(m = hy_scn_sel(ord))) { hy_scn_ok = 1; return p; }
	for (i = 0; i < m; i++) {
		const struct scen *e = &sc[ord[i]];
		o[i].ix = SC_IDX + 3u * e->tri0; o[i].vs = SC_VERT + 3u * e->v0; o[i].ntri = e->ntri; o[i].nv = e->nv;
		tris += e->ntri;
	}
	eff_bytes = (tail_dw > 20u && bbytes > (tail_dw - 20u) * 4u) ? (bbytes - (tail_dw - 20u) * 4u) : bbytes;
	if (!(q = hy_scn_pack(p, base, eff_bytes, o, m, hy_front_e > 0.0f ? 0x405u : 0x404u))) { HY_ST_INC(H_SCN_FULL); return p; }
	hy_scn_ok = 1;
	HY_ST_ADD(H_SCN_OBJ, m); HY_ST_ADD(H_SCN_TRIS, tris);
	return q;
}

/* ---- #1171 Slice 2: Top-slot VS load + Self-Contained NV097 Prologue (epilogue in gpu_preempt.c) ---- */
static u32 hy_vs_ensure_top(void)
{
	u32 obj;
	if (!hy_vsh) return 0u;
	if (hy_vs_loaded) { gp_set_vs_ceil(hy_vs_slot); return 1u; }
	obj = hy_vsh & ~1u; /* D3D8 VS handle has bit 0 set to distinguish from FVF */
	hy_vs_n = *(const u32 *)(obj + 0x10u);
	if (!hy_vs_n || hy_vs_n > 16u) return 0u;
	hy_vs_slot = 136u - hy_vs_n;
	GC_LOADVS(hy_vsh, hy_vs_slot);
	gp_set_vs_ceil(hy_vs_slot);
	hy_vs_loaded = 1u;
	return 1u;
}

__attribute__((optimize("O2"))) static u32 *hy_emit_prologue(u32 *p, u32 k, float fr, u32 zero_ps)
{
	*p++ = 0x00040110u; *p++ = 0u; /* WAIT_FOR_IDLE before surface switch */
	*p++ = 0x00180200u;
	*p++ = (HY_W << 16);
	*p++ = (HY_H << 16);
	*p++ = 0x00000113u;
	*p++ = ((HY_W * 2u) << 16) | (HY_W * 2u);
	*p++ = hy_qdata & 0x0FFFFFFFu;
	*p++ = (hyb_va + k * HY_BYTES) & 0x0FFFFFFFu;
	*p++ = 0x00100A20u; *p++ = 0x43008800u; *p++ = 0x42911000u; *p++ = 0u; *p++ = 0u;
	*p++ = 0x00100AF0u; *p++ = 0x43000000u; *p++ = 0xC2900000u; *p++ = 0x477FFF00u; *p++ = 0u;
	*p++ = 0x00080394u; *p++ = 0u; *p++ = 0x477FFF00u;
	*p++ = 0x00040358u; *p++ = 0u;
	*p++ = 0x0004030Cu; *p++ = 1u;
	*p++ = 0x0004035Cu; *p++ = 1u;
	*p++ = 0x00040354u; *p++ = 0x201u;
	*p++ = 0x00040304u; *p++ = 0u;
	*p++ = 0x0004033Cu; *p++ = 0u;
	*p++ = 0x000402A8u; *p++ = 0u;
	*p++ = 0x0004032Cu; *p++ = 0u;
	*p++ = 0x000403A0u; *p++ = 0x900u;
	*p++ = 0x00040308u; *p++ = 1u;
	*p++ = 0x0004039Cu; *p++ = fr > 0.0f ? 0x405u : 0x404u;
	*p++ = 0x00040330u; *p++ = 1u;
	*p++ = 0x00080384u; *p++ = 0x3F800000u; *p++ = 0x40000000u;
	if (zero_ps) { *p++ = 0x00041E70u; *p++ = 0u; } /* NV097_SET_SHADER_STAGE_PROGRAM = 0 (not 0x1E60 COMBINER_CONTROL!) */
	*p++ = 0x00041EA0u; *p++ = hy_vs_slot;
	return p;
}

__attribute__((optimize("O2"))) static u32 *hy_body_slot_core(u32 k, u32 e, u32 gb, u32 ge, u32 zero_ps)
{
	u32 bva = hy_bva_of(k), bsz = hy_bsz_of();
	u32 *p = (u32 *)bva, *lim = (u32 *)(bva + bsz) - HY_TAIL_DW, r, i, st = 0;
	hy_scn_ok = 0;
	p = hy_emit_prologue(p, k, hy_front_e, zero_ps);
	*p++ = 0x00041EA4u; *p++ = 0;
	*p++ = 0x00400B80u;
	for (i = 0; i < 16u; i++) { union { float f; u32 u; } x; x.f = hy_rows[i]; *p++ = x.u; }
	if (gb && ge) { *p++ = 0x000417D0u; *p++ = (gb & 0x2FFFFFFu) | 0x1000000u; }
	*p++ = 0x00081D98u; *p++ = ((HY_W - 1u) << 16); *p++ = ((HY_H - 1u) << 16);
	*p++ = 0x000C1D8Cu; *p++ = 0x0000FFFFu; *p++ = 0u; *p++ = 0x00000001u;
	for (r = 0; r < hy_n; r++) {
		const u16 *ix = hy_ix(r);
		u32 n = 3u * hy_nt(r);
		if (!hy_use(r)) continue;
		if (p + hy_draw_dw(n) > lim) return 0;
		if (rng[r].stride != st) { st = rng[r].stride; *p++ = 0x00041760u; *p++ = (st << 8) | 0x32u; }
		*p++ = 0x00041720u; *p++ = (u32)rng[r].vb & 0x0FFFFFFFu;
		p = hy_idx_draw(p, ix, n);
	}
	p = hy_scn_body(p, (u32 *)bva, bsz, HY_TAIL_DW);
	*p++ = 0x00040110u; *p++ = 0; /* WAIT_FOR_IDLE */
	if (gb && ge) { *p++ = 0x000417D0u; *p++ = (ge & 0x2FFFFFFu) | 0x1000000u; }
	*p++ = 0x000417D0u; *p++ = (e & 0x2FFFFFFu) | 0x1000000u;
	HY_ST_ADD(H_BODY_DW, (u32)(p - (u32 *)bva));
	return p;
}

/* (a) state-free WC body entered by a ring JUMP (HEAD path) whose word is at ret - 4; returns end VA, 0 = does not fit */
__attribute__((optimize("O2"))) static u32 hy_body(u32 k, u32 e, u32 ret, u32 gb, u32 ge)
{
	u32 bva = hy_bva_of(k), bsz = hy_bsz_of();
	u32 *p = (u32 *)bva, *lim = (u32 *)(bva + bsz) - 20, r, i, st = 0;
	hy_scn_ok = 0;
	*p++ = 0x00041EA4u; *p++ = 0;
	*p++ = 0x00400B80u;
	for (i = 0; i < 16u; i++) { union { float f; u32 u; } x; x.f = hy_rows[i]; *p++ = x.u; }
	if (gb && ge) { *p++ = 0x000417D0u; *p++ = (gb & 0x2FFFFFFu) | 0x1000000u; }
	/* Z-only clear (LIN_D16 1.0f = 0x0000FFFF) inside WC body so unused armed slots cost 0 GPU clear work */
	*p++ = 0x00081D98u; *p++ = ((HY_W - 1u) << 16); *p++ = ((HY_H - 1u) << 16);
	*p++ = 0x000C1D8Cu; *p++ = 0x0000FFFFu; *p++ = 0u; *p++ = 0x00000001u;
	for (r = 0; r < hy_n; r++) {
		const u16 *ix = hy_ix(r);
		u32 n = 3u * hy_nt(r);
		if (!hy_use(r)) continue;
		if (p + hy_draw_dw(n) > lim) return 0;
		if (rng[r].stride != st) { st = rng[r].stride; *p++ = 0x00041760u; *p++ = (st << 8) | 0x32u; }
		*p++ = 0x00041720u; *p++ = (u32)rng[r].vb & 0x0FFFFFFFu;
		p = hy_idx_draw(p, ix, n);
	}
	p = hy_scn_body(p, (u32 *)bva, bsz, 20u); /* #1206 Slice B: scenery occluders behind the BSP ranges, vertices in the buffer's tail */
	*p++ = 0x00040110u; *p++ = 0; /* WAIT_FOR_IDLE */
	if (gb && ge) { *p++ = 0x000417D0u; *p++ = (ge & 0x2FFFFFFu) | 0x1000000u; }
	*p++ = 0x000417D0u; *p++ = (e & 0x2FFFFFFu) | 0x1000000u;
	*p++ = HS_JMP(ret); /* return JUMP behind the ring word that entered the body */
	HY_ST_ADD(H_BODY_DW, (u32)(p - (u32 *)bva));
	return (u32)p;
}

static void hy_code(u32 c) { hp.code |= c; }
static u32 hy_pop(u32 v) { u32 n = 0; while (v) { v &= v - 1u; n++; } return n; }

/* E = CALL render_windows @0xBCCC9 (40_gpu_timing.asm t0d_rw), once a frame */
void hyb_e(u32 count, u32 gcal)
{
	CV_SCOPE(CV_HYB);
	u32 t0 = PF_R0(CULL_HYB), k = occ_frame_no & 1u, path = 0, e = 0, pt = 0;
	if (gcal) hy_gcal = gcal;
	hp.on = 0; hp.code = 0; hp.done = 0; hp.late = 0; hp.e_head = 0; hp.e_slot = 0; hp.lat_done = 0; hp.scn_ok = 0;
	hy_e_fno = occ_frame_no;
	if (!hyb_on) return;
	HY_ST_INC(H_FRAMES);
	if (!hy_elig(count)) { HY_ST_INC(H_PCPU); return; }
	hy_code(HC_ELIG);
	path = hy_select();
	if (path != hy_last_path) HY_ST_INC(H_SWITCH);
	hy_last_path = path;
	if (!path) { HY_ST_INC(H_PCPU); return; }
	if (hyb_on != 3u && mem_pressure_active()) { HY_ST_INC(H_PCPU); return; }
	if (!hy_alloc()) { HY_ST_INC(H_NE + 6); HY_ST_INC(H_PCPU); return; }
	if (!hy_cam_e(&hy_ecam)) { HY_ST_INC(H_NE + 7); HY_ST_INC(H_PCPU); return; }
	hy_rows_of(&hy_ecam);
	hy_front_e = front;

	/* (a) #1171 Slice 2: 64-slot gpu_preempt build-first zero-cost NOP-JUMP injection */
	hy_slot_hit_sid = 0xFFu;
	hy_z_rlin_valid = 0u;
	if (HY_SLOT_EN() && hy_vs_ensure_top() && hy_slot_mask) {
		u32 sid = GP_SID_NONE, gb, ge, se, *tail, *bend;
		hy_poll_idle();
		if (hy_body_alloc() && hy_body_idle_k(k)) {
			u32 bva = hy_bva_of(k), bk = hy_bk(k);
			if (gp_claim(occ_frame_no - 2u, hyb_margin, &sid) && (se = gown_report(HY_SLOT0 + 2u + k)) != 0u) {
				u32 t1 = pf_now(), want_ps = gp_slot_ps_has(sid);
				gb = gspan_slot_ent(GSPAN_G12(1), 0u);
				ge = gspan_slot_ent(GSPAN_G12(1), 1u);
				tail = hy_body_slot_core(k, se, gb, ge, want_ps);
				HY_ST_ADD(H_FILL_US, hy_us(pf_now() - t1));
				if (!tail) {
					HY_ST_INC(H_S_NOBODY);
				} else {
					u32 tries;
					for (tries = 0u; tries < 4u; tries++) {
						u32 f;
						if (tries > 0u && !gp_claim_ps(occ_frame_no - 2u, hyb_margin, (s32)want_ps, &sid)) break;
						bend = gp_emit_epilogue(tail, sid);
						gown_begin(GOR_HYB);
						f = gp_commit(sid, bva, (u32)bend, HYB_CONFIRM_MIN);
						gown_end(GOR_HYB, GO_PB);
						if (!f) { HY_ST_INC(H_S_PASSED); continue; }
						hy_body_inuse[bk] = 1u;
						hy_body_fence[bk] = se;
						hy_body_rlin[bk] = gp_slot_lin(sid) + 4u;
						hy_z_rlin = hy_body_rlin[bk];
						hy_z_rlin_valid = 1u;
						hy_z_fence[k] = se;
						e = se; pt |= HC_SLOT; hp.e_slot = e; hp.g0 = HY_PTIMER; hp.scn_ok = hy_scn_ok;
						if (f == 2u) { HY_ST_INC(H_S_LOST); hy_code(HC_LOST); }
						else { hy_slot_hit_sid = sid; if (hy_slot_hits < 4u) hy_slot_hits++; }
						HY_ST_ADD(H_TRIS, hy_ntri);
						HY_ST_ADD(H_RANGES, hy_n);
						break;
					}
				}
			} else {
				HY_ST_INC(H_S_PASSED);
			}
		} else {
			HY_ST_INC(H_S_NOBODY);
		}
	}

	/* (b) HEAD of N+1 unless slot committed */
	if (!(pt & HC_SLOT) || (hp.code & HC_LOST)) {
		u32 eh = hy_submit_head(k);
		if (eh) {
			u32 bk = hy_bk(k);
			if (hy_body_inuse[bk] && (hp.code & HC_LOST)) hy_body_fence[bk] = eh; /* ordered after lost slot: guaranteed to land */
			hp.scn_ok = (pt & HC_SLOT) ? (hp.scn_ok & hy_scn_cur) : hy_scn_cur; /* slot lost + head: either may be the last to run */
			hp.e_head = eh; pt |= HC_HEAD; if (!e) e = eh;
			if (hy_slot_hit_sid == 0xFFu) hy_slot_hit_sid = 0xFEu;
		}
	}
	if (!e) { HY_ST_INC(H_SUBFAIL); HY_ST_INC(H_PCPU); return; }
	hy_code(pt);
	HY_ST_INC(pt == (HC_HEAD | HC_SLOT) ? H_PT_BOTH : pt == HC_SLOT ? H_PT_SLOT : H_PT_HEAD);
	HY_ST_INC(hyb_on == 1u ? H_PVER : H_PHYB);
	hp.on = 1; hp.fno = occ_frame_no; hp.k = k;
#ifdef DETCTR
	hp.verify = hyb_on == 1u;
	if (hp.verify) hy_code(HC_VERIFY);
#endif
	hy_ds_frame = occ_frame_no;
	hy_sub_cyc = PF_CLOSE(CULL_HYB, t0);
	HY_ST_ADD(H_SUB_US, hy_us(hy_sub_cyc));
}

/* (a) #1171 Slice 2: automatic draw-call-paced 128-slot gpu_preempt (~56/frame across 2 frames + multi-window/mirror) */
volatile struct gp_gate_s gp_gate;
static u32 gp_draw_fno, gp_frame_draws, gp_frame_slots, gp_draw_cd, gp_draw_stride = 4u;
static u32 gp_start_lin, gp_end_lin, gp_last_lin, gp_byte_stride = 4096u;

void gp_draw_tick(void)
{
	u32 lin;
	if (!gp_gate.active || gp_gate.in_preempt || !hyb_on || !HY_SLOT_EN()) return;
	if (!occ_valid || (TF_MSTYPE & 0x3000u) || hy_lock) return;
	if ((hyb_on != 3u && mem_pressure_active()) || !hyb_va || !hy_vs_ensure_top()) return;
	if (*(volatile const s16 *)0x2FC6C2 != 0) hy_mirror_fno = occ_frame_no;
	lin = gp_plin();
	if (gp_draw_fno != occ_frame_no) {
		if (gp_frame_draws) {
			u32 ds = gp_frame_draws / 56u, bs = (gp_end_lin - gp_start_lin) / 56u;
			gp_draw_stride = ds < 1u ? 1u : (ds > 32u ? 32u : ds);
			gp_byte_stride = bs < GP_SAFE_MARGIN ? GP_SAFE_MARGIN : (bs > 16384u ? 16384u : bs);
		}
		gp_draw_fno = occ_frame_no; gp_frame_draws = gp_frame_slots = gp_draw_cd = 0u;
		gp_start_lin = gp_last_lin = lin;
	}
	gp_frame_draws++; gp_end_lin = lin;
	if (gp_frame_slots >= 56u || (++gp_draw_cd < gp_draw_stride && (lin - gp_last_lin) < gp_byte_stride)) return;
	gp_draw_cd = 0u;
	if (gp_arm(0u) != GP_SID_NONE) {
		gp_last_lin = gp_plin();
		gp_frame_slots++;
		hy_slot_mask = 1u;
		HY_ST_INC(H_S_ARM);
	}
}

void hyb_slot_arm_id(u32 tag) /* pre-Present tail slot S15 only */
{
	CV_SCOPE(CV_HYB);
	gp_gate.active = 0u;
	if (!hyb_on || !HY_SLOT_EN() || !occ_valid || (TF_MSTYPE & 0x3000u) || hy_lock) return;
	if ((hyb_on != 3u && mem_pressure_active()) || !hyb_va || !hy_vs_ensure_top()) return;
	if (gp_arm(tag & 0xFu) != GP_SID_NONE) {
		hy_slot_mask = 1u;
		HY_ST_INC(H_S_ARM);
	}
}

/* D-STALL + pre-Present slot S15 (31_present_pacing.asm) */
void hyb_present(u32 res_pending)
{
	CV_SCOPE(CV_HYB);
	if (res_pending == 0xFFFFFFFFu) hyb_slot_arm_id(15u);
	if (!hyb_on || !(hyb_fl & HF_DSTALL) || hy_ds_frame != occ_frame_no || !hyb_va || res_pending != 0xFFFFFFFFu) return;
	if (GC_D(0x40C) != GC_DEV + 0x2150u || (TF_MSTYPE & 0x3000u) || !gown_rawok()) return;
	gown_begin(GOR_HYB);
	GC_SETRT((u32)&hy_col, 0);
	gown_end(GOR_HYB, 0);
	HY_ST_INC(H_DSTALL);
}

/* ---- readback: MMX/SSE1 only (Pentium III): q = (~d * F) >> 16 is pmulhuw (F <= 20866 as nearc >= 0.0625), the unsigned 16-bit min is
 * pminsw on values XOR 0x8000; the eroded rows stay in that domain until the final store. #1206 Slice D: the kernels no longer end in emms (the
 * callers issue one: hy_rowto per row, hy_collect_zb per 8-row band; nothing between them touches x87); the horizontal 3-tap min works on aligned
 * qwords with shifts (no 8-byte loads that split a 32 B cache line); the F / 0x8000 constants are built once, not on every call's stack. ---- */
/* HY_RB_BEGIN (tools/hosttest/occ_hyb_slicea_test.go compiles this block as is) */
#define HY_TW (HY_W / 8u)                                 /* 8x8 hi-Z tiles in a row of the buffer */
#define HY_MMX "mm0", "mm1", "mm2", "mm3", "mm4", "mm5", "mm6", "mm7"
#define HY_EMMS() __asm__ volatile("emms" ::: "memory")
static u16 hr_h[3][OW] __attribute__((aligned(16)));    /* horizontally eroded rows y-1, y, y+1 (XOR 0x8000) */
static u32 hy_F; /* q = ((65535 - d) * F) >> 16 */
static u16 hy_fv[4] __attribute__((aligned(8)));         /* hy_F in the four lanes (rebuilt only when hy_F changed) */
static u32 hy_fv_f = 0xFFFFFFFFu;
static const u16 hy_kx[4] __attribute__((aligned(8))) = { 0x8000, 0x8000, 0x8000, 0x8000 };

static inline void hy_fv_set(void)
{
	if (hy_fv_f != hy_F) { hy_fv[0] = hy_fv[1] = hy_fv[2] = hy_fv[3] = (u16)hy_F; hy_fv_f = hy_F; }
}

/* one 256-texel source row -> dst, q (no erode); returns the OR of all results (non-zero test of the row) */
__attribute__((optimize("O2"))) static u32 hy_rb_fetch(const u32 *src, u16 *dst)
{
	u32 any, n = HY_W / 16u;
	__asm__ volatile(
		"movq   %[f], %%mm5\n\t"
		"pcmpeqw %%mm4, %%mm4\n\t"
		"pxor   %%mm6, %%mm6\n\t"
		"1:\n\t"
		"prefetchnta 512(%[s])\n\t"                 /* the next source row */
		"movq   (%[s]), %%mm0\n\t"
		"movq   8(%[s]), %%mm1\n\t"
		"movq   16(%[s]), %%mm2\n\t"
		"movq   24(%[s]), %%mm3\n\t"
		"pxor   %%mm4, %%mm0\n\t"                   /* 65535 - d */
		"pxor   %%mm4, %%mm1\n\t"
		"pxor   %%mm4, %%mm2\n\t"
		"pxor   %%mm4, %%mm3\n\t"
		"pmulhuw %%mm5, %%mm0\n\t"                  /* * F >> 16 */
		"pmulhuw %%mm5, %%mm1\n\t"
		"pmulhuw %%mm5, %%mm2\n\t"
		"pmulhuw %%mm5, %%mm3\n\t"
		"movq   %%mm0, (%[d])\n\t"
		"movq   %%mm1, 8(%[d])\n\t"
		"movq   %%mm2, 16(%[d])\n\t"
		"movq   %%mm3, 24(%[d])\n\t"
		"por    %%mm0, %%mm6\n\t"
		"por    %%mm1, %%mm6\n\t"
		"por    %%mm2, %%mm6\n\t"
		"por    %%mm3, %%mm6\n\t"
		"add    $32, %[s]\n\t"
		"add    $32, %[d]\n\t"
		"dec    %[n]\n\t"
		"jnz    1b\n\t"
		"movq   %%mm6, %%mm0\n\t"
		"psrlq  $32, %%mm0\n\t"
		"por    %%mm0, %%mm6\n\t"
		"movd   %%mm6, %[any]\n\t"
		: [s] "+r"(src), [d] "+r"(dst), [n] "+r"(n), [any] "=m"(any)
		: [f] "m"(hy_fv)
		: "memory", "cc", HY_MMX);
	return any;
}

/* source row y -> hr_h[y % 3]: q ^ 0x8000, then h[x] = min(s[x-1], s[x], s[x+1]) (edges replicated) in the same pass. Aligned qword loads only:
 * lane x-1 / x+1 come from shifting the current qword and OR-ing the neighbour's edge lane (psllq 16 | psrlq 48 on the previous qword, psrlq 16 |
 * psllq 48 on the next one). Texel 0 / 255 replicate through the pad (prev = cur << 48, next = cur's top lane kept in place). */
__attribute__((optimize("O2"))) static void hy_rb_hrow(const u32 *base, u32 y)
{
	const u32 *src = base + y * (HY_W / 2u);
	u16 *dst = hr_h[y % 3u];
	u32 n = HY_W / 4u - 1u;                              /* qwords 0..62 in the loop (each reads its successor), 63 after it */
	__asm__ volatile(
		"movq   %[f], %%mm5\n\t"
		"movq   %[k], %%mm7\n\t"
		"pcmpeqw %%mm4, %%mm4\n\t"
		"movq   (%[s]), %%mm0\n\t"                  /* cur = q(0) */
		"pxor   %%mm4, %%mm0\n\t"
		"pmulhuw %%mm5, %%mm0\n\t"
		"pxor   %%mm7, %%mm0\n\t"
		"movq   %%mm0, %%mm6\n\t"
		"psllq  $48, %%mm6\n\t"                     /* prev of qword 0: texel 0 in the top lane (psrlq 48 -> lane 0 = texel 0) */
		"1:\n\t"
		"prefetchnta 128(%[s])\n\t"
		"movq   8(%[s]), %%mm1\n\t"                 /* next qword */
		"pxor   %%mm4, %%mm1\n\t"
		"pmulhuw %%mm5, %%mm1\n\t"
		"pxor   %%mm7, %%mm1\n\t"
		"movq   %%mm0, %%mm2\n\t"
		"psllq  $16, %%mm2\n\t"
		"movq   %%mm6, %%mm3\n\t"
		"psrlq  $48, %%mm3\n\t"
		"por    %%mm3, %%mm2\n\t"                   /* x - 1 */
		"pminsw %%mm0, %%mm2\n\t"
		"movq   %%mm0, %%mm3\n\t"
		"psrlq  $16, %%mm3\n\t"
		"movq   %%mm1, %%mm6\n\t"
		"psllq  $48, %%mm6\n\t"
		"por    %%mm6, %%mm3\n\t"                   /* x + 1 */
		"pminsw %%mm3, %%mm2\n\t"
		"movq   %%mm2, (%[d])\n\t"
		"movq   %%mm0, %%mm6\n\t"                   /* prev = cur */
		"movq   %%mm1, %%mm0\n\t"                   /* cur = next */
		"add    $8, %[s]\n\t"
		"add    $8, %[d]\n\t"
		"dec    %[n]\n\t"
		"jnz    1b\n\t"
		"movq   %%mm0, %%mm2\n\t"                   /* qword 63: x + 1 of its last lane is texel 255 itself */
		"psllq  $16, %%mm2\n\t"
		"psrlq  $48, %%mm6\n\t"
		"por    %%mm6, %%mm2\n\t"
		"pminsw %%mm0, %%mm2\n\t"
		"movq   %%mm0, %%mm3\n\t"
		"psrlq  $16, %%mm3\n\t"
		"movq   %%mm0, %%mm1\n\t"
		"psrlq  $48, %%mm1\n\t"
		"psllq  $48, %%mm1\n\t"
		"por    %%mm1, %%mm3\n\t"
		"pminsw %%mm3, %%mm2\n\t"
		"movq   %%mm2, (%[d])\n\t"
		: [s] "+r"(src), [d] "+r"(dst), [n] "+r"(n)
		: [f] "m"(hy_fv), [k] "m"(hy_kx)
		: "memory", "cc", HY_MMX);
}

/* d[x] = (min(a[x], b[x], c[x])) ^ 0x8000; returns the OR of the results */
__attribute__((optimize("O2"))) static u32 hy_rb_vmin(const u16 *a, const u16 *b, const u16 *c, u16 *d)
{
	__INTPTR_TYPE__ i = -(__INTPTR_TYPE__)(OW * 2u); /* pointer-sized: the hosttest also builds this on a 64-bit host */
	u32 any;
	a += OW; b += OW; c += OW; d += OW;
	__asm__ volatile(
		"movq   %[k], %%mm7\n\t"
		"pxor   %%mm6, %%mm6\n\t"
		"1:\n\t"
		"movq   (%[a],%[i]), %%mm0\n\t"
		"movq   (%[b],%[i]), %%mm1\n\t"
		"movq   (%[c],%[i]), %%mm2\n\t"
		"movq   8(%[a],%[i]), %%mm3\n\t"
		"movq   8(%[b],%[i]), %%mm4\n\t"
		"movq   8(%[c],%[i]), %%mm5\n\t"
		"pminsw %%mm1, %%mm0\n\t"
		"pminsw %%mm4, %%mm3\n\t"
		"pminsw %%mm2, %%mm0\n\t"
		"pminsw %%mm5, %%mm3\n\t"
		"pxor   %%mm7, %%mm0\n\t"
		"pxor   %%mm7, %%mm3\n\t"
		"movq   %%mm0, (%[d],%[i])\n\t"
		"movq   %%mm3, 8(%[d],%[i])\n\t"
		"por    %%mm0, %%mm6\n\t"
		"por    %%mm3, %%mm6\n\t"
		"add    $16, %[i]\n\t"
		"jnz    1b\n\t"
		"movq   %%mm6, %%mm0\n\t"
		"psrlq  $32, %%mm0\n\t"
		"por    %%mm0, %%mm6\n\t"
		"movd   %%mm6, %[any]\n\t"
		: [i] "+r"(i), [any] "=m"(any)
		: [a] "r"(a), [b] "r"(b), [c] "r"(c), [d] "r"(d), [k] "m"(hy_kx)
		: "memory", "cc", HY_MMX);
	return any;
}

/* GPU depth surface k row y -> dst[OW] (q, HF_ERODE: 3x3 min with replicated edges); returns non-zero when the row has any q. No emms: see above */
__attribute__((optimize("O2"))) static u32 hy_rowto_ne(u32 k, u32 y, u16 *dst)
{
	const u32 *base = (const u32 *)(hyb_va + k * HY_BYTES);
	hy_fv_set();
	if (!(hyb_fl & HF_ERODE)) return hy_rb_fetch(base + y * (HY_W / 2u), dst);
	if (y == 0) hy_rb_hrow(base, 0);
	if (y + 1u < OH) hy_rb_hrow(base, y + 1u);
	return hy_rb_vmin(hr_h[(y ? y - 1u : 0u) % 3u], hr_h[y % 3u], hr_h[(y + 1u < OH ? y + 1u : y) % 3u], dst);
}

__attribute__((unused, optimize("O2"))) static u32 hy_rowto(u32 k, u32 y, u16 *dst)
{
	u32 any = hy_rowto_ne(k, y, dst);
	HY_EMMS();
	return any;
}

/* the 8 buffer rows at r (OW texels apart) -> the min (hz) and max (hx) q of each of the 32 8x8 tiles = occ_hiz_build's hiz / hizx for one tile
 * band, from rows still in L1 (unsigned min / max as pminsw / pmaxsw on q ^ 0x8000) */
#define HY_TR(o) \
		"movq   " #o "(%[r]), %%mm3\n\t" \
		"movq   " #o "+8(%[r]), %%mm4\n\t" \
		"pxor   %%mm7, %%mm3\n\t" \
		"pxor   %%mm7, %%mm4\n\t" \
		"pminsw %%mm3, %%mm0\n\t" \
		"pminsw %%mm4, %%mm0\n\t" \
		"pmaxsw %%mm3, %%mm2\n\t" \
		"pmaxsw %%mm4, %%mm2\n\t"
__attribute__((optimize("O2"))) static void hy_rb_tiles(const u16 *r, u16 *hz, u16 *hx)
{
	u32 n = HY_TW, t;
	__asm__ volatile(
		"movq   %[k], %%mm7\n\t"
		"1:\n\t"
		"movq   (%[r]), %%mm0\n\t"
		"movq   8(%[r]), %%mm1\n\t"
		"pxor   %%mm7, %%mm0\n\t"
		"pxor   %%mm7, %%mm1\n\t"
		"movq   %%mm0, %%mm2\n\t"
		"pminsw %%mm1, %%mm0\n\t"
		"pmaxsw %%mm1, %%mm2\n\t"
		HY_TR(512) HY_TR(1024) HY_TR(1536) HY_TR(2048) HY_TR(2560) HY_TR(3072) HY_TR(3584)
		"pshufw $0x4E, %%mm0, %%mm3\n\t"
		"pshufw $0x4E, %%mm2, %%mm4\n\t"
		"pminsw %%mm3, %%mm0\n\t"
		"pmaxsw %%mm4, %%mm2\n\t"
		"pshufw $0xB1, %%mm0, %%mm3\n\t"
		"pshufw $0xB1, %%mm2, %%mm4\n\t"
		"pminsw %%mm3, %%mm0\n\t"
		"pmaxsw %%mm4, %%mm2\n\t"
		"pxor   %%mm7, %%mm0\n\t"
		"pxor   %%mm7, %%mm2\n\t"
		"movd   %%mm0, %[t]\n\t"
		"movw   %w[t], (%[hz])\n\t"
		"movd   %%mm2, %[t]\n\t"
		"movw   %w[t], (%[hx])\n\t"
		"add    $16, %[r]\n\t"
		"add    $2, %[hz]\n\t"
		"add    $2, %[hx]\n\t"
		"dec    %[n]\n\t"
		"jnz    1b\n\t"
		: [r] "+r"(r), [hz] "+r"(hz), [hx] "+r"(hx), [n] "+r"(n), [t] "=&r"(t)
		: [k] "m"(hy_kx)
		: "memory", "cc", HY_MMX);
}

/* The whole GPU depth surface k -> zb (q, eroded when HF_ERODE) + its tile hi-Z (hz = min, hx = max q per 8x8 tile; the same values occ_hiz_build
 * computes) + the written span per row (a row with any q: the full width, else untouched = empty), in 8-row bands with one emms each: the buffer is
 * read once, while the band is still in L1, instead of again in a separate 72 KB pass. */
__attribute__((optimize("O2"))) static void hy_collect_zb(u32 k, u16 *zb, u16 *hz, u16 *hx, u8 *x0, u8 *x1)
{
	u32 ty, y;
	for (ty = 0; ty < OH / 8u; ty++) {
		for (y = ty * 8u; y < ty * 8u + 8u; y++) {
			if (hy_rowto_ne(k, y, zb + y * OW)) { x0[y] = 0; x1[y] = (u8)(OW - 1u); }
			else { x0[y] = 0xFFu; x1[y] = 0; }
		}
		hy_rb_tiles(zb + ty * 8u * OW, hz + ty * HY_TW, hx + ty * HY_TW);
		HY_EMMS();
	}
}

/* #1282 (#1261 S1): single-pass fused PIII MMX/SSE1 (pxor/pmulhuw/pminsw/pmaxsw/pshufw/prefetchnta, NO SSE2).
 * Streams 8 rows of cached WB LIN_D16 hy_z[k] (512 B/row) per tile band -> converts q = ((65535 - d) * hy_F) >> 16,
 * writes exact occ_zb once, and computes REAL min_q (hz) and max_q (hx) per 8x8 tile in registers.
 * Eliminates the 3-pass 3x3 erode (hr_h) and the second 72 KB occ_zb read in hy_rb_tiles while keeping 100% exact per-texel culling. */
#define HY_FR(o) \
		"movq    " #o "(%[s]), %%mm2\n\t" \
		"movq    " #o "+8(%[s]), %%mm3\n\t" \
		"pxor    %%mm4, %%mm2\n\t" \
		"pxor    %%mm4, %%mm3\n\t" \
		"pmulhuw %%mm5, %%mm2\n\t" \
		"pmulhuw %%mm5, %%mm3\n\t" \
		"movntq  %%mm2, " #o "(%[d])\n\t" \
		"movntq  %%mm3, " #o "+8(%[d])\n\t" \
		"pxor    %%mm7, %%mm2\n\t" \
		"pxor    %%mm7, %%mm3\n\t" \
		"pminsw  %%mm2, %%mm0\n\t" \
		"pminsw  %%mm3, %%mm0\n\t" \
		"pmaxsw  %%mm2, %%mm6\n\t" \
		"pmaxsw  %%mm3, %%mm6\n\t"
__attribute__((optimize("O2"))) static void hy_collect_zb_fused_strip(const u16 *s, u16 *d, u16 *hz, u16 *hx)
{
	u32 n = HY_TW, t;
	__asm__ volatile(
		"movq    %[k], %%mm7\n\t"
		"movq    %[f], %%mm5\n\t"
		"pcmpeqw %%mm4, %%mm4\n\t"
		"1:\n\t"
		"prefetchnta 2048(%[s])\n\t"
		"movq    (%[s]), %%mm0\n\t"
		"movq    8(%[s]), %%mm1\n\t"
		"pxor    %%mm4, %%mm0\n\t"
		"pxor    %%mm4, %%mm1\n\t"
		"pmulhuw %%mm5, %%mm0\n\t"
		"pmulhuw %%mm5, %%mm1\n\t"
		"movntq  %%mm0, (%[d])\n\t"
		"movntq  %%mm1, 8(%[d])\n\t"
		"pxor    %%mm7, %%mm0\n\t"
		"pxor    %%mm7, %%mm1\n\t"
		"movq    %%mm0, %%mm6\n\t"
		"pminsw  %%mm1, %%mm0\n\t"
		"pmaxsw  %%mm1, %%mm6\n\t"
		HY_FR(512) HY_FR(1024) HY_FR(1536) HY_FR(2048) HY_FR(2560) HY_FR(3072) HY_FR(3584)
		"pshufw  $0x4E, %%mm0, %%mm1\n\t"
		"pshufw  $0x4E, %%mm6, %%mm2\n\t"
		"pminsw  %%mm1, %%mm0\n\t"
		"pmaxsw  %%mm2, %%mm6\n\t"
		"pshufw  $0xB1, %%mm0, %%mm1\n\t"
		"pshufw  $0xB1, %%mm6, %%mm2\n\t"
		"pminsw  %%mm1, %%mm0\n\t"
		"pmaxsw  %%mm2, %%mm6\n\t"
		"pxor    %%mm7, %%mm0\n\t"
		"pxor    %%mm7, %%mm6\n\t"
		"movd    %%mm0, %[t]\n\t"
		"movw    %w[t], (%[hz])\n\t"
		"movd    %%mm6, %[t]\n\t"
		"movw    %w[t], (%[hx])\n\t"
		"add     $16, %[s]\n\t"
		"add     $16, %[d]\n\t"
		"add     $2, %[hz]\n\t"
		"add     $2, %[hx]\n\t"
		"dec     %[n]\n\t"
		"jnz     1b\n\t"
		: [s] "+r"(s), [d] "+r"(d), [hz] "+r"(hz), [hx] "+r"(hx), [n] "+r"(n), [t] "=&r"(t)
		: [k] "m"(hy_kx), [f] "m"(hy_fv)
		: "memory", "cc", HY_MMX);
}

__attribute__((optimize("O2"))) static void hy_collect_zb_fused(u32 k, u16 *zb, u16 *hz, u16 *hx, u8 *x0, u8 *x1)
{
	const u16 *base = (const u16 *)(hyb_va + k * HY_BYTES);
	u32 ty, y;
	hy_fv_set();
	for (ty = 0u; ty < OH / 8u; ty++) {
		hy_collect_zb_fused_strip(base + ty * 8u * HY_W, zb + ty * 8u * OW, hz + ty * HY_TW, hx + ty * HY_TW);
		HY_EMMS();
	}
	__asm__ volatile("sfence" ::: "memory");
	for (y = 0u; y < OH; y++) { x0[y] = 0u; x1[y] = (u8)(OW - 1u); }
}

#ifdef DETCTR
static u16 hr_out[OW] __attribute__((aligned(16)));
__attribute__((optimize("O2"))) static const u16 *hy_row(u32 k, u32 y) { hy_rowto(k, y, hr_out); return hr_out; }
#endif
/* HY_RB_END */
#ifdef TELEM
static void hy_lat(u32 e)
{
	u32 l;
	if (hp.lat_done || !hy_landed(e)) return;
	l = gs_ns_us(((volatile const u32 *)e)[0] - hp.g0, hy_gcal);
	hp.lat_done = 1; hyb_st[H_LAT_SUM] += l; hyb_st[H_LAT_N]++;
	cv_hist(hyb_st + H_LAT, l, 1000u, 20u); /* (dev/cv0.c) */
}
#else
static inline void hy_lat(u32 e) { (void)e; }
#endif

static u32 hy_which(void) { return hy_landed(hp.e_slot) ? hp.e_slot : hy_landed(hp.e_head) ? hp.e_head : 0; }

u32 hyb_defer_prewb(void)
{
	if (!hyb_on || !hp.on || hp.done || hp.fno != occ_frame_no || HY_FORCE_LATE()) return 0u;
	if (hy_which()) return 0u;
	occ_valid = 0; /* zero N-1 state before gm_wb occ_clear_tiles; gm_sky runs occ_fhook */
	return 1u;
}

/* deadline (45_occ_glue.asm occ_depth, gm_sky, before walk): 1 = occ_zb holds GPU depth */
u32 hyb_collect(void)
{
	CV_SCOPE(CV_HYB);
	u32 t0, e = 0u;
	hyb_used = 0; hyb_scn_used = 0;
	if (!hp.on || hp.done || hp.fno != occ_frame_no || !occ_valid || !hy_primary || !hyb_va) return 0;
	hp.done = 1;
	if (!hy_cam_match(&hy_ecam)) { HY_ST_INC(H_CAMMIS); return 0; }
	if (!HY_FORCE_LATE()) {
		e = hy_which();
		/* Tier-1 bounded micro-spin (<= 250 us): ONLY if NV2A DMA_GET is already executing inside or past hy_body (10-190 us left). */
		if (!e && (hs_gmap(*(volatile u32 *)(PBJ_DEV[0x2304u / 4u] + 0x44u) | 0x80000000u) ||
		           (hy_z_rlin_valid && (s32)(gp_glin() - hy_z_rlin) >= 0))) {
			u32 wt0 = rdtsc32();
			while (!(e = hy_which()) && hy_us(rdtsc32() - wt0) < 250u) { __asm__ volatile("" ::: "memory"); }
		}
	}
	if (!e) {
		hp.late = 1; HY_ST_INC(H_LATE); hy_code(HC_LATE);
		{
			pf_pass_stall_t st = { 0xC101u, 0xC100u, 0u, 0u, 1u, (u8)PF_WAIT_GPU_FENCE, (u8)PF_STALL_GPU, 0u };
			(void)pf_stall_record(&st);
		}
		return 0; /* never wait: CPU raster runs now */
	}
	HY_ST_INC(H_READY); hy_code(HC_READY);
	hy_lat(e);
#ifdef DETCTR
	if (hp.verify) return 0;
#endif
	t0 = PF_R0(CULL_HYB);
	hy_F = (u32)(0.995f * 0.02f / hy_ecam.nearc * 65536.0f);
	if (hy_hiz_fast) {
		/* #1282 (#1261 S1): single-pass fused PIII MMX hy_z -> occ_zb + real hiz/hizx (drops 3-pass erode & second 72 KB read) */
		hy_collect_zb_fused(hp.k, occ_zb, hiz, hizx, zx0, zx1);
	} else {
		/* #1206 Slice D: depth -> occ_zb AND the tile hi-Z in one banded pass; every texel of occ_zb is rewritten, so the lazy clear is void */
		hy_collect_zb(hp.k, occ_zb, hiz, hizx, zx0, zx1);
	}
	zb_clr = occ_zb; occ_zb_dirty = 0; hiz_ok = 1;
	hyb_used = 1; HY_ST_INC(H_USED); hy_code(HC_USED);
	if (hp.scn_ok) { hyb_scn_used = 1; HY_ST_INC(H_SCN_USED); }   /* #1206 Slice B: occ_scen_raster only builds the hi-Z */
	hy_rb_cyc = PF_CLOSE(CULL_HYB, t0);
	HY_ST_ADD(H_RB_US, hy_us(hy_rb_cyc));
	HY_ST_INC(H_RB_N);
	return 1;
}

#ifdef DETCTR
/* VERIFY (hyb_on 1), after CPU raster + scenery + hi-Z: per-texel GPU q vs CPU q */
void hyb_verify(void)
{
	CV_SCOPE(CV_HYB);
	DEV_SCOPE();
	u32 y, x, un = 0, ag = 0, lo = 0, tex = 0, mx = 0, t0 = rdtsc32();
	static u8 ut[(OH / 8u) * (OW / 8u)];
	if (!hp.on || !hp.verify || !(hp.code & HC_READY) || hp.fno != occ_frame_no || !occ_valid || !hyb_va) return;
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

/* occ_cull_ranges (after BSP1): check if a late fence landed by now */
void hyb_late_poll(void)
{
	CV_SCOPE(CV_HYB);
	u32 e;
	if (!hp.on || !hp.late || hp.late == 2u) return;
	hp.late = 2;
	if ((e = hy_which())) { HY_ST_INC(H_RDY_LATER); hy_lat(e); }
}

/* occ_publish (end of frame): estimates, lateness window, L1 idle/pressure release */
void hyb_frame(void)
{
	u32 e, cpu_us, want_rel;
	if (!hyb_on) {
		if (hyb_va || hyb_bva) hy_try_release(1u);
		return;
	}
	gspan_frame(hy_gcal); /* idempotent readback of PQ_CULL_GPU even when SEAM is off */
	if (hy_e_fno != occ_frame_no) {
		HY_RING_PUSH(0);
		if (hyb_va || hyb_bva) hy_try_release(1u); /* menu / ineligible: off the GPU path, 0-frame dwell */
		return;
	}
	if (hp.on && (e = hy_which())) hy_lat(e);
	cpu_us = hy_us(occ_st.c_bsp);
	if (hp.code & HC_ELIG) {
		if (!hp.on) {
			if (occ_st.windows == 1u)
				hy_est_cpu = hy_est_cpu ? hy_est_cpu + (s32)(cpu_us - hy_est_cpu) / 8 : cpu_us + 1u;
		}
#ifdef DETCTR
		else if (!hp.verify)
#else
		else
#endif
		{
			u32 c = hy_us(hy_sub_cyc) + (hyb_used || (hp.code & HC_USED) ? hy_us(hy_rb_cyc) : cpu_us);
			hy_est_hyb = hy_est_hyb ? hy_est_hyb + (s32)(c - hy_est_hyb) / 8 : c + 1u;
			hy_late_w = (hy_late_w << 1) | (hp.late ? 1u : 0u);
			/* Zero-wait fallback still nets CPU savings down to ~35% ready rate; only lock out at >=22/32 (~69%) late, for 90 frames (3s). */
			if (hy_pop(hy_late_w) >= 22u && !hy_lock && hyb_on == 2u) {
				hy_lock = 90u; hy_late_w = 0; HY_ST_INC(H_LOCKOUT);
			}
		}
	}
	HY_ST_SET(H_EST_CPU, hy_est_cpu);
	HY_ST_SET(H_EST_HYB, hy_est_hyb);
	HY_RING_PUSH(hp.code);

	/* L1 release policy (0-frame dwell): depth/push hold no cross-frame state and mem_acquire/release are in-memory span ops,
	 * so the moment we are off the GPU path hy_try_release() (which itself waits for hy_z_fence[0..1], hy_body_inuse and
	 * hy_z_rlin_valid to idle) hands the buffers back. A single late-fence fallback frame (hp.on, GPU path) stays pinned. */
	if (hyb_va || hyb_bva) {
		want_rel = hy_lock
		        || (!hp.on && hy_last_path == 0u)
		        || (hyb_on != 3u && mem_pressure_active())
		        || (hyb_bva && mem_pending_shrink(&hy_body_h))
		        || (hyb_va && mem_pending_shrink(&hy_depth_h));
		if (want_rel) hy_try_release(1u);
		else hy_poll_idle();
	}
}

#ifdef TELEM
/* ---- #1171 dev-only A/B toggle for pre-GM_WB occ_fhook relocation (0 B release/playtest) ---- */
u32 occ_prewb_off; /* PC poke: 0 pre-GM_WB active, 1 legacy post-GM_WB */
#endif
#pragma GCC pop_options
#include "late_sky.c"                       /* #1192: late skybox rendering w/ NV2A Early-Z rejection (module: fx) */
