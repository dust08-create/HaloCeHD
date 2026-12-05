/* pf_q.h - the registry of measured quantities (#317, #326; docs/modules/profiling.md). One row per quantity, written once here and never again by a later slice:
 *   X(id, tier, kind, parent, lever)
 *   id      the name a site passes to a PF_ macro (PF_SPAN(CULL)); the enumerator is PQ_<id>, its tier PQT_<id>, kind PQK_<id>, parent PQP_<id>, lever PQL_<id>
 *   tier    REL (every flavour) | PLAY (playtest and up) | DEV (telem, ptagent, study) | STUDY (study only); measured when the build level is at or above it
 *   kind    SPAN (cycles of a code span) | COUNT (events only) | GAUGE (a level read, not a time) | PMC (a P6 counter pair) | IDX (an indexed family that keeps its
 *           own enum until its slice: the #315 regions, the #291 scopes, CV_*, I3_*, GPU phases)
 *   parent  the quantity this one is a part of (its time is inside the parent's), or NONE
 *   lever   the governor lever (lr_tab id, src/gov.c) this quantity is the meter of, or NONE
 * D-arch-93 q4: the GEAA record path REC counts in the GEAA and SPATH lever meters (it moves out of REST). D-arch-93 q3: CULL_RECT is a sampled LEAF in release.
 * Pre-registered from the 12-04 design and today's meters (fa.c buckets, gov_meter, seam_*, hl315, s291, i303, t0d); a quantity the first slice that writes it finds
 * missing is added here by that slice with its D-ID on the PR (the registry only grows). Host-readable: define PF_Q_NAMES before including to get pf_qname[]. */
#ifndef H720_PF_Q_H
#define H720_PF_Q_H

#define PFK_SPAN  0
#define PFK_COUNT 1
#define PFK_GAUGE 2
#define PFK_PMC   3
#define PFK_IDX   4
/* levers: lr_tab order of src/gov.c (LR_LTRI .. LR_OPATH), PL_NONE = none */
enum { PL_NONE, PL_LTRI, PL_RAD, PL_DEC, PL_RES, PL_ODT, PL_GEAA, PL_IP, PL_PTL, PL_TL, PL_AI, PL_SPATH, PL_OPATH, PL_N };

#define PF_Q_LIST(X) \
    /* frame: one value per bucket of fa.c; FRAME_CPU = cpu_us, the sum of the buckets below it */ \
    X(FRAME_CPU, REL,  SPAN,  NONE,      NONE) \
    X(FRAME_WALL, REL, SPAN,  NONE,      NONE) \
    X(TICK,      REL,  SPAN,  FRAME_CPU, NONE) \
    X(AI,        REL,  SPAN,  TICK,      AI) \
    X(OBJ,       REL,  SPAN,  TICK,      TL) \
    X(FXF,       REL,  SPAN,  FRAME_CPU, PTL) \
    X(SEAM,      REL,  SPAN,  FRAME_CPU, GEAA) \
    X(CULL,      REL,  SPAN,  FRAME_CPU, OPATH) \
    X(IP,        REL,  SPAN,  FRAME_CPU, IP) \
    X(GOV,       REL,  SPAN,  FRAME_CPU, NONE) \
    X(LCLIP,     REL,  SPAN,  REST,      LTRI) \
    X(REST,      REL,  SPAN,  FRAME_CPU, NONE) \
    X(SND,       DEV,  SPAN,  REST,      NONE) \
    X(NETG,      DEV,  SPAN,  REST,      NONE) \
    X(NETF,      DEV,  SPAN,  REST,      NONE) \
    X(DIR,       DEV,  SPAN,  REST,      NONE) \
    X(OBSV,      DEV,  SPAN,  REST,      NONE) \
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
    X(TOTH,      DEV,  SPAN,  TICK,      NONE) \
    /* culler (S2): the one CPU value behind occ_st.cyc_r + cyc_t, gov_meter[0], fa CULL, cv0 V_MTR, t0d M_MTR / M_GOV and the stats MTR line */ \
    X(CULL_RECT, REL,  SPAN,  CULL,      OPATH)  /* obj_rect0: a sampled LEAF (1 call in 8, exact counts) */ \
    X(CULL_TRI,  DEV,  SPAN,  CULL,      NONE) \
    X(CULL_RAS,  DEV,  SPAN,  CULL,      NONE) \
    X(CULL_CAT,  DEV,  IDX,   CULL,      NONE)   /* the CV_* categories of occ.c (22 + reserved) */ \
    X(CULL_HYB,  DEV,  SPAN,  CULL,      NONE) \
    X(CULL_GPUW, DEV,  SPAN,  CULL,      NONE)   /* the culler's GPU wait (cull_time[1]), inside its wall */ \
    /* GEAA (S3): seam_cpu / seam_rbk / SBS_CY* / rk_cy / sem_rec_cycles / seh_*; both clocks of today (fa.c FA_SEAM stub, seam.c c0) become one */ \
    X(GEAA_CPU,  REL,  SPAN,  SEAM,      GEAA) \
    X(GEAA_REC,  REL,  SPAN,  SEAM,      GEAA)   /* sem_rec_cycles (SREC): counts in the GEAA and SPATH lever meters (D-arch-93 q4) */ \
    X(GEAA_PATH, REL,  SPAN,  SEAM,      SPATH)  /* the S-CPU -> S-HYB path cost */ \
    X(GEAA_GATH, DEV,  SPAN,  GEAA_CPU,  NONE) \
    X(GEAA_SEL,  DEV,  SPAN,  GEAA_CPU,  NONE) \
    X(GEAA_MODL, DEV,  SPAN,  GEAA_CPU,  NONE) \
    X(GEAA_CONT, DEV,  SPAN,  GEAA_CPU,  NONE) \
    X(GEAA_HOUS, DEV,  SPAN,  GEAA_CPU,  NONE) \
    X(GEAA_BUS,  DEV,  SPAN,  GEAA_CPU,  NONE)   /* sem_buildus */ \
    /* GPU idle and wait by cause (gov.c gb_step, 40_gpu_timing, 47_waits_limiter, 49_gpu_markers) */ \
    X(GPU_BUSY,  REL,  SPAN,  NONE,      RES) \
    X(GPU_STARVE, REL, SPAN,  NONE,      NONE) \
    X(GPU_PACE,  REL,  SPAN,  NONE,      NONE) \
    X(GPU_FLIP,  REL,  SPAN,  NONE,      NONE) \
    X(GPU_WAIT,  REL,  SPAN,  FRAME_CPU, NONE)   /* the CPU's wait on the GPU (fa_wait / gw) */ \
    X(GPU_PHASE, REL,  IDX,   NONE,      NONE)   /* the GM_* phases */ \
    X(GPU_T0D,   DEV,  IDX,   NONE,      NONE)   /* the GPU timestamp slots (t0d.c) */ \
    /* governor and pacing: plain clocks use pf_now() and are exempt from the meter check (D-arch-93 q5) */ \
    X(GOV_FRAME, REL,  SPAN,  GOV,       NONE) \
    X(PACE_WAIT, REL,  SPAN,  NONE,      NONE)   /* the present limiter / pacing wait */ \
    /* overhead of the measurement itself */ \
    X(PFOVH,     DEV,  SPAN,  NONE,      NONE)   /* Q_PFOVH: the cost of the meters, in dev; release budget <= 50 us per frame (design 12-04) */ \
    X(DEV_OVH,   DEV,  SPAN,  NONE,      NONE)   /* the dev ledger (dev_total / dev_overhead_us), NOT in cpu_us */ \
    /* P6 counters: one owner (S4) for telem_pmc_init, sem_pmframe, i303_pmc1, hl315 */ \
    X(PMC0,      DEV,  PMC,   NONE,      NONE) \
    X(PMC1,      DEV,  PMC,   NONE,      NONE) \
    /* study scopes (S6): the families keep their own enum until then */ \
    X(HOTLOOP,   STUDY, IDX,  NONE,      NONE)   /* #315 hot-loop regions (the region enum of the HLPROF block of pf.h) */ \
    X(S291_SC,   DEV,  IDX,   NONE,      NONE)   /* #291 node-matrix scopes */ \
    X(S291_CNT,  DEV,  IDX,   NONE,      NONE)   /* #291 node-matrix counts */ \
    X(I303_STG,  DEV,  IDX,   NONE,      NONE)   /* #303 I3_* stage laps */ \
    X(PSUB,      DEV,  IDX,   NONE,      NONE)   /* psub.c histogram */ \
    X(PROF_SAMP, DEV,  IDX,   NONE,      NONE)   /* the sampling profiler (pf_samp.c, ex dev/prof.c) */ \
    X(DISK_SIM,  DEV,  IDX,   NONE,      NONE)

#define PF_QE_(id, tier, kind, parent, lever) PQ_##id,
#define PF_QT_(id, tier, kind, parent, lever) PQT_##id = PFT_##tier,
#define PF_QK_(id, tier, kind, parent, lever) PQK_##id = PFK_##kind,
#define PF_QP_(id, tier, kind, parent, lever) PQP_##id = PQ_##parent,
#define PF_QL_(id, tier, kind, parent, lever) PQL_##id = PL_##lever,
enum { PQ_NONE, PF_Q_LIST(PF_QE_) PQ_N };
enum { PF_Q_LIST(PF_QT_) PQT_NONE = PFT_REL };
enum { PF_Q_LIST(PF_QK_) PQK_NONE = PFK_COUNT };
enum { PF_Q_LIST(PF_QP_) PQP_NONE = 0 };
enum { PF_Q_LIST(PF_QL_) PQL_NONE = PL_NONE };
_Static_assert(PQ_N <= 255, "pf_q.h: a quantity id must fit a byte");

#ifdef PF_Q_NAMES
#define PF_QN_(id, tier, kind, parent, lever) #id,
static const char *const pf_qname[PQ_N] = { "NONE", PF_Q_LIST(PF_QN_) };
#endif

#endif
