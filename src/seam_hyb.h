/* seam_hyb.h - S-HYB's declarations (seam_hyb.c has the description); #included by seam_model.c ahead of the pool */
#define SEMH_DRAWV   ((void (GC_STD *)(u32, u32, u32))0x184230)   /* D3D DrawVertices(type, first, count) (probe: seam_p2.c) */
#define SEMH_AGE     3u                       /* frames a drawn VB chunk stays untouched (fence) */
#define SEMH_DEAD    0x80000000u              /* p->h.hbytes: the edge VB is stale (its table changed): never drawn, freed when fence-aged */
#define SEMH_HOLD    2u                       /* consecutive governor windows (~1 s) a candidate must hold */
#define SEMH_LOCK    2u                       /* governor windows after a switch without another (~1 s) */
struct semh_n { float sp[4], q[4]; u32 vo; u16 eb, rc[4]; u8 fmt, cls; };   /* node: sphere, (centre, R), VB byte offset, first el, range counts, 0 F2 / 1 F1, size class */
typedef char semh_n_size[(sizeof(struct semh_n) == 48u) ? 1 : -1];
enum { SH_CONV, SH_CFAIL, SH_CWAIT, SH_N2, SH_N1, SH_NODES, SH_EDGES, SH_DRAWS, SH_VBB, SH_HDB, SH_SW, SH_PATH, SH_PEND, SH_FRAMES, SH_EVICT,
       SH_DEFER, SH_CSKIP, SH_LEFT, SH_FREEC, SH_CUS, SH_HUS, SH_KC, SH_KN, SH_GAIN, SH_CREF, SH_WST, SH_WSH,
       SH_KCONV, SH_KREF, SH_KREC, SH_KEDGES, SH_KLEFT, SH_RROWS, SH_NST };
/* CONV edge VBs built, CFAIL refused (pool / scratch), CWAIT held by the build budget (telem), N2 / N1 nodes stored as F2 / F1, NODES / EDGES /
 * DRAWS S-HYB nodes drawn / edges submitted / draw calls (cumulative), VBB / HDB resident VB / header pool bytes, SW path switches, PATH the path (0 CPU,
 * 1 HYB), PEND a switch pending or converting, FRAMES frames drawn with S-HYB parts, EVICT edge VBs evicted (LRU), DEFER frees waiting for the
 * fence, CSKIP write-combined compactions skipped (fence), LEFT rigid records drawn S-CPU / not at all while S-HYB is wanted (this frame),
 * FREEC CPU tables freed at the conversion (one kind), CUS / HUS us per frame of the S-CPU / S-HYB rigid draws (EMA), KC / KN the learned
 * rates (S-CPU ns per candidate edge, S-HYB ns per node), GAIN the last predicted gain of the other path (us, signed); CREF
 * conversions refused UP FRONT (semh_fit: would not fit without evicting / the free margin; cheap, no allocation), WST / WSH (telem,
 * every 64 frames) the working set in KB: the CPU tables of the parts used in the last 8 frames / their S-HYB header + VB bytes (rigid,
 * resident or estimated at 32 B per edge) - the pool both kinds need is WST + WSH. FREEC stays 0 because both kinds are kept.
 * (skinned S-HYB): KCONV skinned edge VBs built, KREF skinned conversions refused for the format (palette > 31 nodes, part R >= 4
 * units: S-CPU), KREC / KEDGES skinned records drawn S-HYB / their edges submitted (cumulative), KLEFT skinned records drawn S-CPU while
 * S-HYB is wanted (this frame; not in LEFT: the governor's pending flag waits for rigid conversions only), RROWS hw 60.. rows restored (cumulative). */
u32 seam_hyc[SH_NST];
u32 seam_hyb;                                 /* every flavour (a word like seam_tcoff): 0 the governor decides, 1 S-CPU, 2 S-HYB */
u32 seam_hyb_pend;                            /* gov.c: a path switch is pending or the parts are converting: shed nothing first */
/* Cost priors: S-CPU 424 us per 1000 candidate edges, S-HYB 8335 us per
 * 1000 nodes, GPU 1060-1275 us per 10k S-HYB vertices. Live meters refine these
 * estimates; seam_hyv pokes GPU us per 10k vertices. */
#define SEMH_KC0     0.424f
#define SEMH_KN0     8.335f
#define SEMH_KV0     0.117f
#ifdef TELEM
u32 seam_hyf, seam_hyv;                       /* telem pokes: the F1 mask (0 = the default 0xE0; 0x100 all, 0x200 none), GPU us per 10k S-HYB vertices (0 = the prior 1170) */
#define SEMH_F1M     (seam_hyf ? (seam_hyf & 0x200u ? 0u : seam_hyf) : 0xE0u)
#define SEMH_KV      (seam_hyv ? (float)seam_hyv * 1e-4f : SEMH_KV0)
#else
#define SEMH_F1M     0xE0u
#define SEMH_KV      SEMH_KV0
#endif
static u32 semh_want, semh_vs[3], semh_bad, semh_dfr = ~0u, semh_ndead, semh_brate = 77u, semh_vbi, semh_hold, semh_lock, semh_fn;
static struct se_vbh semh_vbh[2];
/* H2 (55 instructions) and H1 (52) resident side by side at slots 68..122 / 16..67, above LV-R (0..15, SetVertexShader's slot 0):
 * a switch between them is a Select. semh_ld bit fmt = loaded; any other load at slot 0 longer than 16 (LV-S, HS) clears it, as does sem_draw's start */
#define SEMH_LOADVS  ((void (GC_STD *)(u32, u32))0x183B60)   /* D3D LoadVertexShader(handle, slot) (Halo's cache 0x65B09) */
#define SEMH_SELVS   ((void (GC_STD *)(u32, u32))0x183BC0)   /* D3D SelectVertexShader(handle, slot) (Halo's cache 0x65AF6) */
static u32 semh_ld;
static float semh_kc = SEMH_KC0, semh_kn = SEMH_KN0, semh_lr = 0.3f;   /* learned: S-CPU us per candidate edge, S-HYB us per node, S-CPU lines per candidate edge */
#ifndef SEMH_MARGIN
#define SEMH_MARGIN(c) ((c) >> 3)              /* the pool share a conversion leaves free (new tables first) */
#endif
#define SEMH_MINE    64u                      /* under pool pressure parts with fewer edges than the floor wait (the large ones first) */
static u32 semh_rfr = ~0u, semh_rneed, semh_rfree, semh_mine = 1u, semh_mfr;   /* the last pool refusal (frame, bytes it needed,
                                              * sem_fsum then), the edge floor (doubled per refusal: large parts first; halved per 64 quiet frames) */
#define SEMH_RELF    16u                      /* Part id 0..15 selects the same answer for every record of that part in a frame. */
static u32 semh_relk, semh_wblk;              /* frames since S-HYB was last wanted (the release slots open); frames in a row conversions waited for a part's table */
static u32 semh_fc[7], semh_ec[7];            /* this frame / the EMA (x 16): S-CPU cycles, candidate edges, lines, S-HYB cycles, nodes, edges; S-CPU nodes */
/* a part's S-HYB edge VB slot (0: none). Rigid parts always use h; a skinned part's h is its bind sphere bs unless kx (seam_model.c) */
SE_AI u32 semh_hv(const struct sem_part *p) { return !p->kind || p->kx ? p->h.hvb : 0u; }
#define SEMK_NMAX    31u                      /* palette nodes per skinned part (4 rows each in hw 60..183) */
#define SEMK_K2      0.0012179748f            /* sin^2(2 deg): S-CPU's margin (seam_skin.c SEMS_K2) */
#define SEMK_KDEF    0.0075961235f            /* sin^2(5 deg): the deforming edges' margin while the pose deforms (design A2.2 k_def, first guess 10 deg;
                                              * S-CPU tests them exactly in clip space). 114e emulator study on the 059 tube (bind / 34 / 74 deg): 2 deg misses
                                              * 4 true silhouette edges at 74 deg, 5 deg none (19-31 extra lines of ~80), 10 deg none (49-53 extra) */
#ifdef TELEM
u32 seam_hyk;                                 /* telem poke: 1 = skinned parts never take S-HYB (the A / B: forced S-HYB with skinned on S-CPU) */
#define SEMK_OFF     seam_hyk
#else
#define SEMK_OFF     0u
#endif
#define SEMK_CO      static __attribute__((noinline, optimize("Os")))   /* cold (a conversion per part, a restore per frame): size over speed */
static u32 semk_rw;                           /* hw 60.. rows SEAM wrote this frame (semk_draw): restored at sem_draw's end (semk_rest) */
