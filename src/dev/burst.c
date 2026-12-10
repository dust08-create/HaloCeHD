/* burst.c - FRAME BURST capture (debug builds only: #included by occ.c under TELEM, after seam.c; telem, study
 * and ptagent; release / playtest have none of it). K consecutive real frames of live play, copied on the GPU into a ring
 * of own buffers, then written to D:\h720dev\burst\NNNN\ for `xbx get`. The AA competition harness scores temporal
 * designs on them in real motion (crawl, flicker, ghosting): docs/modules/dev.md.
 *
 * What is captured (src bits, burst_cfg[BC_SRC]):
 *   bit 0 "hook"  = the scene colour at the post-AA hook: AFTER the post-AA pass (SEAM), BEFORE
 *                   interface_draw 0xD6B00 (screen effects / scope, HUD, the dynamic-resolution upscale). gm_post
 *                   (40_gpu_timing.asm) routes through its .after path while burst_hook != 0 and calls burst_post(W, H,
 *                   gcal) after seam_post. Source rule = seam.c's: bound colour target dev+0x40C = the back
 *                   buffer (row 1) or the hybrid temp (row 2), LIN 32 bpp, region g_res_W x g_res_H clamped to it; first 3D
 *                   window only, never split screen, hook/both never on MSAA / SS frames (rs 0x86 & 0x3000: the pre-resolve
 *                   surface is not the image). Files hNN.raw.
 *   bit 1 "final" = the post-HUD frame: the front buffer dev+0x2168 right after that frame's Present (burst_frame), same
 *                   skips for split screen; final-only supports resolved MSAA / SS . Files fNN.raw.
 *   bit 2 "g0"   = (flint G0, telem / study only; not ptagent): per captured frame the render camera and the culler's occ_zb,
 *                   CPU copies at the hook (no GPU work): files gNN.raw = 40 u32 (the header below) + 256 x 144 u16 occ_zb (q = QK / z, larger =
 *                   nearer, 0 = no occluder). Header words: 0 magic 'G0D1' (0x31443047), 1 header words (40), 2 OW, 3 OH, 4 Present number,
 *                   5 occ_win_id, 6 occ_frame_no, 7 occ_zb usable (buffer allocated and occ_valid), 8..10 CAM_POS, 11..13 CAM_FWD, 14..16 CAM_UP,
 *                   17..31 FR_VERTS (5 x xyz: the eye and the four frustum corners at 100 units), 32..35 tx0 ty1 sxk syk (the occ_zb pixel -> tangent
 *                   map: t = tx0 + x / sxk, u = ty1 - y / syk), 36 QK, 37 / 38 region W / H (g_res_W / g_res_H), 39 0. Floats are IEEE bits.
 *                   tools/aa_eval/g0_register.py reads them. src = 5 (hook + g0), 6 (final + g0), or 7 (both + g0); never g0 alone.
 * The crop (x, y, w, h; x / y 0xFFFFFFFF = centred in the source) is copied 1:1 (point sampling at texel centres: texcoords x + 0.5 .. x + w + 0.5, as seam.c) by one
 * textured quad into a linear LIN_A8R8G8B8 buffer of exactly w x h (pitch w * 4: w must be a multiple of 16), inside
 * gpu_ctx_save / gpu_ctx_restore; own pixel shader with an explicit final combiner (rgb = t0, a = t0.a; ), no
 * bump, no blend, no alpha test, Z / stencil / fog / cull off, all four colour channels written. Nothing of Halo's is
 * written: the target is the ring buffer, no depth surface is bound, so AA stand-ins that write z = 0 into Halo's depth
 * at the hook (round-1 designs) and temporal ones that read the previous back / front buffer as history
 * see exactly what they would without a burst (the burst only READS the back buffer and the front buffer).
 * burst_post must stay the LAST call in gm_post's .after so that it captures every stand-in's output. Raw file = w * h * 4 bytes, B G R A per pixel, top
 * row first (the BMP order without a header).
 *
 * Memory: nothing while idle. ARM allocates one contiguous block per frame and source (MmAllocateContiguousMemoryEx,
 * page aligned, write-combined 0x404 like every render target, below 0x07FFB000 as gsurf_perm_alloc); total capped at
 * BU_MAXB (12 MB: ~20 MB are free at 720P, FREE 20.2 on the stats overlay). Any failure frees everything. Each block is
 * freed as soon as its file is written; DONE / ERROR / IDLE hold no memory. An ARM not triggered within BU_ARM_MAX
 * Presents (~2 min at 30 fps) is freed (ERROR, err 3).
 *
 * Control (PC pokes with xbx poke; the console clears the command word when it takes it, in telem_net_tick after Present):
 *   burst_cfg[8]  k, x, y, w, h, stride, src, cmd   (arm writes all 32 bytes in ONE poke: one xl poke entry, applied
 *                 at once on the game thread; trigger / cancel write the cmd word only)
 *                 cmd 1 ARM (validate, allocate)  2 TRIGGER (capture from the next frame)  3 CANCEL (free, back to idle;
 *                 while copies may be in flight - capturing / fence - the free waits for the fence and >= 3 Presents)
 *                 4 RM (delete D:\h720dev\burst\NNNN, NNNN = burst_cfg[BC_X]; idle / done / error only; state 7 meanwhile)
 *   burst_st[16]  BS_STATE (0 idle, 1 armed, 2 capturing, 3 fence wait, 4 writing, 5 done, 6 error, 7 removing), BS_ERR / BS_ERRV
 *                 (last error / warning), BS_SEQ (bursts written), BS_DIR (folder number of the last one), BS_N (frames
 *                 captured), BS_FILES, BS_BYTES (allocated now), BS_SKIP, BS_SPN / BS_SPSUM / BS_SPMAX (GPU us of the
 *                 hook copies read back), BS_SPN2 / BS_SPSUM2 (final copies), BS_CPU (CPU us of the hook calls, sum),
 *                 BS_FRAMES (Presents while capturing)
 * Errors (BS_ERR): 1 bad config, 2 no memory (errv = blocks got), 3 arm timeout, 4 capture timeout (no frame in
 * BU_CAP_MAX Presents: written if any were captured, else nothing), 5 folder create failed (errv NTSTATUS), 6 file write
 * failed (errv NTSTATUS), 7 command refused in this state (errv = the state), 8 fence timeout (the GPU did not reach
 * the last copy within BU_FENCE_MAX Presents: written anyway, flagged in the JSON).
 *
 * Capture: TRIGGER -> burst_hook = 1. Frame i is taken on the Presents p with (p - first) % stride == 0 (stride 1 = every
 * frame); a frame whose hook was skipped (MSAA, window, split, crop outside the region) is not taken and the next
 * stride frame is tried (the JSON's present numbers show any gap). Per frame: present count, game tick, TSC, the
 * player's yaw / pitch ([[0x276794] + 0x1C / 0x20], what xbx peek of the player reads, no new pokes), source row and
 * region, GPU span of each copy, CPU time of the hook call.
 * Cost meter: a span pair per copy (GSPAN_AA1(5) hook, GSPAN_AA1(6) final; ids 0..4 SEAM), so the burst
 * is never charged to the AA pass's span (SEAM's pair closes before burst_post starts). While burst_span is set this
 * module runs gspan_frame after every Present (unless the empty pass already does) and seam_post defers to it
 * (SE_SPAN_OWNED): one rotation per frame (gpu_span.c rule). Spans are read back three Presents later and booked to their
 * frame by the set they were marked in.
 * Fence: after the last frame the module waits until the GPU has reached the last copy's span-end report (its status is
 * different from -1), at most BU_FENCE_MAX Presents, and until every span was read back; then WRITING: one file per Present
 * (D:\h720dev\burst\NNNN\ first, then hNN / fNN, each block freed after its write, then burst.json), so the console never stalls
 * for more than one ~1 MB write. */
#include "../helpers.h"
#define BU_KMAX           32u
#define BU_MAXB           0xC00000u                 /* 12 MB ring cap */
#define BU_ARM_MAX        3600u                     /* Presents an ARM may wait for its TRIGGER */
#define BU_CAP_MAX        300u                      /* Presents without a captured frame before the capture gives up */
#define BU_FENCE_MAX      60u
#if !defined(PTAGENT)
#define BU_G0             1                         /* the flint G0 dump (camera + occ_zb per frame) */
#define BU_G0_HDR         40u                       /* header words of gNN.raw */
#define BU_G0_BYTES       (BU_G0_HDR * 4u + 256u * 144u * 2u)
#define BU_G0_BLK         ((BU_G0_BYTES + 0xFFFu) & ~0xFFFu)
#define BU_SRCMAX         7u
#else                                               /* ptagent (cave): no G0 dump */
#define BU_SRCMAX         3u
#endif
#ifdef BU_G0
#define BU_RM_LAST        97u                       /* RM steps: hNN 0..31, fNN 32..63, gNN 64..95, burst.json 96, the folder 97 */
#else
#define BU_RM_LAST        65u                       /* RM steps: hNN 0..31, fNN 32..63, burst.json 64, the folder 65 */
#endif
#define BU_SP_HOOK        GSPAN_AA1(5)
#define BU_SP_FINAL       GSPAN_AA1(6)
#define BU_FRONT          (GC_DEV + 0x2168u)        /* front buffer header (GetBackBuffer(-1), the screenshot's source) */
#define BU_PCTRL          (*(volatile const u32 *)0x276794)   /* player control: +0x1C yaw, +0x20 pitch */

enum { BC_K, BC_X, BC_Y, BC_W, BC_H, BC_STRIDE, BC_SRC, BC_CMD, BC_NCFG };
enum { BS_STATE, BS_ERR, BS_ERRV, BS_SEQ, BS_DIR, BS_N, BS_FILES, BS_BYTES, BS_SKIP, BS_SPN, BS_SPSUM, BS_SPMAX,
       BS_SPN2, BS_SPSUM2, BS_CPU, BS_FRAMES, BS_NST };
enum { BU_IDLE, BU_ARMED, BU_CAP, BU_FENCE, BU_WRITE, BU_DONE, BU_ERROR, BU_RM };

u32 burst_cfg[BC_NCFG] = { 16, 0xFFFFFFFFu, 0xFFFFFFFFu, 512, 288, 1, 1, 0 };
u32 burst_st[BS_NST];
u32 burst_hook;                                     /* asm gm_post: 1 while capturing (the .after path + burst_post) */
u32 burst_span;                                     /* seam.c SE_SPAN_OWNED: this module runs gspan_frame */

struct bu_meta { u32 present, tick, tlo, thi, yaw, pitch, row, rw, rh, x, y, sp[2], cpu; };
static struct bu_meta bu_m[BU_KMAX];
static u32 bu_va[2][BU_KMAX];                       /* ring blocks [hook / final][frame] */
static u32 bu_ab;                                  /* bytes of one ring block, set before the first allocation of an ARM (the frees of the next ARM and of an aborted one use it) */
#ifdef BU_G0
static u32 bu_g0[BU_KMAX];                          /* G0 blocks [frame] */
#endif
static u32 bu_k, bu_x, bu_y, bu_w, bu_h, bu_stride, bu_src, bu_bytes1, bu_n, bu_t, bu_gcal, bu_cap, bu_fence, bu_wait,
           bu_step, bu_next, bu_dir, bu_warn, bu_canc, bu_rmdir;
static u32 bu_last, bu_lastcap;                     /* frame (BS_FRAMES) the stride counts from / of the last capture */
static u32 bu_spf[GSPAN_SETS][2];                   /* frame + 1 whose hook / final span pair was marked in set s */
static struct gsurf bu_view, bu_dst;
static struct gpu_ctx bu_ctx;
/* rgb = t0, alpha = t0.a (final combiner D = t0, G = t0.alpha, clamp); one empty combiner stage; stage 0 PROJECT2D */
static struct tfps bu_ps = { .fabcd = TF_IN(TF_ZERO, TF_ZERO, TF_ZERO, TF_T0), .fefg = 0x00001880u, .cnt = TF_CNT(1),
                             .tmodes = TF_TM2D(1) };
#define BU_OTHERS         (gpass_on)                /* modules that already run gspan_frame after Present */

/* Capture timestamps need both TSC halves from one read; rdtsc32 discards the high half. */
static void bu_rdtsc(u32 *lo, u32 *hi) { __asm__ volatile("rdtsc" : "=a"(*lo), "=d"(*hi)); }

static void bu_free_all(void)
{
    u32 s, i;
    for (s = 0; s < 2; s++)
        for (i = 0; i < BU_KMAX; i++)
            if (bu_va[s][i]) { dv_contig_free(bu_va[s][i], bu_ab); bu_va[s][i] = 0; }
#ifdef BU_G0
    for (i = 0; i < BU_KMAX; i++) if (bu_g0[i]) { dv_contig_free(bu_g0[i], BU_G0_BLK); bu_g0[i] = 0; }
#endif
    burst_st[BS_BYTES] = 0;
}

static void bu_end(u32 state, u32 err, u32 errv)
{
    bu_free_all();
    burst_hook = 0; burst_span = 0; bu_cap = 0;
    burst_st[BS_STATE] = state;
    if (err) { burst_st[BS_ERR] = err; burst_st[BS_ERRV] = errv; }
}

static void bu_arm(void)
{
    u32 k = burst_cfg[BC_K], w = burst_cfg[BC_W], h = burst_cfg[BC_H], st = burst_cfg[BC_STRIDE], src = burst_cfg[BC_SRC];
    u32 ns = (src & 1u) + (src >> 1 & 1u), b1 = (w * h * 4u + 0xFFFu) & ~0xFFFu, s, i, va, nb2 = 0;
    bu_free_all();
    burst_st[BS_ERR] = burst_st[BS_ERRV] = 0;
#ifdef BU_G0
    nb2 = src & 4u ? BU_G0_BLK * k : 0;
    if (src & 4u && !(src & 3u)) { bu_end(BU_ERROR, 1, 0); return; }          /* g0 alone has no image to register */
#endif
    if (k - 1u >= BU_KMAX || w - 16u > 1920u - 16u || (w & 15u) || h - 8u > 1088u - 8u || st - 1u >= 30u || src - 1u >= BU_SRCMAX
        || b1 * k * ns + nb2 > BU_MAXB) { bu_end(BU_ERROR, 1, 0); return; }         /* (b1 < 2^24, k * ns <= 128, nb2 <= 32 * 0x13000: no overflow) */
    bu_ab = b1;
    for (s = 0; s < 2; s++) {
        if (!(src >> s & 1u)) continue;
        for (i = 0; i < k; i++) {
            va = dv_contig_alloc(b1, 0, GS_HIGHEST, 0x1000, 0x404);          /* capture buffers are dev memory (dv_mem) */
            if (va && (va & 0x0FFFFFFFu) + b1 > GS_HIGHEST + 1u) { dv_contig_free(va, b1); va = 0; }
            if (!va) { u32 got = burst_st[BS_BYTES] / b1; bu_end(BU_ERROR, 2, got); return; }
            bu_va[s][i] = va; burst_st[BS_BYTES] += b1;
        }
    }
#ifdef BU_G0
    if (src & 4u)
        for (i = 0; i < k; i++) {
            va = dv_contig_alloc(BU_G0_BLK, 0, GS_HIGHEST, 0x1000, 0x404);
            if (va && (va & 0x0FFFFFFFu) + BU_G0_BLK > GS_HIGHEST + 1u) { dv_contig_free(va, BU_G0_BLK); va = 0; }
            if (!va) { u32 got = burst_st[BS_BYTES] / b1; bu_end(BU_ERROR, 2, got); return; }
            bu_g0[i] = va; burst_st[BS_BYTES] += BU_G0_BLK;
        }
#endif
    bu_k = k; bu_w = w; bu_h = h; bu_x = burst_cfg[BC_X]; bu_y = burst_cfg[BC_Y]; bu_stride = st; bu_src = src; bu_bytes1 = b1;
    bu_t = 0; bu_canc = 0;
    burst_st[BS_STATE] = BU_ARMED;
}

/* one crop copy: src view (texture) region rw x rh, crop at (x, y) -> ring block va; span id sp; 1 = done */
static u32 bu_copy(const struct gsurf *rt, u32 rw, u32 rh, u32 pitch, u32 x, u32 y, u32 va, u32 sp)
{
    float xy[4], tc[4];
    u32 s;
    if (!gsurf_view(&bu_view, rt, GS_TEXTURE, GS_LIN_A8R8G8B8, rw, rh, pitch)) return 0;
    if (!gsurf_hdr(&bu_dst, GS_SURFACE, GS_LIN_A8R8G8B8, va, bu_w, bu_h, bu_w * 4u)) return 0;
    gown_begin(GOR_BURST);                                        /* one gpu_own.c region (attribution / CHECK) */
    gspan_begin(sp);
    gpu_ctx_save(&bu_ctx);
    TF_SETRT((u32)&bu_dst, 0);
    gpu_ps_program((u32 *)&bu_ps);
    for (s = 0; s < 4; s++) tf_stage(s, s ? 0 : (u32)&bu_view, s ? 2u : 1u);          /* stage 0 point sampled */
    GC_SETRS(TF_RS_FOG, 0); GC_SETRS(TF_RS_CULL, 0);
    GC_SETRS(TF_RS_ZEN, 0); GC_SETRS(TF_RS_ZWRITE, 0); GC_SETRS(TF_RS_ZFUNC, TF_CMP_ALWAYS);
    GC_SETRS(TF_RS_SEN, 0); GC_SETRS(TF_RS_OCULL, 0); GC_SETRS(TF_RS_SCULL, 0);
    GC_SETRS(TF_RS_ATEST, 0); GC_SETRS(TF_RS_ABLEND, 0); GC_SETRS(TF_RS_CWRITE, 0x01010101u);
    gquad_fvf(1);
    xy[0] = 0; xy[1] = 0; xy[2] = (float)bu_w; xy[3] = (float)bu_h;
    tc[0] = (float)x + 0.5f; tc[1] = (float)y + 0.5f; tc[2] = (float)(x + bu_w) + 0.5f; tc[3] = (float)(y + bu_h) + 0.5f;   /* as seam.c: pixel p samples texel centre x + p + 0.5 */
    gquad_draw(xy, 0, 1, tc);
    gpu_ctx_restore(&bu_ctx);
    gspan_end(sp);
    gown_end(GOR_BURST, GO_DEFER | GO_RS | GO_PS | GO_VS | GO_TEX | GO_KEEPRT);                                /* the copy's stage / combiner states: re-armed for Halo's next draw */
    if (gs_iss[gs_set] >> (2u * sp + 1u) & 1u) bu_fence = gs_ent[gs_set][sp][1];       /* the GPU passed this copy once its status is set */
    bu_spf[gs_set][sp == BU_SP_FINAL] = bu_n + 1u;
    return 1;
}

#ifdef BU_G0
/* G0: the render camera and a copy of occ_zb into frame i's G0 block (CPU only; see the header comment for the layout) */
static void bu_g0snap(u32 i, u32 W, u32 H)
{
    u32 *d = (u32 *)bu_g0[i], k, ok = occ_zb && occ_valid;
    const u32 *z = (const u32 *)occ_zb;
    if (!d) return;
    d[0] = 0x31443047u; d[1] = BU_G0_HDR; d[2] = OW; d[3] = OH; d[4] = telem_presents; d[5] = occ_win_id; d[6] = occ_frame_no; d[7] = ok;
    for (k = 0; k < 3u; k++) { d[8 + k] = ((const volatile u32 *)CAM_POS)[k]; d[11 + k] = ((const volatile u32 *)CAM_FWD)[k]; d[14 + k] = ((const volatile u32 *)CAM_UP)[k]; }
    for (k = 0; k < 15u; k++) d[17 + k] = ((const volatile u32 *)FR_VERTS)[k];
    d[32] = fbits(tx0); d[33] = fbits(ty1); d[34] = fbits(sxk); d[35] = fbits(syk); d[36] = fbits(QK);
    d[37] = W; d[38] = H; d[39] = 0;
    for (k = 0; k < OW * OH / 2u; k++) d[BU_G0_HDR + k] = z ? z[k] : 0;          /* (an unallocated buffer dumps zeros) */
}
#endif

/* crop origin inside a rw x rh source (centred when the config says so); 0 = does not fit */
static u32 bu_org(u32 rw, u32 rh, u32 *x, u32 *y)
{
    if (bu_w > rw || bu_h > rh) return 0;
    *x = bu_x == 0xFFFFFFFFu ? (rw - bu_w) / 2u : bu_x; *y = bu_y == 0xFFFFFFFFu ? (rh - bu_h) / 2u : bu_y;
    return *x + bu_w <= rw && *y + bu_h <= rh;
}

/* asm gm_post (.after, after seam_post) while burst_hook: W, H = g_res_W / g_res_H, gcal = g_gcal */
#define BU_SKIP()         do { burst_st[BS_SKIP]++; bu_last = f + 1u; return; } while (0)   /* try the next frame */
void burst_post(u32 W, u32 H, u32 gcal)
{ DEV_SCOPE();
    FR_SCOPE(burst_post);
    u32 rt, row = 0, code, rw, rh, pitch, x = 0, y = 0, t0, t1, hi, f = burst_st[BS_FRAMES];
    const u32 *h;
    struct bu_meta *m = &bu_m[bu_n];
    if (burst_st[BS_STATE] != BU_CAP || bu_cap || bu_n >= bu_k) return;
    bu_gcal = gcal;
    if ((f - bu_last) % bu_stride) return;                                            /* not a stride frame */
    if (TF_WINP[0] != 0 || TF_WINP[1] != 0) return;                                   /* mirror pass / not window 0: a later call */
    bu_rdtsc(&t0, &hi);
    if ((TF_PLAYERS && *(volatile const s16 *)(TF_PLAYERS + 0x24u) >= 2) || ((bu_src & 1u) && (TF_MSTYPE & 0x3000u))) BU_SKIP();
    if (bu_src & 1u) {
        rt = GC_D(0x40C);
        row = !rt ? 0u : rt == TF_BB ? 1u : rt == TF_TEMP ? 2u : 0u;
        h = (const u32 *)rt;
        if (!row || !h[4]) BU_SKIP();
        code = (h[3] >> 8) & 0xFFu;
        rw = (h[4] & 0xFFFu) + 1u; rh = ((h[4] >> 12) & 0xFFFu) + 1u; pitch = ((h[4] >> 24) + 1u) * 64u;
        if (!W || W > rw) W = rw;
        if (!H || H > rh) H = rh;
        if ((code != GS_LIN_A8R8G8B8 && code != GS_LIN_X8R8G8B8) || !bu_org(W, H, &x, &y)) BU_SKIP();
        if (!bu_copy((const struct gsurf *)rt, W, H, pitch, x, y, bu_va[0][bu_n], BU_SP_HOOK)) BU_SKIP();
    } /* Final-only keeps render W/H for G0; burst_frame fills image dimensions. */
    m->present = telem_presents; m->tick = tl_ticks(); m->tlo = t0; m->thi = hi;
    m->yaw = BU_PCTRL ? *(volatile const u32 *)(BU_PCTRL + 0x1Cu) : 0; m->pitch = BU_PCTRL ? *(volatile const u32 *)(BU_PCTRL + 0x20u) : 0;
    m->row = row; m->rw = W; m->rh = H; m->x = x; m->y = y; m->sp[0] = m->sp[1] = 0xFFFFFFFFu;
#ifdef BU_G0
    if (bu_src & 4u) bu_g0snap(bu_n, W, H);
#endif
    bu_cap = 1;
    t1 = rdtsc32();
    m->cpu = t1 - t0;
    burst_st[BS_CPU] += tl_us(t1 - t0);
}

/* the span sets just read by gspan_frame: book each pair to its frame */
static void bu_spans(void)
{
    u32 k, f, id, us;
    for (k = 0; k < 2; k++) {
        if (!bu_spf[gs_set][k]) continue;
        f = bu_spf[gs_set][k] - 1u; bu_spf[gs_set][k] = 0; id = k ? BU_SP_FINAL : BU_SP_HOOK;
        if (!(gspan_valid >> id & 1u) || gspan_us[id] == 0xFFFFFFFFu || f >= BU_KMAX) continue;
        us = gspan_us[id]; bu_m[f].sp[k] = us;
        if (k) { burst_st[BS_SPN2]++; burst_st[BS_SPSUM2] += us; }
        else { burst_st[BS_SPN]++; burst_st[BS_SPSUM] += us; if (us > burst_st[BS_SPMAX]) burst_st[BS_SPMAX] = us; }
    }
}

/* ---- writing: JSON + raw files ---- */
static u32 bu_dec(char *d, u32 k, u32 v)
{
    char t[12]; u32 n = 0;
    do { t[n++] = (char)('0' + v % 10u); v /= 10u; } while (v);
    while (n) d[k++] = t[--n];
    d[k] = 0; return k;
}
static u32 bu_sdec(char *d, u32 k, s32 v) { if (v < 0) { d[k++] = '-'; v = -v; } return bu_dec(d, k, (u32)v); }
static u32 bu_fix6(char *d, u32 k, u32 bits)                         /* float -> "-1.234567" (radians, 1e-6) */
{
    union { u32 u; float f; } c; float f; s32 v; u32 i, fr; char t[8];
    c.u = bits; f = c.f;
    if (!(f > -1000.0f && f < 1000.0f)) f = 0;
    v = (s32)(f * 1000000.0f + (f < 0 ? -0.5f : 0.5f));
    if (v < 0) { d[k++] = '-'; v = -v; }
    k = bu_dec(d, k, (u32)v / 1000000u); d[k++] = '.'; fr = (u32)v % 1000000u;
    for (i = 0; i < 6; i++) { t[5 - i] = (char)('0' + fr % 10u); fr /= 10u; }
    for (i = 0; i < 6; i++) d[k++] = t[i];
    d[k] = 0; return k;
}
static u32 bu_kv(char *d, u32 k, const char *key, u32 v) { k = str_cat(d, k, key); return bu_dec(d, k, v); }
static u32 bu_us(u32 lo, u32 hi)                                     /* TSC (64-bit) -> us without libgcc */
{
    u32 tpu = pf_k(), qh, r, q;
    qh = hi / tpu; r = hi % tpu;
    __asm__ ("divl %4" : "=a"(q), "=d"(r) : "a"(lo), "d"(r), "rm"(tpu));
    return qh ? 0xFFFFFFFFu : q;
}
static char bu_path[48], bu_line[448];
static u32 bu_name(char c, u32 i)                                    /* bu_path = "burst\NNNN\cII.raw" */
{
    u32 k = str_cat(bu_path, 0, "h720dev\\burst\\");
    bu_path[k++] = (char)('0' + bu_dir / 1000u); bu_path[k++] = (char)('0' + bu_dir / 100u % 10u);
    bu_path[k++] = (char)('0' + bu_dir / 10u % 10u); bu_path[k++] = (char)('0' + bu_dir % 10u);
    bu_path[k] = 0;
    if (!c) return k;
    bu_path[k++] = '\\'; bu_path[k++] = c; bu_path[k++] = (char)('0' + i / 10u); bu_path[k++] = (char)('0' + i % 10u);
    return str_cat(bu_path, k, ".raw");
}
static s32 bu_wr(void *h, const void *p, u32 n) { struct tl_iosb io; return ((k_write_t)kx_export(236))(h, 0, 0, 0, &io, p, n, 0); }

#define BU_W(h, p, n)    do { r = bu_wr(h, p, n); if (r < 0) goto bad; } while (0)   /* every write is checked */
static void bu_json(void)
{
    void *h = 0; s32 r; u32 i, k, s, d;
    struct bu_meta *m;
    str_cat(bu_path, bu_name(0, 0), "\\burst.json");
    r = tl_fopen(bu_path, &h, 0x40100000u, 5 /* FILE_OVERWRITE_IF */);
    if (r < 0) { bu_end(BU_ERROR, 6, (u32)r); return; }
    k = bu_kv(bu_line, 0, "{\"burst\":", bu_dir); k = str_cat(bu_line, k, ",\"build\":\"");
    k = str_cat(bu_line, k, tl_src.tag ? tl_src.tag : "?");
    k = bu_kv(bu_line, k, "\",\"k\":", bu_k); k = bu_kv(bu_line, k, ",\"n\":", bu_n); k = bu_kv(bu_line, k, ",\"src\":", bu_src);
    k = bu_kv(bu_line, k, ",\"w\":", bu_w); k = bu_kv(bu_line, k, ",\"h\":", bu_h); k = bu_kv(bu_line, k, ",\"stride\":", bu_stride);
    k = str_cat(bu_line, k, ",\"fmt\":\"B8G8R8A8\",\"bpp\":4");
    k = bu_kv(bu_line, k, ",\"pitch\":", bu_w * 4u);
    k = bu_kv(bu_line, k, ",\"tsc_per_us\":", tl_src.tsc_per_us ? *tl_src.tsc_per_us : 0);
    k = bu_kv(bu_line, k, ",\"skips\":", burst_st[BS_SKIP]); k = bu_kv(bu_line, k, ",\"warn\":", bu_warn);
    k = bu_kv(bu_line, k, ",\"frames_seen\":", burst_st[BS_FRAMES]);
    k = str_cat(bu_line, k, ",\"frames\":[\n");
    BU_W(h, bu_line, k);
    for (i = 0; i < bu_n; i++) {
        m = &bu_m[i];
        k = bu_kv(bu_line, 0, "{\"i\":", i); k = bu_kv(bu_line, k, ",\"present\":", m->present); k = bu_kv(bu_line, k, ",\"tick\":", m->tick);
        d = bu_us(m->tlo - bu_m[0].tlo, m->thi - bu_m[0].thi - (m->tlo < bu_m[0].tlo));
        k = bu_kv(bu_line, k, ",\"t_us\":", d);
        d = i ? bu_us(m->tlo - m[-1].tlo, m->thi - m[-1].thi - (m->tlo < m[-1].tlo)) : 0;
        k = bu_kv(bu_line, k, ",\"dt_us\":", d);
        k = str_cat(bu_line, k, ",\"yaw\":"); k = bu_fix6(bu_line, k, m->yaw);
        k = str_cat(bu_line, k, ",\"pitch\":"); k = bu_fix6(bu_line, k, m->pitch);
        k = bu_kv(bu_line, k, ",\"row\":", m->row); k = bu_kv(bu_line, k, ",\"rw\":", m->rw); k = bu_kv(bu_line, k, ",\"rh\":", m->rh);
        k = bu_kv(bu_line, k, ",\"x\":", m->x); k = bu_kv(bu_line, k, ",\"y\":", m->y);
        for (s = 0; s < 2; s++) {
            if (!(bu_src >> s & 1u)) continue;
            k = str_cat(bu_line, k, s ? ",\"final\":\"f" : ",\"hook\":\"h");
            bu_line[k++] = (char)('0' + i / 10u); bu_line[k++] = (char)('0' + i % 10u); k = str_cat(bu_line, k, ".raw\"");
            k = str_cat(bu_line, k, s ? ",\"span_final_us\":" : ",\"span_us\":");
            k = bu_sdec(bu_line, k, m->sp[s] == 0xFFFFFFFFu ? -1 : (s32)m->sp[s]);
        }
#ifdef BU_G0
        if (bu_src & 4u) { k = str_cat(bu_line, k, ",\"g0\":\"g"); bu_line[k++] = (char)('0' + i / 10u); bu_line[k++] = (char)('0' + i % 10u); k = str_cat(bu_line, k, ".raw\""); }
#endif
        k = bu_kv(bu_line, k, ",\"cpu_us\":", tl_us(m->cpu));
        k = str_cat(bu_line, k, i + 1u < bu_n ? "},\n" : "}\n");
        BU_W(h, bu_line, k);
    }
    k = str_cat(bu_line, 0, "]}\n");
    BU_W(h, bu_line, k);
    ((k_close_t)kx_export(187))(h);
    burst_st[BS_FILES]++;
    burst_st[BS_SEQ]++; burst_st[BS_DIR] = bu_dir; bu_next = bu_dir + 1u;
    bu_end(BU_DONE, bu_warn, bu_warn ? burst_st[BS_ERRV] : 0);
    return;
bad:
    ((k_close_t)kx_export(187))(h); burst_st[BS_FILES]++;                                 /* (a failed write of any part of the JSON) */
    bu_end(BU_ERROR, 6, (u32)r);
}

/* does D:\h720dev\burst\n exist? */
static u32 bu_exists(u32 n)
{
    void *h = 0;
    bu_dir = n; bu_name(0, 0);
    if (tl_fopen2(bu_path, &h, 0x00100001u, 1 /* FILE_OPEN */, 0x21) < 0) return 0;
    ((k_close_t)kx_export(187))(h); return 1;
}
/* a free-looking folder number >= n: gallop past the existing ones and bisect, so a new session (bu_next 0) does not
 * probe every old folder; FILE_CREATE below stays the authority (a hole from `burst rm` is just skipped) */
static u32 bu_scan(u32 n)
{
    u32 lo, hi, step = 1, mid;
    if (n >= 10000u || !bu_exists(n)) return n;
    lo = n;
    for (;;) {
        if (lo + step >= 10000u) { hi = 10000u; break; }
        if (bu_exists(lo + step)) { lo += step; step <<= 1; } else { hi = lo + step; break; }
    }
    while (hi - lo > 1u) { mid = lo + (hi - lo) / 2u; if (bu_exists(mid)) lo = mid; else hi = mid; }
    return hi;
}

/* RM: delete D:\h720dev\burst\NNNN (hNN, fNN, burst.json, then the folder), 8 names per Present; a missing name is fine */
static void bu_rm_step(void)
{
    void *h; u32 n, t;
    for (n = 0; n < 8u; n++, bu_step++) {
        t = bu_step; h = 0;
        if (t > BU_RM_LAST) { burst_st[BS_STATE] = BU_IDLE; return; }
        bu_dir = bu_rmdir;
        if (t == BU_RM_LAST) bu_name(0, 0);
        else if (t == BU_RM_LAST - 1u) str_cat(bu_path, bu_name(0, 0), "\\burst.json");
        else bu_name(t < 32u ? 'h' : t < 64u ? 'f' : 'g', t & 31u);
        if (tl_fopen2(bu_path, &h, t == BU_RM_LAST ? 0x00110001u : 0x00110000u, 1 /* FILE_OPEN */, t == BU_RM_LAST ? 0x21u : 0x60u) >= 0) {
            tl_unlink(h); ((k_close_t)kx_export(187))(h);
        }
    }
}

/* one WRITE step per Present: 0 = folders, then one raw file per frame and source, then the JSON */
static void bu_write_step(void)
{
    void *h = 0; s32 r; u32 i, s, va;
    if (bu_step == 0) {
        r = (s32)dd_room("burst", DD_CAP_BURST, 0, BU_MAXB);                                  /* #700: D:\h720dev\burst exists, the oldest folders beyond DD_CAP_BURST go, the volume keeps its floor */
        if (r) { bu_end(BU_ERROR, 5, (u32)r); return; }
        for (bu_dir = bu_scan(bu_next); bu_dir < 10000u; bu_dir++) {
            bu_name(0, 0); h = 0;
            r = tl_fopen2(bu_path, &h, 0x00100001u, 2 /* FILE_CREATE */, 0x21);
            if (r >= 0) { ((k_close_t)kx_export(187))(h); break; }
            if (r != (s32)0xC0000035) { bu_end(BU_ERROR, 5, (u32)r); return; }   /* only a collision tries the next number */
        }
        if (bu_dir >= 10000u) { bu_end(BU_ERROR, 5, 0); return; }
        bu_step = 1; return;
    }
    i = (bu_step - 1u) >> 1; s = (bu_step - 1u) & 1u;
#ifdef BU_G0
    if ((bu_src & 4u) && bu_step - 1u >= 2u * bu_n && bu_step - 1u - 2u * bu_n < bu_n) {      /* after the h / f files: one gNN.raw per Present */
        i = bu_step - 1u - 2u * bu_n; bu_step++; va = bu_g0[i];
        if (!va) return;
        bu_name('g', i);
        r = tl_fopen(bu_path, &h, 0x40100000u, 5 /* FILE_OVERWRITE_IF */);
        if (r >= 0) { r = bu_wr(h, (const void *)va, BU_G0_BYTES); ((k_close_t)kx_export(187))(h); }
        dv_contig_free(va, BU_G0_BLK); bu_g0[i] = 0; burst_st[BS_BYTES] -= BU_G0_BLK;
        if (r < 0) { bu_end(BU_ERROR, 6, (u32)r); return; }
        burst_st[BS_FILES]++;
        return;
    }
#endif
    if (i >= bu_n) { bu_json(); return; }
    bu_step++;
    va = bu_va[s][i];
    if (!(bu_src >> s & 1u) || !va) return;
    bu_name(s ? 'f' : 'h', i);
    r = tl_fopen(bu_path, &h, 0x40100000u, 5 /* FILE_OVERWRITE_IF */);
    if (r >= 0) { r = bu_wr(h, (const void *)va, bu_w * bu_h * 4u); ((k_close_t)kx_export(187))(h); }
    dv_contig_free(va, bu_ab); bu_va[s][i] = 0; burst_st[BS_BYTES] -= bu_bytes1;
    if (r < 0) { bu_end(BU_ERROR, 6, (u32)r); return; }
    burst_st[BS_FILES]++;
}

/* telem_net_tick (every Present, game thread, after Present): span rotation + readback, commands, the final copy, the
 * fence wait, writing */
void burst_frame(void)
{ DEV_SCOPE();
    u32 cmd = burst_cfg[BC_CMD], st = burst_st[BS_STATE], own = burst_span, rw, rh, x, y, f;
    const struct gsurf *fb = (const struct gsurf *)BU_FRONT;
    if (!cmd && !st) return;
    if (own) {                                                                        /* (it was set during this frame's gm_post too) */
        if (!BU_OTHERS) gspan_frame(bu_gcal);
        bu_spans();
    }
    if (cmd) {
        burst_cfg[BC_CMD] = 0;
        if (cmd == 3) {
            if (st == BU_CAP || st == BU_FENCE) {                                     /* copies may be in flight: the GPU is still writing the ring */
                if (st == BU_CAP) { bu_wait = 0; burst_st[BS_STATE] = BU_FENCE; }
                burst_hook = 0; bu_canc = 1; return;                                 /* freed by the fence step, not now */
            }
            bu_end(BU_IDLE, 0, 0); return;
        }
        if (cmd == 4 && (st == BU_IDLE || st == BU_DONE || st == BU_ERROR)) {         /* RM folder burst_cfg[BC_X] */
            bu_rmdir = burst_cfg[BC_X]; bu_step = 0; burst_st[BS_ERR] = burst_st[BS_ERRV] = 0;
            if (bu_rmdir >= 10000u) { bu_end(BU_ERROR, 1, 0); return; }
            burst_st[BS_STATE] = BU_RM; return;
        }
        if (cmd == 1 && st != BU_CAP && st != BU_FENCE && st != BU_WRITE && st != BU_RM) { bu_arm(); return; }
        if (cmd == 2 && st == BU_ARMED) {
            bu_n = 0; bu_cap = 0; bu_fence = 0; bu_wait = 0; bu_last = bu_lastcap = 0; bu_warn = 0; bu_canc = 0;
            burst_st[BS_N] = burst_st[BS_SKIP] = burst_st[BS_FRAMES] = burst_st[BS_FILES] = 0;
            burst_st[BS_SPN] = burst_st[BS_SPSUM] = burst_st[BS_SPMAX] = burst_st[BS_SPN2] = burst_st[BS_SPSUM2] = burst_st[BS_CPU] = 0;
            memset(bu_spf, 0, sizeof bu_spf);
            burst_hook = 1; burst_span = 1; burst_st[BS_STATE] = BU_CAP;
            gown_bump(1u << GOG_CAP);                                 /* capture generation */
            return;
        }
        burst_st[BS_ERR] = 7; burst_st[BS_ERRV] = st;                               /* refused: state unchanged, and the state switch below still
                                                                                       runs (BS_FRAMES keeps counting, hook and final copy stay paired) */
    }
    switch (st) {
    case BU_ARMED:
        if (++bu_t > BU_ARM_MAX) bu_end(BU_ERROR, 3, bu_t);
        return;
    case BU_CAP:
        f = burst_st[BS_FRAMES]++;                                                    /* this frame's index */
        if (!bu_cap) {
            if (f - bu_lastcap > BU_CAP_MAX + bu_stride) {                            /* nothing taken for too long */
                if (!bu_n) { bu_end(BU_ERROR, 4, 0); return; }
                bu_warn = burst_st[BS_ERR] = 4; burst_st[BS_ERRV] = bu_n; burst_hook = 0; burst_st[BS_STATE] = BU_FENCE;
            }
            return;
        }
        bu_cap = 0;
        if (bu_src & 2u) {                                                            /* the post-HUD frame just presented */
            u32 code = (fb->format >> 8) & 0xFFu;
            rw = (fb->size & 0xFFFu) + 1u; rh = ((fb->size >> 12) & 0xFFFu) + 1u;
            if (!fb->size || !fb->data || ((bu_src & 1u) && (TF_MSTYPE & 0x3000u)) || (code != GS_LIN_A8R8G8B8 && code != GS_LIN_X8R8G8B8)
                || !bu_org(rw, rh, &x, &y) || !bu_copy(fb, rw, rh, ((fb->size >> 24) + 1u) * 64u, x, y, bu_va[1][bu_n], BU_SP_FINAL)) {
                u32 q;                                                                    /* (this frame's hook copy is overwritten next time:) */
                for (q = 0; q < GSPAN_SETS; q++) if (bu_spf[q][0] == bu_n + 1u) bu_spf[q][0] = 0;   /* its span must not be booked / counted */
                burst_st[BS_SKIP]++; bu_last = f + 1u; return;
            }
            if (!(bu_src & 1u)) { bu_m[bu_n].rw = rw; bu_m[bu_n].rh = rh; bu_m[bu_n].x = x; bu_m[bu_n].y = y; }
        }
        bu_n++; burst_st[BS_N] = bu_n; bu_last = bu_lastcap = f;
        if (bu_n >= bu_k) { burst_hook = 0; burst_st[BS_STATE] = BU_FENCE; }
        return;
    case BU_FENCE: {
        u32 pend = 0, k;
        for (k = 0; k < GSPAN_SETS; k++) pend |= bu_spf[k][0] | bu_spf[k][1];
        ++bu_wait;
        if (bu_fence ? ((volatile const u32 *)bu_fence)[3] == 0xFFFFFFFFu : bu_wait < 4u) {
            if (bu_wait < BU_FENCE_MAX) return;
            bu_warn = burst_st[BS_ERR] = 8; burst_st[BS_ERRV] = bu_wait;                                /* the GPU never got there: write anyway, flagged */
        } else if ((pend && bu_wait < 8u) || (bu_canc && bu_wait < 4u)) return;      /* the last spans (read 3 Presents on); a cancel waits >= 3 Presents */
        if (bu_canc) { bu_canc = 0; bu_end(BU_IDLE, 0, 0); return; }                  /* cancelled: the GPU is past every copy, now the ring may go */
        burst_span = 0; bu_step = 0; burst_st[BS_STATE] = BU_WRITE;
        return;
    }
    case BU_WRITE:
        bu_write_step();
        return;
    case BU_RM:
        bu_rm_step();
        return;
    }
}
