/* , included by seam.c: all owned memory is CPU-only. Node matrices are
 * composed into inline constants; indices are copied into the push buffer. Thus
 * none of this arena or the two-frame ring is ever referenced by the GPU. */
#include "helpers.h"
#define SEM_PARTS 256u                        /* Stock arena is 2 MiB; recorded model parts must fit alongside other arena users. */
#define SEM_NODES 0x10000u
#define SEM_FPMAX 32u                         /* first-person records per frame (weapon + arms parts) */
struct sem_part;
/* fl = SEM_FL_* | the FP rows' slot << 8; sph = the object's bounding sphere (ctx +0xAC centre, +0xB8 radius; world) */
struct sem_rec { const u8 *part; u32 vb, data, stride, nn, nodes; struct sem_part *model; u32 fl; float sph[4]; };   /* stride: 32 | the priority << 8 | an object hash << 16 */
#define SEM_FL_FP     1u                      /* a first-person draw (weapon or arms model): drawn with its own rows (/ 059) */
#define SEM_FL_ARMS   2u                      /* the arms submission (else the weapon) */
#define SEM_FL_TR     4u                      /* a transparent draw (shader types 5..10): silhouettes only */
#define SEM_FL_SIL    8u                      /* the GEAA BUDGET's interior shed: silhouettes and open edges only (sem_lod's crease rule forced) */
/* , the GEAA DEBUG COLOURS (telem / playtest; release: SDB 0, compiled out): seam_dbg bit 2 (telem `seam set dbg 4`, playtest ini
 * geaa_debug=1) = MAGENTA the records the GEAA budget may shed (eligible: contrast / distance), ORANGE what it sheds (whole records - recorded
 * only to be drawn - and the creases of the interior shed), CYAN a box around a record whose data is not resident (no table / edge VB yet:
 * building, streaming, evicted); bit 3 (dbg 8, geaa_debug=2) = the path tint: GREEN lines drawn by S-HYB, WHITE by S-CPU (BSP: S-CPU). */
#define SEM_FL_ELIG   0x10000u                /* (debug) the GEAA budget may shed this record */
#define SEM_FL_DSHED  0x20000u                /* (debug) shed by the budget: recorded only to be drawn ORANGE */
#define SEM_FL_NORES  0x40000u                /* (debug) its part's data is not resident: the CYAN box */
#if defined(TELEM) || defined(PLAYTEST)
#define SDB           (SE_DBG & 12u)
#else
#define SDB           0u
#endif
#define SDB_CLS       (SDB & 4u)
#define SDB_TINT      (SDB & 8u)
#define SDB_ORANGE    0xFFFF8000u
#define SDB_MAGENTA   0xFFFF00FFu
#define SDB_CYAN      0xFF00FFFFu
#define SDB_GREEN     0xFF00FF00u
#define SDB_WHITE     0xFFFFFFFFu
#define SEM_TRMAX     32u                     /* transparent records per frame an opaque draw is compared with (merge) */
struct sem_frame { u32 n, used, nfp; struct sem_rec rec[SEM_PARTS]; u8 nodes[SEM_NODES]; float fprow[SEM_FPMAX][4][4]; u32 ntr; u16 trl[SEM_TRMAX]; };
static struct sem_frame *sem_frames, *sem_frame;
/* , the NODE BLOCK in sem_frame->nodes (52 B per node, as before): Halo's own three constant rows of the node (0x7E530's
 * conversion of the real_matrix4x3 {s, fwd, left, up, pos}: row k = (s fwd.k, s left.k, s up.k, pos.k), what the GPU draws with at
 * hw 60 + 3n) in words 0..11, then the scale s (word 12: the camera-in-node-space division and the matrix sanity check need it exactly).
 * Filled from Halo's upload buffer 0x278258 when nup_hook's stamp g_nup (40_gpu_timing.asm) is this draw's upload (SEM_NB_CAP), else
 * converted from the matrices with sems_rows (= 0x7E530, bit-identical: emu_gpu 114c). seam_mcoff 1 (every flavour, a word like
 * seam_tcoff; telem `seam set mcoff 1`) forces the conversion. g_nup = {upload sequence, ctx, node array, n} of Halo's LAST upload. */
#define SEM_NB        13u
#define SEM_NB_HALO   ((const u32 *)0x278258u)   /* Halo's row buffer: 44 nodes (0x278258 .. 0x278A97; the next global is 0x278A98) */
#define SEM_NB_CAPN   44u
u32 g_nup[4], seam_mcoff;
static u32 sem_nseq0, sem_cseq;               /* the upload sequence at this frame's se_model_begin; the previous record's captured upload (0: none) */
/* the record's priority base is a function of its sphere, the FP / TR bits and the frame's window rows only: the parts of one
 * object (same sphere) compute it once. sem_pk = the last key (sphere words, FP | TR; [4] ~0: none this frame), sem_pbp = its priority
 * | 256 (the weighted branch: contrast + budget follow) | 512 (sem_bsmall), sem_pdd its squared distance (|row 0|^2 and |row 3|^2 of the window rows come from se_nw, set once per window in seam_frame_begin) */
static u32 sem_pk[5], sem_pbp; static float sem_pdd;
SE_NI void sems_rows(const float *m, float *o);
static u32 sem_slot, sem_frame_no, sem_lists;
u32 seam_rigid_us, seam_rigid_n;
/* (appended): SCR build scratch refused (the kernel / memory: rigid + skinned builds), ARF a table refused by the arena budget,
 * RETRY builds deferred by the backoff (a part whose build failed for memory waits SEM_RETRY frames), NEAR model lines failing the line
 * guard and still dropped, CLIP lines clipped to the guard and drawn from the clip ring, TREC transparent draws recorded (silhouettes only),
 * TDUP draws merged into an earlier record of the same part + VB + node matrices (a shield pass over the body), ABUILD tables built with
 * alpha-safe edges, AKEEP / ADROP their edges kept / dropped by the base map's alpha, ANR alpha parts deferred (the base map's pixels not
 * resident) or refused (a format without a sampler), AMIS draws of a part whose table was filtered with another base map.
 * (appended): USED / PEAK are now the resident TABLE bytes (live chunks) and their peak; POOL the pool's bytes (table blocks +
 * part records), PCAP the table pool's byte cap (sem_pcap), EVICT tables evicted (LRU), EVUN of them not saved in the .smm (rebuilt when
 * seen again), CMPT block compactions, CMB bytes moved by them, PFULL allocations refused after eviction (everything left is in use this /
 * the previous frame, or the kernel / arena refused a block), RBLD builds of a part that had a table before, BIG tables refused (over 16384 faces);
 * streaming (stage 3): SHIT tables read from the .smm, SMISS table builds started (no usable disk copy), SBYTES bytes streamed, SUS / SMAX
 * stream us total / longest single table, SFAIL streams failed (read / checksum / structure: rebuilt), SWAIT stream requests deferred
 * (the frame's byte / time budget, Halo's precache). EVUN = evicted tables that were not saved (they rebuild). */
enum { SR_REC, SR_CAP, SR_SKIN, SR_MOVED, SR_ALPHA, SR_BAD, SR_TEST, SR_DRAW,
       SR_US, SR_USMAX, SR_FRAMES, SR_USED, SR_PEAK, SR_HIT, SR_MISS, SR_BUILD,
       SR_EDGES, SR_NCAP, SR_WRITE, SR_WFAIL, SR_VERIFY, SR_CULL,
       SR_SCR, SR_ARF, SR_RETRY, SR_NEAR, SR_CLIP, SR_TREC, SR_TDUP, SR_ABUILD, SR_AKEEP, SR_ADROP, SR_ANR, SR_AMIS,
       SR_NODES, SR_PROJ, SR_DRAWS, SR_CONST, SR_LODN, SR_LODS,
       SR_POOL, SR_PCAP, SR_EVICT, SR_EVUN, SR_CMPT, SR_CMB, SR_PFULL, SR_RBLD, SR_BIG, SR_SHIT, SR_SMISS, SR_SBYTES, SR_SUS, SR_SMAX, SR_SFAIL, SR_SWAIT,
       SR_SHED, SR_SHEDF, SR_BQ, SR_TCHIT, SR_TCREC, SR_TCSKIP, SR_USSEL, SR_USDRAW,
       SR_TCSMALL, SR_TCCOOL, SR_TCIN, SR_TCFULL, SR_BATL, SR_BATF,
       SR_KEPT, SR_OFFS,
       SR_AISS, SR_ADONE, SR_AINFL, SR_AINMAX, SR_ALATF, SR_ALATUS, SR_AIUS, SR_FUS, SR_WCH, SR_WUSMAX, SR_WWAIT,
       SR_BWAIT, SR_BOVER, SR_BUSMAX, SR_LDEF, SR_LWHY,
       SR_BNEW, SR_BEVUN, SR_BHASH, SR_BAMAP, SR_BSF, SR_BEMPTY, SR_BFAIL, SR_PNEW, SR_PBIND,
       SR_WUSB, SR_WUSW, SR_WUSF, SR_WUSH, SR_WPLAY, SR_WPLAYUS,
       SR_BAGED, SR_BWMAX, SR_BWNOW,             /* BAGED builds admitted by age (sem_aged, ); TELEM: BWMAX the longest wait of a part for its build
                                                   * (frames), BWNOW parts that waited in the last frame */
       SR_HCL, SR_HFRONT, SR_HBACK, SR_HOUT, SR_HSKIP, SR_HFACE,   /* (rigid clusters): HCL clusters tested against the eye, HFRONT / HBACK found all front / all
                                                   * back, HOUT dropped by the frustum, HSKIP edges of full passes never touched, HFACE face distances not computed */
       SR_NDREC, SR_BNEWP,                       /* NDREC records drawn WITHOUT data (no table / edge VB: no lines; per part the longest run is BWMAX,
                                                   * streams included), BNEWP reserved (no first-appearance exemption) */
#ifdef TELEM
       SR_CHIT, SR_CMISS, SR_CSHR, SR_CBAD,      /* (TELEM only, SEM_T; not in the other flavours' seam_rst): node blocks copied from Halo's upload (CHIT) / converted (CMISS: no matching stamp, n > 44,
                                                   * seam_mcoff); CSHR records sharing the previous record's block by the upload sequence (no compare);
                                                   * CBAD captured nodes whose rows differ from sems_rows of the draw's matrices */
#endif
       SR_NST };   /* (TELEM only: the writer's max us per kind of step - begin (directory
                                                   * scan, free space, open) / write / flush / header -, its steps in gameplay frames (0 unless seam_wmode 1) and their max us) */     /* (TELEM only: why a table build (rigid or skinned) was started -
                                   * BNEW the part never had a table, BEVUN its table was evicted unsaved, BHASH the .smm entry did not match the geometry, BAMAP another
                                   * base map (once per part), BSF its stream failed; how it ended - BEMPTY kept, but no edge (an empty table: state 1, no chunk), BFAIL
                                   * no table (scratch / arena / pixels not resident: retried after 64 frames; bad / big: never); the lookup - PNEW a part record created
                                   * (seen for the first time, not in the .smm), PBIND an .smm entry bound to its part (geometry checked)) */   /* (appended; TELEM only, see SEM_T): AISS / ADONE .smm reads issued / completed,
                                   * AINFL / AINMAX reads in flight now / the most at once, ALATF / ALATUS the longest table stream, first issue to resident, in
                                   * frames / us, AIUS the longest single NtReadFile issue call (us: small = the kernel really queues it), FUS the most us of
                                   * stream + build + write work in one frame, WCH / WUSMAX the .smm writer's steps / its longest step (us), WWAIT steps it
                                   * waited (no slack, reads in flight), BWAIT builds refused by the frame budget (estimate), BOVER builds over a whole
                                   * frame's budget admitted alone (pause / level start / slack), BUSMAX the longest build (us), LDEF frames the .smm load
                                   * was deferred, LWHY why (1 Halo's precache, 2 the BSP writer, 4 fx_corrupt, 8 reads in flight) */   /* (round 5: KEPT rigid edges that passed the face test (projected, classed), OFFS of them dropped because both ends are
                                   * outside one side of the frustum; Hardware: 3055 / 297 per frame on the b30 beach) */   /* (why a node took the full pass without a list: TCSMALL under 12 / over 4096 edges, TCCOOL its
                                              * last list lasted under 3 frames (a moving node: 16 frames without one), TCIN the camera inside / too near its sphere, TCFULL the list
                                              * pool; BATL rigid lines drawn through the batch (seam_mbat), BATF the batch's draws-outs (flushes) */   /* (USSEL / USDRAW, us of the
                                              * rigid path in the selection (list lookup + sem_select) / in the uploads + draws (se_lines, clip draws); US - both = compose, cull, record) */   /* (appended after 062); SHED records not drawn because the frame's model budget (seam_mbud) ran out
                                              * (the smallest on screen), SHEDF frames in which that happened, BQ tables built / streamed by the best-first queue,
                                              * TCHIT rigid nodes selected from a cached test list, TCREC test lists recorded, TCSKIP edges those nodes did not walk */   /* (appended): NODES rigid nodes selected (sem_select calls), PROJ vertex
                                                   * projections computed (memo misses), DRAWS draw calls, CONST constant rows uploaded by the
                                                   * rigid / FP-rigid draws, LODN nodes drawn without creases (screen radius under loda),
                                                   * LODS edges skipped by the length LOD (projected length under ~lodl px) */
u32 seam_rst[SR_NST];
/* the skinned / first-person block (the seam status 'skin' block; counted like seam_rst: telem always, else while measuring).
 * REC skinned draws recorded, FP first-person draws recorded (any kind), BIG objects over 64 nodes skipped, BUILD / EDGES / NBAT skinned
 * tables built, their kept edges and node-set batches, BAD tables refused (format), PARTS skinned part draws selected, NODES node
 * matrices composed, BATCH batches drawn, BSKIP batches skipped (a node outside the object's count), TEST edges tested, DRAW lines,
 * CONST constant rows uploaded for LV-S, CULL parts under the screen-size threshold (ADAPTIVE step 1), FPRIG / FPSKIN first-person
 * draws on the rigid / skinned path, FPBAD first-person draws dropped (rows not the window's x / y / w rows), EXACT silhouettes only the
 * exact clip-space test of deforming faces found (the 2 deg bind-plane test missed them), US / USMAX / FRAMES CPU. */
enum { SK_REC, SK_FP, SK_BIG, SK_BUILD, SK_EDGES, SK_NBAT, SK_BAD, SK_PARTS, SK_NODES, SK_BATCH, SK_BSKIP, SK_TEST, SK_DRAW, SK_CONST,
       SK_CULL, SK_FPRIG, SK_FPSKIN, SK_FPBAD, SK_EXACT, SK_US, SK_USMAX, SK_FRAMES, SK_SCR, SK_NEAR,
       SK_PROJ, SK_EXACTT, SK_DRAWS, SK_LODN, SK_LODS, SK_FACEX, SK_USSEL, SK_USDRAW, SK_LODI, SK_LOD3, SK_LOD3R, SK_NST };   /* LODI interior
                                                   * edges a silhouette-only S-CPU skinned selection skipped wholesale (the range cut), LOD3 / LOD3R skinned
                                                   * parts / rigid nodes not drawn at level L3 (under seam_lodd px), both paths */   /* (USSEL / USDRAW: us in sems_select (incl. exact tests, projections) / in the LV-S uploads + draws) */   /* (LODN / LODS: as the rigid ones, per skinned part; FACEX: exact face
                                                   * facings computed (one determinant per deforming face per part and frame: the memo sem_fx)) */       /* SCR skinned build scratch refused, NEAR skinned lines failing the line guard (not
                                                   * clipped: dropped). PROJ skinned vertex projections computed (memo misses), EXACTT
                                                   * exact facing tests run (deforming edges the bind planes agree on), DRAWS draw calls */
u32 seam_kst[SK_NST];
u32 seam_skin_us, seam_skin_n;
#define SEM_SK(i) do { if (SE_COUNT) { DET_SCOPE(); seam_kst[i]++; } } while (0)
/* Stable assembly aliases: the overlay never duplicates enum byte offsets. */
void sem_symbols(void)
{
#define SEM_SYM(n) __asm__ volatile(".globl seam_rv_" #n "\n\t.set seam_rv_" #n ", seam_rst + %c0" :: "i"(4u * SR_##n))
    SEM_SYM(REC); SEM_SYM(CAP); SEM_SYM(SKIN); SEM_SYM(MOVED); SEM_SYM(ALPHA); SEM_SYM(BAD);
    SEM_SYM(TEST); SEM_SYM(DRAW); SEM_SYM(USED); SEM_SYM(PEAK); SEM_SYM(HIT); SEM_SYM(MISS); SEM_SYM(NCAP);
#undef SEM_SYM
#define SEK_SYM(n) __asm__ volatile(".globl seam_kv_" #n "\n\t.set seam_kv_" #n ", seam_kst + %c0" :: "i"(4u * SK_##n))
    SEK_SYM(REC); SEK_SYM(FP); SEK_SYM(PARTS); SEK_SYM(TEST); SEK_SYM(DRAW);
#undef SEK_SYM
}
#define SEM_ST(i) do { if (SE_COUNT) { DET_SCOPE(); seam_rst[i]++; } } while (0)
#ifdef DETCTR                                 /* measuring-only statements (release, playtest and a normal dev build: compiled out; --det-ctr only, #779) */
#define SEM_T(x)  DEV_WORK(x)
#else
#define SEM_T(x)  do { } while (0)
#endif
#define SEH SEM_T                              /* the spike explainer's statements (seh_*, below) */
#ifdef DETCTR
static void seh_begin(void);
#endif
#define SEM_TMAX(i, v) SEM_T(if ((v) > seam_rst[i]) seam_rst[i] = (v))
/* the hook's 'rest' (all but the BSP gather / select) by CAUSE, telem (seam status, the rest block): exclusive TSC attribution
 * (a nested cause's cycles leave its parent's), per frame -> {us sum, us max} per cause; frames in [0]. OTHER = rest minus the causes
 * (state save / restore, the BSP set, the stats). seh_* is
 * the worst-frame model-draw explainer; this is the housekeeping view (means and maxima). */
enum { RK_OUT, RK_REC, RK_BUILD, RK_STREAM, RK_CONV, RK_EVICT, RK_COMPACT, RK_WRITE, RK_SWEEP, RK_DRAW, RK_RSEL, RK_RDRW, RK_SKIN, RK_CTR, RK_OTHER, RK_N };
/* (DRAW = sem_draw's own per-record work - compose, LOD, culls, lists, constants - beside RSEL the rigid selection, RDRW the rigid uploads +
 * draws, SKIN the skinned selection + draws: the model path, the bulk of 'rest' on Hardware: - REST is everything but the BSP's gather / select) */
#ifdef TELEM
u32 seam_rbk[1u + 2u * (RK_N - 1u)];
/* ONE max-hook frame since reset, not the independent bucket maxima above.
 * v1 words: version, hooked-frame ordinal (1 based), hook / gather / select / rest us,
 * then RK_REC..RK_OTHER us from that same frame. rest includes model recording. */
u32 seam_hmax[6u + RK_N - 1u];
/* v1: version, frames, wait sum, compute max, last hook/wait,
 * raw-max-hook wait, compute-max hook/wait; then last and raw-max-frame
 * wait us for gather, select, RK_REC..RK_OTHER (same order as seam_hmax).
 * Raw-hook and compute maxima can belong to DIFFERENT frames. */
u32 seam_wait[9u + 2u * (RK_N + 1u)];
static u32 rk_wc[RK_N], rk_w0;
/* , v1: frames/path age/path; last {CPU/HYB records, CPU/HYB us, largest CPU/HYB record us},
 * sums (first four), record maxima (last two), steady frames/sums, max-hook frame (all six).
 * Steady = path held >= 16 hooks, no charged build/stream/writer work or conversion. Includes partial CPU fallback.
 * Records count calls after culling, even when no edges survive; timing includes setup and driver waits. */
u32 seam_skt[27];
static u32 sem_skt[6];                         /* frame records/cycles; converted to us at rk_frame */
static u32 rk_cy[RK_N], rk_cur, rk_t0;
#ifdef DETCTR                                 /* (#779: the per-record record-path split RK is a --det-ctr build's: two clock reads and two wait reads per RK) */
SE_NI u32 rk_in(u32 c) { u32 t = rdtsc32(), w = gpu_wait_clock(), o = rk_cur; rk_cy[o] += t - rk_t0; rk_wc[o] += w - rk_w0; rk_t0 = t; rk_w0 = w; rk_cur = c; return o; }
SE_NI void rk_out(u32 o) { u32 t = rdtsc32(), w = gpu_wait_clock(); rk_cy[rk_cur] += t - rk_t0; rk_wc[rk_cur] += w - rk_w0; rk_t0 = t; rk_w0 = w; rk_cur = o; }
#define RK(c, x)      do { u32 rk_o_ = rk_in(c); x; rk_out(rk_o_); } while (0)
#else
#define RK(c, x)      do { x; } while (0)
#endif
#ifdef DETCTR
u32 seam_hysp;                                /* telem poke: 1 = the S-HYB records drawn last, alone, in GPU span 2 (seam status spans.hyb;
                                               * debug: the draw order changes; not with the P2 probe, which uses span id 2 too) */
#define SEM_HYSP      seam_hysp
u32 seam_pgoff;                               /* telem poke: 1 = no S-HYB program grouping (the old in-order draws: the emulator's A / B) */
#define SEM_PGRP      (!seam_pgoff)
SE_NI void rk_frame(u32 rest, u32 hook, u32 gather, u32 select);
#else
#define SEM_HYSP      0u
#define SEM_PGRP      1u
#endif
#else
#define RK(c, x)      do { x; } while (0)
#define SEM_HYSP      0u
#define SEM_PGRP      1u
#endif
/* Model tables share the BSP arena budget. Runtime bindings are separate from the disk identity (tag-array-relative part offset).
 * Only immutable CPU tables persist; Halo owns every model VB.
 * , the TABLE POOL: part records (struct sem_part, 88 B) and the hash heads live in sem_dpool (a bump pool of 64 KB blocks, freed
 * only by sem_reset: records never move). A part's table is ONE chunk in up to SEM_NBLK table blocks of SEM_BLK bytes (a larger chunk
 * gets a block of its own size): an 8 B head {bytes, slot} + the payload, where slot is the address of the ONE pointer to the payload
 * (&p->tab; 0 = a hole). A block bumps; freed chunks are holes until the block is compacted (sem_compact slides the live chunks down and
 * rewrites their slots), so NOTHING may hold a table pointer across an allocation except through the part record. When no block has
 * room and the pool is at its cap (sem_pcap) the least-recently-recorded table is evicted (sem_evict: never a part recorded this or the
 * previous frame - the two-slot record ring sem_frames holds its pointer -, never the part the .smm writer is on) until a block has
 * room. An empty table (ne 0) owns no chunk (tab 0) and is never a victim.
 * THE COMPACT TABLE (stage 2; pointer-free, the .smm record's payload verbatim): planes are stored per FACE, edges name their two faces.
 *   faces  struct sem_f x nf (12 B): the unit normal x 32767 as 3 x s16, dom (rigid: the node the face is on; skinned: the dominant node
 *          of the face test), fl (bit 0 SEM_F_DEF: the face deforms; 7 bits free), d (f32) = -(n_q . v0) with the QUANTISED normal and
 *          the face's first vertex, in sem_fd's own arithmetic: the stored plane passes through v0 and is tilted by <= 2.7e-5 rad
 *          (0.0016 deg) against the exact one, so a face test can differ from the float planes of / 059 only when the camera
 *          is within that angle of grazing the face (the two candidate lines are then the same line on screen), and s^2 (the bias
 *          classes, the skinned 2 deg margin) moves by < 0.01%.
 *   edges  struct sem_e x ne (8 B): ab = a | b << 16 (original VB indices, a -> b in face 1's winding); fw = face 1 (bits 0..13) |
 *          SEM_E_CREASE (bit 14) | SEM_E_NOSIL (bit 15: non-manifold or inconsistent winding: a crease, never a silhouette) | face 2
 *          (bits 16..29; = face 1: an OPEN edge, SEM_E_OPEN(w)) | SEM_E_DEF (bit 30, skinned: a face deforms or the two dominant nodes
 *          differ: the exact test too) | SEM_E_CCV (bit 31, a CONCAVE crease - face 2's opposite vertex in front of face 1's
 *          plane, not deforming: a crease only, never a VISIBLE silhouette). (builder 11): a concave PLAIN edge (not a crease, not
 *          deforming) is not stored at all: its only lines are silhouettes, and a concave edge's silhouette lies behind its own front face
 *          (the eye sees the edge through the closed surface). Skinned tables store each batch's edges with the INTERIOR ones (non-manifold /
 *          inconsistent creases and concave creases: never drawn by a silhouette-only selection) last, so that selection is a prefix.
 *   rigid   u16 er[nn + 1] edge starts per node, u16 fr[nn + 1] face starts per node (nn = the last node with edges + 1; node k's edges
 *           are er[k] .. er[k + 1], and they name only faces fr[k] .. fr[k + 1]), pad to 4, faces, edges, float sph[nn][4] the nodes'
 *           bounding spheres (node space, of the edges' endpoints; r < 0: no edges), u8 el[ne] (pad to 4).
 *   skinned u16 er[nb + 1] edge starts per batch (nb = p->nn), pad to 4, u8 bn[nb][4] the batches' node sets (ascending, 0xFF pad),
 *           faces, edges, u32 opp[ne] the opposite vertices o1 | o2 << 16 (the exact clip-space facing of deforming faces), u8 el[ne].
 *   el      length LOD, now part of the table: each edge's bind length as 255 x length / p->emax (emax 0: no length LOD).
 * Per frame the faces of a node (rigid) / of the part (skinned) are tested ONCE into sem_fs (the signed distance of that node's camera);
 * the edge loop reads two distances. ACCESSORS (later passes use these, never offsets): sem_er / sem_fr
 * / sem_bn / sem_fa / sem_ea / sem_sp / sem_op / sem_el, SEM_E_F1 / SEM_E_F2 / SEM_E_OPEN, the SEM_E_* bits, sem_fd, sem_fpass,
 * sem_pbytes. */
#define SEM_MAXPART 4096u
#define SEM_BLK     0x10000u                  /* table block (64 KB: the pool shrinks and grows in small steps) */
#define SEM_NBLK    64u
#define SEM_PBIG    0x180000u                 /* One 1.5 MB cap for every flavour. A part may retain both its CPU table and
 * S-HYB edge VB so switching paths does not restream. */
#define SEM_PSMALL  SEM_PBIG                  /* (the 2 MB stock arena: the same size; se_budget still bounds every new block) */
#define SEM_EVFR    6u                        /* evictions per frame (each walks every part record; the room for one table is made over frames) */
#define SEM_EVCALL  32u                       /* evictions one allocation may make (each is a walk of every part record: Hardware: up to 256
                                               * per refused conversion = the 100 ms 'rest' spikes) */
#define SEM_FM      0x3FFFu                   /* 14-bit face indices */
#define SEM_MAXF    0x4000u                   /* faces of a table */
#define SEM_E_CREASE 0x4000u
#define SEM_E_NOSIL  0x8000u
#define SEM_E_DEF    0x40000000u
#define SEM_E_CCV    0x80000000u              /* a concave crease (see the format above) */
#define SEM_E_INT    (SEM_E_NOSIL | SEM_E_CCV)  /* an interior edge: never drawn by a silhouette-only (L1+ / transparent) selection */
#define SEM_E_F1(w)  ((w) & SEM_FM)
#define SEM_E_F2(w)  ((w) >> 16 & SEM_FM)
#define SEM_E_OPEN(w) (!((((w) >> 16) ^ (w)) & SEM_FM))
#define SEM_PRI_BIG  48u                      /* the priority (sem_bpri) of ~256 px of screen radius */
#define SEM_F_DEF    1u                       /* sem_f.fl: the face's vertices are not all on one node */
#define SEMS_DEF     64u                      /* build-only raw edge flag: a vertex of either face is blended or on another node */
struct sem_e { u32 ab, fw; };
struct sem_f { s16 n[3]; u8 dom, fl; float d; };
struct sem_part {
    struct sem_part *next, *all;
    u32 id, hash, nv, ne;                     /* id = tag-array-relative part offset (the disk identity); the geometry hash; VB vertices; kept edges */
    u32 tab;                                  /* the table payload (a pool chunk; 0 = none: no table, or an empty one) */
    u32 part, vb, data, state;                /* the runtime binding; state 0 no table (build when drawn), 1 table, 3 bad format, 4 on disk (stream when drawn) */
    u32 amap;                                 /* the base map (bitmap tag id) the edges were alpha-filtered with; 0 = none (.smm) */
    u32 rfr;                                  /* runtime: no build before frame rfr (the backoff after a memory failure) */
    u32 last;                                 /* runtime: the frame of the last record that got this table (LRU) */
    u32 nmask[2];                             /* skinned: the nodes the batches / face tests use (bit n of node n < 64) */
    u32 disk, dsum, ndisk;                    /* the .smm payload offset (0 = not saved; 1 = saved, empty) and checksum; the offset in the file being written */
    float emax;                               /* the longest edge (el[] = 255 x length / emax); 0 = no length LOD */
    u16 nf, nn;                               /* faces; rigid: node slots, skinned: batches */
    u8 kind, arb, had, wq;                    /* kind 0 rigid / 1 skinned ; arb: rebuilt once for another base map ; had: why its table went (0 never had one, 1 evicted, 2 geometry mismatch, 3 base map, 4 stream failed); wq: in the file being written */
    union {
    float bs[4];                              /* , runtime, skinned: the bounding sphere of the VB's bind positions (sems_bsph at the first draw;
                                               * r 0 = not computed yet, < 0 = none): the face pass's margin classes (seam_skin.c) */
    struct { u32 hyb, hvb, hlast, hbytes; } h; /* , rigid: the S-HYB header / edge VB chunks (pool slots), the VB's last draw frame, its bytes | SEMH_DEAD
                                               * (seam_hyb.c); while there is no VB, hbytes = the frame before which no conversion is retried */
    };
    u32 pri;                                  /* , runtime: the priority (sem_pri) of the last record that got this table: small objects age faster (sem_evict).
                                               * while the part has NO table (state 0) it is the build wait: first << 16 | last frame (16 bits each) it wanted
                                               * a build and did not get one (sem_wmark) */
    u8 kx;                                    /* , skinned: 1 = h holds the S-HYB slots (an edge VB, live or fence-deferred) and the bind sphere is
                                               * in its header (semh_n.sp); 0 = bs is the sphere. The union cannot tell (bs is any float): every h reader
                                               * of a skinned part goes through semh_hv (seam_hyb.h) */
    u8 lvk, lvl, lpad;                        /* , runtime: the screen-size level of the last LOD decision (lvl: level | 0x80 valid) and its key
                                               * lvk (the object hash ^ the node): the hysteresis of sem_lod (one instance in view: per instance) */
};
typedef char sem_part_size[(sizeof(struct sem_part) == 112u) ? 1 : -1];
#include "seam_hyb.h"                         /* S-HYB (seam_hyb.c, included before sem_draw) */
/* the hw 60.. (c-36) MIRROR for the restore after SEAM's skinned S-HYB draws (shader 39 reads 60+ after gm_post with
 * no upload of its own; 0x6F730's skip paths draw with whatever 60.. holds). Halo writes c-36 from two sites:
 * 0x7E530 converts into 0x278258 and uploads its first 3n rows, so 0x278258 row r IS the GPU's row r whenever the last c-36 write of that
 * row was 0x7E530's (every upload rewrites rows 0..3n-1 of both). 0x7B742 (in 0x7B4E0, reached from render_window 0x54C10 BEFORE gm_post)
 * uploads BP rows from its stack: c36_hook (the target of that call, PATCH_D32 0x7B743) keeps them in sem_c36r. g_c36[0] = the rows 0x7E530
 * wrote since the last 0x7B742 upload (nup_hook: the max of 3n), g_c36[1] = the rows of sem_c36r that are valid: 0x7B742's, and the
 * 0x7E530 rows above them it did not overwrite (copied from 0x278258 at its call). So the GPU's row r = r < g_c36[0] ? 0x278258 :
 * r < g_c36[1] ? sem_c36r : 0x278258 (semk_rest). Only rows < 124 (hw 60..183) are kept: SEAM never writes 184.. (0x66D1E's c88). */
u32 g_c36[2];
static float sem_c36r[4u * SEMK_NMAX][4];
__attribute__((optimize("Os"))) void GC_STD c36_hook(s32 reg, const float *v, u32 n)
{
    u32 a = g_c36[0], m = n < 4u * SEMK_NMAX ? n : 4u * SEMK_NMAX;
    if (a > 4u * SEMK_NMAX) a = 4u * SEMK_NMAX;
    if (a > m) se_cpy32((u32 *)sem_c36r[m], (const u32 *)(0x278258u + 16u * m), 4u * (a - m));
    se_cpy32((u32 *)sem_c36r[0], (const u32 *)v, 4u * m);
    if (a < m) a = m;
    if (g_c36[1] < a) g_c36[1] = a;
    g_c36[0] = 0;
    GC_SETVSCONST(reg, v, n);
}
SE_NI u32 semh_find(struct sem_part *p);
SE_NI void semh_drop(struct sem_part *p);
#define SEM_RETRY     64u                     /* frames between build attempts of a part whose build failed for memory */
static struct se_pool sem_dpool;              /* part records + hash heads */
static struct { u32 va, bump, end, hole, wc; } sem_blk[SEM_NBLK];   /* (wc 1 = a write-combined block of S-HYB edge VBs: one kind per block, the cap shared) */
static u32 sem_nblk, sem_tblk, sem_live;      /* table blocks, their bytes, the live chunks' bytes */
static struct sem_part **sem_heads, *sem_all;
static u32 sem_gen, sem_sum, sem_count, sem_serial, sem_dirty, sem_buildus;
static u32 sem_wn, sem_wnl;                   /* parts that wanted a first / re-build and did not get it this / the last frame (conversions wait) */
static u32 sem_fsum;                          /* pool bytes freed (ever, wraps): a refused conversion retries once the pool freed what it needed */
static u32 sem_evf, sem_evlim;                /* evictions this frame (<= SEM_EVFR); an allocation was refused by that cap (its part retries next frame) */
static u32 sem_loaded;
static u32 sem_pfm, sem_pfres;                /* sem_find in PREFETCH mode (the candidate's class, seam_pf.c); its result 0 nothing to do / 1 built or streaming / 2 refused */
static struct sem_part *sem_pfw; static u32 sem_pfwg;   /* the map warm-up's cursor in sem_all / its state (0 not started, 1 walking, 2 done) */
PF_CO u32 sem_pfok(const struct sem_part *p, const struct sem_rec *r);
PF_CO void sem_pf(const struct se_fr *world);
#ifdef TELEM
/* (telem: seam status 'prefetch'): SCAN object slots tested, CAND candidates served, SPAWN objects seen created, BUILD / STREAM
 * prefetch builds / streams, WARM warm-up streams, REF refused (the pool's free quarter), NV parts newly visible (first record after
 * SEM_PFGONE frames without one, or ever), NV0 of them with lines at once, NA / NAX no-AA frames of the arrivals (sum / longest: first
 * record until it has data), NAB runs abandoned (left the view without data), HIT arrivals whose table was prefetched and ready, LATE
 * prefetched but not ready yet, WASTE prefetched tables evicted before they were drawn, RUNF the run table full, FRAMES */
enum { PF_SCAN, PF_CAND, PF_SPAWN, PF_BUILD, PF_STREAM, PF_WARM, PF_REF, PF_NV, PF_NV0, PF_NA, PF_NAX, PF_NAB, PF_HIT, PF_LATE, PF_WASTE, PF_RUNF, PF_FRAMES, PF_N };
#ifdef DETCTR
u32 seam_pfc[PF_N];
#endif
#define SEM_PFGONE 30u
static u32 sem_pfg;                                   /* sem_find's verdict for the record being made: an arrival */
SE_AI u32 sem_pfls(const struct sem_part *p) { return semh_hv(p) && (s32)(p->h.hlast - p->last) > 0 ? p->h.hlast : p->last; }
SE_NI void sem_pfnv(struct sem_part *p, u32 ok);
#define SEM_PFRUN 32u
static struct { struct sem_part *p; u32 f0, f1; } sem_pfru[SEM_PFRUN];   /* the arrivals still without data (part, first / last record frame) */
#endif
static float *sem_fs; static u32 sem_fsn, sem_fsb;   /* the face distances of the node / part being selected: sem_fsn floats (sem_fsfit), sem_fsb bytes */
static u8 *sem_fx;                            /* behind them, 1 B per face: the skinned exact facing memo of the part being drawn (seam_skin.c) */
static u32 sem_bqn, sem_bqoff, sem_bqdefer;   /* the build queue (below)state, reset with the tables */
u32 seam_tcoff;                               /* 1 = the rigid test-list cache off (A / B; the tests' reference) */
static u32 sem_tcgen = 1u;                    /* the generation of the rigid test lists (sem_tc): bumped by every change of the table pool */
struct sem_tc { u32 p; float c0[3], rho2; u32 gen, key; u16 off, n; };   /* key: node | tr << 6 | ls << 7 | lq0 << 8 | object hash << 16 | frame << 24; n 0xFFFF: cooling until frame off */
typedef char sem_tc_size[(sizeof(struct sem_tc) == 32u) ? 1 : -1];
static struct sem_tc *sem_tc; static u16 *sem_tcl; static u32 sem_tcb, sem_tcbg, sem_tcoo, sem_tcwf; static float sem_tcmu;
static u32 sem_epoch, sem_wurg;               /* map generation of the tables (the writer's cancel); an unsaved table was evicted: write soon */
static struct sem_part *sem_wpart(void);
static void sem_wbad(const struct sem_part *p);
SE_NI void sem_rclose(void);
SE_NI u32 sem_stream(struct sem_part *p);
SE_NI u32 sem_pb(const struct sem_part *p);
SE_NI void sem_load(void);
SE_NI void sem_apoll(void);
/* the .smm's asynchronous table reads. SEM_AQ reads in flight at most, each into its own SEM_ABYTES slice of sem_abuf (32 KB,
 * allocated at the first .smm use of a map, freed by sem_reset when no read is pending; also the staging of sem_load and of the writer,
 * which run only while every slot is free). st: 0 free, 1 issued (p 0: the part is gone, the read is only waited for), 2 the next read
 * of p's table is not issued yet (the frame's budget). */
#define SEM_AQ      4u
#define SEM_ABYTES  0x2000u
#define SEM_GRACE   120u                      /* frames after a map start in which a build over the whole frame budget may run */
struct sem_ar { struct fx_iosb io; struct sem_part *p; u32 st, off, want, lead, sum, fr, t0; };
static struct sem_ar sem_aq[SEM_AQ];
static u32 sem_abuf, sem_gfr;
static u32 sem_brate = 256u;                  /* build us per triangle x 256 (fast up, slow down): the admission estimate (sem_bok) */
SE_NI u32 sem_abusy(void) { u32 k, n = 0; for (k = 0; k < SEM_AQ; k++) n += sem_aq[k].st != 0u; return n; }
SE_AI u32 sem_paused(void) { u32 g = *(volatile const u32 *)0x2F8CA0u; return g && *(volatile const u8 *)(g + 2u); }   /* [[0x2F8CA0]+2] */
SE_NI void sem_lfree(void);
SE_NI u32 sem_hash(const struct sem_rec *r, u32 *out);
SE_NI u32 sems_build(struct sem_part *p, const struct sem_rec *r);
SE_AI u32 sem_any(void) { return sem_dpool.nblk | sem_nblk; }
/* the table pool's byte cap: the telem poke seam_pkb (KB), else 1.5 MB when the arena is 6 MB or more, 512 KB on the 2 MB stock arena */
/* telem seam_sbk 1..99 = ARTIFICIAL MEMORY PRESSURE: the cap is that % of the normal one (the pool trims down to it, sem_trim; the
 * GEAA BUDGET's memory signal / pool eviction counters then show what the pressure costs) */
#ifdef TELEM
SE_NI u32 sem_pcap(void) { u32 c = SE_PKB ? SE_PKB << 10 : se_budget() >= (6u << 20) ? SEM_PBIG : SEM_PSMALL; return seam_sbk && seam_sbk < 100u ? (c / 100u * seam_sbk + 4095u) & ~4095u : c; }
#else
SE_NI u32 sem_pcap(void) { return SE_PKB ? SE_PKB << 10 : se_budget() >= (6u << 20) ? SEM_PBIG : SEM_PSMALL; }
#endif
/* payload offsets / size from the counts (kind 0 rigid: nn node slots; 1 skinned: nn batches) */
SE_AI u32 sem_o_f(u32 kind, u32 nn) { return kind ? ((2u * (nn + 1u) + 3u) & ~3u) + 4u * nn : (4u * (nn + 1u) + 3u) & ~3u; }
SE_AI u32 sem_o_e(u32 kind, u32 nn, u32 nf) { return sem_o_f(kind, nn) + 12u * nf; }
SE_AI u32 sem_o_l(u32 kind, u32 nn, u32 nf, u32 ne) { return sem_o_e(kind, nn, nf) + 8u * ne + (kind ? 4u * ne : 16u * nn); }
/* (builder 6), the VERTEX COPY at the end of the payload: every VB vertex's position (rigid: 3 x f32 = SEM_VSR 12 B;
 * skinned: 3 x f32 + the four skinning bytes 28..31 = SEM_VSS 16 B), indexed by the VB index as the edges' ends are. The per-frame
 * selection (projections, the bias class's view vector, clipping, the skinned margin / exact tests) reads these and never Halo's VB: on
 * the Xbox the VB is contiguous GPU memory (Hardware: the selection was memory-bound at ~150 cycles per item), the pool is ordinary
 * cached memory, and 12 / 16 B per vertex is 2 - 3 vertices per cache line instead of one. The GPU still draws from Halo's VB. */
#define SEM_VSR      12u
#define SEM_VSS      16u
SE_AI u32 sem_o_v(u32 kind, u32 nn, u32 nf, u32 ne) { return sem_o_l(kind, nn, nf, ne) + ((ne + 3u) & ~3u); }
/* (builder 10), HIERARCHICAL REJECTION, rigid tables: behind the vertex copy the node's CLUSTERS - cs[nn + 1] (u16: the first
 * cluster of every node slot) and one 16 B record per cluster. A cluster is a run of up to SEM_CF faces of one node in the stored face
 * order (sem_build sorts a node's faces by the cube face of their normal, then along a Morton curve through the part's box) and the edges whose first face is in it, stored together:
 * first the nc edges that can be drawn without being a silhouette (creases, non-manifold, open), then the plain silhouette candidates.
 * The record: a sphere (centre c, radius r, in 1 / 32767 of the node sphere's radius around its centre) and a normal cone (axis ax / 127,
 * sn = 255 |ax / 127| sin, cs = 255 |ax / 127| cos of its half angle; ax 0 = no cone) that covers the cluster's faces AND both faces of
 * each of its edges; the sphere holds the edges' ends and meets the plane of every covered face. For an eye outside the sphere, with
 * A = ax . (eye - c), T = |A| 255 / 127 - cs r: T > 0 and T^2 > sn^2 (|eye - c|^2 - r^2) proves every covered face is on the same side as
 * A's sign (sem_ccls). The selection (sem_select) then, per cluster: ALL BACK - its faces' distances are not computed (filled with -1e30)
 * and none of its edges is touched (no silhouette, no crease with a front face, no open edge of a front face); ALL FRONT - filled with
 * +1e30, only its nc edges are walked (a kept edge's real distances are computed then: the bias class); else as before. A full pass that
 * is not recording a test list also drops the clusters whose sphere is outside the frustum (the node's is not fully inside: sem_vin).
 * A recording pass widens r by the list's margin mu (the cluster stays uniform for every eye the list is used with) and keeps the
 * frustum out of it (the list is keyed by the eye's position, not its direction). Off: seam_hoff 1 (every flavour has the word).
 * Only parts of SEM_CMINF faces or more store clusters, only nodes of SEM_CMIN clusters or more use them (a node selected from a test
 * list: SEM_CMINL - there only the face pass can gain): emulator + offline sweep (cones of small meshes are too
 * wide to pay for the per-cluster test). Cost: 16 B per cluster + 2 B per node slot = ~0.7 B per edge of such a part (16 faces, ~23 edges
 * a cluster); nothing for smaller parts. */
#define SEM_CF       16u                      /* faces of a cluster */
#define SEM_CMINF    384u                     /* a part with fewer faces stores no clusters (they would not pay: the cones of small meshes are wide) */
#define SEM_CMIN     24u                      /* a node with fewer clusters is selected without them; with a test list: SEM_CMINL (only the face pass can gain) */
#define SEM_CMINL    64u
struct sem_c { s16 c[3]; u16 r; signed char ax[3]; u8 sn, cs, nf, ne, nc; };
typedef char sem_c_size[(sizeof(struct sem_c) == 16u) ? 1 : -1];
#define SEM_NCL(p)   ((p)->nmask[0])                 /* rigid: the table's clusters (skinned parts: the node mask) */
u32 seam_hoff;
static u32 sem_vin, sem_cq;                   /* sem_vis: the sphere is fully inside the frustum; sem_cq 1: a cluster's sphere (the frustum only) */
SE_NI u32 sem_vis(const struct se_fr *f, const float *s);
SE_AI u32 sem_o_c(u32 kind, u32 nn, u32 nf, u32 ne, u32 nv) { return sem_o_v(kind, nn, nf, ne) + (kind ? SEM_VSS : SEM_VSR) * nv; }
SE_AI u32 sem_pbytes(u32 kind, u32 nn, u32 nf, u32 ne, u32 nv, u32 ncl) { return sem_o_c(kind, nn, nf, ne, nv) + (ncl ? ((2u * (nn + 1u) + 3u) & ~3u) + 16u * ncl : 0u); }
SE_AI u16 *sem_cs(const struct sem_part *p) { return (u16 *)(p->tab + sem_o_c(0, p->nn, p->nf, p->ne, p->nv)); }
SE_AI struct sem_c *sem_ca(const struct sem_part *p) { return (struct sem_c *)((u8 *)sem_cs(p) + ((2u * (p->nn + 1u) + 3u) & ~3u)); }
SE_AI u16 *sem_er(const struct sem_part *p) { return (u16 *)p->tab; }                                   /* edge starts: per node (rigid) / batch (skinned), nn + 1 */
SE_AI u16 *sem_fr(const struct sem_part *p) { return (u16 *)p->tab + p->nn + 1u; }                      /* rigid: face starts per node, nn + 1 */
SE_AI u8 *sem_bn(const struct sem_part *p) { return (u8 *)(p->tab + ((2u * (p->nn + 1u) + 3u) & ~3u)); } /* skinned: the batches' node sets, nn x 4 */
SE_AI struct sem_f *sem_fa(const struct sem_part *p) { return (struct sem_f *)(p->tab + sem_o_f(p->kind, p->nn)); }
SE_AI struct sem_e *sem_ea(const struct sem_part *p) { return (struct sem_e *)(p->tab + sem_o_e(p->kind, p->nn, p->nf)); }
SE_AI float *sem_sp(const struct sem_part *p) { return (float *)(sem_ea(p) + p->ne); }                  /* rigid: node spheres, nn x 4 */
SE_AI u32 *sem_op(const struct sem_part *p) { return (u32 *)(sem_ea(p) + p->ne); }                      /* skinned: opposite vertices, ne */
SE_AI u8 *sem_el(const struct sem_part *p) { return (u8 *)(p->tab + sem_o_l(p->kind, p->nn, p->nf, p->ne)); }   /* edge lengths, ne */
SE_AI u8 *sem_vp(const struct sem_part *p) { return (u8 *)(p->tab + sem_o_v(p->kind, p->nn, p->nf, p->ne)); }   /* the vertex copy, nv x SEM_VSR / SEM_VSS */
/* a new table's vertex copy from Halo's VB (stride 32) */
SE_NI void sem_vcopy(struct sem_part *p, const u8 *vd)
{
    u32 *o = (u32 *)sem_vp(p), i;
    for (i = 0; i < p->nv; i++) {
        const u32 *v = (const u32 *)(vd + 32u * i);
        *o++ = v[0]; *o++ = v[1]; *o++ = v[2];
        if (p->kind) *o++ = v[7];
    }
}
/* the signed distance of c (the camera in the face's node space) to the face's plane */
SE_AI float sem_fd(const struct sem_f *f, const float *c)
{
    return ((float)f->n[0] * c[0] + (float)f->n[1] * c[1] + (float)f->n[2] * c[2]) * (1.0f / 32767.0f) + f->d;
}
/* faces lo .. hi - 1 against one camera: their distances into fs[lo ..] */
SE_HOT SE_NI void sem_fpass(const struct sem_f *f, u32 lo, u32 hi, const float *c, float *fs)
{
    u32 j;
    for (j = lo; j < hi; j++) {
        if (!SE_NOPF && !(j & 1u)) __builtin_prefetch(&f[j + 12u]);   /* (the face stream, 12 B faces: ~4 lines ahead; a prefetch never faults) */
        fs[j] = sem_fd(&f[j], c);
    }
}
/* sem_fs holds nf distances + sem_fx nf memo bytes (5 B per face, grown in 4 KB steps to the largest table drawn; charged to the arena
 * with the line lists) */
SE_NI u32 sem_fsfit(u32 nf)
{
    u32 b = (5u * nf + 4u + 0xFFFu) & ~0xFFFu, va;
    if (nf <= sem_fsn) return 1;
    if (se_aused() + b > se_budget() + sem_fsb || !(va = se_kalloc(b, 4u))) return 0;
    if (sem_fs) GS_KFREE((u32)sem_fs);
    se_nodebytes += b - sem_fsb; sem_fs = (float *)va; sem_fsb = b; sem_fsn = (b - 4u) / 5u; sem_fx = (u8 *)va + 4u * sem_fsn; se_apeak();
    return 1;
}
SE_NI void sem_charge(void)
{
    se_model_bytes = sem_dpool.bytes + sem_tblk + (sem_abuf ? SEM_AQ * SEM_ABYTES : 0u);
    seam_rst[SR_USED] = sem_live; seam_rst[SR_POOL] = sem_dpool.bytes + sem_tblk; seam_rst[SR_PCAP] = sem_pcap();
    if (sem_live > seam_rst[SR_PEAK]) seam_rst[SR_PEAK] = sem_live;
    se_apeak();
}
/* a zeroed record-pool allocation (never moves, freed by sem_reset) */
SE_NI u32 sem_alloc(u32 n)
{
    u32 p;
    sem_dpool.ar = 1; sem_dpool.nmax = SE_NBLK;
    if (sem_dpool.bump + ((n + 31u) & ~31u) > sem_dpool.bend) sem_dpool.want = 0x10000u;
    p = se_palloc(&sem_dpool, n); sem_charge();
    return p;
}
SE_NI void sem_move32(u32 *d, const u32 *s, u32 n) { __asm__ volatile("rep movsl" : "+D"(d), "+S"(s), "+c"(n) :: "memory"); }   /* d < s: forward is safe */
/* block k back to the kernel when nothing lives in it (the next block may need another size) */
SE_NI void sem_bfree(u32 k)
{
    if (sem_blk[k].hole != sem_blk[k].bump - sem_blk[k].va) return;
    GS_KFREE(sem_blk[k].va); sem_tblk -= sem_blk[k].end - sem_blk[k].va; sem_blk[k] = sem_blk[--sem_nblk];
}
/* the chunk at *slot leaves the pool (a hole until its block is compacted, or the whole block when nothing else lives in it) */
SE_NI void sem_tfree(u32 *slot)
{
    u32 va = *slot, *h = (u32 *)(va - 8u), k;
    *slot = 0;
    if (!va) return;
    for (k = 0; k < sem_nblk; k++) if (va >= sem_blk[k].va && va < sem_blk[k].end) break;
    if (k == sem_nblk || h[1] != (u32)slot) return;
    h[1] = 0; sem_live -= h[0]; sem_blk[k].hole += h[0]; sem_tcgen++; sem_fsum += h[0];
    sem_bfree(k); sem_charge();
}
/* p's table is invalid (a rebuild, a failed stream): the chunk, the disk copy, its place in a file being written */
SE_NI void sem_pfree(struct sem_part *p)
{
    sem_tfree(&p->tab); p->disk = 0; p->wq = 0; p->pri = 0; sem_wbad(p);
    if (p->kind && !p->kx) se_zero32((u32 *)p->bs, 4u);                       /* a skinned part's bind sphere (sems_bsph again) */
    else semh_drop(p);                                                        /* an edge VB derived from it is stale */
}
SE_NI void sem_compact(u32 k)
{
    u32 q = sem_blk[k].va, d = q, end = sem_blk[k].bump, n;
    while (q < end) {
        u32 *h = (u32 *)q; n = h[0];
        if (!n || (n & 7u) || n > end - q) break;                             /* (never: a damaged head stops the walk, the block keeps its bump) */
        if (h[1]) {
            if (d != q) { sem_move32((u32 *)d, h, n >> 2); *(u32 *)((u32 *)d)[1] = d + 8u; seam_rst[SR_CMB] += n; }
            d += n;
        }
        q += n;
    }
    if (q == end) { sem_blk[k].bump = d; sem_blk[k].hole = 0; }
    seam_rst[SR_CMPT]++; sem_tcgen++;
}
/* the least-recently-recorded table leaves the pool, saved ones (they stream back) before unsaved ones (they rebuild): 0 = none may go
 * (all recorded this / the previous frame, or the writer's part) */
SE_NI u32 sem_evict_age(u32 minage)
{
    struct sem_part *p, *q = 0; u32 age, best = 0, qh = 0, hk;
    for (p = sem_all; p; p = p->all) {
        for (hk = 0; hk < 2u; hk++) {                                          /* hk 1 = the part's S-HYB edge VB (header + VB) as a victim */
        if (hk ? !semh_hv(p) : (p->state != 1u || !p->tab || p == sem_wpart())) continue;
        age = occ_frame_no - (hk ? p->h.hlast : p->last);
        if (age < (hk ? SEMH_AGE : 2u) || age < minage || age > 0x7FFFFFFFu) continue; /* raw age before priority weighting; a VB: GPU fence */
        if ((p->pri & 255u) < SEM_PRI_BIG) {                                  /* last seen small on screen: ages twice as fast per halving
                                                                               * of its screen radius under ~256 px (at most 32 x); the
                                                                               * priority is contrast-weighted (low contrast: ages faster) */
            u32 sh = (SEM_PRI_BIG - (p->pri & 255u)) >> 2; if (sh > 5u) sh = 5u;
            age = age >> (31u - sh) ? 0x7FFFFFFFu : age << sh;
        }
        if (p->disk || hk) age |= 0x80000000u;                                /* (an edge VB is rebuilt from its table: as cheap as a saved one) */
        if (!q || age > best) { q = p; best = age; qh = hk; }
        }
    }
    if (!q) return 0;
    if (qh) { semh_drop(q); seam_hyc[SH_EVICT]++; seam_rst[SR_EVICT]++; return 1; }
    SC_T(if (q->pri >> 24 & 15u) seam_cst[SC_EVC]++);
    SB_BT(if (occ_frame_no - q->last < 30u) sb_mhot++);                     /* r1: a table used within 30 frames (telem report; 078c: the trigger is the rebuild cost, sb_rbus) */
    SEM_T(if (q->arb & 2u) { seam_pfc[PF_WASTE]++; q->arb &= 1u; });   /* prefetched, evicted before it was drawn */
    sem_tfree(&q->tab); q->had = 1; q->rfr = occ_frame_no; q->pri = 0;
    q->state = q->disk ? 4u : 0u;
    seam_rst[SR_EVICT]++;
    if (!q->disk) { seam_rst[SR_EVUN]++; sem_wurg = 1; }
    return 1;
}
SE_NI u32 sem_evict(void) { return sem_evict_age(0u); }
/* the pool is over its cap (the cap was lowered: seam_pkb): per frame up to 16 LRU tables leave until the live bytes are under 7 / 8 of
 * it, then the emptiest block is drained into the other blocks' free space and returned to the kernel */
SE_NI void sem_trim(void)
{
    u32 k, b = 0, n = 0, q, t = 0, j, *h, cap = sem_pcap();
    while (sem_live + (cap >> 3) > cap && n++ < 16u && sem_evict()) ;
    if (sem_tblk <= cap || !sem_nblk) return;
    for (k = 1; k < sem_nblk; k++) if (sem_blk[k].bump - sem_blk[k].hole - sem_blk[k].va < sem_blk[b].bump - sem_blk[b].hole - sem_blk[b].va) b = k;
    if (sem_blk[b].wc && occ_frame_no - semh_dfr < SEMH_AGE) { seam_hyc[SH_CSKIP]++; return; }   /* no VB moves inside the fence */
    for (q = sem_blk[b].va; q < sem_blk[b].bump; q += t) {
        h = (u32 *)q; t = h[0];
        if (!t || (t & 7u) || t > sem_blk[b].bump - q) return;               /* (#179: a damaged head stops the walk, as sem_compact / sem_hfit) */
        if (!h[1]) continue;
        for (j = 0; j < sem_nblk; j++) if (j != b && sem_blk[j].wc == sem_blk[b].wc && sem_blk[j].end - sem_blk[j].bump + sem_blk[j].hole >= t) break;
        if (j == sem_nblk) return;
        if (sem_blk[j].end - sem_blk[j].bump < t) sem_compact(j);
        if (sem_blk[j].end - sem_blk[j].bump < t) return;
        sem_move32((u32 *)sem_blk[j].bump, h, t >> 2); *(u32 *)h[1] = sem_blk[j].bump + 8u; sem_blk[j].bump += t;
        h[1] = 0; sem_blk[b].hole += t; seam_rst[SR_CMB] += t; sem_tcgen++;
    }
    sem_bfree(b); sem_charge();
}
/* a hole of at least t bytes in write-combined block k (first fit; runs of holes are merged on the way; take: the chunk is cut
 * from it, a remainder >= 16 B stays a hole). Freed VB chunks are fence-aged (semh_drop) and nothing live moves, so this is safe while
 * S-HYB draws - when compaction of a wc block is not (the fence). Reads only the chunk heads (a few per 64 KB block). 0 = none. */
SE_NI u32 sem_hfit(u32 k, u32 t, u32 take)
{
    u32 q = sem_blk[k].va, end = sem_blk[k].bump, *h, n;
    if (sem_blk[k].hole < t) return 0;
    for (; q < end; q += n) {
        h = (u32 *)q; n = h[0];
        if (!n || (n & 7u) || n > end - q) return 0;                          /* (a damaged head: no hole reuse in this block) */
        if (h[1]) continue;
        while (q + n < end && !((u32 *)(q + n))[1] && ((u32 *)(q + n))[0] && ((u32 *)(q + n))[0] <= end - q - n) n += ((u32 *)(q + n))[0];
        h[0] = n;
        if (n < t) continue;
        if (!take) return q;
        if (n - t >= 16u) { ((u32 *)(q + t))[0] = n - t; ((u32 *)(q + t))[1] = 0; n = t; }
        h[0] = n; sem_blk[k].hole -= n;
        return q;
    }
    return 0;
}
/* Shared by admission and allocation: use the cap's remaining whole pages, including a final partial block. */
SE_NI u32 sem_bsize(u32 t)
{
    u32 cap = sem_pcap(), b = (cap > sem_tblk ? cap - sem_tblk : 0u) & ~0xFFFu;
    if (b > SEM_BLK) b = SEM_BLK;
    return b < t ? (t + 0xFFFu) & ~0xFFFu : b;
}
SE_AI u32 sem_cfits(u32 t)
{
    u32 k, cap = sem_pcap(), b = sem_bsize(t);
    for (k = 0; k < sem_nblk; k++) if (!sem_blk[k].wc && sem_blk[k].end - sem_blk[k].bump + sem_blk[k].hole >= t) return 1;
    return sem_nblk < SEM_NBLK && sem_tblk + b <= cap && se_aused() + b <= se_budget();
}
/* Room before computing a table, with the existing per-frame eviction limit. */
SE_NI u32 sem_room(u32 n)
{
    u32 t = ((n + 7u) & ~7u) + 8u, ok;
    while (!sem_cfits(t) && sem_evf < SEM_EVFR) { sem_evf++; RK(RK_EVICT, ok = sem_evict()); if (!ok) break; }
    return sem_cfits(t);
}
/* a zeroed chunk of n bytes whose only pointer is *slot (set here); 0 = refused. wc bit 0: a write-combined block (an S-HYB edge VB);
 * bit 1 : never evict (a conversion is optional: it must not push tables out of the pool - semh_fit checked it fits) */
SE_NI u32 sem_talk(u32 *slot, u32 n, u32 wcf)
{
    u32 t = ((n + 7u) & ~7u) + 8u, k, va, b, tries, wc = wcf & 1u, ev;
    for (tries = 0, ev = 0; tries < 256u; tries++) {
        for (k = 0; k < sem_nblk; k++) if (sem_blk[k].wc == wc && sem_blk[k].end - sem_blk[k].bump >= t) goto got;
        if (wc) for (k = 0; k < sem_nblk; k++) if (sem_blk[k].wc && (va = sem_hfit(k, t, 1u))) { t = ((u32 *)va)[0]; goto gotv; }
        for (k = 0; k < sem_nblk; k++) if (sem_blk[k].wc == wc && sem_blk[k].end - sem_blk[k].bump + sem_blk[k].hole >= t) {
            if (wc && occ_frame_no - semh_dfr < SEMH_AGE) { seam_hyc[SH_CSKIP]++; continue; }   /* the GPU may still read the VBs */
            RK(RK_COMPACT, sem_compact(k));
            if (sem_blk[k].end - sem_blk[k].bump >= t) goto got;
        }
        b = sem_bsize(t);
        if (sem_nblk < SEM_NBLK && sem_tblk + b <= sem_pcap() && se_aused() + b <= se_budget() && (va = se_kalloc(b, wc ? 0x404u : 4u))) {
            k = sem_nblk++; sem_blk[k].va = sem_blk[k].bump = va; sem_blk[k].end = va + b; sem_blk[k].hole = 0; sem_blk[k].wc = wc; sem_tblk += b;
            goto got;
        }
        if ((wcf & 2u) || sem_pfm || ev++ >= SEM_EVCALL) break;   /* nor a prefetch; bounded (and none for a conversion) */
        if (sem_evf >= SEM_EVFR) { sem_evlim = 1; break; }                     /* (and per frame: the rest next frame - sem_evlim: retry then) */
        sem_evf++;
        RK(RK_EVICT, b = sem_evict());
        if (!b) break;
    }
    seam_rst[SR_PFULL]++; se_nomem = 1; sem_charge();
    return 0;
got:
    va = sem_blk[k].bump; sem_blk[k].bump += t;
gotv:
    se_zero32((u32 *)va, t >> 2);
    ((u32 *)va)[0] = t; ((u32 *)va)[1] = (u32)slot; *slot = va + 8u; sem_live += t; sem_charge(); sem_tcgen++;
    return va + 8u;
}
SE_NI u32 sem_talloc(u32 *slot, u32 n) { return sem_talk(slot, n, 0); }
SE_NI void sem_reset(void)
{
    u32 k;
    /* CPU-only: no GPU fence needed. Halo's VB lifetime remains Halo's. */
    sem_epoch++; sem_wurg = 0;                              /* (the .smm read handle is closed at its next use) */
    sem_lfree(); se_apeak();                                /* the line staging is sized by the map's largest part */
    sem_bqn = sem_bqoff = sem_bqdefer = 0; sem_tcgen++; sem_gfr = occ_frame_no; sem_pfw = 0; sem_pfwg = 0; SEM_T(se_zero32((u32 *)sem_pfru, sizeof sem_pfru / 4u));
    for (k = 0; k < SEM_AQ; k++) { sem_aq[k].p = 0; if (sem_aq[k].st == 2u) sem_aq[k].st = 0; }   /* (a pending read finishes into its slice: sem_apoll) */
    if (sem_abuf && !sem_abusy()) { GS_KFREE(sem_abuf); sem_abuf = 0; }
    for (k = 0; k < sem_nblk; k++) GS_KFREE(sem_blk[k].va);
    memset(sem_blk, 0, sizeof sem_blk); sem_nblk = sem_tblk = sem_live = 0;
    seam_hyc[SH_VBB] = seam_hyc[SH_HDB] = 0; semh_ndead = 0;            /* (the S-HYB chunks went with the blocks: their bytes too) */
    se_pfree(&sem_dpool); sem_heads = 0; sem_all = 0; sem_count = 0;
    sem_gen = pbc_mapgen; sem_sum = SE_MAPSUM; sem_serial++; sem_dirty = 0; sem_loaded = 0;
    sem_charge();
}
/* Exact endpoint weights only. A second node with an intermediate weight is
 * skinned, even when it would look nearly rigid. Weight encoding is SHORTN. */
SE_NI s32 sem_node(const u8 *v)
{
    u32 a = v[28], b = v[29]; s16 w = *(const s16 *)(v + 30);
    if (a % 3u || a / 3u >= 64u) return -1;
    if (b >= 0x80u || b == a || w == 32767) return (s32)(a / 3u);
    if (b % 3u || b / 3u >= 64u) return -1;
    return w == 0 ? (s32)(b / 3u) : -1;
}
/* ---- alpha-safe edges ----------------------------------------------------------------------------------------------------
 * A model part (shader type 4) that fails shader_opaque only because its base map has alpha (alpha tested: flags 0x28 bit 2 clear, no decal)
 * is recorded with the base map's tag id as its table's filter (sem_bamap): at the build, every face edge samples the base map's alpha at
 * both ends and 3 points between (nearest texel, mip 0, wrap, the face's own UVs) and the edge is kept only when every sample passes Halo's
 * model alpha test (ALPHAREF 0x7F, ALPHAFUNC GREATER: 0x703F4 / 0x7FF07). A part that loses more than half of its edges
 * that way is foliage-like (leaf cards, grates): no lines at all. Base map layout: shader +0xB0 tag id -> tag entry +0x14 bitmap
 * data -> +0x64 element 0 (0x30 B): +4 width, +6 height, +0xA type, +0xC format, +0xE flags (0x10 linear, 0x80 texture cache), +0x24 cache
 * datum, +0x28 the D3D texture (not cached), +0x2C the pixels (cached: valid while the cache entry [[0x2E2D30] + 0x34] + 0x20 x index holds
 * this element (+8) and is loaded (+4)). UV = the vertex's NORMSHORT2 (+24) x the model's base map scale (ctx +0xBC / +0xC0, gbxmodel
 * +0x30 / +0x34 via render_model) x the shader's map scale (+0x9C / +0xA0); texture animation is ignored. */
#define SEM_AF        128u                    /* build-only edge flag: a face's samples failed the alpha test (dropped; never stored) */
#define SEM_AREF      127u                    /* Halo's model alpha test: alpha > 0x7F passes */
struct sem_as { const u8 *px; u32 w, h, fmt; float su, sv; };
static u32 sem_bamap, sem_bfail, sem_bsmall;   /* sem_bsmall : the object being recorded is under ~SE_LODA px of screen radius */
static const u8 *sem_bsh;                     /* its shader */              /* the draw being recorded: its base map filter (0 none, ~0 any table: a transparent draw) */
static const float *sem_bctx;                 /* the model's base map scale (2 floats: render_model ctx +0xBC, build queue copy, or prefetch's gbxmodel +0x30) */
/* , PRIORITY: sem_bpri = the priority of the draw being recorded, from its object sphere's screen radius: 16 + 4 log2(px), 1 ..
 * 190 (4 steps per doubling: px 1 -> 16, 32 -> 36, 256 -> 48), a transparent pass one doubling lower; 200 = no sphere (size unknown: never
 * shed before a known-small object), 254 = the eye inside the sphere, 255 = first person. It orders the draw under a model budget
 * (sem_draw), the build / stream queue below, and the eviction (sem_evict: p->pri).
 * BEST-FIRST BUILD / STREAM QUEUE: a part that needs its table built or streamed gets it at once while the frame's budget lasts (as
 * before: first come), and is otherwise OFFERED to the queue (the 8 best of the frame, by priority). While a backlog exists (offers of
 * the last frame were left over: a level start, a restart without the .smm, many evictions) nothing is built at the record: every part
 * is offered and the queue is served at the end of recording (sem_bqrun, from sem_draw), best first, under the same budget (the first
 * always). So after a restart the largest objects on screen get their lines first, not whichever Halo draws first. */
#define SEM_BQN       8u
struct sem_bq { struct sem_rec r; struct sem_part *p; const u8 *sh; u32 am, pri, idx; float sc[2]; };
static struct sem_bq sem_bq[SEM_BQN];
static u32 sem_bpri, sem_bpen, sem_bqn, sem_bqoff, sem_bqdefer;   /* (sem_bpen = the contrast penalty in sem_bpri) */   /* queue entries, offers of the frame, backlog mode (the last frame left offers unserved) */

/* the base map of a type-4 shader when its alpha can be sampled on the CPU (2D, power-of-two, DXT1 / 3 / 5 or a swizzled alpha format), else 0 */
SE_NI const u8 *sem_amel(const u8 *sh)
{
    u32 id = *(const u32 *)(sh + 0xB0), te, bt, el, fmt, w, h;
    if (id == 0xFFFFFFFFu || !SE_TAGS || !se_readable(SE_TAGS + (id & 0xFFFFu) * 0x20u, 0x20u)) return 0;
    te = SE_TAGS + (id & 0xFFFFu) * 0x20u; bt = *(const u32 *)(te + 0x14u);
    if (!se_readable(bt, 0x68u) || !*(const u32 *)(bt + 0x60u) || !se_readable(el = *(const u32 *)(bt + 0x64u), 0x30u)) return 0;
    fmt = *(const u16 *)(el + 0xCu); w = *(const u16 *)(el + 4u); h = *(const u16 *)(el + 6u);
    if (*(const u16 *)(el + 0xAu) || (*(const u16 *)(el + 0xEu) & 0x10u) || !w || !h || (w & (w - 1u)) || (h & (h - 1u)) || w > 4096u || h > 4096u) return 0;
    return (fmt <= 3u && fmt != 1u) || fmt == 8u || fmt == 9u || fmt == 11u || (fmt >= 14u && fmt <= 16u) ? (const u8 *)el : 0;
}
/* the sampler of the base map (pixels resident now), 0 = not now */
SE_NI u32 sem_asetup(const u8 *sh, struct sem_as *a)
{
    const u8 *el = sem_amel(sh); u32 px, n, f;
    if (!el) return 0;
    a->w = *(const u16 *)(el + 4u); a->h = *(const u16 *)(el + 6u); a->fmt = f = *(const u16 *)(el + 0xCu);
    if (el[0xE] & 0x80u) {                                    /* the texture cache: this element's entry, loaded */
        u32 d = *(const u32 *)(el + 0x24u), arr = *(const u32 *)0x2E2D30u, e;
        if (d == 0xFFFFFFFFu || !se_readable(arr, 0x38u)) return 0;
        e = *(const u32 *)(arr + 0x34u) + 0x20u * (d & 0xFFFFu);
        if (!se_readable(e, 0x20u) || *(const u32 *)(e + 8u) != (u32)el || !*(const u8 *)(e + 4u)) return 0;
        px = *(const u32 *)(el + 0x2Cu);
    } else {
        u32 t = *(const u32 *)(el + 0x28u);
        if (!se_readable(t, 8u)) return 0;
        px = *(const u32 *)(t + 4u); px = px < 0x8000000u ? px | 0x80000000u : px;
    }
    n = f >= 14u ? ((a->w + 3u) >> 2) * ((a->h + 3u) >> 2) * (f == 14u ? 8u : 16u) : a->w * a->h * (f == 11u ? 4u : f == 3u || f == 8u || f == 9u ? 2u : 1u);
    if (!se_readable(px, n)) return 0;
    a->px = (const u8 *)px;
    for (n = 0; n < 2u; n++) {                                /* model scale x shader scale (0 = 1) */
        float m = sem_bctx[n], g = ((const float *)(sh + 0x9Cu))[n];
        (&a->su)[n] = (m > 1e-6f || m < -1e-6f ? m : 1.0f) * (g > 1e-6f || g < -1e-6f ? g : 1.0f);
    }
    return 1;
}
SE_NI u32 sem_texel(const struct sem_as *a, u32 x, u32 y)
{
    const u8 *b; u32 i = (y & 3u) * 4u + (x & 3u), o = 0, bit = 1, mx = 1, my = 1, k;
    if (a->fmt >= 14u) {
        b = a->px + (((y >> 2) * ((a->w + 3u) >> 2) + (x >> 2)) << (a->fmt == 14u ? 3 : 4));
        if (a->fmt == 14u) return *(const u16 *)b > *(const u16 *)(b + 2) || ((*(const u32 *)(b + 4) >> (2u * i)) & 3u) != 3u ? 255u : 0u;
        if (a->fmt == 15u) return (b[i >> 1] >> (4u * (i & 1u)) & 15u) * 17u;
        k = 3u * i; k = ((u32)b[2u + (k >> 3)] | (u32)b[3u + (k >> 3)] << 8) >> (k & 7u) & 7u;   /* DXT5 */
        if (!k) return b[0];
        if (k == 1u) return b[1];
        if (b[0] > b[1]) return ((8u - k) * b[0] + (k - 1u) * b[1]) / 7u;
        return k == 6u ? 0u : k == 7u ? 255u : ((6u - k) * b[0] + (k - 1u) * b[1]) / 5u;
    }
    while (mx < a->w || my < a->h) {                          /* NV2A swizzle: x and y bits interleaved, x first */
        if (mx < a->w) { if (x & mx) o |= bit; bit <<= 1; mx <<= 1; }
        if (my < a->h) { if (y & my) o |= bit; bit <<= 1; my <<= 1; }
    }
    if (a->fmt == 11u) return a->px[4u * o + 3u];
    if (a->fmt <= 2u) return a->px[o];                         /* A8, AY8 */
    k = a->px[2u * o + 1u];                                    /* A8Y8, A4R4G4B4, A1R5G5B5: the high byte */
    return a->fmt == 9u ? (k >> 4) * 17u : a->fmt == 8u ? (k & 0x80u ? 255u : 0u) : k;
}
SE_AI s32 sem_floor(float x) { s32 i = (s32)x; return (float)i > x ? i - 1 : i; }
/* SEM_AF when a sample along the face edge x-y (original vertices: their own UVs) fails the alpha test */
SE_NI u32 sem_aedge(const struct sem_as *a, const u8 *vd, u32 x, u32 y)
{
    const s16 *p = (const s16 *)(vd + 32u * x + 24u), *q = (const s16 *)(vd + 32u * y + 24u); u32 k;
    for (k = 0; k <= 4u; k++) {
        float t = 0.25f * (float)k, u = ((float)p[0] + t * (float)(q[0] - p[0])) * (a->su / 32767.0f), v = ((float)p[1] + t * (float)(q[1] - p[1])) * (a->sv / 32767.0f);
        if (!(u > -1e6f && u < 1e6f && v > -1e6f && v < 1e6f)) return SEM_AF;
        if (sem_texel(a, (u32)sem_floor(u * (float)a->w) & (a->w - 1u), (u32)sem_floor(v * (float)a->h) & (a->h - 1u)) <= SEM_AREF) return SEM_AF;
    }
    return 0;
}
/* after a build's triangle loop: alpha-failed edges become FLAT (dropped); a part losing more than half its edges: all dropped (foliage) */
/* the build's scratch records: a raw face (24 B: the exact unit plane, its first vertex, the node / dominant node, def, used, the stored
 * index) and a raw edge (12 B: ab, its two raw faces (f2 = f1 while open), the node (rigid), the SE_* / SEM_AF / SEMS_DEF flags) */
struct sem_rf { float n[3], d; u16 v0, idx; u8 dom, def, used, pad; };
struct sem_re { u32 ab; u16 f1, f2, node; u8 fl, cv; };   /* cv : an interior edge - non-manifold / inconsistent, or a concave crease (sem_cvx) */
SE_NI void sem_afin(struct sem_re *raw, u32 ne)
{
    u32 t, drop = 0, all = 0;
    for (t = 0; t < ne; t++) if (!(raw[t].fl & SE_FLAT)) { all++; drop += !!(raw[t].fl & SEM_AF); }
    for (t = 0; t < ne; t++) {
        if ((raw[t].fl & SEM_AF) || 2u * drop > all) raw[t].fl |= SE_FLAT;
        raw[t].fl &= ~SEM_AF;
    }
    seam_rst[SR_ABUILD]++; seam_rst[SR_ADROP] += 2u * drop > all ? all : drop; seam_rst[SR_AKEEP] += 2u * drop > all ? 0u : all - drop;
}
/* the stored face: the quantised normal, d through the face's first vertex in sem_fd's arithmetic */
SE_NI void sem_fq(struct sem_f *f, const struct sem_rf *r, const u8 *vd)
{
    const float *v0 = (const float *)(vd + 32u * r->v0); u32 k;
    for (k = 0; k < 3u; k++) { float a = r->n[k] * 32767.0f; f->n[k] = (s16)(s32)(a < 0.0f ? a - 0.5f : a + 0.5f); }
    f->dom = r->dom; f->fl = r->def ? SEM_F_DEF : 0u;
    f->d = -(((float)f->n[0] * v0[0] + (float)f->n[1] * v0[1] + (float)f->n[2] * v0[2]) * (1.0f / 32767.0f));
}
/* the stored edge word of a raw edge (its faces' stored indices) */
SE_NI u32 sem_fw(const struct sem_re *e, const struct sem_rf *rf)
{
    return rf[e->f1].idx | (u32)rf[e->f2].idx << 16 | (e->fl & SE_CREASE ? SEM_E_CREASE : 0u) |
           (e->fl & (SE_NONMAN | SE_INCONS) ? SEM_E_NOSIL : 0u) | (e->fl & SEMS_DEF ? SEM_E_DEF : 0u) | (u32)e->cv << 31;   /* (SEM_E_CCV; also set on NOSIL edges, harmless) */
}
/* , the CONVEX / CONCAVE SPLIT (design docs/modules/geaa.md), one pass over a build's raw edges after its triangle loop: a
 * manifold edge a -> b (face 1's winding) is concave when (n1 x n2) . (b - a) < 0 (face 2 bends towards face 1's front). A concave edge is
 * a silhouette only where its back face lies behind its front face: the eye sees the edge through the surface, so its line is hidden (the
 * depth test) - never a VISIBLE silhouette. A concave PLAIN edge (its lines: silhouettes only) is therefore not stored (FLAT); a concave
 * crease is kept as a crease only (cv: SEM_E_CCV). Open, inconsistent and deforming edges (SEMS_DEF: the pose can make them convex) stay
 * as they are; cv also marks the non-manifold / inconsistent edges (cv = INTERIOR: the skinned batches store them last, sems_build). */
static const float sem_o3[3];
SE_NI void sem_cvx(struct sem_re *e, u32 ne, const struct sem_rf *rf, const u8 *vd)
{
    for (; ne; ne--, e++) {
        float c[3], q;
        if (e->fl & (SE_NONMAN | SE_INCONS)) { e->cv = 1u; continue; }
        if (!SE_LODCV || (e->fl & (SE_FLAT | SE_OPEN | SEMS_DEF)) || !se_plane(sem_o3, rf[e->f1].n, rf[e->f2].n, c, &q) ||   /* (c = n1 x n2, unit) */
            !(se_dot3(c, (const float *)(vd + 32u * (e->ab >> 16))) < se_dot3(c, (const float *)(vd + 32u * (e->ab & 65535u))))) continue;
        if (e->fl & SE_CREASE) e->cv = 1u; else e->fl |= SE_FLAT;
    }
}
/* a new table's edge lengths (length LOD: el[i] = 255 x length / emax) from the bind positions */
SE_NI void sem_elen(struct sem_part *p, const u8 *vd)
{
    const struct sem_e *e = sem_ea(p); u8 *o = sem_el(p); float mx = 0.0f, d[3]; u32 i, k, pass;
    for (pass = 0; pass < 2u; pass++) {
        for (i = 0; i < p->ne; i++) {
            u32 a = e[i].ab & 65535u, b = e[i].ab >> 16; float l;
            for (k = 0; k < 3u; k++) d[k] = ((const float *)(vd + 32u * a))[k] - ((const float *)(vd + 32u * b))[k];
            l = sse_sqrt(se_dot3(d, d));
            if (!pass) { if (l > mx) mx = l; }
            else o[i] = (u8)(s32)(255.0f * l / mx + 0.5f);
        }
        if (!(mx > 1e-9f && mx < 1e9f)) { mx = 0.0f; break; }         /* (degenerate: no length LOD; el stays 0) */
    }
    p->emax = mx;
}
/* the sphere (centre, radius; node space) around the box of n edges' ends; no edge: r -1 */
SE_NI void sem_ebox(const struct sem_e *e, u32 n, const u8 *vd, float *o)
{
    float lo[3] = { 1e30f, 1e30f, 1e30f }, hi[3] = { -1e30f, -1e30f, -1e30f }, d[3]; u32 i, k;
    for (i = 0; i < 2u * n; i++) {
        const float *v = (const float *)(vd + 32u * (i & 1u ? e[i >> 1].ab >> 16 : e[i >> 1].ab & 65535u));
        for (k = 0; k < 3u; k++) { if (v[k] < lo[k]) lo[k] = v[k]; if (v[k] > hi[k]) hi[k] = v[k]; }
    }
    if (!n) { o[0] = o[1] = o[2] = 0.0f; o[3] = -1.0f; return; }
    for (k = 0; k < 3u; k++) { o[k] = 0.5f * (lo[k] + hi[k]); d[k] = 0.5f * (hi[k] - lo[k]); }
    o[3] = sse_sqrt(se_dot3(d, d)) * 1.001f + 1e-4f;
}
/* a new rigid table's node spheres (node space) of the nodes' kept edge endpoints (no edges: r -1, never drawn anyway) */
SE_NI void sem_sph(struct sem_part *p, const u8 *vd)
{
    const u16 *er = sem_er(p); u32 node;
    for (node = 0; node < p->nn; node++) sem_ebox(sem_ea(p) + er[node], er[node + 1u] - er[node], vd, sem_sp(p) + 4u * node);
}
/* the cluster key of a face: the cube face of its normal (3 bits), then the Morton number of a vertex of it in the part's
 * box (4 bits per axis; lo, sc = 15.999 / the box's sides) */
SE_NI u32 sem_ckey(const float *n, const float *v, const float *lo, const float *sc)
{
    u32 k, b, m = 0, key, q[3];
    for (k = 1; k < 3u; k++) if (fabsf_(n[k]) > fabsf_(n[m])) m = k;
    key = m << 1 | (n[m] < 0.0f);
    for (k = 0; k < 3u; k++) q[k] = (u32)(s32)((v[k] - lo[k]) * sc[k]);
    for (b = 4; b--;) for (k = 0; k < 3u; k++) key = key << 1 | (q[k] >> b & 1u);
    return key;
}
/* a new rigid table's cluster records (their nf / ne / nc are set): the sphere and the cone (see struct sem_c) */
SE_NI void sem_cbuild(struct sem_part *p, const u8 *vd)
{
    const struct sem_e *E = sem_ea(p); const struct sem_f *F = sem_fa(p); const float *sp = sem_sp(p);
    struct sem_c *c = sem_ca(p); const u16 *cs = sem_cs(p); u32 node, ci, i, k, pass;
    for (node = 0; node < p->nn; node++, sp += 4) for (ci = cs[node]; ci < cs[node + 1u]; ci++, F += c->nf, E += c->ne, c++) {
        float b[4], ax[3] = { 0.0f, 0.0f, 0.0f }, cm = 1.0f, R, l, al = 0.0f, q = sp[3] * (1.0f / 32767.0f); s32 x;
        sem_ebox(E, c->ne, vd, b);
        if (b[3] < 0.0f) { se_cp3(b, sp); b[3] = 0.0f; }
        for (k = 0; k < 3u; k++) {                           /* the centre as stored (inside the node's box, so within its sphere) */
            x = (s32)((b[k] - sp[k]) / q + 32767.5f) - 32767; c->c[k] = (s16)x; b[k] = sp[k] + (float)x * q;
        }
        R = b[3] + 2.0f * q;
        for (pass = 0; pass < 2u; pass++) {                  /* 0: the axis = the sum of the covered normals; 1: the cone around the stored axis, the planes' reach */
            for (i = 0; i < c->nf + 2u * c->ne; i++) {
                u32 w = i < c->nf ? 0u : E[(i - c->nf) >> 1].fw;
                const struct sem_f *f = i < c->nf ? F + i : sem_fa(p) + ((i - c->nf) & 1u ? SEM_E_F2(w) : SEM_E_F1(w));
                float n[3] = { (float)f->n[0], (float)f->n[1], (float)f->n[2] };
                if (!pass) { for (k = 0; k < 3u; k++) ax[k] += n[k]; continue; }
                l = se_dot3(ax, n) * (1.0f / 32767.0f); if (l < cm) cm = l;       /* (|n| = 32767 +- 1e-4: inside the cone's 2e-3) */
                l = fabsf_(sem_fd(f, b)); if (l > R) R = l;
            }
            if (pass) break;
            l = sse_sqrt(se_dot3(ax, ax)) + 1e-9f;
            for (k = 0; k < 3u; k++) { x = (s32)(125.0f * ax[k] / l + 125.5f) - 125; c->ax[k] = (signed char)x; ax[k] = (float)x; }
            al = sse_sqrt(se_dot3(ax, ax)) + 1e-9f;
            for (k = 0; k < 3u; k++) ax[k] /= al;
        }
        al *= 255.0f / 127.0f;                               /* (255 x |ax / 127| of the stored axis; cm = the cone's cosine around it) */
        R = (R * 1.002f + 2e-4f * sp[3]) / q + 1.0f;
        l = al * (sse_sqrt(1.0f - cm * cm) + 2e-3f) + 1.0f;
        if (!(R < 65535.0f)) { R = 65535.0f; cm = 0.0f; }
        c->r = (u16)(s32)R; c->sn = (u8)(s32)l; c->cs = (u8)(s32)(al * cm + 1.0f);
        if (!(cm > 0.05f) || !(l < 255.0f)) { c->ax[0] = c->ax[1] = c->ax[2] = 0; c->sn = c->cs = 255u; }
    }
}

/* One transient scratch allocation: weld IDs, nodes, hashes, raw edges and raw faces.
 * Winding is normalised to the compressed vertex normal (as occ_scenery does),
 * so the plane front sign is +1, independent of the part's strip winding. */
SE_NI u32 sem_build(struct sem_part *p, const struct sem_rec *r)
{
    u32 nv = *(const u32 *)(r->part + 0x58), ni = *(const u32 *)(r->part + 0x48);
    u32 prim = *(const u16 *)(r->part + 0x44), ib = *(const u32 *)(r->part + 0x50);
    u32 whn = 1, ehn = 1, bytes, scratch = 0, t, k, j, ne = 0, keep = 0, reason = 3, nn = 0, nf = 0;
    const u8 *vd = (const u8 *)(r->data | 0x80000000u); const u16 *ix;
    u16 *weld, *wh, *fk, *fo, *fs; u8 *nodes; u32 *eh; struct sem_re *raw; struct sem_rf *rf;
    u16 counts[64] = {0}, fcnt[64] = {0}, cst[64]; float blo[6] = { 1e30f, 1e30f, 1e30f, -1e30f, -1e30f, -1e30f }; u32 hv = !p->kind || p->kx, hash = 0, start = se_tsc(), am = sem_bamap + 1u > 1u ? sem_bamap : 0u;
    struct sem_as as;
    if (!nv || nv > SE_MAXV || !ni || ni > 20000u || prim > 1u || !se_readable(ib, 8u)) goto out;
    if (am && !sem_asetup(sem_bsh, &as)) { seam_rst[SR_ANR]++; sem_bfail = 1; reason = 0; goto out; }   /* pixels not resident yet */
    ix = (const u16 *)*(const u32 *)(ib + 4u);
    if (!se_readable((u32)ix, (prim ? ni + 2u : ni * 3u) * 2u) ||
        r->data + nv * 32u > 0x8000000u || !se_readable((u32)vd, nv * 32u)) goto out;
    while (whn < 2u * nv) whn <<= 1;
    while (ehn < 6u * ni) ehn <<= 1;
    bytes = 4u * nv + 2u * whn + 4u * ehn + ni * (3u * sizeof(struct sem_re) + sizeof(struct sem_rf) + 8u) + 65540u;   /* (+ 8 B per triangle + 64 KB: the faces' cluster keys, their order, the sort's counts) */
    scratch = se_kalloc(bytes, 4u); if (!scratch) { seam_rst[SR_SCR]++; reason = 0; goto out; }
    if (bytes > seam_bst[SB_SCRPEAK]) seam_bst[SB_SCRPEAK] = bytes;
    se_zero32((u32 *)scratch, (bytes + 3u) >> 2);
    weld = (u16 *)scratch; nodes = (u8 *)(scratch + 2u * nv);
    wh = (u16 *)(scratch + 4u * nv); eh = (u32 *)(wh + whn); raw = (struct sem_re *)(eh + ehn); rf = (struct sem_rf *)(raw + 3u * ni); fk = (u16 *)(rf + ni); fo = fk + ni; fs = fo + 2u * ni + 32770u;
    for (t = 0; t < nv; t++) {
        const u32 *v = (const u32 *)(vd + 32u * t); u32 h, i; s32 node = sem_node((const u8 *)v);
        if (node < 0) { reason = 2; goto out; }
        nodes[t] = (u8)node;
        for (k = 0; k < 3u; k++) {
            float x = se_f(v[k]);
            if (!(x > -1e5f && x < 1e5f)) goto out;
            if (x < blo[k]) blo[k] = x;
            if (x > blo[k + 3u]) blo[k + 3u] = x;                /* (the part's box, for the cluster keys) */
        }
        hash = se_sum(hash, v, 32u);
        h = (v[0] * 73856093u ^ v[1] * 19349663u ^ v[2] * 83492791u ^ (u32)node) & (whn - 1u);
        while ((i = wh[h])) {
            if (nodes[i - 1u] == node && !se_ne32(vd + 32u * (i - 1u), v, 3)) break;
            h = (h + 1u) & (whn - 1u);
        }
        if (!i) wh[h] = (u16)(t + 1u), i = t + 1u;
        weld[t] = (u16)(i - 1u);
    }
    hash = se_sum(hash, (const u32 *)ix, ((prim ? ni + 2u : ni * 3u) * 2u) & ~3u);
    for (t = 0; t < ni; t++) {
        u32 a, b, c, v[3], o[3];
        float n[3], d, normal[3];
        j = prim ? t : 3u * t; a = ix[j]; b = ix[j + 1u]; c = ix[j + 2u];
        if (a >= nv || b >= nv || c >= nv) goto out;
        if (prim && (t & 1u)) { k = b; b = c; c = k; }
        o[0] = a; o[1] = b; o[2] = c;                       /* (the face's own vertices: their UVs) */
        a = weld[a]; b = weld[b]; c = weld[c];
        if (a == b || a == c || b == c) continue;
        if (nodes[a] != nodes[b] || nodes[a] != nodes[c]) { reason = 2; goto out; }
        if (!se_plane((const float *)(vd + 32u * a), (const float *)(vd + 32u * b), (const float *)(vd + 32u * c), n, &d)) continue;
        dec_normal(*(const u32 *)(vd + 32u * a + 12u), normal);
        if (se_dot3(n, normal) < 0.0f) { k = b; b = c; c = k; k = o[1]; o[1] = o[2]; o[2] = k; for (k = 0; k < 3u; k++) n[k] = -n[k]; d = -d; }
        v[0] = a; v[1] = b; v[2] = c;
        se_cp3(rf[t].n, n); rf[t].d = d; rf[t].v0 = (u16)a; rf[t].dom = nodes[a];
        for (k = 0; k < 3u; k++) {
            u32 x = v[k], y = v[(k + 1u) % 3u], lo = x < y ? x : y, hi = x ^ y ^ lo;
            u32 h = ((lo | hi << 16) * 2654435761u) & (ehn - 1u), i, af = am ? sem_aedge(&as, vd, o[k], o[(k + 1u) % 3u]) : 0u;
            struct sem_re *e;
            while ((i = eh[h])) {
                u32 ab = raw[i - 1u].ab;
                if (ab == (x | y << 16) || ab == (y | x << 16)) break;
                h = (h + 1u) & (ehn - 1u);
            }
            if (!i) {
                eh[h] = ++ne; e = &raw[ne - 1u]; e->ab = x | y << 16;
                e->node = nodes[x]; e->fl = (u8)(SE_OPEN | af); e->f1 = e->f2 = (u16)t;
            } else {
                e = &raw[i - 1u]; e->fl |= (u8)af;
                if (!(e->fl & SE_OPEN)) { e->fl = (e->fl & ~SE_FLAT) | SE_NONMAN | SE_CREASE; continue; }
                e->fl &= ~SE_OPEN; e->f2 = (u16)t;
                if ((e->ab & 0xFFFFu) == x) e->fl |= SE_INCONS | SE_CREASE;
                else if (se_dot3(rf[e->f1].n, n) > 0.99985f) e->fl |= SE_FLAT;
                else if (se_dot3(rf[e->f1].n, n) < 0.8660254f) e->fl |= SE_CREASE;
            }
        }
    }
    sem_cvx(raw, ne, rf, vd);                               /* concave plain edges dropped, concave creases marked */
    if (am) sem_afin(raw, ne);                              /* alpha-failed edges dropped */
    for (t = 0; t < ne; t++) if (!(raw[t].fl & SE_FLAT)) {
        counts[raw[t].node]++; keep++; rf[raw[t].f1].used = rf[raw[t].f2].used = 1;
        if (raw[t].node >= nn) nn = raw[t].node + 1u;
    }
    if (keep > SE_MAXE) goto out;
    for (t = 0; t < ni; t++) if (rf[t].used) { fcnt[rf[t].dom]++; nf++; }
    if (nf > SEM_MAXF) { seam_rst[SR_BIG]++; goto out; }    /* (14-bit face indices) */
    sem_tfree(&p->tab); p->disk = p->wq = 0; sem_wbad(p);       /* retain the live edge VB until the replacement is complete */
    if (!hv) se_zero32((u32 *)p->bs, 4u);
    p->kind = 0; p->ne = p->nf = p->nn = 0; p->emax = 0.0f; p->nv = nv;
    SEM_NCL(p) = 0;
    if (keep) {
        u16 *er, *fr, *cs; struct sem_f *F; struct sem_e *dst; struct sem_c *C = 0; u32 ncl = 0, last = 0, cn = 0, st;
        /* the faces by node, then by the cell of their normal (sem_ckey); a cluster = a run of them: up to SEM_CF, cut at a
         * node, and at another cube face once it has SEM_CF / 2. fk[t] becomes the face's cluster, fo the cluster / class edge counts */
        for (k = 0; k < 3u; k++) blo[k + 3u] = 15.999f / (blo[k + 3u] - blo[k] + 1e-9f);
        for (t = 0; t < ni; t++) if (rf[t].used) { fk[t] = (u16)sem_ckey(rf[t].n, (const float *)(vd + 32u * rf[t].v0), blo, blo + 3); fo[fk[t] + 1u]++; }   /* (a counting sort by the key, then by node) */
        for (t = 0; t < 32768u; t++) fo[t + 1u] += fo[t];
        for (t = 0; t < ni; t++) if (rf[t].used) fs[fo[fk[t]]++] = (u16)t;
        for (t = j = 0; t < 64u; t++) { cst[t] = (u16)j; j += fcnt[t]; }
        for (j = 0; j < nf; j++) { t = fs[j]; rf[t].idx = cst[rf[t].dom]++; fo[rf[t].idx] = (u16)t; }
        for (j = 0; j < nf; j++) {
            t = fo[j]; k = rf[t].dom << 3 | fk[t] >> 12;
            if (!j || cn == SEM_CF || k >> 3 != last >> 3 || (k != last && cn >= SEM_CF / 2u)) { if (!j || k >> 3 != last >> 3) cst[k >> 3] = (u16)ncl; ncl++; cn = 0; }
            last = k; cn++; fk[t] = (u16)(ncl - 1u);
        }
        st = nf >= SEM_CMINF;                                 /* (a small part stores no clusters: its faces and edges are only in their order) */
        if (!sem_talloc(&p->tab, sem_pbytes(0, nn, nf, keep, nv, st ? ncl : 0u))) { seam_rst[SR_ARF]++; reason = 0; goto out; }
        p->nn = (u16)nn; p->nf = (u16)nf; p->ne = keep;
        er = sem_er(p); fr = sem_fr(p); F = sem_fa(p); dst = sem_ea(p);
        for (t = k = j = 0; t < nn; t++) { er[t] = (u16)k; k += counts[t]; fr[t] = (u16)j; j += fcnt[t]; }
        er[nn] = (u16)k; fr[nn] = (u16)j;
        if (st) {
            SEM_NCL(p) = ncl; cs = sem_cs(p); C = sem_ca(p); cs[nn] = (u16)ncl;
            for (t = nn; t--;) cs[t] = fcnt[t] ? cst[t] : cs[t + 1u];
            se_zero32((u32 *)C, 4u * ncl);
        }
        se_zero32((u32 *)fo, ncl + 1u);
        for (t = 0; t < ni; t++) if (rf[t].used) { if (st) C[fk[t]].nf++; sem_fq(&F[rf[t].idx], &rf[t], vd); }
#define SEM_EG(e) (2u * fk[(e)->f1] + !((e)->fl & (SE_CREASE | SE_OPEN)))
        for (t = 0; t < ne; t++) if (!(raw[t].fl & SE_FLAT)) { k = SEM_EG(&raw[t]); fo[k + 1u]++; if (st) { C[k >> 1].ne++; C[k >> 1].nc += !(k & 1u); } }
        for (t = 0; t < 2u * ncl; t++) fo[t + 1u] += fo[t];
        for (t = 0; t < ne; t++) if (!(raw[t].fl & SE_FLAT)) { j = fo[SEM_EG(&raw[t])]++; dst[j].ab = raw[t].ab; dst[j].fw = sem_fw(&raw[t], rf); }
        sem_sph(p, vd); sem_elen(p, vd); sem_vcopy(p, vd);
        if (st) sem_cbuild(p, vd);
    }
    sem_hash(r, &p->hash); if (hv) semh_drop(p); p->state = 1; p->amap = am;
    sem_serial++; sem_dirty = 1; SEM_ST(SR_BUILD);
    if (SE_COUNT) { DET_SCOPE(); seam_rst[SR_EDGES] += keep; }
    if (p->had == 1u) seam_rst[SR_RBLD]++;
    reason = 1;
out:
    if (scratch) GS_KFREE(scratch);
    sem_buildus += (se_tsc() - start) / pf_k();
    if (reason != 1u) p->state = reason;
    return reason;
}
/* the part of the draw being recorded needs a table and did not get one now: into the frame's best SEM_BQN by priority */
SE_NI void sem_bqoffer(struct sem_part *p, const struct sem_rec *r)
{
    u32 k, j;
    sem_bqoff++;
    for (k = 0; k < sem_bqn; k++) { if (sem_bq[k].p == p) return; if (sem_bq[k].pri < sem_bpri) break; }
    if (k == SEM_BQN) return;
    if (sem_bqn < SEM_BQN) sem_bqn++;
    for (j = sem_bqn - 1u; j > k; j--) sem_bq[j] = sem_bq[j - 1u];
    sem_bq[k].r = *r; sem_bq[k].p = p; sem_bq[k].sh = sem_bsh; sem_bq[k].am = sem_bamap; sem_bq[k].pri = sem_bpri; sem_bq[k].idx = sem_frame->n;
    sem_bq[k].sc[0] = sem_bctx ? sem_bctx[0] : 0.0f; sem_bq[k].sc[1] = sem_bctx ? sem_bctx[1] : 0.0f;
}
/* Whole builds and S-HYB conversions share the frame's GEAA allowance. Idle time may pay for a larger build;
 * paused frames can precompute up to one 30 Hz frame. Over-cap parts are admitted by age only (sem_aged); no first-arrival or map-grace exemption. */
SE_NI u32 sem_bcap(void)
{
    u32 us = sem_paused() ? 33333u : gov_slack_us >> 1;
    return us > 1000u ? us : 1000u;
}
SE_AI u32 sem_best(const struct sem_rec *r) { return (*(const u32 *)(r->part + 0x48) * sem_brate) >> 8; }
/* , NO PART STARVES (lost in 114gc): a part that wants its table and has not got it (held over the cap, queued and not
 * served) is stamped (p->pri: first / last frame). After SEM_AGE frames in a row (first person: SEM_AGEFP; a gap over SEM_AGEGAP frames
 * restarts the wait) it is AGED: built at its next record, whatever its estimate, ONE aged build per frame (sem_agefr). The table is built
 * once and cached; it is never spread over frames, and the lines drawn are always this frame's. Owner (066): a frame or two without edges is
 * fine, a hitch is not, a part that never gets its lines is worse than both. */
#define SEM_AGE    30u
#define SEM_AGEFP  4u
#define SEM_AGEGAP 8u
#define SEM_AGERT  8u                         /* retry wait of an aged part whose build found no room / failed (others: SEM_RETRY). Worst case to a table:
                                               * SEM_AGE (SEM_AGEFP) frames, + SEM_AGERT per failed attempt (1 when only the eviction cap held it), + one frame
                                               * per aged part ahead of it (one aged build per frame); the wait stamp is kept through the retry wait */
static u32 sem_agefr = ~0u;                   /* the frame of the last aged build */
SE_AI u32 sem_aged(const struct sem_part *p)
{
    u32 now = occ_frame_no & 0xFFFFu;
    return ((now - p->pri) & 0xFFFFu) <= SEM_AGEGAP && ((now - (p->pri >> 16)) & 0xFFFFu) >= (sem_bpri == 255u ? SEM_AGEFP : SEM_AGE);
}
#ifdef TELEM
static u32 sem_wnow;
#ifdef DETCTR
u32 seam_skip;                                /* records skipped this frame, after the queue / CPU fallback */
#endif
#endif
SE_NI void sem_wmark(struct sem_part *p)
{
    u32 now = occ_frame_no & 0xFFFFu, first = p->pri >> 16, gap = (now - p->pri) & 0xFFFFu;
    if (gap > SEM_AGEGAP) first = now;
    SEM_T(if (gap) sem_wnow++);
    SEM_TMAX(SR_BWMAX, (now - first) & 0xFFFFu);
    p->pri = first << 16 | now;
}
SE_NI u32 sem_bok(const struct sem_rec *r, u32 final)
{
    u32 bud = sem_bcap();
    if (!final && sem_bsmall) bud >>= 2;
    if (sem_buildus < bud && sem_best(r) <= bud - sem_buildus) return 1;
    SEM_T(seam_rst[SR_BWAIT]++);
    return 0;
}
/* final : the queue's call at the end of recording: the work is done now or not at all this frame (no offer) */
static struct sem_part *sem_lastp;            /* (debug colours): the part sem_find last looked at (0: none) */
SE_NI struct sem_part *sem_find(const struct sem_rec *r, u32 final)
{
    u32 h = ((u32)r->part >> 3u) & 255u, work, want, aged; struct sem_part *p;
    sem_lastp = 0;
    if (!sem_heads && !(sem_heads = (struct sem_part **)sem_alloc(256u * 4u))) return 0;
    for (p = sem_heads[h]; p; p = p->next) if (p->part == (u32)r->part) {
        if (p->vb != r->vb || p->data != r->data) { SEM_ST(SR_MOVED); return 0; }
        break;
    }
    if (!p) {
        /* Rebind a pointer-free cached table only after checking the geometry. */
        for (p = sem_all; p; p = p->all) if (!p->part && p->id == (u32)r->part - SE_TAGS) {
            u32 hash;
            if (!sem_hash(r, &hash) || hash != p->hash || *(const u32 *)(r->part + 0x58) != p->nv) {
                sem_pfree(p); p->state = 0; p->had = 2; sem_serial++; sem_dirty = 1; /* rebuild this part */
            } else SEM_T(seam_rst[SR_PBIND]++);
            p->part = (u32)r->part; p->vb = r->vb; p->data = r->data;
            p->next = sem_heads[h]; sem_heads[h] = p; break;
        }
    }
    if (!p) {
        if (sem_count >= SEM_MAXPART || !(p = (struct sem_part *)sem_alloc(sizeof *p))) { SEM_ST(SR_CAP); return 0; }
        p->part = (u32)r->part; p->vb = r->vb; p->data = r->data;
        p->id = (u32)r->part - SE_TAGS;
        p->next = sem_heads[h]; sem_heads[h] = p; p->all = sem_all; sem_all = p; sem_count++; sem_serial++; SEM_T(seam_rst[SR_PNEW]++);
    }
    work = (p->state == 4u || !p->state) &&                 /* saved in the .smm: read it; none: built (first draw / after an eviction) */
           !(semh_want && semh_hv(p) && !(p->h.hbytes & SEMH_DEAD));   /* not while S-HYB draws it from its edge VB (either kind) */
    if (work && (s32)(occ_frame_no - p->rfr) < 0) {         /* A memory failure waits SEM_RETRY frames; seeing the part does not extend the wait. */
        if (!p->state) { SEM_ST(SR_RETRY); if (!sem_pfm) sem_wmark(p); }   /* a retry wait keeps the age stamp alive (it must not restart the wait) */
        work = 0;
    }
    if (sem_pfm && work && !sem_pfok(p, r)) { work = 0; sem_pfres = 2u; }   /* a prefetch never evicts (1/4 of the pool stays free) */
    want = work && !p->state; aged = want && !sem_pfm && sem_aged(p) && sem_agefr != occ_frame_no;
    if (work && !final && sem_bqdefer && !aged) { sem_bqoffer(p, r); work = 0; }   /* a backlog: the queue decides at the end of recording */
    if (work) {
        u32 rb0 = sem_buildus;                              /* what rebuilding an EVICTED table costs this frame (the budget's memory signal) */
        if (p->state == 4u) RK(RK_STREAM, sem_stream(p));
        u32 byage = 0;
        if (!p->state && (sem_bok(r, final) || (byage = aged))) {   /* completed synchronously or not started */
            u32 us0 = sem_buildus, tri = *(const u32 *)(r->part + 0x48);
            if (!sem_room(28u * tri + 512u)) {               /* Reserve room before building; evictions are paced per frame, so a full
 * pool must not trigger repeated computation of a table that cannot fit. */
                if (sem_evf >= SEM_EVFR) p->rfr = occ_frame_no + 1u;  /* (the frame's eviction cap: room is being made) */
                else { p->rfr = occ_frame_no + (byage ? SEM_AGERT : SEM_RETRY); seam_rst[SR_PFULL]++; seam_rst[SR_ARF]++; se_nomem = 1; }   /* (full: nothing may go) */
                goto nobuild;
            }
            if (byage) { sem_agefr = occ_frame_no; seam_rst[SR_BAGED]++; }   /* (the aged slot is used only when the build really runs) */
            seam_rst[SR_SMISS]++; SEM_T(seam_rst[SR_BNEW + (p->had < 5u ? p->had : 0u)]++);
            RK(RK_BUILD, if (sem_build(p, r) == 2u) { p->state = 0; sems_build(p, r); });   /* blended / multi-node triangles: the skinned table */
            us0 = sem_buildus - us0; SEM_TMAX(SR_BUSMAX, us0); SEM_T(if (p->state != 1u) seam_rst[SR_BFAIL]++; else if (!p->tab) seam_rst[SR_BEMPTY]++);
            if (p->state == 1u && tri) {                    /* Cap outliers at 8x the rate, at least 16 us/triangle: preemption or a
 * page fault must not make every later part appear over budget. Decay by 1/4. */
                u32 cap = sem_brate > 512u ? 8u * sem_brate : 4096u;
                us0 = (us0 << 8) / tri; if (us0 > cap) us0 = cap;
                sem_brate = us0 > sem_brate ? us0 : sem_brate - ((sem_brate - us0) >> 2);
            }
            if (!p->state) p->rfr = occ_frame_no + (sem_evlim ? 1u : byage ? SEM_AGERT : SEM_RETRY);   /* (reason 0: scratch / arena refused; retried, never every frame;
                                                             * the frame's eviction cap - room is being made: next frame) */
            sem_evlim = 0;
        }
nobuild:
        if (!final && (p->state == 4u || !p->state) && (s32)(occ_frame_no - p->rfr) >= 0) sem_bqoffer(p, r);   /* (the frame's budget: queued) */
        if (p->had == 1u) sb_rbus += sem_buildus - rb0;
    }
    if (sem_pfm) { if (work) sem_pfres = p->state == 1u || p->state == 5u ? 1u : 2u; SEM_T(if (sem_pfres == 1u) p->arb |= 2u); }   /* not drawn: no wait */
    else if (want && !p->state) { sem_wmark(p); sem_wn++; }      /* wanted a build, has none: waiting (counted - conversions wait) */
    SEM_T(if (!sem_pfm && p->state >= 4u && !(semh_want && semh_hv(p))) sem_wmark(p));   /* (telem): a stream wait counts too (BWMAX: the longest no-lines run) */
    if (p->state == 1u && sem_bamap != ~0u && p->amap != sem_bamap) {   /* filtered with another base map (or none): rebuild once */
        if (!(p->arb & 1u)) { p->arb |= 1u; sem_pfree(p); p->state = 0; p->had = 3; p->rfr = occ_frame_no; sem_serial++; sem_dirty = 1; return 0; }
        SEM_ST(SR_AMIS);
    }
    if (p->state == 1u && p->kind) SEM_ST(SR_SKIN);  /* Skinned draws with a table */
    else if (p->state == 2u) SEM_ST(SR_SKIN);
    else if (p->state == 3u) SEM_ST(SR_BAD);
    if (sem_pfm) return p;                                  /* LRU / priority untouched, no conversion */
    SEM_T(if (!final) sem_pfg = (s32)(occ_frame_no - sem_pfls(p)) > (s32)SEM_PFGONE);   /* (telem): an arrival (sem_pfnv) */
    {   /* in the record ring: not evicted this or the next frame (only the kind it draws with - the other one ages, the LRU drops it) */
        u32 hl = semh_hv(p) && !(p->h.hbytes & SEMH_DEAD);
        if (p->state == 1u && !(semh_want && hl)) p->last = occ_frame_no;
        if (p->state == 1u || hl) p->pri = sem_bpri | sem_bpen << 24;   /* (+ the contrast penalty, bits 24..27) */
    }
    sem_lastp = p;
    return semh_find(p) ? p : 0;                            /* a table, or a live edge VB (conversions under the build budget) */
}

/* the end of recording: the queue's parts, best first, while the frame's build / stream budget lasts (the first always); a record of
 * this frame gets its table (it is drawn now). Offers left over = a backlog: the next frame defers everything to here. */
SE_NI void sem_bqrun(void)
{
    u32 k, done = 0;
    for (k = 0; k < sem_bqn; k++) {
        struct sem_bq *q = &sem_bq[k]; struct sem_part *p; struct sem_rec *r;
        if (sem_buildus >= sem_bcap()) break;                    /* The budget applies to the first part too */
        sem_bamap = q->am; sem_bsh = q->sh; sem_bctx = q->sc;
        sem_bfail = 0; sem_bsmall = 0; sem_bpri = q->pri; sem_bpen = 0;
        p = sem_find(&q->r, 1);
        if (q->p->state != 4u && q->p->state) done++;       /* (Built, streamed, or permanently refused: finished waiting) */
        if (!p) continue;
        seam_rst[SR_BQ]++;
        r = &sem_frame->rec[q->idx];
        if (q->idx < sem_frame->n && r->part == q->r.part && r->vb == q->r.vb && !r->model) r->model = p;
    }
    sem_bqdefer = sem_bqoff > done;
    sem_bqn = sem_bqoff = 0; sem_bctx = 0;
}
SE_NI void se_model_begin(void)
{
    u32 bytes = (2u * sizeof(struct sem_frame) + 4095u) & ~4095u;
    sem_frame = 0; SEM_T(seam_skip = 0);
    if (!(SE_SRC0 & 14u)) {
        /* All model-owned storage is CPU-only, so switching to BSP-only can
         * immediately return its entire arena/ring/list share to the BSP. */
        if (sem_abuf) { sem_apoll(); if (!sem_abusy()) { GS_KFREE(sem_abuf); sem_abuf = 0; sem_charge(); } }   /* (after a pending read) */
        if (sem_frames || sem_any()) {
            sem_reset();
            if (sem_frames) GS_KFREE((u32)sem_frames);
            if (sem_lists) GS_KFREE(sem_lists);
            sem_lfree();
            if (sem_fs) GS_KFREE((u32)sem_fs);
            sem_fs = 0; sem_fsn = sem_fsb = 0; sem_fx = 0;
            sem_frames = 0; sem_lists = 0; sem_tc = 0; sem_tcl = 0; se_nodebytes = 0; se_apeak();
        }
        return;
    }
    if (!(SE_SRC & 14u)) return;                  /* every model source off for the frame (the canary; nothing recorded or drawn; the
                                                   * tables stay resident) */
    if (sem_gen != pbc_mapgen || sem_sum != SE_MAPSUM) sem_reset();
    SEM_TMAX(SR_FUS, sem_buildus); SEM_T(seam_rst[SR_BWNOW] = sem_wnow; sem_wnow = 0);
    GPU_WAIT(sem_rec_wait = 0; sem_rec_culler[0] = sem_rec_culler[1] = 0);
    sem_buildus = 0; sem_bqn = sem_bqoff = 0; sem_wnl = sem_wn; sem_wn = 0; semh_relk = semh_want ? 0u : semh_relk < 255u ? semh_relk + 1u : 255u; semh_wblk = sem_wnl && semh_wblk < 8u ? semh_wblk + 1u : 0u; sem_evf = 0; sem_evlim = 0;
    SEH(seh_begin());
    if (sem_tblk > sem_pcap()) RK(RK_COMPACT, sem_trim());   /* the cap was lowered: evict / drain a little per frame */
    RK(RK_STREAM, sem_apoll());                                      /* the .smm reads that completed since the last frame */
    /* the load WAITS for Halo's precache / the BSP writer / reads of the last map (until 064 the first recorded draw gave it up
     * for the whole map: load_miss on Hardware: , and the next write replaced the file with only that session's tables). Parts drawn
     * meanwhile are built; sem_load merges the directory into them. */
    if (!sem_loaded) {
        if (!fz_busy() && !fx_corrupt && !se_w.h && !sem_abusy()) { sem_load(); sem_loaded = 1; }
        else SEM_T(seam_rst[SR_LDEF]++; seam_rst[SR_LWHY] |= (fz_busy() ? 1u : 0u) | (se_w.h ? 2u : 0u) | (fx_corrupt ? 4u : 0u) | (sem_abusy() ? 8u : 0u));
    }
    if (!sem_frames) {
        if (se_aused() + bytes > se_budget()) return;
        sem_frames = (struct sem_frame *)se_kalloc(bytes, 4u);
        if (!sem_frames) return;
        se_nodebytes = bytes; se_apeak();
    }
    sem_frame = &sem_frames[sem_slot++ & 1u];
    sem_frame->n = sem_frame->used = sem_frame->nfp = sem_frame->ntr = 0; sem_frame_no = occ_frame_no;
    sem_nseq0 = g_nup[0]; sem_cseq = 0;               /* only uploads after this point (this frame's) are captured */
    sem_pk[4] = ~0u;                                  /* no priority key yet (se_rows changes now) */
}
/* 1 = Halo's last node upload (nup_hook) is this draw's: this frame's, from the same ctx, node array and count, and 0x278258
 * still holds its rows (nothing else writes them: re/names.tsv 0x7E530). A record whose render_model skipped the upload (0x6F7xx's
 * mirror / ctx+0x84 1 / 2 paths) or whose upload was not the last one converts its matrices instead. */
SE_AI u32 sem_ncap(const u32 *ctx, u32 nn)
{
    return !seam_mcoff && g_nup[0] != sem_nseq0 && g_nup[1] == (u32)ctx && g_nup[2] == ctx[0] && g_nup[3] == nn && nn <= SEM_NB_CAPN;
}
/* the draw's node blocks (above) into o: Halo's rows (cap) or sems_rows of the matrices, + the scale */
SE_NI void sem_nfill(float *o, const u32 *ctx, u32 nn, u32 cap)
{
    const float *m = (const float *)ctx[0]; u32 i;
    for (i = 0; i < nn; i++, o += SEM_NB, m += 13u) {
        if (cap) {
            se_cpy32((u32 *)o, SEM_NB_HALO + 12u * i, 12u);
#ifdef TELEM
            { float t[12]; sems_rows(m, t); if (se_ne32(t, o, 12u)) seam_rst[SR_CBAD]++; }   /* (the bit-identity check, every captured node) */
#endif
        }
        else sems_rows(m, o);
        o[12] = m[0];
    }
}
/* 0 = the stored blocks b are the draw's (same rows and scales), without writing anything */
SE_NI u32 sem_nne(const float *b, const u32 *ctx, u32 nn, u32 cap)
{
    const float *m = (const float *)ctx[0]; u32 i;
    for (i = 0; i < nn; i++, b += SEM_NB, m += 13u) {
        float t[12];
        if (*(const u32 *)(b + 12) != *(const u32 *)m) return 1;
        if (cap) { if (se_ne32(b, SEM_NB_HALO + 12u * i, 12u)) return 1; }
        else { sems_rows(m, t); if (se_ne32(b, t, 12u)) return 1; }
    }
    return 0;
}
/* every opaque model draw is recorded (rigid, skinned, first-person); the kind is known once the part's table exists (sem_find),
 * so a draw whose source is off this frame (SEAM ADAPTIVE) is dropped before its node copy. Node blocks (SEM_NB: Halo's rows + scale) are
 * stored per draw - copied from Halo's upload when nup_hook's stamp is the draw's , else converted -, but a draw of the same
 * upload (CSHR, no compare) or with bit-identical blocks as the previous record shares that copy (an object's parts). */
#ifdef TELEM
/* Skip log (HW tuning): each DISTINCT part skipped (or recorded without a usable table), last 64.
 * e[0] = reason | shader type << 8 | shader flags (0x28) << 16 | object type << 24; e[1] = shader; e[2] = base-map bitmap tag id
 * (shader + 0xB0); e[3] = part. Reasons: 1 alpha / non-opaque shader, 2 big (> 64 nodes), 3 bad, 4 cap, 5 node cap, 6 no table yet /
 * build failed, 7 kind off. */
u32 seam_slog[64][4], seam_slog_n;
SE_NI void sem_slog(u32 why, const u8 *part, const u8 *shader)
{ DEV_SCOPE();
    u32 i, *e; const u8 *d = (const u8 *)g_sem_datum;
    for (i = 0; i < 64u; i++) if (seam_slog[i][3] == (u32)part && (seam_slog[i][0] & 255u) == why) return;
    e = seam_slog[seam_slog_n++ & 63u];
    e[0] = why | (shader ? (u32)(*(const u16 *)(shader + 0x24) & 255u) << 8 | (u32)shader[0x28] << 16 : 0u) |
           (d && se_readable((u32)d, 0x68u) ? (u32)(d[0x64] & 0x1Fu) << 24 : 0xFF000000u);
    e[1] = (u32)shader; e[2] = shader && se_readable((u32)shader, 0xB4u) ? *(const u32 *)(shader + 0xB0) : 0xFFFFFFFFu; e[3] = (u32)part;
}
#ifdef DETCTR
#define SEM_SLOG(w) sem_slog(w, part, shader)
#else
#define SEM_SLOG(w) do { } while (0)       /* (#779: the skip log (HW tuning; nobody reads seam_slog since #315) is a --det-ctr statement) */
#endif
#else
#define SEM_SLOG(w) do { } while (0)
#endif
/* ---- the GEAA (SEAM) BUDGET, r1  -------------------------------------------------------------------
 * SEAM is its own adaptive path (it replaced SEAM ADAPTIVE, / the AA menu entry 10 and the governor lever GL_SEAM are gone).
 * r1 : judge the TOTAL frame, not SEAM's own ms - the CPU runs ahead of the GPU, so most SEAM CPU overlaps; shed ONLY while the
 * frame is BELOW the framerate target, and only down to a perceived-quality FLOOR.
 * TRIGGER (sb_frame, seam_frame_begin = before the frame's models are recorded; inputs = gov_frame's numbers of the last frame, gov_pf_*:
 * frame us, CPU busy us, the last GPU span (age <= 32 frames) and the target = the mode's FRAME RATE, 33333 / 16667 us; 0 while
 * inactive: loading / a > 250 ms stall -> the level holds). work = max(CPU busy, GPU span), as the governor's 'limit'.
 *   BELOW TARGET = this frame AND the fast average (1/4) of the frame time > SB_LATE (105%) of the target (the governor's GE_LATE line),
 *   AND the work > SB_WORK (92%, the governor's 'over') - a late frame from pacing alone (vblank quantisation, a hitch) does not shed.
 *   Then, the raise hold (6 frames: the GPU span is 2 late) over and something eligible left: L jumps to the smallest 'next drop' of the
 *   last frame if below it, then + SB_STEP (2). Nothing eligible left = the FLOOR (counted). 078c: memory pressure that costs frame time
 *   (MEMORY PRESSURE below) raises too.
 *   RESTORE: the slow work average (rises 1/4, falls 1/16) < SB_LO (80%, the governor's 'under') of the target: L - 1 every SB_RH (20) frames
 *   x the back-off; nothing affected last frame (a stale level): L = 0 at once; 80..105%: hold. Back-off: a raise within 90 frames of a
 *   restore doubles the restore hold (x 8 max); 300 frames without a raise reset it.
 *   The governor sheds its own levers from 92% (0.5 s windows, before the frame is late); the budget acts only once frames ARE late.
 * WHAT MAY DROP (eligibility; the rest is the FLOOR, never shed): a model record that is not first person, eye-inside or of unknown size,
 *   smaller than SB_PROT (40 = 64 px screen radius), at least 2^(SB_NEAR / 2) = 4 world units (~12 m) away, AND whose contrast penalty
 *   (0..8) + distance class (dcl = log2(distance^2) - SB_NEAR, 0..8: + 1 per x 1.41 of distance) >= SB_ETH (6): a flat-region object
 *   may drop from 4 units, a mid-contrast one (pen 3) from ~11, a high-contrast one (pen 0) only from ~45 units (~140 m).
 *   BSP lines (seam.c sb_line): the same rule with the line midpoint's view depth and the contrast class of its cell (seam_ctr.c sc_bcls).
 * ORDER (likely perceived aliasing, lowest first): key = size priority (16 + 4 log2 px radius; BSP: SB_BSZ 24) - SB_W (2) x pen - SB_WD (1)
 *   x dcl: low contrast, then small, then distant first; per item INTERIOR before SILHOUETTE: the interior (creases) goes at key < L +
 *   SB_IGAP (4), the silhouettes + open edges at key < L (a model record: SHED = not recorded at all - no node copy, table build / stream,
 *   selection or lines; INTERIOR = silhouettes only, SEM_FL_SIL).
 * BSP STAGE: shedding a BSP line saves GPU time only (it is already selected) and its check costs CPU (~25 instructions per line past the
 *   near floor), so the stage joins at a raise while the frame is GPU-bound (fast GPU > CPU average) and stays latched until L is 0 again
 *   (no BSP pop when the bottleneck wobbles). Off: one compare per line.
 * STABILITY (per object, in the 068 instance's spare byte: state 2 bits | hold 6 bits; r10's hold idea): leaving a state needs the key SB_HYS
 *   (1) past the threshold; any change holds the object SB_OH (15) frames (<= 2 changes / s per object); a record that leaves the eligible
 *   set is drawn at once (the floor wins) and held. A new instance starts drawn; without one (no contrast block yet) the rule is stateless.
 *   the changes also draw on a shared change budget (sb_tq: ~0.15 changes per object-second on average, bursts of 24 - see sb_obj).
 *   BSP lines have no state: the level moves at most 2 units per 6 frames / 1 per 20, the cell classes have hysteresis, the stage is latched.
 * Pokes: seam_sbud (EVERY flavour): 0 = on, judged against the governor's target; 1..999999 = on, judged against this target (us: a tuning /
 * test lever, e.g. 25000 at 30 fps makes the budget act); >= 1000000 = OFF. Telem: sbp sbw sbd sbe sbn sbb sbi (seam.c), sbh (object hold),
 * sbr (restore hold), sbt (late %), sbq (work %), sbu (restore %), sbm (memory: rebuild share %, >= 100 off), 078c: sbk (pool cap %), sbgs / sbgu
 * / sbgr (lever band / ramp), gov.c: sbgl (lever late %), sbgo (1 = GEAA first), sbgx (lever steps). Counters seam_sbs[SBS_*] (seam status ->
 * budget). Memory: none new for objects (the instance table); BSP: 2-bit cell classes, 211 B (telem 900 B), bss. */
/*  MODES (seam_sbud, every flavour): 0 = LEVER MODE (default): the budget is the governor's lever GL_SEAM
 *   (src/gov.c "GEAA BUDGET as a governor lever": order, gates, the probe / judge). Allowed only with ADAPTIVE QUALITY on; off -> level 0 at
 *   once, se_tim 0 (no per-record work), nothing shed. The governor steps gov_lv[GL_SEAM]; each step = one BAND: the target level becomes
 *   max(level, the smallest next drop) + SB_GSTEP (4; telem sbgs) and the level ramps there by SB_STEP per SB_GUPH (2; sbgu) frames; a step
 *   back (a restore, a reverted probe) returns the target to the band's start, the level falls 1 per SB_GRH (2; sbgr) frames. No trigger of
 *   its own: the governor alone judges the frame time (no fight). The per-object rule / floor / hysteresis below are unchanged.
 *   1..999999 = STANDALONE (the r1 per-frame controller above, judged against this target in us; a tuning / test mode: e.g. the owner's
 *   playthrough 'sbud 25000' forces shedding everywhere; the governor's lever is not allowed meanwhile; inactive frames hold). >= 1000000 = OFF.
 * BSP ON CPU-BOUND FRAMES : the stage also joins while CPU-bound, but only once the objects have nothing left to drop (no
 *   eligible record drawn or interior-only last frame): sb_b.boff = the level at the join, the lines see level - boff, so they drop strictly
 *   after the object edges (the lowest BSP keys first: flat, distant creases). The GPU-bound join is unchanged (boff 0: interleaved by key).
 *   Latched like before; off when the level is back to boff. 'Something left' counts a stage that could still join (the floor = none of the three).
 * MEMORY PRESSURE (every flavour): rb = the us the last frame spent rebuilding / re-streaming tables the pool had EVICTED (sem_find,
 *   p->had 1); its share the frame waited for = min(rb, CPU - GPU) (GPU-bound: hidden behind the GPU, 0); smoothed (1/4). Pressure COSTS frame
 *   time = the frame is below the target (this frame and the fast average > SB_LATE) AND that smoothed share >= SB_MPCT (10%; telem sbm:
 *   1..99 %, >= 100 off) of the target. Standalone: a raise even with the work under SB_WORK; lever mode: the frame is counted (gov_sb_memn) and
 *   the governor moves GEAA first in its order. Pressure that does not cost frame time sheds nothing (telem counts it). Telem seam_sbk 1..99
 *   shrinks the pool to that % of its cap (sem_pcap): the artificial-pressure test.
 * Hybrid path : seam_hyb.c seam_hyb_path, called by the governor every window. */
#define SB_STEP       2u
#define SB_UPH        6u
#define SB_HYS        1u
#define SB_LMAX       64u                     /* the level's cap (the largest key: SB_PROT - 1 or SB_BSZ, + SB_IGAP) */
u32 seam_sbud;                                /* every flavour (above): a word like seam_tcoff, so tests and the PM can switch it; xbx sets it by symbol */
#ifdef TELEM
#define SB_OH         (seam_sbh ? (seam_sbh < 63u ? seam_sbh : 63u) : 15u)
#define SB_RH         (seam_sbr ? seam_sbr : 20u)
#define SB_LATE       (seam_sbt ? seam_sbt : 105u)
#define SB_WORK       (seam_sbq ? seam_sbq : 92u)
#define SB_LO         (seam_sbu ? seam_sbu : 80u)
#define SB_MPCT       (seam_sbm ? seam_sbm : 10u)
#define SB_GSTEP      (seam_sbgs ? (seam_sbgs < 32u ? seam_sbgs : 32u) : 4u)
#define SB_GUPH       (seam_sbgu ? seam_sbgu : 2u)
#define SB_GRH        (seam_sbgr ? seam_sbgr : 2u)
/* counters (the PC reader's list, same order): level now / max, the target, last frame / work us, the fast frame / slow work / fast CPU / fast GPU
 * averages, frames judged, frames below target (late), frames over by memory, floor hits (below target, nothing eligible left), raises,
 * raises by frame time / by memory, restores, the back-off, frames shedding, why (this frame: 1 below target, 2 memory, 4 floor, 8 BSP
 * stage on, 16 GPU-bound, 32 lever mode, 64 the BSP stage joined CPU-bound) and why at the last raise, then per frame + sum: eligible records,
 * floor records, records shed, records interior-shed, BSP eligible lines, BSP crease lines shed, BSP silhouette lines shed; record evaluations,
 * object state changes, evaluations without an instance, hot table evictions (sum), the logic's own cycles (sb_frame / sb_obj / the cell class
 * builds, TSC) and the sb_frame max, last frame's smallest next drop (+ 1000; ~0 = none);
 * 078c: rebuild us last frame / its share the frame waited for (attributable) / that share smoothed / summed / max, pool evictions last frame /
 * summed, frames with pressure that did not cost frame time (no shed), the mode (0 off, 1 lever, 2 standalone; + 16 the lever allowed), the
 * governor's lever level seen, the band target, governor steps seen, the BSP join offset, CPU-bound BSP joins */
enum { SBS_LV, SBS_LVMAX, SBS_TGT, SBS_FR, SBS_WK, SBS_EF, SBS_ES, SBS_EC, SBS_EG, SBS_FRAMES, SBS_LATEF, SBS_MEMF, SBS_FLOOR, SBS_UP,
       SBS_UPLATE, SBS_UPMEM, SBS_DN, SBS_BACK, SBS_SHEDF, SBS_WHY, SBS_WHYUP, SBS_ELIG, SBS_ELIGSUM, SBS_FLREC, SBS_FLRECSUM, SBS_OSHED,
       SBS_OSHEDSUM, SBS_OINT, SBS_OINTSUM, SBS_BELIG, SBS_BELIGSUM, SBS_BINT, SBS_BINTSUM, SBS_BSIL, SBS_BSILSUM, SBS_OBJ, SBS_OCH,
       SBS_NOINST, SBS_MHOT, SBS_CYF, SBS_CYO, SBS_CYB, SBS_CYFMAX, SBS_KMIN,
       SBS_RB, SBS_RBA, SBS_RBE, SBS_RBSUM, SBS_RBMAX, SBS_EVF, SBS_EVSUM, SBS_MEMOK, SBS_MODE, SBS_GLV, SBS_GT, SBS_GSTEPS, SBS_BOFF, SBS_BCPU, SBS_N };
u32 seam_sbs[SBS_N];
static u32 sb_ecur, sb_flcur, sb_mlast, sb_mev, sb_evl;
#define SB_T(x)       DET_WORK(x)
#else
#define SB_OH         15u
#define SB_RH         20u
#define SB_LATE       105u
#define SB_WORK       92u
#define SB_LO         80u
#define SB_MPCT       10u
#define SB_GSTEP      4u
#define SB_GUPH       2u
#define SB_GRH        2u
#define SB_T(x)       do { } while (0)
#endif
u32 seam_sbl;                                 /* the level (every flavour; 61_stats: 'GEAA B<level>' while > 0) */
static u32 sb_pfn, sb_ef, sb_es, sb_ec, sb_eg, sb_hold, sb_under, sb_back = 1u, sb_since = 999u, sb_quiet, sb_acur, sb_fcur, sb_scur;
static u32 sb_rbe, sb_gl, sb_gt, sb_glv[16];  /* 078c: rebuild share (smoothed); lever mode: the governor's level seen, the band target, each band's start */
static s32 sb_kcur = 0x7FFFFFFF;
/* the distance class of a squared distance (world units^2): 0..8, 255 = near (the floor) */
SE_AI u32 sb_dcl(float dd)
{
    union { float f; u32 u; } q = { .f = dd };
    u32 e = q.u >> 23;
    if (e < 127u + SB_NEAR || e >= 255u) return 255u;
    e -= 127u + SB_NEAR;
    return e < 8u ? e : 8u;
}
/* THE HYBRID PATH HOOK. The governor calls it every window: want = 1 when ADAPTIVE QUALITY is off, the window is CPU-bound and over
 * the target, and SEAM draws - a window the S-HYB path (per-edge test on the GPU, docs/modules/geaa.md) would take with no
 * visual change. S-HYB is not built (only P2 probe, telem): returns 0 = stay on the CPU path. When it exists: switch per part as its
 * edge VB is resident, return 1 while the hybrid path is in use (gov_seam_path = SEAM_PATH_HYB). */
/* the BSP stage joins (bn: 1 = GPU-bound - interleaved by key; 0 = CPU-bound - only after the objects, at the level lv) */
SE_NI void sb_bjoin(u32 gpub, u32 oav, u32 lv)
{
    if (sb_b.on || SB_BSZ >= 255u) return;
    if (gpub) { sb_b.on = 1u; sb_b.boff = 0; }
    else if (!oav) { sb_b.on = 1u; sb_b.boff = lv; SB_T(seam_sbs[SBS_BCPU]++); }
}
SE_NI void sb_frame(void)
{
    u32 T, fr, wk, gpu, cpu, lv = seam_sbl, late, mem = 0, oav = sb_acur, avail, aff = sb_fcur + sb_b.nsh, why = 0, rb = sb_rbus, rba;
    s32 kb = sb_b.on && sb_b.kmin != 0x7FFFFFFF ? sb_b.kmin + (s32)sb_b.boff : 0x7FFFFFFF, km = sb_kcur < kb ? sb_kcur : kb;
#ifdef TELEM
    u32 t0 = rdtsc32(), *c = seam_sbs;
    { DEV_SCOPE(); u32 ev = seam_rst[SR_EVICT] - sb_evl;
    sb_evl = seam_rst[SR_EVICT];
    c[SBS_ELIG] = sb_ecur; c[SBS_ELIGSUM] += sb_ecur; c[SBS_FLREC] = sb_flcur; c[SBS_FLRECSUM] += sb_flcur;
    c[SBS_OSHED] = sb_scur; c[SBS_OSHEDSUM] += sb_scur; c[SBS_OINT] = sb_fcur - sb_scur; c[SBS_OINTSUM] += sb_fcur - sb_scur;
    c[SBS_BELIG] = sb_b.lv ? sb_b.elig : 0u; c[SBS_BELIGSUM] += c[SBS_BELIG];
    c[SBS_BINT] = sb_b.lv ? sb_b.nint : 0u; c[SBS_BINTSUM] += c[SBS_BINT]; c[SBS_BSIL] = sb_b.lv ? sb_b.nsil : 0u; c[SBS_BSILSUM] += c[SBS_BSIL];
    c[SBS_KMIN] = km == 0x7FFFFFFF ? ~0u : (u32)(km + 1000); c[SBS_MHOT] += sb_mhot; c[SBS_CYB] += sb_bcyc; sb_bcyc = 0;
    c[SBS_EVF] = ev; c[SBS_EVSUM] += ev; c[SBS_RB] = rb;
    if (aff) c[SBS_SHEDF]++;
    sb_mev = sb_mev + (sb_mhot << 4) - ((sb_mev + 7u) >> 3); sb_mlast = sb_mhot; sb_mhot = 0;   /* (x 16 / 8 = 2 x the per-frame rate, smoothed) */
    sb_ecur = sb_flcur = 0;
    }
#endif
    sb_rbus = 0;
    sb_kcur = 0x7FFFFFFF; sb_acur = sb_fcur = sb_scur = 0;
    avail = oav + sb_b.left + (!sb_b.on && SB_BSZ < 255u ? 1u : 0u);      /* (078c: a BSP stage that could still join is something left) */
    if (!sb_b.lv) { sb_b.left = sb_b.nsh = 0; sb_b.kmin = 0x7FFFFFFF; }
    se_tim = seam_sbud < 1000000u;
    if (!se_tim) { seam_sbl = 0; sb_b.on = sb_b.lv = sb_b.boff = 0; sb_ef = sb_es = sb_ec = sb_eg = sb_hold = sb_under = sb_rbe = sb_gl = sb_gt = 0; sb_back = 1u; SB_T(c[SBS_MODE] = 0); goto exp; }   /* (off: every record drawn) */
    if (!seam_sbud && !(gov_allow & GBIT(GL_SEAM))) {                 /* lever mode, the lever not allowed (ADAPTIVE QUALITY off): nothing shed, no per-record work */
        lv = 0; sb_gl = sb_gt = 0; sb_b.on = 0; se_tim = 0; sb_hold = sb_under = 0;
        SB_T(c[SBS_MODE] = 1);
        goto set;
    }
    if (sb_pfn == gov_pf_n) goto out;         /* (no new frame judged: hold) */
    sb_pfn = gov_pf_n;
    T = gov_pf_tgt;
    if (!T) goto out;                         /* (loading / a stall: hold - the standalone target override too) */
    if (seam_sbud) T = seam_sbud;
    fr = gov_pf_fr < 1000000u ? gov_pf_fr : 1000000u; cpu = gov_pf_cpu < 1000000u ? gov_pf_cpu : 1000000u;
    gpu = gov_pf_gage <= 32u && gov_pf_gpu < 1000000u ? gov_pf_gpu : 0u;
    wk = cpu > gpu ? cpu : gpu;
#define SB_EMA4(a, x) ((x) > (a) ? (a) + (((x) - (a) + 3u) >> 2) : (a) - (((a) - (x) + 3u) >> 2))   /* (rounded away from the average: it reaches x) */
    sb_ef = SB_EMA4(sb_ef, fr); sb_ec = SB_EMA4(sb_ec, cpu); sb_eg = SB_EMA4(sb_eg, gpu);
    sb_es = wk > sb_es ? sb_es + ((wk - sb_es + 3u) >> 2) : sb_es - ((sb_es - wk + 15u) >> 4);
    rba = cpu > gpu ? cpu - gpu : 0u; if (rba > rb) rba = rb;               /* (078c: the rebuild time the frame waited for) */
    sb_rbe = SB_EMA4(sb_rbe, rba);
    if (sb_hold) sb_hold--;
    if (sb_since < 999u) sb_since++;
    if (++sb_quiet > 300u) sb_back = 1u;
    late = fr * 100u > T * SB_LATE && sb_ef * 100u > T * SB_LATE;
    mem = late && SB_MPCT < 100u && sb_rbe * 100u >= T * SB_MPCT;          /* (078c: pool pressure that COSTS frame time) */
    SB_T(c[SBS_RBA] = rba; c[SBS_RBE] = sb_rbe; c[SBS_RBSUM] += rba; if (rba > c[SBS_RBMAX]) c[SBS_RBMAX] = rba;
         if (!late && SB_MPCT < 100u && sb_rbe * 100u >= T * SB_MPCT) c[SBS_MEMOK]++);
    late = late && wk * 100u > T * SB_WORK;
    why = (late ? 1u : 0u) | (mem ? 2u : 0u) | (sb_eg > sb_ec ? 16u : 0u);
    if (!seam_sbud) {                                                 /* ---- lever mode: the governor's band, ramped ---- */
        u32 g = gov_lv[GL_SEAM] < 15u ? gov_lv[GL_SEAM] : 15u;
        why |= 32u;
        if (mem) { gov_sb_memn++; SB_T(seam_sbs[SBS_MEMF]++); }
        if (late) SB_T(seam_sbs[SBS_LATEF]++);
        while (sb_gl < g) {                                           /* a governor step: the next band */
            u32 b = sb_gt > lv ? sb_gt : lv;
            if (km != 0x7FFFFFFF && km > (s32)b) b = (u32)km;
            sb_glv[sb_gl++] = sb_gt;
            sb_bjoin(gov_last_bn == GR_GPU, oav, b);
            sb_gt = b + SB_GSTEP; if (sb_gt > SB_LMAX) sb_gt = SB_LMAX;
            SB_T(seam_sbs[SBS_GSTEPS]++; seam_sbs[SBS_UP]++; if (mem) seam_sbs[SBS_UPMEM]++; else seam_sbs[SBS_UPLATE]++; seam_sbs[SBS_WHYUP] = why | (sb_b.on ? 8u : 0u));
        }
        if (sb_gl > g) { sb_gl = g; sb_gt = sb_glv[g]; SB_T(seam_sbs[SBS_DN]++); }   /* (a restore / a reverted probe: back to the band's start) */
        if (lv < sb_gt) {
            if (km != 0x7FFFFFFF && km > (s32)lv && km < (s32)sb_gt) lv = (u32)km;    /* (free: nothing drops before the next drop) */
            if (!sb_hold) { lv += SB_STEP; if (lv > sb_gt) lv = sb_gt; sb_hold = SB_GUPH; }
            sb_under = 0;
        } else if (lv > sb_gt) { if (++sb_under >= SB_GRH) { lv--; sb_under = 0; } }
        else sb_under = 0;
        if (late && !avail) { why |= 4u; SB_T(seam_sbs[SBS_FLOOR]++); }
        SB_T(c[SBS_MODE] = 17);
    } else {                                                          /* ---- standalone (the r1 controller; tuning / tests) ---- */
        if (late || mem) {
            sb_under = 0;
            SB_T(if (late) seam_sbs[SBS_LATEF]++; if (mem) seam_sbs[SBS_MEMF]++);
            if (!avail) { why |= 4u; SB_T(seam_sbs[SBS_FLOOR]++); }                      /* (the floor: nothing eligible left to shed) */
            else if (!sb_hold) {
                if (km < 0) km = 0;
                if (km != 0x7FFFFFFF && lv < (u32)km) lv = (u32)km;
                sb_bjoin(sb_eg > sb_ec, oav, lv);                                         /* (GPU-bound: the BSP stage joins; CPU-bound: after the objects) */
                lv += SB_STEP; if (lv > SB_LMAX) lv = SB_LMAX;
                sb_hold = SB_UPH; sb_quiet = 0;
                if (sb_since < 90u) { if (sb_back < 8u) sb_back <<= 1; sb_since = 999u; }   /* (once per restore that came back) */
                SB_T(seam_sbs[SBS_UP]++; if (late) seam_sbs[SBS_UPLATE]++; else seam_sbs[SBS_UPMEM]++; seam_sbs[SBS_WHYUP] = why | (sb_b.on ? 8u : 0u) | (sb_b.boff ? 64u : 0u));
            }
        } else if (sb_es * 100u < T * SB_LO && lv) {
            if (!aff) { lv = 0; sb_under = 0; SB_T(seam_sbs[SBS_DN]++); }                 /* (nothing at the cut: a stale level) */
            else if (++sb_under >= SB_RH * sb_back) { lv--; sb_under = 0; sb_since = 0; SB_T(seam_sbs[SBS_DN]++); }
        } else sb_under = 0;
        SB_T(c[SBS_MODE] = 2);
    }
    DET_WORK(c[SBS_TGT] = T; c[SBS_FR] = fr; c[SBS_WK] = wk; c[SBS_FRAMES]++);
set:
    seam_sbl = lv;
out:
    if (!seam_sbl || seam_sbl < sb_b.boff) sb_b.on = sb_b.boff = 0;  /* (the stage's own level back below 0: off; a CPU-bound join starts at 0) */
    sb_b.lv = sb_b.on ? seam_sbl - sb_b.boff : 0u;
    sb_b.near = SB_NEAR; sb_b.eth = SB_ETH; sb_b.wc = SB_W; sb_b.wd = SB_WD; sb_b.base = SB_BSZ; sb_b.g = SB_IGAP;
    sb_b.ok = sb_bvalid && sc_ok && occ_frame_no - sc_rdf <= SC_STALE;
#ifdef TELEM
    { DEV_SCOPE();
    c[SBS_LV] = seam_sbl; if (seam_sbl > c[SBS_LVMAX]) c[SBS_LVMAX] = seam_sbl;
    c[SBS_EF] = sb_ef; c[SBS_ES] = sb_es; c[SBS_EC] = sb_ec; c[SBS_EG] = sb_eg; c[SBS_BACK] = sb_back; c[SBS_WHY] = why | (sb_b.on ? 8u : 0u) | (sb_b.boff ? 64u : 0u);
    c[SBS_GLV] = sb_gl; c[SBS_GT] = sb_gt; c[SBS_BOFF] = sb_b.boff;
    t0 = rdtsc32() - t0; c[SBS_CYF] += t0; if (t0 > c[SBS_CYFMAX]) c[SBS_CYFMAX] = t0;
    }
#endif
exp:
    gov_sb_fn = gov_pf_n;                                             /* (078c: what the governor's lever reads) */
    gov_sb_left = (oav ? 1u : 0u) | (sb_b.lv && sb_b.left ? 2u : 0u) | (!sb_b.on && SB_BSZ < 255u ? 4u : 0u);
}
/* one weighted record (sem_record): sz = its size priority (before the contrast), pen = its contrast penalty, dcl = its distance class
 * (sb_dcl; 255 near); the 068 instance in sc_li. Returns 0 draw, 1 silhouettes only, 2 shed. */
static u32 sb_elg;                            /* (debug colours): the last sb_obj record was eligible (not the floor) */
/* (HW 120 battle1, AQ on: 0.651 state changes per object-second vs the 068 target 0.2; the 15-frame hold alone allows 2 / s): a
 * CHANGE BUDGET shared by the objects - a token bucket of state changes (x 1024), + SB_TQE per eligible evaluation (0.0049 changes = <= 0.15 per
 * object-second at 30 evaluations / s), at most SB_TCAP changes banked: a governor band step still sheds its objects at once (the budget's
 * response), only a level that keeps moving (probes / reverts, keys drifting across the cut on a pan) runs dry and the states hold. Never
 * blocked: the floor (an object that came near / rose in contrast is drawn at once) and the level back at 0 (everything drawn again). */
#define SB_TQE        5u
#define SB_TCAP       (24u << 10)
static s32 sb_tq = (s32)SB_TCAP;               /* (a floor change may take it below 0: it pays back before the next budget change) */
SE_NI u32 sb_obj(u32 sz, u32 pen, u32 dcl)
{
    struct sc_in *e = sc_li;
    u32 lv = seam_sbl, g = SB_IGAP, key, st = e ? e->spare & 3u : 0u, h = e ? e->spare >> 2 : 0u, t;
    s32 nx;
#ifdef TELEM
    u32 t0 = rdtsc32();
#endif
    if (h) h--;
    sb_elg = 0;
    if (sz >= SB_PROT || dcl > 8u || pen + dcl < SB_ETH) {            /* the FLOOR: never shed (near, large on screen, or not eligible) */
        SB_T(sb_flcur++);
        if (e) { if (st) { h = SB_OH; sb_tq -= 1024; SB_T(seam_sbs[SBS_OCH]++); } e->spare = (u8)(h << 2); }   /* (it was shed: drawn at once, then held) */
        t = 0; goto done;
    }
    SB_T(sb_ecur++); sb_elg = 1;
    t = SB_W * pen + SB_WD * dcl; key = sz > t ? sz - t : 0u;
    if (!lv) t = 0;
    else if (st == 2u) t = key < lv + SB_HYS ? 2u : key < lv + g + SB_HYS ? 1u : 0u;
    else if (st == 1u) t = key < lv ? 2u : key < lv + g + SB_HYS ? 1u : 0u;
    else t = key < lv ? 2u : key < lv + g ? 1u : 0u;
    if (e) {
        if ((sb_tq += (s32)SB_TQE) > (s32)SB_TCAP) sb_tq = (s32)SB_TCAP;   /* (the change budget refills per eligible evaluation) */
        if (t != st) { if (h || (lv && sb_tq < 1024)) t = st; else { h = SB_OH; sb_tq -= 1024; SB_T(seam_sbs[SBS_OCH]++); } }   /* (the change budget) */
        e->spare = (u8)(t | h << 2);
    } else SB_T(seam_sbs[SBS_NOINST]++);
    if (t < 2u) { sb_acur++; nx = (s32)key - (t ? 0 : (s32)g); if (nx < sb_kcur) sb_kcur = nx; }   /* (something left: the level its next drop needs) */
    if (t) { sb_fcur++; if (t == 2u) sb_scur++; }
done:
    SB_T(seam_sbs[SBS_OBJ]++; seam_sbs[SBS_CYO] += rdtsc32() - t0);
    return t;
}
/* a record's shader rule (shared by sem_record and the prefetch, seam_pf.c): 0 = recorded, *am = the build's base map (0 none,
 * ~0 transparent: not checked); 1 alpha (logged), 2 a transparent pass of a type that has none, 3 the base map's pixels not resident */
SE_NI u32 sem_shk(const u8 *shader, u32 fl, u32 *am)
{
    u32 type = *(const u16 *)(shader + 0x24);
    *am = fl & SEM_FL_TR ? ~0u : 0u;
    if (fl & SEM_FL_TR) return type < 5u || type > 10u ? 2u : 0u;   /* transparent_generic, chicago, chicago_ext, glass, meter, plasma; water (11) never */
    if ((type == 3u && (shader[0x28] & 1u)) || (type != 3u && (type != 4u || (shader[0x28] & 8u)))) return 1u;
    if (type == 4u && !shader_opaque(shader)) {            /* an alpha-tested model shader: alpha-safe edges if its base map can be sampled */
        if (SE_FLAGS & SE_FL_NOALPHA) return 1u;            /* (061-fix bisect: skipped as before 061) */
        if (!sem_amel(shader)) return 3u;
        *am = *(const u32 *)(shader + 0xB0);
    }
    return 0;
}
SE_NI void sem_record(const u32 *ctx, const u8 *part, const u8 *shader, u32 fl)
{
    struct sem_rec *r; const struct sem_rec *q; u32 nn, vb, data, cap, want = fl & SEM_FL_FP ? 8u : 6u, am;
    if (!g_seam_on || !(SE_SRC & want) || !sem_frame || sem_frame_no != occ_frame_no || TF_WINP[0] || TF_WINP[1]) return;
    if (!ctx || !part || !shader) { SEM_ST(SR_BAD); return; }
    if ((nn = sem_shk(shader, fl, &am)) != 0u) {
        if (nn == 3u) { SEM_ST(SR_ANR); SEM_SLOG(8u); } else { SEM_ST(SR_ALPHA); if (nn == 1u) SEM_SLOG(1u); }
        return;
    }
    nn = *(const u16 *)(ctx + 1);
    if (nn > 64u && nn < 0x8000u) { SEM_SK(SK_BIG); SEM_SLOG(2u); return; }
    if (!nn || nn > 64u || !ctx[0] || *(const u32 *)(part + 0x54) != 5u ||
        !(vb = *(const u32 *)(part + 0x64)) || !se_readable(vb, 12u)) { SEM_ST(SR_BAD); SEM_SLOG(3u); return; }
    data = *(const u32 *)(vb + 4u) & 0x7FFFFFFFu;
    if (!data || data >= 0x8000000u) { SEM_ST(SR_BAD); return; }
    if (sem_frame->n == SEM_PARTS) { SEM_ST(SR_CAP); SEM_SLOG(4u); return; }
    if ((fl & SEM_FL_FP) && sem_frame->nfp == SEM_FPMAX) { SEM_ST(SR_CAP); return; }
    cap = sem_ncap(ctx, nn);                              /* Halo's converted rows are this draw's (sem_ncap) */
    if (!(cap && sem_cseq == g_nup[0]) && !se_readable(ctx[0], nn * 52u)) { SEM_ST(SR_BAD); return; }   /* (a record of the upload
                                                          * the previous record took - same ctx, node array, n - was checked by it) */
    if ((fl & SEM_FL_TR) || sem_frame->ntr) {             /* a second pass over the same mesh (a shield over the body): one set of lines */
        u32 i, m = fl & SEM_FL_TR ? sem_frame->n : sem_frame->ntr;
        for (i = 0; i < m; i++) {
            struct sem_rec *q = &sem_frame->rec[fl & SEM_FL_TR ? i : sem_frame->trl[i]];
            if (q->part != part || q->vb != vb || q->nn != nn || ((q->fl ^ fl) & SEM_FL_FP) || sem_nne((const float *)(sem_frame->nodes + q->nodes), ctx, nn, cap)) continue;
            if (!(fl & SEM_FL_TR)) q->fl &= ~SEM_FL_TR;   /* (opaque after transparent: the record draws everything) */
            SEM_ST(SR_TDUP); return;
        }
    }
    r = &sem_frame->rec[sem_frame->n];
    r->part = part; r->vb = vb; r->data = data; r->stride = 32u; r->nn = nn; r->fl = fl;
    se_cpy32((u32 *)r->sph, ctx + 0xACu / 4u, 4u);
    sem_bamap = am; sem_bsh = shader; sem_bctx = (const float *)ctx + 0xBCu / 4u; sem_bfail = 0;   /* the build's alpha filter */
    {   /* the build priority: screen radius ~ r / distance x cot(half fov) x half the width (640: the size class only) */
        u32 sz, sb, pk4 = fl & (SEM_FL_FP | SEM_FL_TR);
        if (sem_pk[4] != pk4 || sem_pk[0] != ctx[0xACu / 4u] || sem_pk[1] != ctx[0xB0u / 4u] || sem_pk[2] != ctx[0xB4u / 4u] || sem_pk[3] != ctx[0xB8u / 4u]) {
            float d[3], dd, rr = r->sph[3], k = SE_LODA * (1.0f / 640.0f), n0 = se_nw[0], n3 = se_nw[1]; u32 bp;   /* (computed once per sphere and FP / TR - the object's parts reuse it) */
            d[0] = r->sph[0] - se_cam[0]; d[1] = r->sph[1] - se_cam[1]; d[2] = r->sph[2] - se_cam[2]; dd = se_dot3(d, d);
            if (fl & SEM_FL_FP) bp = 255u;                     /* the priority (see sem_bpri) */
            else if (!(rr > 0.0f)) bp = 200u;
            else if (!(dd > rr * rr)) bp = 254u;
            else {
                float q = 409600.0f * rr * rr * n0 / (dd * n3);   /* ~ px^2 */
                u32 b = q > 0.0f ? se_u(q) >> 22 : 0u;         /* 2 log2(px^2), floored to halves, + 254 */
                bp = b <= 239u ? 1u : b >= 428u ? 190u : b - 238u;
                if ((fl & SEM_FL_TR) && bp > 4u) bp -= 4u;
                bp |= 256u;                                    /* (weighted: the contrast penalty and the budget below) */
            }
            if (!(fl & SEM_FL_FP) && rr > 0.0f && dd > rr * rr && rr * rr * n0 < k * k * dd * n3) bp |= 512u;   /* (sem_bsmall) */
            sem_pbp = bp; sem_pdd = dd; se_cpy32(sem_pk, ctx + 0xACu / 4u, 4u); sem_pk[4] = pk4;
        }
        sem_bsmall = sem_pbp >> 9; sem_bpri = sem_pbp & 255u;
        sem_bpen = 0;
        if (sem_pbp & 256u) {
            sz = sem_bpri;
            sem_bpen = sc_pen(r->sph, part, ctx[0], sem_bpri);   /* the contrast weight (seam_ctr.c; the instance = part + the object's node array) */
            sem_bpri = sem_bpri > sem_bpen ? sem_bpri - sem_bpen : 1u;
            r->fl |= sem_bpen << 4;
            if (se_tim && (sb = sb_obj(sz, sem_bpen, sb_dcl(sem_pdd))) != 0u) {   /* the GEAA BUDGET (above): shed = not recorded (no copy, build or lines) */
                if (sb == 2u) { if (!SDB_CLS) return; r->fl |= SEM_FL_DSHED; }   /* (debug: recorded, drawn ORANGE) */
                else r->fl |= SEM_FL_SIL;
            }
            if (SDB_CLS && se_tim && sb_elg) r->fl |= SEM_FL_ELIG;
        }
        r->stride |= sem_bpri << 8 | (fl & SEM_FL_FP ? 0xFFu : (((u32)g_sem_datum >> 2) * 0x9E3779B1u) >> 24) << 16;   /* (first person: no object - a constant, else the stale datum of whatever was drawn last changed its lists' key every frame) */   /* (+ a hash of the object: the test-list cache's instances) */
    }
    DEV_SCOPE_IF(SDB_CLS && (r->fl & SEM_FL_DSHED));  /* extra records release would have shed */
    r->model = sem_find(r, 0);
#if defined(DETCTR) || (!defined(TELEM) && !defined(PLAYTEST))   /* (#796: the CYAN box round a record without data is a --det-ctr build's; release keeps this line, compiled out by SDB 0, so its bytes stay as they were) */
    if (SDB_CLS && !r->model && sem_lastp && (!sem_lastp->state || sem_lastp->state >= 4u)) r->fl |= SEM_FL_NORES;   /* (debug: CYAN) */
#endif
    SEM_T(if (!r->model) seam_rst[SR_NDREC]++; sem_pfnv(sem_lastp, r->model != 0));   /* a record drawn without data (no lines this frame); arrivals */
    if (r->model) {                                       /* (a part whose table is not ready is still recorded: its counters) */
        u32 sk = r->model->kind;
        if (!(fl & SEM_FL_FP) && !(SE_SRC & (sk ? 4u : 2u))) { SEM_SLOG(7u); return; }   /* this kind is off (ADAPTIVE step / src poke): no copy */
        if (fl & SEM_FL_FP) SEM_SK(sk ? SK_FPSKIN : SK_FPRIG);
        else if (sk) SEM_SK(SK_REC);
    }
    else if (sem_bfail) SEM_SLOG(8u);                     /* (the base map's pixels not resident: retried after the backoff) */
    else SEM_SLOG(6u);
    q = sem_frame->n ? r - 1 : 0;
    if (q && q->nn == nn && cap && sem_cseq == g_nup[0]) { r->nodes = q->nodes; SEM_T(seam_rst[SR_CSHR]++); }   /* the same upload: the same rows */
    else if (q && q->nn == nn && *(const u32 *)(sem_frame->nodes + q->nodes + 52u * nn - 4u) == ((const u32 *)ctx[0])[13u * nn - 13u] &&
        !sem_nne((const float *)(sem_frame->nodes + q->nodes), ctx, nn, cap))
        r->nodes = q->nodes;                              /* the same object's next part: the same matrices */
    else {
        if (sem_frame->used + nn * 52u > SEM_NODES) { SEM_ST(SR_NCAP); SEM_SLOG(5u); return; }
        r->nodes = sem_frame->used;
        sem_nfill((float *)(sem_frame->nodes + r->nodes), ctx, nn, cap);
        sem_frame->used += nn * 52u;
        SEM_T(seam_rst[cap ? SR_CHIT : SR_CMISS]++);
    }
    sem_cseq = cap ? g_nup[0] : 0u;
    if (fl & SEM_FL_FP) {                                 /* the rows the part is drawn with: 0x6F757's depth-hack upload (3) */
        r->fl |= sem_frame->nfp << 8;
        se_cpy32((u32 *)sem_frame->fprow[sem_frame->nfp++], &g_vsm[0][0], 16u);
        SEM_SK(SK_FP);
    }
    if ((fl & SEM_FL_TR) && sem_frame->ntr < SEM_TRMAX) { sem_frame->trl[sem_frame->ntr++] = (u16)sem_frame->n; SEM_ST(SR_TREC); }
    sem_frame->n++;
    SEM_ST(SR_REC);
}

void seam_rec_part(const u32 *ctx, const u8 *part, const u8 *shader)
{
    if (!g_seam_on || !(SE_SRC & 6u)) return;
    CV_SCOPE(CV_OUT);
    GPU_WAIT(u32 cc0 = cull_time[0]; u32 cw0 = cull_time[1]; u32 w0 = gpu_wait_clock());
    PF_LEAFW(GEAA_REC, PF_REC_MASK);                                  /* the record path's CPU (#341): one sampled leaf in every flavour, net of waits */
    RK(RK_REC, sem_record(ctx, part, shader, 0));
    GPU_WAIT(sem_rec_wait += gpu_wait_clock() - w0; sem_rec_culler[0] += cull_time[0] - cc0; sem_rec_culler[1] += cull_time[1] - cw0);
}
/* fx_sub (45_occ_glue, Halo's transparent-part submit 0xA2509 inside render_model): w = g_in_obj | g_fp_src << 8; world objects and
 * first-person models only (render_model's other users: never) */
void seam_rec_tr(const u32 *ctx, const u8 *part44, const u8 *shader, u32 w)
{
    u32 src = w >> 8 & 255u;
    if (!g_seam_on || (SE_FLAGS & SE_FL_NOTR) || !part44 || (!(w & 255u) && !src) || !(SE_SRC & (src ? 8u : 6u))) return;
    CV_SCOPE(CV_OUT);
    GPU_WAIT(u32 cc0 = cull_time[0]; u32 cw0 = cull_time[1]; u32 w0 = gpu_wait_clock());
    PF_LEAFW(GEAA_REC, PF_REC_MASK);
    RK(RK_REC, sem_record(ctx, part44 - 0x44, shader, SEM_FL_TR | (src ? SEM_FL_FP | (src == 2u ? SEM_FL_ARMS : 0u) : 0u)));
    GPU_WAIT(sem_rec_wait += gpu_wait_clock() - w0; sem_rec_culler[0] += cull_time[0] - cc0; sem_rec_culler[1] += cull_time[1] - cw0);
}
/* part_wrap's first-person branch (45_occ_glue, outside g_in_obj, while fp_wpn / fp_arm mark Halo's FP model call): src 1 the
 * weapon, 2 the arms */
void seam_rec_fp(const u32 *ctx, const u8 *part, const u8 *shader, u32 src)
{
    if (!g_seam_on || !(SE_SRC & 8u) || !src) return;
    CV_SCOPE(CV_OUT);
    GPU_WAIT(u32 cc0 = cull_time[0]; u32 cw0 = cull_time[1]; u32 w0 = gpu_wait_clock());
    PF_LEAFW(GEAA_REC, PF_REC_MASK);
    RK(RK_REC, sem_record(ctx, part, shader, SEM_FL_FP | (src == 2u ? SEM_FL_ARMS : 0u)));
    GPU_WAIT(sem_rec_wait += gpu_wait_clock() - w0; sem_rec_culler[0] += cull_time[0] - cc0; sem_rec_culler[1] += cull_time[1] - cw0);
}
/* a record's sort key under a model budget: the priority, then rigid before skinned (first person: one key) */
#define SEM_OKEY(r) (((r)->stride >> 8 & 255u) == 255u ? 511u : ((r)->stride >> 8 & 255u) << 1 | ((r)->model && (r)->model->kind ? 0u : 1u))
static u32 sem_bat;                           /* the rigid batch is collecting (sem_draw) */
static u32 sem_cys, sem_cyd, sems_cys, sems_cyd;   /* this frame's cycles in the rigid / skinned selection and uploads + draws (measuring only) */
#ifdef DETCTR
static u32 sem_wcs, sem_wcd, sems_wcs, sems_wcd;
/* seam_post's end (seam.c): this frame's causes -> the sums / maxima; rest = the hook's us minus the BSP gather / select (incl. recording) */
SE_NI void rk_frame(u32 rest, u32 hook, u32 gather, u32 select)
{
    u32 c, us, sum = 0, dr = rk_cy[RK_DRAW], peak = !seam_hmax[0] || hook > seam_hmax[2];
    u32 ws = seam_wait[9] + seam_wait[10], wd = rk_wc[RK_DRAW], w;
    seam_skt[0] = 1; seam_skt[1]++;
    seam_skt[2] = seam_skt[1] > 1u && seam_skt[3] == semh_want ? seam_skt[2] + (seam_skt[2] < 16u) : 0u;
    seam_skt[3] = semh_want;
    for (c = 2u; c < 6u; c++) sem_skt[c] = tl_us(sem_skt[c]);
    for (c = 0; c < 6u; c++) {
        seam_skt[4u + c] = sem_skt[c];
        if (c < 4u) seam_skt[10u + c] += sem_skt[c];
        else if (sem_skt[c] > seam_skt[10u + c]) seam_skt[10u + c] = sem_skt[c];
        if (peak) seam_skt[21u + c] = sem_skt[c];
    }
    if (seam_skt[2] >= 16u && !sem_buildus && !(rk_cy[RK_BUILD] | rk_cy[RK_CONV])) {
        seam_skt[16]++;
        for (c = 0; c < 4u; c++) seam_skt[17u + c] += sem_skt[c];
    }
    se_zero32(sem_skt, 6u);
    if (peak) {
        seam_hmax[0] = 1; seam_hmax[1] = seam_cpu[0]; seam_hmax[2] = hook;
        seam_hmax[3] = gather; seam_hmax[4] = select; seam_hmax[5] = rest;
    }
    rk_cy[RK_RSEL] = sem_cys; rk_cy[RK_RDRW] = sem_cyd; rk_cy[RK_SKIN] = sems_cys + sems_cyd;   /* (sem_draw's meters: split out of its share) */
    c = sem_cys + sem_cyd + sems_cys + sems_cyd; rk_cy[RK_DRAW] = dr > c ? dr - c : 0u;
    rk_wc[RK_RSEL] = sem_wcs; rk_wc[RK_RDRW] = sem_wcd; rk_wc[RK_SKIN] = sems_wcs + sems_wcd;
    w = sem_wcs + sem_wcd + sems_wcs + sems_wcd; rk_wc[RK_DRAW] = wd > w ? wd - w : 0u;
    seam_rbk[0]++;
    for (c = RK_REC; c < RK_OTHER; c++) {
        us = tl_us(rk_cy[c]); rk_cy[c] = 0; sum += us;             /* (the hook's clock: seam_cpu) */
        w = tl_us(rk_wc[c]); rk_wc[c] = 0; ws += w; seam_wait[10u + c] = w;
        seam_rbk[2u * c - 1u] += us; if (us > seam_rbk[2u * c]) seam_rbk[2u * c] = us;
        if (peak) seam_hmax[5u + c] = us;
    }
    us = rest > sum ? rest - sum : 0u;
    seam_rbk[2u * RK_OTHER - 1u] += us; if (us > seam_rbk[2u * RK_OTHER]) seam_rbk[2u * RK_OTHER] = us;
    if (peak) seam_hmax[5u + RK_OTHER] = us;
    seam_wait[10u + RK_OTHER] = seam_wait[5] > ws ? seam_wait[5] - ws : 0u;
    if (peak) {
        seam_wait[6] = seam_wait[5];
        memcpy(seam_wait + 9u + RK_N + 1u, seam_wait + 9u, (RK_N + 1u) * 4u);
    }
    rk_cy[RK_OUT] = 0;
    rk_wc[RK_OUT] = 0;
    sem_cys = sem_cyd = sems_cys = sems_cyd = 0; /* no stale split if the next hook has no model draw */
    sem_wcs = sem_wcd = sems_wcs = sems_wcd = 0;
}
#endif
static u32 sem_stamp, sem_tr;                 /* sem_tr: , the record being drawn is transparent (silhouettes only) */
/* Append selected edges to staging arrays (sem_lab: a | b << 16; sem_ltg:
 * list | 8 for silhouettes). sem_lpack scatters into sem_lout as eight compact
 * lists: silhouettes in edge order, then creases in reverse edge order. Storage
 * is 9 B per edge of the largest selected part, grows in 4 KB steps and is freed
 * at map change. */
static u32 *sem_lab, *sem_lout, sem_lcap, sem_lbytes; static u8 *sem_ltg;
SE_NI u32 sem_lfit(u32 n)
{
    u32 b = (9u * n + 0xFFFu) & ~0xFFFu, va;
    if (n <= sem_lcap) return 1;
    if (se_aused() + b > se_budget() + sem_lbytes || !(va = se_kalloc(b, 4u))) return 0;
    if (sem_lab) GS_KFREE((u32)sem_lab);
    se_nodebytes += b - sem_lbytes; sem_lbytes = b; sem_lcap = b / 9u;
    sem_lab = (u32 *)va; sem_lout = sem_lab + sem_lcap; sem_ltg = (u8 *)(sem_lout + sem_lcap); se_apeak();
    return 1;
}
SE_NI void sem_lfree(void)
{
    if (sem_lab) GS_KFREE((u32)sem_lab);
    se_nodebytes -= sem_lbytes; sem_lab = sem_lout = 0; sem_ltg = 0; sem_lcap = sem_lbytes = 0;
}
SE_HOT SE_NI void sem_lpack(u32 ns)
{
    u32 k, i, at[SE_NL], end[SE_NL], b = 0; const u32 *ab = sem_lab; const u8 *tg = sem_ltg; u32 *o = sem_lout;
    for (k = 0; k < SE_NL; k++) { se_list[k] = (u16 *)(o + b); at[k] = b; b += se_cnt[k] + se_cnt2[k]; end[k] = b; }
    for (i = 0; i < ns; i++) {
        u32 t = tg[i]; k = t & 7u;
        if (t & 8u) o[at[k]++] = ab[i]; else o[--end[k]] = ab[i];
    }
    se_mgd = 0xFFu;                               /* (se_lines: nothing to move) */
}
SE_AI u32 sem_oc(const struct se_fr *f, const u8 *vd, u32 id, u32 stamp, se_v4 *c)
{
    struct se_mc *m = se_mc + (id & (SE_MCN - 1u));
    u32 key = id | 0x80000000u, oc;
    if (m->v != key || ((m->st ^ stamp) & ~255u)) { oc = se_projx(f, (const float *)(vd + SEM_VSR * id), m, key, stamp); SEM_ST(SR_PROJ); }
    else oc = m->st & 255u;
    *c = *(se_v4 *)m->c; return oc;
}
/* screen-size LOD (distant characters got hundreds of sub-pixel crease lines): per node (rigid) / object (skinned)
 * sem_vis leaves the pixels per unit at the sphere's centre (sem_ppu; 0 = the eye is inside: no LOD). sem_lod sets, for the next selection:
 *  - sem_lsil: screen radius under SE_LODA px: no creases (silhouettes and open boundary edges only);
 *  - sem_lq: edges whose quantised bind length is under it are skipped before any test: length x px per unit < SE_LODL px (2 x under SE_LODB px
 *    of screen radius: only the long edges of a tiny object are tested). The longest edge (q 255) is never skipped.
 * The lengths are the table's el[] (built with the table, in the .smm).
 * (design docs/modules/geaa.md): FOUR LEVELS by the screen radius px of the PART (skinned: its bind sphere, at most the object's;
 * rigid: the node's sphere, as before), thresholds LODA > LODB > LODD (pokes seam_loda / lodb / lodd; PROVISIONAL 32 / 12 / 4 px until the
 * console tuning): L0 everything; L1 (< LODA) silhouettes + open edges only = sem_lsil (S-HYB: ranges 0..2, the crease test off, range 3
 * skipped; S-CPU skinned: the batches' interior tails skipped); L2 (< LODB) + the length cut x 2; L3 (< LODD) nothing (sem_lnone: the caller
 * skips the part / node). Every cut is a skipped range or a prefix. HYSTERESIS +-10 %: a part keeps its last level (p->lvl, keyed by the
 * object hash ^ node, p->lvk) until px leaves the band (coarser under 0.9 x a threshold, finer from 1.1 x); another key: no hysteresis. */
static float sem_ppu; static u32 sem_lsil, sem_lq, sem_fsil, sem_lnone;   /* sem_fsil : the record is the budget's interior shed (SEM_FL_SIL) */
SE_NI u32 sem_lvl(float px) { return (px < SE_LODA) + (px < SE_LODB) + (px < SE_LODD); }
SE_NI void sem_lod(const struct sem_part *cp, float r, u32 key)
{
    struct sem_part *p = (struct sem_part *)cp;           /* (the level memory is runtime state of the part) */
    float px = r * sem_ppu, q; u32 L, P = p->lvl;
    sem_lsil = sem_fsil; sem_lq = 0; sem_lnone = 0;
    if (!(sem_ppu > 0.0f) || !(r > 0.0f)) return;
    L = sem_lvl(px); key &= 255u;
    if ((P ^ 0x80u) < 4u && p->lvk == key && L != (P & 3u))   /* (another level than last time: only once px left the +-10 % band; thresholds
                                                           * >= 10 % apart, so the band never skips a level) */
        L = sem_lvl(px * (L > (P & 3u) ? 1.0f / 0.9f : 1.0f / 1.1f));
    p->lvl = (u8)(L | 0x80u); p->lvk = (u8)key;
    sem_lsil |= L != 0u; sem_lnone = L >= 3u;
    if (p->emax > 0.0f) {
        q = 255.0f * (L >= 2u ? 2.0f : 1.0f) * SE_LODL / (sem_ppu * p->emax);
        sem_lq = q < 254.0f ? (u32)(s32)q : 254u;         /* (the longest edges, q >= 254, are always tested) */
    }
}
/* the bias class without the per-edge reads of the class-3 threshold (telem: a poke, read once per selection) */
#define SEM_CLS(best, vv, k3th) ((best) < (k3th) * (vv) ? 3u : (best) >= 0.0364f * (vv) ? 0u : (best) >= 0.00487f * (vv) ? 1u : (best) >= 0.000685f * (vv) ? 2u : 0u)
/* , THE RIGID TEST-LIST CACHE (temporal reuse of the face test; conservative: the lines are those of the full pass, edge for
 * edge, in the same order). A face's side can change only when the node-space camera crosses its plane, and its distance to a plane
 * changes by at most the camera's move (unit normals). A full pass at camera c0 with a margin mu therefore splits the node's edges:
 *  - SURELY REJECTED while |c - c0| < 0.9 mu: both faces farther than mu from the camera's side change and the edge rejected by them
 *    (same side and no crease with a front face; an open edge on a surely back face), or shorter than 3 / 4 of the length LOD's limit;
 *  - everything else (the kept edges, and every edge with a face within mu of the camera): the TEST LIST (u16 edge numbers).
 * While the camera stays within 0.9 mu of c0 (and the transparent / no-crease flags are the same and the LOD limit is not under the
 * recorded 3 / 4) a selection walks ONLY the listed edges, each with the full current test (the face pass still runs: 14 instructions per
 * face, sequential, cheaper than computing the listed edges' faces one by one) - typically 30 - 40% of a node's edges. mu = SE_TCA
 * (1 / 12) x the camera's distance to the node sphere, so a list lasts while the camera moves 7.5% of that distance: scenery is static
 * and the camera walks ~0.08 units a frame, i.e. ~9 frames at 10 units; a node whose list lasted under 3 frames (a fast vehicle, a spinning
 * object) is not recorded again for 16 frames. Rounding: 0.05 mu must exceed the float error of a distance (~1e-6 of the coordinate
 * magnitudes), else the node is not cached (mu > 1e-3 x the magnitudes: a factor of 50).
 * Entries: 512 (2 per hash of part, node, object), 32 B; lists: a 16 KB bump pool of u16 (a re-recorded list that fits its old span
 * stays there; a full pool or any change of the table pool - build, stream, eviction, compaction - invalidates everything: sem_tcgen).
 * Off: seam_tcoff 1 (every flavour has the word; telem `seam set tcoff 1`). Counters: TCHIT nodes selected from a list, TCREC lists recorded, TCSKIP edges not walked. */
#define SEM_TCN       512u
#define SEM_TCL       8192u                   /* (Hardware: 32768 gave no more list hits on the b30 beach, only more recording: back to 16 KB) */
#define SEM_TCMAX     4096u                   /* edges of a node that may have a list */
#define SEM_TCMIN     12u                     /* edges of a node worth a list */
/* 0 = the full pass, 1 = the full pass recording a list into *out, 2 = the list of *out */
SE_NI u32 sem_tclook(const struct sem_part *p, const struct se_fr *f, u32 node, u32 objh, u32 fl, u32 lq, u32 cnt, struct sem_tc **out)
{
    const float *sp = sem_sp(p) + 4u * node; float d[3], D, r = sp[3], mu; struct sem_tc *e, *v = 0;
    u32 k, key = node | fl << 6, fr = occ_frame_no, h = (((u32)p >> 3) * 2654435761u ^ node * 40503u ^ objh * 0x9E3779B1u) >> 24;
    *out = 0;
    if (!sem_tc || seam_tcoff) return 0;
    if (cnt < SEM_TCMIN || cnt > SEM_TCMAX) { SEM_ST(SR_TCSMALL); return 0; }
    for (k = 0, e = sem_tc + 2u * h; k < 2u; k++, e++) if (e->p == (u32)p && (e->key & 255u) == key && (e->key >> 16 & 255u) == objh) { v = e; break; }
    sem_tcoo = 0xFFFFFFFFu;
    if (v && v->gen == sem_tcgen) {
        if (v->n == 0xFFFFu) { if ((s16)((u16)fr - v->off) < 0) { SEM_ST(SR_TCCOOL); return 0; } }
        else {
            for (k = 0; k < 3u; k++) d[k] = f->cam[k] - v->c0[k];
            if (lq >= (v->key >> 8 & 255u) && se_dot3(d, d) < v->rho2) { *out = v; return 2; }
            if (((fr - (v->key >> 24)) & 255u) < 3u) { v->n = 0xFFFFu; v->off = (u16)(fr + 16u); SEM_ST(SR_TCCOOL); return 0; }   /* it did not last: not now */
            sem_tcoo = v->off | (u32)v->n << 16;          /* (the old span: reused when the new list fits) */
        }
    }
    for (k = 0; k < 3u; k++) d[k] = f->cam[k] - sp[k];
    D = sse_sqrt(se_dot3(d, d));
    if (!(D > r)) { SEM_ST(SR_TCIN); return 0; }
    mu = (D - r) * SE_TCA;
    if (!(mu > 1e-3f * (2.0f * sse_sqrt(se_dot3(f->cam, f->cam)) + D + r))) { SEM_ST(SR_TCIN); return 0; }
    if (!v) { e = sem_tc + 2u * h; v = e->gen != sem_tcgen ? e : e[1].gen != sem_tcgen ? e + 1 : e + (fr & 1u); }
    if (sem_tcbg != sem_tcgen) { sem_tcb = 0; sem_tcbg = sem_tcgen; }   /* (every list went with a table-pool change: the pool is empty) */
    if (sem_tcb + cnt > SEM_TCL) {                       /* the pool is full: start over (every list goes), at most once per 64 frames - a view
                                                          * whose lists do not fit keeps the ones it has and takes the full pass for the rest */
        if (fr - sem_tcwf < 64u) { SEM_ST(SR_TCFULL); return 0; }
        sem_tcgen++; sem_tcbg = sem_tcgen; sem_tcb = 0; sem_tcoo = 0xFFFFFFFFu; sem_tcwf = fr;
    }
    v->p = (u32)p; se_cp3(v->c0, f->cam); v->rho2 = 0.81f * mu * mu; v->gen = 0;
    v->key = key | ((3u * lq) >> 2) << 8 | objh << 16 | fr << 24;
    sem_tcmu = mu; *out = v;
    return 1;
}
/* the tail of a rigid edge that passed the face test (both loops of sem_select): the ends' projections (memo), the frustum / the line
 * guard (clipped into the ring), the axis, the bias class, into the staging in edge order */
#define SEM_KEEP() do {                                                                                                              \
        SEM_ST(SR_KEPT);                                                                                                               \
        u32 a, b, oa, ob, ax, cls, clp = 0; float dx, dy, v[3], vv, best, pc[6]; se_v4 ca, cb;                                         \
        a = e->ab & 65535u; b = e->ab >> 16;                                                                                           \
        if (a >= nv || b >= nv) { SEM_ST(SR_BAD); break; }                                                                             \
        oa = sem_oc(f, vd, a, stamp, &ca); ob = sem_oc(f, vd, b, stamp, &cb);                                                          \
        if (oa & ob & 15u) { SEM_ST(SR_OFFS); break; }                                                                                 \
        if ((oa | ob) & 16u) {                                /* the line guard: clipped into the ring (se_clipl), else dropped */ \
            if (!se_cok || !se_clipl(f, (const float *)(vd + SEM_VSR * a), (const float *)(vd + SEM_VSR * b), &ca, &cb, pc)) { SEM_ST(SR_NEAR); break; } \
            clp = 1;                                                                                                                   \
        }                                                                                                                              \
        dx = f->sx * (cb[0] * ca[3] - ca[0] * cb[3]); dy = f->sy * (cb[1] * ca[3] - ca[1] * cb[3]);                                    \
        ax = fabsf_(dx) < fabsf_(dy);                                                                                                  \
        for (k = 0; k < 3u; k++) v[k] = cam[k] - ((const float *)(vd + SEM_VSR * a))[k];                                               \
        vv = se_dot3(v, v); best = vv;                                                                                                 \
        if (f1) best = s1 * s1;                                                                                                        \
        if (f2 && s2 * s2 < best) best = s2 * s2;                                                                                      \
        cls = SEM_CLS(best, vv, k3th);                                                                                                 \
        k = SE_LIST(ax, cls);                                                                                                          \
        if (clp) { if (se_cput(pc, k)) { se_cmn++; SEM_ST(SR_CLIP); } break; }                                                         \
        if (se_cnt[k] + se_cnt2[k] >= SE_CAP) { SEM_ST(SR_CAP); break; }                                                               \
        if (sil) se_cnt[k]++; else se_cnt2[k]++;                                                                                       \
        lab[ns] = e->ab; ltg[ns++] = (u8)(k | sil << 3);        /* (staged in edge order, sem_lpack makes the lists) */       \
    } while (0)
/* edge i of the node (both loops of sem_select): the length LOD, the face test, SEM_KEEP; rl (the full pass that records a test list):
 * the edge is listed unless it is surely rejected for a while (see the cache above) */
#define SEM_EDGE(FS) do {                                                                                                              \
        const struct sem_e *e; u32 f1, f2 = 0, sil, w; float s1, s2 = 0.0f;                                                            \
        if (el && el[i] < lq) { nsk++; if (rl && el[i] >= lq0) rl[rn++] = (u16)i; break; }   /* (the length LOD: before the edge record is touched) */ \
        e = E + i; w = e->fw; s1 = FS(SEM_E_F1(w));                                                                                    \
        f1 = s1 > 0.0f;                                                                                                                \
        if (SEM_E_OPEN(w)) {                                                                                                           \
            if (!f1 || tr) { if (rl && !tr && !(s1 < -mu)) rl[rn++] = (u16)i; break; }   /* (a transparent draw: silhouettes only) */ \
            sil = 0;                                                                                                                   \
        } else {                                                                                                                       \
            s2 = FS(SEM_E_F2(w)); f2 = s2 > 0.0f;                                                                                      \
            sil = !(w & SEM_E_NOSIL) && (f1 != f2);                                                                                    \
            if (!sil && (tr || ls || !((w & SEM_E_CREASE) && (f1 || f2)))) {   /* (ls = no creases at this screen size) */    \
                if (rl && !(fabsf_(s1) > mu && fabsf_(s2) > mu)) rl[rn++] = (u16)i;                                                    \
                break;                                                                                                                 \
            }                                                                                                                          \
        }                                                                                                                              \
        if (rl) rl[rn++] = (u16)i;                                                                                                     \
        if (s1 > 1e29f) s1 = sem_fdx(F + SEM_E_F1(w), cam);     /* (a face of an all-front cluster: its distance now) */      \
        if (s2 > 1e29f) s2 = sem_fdx(F + SEM_E_F2(w), cam);                                                                            \
        SEM_KEEP();                                                                                                                    \
    } while (0)
/* a cluster against the eye (node space): 0 = mixed / unknown, 1 = every covered face is front, 2 = every one is back
 * (struct sem_c; mu widens the sphere: true for every eye within mu of cam); s = the sphere (the frustum test's) */
SE_AI u32 sem_ccls(const struct sem_c *c, const float *cam, const float *sp, float q, float mu, float *s)
{
    float v[3], A, D2, T, R = (float)c->r * q, sn = (float)c->sn, cs = (float)c->cs; u32 k;
    for (k = 0; k < 3u; k++) { s[k] = sp[k] + (float)c->c[k] * q; v[k] = cam[k] - s[k]; }
    s[3] = R; R += mu;
    A = (float)c->ax[0] * v[0] + (float)c->ax[1] * v[1] + (float)c->ax[2] * v[2];
    D2 = se_dot3(v, v) - R * R;
    T = fabsf_(A) * (255.0f / 127.0f) - cs * R;
    cs -= 2.0f;                                              /* (the cone + the sphere's angular radius under 90 deg: cs, stored rounded up, taken low) */
    if (!(D2 > 0.0f) || !(T > 0.0f) || !(T * T > sn * sn * D2) || !(cs > 0.0f) || !(cs * cs * D2 > sn * sn * R * R)) return 0;
    return A > 0.0f ? 1u : 2u;
}
/* a node's clusters against the eye: the mixed ones' face distances are computed, the others' filled with +-1e30 (HFACE) */
SE_NI void sem_cpass(const struct sem_f *F, float *fs, u8 *fx, const struct sem_c *c, const struct sem_c *he, const float *cam, const float *sp, float mu)
{
    float s[4], q = sp[3] * (1.0f / 32767.0f); u32 k, cl;
    for (; c < he; F += c->nf, fs += c->nf, fx += c->nf, c++) {
        *fx = (u8)(cl = sem_ccls(c, cam, sp, q, mu, s));       /* (the class: at the cluster's first face, for the edge loop) */
        if (!cl || (cl == 1u && 2u * c->nc > c->nf)) sem_fpass(F, 0, c->nf, cam, fs);   /* (all front with many creases: they will be kept, each needs its faces) */
        else { float x = cl == 1u ? 1e30f : -1e30f; for (k = 0; k < c->nf; k++) fs[k] = x; }
        if (SE_COUNT) { DET_SCOPE(); seam_rst[SR_HCL]++; if (cl) { seam_rst[SR_HFRONT + cl - 1u]++; if (fs[0] > 1e29f || fs[0] < -1e29f) seam_rst[SR_HFACE] += c->nf; } }
    }
}
/* a kept edge's face distances that are an all-front cluster's fill: computed now (the bias class) */
SE_NI float sem_fdx(const struct sem_f *f, const float *cam) { return sem_fd(f, cam); }
/* 0 = the cluster's sphere is outside the frustum */
SE_NI u32 sem_cvis(const struct se_fr *f, const struct sem_c *c, const float *sp)
{
    float s[4], q = sp[3] * (1.0f / 32767.0f); u32 k;
    for (k = 0; k < 3u; k++) s[k] = sp[k] + (float)c->c[k] * q;
    s[3] = (float)c->r * q; sem_cq = 1; k = sem_vis(f, s); sem_cq = 0;
    return k;
}
/* one rigid node's edges: the face test (the node's faces once into sem_fs, an edge reads two distances), silhouettes, creases
 * with a front face, open edges of front faces. the edge stream is prefetched (P3: no hardware prefetch; 8 B edges, 4 per
 * line; the vertex prefetch is gone - only the kept edges read a vertex). mode / tc: the test-list cache above. */
SE_HOT SE_NI void sem_select(const struct sem_part *p, const struct se_fr *f, const u8 *vd, u32 node, struct sem_tc *tc, u32 mode)
{
    u32 k, i, stamp = (++sem_stamp & 0xFFFFFFu) << 8, nv = p->nv, tr = sem_tr, ls = sem_lsil, lq = sem_lq, nsk = 0;
    const u16 *er = sem_er(p), *fr = sem_fr(p);
    const struct sem_e *E = sem_ea(p) + er[node]; u32 cnt = er[node + 1u] - er[node], nt = cnt;
    const u8 *el = lq ? sem_el(p) + er[node] : 0;
    const float *cam = f->cam, *fs = sem_fs; float k3th = SE_K3TH; u32 ns = 0, *lab = sem_lab; u8 *ltg = sem_ltg;
    const struct sem_f *F = sem_fa(p); const struct sem_c *hc = 0, *he = 0, *c; const float *sp = sem_sp(p) + 4u * node;
    u32 hier = !seam_hoff && SEM_NCL(p) && !(mode == 2u && SE_TCFD), hsk = 0, vin = sem_vin;
    for (k = 0; k < SE_NL; k++) { se_cnt[k] = se_cnt2[k] = 0; if (!sem_bat) se_ccn[k] = 0; }   /* (a batch keeps the clip lists across nodes) */
    se_mgd = 0; se_cmn = 0;
#define SEM_FSP(x)    fs[x]
#define SEM_FSD(x)    sem_fd(&F[x], cam)
    if (hier) { hc = sem_ca(p) + sem_cs(p)[node]; he = sem_ca(p) + sem_cs(p)[node + 1u]; hier = (u32)(he - hc) >= (mode == 2u ? SEM_CMINL : SEM_CMIN); }
    if (hier) {
        sem_cpass(F + fr[node], sem_fs + fr[node], sem_fx + fr[node], hc, he, cam, sp, mode == 1u ? sem_tcmu : 0.0f);
    } else if (mode != 2u || !SE_TCFD) sem_fpass(F, fr[node], fr[node + 1u], cam, sem_fs);   /* this node's faces once; an edge reads two distances */
    if (mode == 2u && SE_TCFD) {                              /* (poke seam_tcfd): the list's edges with their faces' distances computed directly
                                                               * - more instructions (two sem_fd per edge instead of 14 per face of the node), but only the
                                                               * listed edges' faces are read: fewer cache lines, and Hardware: says the lines are the cost */
        const u16 *pl = sem_tcl + tc->off; u16 *const rl = 0; u32 rn = 0, j; const u32 lq0 = 0; const float mu = 0.0f;
        nt = tc->n;
        for (j = 0; j < nt; j++) {
            if (!SE_NOPF) {                                  /* (the list's edge 8 ahead; the two faces of the edge 4 ahead: its record is in by now) */
                if (j + 8u < nt && pl[j + 8u] < cnt) __builtin_prefetch(E + pl[j + 8u]);
                if (j + 4u < nt && pl[j + 4u] < cnt) { u32 w4 = E[pl[j + 4u]].fw; __builtin_prefetch(F + SEM_E_F1(w4)); __builtin_prefetch(F + SEM_E_F2(w4)); }
            }
            i = pl[j];
            if (i >= cnt) continue;
            SEM_EDGE(SEM_FSD);
        }
        if (SE_COUNT) { DET_SCOPE(); seam_rst[SR_TCHIT]++; seam_rst[SR_TCSKIP] += cnt - nt; }
        (void)rn;
    } else if (mode == 2u) {                                         /* the test list: only its edges (rl 0: nothing recorded) */
        const u16 *pl = sem_tcl + tc->off; u16 *const rl = 0; u32 rn = 0, j; const u32 lq0 = 0; const float mu = 0.0f;
        nt = tc->n;
        for (j = 0; j < nt; j++) {
            if (!SE_NOPF && j + 6u < nt && pl[j + 6u] < cnt) __builtin_prefetch(E + pl[j + 6u]);   /* (the list loop had no prefetch at all) */
            i = pl[j];
            if (i >= cnt) continue;
            SEM_EDGE(SEM_FSP);
        }
        if (SE_COUNT) { DET_SCOPE(); seam_rst[SR_TCHIT]++; seam_rst[SR_TCSKIP] += cnt - nt; }
        (void)rn;
    } else {
        u16 *rl = mode ? sem_tcl + sem_tcb : 0; u32 rn = 0, lq0 = (3u * lq) >> 2; float mu = sem_tcmu;
        u32 fi = fr[node], e0 = 0, end = hier ? 0u : cnt;     /* per cluster: all back - nothing; all front - its nc edges; outside the
                                                               * frustum - nothing (no clusters / seam_hoff: the node's edges as one run) */
        for (i = 0, c = hc; ; i++) {
            while (i == end) {                                /* the next run */
                u32 n;
                if (c == he) goto done;
                n = sem_fx[fi] == 2u ? 0u : sem_fx[fi] ? c->nc : c->ne;
                if (n && !mode && !vin && !sem_cvis(f, c, sp)) { n = 0; SEM_ST(SR_HOUT); }
                hsk += c->ne - n; i = e0; end = e0 + n; e0 += c->ne; fi += c->nf; c++;
            }
            if (!SE_NOPF && i + 8u < end) __builtin_prefetch(E + i + 8);
            SEM_EDGE(SEM_FSP);
        }
    done:
        if (rl) {                                             /* the list is complete: into its old span when it fits, else it stays at the bump */
            if (sem_tcoo != 0xFFFFFFFFu && sem_tcoo >> 16 >= rn) { tc->off = (u16)sem_tcoo; for (i = 0; i < rn; i++) sem_tcl[tc->off + i] = rl[i]; }
            else { tc->off = (u16)sem_tcb; sem_tcb += rn; }
            tc->n = (u16)rn; tc->gen = sem_tcgen;
            if (SE_COUNT) { DET_SCOPE(); seam_rst[SR_TCREC]++; }
        }
    }
    sem_lpack(ns);
    if (SE_COUNT) { DET_SCOPE(); seam_rst[SR_TEST] += nt - nsk - hsk; seam_rst[SR_HSKIP] += hsk; seam_rst[SR_NODES]++; seam_rst[SR_LODS] += nsk; seam_rst[SR_LODN] += ls; }
}
static const float sem_minpx = 3.0f;          /* a node whose bounding sphere is < 3 px radius on screen draws no lines (SEAM ADAPTIVE's 24 px steps are gone) */
SE_AI float sem_len3(const float *r) { return sse_sqrt(r[0] * r[0] + r[1] * r[1] + r[2] * r[2]); }
/* 1 = draw the node: the sphere is not fully outside the 4 side planes / behind the eye, and not below SEM_MINPX on screen. */
/* the plane norms come with the frame (se_frnorms; a composed frame's = the world's x the node scale: 6 square roots per
 * node saved; a node matrix's axes are unit and orthogonal, so the norms differ from the exact ones by rounding only (~1e-6): a sphere
 * exactly on the cull boundary may decide the other way - edges there are outside the frustum / under the size threshold anyway) */
SE_NI u32 sem_vis(const struct se_fr *f, const float *s)
{
    se_v4 c; u32 k;
    if (s[3] < 0.0f) return 0;
    c = f->C[0] * s[0] + f->C[1] * s[1] + f->C[2] * s[2] + f->C[3];       /* (R x centre from the columns, as se_projx - packed, the same per-lane order) */
    if (c[3] < -s[3] * f->pn[0]) return 0;                                 /* behind the eye */
    sem_vin = c[3] > s[3] * f->pn[0];
    for (k = 0; k < 4u; k++) {                                             /* w - x, w + x, w - y, w + y >= -r |n| */
        float d = c[3] + (k & 1u ? c[k >> 1] : -c[k >> 1]);
        if (d < -s[3] * f->pn[1u + k]) return 0;
        if (d < s[3] * f->pn[1u + k]) sem_vin = 0;                         /* (1 = the sphere is inside the 4 side planes and in front of the eye) */
    }
    if (sem_cq) return 1;                                                  /* (a cluster's sphere: only the frustum) */
    sem_ppu = 0.0f;
    if (c[3] <= s[3] * f->pn[0]) return 1;                                 /* the eye is at / inside the sphere: keep */
    if (!(s[3] * f->pn[5] >= sem_minpx * c[3])) return 0;
    sem_ppu = f->pn[5] / c[3];                                             /* (pixels per unit at the centre, for sem_lod) */
    return 1;
}
/* the frame of a node: rows = world rows x node matrix, the camera in node space. packed (per row: three multiply-adds over the
 * lanes {j = 0, 1, 2, translation}, then the world row's w + lane 3; m = the node block, Halo's scale-folded rows, so
 * the composed rows are R x Halo's rows as the GPU forms them - no x scale step); the fields a node does not change (targets, viewport, sx .. zlo) are copied only when the world frame
 * is another one than f was last composed from (full: sem_draw) */
SE_NI u32 sem_compose(struct se_fr *f, const struct se_fr *world, const float *m, u32 full)
{
    u32 i, j; float v[3], scale = m[12], s2; se_v4 A, B, C, r[4], lim = { 1e10f, 1e10f, 1e10f, 1e10f }, nlim = { -1e10f, -1e10f, -1e10f, -1e10f };
    if (!(scale > 1e-4f && scale < 1e4f)) return 0;
    if (full) *f = *world;
    *(se_v4u *)f->pn = scale * *(const se_v4u *)world->pn; f->pn[4] = scale * world->pn[4]; f->pn[5] = scale * world->pn[5];   /* (packed, the same products) */
    for (j = 0; j < 3u; j++) v[j] = world->cam[j] - m[4u * j + 3u];
    s2 = scale * scale;                                              /* (m = Halo's rows, s folded in: (v . s u_j) / s^2) */
    for (j = 0; j < 3u; j++) {
        f->cam[j] = (v[0] * m[j] + v[1] * m[4u + j] + v[2] * m[8u + j]) / s2;
        if (!(f->cam[j] > -1e8f && f->cam[j] < 1e8f)) return 0;
    }
    A = *(const se_v4u *)m; B = *(const se_v4u *)(m + 4); C = *(const se_v4u *)(m + 8);   /* (Halo's rows: lane 3 = the translation, as before) */
    for (i = 0; i < 4u; i++) {
        const float *w = world->R[i];
        se_v4 t = w[0] * A + w[1] * B + w[2] * C, u = t + (se_v4){ w[3], w[3], w[3], w[3] };
        r[i] = __builtin_shufflevector(t, u, 0, 1, 2, 7);        /* (lane 3: the world row's w + the translation term) */
#ifdef __clang__                                                     /* (clang has no andps builtin) */
        if (__builtin_ia32_movmskps((se_v4)((se_i4)__builtin_ia32_cmpltps(nlim, r[i]) & (se_i4)__builtin_ia32_cmpltps(r[i], lim))) != 15) return 0;
#else
        if (__builtin_ia32_movmskps(__builtin_ia32_andps(__builtin_ia32_cmpltps(nlim, r[i]), __builtin_ia32_cmpltps(r[i], lim))) != 15) return 0;
#endif
        *(se_v4u *)f->R[i] = r[i];
    }
    {   /* the columns (the projection memo's form): the transpose */
        se_v4 t0 = __builtin_shufflevector(r[0], r[1], 0, 4, 1, 5), t1 = __builtin_shufflevector(r[2], r[3], 0, 4, 1, 5);
        se_v4 t2 = __builtin_shufflevector(r[0], r[1], 2, 6, 3, 7), t3 = __builtin_shufflevector(r[2], r[3], 2, 6, 3, 7);
        f->C[0] = __builtin_shufflevector(t0, t1, 0, 1, 4, 5); f->C[1] = __builtin_shufflevector(t0, t1, 2, 3, 6, 7);
        f->C[2] = __builtin_shufflevector(t2, t3, 0, 1, 4, 5); f->C[3] = __builtin_shufflevector(t2, t3, 2, 3, 6, 7);
    }
    return 1;
}
#ifdef DETCTR
/* , the P6 performance counters (owner: is the selection latency- or bandwidth-bound?). The dev build already runs them
 * (62_telem.asm telem_pmc_init at boot: PMC0 = L2_LINES_IN 0x24 - the CPU slow-down model reads it, so it is never reprogrammed here -,
 * PMC1 = BUS_REQ_OUTSTANDING 0x60, logged only). With `seam set mode=pmc v=1` the deltas of both are summed around the rigid and the
 * skinned selection (the ussel sections) and from one seam_post to the next (the whole frame, Halo included); `seam set mode=pmc1
 * v=<event | unit mask << 8>` puts another event on PMC1 (USR + OS). seam_pmv (u64 pairs lo, hi): [0] frames, [2] frame PMC0, [4] frame
 * PMC1, [6] rigid select PMC0, [8] PMC1, [10] skinned select PMC0, [12] PMC1; [14] PMC1's event as programmed (0 = untouched). */
u32 seam_pmv[16];
static u32 sem_pm0, sem_pm1, sem_pmf, sem_pme;
static inline u32 se_rdpmc(u32 n) { u32 lo, hi; __asm__ volatile("rdpmc" : "=a"(lo), "=d"(hi) : "c"(n)); return lo; }
SE_AI void sem_pmadd(u32 i, u32 d) { DEV_SCOPE(); u32 o = seam_pmv[i]; seam_pmv[i] = o + d; if (seam_pmv[i] < o) seam_pmv[i + 1u]++; }
#define SEM_PM0()     do { if (seam_pmc) { DEV_SCOPE(); sem_pm0 = se_rdpmc(0); sem_pm1 = se_rdpmc(1); } } while (0)
#define SEM_PM1(i)    do { if (seam_pmc) { DEV_SCOPE(); sem_pmadd(i, se_rdpmc(0) - sem_pm0); sem_pmadd((i) + 2u, se_rdpmc(1) - sem_pm1); } } while (0)
SE_NI void sem_pmframe(void)
{ DEV_SCOPE();
    static u32 f0, f1;
    u32 a, b;
    if (!seam_pmc) { sem_pmf = 0; return; }
    if (seam_pmc1 != sem_pme) {                             /* another event on PMC1 (EvtSel1 has no enable bit of its own: EvtSel0's serves both) */
        sem_pme = seam_pmc1;
        if (sem_pme) __asm__ volatile("wrmsr" : : "c"(0x187u), "a"(0x00030000u | (sem_pme & 0xFFFFu)), "d"(0u));
        seam_pmv[14] = sem_pme; sem_pmf = 0;
    }
    a = se_rdpmc(0); b = se_rdpmc(1);
    if (sem_pmf) { sem_pmadd(0, 1u); sem_pmadd(2, a - f0); sem_pmadd(4, b - f1); }
    f0 = a; f1 = b; sem_pmf = 1;
}
#else
#define SEM_PM0()     do { } while (0)
#define SEM_PM1(i)    do { } while (0)
#endif
#ifdef DETCTR                                  /* (#796: the spike explainer is a --det-ctr build's) */
/* item 1, THE SPIKE EXPLAINER (telem only; seam status `spike`). Hardware: (h67t): single frames with rigid / skinned
 * usmax 13 - 56 ms in the Flood crowd / the Covenant battle while the means are 0.5 - 2.3 ms. seam_hst:
 *  - four histograms of 7 buckets (< 1, 1-2, 2-4, 4-8, 8-16, 16-32, >= 32 ms): the rigid us of a frame (SR_US's figure: everything of the
 *    model path that is not skinned, incl. the recording hooks and the build queue), the skinned us (SK_US), their sum, and the whole
 *    SEAM hook (seam_cpu's figure: + the BSP set, the state, the restore);
 *  - the WORST frame by that sum (SEH_W, the SW_* words): the us split (recording / build queue / list growth / rigid select / rigid
 *    uploads + draws / skinned setup = node states + face pass / skinned select incl. the exact tests / skinned uploads + draws; the
 *    rest is `other`), the LONGEST SINGLE SECTION of the frame (us, kind, the part's edges, its screen radius in px, and whether D3D's
 *    push pointer wrapped inside it: a section that waits in MakeSpace for the GPU is a draw section), the push-buffer bytes and wraps
 *    of the model draws, the governor's step and slack, and the frame's DELTA of every seam_rst / seam_kst counter (nodes, parts, edges
 *    tested, kept, exact tests, projections, test-list hits / records, builds, streams ...);
 *  - a ring of the last 8 frames at or over SEH_SPIKE us (8 words each), to see whether the spikes share one cause.
 * Cost: telem only, ~250 instructions per frame (the two counter snapshots) + 4 per timed section. Memory: 4 * SEH_NW B of .bss
 * (~1.1 KB) + the snapshots (~0.6 KB), dev builds only. */
#define SEH_SPIKE 8000u
enum { SEH_HR = 0, SEH_HK = 7, SEH_HM = 14, SEH_HA = 21, SEH_FR = 28, SEH_SPK, SEH_RW, SEH_THR, SEH_W = 32, SEH_RING = 64, SEH_DR = 128,
       SEH_DK = SEH_DR + SR_NST, SEH_NW = SEH_DK + SK_NST };
enum { SW_FRAME, SW_US, SW_RIG, SW_SKN, SW_REC, SW_BQ, SW_FIT, SW_RSEL, SW_RDRAW, SW_KSET, SW_KSEL, SW_KDRAW, SW_BUILD, SW_SEGUS, SW_SEGK,
       SW_SEGNE, SW_SEGPX, SW_NSEG, SW_NREC, SW_STEP, SW_WRAP, SW_PUSHB, SW_KPXMAX, SW_KPXSUM, SW_SLACK, SW_N };   /* (SEGK: 1 rigid select, 2 rigid
                                                   * draw, 3 skinned select, 4 skinned draw, 5 skinned setup, 6 build queue, 7 list growth; | 256 = the
                                                   * push pointer wrapped inside it) */
typedef char seh_w_size[(SW_N <= 32) ? 1 : -1];
u32 seam_hst[SEH_NW];
static u32 seh_f[SW_N], seh_r0[SR_NST], seh_k0[SK_NST], seh_ne, seh_px;
#define SEH_PUT() (*(volatile const u32 *)GC_DEV)
SE_NI void seh_begin(void) { DEV_SCOPE(); se_cpy32(seh_r0, seam_rst, SR_NST); se_cpy32(seh_k0, seam_kst, SK_NST); }
SE_NI void seh_seg(u32 kind, u32 cyc, u32 put0)
{ DEV_SCOPE();
    if (put0) {
        u32 put = SEH_PUT();
        if (put < put0) { seh_f[SW_WRAP]++; kind |= 256u; } else seh_f[SW_PUSHB] += put - put0;
    }
    seh_f[SW_NSEG]++;
    if (cyc > seh_f[SW_SEGUS]) { seh_f[SW_SEGUS] = cyc; seh_f[SW_SEGK] = kind; seh_f[SW_SEGNE] = seh_ne; seh_f[SW_SEGPX] = seh_px; }
}
SE_NI void seh_bump(u32 h, u32 us) { DEV_SCOPE(); u32 b = 0, lim = 1000u; while (b < 6u && us >= lim) { b++; lim <<= 1; } seam_hst[h + b]++; }
SE_NI void seh_end(u32 us, u32 uk, u32 tus)
{ DEV_SCOPE();
    u32 tot = us + uk, i, *w = seam_hst + SEH_W, *q;
    seh_bump(SEH_HR, us); seh_bump(SEH_HK, uk); seh_bump(SEH_HM, tot); seam_hst[SEH_FR]++; seam_hst[SEH_THR] = SEH_SPIKE;
    if (tot < SEH_SPIKE && tot <= w[SW_US]) return;
    seh_f[SW_FRAME] = occ_frame_no; seh_f[SW_US] = tot; seh_f[SW_RIG] = us; seh_f[SW_SKN] = uk; seh_f[SW_REC] = pf_rec_cyc() / tus;
    seh_f[SW_BQ] /= tus; seh_f[SW_FIT] /= tus; seh_f[SW_KSET] /= tus; seh_f[SW_SEGUS] /= tus;
    seh_f[SW_RSEL] = sem_cys / tus; seh_f[SW_RDRAW] = sem_cyd / tus; seh_f[SW_KSEL] = sems_cys / tus; seh_f[SW_KDRAW] = sems_cyd / tus;
    seh_f[SW_BUILD] = sem_buildus; seh_f[SW_NREC] = sem_frame ? sem_frame->n : 0u; seh_f[SW_STEP] = seam_sbl | se_srcmask << 8; seh_f[SW_SLACK] = gov_slack_us;
    if (tot >= SEH_SPIKE) {
        seam_hst[SEH_SPK]++; q = seam_hst + SEH_RING + 8u * (seam_hst[SEH_RW]++ & 7u);
        q[0] = seh_f[SW_FRAME]; q[1] = us; q[2] = uk; q[3] = seh_f[SW_SEGUS];
        q[4] = seh_f[SW_SEGK] | (seh_f[SW_SEGNE] < 65535u ? seh_f[SW_SEGNE] : 65535u) << 16;
        q[5] = seh_f[SW_RSEL] + seh_f[SW_KSEL] + seh_f[SW_KSET]; q[6] = seh_f[SW_RDRAW] + seh_f[SW_KDRAW]; q[7] = seh_f[SW_REC] + seh_f[SW_BQ] + seh_f[SW_FIT];
    }
    if (tot > w[SW_US]) {
        se_cpy32(w, seh_f, SW_N);
        for (i = 0; i < SR_NST; i++) seam_hst[SEH_DR + i] = seam_rst[i] - seh_r0[i];
        for (i = 0; i < SK_NST; i++) seam_hst[SEH_DK + i] = seam_kst[i] - seh_k0[i];
    }
}
#endif
#include "seam_skin.c"                     /* skinned tables, selection, LV-S draw */
/* , THE RIGID BATCH (poke seam_mbat 1; off by default: the draw order of overlapping lines of different nodes changes, and the
 * GPU transforms world positions by the world rows instead of node positions by the composed rows - the same point up to rounding).
 * Hardware: 60 nodes cost 211 draws + as many constant uploads per frame. With the batch a node's selected lines are written as
 * world-space ends (node matrix x bind position, 2 x 12 B per line) into the frame's clip-ring slice and its 8 clip lists (the axis /
 * bias class lists), and the lists are drawn with the world frame's constants when one is full (SE_CLL lines) and at the end: a few
 * draws and uploads per frame. A node that does not fit (a list of its own over SE_CLL, the slice full: SE_CLV positions) is drawn per
 * node as before; first-person records always are (their own rows). */
SE_AI void sem_w3(const float *m, const float *p, float *o)
{
    u32 k;
    for (k = 0; k < 3u; k++) o[k] = m[4u * k + 3u] + (m[4u * k] * p[0] + m[4u * k + 1u] * p[1] + m[4u * k + 2u] * p[2]);   /* (Halo's rows, as the GPU) */
}
SE_NI u32 sem_bflush(const struct se_fr *world, u32 cap)
{
    u16 *ol[SE_NL]; u32 oc[SE_NL], oc2[SE_NL], k, n, lc = se_lcomp;
    for (k = 0; k < SE_NL; k++) { ol[k] = se_list[k]; oc[k] = se_cnt[k]; oc2[k] = se_cnt2[k]; }   /* (the node's own lists stay) */
    se_lcomp = 0; n = se_cdraw(world, cap); se_lcomp = lc;
    for (k = 0; k < SE_NL; k++) { se_list[k] = ol[k]; se_cnt[k] = oc[k]; se_cnt2[k] = oc2[k]; }
    se_mgd = 0xFFu;
    if (n) seam_rst[SR_BATF]++;
    return n;
}
#ifdef DETCTR
/* , the read probe (seam cmd mode vbprobe, result in `seam status` vbprobe): is Halo's model VB memory slow to READ
 * for the CPU (write-combined / uncached), as the HW split suggests (the selection is memory-bound)? For the record with the most
 * vertices: one dword per 32 B (the select's own pattern: a vertex per line) over n vertices of the VB, twice in a row, and the same
 * over n lines of that part's table in the SEAM pool, twice. Cached memory: the second pass costs a few cycles per read whatever the
 * first cost; uncached memory: the second pass is as slow as the first. seam_vbp = {n, VB pass 1, VB pass 2, table pass 1, table
 * pass 2 (cycles), the VB's address, the table's, the frame}. */
u32 seam_vbp[8];
SE_NI u32 sem_rd32(const u8 *p, u32 n)
{
    volatile u32 sum = 0; u32 i, t0 = rdtsc32();
    for (i = 0; i < n; i++) sum += *(const volatile u32 *)(p + 32u * i);
    return rdtsc32() - t0;
}
#ifdef DETCTR
SE_NI void sem_vbprobe(void)
{
    const struct sem_rec *best = 0; u32 i, bn = 0;
    for (i = 0; i < sem_frame->n; i++) {
        const struct sem_rec *r = &sem_frame->rec[i]; const struct sem_part *p = r->model; u32 n;
        if (!p || p->state != 1u || !p->tab || *(const u32 *)(r->part + 0x58) != p->nv) continue;
        n = ((const u32 *)(p->tab - 8u))[0] >> 5; if (n > p->nv) n = p->nv; if (n > 1024u) n = 1024u;
        if (n > bn) { bn = n; best = r; }
    }
    if (bn < 32u) return;                                   /* (nothing large enough in view: the command stays pending) */
    seam_vbp[0] = bn; seam_vbp[5] = best->data | 0x80000000u; seam_vbp[6] = best->model->tab - 8u; seam_vbp[7] = occ_frame_no;
    seam_vbp[1] = sem_rd32((const u8 *)seam_vbp[5], bn); seam_vbp[2] = sem_rd32((const u8 *)seam_vbp[5], bn);
    seam_vbp[3] = sem_rd32((const u8 *)seam_vbp[6], bn); seam_vbp[4] = sem_rd32((const u8 *)seam_vbp[6], bn);
    seam_cmd &= ~128u;
}
#endif
#endif
#include "seam_hyb.c"                         /* S-HYB, the GEAA GPU hybrid path */
#include "seam_pf.c"                          /* predictive table prefetch */
/* , PROGRAM GROUPING: sem_draw draws the S-HYB records grouped by program (HS, then H2 / H1 select-only: seam_hyb.c), so each
 * program loads once per frame. The line PS reads the colour target and blends: lines that overlap are order-dependent, so a record passes
 * another only if their screen boxes are disjoint. The box: the record's object sphere (Halo's ctx +0xAC: every part of the object inside
 * it) in the world frame, per side V = the extent x w about the viewport centre (|R0| sx, |R1| sy <= pn[5]) bounded by max(V / w_min,
 * V / w_max), + 4 px (the line + the PS taps): {-x0, -y0, x1, y1} px; everything for first person, no sphere or a sphere at the eye plane.
 * Boxes a, b meet iff all of a + {b2, b3, b0, b1} >= 0.
 * The order into ord[0 .. n). pk: per record 0 no model (not drawn), 1 S-HYB skinned, 2 S-HYB rigid, 3 other. Halo's order stands when it
 * already has one run of each kind; else its S-HYB records are held back (pl, their boxes bx; at most SEM_PGN) and written out, skinned
 * first, when a record could not pass them unseen - another record whose box meets a pending one's, a skinned one meeting a pending rigid
 * one's (rigid goes last) - and at the end */
#define SEM_PGN 64u
SEMK_CO void sem_psched(const struct se_fr *f, u8 *ord)
{
    se_v4 bx[SEM_PGN], b = { 0 }, c; u8 pk[SEM_PARTS], pl[SEM_PGN]; u32 i, j, q, o = 0, np = 0, N = sem_frame->n, g, fl, runs = 0, last = 0, seen = 0;
    const se_v4 S = { -f->sx, -f->sy, f->sx, f->sy }, Z = { 0.0f, 0.0f, 0.0f, 0.0f };
    for (i = 0; i < N; i++) {
        const struct sem_part *p = sem_frame->rec[i].model;
        pk[i] = (u8)(g = !p ? 0u : !semh_use(p) ? 3u : p->kind ? 1u : 2u); ord[i] = (u8)i;
        if (g) { runs += g != last; last = g; seen |= 1u << g; }
    }
    if (runs <= (seen >> 1 & 1u) + (seen >> 2 & 1u) + (seen >> 3)) return;   /* (each kind in one run already) */
    for (i = 0; i <= N; i++) {
        const struct sem_rec *r = &sem_frame->rec[i]; const float *sp = r->sph;
        g = i < N ? pk[i] : 0u; fl = i == N || np == SEM_PGN;
        if (g && (g < 3u || np)) {
            float w0, w1;
            c = f->C[0] * sp[0] + f->C[1] * sp[1] + f->C[2] * sp[2] + f->C[3];
            w0 = c[3] - sp[3] * f->pn[0]; w1 = c[3] + sp[3] * f->pn[0];
            c = __builtin_shufflevector(c, c, 0, 1, 0, 1) * S + sp[3] * f->pn[5];
            b = (r->fl & SEM_FL_FP) || !(sp[3] > 0.0f) || !(w0 > 1e-3f) ? (se_v4){ 1e30f, 1e30f, 1e30f, 1e30f } :
                __builtin_ia32_maxps(c * (1.0f / w0), c * (1.0f / w1)) + 4.0f;
        }
        if (g && g != 2u) for (j = 0; j < np && !fl; j++) {
            c = bx[j];
            fl = (g != 1u || pk[pl[j]] == 2u) && !__builtin_ia32_movmskps(__builtin_ia32_cmpltps(b + __builtin_shufflevector(c, c, 2, 3, 0, 1), Z));
        }
        if (fl) { for (q = 1; q < 3u; q++) for (j = 0; j < np; j++) if (pk[pl[j]] == q) ord[o++] = pl[j]; np = 0; }
        if (i == N) break;
        if (g == 1u || g == 2u) { bx[np] = b; pl[np++] = (u8)i; } else ord[o++] = (u8)i;
    }
}
/* every record in draw order: rigid parts per node with LV-R , skinned parts per node-set batch with LV-S
 * (seam_skin.c); first-person records (either kind) with their own rows. The program switches only between kinds. */
#if defined(TELEM) || defined(PLAYTEST)
#undef SDB
#define SDB sdb_f_                    /* (#779: sem_draw tests the debug colours once per frame, not once per record) */
#endif
SE_NI u32 sem_draw(const struct se_fr *world, u32 cap)
{
    struct se_fr f, ff; u32 i, node, k, n = 0, nr = 0, oldcnt[SE_NL], oldcnt2[SE_NL], oldmgd = se_mgd, oldmerged = se_merged, vs = se_hr, fpi = ~0u;
    u32 ck_nodes = ~0u, ck_node = 0; const struct se_fr *ck_w = 0, *fsrc = 0;   /* (fsrc, the frame f's node-independent fields are from) */
      /* the last composed (node copy, node, frame): the next part of
                                                                      * the same object on the same node (scenery: several shaders, one node) reuses f */
    u16 *oldlist[SE_NL]; u32 t0 = SE_COUNT ? rdtsc32() : 0, tk = 0, rows0 = se_lvsrows, rr0 = se_rows_n, dr0 = seam_st[SM_DRAWS], dk = 0;
    u32 bud = SE_MBUD, tb = 0, ii, bat = SE_MBAT, hy, rc0, hp, hsp = SEM_HYSP; u8 ord[SEM_PARTS];
    u32 grp = !bud && !hsp && SEM_PGRP, lim, pi = 0;  /* grouping (not under the telem time budget / hysp: their order is theirs); the
                                                       * draw order in ord[] (unused without the budget: sem_psched); lim / pi: the line cap's cut */
#if defined(TELEM) || defined(PLAYTEST)
    const u32 sdb_f_ = SE_DBG & 12u;
#endif
#ifdef DETCTR
    const u32 scl_f_ = (SC_CTR & 32u) || seam_ctr_lb;
#endif
    if (!(SE_SRC & 14u) || !sem_frame) return 0;
    DET_ONLY(sem_wcs = sem_wcd = sems_wcs = sems_wcd = 0);
    sem_cys = sem_cyd = sems_cys = sems_cyd = 0; seam_hyc[SH_LEFT] = seam_hyc[SH_KLEFT] = 0;
    if (semh_ndead) RK(RK_SWEEP, semh_sweep());                     /* stale edge VBs whose GPU fence passed */
    SEH(memset(seh_f, 0, sizeof seh_f); seh_ne = seh_px = 0; tb = rdtsc32());   /* the spike explainer's frame (telem) */
    if (sem_bqn | sem_bqoff | sem_bqdefer) sem_bqrun();
    sem_pf(world);                                    /* the parts about to be drawn, with what is left of the budget */
    SEH(tb = rdtsc32() - tb; seh_f[SW_BQ] = tb; seh_seg(6u, tb, 0); tb = 0);   /* the best-first build / stream queue (the end of recording) */
    if (!sem_frame->n || !cap) { SEM_T(seam_skip += sem_frame->n); return 0; }
#ifdef TELEM
#ifdef DETCTR
    if (seam_cmd & 128u) sem_vbprobe();
    sem_pmframe();
#endif
#endif
    if (bud) {                                        /* a model CPU budget: the records by priority, largest on screen first (first
                                                       * person, then by screen radius in steps of 2^(1/4); inside a step rigid before skinned -
                                                       * few program switches - and Halo's order), so the budget sheds the smallest. A counting sort. */
        u16 cnt[512]; u32 key, at;
        for (k = 0; k < 512u; k++) cnt[k] = 0;
        for (i = 0; i < sem_frame->n; i++) cnt[SEM_OKEY(&sem_frame->rec[i])]++;
        for (k = 512u, at = 0; k--; ) { key = cnt[k]; cnt[k] = (u16)at; at += key; }
        for (i = 0; i < sem_frame->n; i++) ord[cnt[SEM_OKEY(&sem_frame->rec[i])]++] = (u8)i;
        tb = se_tsc(); bud *= pf_k();
    }
    se_strm = 0;                                      /* se_state set the BSP stream; the model path sets its own once per record */
#if defined(TELEM) || defined(PLAYTEST)
    sc_lcol = 0;                                      /* (the colour PS is set at the first coloured record) */
    if (SDB) bat = 0;                                 /* (the debug colours draw per node) */
#endif
    if (!sem_lists) {
        u32 bytes = 64u * sizeof(struct sems_nd) + 16u + SEM_TCN * sizeof(struct sem_tc) + 2u * SEM_TCL;   /* (+ the alignment slack of sems_nd;
                                                       * the line lists are sem_lfit's; + the rigid test-list cache: 16 + 16 KB) */
        if (se_aused() + bytes > se_budget() || !(sem_lists = se_kalloc(bytes, 4u))) return 0;
        se_zero32((u32 *)sem_lists, bytes >> 2);
        se_nodebytes += bytes; se_apeak();
    }
    sems_nd = (struct sems_nd *)((sem_lists + 15u) & ~15u);   /* (se_v4 columns: 16-byte aligned) */
    sem_tc = (struct sem_tc *)(sem_lists + 64u * sizeof(struct sems_nd) + 16u); sem_tcl = (u16 *)(sem_tc + SEM_TCN);
    /* Keep the BSP's exact-reuse lists and all merge state intact. */
    for (k = 0; k < SE_NL; k++) { oldlist[k] = se_list[k]; oldcnt[k] = se_cnt[k]; oldcnt2[k] = se_cnt2[k]; }
    se_lcomp = 1;                                     /* compact lists (sem_lpack sets se_list per selection) */
    if (bat) for (k = 0; k < SE_NL; k++) se_ccn[k] = 0;
    for (hp = 0; hp < (hsp ? 2u : 1u); hp++) {         /* telem (seam_hysp 1): every record but the S-HYB ones, then the S-HYB ones alone in GPU span 2 */
    DET_ONLY(if (hp) se_span(2, 0);)
    semh_ld = 0;                                      /* (slots 16.. hold whatever ran since the last frame) */
    if (grp) sem_psched(world, ord);
    for (ii = 0, lim = ~0u; ii < sem_frame->n && (grp || n < cap); ii++) {
        i = bud | grp ? ord[ii] : ii;
        if (n >= cap) { if (lim > 255u) lim = pi; if (i > lim) continue; }   /* (the cap cuts Halo's order where it did: deferred records before it still draw) */
        pi = i;
        const struct sem_rec *r = &sem_frame->rec[i]; const struct sem_part *p = r->model; const struct se_fr *w = world;
        DEV_SCOPE_IF(SDB_CLS && (r->fl & SEM_FL_DSHED));
        u32 fp = r->fl & SEM_FL_FP;
        if (bud && ii && se_tsc() - tb > bud) {       /* the budget ran out: the rest (the smallest on screen) is not drawn this frame */
            for (; ii < sem_frame->n; ii++) { p = sem_frame->rec[ord[ii]].model; if (p && p->state == 1u && p->tab) seam_rst[SR_SHED]++; SEM_T(seam_skip++); }
            seam_rst[SR_SHEDF]++;
            break;
        }
#ifdef TELEM
        if (p && p->state == 1u && p->tab && (p->nf > sem_fsn || p->ne > sem_lcap)) {
#ifdef DETCTR
            u32 c = rdtsc32();
#endif
            sem_fsfit(p->nf); sem_lfit(p->ne);         /* real growth: still emulated at stock speed */
            DET_WORK(c = rdtsc32() - c; seh_f[SW_FIT] += c; seh_ne = p->ne; seh_px = 0; seh_seg(7u, c, 0));
        }
#endif
        hy = p && semh_use(p);                        /* this record draws S-HYB (its live edge VB; seam_hyb.c) */
        if (hsp && hy != hp) continue;
        if (p && !p->kind && semh_want && !hy) seam_hyc[SH_LEFT]++;
        if (!hy && (!p || p->state != 1u || !p->tab || !sem_fsfit(p->nf) || !sem_lfit(p->ne))) {   /* (no table, an empty one, or evicted since the record - never within its own frame) */
            SEM_T(if (!hp) seam_skip++);
#ifdef DETCTR
            if (SDB_CLS && (r->fl & SEM_FL_NORES) && !fp && r->sph[3] > 0.0f) n += sdb_box(world, r->sph, &vs);   /* debug: CYAN */
#endif
            continue;
        }
        sem_tr = r->fl & SEM_FL_TR;                   /* silhouettes only (sem_select / sems_select) */
        sem_fsil = (r->fl & SEM_FL_SIL) ? 1u : 0u;    /* the budget's interior shed (sem_lod) */
#if defined(TELEM) || defined(PLAYTEST)
        if (SDB) { DEV_SCOPE();                                    /* the record's debug colour (ORANGE shed > MAGENTA eligible > the path tint) */
            u32 col = (r->fl & SEM_FL_DSHED) ? SDB_ORANGE : (r->fl & SEM_FL_ELIG) ? SDB_MAGENTA : SDB_TINT ? (hy ? SDB_GREEN : SDB_WHITE) : 1u;
            sc_dcol(col); se_dc1 = col; se_dc2 = 0; sdb_hcr = 0;
            if (SDB_CLS && sem_fsil) { if (hy) sdb_hcr = 1; else { sem_fsil = 0; se_dc2 = SDB_ORANGE; } }   /* (the interior shed: its creases ORANGE) */
        }
#endif
#ifdef DETCTR
        if (!SDB && scl_f_) sc_lines(r->fl, r->stride >> 8);   /* debug (BACK + LEFT / ctr bit 5): ranked-down records' lines magenta */
        { DEV_SCOPE(); /* round 10: per kind (0 rigid, 1 skinned) the drawn records, those with a penalty, those drawn magenta */
            u32 kk = p->kind ? 1u : 0u, pn = r->fl >> 4 & 15u;
            seam_cst[SC_KREC0 + kk]++; if (pn) { seam_cst[SC_KPEN0 + kk]++; if ((SC_CTR & 32u) || seam_ctr_lb) seam_cst[SC_KMAG0 + kk]++; }
        }
#endif
        if (*(const u32 *)(r->part + 0x64) != r->vb || (*(const u32 *)(r->vb + 4u) & 0x7FFFFFFFu) != r->data || *(const u32 *)(r->part + 0x58) != p->nv) { SEM_ST(SR_MOVED); continue; }
        if (fp) {                                     /* first person: its own rows (one frame per FP rows slot) */
            if (!(SE_SRC & 8u)) continue;
            if (fpi != r->fl >> 8) {
                fpi = r->fl >> 8; ck_nodes = ~0u;      /* (ff is about to change: no composed-frame reuse across it) */
                fsrc = 0;                              /* (ff is rewritten: f's copy of it is stale) */
                if (fpi >= sem_frame->nfp || !sem_fpframe(world, &sem_frame->fprow[fpi][0][0], &ff)) { fpi = ~0u; SEM_SK(SK_FPBAD); continue; }
            }
            w = &ff;
        } else if (!(SE_SRC & (p->kind ? 4u : 2u))) continue;
        if (p->kind) {                                /* skinned */
            u32 t1 = SE_COUNT ? rdtsc32() : 0;
            if (!se_hs) continue;
            sem_ppu = 0.0f;
            if (!fp && r->sph[3] > 0.0f && !sem_vis(w, r->sph)) { SEM_SK(SK_CULL); continue; }
            {   /* / the PART's screen size (its bind sphere, at most the object's) decides the level */
                const float *bp = p->kx ? (const float *)p->h.hyb : p->bs; float rp = r->sph[3];   /* (kx: the header's sphere, semh_n.sp) */
                if (bp[3] > 0.0f && bp[3] < rp) rp = bp[3];
                sem_lod(p, fp ? 0.0f : rp, r->stride >> 16);
            }
            if (sem_lnone) { SEM_T(seam_kst[SK_LOD3]++); continue; }
            SEH(sem_skt[hy ? 1u : 0u]++);
            if (hy) {                                 /* S-HYB skinned (its edge VB; seam_hyb.c semk_draw) */
                semk_draw(r, p, w, &vs);
                SEH({ u32 cy = rdtsc32() - t1; sem_skt[3] += cy; if (cy > sem_skt[5]) sem_skt[5] = cy; });
                if (SE_COUNT) { DET_SCOPE(); tk += rdtsc32() - t1; }
                continue;
            }
            if (semh_want) seam_hyc[SH_KLEFT]++;
            SEH(seh_ne = p->ne; seh_px = fp ? 0u : (u32)(s32)(r->sph[3] * sem_ppu); seh_f[SW_KPXSUM] += seh_px; if (seh_px > seh_f[SW_KPXMAX]) seh_f[SW_KPXMAX] = seh_px);
            if (vs != se_hs) { GC_SETVS(se_hs); vs = se_hs; semh_ld = 0; }   /* (LV-S at 0..31: H1 gone, ) */
            se_stream(r->vb, r->stride & 255u);
            k = seam_st[SM_DRAWS];
            dk -= k; k = sems_draw(r, p, w, cap - n); n += k; nr += k; dk += seam_st[SM_DRAWS];   /* (the skinned draw calls) */
            SEH({ u32 cy = rdtsc32() - t1; sem_skt[2] += cy; if (cy > sem_skt[4]) sem_skt[4] = cy; });
            if (SE_COUNT) { DET_SCOPE(); tk += rdtsc32() - t1; }
            continue;
        }
        if (!hy && vs != se_hr) { GC_SETVS(se_hr); vs = se_hr; }
        rc0 = se_tsc();                               /* the path meters (S-CPU / S-HYB rigid us per frame; seam_hyb.c semh_frame) */
        {   /* the part's table pointers once per record (were recomputed per node: sem_er / sem_sp / semh_nd from the counts) */
        const u16 *er = 0; const float *spa = 0; const u8 *vpa = 0; const struct semh_n *hna = 0; const u32 pnn = p->nn;
        if (hy) hna = semh_nd(p); else { er = sem_er(p); spa = sem_sp(p); vpa = sem_vp(p); }
        for (node = 0; node < pnn && (hy || n < cap); node++) {   /* (S-HYB adds nothing to n; a deferred record is drawn after later lines) */
            const float *nsp;
            if (hy ? !(hna[node].rc[0] | hna[node].rc[1] | hna[node].rc[2] | hna[node].rc[3]) : er[node] == er[node + 1u]) continue;
            nsp = hy ? hna[node].sp : spa + 4u * node;
            if (ck_nodes != r->nodes || ck_node != node || ck_w != w) {
                ck_nodes = ~0u;
                if (node >= r->nn || !sem_compose(&f, w, (const float *)(sem_frame->nodes + r->nodes) + SEM_NB * node, fsrc != w)) { SEM_ST(SR_BAD); continue; }
                ck_nodes = r->nodes; ck_node = node; ck_w = w; fsrc = w;
            }
            sem_ppu = 0.0f;
            if (!sem_vis(&f, nsp)) { SEM_ST(SR_CULL); continue; }
            sem_lod(p, fp ? 0.0f : nsp[3], (r->stride >> 16) + node);   /* this node's screen size (its level) */
            if (sem_lnone) { SEM_T(seam_kst[SK_LOD3R]++); continue; }
            if (hy) {                                 /* S-HYB: one constant upload + <= 4 draws */
                semh_fc[4]++; semh_fc[5] += semh_node(p, &f, node, &vs, 0);
#if defined(TELEM) || defined(PLAYTEST)
                if (SDB && sdb_hcr) { DEV_SCOPE(); sc_dcol(SDB_ORANGE); semh_node(p, &f, node, &vs, 1); sc_dcol(se_dc1); }   /* (debug: the interior shed's creases) */
#endif
                continue;
            }
            semh_fc[1] += er[node + 1u] - er[node];         /* (S-CPU candidate edges: what S-HYB would submit) */
            semh_fc[6]++;                                 /* (S-CPU nodes drawn: the nodes S-HYB would draw, its per-node CPU cost) */
            {   /* from the node's cached test list while the camera is within its margin, else the full pass (recording one) */
                struct sem_tc *tc; u32 md, c0, bh0 = se_chead;
#ifdef DETCTR
                u32 put0 = 0;
                seh_ne = er[node + 1u] - er[node]; seh_px = fp ? 0u : (u32)(s32)(spa[4u * node + 3u] * sem_ppu);
#endif
                DET_ONLY(u32 wc0 = gpu_wait_clock());
                SEM_PM0(); c0 = SE_COUNT ? dev_clock() : 0;   /* (the selection's / the draws' cycles) */
                sem_bat = bat && !fp && se_cok;
                if (bat && !sem_bat) n += sem_bflush(world, cap - n);   /* (a first-person node: its own rows, the per-node way) */
                md = sem_tclook(p, &f, node, r->stride >> 16 & 255u, (sem_tr ? 1u : 0u) | sem_lsil << 1, sem_lq, er[node + 1u] - er[node], &tc);
                sem_select(p, &f, vpa, node, tc, md);         /* (the table's vertex copy, not Halo's VB) */
                if (SE_COUNT) { u32 c1 = dev_clock(); DET_ONLY(sem_wcs += gpu_wait_clock() - wc0); DET_SCOPE(); sem_cys += c1 - c0; SEH(seh_seg(1u, c1 - c0, 0); put0 = SEH_PUT());
#ifndef DETCTR
                    c0 = c1;   /* release retains its original raw-TSC split (no dev scopes; a normal dev build too, #779) */
#endif
                }
                SEM_PM1(6u);
#ifdef DETCTR
                GPU_WAIT(wc0 = gpu_wait_clock());
                c0 = SE_COUNT ? dev_clock() : 0;   /* start after the select stats / PMC bookkeeping */
#endif
                k = 0;
                if (sem_bat) {                               /* , the batch: this node's lines as world-space ends in the clip ring */
                    const float *m = (const float *)(sem_frame->nodes + r->nodes) + SEM_NB * node; const u8 *vd = vpa;
                    u32 tot = 0, fit = 1, j; float pc[6];
                    for (j = bh0; j < se_chead; j++) {       /* (its near-clipped lines, put in node space by the select: to world, in place) */
                        float *v = (float *)(se_crb + 12u * (SE_CLV * se_csl + j)), q[3];
                        sem_w3(m, v, q); se_cp3(v, q);
                    }
                    for (j = 0; j < SE_NL; j++) { u32 c = se_cnt[j] + se_cnt2[j]; tot += c; if (c > SE_CLL) fit = 0; }
                    if (se_chead + 2u * tot > SE_CLV) fit = 0;
                    if (fit) {
                        for (j = 0; j < SE_NL; j++) if (se_ccn[j] + se_cnt[j] + se_cnt2[j] > SE_CLL) { n += sem_bflush(world, cap - n); break; }
                        for (j = 0; j < SE_NL; j++) {
                            const u32 *L = (const u32 *)se_list[j]; u32 c = se_cnt[j] + se_cnt2[j], q;
                            for (q = 0; q < c; q++) {
                                sem_w3(m, (const float *)(vd + SEM_VSR * (L[q] & 65535u)), pc); sem_w3(m, (const float *)(vd + SEM_VSR * (L[q] >> 16)), pc + 3);
                                se_cput(pc, j);
                            }
                        }
                        seam_rst[SR_BATL] += tot; n += tot; k = tot;
                        for (j = 0; j < SE_NL; j++) se_cnt[j] = se_cnt2[j] = 0;   /* (nothing left for se_lines) */
                    }
                    se_cmn = 0;                               /* (its clipped lines are the batch's) */
                }
                se_stream(r->vb, r->stride & 255u);          /* (once per record, or after a clip-ring draw) */
                { u32 kl = se_lines(&f, cap - n); n += kl; k += kl; }
                if (se_cmn) { u32 kc = se_cdraw(&f, cap - n); n += kc; k += kc; }   /* this node's clipped lines, from the clip ring */
                if (SE_COUNT) { c0 = dev_clock() - c0; DET_ONLY(sem_wcd += gpu_wait_clock() - wc0); DET_SCOPE(); sem_cyd += c0; SEH(seh_seg(2u, c0, put0)); }
            }
            if (SE_COUNT) { DET_SCOPE(); seam_rst[SR_DRAW] += k; }
            semh_fc[2] += k;
        }
        }
        semh_fc[hy ? 3 : 0] += se_tsc() - rc0;
    }
    DET_ONLY(if (hp) se_span(2, 1);)
    }
    if (semk_rw) semk_rest();                         /* hw 60.. as Halo left them (its draws after gm_post read them) */
    semh_frame();                                     /* the path meters, the pending flag */
#if defined(TELEM) || defined(PLAYTEST)
    if (SDB) { DEV_SCOPE(); se_dc2 = 0; if (sc_lcol > 1u) sc_dcol(1u); }   /* (the normal line PS for whatever draws next) */
#endif
    if (vs != se_hr) GC_SETVS(se_hr);
    if (bat) { n += sem_bflush(world, cap > n ? cap - n : 0u); sem_bat = 0; }   /* the batch's lines (the rigid program, the world's rows) */
    for (k = 0; k < SE_NL; k++) { se_list[k] = oldlist[k]; se_cnt[k] = oldcnt[k]; se_cnt2[k] = oldcnt2[k]; }
    se_mgd = oldmgd; se_merged = oldmerged; se_lcomp = 0;
    if (SE_COUNT) { DET_SCOPE();
        u32 tus = pf_k(), us = (rdtsc32() - t0 - tk + pf_rec_cyc()) / tus, uk = tk / tus;
        seam_rigid_us += us; seam_rigid_n++;
        seam_rst[SR_US] += us; seam_rst[SR_FRAMES]++;
        if (us > seam_rst[SR_USMAX]) seam_rst[SR_USMAX] = us;
        seam_kst[SK_DRAW] += nr; seam_kst[SK_CONST] += se_lvsrows - rows0; seam_kst[SK_DRAWS] += dk;
        seam_rst[SR_DRAWS] += seam_st[SM_DRAWS] - dr0 - dk; seam_rst[SR_CONST] += se_rows_n - rr0 - (se_lvsrows - rows0);
        seam_kst[SK_US] += uk; seam_kst[SK_FRAMES]++; seam_skin_us += uk; seam_skin_n++;
        seam_rst[SR_USSEL] += sem_cys / tus; seam_rst[SR_USDRAW] += sem_cyd / tus; seam_kst[SK_USSEL] += sems_cys / tus; seam_kst[SK_USDRAW] += sems_cyd / tus;
        if (uk > seam_kst[SK_USMAX]) seam_kst[SK_USMAX] = uk;
        SEH(seh_end(us, uk, tus));
    }
    return n;
}

#include "seam_model_cache.c"
