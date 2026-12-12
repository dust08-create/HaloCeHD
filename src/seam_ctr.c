/* seam_ctr.c - the FRAME-CONTRAST SERVICE and the contrast weight of SEAM's model priority (#included by seam.c before
 * seam_model.c, every flavour).
 *
 * Why: when SEAM must drop model edges (the table pool's eviction, the build / stream queue, the optional model CPU budget, the
 * GEAA BUDGET's shed order - ; until then the governor's SEAM ADAPTIVE screen-size cuts) it dropped the smallest on screen first. A jaggy is visible only where there is luma
 * contrast across the edge, so the size priority is now weighted by the local contrast around the object.
 *
 * Default : HIER in every flavour, including release. Its coarse grid is CHEAP: one quad into a
 * 40 x 21 LIN_A8R8G8B8 target (pitch 192, one 4 KB WC page) from se_sc, the live colour target already sampled by SEAM.
 * Four bilinear quadrant-centre taps feed se_ps_ctrg (CTR_GPS): squared RGB distances of four neighbour pairs, decoded by sc_gt.
 * All four texture stages stay bound. A report on SC_SLOT (0xFF4) fences the read. HIER refines up to 16 low-contrast objects
 * in their current frame with four colour passes at QUALITY4 density (sc_hpost below); report 0xFF5 fences that separate read.
 * Only the refinement path ships additionally: telem retains the mode switch, comparisons, outlines and per-mode meters.
 * One coarse issue at a time, at most every SC_EVERY frames; the GPU writes again only after the CPU finished reading.
 *
 * CPU (seam_frame_begin = before Halo records this frame's models; seam_post before an issue): once the report is back, SC_RPF rows
 * per frame are read from WC memory (each qword once, straight into MMX registers) and reduced at once to per-row 3-cell horizontal
 * min / max (cached HL / HH rows); on a 5th frame the grid is built from those (MMX: pminub / pmaxub / psubusb / pavgb, emms after).
 * Distribute per-cell work over copy frames; the fifth frame does only vertical 3 + levels:
 *   L0 40 x 21: per cell, lo / hi = min / max of its 4 lumas; c = max(hi) - min(lo) over the 3 x 3 cells around it;
 *   L1 20 x 11, L2 10 x 6, L3 5 x 3: mean (avg of the two column avgs, rounded up) and max of the 2 x 2 cells below.
 * So a read is spread over 5 frames (6 + 6 + 6 + 3 rows, then the build alone) and one cycle (issue .. grid) takes 5 frames when the
 * GPU keeps up. A report not back within SC_TMAX frames is abandoned (counted).
 *
 * API: sc_q(u0, v0, u1, v1) = the contrast of a screen rect (normalized 0..1, v down) 0..255: (mean + max) / 2 of the cells, at the
 * finest level where the rect spans <= 4 x 4 cells (<= 15 cells read at L3). 255 (neutral) when there is no fresh grid.
 *
 * SEAM priority (sem_record): sem_bpri = 16 + 4 log2(screen radius px) (1..190; FP 255, unknown size 200, eye inside 254
 * are NOT weighted). The record's sphere is projected to a screen rect, its contrast c -> weight w = (c - SC_LO) / (SC_HI - SC_LO)
 * clamped 0..1 (8-bit), smoothed per INSTANCE (part x object hash; 256-entry direct-mapped table, 16-bit tag) by an EMA (1/8 per
 * frame), then a PENALTY pen = round(PMAX x (1 - ema)) with hysteresis (it moves only once the target is 3/4 of a step away), PMAX 8
 * (= two halvings of the screen radius: a flat-region object ranks like one 4 x smaller; never below 1). pri -= pen. So:
 *   - the model budget order (sem_draw, SEM_OKEY), the build / stream queue (sem_bqoffer) and the eviction age (sem_evict: p->pri) see
 *     the weighted priority; p->pri keeps pen in bits 24..27 (sem_evict masks them; counted: evictions of penalised tables);
 *   - GEAA BUDGET (seam_model.c sb_obj; r1): the pen + the distance class decide whether a record may be shed at all, the key
 *     = the size priority - 2 x pen - the distance class orders it (counter SC_GOV stays 0). Its BSP
 *     stage reads the L0 grid through 2-bit cell classes (sc_bcls).
 * Bound: a weight never raises a priority and lowers it by at most PMAX steps; a first-person record is never weighted.
 *
 * Telem: seam_ctr bits 24..26 select CHEAP (0), QUALITY (1, also legacy bit 3), MEDIUM (2), QUALITY4 (4), HIER (5, default),
 * COLOUR (6, poke only). BACK+RIGHT cycles HIER -> OFF -> CHEAP -> MEDIUM -> QUALITY4 -> HIER; BACK+LEFT toggles outlines.
 * Bit 0 disables weighting, bit 1 the service, bit 2 draws the target, bit 5 colours lines by penalty, bit 6 forces full reads,
 * bit 7 disables smoothing (tests), bits 8..11 select PMAX (0 = 8). Release / plain playtest keep HIER and constant coarse dims.
 * Memory: 4 KB WC coarse target + 16 KB cached block (grids, 448 instances, HIER lists and copy staging), plus one lazily allocated
 * 4 KB WC refinement page. HIER reuses the existing cached block and colour shader; debug / comparison targets remain telem-only. */
#include "helpers.h"
#define SC_SLOT       0xFF4u                 /* (40_gpu_timing.asm registry) */
#define SC_TMAX       30u                    /* frames a report may stay out: then abandoned (SC_TO) */
#ifdef DETCTR                                /* (#796: the freshness study - snapshots, counterfactual steps, stamps - is a --det-ctr build's) */
#define SC_FRESH 1
/* Zero restores shipping policy; explicit rows disable the slack-based full read. */
u32 seam_ctrevery, seam_ctrrpf, seam_ctrreproj, seam_ctrmotion, seam_ctrref;
#define SC_EVERY      (seam_ctrevery ? seam_ctrevery : 2u)
#else
#define SC_EVERY      2u                     /* at most one downsample every 2 frames (a read cycle takes longer anyway) */
#endif
#define SC_STALE      90u                    /* a grid older than this many frames is not used (neutral; quality cycles are 16 frames) */
#define SC_LO         6u                     /* Contrast (luma range units, 0..255) at weight 0 / 1; the penalty is quadratic */
#define SC_HI         24u                    /*  in 1 - w: only clearly low contrast is ranked down - the owner saw false positives) */
#define SC_EN         448u                   /* instance table entries (32 buckets x 14, keyed by part + the object's node array) */
#define SC_PDEF       8u
#define SC_WMAX       80u                    /* the larger mode's grid (QUALITY 80 x 45) */
#define SC_HMAX       45u
#define SC_OL1        (SC_WMAX * SC_HMAX)    /* the cached block, laid out for the larger mode: L0 | L1 mean, max | L2 | L3 | instances | the HL / HH ring */
#define SC_OL2        (SC_OL1 + 2u * 40u * 23u)
#define SC_OL3        (SC_OL2 + 2u * 20u * 12u)
#define SC_ORG        ((SC_OL3 + 2u * 10u * 6u + 7u) & ~7u)  /* 3 rows of HL then 3 of HH (the vertical 3 runs as the rows arrive) */
#define SC_OEN        ((SC_ORG + 6u * SC_WMAX + 15u) & ~15u)
/* Instance key = part ^ the object's node array (render_model ctx[0], matrices
 * in the object datum) times the golden ratio. Unlike g_sem_datum, ctx[0] is valid
 * at every draw. 16 B entries fit 448 instances in 7168 B; 14-way buckets use
 * the key hash, distributing repeated copies of one model across the table. */
struct sc_in { u32 key; u8 ema, pen, hold, refw; u16 fr, rfr; u8 lastc, fhold, peak, spare; };
#define SC_CB         16384u
#define SC_OCRC       (SC_OEN + 16u * SC_EN)  /* comparison rects (telem, 48 x 16 B), then HIER candidate / pending lists (every flavour, 2 x 16 x 28 B) */
#define SC_OHC        (SC_OCRC + 16u * 48u)
#define SC_OHP        (SC_OHC + 16u * 28u)
#define SC_OST        (SC_OHP + 16u * 28u)    /* round 9: the copy staging, one chunk (<= 6 rows x 160 B or 3 x 320 B) */
_Static_assert(sizeof(struct sc_in) == 16u && SC_OCRC == SC_OEN + 7168u && SC_OST + 6u * 160u <= SC_CB && SC_OST + 3u * 320u <= SC_CB, "contrast block");
/* Coarse grid dimensions: HIER uses CHEAP; telem can select the larger grids. */
#define SC_QW 80u
#define SC_QH 45u
#define SC_QP 320u                           /* QUALITY: 80 x 45 cells (16 x 16 px at 720P), pitch 320, 14400 B (4 pages) */
#define SC_CW 40u
#define SC_CH 21u
#define SC_CP 192u                           /* CHEAP: 40 x 21 cells (32 x ~34 px), pitch 192, 4032 B (1 page) */
#define SC_DEFAULT    (5u << 24)              /* shipping HIER, every flavour */
#ifdef TELEM
#ifdef DETCTR                                /* (#796: the mode switch, the A/B comparison, the dump and the debug picture are a --det-ctr build's) */
u32 seam_ctr = SC_DEFAULT;                   /* telem poke (header); 0 still explicitly selects CHEAP */
#define SC_CTR        seam_ctr
#else
#define SC_CTR        SC_DEFAULT             /* (as release: HIER, constant coarse dims, no A/B slot) */
#define sc_gmode()    5u
#define seam_ctr_lb   0u
#endif
/* counters (the PC reader's counter list, same order): issued downsamples, completed reads, issues skipped (a report / read still out), reports
 * abandoned, report arm failures, read CPU us (sum per read: its chunks + the build) / the largest row-copy frame, frames from issue
 * to the finished read max, GPU span samples / us sum / max, queries, query CPU time (sum, 1/16 us), weighted records, of them with
 * pen > 0, pen sum, pen changes (hysteresis flips), new instance entries, evictions of penalised tables, governor cuts raised by
 * contrast, queries without a fresh grid, allocation failures, the build frame's us max, the mode of the last read (0 cheap,
 * 1 quality), then 8 histogram buckets of L0 cells (c >> 5; every 8th read adds its cells); instance lookups that hit, misses that
 * replaced a used entry (evictions), of them entries claimed in the previous frame (thrash: a live object lost its state) */
enum { SC_ISS, SC_RD, SC_LATE, SC_TO, SC_ARMF, SC_RUS, SC_RUSMAX, SC_LATF, SC_GN, SC_GUS, SC_GMAX, SC_QN, SC_QCY, SC_REC, SC_PEN,
       SC_PSUM, SC_FLIP, SC_NEW, SC_EVC, SC_GOV, SC_NODATA, SC_AFAIL, SC_BUSMAX, SC_MODE, SC_OFFS, SC_FRZ, SC_TURNMAX, SC_TURNSUM, SC_TURNN,
       SC_HISS, SC_HOBJ, SC_HRUS, SC_FULL, SC_CPYUS, SC_CPYSUM, SC_CPYN, SC_RCH, SC_KREC0, SC_KREC1, SC_KPEN0, SC_KPEN1, SC_KMAG0, SC_KMAG1,
       SC_H0, SC_IHIT = SC_H0 + 8, SC_IEVC, SC_ITHR, SC_NST };
u32 seam_cst[SC_NST];
/* the per-object dump (the ctrdump read by the PC): the frame's first SC_DN weighted records: [0] frame, [1] mode | n << 8, then per record
 * the part address and c | w << 8 | pen << 16 | the unweighted priority << 24 (pause or stand still and toggle bit 3 to compare modes) */
#define SC_DN         48u
#ifdef DETCTR
u32 seam_cdump[2u + 2u * SC_DN];
u32 seam_ccmpq, seam_ccmp[2u + 3u * SC_DN];   /* round 5: the same-frame comparison (sc_cmppost) */
static u32 sc_cmp, sc_va2, sc_vab2;
#define sc_crc        ((float (*)[4])(sc_cb + SC_OCRC))   /* (in the cached block, not bss: the telem cave) */
SE_NI void sc_cmpread(void);
/* Modes: 0 QUALITY, 1 CHEAP, 2 MEDIUM, 4 QUALITY4, 5 HIER, 6 COLOUR;
 * bit 3 with mode 0 selects the QUALITY variant. Mode 3 is reserved. */
u8 seam_ctr_rb = 1u, seam_ctr_lb;
char seam_ctr_lbl[16] = "CTR=HIER";
#endif
u32 seam_cgm[8][3], seam_cfm[8][2];          /* (round 8: modes 0..6, 7 = the comparison frame; 5 = HIER's refine passes) */
static u8 sc_spm[GSPAN_SETS], sc_flip;
#ifdef DETCTR
SE_NI u32 sc_gmode(void) { u32 g = SC_CTR >> 24 & 7u; return g ? (g > 6u || g == 3u ? 0u : g) : (SC_CTR >> 3 & 1u); }
static const char *const sc_gname[6] = { "CTR=OFF", "CTR=CHEAP", "CTR=MEDIUM", "CTR=QUALITY4", "CTR=HIER", "CTR=COLOUR" };
SE_NI void sc_pad(void)
{
    static const u8 pos[7] = { 1, 3, 2, 1, 3, 4, 5 };                 /* grid mode -> position (QUALITY shown as QUALITY4, 3 as CHEAP; 6 COLOUR: poke only, shown) */
    static const u8 gof[5] = { 0, 0, 2, 4, 5 };                       /* cycle position -> grid mode (round 9: COLOUR left the cycle: CHEAP is colour-aware) */
    u32 p = (SC_CTR & 1u) ? 0u : pos[sc_gmode()], i;
    const char *n;
    if (!seam_ctr_rb) {
        seam_ctr_rb = 1; p = p >= 4u ? 0u : p + 1u;
        seam_ctr = (seam_ctr & ~(0x07000009u)) | (p ? (u32)gof[p] << 24 : 1u);
    }
    n = sc_gname[p];
    for (i = 0; i < 15u && n[i]; i++) seam_ctr_lbl[i] = n[i];
    seam_ctr_lbl[i] = 0;
}
#endif
#ifdef DETCTR
#define SC_T(x)       DEV_WORK(x)
#else
#define SC_T(x)       do { } while (0)
#endif
#else
#define SC_CTR        SC_DEFAULT
#define sc_gmode()    5u
#define SC_T(x)       ((void)0)
#endif
SE_NI void sc_hpoll(void);
SE_NI void sc_hpost(u32 W, u32 H);
SE_NI void sc_hcand(struct sc_in *e, const float *s, u32 pri);
static u32 sc_va, sc_vab, sc_cb, sc_bad, sc_fe, sc_out, sc_wt, sc_isf, sc_rdf, sc_ok, sc_row, sc_cpf;   /* target (its bytes) / block; report entry;
                                                                                                         * sc_out 1 = report out, 2 = reading */
#ifdef DETCTR
static u32 sc_m = 2u, sc_gw, sc_gh, sc_gp, sc_rpf;   /* the mode of the target (2 = none yet), its grid, pitch, rows per frame */
static u8 sc_dw[4], sc_dh[4];                /* the level dims of the mode */
static u32 sc_dec, sc_dec2;                  /* the target's encoding: 0 CHEAP (4 lumas), 1 max / 1 - min (QUALITY..QUALITY4), 2 COLOUR (pair distances) */
#else
#define sc_dec        2u                                        /* (HIER coarse grid: constant dimensions outside telem) */
#define sc_m          0u
#define sc_gw         SC_CW
#define sc_gh         SC_CH
#define sc_gp         SC_CP
#define sc_rpf        6u
static const u8 sc_dw[4] = { 40, 20, 10, 5 }, sc_dh[4] = { 21, 11, 6, 3 };
#endif
static const u16 sc_off[4] = { 0, SC_OL1, SC_OL2, SC_OL3 };
static struct gsurf sc_dst;
#ifdef DETCTR
static struct gsurf sc_tex, sc_dst2;
#endif
#ifdef TELEM
static u32 sc_rus;                           /* this read's CPU us so far */
#endif
/* round 9: the cost of the last read (cycles: the WC copy only / the whole read incl. reduce + build) and the full-read decision */
static u32 sc_cpy, sc_rdcy, sc_rdacc;
static u8 sc_gt[256];                        /* x16 squared RGB distance v -> luma-range units: sqrt(255 v / 48) (a grey step reads its size) */
extern u32 gov_slack_us;                     /* (gov.c: the last window's idle time per frame before the limiter / vblank) */
SE_NI u32 sc_full(void)
{
    u32 tus = pf_k(), est = sc_rdcy ? sc_rdcy / tus : 400u;   /* (unmeasured: assume 400 us) */
    return gov_slack_us >= 2u * est + 500u || (SC_CTR & 0x40u);       /* (telem ctr bit 6: always) */
}
static float sc_rn[2];                       /* |row 0 xyz|, |row 1 xyz| of the frame's world rows (seam_frame_begin) */
/* Motion alignment: the grid is queried with the view-projection of the frame it was DRAWN from (rows 0, 1, 3 + the norms; taken
 * at the issue, adopted when its read completes), not the current frame's: an object is looked up where it was in that frame. An object
 * behind / off screen in that frame gets no reading (its instance keeps its EMA and penalty: disocclusion; occlusion itself is not
 * known without depth). A camera turn above SC_FASTC per frame freezes the updates (readings least reliable, lines matter least). */
static float sc_irow[3][4], sc_grow[3][4], sc_irn[2], sc_grn[2], sc_fwd[3];
static u32 sc_fast;
#ifdef SC_FRESH
static float sc_ipos[3], sc_gpos[3];
#endif
#define SC_FASTC      0.99756f               /* cos 4 deg: a turn faster than 4 deg / frame (120 deg / s at 30 fps) freezes */
SE_NI void sc_irows(void)                    /* at an issue: this frame's rows (the frame the downsample samples) */
{
    u32 i;
    for (i = 0; i < 4u; i++) { sc_irow[0][i] = se_rows[0][i]; sc_irow[1][i] = se_rows[1][i]; sc_irow[2][i] = se_rows[3][i]; }
    sc_irn[0] = sc_rn[0]; sc_irn[1] = sc_rn[1];
#ifdef SC_FRESH
    se_cp3(sc_ipos, se_cam);
#endif
}
#ifdef SC_FRESH
/* ABI: cumulative u32, maxima and last-frame gauges.
 * Rotation is the full basis rotation's chord in milliradians: angle = 2 asin(chord / 2000).
 * CF_REPROJ / CF_USEUS store 1/16 us; other CPU totals store us.
 * Source age counts from GPU issue, NOT from completion of the CPU read.
 * CF_DIFF (one smoothed step from the saved state) is a DECISION metric, structurally ~0 for settled instances (hold 30,
 * deadband 2 steps, EMA 1/8 up / 1/32 down): it cannot see staleness. The staleness metrics are the reading's: CF_WSUM = sum of
 * |live weight - fresh weight| (0..255 per reference record), CF_WMOV = records with |dw| >= 64 (~4.5 contrast units), CF_RAWDIFF. */
enum { CF_FRAMES, CF_CPU, CF_CPUMAX, CF_CPULAST, CF_HCPU, CF_REPROJ, CF_REPROJN,
       CF_USES, CF_AGESUM, CF_AGEMAX, CF_ROT, CF_ROTMAX, CF_TRANS, CF_TRANSMAX,
       CF_FLIPS, CF_RECN, CF_FROZEN, CF_REFN, CF_DIFF, CF_RAWDIFF, CF_REFHIER,
       CF_REFUS, CF_REFDROP, CF_REFHDIFF, CF_REFFROZEN, CF_USEUS, CF_AGE0, CF_WSUM = CF_AGE0 + 16, CF_WMOV, CF_N };
u32 seam_cfresh[CF_N];
static u32 sc_srcf, sc_refpending, sc_refn, sc_refseen, sc_refquery;
struct sc_fref { struct sc_in before; float rect[4]; u32 pen, w, fresh, pmax, hier, frozen; };   /* w: the live weight */
/* Bounded CPU-only snapshots. No target, report slot, GPU pass or instance state added. */
static struct sc_fref sc_refs[48];
SE_NI void sc_fref_eval(void);
SE_HOT SE_NI u32 sc_q(float u0, float v0, float u1, float v1);
SE_AI u32 sc_fus(u32 cycles) { return cycles / pf_k(); }
SE_AI u32 sc_fus16(u32 cycles) { return (cycles << 4) / pf_k(); }
/* Current-screen centre ray -> source camera, rotation only. Preserve rect extent.
 * A ray behind the source camera is neutral; translation/disocclusion cannot be recovered. */
SE_NI u32 sc_reproject(float *rect)
{ DEV_SCOPE();
    float ray[3], c[3], du, dv, u = rect[0] + rect[2] - 1.0f, v = 1.0f - rect[1] - rect[3];
    float fn = se_dot3(se_rows[3], se_rows[3]);
    u32 i, j;
    if (!(sc_rn[0] > 1e-6f && sc_rn[1] > 1e-6f && fn > 1e-12f)) return 0;
    fn = sse_rsqrt(fn);
    for (i = 0; i < 3u; i++) ray[i] = se_rows[3][i] * fn + u * se_rows[0][i] / (sc_rn[0] * sc_rn[0] * fn) + v * se_rows[1][i] / (sc_rn[1] * sc_rn[1] * fn);
    for (j = 0; j < 3u; j++) c[j] = se_dot3(sc_grow[j], ray);
    if (!(c[2] > 1e-6f)) return 0;
    du = 0.5f + 0.5f * c[0] / c[2] - 0.5f * (rect[0] + rect[2]);
    dv = 0.5f - 0.5f * c[1] / c[2] - 0.5f * (rect[1] + rect[3]);
    rect[0] += du; rect[2] += du; rect[1] += dv; rect[3] += dv;
    return 1;
}
/* Measured at every coarse-grid use, including the public API. Source basis includes roll. */
SE_NI void sc_fuse(void)
{ DEV_SCOPE();
    u32 t = rdtsc32(), i, age = occ_frame_no - sc_srcf, rot, tr;
    float trace = 0.0f, dist = 0.0f;
    for (i = 0; i < 3u; i++) {
        const float *a = se_rows[i == 2u ? 3u : i], *b = sc_grow[i];
        float n = se_dot3(a, a) * se_dot3(b, b), d = se_cam[i] - sc_gpos[i];
        if (n > 1e-12f) trace += se_dot3(a, b) / sse_sqrt(n);
        dist += d * d;
    }
    trace = 3.0f - trace; if (trace < 0.0f) trace = 0.0f; if (trace > 4.0f) trace = 4.0f;
    rot = (u32)(sse_sqrt(trace) * 1000.0f + 0.5f); tr = (u32)(sse_sqrt(dist) * 1000.0f + 0.5f);
    seam_cfresh[CF_USES]++; seam_cfresh[CF_AGESUM] += age;
    seam_cfresh[CF_AGE0 + (age < 15u ? age : 15u)]++;
    seam_cfresh[CF_ROT] += rot; seam_cfresh[CF_TRANS] += tr;
    if (age > seam_cfresh[CF_AGEMAX]) seam_cfresh[CF_AGEMAX] = age;
    if (rot > seam_cfresh[CF_ROTMAX]) seam_cfresh[CF_ROTMAX] = rot;
    if (tr > seam_cfresh[CF_TRANSMAX]) seam_cfresh[CF_TRANSMAX] = tr;
    seam_cfresh[CF_USEUS] += sc_fus16(rdtsc32() - t);
}
#endif
SE_AI u32 sc_min(u32 a, u32 b) { return a < b ? a : b; }
SE_AI u32 sc_max(u32 a, u32 b) { return a > b ? a : b; }

typedef char sc_q8 __attribute__((vector_size(8)));
typedef char sc_q8u __attribute__((vector_size(8), aligned(1)));
typedef int sc_d2 __attribute__((vector_size(8)));
typedef short sc_w4 __attribute__((vector_size(8)));
#define SC_MIN(a, b)  __builtin_ia32_pminub((a), (b))
#define SC_MAX(a, b)  __builtin_ia32_pmaxub((a), (b))
#define SC_SRD(a, n)  ((sc_q8)__builtin_ia32_psrldi((sc_d2)(a), (n)))
SE_AI u32 sc_pk(sc_q8 a, sc_q8 b)          /* byte 0 of each dword of a, b -> 4 bytes */
{
    sc_w4 w = __builtin_ia32_packssdw(__builtin_ia32_psrldi(__builtin_ia32_pslldi((sc_d2)a, 24), 24), __builtin_ia32_psrldi(__builtin_ia32_pslldi((sc_d2)b, 24), 24));
    return (u32)__builtin_ia32_vec_ext_v2si((sc_d2)__builtin_ia32_packuswb(w, w), 0);   /* (shifts, not a vector &: GCC scalarises that without SSE2) */
}
SE_NI void sc_dims(u32 m)
{
#ifdef DETCTR
    u32 k;
    sc_m = m; sc_gw = m ? SC_QW : SC_CW; sc_gh = m ? SC_QH : SC_CH; sc_gp = m ? SC_QP : SC_CP; sc_rpf = m ? 3u : 6u;
    sc_dw[0] = (u8)sc_gw; sc_dh[0] = (u8)sc_gh;
    for (k = 1; k < 4u; k++) { sc_dw[k] = (u8)(sc_gw >> k); sc_dh[k] = (u8)((sc_dh[k - 1u] + 1u) >> 1); }
#else
    (void)m;
#endif
}
/* L0 row r from the ring (rows r - 1 .. r + 1, clamped): the vertical 3 and hi - lo */
SE_NI void sc_vrow(u32 r)
{
    const u8 *hl = (const u8 *)sc_cb + SC_ORG, *hh = hl + 3u * SC_WMAX;
    u32 x, ra = SC_WMAX * ((r ? r - 1u : 0u) % 3u), rb = SC_WMAX * (r % 3u), rc = SC_WMAX * ((r + 1u < sc_gh ? r + 1u : r) % 3u);
    u8 *o = (u8 *)sc_cb + sc_gw * r;
    for (x = 0; x < sc_gw; x += 8u) {
        sc_q8 h = SC_MAX(SC_MAX(*(const sc_q8u *)(hh + ra + x), *(const sc_q8u *)(hh + rb + x)), *(const sc_q8u *)(hh + rc + x));
        sc_q8 l = SC_MIN(SC_MIN(*(const sc_q8u *)(hl + ra + x), *(const sc_q8u *)(hl + rb + x)), *(const sc_q8u *)(hl + rc + x));
        *(sc_q8u *)(o + x) = __builtin_ia32_psubusb(h, l);
    }
}
/* rows sc_row .. sc_row + n - 1 of the target (WC, each qword read once, straight into MMX registers): per cell lo / hi (CHEAP: min /
 * max of its 4 lumas; QUALITY: hi = max(r, b), lo = 255 - max(g, a)), the 3-cell horizontal min / max into the ring, and every L0 row
 * whose 3 rows are in */
SE_HOT SE_NI void sc_copy1(u32 n)
{
    u8 lo[SC_WMAX + 8u] __attribute__((aligned(8))), hi[SC_WMAX + 8u] __attribute__((aligned(8)));
    u32 y, x, e = sc_min(sc_row + n, sc_gh), w = sc_gw, q = sc_gw >> 1, t0 = rdtsc32();
    sc_q8 *st = (sc_q8 *)(sc_cb + SC_OST);
    /* round 9: COPY FIRST - the chunk's rows from WC into the cached staging area, nothing but 8-byte loads and stores (owner: HW read
     * 118 us for 3.4 KB = 4 x slower per byte than the 180 MB/s MOVQ figure; interleaving per-cell work with WC loads is expensive) */
    for (y = sc_row; y < e; y++) {
        const volatile sc_q8 *s = (const volatile sc_q8 *)(sc_va + sc_gp * y);
        sc_q8 *d = st + q * (y - sc_row);
        for (x = 0; x < q; x++) d[x] = s[x];
    }
    __builtin_ia32_emms();
    sc_cpy += rdtsc32() - t0;                                        /* (copy-only cycles: the telem meter / the full-read estimate) */
    for (y = sc_row; y < e; y++) {                                    /* then reduce from the cached copy */
        const sc_q8 *s = st + q * (y - sc_row);
        u8 *ql = (u8 *)sc_cb + SC_ORG + SC_WMAX * (y % 3u), *qh = ql + 3u * SC_WMAX;
        for (x = 0; x < w; x += 4u) {
            sc_q8 a = s[x >> 1], b = s[(x >> 1) + 1u];
            if (sc_dec == 1u) {                                       /* (QUALITY..QUALITY4: byte 0 b = max l1, 1 g = 1 - min l0, 2 r = max l0, 3 a = 1 - min l1) */
                sc_q8 ma = SC_MAX(a, SC_SRD(a, 16)), mb = SC_MAX(b, SC_SRD(b, 16));
                *(u32 *)(hi + 1u + x) = sc_pk(ma, mb); *(u32 *)(lo + 1u + x) = ~sc_pk(SC_SRD(ma, 8), SC_SRD(mb, 8));
            } else {                                                  /* (CHEAP / COLOUR: the max of the 4 pair distances; lo 0; calibrated below) */
                sc_q8 ha = SC_MAX(a, SC_SRD(a, 16)), hb = SC_MAX(b, SC_SRD(b, 16));
                ha = SC_MAX(ha, SC_SRD(ha, 8)); hb = SC_MAX(hb, SC_SRD(hb, 8));
                *(u32 *)(hi + 1u + x) = sc_pk(ha, hb); *(u32 *)(lo + 1u + x) = 0;
            }
        }
        __builtin_ia32_emms();
        if (sc_dec != 1u) for (x = 1; x <= w; x++) hi[x] = sc_gt[hi[x]];   /* (to luma-range units) */
        lo[0] = lo[1]; hi[0] = hi[1]; lo[w + 1u] = lo[w]; hi[w + 1u] = hi[w];
        for (x = 0; x < w; x += 8u) {
            *(sc_q8u *)(ql + x) = SC_MIN(SC_MIN(*(const sc_q8u *)(lo + x), *(const sc_q8u *)(lo + x + 1u)), *(const sc_q8u *)(lo + x + 2u));
            *(sc_q8u *)(qh + x) = SC_MAX(SC_MAX(*(const sc_q8u *)(hi + x), *(const sc_q8u *)(hi + x + 1u)), *(const sc_q8u *)(hi + x + 2u));
        }
        if (y) sc_vrow(y - 1u);
        if (y + 1u == sc_gh) sc_vrow(y);
    }
    __builtin_ia32_emms();
    sc_row = e;
}
/* n rows in groups of at most sc_rpf (the staging holds one group) */
SE_NI void sc_copy(u32 n)
{
    u32 e = sc_min(sc_row + n, sc_gh);
    while (sc_row < e) sc_copy1(sc_min(e - sc_row, sc_rpf));
}
/* r1: the class of a cell's L0 contrast for the GEAA BUDGET's BSP stage (seam.c sb_line: penalty sb_bpen = 0 / 2 / 5 / 8, close to
 * sc_pen's quadratic curve at the class middles) */
SE_AI u32 sc_bc(u32 c) { return c >= 20u ? 0u : c >= 13u ? 1u : c >= 8u ? 2u : 3u; }
/* the classes of the whole L0 grid (2 bits per cell), with hysteresis: a cell moves to another class only when its contrast is 2 units past
 * the boundary (a cell hovering on a boundary keeps its class: no BSP line flicker from grid noise); a new grid size starts fresh */
SE_NI void sc_bcls(void)
{
    const u8 *c0 = (const u8 *)sc_cb;
    u32 k, n = sc_gw * sc_gh, re = !sb_bvalid || sb_b.bw != sc_gw || sb_b.bh != sc_gh, o, t, c;
#ifdef TELEM
    u32 t0 = rdtsc32();
#endif
    if (n > 4u * SB_BCN) { sb_bvalid = 0; return; }
    for (k = 0; k < n; k++) {
        u8 *b = sb_bcl + (k >> 2); u32 sh = (k & 3u) << 1;
        c = c0[k]; t = sc_bc(c);
        if (!re) {
            o = *b >> sh & 3u;
            if (t != o && sc_bc(t > o ? c + 2u : c > 2u ? c - 2u : 0u) == o) t = o;   /* (lower contrast = a higher class: test 2 units back toward the old one) */
        }
        *b = (u8)((*b & ~(3u << sh)) | t << sh);
    }
    sb_b.bw = sc_gw; sb_b.bh = sc_gh; sb_b.fw = (float)sc_gw; sb_b.fh = (float)sc_gh; sb_bvalid = 1; sb_bgen++;
#ifdef TELEM
    sb_bcyc += rdtsc32() - t0;
#endif
}
/* the levels from L0 (MMX for L1; L2 / L3 scalar): mean / max of 2 x 2 (an odd last row / column repeats); mean = avg(avg(column 0),
 * avg(column 1)), avg(p, q) = (p + q + 1) >> 1 */
SE_HOT SE_NI void sc_build(void)
{
    u8 *c0 = (u8 *)sc_cb, *m = c0 + SC_OL1, *mx = m + sc_dw[1] * sc_dh[1];
    u32 x, y, k;
    for (y = 0; y < sc_dh[1]; y++) {
        const u8 *ra = c0 + sc_gw * (2u * y), *rb = c0 + sc_gw * sc_min(2u * y + 1u, sc_gh - 1u);
        for (x = 0; x < sc_gw; x += 8u) {
            sc_q8 a = *(const sc_q8u *)(ra + x), b = *(const sc_q8u *)(rb + x), v = __builtin_ia32_pavgb(a, b), u = SC_MAX(a, b);
            sc_w4 ve = __builtin_ia32_psrlwi(__builtin_ia32_psllwi((sc_w4)v, 8), 8), vo = __builtin_ia32_psrlwi((sc_w4)v, 8);
            sc_w4 ue = __builtin_ia32_psrlwi(__builtin_ia32_psllwi((sc_w4)u, 8), 8), uo = __builtin_ia32_psrlwi((sc_w4)u, 8);
            *(u32 *)(m + sc_dw[1] * y + (x >> 1)) = (u32)__builtin_ia32_vec_ext_v2si((sc_d2)__builtin_ia32_packuswb(__builtin_ia32_pavgw(ve, vo), ve), 0);
            *(u32 *)(mx + sc_dw[1] * y + (x >> 1)) = (u32)__builtin_ia32_vec_ext_v2si((sc_d2)__builtin_ia32_packuswb(__builtin_ia32_pmaxsw(ue, uo), ue), 0);
        }
    }
    __builtin_ia32_emms();
    for (k = 2; k < 4u; k++) {
        u32 pw = sc_dw[k - 1u], ph = sc_dh[k - 1u], w = sc_dw[k], h = sc_dh[k];
        const u8 *pm = c0 + sc_off[k - 1u];
        u8 *qm = c0 + sc_off[k], *qx = qm + w * h;
        for (y = 0; y < h; y++) {
            const u8 *a = pm + pw * (2u * y), *b = pm + pw * sc_min(2u * y + 1u, ph - 1u), *ax = a + pw * ph, *bx = b + pw * ph;
            for (x = 0; x < w; x++, a += 2, b += 2, ax += 2, bx += 2) {
                u32 xb = 2u * x + 1u < pw ? 1u : 0u;
                qm[w * y + x] = (u8)((((a[0] + b[0] + 1u) >> 1) + ((a[xb] + b[xb] + 1u) >> 1) + 1u) >> 1);
                qx[w * y + x] = (u8)sc_max(sc_max(ax[0], bx[0]), sc_max(ax[xb], bx[xb]));
            }
        }
    }
#ifdef TELEM
    if (!(seam_cst[SC_RD] & 7u)) for (k = 0; k < sc_gw * sc_gh; k++) seam_cst[SC_H0 + (c0[k] >> 5)]++;   /* (every 8th read: a sample) */
    seam_cst[SC_RD]++; seam_cst[SC_MODE] = sc_m;
    if (occ_frame_no - sc_isf > seam_cst[SC_LATF]) seam_cst[SC_LATF] = occ_frame_no - sc_isf;
#endif
    sc_ok = 1; sc_rdf = occ_frame_no;
#ifdef SC_FRESH
    sc_srcf = sc_isf; se_cp3(sc_gpos, sc_ipos);
#endif
    se_cpy32((u32 *)sc_grow, (const u32 *)sc_irow, 12u); sc_grn[0] = sc_irn[0]; sc_grn[1] = sc_irn[1];   /* (the grid's frame) */
    if (sb_b.on) sc_bcls(); else sb_bvalid = 0;                       /* r1: the GEAA BUDGET's BSP cell classes (only while its BSP stage runs) */
}
/* the whole target at once (exported for the tests; nothing pending afterwards) */
/* the tests: set the mode's dims without the GPU (m 0 / 1). No caller in any flavour (#796: kept as it is: release holds this 1-byte stub; part 3 survey) */
void seam_ctr_mode(u32 m) { sc_dims(m); }
/* once per frame: the report back -> start reading; reading -> the next sc_rpf rows (the L0 rows with them), then the levels on a frame of
 * their own; out too long -> abandoned */
SE_NI void sc_poll(void)
{
    u32 t1;
#ifdef TELEM
    u32 t0 = rdtsc32();
#endif
    if (!sc_out || sc_cpf == occ_frame_no) return;
    if (sc_out == 1u) {
        if (((volatile const u32 *)sc_fe)[3] == 0xFFFFFFFFu) {
            if (++sc_wt > SC_TMAX) { sc_out = 0;
#ifdef SC_FRESH
                sc_refpending = sc_refn = 0; seam_cfresh[CF_REFDROP]++;
#endif
                SC_T(seam_cst[SC_TO]++); }
            return;
        }
        sc_out = 2u; sc_row = 0; SC_T(sc_rus = 0); sc_rdacc = 0;
#ifdef DETCTR
        if (sc_cmp == 3u) { sc_cmpread(); sc_out = 0; return; }       /* (the comparison: both at once, a debug frame) */
#endif
    }
    sc_cpf = occ_frame_no; sc_cpy = 0; t1 = rdtsc32();
    if (!sc_row &&
#ifdef SC_FRESH
        (seam_ctrrpf ? seam_ctrrpf >= sc_gh : sc_full())
#else
        sc_full()
#endif
    ) {                                       /* round 9: the whole read + the build in the landing frame (~2 frames of lag) */
        sc_copy(sc_gh);
        sc_build(); sc_row = 0; sc_out = 0; SC_T(seam_cst[SC_FULL]++);
    }
    else if (sc_row < sc_gh) sc_copy(
#ifdef SC_FRESH
        seam_ctrrpf ? sc_min(seam_ctrrpf, sc_gh) :
#endif
        sc_rpf);                         /* else spread: one chunk per frame (CPU-bound: degrade, never stall) */
    else { sc_build(); sc_row = 0; sc_out = 0; }
    sc_rdacc += rdtsc32() - t1;

#ifdef SC_FRESH
    { u32 us = sc_fus(rdtsc32() - t1); seam_cfresh[CF_CPU] += us; seam_cfresh[CF_CPULAST] += us;
      if (seam_cfresh[CF_CPULAST] > seam_cfresh[CF_CPUMAX]) seam_cfresh[CF_CPUMAX] = seam_cfresh[CF_CPULAST]; }
#endif
    if (!sc_out) sc_rdcy = sc_rdacc;                                  /* (the whole read's cost: the next full-read decision) */
#ifdef TELEM
    if (sc_cpy) { u32 cu = tl_us(sc_cpy); seam_cst[SC_CPYSUM] += cu; seam_cst[SC_CPYN]++; if (cu > seam_cst[SC_CPYUS]) seam_cst[SC_CPYUS] = cu; }
    {
        u32 us = tl_us(rdtsc32() - t0), k = sc_out ? SC_RUSMAX : SC_BUSMAX;
        sc_rus += us; if (us > seam_cst[k]) seam_cst[k] = us;
        if (!sc_out) seam_cst[SC_RUS] += sc_rus;
    }
#endif
#ifdef SC_FRESH
    if (!sc_out && sc_refpending) sc_fref_eval();
#endif
}
/* seam_frame_begin: the world rows' norms for the projection, then the poll */
SE_NI void sc_begin(void)
{
#ifdef SC_FRESH
    seam_cfresh[CF_FRAMES]++; seam_cfresh[CF_CPULAST] = 0;
    if (!sc_refpending) sc_refn = sc_refseen = 0;
#endif
    sc_rn[0] = sse_sqrt(se_dot3(se_rows[0], se_rows[0])); sc_rn[1] = sse_sqrt(se_dot3(se_rows[1], se_rows[1]));
    {   /* the camera's turn since the last frame: row 3 (w) is the view direction */
        float l = se_dot3(se_rows[3], se_rows[3]), f[3], d;
        if (l > 1e-12f) {
            l = 1.0f / sse_sqrt(l); f[0] = se_rows[3][0] * l; f[1] = se_rows[3][1] * l; f[2] = se_rows[3][2] * l;
            d = se_dot3(f, sc_fwd); sc_fast = d < SC_FASTC && sc_fwd[0] + sc_fwd[1] + sc_fwd[2] != 0.0f;
#ifdef TELEM
            if (d > -1.0f && d < 1.0f) {
                u32 cd = (u32)(s32)(sse_sqrt(2.0f - 2.0f * d) * 5729.58f);   /* (1/100 deg, small-angle) */
                seam_cst[SC_TURNSUM] += cd; seam_cst[SC_TURNN]++; if (cd > seam_cst[SC_TURNMAX]) seam_cst[SC_TURNMAX] = cd;
            }
#endif
            se_cp3(sc_fwd, f);
        }
    }
#ifdef DETCTR
    seam_cdump[0] = occ_frame_no; seam_cdump[1] = sc_gmode();             /* (the dump: this frame's records) */
    sc_pad();
#endif
    if (sc_gmode() == 5u) sc_hpoll();                                 /* (HIER: the last refine, before this frame's records) */
    if (!(SC_CTR & 2u) && sc_out) {                                   /* (the read is SEAM CPU: the stats) */
        GPU_WAIT(u32 cc = cull_time[0]; u32 cw = cull_time[1]; u32 w = gpu_wait_clock());
        PF_LEAFW(GEAA_CTR, 0u);                                       /* (#341: exact, once per frame, net of waits; inside the record path REC) */
        sc_poll();
        GPU_WAIT(sem_rec_wait += gpu_wait_clock() - w; sem_rec_culler[0] += cull_time[0] - cc; sem_rec_culler[1] += cull_time[1] - cw);
    }
}
#ifdef DETCTR
/* debug (ctr bit 2): the target 8 x (CHEAP) / 4 x (QUALITY), bottom left, every frame. Stage 0 only (se_ps_tex: NONE on stages 1..3) */
SE_NI void sc_dbg(u32 H, u32 rt)
{ DEV_SCOPE();
    float xy[4], tc[4], k = sc_m ? 4.0f : 8.0f;
    u32 s;
    TF_SETRT(rt, 0);
    gpu_ps_program(se_ps_tex);
    tf_stage(0, (u32)&sc_tex, 1u);
    for (s = 1; s < 4u; s++) tf_stage(s, 0, 1u);
    GC_SETRS(TF_RS_FOG, 0); GC_SETRS(TF_RS_CULL, 0); GC_SETRS(TF_RS_ZEN, 0); GC_SETRS(TF_RS_ZWRITE, 0); GC_SETRS(TF_RS_ZFUNC, TF_CMP_ALWAYS);
    GC_SETRS(TF_RS_SEN, 0); GC_SETRS(TF_RS_OCULL, 0); GC_SETRS(TF_RS_SCULL, 0);
    GC_SETRS(TF_RS_ATEST, 0); GC_SETRS(TF_RS_ABLEND, 0); GC_SETRS(TF_RS_CWRITE, 0x01010101u);
    gquad_fvf(1);
    xy[0] = 8; xy[1] = (float)H - 8 - k * sc_gh; xy[2] = 8 + k * sc_gw; xy[3] = (float)H - 8;
    tc[0] = 0.5f; tc[1] = 0.5f; tc[2] = sc_gw + 0.5f; tc[3] = sc_gh + 0.5f;
    gquad_draw(xy, 0, 1, tc);
}
#endif
/* the target for mode m: a new one only between reads (no report out, nothing being read: GPU writes to the old target have finished) */
SE_NI u32 sc_target(u32 m)
{
    u32 b = ((m ? SC_QP * SC_QH : SC_CP * SC_CH) + 0xFFFu) & ~0xFFFu;
    if (sc_bad) return 0;
    if (!sc_cb) {
        if (!(sc_cb = se_kalloc(SC_CB, 4u))) { sc_bad = 1; SC_T(seam_cst[SC_AFAIL]++); return 0; }
        gsurf_perm_bytes += SC_CB; se_zero32((u32 *)sc_cb, SC_CB >> 2);
        { u32 v; for (v = 0; v < 256u; v++) { float c = sse_sqrt((float)v * (255.0f / 48.0f)); sc_gt[v] = (u8)(c < 255.0f ? (u32)(s32)(c + 0.5f) : 255u); } }
    }
    if (sc_va && sc_m == m) return 1;
    if (sc_va) { GS_KFREE(sc_va); gsurf_perm_bytes -= sc_vab; sc_va = 0; }
    if (!(sc_va = se_kalloc(b, 0x404u))) { SC_T(seam_cst[SC_AFAIL]++); return 0; }   /* (retried at the next issue) */
    gsurf_perm_bytes += b; sc_vab = b;
    sc_dims(m); sc_ok = 0;                                             /* (the old grid has the other mode's dims) */
    gsurf_hdr(&sc_dst, GS_SURFACE, GS_LIN_A8R8G8B8, sc_va, sc_gw, sc_gh, sc_gp);
#ifdef DETCTR
    gsurf_hdr(&sc_tex, GS_TEXTURE, GS_LIN_A8R8G8B8, sc_va, sc_gw, sc_gh, sc_gp);
#endif
    return 1;
}
/* the downsample into the current target (its mode's dims; inside the gpu_ctx bracket) */
SE_NI void sc_draw(u32 W, u32 H, u32 var, u32 g, u32 k0, u32 k1)
{
    float xy[4], tc[16], cw, ch;
    u32 s, k;
    cw = (float)W / (float)sc_gw; ch = (float)H / (float)sc_gh;
    TF_SETRT((u32)&sc_dst, 0);
    GC_SETRS(TF_RS_FOG, 0); GC_SETRS(TF_RS_CULL, 0);
    GC_SETRS(TF_RS_ZEN, 0); GC_SETRS(TF_RS_ZWRITE, 0); GC_SETRS(TF_RS_ZFUNC, TF_CMP_ALWAYS);
    GC_SETRS(TF_RS_SEN, 0); GC_SETRS(TF_RS_OCULL, 0); GC_SETRS(TF_RS_SCULL, 0);
    GC_SETRS(TF_RS_ATEST, 0); GC_SETRS(TF_RS_ABLEND, 0); GC_SETRS(TF_RS_CWRITE, 0x01010101u);
    xy[0] = 0; xy[1] = 0; xy[2] = (float)sc_gw; xy[3] = (float)sc_gh;
#ifdef DETCTR
    if (g) {
        /* the 80 x 45 modes (all write (max, 1 - min, max, 1 - min) per cell; BLENDOP MAX from the 2nd pass on; ALL 4 stages bound):
         *  QUALITY (g 1, CTR_QPS): pass k = 2 bilinear taps of the cell's 4 x 4 tap grid (720P: 2, 6, 10, 14 px), 8 passes;
         *  QUALITY4 (g 4, CTR_MPS): pass k = row k of the 4 x 4 grid, 4 distinct taps, max / min by the combiners, 4 passes;
         *  MEDIUM (g 2, CTR_MPS): one pass, the 4 quadrant centres (round 1's footprint), max / min by the combiners */
        u32 four = g == 2u || g == 4u || g == 6u;
        gpu_ps_program(g == 6u ? se_ps_ctrg : four ? se_ps_ctrm : se_ps_ctrq);
        for (s = 0; s < 4u; s++) tf_stage(s, (u32)&se_sc, 2u);
        gquad_fvf(4);
        for (k = k0; k < k1; k++) {
            if (k == k0 && k) { GC_SETRS(TF_RS_ABLEND, 1); GC_SETRS(TF_RS_SRCBLEND, 1u); GC_SETRS(TF_RS_DSTBLEND, 1u); GC_SETRS(TF_RS_BLENDOP, 0x8008u); }
            if (k == 1u && k0 == 0u) { GC_SETRS(TF_RS_ABLEND, 1); GC_SETRS(TF_RS_SRCBLEND, 1u); GC_SETRS(TF_RS_DSTBLEND, 1u); GC_SETRS(TF_RS_BLENDOP, 0x8008u); }   /* ONE, ONE, MAX */
            for (s = 0; s < 4u; s++) {
                float u, v;
                if (g == 2u) { u = cw * (s & 1u ? 0.75f : 0.25f); v = ch * (s & 2u ? 0.75f : 0.25f); }
                else if (g == 6u) {                                   /* (COLOUR: pass k = a square of taps 8 px apart at (2 | 6, 2 | 6) of the cell) */
                    u = cw * (float)(2u + 4u * (k & 1u) + 8u * (s & 1u)) * (1.0f / 16.0f); v = ch * (float)(2u + 4u * (k >> 1) + 8u * (s >> 1)) * (1.0f / 16.0f);
                } else {
                    u32 t = four ? 4u * k + s : 2u * k + (s & 1u);
                    u = cw * (0.125f + 0.25f * (float)(t & 3u)); v = ch * (0.125f + 0.25f * (float)(t >> 2));
                }
                tc[4u * s] = u; tc[4u * s + 1u] = v; tc[4u * s + 2u] = u + (float)W; tc[4u * s + 3u] = v + (float)H;
            }
            gquad_draw(xy, 0, 4, tc);
        }
        GC_SETRS(TF_RS_ABLEND, 0);
    } else
#endif
    {
        gpu_ps_program(se_ps_ctrg);                                   /* round 9: CHEAP is colour-aware (CTR_GPS: the RGB distance of the 4 neighbour pairs) */
        for (s = 0; s < 4u; s++) tf_stage(s, (u32)&se_sc, 2u);       /* round 10: BILINEAR (2 x 2 averages: point samples of textured / animated
                                                                       * surfaces dithered frame to frame); ALL 4 stages bound */
        gquad_fvf(4);
        for (s = 0; s < 4u; s++) {                                    /* the 4 quadrant centres TL TR BL BR (on a texel corner at 720P) */
            float u = cw * (s & 1u ? 0.75f : 0.25f), v = ch * (s & 2u ? 0.75f : 0.25f);
            tc[4u * s] = u; tc[4u * s + 1u] = v; tc[4u * s + 2u] = u + (float)W; tc[4u * s + 3u] = v + (float)H;
        }
        gquad_draw(xy, 0, 4, tc);
    }
    (void)k; (void)g; (void)k0; (void)k1;
}
/* the passes of grid mode g */
#define SC_NPASS(g)   ((g) == 1u ? 8u : (g) == 4u || (g) == 6u ? 4u : 1u)
#define SC_DEC(g)     ((g) == 6u || !(g) ? 2u : 1u)   /* (round 9: CHEAP is colour-aware: pair distances like COLOUR) */
/* seam_post, inside the gpu_ctx bracket after the lines: the downsample (W x H = the scene view se_sc) */
#ifdef DETCTR
/* ---- round 5, the same-frame comparison (ctrdump both: seam_ccmpq = 1). States (sc_cmp): 1 asked (waits until no report /
 * read is out), 2 capturing: the next frame's weighted records store their screen rects (sc_pen), 3 that frame's sc_post drew BOTH
 * modes from the same scene (the active mode's target + a transient one of the other mode, sc_va2) behind one report, 4 done: when the
 * report came back both targets were read synchronously (a one-off debug frame: ~0.1 + ~1 ms CPU on the dev box) and every stored
 * rect queried against each grid; the other target freed; the active grid is the one left. seam_ccmp: [0] the frame, [1] n | state
 * << 16 | active mode << 24, then per record part, the unweighted priority, cC | cQ << 8 (CHEAP / QUALITY contrast 0..255). */
SE_HOT SE_NI u32 sc_q(float u0, float v0, float u1, float v1);
SE_NI void sc_swap(void)                      /* the other mode's target becomes the current one (and back) */
{
    u32 t = sc_va; struct gsurf g = sc_dst;
    sc_va = sc_va2; sc_va2 = t; t = sc_vab; sc_vab = sc_vab2; sc_vab2 = t; sc_dst = sc_dst2; sc_dst2 = g;
    t = sc_dec; sc_dec = sc_dec2; sc_dec2 = t;
    sc_dims(sc_m ^ 1u);
}
SE_NI void sc_cmpread(void)                   /* both targets, other mode first: the active grid is the one left */
{ DEV_SCOPE();
    u32 k, j, n = seam_ccmp[1] & 255u;
    for (k = 0; k < 2u; k++) {
        sc_swap();                                                  /* (k 0: to the other mode, k 1: back) */
        sc_row = 0; sc_copy(sc_gh); sc_build(); sc_row = 0;
        for (j = 0; j < n; j++) {
            u32 c = sc_q(sc_crc[j][0], sc_crc[j][1], sc_crc[j][2], sc_crc[j][3]), *e = seam_ccmp + 2u + 3u * j + 2u;
            *e = sc_m ? (*e & 0xFFu) | c << 8 : (*e & 0xFF00u) | c;
        }
    }
    dv_contig_free(sc_va2, sc_vab2); sc_va2 = 0; sc_vab2 = 0;
    sc_cmp = 4; seam_ccmp[1] = (seam_ccmp[1] & 0xFF00FFFFu) | 4u << 16;
}
/* sc_post's part: 1 = it handled the frame (nothing else to issue) */
SE_NI u32 sc_cmppost(u32 W, u32 H, u32 g)
{ DEV_SCOPE();
    u32 b, ga = g == 5u ? 0u : g, go = ga ? 0u : 1u, m = ga ? 1u : 0u;   /* (the active mode; the other: CHEAP <-> QUALITY / the active 80 x 45 mode) */
    if (seam_ccmpq) { seam_ccmpq = 0; sc_cmp = 1; }
    if (sc_cmp == 1u || (sc_cmp == 2u && seam_ccmp[0] != occ_frame_no)) {   /* (capture: the next frame; again if a frame went by without a post) */
        sc_cmp = 2; seam_ccmp[0] = occ_frame_no + 1u; seam_ccmp[1] = 2u << 16 | m << 24;
        return 1;
    }
    if (sc_cmp != 2u) return 0;
    if (!sc_target(m)) return 1;
    sc_dec = SC_DEC(ga); sc_dec2 = SC_DEC(go);
    b = ((m ? SC_CP * SC_CH : SC_QP * SC_QH) + 0xFFFu) & ~0xFFFu;      /* (the other mode's size) */
    if (!(sc_va2 = se_dvalloc(b, 0x404u))) { sc_cmp = 0; seam_cst[SC_AFAIL]++; return 1; }   /* (the transient target is dev memory, dv_mem; freed by dv_contig_free) */
    sc_vab2 = b;
    gsurf_hdr(&sc_dst2, GS_SURFACE, GS_LIN_A8R8G8B8, sc_va2, m ? SC_CW : SC_QW, m ? SC_CH : SC_QH, m ? SC_CP : SC_QP);
    if (!se_bown) { gspan_begin(GSPAN_AA1(7)); se_rec[gs_set] |= 1u << 7; sc_spm[gs_set] = 7u; }   /* (no span under a burst) */
    sc_draw(W, H, 0, ga, 0, SC_NPASS(ga)); sc_swap(); sc_draw(W, H, 0, go, 0, SC_NPASS(go)); sc_swap();
    if (!se_bown) gspan_end(GSPAN_AA1(7));
    if (!(sc_fe = se_repk(SC_SLOT))) { dv_contig_free(sc_va2, b); sc_va2 = 0; sc_cmp = 0; return 1; }   /* (the GPU never saw it: free) */
    sc_out = 1; sc_wt = 0; sc_isf = occ_frame_no ? occ_frame_no : 1u; sc_cmp = 3; sc_irows();
    seam_ccmp[1] = (seam_ccmp[1] & 0xFF00FFFFu) | 3u << 16;
    return 1;
}
#endif
SE_NI void sc_post(u32 W, u32 H, u32 rt)
{
    u32 var = SC_CTR >> 16 & 3u, g = 0, gd = 0, m, k0 = 0, k1 = 1;
#ifdef DETCTR
    g = sc_gmode(); gd = g == 5u ? 0u : g;                            /* (HIER: the coarse grid is CHEAP) */
#endif
    m = gd ? 1u : 0u;
    if (SC_CTR & 2u) return;
#ifdef DETCTR
    if ((SC_CTR & 4u) && sc_va) sc_dbg(H, rt);
#endif
    if (sc_gmode() == 5u) sc_hpost(W, H);                              /* (HIER: the refine of this frame's candidates) */
    sc_poll();
    if (sc_out) { SC_T(seam_cst[SC_LATE]++); return; }
#ifdef DETCTR
    if ((seam_ccmpq || sc_cmp == 1u || sc_cmp == 2u) && sc_cmppost(W, H, g)) return;
#endif
    if (occ_frame_no - sc_isf < SC_EVERY && sc_isf) return;
    if (!sc_target(m)) return;
#ifdef DETCTR
    k1 = SC_NPASS(gd);
    sc_dec = SC_DEC(gd);
#endif
#ifdef DETCTR                                                            /* (#796: the contrast GPU spans, 7 here and 6 in sc_hpost, are a --det-ctr build's) */
    if (!se_bown) { gspan_begin(GSPAN_AA1(7)); se_rec[gs_set] |= 1u << 7; sc_spm[gs_set] = (u8)gd; }   /* (no span under a burst; read by xbx: seam_cst SC_GN / SC_GUS) */
#endif
    sc_draw(W, H, var, gd, k0, k1);
#ifdef DETCTR
    if (!se_bown) gspan_end(GSPAN_AA1(7));
#endif
    (void)rt; (void)k0; (void)k1;
    if (!(sc_fe = se_repk(SC_SLOT))) { SC_T(seam_cst[SC_ARMF]++); return; }   /* (no report: nothing to wait for; the next frame issues again) */
    sc_out = 1; sc_wt = 0; sc_isf = occ_frame_no ? occ_frame_no : 1u; sc_irows();
#ifdef SC_FRESH
    sc_refpending = seam_ctrref && sc_refn;  /* snapshots are from this issue's scene, evaluated after its fenced read */
#endif
    SC_T(seam_cst[SC_ISS]++);
}
/* the contrast of a screen rect (0..1, v down): 0..255; 255 = no fresh grid (neutral) */
SE_HOT SE_NI u32 sc_q(float u0, float v0, float u1, float v1)
{
    s32 x0, x1, y0, y1;
    u32 k = 0, x, y, w, sum = 0, mx = 0, n;
    const u8 *m, *q;
#ifdef SC_FRESH
    if (!sc_refquery && sc_ok) {
        sc_fuse();
        if (seam_ctrreproj) {
            float r[4] = { u0, v0, u1, v1 }; u32 t = rdtsc32(), ok = sc_reproject(r);
            seam_cfresh[CF_REPROJ] += sc_fus16(rdtsc32() - t); seam_cfresh[CF_REPROJN]++;
            if (!ok) return 255u;
            u0 = r[0]; v0 = r[1]; u1 = r[2]; v1 = r[3];
        }
    }
#endif
    if (!sc_ok || occ_frame_no - sc_rdf > SC_STALE) { SC_T(seam_cst[SC_NODATA]++); return 255u; }
    if (!(u1 > 0.0f && v1 > 0.0f && u0 < 1.0f && v0 < 1.0f)) return 255u;   /* (off screen / NaN: neutral) */
    x0 = u0 > 0.0f ? (s32)(u0 * (float)sc_gw) : 0; x1 = u1 < 1.0f ? (s32)(u1 * (float)sc_gw) : (s32)sc_gw - 1;
    y0 = v0 > 0.0f ? (s32)(v0 * (float)sc_gh) : 0; y1 = v1 < 1.0f ? (s32)(v1 * (float)sc_gh) : (s32)sc_gh - 1;
    while (k < 3u && (x1 - x0 >= 4 || y1 - y0 >= 4)) { x0 >>= 1; x1 >>= 1; y0 >>= 1; y1 >>= 1; k++; }
    w = sc_dw[k];
    m = (const u8 *)sc_cb + sc_off[k]; q = k ? m + w * sc_dh[k] : m;
    for (y = (u32)y0; y <= (u32)y1; y++)
        for (x = (u32)x0; x <= (u32)x1; x++) { sum += m[w * y + x]; mx = sc_max(mx, q[w * y + x]); }
    n = (u32)(x1 - x0 + 1) * (u32)(y1 - y0 + 1);
    return (sum / n + mx + 1u) >> 1;
}
/* the API for other consumers (the governor later): rc = { u0, v0, u1, v1 } (screen, 0..1, v down) -> 0..255 (255 = no fresh grid) */
/* sem_record: the penalty (0..PMAX steps) of the record being made - sphere s (world centre, radius), the instance key (part, the object's
 * node array objn, ); 0 when weighting is off. EMA + hysteresis per instance (see the header) */
/* ---- round 8, HIER (grid mode 5): the coarse grid is CHEAP; records whose coarse reading is not clearly high (c < SC_HI + 16) are
 * candidates; this frame's SC_HN largest (by priority) are REFINED in this frame's sc_post: each gets a 4 x 4-pixel tile of a 64 x 4
 * target (1 KB, its own report slot 0xFF5); tile pixel (i, j) covers the (i, j) quarter-cell of the object's CURRENT screen rect,
 * sampled at COLOUR density (4 passes of a 2 x 2 tap square 8 px apart, CTR_GPS, BLENDOP MAX) on a 16 x 16 px footprint at its centre.
 * When the report is back the tiles are read (8 qwords each) and the object's (mean + max) / 2 written into its instance (refw, rfr):
 * sc_pen uses a refined reading younger than 10 frames instead of the coarse one. The measurement is of the frame its records came
 * from (no reprojection needed); only which objects are refined lags. */
#define SC_HN         16u
#define SC_HSLOT      0xFF5u                 /* (40_gpu_timing.asm registry) */
struct sc_hc { struct sc_in *e; u32 key; u32 pri; float r[4]; };
#define sc_hcl        ((struct sc_hc *)(sc_cb + SC_OHC))   /* (reuses the cached block in every flavour) */
#define sc_hpl        ((struct sc_hc *)(sc_cb + SC_OHP))
static u32 sc_hcn, sc_hcf, sc_hpn, sc_hout, sc_hwt, sc_hfe, sc_hva;
static struct gsurf sc_hdst;
SE_NI void sc_hcand(struct sc_in *e, const float *s, u32 pri)
{
    float c[3], iw, hu, hv, cu, cv;
    u32 i, k = 0;
    if (sc_hcf != occ_frame_no) { sc_hcf = occ_frame_no; sc_hcn = 0; }
    for (i = 0; i < 3u; i++) { const float *R = se_rows[i == 2u ? 3u : i]; c[i] = R[0] * s[0] + R[1] * s[1] + R[2] * s[2] + R[3]; }   /* (THIS frame) */
    if (!(c[2] > 1e-4f)) return;
    iw = 0.5f / c[2]; cu = 0.5f + c[0] * iw; cv = 0.5f - c[1] * iw; hu = s[3] * sc_rn[0] * iw; hv = s[3] * sc_rn[1] * iw;
    if (!(cu + hu > 0.0f && cv + hv > 0.0f && cu - hu < 1.0f && cv - hv < 1.0f)) return;
    if (sc_hcn < SC_HN) k = sc_hcn++;
    else { for (i = 1; i < SC_HN; i++) if (sc_hcl[i].pri < sc_hcl[k].pri) k = i; if (sc_hcl[k].pri >= pri) return; }
    sc_hcl[k].e = e; sc_hcl[k].key = e->key; sc_hcl[k].pri = pri;
    sc_hcl[k].r[0] = cu - hu; sc_hcl[k].r[1] = cv - hv; sc_hcl[k].r[2] = cu + hu; sc_hcl[k].r[3] = cv + hv;
}
SE_NI void sc_hread(void)
{
    u32 i, y, k;
#ifdef SC_FRESH
    u32 ft = rdtsc32();
#endif
#ifdef TELEM
    u32 t0 = rdtsc32();
#endif
    for (i = 0; i < sc_hpn; i++) {
        u32 mx = 0, sum = 0;
        for (y = 0; y < 4u; y++) {
            const volatile sc_q8 *q = (const volatile sc_q8 *)(sc_hva + 256u * y + 16u * i);
            union { sc_q8 v[2]; u8 b[16]; } t;
            t.v[0] = q[0]; t.v[1] = q[1];
            for (k = 0; k < 16u; k += 4u) {
                u32 v = sc_max(sc_max(t.b[k], t.b[k + 1u]), sc_max(t.b[k + 2u], t.b[k + 3u])), c = sc_gt[v];
                sum += c; mx = sc_max(mx, c);
            }
        }
        if (sc_hpl[i].e->key == sc_hpl[i].key) { sc_hpl[i].e->refw = (u8)((sum / 16u + mx + 1u) >> 1); sc_hpl[i].e->rfr = (u16)occ_frame_no; }
    }
    __builtin_ia32_emms();
#ifdef SC_FRESH
    seam_cfresh[CF_HCPU] += sc_fus(rdtsc32() - ft);
#endif
    SC_T(seam_cst[SC_HOBJ] += sc_hpn);
    SC_T({ u32 us = tl_us(rdtsc32() - t0); if (us > seam_cst[SC_HRUS]) seam_cst[SC_HRUS] = us; });
}
SE_NI void sc_hpoll(void)
{
    if (!sc_hout) return;
    if (((volatile const u32 *)sc_hfe)[3] == 0xFFFFFFFFu) { if (++sc_hwt > SC_TMAX) sc_hout = 0; return; }
    sc_hout = 0; sc_hread();
}
SE_NI void sc_hpost(u32 W, u32 H)
{
    float xy[4], tc[16];
    u32 i, k, s;
    sc_hpoll();
    if (sc_hout || sc_hcf != occ_frame_no || !sc_hcn || !sc_cb) return;
    if (!sc_hva) {
        if (!(sc_hva = se_kalloc(0x1000u, 0x404u))) { SC_T(seam_cst[SC_AFAIL]++); return; }
        gsurf_perm_bytes += 0x1000u;
        gsurf_hdr(&sc_hdst, GS_SURFACE, GS_LIN_A8R8G8B8, sc_hva, 64u, 4u, 256u);
    }
#ifdef DETCTR
    if (!se_bown) { gspan_begin(GSPAN_AA1(6)); se_rec[gs_set] |= 1u << 6; }   /* (AA1(6) is burst.c's final-copy span under a burst) */
#endif
    TF_SETRT((u32)&sc_hdst, 0);
    GC_SETRS(TF_RS_FOG, 0); GC_SETRS(TF_RS_CULL, 0);
    GC_SETRS(TF_RS_ZEN, 0); GC_SETRS(TF_RS_ZWRITE, 0); GC_SETRS(TF_RS_ZFUNC, TF_CMP_ALWAYS);
    GC_SETRS(TF_RS_SEN, 0); GC_SETRS(TF_RS_OCULL, 0); GC_SETRS(TF_RS_SCULL, 0);
    GC_SETRS(TF_RS_ATEST, 0); GC_SETRS(TF_RS_ABLEND, 0); GC_SETRS(TF_RS_CWRITE, 0x01010101u);
    gpu_ps_program(se_ps_ctrg);
    for (s = 0; s < 4u; s++) tf_stage(s, (u32)&se_sc, 2u);           /* (all 4 stages bound) */
    gquad_fvf(4);
    for (k = 0; k < 4u; k++) {
        if (k == 1u) { GC_SETRS(TF_RS_ABLEND, 1); GC_SETRS(TF_RS_SRCBLEND, 1u); GC_SETRS(TF_RS_DSTBLEND, 1u); GC_SETRS(TF_RS_BLENDOP, 0x8008u); }
        for (i = 0; i < sc_hcn; i++) {
            float x0 = sc_hcl[i].r[0] * (float)W, y0 = sc_hcl[i].r[1] * (float)H, x1 = sc_hcl[i].r[2] * (float)W, y1 = sc_hcl[i].r[3] * (float)H;
            float ox = 0.25f * (x1 - x0) * 0.5f - 8.0f, oy = 0.25f * (y1 - y0) * 0.5f - 8.0f;   /* (the 16 x 16 footprint at the quarter-cell's centre) */
            xy[0] = (float)(4u * i); xy[1] = 0; xy[2] = (float)(4u * i + 4u); xy[3] = 4.0f;
            for (s = 0; s < 4u; s++) {
                float u = x0 + ox + (float)(2u + 4u * (k & 1u) + 8u * (s & 1u)), v = y0 + oy + (float)(2u + 4u * (k >> 1) + 8u * (s >> 1));
                tc[4u * s] = u; tc[4u * s + 1u] = v; tc[4u * s + 2u] = u + (x1 - x0); tc[4u * s + 3u] = v + (y1 - y0);
            }
            gquad_draw(xy, 0, 4, tc);
        }
    }
    GC_SETRS(TF_RS_ABLEND, 0);
#ifdef DETCTR
    if (!se_bown) gspan_end(GSPAN_AA1(6));
#endif
    if (!(sc_hfe = se_repk(SC_HSLOT))) return;
    for (i = 0; i < sc_hcn; i++) sc_hpl[i] = sc_hcl[i];
    sc_hpn = sc_hcn; sc_hout = 1; sc_hwt = 0; SC_T(seam_cst[SC_HISS]++);
}
/* the instance of key : its entry in the key's 14-way bucket; else an empty entry, else the oldest (*fresh 1). *fresh 2: already
 * claimed this frame (the same part of the same object drawn again): the caller takes no second reading */
SE_NI struct sc_in *sc_inst(u32 key, u32 *fresh)
{
    struct sc_in *b = (struct sc_in *)(sc_cb + SC_OEN) + 14u * ((key * 0x9E3779B1u) >> 27), *o = b;
    u32 k;
    for (k = 0; k < 14u; k++) if (b[k].key == key) { SC_T(seam_cst[SC_IHIT]++); *fresh = b[k].fr == (u16)occ_frame_no ? 2u : 0u; b[k].fr = (u16)occ_frame_no; return b + k; }
    for (k = 1; k < 14u; k++) { struct sc_in *e = b + k; if (o->key && (!e->key || (u16)(occ_frame_no - e->fr) > (u16)(occ_frame_no - o->fr))) o = e; }   /* (an empty entry, else the oldest: only on a miss) */
    SC_T(if (o->key) { seam_cst[SC_IEVC]++; if ((u16)(occ_frame_no - o->fr) <= 1u) seam_cst[SC_ITHR]++; });
    *fresh = 1u;
    o->key = key; o->ema = 255u; o->pen = 0; o->hold = 0; o->fhold = 0; o->refw = 0; o->lastc = 255u; o->peak = 255u; o->rfr = (u16)(occ_frame_no - 1000u); o->spare = 0;   /* (keep lines; the budget's state = drawn, no hold) */
    o->fr = (u16)occ_frame_no;
    return o;
}
/* Hold both rising and falling cuts for the hysteresis interval. A threshold
 * dither must not flip twice in one hold; a rare bright sample must not keep
 * a high cut active indefinitely. */
#ifdef TELEM
u32 seam_ctrh, seam_ctrf, seam_ctrd, seam_ctrl, seam_ctrp;
#define SC_RH         (seam_ctrh ? seam_ctrh : 30u)
#define SC_RF         (seam_ctrf ? seam_ctrf : 8u)
#define SC_RD         (seam_ctrd ? seam_ctrd : 32u)
#define SC_RL         (seam_ctrl ? seam_ctrl : 30u)
#define SC_RP         (seam_ctrp ? seam_ctrp : 2u)
#else
#define SC_RH         30u
#define SC_RF         8u
#define SC_RD         32u
#define SC_RL         30u
#define SC_RP         2u
#endif
SE_AI u32 sc_x16(u32 pmax, u32 e) { return (pmax * 16u * (255u - e) * (255u - e) + 32512u) / 65025u; }
SE_NI u32 sc_step(struct sc_in *e, u32 w, u32 pmax, u32 fresh)
{
    u32 ema = e->ema, pen = e->pen, pk = e->peak, xr, xf, d = SC_RD;
    if ((SC_CTR & 0x80u) || fresh) { ema = (SC_CTR & 0x80u) ? w : 255u; pk = ema; }
    else {
        if (w > ema) ema += (w - ema + 7u) >> 3;
        else ema -= (ema - w + 31u) >> 5;
        pk = pk > SC_RP ? pk - SC_RP : 0u; if (w > pk) pk = w;
    }
    xr = sc_x16(pmax, ema > pk ? ema : pk); xf = sc_x16(pmax, ema);
    if (e->hold) e->hold--;
    if (e->fhold) e->fhold--;
    if (SC_CTR & 0x80u) pen = (xf + 8u) >> 4;
    else if (pen < pmax && !e->hold && xr > sc_min(16u * pen + d, 16u * pmax - 1u)) { pen++; e->hold = (u8)(SC_RH > 255u ? 255u : SC_RH); e->fhold = (u8)(SC_RF > 255u ? 255u : SC_RF); }
    else if (pen && !e->fhold && xf + d < sc_max(16u * pen, d + 4u)) { pen = (xf + 8u) >> 4; e->hold = (u8)(SC_RL > 255u ? 255u : SC_RL); }   /* (pen 1 falls below 4 / 16) */
    if (pen > pmax) pen = pmax;
    e->ema = (u8)ema; e->pen = (u8)pen; e->peak = (u8)pk;
    return pen;
}
#ifdef SC_FRESH
SE_AI u32 sc_weight(u32 c) { return c <= SC_LO ? 0u : c >= SC_HI ? 255u : (c - SC_LO) * 255u / (SC_HI - SC_LO); }
/* Counterfactual ONE STEP from the saved pre-update instance; never mutates a live instance.
 * The new grid and the saved current-camera rect refer to the SAME rendered scene frame.
 * HIER samples are counted separately: a fresh coarse grid has lower density than refinement. */
SE_NI void sc_fref_eval(void)
{ DEV_SCOPE();
    u32 i, t = rdtsc32();
    sc_refquery = 1;
    for (i = 0; i < sc_refn; i++) {
        struct sc_fref *r = sc_refs + i;
        u32 c = sc_q(r->rect[0], r->rect[1], r->rect[2], r->rect[3]), w = sc_weight(c);
        u32 p = sc_step(&r->before, w, r->pmax, r->fresh), dw = w > r->w ? w - r->w : r->w - w;
        seam_cfresh[CF_REFN]++; seam_cfresh[CF_DIFF] += p != r->pen;
        seam_cfresh[CF_RAWDIFF] += ((sc_x16(r->pmax, w) + 8u) >> 4) != ((sc_x16(r->pmax, r->w) + 8u) >> 4);
        seam_cfresh[CF_WSUM] += dw; seam_cfresh[CF_WMOV] += dw >= 64u;
        seam_cfresh[CF_REFHIER] += r->hier;
        seam_cfresh[CF_REFHDIFF] += r->hier && p != r->pen;
        seam_cfresh[CF_REFFROZEN] += r->frozen;
    }
    sc_refquery = sc_refpending = sc_refn = 0;
    seam_cfresh[CF_REFUS] += sc_fus(rdtsc32() - t);
}
/* Save a rotating quarter of eligible part-instance records against this issue's scene. */
SE_NI void sc_fsave(struct sc_in *e, const float *s, u32 w, u32 pen, u32 pmax, u32 fresh, u32 hier, u32 frozen)
{ DEV_SCOPE();
    u32 i;
    /* Rotate a one-in-four subset (bounded to 48), including each part separately. */
    if (seam_ctrref && !sc_refpending && ((sc_refseen++ + occ_frame_no) & 3u) == 0u && sc_refn < 48u) {
        struct sc_fref *r = sc_refs + sc_refn;
        float z[3], inv;
        for (i = 0; i < 3u; i++) { const float *a = se_rows[i == 2u ? 3u : i]; z[i] = se_dot3(a, s) + a[3]; }
        inv = z[2] > 1e-4f ? 0.5f / z[2] : 0.0f;
        if (inv > 0.0f) {
            float u = 0.5f + z[0] * inv, v = 0.5f - z[1] * inv, h = s[3] * sc_rn[0] * inv, j = s[3] * sc_rn[1] * inv;
            r->rect[0] = u - h; r->rect[1] = v - j; r->rect[2] = u + h; r->rect[3] = v + j;
            if (u + h > 0.0f && v + j > 0.0f && u - h < 1.0f && v - j < 1.0f) {
                r->before = *e; r->fresh = fresh; r->pmax = pmax;
                r->w = w;
                r->hier = hier; r->frozen = frozen;
                { struct sc_in copy = *e; r->pen = frozen ? pen : sc_step(&copy, w, pmax, fresh); }
                sc_refn++;
            }
        }
    }
}

#endif
static struct sc_in *sc_li;                  /* the instance sc_pen used last (0: none - weighting / the service off, no block yet): the
                                              * GEAA BUDGET keeps its per-object shed state in the instance's spare byte (seam_model.c sb_obj) */
SE_NI u32 sc_pen(const float *s, const u8 *part, u32 objn, u32 pri)
{
    float c[3], iw, hu, hv, cu, cv;
    u32 i, w, cr = 0, pen, old, fresh, pmax = (SC_CTR >> 8 & 255u) ? (SC_CTR >> 8 & 15u) : SC_PDEF;
    struct sc_in *e;
#ifdef TELEM
    u32 t0 = rdtsc32();
#endif
    u32 key = (u32)part ^ objn * 0x9E3779B1u;
    SC_T(sc_flip = 0);
    sc_li = 0;
    if (!sc_cb) return 0;
    if (SC_CTR & 3u) { if (se_tim) sc_li = sc_inst(key, &fresh); return 0; }   /* (weighting / service off - the budget still needs the instance) */
    e = sc_li = sc_inst(key, &fresh); old = e->pen;
    if (fresh > 1u) return old;                                       /* (one reading per instance and frame) */
#ifdef SC_FRESH
    seam_cfresh[CF_RECN]++;
#endif
    if (fresh) SC_T(seam_cst[SC_NEW]++);
#ifdef SC_FRESH
    if (seam_ctrreproj) {
        for (i = 0; i < 3u; i++) { const float *r = se_rows[i == 2u ? 3u : i]; c[i] = se_dot3(r, s) + r[3]; }
    } else
#endif
    for (i = 0; i < 3u; i++) c[i] = sc_grow[i][0] * s[0] + sc_grow[i][1] * s[1] + sc_grow[i][2] * s[2] + sc_grow[i][3];   /* (the grid's frame) */
    iw = c[2] > 1e-4f ? 0.5f / c[2] : 0.0f;
    cu = 0.5f + c[0] * iw; cv = 0.5f - c[1] * iw; hu = s[3] * sc_grn[0] * iw; hv = s[3] * sc_grn[1] * iw;
#ifdef SC_FRESH
    if (seam_ctrreproj) { hu = s[3] * sc_rn[0] * iw; hv = s[3] * sc_rn[1] * iw; }
#endif
    if ((sc_fast
#ifdef SC_FRESH
        && !seam_ctrmotion
#endif
        ) || !(iw > 0.0f) || !(cu + hu > 0.0f && cv + hv > 0.0f && cu - hu < 1.0f && cv - hv < 1.0f)) {   /* no reading: keep */
#ifdef SC_FRESH
        if (sc_fast && !seam_ctrmotion) seam_cfresh[CF_FROZEN]++;
        /* These records KEEP their actual penalty; the fresh alternative still takes one step. */
        sc_fsave(e, s, 255u, e->pen, pmax, fresh, 0u, 1u);
#endif
        SC_T(seam_cst[sc_fast ? SC_FRZ : SC_OFFS]++);
        return e->pen;
    }
    cr = w = sc_q(cu - hu, cv - hv, cu + hu, cv + hv);
    if (sc_gmode() == 5u) {                                           /* HIER: a fresh refined reading replaces the coarse one; candidates */
        if ((u16)(occ_frame_no - e->rfr) <= 10u) cr = w = e->refw;
        else if (w < SC_HI + 16u) sc_hcand(e, s, pri);
    }
    SC_T(if (!fresh && (cr > e->lastc + 3u || cr + 3u < e->lastc)) seam_cst[SC_RCH]++);   /* (round 10: the READING moved >= 4 units: noise vs rule) */
    e->lastc = (u8)(cr < 255u ? cr : 255u);
    w = w <= SC_LO ? 0u : w >= SC_HI ? 255u : (w - SC_LO) * 255u / (SC_HI - SC_LO);
#ifdef SC_FRESH
    sc_fsave(e, s, w, e->pen, pmax, fresh,
             sc_gmode() == 5u && (u16)(occ_frame_no - e->rfr) <= 10u, 0u);
#endif
    pen = sc_step(e, w, pmax, fresh);
#ifdef SC_FRESH
    if (pen != old && !fresh) seam_cfresh[CF_FLIPS]++;
#endif
    if (pen != old && !fresh) { SC_T(seam_cst[SC_FLIP]++); SC_T(sc_flip = 1); }
#ifdef TELEM
    seam_cst[SC_QN]++; seam_cst[SC_QCY] += tl_us((rdtsc32() - t0) << 4);   /* (1/16 us) */
    seam_cst[SC_REC]++; seam_cst[SC_PSUM] += pen; if (pen) seam_cst[SC_PEN]++;
#ifdef DETCTR
    seam_cfm[sc_gmode()][1]++; if (sc_flip) seam_cfm[sc_gmode()][0]++;
    if (sc_cmp == 2u && seam_ccmp[0] == occ_frame_no && (seam_ccmp[1] & 255u) < SC_DN) { DEV_SCOPE();   /* (the comparison's records: their rects) */
        u32 j = seam_ccmp[1] & 255u, *d = seam_ccmp + 2u + 3u * j;
        sc_crc[j][0] = cu - hu; sc_crc[j][1] = cv - hv; sc_crc[j][2] = cu + hu; sc_crc[j][3] = cv + hv;
        d[0] = (u32)part; d[1] = pri & 255u; d[2] = 0; seam_ccmp[1]++;
    }
    if (seam_cdump[0] == occ_frame_no && (seam_cdump[1] >> 8) < SC_DN) { DEV_SCOPE();   /* (the dump: this frame's first SC_DN weighted records) */
        u32 *d = seam_cdump + 2u + 2u * (seam_cdump[1] >> 8);
        d[0] = (u32)part; d[1] = cr | w << 8 | pen << 16 | (pri & 255u) << 24;
        seam_cdump[1] += 256u;
    }
#endif
#endif
    return pen;
}
#if defined(TELEM) || defined(PLAYTEST)
/* the line colour of the draws that follow (the debug mask PS, stage 0's c0 = col; 1 = the normal SEAM line PS). Shared by 068's
 * penalty outlines and the GEAA debug colours (seam_model.c SDB_*). sc_lcol: the colour now (0 = unknown: reset per frame by sem_draw). */
static u32 sc_lcol;
SE_NI void sc_dcol(u32 col)
{ DEV_SCOPE();
    if (col == sc_lcol) return;
    sc_lcol = col;
    if (col == 1u) { gpu_ps_program(se_ps_p1); return; }
    se_ps_mask[10] = col;
    gpu_ps_program(se_ps_mask);
}
#endif
#ifdef DETCTR
/* debug (ctr bit 5): the model lines of a record in a flat colour by its penalty (green pen 0 .. red pen PMAX; blue: not weighted -
 * first person / unknown size / eye inside), so the owner sees which objects are ranked down. sem_draw calls it per record; the mask
 * PS (no texture, NONE on all stages) with stage 0's c0 = the colour */
SE_NI void sc_lines(u32 fl, u32 pri)
{ DEV_SCOPE();
    u32 pen = fl >> 4 & 15u, pm = (SC_CTR >> 8 & 15u) ? (SC_CTR >> 8 & 15u) : SC_PDEF, k, col;
    if (!pen || (pri & 255u) >= 200u) col = 1u;                       /* (not ranked down: the normal SEAM line PS) */
    else { k = pen >= pm ? 255u : 96u + pen * 159u / pm; col = 0xFF000000u | k << 16 | k; }   /* magenta, dim (pen 1) .. full (pen PMAX) */
    sc_dcol(col);
}
#endif

