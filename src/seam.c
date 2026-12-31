/* seam.c - SEAM prototype stages 1 / 2a (docs/modules/geaa.md): analytic geometric-edge AA, drawn as
 * 1-px lines from Halo's own BSP render geometry, in EVERY build flavour (#included by occ.c after telem.c). SEAM is
 * an entry of the AA menu (index 9, res_compute sets g_seam_on; the telem pokes still work). Off, the cost is
 * gm_post's one byte compare (40_gpu_timing.asm) and one at the top of seam_frame_begin (occ_restore_win): nothing else runs, nothing
 * is allocated, no file is touched.
 *
 * Per frame while on (window 0, not the mirror pass, not split screen, not MSAA; every output mode,
 * colour = Halo's back buffer or the hybrid temp up to 1280x720 (480P 640x480, 480P WIDE / DYN temp, 720P; 1080I stays sk_bind:
 * owner O5, until its cost is measured), depth = dev+0x219C D24S8 with the colour target's pitch and at least its size (480P:
 * 640x480 pitch 0xA00, else 1280x720 0x1400), or sk_depth):
 *  - rows: Halo's window-begin view rows hw 0..3 (+ the camera row 4) from the mirror g_vsm_win, copied by seam_frame_begin
 *    (called by occ_restore_win for every window, with or without a BSP: #305; the depth source still needs the culler's walk, occ_valid); vchk (far frustum corners on the NDC corners at depth 1)
 *    or nothing is drawn (sk_mat).
 *  - the edge set (plan §4.1 (b)): one set per BSP (key = BSP header [0x2DF1C8], Halo's index-buffer base, map checksum [0x2DEA28],
 *    the map-load generation pbc_mapgen). Triangles are numbered by their BSP SURFACE index (Halo packs each window's
 *    visible surfaces into its index buffer anew, so the place (idx - base) / 6 the culler's ranges point to is NOT stable; the
 *    surface at place T is BSP1's surface list [0x38BE14][T - tri_base[0x2D2B84]], see SE_SID), so a range's start / length and
 *    the packing may change freely from frame to frame. Every triangle of this
 *    frame's opaque culler ranges that is not in the set yet is added (positions bit-copied, welded bit-exactly; the culler's
 *    degenerate triangles restored from its undo log), all of them in the frame they are first seen (no per-frame budget, ; telem pokes seam_bud / seam_bus are optional limits, 0 = unlimited); vertices are APPENDED to the set's vertex buffer
 *    (past every index a queued draw uses: no fence, plan §2.4 rule 1); existing edges only gain their second face.
 *  - candidates (§5.3): the edge ids of this frame's triangles that the culler left visible (a triangle it hid is degenerate in
 *    Halo's index buffer now: the culler-hidden skip), each once (a 16 KB per-frame "seen" bitset that starts as a copy of the
 *    set's 16 KB flat bitset: flat edges, < 1 deg, never). The gather never touches an edge record .
 *  - select (-O2): two plane tests (normalized face planes, front sign from the H vote), a per-vertex memo (clip position
 *    and an outcode: 4 frustum sides + the line guard, ), line guard (both ends w >= 0.05, |x|, |y| <= 4 w, zlo <= z <= w
 *    with zlo = -b kmax / (1 - kmax): the PULLED depth the GPU gets must stay >= 0, ), axis, bias class (sin^2 of the flattest
 *    front face), silhouettes and creases in one pass into 8 lists (axis x 4 bias classes; silhouettes from the front, creases from the back);
 *    the line cap applies at emission, silhouettes first. An OPEN edge is drawn only once it was seen open on a frame whose ranges
 *    were all in the set (need 0; it is then "settled", SE_SOPEN, and stays drawn while the set grows again: ): while the set
 *    grows an edge is OPEN only because its neighbour is not built yet (an edge along an alpha-tested range stays OPEN for
 *    good and is drawn as one). Every index is checked against the set's vertex count (rule 3).
 *    The build: the culler-visible triangles first, then the hidden ones; no budget (still dropped edges on the
 *    stock box). Only memory limits stop it: the set's capacity (SE_MAXE, SE_MAXT, full), SE_MAXC candidates, the SE_CAP line cap.
 *  - draw: gpu_ctx_save, P1 lines (LV-R + the hard / soft LUT, seam2 design 2-3), constants only in hw 40..48 (R-C free
 *    set: nothing after gm_post reads them, so nothing is restored; hw 0..7 are never written), gpu_ctx_restore (recipe).
 *    Under the line cap one draw per list (the creases moved behind the silhouettes: <= 8 draws, ).
 *  - P1 / P2a (docs/modules/geaa.md): a NEW set is built WHOLE at the BSP load hook (H2 first-frame
 *    fallback) from Halo's structure
 *    BSP tag data (se_walk: [0x39BE58] -> lightmaps -> materials with the culler's filter, proposal §1.2; se_bulk: each material
 *    vertex welded once, faces and raw edges in a SCRATCH pool outside the arena, then se_bfin: flat edges dropped, kept edges
 *    numbered in first-reference order, exact-size pages, scratch freed). Such a set is COMPLETE: it never builds again, its OPEN
 *    edges are really open, a visible surface without a record counts `miss`. H is seeded -1 and confirmed by a vote over the
 *    first frames' visible triangles (`hflip`). When the bulk build cannot run (no BSP data, a cap, the budget, scratch refused,
 *    telem seam_pre 0) the set is the incremental one above (PARTIAL, stats "SEAM PARTIAL").
 *    Resident format M (exact): position 12 B; edge = 32 B of planes {n1, d1, n2, d2} + a side page (the line's index pair = the
 *    list entry, flags; telem: the opposite vertices for the probe); triangle record 3 x u16 (edge id + 1; 0xFFFF no edge, 0 not
 *    decided). The select's per-vertex memo is a 4096-entry direct-mapped per-frame cache (se_mc).
 *  - P2b: v4 cache pages streamed at the load hook, a chunked atomic write after bulk build, D7 incremental sweep.
 * GPU memory (§2.4, , 028c): a set is freed only after a report pushed behind our last draw came back (slot 0xFEF; nothing
 * is drawn while it is pending; a set whose fence never returns within 300 frames, the report pushed or not, is LEAKED, never freed:
 * bst FTO; then SEAM stops for that map, and for the boot after SE_LEAKMAX leaks: , st sk_leak). The LUT is
 * rewritten (soft-LUT sigma change, telem) only behind the same fence. Halo's buffers are read in place only for the frame's ranges
 * (static BSP tag data, RE 2e Q3); the line VB is our own copy.
 * Memory (P1): ONE ARENA with a byte budget (se_budget: 6 MB on a 128 MB console, 2 MB on a stock 64 MB one, from
 * MmQueryStatistics; telem poke seam_arkb) charged with every resident byte of every live or leaked set (pages from 1 MB-or-exact cached blocks,
 * the WC line VB); a complete set is sized exactly (se_bfin), an incremental one grows in 1 MB blocks (<= 8) and stops (full) at the
 * budget. Builder scratch (bulk: weld / raw-edge hashes, faces, raw edges; incremental: its weld / edge hashes + flat bitset) is
 * never charged and never resident after a bulk build. Global once SEAM has been enabled: lists 288 KB + candidates 256 KB + the
 * undo-log hash 128 KB + the vertex memo 128 KB + the seen bitset 8 KB (cached), LUTs 32 KB (WC), telem results 32 KB.
 * Bookkeeping (seam_st, seam_bst, seam_fv): telem always; release / playtest only while an overlay is on screen (vis, owner rule; no
 * stats field yet), except the rare set / fence events (retired, fence_to, fence_arm_fail; a new set's pre_* / arena / scratch
 * counters, miss, hflip, P2a hk*, P2b cache I/O; D7 counters only while PARTIAL) and seam_part (the stats' SEAM PARTIAL).
 * seam_model.c records opaque model draws after the per-part cull (part_wrap option ii also works with occ_valid=0).
 * CPU-only model tables, node ring and private line lists share se_budget with the BSP; original Halo type-5 VBs (stride 32)
 * are rechecked at recording and gm_post. Per-node inverse camera / composed rows feed the same P1 state and line emitter.
 * seam_model_cache.c adds the pointer-free model kind on Z:\h720\seam\<map>.smm (D-arch-64, #249; v4 + builder version), atomic chunked I/O using fx_*.
 * Telem part (#ifdef TELEM, same file): pokes, the alignment probe and the depth sweep ported from seam2.c , the debug
 * mask (seam_dbg 1: lines solid magenta, no blend: the capture mask of plan §5.6), spans (GSPAN_AA1 0 lines, 3 state, 4 chain),
 * CPU times. Results / pokes: by symbol with xbx peek / poke. */
#include "helpers.h"
#pragma GCC push_options
#pragma GCC optimize("Os")
#define SE_NI         static __attribute__((noinline))
#define SE_HOT        __attribute__((optimize("O2")))
#include "seam_tab.h"

#define SE_CREATEVS   ((u32 (GC_STD *)(const u32 *, const u32 *, u32 *, u32))0x183990)
#define SE_DRAWIDX    ((void (GC_STD *)(u32, u32, const u16 *))0x1842D0)
#define SE_ZDEV       (GC_DEV + 0x219Cu)
#define SE_BSPHDR     (*(volatile const u32 *)0x2DF1C8)             /* structure BSP header (RE 2e Q3) */
#define SE_MAPSUM     (*(volatile const u32 *)0x2DEA28)             /* cache header +0x64: map checksum (RE 2d core_load) */
#define SE_MAPNAME    ((const char *)0x2DE9E4)                      /* cache header 0x2DE9C4 +0x20: map name (0x35030 checks <= 31) */
/* Halo's BSP index buffer [[0x27FBB0] + 4] is a PER-FRAME packing (0x7A740 bump-allocates list k at [0x27FBAC], 0x7AA10
 * resets it every frame): BSP1's collection 0x542F0 -> 0x54280 copies this window's visible BSP surfaces into list k = [0x2D2B84],
 * one after the other, and writes their BSP surface indices in the same order to 0x38BE14 (count [0x38BE10]; 0x53E90 / 0x53FA0,
 * source [[0x39BE58] + 0xFC] + 6 s). So a slot (idx - base) / 6 holds another surface whenever the visible set changes; the
 * stable number of the triangle at slot T is ids[T - tri_base[k]] (tri_base = [0x27CBA8 + 12 k], the culler's occ_cb uses it). */
#define SE_BSL        (*(volatile const s32 *)0x2D2B84)             /* BSP1's list this window (-1: none) */
#define SE_SIDN       (*(volatile const u32 *)0x38BE10)             /* surfaces copied into it */
#define SE_SID        ((const u32 *)0x38BE14)                       /* their BSP surface indices, in copy order */
#define SE_TBASE(k)   (*(volatile const u32 *)(0x27CBA8u + 12u * (u32)(k)))
#define SE_SIDMAX     0x10000u                                      /* (a count above this is garbage: 0x7A740 caps the buffer at 0x8000 triangles) */
#define SE_LINELIST   2u
#define SE_MAXV       65534u                                        /* welded vertices (u16 indices; hash entries i + 1) */
#define SE_MAXE       65533u                                        /* edges of a set (u16 triangle records: id + 1 <= 0xFFFE, 0xFFFF = no edge) */
#define SE_MAXT       (1u << 20)                                    /* BSP surface numbers */
#define SE_VSH        12u                                           /* 4096 positions (12 B) per 48 KB page */
#define SE_ESH        10u                                           /* 1024 edges per page: planes 32 KB + a side page (SE_AUXB) */
#define SE_TSH        12u                                           /* 4096 triangle records (3 x u16) per 24 KB page */
#define SE_NVP        ((SE_MAXV >> SE_VSH) + 1u)
#define SE_NEP        ((SE_MAXE >> SE_ESH) + 1u)
#define SE_NTP        (SE_MAXT >> SE_TSH)
#define SE_EBW        2048u                                         /* words of an edge bitset (65536 ids: seen, flat) */
#ifdef TELEM
#define SE_AUXB       9216u                                         /* side page: line pairs 4 KB, flags 1 KB, opposite vertices 4 KB (the probe) */
#else
#define SE_AUXB       5120u
#endif
#define SE_VHB        17
#define SE_EHB        17                                            /* u16 entries (id + 1) */
#define SE_LHB        16
#define SE_BLK        0x100000u
#define SE_NBLK       16u                                           /* blocks of a pool (a set: <= 8 of 1 MB, ; the bulk scratch: <= 16) */
#define SE_MAXR       (1u << 17)                                    /* bulk scratch: raw edges (P0: <= 86,290 per retail BSP) */
#define SE_MCN        4096u                                         /* the select's vertex memo: direct-mapped entries */
#define SE_HVN        64                                            /* complete sets: H votes taken (seed -1 until 16, proposal §3.5) */
#define SE_NL         8u                                            /* lists = 2 axes x 4 bias classes */
#define SE_CAP        12288u                                        /* SEAM2_LINE_CAP: lines per frame, and per list */
#define SE_MAXC       65536u                                        /* candidate edges per frame */
#define SE_NONE       0xFFFFFFFFu
#define SE_BADI       0xFFFFFFFEu                                   /* se_weld: a non-finite / huge position */
#define SE_SLOT       0xFEFu                                        /* the fence report (40_gpu_timing.asm registry) */
#define SE_FENMAX     300u
#define SE_LEAKMAX    2u                                            /* leaked sets per boot, then SEAM stops for the boot */
#define SE_WMIN       0.05f
#define SE_GB         4.0f
#define SE_PC         0.5f                                          /* S3 (Hardware: ): C2, sample at the integer pixel; LUT frame k + 0.5 */
#define SE_BAND       0.08f                                         /* the default LUT's side-blind band |d| < SE_BAND (px) */
#define SE_OPEN       1u
#define SE_CREASE     2u
#define SE_FLAT       4u
#define SE_NONMAN     8u
#define SE_INCONS     16u
#define SE_SOPEN      32u                                           /* an OPEN edge seen on a frame with need 0 (settled: drawn while the set grows) */
#define SE_CMP_NEVER  0x200u
#define SE_CMP_LESS   0x201u
#define SE_CMP_LEQUAL 0x203u
#define SE_RES_SW     0x2600u
#define SE_RES_ENT    0x2700u
#define SE_RES_BYTES  0x8000u
#define SE_SLOT0      0xC00u                                        /* probe: 0xC00 + 5 k + j; sweep 0xFE8 + j (telem) */
#define SE_SWSLOT     0xFE8u
#define SE_MAXP       200u
#define SE_RLOGN      8192u                                         /* reuse: undo-log entries compared (more: no reuse) */
#define SE_RIDN       0x8000u                                       /* reuse: BSP1 surface ids compared (Halo's list holds <= 0x8000) */
#define SE_RRW        6u                                            /* reuse: words per culler range (idx, ntri, vb, stride, vcount, alpha) */
/* (058 class G): near-camera clipping. A line failing the guard is clipped on the CPU and drawn from the CLIP RING: a WC VB of
 * SE_CLN slices x SE_CLV positions (12 B), allocated once and never freed (the GPU reads it; plan §2.4 rule 1). A frame appends to one
 * slice only; a slice is reused only after the report pushed behind the frame that used it came back (slots 0xFF0..0xFF3). */
#define SE_CLV        1024u                                         /* positions per slice (512 lines per frame) */
#define SE_CLN        4u                                            /* slices */
#define SE_CLSLOT     0xFF0u                                        /* the slices' fence reports (40_gpu_timing.asm registry) */
#define SE_CLL        128u                                          /* clipped lines per list and draw */
#define SE_CBMAX      256u                                          /* BSP lines clipped per selection (kept for the exact reuse) */
#define SE_CWMIN      0.06f                                         /* the clipped ends lie inside the guard: w >= 0.06 (guard 0.05), */
#define SE_CGB        3.9f                                          /* |x|, |y| <= 3.9 w (guard 4 w) */
/* -fix: live HW bisect of the 061 stages (telem: poke the flags sum with xbx; SE_FLAGS is 0 in release / playtest, the tests fold away):
 * NOALPHA = alpha-tested model parts are skipped as before 061 (SR_ALPHA, slog 1; no base map sampled), NOTR = fx_sub's transparent draws are
 * not recorded, NOCLIP = lines failing the line guard are dropped (NEAR) instead of clipped into the ring (BSP + rigid; the ring stays idle) */
#define SE_FL_NOALPHA 0x10u
#define SE_FL_NOTR    0x20u
#define SE_FL_NOCLIP  0x40u

/* ---- configuration: telem pokes (xbx poke), compile-time constants in release / playtest ---------------------------- */
#ifdef TELEM
#ifdef DETCTR
u32 seam_src = 15u;                        /* source mask: bit 0 BSP, bit 1 rigid, bit 2 skinned, bit 3 first person ; 0 = nothing drawn */
u32 seam_flags;
#endif
u32 seam_sigma, seam_kov, seam_cap, seam_dbg, seam_cmd, seam_px, seam_py, seam_bud, seam_bus;
#ifdef DETCTR                              /* (#796: the probe's knobs: candidates, minimum length, the depth biases) */
u32 seam_np, seam_lmin, seam_kb, seam_ko;
#endif
u32 seam_reuse = 1u;                       /*  the exact reuse, on by default (0 = off, for A/B) */
u32 seam_pre = 1u;                         /* P1: a new set is bulk-built from the BSP (0 = incremental only, for A/B) */
u32 seam_k3, seam_k3th;                  /* bias class 3 (grazing front face): its pull (float bits, 0 = 0.1) and the sin^2 threshold (float bits, 0 = 0.000685) */
u32 seam_loda, seam_lodb, seam_lodl;       /* screen-size LOD (float bits, px; 0 = the default): under loda px of screen radius a node / skinned
                                            * object draws no creases (default 32); under lodb the minimum edge length doubles (default 12); lodl = the
                                            * minimum projected edge length (default 1 px; a tiny value such as 1e-9 turns the length LOD off) */
u32 seam_lodd, seam_lodcv;                 /* (telem tuning pokes): lodd = level L3, under this many px of screen radius a node / skinned part draws
                                            * nothing (float bits; 0 = the default 4; 1e-9 = L3 off); lodcv 1 = the convex / concave split off for the tables
                                            * built from now on (concave plain edges stored again; an A / B needs fresh tables: seam_flags 3, src 1, then 15) */
u32 seam_swus = 1000u;                  /* P2b: background sweep budget, us */
u32 seam_arkb;                             /* P1: the arena budget in KB (0 = from the console's RAM) */
u32 seam_pkb;                              /* the model table pool's cap in KB (0 = from the arena budget, sem_pcap) */
u32 seam_tca;                              /* the rigid test-list cache's margin as a fraction of the camera's distance to the node sphere (float bits; 0 = 1 / 12) */
#ifdef DETCTR
u32 seam_pmc, seam_pmc1;                   /* pmc 1 = read the P6 counters around the model selections and per frame (seam_pmv); pmc1 = PMC1's event | unit mask << 8
                                            * (0 = as telem_pmc_init left it: 0x60 BUS_REQ_OUTSTANDING; e.g. 0x2062 BUS_DRDY_CLOCKS any agent, 0x0062 self, 0x0045 DCU_LINES_IN) */
#endif
#if defined(DETCTR) || !defined(TELEM)   /* (a normal dev build has no variable: SE_TCFD / SE_NOPF / SE_MBAT / SE_MBUD are constants there; release and playtest keep the definitions as before) */
u32 seam_tcfd, seam_nopf;                  /* (A/B): tcfd 1 = a test list's faces are computed per listed edge (no face pass); nopf 1 = no software prefetch in the model selections */
u32 seam_mbat;                             /* 1 = rigid world lines are batched: world-space ends into the clip ring, a few draws per frame (0 = per node, the default) */
u32 seam_mbud;                             /* the model path's CPU budget per frame, us of sem_draw (0 = unlimited, the default: nothing shed, Halo's draw order) */
#endif
/* (the SEAM tuning sweep, the old tools/aa_eval/seam_sweep.py, archived in #634 S9; telem only, read / written by symbol with xbx):
 * seam_drop = the temporal-artifact CANARY: forced line drops. Bits 0..7 = period N frames (0 = off), bits 8..11 = frames dropped per
 * period M (0 = 1), bits 12..15 = the sources dropped (bit 0 BSP, 1 rigid, 2 skinned, 3 first person; 0 = all). A frame with
 * occ_frame_no % N < M draws none of those sources (exactly as an ADAPTIVE step would: se_srcmask); seam_dropc counts the frames.
 * seam_fcr = the per-frame COST ring (256 frames each): [0..255] CPU us of seam_post (what seam_cpu sums), [256..511] GPU us of the
 * chain span (span 4, as seam_sp[4], read back two frames late); u16, clamped. seam_fcn[0] / [1] = CPU / GPU entries written so far
 * (the reader takes the newest min(delta, 256)). Memory: 1 KB + 12 B. */
u32 seam_drop, seam_dropc;
u16 seam_fcr[512];
u32 seam_fcn[2];
#ifdef DETCTR
#define SE_SRC0       seam_src
#else
#define SE_SRC0       15u                  /* (#779, D-arch-260: the A/B tunables seam_src, seam_flags, seam_tcfd, seam_nopf, seam_mbat, seam_mbud are constants as in release; --det-ctr keeps the pokes) */
#endif
#define SE_SIGMA      seam_sigma           /* soft-LUT sigma_c (float bits, px; 0 = the hard LUT) */
#define SE_KOV        seam_kov             /* depth pull for every class (float bits; 0 = the class's k) */
#define SE_K3         (seam_k3 ? se_f(seam_k3) : 0.1f)
#define SE_K3TH       (seam_k3th ? se_f(seam_k3th) : 0.000685f)
#define SE_CAPV       (seam_cap && seam_cap < SE_CAP ? seam_cap : SE_CAP)
#define SE_DBG        seam_dbg             /* 1 debug mask (magenta, no blend), 2 colour writes off; bit 2 (4) the GEAA debug colours, bit 3 (8) the path tint */
#ifdef DETCTR
#define SE_FLAGS      seam_flags           /* 1 no cache read, 2 no cache write, 4 no plane-side cache, 8 probe without the occ_zb filter;
                                            * -fix HW bisect bits (release: always clear): SE_FL_NOALPHA / NOTR / NOCLIP below */
#else
#define SE_FLAGS      0u
#endif
#define SE_PX         seam_px
#define SE_PY         seam_py
#define SE_BUD        seam_bud             /* optional triangle cap per frame (0 = unlimited, the default: ) */
#define SE_BUS        (seam_bus < 1000000u ? seam_bus : 1000000u)  /* optional build time cap per frame, us (pf_tsc_us; 0 = unlimited, the default) */
#define SE_REUSE      seam_reuse
#define SE_PRE        seam_pre
#define SE_SWUS       (seam_swus < 1000u ? seam_swus : 1000u)
#define SE_ARKB       seam_arkb
#define SE_LODA       (seam_loda ? se_f(seam_loda) : 32.0f)
#define SE_LODB       (seam_lodb ? se_f(seam_lodb) : 12.0f)
#define SE_LODL       (seam_lodl ? se_f(seam_lodl) : 1.0f)
#define SE_LODD       (seam_lodd ? se_f(seam_lodd) : 4.0f)
#define SE_LODCV      (!seam_lodcv)
#define SE_PKB        seam_pkb
#ifdef DETCTR
#define SE_MBUD       (seam_mbud < 1000000u ? seam_mbud : 1000000u)
#else
#define SE_MBUD       0u
#endif
#define SE_TCA        (seam_tca ? se_f(seam_tca) : 0.0833333f)
#ifdef DETCTR
#define SE_MBAT       seam_mbat
#define SE_TCFD       seam_tcfd
#define SE_NOPF       seam_nopf
#else
#define SE_MBAT       0u
#define SE_TCFD       0u
#define SE_NOPF       0u
#endif
#else
#define SE_SRC0       15u
#define SE_SIGMA      0u
#define SE_KOV        0u
#define SE_K3         0.1f
#define SE_K3TH       0.000685f
#define SE_CAPV       SE_CAP
#ifdef PLAYTEST
u32 seam_dbg;                              /* the GEAA debug colours in playtest builds (ini geaa_debug=N -> seam_dbg = N << 2; bits 2 / 3 only) */
#define SE_DBG        (seam_dbg & 12u)
#else
#define SE_DBG        0u
#endif
#define SE_FLAGS      0u
#define SE_PX         0u
#define SE_PY         0u
#define SE_BUD        0u                   /* no per-frame build budget */
#define SE_BUS        0u
#define SE_REUSE      1u
#define SE_PRE        1u
#define SE_SWUS       1000u
#define SE_ARKB       0u
#define SE_LODA       32.0f
#define SE_LODB       12.0f
#define SE_LODL       1.0f
#define SE_LODD       4.0f                 /* L3 (nothing drawn) under 4 px of screen radius - PROVISIONAL (console tuning, ) */
#define SE_LODCV      1u                   /* the convex / concave split (concave plain edges never stored) */
#define SE_PKB        0u
#define SE_MBUD       0u
#define SE_TCA        0.0833333f
#define SE_MBAT       0u
#define SE_TCFD       0u
#define SE_NOPF       0u
#endif

/* Frame source mask = configured sources & se_srcmask. seam_frame_begin sets
 * all 15 source bits except frames dropped by the canary (seam_drop).
 */
static u32 se_srcmask = 15u;
#define SE_SRC        (SE_SRC0 & se_srcmask)
enum { SM_RUNS, SM_SKWIN, SM_SKSPLIT, SM_SKMSAA, SM_SKMENU, SM_SKBUSY, SM_SKBIND, SM_SKDEPTH, SM_SKNOMEM, SM_SKVS, SM_SKNOSNAP, SM_SKMAT,
       SM_SKWAIT, SM_SKEMPTY, SM_ROW, SM_W, SM_H, SM_DRAWS, SM_LINES, SM_LSUM, SM_LMAX, SM_CAPPED, SM_SIL, SM_C0, SM_C1, SM_C2, SM_C3,
       SM_C4, SM_C5, SM_CAND, SM_CANDOV, SM_NEAR, SM_BADIDX, SM_PROBE, SM_PRN, SM_PRCAND, SM_SWEEP, SM_VSOK, SM_VSRESET, SM_VSBAD,
       SM_D3DVSBAD, SM_PUSHERR, SM_LW, SM_EAA, SM_REUSE, SM_FRAMES, SM_SKLEAK, SM_CSKIP, SM_C6, SM_C7,
       SM_CLIP, SM_CLDRAW, SM_CLWAIT, SM_CLOVER, SM_NST };   /* CLIP BSP lines clipped by the last selection (NEAR: still dropped), CLDRAW
                                                   * clipped lines drawn (BSP + rigid, summed), CLWAIT frames whose clipped lines waited (no free ring
                                                   * slice), CLOVER clipped lines over a cap (SE_CBMAX, SE_CLL, a slice full) */
enum { SB_VERTS, SB_EDGES, SB_FACES, SB_TRIS, SB_NEED, SB_FULL, SB_BADV, SB_DEGEN, SB_NATIVE, SB_H, SB_VOTE, SB_NVOTE, SB_SETS, SB_RETIRED,
       SB_FREED, SB_FTO, SB_BYTES, SB_PAGES, SB_BUILT, SB_LUTS, SB_FARMFAIL,
       SB_CPL, SB_PRE, SB_PREFAIL, SB_PREWHY, SB_PREUS, SB_PREMAX, SB_PRETRI, SB_RAW, SB_FLATD, SB_MATK, SB_MATX, SB_BRK, SB_MISS, SB_HFLIP,
       SB_ARUSED, SB_ARPEAK, SB_ARBUD, SB_SCRPEAK, SB_HK, SB_HKBUILD, SB_HKSAME, SB_HKFAIL, SB_HKWHY, SB_HKUS, SB_HKMAX,
       SB_CHIT, SB_CMISS, SB_CMISSING, SB_CSTALE, SB_CKEY, SB_CIO, SB_CSUM, SB_COFF, SB_CBUSY, SB_CBUD, SB_CMEM, SB_CHEAD,
       SB_CRBYTES, SB_CRUS, SB_CVERIFY, SB_CDEL, SB_CWIPE, SB_CV3, SB_CWOK, SB_CWFAIL, SB_CWBYTES, SB_CWUS,
       SB_SWFR, SB_SWUS, SB_SWMAX, SB_SWDONE, SB_ARDEC, SB_NST };
/* P1: CPL the live set is complete (bulk-built); PRE bulk builds, PREFAIL refused ones (-> incremental), PREWHY the last refusal
 * (1 no BSP, 2 bad header, 3 scratch refused, 4 a cap, 5 the budget, 6 resident memory refused, 7 a material outside the surfaces);
 * PREUS / PREMAX the last / longest build (us), PRETRI its triangles with edges, RAW / FLATD its raw / dropped flat edges, MATK / MATX
 * kept / excluded materials, BRK breakable triangles kept (ARDEC how the budget was decided, see se_budget); MISS visible surfaces a complete set has no record of (must stay 0); HFLIP
 * votes that overturned the seeded H (must stay 0); ARUSED / ARPEAK / ARBUD the arena's bytes now / peak / budget; SCRPEAK the bulk
 * scratch peak (bytes). P2a: HK calls, HKBUILD builds, HKSAME unchanged keys, HKFAIL refusals; HKWHY = PREWHY or
 * 8 old slot occupied, 9 leak stop, 10 pre disabled, 11 empty key; HKUS / HKMAX hook builds last / max us (also PREUS / PREMAX). */
#ifdef TELEM
u8  g_seam_force;                         /* telem override (set by xbx): 0 = follow the menu, 1 = force on, 2 = force off; res_compute combines it in */
#endif
u8  g_seam_menu;                           /* Menu/telem request, equal to g_seam_on; read by 41_clear's culler rule. */
u8  g_seam_on;                             /* the switch: res_compute sets it from the AA menu (index 9, ); telem pokes it too */
u8  seam_part;                             /* P1, 61_stats: the live set is an incremental one ("SEAM PARTIAL"); written when a set is made */
u32 seam_runs, seam_cpu_us, seam_cpu_n, seam_gpu_us, seam_gpu_n;   /* , 61_stats: draws (while an overlay is shown), summed CPU / GPU us and their samples (61_stats clears the sums) */
#ifdef TELEM
u32 seam_st[SM_NST], seam_bst[SB_NST], seam_fv[20], seam_res;
#else
u32 seam_st[SM_NST], seam_bst[SB_NST], seam_fv[20];
#endif
#ifdef TELEM
static u32 sem_rec_wait;                 /* wait cycles in recording / contrast polling before seam_post */
static u32 sem_rec_culler[2];
/* v1: version, Presents, hooks, CPU/wait sums, in-hook CPU/wait sums,
 * last Present CPU/wait, last hook CPU/wait, net compute max/last,
 * culler CPU/wait on the raw-max-hook frame. Culler wait is ALREADY in seam_wait. */
u32 seam_culler[15];
u32 seam_sp[5][4], seam_cpu[9];            /* spans {n, sum, min, max} us; CPU us {hooked frames, hook sum, gather sum, select sum, hook max, gather / select n,
                                              gather max, select max, the rest's max (state + draws + the bulk build of a new set)} */
#endif

/* P1, format M (exact): an edge is 32 B of planes (both faces' unit planes n.p + d; the select reads one 32 B line per
 * candidate, plan 5.3) + its side page entries: the line's index pair a | b << 16 (= the list entry), the flags (u8), telem: the
 * opposite vertices o1 | o2 << 16 (the probe). Nothing writes an edge per frame  but the SOPEN flag . */
struct se_e { float n1[3], d1, n2[3], d2; };
struct se_vbh { u32 common, data, lock; };
/* pages from cached blocks: 1 MB each, or exact (want: the bytes still planned, se_bfin); ar 1 = charged to the arena (se_budget) */
struct se_pool { u32 blk[SE_NBLK], nblk, nmax, bump, bend, bytes, want, ar; };
struct se_set {
    u32 st;                                /* 0 none, 1 live, 2 dying (waits for the fence, then freed) */
    u32 key[4];                            /* BSP header, index-buffer base, map checksum, pbc_mapgen */
    u32 nv, ne, nf, nt, nbuilt;            /* vertices, edges, faces (= triangles with a plane), triangles with edges, slots decided */
    u32 vb, vh, eh;                        /* VAs: vertex buffer (WC); incremental sets: weld hash, edge hash (scratch, one block with the flat bitset) */
    struct se_pool p;                      /* the resident pages (arena) */
    u32 vpg[SE_NVP], epg[SE_NEP], apg[SE_NEP], tpg[SE_NTP];   /* positions, edge planes, edge side pages, triangle records */
    s32 vote, nvote, H, hseed;             /* hseed: H until 16 votes (complete sets -1, proposal §3.5; incremental 0 as before) */
    u32 full, drawn, cpl, vbb;             /* cpl: complete (bulk-built, never grows); vbb: the VB's bytes (arena) */
    struct se_vbh vbh;
    u32 flat;                              /* incremental sets: the flat-edge bitset (8 KB, behind the edge hash); complete sets: 0 (no flat edges) */
    u32 gen;                               /* bumped by every build step and every H change (the reuse compares it) */
    u32 nsurf;                             /* complete sets: surface bound of the compact triangle pages */
};
typedef float se_v4 __attribute__((vector_size(16)));
typedef int se_i4 __attribute__((vector_size(16)));
typedef float se_v4u __attribute__((vector_size(16), aligned(4)));
struct se_fr { se_v4 C[4]; u32 rt, z, W, H; u32 vp[6]; float R[4][4], cam[3], sx, sy, ox, oy, a, b, zlo, pn[6]; };   /* C: R's columns (memo);
                                            * pn : |R3|, |R3 -+ R0|, |R3 -+ R1|, max(|R0| sx, |R1| sy): the sphere cull's plane norms
                                            * (se_frnorms), scaled by the node's scale in a composed frame (a node matrix rotates: norms keep) */
static struct se_set se_cur, se_old;
/* Selection vertex memo: this frame's clip position and outcode of vertex v */
struct se_mc { float c[4]; u32 v, st, pad[2]; };
static struct se_mc *se_mc;
static struct gsurf se_sc, se_lut[2];
static u32 se_ovl;                         /* an overlay is on screen */
u32 se_vis;                                /* measuring (an overlay on screen): 45_occ_glue part_wrap sets it before the model recording, seam_post again (exported: OCC_se_vis) */
/* pf.c provides pf_slack_us, pf_fr_us */
#ifdef TELEM
u32 seam_sbk;                             /* pool cap % (artificial memory pressure, seam_model.c sem_pcap) */
#endif
static u32 se_hr, se_hs, se_lvs, se_lvsrows, se_rows_n, se_strm, se_glob, se_mlut, se_lutsig, se_lutreq, se_fs, se_snapf, se_fen, se_fene, se_fdrawn, se_ncand, se_logn;
static u32 se_cnt[SE_NL], se_cnt2[SE_NL], se_lneed = 1, se_lbuilt, se_merged, se_fwt;
static u32 se_leaks, se_stop, se_stopgen;  /* leaked sets; SEAM stopped (for map se_stopgen, or the boot at SE_LEAKMAX) */
static u32 se_lcomp;                       /* the model path's lists are compact (a list's creases directly behind its silhouettes: sem_lpack) */
static u32 se_mgd;                         /*  lists whose creases se_lines already moved behind the silhouettes */
static u32 se_nser, se_rok, se_rser, se_rgen, se_rcap, se_rnr, se_rln, se_rf[22], *se_rrg, *se_rlg, se_logb, *se_rid, se_rnid, se_rtb, se_rk;   /* reuse record (se_rsame) */
static u32 se_lf[22];                      /* the rows / camera / zlo of the last selecting frame (a record is taken only when they repeat) */
static float se_rows[8][4], se_cam[3];
static float se_nw[2];                     /* window constants of se_rows: [0] = |row0|^2, [1] = |row3|^2, set once per window 0 in seam_frame_begin (#198; sem_record's priority key reads them) */
static u16 *se_list[SE_NL];
/* the clip ring (se_crb, never freed), its slices' vertex-buffer headers, fence entries (0 = free) and armed-pending flags, this
 * frame's slice / next position / usable flag; the clip lists (per list SE_CLL index pairs into the slice); the BSP's clipped lines of
 * the last selection (positions, list) */
static u32 se_crb, se_crbad, se_cfe[SE_CLN], se_cfa[SE_CLN], se_csl, se_chead, se_cok, se_ccn[SE_NL], se_cbn, se_cmn;
static struct se_vbh se_cvbh[SE_CLN];
static u16 *se_cl[SE_NL];
static float *se_cbp;
static u8 *se_cbk;
static u32 *se_cand;                       /* candidate edges (ids; were record addresses) */
/* Plane-side cache. Per edge of the live set a u16 margin (1/64 units): the edge was rejected by its plane
 * tests (signs only) and stays rejected while the camera is within that distance of se_mref (reset when the camera moves > SE_RMAX
 * from it, when H changes, for a new set; an edge that gains a face is cleared in se_edge) */
#define SE_RMAX       1.5f                                          /* (an edge is skipped while |s| > ~ the moves since and before its store) */
#define SE_VMAX       0.4f                                          /* faster than this per frame (vehicles, cuts): the cache is not used */
static u16 *se_mpg[SE_NEP];
static u32 se_mser;
static s32 se_mH;
static float se_mref[3], se_mlast[3];
static u32 *se_seen;                       /* the per-frame seen bitset (a copy of the set's flat bitset at the start of the gather; complete sets: zeros) */
static u16 *se_logh;
static const float se_k[3] = { 0.004f, 0.012f, 0.03f };
/* bias class 3 = a front face flatter than SE_K3TH (1.5 deg): the grazing crest's own fragments have nearly the line's depth, so class 0's
 * 0.004 loses LEQUAL on HW (dashed silhouette). Lists 0..5 = 3 * axis + class (0..2) as before; class 3 is list 6 + axis. */
#define SE_CLS(best, vv) ((best) < SE_K3TH * (vv) ? 3u : (best) >= 0.0364f * (vv) ? 0u : (best) >= 0.00487f * (vv) ? 1u : (best) >= 0.000685f * (vv) ? 2u : 0u)
#define SE_LIST(ax, cls) ((cls) == 3u ? 6u + (ax) : 3u * (ax) + (cls))
static const u32 se_decl_r[3] = { 0x20000000u, 0x40320000u, 0xFFFFFFFFu };

#ifdef DETCTR
#define SE_COUNT      1                         /* (#779, D-arch-259: a --det-ctr build counts always, each increment in a dev ledger scope) */
#else
#define SE_COUNT      se_vis                    /* every other flavour: as release, a plain increment while the overlay is up */
#endif
#define SE_ST(i)      do { if (SE_COUNT) { DET_SCOPE(); seam_st[i]++; } } while (0)
/* the cold-site form of SE_ST / SEM_ST / SEM_SK and the SE_COUNT seam_bst increments: one noinline body instead of the test + inc
 * at every early-exit site (the hot loops and the per-record counters keep the inline macros above / in seam_model.c) */
SE_NI void se_inc(u32 *p) { if (SE_COUNT) { DET_SCOPE(); (*p)++; } }
#define SE_P(s, i)    ((float *)(s)->vpg[(i) >> SE_VSH] + 3u * ((i) & ((1u << SE_VSH) - 1u)))      /* position of vertex i */
#define SE_E(s, i)    ((struct se_e *)(s)->epg[(i) >> SE_ESH] + ((i) & ((1u << SE_ESH) - 1u)))   /* planes of edge i */
#define SE_L(s, i)    ((u32 *)(s)->apg[(i) >> SE_ESH] + ((i) & ((1u << SE_ESH) - 1u)))        /* its index pair a | b << 16 */
#define SE_F(s, i)    ((u8 *)(s)->apg[(i) >> SE_ESH] + 4096u + ((i) & ((1u << SE_ESH) - 1u)))  /* its flags */
#define SE_O(s, i)    ((u32 *)((s)->apg[(i) >> SE_ESH] + 5120u) + ((i) & ((1u << SE_ESH) - 1u)))   /* telem: opposite vertices o1 | o2 << 16 */
#define SE_R(s, S)    ((u16 *)(s)->tpg[(S) >> SE_TSH] + 3u * ((S) & ((1u << SE_TSH) - 1u)))    /* triangle record of surface S (page present) */

typedef u32 __attribute__((__may_alias__)) se_u32a;          /* float bits / index pairs read as words */
SE_NI float se_f(u32 u) { union { u32 u; float f; } x; x.u = u; return x.f; }
SE_NI float se_kc(u32 cls) { return SE_KOV ? se_f(SE_KOV) : cls == 3u ? SE_K3 : se_k[cls]; }
SE_NI u32 se_u(float f) { union { u32 u; float f; } x; x.f = f; return x.u; }
SE_NI void se_c(u32 hw, const float *v, u32 n) { GC_SETVSCONST((s32)hw - 96, v, n); }
SE_NI u32 se_ne32(const void *a, const void *b, u32 n) { const u32 *p = a, *q = b; while (n--) if (*p++ != *q++) return 1; return 0; }
#define SE_AI         static inline __attribute__((always_inline))  /* (the -Os file default would keep these out of line in the -O2 loops) */
SE_AI void se_cp3(void *d, const void *q) { se_u32a *a = d; const se_u32a *b = q; a[0] = b[0]; a[1] = b[1]; a[2] = b[2]; }   /* (the module memcpy is a byte loop) */
SE_AI float se_dot3(const float *a, const float *b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }
SE_NI void se_xf(const float R[4][4], const float *p, float *c)   /* cold sites only (se_vote, seam_post, the DETCTR probe): out of line, not copied into each */
{
    u32 i;
    for (i = 0; i < 4; i++) c[i] = R[i][0] * p[0] + R[i][1] * p[1] + R[i][2] * p[2] + R[i][3];
}
/* The sphere cull needs both R's cached columns (114f) and plane norms (062).
 * Build them together for the hook and the predictive / widened prefetch frames. */
SE_NI void se_frnorms(struct se_fr *f)
{
    u32 k, i; float pl[3], n0, n1;
    for (i = 0; i < 16u; i++) ((float *)f->C)[i] = f->R[i & 3u][i >> 2];
    f->pn[0] = sse_sqrt(se_dot3(f->R[3], f->R[3]));
    for (k = 0; k < 4u; k++) {
        const float *a = f->R[k >> 1]; float sg = k & 1u ? 1.0f : -1.0f;
        for (i = 0; i < 3u; i++) pl[i] = f->R[3][i] + sg * a[i];
        f->pn[1u + k] = sse_sqrt(se_dot3(pl, pl));
    }
    n0 = sse_sqrt(se_dot3(f->R[0], f->R[0])) * f->sx; n1 = sse_sqrt(se_dot3(f->R[1], f->R[1])) * f->sy;
    f->pn[5] = n1 > n0 ? n1 : n0;
    for (k = 0; k < 4u; k++) f->C[k] = (se_v4){ f->R[0][k], f->R[1][k], f->R[2][k], f->R[3][k] };   /* (the column memo with the norms - sem_vis
                                                                      * reads f->C since 114f; 104's prefetch frames (sem_pfrows) had only R: stack garbage) */
}

/* ---- memory (#1380 Wave B2: src/memory.c managed extents + coalescing sub-allocator; 0 B when GEAA OFF) ---------------- */
/* n words of zeros (the module's memset is a byte loop: a 64 KB page cost ~0.3M instructions on the frame that grew) */
SE_NI void se_zero32(u32 *d, u32 n) { __asm__ volatile("rep stosl" : "+D"(d), "+c"(n) : "a"(0u) : "memory"); }
/* SEAM_MM_SLICE_BEGIN */
#define SE_MM_OWN_CPU     0x4401u
#define SE_MM_OWN_GPU     0x4402u
#define SE_MM_OWN_SCR     0x4403u
#define SE_MM_CID_CPU     0x0441u
#define SE_MM_CID_GPU     0x0442u
#define SE_MM_CPU_MAX_B   (6144u << 10)
#define SE_MM_GPU_MAX_B   (2048u << 10)
#define SE_MM_SCR_TGT_B   (64u << 10)
#define SE_MM_SCR_MAX_B   (2048u << 10)
#define SE_MM_MAX_EXT     24u
#define SE_MM_MAX_BLK     96u

struct se_mm_ext { mem_handle_t h; u16 live_cnt; u8 wc, used; };
struct se_mm_blk { u32 va, size; u8 ext, used, rsv0, rsv1; };

static struct se_mm_ext se_mm_exts[SE_MM_MAX_EXT];
static struct se_mm_blk se_mm_blks[SE_MM_MAX_BLK];
static mem_handle_t     se_mm_scr_h;
u32                     seam_mm_bytes[2]; /* live committed bytes: [0]=seam_cpu, [1]=seam_gpu_wc */

static const mem_contract_t k_seam_scr_c = {
    .req = {
        .owner_id     = SE_MM_OWN_SCR,
        .align        = 0x1000u,
        .min_bytes    = 0u,
        .target_bytes = SE_MM_SCR_TGT_B,
        .max_bytes    = SE_MM_SCR_MAX_B,
        .flags        = 40u,
        .lifetime     = (uint8_t)MEM_LIFE_FRAME,
        .mem_class    = (uint8_t)MEM_CLASS_CPU,
        .oom_policy   = (uint8_t)MEM_OOM_REFUSE,
        .reserved     = 0u,
    },
    .step_bytes = 0u,
    .profile    = (uint8_t)MEM_PROFILE_CONTINUOUS,
    .zone       = (uint8_t)MEM_ZONE_GENERAL,
    .reserved   = 0u,
};
MEM_CONTRACT_STATIC_CHECK(MEM_PROFILE_CONTINUOUS, MEM_LIFE_FRAME, 0u, SE_MM_SCR_TGT_B, SE_MM_SCR_MAX_B, 0u, 40u);
MEM_CONTRACT_STATIC_CHECK(MEM_PROFILE_CONTINUOUS, MEM_LIFE_MAP, 0u, 256u << 10, SE_MM_CPU_MAX_B, 0u, 60u | MEM_FLAG_BACK_Z_LRU);
MEM_CONTRACT_STATIC_CHECK(MEM_PROFILE_CONTINUOUS, MEM_LIFE_MAP, 0u, 128u << 10, SE_MM_GPU_MAX_B, 0u, 70u);

SE_NI u32 se_mm_blk_slot(void)
{
    u32 i;
    for (i = 0u; i < SE_MM_MAX_BLK; i++) if (!se_mm_blks[i].size) return i;
    return SE_MM_MAX_BLK;
}

static u32 se_mm_ext_live_b[SE_MM_MAX_EXT];

/* #1485/#1378: O(1) true live allocated bytes inside extent ei (never granted_bytes). */
SE_NI u32 se_mm_ext_live(u32 ei)
{
    return se_mm_ext_live_b[ei];
}

/* #1485: call once per active seam_post() frame (only when g_seam_on != 0) to keep live extents resident. */
void seam_mm_frame_touch(void)
{
    u32 ei;
    for (ei = 0u; ei < SE_MM_MAX_EXT; ei++)
        if (se_mm_exts[ei].used && se_mm_exts[ei].h.id)
            mem_need(&se_mm_exts[ei].h, se_mm_ext_live(ei));
}

/* Page-aligned managed allocator over src/memory.c extents (prot 0x404 = LOW_DMA WC, else GENERAL Z_LRU). */
SE_NI u32 se_mm_alloc(u32 n, u32 prot)
{
    u32 i, best = SE_MM_MAX_BLK, best_sz = 0xFFFFFFFFu, ei, bi, ext_sz, cap, min_e;
    u8 wc = (prot == 0x404u) ? 1u : 0u;
    n = (n + 0xFFFu) & ~0xFFFu;
    if (!n) return 0u;
    for (i = 0u; i < SE_MM_MAX_BLK; i++) {
        if (!se_mm_blks[i].size || se_mm_blks[i].used) continue;
        if (se_mm_exts[se_mm_blks[i].ext].wc != wc || se_mm_blks[i].size < n) continue;
        if (se_mm_blks[i].size < best_sz) { best_sz = se_mm_blks[i].size; best = i; }
    }
    if (best < SE_MM_MAX_BLK) {
        if (se_mm_blks[best].size > n) {
            bi = se_mm_blk_slot();
            if (bi < SE_MM_MAX_BLK) {
                se_mm_blks[bi].va = se_mm_blks[best].va + n;
                se_mm_blks[bi].size = se_mm_blks[best].size - n;
                se_mm_blks[bi].ext = se_mm_blks[best].ext;
                se_mm_blks[bi].used = 0u;
                se_mm_blks[best].size = n;
            }
        }
        se_mm_blks[best].used = 1u;
        ei = se_mm_blks[best].ext;
        se_mm_exts[ei].live_cnt++;
        se_mm_ext_live_b[ei] += se_mm_blks[best].size;
        mem_need(&se_mm_exts[ei].h, se_mm_ext_live_b[ei]);
        return se_mm_blks[best].va;
    }
    for (ei = 0u; ei < SE_MM_MAX_EXT && se_mm_exts[ei].used; ei++) {}
    bi = se_mm_blk_slot();
    if (ei >= SE_MM_MAX_EXT || bi >= SE_MM_MAX_BLK) return 0u;
    min_e = wc ? (128u << 10) : (256u << 10);
    ext_sz = n < min_e ? min_e : n;
    cap = wc ? SE_MM_GPU_MAX_B : SE_MM_CPU_MAX_B;
    if (seam_mm_bytes[wc] + ext_sz > cap) {
        ext_sz = n;
        if (seam_mm_bytes[wc] + ext_sz > cap) return 0u;
    }
    {
        mem_contract_t c = {
            .req = {
                .owner_id     = wc ? SE_MM_OWN_GPU : SE_MM_OWN_CPU,
                .align        = 0x1000u,
                .min_bytes    = 0u,
                .target_bytes = ext_sz,
                .max_bytes    = cap,
                .flags        = wc ? 70u : (60u | MEM_FLAG_BACK_Z_LRU),
                .lifetime     = (uint8_t)MEM_LIFE_MAP,
                .mem_class    = (uint8_t)(wc ? MEM_CLASS_GPU_CONTIG : MEM_CLASS_CPU),
                .oom_policy   = (uint8_t)MEM_OOM_REFUSE,
                .reserved     = 0u,
            },
            .step_bytes = 0u,
            .profile    = (uint8_t)MEM_PROFILE_CONTINUOUS,
            .zone       = (uint8_t)(wc ? MEM_ZONE_LOW_DMA : MEM_ZONE_GENERAL),
            .reserved   = 0u,
        };
        if (mem_acquire(&c, &se_mm_exts[ei].h) > (u32)MEM_ST_DEGRADED ||
            se_mm_exts[ei].h.granted_bytes < n || !se_mm_exts[ei].h.base_addr) {
            if (se_mm_exts[ei].h.id) mem_release(&se_mm_exts[ei].h);
            if (ext_sz == n) return 0u;
            c.req.target_bytes = n;
            if (mem_acquire(&c, &se_mm_exts[ei].h) > (u32)MEM_ST_DEGRADED ||
                se_mm_exts[ei].h.granted_bytes < n || !se_mm_exts[ei].h.base_addr) {
                if (se_mm_exts[ei].h.id) mem_release(&se_mm_exts[ei].h);
                return 0u;
            }
        }
    }
    (void)mem_elastic_bind(&se_mm_exts[ei].h, wc ? SE_MM_CID_GPU : SE_MM_CID_CPU, (u8)PQ_SEAM, wc ? 70u : 60u);
    se_mm_exts[ei].wc = wc; se_mm_exts[ei].used = 1u; se_mm_exts[ei].live_cnt = 1u;
    seam_mm_bytes[wc] += se_mm_exts[ei].h.granted_bytes;
    se_mm_blks[bi].va = se_mm_exts[ei].h.base_addr;
    se_mm_blks[bi].size = se_mm_exts[ei].h.granted_bytes;
    se_mm_blks[bi].ext = (u8)ei; se_mm_blks[bi].used = 1u;
    if (se_mm_blks[bi].size > n) {
        u32 ri = se_mm_blk_slot();
        if (ri < SE_MM_MAX_BLK) {
            se_mm_blks[ri].va = se_mm_blks[bi].va + n;
            se_mm_blks[ri].size = se_mm_blks[bi].size - n;
            se_mm_blks[ri].ext = (u8)ei; se_mm_blks[ri].used = 0u;
            se_mm_blks[bi].size = n;
        }
    }
    se_mm_ext_live_b[ei] = se_mm_blks[bi].size;
    mem_need(&se_mm_exts[ei].h, se_mm_ext_live_b[ei]);
    return se_mm_blks[bi].va;
}

SE_NI void se_mm_free(u32 va)
{
    u32 i, j, ei, fsz;
    if (!va) return;
    for (i = 0u; i < SE_MM_MAX_BLK; i++) {
        if (se_mm_blks[i].size && se_mm_blks[i].used && se_mm_blks[i].va == va) break;
    }
    if (i >= SE_MM_MAX_BLK) return;
    ei = se_mm_blks[i].ext;
    fsz = se_mm_blks[i].size;
    se_mm_blks[i].used = 0u;
    se_mm_ext_live_b[ei] = se_mm_ext_live_b[ei] > fsz ? se_mm_ext_live_b[ei] - fsz : 0u;
    if (se_mm_exts[ei].live_cnt) se_mm_exts[ei].live_cnt--;
    if (!se_mm_exts[ei].live_cnt) {
        u8 wc = se_mm_exts[ei].wc;
        u32 gb = se_mm_exts[ei].h.granted_bytes;
        for (j = 0u; j < SE_MM_MAX_BLK; j++)
            if (se_mm_blks[j].size && se_mm_blks[j].ext == (u8)ei) se_mm_blks[j].size = 0u;
        seam_mm_bytes[wc] = seam_mm_bytes[wc] > gb ? seam_mm_bytes[wc] - gb : 0u;
        mem_release(&se_mm_exts[ei].h);
        se_mm_exts[ei].used = 0u; se_mm_exts[ei].wc = 0u;
        se_mm_ext_live_b[ei] = 0u;
        return;
    }
    /* O(N) single-pass neighbor merge (at most 1 left + 1 right free neighbor). */
    for (j = 0u; j < SE_MM_MAX_BLK; j++) {
        if (j == i || !se_mm_blks[j].size || se_mm_blks[j].used || se_mm_blks[j].ext != (u8)ei) continue;
        if (se_mm_blks[j].va + se_mm_blks[j].size == se_mm_blks[i].va) {
            se_mm_blks[j].size += se_mm_blks[i].size;
            se_mm_blks[i].size = 0u;
            i = j;
        } else if (se_mm_blks[i].va + se_mm_blks[i].size == se_mm_blks[j].va) {
            se_mm_blks[i].size += se_mm_blks[j].size;
            se_mm_blks[j].size = 0u;
        }
    }
    mem_need(&se_mm_exts[ei].h, se_mm_ext_live_b[ei]);
}

/* Transient single-call geometry bake scratch (MEM_LIFE_FRAME, 0 B outside active bake). */
SE_NI u32 se_scratch_acquire(u32 bytes)
{
    u32 need = (bytes + 0xFFFu) & ~0xFFFu;
    if (!need || need > SE_MM_SCR_MAX_B) return 0u;
    if (!se_mm_scr_h.id) {
        if (mem_acquire(&k_seam_scr_c, &se_mm_scr_h) > (u32)MEM_ST_DEGRADED) return 0u;
    }
    if (se_mm_scr_h.granted_bytes < need &&
        (mem_ensure(&se_mm_scr_h, need) > (u32)MEM_ST_DEGRADED || se_mm_scr_h.granted_bytes < need)) {
        mem_release(&se_mm_scr_h);
        return 0u;
    }
    return se_mm_scr_h.base_addr;
}

SE_NI void se_scratch_release(void)
{
    if (se_mm_scr_h.id) mem_release(&se_mm_scr_h);
}

/* #1380 zero-veto shrink: ack tail-free shrinks, else signal bit 1 (unacked) so seam_frame_begin() forcibly sheds to 0 B floor (no mem_settle_shrink). */
SE_NI u32 se_mm_poll_extents(void)
{
    u32 ei, j, press = 0u, unacked = 0u;
    for (ei = 0u; ei < SE_MM_MAX_EXT; ei++) {
        u32 want, end, old_gb, acked = 0u;
        if (!se_mm_exts[ei].used || !se_mm_exts[ei].h.id) continue;
        want = mem_pending_shrink(&se_mm_exts[ei].h);
        if (!want) continue;
        press = 1u;
        old_gb = se_mm_exts[ei].h.granted_bytes;
        end = se_mm_exts[ei].h.base_addr + old_gb;
        for (j = 0u; j < SE_MM_MAX_BLK; j++) {
            if (!se_mm_blks[j].size || se_mm_blks[j].used || se_mm_blks[j].ext != (u8)ei) continue;
            if (se_mm_blks[j].va + se_mm_blks[j].size == end &&
                se_mm_blks[j].va <= se_mm_exts[ei].h.base_addr + want) {
                if (mem_ack_shrink(&se_mm_exts[ei].h, (u16)MEM_REPORT_NONE) <= (u32)MEM_ST_DEGRADED) {
                    u32 drop = old_gb - se_mm_exts[ei].h.granted_bytes;
                    u8 wc = se_mm_exts[ei].wc;
                    se_mm_blks[j].size = se_mm_blks[j].size > drop ? se_mm_blks[j].size - drop : 0u;
                    seam_mm_bytes[wc] = seam_mm_bytes[wc] > drop ? seam_mm_bytes[wc] - drop : 0u;
                    acked = 1u;
                }
                break;
            }
        }
        if (!acked) unacked = 2u;
    }
    return press | unacked;
}
/* SEAM_MM_SLICE_END */
#ifdef TELEM
/* a dev-only GPU-visible block from the dev region (D-arch-237: dev code never allocates from the kernel directly): dv_contig_alloc and the
 * GS_HIGHEST range check; given back with dv_contig_free(va, n) (n as asked). Booked in dv_mem, not in gsurf_perm_bytes. */
SE_NI u32 se_dvalloc(u32 n, u32 prot)
{
    u32 va;
    n = (n + 0xFFFu) & ~0xFFFu;                                    /* (whole pages: the size the range check and dv_contig_free use; callers free with a page multiple) */
    va = dv_contig_alloc(n, 0, GS_HIGHEST, 0x1000, prot);
    if (va && (va & 0x0FFFFFFFu) + n > GS_HIGHEST + 1u) { dv_contig_free(va, n); va = 0; }
    return va;
}
#endif
static u32 se_nomem;                       /* a page could not be allocated (the kernel refused / the pool or the budget is exhausted) */
static u32 se_abud;                        /* P1: the arena budget in bytes (0 = not decided yet: se_budget) */
static u32 se_model_bytes, se_nodebytes; /* shared arena charges (CPU-only models / node ring) */
static u32 se_aleak;                       /* permanently resident arena bytes abandoned after a fence timeout */
static u32 se_aused(void) { return se_model_bytes + se_nodebytes + se_aleak + se_cur.p.bytes + se_cur.vbb + se_old.p.bytes + se_old.vbb; }   /* the arena's bytes now */
/* D-arch-65 / #1380 Wave B2: unified elastic ceiling (no 64/128 MB boot split; src/memory.c arbitrates pressure). */
SE_NI u32 se_budget(void)
{
    if (SE_ARKB) return SE_ARKB << 10;
    if (!se_abud) {
        se_abud = SE_MM_CPU_MAX_B + SE_MM_GPU_MAX_B;
        seam_bst[SB_ARBUD] = se_abud; seam_bst[SB_ARDEC] = 3u;
    }
    return se_abud;
}
SE_NI void se_apeak(void)
{
    u32 u = se_aused();
    seam_bst[SB_ARUSED] = u; seam_bst[SB_ARBUD] = se_budget();
    if (u > seam_bst[SB_ARPEAK]) seam_bst[SB_ARPEAK] = u;
}
/* a zeroed page of n bytes (rounded up to 32: planes stay one cache line) from the pool's blocks: 1 MB, or the bytes still planned
 * (want) rounded to 4 KB; 0 when the pool's block list is exhausted, the arena budget would be exceeded or the kernel refuses */
SE_NI u32 se_palloc(struct se_pool *p, u32 n)
{
    u32 va, b;
    n = (n + 31u) & ~31u;
    if (p->bump + n > p->bend) {
        b = p->want && p->want < SE_BLK ? (p->want + 0xFFFu) & ~0xFFFu : SE_BLK;
        if (b < n) b = (n + 0xFFFu) & ~0xFFFu;
        if (p->nblk >= p->nmax || (p->ar && se_aused() + b > se_budget()) || !(va = se_mm_alloc(b, 4u))) { se_nomem = 1; return 0; }
        p->blk[p->nblk++] = va; p->bump = va; p->bend = va + b; p->bytes += b;
        if (p->ar) se_apeak();
    }
    va = p->bump; p->bump += n; p->want = p->want > n ? p->want - n : 0u;
    se_zero32((u32 *)va, n >> 2);
    se_inc(&seam_bst[SB_PAGES]);
    return va;
}
SE_NI void se_pfree(struct se_pool *p)
{
    u32 i;
    for (i = 0; i < p->nblk; i++) se_mm_free(p->blk[i]);
    memset(p, 0, sizeof *p);
}
SE_NI void se_free(struct se_set *s)
{
    se_pfree(&s->p);
    if (s->vb) se_mm_free(s->vb);
    if (s->vh) se_mm_free(s->vh);
    memset(s, 0, sizeof *s);
    se_inc(&seam_bst[SB_FREED]);
    se_apeak();
}
/* the set's WC line VB of n vertices (arena: refused over the budget), its header */
SE_NI u32 se_mkvb(struct se_set *s, u32 n)
{
    u32 b = (12u * n + 0xFFFu) & ~0xFFFu;
    if (!b) b = 0x1000u;
    if (se_aused() + b > se_budget() || !(s->vb = se_mm_alloc(b, 0x404u))) return 0;
    s->vbb = b; s->vbh.common = 0x100u; s->vbh.data = s->vb & 0x0FFFFFFFu; s->vbh.lock = 0;
    se_apeak();
    return 1;
}
/* a new, empty INCREMENTAL set for this key: the VB (65534 vertices), the weld / edge hashes + the flat bitset in one scratch block
 * (not charged: builder state), pages on demand from <= 8 1 MB arena blocks */
SE_NI u32 se_create(struct se_set *s, const u32 *key)
{
    memset(s, 0, sizeof *s);
    memcpy(s->key, key, 16);
    s->p.ar = 1; s->p.nmax = 8u; s->st = 1;
    s->vh = se_mm_alloc((2u << SE_VHB) + (2u << SE_EHB) + 4u * SE_EBW, 4u);
    if (!s->vh || !se_mkvb(s, SE_MAXV)) { se_free(s); return 0; }
    se_zero32((u32 *)s->vh, ((2u << SE_VHB) + (2u << SE_EHB) + 4u * SE_EBW) >> 2);
    s->eh = s->vh + (2u << SE_VHB); s->flat = s->eh + (2u << SE_EHB);
    se_nser++;                                                    /* (a new set: no reuse of another set's lists) */
    se_inc(&seam_bst[SB_SETS]);
    return 1;
}

/* ---- the fence (plan §2.4 rule 1, 028c): a report on slot 0xFEF behind everything we pushed; 1 = it came back (or nothing of
 * ours was drawn since the last one), 0 = wait, 2 = it never came back within SE_FENMAX frames. A report that cannot be pushed
 * (no report page / push_packet refused) is retried every frame and those frames count toward SE_FENMAX too  ---------- */
SE_NI u32 se_repk(u32 slot)
{
    u32 d, e = gown_report(slot);
    d = (e & 0x2FFFFFFu) | 0x1000000u;
    return e && push_packet(0x17D0u, &d, 1) ? e : 0;
}
SE_NI u32 se_fence(void)
{
    if (!se_fdrawn) return 1;
    if (!se_fen) {
        if ((se_fene = se_repk(SE_SLOT))) se_fen = 1;
        else seam_bst[SB_FARMFAIL]++;
    } else if (((volatile const u32 *)se_fene)[3] != 0xFFFFFFFFu) { se_fen = 0; se_fdrawn = 0; se_fwt = 0; return 1; }
    if (++se_fwt > SE_FENMAX) { se_fen = 0; se_fwt = 0; return 2; }
    return 0;
}

#ifdef DETCTR
#include "seam_ls.c"                     /* NV2A line smoothing on GEAA's lines (geaa_ls, dev-only experiment) */
#define SLS_LUTOK     (sls_lk == sls_key())
#define SLS_W(w)      sls_w(w)
#define SLS_LUTDONE() sls_lutdone()
#define SLS_LUTDROP() (sls_lk = sls_key())
#else
#define SLS_LUTOK     1
#define SLS_W(w)      (w)
#define SLS_LUTDONE() ((void)0)
#define SLS_LUTDROP() ((void)0)
#endif
/* ---- LUTs: 64 x 64 swizzled A8R8G8B8, wrap, point. 0 = P1 (seam2_lut: A = beta, B = w; beta = Phi(d / sigma_c) for the soft LUT,
 * seam2 design 3.3; sigma_c 0 = the hard LUT = submission.json), 1 = the probe's side LUT (A 255 when the pixel centre is on the
 * + minor side: d < 0) ---------------------------------------------------------------------------------------------------------- */
SE_NI float se_expn(float y)                /* e^-y, y >= 0 (8-bit LUT accuracy): (1 - u + u^2 / 2 - u^3 / 6)^1024, u = y / 1024 */
{
    float u = y * (1.0f / 1024.0f), r = 1.0f - u * (1.0f - u * (0.5f - u * (1.0f / 6.0f)));
    u32 k;
    for (k = 0; k < 10u; k++) r *= r;
    return r;
}
SE_NI float se_phi(float x)                 /* the normal CDF: A&S 7.1.26 erf (|e| < 1.5e-7) */
{
    float z = fabsf_(x) * 0.70710678f, t, e;
    if (z > 6.0f) return x > 0.0f ? 1.0f : 0.0f;
    t = 1.0f / (1.0f + 0.3275911f * z);
    e = 1.0f - t * (0.254829592f + t * (-0.284496736f + t * (1.421413741f + t * (-1.453152027f + t * 1.061405429f)))) * se_expn(z * z);
    return x > 0.0f ? 0.5f + 0.5f * e : 0.5f - 0.5f * e;
}
SE_NI void se_lutfill(u32 sig)
{
    u32 i, j, b, o, *L = (u32 *)se_mlut;
    float sg = se_f(sig);
#ifdef TELEM                                                           /* (A / B, telem): sigma < 0 = LUT MODE 1 with |sigma| (below) */
    u32 m1 = sg < 0.0f;
    if (m1) sg = -sg;
#endif
    for (j = 0; j < 64u; j++)
        for (i = 0; i < 64u; i++) {
            float em = (float)((s32)(2u * j + 1u) - 64) * 0.0078125f, eM = (float)((s32)(2u * i + 1u) - 64) * 0.0078125f;
            float d = (em * em + eM * eM) / em, a = fabsf_(d), w = 0.5f - a, be = d > 0.0f ? 1.0f : 0.0f;
            /* , the default (sigma 0): the line is up to ~0.06 px off Halo's rasterised edge (S4 floor) and on a 1/16 px
             * grid edges hit pixel centres exactly (the fill tie-break vs the LUT's sign at e = 0), so the hard side bit is wrong for
             * centres near the edge = exactly one pixel per staircase step, where w peaks: it blended with its OWN side (stayed
             * aliased). Inside |d| < SE_BAND: beta 1/2, alpha 2 w (< 1 there) -> the across-edge neighbour gets weight w whichever
             * side is true (the own-side neighbour takes the pixel's share). Outside it the side is certain: hard. tools/aa_eval/seam_step.py */
            if (sg > 0.0f) be = se_phi(d / sg);
            else if (a < SE_BAND) { be = 0.5f; w += w; }
#ifdef TELEM
            /* , mode 1: the line is up to ~1/16 px off the rasterised triangle edge (vertex snapping of another clip
             * computation, LUT index error), so near d = 0 - where the aliased staircase steps and w is 0.5 - the hard LUT takes
             * the wrong side for some pixels: they blend with their own side = stay unblended, isolated, 0.5 x contrast off (HW
             * shot0153; tools/aa_eval/seam_step.py). Here alpha = w / max(beta, 1 - beta): the across-edge neighbour's weight
             * stays ~w whichever side the LUT believes; the rest goes to the own-side neighbour instead of the pixel itself. */
            if (m1 && w > 0.0f) { float bm = be > 0.5f ? be : 1.0f - be; w = w / bm; if (w > 1.0f) w = 1.0f; }
#endif
            w = SLS_W(w);                                                /* (telem): geaa_ls NOLUT = a constant w (beta kept) */
            for (o = 0, b = 0; b < 6u; b++) o |= (i >> b & 1u) << (2u * b) | (j >> b & 1u) << (2u * b + 1u);
            L[o] = (u32)(be * 255.0f + 0.5f) << 24 | (w > 0.0f ? (u32)(w * 255.0f + 0.5f) : 0u);
            L[0x1000u + o] = d < 0.0f ? 0xFF000000u : 0u;
        }
    se_lutsig = sig; se_inc(&seam_bst[SB_LUTS]);
    SLS_LUTDONE();
}
/* 1 = the LUT is current; a sigma change (telem) waits for the fence, so the GPU never reads a half-rewritten LUT */
SE_NI u32 se_lutok(void)
{
    u32 i, f;
    if (!se_mlut) {
        if (!(se_mlut = se_mm_alloc(2u * 0x4000u, 0x404u))) return 0;
        for (i = 0; i < 2u; i++) {
            se_lut[i].common = GS_TEXTURE | GS_REF; se_lut[i].data = (se_mlut + 0x4000u * i) & 0x0FFFFFFFu; se_lut[i].lock = 0;
            se_lut[i].format = 0x06610629u; se_lut[i].size = 0; se_lut[i].parent = 0;   /* swizzled A8R8G8B8, 2D, 1 level, 64 x 64 */
        }
        se_lutfill(SE_SIGMA);
        return 1;
    }
    if (se_lutsig == SE_SIGMA && SLS_LUTOK) return 1;
    if (!(f = se_fence())) return 0;
    if (f == 2) { se_lutsig = SE_SIGMA; SLS_LUTDROP(); return 0; }                /* (never confirmed: keep the old LUT, drop the request) */
    se_lutfill(SE_SIGMA);
    return 1;
}

/* the global block (lists, candidates, the undo-log hash, the seen bitset) and telem's results; se_glob is set only once every
 * allocation succeeded (a probe never writes through a null seam_res) */
SE_NI u32 se_ginit(void)
{
    u32 k, g;
    if (se_glob) return 1;
#ifdef TELEM
    if (!seam_res && !(seam_res = se_dvalloc(SE_RES_BYTES, 4u))) return 0;
#endif
    if (!(g = se_mm_alloc(32u * SE_MCN + SE_NL * SE_CAP * 4u + SE_MAXC * 4u + (2u << SE_LHB) + 4u * SE_EBW + 4u * SE_RRW * MAXR + 4u * SE_RLOGN + 4u * SE_RIDN
                          + SE_NL * SE_CLL * 4u + SE_CBMAX * 25u, 4u))) return 0;   /* (+ clip lists 4 KB, BSP clipped lines 6.4 KB) */
    se_zero32((u32 *)g, (32u * SE_MCN + SE_NL * SE_CAP * 4u + SE_MAXC * 4u + (2u << SE_LHB) + 4u * SE_EBW + 4u * SE_RRW * MAXR + 4u * SE_RLOGN + 4u * SE_RIDN
                         + SE_NL * SE_CLL * 4u + SE_CBMAX * 25u + 3u) >> 2);
    se_mc = (struct se_mc *)g; g += 32u * SE_MCN;                   /* (the vertex memo, first: 32 B aligned; zeros = no vertex this frame) */
    for (k = 0; k < SE_NL; k++) se_list[k] = (u16 *)(g + 4u * SE_CAP * k);
    se_cand = (u32 *)(g + SE_NL * SE_CAP * 4u);
    se_logh = (u16 *)(g + SE_NL * SE_CAP * 4u + SE_MAXC * 4u);
    se_seen = (u32 *)(g + SE_NL * SE_CAP * 4u + SE_MAXC * 4u + (2u << SE_LHB));
    se_rrg = (u32 *)(g + SE_NL * SE_CAP * 4u + SE_MAXC * 4u + (2u << SE_LHB) + 4u * SE_EBW);
    se_rlg = se_rrg + SE_RRW * MAXR;
    se_rid = se_rlg + SE_RLOGN;
    for (k = 0; k < SE_NL; k++) se_cl[k] = (u16 *)(se_rid + SE_RIDN) + 2u * SE_CLL * k;
    se_cbp = (float *)(se_rid + SE_RIDN + SE_NL * SE_CLL); se_cbk = (u8 *)(se_cbp + 6u * SE_CBMAX);
    se_glob = (u32)se_mc;
    return 1;
}

/* ---- the edge set: welding, edges, faces, triangles ------------------------------------------------------------------------- */
/* vertex p welded bit-exactly into the set (the weld hash s->vh); a new one is appended (its page on demand) and, when the set has a
 * line VB, copied into it (the bulk scratch set has none). SE_BADI: a non-finite / huge position, SE_NONE: the set is full */
SE_NI u32 se_weld(struct se_set *s, const float *p)
{
    u32 h, i;
    const se_u32a *q = (const se_u32a *)p, *w;
    u16 *vh = (u16 *)s->vh;
    for (i = 0; i < 3u; i++) if (!(fabsf_(p[i]) < 1e5f)) return SE_BADI;   /* NaN / Inf / garbage: never a line endpoint */
    h = ((q[0] * 73856093u) ^ (q[1] * 19349663u) ^ (q[2] * 83492791u)) >> (32 - SE_VHB);
    for (;; h = (h + 1u) & ((1u << SE_VHB) - 1u)) {
        if (!(i = vh[h])) break;
        w = (const se_u32a *)SE_P(s, i - 1u);
        if (w[0] == q[0] && w[1] == q[1] && w[2] == q[2]) return i - 1u;
    }
    if (s->nv >= SE_MAXV) return SE_NONE;
    i = s->nv;
    if (!s->vpg[i >> SE_VSH] && !(s->vpg[i >> SE_VSH] = se_palloc(&s->p, 12u << SE_VSH))) return SE_NONE;
    se_cp3(SE_P(s, i), p);
    if (s->vb) se_cp3((float *)s->vb + 3u * i, p);                  /* (appended: past every index a queued draw uses) */
    vh[h] = (u16)(i + 1u); s->nv++;
    return i;
}
/* the edge p-q of a face (opposite vertex o, unit plane n.p + d) of an INCREMENTAL set: an existing edge gains its second face (flags
 * from the dihedral), else a new open edge */
SE_NI u32 se_edge(struct se_set *s, u32 p, u32 q, u32 o, const float *n, float d)
{
    u16 *eh = (u16 *)s->eh;
    u32 lo = p < q ? p : q, hi = p ^ q ^ lo, h = ((lo << 16 | hi) * 2654435761u) >> (32 - SE_EHB), i, ab;
    struct se_e *e;
    u8 *fl;
    for (;; h = (h + 1u) & ((1u << SE_EHB) - 1u)) {
        if (!(i = eh[h])) break;
        ab = *SE_L(s, i - 1u);
        if (ab == (lo | hi << 16) || ab == (hi | lo << 16)) {
            i--;
            if (se_mser == se_nser && se_mpg[i >> SE_ESH]) se_mpg[i >> SE_ESH][i & ((1u << SE_ESH) - 1u)] = 0;   /* (its planes / flags change) */
            fl = SE_F(s, i);
            if (!(*fl & SE_OPEN)) *fl |= SE_NONMAN | SE_CREASE;
            else {
                float c;
                e = SE_E(s, i); c = se_dot3(e->n1, n);
                se_cp3(e->n2, n); e->d2 = d; *fl &= ~SE_OPEN;
#ifdef TELEM
                *SE_O(s, i) = (*SE_O(s, i) & 0xFFFFu) | o << 16;
#endif
                if ((ab & 0xFFFFu) == p) *fl |= SE_INCONS | SE_CREASE;  /* same direction in both faces: winding not consistent */
                else if (c > 0.99985f) {                                /* dihedral < 1 deg: never a line (the gather's bitset) */
                    *fl |= SE_FLAT; ((u32 *)s->flat)[i >> 5] |= 1u << (i & 31u);
                }
                else if (c < 0.8660254f) *fl |= SE_CREASE;              /* > 30 deg */
            }
            return i;
        }
    }
    if (s->ne >= SE_MAXE) return SE_NONE;
    i = s->ne;
    if (!s->epg[i >> SE_ESH] && !(s->epg[i >> SE_ESH] = se_palloc(&s->p, 32u << SE_ESH))) return SE_NONE;
    if (!s->apg[i >> SE_ESH] && !(s->apg[i >> SE_ESH] = se_palloc(&s->p, SE_AUXB))) return SE_NONE;
    e = SE_E(s, i);
    *SE_L(s, i) = p | q << 16; *SE_F(s, i) = SE_OPEN; se_cp3(e->n1, n); e->d1 = d;
#ifdef TELEM
    *SE_O(s, i) = o | o << 16;
#endif
    eh[h] = (u16)(i + 1u); s->ne++;
    return i;
}
/* the culler's degenerate triangle at ix: its original indices from the undo log (hash built once per frame on first need) */
SE_NI u32 se_logfind(const u16 *ix, u16 *tri)
{
    u32 h, i, n = occ_log_n < (1u << (SE_LHB - 1)) ? occ_log_n : 1u << (SE_LHB - 1), b;
    if (se_logn != se_fs) {                                       /* A table of >= 2 n slots */
        for (b = 6u; b < SE_LHB && (1u << b) < 2u * n; b++) ;
        se_logb = b;
        se_zero32((u32 *)se_logh, (2u << b) >> 2);
        for (i = 0; i < n; i++) {
            for (h = ((u32)occ_log[i].p * 2654435761u) >> (32 - b); se_logh[h]; h = (h + 1u) & ((1u << b) - 1u)) ;
            se_logh[h] = (u16)(i + 1u);
        }
        se_logn = se_fs;
    }
    b = se_logb;
    for (h = ((u32)ix * 2654435761u) >> (32 - b); (i = se_logh[h]); h = (h + 1u) & ((1u << b) - 1u))
        if (occ_log[i - 1u].p == ix) { tri[0] = occ_log[i - 1u].a; tri[1] = occ_log[i - 1u].b; tri[2] = occ_log[i - 1u].c; return 1; }
    return 0;
}
/* the unit plane n.p + d of triangle A B C (0: zero area). ONE function for the incremental and the bulk build: bit-identical planes */
SE_NI u32 se_plane(const float *A, const float *B, const float *C, float *n, float *pd)
{
    float u[3], w[3], l2, inv;
    u32 k;
    for (k = 0; k < 3u; k++) { u[k] = B[k] - A[k]; w[k] = C[k] - A[k]; }
    n[0] = u[1] * w[2] - u[2] * w[1]; n[1] = u[2] * w[0] - u[0] * w[2]; n[2] = u[0] * w[1] - u[1] * w[0];
    l2 = se_dot3(n, n);
    if (!(l2 > 1e-12f)) return 0;                                     /* zero area: no plane */
    inv = sse_rsqrt(l2);
    for (k = 0; k < 3u; k++) n[k] *= inv;
    *pd = -se_dot3(n, A);
    return 1;
}
/* front-face vote: plane side of the camera vs Halo's screen winding (front faces clockwise, occ_raster `front`); H = hseed until 16
 * votes, then the majority (> 3:1) or 0. A change of H bumps gen (the reuse); on a complete set it counts hflip (seed -1) */
SE_NI void se_vote(struct se_set *s, const struct se_fr *f, const float *A, const float *B, const float *C, const float *n, float d)
{
    float ca[4], cb[4], co[4];
    se_xf(f->R, A, ca); se_xf(f->R, B, cb); se_xf(f->R, C, co);
    if (ca[3] > 0.1f && cb[3] > 0.1f && co[3] > 0.1f) {
        float xa = ca[0] / ca[3], ya = -ca[1] / ca[3], xb = cb[0] / cb[3], yb = -cb[1] / cb[3], xo = co[0] / co[3], yo = -co[1] / co[3];
        float ar = ((xb - xa) * (yo - ya) - (yb - ya) * (xo - xa)) * front, sd = se_dot3(n, f->cam) + d;
        if (fabsf_(ar) > 1e-5f && fabsf_(sd) > 1e-6f) {
            s32 h0 = s->H;
            s->vote += (ar > 0.0f) == (sd > 0.0f) ? 1 : -1; s->nvote++;
            s->H = s->nvote < 16 ? s->hseed : s->vote * 4 > s->nvote ? 1 : -s->vote * 4 > s->nvote ? -1 : 0;
            if (s->H != h0) { s->gen++; if (s->cpl) seam_bst[SB_HFLIP]++; }
        }
    }
}
/* triangle ix of range g into an incremental set: rec = its 3 edges' ids + 1, or {0xFFFF x 3} (decided: no edges). 0 = the set is full
 * (rec {0, 0, 0}: undecided) */
SE_NI u32 se_tri(struct se_set *s, const struct se_fr *f, const struct range *g, const u16 *ix, u16 *rec)
{
    u16 tri[3];
    u32 v[3], k, e[3];
    float n[3], d;
    const float *A, *B, *C;
    tri[0] = ix[0]; tri[1] = ix[1]; tri[2] = ix[2];
    rec[0] = rec[1] = rec[2] = 0xFFFFu; s->nbuilt++; s->gen++;
    if (tri[0] == tri[1] && tri[1] == tri[2]) {
        if (!se_logfind(ix, tri)) { se_inc(&seam_bst[SB_NATIVE]); return 1; }
        se_inc(&seam_bst[SB_DEGEN]);
    }
    if (g->vcount && (tri[0] >= g->vcount || tri[1] >= g->vcount || tri[2] >= g->vcount)) { se_inc(&seam_bst[SB_BADV]); return 1; }
    for (k = 0; k < 3u; k++) {
        v[k] = se_weld(s, (const float *)(g->vb + (u32)tri[k] * g->stride));
        if (v[k] == SE_NONE) { rec[0] = rec[1] = rec[2] = 0; s->nbuilt--; return 0; }
        if (v[k] == SE_BADI) { se_inc(&seam_bst[SB_BADV]); return 1; }
    }
    if (v[0] == v[1] || v[1] == v[2] || v[0] == v[2]) return 1;
    A = SE_P(s, v[0]); B = SE_P(s, v[1]); C = SE_P(s, v[2]);
    if (!se_plane(A, B, C, n, &d)) return 1;
    s->nf++;
    for (k = 0; k < 3u; k++)
        if ((e[k] = se_edge(s, v[k], v[(k + 1u) % 3u], v[(k + 2u) % 3u], n, d)) == SE_NONE) { rec[0] = rec[1] = rec[2] = 0; s->nbuilt--; return 0; }   /* (the set is full) */
    rec[1] = (u16)(e[1] + 1u); rec[2] = (u16)(e[2] + 1u); rec[0] = (u16)(e[0] + 1u);   /* (ids + 1; 0 = undecided) */
    s->nt++;
    se_vote(s, f, A, B, C, n, d);
    return 1;
}

/* ---- per frame: gather (build + candidates) and select ---------------------------------------------------------------------- */
SE_NI void se_cpy32(u32 *d, const u32 *q, u32 n) { __asm__ volatile("rep movsl" : "+D"(d), "+S"(q), "+c"(n) : : "memory"); }
/* Keep the build-cap clock patchable independently of inline stats clocks (emu_gpu). */
SE_NI u32 se_tsc(void) { return rt_tsc(); }   /* (a region clock - SEAM's meters / budgets read stock-speed time under the slow-down) */
/* edge id x - 1 of a triangle record: a candidate once (its bit in the seen bitset, which starts the frame as a copy of the set's flat
 * bitset: flat edges are never candidates); the candidate is the id (the record itself is not touched) */
#define SE_CAND(x)    do { u32 id_ = (x) - 1u, b_ = 1u << (id_ & 31u), *w_ = seen + (id_ >> 5);                                   \
                           if ((x) != 0xFFFFu && !(*w_ & b_)) { *w_ |= b_; if (cp < ce) *cp++ = id_; else ov++; } } while (0)
/* Gather this frame's opaque ranges: build new triangles and append each
 * visible edge id once. Read ids from triangle records, without touching edge
 * records; look up a triangle page once per run of <= 4096 triangles. Initialize
 * seen bits only over edge ids that can occur (the set grows lazily).
 * No default per-frame budget; telem may cap triangle count or microseconds.
 * Charge only se_tri building/undo-log setup, excluding the ~40-70 instruction
 * walk of already-built triangles and candidates. Build visible triangles first,
 * then hidden triangles with remaining budget (their edges supply second faces).
 * Return unbuilt count. A complete set does no building: missing visible records
 * count as misses; H votes use <= 256 visible Halo-VB triangles until SE_HVN. */
SE_HOT SE_NI u32 se_gather(struct se_set *s, const struct se_fr *f)
{
    u32 r, t, n, T, need = 0, bud = SE_BUD ? (SE_BUD < 0x10000000u ? SE_BUD : 0x10000000u) : ~0u, ib = DYN_IB, ov = 0, *seen = se_seen, *cp = se_cand, *ce = cp + SE_MAXC;
    u32 w0 = (s->ne + 31u) >> 5, zw = w0, tus, pass, hneed = 0, acc = 0, lim, t0 = 0, ok, tb, nid, cpl = s->cpl, miss = 0, nvt = 0, ns = cpl ? s->nsurf : SE_MAXT;
    s32 k = SE_BSL;
    if (s->flat) se_cpy32(seen, (const u32 *)s->flat, w0);          /* (flat bits of ids >= ne are 0: the edge does not exist yet) */
    else se_zero32(seen, w0);                                       /* (a complete set has no flat edges) */
    if (cpl && s->nvote < SE_HVN) nvt = 256u;
    tus = pf_k();
    lim = SE_BUS ? SE_BUS * tus : ~0u;
    nid = SE_SIDN; tb = k >= 0 && k < 0x3FF ? SE_TBASE(k) : 0u;     /* (the window's surface list; none -> no range maps) */
    if (k < 0 || k >= 0x3FF || nid > SE_SIDMAX) nid = 0;
    for (pass = 0; pass < 2u; pass++) {
        if (pass) {                                                   /* pass 2: the hidden ones, while the frame's building is under SE_BUS */
            if (!hneed) break;
            if (!bud || s->full || acc >= lim) { need += hneed; break; }
        }
        for (r = 0; occ_valid && r < nrng; r++) {
            const struct range *g = &rng[r];
            const u16 *ix;
            const u32 *sid;
            if (occ_rng_alpha[r] || !g->idx || !g->vb || g->stride < 12u || g->stride > 256u || (u32)g->idx < ib) continue;
            T = ((u32)g->idx - ib) / 6u;
            if (T * 6u != (u32)g->idx - ib) continue;
            n = g->ntri > 20000u ? 20000u : g->ntri;
            if (T < tb || T - tb > nid || n > nid - (T - tb)) continue;   /* (not in BSP1's list: no stable number) */
            sid = SE_SID + (T - tb);
            for (t = 0, ix = g->idx; t < n; t++, ix += 3) {
                u16 *rec, *pg;
                u32 r0, hid = ix[0] == ix[1] && ix[1] == ix[2], S = sid[t];
                if (t + 8u < n) {                                     /* (P3: no hardware prefetch; the set does not fit the 128 KB L2) */
                    u32 S8 = sid[t + 8u];
                    const u16 *p8 = S8 < ns ? (const u16 *)s->tpg[S8 >> SE_TSH] : 0;
                    if (p8) __builtin_prefetch(p8 + 3u * (S8 & ((1u << SE_TSH) - 1u)));
                    __builtin_prefetch(ix + 48);
                }
                if (S >= ns) { if (!pass && SE_COUNT) { DET_SCOPE(); seam_bst[SB_BADV]++; } continue; }
                if (!(pg = (u16 *)s->tpg[S >> SE_TSH])) {
                    if (pass) continue;                               /* (counted by pass 1) */
                    if (cpl) { miss += !hid; continue; }              /* (a complete set has no record of it) */
                    if (s->full || !bud || !(pg = (u16 *)(s->tpg[S >> SE_TSH] = se_palloc(&s->p, 6u << SE_TSH)))) { need++; continue; }
                }
                rec = pg + 3u * (S & ((1u << SE_TSH) - 1u));
                r0 = rec[0];
                if (r0) {                                             /* built: pass 1 takes its edges as candidates */
                    if (pass || hid) continue;                        /* (hidden by the culler this frame; no edges: 0xFFFF x 3) */
                    SE_CAND(r0); SE_CAND(rec[1]); SE_CAND(rec[2]);
                    if (nvt) {                                       /* a dropped flat edge says nothing about the triangle's plane */
                        float nn[3], dd;
                        const float *A = (const float *)(g->vb + (u32)ix[0] * g->stride), *B = (const float *)(g->vb + (u32)ix[1] * g->stride),
                                    *C = (const float *)(g->vb + (u32)ix[2] * g->stride);
                        nvt--;
                        if ((!g->vcount || (ix[0] < g->vcount && ix[1] < g->vcount && ix[2] < g->vcount)) && se_plane(A, B, C, nn, &dd)) {
                            se_vote(s, f, A, B, C, nn, dd);
                            if (s->nvote >= SE_HVN) nvt = 0;
                        }
                    }
                    continue;
                }
                if (cpl) { miss += !hid; continue; }
                if (hid != pass) { if (hid) hneed++; continue; }      /* pass 1 builds the visible ones, pass 2 the hidden ones */
                if (s->full || !bud) { need++; continue; }
                bud--;
                if (SE_BUS) t0 = se_tsc();                            /* (optional telem time cap: counts the building only) */
                ok = se_tri(s, f, g, ix, rec);
                if (SE_BUS) { acc += se_tsc() - t0; if (acc >= lim) bud = 0; }
                if (((s->ne + 31u) >> 5) > zw) {                      /* the seen bitset past the old edges is zeroed lazily, as the set grows */
                    u32 nz = ((s->ne + 31u) >> 5) + 128u;
                    if (nz > SE_EBW) nz = SE_EBW;
                    se_zero32(seen + zw, nz - zw); zw = nz;
                }
                if (!ok) { s->full = 1; bud = 0; need++; continue; }
                if (pass) continue;
                SE_CAND(rec[0]); SE_CAND(rec[1]); SE_CAND(rec[2]);
            }
        }
    }
    se_ncand = (u32)(cp - se_cand);
    if (SE_COUNT) { DET_SCOPE(); seam_st[SM_CAND] = se_ncand; seam_st[SM_CANDOV] += ov; }
    if (miss) seam_bst[SB_MISS] += miss;                            /* (rare: must stay 0; counted in every flavour) */
    return need;
}

/* the per-vertex memo of this frame , on a miss: the clip position and the outcode: 1..8 outside one frustum side, 16 the
 * line guard fails (w >= 0.05, |x|, |y| <= 4 w, zlo <= z <= w: the pulled depth stays in range; NaN fails) */
SE_HOT SE_NI u32 se_projx(const struct se_fr *f, const float *p, struct se_mc *v, u32 id, u32 fs8)
{
    se_v4 c = f->C[0] * p[0] + f->C[1] * p[1] + f->C[2] * p[2] + f->C[3];
    se_v4 t = __builtin_shufflevector(c, -c, 0, 1, 4, 5), W = __builtin_shufflevector(c, c, 3, 3, 3, 3);   /* (x, y, -x, -y), w */
    float w = c[3], z = c[2];
    u32 oc = (u32)__builtin_ia32_movmskps((se_v4)(t > W));
    if (__builtin_ia32_movmskps(__builtin_ia32_cmpnleps(t, W * SE_GB)) || !(w >= SE_WMIN && z >= f->zlo && z <= w)) oc |= 16u;
    *(se_v4 *)v->c = c;
    v->v = id; v->st = fs8 | oc;
    return oc;
}
/* P1: the memo of vertex id in the direct-mapped cache (a slot of another vertex or of an older frame: projected anew); its
 * clip position copied out (the other end may take the same slot) */
SE_AI u32 se_oc(const struct se_set *s, const struct se_fr *f, u32 id, u32 fs8, se_v4 *c)
{
    struct se_mc *m = se_mc + (id & (SE_MCN - 1u));
    u32 oc = m->v != id || ((m->st ^ fs8) & ~0xFFu) ? se_projx(f, SE_P(s, id), m, id, fs8) : m->st & 0xFFu;
    *c = *(const se_v4 *)m->c;
    return oc;
}

/* ---- (058 class G): near-camera clipping ------------------------------------------------------------------------------- */
SE_NI u32 se_lines(const struct se_fr *f, u32 cap);
/* the line a-b (clip positions *ca / *cb, positions pa / pb in the rows' space: clip = rows x position, so a position lerp is the clip lerp)
 * clipped to the guard with a margin (w >= SE_CWMIN, |x|, |y| <= SE_CGB w, zlo <= z <= w): *ca / *cb become the clipped ends, out[0..5]
 * their positions. 0 = no part of the line passes (or a clipped end still fails the exact guard: dropped, never drawn half-checked) */
SE_NI u32 se_clipl(const struct se_fr *f, const float *pa, const float *pb, se_v4 *ca, se_v4 *cb, float *out)
{
    float ga[7], gb[7], t0 = 0.0f, t1 = 1.0f, d, t, *a = (float *)ca, *b = (float *)cb, c[2][4];
    u32 i, k;
    for (k = 0; k < 2u; k++) {
        const float *q = k ? b : a; float *g = k ? gb : ga;
        g[0] = q[3] - SE_CWMIN; g[1] = SE_CGB * q[3] - q[0]; g[2] = SE_CGB * q[3] + q[0]; g[3] = SE_CGB * q[3] - q[1]; g[4] = SE_CGB * q[3] + q[1];
        g[5] = q[2] - f->zlo - 1e-5f * q[3]; g[6] = 0.99999f * q[3] - q[2];
    }
    for (i = 0; i < 7u; i++) {
        if (!(ga[i] >= 0.0f) && !(gb[i] >= 0.0f)) return 0;               /* (NaN: dropped) */
        if (ga[i] < 0.0f) { t = ga[i] / (ga[i] - gb[i]); if (t > t0) t0 = t; }
        else if (gb[i] < 0.0f) { t = ga[i] / (ga[i] - gb[i]); if (t < t1) t1 = t; }
    }
    if (!(t0 < t1)) return 0;
    d = (t1 - t0) * 1e-3f;
    if (t0 > 0.0f) t0 += d;
    if (t1 < 1.0f) t1 -= d;
    for (k = 0; k < 2u; k++) {
        t = k ? t1 : t0;
        for (i = 0; i < 4u; i++) c[k][i] = a[i] + t * (b[i] - a[i]);
        for (i = 0; i < 3u; i++) out[3u * k + i] = pa[i] + t * (pb[i] - pa[i]);
        if (!(c[k][3] >= SE_WMIN && c[k][2] >= f->zlo && c[k][2] <= c[k][3] && fabsf_(c[k][0]) <= SE_GB * c[k][3] && fabsf_(c[k][1]) <= SE_GB * c[k][3])) return 0;
    }
    for (i = 0; i < 4u; i++) { a[i] = c[0][i]; b[i] = c[1][i]; }
    return 1;
}
/* the frame's ring slice (seam_post, before the GPU part): slices whose report came back are free; the next free one after the last; 0 =
 * none (se_cok 0: clipped lines are not drawn this frame, CLWAIT). The ring is allocated on the first use, once, never freed */
SE_NI void se_cring(void)
{
    u32 i, k;
    se_cok = 0; se_chead = 0;
    if (SE_FLAGS & SE_FL_NOCLIP) return;                                /* (061-fix bisect: the ring idle; model lines over the guard: NEAR) */
    if (!se_crb) {
        if (se_crbad || !(se_crb = se_mm_alloc(SE_CLN * SE_CLV * 12u, 0x404u))) { se_crbad = 1; return; }
        for (i = 0; i < SE_CLN; i++) { se_cvbh[i].common = 0x100u; se_cvbh[i].data = (se_crb + 12u * SE_CLV * i) & 0x0FFFFFFFu; se_cvbh[i].lock = 0; }
    }
    for (i = 0; i < SE_CLN; i++) if (se_cfe[i] && ((volatile const u32 *)se_cfe[i])[3] != 0xFFFFFFFFu) se_cfe[i] = 0;
    for (k = 1; k <= SE_CLN; k++) {
        i = (se_csl + k) % SE_CLN;
        if (!se_cfe[i] && !se_cfa[i]) { se_csl = i; se_cok = 1; return; }
    }
}
/* after the frame's draws (gm_post, behind them): the slice used this frame needs a report before it is written again; an unarmed one
 * (push refused) is retried every frame and stays unusable meanwhile */
SE_NI void se_carm(void)
{
    u32 i;
    if (se_cok && se_chead) se_cfa[se_csl] = 1;
    for (i = 0; i < SE_CLN; i++) if (se_cfa[i] && (se_cfe[i] = se_repk(SE_CLSLOT + i))) se_cfa[i] = 0;
}
/* one clipped line (positions p[0..5]) into the ring slice + clip list k; 0 = no room (counted) */
SE_NI u32 se_cput(const float *p, u32 k)
{
    float *v;
    if (!se_cok || se_chead + 2u > SE_CLV || se_ccn[k] >= SE_CLL) { if (SE_COUNT) { DET_SCOPE(); seam_st[SM_CLOVER]++; } return 0; }
    v = (float *)(se_crb + 12u * (SE_CLV * se_csl + se_chead));
    se_cpy32((u32 *)v, (const u32 *)p, 6u);
    ((u32 *)se_cl[k])[se_ccn[k]++] = se_chead | (se_chead + 1u) << 16;
    se_chead += 2u;
    return 1;
}
/* the clip lists (se_cl / se_ccn) drawn from the slice with the P1 state already set (se_lines: the rows of f, the axis / class lists) */
SE_NI u32 se_cdraw(const struct se_fr *f, u32 cap)
{
    u16 *ol[SE_NL]; u32 oc[SE_NL], oc2[SE_NL], om = se_mgd, omr = se_merged, k, n, t = 0;
    for (k = 0; k < SE_NL; k++) t += se_ccn[k];
    if (!t || !cap) return 0;
    for (k = 0; k < SE_NL; k++) { ol[k] = se_list[k]; oc[k] = se_cnt[k]; oc2[k] = se_cnt2[k]; se_list[k] = se_cl[k]; se_cnt[k] = se_ccn[k]; se_cnt2[k] = 0; se_ccn[k] = 0; }
    se_mgd = 0;
    GC_SETSTREAM(0, (u32)&se_cvbh[se_csl], 12); se_strm = 0;        /* (the model path re-sets its stream after this) */
    n = se_lines(f, cap);
    for (k = 0; k < SE_NL; k++) { se_list[k] = ol[k]; se_cnt[k] = oc[k]; se_cnt2[k] = oc2[k]; }
    se_mgd = om; se_merged = omr;
    if (SE_COUNT) { DET_SCOPE(); seam_st[SM_CLDRAW] += n; }
    return n;
}
/* the BSP's clipped lines (kept with the selection, so the exact reuse draws them again) into the slice, then drawn */
SE_NI u32 se_cbdraw(const struct se_fr *f, u32 cap)
{
    u32 i;
    if (!se_cbn) return 0;
    if (!se_cok) { se_inc(&seam_st[SM_CLWAIT]); return 0; }
    for (i = 0; i < SE_NL; i++) se_ccn[i] = 0;
    for (i = 0; i < se_cbn; i++) se_cput(se_cbp + 6u * i, se_cbk[i]);
    return se_cdraw(f, cap);
}

#ifdef TELEM
extern u32 burst_hook;                     /* burst.c : a burst capturing (SEAM draws, burst.c owns the spans: se_bown) */
#endif
#ifdef DETCTR                              /* (#796: the alignment probe, the depth sweep and the P2 probe are a --det-ctr build's) */
static u32 se_prn, se_prw, se_sww;
SE_NI void se_cand_probe(const struct se_set *s, const struct se_fr *f, u32 id, const float *ca, const float *cb,
                         const float *sa, const float *sb, u32 ax);
#endif
#define SE_MSET(m_, da_) do { if (mp) { float x_ = (m_) - epsb - 1e-6f * (da_);                                          \
                                         *mp = x_ > 0.0f ? (x_ < 1023.0f ? (u16)(s32)(x_ * 64.0f) : 0xFFFFu) : 0u; } } while (0)
/* the select's candidate loop (called once per frame by se_select) */
SE_HOT SE_NI void se_sloop(struct se_set *s, const struct se_fr *f, u32 probe, u32 noopen, const u32 *cnd, u32 nc, const float *cam, s32 H, u32 nv,
                           u32 fs8, float epsb, u32 mc, u32 *pn, u32 *psil, u32 *pnn, u32 *pbad, u32 *pcapd)
{
    u32 i, j, k, n = 0, sil = 0, nn = 0, bad = 0, capd = 0;
    for (i = 0; i < nc; i++) {
        u32 fl, isil, f1, f2, ax, cls, oa, ob, ab, a, b, id = cnd[i];
        const struct se_e *q;
        se_v4 c4a, c4b;
        float s1, s2 = 0.0f, dx, dy, best, v[3], vv, pc[6];
        const float *ca = (const float *)&c4a, *cb = (const float *)&c4b, *pa;
        u32 clp = 0;
        u16 *mp = mc && se_mpg[id >> SE_ESH] ? se_mpg[id >> SE_ESH] + (id & ((1u << SE_ESH) - 1u)) : 0;
        if (i + 6u < nc) { __builtin_prefetch(SE_E(s, cnd[i + 6u])); __builtin_prefetch(SE_F(s, cnd[i + 6u])); }
        q = SE_E(s, id);
        fl = *SE_F(s, id);
        if (fl & SE_FLAT) continue;                                      /* (made flat by this frame's build, after the seen copy) */
        s1 = se_dot3(q->n1, cam) + q->d1;
        f1 = H ? (H > 0) == (s1 > 0.0f) : 1u;
        if (fl & SE_OPEN) {
            if (!s->cpl && !noopen && !(fl & SE_SOPEN)) *SE_F(s, id) = (u8)(fl |= SE_SOPEN);   /* partial sets settle; complete M pages stay immutable */
            if (!f1) { SE_MSET(fabsf_(s1), fabsf_(q->d1)); continue; }
            if (mp) *mp = 0;
            if (noopen && !(fl & SE_SOPEN)) continue;                      /* (no UNSETTLED open edge while the set grows) */
            isil = 0; f2 = 0;
        } else {
            s2 = se_dot3(q->n2, cam) + q->d2;
            f2 = H ? (H > 0) == (s2 > 0.0f) : 1u;
            isil = !(fl & (SE_NONMAN | SE_INCONS)) && ((s1 > 0.0f) != (s2 > 0.0f));
            if (!isil && !((fl & SE_CREASE) && (f1 || f2))) { SE_MSET(fabsf_(s1) < fabsf_(s2) ? fabsf_(s1) : fabsf_(s2), fabsf_(q->d1) + fabsf_(q->d2)); continue; }
            if (mp) *mp = 0;
        }
        ab = *SE_L(s, id); a = ab & 0xFFFFu; b = ab >> 16;
        if (a >= nv || b >= nv) { bad++; continue; }                     /* (rule 3: never an index past the VB) */
        oa = se_oc(s, f, a, fs8, &c4a); ob = se_oc(s, f, b, fs8, &c4b);
        if (oa & ob & 15u) continue;                                     /* outside one frustum side */
        if ((oa | ob) & 16u) {                                           /* line guard (028c, ); clipped on the CPU */
            if (se_cbn >= SE_CBMAX || (SE_FLAGS & SE_FL_NOCLIP) || !se_clipl(f, SE_P(s, a), SE_P(s, b), &c4a, &c4b, pc)) { nn++; continue; }
            clp = 1;
        }
        /* axis without a divide (both w > 0): the screen deltas times wa wb */
        dx = f->sx * (cb[0] * ca[3] - ca[0] * cb[3]); dy = f->sy * (cb[1] * ca[3] - ca[1] * cb[3]);
        ax = fabsf_(dx) < fabsf_(dy);
        /* bias class: grazing angle of the flattest front face, sin^2 = s^2 / |cam - A|^2 (unit planes), compared without a divide */
        pa = SE_P(s, a);
        for (k = 0; k < 3u; k++) v[k] = cam[k] - pa[k];
        vv = se_dot3(v, v); best = vv;
        if (f1) best = s1 * s1;
        if (f2 && s2 * s2 < best) best = s2 * s2;
        cls = SE_CLS(best, vv);                                          /* sin^2 of 11, 4, 1.5 deg; flatter: class 3 */
        k = SE_LIST(ax, cls);
        if (clp) { se_cpy32((u32 *)(se_cbp + 6u * se_cbn), (const u32 *)pc, 6u); se_cbk[se_cbn++] = (u8)k; continue; }   /* (the ring at draw time) */
        if (se_cnt[k] + se_cnt2[k] >= SE_CAP) { capd++; continue; }
        j = isil ? se_cnt[k]++ : SE_CAP - 1u - se_cnt2[k]++;
        ((se_u32a *)se_list[k])[j] = ab;                                 /* (a, b) */
        sil += isil;
        n++;
#ifdef DETCTR
        if (probe && isil) {
            float sa[2], sb[2];
            float wa = 1.0f / ca[3], wb = 1.0f / cb[3];
            sa[0] = f->ox - se_f(SE_PX) + f->sx * ca[0] * wa; sa[1] = f->oy - se_f(SE_PY) - f->sy * ca[1] * wa;
            sb[0] = f->ox - se_f(SE_PX) + f->sx * cb[0] * wb; sb[1] = f->oy - se_f(SE_PY) - f->sy * cb[1] * wb;
            se_cand_probe(s, f, id, ca, cb, sa, sb, ax);
        }
#endif
    }
    *pn = n; *psil = sil; *pnn = nn; *pbad = bad; *pcapd = capd;
}
SE_NI void se_select(struct se_set *s, const struct se_fr *f, u32 probe, u32 noopen)
{
    u32 i, j, k, n = 0, sil = 0, nn = 0, bad = 0, capd = 0, nv = s->nv, nc = se_ncand, fs8 = (se_fs & 0xFFFFFFu) << 8, d16, nsk = 0, mc;
    u32 *cnd = se_cand;
    s32 H = s->H;
    const float *cam = f->cam;
    float dd, epsb, ex[3], vl;
    for (k = 0; k < SE_NL; k++) { se_cnt[k] = 0; se_cnt2[k] = 0; }
    se_mgd = 0; se_cbn = 0;
    /* the plane-side cache : pages for every edge page, the reference camera, the distance moved since (x 1.001, rounded
     * up, 1/64 units); a margin m stored at camera c is |s| - 1.001 |c - ref| - eps, so for a later camera c' with 1.001 |c' - ref|
     * < m: |s(c)| > |n| |c' - c| + both evaluations' rounding, the plane signs at c' are those at c and the edge is rejected again */
    if (se_mser != se_nser) { for (k = 0; k < SE_NEP; k++) se_mpg[k] = 0; se_mser = se_nser; se_mH = H + 1; }   /* (the old set's pages go with it) */
    for (k = 0; s->ne && k <= (s->ne - 1u) >> SE_ESH; k++) if (!se_mpg[k] && !(se_mpg[k] = (u16 *)se_palloc(&s->p, 2u << SE_ESH))) break;   /* (optional; one failure per frame) */
    for (k = 0; k < 3u; k++) ex[k] = cam[k] - se_mlast[k];
    vl = se_dot3(ex, ex); memcpy(se_mlast, cam, 12);
    mc = !(SE_FLAGS & 4u) && vl <= SE_VMAX * SE_VMAX;                 /* (NaN: off) */
    for (k = 0; k < 3u; k++) ex[k] = cam[k] - se_mref[k];
    dd = sse_sqrt(se_dot3(ex, ex));
    if (mc && (se_mH != H || !(dd <= SE_RMAX))) {                    /* (only a frame that uses the cache checks / resets it) */
        for (k = 0; k < SE_NEP; k++) if (se_mpg[k]) se_zero32((u32 *)se_mpg[k], (2u << SE_ESH) >> 2);   /* (a gap must not stop the reset) */
        memcpy(se_mref, cam, 12); se_mH = H; dd = 0.0f;
    }
    d16 = (u32)(s32)(dd * (1.001f * 64.0f)) + 1u;                     /* (s32: cvttss2si, not the x87 unsigned path) */
    epsb = 1e-6f * (fabsf_(cam[0]) + fabsf_(cam[1]) + fabsf_(cam[2]) + 16.0f) + 1.001f * dd;
    if (mc) {                                                         /* the skip: a tight pass compacting the candidates in place */
        for (i = j = 0; i < nc; i++) {
            u32 id = cnd[i];
            const u16 *m = se_mpg[id >> SE_ESH];
            if (m && m[id & ((1u << SE_ESH) - 1u)] > d16) nsk++; else cnd[j++] = id;
        }
        nc = j;
    }
#ifdef DETCTR
    if (probe) { se_prn = 0; seam_st[SM_PRCAND] = 0; }
#endif
    se_sloop(s, f, probe, noopen, cnd, nc, cam, H, nv, fs8, epsb, mc, &n, &sil, &nn, &bad, &capd);
    if (SE_COUNT) { DET_SCOPE();
        seam_st[SM_LINES] = n; seam_st[SM_LSUM] += n; seam_st[SM_SIL] = sil; seam_st[SM_NEAR] = nn; seam_st[SM_BADIDX] += bad; seam_st[SM_CAPPED] += capd;
        seam_st[SM_CLIP] = se_cbn;
        if (n > seam_st[SM_LMAX]) seam_st[SM_LMAX] = n;
        seam_st[SM_CSKIP] = nsk;
        for (k = 0; k < 6u; k++) seam_st[SM_C0 + k] = se_cnt[k] + se_cnt2[k];
        seam_st[SM_C6] = se_cnt[6] + se_cnt2[6]; seam_st[SM_C7] = se_cnt[7] + se_cnt2[7];
    }
#ifdef DETCTR
    if (probe) seam_st[SM_PRN] = se_prn;
#endif
}

/* ---- GPU ---------------------------------------------------------------------------------------------------------------------- */
/* c40..c43 = the clip rows with row2.w pulled toward the eye by k (k < 0: pushed back), seam2 design 3.4 */
/* while se_lvs (an LV-S batch), the same rows go to c51..c54 */
SE_AI float se_pull(const struct se_fr *f, float k) { return f->R[2][3] + f->b * (1.0f / (1.0f - k) - 1.0f); }
/* Copy constant rows with four unaligned packed moves. The module's byte-loop
 * memcpy would consume ~900 instructions per rigid node in the uploads. */
SE_AI void se_cp4r(float (*d)[4], const float (*q)[4], u32 n) { u32 i; for (i = 0; i < n; i++) *(se_v4u *)d[i] = *(const se_v4u *)q[i]; }
SE_NI void se_crows(const struct se_fr *f, float k)
{
    float r[4][4];
    se_cp4r(r, f->R, 4);
    r[2][3] = se_pull(f, k);
    se_c(se_lvs ? SE_HW_SR : SE_HW_ROWS, &r[0][0], 4);
    if (se_lvs) se_lvsrows += 4u;
}
/* a class change inside one selection's draws re-sends row 2 only (c42 / c53: the pull is its .w; rows 0 / 1 / 3 are the
 * frame's, sent by se_cfull at the selection's first draw): 1 constant row instead of 4 */
SE_NI void se_cpull(const struct se_fr *f, float k)
{
    float r[4];
    *(se_v4u *)r = *(const se_v4u *)f->R[2];
    r[3] = se_pull(f, k);
    se_c(se_lvs ? SE_HW_SR + 2u : SE_HW_ROWS + 2u, r, 1);
    se_rows_n++; if (se_lvs) se_lvsrows++;
}
static float sems_T[4];                    /* the LV-S batch's rank thresholds (c57), set by sems_draw */
/* c44..c48: LUT (major, minor x sg) and screen rows in clip space (x_pix w = sx x_c + ox w_c), the minor unit step; ax 1 = y-major.
 * fills t[0..4] (LV-R) or t[0..2] (LV-S: c55 screen rows, c56 axis select, c57 ranks) without sending them */
SE_NI void se_ctexf(const struct se_fr *f, u32 ax, float sg, float t[5][4])
{
    u32 i;
    for (i = 0; i < 5u; i++) *(se_v4u *)t[i] = (se_v4){ 0.0f, 0.0f, 0.0f, 0.0f };
    if (se_lvs) {
        t[0][0] = f->sx; t[0][1] = -f->sy; t[0][2] = f->ox; t[0][3] = f->oy;
        if (ax) { t[1][2] = 1.0f; t[1][3] = sg; } else { t[1][0] = 1.0f; t[1][1] = sg; }
        *(se_v4u *)t[2] = *(const se_v4u *)sems_T;
        return;
    }
    t[2][0] = f->sx; t[2][3] = f->ox; t[3][1] = -f->sy; t[3][3] = f->oy;
    for (i = 0; i < 4u; i++) { t[0][i] = t[ax ? 3 : 2][i]; t[1][i] = sg * t[ax ? 2 : 3][i]; }
    t[4][ax ? 0 : 1] = 1.0f;
}
SE_NI void se_ctex(const struct se_fr *f, u32 ax, float sg)
{
    float t[5][4];
    se_ctexf(f, ax, sg, t);
    if (se_lvs) { se_c(SE_HW_SA, &t[0][0], 3); se_lvsrows += 3u; se_rows_n += 3u; return; }
    se_c(SE_HW_TEX, &t[0][0], 5); se_rows_n += 5u;
}
/* the first draw of a selection: every constant of the program in ONE upload (the slots are contiguous: LV-R c40..c48 = the
 * rows with the class pull + the LUT / screen rows; LV-S c51..c57 = the rows + screen / axis / ranks); later draws of the same selection
 * send only what changed (the axis: se_cax; the class pull: se_cpull) */
SE_NI void se_cfull(const struct se_fr *f, u32 ax, float k)
{
    float c[9][4];
    se_cp4r(c, f->R, 4);
    c[2][3] = se_pull(f, k);
    se_ctexf(f, ax, 1.0f, c + 4);
    if (se_lvs) { se_c(SE_HW_SR, &c[0][0], 7); se_lvsrows += 7u; se_rows_n += 7u; return; }
    se_c(SE_HW_ROWS, &c[0][0], 9); se_rows_n += 9u;
}
/* an axis change: LV-S the one axis-select row c56; LV-R c44..c48 (three of the five rows change) */
SE_NI void se_cax(const struct se_fr *f, u32 ax)
{
    float t[5][4];
    if (!se_lvs) { se_ctex(f, ax, 1.0f); return; }
    se_ctexf(f, ax, 1.0f, t);
    se_c(SE_HW_SA + 1u, &t[1][0], 1); se_lvsrows++; se_rows_n++;
}
SE_NI void se_state(const struct se_set *s, const struct se_fr *f, u32 *ps, u32 lut, u32 scene, u32 cw, u32 blend, u32 zfunc)
{
    static const u8 rs[][2] = {
        { TF_RS_FOG, 0 }, { TF_RS_CULL, 0 }, { TF_RS_SEN, 0 }, { TF_RS_SCULL, 0 },
        { 0x83u, 0 }, { TF_RS_ZEN, 1 }, { TF_RS_ZWRITE, 0 }, { TF_RS_ATEST, 0 }
    };
    u32 k;
    TF_SETRT(f->rt, f->z);
    GC_SETVIEWPORT(f->vp);
    gpu_ps_program(ps);
    tf_stage(0, (u32)&se_lut[lut], 1); GC_SETTSS(0, 10, 1); GC_SETTSS(0, 11, 1);
    for (k = 1; k < 4u; k++) tf_stage(k, k < 3u ? scene : 0, 1);
    for (k = 0; k < 8u; k++) GC_SETRS(rs[k][0], rs[k][1]);
    GC_SETRS(0x88u, 0x3F800000u);                                     /* LINEWIDTH 1.0 (0x83 EDGEANTIALIAS off in rs[]) */
    GC_SETRS(TF_RS_ZFUNC, zfunc);
    GC_SETRS(TF_RS_OCULL, zfunc != TF_CMP_ALWAYS ? 1u : 0u);
    GC_SETRS(TF_RS_AFUNC, TF_CMP_ALWAYS);
    GC_SETRS(TF_RS_ABLEND, blend);
    if (blend) { GC_SETRS(TF_RS_SRCBLEND, TF_BL_SRCALPHA); GC_SETRS(TF_RS_DSTBLEND, TF_BL_INVSRCALPHA); GC_SETRS(TF_RS_BLENDOP, TF_BOP_ADD); }
    GC_SETRS(TF_RS_CWRITE, cw);
    GC_SETVS(se_hr);
    if (s->vbh.common) GC_SETSTREAM(0, (u32)&s->vbh, 12);             /* #622: never bind an empty/retired set's zeroed VB header */
    GC_SETINDICES(0, 0);
}
SE_NI void se_draw(const u16 *ix, u32 lines) { if (lines) { SE_DRAWIDX(SE_LINELIST, 2u * lines, ix); if (SE_COUNT) { DET_SCOPE(); seam_st[SM_DRAWS]++; } } }
#ifdef TELEM
static u32 se_rec[GSPAN_SETS], se_latch, se_gcal;
/* SEAM draws while burst capture owns span rotation: the capture requires its
 * output. Defer span bookkeeping to the burst service to rotate once per frame. */
static u32 se_bown;
SE_NI void se_span(u32 k, u32 end) { if (se_bown) return; if (end) gspan_end(GSPAN_AA1(k)); else { gspan_begin(GSPAN_AA1(k)); se_rec[gs_set] |= 1u << k; } }
#else
#define se_span(k, end) ((void)0)
#endif
/* the lines; per axis the LUT rows, per bias class the pull. Under the cap one draw per list: its creases are moved behind its
 * silhouettes (forward copy, the destination is below the source: ), once per selection (se_mgd, a reuse frame
 * draws the moved list again instead of copying a second time over a partly overwritten source). Over it, silhouettes of every
 * list first, then creases, to the cap (a reuse needs the same cap, so a merged list is never drawn this way) */
/* the constants of one draw: the first draw of the selection sends everything (se_cfull), then only the axis (se_cax) and
 * the class pull (se_cpull) when they change; the GPU holds the rest from the first upload (nothing of ours in between) */
SE_AI void se_cdrw(const struct se_fr *f, u32 ax, u32 cls, u32 *st)
{
    u32 cur = 0x100u | ax << 4 | cls;
    if (*st == cur) return;
    if (!*st) se_cfull(f, ax, se_kc(cls));
    else {
        if ((*st ^ cur) & 0x10u) se_cax(f, ax);
        if ((*st ^ cur) & 0xFu) se_cpull(f, se_kc(cls));
    }
    *st = cur;
}
#if defined(TELEM) || defined(PLAYTEST)
SE_NI void sc_dcol(u32 col);
static u32 se_dc1, se_dc2;                 /* (debug colours): se_dc2 != 0 = silhouettes in se_dc1, creases in se_dc2 (two passes, never merged) */
#define SE_DC2        se_dc2
#else
#define SE_DC2        0u
#endif
SE_NI u32 se_lines(const struct se_fr *f, u32 cap)
{
    u32 pass, ax, cls, k, n, i, tot = 0, cst = 0;
    for (k = 0; k < SE_NL; k++) tot += se_cnt[k] + se_cnt2[k];
    se_merged = tot <= cap && !SE_DC2;
    if (se_merged) {
        for (ax = 0; ax < 2u; ax++) {
            for (cls = 0; cls < 4u; cls++) {
                u32 *L;
                k = SE_LIST(ax, cls); n = se_cnt[k] + se_cnt2[k];
                if (!n) continue;
                L = (u32 *)se_list[k];
                if (!(se_mgd >> k & 1u)) for (i = 0; i < se_cnt2[k]; i++) L[se_cnt[k] + i] = L[SE_CAP - se_cnt2[k] + i];
                se_mgd |= 1u << k;
                se_cdrw(f, ax, cls, &cst);
                se_draw(se_list[k], n);
            }
        }
        return tot;
    }
    tot = 0;
    for (pass = 0; pass < 2u; pass++) {
#if defined(TELEM) || defined(PLAYTEST)
        DEV_SCOPE_IF(se_dc2 && pass);   /* the extra ORANGE interior creases */
        if (se_dc2) sc_dcol(pass ? se_dc2 : se_dc1);
#endif
        for (ax = 0; ax < 2u; ax++) {
            for (cls = 0; cls < 4u; cls++) {
                k = SE_LIST(ax, cls); n = pass ? se_cnt2[k] : se_cnt[k];
                if (n > cap - tot) { if (SE_COUNT) { DET_SCOPE(); seam_st[SM_CAPPED] += n - (cap - tot); } n = cap - tot; }
                if (!n) continue;
                se_cdrw(f, ax, cls, &cst);
                se_draw(pass ? se_list[k] + 2u * (se_lcomp ? se_cnt[k] : SE_CAP - se_cnt2[k]) : se_list[k], n); tot += n;
            }
        }
    }
    return tot;
}
/* the model path's stream (Halo's part VB): set only when it changes (one call per record instead of one per node / batch;
 * se_cdraw switches to the clip ring and resets it) */
SE_NI void se_stream(u32 vb, u32 stride)
{
    if (se_strm == vb) return;
    GC_SETSTREAM(0, vb, stride); se_strm = vb;
}

#ifdef DETCTR
/* ---- telem: the S4 alignment probe and the S5 depth sweep (ported from seam2.c, / 028d: the occ_zb filter, the
 * probe-count reset only on a probe frame, results block layout unchanged for seam_eval.py) --------------------------------- */
SE_NI void se_zpb(void)                       /* (rule R1): CLEAR_REPORT_VALUE + zpass enable never inside a D3D draw */
{
    static const u32 on[2] = { 1, 1 };
    if (gown_rawok()) push_packet(0x17C8u, on, 2);
}
SE_NI void se_zpe(u32 slot)
{
    u32 d[2], e = gown_report(slot), *ent = (u32 *)(seam_res + SE_RES_ENT) + (slot - SE_SLOT0);
    d[0] = 0; d[1] = (e & 0x2FFFFFFu) | 0x1000000u;
    *ent = 0;
    if (e && push_packet(0x17CCu, d, 2)) { *ent = e; return; }
    d[1] = 0; push_packet(0x17CCu, d, 1);
}
SE_NI float se_occq(const struct se_fr *f, float x, float y)
{
    return (float)occ_zb[clampi((int)(y * OH / (float)f->H), 0, OH - 1) * OW + clampi((int)(x * OW / (float)f->W), 0, OW - 1)];
}
/* calibration silhouettes (seam2 design 3.2): long, wholly on screen, both opposite vertices on the same minor-axis side (the face
 * side), the far side >= 1.2x deeper and nothing nearer on the face side in occ_zb (flags 8 skips that), the np longest kept as
 * records {A, B, I, L, O, class | len << 8, x0, y0, x1, y1, w, edge} */
SE_NI void se_cand_probe(const struct se_set *s, const struct se_fr *f, u32 id, const float *ca, const float *cb,
                         const float *sa, const float *sb, u32 ax)
{ DEV_SCOPE();
    u32 op = *SE_O(s, id), e = (u32)SE_L(s, id);                     /* (the record = the address of the edge's index pair) */
    float dx = sb[0] - sa[0], dy = sb[1] - sa[1], co[4], so[2], cr[2], lmin = seam_lmin ? (float)seam_lmin : 40.0f, mj = ax ? dy : dx, mx, my, g;
    u32 np = seam_np && seam_np < SE_MAXP ? seam_np : SE_MAXP, *pr = (u32 *)seam_res, i, j, L;
    if (!(ca[3] > 0.05f && cb[3] > 0.05f) || dx * dx + dy * dy < lmin * lmin) return;
    for (i = 0; i < 4u; i++) {
        float v = (i & 2u ? sb : sa)[i & 1u];
        if (!(v > 4.0f && v < (float)(i & 1u ? f->H : f->W) - 4.0f)) return;
    }
    for (i = 0; i < 2u; i++) {
        se_xf(f->R, SE_P(s, i ? op >> 16 : op & 0xFFFFu), co);
        if (!(co[3] > 0.05f)) return;
        so[0] = f->ox - se_f(SE_PX) + f->sx * co[0] / co[3]; so[1] = f->oy - se_f(SE_PY) - f->sy * co[1] / co[3];
        cr[i] = (dx * (so[1] - sa[1]) - dy * (so[0] - sa[0])) * (ax ? -dy : dx);
    }
    if ((cr[0] > 0.0f) != (cr[1] > 0.0f) || fabsf_(cr[0]) < 0.5f * mj * mj) return;
    seam_st[SM_PRCAND]++;
    mx = 0.5f * (sa[0] + sb[0]); my = 0.5f * (sa[1] + sb[1]); g = cr[0] > 0.0f ? -6.0f : 6.0f;
    if (!(SE_FLAGS & 8u) && occ_zb) {
        float zm = 0.5f * (ca[3] + cb[3]);
        if (se_occq(f, mx + (ax ? g : 0.0f), my + (ax ? 0.0f : g)) * 1.2f * zm > QK || se_occq(f, mx - (ax ? g : 0.0f), my - (ax ? 0.0f : g)) * 0.8f * zm > QK) return;
    }
    L = (u32)sse_sqrt(dx * dx + dy * dy);
    if (se_prn == np && L <= pr[12u * (np - 1u) + 5] >> 8) return;
    j = se_prn < np ? se_prn++ : np - 1u;
    for (; j > 0 && (pr[12u * (j - 1u) + 5] >> 8) < L; j--) memcpy(pr + 12u * j, pr + 12u * (j - 1u), 48);
    pr += 12u * j;
    memset(pr, 0xFF, 20);
    pr[5] = (2u * ax + (cr[0] > 0.0f ? 0u : 1u)) | L << 8;
    memcpy(pr + 6, sa, 8); memcpy(pr + 8, sb, 8); pr[10] = se_u(0.5f * (ca[3] + cb[3])); pr[11] = e;
}
SE_NI void se_probe(const struct se_set *s, const struct se_fr *f)
{ DEV_SCOPE();
    static const u16 atf[5] = { TF_CMP_GREATER, SE_CMP_LESS, TF_CMP_GREATER, TF_CMP_ALWAYS, TF_CMP_ALWAYS };
    static const u16 zf[5] = { SE_CMP_LESS, TF_CMP_GREATER, TF_CMP_ALWAYS, TF_CMP_ALWAYS, TF_CMP_GREATER };
    static const u8 ar[5] = { 0x7F, 0x80, 0x7F, 0, 0 };
    const u32 *pr = (const u32 *)seam_res;
    float kb = seam_kb ? se_f(seam_kb) : 0.03f, ko = seam_ko ? se_f(seam_ko) : 0.05f;
    u32 c, d, j;
    se_state(s, f, se_ps_tex, 1, 0, 0, 0, TF_CMP_ALWAYS);
    GC_SETRS(TF_RS_OCULL, 0);
    for (c = 0; c < 4u; c++) {
        se_ctex(f, c >> 1, (c & 1u) ? -1.0f : 1.0f);
        for (d = 0; d < 5u; d++) {
            se_crows(f, d < 3u ? -kb : d == 3u ? 0.0f : ko);
            GC_SETRS(TF_RS_ATEST, d < 3u ? 1u : 0u); GC_SETRS(TF_RS_AFUNC, atf[d]); GC_SETRS(TF_RS_AREF, ar[d]); GC_SETRS(TF_RS_ZFUNC, zf[d]);
            for (j = 0; j < se_prn; j++) {
                if ((pr[12u * j + 5] & 3u) != c) continue;
                se_zpb(); se_draw((const u16 *)pr[12u * j + 11], 1); se_zpe(SE_SLOT0 + 5u * j + d);   /* (pr[11] = the address of the edge's index pair) */
            }
        }
    }
    se_prw = 1; seam_st[SM_PROBE] = 1;
}
SE_NI void se_sweep(const struct se_set *s, const struct se_fr *f)
{ DEV_SCOPE();
    static const float sk[6] = { 0.0f, 0.002f, 0.004f, 0.008f, 0.016f, 0.03f };
    u32 j, k, *sw = (u32 *)(seam_res + SE_RES_SW);
    se_state(s, f, se_ps_p1, 0, (u32)&se_sc, 0, 0, TF_CMP_ALWAYS);
    GC_SETRS(TF_RS_OCULL, 0);
    for (j = 0; j < 7u; j++) {
        float kk = j ? sk[j - 1u] : 0.0f;
        sw[8 + j] = se_u(kk);
        GC_SETRS(TF_RS_ZFUNC, j ? SE_CMP_LEQUAL : TF_CMP_ALWAYS);
        se_crows(f, kk);
        se_zpb();
        for (k = 0; k < SE_NL; k++) {
            if (se_merged) se_draw(se_list[k], se_cnt[k] + se_cnt2[k]);
            else { se_draw(se_list[k], se_cnt[k]); se_draw(se_list[k] + 2u * (SE_CAP - se_cnt2[k]), se_cnt2[k]); }
        }
        se_zpe(SE_SWSLOT + j);
    }
    se_sww = 1; seam_st[SM_SWEEP] = 1;
}
#endif

SE_NI u32 se_vsinit(void)
{
    u32 h = 0;
    if (!se_hr) { if (SE_CREATEVS(se_decl_r, se_vs_lvr, &h, 0) || !h) return 0; se_hr = h; }
    if (!se_hs) { h = 0; if (!SE_CREATEVS((const u32 *)0x1E1400, se_vs_lvs, &h, 0) && h) se_hs = h; }   /* LV-S on Halo's type-5 declaration (0 = skinned off) */
    return 1;
}

/* ---- : the exact reuse. Last frame's lists are drawn again when nothing the gather / select read changed, word
 * for word: the set (its serial, gen: nothing built since; that frame built nothing and had need 0), Halo's rows, the camera, zlo,
 * the line cap, the culler's ranges (idx, ntri, vb, stride, vcount, the alpha byte) and its undo log (which triangles it hid: the
 * degenerate ones in Halo's index buffer). Then the gather and the select would compute the same lists, so a still / paused
 * camera costs the compare and the draws only. ------------------------------------------------------------------------------------ */
SE_NI void se_rfv(const struct se_fr *f, u32 *v) { memcpy(v, f->R, 64); memcpy(v + 16, f->cam, 12); memcpy(v + 19, &f->zlo, 4); v[20] = f->vp[2]; v[21] = f->vp[3]; }   /* (the select's axis test reads the viewport size) */
SE_NI u32 se_rsame(const struct se_set *s, const struct se_fr *f)
{
    u32 i, v[22];
    const u32 *q = se_rrg;
    if (!se_rok || se_rser != se_nser || se_rgen != s->gen || se_rcap != SE_CAPV || se_rnr != nrng || se_rln != occ_log_n || !occ_valid) return 0;
    if (se_rk != (u32)SE_BSL || se_rnid != SE_SIDN || (SE_BSL >= 0 && SE_BSL < 0x3FF && se_rtb != SE_TBASE(SE_BSL))) return 0;
    se_rfv(f, v);
    if (se_ne32(v, se_rf, 22)) return 0;
    for (i = 0; i < nrng; i++, q += SE_RRW)
        if (q[0] != (u32)rng[i].idx || q[1] != rng[i].ntri || q[2] != (u32)rng[i].vb || q[3] != rng[i].stride || q[4] != rng[i].vcount
            || q[5] != occ_rng_alpha[i]) return 0;
    for (i = 0; i < occ_log_n; i++) if (se_rlg[i] != (u32)occ_log[i].p) return 0;
    for (i = 0; i < se_rnid; i++) if (se_rid[i] != SE_SID[i]) return 0;   /* (the same slots can hold other surfaces) */
    return 1;
}
SE_NI void se_rrec(const struct se_set *s, const struct se_fr *f)
{
    u32 i, *q = se_rrg;
    se_rok = 0;
    if (occ_log_n > SE_RLOGN || nrng > MAXR || SE_SIDN > SE_RIDN) return;
    se_rk = (u32)SE_BSL; se_rnid = SE_SIDN; se_rtb = SE_BSL >= 0 && SE_BSL < 0x3FF ? SE_TBASE(SE_BSL) : 0u;
    for (i = 0; i < se_rnid; i++) se_rid[i] = SE_SID[i];
    se_rser = se_nser; se_rgen = s->gen; se_rcap = SE_CAPV; se_rnr = nrng; se_rln = occ_log_n;
    se_rfv(f, se_rf);
    for (i = 0; i < nrng; i++, q += SE_RRW) {
        q[0] = (u32)rng[i].idx; q[1] = rng[i].ntri; q[2] = (u32)rng[i].vb; q[3] = rng[i].stride; q[4] = rng[i].vcount; q[5] = occ_rng_alpha[i];
    }
    for (i = 0; i < occ_log_n; i++) se_rlg[i] = (u32)occ_log[i].p;
    se_rok = 1;
}

/* ---- P1: the structure walk (proposal §1.2) and the bulk builder (§3.2, §3.3) -------------------------------------------
 * se_mat: material M of the current structure BSP -> 1 = kept: exactly the culler's cb_env filter of 0x54010 (shader tag [[0x39CE24] +
 * 0x20 (h & 0xFFFF) + 0x14], type word +0x24 not 1 / 5..10; checked by emu_gpu against the real walk) + SEAM's alpha exclusion (flags
 * +0x28 bit 0, occ_cb) + occ_vbdesc (type <= 11, stride table 0x1E0AB4 >= 12, count <= 0x10000 else unchecked, data | 0x80000000) */
#define SE_SBSP       (*(volatile const u32 *)0x39BE58)             /* the current structure BSP's tag data (switch_bsp 0x58D87) */
#define SE_TAGS       (*(volatile const u32 *)0x39CE24)             /* the tag array (0x20 B entries, data at +0x14) */
#define SE_W32(a)     (*(const u32 *)(a))
/* Bulk headers only: reject wraparound and check EVERY page of an array before traversing it, including holes between its ends. */
SE_NI u32 se_readable(u32 a, u32 n)
{
    u32 p, end;
    u8 (GC_STD *valid)(const void *) = (u8 (GC_STD *)(const void *))kx_export(174);
    if (!n) return 1;
    if (a < 0x10000u || n > ~a) return 0;
    end = (a + n - 1u) & ~0xFFFu;
    for (p = a & ~0xFFFu;; p += 0x1000u) {
        if (!valid((const void *)p)) return 0;
        if (p == end) return 1;
    }
}
struct se_mat { u32 s0, n, vb, stride, vcount; };
SE_NI u32 se_mat(u32 M, struct se_mat *mt)
{
    u32 h = SE_W32(M + 0xCu), sh, ty, d = M + 0xB0u, res;
    s32 st;
    mt->s0 = SE_W32(M + 0x14u); mt->n = SE_W32(M + 0x18u);
    if (h == 0xFFFFFFFFu || !SE_TAGS || !(sh = SE_W32(SE_TAGS + 0x20u * (h & 0xFFFFu) + 0x14u))) return 0;
    ty = (u32)(s32)*(const s16 *)(sh + 0x24u);
    if (ty == 1u || (ty - 5u) <= 5u || (SE_W32(sh + 0x28u) & 1u)) return 0;   /* transparent (cb_transparent) / alpha tested */
    ty = (u32)(s32)*(const s16 *)d;
    if (ty > 11u || (u32)(st = *(const s16 *)(0x1E0AB4u + 2u * ty)) < 12u) return 0;
    mt->vcount = SE_W32(d + 4u); if (mt->vcount > 0x10000u) mt->vcount = 0;
    if (!(res = SE_W32(d + 0x10u)) || !(mt->vb = SE_W32(res + 4u))) return 0;
    mt->vb |= 0x80000000u; mt->stride = (u32)st;
    return 1;
}
/* the bulk scratch (never charged to the arena, freed after every build): the weld set se_bs (positions, weld hash), faces (32 B per
 * surface: plane, raw edge ids + 1, k 0 untouched / 1 no edges / 2 edges), raw edges (16 B), the raw-edge hash, the material map */
struct se_fx { float n[3], d; u32 e[3], k; };
struct se_rx { u16 a, b, o1, o2, f1, f2, fl, kid; };
static struct se_set se_bs;
static struct se_pool se_sp;
static struct { u32 fpg[32], rpg[32], nr, *eh, *vm; } se_bx;
#define SE_FX(S)      ((struct se_fx *)se_bx.fpg[(S) >> 11] + ((S) & 2047u))
#define SE_RX(i)      ((struct se_rx *)se_bx.rpg[(i) >> 12] + ((i) & 4095u))
/* se_edge for the bulk scratch: the same flags from the same planes (the first face's plane is the face record's) */
SE_NI u32 se_bedge(u32 p, u32 q, u32 o, u32 fc, const float *n)
{
    u32 lo = p < q ? p : q, hi = p ^ q ^ lo, h = ((lo << 16 | hi) * 2654435761u) >> 14, i;
    struct se_rx *e;
    for (;; h = (h + 1u) & ((1u << 18) - 1u)) {
        if (!(i = se_bx.eh[h])) break;
        e = SE_RX(i - 1u);
        if ((e->a == lo && e->b == hi) || (e->a == hi && e->b == lo)) {
            if (!(e->fl & SE_OPEN)) e->fl |= SE_NONMAN | SE_CREASE;
            else {
                float c = se_dot3(SE_FX(e->f1)->n, n);
                e->f2 = (u16)fc; e->o2 = (u16)o; e->fl &= ~SE_OPEN;
                if (e->a == p) e->fl |= SE_INCONS | SE_CREASE;
                else if (c > 0.99985f) e->fl |= SE_FLAT;
                else if (c < 0.8660254f) e->fl |= SE_CREASE;
            }
            return i - 1u;
        }
    }
    if ((i = se_bx.nr) >= SE_MAXR || (!se_bx.rpg[i >> 12] && !(se_bx.rpg[i >> 12] = se_palloc(&se_sp, 16u << 12)))) return SE_NONE;
    e = SE_RX(i); e->a = (u16)p; e->b = (u16)q; e->o1 = e->o2 = (u16)o; e->f1 = e->f2 = (u16)fc; e->fl = SE_OPEN; e->kid = 0;
    se_bx.eh[h] = i + 1u; se_bx.nr++;
    return i;
}
SE_NI void se_bdone(void)
{
    if (se_sp.bytes + se_bs.p.bytes > seam_bst[SB_SCRPEAK]) seam_bst[SB_SCRPEAK] = se_sp.bytes + se_bs.p.bytes;
    se_pfree(&se_sp); se_pfree(&se_bs.p); memset(&se_bs, 0, sizeof se_bs); memset(&se_bx, 0, sizeof se_bx);
}
SE_NI u32 se_bfail(struct se_set *s, u32 why)
{
    se_bdone();
    if (s->st) { se_free(s); if (SE_COUNT) { DET_SCOPE(); seam_bst[SB_FREED]--; } }   /* (never drawn: no fence) */
    seam_bst[SB_PREFAIL]++; seam_bst[SB_PREWHY] = why;
    return 0;
}
/* a COMPLETE set for this key from the current structure BSP; 0 = not possible (s left empty: the caller makes an incremental set) */
SE_NI u32 se_bulk(struct se_set *s, const u32 *key)
{
    u32 T = SE_SBSP, NS, SB, nl, L, l, m, M, x, k, v[3], ne = 0, nt = 0, nb = 0, plan, mk = 0, mx = 0, brk = 0, t0, tus;
    u16 tri[3];
    float n[3], d;
    struct se_mat mt;
    memset(s, 0, sizeof *s);
    if (!T) return se_bfail(s, 1);                                 /* (no clock read: an incremental build stays clock-free, ) */
    t0 = se_tsc();
    if (!se_readable(T, 0x10Cu)) return se_bfail(s, 2);
    NS = SE_W32(T + 0xF8u); SB = SE_W32(T + 0xFCu); nl = SE_W32(T + 0x104u); L = SE_W32(T + 0x108u);
    if (NS > 0xFFFFu || nl > 0x7FFFu || !se_readable(SB, 6u * NS) || !se_readable(L, 0x20u * nl)) return se_bfail(s, 2);
    se_sp.nmax = SE_NBLK; se_bs.p.nmax = SE_NBLK;
    if (!(se_bx.eh = (u32 *)se_palloc(&se_sp, 4u << 18)) || !(se_bs.vh = se_palloc(&se_sp, 2u << SE_VHB)) || !(se_bx.vm = (u32 *)se_palloc(&se_sp, 4u << 16)))
        return se_bfail(s, 3);
    /* the walk: lightmaps -> materials -> surfaces (proposal §1.2); every corner welded once per material (se_bx.vm) */
    for (l = 0; l < nl; l++) {
        u32 Lp = L + 0x20u * l, nm = SE_W32(Lp + 0x14u), Mb = SE_W32(Lp + 0x18u);
        if (nm > 0x8000u || !se_readable(Mb, 0x100u * nm)) return se_bfail(s, 2);
        for (m = 0; m < nm; m++) {
            u32 S, vc;
            M = Mb + 0x100u * m;
            if (!se_mat(M, &mt)) { mx++; continue; }
            mk++;
            if (mt.s0 > NS || mt.n > NS - mt.s0) return se_bfail(s, 7);
            if (*(const u16 *)(M + 0xACu) != 0xFFFFu) brk += mt.n;     /* (breakable: kept like any opaque material, proposal §1.2) */
            vc = mt.vcount ? mt.vcount : 0x10000u;
            for (x = 0; x < vc; x++) se_bx.vm[x] = SE_NONE;
            for (S = mt.s0; S < mt.s0 + mt.n; S++) {
                const u16 *ix = (const u16 *)(SB + 6u * S);
                struct se_fx *fx;
                if (!se_bx.fpg[S >> 11] && !(se_bx.fpg[S >> 11] = se_palloc(&se_sp, 32u << 11))) return se_bfail(s, 3);
                fx = SE_FX(S);
                if (fx->k) continue;                                   /* (a surface in two materials: the first one's) */
                fx->k = 1; nb++;
                tri[0] = ix[0]; tri[1] = ix[1]; tri[2] = ix[2];
                if (tri[0] == tri[1] && tri[1] == tri[2]) { seam_bst[SB_NATIVE]++; continue; }   /* (the tag data is never culler-degenerated) */
                if (mt.vcount && (tri[0] >= mt.vcount || tri[1] >= mt.vcount || tri[2] >= mt.vcount)) { seam_bst[SB_BADV]++; continue; }
                for (k = 0; k < 3u; k++) {
                    u32 *w = se_bx.vm + tri[k];
                    if (*w == SE_NONE) *w = se_weld(&se_bs, (const float *)(mt.vb + (u32)tri[k] * mt.stride));
                    if ((v[k] = *w) == SE_NONE) return se_bfail(s, 4);
                    if (v[k] == SE_BADI) break;
                }
                if (k < 3u) { seam_bst[SB_BADV]++; continue; }
                if (v[0] == v[1] || v[1] == v[2] || v[0] == v[2]) continue;
                if (!se_plane(SE_P(&se_bs, v[0]), SE_P(&se_bs, v[1]), SE_P(&se_bs, v[2]), n, &d)) continue;
                se_cp3(fx->n, n); fx->d = d; s->nf++;
                for (k = 0; k < 3u; k++) {
                    u32 e = se_bedge(v[k], v[(k + 1u) % 3u], v[(k + 2u) % 3u], S, n);
                    if (e == SE_NONE) return se_bfail(s, 4);
                    fx->e[k] = e + 1u;
                }
                fx->k = 2; nt++;
            }
        }
    }
    /* finalize: kept (non-flat) edges numbered in first-reference order of the surface walk (locality), the exact resident size */
    for (x = 0; x < NS; x++) {
        struct se_fx *fx = se_bx.fpg[x >> 11] ? SE_FX(x) : 0;
        if (!fx || fx->k != 2) continue;
        for (k = 0; k < 3u; k++) {
            struct se_rx *e = SE_RX(fx->e[k] - 1u);
            if (!(e->fl & SE_FLAT) && !e->kid) { if (ne >= SE_MAXE) return se_bfail(s, 4); e->kid = (u16)++ne; }
        }
    }
    plan = 0;                                                         /* (pages: positions, planes, side pages, the plane-side cache, records) */
    for (x = 0; x < se_bs.nv; x += 1u << SE_VSH) plan += (12u * (se_bs.nv - x < (1u << SE_VSH) ? se_bs.nv - x : 1u << SE_VSH) + 31u) & ~31u;
    for (x = 0; x < ne; x += 1u << SE_ESH) plan += 32u * (ne - x < (1u << SE_ESH) ? ne - x : 1u << SE_ESH) + SE_AUXB + (2u << SE_ESH);
    for (x = 0; x < NS; x += 1u << SE_TSH) plan += (6u * (NS - x < (1u << SE_TSH) ? NS - x : 1u << SE_TSH) + 31u) & ~31u;
    if (se_aused() + plan + ((12u * se_bs.nv + 0xFFFu) & ~0xFFFu) > se_budget()) return se_bfail(s, 5);
    memcpy(s->key, key, 16); s->st = 1; s->cpl = 1; s->hseed = s->H = -1; s->nsurf = NS;
    s->p.ar = 1; s->p.nmax = SE_NBLK; s->p.want = plan;
    if (!se_mkvb(s, se_bs.nv)) return se_bfail(s, 6);
    for (x = 0; x < se_bs.nv; x += 1u << SE_VSH) {
        u32 c = se_bs.nv - x < (1u << SE_VSH) ? se_bs.nv - x : 1u << SE_VSH;
        if (!(s->vpg[x >> SE_VSH] = se_palloc(&s->p, 12u * c))) return se_bfail(s, 6);
        se_cpy32((u32 *)s->vpg[x >> SE_VSH], (const u32 *)se_bs.vpg[x >> SE_VSH], 3u * c);
        se_cpy32((u32 *)s->vb + 3u * x, (const u32 *)se_bs.vpg[x >> SE_VSH], 3u * c);
    }
    s->nv = se_bs.nv;
    for (x = 0; x < ne; x += 1u << SE_ESH)
        if (!(s->epg[x >> SE_ESH] = se_palloc(&s->p, 32u * (ne - x < (1u << SE_ESH) ? ne - x : 1u << SE_ESH))) || !(s->apg[x >> SE_ESH] = se_palloc(&s->p, SE_AUXB)))
            return se_bfail(s, 6);
    for (x = 0; x < se_bx.nr; x++) {
        struct se_rx *e = SE_RX(x);
        struct se_e *q;
        u32 i;
        if (!e->kid) continue;
        i = e->kid - 1u; q = SE_E(s, i);
        se_cp3(q->n1, SE_FX(e->f1)->n); q->d1 = SE_FX(e->f1)->d;
        if (!(e->fl & SE_OPEN)) { se_cp3(q->n2, SE_FX(e->f2)->n); q->d2 = SE_FX(e->f2)->d; }
        *SE_L(s, i) = e->a | (u32)e->b << 16; *SE_F(s, i) = (u8)e->fl;
#ifdef TELEM
        *SE_O(s, i) = e->o1 | (u32)e->o2 << 16;
#endif
    }
    s->ne = ne;
    for (x = 0; x < NS; x += 1u << SE_TSH)
        if (!(s->tpg[x >> SE_TSH] = se_palloc(&s->p, 6u * (NS - x < (1u << SE_TSH) ? NS - x : 1u << SE_TSH)))) return se_bfail(s, 6);
    for (x = 0; x < NS; x++) {
        struct se_fx *fx = se_bx.fpg[x >> 11] ? SE_FX(x) : 0;
        u16 *rec = SE_R(s, x);
        if (!fx || !fx->k) continue;                                  /* (no kept material: {0, 0, 0}, not decided) */
        for (k = 0; k < 3u; k++) rec[k] = fx->k == 2 && SE_RX(fx->e[k] - 1u)->kid ? SE_RX(fx->e[k] - 1u)->kid : 0xFFFFu;
    }
    s->nt = nt; s->nbuilt = nb; s->gen++;
    seam_bst[SB_RAW] = se_bx.nr; seam_bst[SB_FLATD] = se_bx.nr - ne;  /* (raw edges that are not kept: the flat ones) */
    seam_bst[SB_PRETRI] = nt; seam_bst[SB_MATK] = mk; seam_bst[SB_MATX] = mx; seam_bst[SB_BRK] = brk;
    se_bdone();
    se_nser++; seam_bst[SB_SETS]++; seam_bst[SB_PRE]++;
    tus = pf_k();
    x = (se_tsc() - t0) / tus; seam_bst[SB_PREUS] = x; if (x > seam_bst[SB_PREMAX]) seam_bst[SB_PREMAX] = x;
    se_apeak();
    return 1;
}

/* ---- P2b: v4 = format M pages. No GPU calls; one transient 64 KB cached I/O page. -------------------------------
 * File header occupies 4 KB. Each descriptor is an offset / exact byte size, in vpg / epg / apg / tpg order; absent pages have
 * {0,0}. Sections start at 4 KB boundaries, zero padding included in the streamed checksum. Runtime pointers never go to disk.
 * Disk key: checksum + BSP index, not the runtime key's relocatable addresses / map generation. The scenario BSP entry's file
 * offset, size, tag handle and (tag - header) identify the header without its load address (proposal §1.3). Filename keeps v3's
 * <map30>_<8 hex>.sm convention, with the BSP INDEX in place of the header VA. A changed map checksum is stale, replaced in place.
 * AUXB is in the header: probe-enabled and release side pages differ, so a different flavour rebuilds rather than misreads them. */
#define SE_MAGIC      0x314D4553u
#define SE_VER        4u
#define SE_DNP        (SE_NVP + 2u * SE_NEP + 16u)             /* bulk NS <= 65535: <= 16 triangle pages */
#define SE_WCHUNK     0x8000u
struct se_dhdr {
    u32 magic, ver, mapsum, bsp, ident[4], auxb, nv, ne, nf, nt, nb, ns, bytes, sum, hdrsum;
    struct { u32 off, size; } sec[SE_DNP];
};
static struct { void *h; u32 buf, pg, off, sum, ser, gen, cancel; char leaf[FZ_LEAF]; } se_w;
static u32 se_dirty, se_migrated, se_nbad, se_bootnc, se_reload, se_noread;
SE_NI void se_wend(u32 ok);
SE_NI u32 se_dkey(u32 *id, u32 *bsp)
{
    u32 sc = SE_W32(0x39BE5Cu), n, e, T = SE_SBSP, P = SE_BSPHDR;
    *bsp = *(volatile const u16 *)0x1F845Cu;
    if (*bsp >= 0x8000u || !se_readable(sc, 0x5ACu)) return 0;
    n = SE_W32(sc + 0x5A4u); e = SE_W32(sc + 0x5A8u);
    if (n > 0x8000u || *bsp >= n || e > ~0u - 0x20u * *bsp) return 0;
    e += 0x20u * *bsp;
    if (!se_readable(e, 0x20u) || SE_W32(e + 8u) != P || !se_readable(P, 4u) || SE_W32(P) != T) return 0;
    id[0] = SE_W32(e); id[1] = SE_W32(e + 4u); id[2] = SE_W32(e + 0x1Cu); id[3] = T - P;
    return id[1] && id[3] < id[1];
}
SE_NI void se_name(char *leaf, u32 bsp)
{
    u32 i, n = 0;
    for (i = 0; i < 30u && SE_MAPNAME[i]; i++) {
        char c = SE_MAPNAME[i];
        leaf[n++] = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ? c : '_';
    }
    leaf[n++] = '_'; fx_hex((u8 *)leaf + n, bsp); n += 8u;
    leaf[n++] = '.'; leaf[n++] = 's'; leaf[n++] = 'm'; leaf[n] = 0;
}
/* Exact resident page size / pointer slot of section i. Disk tables are checked against these, never trusted as allocations. */
SE_NI u32 se_dsize(const struct se_set *s, u32 i)
{
    u32 n, sh, rb;
    if (i < SE_NVP) { n = s->nv; sh = SE_VSH; rb = 12u; }
    else if ((i -= SE_NVP) < SE_NEP) { n = s->ne; sh = SE_ESH; rb = 32u; }
    else if ((i -= SE_NEP) < SE_NEP) return (i << SE_ESH) < s->ne ? SE_AUXB : 0u;
    else { i -= SE_NEP; n = s->nsurf; sh = SE_TSH; rb = 6u; }
    if ((i << sh) >= n) return 0;
    n -= i << sh; if (n > (1u << sh)) n = 1u << sh;
    return (rb * n + 31u) & ~31u;
}
SE_NI u32 *se_dptr(struct se_set *s, u32 i)
{
    if (i < SE_NVP) return s->vpg + i;
    if ((i -= SE_NVP) < SE_NEP) return s->epg + i;
    if ((i -= SE_NEP) < SE_NEP) return s->apg + i;
    return s->tpg + i - SE_NEP;
}
/* v3 checksum, streamed over words (all sections / chunks are word aligned). */
SE_NI u32 se_sum(u32 sum, const u32 *p, u32 n)
{
    for (n >>= 2; n--; p++) sum = (sum << 5 | sum >> 27) ^ *p;
    return sum;
}
#if defined(TELEM) || defined(PLAYTEST)
/* the line colour of the draws that follow (the debug mask PS, stage 0's c0 = col; 1 = the normal SEAM line PS). Shared by
 * the GEAA debug colours (seam_model.c SDB_*). sc_lcol: the colour now (0 = unknown: reset per frame by sem_draw).
 * (#1093 Phase 2: kept from the removed seam_ctr.c; 0 B in release.) */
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
#include "seam_model.c"                 /* CPU tables, per-draw node copies, P1 rigid lines */
#ifdef DETCTR
#ifdef DETCTR
#include "seam_p2.c"                   /* item 3: the P2 probe (GPU per-edge test: vertex cost, VB memory, submit CPU) */
#endif
#endif

/* Once per boot, delete v3 only: a blanket .sm wipe on each boot would also discard every useful v4 revisit. */
SE_NI void se_migrate(void)
{
    u32 i = 0, hd[2]; void *h;
    if (se_migrated || !fz_init()) return;
    se_migrated = 1;
    while (i < fz_n && !fx_corrupt) {
        u32 k, bad = 0;
        if (fz_sfx(fz_tab[i].name, fx_len(fz_tab[i].name), ".smm")) { i++; continue; }      /* (a model cache: there never was a v3) */
        k = fz_dirp(fz_tab[i].name);
        if (fx_open(fx_pb, k, &h, 0x80100000u, 1, 0x60, 0x80) >= 0) {
            bad = fx_io(h, 0, hd, 8, 0) && hd[0] == SE_MAGIC && hd[1] == 3u;
            fx_close(h);
        }
        if (bad && !fx_corrupt) { fz_rbad(fz_tab[i].name); seam_bst[SB_CV3]++; }
        else i++;
    }
}
SE_NI u32 se_cmiss(u32 why) { seam_bst[SB_CMISS]++; seam_bst[why]++; return 0; }
/* Failed reads leave s EMPTY, including on a late checksum failure. No fence is needed for memory never drawn. */
SE_NI u32 se_cload(struct se_set *s, const u32 *key)
{
    u32 id[4], bsp, buf = 0, why = SB_CIO, zwhy, i, n, pad, sum = 0, plan = 0, at = 0x1000u, t0 = se_tsc(), bad = 0;
    char leaf[FZ_LEAF]; void *h = 0; struct se_dhdr *d;
    if (fz_busy()) return se_cmiss(SB_CBUSY);
    if (fx_corrupt || (fz_state & FZ_OFF) || se_bootnc || (SE_FLAGS & 1u)) return se_cmiss(SB_COFF);
    if (se_w.h) se_wend(0);                                    /* retirement cancelled it: only ONE 64 KB I/O allocation */
    se_migrate();
    if (fx_corrupt || (fz_state & FZ_OFF)) return se_cmiss(SB_COFF);
    if (!se_dkey(id, &bsp)) return se_cmiss(SB_CKEY);
    se_name(leaf, bsp);
    if (!(h = fz_ropen(leaf, &zwhy))) return se_cmiss(fx_corrupt || (fz_state & FZ_OFF) ? SB_COFF : SB_CMISSING);
    if (!(buf = se_scratch_acquire(0x10000u))) { why = SB_CMEM; goto out; }
    d = (struct se_dhdr *)buf;
    if (!fx_io(h, 0, d, 0x1000u, 0)) { bad = 1; goto out; }
    seam_bst[SB_CRBYTES] += 0x1000u;
    bad = 1; why = SB_CHEAD;
    if (d->magic != SE_MAGIC) goto out;
    why = SB_CSTALE;
    if (d->ver != SE_VER || d->auxb != SE_AUXB) goto out;
    why = SB_CKEY;
    if (d->mapsum != key[2] || d->bsp != bsp || se_ne32(d->ident, id, 4)) goto out;
    why = SB_CHEAD;
    n = d->hdrsum; d->hdrsum = 0;
    if (n != se_sum(0, (u32 *)d, 0x1000u)) goto out;
    if (d->nv > SE_MAXV || d->ne > SE_MAXE || d->ns > 0xFFFFu || d->nf > d->nb || d->nt > d->nf || d->nb > d->ns) goto out;
    memset(s, 0, sizeof *s); s->nv = d->nv; s->ne = d->ne; s->nsurf = d->ns;
    for (i = 0; i < SE_DNP; i++) {
        n = se_dsize(s, i);
        if (d->sec[i].size != n || d->sec[i].off != (n ? at : 0u)) goto out;
        plan += n; at += (n + 0xFFFu) & ~0xFFFu;
    }
    if (d->bytes != at || at > FZ_SMCAP) goto out;
    /* Include the plane-side cache allowance, exactly as se_bulk (allocated lazily from this planned pool). */
    plan += ((s->ne + 1023u) >> 10) * (2u << SE_ESH);
    bad = 0; why = SB_CBUD;
    if (se_aused() + plan + ((12u * s->nv + 0xFFFu) & ~0xFFFu) > se_budget()) goto out;
    s->p.ar = 1; s->p.nmax = SE_NBLK; s->p.want = plan; s->st = 1;
    why = SB_CMEM;
    if (!se_mkvb(s, s->nv)) goto out;
    for (i = 0; i < SE_DNP; i++) {
        u32 va;
        n = d->sec[i].size; if (!n) continue;
        if (!(va = *se_dptr(s, i) = se_palloc(&s->p, n))) goto out;
        why = SB_CIO; bad = 1;
        if (fx_corrupt || !fx_io(h, 0, (void *)(buf + 0x1000u), n, 0)) goto out;
        seam_bst[SB_CRBYTES] += n;
        sum = se_sum(sum, (u32 *)(buf + 0x1000u), n);
        se_cpy32((u32 *)va, (const u32 *)(buf + 0x1000u), n >> 2);
        if (i < SE_NVP) se_cpy32((u32 *)(s->vb + (i << SE_VSH) * 12u), (const u32 *)va, (i + 1u == SE_NVP || s->nv - (i << SE_VSH) < (1u << SE_VSH) ? s->nv - (i << SE_VSH) : 1u << SE_VSH) * 3u);
        pad = (0u - n) & 0xFFFu;
        if (pad) {
            if (!fx_io(h, 0, (void *)(buf + 0x1000u), pad, 0)) goto out;
            seam_bst[SB_CRBYTES] += pad; sum = se_sum(sum, (u32 *)(buf + 0x1000u), pad);
        }
        why = SB_CMEM; bad = 0;
    }
    bad = 1; why = SB_CSUM;
    if (sum != d->sum) goto out;
    /* Do not let even a checksummed malformed record index outside the memo / side pages in the gather. */
    why = SB_CHEAD;
    for (i = 0; i < s->ne; i++) {
        u32 ab = *SE_L(s, i);
        if ((ab & 0xFFFFu) >= s->nv || (ab >> 16) >= s->nv) goto out;
#ifdef TELEM
        ab = *SE_O(s, i);
        if ((ab & 0xFFFFu) >= s->nv || (ab >> 16) >= s->nv) goto out;
#endif
    }
    for (i = 0; i < s->nsurf; i++) {
        u16 *r = SE_R(s, i); u32 k;
        for (k = 0; k < 3u; k++) if (r[k] && r[k] != 0xFFFFu && r[k] > s->ne) goto out;
        if ((!r[0] || !r[1] || !r[2]) && (r[0] || r[1] || r[2])) goto out;
    }
    memcpy(s->key, key, 16); s->nf = d->nf; s->nt = d->nt; s->nbuilt = d->nb;
    s->cpl = 1; s->H = s->hseed = -1; s->gen = 1; se_nser++; se_dirty = 0;
    seam_bst[SB_SETS]++; seam_bst[SB_CHIT]++; why = 0;
out:
    if (h) fx_close(h);
    if (buf) se_scratch_release();
    if (why) {
        if (s->st) se_free(s); else memset(s, 0, sizeof *s);
        if (bad && !fx_corrupt) {
            fz_rbad(leaf); seam_bst[SB_CDEL]++;
            if (why != SB_CKEY && why != SB_CSTALE) {
                seam_bst[SB_CVERIFY]++;
                if (++se_nbad >= 2u) { fz_wipe(); seam_bst[SB_CWIPE]++; se_bootnc = 1; }
            }
        }
        se_cmiss(why);
    }
    seam_bst[SB_CRUS] += (se_tsc() - t0) / pf_k();
    return !why;
}
SE_NI void se_wend(u32 ok)
{
    struct se_dhdr *d = (struct se_dhdr *)se_w.buf;
    if (fz_wend(se_w.h, se_w.leaf, ok, d->bytes)) seam_bst[SB_CWOK]++;
    else seam_bst[SB_CWFAIL]++;
    se_mm_free(se_w.buf); memset(&se_w, 0, sizeof se_w);
}
/* Called once by seam_post, outside gather / select and the sweep's budget. At most 32 KB of payload per call, one file in flight.
 * Retirement cancels by serial; cleanup waits for usable Z: (no precache / off / corrupt flag). No retired source pages are kept. */
SE_NI void se_wstep(void)
{
    struct se_dhdr *d; struct se_set *s = &se_cur;
    u32 t0, i, n, left = SE_WCHUNK, pad, why, at[2] = { 0, 0 };
    if (fz_busy() || fx_corrupt || (fz_state & FZ_OFF)) return;
    if (se_w.h && (se_w.cancel || se_w.ser != se_nser || se_w.gen != s->gen || !s->st)) {
        if (!se_w.cancel && se_w.ser == se_nser && s->st) se_dirty = 1;  /* H voting invalidated this snapshot: retry it */
        se_wend(0); return;
    }
    if (!se_w.h && (!se_dirty || !s->cpl || fx_corrupt || se_bootnc || (SE_FLAGS & 2u))) return;
    t0 = se_tsc();
    if (!se_w.h) {
        se_dirty = 0;
        if (!(se_w.buf = se_mm_alloc(0x10000u, 4u))) { seam_bst[SB_CWFAIL]++; return; }
        se_zero32((u32 *)se_w.buf, 0x4000u); d = (struct se_dhdr *)se_w.buf;
        if (!se_dkey(d->ident, &d->bsp)) { se_mm_free(se_w.buf); se_w.buf = 0; return; }
        se_name(se_w.leaf, d->bsp);
        d->magic = SE_MAGIC; d->ver = SE_VER; d->mapsum = s->key[2]; d->auxb = SE_AUXB;
        d->nv = s->nv; d->ne = s->ne; d->nf = s->nf; d->nt = s->nt; d->nb = s->nbuilt; d->ns = s->nsurf;
        d->bytes = 0x1000u;
        for (i = 0; i < SE_DNP; i++) {
            if (!(n = se_dsize(s, i))) continue;
            d->sec[i].off = d->bytes; d->sec[i].size = n; d->bytes += (n + 0xFFFu) & ~0xFFFu;
        }
        se_w.h = fz_wbegin(se_w.leaf, d->bytes, &why);
        if (!se_w.h) { se_mm_free(se_w.buf); se_w.buf = 0; seam_bst[SB_CWFAIL]++; goto out; }
        se_w.ser = se_nser; se_w.gen = s->gen;
        if (!fx_io(se_w.h, 1, d, 0x1000u, 0)) { se_wend(0); goto out; }
        seam_bst[SB_CWBYTES] += 0x1000u;
        goto out;
    }
    if (fx_corrupt) { se_wend(0); goto out; }
    d = (struct se_dhdr *)se_w.buf;
    while (left && se_w.pg < SE_DNP) {
        u32 size = d->sec[se_w.pg].size;
        if (!size) { se_w.pg++; continue; }
        pad = (size + 0xFFFu) & ~0xFFFu;
        n = pad - se_w.off; if (n > left) n = left;
        se_zero32((u32 *)(se_w.buf + 0x1000u), n >> 2);
        i = se_w.off < size ? size - se_w.off : 0; if (i > n) i = n;
        if (i) se_cpy32((u32 *)(se_w.buf + 0x1000u), (const u32 *)(*se_dptr(s, se_w.pg) + se_w.off), i >> 2);
        if (!fx_io(se_w.h, 1, (void *)(se_w.buf + 0x1000u), n, 0)) { se_wend(0); goto out; }
        seam_bst[SB_CWBYTES] += n; se_w.sum = se_sum(se_w.sum, (u32 *)(se_w.buf + 0x1000u), n);
        se_w.off += n; left -= n;
        if (se_w.off == pad) { se_w.pg++; se_w.off = 0; }
    }
    if (se_w.pg == SE_DNP) {
        d->sum = se_w.sum; d->hdrsum = se_sum(0, (const u32 *)d, 0x1000u);
        i = fx_io(se_w.h, 1, d, 0x1000u, at);
        if (i) seam_bst[SB_CWBYTES] += 0x1000u;
        se_wend(i);
    }
out:
    seam_bst[SB_CWUS] += (se_tsc() - t0) / pf_k();
}

/* P2a: H1 and H2 use the same key and retirement. CPU only here: se_bulk fills our WC VB by memcpy,
 * without D3D / push-buffer calls. A drawn set stays in se_old; only seam_post may arm / poll its fence. */
SE_AI void se_key(u32 *key)
{
    key[0] = SE_BSPHDR; key[1] = DYN_IB; key[2] = SE_MAPSUM; key[3] = pbc_mapgen;
}
SE_AI u32 se_same(const struct se_set *s, const u32 *key)
{
    return s->st && s->key[0] == key[0] && s->key[1] == key[1] && s->key[2] == key[2] && s->key[3] == key[3];
}
SE_NI u32 se_retire(struct se_set *s)
{
    if (!s->st) return 1;
    if (s->drawn && se_old.st) return 0;
    if (s == &se_cur) { se_dirty = 0; if (se_w.h) se_w.cancel = 1; }
    if (!s->drawn) { se_free(s); seam_bst[SB_RETIRED]++; return 1; }
    if (se_old.st) return 0;                                         /* a second drawn set cannot displace a pending old one */
    se_old = *s; memset(s, 0, sizeof *s); seam_bst[SB_RETIRED]++;
    se_fdrawn = 1;
    return 1;
}
void seam_bsp_loaded(void)
{
    u32 key[4], why = 0, us, t0, built = 0;
    seam_bst[SB_HK]++;
    if (sem_any() && (sem_gen != pbc_mapgen || sem_sum != SE_MAPSUM)) sem_reset();
    se_key(key);
    if (se_same(&se_cur, key)) { seam_bst[SB_HKSAME]++; return; }
    t0 = se_tsc();
    if (se_stop && (se_leaks >= SE_LEAKMAX || se_stopgen == pbc_mapgen)) why = 9;
    else if (!SE_PRE) why = 10;
    else if (!key[0] || !key[1]) why = 11;
    else if (!se_retire(&se_cur)) why = 8;
    else if (!se_cload(&se_cur, key)) {
        if (!se_bulk(&se_cur, key)) why = seam_bst[SB_PREWHY];
        else { built = 1; se_dirty = 1; }
    }
    if (why) { seam_bst[SB_HKFAIL]++; seam_bst[SB_HKWHY] = why; return; }
    seam_part = 0; se_lneed = 1;
    seam_bst[SB_HKBUILD] += built;
    us = (se_tsc() - t0) / pf_k(); seam_bst[SB_HKUS] = us;
    if (us > seam_bst[SB_HKMAX]) seam_bst[SB_HKMAX] = us;
}

/* D7: walk the static BSP after visible-first, through the SAME incremental se_tri entry. The cursor survives frames; it never
 * touches a complete set. Finishing also replaces flat references, then frees the incremental hashes. Already queued draws only
 * read the append-only VB. Keep a quarter slice for the last triangle / page allocation (no clock cap in se_tri itself). */
static struct { u32 ser, phase, T, ns, sb, nl, L, l, m, nm, M, S, end; struct se_mat mt; } se_sw;
SE_NI void se_swstep(struct se_set *s, const struct se_fr *f)
{
    u32 t0, lim, tus, us;
    if (s->cpl || s->full || !SE_SWUS || !SE_SBSP) return;
    tus = pf_k(); lim = SE_SWUS * tus; t0 = se_tsc();
    if (se_sw.ser != se_nser) { memset(&se_sw, 0, sizeof se_sw); se_sw.ser = se_nser; }
    if (se_sw.phase == 3u) return;                                /* malformed BSP: wait for a new key */
    seam_bst[SB_SWFR]++;
    if (!se_sw.phase) {
        u32 T = SE_SBSP;
        if (!se_readable(T, 0x10Cu)) goto bad;
        se_sw.T = T; se_sw.ns = SE_W32(T + 0xF8u); se_sw.sb = SE_W32(T + 0xFCu);
        se_sw.nl = SE_W32(T + 0x104u); se_sw.L = SE_W32(T + 0x108u);
        if (se_sw.ns > 0xFFFFu || se_sw.nl > 0x7FFFu) goto bad;
        se_sw.phase = 1;
    }
    while (se_tsc() - t0 < lim - lim / 4u) {
        u32 S, pg, i;
        u16 *rec;
        if (se_sw.phase == 2u) {
            if (se_sw.S == se_sw.ns) {
                if (s->vh) se_mm_free(s->vh);
                s->vh = s->eh = s->flat = 0; s->nsurf = se_sw.ns; s->cpl = 1; s->gen++;
                seam_part = 0; seam_bst[SB_SWDONE]++; break;
            }
            S = se_sw.S++;
            if (!s->tpg[S >> SE_TSH]) continue;
            rec = SE_R(s, S);
            for (i = 0; i < 3u; i++) if (rec[i] && rec[i] != 0xFFFFu && (*SE_F(s, rec[i] - 1u) & SE_FLAT)) rec[i] = 0xFFFFu;
            s->gen++;
            continue;
        }
        if (se_sw.S < se_sw.end) {
            struct range g;
            S = se_sw.S;
            if (!s->tpg[S >> SE_TSH] && !(s->tpg[S >> SE_TSH] = se_palloc(&s->p, 6u << SE_TSH))) { s->full = 1; break; }
            pg = s->tpg[S >> SE_TSH]; rec = (u16 *)pg + 3u * (S & 4095u);
            if (!rec[0]) {
                if (se_sw.sb > ~0u - 6u * S || !se_readable(se_sw.sb + 6u * S, 6u)) goto bad;
                memset(&g, 0, sizeof g); g.vb = (const u8 *)se_sw.mt.vb; g.stride = se_sw.mt.stride; g.vcount = se_sw.mt.vcount;
                if (!se_tri(s, f, &g, (const u16 *)(se_sw.sb + 6u * S), rec)) { s->full = 1; break; }
            }
            se_sw.S++; continue;
        }
        if (se_sw.m < se_sw.nm) {
            u32 M;
            if (se_sw.M > ~0u - 0x100u * se_sw.m) goto bad;
            M = se_sw.M + 0x100u * se_sw.m++;
            if (!se_readable(M, 0x100u)) goto bad;
            if (!se_mat(M, &se_sw.mt)) continue;
            if (se_sw.mt.s0 > se_sw.ns || se_sw.mt.n > se_sw.ns - se_sw.mt.s0) goto bad;
            se_sw.S = se_sw.mt.s0; se_sw.end = se_sw.S + se_sw.mt.n; continue;
        }
        if (se_sw.l < se_sw.nl) {
            u32 L;
            if (se_sw.L > ~0u - 0x20u * se_sw.l) goto bad;
            L = se_sw.L + 0x20u * se_sw.l++;
            if (!se_readable(L, 0x20u)) goto bad;
            se_sw.nm = SE_W32(L + 0x14u); se_sw.M = SE_W32(L + 0x18u); se_sw.m = 0;
            if (se_sw.nm > 0x8000u) goto bad;
            continue;
        }
        se_sw.phase = 2; se_sw.S = 0;
    }
    goto out;
bad:
    se_sw.phase = 3;
out:
    us = (se_tsc() - t0) / tus; seam_bst[SB_SWUS] += us;
    if (us > seam_bst[SB_SWMAX]) seam_bst[SB_SWMAX] = us;
}

SE_NI float se_nsq(const float *r) { return se_dot3(r, r); }   /* (out of line: two inline dot3s cost more here than the two per-key ones they replace) */
/* ---- the hooks ---------------------------------------------------------------------------------------------------------------- */
/* occ_restore_win (occ_collect's first call at the window hook occ_fhook, every rendered window, BEFORE the culler's own gates: a BSP-less shot
 * (0x2D2B80 = 0, #305) never reaches occ_frame): window 0 outside the mirror pass: Halo's window-begin rows (mirror). Not for a mirrored camera (the culler's
 * occ_active.pre skipped those windows, so did SEAM). */
static u8 se_off_cool;
static u8 se_mm_paused;     /* #1380: 1 = emergency-out active (GEAA shed to 0 B floor under RAM pressure/thrash) */
static u8 se_thrash_fr;     /* consecutive frames hitting forced shrink or PQ_SEAM rebuild thrash */
static u8 se_clear_fr;      /* consecutive pressure-free frames before resuming GEAA */
static u8 se_leak_fr;       /* #1485 leaky decay: clean frames since the last se_thrash_fr increment/decay */
#define SE_LEAK_WIN   16u   /* #1485: se_thrash_fr decays by 1 every this many clean frames (alternating-frame shrink no longer resets it) */
#define SE_CALM_FR    120u  /* #1485: ~2 s of pressure-free frames before leaving the 0 B pause (avoids a 0.5 s pause/rebuild sawtooth) */

/* #1380 Wave B2: complete GPU-idle teardown across map loads (mem_map_end) and live GEAA OFF -> 0 B resident. */
void seam_mm_map_end(void)
{
    u32 i;
    if (se_w.h) se_wend(0);
    se_model_release_all();
    /* Clear any st==1 in-flight async .smm reads (st==2 already cleared by sem_reset above) with bounded poll. */
    for (i = 0u; i < 65536u && sem_abusy(); i++) sem_apoll();
    if (sem_abuf && !sem_abusy()) { se_mm_free(sem_abuf); sem_abuf = 0u; }
    if (se_cur.st) se_free(&se_cur);
    if (se_old.st) se_free(&se_old);
    if (se_glob) { se_mm_free(se_glob); se_glob = 0u; se_rok = 0u; }
    if (se_mlut) { se_mm_free(se_mlut); se_mlut = 0u; }
    if (se_crb) { se_mm_free(se_crb); se_crb = 0u; se_crbad = 0u; }
    se_scratch_release();
    se_fdrawn = 0u; se_fen = 0u; se_fwt = 0u;
    se_mm_paused = 0u; se_thrash_fr = 0u; se_clear_fr = 0u; se_leak_fr = 0u;
    for (i = 0u; i < SE_CLN; i++) { se_cfe[i] = 0u; se_cfa[i] = 0u; }
}

/* Called every Present from mem_frame_tick() (integer-only; runs even when 40_gpu_timing skips seam_frame_begin). */
__attribute__((target("no-sse,no-mmx"), noinline, optimize("Os"))) void seam_mm_idle_tick(void)
{
    if (g_seam_on) { se_off_cool = 0u; return; }
    if ((seam_mm_bytes[0] | seam_mm_bytes[1]) && ++se_off_cool >= 4u) {
        se_off_cool = 0u;
        seam_mm_map_end();
    }
}

void seam_frame_begin(void)
{
    u32 pr;
    if (!g_seam_on) return;
    if (se_mm_paused) {
        if (mem_pressure_active()) { se_clear_fr = 0u; return; }
        if (++se_clear_fr < SE_CALM_FR) return;
        se_mm_paused = 0u; se_thrash_fr = 0u; se_clear_fr = 0u; se_leak_fr = 0u;
    }
    pr = se_mm_poll_extents();
    if (pr & 2u) {
        if (sem_tblk > 0u) sem_trim();
        /* Zero client veto: if any extent still cannot shrink in-place, release all GEAA extents to 0 B floor and pause. */
        seam_mm_map_end();
        se_mm_paused = 1u;
        se_clear_fr = 0u;
        return;
    }
    if (pr & 1u) {
        if (sem_tblk > sem_pcap()) sem_trim();
        if (++se_thrash_fr >= 2u || (pf_us[PQ_SEAM] && pf_us[PQ_FRAME_CPU] && (pf_us[PQ_SEAM] << 1) > pf_us[PQ_FRAME_CPU])) {
            seam_mm_map_end();
            se_mm_paused = 1u;
            se_clear_fr = 0u;
            return;
        }
        se_leak_fr = 0u;
    } else {
        /* #1485: SEM_PSMALL/pool-cap thrash has no extent shrink (pr == 0): count sem_trim() evictions (table bytes actually freed) as thrash events. */
        if (sem_tblk > sem_pcap()) {
            u32 tb = sem_tblk;
            sem_trim();
            if (sem_tblk < tb && ++se_thrash_fr >= 2u) {
                seam_mm_map_end();
                se_mm_paused = 1u;
                se_clear_fr = 0u;
                return;
            }
            if (sem_tblk < tb) se_leak_fr = 0u;
        }
        /* leaky decay (not a hard reset): moderate pressure shrinking every 2nd/3rd frame keeps accumulating */
        if (se_thrash_fr && ++se_leak_fr >= SE_LEAK_WIN) { se_thrash_fr--; se_leak_fr = 0u; }
    }
    CV_SCOPE(CV_OUT); /* GEAA's window snapshot is not culler CPU */
    if (TF_WINP[0] != 0 || TF_WINP[1] != 0 || *(volatile const u8 *)0x2FC6ECu) return;   /* (0x2FC6EC = CAM_MIRROR) */
    se_srcmask = 15u;
#ifdef TELEM
    if (seam_drop & 255u) {                                           /* the forced-drop canary (see seam_drop) */
        u32 dm = (seam_drop >> 8 & 15u) ? (seam_drop >> 8 & 15u) : 1u, ds = (seam_drop >> 12 & 15u) ? (seam_drop >> 12 & 15u) : 15u;
        if (occ_frame_no % (seam_drop & 255u) < dm) { se_srcmask &= ~ds; seam_dropc++; }
    }
#endif
    se_model_begin();
    memcpy(se_rows, g_vsm_win, sizeof se_rows); memcpy(se_cam, CAM_POS, 12); se_snapf = occ_frame_no + 1u;
    se_nw[0] = se_nsq(se_rows[0]); se_nw[1] = se_nsq(se_rows[3]);   /* (the window's constants |row0|^2, |row3|^2: once, not per object key) */
}

#ifdef TELEM
#ifdef DETCTR
extern u32 gpass_on;                      /* gpu_pass.c: runs gspan_frame after every Present while on */
#endif
extern u32 burst_span, burst_hook;       /* burst.c : while a frame burst captures / its hook is on (SEAM draws, no spans) */
#endif
/* asm gm_post (.after) while g_seam_on: W, H = g_res_W / g_res_H, gcal = g_gcal, vis = an overlay is on screen (the stats' ms readout) */
void seam_post(u32 W, u32 H, u32 gcal, u32 vis)
{
    struct se_fr f;
    struct se_set *s = &se_cur;
    u32 rt, row, code, rw, rh, pitch, i, need, key[4], hvs, d470, d474, probe = 0, sweep = 0, reuse = 0, fr;
    const u32 *h;
    float c[4], ex = 0.0f, ez = 0.0f, d33;
#ifdef TELEM
    CV_SCOPE(CV_OUT);
    u32 cc0 = cull_time[0], cw0 = cull_time[1];
    u32 t0 = rt_tsc(), w0 = gpu_wait_clock(), t1, w1, t2 = 0, t3 = 0, t4 = 0, w2 = 0, w3 = 0, w4 = 0, cmd = seam_cmd;
#endif
    u32 ovl = vis, sp = 0, bsp_lines = 0;   /* (the stats' CPU ms is pf's: the frame close books pf_us[PQ_SEAM] when pf_seam_ovl is set at the tail; no second clock here, #341) */
    if (se_mm_paused) return;
    if (g_seam_on) seam_mm_frame_touch();
    se_vis = vis; se_ovl = ovl;
    if (TF_WINP[0] != 0 || TF_WINP[1] != 0) { se_inc(&seam_st[SM_SKWIN]); return; }
    if (se_stop) {                                                    /* (a set leaked; for this map, or the boot at the cap) */
        if (se_leaks >= SE_LEAKMAX || se_stopgen == pbc_mapgen) { se_inc(&seam_st[SM_SKLEAK]); return; }
        se_stop = 0;
    }
#ifdef TELEM
#ifdef DETCTR
    if (gpass_on) { se_inc(&seam_st[SM_SKBUSY]); return; }
#endif
    se_bown = burst_span | burst_hook;                                /* SEAM draws under a burst; the burst owns the spans */
#endif
    if (TF_PLAYERS && *(volatile const s16 *)(TF_PLAYERS + 0x24u) >= 2) { se_inc(&seam_st[SM_SKSPLIT]); return; }
    if (TF_MSTYPE & 0x3000u) { se_inc(&seam_st[SM_SKMSAA]); return; }
    rt = GC_D(0x40C);
    row = !rt ? 0u : rt == TF_BB ? 1u : rt == TF_TEMP ? 2u : 0u;
    h = (const u32 *)rt;
    if (!row || !h[4]) { se_inc(&seam_st[SM_SKBIND]); return; }
    code = (h[3] >> 8) & 0xFFu;
    if (code != GS_LIN_A8R8G8B8 && code != GS_LIN_X8R8G8B8) { se_inc(&seam_st[SM_SKBIND]); return; }
    rw = (h[4] & 0xFFFu) + 1u; rh = ((h[4] >> 12) & 0xFFFu) + 1u; pitch = ((h[4] >> 24) + 1u) * 64u;
    if (!W || W > rw) W = rw;
    if (!H || H > rh) H = rh;
    if (W > 1920u || H > 1088u || W < 64u || H < 64u) { se_inc(&seam_st[SM_SKBIND]); return; }   /* #1189: 1080i enabled (1920x1088, pitch 0x2800) */
    {   /* Halo's own depth, whatever the output mode (480P 640x480 / pitch 0xA00, 720P / 480P WIDE / DYN 1280x720 / 0x1400):
         * dev+0x219C, D24S8, the colour target's pitch (same pixel addressing), covering the colour surface's Size (the NV2A clip
         * of our draws) */
        u32 z = GC_D(0x410), zw, zhh;
        const u32 *zh = (const u32 *)z;
        if (z != SE_ZDEV || !zh[4] || (((zh[3] >> 8) & 0xFFu) != GS_LIN_D24S8 && ((zh[3] >> 8) & 0xFFu) != 0x2Fu)) { se_inc(&seam_st[SM_SKDEPTH]); return; }
        zw = (zh[4] & 0xFFFu) + 1u; zhh = ((zh[4] >> 12) & 0xFFFu) + 1u;
        if (((zh[4] >> 24) + 1u) * 64u != pitch || zw < rw || zhh < rh) { se_inc(&seam_st[SM_SKDEPTH]); return; }
        f.z = z;
    }
    if (se_snapf != occ_frame_no + 1u) { se_inc(&seam_st[SM_SKNOSNAP]); return; }   /* this frame's window snapshot (occ_restore_win) */
    if ((SE_SRC & 1u) && !occ_valid) {                                /* the BSP source needs the culler's walk of this window (occ_valid); a BSP-less shot has none: */
        se_srcmask &= ~1u;                                            /* this frame without it (the model sources need no walk; seam_frame_begin sets the mask again next window, #305) */
        if (!SE_SRC) { se_inc(&seam_st[SM_SKNOSNAP]); return; }
    }
    if (!gsurf_view(&se_sc, (const struct gsurf *)rt, GS_TEXTURE, GS_LIN_A8R8G8B8, W, H, pitch)) { se_inc(&seam_st[SM_SKBIND]); return; }
    /* Halo's rows: the far frustum corners must land on the NDC corners at depth 1 (catches zero / stale / depth-hack rows) */
    memcpy(f.R, se_rows, sizeof f.R); memcpy(f.cam, se_cam, 12);
    d33 = se_dot3(f.R[3], f.R[3]);
    f.a = d33 > 1e-20f ? se_dot3(f.R[2], f.R[3]) / d33 : 0.0f; f.b = f.R[2][3] - f.a * f.R[3][3];
    for (i = 0; i < 4u; i++) {
        se_xf(f.R, FR_VERTS + 3 * i, c);
        if (c[3] > 0.0f) { ex = maxf(ex, maxf(fabsf_(fabsf_(c[0] / c[3]) - 1.0f), fabsf_(fabsf_(c[1] / c[3]) - 1.0f))); ez = maxf(ez, fabsf_(c[2] / c[3] - 1.0f)); }
        else ex = ez = 99.0f;
    }
    if (SE_COUNT) { DET_SCOPE(); seam_fv[0] = se_u(ex); seam_fv[1] = se_u(ez); seam_fv[2] = se_u(f.a); seam_fv[3] = se_u(f.b); memcpy(&seam_fv[4], se_rows, sizeof f.R); }
    if (!(ex < 0.01f && ez < 0.01f)) { se_inc(&seam_st[SM_SKMAT]); return; }
    {   /* the GPU gets row2.w pulled by k <= kmax, z' = z + b k / (1 - k) (b < 0): an end needs z >= zlo for z' >= 0 */
        float km = SE_KOV ? se_f(SE_KOV) : SE_K3 > se_k[2] ? SE_K3 : se_k[2];   /* (the largest class pull) */
        f.zlo = km > 0.0f && km < 0.5f ? -f.b * km / (1.0f - km) : 0.0f;
        if (!(f.zlo > 0.0f)) f.zlo = 0.0f;
    }
    f.rt = rt; f.W = W; f.H = H;                                      /* (the screen rows: select's axis and the probe use them) */
    for (i = 0; i < 6u; i++) f.vp[i] = GC_D(0xB00 + 4 * i);
    f.sx = 0.5f * (float)f.vp[2]; f.sy = 0.5f * (float)f.vp[3];
    f.ox = (float)f.vp[0] + f.sx + SE_PC + se_f(SE_PX); f.oy = (float)f.vp[1] + f.sy + SE_PC + se_f(SE_PY);
    se_frnorms(&f);                                                   /* the sphere cull's plane norms, once per frame */
    if (!se_vsinit()) { se_inc(&seam_st[SM_SKVS]); return; }
    if (!se_ginit() || !se_lutok()) { se_inc(&seam_st[se_mlut ? SM_SKWAIT : SM_SKNOMEM]); return; }
    se_fs++; if (!(se_fs & 0xFFFFFFu)) se_fs++;                       /* (stamp 0 = never seen) */
    se_inc(&seam_st[SM_FRAMES]);
    /* the set: a dying one is freed behind the fence first (nothing drawn meanwhile); then the key decides */
    if (se_old.st) {
        if (!(fr = se_fence())) { se_inc(&seam_st[SM_SKWAIT]); return; }
        if (fr == 2) {                                                /* never confirmed: LEAKED, never freed ; SEAM stops (F5) */
            se_aleak += se_old.p.bytes + se_old.vbb;
            memset(&se_old, 0, sizeof se_old); seam_bst[SB_FTO]++;
            se_apeak();
            se_leaks++; se_stop = 1; se_stopgen = pbc_mapgen;
            se_inc(&seam_st[SM_SKLEAK]); return;
        }
        se_free(&se_old);
    }
    if (!(SE_SRC & 1u)) goto rigid_only;
    se_key(key);
#ifdef TELEM
    if (cmd & 0x21u) {                                                /* rebuild bypasses disk; reload re-enters H1 after retirement */
        seam_cmd &= ~0x21u;
        se_reload = (cmd & 32u) && !(cmd & 1u); se_noread = !!(cmd & 1u);
        if (s->st) key[0] ^= 1u;                                      /* (forces the retire below) */
    }
#endif
    if (s->st && !se_same(s, key)) {
#ifdef TELEM
        key[0] = SE_BSPHDR;
#endif
        se_retire(s);
        if (se_old.st) { se_inc(&seam_st[SM_SKWAIT]); return; }                  /* (the fence is pushed next frame, nothing drawn) */
    }
    if (!key[0] || !key[1]) { se_inc(&seam_st[SM_SKEMPTY]); return; }
    if (!s->st && se_reload) { seam_bsp_loaded(); se_reload = 0; }
    if (!s->st) {                                                     /* P1: the whole BSP now (no cap, D2); else incremental */
        u32 ok = SE_PRE && !se_noread && se_cload(s, key);
        if (!ok && SE_PRE && se_bulk(s, key)) { ok = 1; se_dirty = 1; }
        se_noread = 0;
        if (!ok && !se_create(s, key)) { seam_part = 1; se_inc(&seam_st[SM_SKNOMEM]); return; }
        seam_part = (u8)!s->cpl;
        se_lneed = 1;
    }
    if (se_w.h || se_dirty) se_wstep();
    /* gather + select (the 2-frame reuse, telem poke: the same rows bit for bit, the same ranges, nothing built: last frame's lists) */
#ifdef TELEM
    t2 = rt_tsc(); w2 = gpu_wait_clock();
#endif
#ifdef DETCTR
    probe = (cmd & 2u) && !se_prw && !se_sww; sweep = (cmd & 4u) && !se_prw && !se_sww;
#endif
    if (SE_REUSE && !probe && !sweep) reuse = se_rsame(s, &f);
    if (!reuse || (s->cpl && s->nvote < SE_HVN)) {                  /* confirm H even while the draw lists can be reused */
        u32 b0 = s->nbuilt, gen = s->gen;
        need = se_gather(s, &f);
        if (s->gen != gen) reuse = 0;                                /* an H change requires selection with the new sign */
        if (SE_COUNT) { DET_SCOPE(); seam_bst[SB_BUILT] += s->nbuilt - se_lbuilt; }
        se_lbuilt = s->nbuilt; se_lneed = need;
#ifdef TELEM
        t3 = rt_tsc(); w3 = gpu_wait_clock();
#endif
        if (!reuse) {
            se_select(s, &f, probe, need != 0);
            se_rok = 0;
            if (SE_REUSE) {                                           /* (a frame that built: its flat bits changed mid-gather; the copy of */
                u32 v[22];                                            /* the ranges / log only once the camera stopped: rows as last frame) */
                se_rfv(&f, v);
                if (!need && s->nbuilt == b0 && !se_ne32(v, se_lf, 22)) se_rrec(s, &f);
                memcpy(se_lf, v, 88);
            }
        }
#ifdef TELEM
        t4 = rt_tsc(); w4 = gpu_wait_clock();
#endif
    }
    if (reuse) { se_inc(&seam_st[SM_REUSE]); }
    if (SE_COUNT) { DET_SCOPE();
        seam_bst[SB_VERTS] = s->nv; seam_bst[SB_EDGES] = s->ne; seam_bst[SB_FACES] = s->nf; seam_bst[SB_TRIS] = s->nt; seam_bst[SB_FULL] = s->full;
        seam_bst[SB_VOTE] = (u32)s->vote; seam_bst[SB_NVOTE] = (u32)s->nvote; seam_bst[SB_BYTES] = s->p.bytes + s->vbb; seam_bst[SB_H] = (u32)s->H;
        seam_bst[SB_NEED] = se_lneed; seam_bst[SB_CPL] = s->cpl;
    }
    if (!s->cpl) se_swstep(s, &f);
rigid_only:
    if ((SE_SRC & 14u) || sem_w.on) RK(RK_WRITE, sem_wstep());
    if (!(SE_SRC & 15u) || (!((SE_SRC & 1u) ? s->ne : 0u) && (!(SE_SRC & 14u) || !sem_frame || !sem_frame->n))) { se_inc(&seam_st[SM_SKEMPTY]); return; }
    /* ---- GPU ------------------------------------------------------------------------------------------------------------------ */
    if (SE_COUNT) { DET_SCOPE(); seam_st[SM_LW] = GC_RS[0x88]; seam_st[SM_EAA] = GC_RS[0x83]; }
    se_cring();                                                       /* the clip ring's slice for this frame */
    hvs = (u32)(s32)GC_HALO_VS; d470 = GC_D(0x470); d474 = GC_D(0x474);
#ifdef TELEM
    if (!se_bown) { se_latch = 1; se_gcal = gcal; }
    se_span(4, 0);
#endif
#ifndef TELEM
    if (vis) {                                                        /* the stats' GPU ms: the span of two frames ago, then this one's begin */
        gspan_frame(gcal);                                            /* (the one gspan_frame of a frame: telem builds do it in seam_frame) */
        if ((gspan_valid >> GSPAN_AA1(4) & 1u) && gspan_us[GSPAN_AA1(4)] != 0xFFFFFFFFu && gspan_us[GSPAN_AA1(4)] < 1000000u) {
            if (ovl) { seam_gpu_us += gspan_us[GSPAN_AA1(4)]; seam_gpu_n++; }
        }
        gspan_begin(GSPAN_AA1(4)); sp = 1;
    }
#endif
    gown_begin(GOR_SEAM);                                             /* one gpu_own.c region (attribution / CHECK) */
    gpu_ctx_save(&tf_ctx);
    DET_ONLY(se_span(3, 0);)                                          /* (#796: the stage spans 0..3 are a --det-ctr build's; span 4, the whole hook, feeds the overlay's GEAA GPU ms) */
    if (SE_DBG == 1u) se_state(s, &f, se_ps_mask, 0, 0, TF_CW_RGB, 0, SE_CMP_LEQUAL);
    else se_state(s, &f, se_ps_p1, 0, (u32)&se_sc, SE_DBG == 2u ? 0u : TF_CW_RGB, 1, SE_CMP_LEQUAL);
    DET_ONLY(se_span(3, 1);)
#if defined(TELEM) || defined(PLAYTEST)
    if ((SE_DBG & 8u) && (SE_SRC & 1u)) sc_dcol(0xFFFFFFFFu);        /* debug: the path tint, BSP = S-CPU (WHITE) */
#endif
#ifdef DETCTR                                                         /* geaa_ls, NV097 0x320 LINE smoothing around every GEAA line draw */
    if (sls_pre()) sls_mark(push_packet(SLS_NV_LSMOOTH, &sls_v, 1u));
#endif
    if (SE_SRC & 1u) { DET_ONLY(se_span(0, 0);) bsp_lines = se_lines(&f, SE_CAPV); bsp_lines += se_cbdraw(&f, SE_CAPV - bsp_lines); DET_ONLY(se_span(0, 1);) }
    if (SE_SRC & 14u) { DET_ONLY(se_span(1, 0);) RK(RK_DRAW, sem_draw(&f, SE_CAPV - bsp_lines)); DET_ONLY(se_span(1, 1);) }
#ifdef DETCTR                                                         /* (BSP + rigid S-CPU + skinned LV-S + S-HYB drawn: GPU 0x320 / LINEWIDTH back) */
    if (sls_post()) sls_mark(push_packet(SLS_NV_LSMOOTH, &sls_v, 1u));
    sls_end();
#endif
#ifdef DETCTR
    if ((seam_p2 | sep.st) && !se_bown) sep_run(&f);                               /* item 3: the P2 probe (seam_p2.c) */
    if (probe) { seam_cmd &= ~2u; if (se_prn) se_probe(s, &f); }
    if (sweep) { seam_cmd &= ~4u; se_sweep(s, &f); }
#endif
    gpu_ctx_restore(&tf_ctx);
    gown_end(GOR_SEAM, GO_RS | GO_PS | GO_VS | GO_TEX | GO_KEEPRT);   /* (gpu_ctx_restore re-set every state it changed) */
    se_carm();                                                        /* the report behind this frame's clipped lines */
    se_span(4, 1);
#ifndef TELEM
    if (sp) gspan_end(GSPAN_AA1(4));
#endif
    if ((SE_SRC & 1u) && s->st) s->drawn = 1;
    se_fdrawn = 1;
    if (vis) { DEV_SCOPE();                                           /* the stats readout (61_stats reads and clears the sums once per refresh): the CPU ms is pf_us[PQ_SEAM], booked by the frame close */
        pf_seam_ovl = 1;
        seam_runs++;
    }
    if (SE_COUNT) { DET_SCOPE();
        if ((u32)(s32)GC_HALO_VS == hvs) seam_st[SM_VSOK]++;
        else if (GC_HALO_VS == -1) seam_st[SM_VSRESET]++;
        else seam_st[SM_VSBAD]++;
        if (GC_D(0x470) != d470 || GC_D(0x474) != d474) seam_st[SM_D3DVSBAD]++;
        seam_st[SM_RUNS]++; seam_st[SM_ROW] = row; seam_st[SM_W] = W; seam_st[SM_H] = H;
    }
#ifdef TELEM
    t1 = rt_tsc(); w1 = gpu_wait_clock();                              /* (before the dev scope - no region point inside dev CPU) */
    { DEV_SCOPE();
    {
        u32 us = tl_us(t1 - t0 + pf_rec_cyc()), ug = 0, ul = 0;       /* (the hook's wall + the record path: the dev split of the one SEAM value, pf_us[PQ_SEAM] = this less the waits) */
        u32 wait = tl_us(w1 - w0 + ((SE_SRC & 14u) ? sem_rec_wait : 0u)), compute;
        if (wait > us) wait = us;                                    /* sub-us sampling / rounding */
        compute = us - wait;
        if (cv0_on & 1u) {
            u32 cw = tl_us(cull_time[1] - cw0 + ((SE_SRC & 14u) ? sem_rec_culler[1] : 0u));
            u32 cc = tl_us(cull_time[0] - cc0 + ((SE_SRC & 14u) ? sem_rec_culler[0] : 0u));
            cc = cc > cw ? cc - cw : 0u;
            if (cc > compute) cc = compute;
            seam_culler[2]++; seam_culler[5] += cc; seam_culler[6] += cw;
            seam_culler[9] = cc; seam_culler[10] = cw; seam_culler[12] = compute - cc;
            if (compute - cc > seam_culler[11]) seam_culler[11] = compute - cc;
            if (!seam_hmax[0] || us > seam_hmax[2]) { seam_culler[13] = cc; seam_culler[14] = cw; }
        }
        seam_wait[0] = 1; seam_wait[1]++; seam_wait[2] += wait;
        seam_wait[4] = us; seam_wait[5] = wait;
        if (seam_wait[1] == 1u || compute > seam_wait[3]) {
            seam_wait[3] = compute; seam_wait[7] = us; seam_wait[8] = wait;
        }
        seam_wait[9] = t3 ? tl_us(w3 - w2) : 0u;
        seam_wait[10] = t3 ? tl_us(w4 - w3) : 0u;
        seam_cpu[0]++; seam_cpu[1] += us; if (us > seam_cpu[4]) seam_cpu[4] = us;
        seam_fcr[seam_fcn[0]++ & 255u] = (u16)(us < 65535u ? us : 65535u);   /* the per-frame cost ring (CPU) */
        DET_ONLY(seh_bump(SEH_HA, us);)                               /* the whole hook's histogram (#796: seam_hst is a --det-ctr build's) */
        if (t3) {
            u32 ur = tl_us((t1 - t0) - (t4 - t2));
            ug = tl_us(t3 - t2); ul = tl_us(t4 - t3);
            seam_cpu[2] += ug; seam_cpu[3] += ul; seam_cpu[5]++;
            if (ug > seam_cpu[6]) seam_cpu[6] = ug;                   /* the per-phase max (the next spike report says which) */
            if (ul > seam_cpu[7]) seam_cpu[7] = ul;
            if (ur > seam_cpu[8]) seam_cpu[8] = ur;
        }
#ifdef DETCTR
        rk_frame(us > ug + ul ? us - ug - ul : 0u, us, ug, ul);
#endif
         /* same-frame split, zero gather/select on reuse */
    }
    }
#endif
    (void)gcal; (void)sp;
}

#ifdef TELEM
/* telem_net_tick (every Present): reset, the one gspan_frame of a frame the hook ran, span readback, probe / sweep report polling */
void seam_frame(void)
{ DEV_SCOPE();
    u32 k, us, j;
#ifdef DETCTR
    u32 n, done, *ent;
#endif
    if (seam_cmd & 64u) {                                             /* poke seam_cmd bit 64: a fresh skip log */
        seam_cmd &= ~64u;
        memset(seam_slog, 0, sizeof seam_slog); seam_slog_n = 0;
    }
    if (seam_cmd & 8u) {
        seam_cmd &= ~8u;
        memset(seam_rst, 0, sizeof seam_rst); memset(seam_kst, 0, sizeof seam_kst);   /* the skinned block too (its build count / usmax were totals since boot) */
        sem_charge();                                                 /* (the pool gauges are current again: used / pool / pcap, peak = used) */
        memset(seam_st, 0, sizeof seam_st); memset(seam_sp, 0, sizeof seam_sp); memset(seam_cpu, 0, sizeof seam_cpu); memset(seam_rbk, 0, sizeof seam_rbk);
        memset(seam_hmax, 0, sizeof seam_hmax);
        memset(seam_wait, 0, sizeof seam_wait);
        memset(seam_culler, 0, sizeof seam_culler);
        memset(seam_skt, 0, sizeof seam_skt); se_zero32(sem_skt, 6u);
        DET_ONLY(memset(seam_hst, 0, sizeof seam_hst);)               /* the spike explainer */
        memset(se_rec, 0, sizeof se_rec);
    }
#ifdef DETCTR
    if ((se_prw || se_sww) && seam_res) {
        u32 *pr = (u32 *)seam_res, *sw = (u32 *)(seam_res + SE_RES_SW);
        ent = (u32 *)(seam_res + SE_RES_ENT);
        n = se_prw ? 5u * se_prn : 7u;
        for (done = 1, j = 0; j < n; j++) {
            volatile const u32 *e = (volatile const u32 *)ent[(se_prw ? 0u : SE_SWSLOT - SE_SLOT0) + j];
            if (e && e[3] == 0xFFFFFFFFu) done = 0;
        }
        k = se_prw ? se_prw++ : se_sww++;
        if (done || k > 300u) {
            for (j = 0; j < n; j++) {
                volatile const u32 *e = (volatile const u32 *)ent[(se_prw ? 0u : SE_SWSLOT - SE_SLOT0) + j];
                us = e && e[3] != 0xFFFFFFFFu ? e[2] : 0xFFFFFFFFu;
                if (se_prw) pr[12u * (j / 5u) + j % 5u] = us; else sw[j] = us;
            }
            if (se_prw) { seam_st[SM_PROBE] = done ? 2u : 3u; se_prw = 0; } else { seam_st[SM_SWEEP] = done ? 2u : 3u; se_sww = 0; }
        }
    }
#endif
    if (!se_latch) return;
    se_latch = 0;
    gspan_frame(se_gcal);
    k = se_rec[gs_set];                                               /* the set just read: the marks of two frames ago */
    for (j = 0; j < 5u; j++) {
        if (!(k >> j & 1u) || !(gspan_valid >> GSPAN_AA1(j) & 1u) || gspan_us[GSPAN_AA1(j)] == 0xFFFFFFFFu) continue;
        us = gspan_us[GSPAN_AA1(j)];
        if (!seam_sp[j][0]++ || us < seam_sp[j][2]) seam_sp[j][2] = us;
        seam_sp[j][1] += us;
        if (us > seam_sp[j][3]) seam_sp[j][3] = us;
        if (j == 4u && us < 1000000u) {
            seam_fcr[256u + (seam_fcn[1]++ & 255u)] = (u16)(us < 65535u ? us : 65535u);   /* the per-frame cost ring (GPU) */
            if (se_ovl) { seam_gpu_us += us; seam_gpu_n++; }          /* the stats' GPU ms (non-telem: seam_post) */
        }
    }
    se_rec[gs_set] = 0;
#ifdef DETCTR
    sep_frame();                                                      /* the P2 probe's span */
#endif
    seam_st[SM_PUSHERR] = push_err;
}
#endif
#pragma GCC pop_options
