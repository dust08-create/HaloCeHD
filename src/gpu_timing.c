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
extern u8 g_f540_late_seen;             /* present_pacing.c (#1453): latched 1 on any late/immediate flip */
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
#define F540_SETTLE_FRAMES 30u          /* 0.50 s clean 60 Hz lock before engaging shift */
#define F540_RAMP_FRAMES   16u          /* 0.27 s smooth linear ramp-in (0/16..16/16) */
#define F540_LOCK_MAX      (F540_SETTLE_FRAMES + F540_RAMP_FRAMES) /* 46 */

static u8  g_f540_parity;               /* monotonic field parity while locked 60 Hz (seeded once on lock entry) */
static u8  g_f540_lock60;               /* 0=unlocked (instant drop), 1..30=settle, 31..46=ramp+locked */
static u32 g_f540_vbl_prev;             /* last VBlank counter (0x1F8C80) */

static inline void f540_vbl_step(u32 vbl, u32 curf, u32 qd, u32 late)
{
    u32 dvbl = vbl - g_f540_vbl_prev;
    g_f540_vbl_prev = vbl;
    /* #1393/#1453: Gate strictly on clean hardware 60 Hz VBlank lock (dvbl == 1 && !late).
     * Instant 0-frame drop-out on any missed 60 Hz VBlank (dvbl != 1), split-screen 2nd window
     * (dvbl == 0), or late/immediate mid-field flip (late != 0) so parity can never invert 180 deg. */
    if (((u32)(dvbl == 1u) & (u32)(late == 0u)) != 0u) {
        if (g_f540_lock60 == 0u) {
            g_f540_parity = (u8)((curf ^ qd) & 1u);
        } else {
            g_f540_parity ^= 1u;
        }
        g_f540_lock60 = (u8)(g_f540_lock60 + (u8)(g_f540_lock60 < F540_LOCK_MAX));
    } else {
        g_f540_lock60 = 0u;
    }
}

static inline u32 f540_shift_ramp_idx(void)
{
    u32 lk = (u32)g_f540_lock60;
    if (lk <= F540_SETTLE_FRAMES) return 0u;
    lk -= F540_SETTLE_FRAMES;
    return lk > F540_RAMP_FRAMES ? F540_RAMP_FRAMES : lk;
}

/* #1393/#1453: Zero-mean symmetric sub-pixel Y projection shift for 1080I FIELD (0 B RAM, 0.00 ms GPU, x87-only).
 * Sign A (-0.25 even / +0.25 odd field-px = exact 1.0 full 1080i scanline separation, 0.00 DC center offset):
 * owner-verified TV winner matching standard interlaced broadcast sampling. Settles 30 clean frames (0.50 s),
 * ramps linearly over 16 frames (0.27 s; g_f540_lock60 31..46 -> ramp_idx 1..16), and drops instantly to 0.00
 * on any missed 60 Hz VBlank or late/immediate flip. */
static const float k_f540_dy[2] = { -0.0009259259f, +0.0009259259f };
static const float k_f540_ramp[17] __attribute__((aligned(4))) = {
    0.0f,    0.0625f, 0.125f,  0.1875f,
    0.25f,   0.3125f, 0.375f,  0.4375f,
    0.5f,    0.5625f, 0.625f,  0.6875f,
    0.75f,   0.8125f, 0.875f,  0.9375f,
    1.0f
};
#ifndef H7_F540_HOSTTEST
__attribute__((target("no-sse,no-mmx"), noinline, optimize("Os")))
#endif
static void vsm_field_shift_y(float *r, u32 parity, u32 ramp_idx)
{
    float dy;
    if (ramp_idx > F540_RAMP_FRAMES) ramp_idx = F540_RAMP_FRAMES;
    dy = k_f540_dy[parity & 1u] * k_f540_ramp[ramp_idx];
    r[4] += dy * r[12];
    r[5] += dy * r[13];
    r[6] += dy * r[14];
    r[7] += dy * r[15];
}
/* F540_SHIFT_END */

#include "wldn_opt.c"                   /* #1316: bit-exact BSP Pass 6 zero-fog skip (gpu module) */

GT_GR void gm_wb_c(u8 *wb_flag)
{
    u32 vbl, curf, qd, late;
    *wb_flag = 1;
    wldn_p6_win_reset();
    if (arena_act) *(volatile u8 *)0x2E350D = 1;
    vbl = *(volatile const u32 *)0x1F8C80u;
    curf = res_field_peek_c();
    qd = (*(volatile const u32 *)(0x18F800u + 0x2B60u) - *(volatile const u32 *)(0x18F800u + 0x2518u)) & 3u;
    late = (u32)g_f540_late_seen | (u32)((s32)(vbl - *(volatile const u32 *)0x2E3660u) >= 0);
    g_f540_late_seen = 0u;
    f540_vbl_step(vbl, curf, qd, late);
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

/* FP_ZPART_BEGIN (tools/hosttest/fp_depth_partition_test.go compiles this block directly) */
/* #36: Zero-stencil FP-weapon depth-range partitioning (exact IEEE-754 power-of-two 0.125f = 2^-3).
 * Stock Halo draws the FP weapon with near=3/256 (0x1F8CA4) vs world near=1/16 (0x1F8C9C), so a
 * rifle barrel at d=0.35 wu writes Z_fp=0.933..0.967 while any world flare within ~2.4 wu writes
 * Z_world < Z_fp and bleeds through NV2A hardware Z-test. Scaling FP-weapon Row 2 (Z_clip) by 1/8
 * in pure integer (exponent -3, 0 x87/SSE, 0 B heap) maps all FP depths [0,1] -> [0,0.125] (21 bits
 * = 2,097,152 Z levels) while every world surface/flare at d > 0.0715 wu stays in (0.125, 1.0].
 * Runs identically for all 4 FP callers of 0x7E2F0 (0x6F730 opaque, 0x5E270/0x66510 transparent,
 * 0x7D490 camo) and mirrors into g_vsm so SEAM/GEAA (sem_fpframe) and gpu_ctx match bit-exact. */
u8 g_fp_zpart_on = 1u;                  /* default ON (every flavour; poke OCC_g_fp_zpart_on=0 for A/B) */
#if defined(TELEM) || defined(H7_FP_ZPART_HOSTTEST)
u32 g_fp_zpart_cnt;                     /* count of partitioned FP-weapon 0x7E2F0 uploads */
#endif

static inline u32 fp_zpart_scale8_u32(u32 bits)
{
    u32 exp    = (bits >> 23u) & 0xFFu;
    u32 norm_m = 0u - (u32)((exp > 3u) & (exp < 0xFFu));
    u32 tiny_m = 0u - (u32)(exp <= 3u);
    return (bits & (0x80000000u | ~tiny_m)) - (0x01800000u & norm_m);
}

static inline u32 fp_zpart_should_apply(u8 on, u32 win, u32 z0, u32 z1, u32 fp_z0, u32 fp_z1, u8 lsky_mode)
{
    return (u32)((on != 0u) & ((win & 0xFFFFu) == 0u) & (z0 == fp_z0) & (z1 == fp_z1) & (fp_z0 != 0u) & (lsky_mode != 2u));
}

static inline void fp_zpart_apply_row2(u32 *rows)
{
    rows[8]  = fp_zpart_scale8_u32(rows[8]);
    rows[9]  = fp_zpart_scale8_u32(rows[9]);
    rows[10] = fp_zpart_scale8_u32(rows[10]);
    rows[11] = fp_zpart_scale8_u32(rows[11]);
}
/* FP_ZPART_END */

GT_GR void vsm_hook_c(u32 *rows, u32 z0, u32 z1)
{
    u32 win, fp_z0, fp_z1;
    win = *(volatile const u32 *)0x2FC6C0;
    g_vsm_inf[0] = z0;
    g_vsm_inf[1] = z1;
    g_vsm_inf[2] = win;
    g_vsm_inf[3]++;
    if (((u32)(g_res_cur == 7u) & (u32)(g_f540_lock60 > F540_SETTLE_FRAMES) & (u32)(g_loading_seen == 0u)) != 0u) {
        vsm_field_shift_y((float *)rows, (u32)g_f540_parity, f540_shift_ramp_idx());
    }
    if (!win && z0 == 0xBF800000u && z1 == z0)   /* (-1.0f, -1.0f): window begin's upload (always unclamped) */
        *(struct vsm_blk *)&g_vsm_win[0][0] = *(const struct vsm_blk *)rows;
    fp_z0 = *(volatile const u32 *)0x1F8CA4u;
    fp_z1 = *(volatile const u32 *)0x1F8CA8u;
    if (fp_zpart_should_apply(g_fp_zpart_on, win, z0, z1, fp_z0, fp_z1, g_late_sky_mode)) {
        fp_zpart_apply_row2(rows);
#ifdef TELEM
        g_fp_zpart_cnt++;
#endif
    }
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
