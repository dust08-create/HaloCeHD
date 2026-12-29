/* pf_q.h - the registry of measured quantities (#317, #326, #327; docs/modules/profiling.md). One row per quantity:
 *   X(id, tier, kind, parent, lever)
 *   id      the name a site passes to a PF_ macro (PF_SPAN(CULL)); the enumerator is PQ_<id>, its tier PQT_<id>, kind PQK_<id>, parent PQP_<id>, lever PQL_<id>
 *   tier    REL (every flavour) | PLAY (playtest and up) | DEV (the dev flavour) | DET (a dev build made with --det-ctr only: sub-timers inside the hot loops, #779); measured when the build level is at or above it
 *   kind    SPAN (cycles of a code span) | COUNT (events only) | GAUGE (a level read, not a time) | PMC (a P6 counter pair) | IDX (an indexed family that keeps its
 *           own enum until its slice: the #315 regions, the #291 scopes, CV_*, I3_*, GPU phases)
 *   parent  the quantity this one is a part of (its time is inside the parent's), or NONE
 *   lever   the governor lever (lr_tab id, src/gov.c) this quantity is the meter of, or NONE
 * IDS ARE DENSE PER FLAVOUR: the rows of a tier above the build level take no id (PQ_<id> = PQ_NONE = 0: a site of it is a constant-false branch that is never indexed), the
 * others are numbered 1, 2, 3 ... in the ORDER OF THIS LIST (the preprocessor counts: __COUNTER__). So the stores (pf_cyc, pf_us, ...) are as long as the flavour needs, and
 * the order of the list is the order of the arrays: the frame block below keeps the legacy bucket order of every flavour (the PC readers take the arrays from the id of TICK;
 * the fa_* aliases are gone, S5b #350). An id is therefore NOT the same in two flavours; never store one (lr_tab does: it is const data of the flavour).
 * PQ_LIVE is the marker row: the rows ABOVE it have a writer (a slice moves the marker below the rows it brings to life); the stores are PQ_LIVE long and a site of a row
 * below the marker is a compile error (PF_CHK in pf.h), so no site can write outside the stores.
 * D-arch-93 q4: the GEAA record path REC counts in the GEAA and SPATH lever meters (it moves out of REST). D-arch-93 q3: CULL_RECT is a sampled LEAF in release.
 * Pre-registered from the 12-04 design and today's meters (fa.c buckets, gov_meter, seam_*, s291, i303, t0d); a quantity the first slice that writes it finds
 * missing is added here by that slice with its D-ID on the PR (the registry only grows). Host-readable: define PF_Q_NAMES before including to get pf_qname[]. */
#ifndef H720_PF_Q_H
#define H720_PF_Q_H

#define PFK_SPAN  0
#define PFK_COUNT 1
#define PFK_GAUGE 2
#define PFK_PMC   3
#define PFK_IDX   4
/* levers: lr_tab order of src/gov.c (LR_LTRI .. LR_TFILT), PL_NONE = none */
enum { PL_NONE, PL_LTRI, PL_RAD, PL_DEC, PL_RES, PL_ODT, PL_GEAA, PL_IP, PL_PTL, PL_TL, PL_AI, PL_SPATH, PL_OPATH, PL_TFILT, PL_N };

#define PF_Q_LIST(X) \
    /* ---- the FRAME block (S1, src/pf.c), in the legacy fa_* bucket order: TICK .. OBSV are the thunk sites, CULL .. REST the derived buckets; FRAME_CPU = cpu_us ---- */ \
    X(FRAME_CPU, REL,  SPAN,  NONE,      NONE) \
    X(FRAME_WALL, REL, SPAN,  NONE,      NONE) \
    X(GPU_WAITED, REL, SPAN,  FRAME_WALL, NONE)  /* the CPU's wait on the GPU (fa_wait / gw; not the GPU_WAIT site macro of pf.h) */ \
    X(TICK,      REL,  SPAN,  FRAME_CPU, NONE) \
    X(AI,        REL,  SPAN,  TICK,      AI) \
    X(OBJ,       REL,  SPAN,  TICK,      TL) \
    X(FXF,       REL,  SPAN,  FRAME_CPU, PTL) \
    X(SEAM,      REL,  SPAN,  FRAME_CPU, GEAA) \
    X(C87,       DEV,  SPAN,  TICK,      NONE) \
    X(OFL,       DEV,  SPAN,  TICK,      NONE) \
    X(TMR,       DEV,  SPAN,  TICK,      NONE) \
    X(PLYB,      DEV,  SPAN,  TICK,      NONE) \
    X(FXT,       DEV,  SPAN,  TICK,      NONE) \
    X(PCTL,      DEV,  SPAN,  TICK,      NONE) \
    X(FP,        DEV,  SPAN,  TICK,      NONE) \
    X(ENG,       DEV,  SPAN,  TICK,      NONE) \
    X(HS,        DEV,  SPAN,  TICK,      NONE) \
    X(OLST,      DEV,  SPAN,  TICK,      NONE) \
    X(PLYA,      DEV,  SPAN,  TICK,      NONE) \
    X(HUD,       DEV,  SPAN,  TICK,      NONE) \
    X(OTYP,      DEV,  SPAN,  OBJ,       NONE) \
    X(SND,       DEV,  SPAN,  REST,      NONE) \
    X(NETG,      DEV,  SPAN,  REST,      NONE) \
    X(NETF,      DEV,  SPAN,  REST,      NONE) \
    X(DIR,       DEV,  SPAN,  REST,      NONE) \
    X(OBSV,      DEV,  SPAN,  REST,      NONE) \
    X(CULL,      REL,  SPAN,  FRAME_CPU, OPATH) \
    X(IP,        REL,  SPAN,  FRAME_CPU, IP) \
    X(GOV,       REL,  SPAN,  FRAME_CPU, NONE) \
    X(LCLIP,     REL,  SPAN,  REST,      LTRI) \
    X(REST,      REL,  SPAN,  FRAME_CPU, NONE) \
    X(GEAA_REC,  REL,  SPAN,  SEAM,      GEAA)   /* the SEAM model RECORD path (#341 S3, D-arch-93 q4): sem_record at render time (a sampled LEAF, 1 call in 8 in every flavour; pf_cyc covers the timed calls, pf_rec_cyc scales) + the contrast poll (GEAA_CTR); it is INSIDE the SEAM value, so the GEAA and SPATH lever meters count it and REST shrinks by it */ \
    X(DEV_OVH,   DEV,  SPAN,  NONE,      NONE)   /* the dev ledger (dev_total / dev_overhead_us), NOT in cpu_us */ \
    X(TOTH,      DEV,  SPAN,  TICK,      NONE)   /* TICK minus its fine sites */ \
    X(PFOVH,     DEV,  SPAN,  NONE,      NONE)   /* Q_PFOVH: the cost of the meters themselves, in dev (stamps x the cost of one); release budget <= 50 us per frame (design 12-04) */ \
    /* culler (S2, #339): the one CPU value behind the old occ_st.cyc_r + cyc_t, gov_meter[0], fa CULL, cv0 V_MTR, t0d M_MTR / M_GOV and the stats MTR line.
     * CULL = the culler's spans (PF_T0 / PF_T1 / PF_ADD, release) + CULL_RECT scaled by its sampling (pf_cull_cyc); the rows below it are inside it */ \
    X(CULL_RECT, REL,  SPAN,  CULL,      OPATH)  /* obj_rect0: a sampled LEAF (1 call in 8, exact counts; pf_cyc covers the timed calls, the reader scales) */ \
    X(CULL_TRI,  DET,  SPAN,  CULL,      NONE)   /* tri_hidden: the level triangles' test (DET: only a --det-ctr build; two stamps per triangle) */ \
    X(CULL_RAS,  DET,  SPAN,  CULL,      NONE)   /* the raster of the BSP occluder draw (ex occ_rast_cyc) */ \
    X(CULL_HYB,  REL,  SPAN,  CULL,      NONE)   /* #1206 Slice A: hybrid GPU path submit + readback CPU (occ_hyb.c, all flavours); sibling of CULL spans */ \
    X(GEAA_CTR,  REL,  SPAN,  GEAA_REC,  NONE)   /* GEAA (#341 S3): the frame-contrast read (sc_poll), booked exactly (once per frame), inside REC. The one SEAM value = the hook (thunk, net of waits) + REC */ \
    /* the stats PAGE quantities (S5b, #350 of #342; D-arch-112: timings and event counts only). Per-frame rows (PACE_WAIT, OVL_CPU: the asm hooks add CYCLES to pf_cyc, TEAR: events to pf_cnt)
     * are closed by pf_frame into pf_us and into the page's period sum pf_ps (the page reads that sum, the formatter clears it); sample rows (the GPU read-back, frame-2) are added by gpu_frame
     * into pf_ps / pf_pn (us sums / samples) and the phases into the IDX arrays pf_gph_us / pf_gph_cpu; MK and UPSC hold the last sample in pf_us */ \
    X(PACE_WAIT, REL,  SPAN,  NONE,      NONE)   /* the present limiter / pacing wait (Halo's 0xBB060 and Sleep; PACE on the page), cycles in pf_cyc from the asm hooks; a wait, not in cpu_us */ \
    X(VBL_WAIT,  REL,  SPAN,  NONE,      NONE)   /* the vertical-blank wait (47_waits_limiter.asm; the old page's VSYNC, g_ld_vbl), cycles in pf_cyc from the asm hook (S5c, #351) */ \
    X(FLARE_WAIT, REL, SPAN,  NONE,      NONE)   /* #1225: Halo's lens-flare visibility-result spin 0x63460 (ld_flare -> WL_FLARE; also booked in GPU_WAITED) */ \
    X(TEAR,      REL,  COUNT, NONE,      NONE)   /* late frames flipped at once (the flip-mode tear path), events: pf_cnt from the asm, pf_us per frame, pf_ps per period */ \
    X(OVL_CPU,   REL,  SPAN,  NONE,      NONE)   /* the overlay's own draw CPU (net of waits), cycles in pf_cyc from present_hook; the governor excludes it from the frame (g_ovl_fr) */ \
    X(UPSC,      REL,  SPAN,  NONE,      NONE)   /* the dynamic-resolution upscale's CPU (net of waits), us: the last sample in pf_us (a held sample, no reader yet; the page shows the window mean of the GPU_PHASE cpu column pf_wph_cpu[UPSC]) */ \
    X(MK,        REL,  SPAN,  NONE,      NONE)   /* the GPU markers' own CPU, us of the last frame (pf_us, written by gpu_frame) */ \
    X(OVL_FMT,   DEV,  SPAN,  NONE,      NONE)   /* the overlay's TEXT build (pf_ov_build, once a second), us of the last build: pf_us (dev only; on the dev detail line of the page) */ \
    /* #1206 Slice 4 (D-arch-134, backbone.md S3.3): single-writer REL cache miss/rebuild sub-meters (~0 cyc on hits) driving governor us/KB elastic priority */ \
    X(CULL_SC_MISS,  REL, SPAN, CULL,    NONE)   /* occ_scenery.c: scenery build + LRU compaction miss cost */ \
    X(CULL_RBC_MISS, REL, SPAN, CULL,    NONE)   /* occ_level.c: range/chunk AABB miss build cost */ \
    X(CULL_PC_MISS,  REL, SPAN, CULL,    NONE)   /* occ_objects.c: part-sphere cache miss build cost */ \
    X(CULL_PBJ_MISS, REL, SPAN, CULL,    NONE)   /* occ_pbj.c: push-buffer index copy miss record cost */ \
    /* #1411: Ring-0 OXOS kernel overhead & XCRSWAP CPU buckets (read from Ordinal 453 kern_prof, disjoint from Halo CPU scopes) */ \
    X(KERN_MM,       REL, SPAN, FRAME_CPU, NONE) /* Ring-0 direct reclaim (mm_reclaim_tsc) */ \
    X(KERN_ZRAM,     REL, SPAN, FRAME_CPU, NONE) /* Ring-0 XCRSWAP WKdm-P3 compress+decompress (zram_comp_tsc + zram_decomp_tsc) */ \
    X(KERN_IRQ,      REL, SPAN, FRAME_CPU, NONE) /* Ring-0 hardware ISR overhead (irq_tsc; subtracted from Halo REST to avoid double-counting) */ \
    /* the SAMPLE rows (frame-2 read-back, one per gpu_frame sample, not per frame). The per-frame window loop of pf_frame / pf_window ends BELOW GPU_BUSY (PF_WROWS = PQ_GPU_BUSY): they have
     * no per-frame sum, maximum or jitter (S5c: a held sample is not a rate; the jitter of a mixed sample / window mean was never read). pf_window publishes their SAMPLE means over the window
     * (the delta of the sums gpu_frame adds in pf_ps / pf_pn / pf_gph_*, so no reader clears them) in pf_mean and pf_wph_us / pf_wph_cpu, and the sample count in pf_gnw ('-' on the page when
     * none). Keep this block LAST above the marker. */ \
    X(GPU_BUSY,  REL,  SPAN,  NONE,      RES)    /* the GPU busy ESTIMATE (gov_gpu_busy_last, the span if none), us per sample: page sum pf_ps / pf_pn, window mean pf_mean */ \
    X(GPU_STARVE, REL, SPAN,  NONE,      NONE)   /* GPU idle by cause (gov.c gb_step, per sample frame, us): STARVE / PACE / FLIP are contiguous (pf_window publishes their sample means in pf_mean) */ \
    X(GPU_PACE,  REL,  SPAN,  NONE,      NONE) \
    X(GPU_FLIP,  REL,  SPAN,  NONE,      NONE) \
    X(GPU_PHASE, REL,  IDX,   NONE,      NONE)   /* the GM_* phases (+ UPSC / IDLE / CULL columns): the period sums pf_gph_us (GPU us) and pf_gph_cpu (CPU us), GPU_PHASE_N slots each; window means pf_wph_us / pf_wph_cpu */ \
    X(GPU_SPAN,  REL,  SPAN,  NONE,      NONE)   /* the measured GPU span (window begin -> Present), us per sample: page sum pf_ps (counted by pf_pn[GPU_BUSY]), window mean pf_mean */ \
    X(GPU_PERIOD, REL, SPAN,  NONE,      NONE)   /* the GPU frame period (Present -> Present), us: page sum pf_ps / pf_pn[GPU_PERIOD], window mean pf_mean */ \
    X(OVL_GPU,   REL,  SPAN,  NONE,      NONE)   /* the overlay's own GPU time, us per sample: pf_ps / pf_pn, window mean pf_mean */ \
    X(CULL_GPU,  REL,  SPAN,  NONE,      OPATH)  /* #1206 Slice 5: GPU occlusion depth pass span (GSPAN_G12(1), frame-2 readback), us per sample */ \
    X(SEAM_GPU,  REL,  SPAN,  NONE,      GEAA)   /* #1206 Slice 5: GEAA GPU pass span (GSPAN_AA1(4), frame-2 readback), us per sample */ \
    X(GPU_MIRR,  REL,  SPAN,  NONE,      NONE)   /* #1225: pre-window GPU time (planar mirror reflection / secondary window), us per sample */ \
    X(PTL_GPU,   REL,  SPAN,  NONE,      PTL)    /* #1286 S2: isolated GPU particle pass span (GSPAN_G12(2), frame-2 readback), us per sample */ \
    X(TRS_GPU,   REL,  SPAN,  NONE,      NONE)   /* #1298 S1: isolated GPU sorted transparent geometry (0x5E270 pre+post water via GSPAN_G12(3)+GSPAN_G12(4)) */ \
    X(TFILT_GPU, REL,  SPAN,  NONE,      TFILT)  /* #1286: calibrated real-time GPU texture-filtering overhead (derived from textured phases + rung factor) */ \
    /* ---- the marker: the rows above have a writer ---- */ \
    X(LIVE,      REL,  COUNT, NONE,      NONE) \
    X(CULL_CAT,  DEV,  IDX,   CULL,      NONE)   /* the CV_* categories of occ.c (22 + reserved): still cv0.c's exclusive scopes (S6) */ \
    X(CULL_GPUW, DEV,  SPAN,  CULL,      NONE)   /* the culler's GPU wait (cull_time[1]), inside its wall: still cv0.c (S6) */ \
    /* GEAA (S3, #341): ONE clock: PQ_SEAM = the hook's thunk (net of waits) + REC; the old pair (the fa.c stub vs seam.c c0) and sem_rec_cycles are gone; seam_cpu / seam_rbk / rk_cy / seh_* stay the DEV split of the hook's parts (wall with the wait split).
     * GEAA_CPU / GEAA_PATH stay reserved (no writer): the S-CPU -> S-HYB path split of SEAM, when the hybrid path has its own span */ \
    X(GEAA_CPU,  REL,  SPAN,  SEAM,      GEAA) \
    X(GEAA_PATH, REL,  SPAN,  SEAM,      SPATH)  /* the S-CPU -> S-HYB path cost */ \
    X(GEAA_GATH, DEV,  SPAN,  GEAA_CPU,  NONE) \
    X(GEAA_SEL,  DEV,  SPAN,  GEAA_CPU,  NONE) \
    X(GEAA_MODL, DEV,  SPAN,  GEAA_CPU,  NONE) \
    X(GEAA_CONT, DEV,  SPAN,  GEAA_CPU,  NONE) \
    X(GEAA_HOUS, DEV,  SPAN,  GEAA_CPU,  NONE) \
    X(GEAA_BUS,  DEV,  SPAN,  GEAA_CPU,  NONE)   /* sem_buildus */ \
    /* GPU timestamp slots (t0d.c); the GPU idle / busy / phase rows moved above the marker (S5b) */ \
    X(GPU_T0D,   DEV,  IDX,   NONE,      NONE)   /* the GPU timestamp slots (t0d.c) */ \
    /* governor and pacing: plain clocks use pf_now() and are exempt from the meter check (D-arch-93 q5) */ \
    X(GOV_FRAME, REL,  SPAN,  GOV,       NONE) \
    /* P6 counters: one owner (S4) for telem_pmc_init, sem_pmframe, i303_pmc1 */ \
    X(PMC0,      DEV,  PMC,   NONE,      NONE) \
    X(PMC1,      DEV,  PMC,   NONE,      NONE) \
    /* study scopes (S6): the families keep their own enum until then */ \
    X(S291_SC,   DEV,  IDX,   NONE,      NONE)   /* #291 node-matrix scopes */ \
    X(S291_CNT,  DEV,  IDX,   NONE,      NONE)   /* #291 node-matrix counts */ \
    X(I303_STG,  DEV,  IDX,   NONE,      NONE)   /* #303 I3_* stage laps */ \
    X(PSUB,      DEV,  IDX,   NONE,      NONE)   /* psub.c histogram */ \
    X(PROF_SAMP, DEV,  IDX,   NONE,      NONE)   /* the sampling profiler (pf_samp.c, ex dev/prof.c) */ \
    X(DISK_SIM,  DEV,  IDX,   NONE,      NONE)

/* tier -> id: the next number of the count, or 0 (off) */
enum { PF_C0 = __COUNTER__ };
#define PFA_REL   (__COUNTER__ - PF_C0)
#if PF_LEVEL >= PFT_PLAY
#define PFA_PLAY  (__COUNTER__ - PF_C0)
#else
#define PFA_PLAY  0
#endif
#if PF_LEVEL >= PFT_DEV
#define PFA_DEV   (__COUNTER__ - PF_C0)
#else
#define PFA_DEV   0
#endif
#if PF_LEVEL >= PFT_DET
#define PFA_DET   (__COUNTER__ - PF_C0)
#else
#define PFA_DET   0
#endif
#define PF_QE_(id, tier, kind, parent, lever) PQ_##id = PFA_##tier,
#define PF_QT_(id, tier, kind, parent, lever) PQT_##id = PFT_##tier,
#define PF_QK_(id, tier, kind, parent, lever) PQK_##id = PFK_##kind,
#define PF_QP_(id, tier, kind, parent, lever) PQP_##id = PQ_##parent,
#define PF_QL_(id, tier, kind, parent, lever) PQL_##id = PL_##lever,
enum { PQ_NONE, PF_Q_LIST(PF_QE_) PQ_NA = __COUNTER__ - PF_C0 };   /* PQ_NA: ids 1 .. PQ_NA - 1 are the quantities of THIS flavour */
enum { PF_Q_LIST(PF_QT_) PQT_NONE = PFT_REL };
enum { PF_Q_LIST(PF_QK_) PQK_NONE = PFK_COUNT };
enum { PF_Q_LIST(PF_QP_) PQP_NONE = 0 };
enum { PF_Q_LIST(PF_QL_) PQL_NONE = PL_NONE };
_Static_assert(PQ_NA <= 255, "pf_q.h: a quantity id must fit a byte");

#ifdef PF_Q_NAMES
#define PF_QN_(id, tier, kind, parent, lever) #id,
static const char *const pf_qname[] = { "NONE", PF_Q_LIST(PF_QN_) };   /* by ROW (the order of the list), not by flavour id */
#endif

#endif
