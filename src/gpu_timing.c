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
 * 49_gpu_markers.asm, g_wb_flag in 42_gov_glue_ab.asm) are passed by pointer, as C cannot name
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
GT_GR void gm_wb_c(u8 *wb_flag)
{
    *wb_flag = 1;
    if (arena_act) *(volatile u8 *)0x2E350D = 1;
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
