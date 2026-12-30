/* gpu_timing.c - the C logic of src/asm/40_gpu_timing.asm (#55 ASM -> C; #included by occ.c after
 * gpu_span.c). The asm file keeps the report-slot registry, every GM_* / D3D_* equate the sibling
 * asm files read (49_gpu_markers, 45_occ_glue, 31_present_pacing, 61_stats), the TELEM point
 * macros (T0D_PT / CV0_PT / HYB_* / CV0_CALL1: register- and flag-preserving C-call glue), and
 * the thin entry stubs (gm_* thunks, gm_common, scope_wrap, vsm_hook, nup_hook) whose stack and
 * register contracts are the stock call sites'. What moved here is the logic those stubs ran:
 * the XS culler-CPU bracket, the gm_wb arena ripple re-arm, the gm_post SEAM visibility
 * decision, and the vsm_hook / nup_hook stamp bodies.
 *
 * Every entry is integer-only (general-regs-only, Os, noinline): the stubs call them without
 * occ_xsave, so no SSE / MMX / x87 may appear. The TSC is read through pf_now() (src/pf.h, the
 * only C home of rdtsc); there is no raw rdtsc in this file. Asm-owned cells (g_wait_run in
 * 49_gpu_markers.asm, g_wb_flag in clear_hotkey.c) are passed by pointer, as C cannot name
 * an asm label; C-owned cells keep their asm names through equ aliases in 40_gpu_timing.asm
 * (g_xs_cull / g_xs_upsc below). */
#define GT_GR __attribute__((target("general-regs-only"), noinline, optimize("Os")))

extern u8 set_pstats;                    /* ui_opts.c: PERF STATS overlay (FULL stats) */
extern u8 pf_ov_lv;                     /* pf_ov.c: the live stats level (asm: st_lv) */
extern u32 g_nup[4], g_c36[2];          /* seam_model.c: node-row upload stamp / hw 60.. row coverage */

/* ---- XS bracket (was XS_BEGIN / XS_END in 40_gpu_timing.asm) --------------------------------
 * CPU time of one stretch of our work inside a phase (the culler's occ_fhook in CLR, occ_cull
 * in BSP1): the net time (TSC minus the waits booked inside it, g_wait_run) goes to xs_cull
 * AND back into g_wait_run, which the phase CPU subtracts, so the work shows in its own column
 * (CULL) and not in the phase it ran in. FULL stats only (set_pstats): while hidden each site
 * is this one compare in C. xs_upsc is the upscale's twin accumulator (49_gpu_markers.asm
 * hy_gmark still books it inline; gpu_frame takes both). */
u32 xs_cull;                            /* asm: g_xs_cull (40 equ alias; 42/49 read/write it) */
u32 xs_upsc;                            /* asm: g_xs_upsc (40 equ alias; 42/49 read/write it) */
static u32 xs_c0, xs_w0;

GT_GR void xs_begin_c(u32 *wait_run)
{
    if (!set_pstats) return;
    xs_c0 = pf_now();
    xs_w0 = *wait_run;
}
GT_GR void xs_end_c(u32 *wait_run)
{
    u32 d, w;
    if (!set_pstats) return;
    d = pf_now() - xs_c0;
    w = *wait_run - xs_w0;
    if (w > d) w = d;
    d -= w;
    xs_cull += d;
    *wait_run += d;
}

/* ---- gm_wb (window begin) -------------------------------------------------------------------
 * Mark the window begun (g_wb_flag, read by 41_clear.asm clr_hook); while the GPU arena is in
 * force RT 2..5 share RT 6's memory, so every window regenerates the water ripple map at its
 * first water draw (stock: once per frame) by re-arming Halo's flag at 0x2E350D. arena_act is
 * gpu_arena.c's, included before this file. */
u32 res_field_peek_c(void);             /* res_switch.c: read-only 1080i VBlank PLL parity (0 or 1; NEVER mutates PLL) */
/* F540_SHIFT_BEGIN (tools/hosttest/res_1080i_field_test.go compiles this block directly) */
static u8  g_f540_parity;               /* monotonic field parity while locked 60 Hz (seeded once on lock entry) */
static u8  g_f540_lock60;               /* 0=unlocked (instant drop), 1..12=settle+ramp+locked */
static u32 g_f540_vbl_prev;             /* last VBlank counter (0x1F8C80) */

static inline void f540_vbl_step(u32 vbl, u32 curf, u32 qd)
{
    u32 dvbl = vbl - g_f540_vbl_prev;
    g_f540_vbl_prev = vbl;
    /* #1393: Gate strictly on hardware VBlank lock (dvbl == 1). Instant 0-frame drop-out on any
     * missed 60 Hz VBlank (or split-screen 2nd window dvbl==0); monotonic parity while locked
     * eliminates ISR-vs-DPC FGET race. */
    if (dvbl == 1u) {
        if (g_f540_lock60 == 0u) {
            g_f540_parity = (u8)((curf ^ qd) & 1u);
        } else {
            g_f540_parity ^= 1u;
        }
        g_f540_lock60 = (u8)(g_f540_lock60 + (u8)(g_f540_lock60 < 12u));
    } else {
        g_f540_lock60 = 0u;
    }
}

/* #1393: Zero-mean symmetric sub-pixel Y projection shift for 1080I FIELD (0 B RAM, 0.00 ms GPU, x87-only).
 * Sign A (-0.25 even / +0.25 odd field-px = exact 1.0 full 1080i scanline separation, 0.00 DC center offset):
 * owner-verified TV winner matching standard interlaced broadcast sampling. Settles 4 frames, ramps smoothly
 * over 8 frames (g_f540_lock60 5..12), and drops instantly to 0.00 on any missed 60 Hz VBlank. */
static const float k_f540_dy[2] = { -0.0009259259f, +0.0009259259f };
static const float k_f540_ramp[9] = {
    0.0f, 0.125f, 0.25f, 0.375f, 0.5f, 0.625f, 0.75f, 0.875f, 1.0f
};
#ifndef H7_F540_HOSTTEST
__attribute__((target("no-sse,no-mmx"), noinline, optimize("Os")))
#endif
static void vsm_field_shift_y(float *r, u32 parity, u32 ramp_idx)
{
    float dy = k_f540_dy[parity & 1u] * k_f540_ramp[ramp_idx];
    r[4] += dy * r[12];
    r[5] += dy * r[13];
    r[6] += dy * r[14];
    r[7] += dy * r[15];
}

/* #1004 Slice 2: Gate 1080I FIELD vertical shift strictly on non-mirror passes
 * ((win & 0xFFFFu) == 0u: word [0x2FC6C0] == 0 main screen window; 1 = planar mirror pass).
 * Mirror renders to a progressive quarter RT (Q) with Lengyel oblique Row 2; shifting Row 1
 * would oscillate Q at 60 Hz and tilt the oblique clip plane in screen-Y. */
static inline u32 vsm_f540_should_shift(u32 win, u32 res_cur, u32 lock60, u32 loading_seen)
{
    return (u32)((win & 0xFFFFu) == 0u) & (u32)(res_cur == 7u) &
           (u32)(lock60 > 4u) & (u32)(loading_seen == 0u);
}

/* #1004 Slice 2: Skip VBlank lock stepping during the mirror window pass (win_kind != 0) so
 * the main window on the same VBlank does not see dvbl == 0 and drop g_f540_lock60. */
static inline void gm_wb_f540_step(u32 win_kind, u32 vbl, u32 curf, u32 qd)
{
    if (win_kind == 0u) {
        f540_vbl_step(vbl, curf, qd);
    }
}
/* F540_SHIFT_END */

GT_GR void gm_wb_c(u8 *wb_flag, const u16 *win_p)
{
    u32 win_kind = win_p ? (u32)win_p[0] : 0u;
    *wb_flag = 1;
    if (arena_act) *(volatile u8 *)0x2E350D = 1;
    if (win_kind == 0u) {
        u32 vbl = *(volatile const u32 *)0x1F8C80u;
        u32 curf = res_field_peek_c();
        u32 qd = (*(volatile const u32 *)(0x18F800u + 0x2B60u) - *(volatile const u32 *)(0x18F800u + 0x2518u)) & 3u;
        gm_wb_f540_step(win_kind, vbl, curf, qd);
    }
}

/* ---- gm_post SEAM visibility ----------------------------------------------------------------
 * The stats overlay shows SEAM's ms (DETAILED / DEV, or FULL stats); the FPS-only level (1)
 * shows no SEAM field, so no timers / sums for it. Returns the vis argument of seam_post
 * (through the OCC_fa_s_seam attribution thunk, which the asm stub still calls). */
GT_GR u32 gm_seam_vis_c(void)
{
    return (set_pstats || pf_ov_lv >= 2) ? 1u : 0u;
}

/* ---- vsm_hook stamp (every flavour) ---------------------------------------------------------
 * The mod mirror of the view constants hw 0..7: copy the 32 dwords D3D is about to push (the
 * same source buffer: bit-identical by construction) into g_vsm, record the caller's (z0, z1),
 * the window words at 0x2FC6C0 (mirror pass, window index) and a sequence number (g_vsm_inf),
 * and keep window 0's (-1, -1) upload outside the mirror pass in g_vsm_win too. g_vsm /
 * g_vsm_win / g_vsm_inf are gpu_ctx.c's, included before this file. The stub tail-jumps to
 * 0x183F90 with the stack as the stock call left it; ESI / EDI are callee-saved here and the
 * stub keeps ECX, as the asm body did. */
extern u8 g_late_sky_mode;              /* late_sky.c (#1192): 2 = LSKY_DRAW (clamp Z_clip == W_clip) */
struct vsm_blk { u32 w[32]; };          /* one block copy = the asm rep movsd (DF clear, as at the stock call) */

GT_GR void vsm_hook_c(u32 *rows, u32 z0, u32 z1)
{
    u32 win;
    win = *(volatile const u32 *)0x2FC6C0;
    g_vsm_inf[0] = z0;
    g_vsm_inf[1] = z1;
    g_vsm_inf[2] = win;
    g_vsm_inf[3]++;
    if (vsm_f540_should_shift(win, (u32)g_res_cur, (u32)g_f540_lock60, (u32)g_loading_seen) != 0u) {
        vsm_field_shift_y((float *)rows, (u32)g_f540_parity, (u32)(g_f540_lock60 - 4u));
    }
    if (!win && z0 == 0xBF800000u && z1 == z0)   /* (-1.0f, -1.0f): window begin's upload (always unclamped) */
        *(struct vsm_blk *)&g_vsm_win[0][0] = *(const struct vsm_blk *)rows;
    if (g_late_sky_mode == 2u) {                 /* #1192/#1381: clamp Z_clip == W_clip BEFORE mirroring g_vsm */
        rows[8]  = rows[12];
        rows[9]  = rows[13];
        rows[10] = rows[14];
        rows[11] = rows[15];
    }
    *(struct vsm_blk *)&g_vsm[0][0] = *(const struct vsm_blk *)rows;
}

/* ---- nup_hook stamp (every flavour) ---------------------------------------------------------
 * Halo's node conversion 0x7E530 (ctx = {node array, u16 n @+4}) ends with the hw 60 row
 * upload; stamp {sequence, ctx, node array, n} into g_nup (seam_model.c sem_record copies
 * Halo's converted rows instead of converting the matrices itself when the stamp is its draw's)
 * and keep g_c36[0] = the max rows (3n) uploaded since the last mirror reset. The stub keeps
 * EAX and tail-jumps to 0x183F90 with the stack as the stock call left it. */
GT_GR void nup_hook_c(const u32 *ctx)
{
    u32 n = *(const u16 *)((const u8 *)ctx + 4);
    u32 rows;
    g_nup[1] = (u32)ctx;
    g_nup[2] = ctx[0];
    g_nup[3] = n;
    g_nup[0]++;
    rows = n * 3u;
    if (rows > g_c36[0]) g_c36[0] = rows;
}

/* ---- #1004 Planar mirror Lengyel RH D3D [0,1] oblique near-plane projection -----------------
 * Stock 0x05C5E0 computes mirror column 2 via 1/pz without 1/P00, 1/P11 scaling (collapses at
 * horizontal look pz==0 -> Bungie's 0x05CEEC |dot|<0.0125 normal-tilt pitch jump on c40_reflect_jump).
 * Pure x87 (-Os, no-sse, no-mmx on i386): zero XMM touch, 0 B heap/BSS, mirror-only (z_near==0).
 * Slice 2 guards (NaN-safe, preserve c40_reflect_jump horizontal floors where cz == 0):
 *  - |p00| > 1e-4 && |p11| > 1e-4: live zoomed M00/M11 non-degenerate
 *  - |n|^2 > 1e-6 && |cw| >= 0.05 wu: reject degenerate normals & camera straddling mirror plane
 *  - dot_cq > 1e-4 && dot_cq > 0.01 * z_far: prevents Row2 overflow (scale <= 100) as mirror exits frustum
 *  - scale * (-cw_eff) >= 0.02: exact closed-form Z24 monotonicity floor (dZ_ndc/dt = scale*|cw|/t^2) */
/* MIRROR_OBLIQUE_SLICE_BEGIN */
#ifndef MIRROR_PLANE_EPS
#define MIRROR_PLANE_EPS 0.002f
#endif
#ifndef MIRROR_CW_MIN
#define MIRROR_CW_MIN 0.05f
#endif
#ifdef __i386__
#define MIRROR_NOSSE __attribute__((optimize("Os"), target("no-sse,no-mmx")))
#else
#define MIRROR_NOSSE
#endif
static MIRROR_NOSSE float mirror_sgnf(float x)
{
    return (x > 0.0f) ? 1.0f : ((x < 0.0f) ? -1.0f : 0.0f);
}
static MIRROR_NOSSE float mirror_absf(float x)
{
    return (x < 0.0f) ? -x : x;
}
MIRROR_NOSSE int mirror_oblique_fill(float proj[16], const float plane_vs[4],
                                     float p00, float p11, float f1, float f2, float z_far)
{
    int i;
    float cx, cy, cz, cw, qx, qy, dot_cq, scale, n2;
    for (i = 0; i < 16; i++) proj[i] = 0.0f;
    proj[8] = -f1; proj[9] = -f2; proj[11] = -1.0f;
    if (!(z_far > 0.125f)) z_far = 100.0f;
    if (!(mirror_absf(p00) > 1e-4f && mirror_absf(p11) > 1e-4f)) {
        proj[0] = 1.0f; proj[5] = 1.0f;
        goto stock_near;
    }
    proj[0] = p00; proj[5] = p11;
    cx = -plane_vs[0]; cy = -plane_vs[1]; cz = -plane_vs[2]; cw = plane_vs[3];
    n2 = cx * cx + cy * cy + cz * cz;
    if (!(n2 > 1e-6f)) goto stock_near;
    if (cw > 0.0f) { cx = -cx; cy = -cy; cz = -cz; cw = -cw; }
    if (!(-cw >= MIRROR_CW_MIN)) goto stock_near;
    cw += MIRROR_PLANE_EPS;
    qx = (mirror_sgnf(cx) - f1) * z_far / p00;
    qy = (mirror_sgnf(cy) - f2) * z_far / p11;
    dot_cq = cx * qx + cy * qy - cz * z_far + cw;
    if (!(dot_cq > 1e-4f && dot_cq > 0.01f * z_far)) goto stock_near;
    scale = z_far / dot_cq;
    if (!(scale * (-cw) >= 0.02f)) goto stock_near;
    proj[2] = cx * scale; proj[6] = cy * scale; proj[10] = cz * scale; proj[14] = cw * scale;
    return 1;
stock_near:
    scale = z_far / (z_far - 0.0625f);
    proj[10] = -scale; proj[14] = -0.0625f * scale;
    return 0;
}
/* MIRROR_OBLIQUE_SLICE_END */

#ifdef TELEM
u32 mirror_oblique_cnt;
#endif
s32 g_mir_real_cluster = -1;
MIRROR_NOSSE void mirror_oblique_build(u8 *frustum_esi, const u8 *cam_edi, const float *esp_frame)
{
    float f1   = esp_frame[0x10 / 4];
    float f2   = esp_frame[0x14 / 4];
    float p00  = esp_frame[0x18 / 4];
    float p11  = esp_frame[0x1C / 4];
    float vp_w = esp_frame[0x28 / 4];
    float vp_h = esp_frame[0x2C / 4];
    float zf   = *(const float *)(cam_edi + 0x40);
    /* Snapshot real camera cluster before 0x05DB5F overwrites 0x002FEDC4 with reflected cluster. */
    g_mir_real_cluster = *(volatile const s32 *)0x002FEDC4u;
    (void)mirror_oblique_fill((float *)(frustum_esi + 0x144), esp_frame + (0x50 / 4), p00, p11, f1, f2, zf);
    frustum_esi[0x140] = 1u;
    *(float *)(frustum_esi + 0x184) = p00 * vp_w * 0.5f;
    *(float *)(frustum_esi + 0x188) = p11 * vp_h * 0.5f;
#ifdef TELEM
    mirror_oblique_cnt++;
#endif
}
