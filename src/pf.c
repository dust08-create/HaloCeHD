/* pf.c - the profiling module's FRAME CORE (#317 S1 = #327; was fa.c; #included by occ.c; docs/modules/profiling.md, docs/modules/dev.md).
 *
 * The frame's CPU busy time (cpu_us = frame TSC - every wait booked in g_wait_all, incl. dev CPU) is split into QUANTITIES (src/pf_q.h), each in us per frame.
 * ONE value per quantity: pf_cyc[q] (cycles booked this frame) -> pf_us[q] (the last finished frame, pf_frame) -> pf_mean[q] / pf_max[q] / pf_jit[q] (the last closed
 * 500 ms window, pf_window). The ATTR stats line, the telemetry record and the PC readers (xbx peek) read only these. ONE time base: pf_tsc_us
 * (the rate pf_cal_boot measured against the PM timer, or pf_cal_tick as the fallback; 733 from boot, D-arch-94) turns every cycle count of the frame into us; no 733 MHz literal.
 *
 *   THUNK SITES (one rdtsc pair each, pf_pre / pf_post below): a stock CALL rel32 is re-pointed at a 19 B stub fa_s_<name> (the names are the asm patch table's)
 *   (push idx; call pf_pre; call <stock callee>; push idx; jmp pf_post). The callee sees the caller's registers, EFLAGS and stack
 *   arguments unchanged (cdecl or stdcall: the stub parks the caller's return address in pf_ret[idx] and re-uses the call), and
 *   EAX / ECX / EDX / EFLAGS of the callee reach the caller. A bucket is NET of the waits booked inside it (g_wait_all delta: GPU
 *   waits, and in dev flavours dev scopes - the dev scopes), like cpu_us. One stub per (site,
 *   bucket); sites of different buckets may nest (the tick's sites are inside TICK), the same site may not recurse (none does).
 *   COARSE (every flavour):
 *     TICK  Halo's game tick 0x109760, all ticks of the frame (ip_tick_wrap's tail; the interpolation snapshot before it is IP)
 *     AI    ai_update 0x14A162 @0x109793 (inside TICK)
 *     OBJ   objects_update 0x900E0 @0x1097E9 (inside TICK: per-type update = movement physics + collision, node matrices,
 *           attachments)
 *     FXF   the per-frame effects / particles update 0x108FD0 @0xFAB5D (real dt)
 *     SEAM  GEAA CPU, ONE value (#341 S3): the hook seam_post (40_gpu_timing gm_post; incl. the contrast service sc_post; this thunk, net of waits) + the model RECORD path REC
 *           (sem_record at render_objects time: a sampled LEAF in seam_rec_*, scaled by pf_rec_cyc, + the contrast poll GEAA_CTR). The frame close adds REC to the thunk's cycles, so
 *           the stats readout (seam_cpu_us), the ATTR line and the PC readers read the same pf_us[SEAM]; REST is smaller by REC
 *   FINE (TELEM: dev): every other call of the tick + the main-loop updates:
 *     C87 0x1AD88 (FPU control word), OFL 0x108A10 (object flags pass), TMR 0x108810 (game timers), PLYB 0xF73F0 (players before
 *     the game, incl. update_client_queues = network client input), FXT 0x1138B0 (effects tick, the 'effect' array), PCTL 0xF7C40
 *     (player control), FP 0xD8BC0 (first-person weapons), ENG 0x107CB0 (game engine), HS 0xE7140 (hs_update: scripts), OLST
 *     0x119460 (object list pass), PLYA 0xF5BF0 (players after the game), HUD 0xE2A00 (player messages); TOTH = TICK minus those
 *     (inline code + the tail jmp 0x10CDA0); OTYP 0x90950 @0x8FBE6 (per-object type update dispatcher = movement physics +
 *     collision; inside OBJ); SND 0x28320 @0xBCB43 (gameplay sound update, first call of render_frame_windows: the no-game-time path also uses @0xBC8E5);
 *     NETG 0x9D980 @0xFAADF (network game update before the ticks), NETF 0x9EAE0 @0xBD867 (per-frame network); DIR 0x120160
 *     @0xBD90F (director), OBSV 0x11DD30 @0xBD92D (observer cameras). Labels: re/names.tsv (trust labels, evidence) - the
 *     provisional ones are named q_* there until reviewed.
 *   DERIVED (no hook: existing meters, read at the frame boundary):
 *     CULL  the culler's own CPU (#339 S2): its spans book pf_cyc[CULL] (PF_T0 / PF_T1 / PF_ADD at the sites of occ_*.c) and obj_rect0 is a sampled LEAF (CULL_RECT, 1 call in 8,
 *           exact counts): the spans + the leaf scaled by pf_cnt / the timed calls (pf_cull_cyc() in dev), / pf_k() = pf_us[CULL]; the one value of the stats MTR line
 *           (asm reads pf_cull_us), telemetry met0, cv0 V_MTR and t0d M_MTR (0 while OCCLUSION CULLING is OFF: no culler code runs)
 *     IP    interpolation (pf_cyc[PQ_IP]: ip_tick + ip_begin + ip_end)
 *     LCLIP the light per-draw clip (g_lgt_last_us, inside REST: it runs in the LIT phase)
 *     REST  cpu_us - (TICK + FXF + SEAM + CULL + IP [+ SND NETG NETF DIR OBSV]) = Halo's render submission CPU, the main
 *           loop's other updates, our render-time hooks (light clip), the overlay is already out of cpu_us
 *     GEAA_REC the SEAM model record path (every flavour; inside SEAM); (TELEM) DEV_OVH dev overhead (NOT in cpu_us), PFOVH the cost of the meters themselves
 *   The SEAM split (gather / select / model path / contrast / housekeeping) is the hook's existing telem record (seam_cpu,
 *   seam_rbk: the seam status cpu_us / rest); the frame attribution shows it under seam.
 *
 * GPU IDLE BY CAUSE (every flavour, from pf_gpu_busy() gb_step below; sample frames only = full markers): a gap where the
 * GPU had finished everything issued and waited for the CPU's next marker is STARVE (late kick: the CPU still building - and a
 * readback / timing wait of ours ends in such a gap: the worst marker id names the phase) before the limiter stamp, PACE after it
 * (Halo's limiter, lm_gmark); FLIP = frame - span (window begin -> Present) - the Present-side work = the
 * Present / flip wait + frame start.
 *
 * THE STATS PAGE (S5b, #350): the timings and event counts of the overlay are rows of pf_q.h. PACE_WAIT, OVL_CPU (cycles) and TEAR (events) are booked by the asm hooks
 * into pf_cyc / pf_cnt and closed by pf_frame (-> pf_us, and the page's period sums pf_ps); the GPU read-back rows (GPU_BUSY, GPU_SPAN, GPU_PERIOD, OVL_GPU: pf_ps / pf_pn) and
 * the phase columns (GPU_PHASE: pf_gph_us / pf_gph_cpu) are added by gpu_frame per sample; MK and UPSC keep the last sample in pf_us. The page (src/pf_ov.c) reads
 * these and the formatter clears the sums. The GPU idle split (GPU_STARVE / PACE / FLIP) and GPU_BUSY publish their window means in pf_mean / pf_max.
 * The legacy fa_* aliases are gone (the PC readers take pf_mean / pf_max / pf_us from the id of TICK); pf_nbk / pf_nsite describe the layout of the flavour.
 *
 * Cost: release = 5 stubs + 2 shared thunks (~40 instructions per hooked call, TICK / AI / OBJ / FXF once per tick or frame, SEAM once per frame), the frame close
 * below; no allocation. Dev adds the call counts and the stamp count (Q_PFOVH). */
#include "pf_contract.h"                             /* #477 Phase B2b: narrowed ingestion & intra-frame consumer types */
extern u32 seam_cpu_us, seam_cpu_n;                  /* seam.c: the stats readout's sums (61_stats averages and clears them) */
extern u8  set_fps, set_pstats, set_aniso;           /* ui_opts.c */
extern u32 g_res_cur, g_loading_override;            /* gpu_res.c */
extern u32 xs_cull, xs_upsc;                         /* gpu_timing.c */
extern u8  g_tfl_eff;                                /* gpu_rs.c */
void tfl_sync_rung(u8 rung);                         /* gpu_rs.c */
u32  tfl_cur_q8(void);                               /* gpu_rs.c */
void pf_ov_sync(void);                               /* pf_ov.c */
void seam_post(u32 W, u32 H, u32 gcal, u32 vis);
#ifdef PLAYTEST
void pt_frame(u32 frame_us, u32 cpu_us, u32 gpu_us); /* playtest.c */
#endif
#ifdef TELEM
static void telem_frame(u32, u32, u32, u32, u32, u32);
static void telem_window(void);
#endif
#if defined(TELEM) || defined(PLAYTEST)
void __attribute__((stdcall)) dv_pool_free(void *p, u32 n);
#endif
#define PF_CO  __attribute__((noinline, optimize("Os")))   /* once per frame / window: size over speed (release tight) */
static inline u32 pf_sub_u32(u32 a, u32 b) { return a > b ? a - b : 0u; }

/* the thunk quantities by NUMBER (the asm strings cannot read the enumerators of pf_q.h; the asserts keep them equal) */
#define PFI_FRAME_CPU  1
#define PFI_FRAME_WALL 2
#define PFI_GPU_WAITED 3
#define PFI_TICK 4
#define PFI_AI   5
#define PFI_OBJ  6
#define PFI_FXF  7
#define PFI_SEAM 8
_Static_assert(PQ_FRAME_CPU == PFI_FRAME_CPU && PQ_FRAME_WALL == PFI_FRAME_WALL && PQ_GPU_WAITED == PFI_GPU_WAITED && PQ_TICK == PFI_TICK && PQ_AI == PFI_AI &&
               PQ_OBJ == PFI_OBJ && PQ_FXF == PFI_FXF && PQ_SEAM == PFI_SEAM, "pf.c: PFI_* != PQ_*");
#ifdef TELEM
#define PFI_C87  9
#define PFI_OFL  10
#define PFI_TMR  11
#define PFI_PLYB 12
#define PFI_FXT  13
#define PFI_PCTL 14
#define PFI_FP   15
#define PFI_ENG  16
#define PFI_HS   17
#define PFI_OLST 18
#define PFI_PLYA 19
#define PFI_HUD  20
#define PFI_OTYP 21
#define PFI_SND  22
#define PFI_NETG 23
#define PFI_NETF 24
#define PFI_DIR  25
#define PFI_OBSV 26
_Static_assert(PQ_SND == PFI_SND && PQ_NETG == PFI_NETG && PQ_NETF == PFI_NETF && PQ_DIR == PFI_DIR && PQ_OBSV == PFI_OBSV && PQ_C87 == PFI_C87 && PQ_OFL == PFI_OFL &&
               PQ_TMR == PFI_TMR && PQ_PLYB == PFI_PLYB && PQ_FXT == PFI_FXT && PQ_PCTL == PFI_PCTL && PQ_FP == PFI_FP && PQ_ENG == PFI_ENG && PQ_HS == PFI_HS &&
               PQ_OLST == PFI_OLST && PQ_PLYA == PFI_PLYA && PQ_HUD == PFI_HUD && PQ_OTYP == PFI_OTYP, "pf.c: PFI_* != PQ_*");
#define PF_SITE_LAST PQ_OBSV                         /* the thunk sites are the ids TICK .. PF_SITE_LAST (the order of the legacy buckets) */
#else
#define PF_SITE_LAST PQ_SEAM
#endif
#define PF_NS  (PF_SITE_LAST + 1)                    /* thunk arrays: indexed by the quantity id */
#define PQ_CULL_LAST PQ_CULL_HYB
_Static_assert(PQ_CULL_TRI == PQ_CULL_RECT + 1 && PQ_CULL_RAS == PQ_CULL_RECT + 2 && PQ_CULL_HYB == PQ_CULL_RECT + 3 || PQT_CULL_TRI > PF_LEVEL, "pf.c: the culler's parts are contiguous rows of pf_q.h");
_Static_assert(PQ_INTERP == PQ_IP, "pf.c: PQ_INTERP must alias PQ_IP (#1380)");
_Static_assert(PQ_REST == PF_SITE_LAST + 4 && PQ_CULL == PF_SITE_LAST + 1 && PQ_TICK == 4, "pf.c: the legacy fa_* aliases need the bucket order of pf_q.h");

u32 pf_tsc_us = 733;                                 /* the ONE TSC per us (#370): valid from boot (733 until measured); pf_cal_boot and pf_cal_tick write it (asm g_tsc_per_us is an alias) */
/* #789 (D-arch-264 / D-arch-265): pf_cal_boot measures the rate once at kernel_init, every flavour, against the PM timer (src/pf_cal.h). pf_cal_ok = 1 when it did: the 1 s measurement (pf_cal_tick) then
 * stays out for the whole session (a CPU speed change at run time is no longer followed); pf_cal_tick is the fallback for a PM timer that does not run. Dev readout: pf_tsc_us (the overlay's "CPU n MHZ", xs "tsc_per_us") and the raw window pf_cal_tsc cycles / pf_cal_pm ticks. */
u32 pf_cal_ok;
#ifdef TELEM
u32 pf_cal_tsc, pf_cal_pm;
#endif
static inline u32 pf_cal_inl(void)
{
    u32 v;
    __asm__ volatile("inl %%dx, %0" : "=a"(v) : "d"(0x8008));
    return v;
}
static inline u32 pf_cal_irq_off(void)       /* the flags as they were, interrupts off */
{
    u32 f;
    __asm__ volatile("pushfl; popl %0; cli" : "=r"(f) :: "memory"); /* cli-bounded: paired with pf_cal_irq_on in 2ms boot calibration */
    return f;
}
static inline void pf_cal_irq_on(u32 f)      /* cli-bounded: restores IF */
{
    if (f & 0x200u) __asm__ volatile("sti" ::: "memory");
}
#define CAL_PM()  pf_cal_inl()
#define CAL_TSC() pf_now()
#define CAL_IRQ_OFF() pf_cal_irq_off()
#define CAL_IRQ_ON(f) pf_cal_irq_on(f)
#include "pf_cal.h"
void pf_cal_boot(void)
{
    u32 dt = 0, dp = 0, r = cal_measure(&dt, &dp);
#ifdef TELEM
    pf_cal_tsc = dt; pf_cal_pm = dp;
#endif
    if (r) { pf_tsc_us = r; pf_cal_ok = 1; }
}
/* the fallback (was asm tsc_calibrate, same rules): cycles per us from the kernel tick (ms, the PIT clock interrupt: CPU-speed independent) over 1 to 2.5 s, accepted 300..4000;
 * a longer gap restarts it (the TSC low dword wraps in 3 s at 1.4 GHz). Called from the present hook through the asm wrapper; it does nothing when the boot measurement worked. */
void pf_cal_tick(void)
{
    static u32 t0, c0;
    static const volatile u32 *tk;
    u32 now, c, ms, r;
    if (pf_cal_ok) return;
    if (!tk) tk = (const volatile u32 *)kx_export(156u);   /* KeTickCount = GetTickCount (0x13030) */
    now = *tk; c = pf_now();
    if (t0) {
        ms = now - t0;
        if (ms < 1000u) return;
        if (ms <= 2500u) { r = (c - c0) / (ms * 1000u); if (r >= CAL_LO && r <= CAL_HI) pf_tsc_us = r; }
    }
    t0 = now; c0 = c;
}
/* GCC pads every array of 32 B or more to 32 B on x86 unless an alignment is stated (as ui_opts.c): the arrays below ask for
 * their element alignment only; none of them is touched by an aligned SSE load or store. */
u32 pf_cyc[PQ_LIVE] __attribute__((aligned(4)));                                 /* this frame, cycles: the thunks (net of waits) and the sites add, the frame close reads and clears */
u32 pf_cnt[PQ_LIVE] __attribute__((aligned(4)));                                   /* events this frame: calls of each thunk site (dev), the exact calls of a sampled LEAF (release: CULL_RECT) */
#ifdef TELEM
u32 pf_cull_last_cyc, pf_ras_last;                 /* dev: the culler's cycles (spans + the scaled leaf) and the raster's of the frame the last close finished: cv0 and t0d read them at occ_publish */
u32 pf_stamps, pf_stamps_last, pf_stamps_rect_last, pf_stamp_cy;   /* dev: stamps taken by the meters this frame (rt_tsc + 2 per thunk call; _rect: obj_rect0's, inside), the last frame's, the measured cost of one (cycles) */
static u32 pf_stamps_rec_last;                     /* dev: the timed record calls' stamps (2 each: 1 call in 8 + the exact contrast poll) */
#endif
u32 pf_t0[PF_NS] __attribute__((aligned(4))), pf_w0[PF_NS] __attribute__((aligned(4))), pf_ret[PF_NS] __attribute__((aligned(4))), pf_tmp[3];
static u32 pf_zero;
u32 *pf_wait = &pf_zero;                             /* pf_frame_tick sets &g_wait_all (until then nothing is subtracted) */
/* (the asm readers of the culler value, 61_stats MTR and 45_occ_glue per-second sum, name it pf_cull_us = &pf_us[PQ_CULL]: defined beside the ovf_* symbols in occ.c occ_ov_syms) */
u32 pf_us[PQ_LIVE] __attribute__((aligned(4)));                                    /* the last finished frame, us */
static u32 pf_ws[PQ_LIVE] __attribute__((aligned(4))), pf_wm[PQ_LIVE] __attribute__((aligned(4))), pf_wn;
u32 pf_mean[PQ_LIVE] __attribute__((aligned(4))), pf_max[PQ_LIVE] __attribute__((aligned(4))), pf_n, pf_win;     /* the last closed window (pf_win: windows closed; pf_n: its frames) */
u16 pf_jit[PQ_LIVE] __attribute__((aligned(2)));                                   /* EMA 1/8 of |window mean - the previous window's| per quantity (us) */
u32 pf_med3[PQ_LIVE] __attribute__((aligned(4)));                                  /* #1206 Slice 5: rolling 3-frame median cost (us) per quantity */
static u32 pf_r3[PQ_LIVE][3] __attribute__((aligned(4)));
static u8  pf_r3_i[PQ_LIVE], pf_r3_n[PQ_LIVE];
/* the stats PAGE's period sums (S5b): per row, cleared by the formatter (src/pf_ov.c) once a second. Cycles for PACE_WAIT / OVL_CPU, events for TEAR, us for the sample rows;
 * pf_pn counts the samples of a sample row (GPU_BUSY: the read-back samples of GPU_BUSY and GPU_SPAN, GPU_PERIOD, OVL_GPU: their own). The asm adds to them by the pf_s_* / pf_p_* symbols of occ.c */
u32 pf_ps[PQ_LIVE] __attribute__((aligned(4))), pf_pn[PQ_LIVE] __attribute__((aligned(4)));
#define PF_GPH_N    30u                              /* GPU_PHASE slots: GM_PH = 25 phases, then UPSC (25), IDLE (26), CULL (27), OSH (28: 0x5B710), GEAA (29: seam_post, #1455) */
#define PF_GPH_UPSC 25u
#define PF_GPH_IDLE 26u
#define PF_GPH_CULL 27u
#define PF_GPH_OSH  28u
#define PF_GPH_GEAA 29u
u32 pf_gph_us[PF_GPH_N] __attribute__((aligned(4))), pf_gph_cpu[PF_GPH_N] __attribute__((aligned(4)));       /* GPU_PHASE: the period sums (us) of the GPU time / the CPU time of each phase (49_gpu_markers.asm gpu_frame) */
/* the window means of the SAMPLE rows (S5c, #351; D-arch-110): per read-back sample over the last closed 500 ms window = the delta of the sums above since the previous window / the delta of
 * the sample counts (pf_pn). pf_gnw = samples of the window (0: '-'). */
#define PF_WROWS PQ_GPU_BUSY                         /* the per-frame window loops (pf_frame, pf_window, pf_clear) run over the rows BELOW the sample rows: ids 1 .. PF_WROWS - 1 */
u32 pf_wph_us[PF_GPH_N] __attribute__((aligned(4))), pf_wph_cpu[PF_GPH_N] __attribute__((aligned(4))), pf_gnw;
struct pf_gsn { u32 us[PF_GPH_N], cpu[PF_GPH_N], span, per, ovlg, cg, sg, mr, pg, tg, sh, nb, np, no, ncg, nsg, nmr, npg, ntg, nsh; } pf_gsnap __attribute__((aligned(4)));   /* the sums and counts at the previous window close */
/* GPU BUSY & GPU IDLE BY CAUSE (from the phase markers, frame-2): g = GPU us, c = CPU us relative to window begin. */
/* PF_GPU_BUSY_BEGIN (tools/hosttest/late_sky_marker_test.go compiles this block directly) */
#define PF_GM_PH      25u
#define PF_GM_N       26u
#define PF_GM_SKY_    1u
#define PF_GM_BSP1_   4u
#define PF_GM_FLR_    5u
#define PF_GM_LGT_    6u
#define PF_GM_POST_   22u
#define PF_GM_SCOPEA_ 23u
#define PF_GM_HUD_    24u
#define PF_GB_PPMAX   4000u
u32 pf_ph[PF_GM_PH] __attribute__((aligned(4)));
u32 pf_gm_g[PF_GM_N] __attribute__((aligned(4))), pf_gm_c[PF_GM_N] __attribute__((aligned(4)));
u32 pf_gm_lag_us;                                    /* NV_PTIMER lag at GM_WB (gpu_exec - cpu_submit, us; gpu_markers.c) */
u32 pf_gpu_busy_last, pf_gpu_span_last, pf_gpu_meas = 1u;
u32 pf_hy_us, pf_pp_us;
u32 pf_lm_g, pf_lm_c, pf_lm_ok, pf_ovl_us, pf_busy_pp;
u32 pf_lsky_g, pf_lsky_c, pf_lsky_ok;                /* #1455: late skybox start (between GM_BSP1 and GM_FLR) */
u32 pf_osh_g, pf_osh_c, pf_osh_ok;                   /* #1455: object-shadow start (between GM_FLR and GM_LGT) */
u32 pf_geaa0_g, pf_geaa0_c, pf_geaa1_g, pf_geaa1_c, pf_geaa_ok; /* #1455: GEAA begin/end (between GM_POST and GM_SCOPEA) */
u32 pf_gi_starve, pf_gi_pace, pf_gi_span, pf_gi_wg, pf_gi_wk, pf_gi_seq;
u32 pf_prewin_us, pf_flip_us, pf_inter_us;           /* #1171: multi-window prewin GPU us, real D3D_PRESENT flip wait, inter-frame GPU idle gap */
static u32 gb_prev, gb_busy, gb_lmdone;
static s32 gb_off;
static void gb_step(u32 g, u32 c, u32 k)
{
    s32 a = (s32)c + gb_off; u32 st = (u32)(a > 0 ? a : 0), e;
    if (gb_prev > st) st = gb_prev;
    e = st < g ? st : g;
    if (e > gb_prev) {
        if (gb_lmdone) pf_gi_pace += e - gb_prev;
        else { pf_gi_starve += e - gb_prev; if (e - gb_prev > pf_gi_wg) { pf_gi_wg = e - gb_prev; pf_gi_wk = k; } }
    }
    if (g > st) gb_busy += g - st;
    if (g > gb_prev) gb_prev = g;
}
PF_CO u32 pf_gpu_busy(void)
{
    s32 d; u32 k, lm = pf_lm_ok && pf_lm_g < 200000u && pf_lm_c < 200000u, pp;
    u32 lsky = pf_lsky_ok && pf_lsky_g < 200000u && pf_lsky_c < 200000u;
    u32 osh  = pf_osh_ok  && pf_osh_g  < 200000u && pf_osh_c  < 200000u;
    u32 geaa = pf_geaa_ok && pf_geaa0_g < 200000u && pf_geaa0_c < 200000u &&
               pf_geaa1_g < 200000u && pf_geaa1_c < 200000u;
    u32 lsky_was = lsky, osh_was = osh, geaa_was = geaa;
    pf_gpu_busy_last = 0; pf_busy_pp = 0; gb_prev = 0; gb_busy = 0;
    gb_off = pf_gm_lag_us ? -(s32)pf_gm_lag_us : 0x7FFFFFFF;
    pf_gi_starve = pf_gi_pace = pf_gi_wg = 0; pf_gi_wk = 0xFFu; gb_lmdone = 0;
    for (k = 0; k < PF_GM_N; k++) {
        if (pf_gm_g[k] > 200000u || pf_gm_c[k] > 200000u) return 0;
        d = (s32)pf_gm_g[k] - (s32)pf_gm_c[k];
        if (d < gb_off) gb_off = d;
    }
    if (lm) { d = (s32)pf_lm_g - (s32)pf_lm_c; if (d < gb_off) gb_off = d; }
    if (lsky) { d = (s32)pf_lsky_g - (s32)pf_lsky_c; if (d < gb_off) gb_off = d; }
    if (osh) { d = (s32)pf_osh_g - (s32)pf_osh_c; if (d < gb_off) gb_off = d; }
    if (geaa) {
        d = (s32)pf_geaa0_g - (s32)pf_geaa0_c; if (d < gb_off) gb_off = d;
        d = (s32)pf_geaa1_g - (s32)pf_geaa1_c; if (d < gb_off) gb_off = d;
    }
    for (k = 1; k < PF_GM_N; k++) {
        if (lsky && k == PF_GM_FLR_) {
            if (lm && pf_lsky_c > pf_lm_c) { gb_step(pf_lm_g, pf_lm_c, 0xFFu); lm = 0; gb_lmdone = 1; }
            gb_step(pf_lsky_g, pf_lsky_c, PF_GM_BSP1_);
            lsky = 0;
        }
        if (osh && k == PF_GM_LGT_) {
            if (lm && pf_osh_c > pf_lm_c) { gb_step(pf_lm_g, pf_lm_c, 0xFFu); lm = 0; gb_lmdone = 1; }
            gb_step(pf_osh_g, pf_osh_c, PF_GM_FLR_);
            osh = 0;
        }
        if (geaa && k == PF_GM_SCOPEA_) {
            if (lm && pf_geaa0_c > pf_lm_c) { gb_step(pf_lm_g, pf_lm_c, 0xFFu); lm = 0; gb_lmdone = 1; }
            gb_step(pf_geaa0_g, pf_geaa0_c, PF_GM_POST_);
            if (lm && pf_geaa1_c > pf_lm_c) { gb_step(pf_lm_g, pf_lm_c, 0xFFu); lm = 0; gb_lmdone = 1; }
            gb_step(pf_geaa1_g, pf_geaa1_c, 29u);
            geaa = 0;
        }
        if (lm && pf_gm_c[k] > pf_lm_c) { gb_step(pf_lm_g, pf_lm_c, 0xFFu); lm = 0; gb_lmdone = 1; }
        gb_step(pf_gm_g[k], pf_gm_c[k],
                (k == PF_GM_FLR_    && lsky_was) ? PF_GM_SKY_ :
                (k == PF_GM_LGT_    && osh_was)  ? 28u :
                (k == PF_GM_SCOPEA_ && geaa_was) ? PF_GM_HUD_ : k);
    }
    pf_gi_span = gb_prev; pf_gi_seq++;               /* one idle-split sample (pf_frame takes it) */
    pp = pf_sub_u32(pf_pp_us, pf_ovl_us);
    if (pp > PF_GB_PPMAX) pp = PF_GB_PPMAX;
    if (gb_busy) { gb_busy += pp; pf_busy_pp = pp; }
    pf_gpu_busy_last = gb_busy ? gb_busy : 1u;
    return gb_busy;
}
/* PF_GPU_BUSY_END */

/* Frame & GPU marker globals */
u32 g_ovl_fr;                                        /* stats overlay CPU this frame (TSC; present_pacing.c writes) */
u32 g_gm_sel;                                        /* GPU marker set index (49_gpu_markers.asm reads) */
u32 g_lgt_last_us;                                   /* light receiver-clip CPU us (gpu_markers.c writes) */
u32 g_gw_gpu;                                        /* CPU wait on the GPU, cumulative (TSC) */
u32 g_gpu_fr_us;                                     /* GPU span, last measured frame (us; 0 = none) */
u32 g_wait_all;                                      /* every wait booked, cumulative (TSC) */
u8  g_gmark = 1u;                                    /* GPU markers on */
u8  g_gm_samp;                                       /* cheap-marker sample counter (every 8th frame: all) */
u8  g_gm_cheap_set = 1u;                             /* cheap GET_REPORT markers */
u8  g_gm_cheap = 1u;                                 /* effective cheap markers */
u8  g_gm_kick;                                       /* KickOff after each cheap marker */
u32 g_gm_t0, g_gm_cyc;                               /* marker CPU TSC this frame */
u32 pf_t, pf_gw_prev, pf_wl, pf_dev_fr;
u32 pf_cap = 33333u;
u32 pf_fr_us, pf_cpu_us, pf_gpu_us, pf_slack_us;
static u32 pf_wt, pf_wfn, pf_wcpu, pf_wgw, pf_wgpu, pf_wgpun;

/* GPU idle by cause (pf_gpu_busy writes pf_gi_* per sample frame; pf_frame sums them per window into the GPU_STARVE / PACE / FLIP rows) */
#define PF_GI_STARVE 0
#define PF_GI_PACE   1
#define PF_GI_FLIP   2
_Static_assert(PQ_GPU_PACE == PQ_GPU_STARVE + 1 && PQ_GPU_FLIP == PQ_GPU_STARVE + 2, "pf.c: the GPU idle rows are contiguous in pf_q.h");
static u32 pf_gseq, pf_gs[3], pf_gm[3], pf_gn, pf_gwk, pf_gwg;
u32 pf_gi_n, pf_gi_wk;                               /* the idle split's window: sample frames; the worst starve marker (GM_*, 255 = the lm stamp); the means / maxima are pf_mean / pf_max of the rows */
static u32 pf_gb, pf_gp;                             /* the busy sum and the Present-side busy sum (pf_busy_pp: the PP timestamp pair, minus the overlay) of the window's sample frames */
u32 pf_gpp;                                          /* the window mean of the Present-side busy us per sample frame */

/* the culler's cost in cycles (see pf.h): the sampled leaf scaled by its exact count */
static u32 pf_scale(u32 c, u32 n, u32 s)              /* c cycles of s timed calls, n calls in all: c x n / s (s <= n <= 8 s: the 64-bit product / s fits u32) */
{
    u32 q;
    if (!s) return 0u;
    if (c > 0x0FFFFFFFu) c = 0x0FFFFFFFu;
    __asm__("mull %%ebx\n\tdivl %%ecx" : "=a"(q), "=d"(n) : "0"(c), "b"(n), "c"(s) : "cc");
    return q;
}
static u32 pf_rect_cyc(void)                         /* obj_rect0's cycles x calls / timed calls (calls 0, 8, 16 ... are timed: (n + 7) / 8) */
{
    u32 n = pf_cnt[PQ_CULL_RECT];
    return pf_scale(pf_cyc[PQ_CULL_RECT], n, (n + 7u) >> 3);
}
/* the SEAM record path's cost in cycles (pf.h): the sampled sem_record leaf scaled by its exact count  + the exact contrast poll */
PF_CO u32 pf_rec_cyc(void)
{
    u32 n = pf_cnt[PQ_GEAA_REC];
    return pf_scale(pf_cyc[PQ_GEAA_REC], n, (n + PF_REC_MASK) >> PF_REC_SH) + pf_cyc[PQ_GEAA_CTR];
}
u32 pf_seam_ovl;
#ifdef TELEM
PF_CO u32 pf_cull_cyc(void) { return pf_cyc[PQ_CULL] + pf_rect_cyc(); }   /* (dev readers: t0d, cv0; release reads pf_us[PQ_CULL] only) */
#endif
#ifdef DETCTR
PF_CO u32 pf_cyc_get(u32 q) { return q < (u32)PQ_LIVE ? pf_cyc[q] : 0u; } /* #1206 Slice 4: eliminates direct pf_cyc[] reads in feature files */
#endif

#ifdef TELEM
/* ---- the P6 counter lease (#426 S4a; pf.h). The boot pair (62_telem.asm, before this slice) is PMC0 = L2_LINES_IN, PMC1 = BUS_REQ_OUTSTANDING; the burn point reads them via pf_tl_pmc.
 * pf_pmc_acquire / pf_pmc_release (the lease rules of #426) arrive with their first callers in S4b: the dead-code check refuses code nothing reaches. ---- */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
struct pf_pmc pf_pmc;
u8 pf_pmc_ok;
static inline u32 pf_rdmsr(u32 m) { u32 a, d; __asm__ volatile("rdmsr" : "=a"(a), "=d"(d) : "c"(m)); (void)d; return a; }
static inline void pf_wrmsr(u32 m, u32 v) { __asm__ volatile("wrmsr" : : "c"(m), "a"(v), "d"(0u)); }
u32 pf_pmc_rd(u32 i) { u32 a, d; __asm__ volatile("rdpmc" : "=a"(a), "=d"(d) : "c"(i)); (void)d; return a; }
static void pf_pmc_prog(u32 e0, u32 e1)           /* EvtSel1 before EvtSel0 (EN lives in sel0); each write read back */
{
    pf_wrmsr(0x187u, e1); pf_wrmsr(0x186u, e0);
    pf_pmc.ev0 = e0; pf_pmc.ev1 = e1; pf_pmc.rd0 = pf_rdmsr(0x186u); pf_pmc.rd1 = pf_rdmsr(0x187u);
}
void pf_pmc_boot(void)
{
    pf_pmc_prog(PMC_SEL_BOOT0, PMC_SEL_BOOT1);
    pf_pmc.own = PMO_BOOT; pf_pmc.ref = ++pf_pmc.gen; pf_pmc_ok = 1;   /* (the counters count from 0 at the first point, as before) */
}
unsigned long long pf_tl_pmc(void)
{
    u32 a = pf_pmc_rd(0), b = pf_pmc_rd(1), d0, d1;
    if (pf_pmc.own != PMO_BOOT || pf_pmc.ref != pf_pmc.gen) { pf_pmc.ref = pf_pmc.gen; pf_pmc.brd0 = a; pf_pmc.brd1 = b; return 0; }
    d0 = a - pf_pmc.brd0; d1 = b - pf_pmc.brd1;
    pf_pmc.brd0 = a; pf_pmc.brd1 = b;
    return ((unsigned long long)d1 << 32) | d0;
}
#pragma GCC pop_options
__asm__(".text\n.globl pf_tsc\npf_tsc:\n    rdtsc\n    ret\n");   /* the frozen asm's clock entry (S4c moves 62_telem's rdtsc here; nothing calls it in S4a) */
#endif

/* the layout of the frame block for the host readers (the frame attribution, xbx peek): PF_NSITE thunk sites, PF_NBK buckets, both from the id of TICK (pf_us / pf_mean / pf_max + 4 * TICK) */
#ifdef TELEM
#define PF_NSITE 23
#define PF_NBK   30
#else
#define PF_NSITE 5
#define PF_NBK   9
#endif
#ifdef TELEM
u32 pf_nbk = PF_NBK, pf_nsite = PF_NSITE;
#endif
#ifdef TELEM
struct h7_prof_subsplit pf_sub __attribute__((aligned(4)));
u32 pf_sub_rest_us[H7_PR_COUNT] __attribute__((aligned(4)));
u32 pf_sub_rest_unacc_us;
u32 __attribute__((target("no-sse,no-mmx"))) pf_sub_excl_cyc(void) { return pf_cyc[PQ_CULL] + pf_cyc[PQ_SEAM]; }
#endif
_Static_assert(PF_SITE_LAST - PQ_TICK + 1 == PF_NSITE && PQ_REST - PQ_TICK + 1 == PF_NBK - (PF_NBK > 9 ? 3 : 0), "pf.c: pf_nbk / pf_nsite");

/* the thunks (AT&T; see the header). pf_pre: [ret_pre][idx][caller ret][args] -> parks the caller's return address, books the start,
 * returns with [args] (no flag-changing instruction). pf_post: [idx] -> books the net cycles, returns to the caller (EFLAGS kept). Dev: also counts the call. */
#ifdef TELEM
#define PF_ASM_CNT "    incl pf_cnt(,%ecx,4)\n"
#else
#define PF_ASM_CNT ""
#endif
__asm__(".text\n"
        "pf_pre:\n"
        "    movl %eax, pf_tmp\n    movl %ecx, pf_tmp+4\n    movl %edx, pf_tmp+8\n"
        "    movl 4(%esp), %ecx\n    movl 8(%esp), %eax\n    movl %eax, pf_ret(,%ecx,4)\n"
        "    movl (%esp), %eax\n    movl %eax, 8(%esp)\n"
        PF_ASM_RPT
        "    movl pf_wait, %eax\n    movl (%eax), %eax\n    movl %eax, pf_w0(,%ecx,4)\n"
        PF_ASM_TSC
        "    movl %eax, pf_t0(,%ecx,4)\n"
        "    movl pf_tmp, %eax\n    movl pf_tmp+4, %ecx\n    movl pf_tmp+8, %edx\n"
        "    leal 8(%esp), %esp\n    ret\n"
        "pf_post:\n"
        "    pushfl\n"
        "    movl %eax, pf_tmp\n    movl %ecx, pf_tmp+4\n    movl %edx, pf_tmp+8\n"
        "    movl 4(%esp), %ecx\n"
        PF_ASM_RPT
        PF_ASM_TSC
        "    subl pf_t0(,%ecx,4), %eax\n"
        "    movl pf_wait, %edx\n    movl (%edx), %edx\n    subl pf_w0(,%ecx,4), %edx\n"
        "    subl %edx, %eax\n    jae 1f\n    xorl %eax, %eax\n"
        "1:  addl %eax, pf_cyc(,%ecx,4)\n"
        PF_ASM_CNT
        "    movl pf_ret(,%ecx,4), %eax\n    movl %eax, 4(%esp)\n"
        "    movl pf_tmp, %eax\n    movl pf_tmp+4, %ecx\n    movl pf_tmp+8, %edx\n"
        "    popfl\n    ret\n");
#ifdef DETCTR                                       /* (#796: the frozen-tick stop is a --det-ctr build's) */
/* stop AFTER the stock tick, before its caller increments both time
 * counters and decrements ESI. Keep ip_tick_wrap's attribution tail unchanged.
 * The disarmed path preserves the stock tick's complete return context. */
u32 b42_stop_tick;                                  /* absolute NEXT frozen tick; 0 disarms */
__asm__(".text\n"
        "b42_tick:\n    call 0x109760\n"
        "    pushfl\n    pushl %eax\n    pushl %ecx\n"
        "    movl b42_stop_tick, %ecx\n    testl %ecx, %ecx\n    jz 1f\n"
        "    movl 0x2F8CA0, %eax\n    decl %ecx\n    cmpl %ecx, 0xC(%eax)\n    jb 1f\n"
        "    movl $0, 0x18(%eax)\n    movl $0, 0x1C(%eax)\n    movl $1, %esi\n"
        "1:  popl %ecx\n    popl %eax\n    popfl\n    ret\n");
PF_THUNK(fa_s_tick, PFI_TICK, b42_tick);
#else
PF_THUNK(fa_s_tick, PFI_TICK, 0x109760);             /* ip_tick_wrap: jmp (the caller's return address is on the stack) */
#endif
PF_THUNK(fa_s_ai,   PFI_AI,   0x14A162);
PF_THUNK(fa_s_obj,  PFI_OBJ,  0x900E0);
PF_THUNK(fa_s_fxf,  PFI_FXF,  0x108FD0);
PF_THUNK(fa_s_seam, PFI_SEAM, seam_post);
#ifdef TELEM
PF_THUNK(fa_s_c87,  PFI_C87,  0x1AD88);
PF_THUNK(fa_s_ofl,  PFI_OFL,  0x108A10);
PF_THUNK(fa_s_tmr,  PFI_TMR,  0x108810);
PF_THUNK(fa_s_plyb, PFI_PLYB, 0xF73F0);
PF_THUNK(fa_s_fxt,  PFI_FXT,  0x1138B0);
PF_THUNK(fa_s_pctl, PFI_PCTL, 0xF7C40);
PF_THUNK(fa_s_fp,   PFI_FP,   0xD8BC0);
PF_THUNK(fa_s_eng,  PFI_ENG,  0x107CB0);
PF_THUNK(fa_s_hs,   PFI_HS,   0xE7140);
PF_THUNK(fa_s_olst, PFI_OLST, 0x119460);
PF_THUNK(fa_s_plya, PFI_PLYA, 0xF5BF0);
PF_THUNK(fa_s_hud,  PFI_HUD,  0xE2A00);
PF_THUNK(fa_s_otyp, PFI_OTYP, 0x90950);
PF_THUNK(fa_s_snd,  PFI_SND,  0x28320);
PF_THUNK(fa_s_netg, PFI_NETG, 0x9D980);
PF_THUNK(fa_s_netf, PFI_NETF, 0x9EAE0);
PF_THUNK(fa_s_dir,  PFI_DIR,  0x120160);
PF_THUNK(fa_s_obsv, PFI_OBSV, 0x11DD30);
#endif

PF_CO static void pf_clear(void)
{
    u32 i;
    for (i = 0; i < PF_WROWS; i++) pf_ws[i] = pf_wm[i] = 0;   /* (the sample rows have no per-frame sum, S5c) */
    pf_wn = 0;
    for (i = 0; i < 3u; i++) pf_gs[i] = pf_gm[i] = 0;
    pf_gn = pf_gwg = pf_gb = pf_gp = 0; pf_gwk = 0xFFu;
}
#ifdef TELEM
/* dev: the meters' own cost (Q_PFOVH): the stamps of the frame x the cost of one stamp, measured once (the raw rdtsc: the slow-down region points are burn, not meter) */
PF_CO static void pf_overhead(u32 k)
{
    u32 i, n = pf_stamps;
    if (!pf_stamp_cy) { u32 t = pf_now(); for (i = 0; i < 64u; i++) (void)pf_now(); pf_stamp_cy = (pf_now() - t) / 64u + 1u; }
    for (i = PQ_TICK; i <= PF_SITE_LAST; i++) { n += 2u * pf_cnt[i]; pf_cnt[i] = 0; }
    n += pf_stamps_rect_last + pf_stamps_rec_last;         /* (the sampled leaves, obj_rect0 and the record path: one pair per timed call, set by the frame close; their stamps are raw, not counted by pf_clk) */
    pf_stamps_last = n; pf_stamps = 0;
    pf_us[PQ_PFOVH] = n * pf_stamp_cy / k;
}
#endif
static const oxos_kern_prof_t k_pf_kp_zero;
static const oxos_mm_v2_api_t k_pf_mm_zero;
const oxos_kern_prof_t *pf_kp_ptr = &k_pf_kp_zero;
static oxos_kern_prof_t pf_kp_prev;
pf_kern_delta_t pf_kp_delta;

static u32 pf_vbl0;                                  /* the VBL_WAIT sum at the last frame close */
static u32 pf_wdelta(const u32 *sum, u32 *prev)       /* the cycles added since the last close: the old page's formatter clears the sum (it fell by less than half the range), a wrap is modular */
{
    u32 c = *sum, d = (c < *prev && *prev - c < 0x80000000u) ? c : c - *prev;
    *prev = c;
    return d;
}
static void pf_close_row(u32 i, u32 k) { pf_us[i] = pf_cyc[i] / k; pf_cyc[i] = 0; }   /* one row: frame cycles -> us, cleared */
static void pf_close_ps(u32 i, u32 k) { pf_us[i] = pf_cyc[i] / k; pf_ps[i] += pf_cyc[i]; pf_cyc[i] = 0; }   /* + the page's period sum (raw cycles) */
PF_CO static void pf_intra_close(void);
/* the frame close (pf_frame_tick) */
PF_CO static void pf_frame(u32 frame_us, u32 cpu_us, u32 gw_us, u32 active)
{
    u32 i, k = pf_k(), top, rec = pf_rec_cyc();
    {   /* GEAA (#341 S3): the one SEAM value = the hook's thunk cycles (net of waits) + the record path REC (the sampled leaf scaled + the contrast poll); REC is also kept alone */
#ifdef TELEM
        pf_stamps_rec_last = 2u * (((pf_cnt[PQ_GEAA_REC] + PF_REC_MASK) >> PF_REC_SH) + pf_cnt[PQ_GEAA_CTR]);
#endif
        pf_cyc[PQ_SEAM] += rec;
        pf_us[PQ_GEAA_REC] = rec / k;
        pf_cyc[PQ_GEAA_REC] = pf_cyc[PQ_GEAA_CTR] = 0; pf_cnt[PQ_GEAA_REC] = pf_cnt[PQ_GEAA_CTR] = 0;
    }
    for (i = PQ_TICK; i <= PF_SITE_LAST; i++) pf_close_row(i, k);   /* (the thunk sites: net cycles of the frame -> us) */
    if (pf_seam_ovl) {                                 /* the stats readout (61_stats averages seam_cpu_us over seam_cpu_n and clears them): this frame's SEAM value, when the hook drew with an overlay up */
        pf_seam_ovl = 0;
        if (pf_us[PQ_SEAM] < 1000000u) { seam_cpu_us += pf_us[PQ_SEAM]; seam_cpu_n++; }
    }
    pf_us[PQ_FRAME_CPU] = cpu_us; pf_us[PQ_FRAME_WALL] = frame_us; pf_us[PQ_GPU_WAITED] = gw_us;
    {   /* the culler (#339 S2): its spans + the sampled obj_rect0 leaf scaled by its exact count; the children are inside it */
#ifdef TELEM
        pf_stamps_rect_last = 2u * ((pf_cnt[PQ_CULL_RECT] + 7u) >> 3);
#endif
        pf_cyc[PQ_CULL_RECT] = pf_rect_cyc();             /* (the leaf scaled in place) */
        pf_cyc[PQ_CULL] += pf_cyc[PQ_CULL_RECT];          /* (spans + the scaled leaf) */
#ifdef TELEM
        pf_cull_last_cyc = pf_cyc[PQ_CULL];
#ifdef DETCTR
        pf_ras_last = pf_cyc[PQ_CULL_RAS];                /* (#779: the raster sub-timer exists only in a --det-ctr build; cv0's V_RAST is 0 without it) */
#endif
        /* latched for the dev readers that run after this close (dbg_present_tick: pf_tick before occ_publish) */
#endif
        pf_close_row(PQ_CULL, k);
        pf_cnt[PQ_CULL_RECT] = 0;
        for (i = PQ_CULL_RECT; i <= PQ_CULL_LAST; i++) pf_close_row(i, k);   /* (the culler's parts, contiguous in pf_q.h: RECT, in dev TRI RAS HYB) */
    }
    pf_us[PQ_LCLIP] = g_lgt_last_us;
    pf_close_row(PQ_IP, k);
    /* #1411: Ring-0 OXOS kernel overhead & XCRSWAP deltas (subtracted from REST via top -> 0 double-counting) */
    pf_kern_frame_delta(pf_kp_ptr, &pf_kp_prev, k, &pf_kp_delta);
    pf_us[PQ_KERN_MM]   = pf_kp_delta.mm_us;
    pf_us[PQ_KERN_ZRAM] = pf_kp_delta.zram_us;
    pf_us[PQ_KERN_IRQ]  = pf_kp_delta.irq_us;
    top = pf_us[PQ_TICK] + pf_us[PQ_FXF] + pf_us[PQ_SEAM] + pf_us[PQ_CULL] + pf_us[PQ_IP]
        + pf_us[PQ_KERN_MM] + pf_us[PQ_KERN_ZRAM] + pf_us[PQ_KERN_IRQ];   /* the disjoint top-level buckets: their sum + REST = cpu_us */
#ifdef TELEM
    for (i = PQ_SND; i <= PQ_OBSV; i++) top += pf_us[i];
    pf_us[PQ_DEV_OVH] = dev_overhead_us;             /* (dev_frame ran in pf_frame_tick: this frame's) */
    {
        u32 s = pf_us[PQ_AI] + pf_us[PQ_OBJ];           /* (the tick's own sites: AI, OBJ and C87 .. HUD) */
        for (i = PQ_C87; i <= PQ_HUD; i++) s += pf_us[i];
        pf_us[PQ_TOTH] = pf_us[PQ_TICK] > s ? pf_us[PQ_TICK] - s : 0u;
    }
    pf_overhead(k);
#endif
    pf_us[PQ_REST] = cpu_us > top ? cpu_us - top : 0u;
#ifdef TELEM
    h7_prof_sub_close(&pf_sub, pf_us[PQ_REST], k);
    for (i = 0u; i < H7_PR_COUNT - 1u; i++) {
        pf_sub_rest_us[i] = h7_prof_sub_cyc_to_us(pf_sub.rest_cyc[i], k);
        pf_sub.rest_cyc[i] = 0u;
    }
    pf_sub_rest_us[H7_PR_OTHER] = pf_sub.rest_unaccounted_us;
    pf_sub.rest_cyc[H7_PR_OTHER] = 0u;
    pf_sub_rest_unacc_us = pf_sub.rest_unaccounted_us;
    for (i = 0u; i < H7_PG_COUNT; i++)
        pf_sub.gpu_us[i] = 0u;
#endif
    {   /* the stats page's per-frame rows (S5b): the asm hooks booked cycles / events, this frame's value is us and the page's period sum is the raw amount (the page divides by the rate) */
        pf_close_ps(PQ_PACE_WAIT, k);
        pf_close_ps(PQ_OVL_CPU, k);
        pf_us[PQ_TEAR] = pf_cnt[PQ_TEAR]; pf_ps[PQ_TEAR] += pf_cnt[PQ_TEAR]; pf_cnt[PQ_TEAR] = 0;
        pf_us[PQ_VBL_WAIT] = pf_wdelta(&pf_ps[PQ_VBL_WAIT], &pf_vbl0) / k;           /* (S5c: VBL_WAIT is booked straight into its period sum; this frame's part is the change since the last close) */
        pf_close_row(PQ_FLARE_WAIT, k);                                              /* #1225: booked per frame into pf_cyc[PQ_FLARE_WAIT] by ld_flare -> wl_end */
    }
    {   /* #1206 Slice 4: single-writer REL cache miss/rebuild sub-meters (inside CULL, not added to REST top) */
        _Static_assert(PQ_CULL_PBJ_MISS == PQ_CULL_SC_MISS + 3 && PQ_CULL_PBJ_MISS < PF_WROWS,
                       "pf.c: CULL_*_MISS rows must be contiguous below PF_WROWS");
        for (i = PQ_CULL_SC_MISS; i <= PQ_CULL_PBJ_MISS; i++) pf_close_row(i, k);
    }
    if (pf_gi_seq != pf_gseq) {                      /* a new busy-model sample (frame-2): its idle split */
        u32 v[3];
        pf_gseq = pf_gi_seq;
        v[PF_GI_STARVE] = pf_gi_starve + pf_inter_us;
        v[PF_GI_PACE]   = pf_gi_pace;
        v[PF_GI_FLIP]   = pf_flip_us;
        for (i = 0; i < 3u; i++) { pf_us[PQ_GPU_STARVE + i] = v[i]; pf_r3_push(PQ_GPU_STARVE + i, v[i]); }
        pf_us[PQ_GPU_BUSY] = pf_gpu_busy_last;
        pf_r3_push(PQ_GPU_BUSY, pf_gpu_busy_last);
        if (active && frame_us <= 250000u && pf_gpu_busy_last > 1u) {
            u32 wg = pf_gi_wg, wk = pf_gi_wk;
            if (pf_inter_us > wg) { wg = pf_inter_us; wk = 0xFEu; } /* #1225: inter-frame pre-GM_WB CPU gap */
            for (i = 0; i < 3u; i++) { pf_gs[i] += v[i]; if (v[i] > pf_gm[i]) pf_gm[i] = v[i]; }
            if (wg > pf_gwg) { pf_gwg = wg; pf_gwk = wk; }
            pf_gb += pf_gpu_busy_last; pf_gp += pf_busy_pp; pf_gn++;
        }
    }
    pf_intra_close();
    if (!active || frame_us > 250000u || !cpu_us) { pf_clear(); return; }
    for (i = 1; i < PF_WROWS; i++) { pf_r3_push(i, pf_us[i]); pf_ws[i] += pf_us[i]; if (pf_us[i] > pf_wm[i]) pf_wm[i] = pf_us[i]; }
    pf_wn++;
}
/* the sample rows' window means: the sums since the previous window / the samples since (a sum that went DOWN was cleared by the old page's formatter: its snapshot restarts at 0) */
PF_CO static void pf_wsamples(void)
{
    u32 i, dn, dnp, dno, ds, dp, dg;
    u32 dnc, dns, dnm, dnp2, dnt, dnsh, dcg, dsg, dmr, dpg, dtg, dsh;
    struct pf_gsn *s = &pf_gsnap;
    if (pf_pn[PQ_GPU_BUSY] < s->nb) s->nb = s->span = 0;       /* (cleared: the old page's formatter) */
    if (pf_pn[PQ_GPU_PERIOD] < s->np) s->np = s->per = 0;
    if (pf_pn[PQ_OVL_GPU] < s->no) s->no = s->ovlg = 0;
    if (pf_pn[PQ_CULL_GPU] < s->ncg) s->ncg = s->cg = 0;
    if (pf_pn[PQ_SEAM_GPU] < s->nsg) s->nsg = s->sg = 0;
    if (pf_pn[PQ_GPU_MIRR] < s->nmr) s->nmr = s->mr = 0;
    if (pf_pn[PQ_SHD_GPU] < s->nsh) s->nsh = s->sh = 0;
    dn = pf_pn[PQ_GPU_BUSY] - s->nb; dnp = pf_pn[PQ_GPU_PERIOD] - s->np; dno = pf_pn[PQ_OVL_GPU] - s->no;
    ds = pf_ps[PQ_GPU_SPAN] - s->span; dp = pf_ps[PQ_GPU_PERIOD] - s->per; dg = pf_ps[PQ_OVL_GPU] - s->ovlg;
    dnc = pf_pn[PQ_CULL_GPU] - s->ncg; dns = pf_pn[PQ_SEAM_GPU] - s->nsg; dnm = pf_pn[PQ_GPU_MIRR] - s->nmr; dnp2 = pf_pn[PQ_PTL_GPU] - s->npg; dnt = pf_pn[PQ_TRS_GPU] - s->ntg; dnsh = pf_pn[PQ_SHD_GPU] - s->nsh;
    dcg = pf_ps[PQ_CULL_GPU] - s->cg; dsg = pf_ps[PQ_SEAM_GPU] - s->sg; dmr = pf_ps[PQ_GPU_MIRR] - s->mr; dpg = pf_ps[PQ_PTL_GPU] - s->pg; dtg = pf_ps[PQ_TRS_GPU] - s->tg; dsh = pf_ps[PQ_SHD_GPU] - s->sh;
    pf_gnw = dn;
    pf_mean[PQ_GPU_SPAN] = dn ? ds / dn : 0u; pf_mean[PQ_GPU_PERIOD] = dnp ? dp / dnp : 0u; pf_mean[PQ_OVL_GPU] = dno ? dg / dno : 0u;
    pf_mean[PQ_CULL_GPU] = dnc ? dcg / dnc : 0u; pf_mean[PQ_SEAM_GPU] = dns ? dsg / dns : 0u; pf_mean[PQ_GPU_MIRR] = dnm ? dmr / dnm : 0u;
    pf_mean[PQ_PTL_GPU] = dnp2 ? dpg / dnp2 : 0u; pf_mean[PQ_TRS_GPU] = dnt ? dtg / dnt : 0u; pf_mean[PQ_SHD_GPU] = dnsh ? dsh / dnsh : 0u;
    if (!dnc) { pf_us[PQ_CULL_GPU] = 0u; pf_r3_push(PQ_CULL_GPU, 0u); pf_r3_push(PQ_CULL_GPU, 0u); pf_r3_push(PQ_CULL_GPU, 0u); }
    if (!dns) { pf_us[PQ_SEAM_GPU] = 0u; pf_r3_push(PQ_SEAM_GPU, 0u); pf_r3_push(PQ_SEAM_GPU, 0u); pf_r3_push(PQ_SEAM_GPU, 0u); }
    for (i = 0; i < PF_GPH_N; i++) {
        u32 u = pf_gph_us[i], c = pf_gph_cpu[i];
        pf_wph_us[i] = dn ? (u < s->us[i] ? u : u - s->us[i]) / dn : 0u;
        pf_wph_cpu[i] = dn ? (c < s->cpu[i] ? c : c - s->cpu[i]) / dn : 0u;
        s->us[i] = u; s->cpu[i] = c;
    }
    s->nb = pf_pn[PQ_GPU_BUSY]; s->np = pf_pn[PQ_GPU_PERIOD]; s->no = pf_pn[PQ_OVL_GPU];
    s->span = pf_ps[PQ_GPU_SPAN]; s->per = pf_ps[PQ_GPU_PERIOD]; s->ovlg = pf_ps[PQ_OVL_GPU];
    s->ncg = pf_pn[PQ_CULL_GPU]; s->nsg = pf_pn[PQ_SEAM_GPU]; s->nmr = pf_pn[PQ_GPU_MIRR]; s->npg = pf_pn[PQ_PTL_GPU]; s->ntg = pf_pn[PQ_TRS_GPU]; s->nsh = pf_pn[PQ_SHD_GPU];
    s->cg = pf_ps[PQ_CULL_GPU]; s->sg = pf_ps[PQ_SEAM_GPU]; s->mr = pf_ps[PQ_GPU_MIRR]; s->pg = pf_ps[PQ_PTL_GPU]; s->tg = pf_ps[PQ_TRS_GPU]; s->sh = pf_ps[PQ_SHD_GPU];
}
/* 500 ms window closed (pf_frame_tick): publish its means / maxima */
PF_CO static void pf_window(void)
{
    u32 i, n = pf_wn;
    if (!n) return;
    for (i = 1; i < PF_WROWS; i++) {
        u32 m = pf_ws[i] / n, d = m > pf_mean[i] ? m - pf_mean[i] : pf_mean[i] - m;
        if (pf_win) pf_jit[i] = (u16)((s32)pf_jit[i] + ((s32)(d < 65535u ? d : 65535u) - (s32)pf_jit[i]) / 8);   /* window-to-window noise */
        pf_mean[i] = m; pf_max[i] = pf_wm[i];
    }
    pf_n = n;
    pf_gi_n = pf_gn;                                   /* the idle split and the busy estimate are per SAMPLE frame (the read-back), not per frame: their rows get the sample means */
    for (i = 0; i < 3u; i++) { pf_mean[PQ_GPU_STARVE + i] = pf_gn ? pf_gs[i] / pf_gn : 0u; pf_max[PQ_GPU_STARVE + i] = pf_gm[i]; }
    pf_gi_wk = pf_gwk; pf_mean[PQ_GPU_BUSY] = pf_gn ? pf_gb / pf_gn : 0u; pf_gpp = pf_gn ? pf_gp / pf_gn : 0u;
    pf_wsamples();                                    /* S5c: the other sample rows and the phase columns, the delta of their sums over this window */
    pf_win++;
    pf_clear();
}

/* Per-frame profiler tick (called from dbg_present_tick via pf_tick trampoline).
 * Measures frame_us / cpu_us / gpu_us / gw_us, closes pf_frame() and every 500 ms pf_window(),
 * and syncs manual ANISO filtering (always full manual quality, no automatic quality shedding). */
PF_CO void pf_frame_tick(void)
{
    u32 now = pf_now(), prev = pf_t, frame_tsc, frame_us, cap, waits, busy_tsc, cpu_us, gpu_us, gw_us, active;
#if defined(TELEM) || defined(PLAYTEST)
    pf_dev_fr = dev_frame();
#endif
    pf_t = now;
    if (!prev || !pf_tsc_us) return;
    frame_tsc = now - prev;
#if defined(TELEM) || defined(PLAYTEST)
    frame_tsc = frame_tsc > pf_dev_fr ? frame_tsc - pf_dev_fr : 1u;
#else
    {
        u32 ovl = g_ovl_fr;
        if (ovl > (frame_tsc >> 1)) ovl = frame_tsc >> 1;
        frame_tsc -= ovl;
    }
#endif
    frame_us = frame_tsc / pf_tsc_us;
    if (frame_us > 250000u) return;
    cap = set_fps ? 16667u : 33333u;
    pf_cap = cap;
    waits = g_wait_all - pf_wl;
    pf_wl = g_wait_all;
#if defined(TELEM) || defined(PLAYTEST)
    waits = waits >= pf_dev_fr ? waits - pf_dev_fr : 0u;
    pf_dev_fr = 0;
#endif
    busy_tsc = frame_tsc >= waits ? frame_tsc - waits : 0u;
    pf_wait = &g_wait_all;
    gpu_us = g_gpu_fr_us;
    g_gpu_fr_us = 0;
    gw_us = (g_gw_gpu - pf_gw_prev) / pf_tsc_us;
    pf_gw_prev = g_gw_gpu;
    cpu_us = busy_tsc / pf_tsc_us;
    active = g_loading_override ? 0u : 1u;
#ifdef TELEM
    telem_frame(frame_us, cpu_us, gw_us, gpu_us, cap, active);
#endif
    pf_frame(frame_us, cpu_us, gw_us, active);
#ifdef PLAYTEST
    pt_frame(frame_us, cpu_us, gpu_us);
#endif
    tfl_sync_rung((u8)(3u - (set_aniso & 3u)));
    if (!active) {
        pf_wt = pf_wfn = pf_wcpu = pf_wgw = pf_wgpu = pf_wgpun = 0;
    } else {
        pf_wt += frame_us; pf_wfn++; pf_wcpu += cpu_us; pf_wgw += gw_us;
        if (gpu_us) { pf_wgpu += gpu_us; pf_wgpun++; }
        if (pf_wt >= 500000u) {
            u32 gw_m = pf_wgw / pf_wfn;
            pf_window();
            pf_fr_us = pf_wt / pf_wfn;
            pf_cpu_us = pf_wcpu / pf_wfn;
            pf_gpu_us = pf_wgpun ? pf_wgpu / pf_wgpun : 0u;
            pf_slack_us = pf_sub_u32(pf_fr_us, pf_cpu_us + gw_m);
            {   /* #1286/#1341/#1374: real-time GPU cost meter for manual texture filtering */
                u32 tex_us = pf_wph_us[3] + pf_wph_us[4] + pf_wph_us[8] + pf_wph_us[12] + pf_wph_us[14];
                u32 q = tfl_cur_q8();
                u32 d = (q > 46u ? q - 46u : 0u) & (0u - (u32)(g_tfl_eff != 0u));
                pf_mean[PQ_TFILT_GPU] = (tex_us * d) >> 8;
            }
            pf_wt = pf_wfn = pf_wcpu = pf_wgw = pf_wgpu = pf_wgpun = 0;
#ifdef TELEM
            telem_window();
#endif
        }
    }
}

/* Per-frame stats-overlay tier sync (called from 41_clear.asm ab_hotkey without XMM save). */
__attribute__((target("no-sse,no-mmx"), noinline, optimize("Os"))) void pf_stats_tier(void)
{
    pf_ov_sync();
    if (!set_pstats) {
        xs_cull = 0u;
        xs_upsc = 0u;
        occ_rec_on = 0u;
#if defined(TELEM) || defined(PLAYTEST)
        {
            void *p = __atomic_exchange_n(&occ_rec, (struct orec *)0, __ATOMIC_RELAXED);
            if (p) dv_pool_free(p, OREC_N * (u32)sizeof(struct orec));
        }
#endif
    }
    g_gmark = 1u;
    g_gm_cheap = g_gm_cheap_set;
    g_gm_sel = (set_pstats || g_gm_cheap || !(++g_gm_samp & 7u)) ? 0u : 7u;
}

/* wide text helpers of the stats text (src/pf_ov.c: the whole overlay formatter, #349): EDI-style, the caller keeps the end pointer */
static u16 *pf_put(u16 *d, const char *s) { while (*s) *d++ = (u16)(u8)*s++; return d; }
static u16 *pf_ms(u16 *d, u32 us)
{
    u32 t = (us + 50u) / 100u, q = t / 10u;
    char b[12]; int n = 0;
    do { b[n++] = (char)('0' + q % 10u); q /= 10u; } while (q && n < 10);
    while (n) *d++ = (u16)b[--n];
    *d++ = '.'; *d++ = (u16)('0' + t % 10u);
    return d;
}

/* #477 Phase B2b: narrowed wait ingestion and zero-alloc intra-frame consumer
 * ring buffers (backbone.md S3.3). pf_wait_cyc[] wraps modulo 2^32 (delta-readable
 * like pf_ps[]) and pf_wait_drain_us() drains + converts on the single pf_tsc_us
 * time base (D-arch-94); invalid kinds or samples fail closed (S5). */
#define PF_LIFE_RING_N  16u
#define PF_STALL_RING_N 16u
_Static_assert((PF_LIFE_RING_N & (PF_LIFE_RING_N - 1u)) == 0u, "pf.c: PF_LIFE_RING_N power of 2");
_Static_assert((PF_STALL_RING_N & (PF_STALL_RING_N - 1u)) == 0u, "pf.c: PF_STALL_RING_N power of 2");

u32 pf_wait_cyc[PF_WAIT_LOCK + 1u] __attribute__((aligned(4)));
pf_lifetime_sample_t pf_life_ring[PF_LIFE_RING_N] __attribute__((aligned(4)));
pf_pass_stall_t pf_stall_ring[PF_STALL_RING_N] __attribute__((aligned(4)));
pf_intra_t pf_intra_state __attribute__((aligned(4)));
u32 pf_frame_t0;
u8 pf_life_head, pf_stall_head;
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")

/* #1411: Bind Ring-0 OXOS kern_prof pointer once at boot (100% branchless, NULL-safe
 * and backwards-compatible with older Ordinal 453 kernels lacking the kern_prof tail). */
PF_CO void pf_kern_boot_attach(const oxos_mm_v2_api_t *api)
{
    uintptr_t ap = (uintptr_t)api;
    const oxos_mm_v2_api_t *sa = (const oxos_mm_v2_api_t *)pf_k_sel_ptr(ap, (uintptr_t)&k_pf_mm_zero, ap != 0u);
    u32 has_tail = (u32)(ap != 0u)
                 & (u32)(sa->abi_ver >= 2u)
                 & (u32)(sa->struct_size >= (u32)(offsetof(oxos_mm_v2_api_t, kern_prof) + sizeof(sa->kern_prof)));
    const oxos_mm_v2_api_t *ta = (const oxos_mm_v2_api_t *)pf_k_sel_ptr(ap, (uintptr_t)&k_pf_mm_zero, (uintptr_t)has_tail);
    const oxos_kern_prof_t *kp = ta->kern_prof;
    pf_kp_ptr = (const oxos_kern_prof_t *)pf_k_sel_ptr((uintptr_t)kp, (uintptr_t)&k_pf_kp_zero, (uintptr_t)(kp != 0));
    pf_kp_prev = *pf_kp_ptr;
}

/* #1411: Per-frame Ring-0 counter delta consumer (100% branchless, 0 __udivdi3, 0 SSE2). */
PF_CO void pf_kern_frame_delta(const oxos_kern_prof_t *kp, oxos_kern_prof_t *prev,
                               u32 tsc_per_us, pf_kern_delta_t *out)
{
    pf_kern_frame_delta_core(kp, prev, tsc_per_us, out);
}

/* #1390: Snapshot live intra-frame elapsed CPU cursor + exact N-1 pass breakdown + N+1 lead. */
PF_CO void pf_intra_snap(pf_intra_t *out)
{
    u32 el = pf_frame_t0 ? pf_to_us(pf_now() - pf_frame_t0) : 0u;
    pf_intra_state.elapsed_cpu_us = el;
    *out = pf_intra_state;
}

/* #1390: Latch exact N-1 per-pass CPU/GPU timings at frame close and reset frame_t0 cursor. */
PF_CO static void pf_intra_close(void)
{
    pf_intra_t snap;
    u32 now;
    pf_intra_snap(&snap);
    now = pf_now();
    pf_intra_state.frame_id++;
    pf_intra_state.n1_cpu_total_us = pf_us[PQ_FRAME_CPU];
    pf_intra_state.n1_gpu_total_us = pf_us[PQ_GPU_BUSY]; /* #1390: live per-sample GPU busy us */
    pf_intra_state.n1_tick_us      = pf_us[PQ_TICK];
    pf_intra_state.n1_cull_us      = pf_us[PQ_CULL];
    pf_intra_state.n1_obj_us       = pf_us[PQ_OBJ];
    pf_intra_state.n1_bsp_us       = pf_us[PQ_REST];
    pf_intra_state.n1_lgt_us       = pf_us[PQ_LCLIP];
    pf_intra_state.n1_seam_us      = pf_us[PQ_SEAM];
    pf_intra_state.n1_fx_us        = pf_us[PQ_FXF];
    pf_intra_state.n1_ai_us        = pf_us[PQ_AI];
    pf_intra_state.n1_cull_gpu_us  = pf_us[PQ_CULL_GPU];
    pf_intra_state.n1_seam_gpu_us  = pf_us[PQ_SEAM_GPU];
    pf_intra_state.n1_ptl_gpu_us   = pf_us[PQ_PTL_GPU];
    pf_intra_state.n1_trs_gpu_us   = pf_us[PQ_TRS_GPU];
    pf_intra_state.n1_mirr_gpu_us  = pf_us[PQ_GPU_MIRR];
    pf_intra_state.n1_gpu_end_tsc  = now;
    pf_frame_t0                    = now;
    pf_intra_state.frame_t0_tsc    = now;
}

/* #1390: Record Queue N+1 CPU submit timestamp and signed submit lead (us). */
PF_CO void pf_intra_mark_submit(u32 gpu_n1_end_us, u32 q_n1_preempt_us)
{
    u32 now = pf_now();
    u32 cpu_sub_us = pf_to_us(now - pf_frame_t0);
    pf_intra_state.n1_submit_tsc    = now;
    pf_intra_state.q_n1_preempt_us  = q_n1_preempt_us;
    pf_intra_state.n_plus_1_lead_us = pf_calc_n1_lead(gpu_n1_end_us, cpu_sub_us, q_n1_preempt_us);
}

PF_CO void pf_wait_add(u8 kind, u32 cycles)
{
    if (kind == (u8)PF_WAIT_NONE || kind > (u8)PF_WAIT_LOCK) return;
    pf_wait_cyc[kind] += cycles;
}

PF_CO u32 pf_wait_drain_us(u8 kind)
{
    u32 cyc, d;
    if (kind == (u8)PF_WAIT_NONE || kind > (u8)PF_WAIT_LOCK) return 0u;
    cyc = pf_wait_cyc[kind];
    pf_wait_cyc[kind] = 0u;
    d = pf_tsc_us;
    return d ? cyc / d : 0u;
}

PF_CO u32 pf_life_record(const pf_lifetime_sample_t *s)
{
    if (!pf_lifetime_sample_valid(s) || s->reserved != 0u) return 0u;
    pf_life_ring[pf_life_head & (PF_LIFE_RING_N - 1u)] = *s;
    pf_life_head = (u8)((pf_life_head + 1u) & (PF_LIFE_RING_N - 1u));
    return 1u;
}

PF_CO u32 pf_stall_record(const pf_pass_stall_t *s)
{
    if (!pf_pass_stall_valid(s) || s->reserved != 0u) return 0u;
    pf_stall_ring[pf_stall_head & (PF_STALL_RING_N - 1u)] = *s;
    pf_stall_head = (u8)((pf_stall_head + 1u) & (PF_STALL_RING_N - 1u));
    return 1u;
}

/* #1206 Slice 5: rolling 3-frame median per profiler quantity (us, no division on 3 samples). */
PF_CO void pf_r3_push(u32 q, u32 us)
{
    u32 a, b, c;
    u8 idx, n;
    if (!q || q >= (u32)PQ_LIVE) return;
    idx = pf_r3_i[q];
    pf_r3[q][idx] = us;
    pf_r3_i[q] = (u8)(idx == 2u ? 0u : idx + 1u);
    n = pf_r3_n[q];
    if (n < 3u) { n++; pf_r3_n[q] = n; }
    if (n == 1u) { pf_med3[q] = us; return; }
    if (n == 2u) { a = pf_r3[q][0]; b = pf_r3[q][1]; pf_med3[q] = (a >> 1) + (b >> 1) + ((a & b) & 1u); return; }
    a = pf_r3[q][0]; b = pf_r3[q][1]; c = pf_r3[q][2];
    if (a > b) { u32 t = a; a = b; b = t; }
    if (b > c) { b = c; if (a > b) b = a; }
    pf_med3[q] = b;
}
#pragma GCC pop_options
