/* t0d.c - governor stage T0d measurements (docs/modules/culler.md).
 * Debug builds only: #included by occ.c under TELEM after gpu_pass.c; release builds have none of it. Nothing here
 * runs while the PC poke t0d_on is 0 (the asm points test it first; the C hooks test their bit).
 *
 * t0d_on bits: any bit = the points + slack; 1 = consumer-order events + cumulative culled counts; 2 = fence probe at
 * candidate (a); 4 = fence probe at candidate (b); 8 = M4 upside counters; 16 = CPU-transform cost of the occluders;
 * 32 = (T0d-2) end-of-frame fence probes (gm_post, after Present); 64 = (governor M0) culler meter
 * cross-check (T_M block: the per-frame meter pf_us[PQ_CULL] (= pf_cull_cyc()) against the wall-clock spans of
 * occ_fhook minus Halo's 0x542F0 collection, occ_cull and occ_pub's restore, asm M0_SPAN_* in 45_occ_glue.asm).
 * (T0d-2) additions, all APPENDED to t0d_st (layout below), read through the atomic snapshot t0d_snap:
 *   Q  per fence probe (a / b): every verdict (virtually ready / late) joined with the GPU headroom at submit (target
 *      period - gov_gpu_busy_last, 1 ms bins), pp_us (gov_pp_us) and the vblank phase at
 *      submit; ready / late transitions; the predictor "last latency < t0d_pred_lat_us and headroom >= h", h = 0..15 ms
 *   E  end-of-frame probes (bit 32): one GET_REPORT at gm_post and one right after Present, slots 0x670 + set * 2 + k
 *      (3 frame sets): readiness at (a) of the next frame, at its collection and at the collection two frames later
 *   OC slack from the collection (obj) to the first occ_cull_ranges (bit 0 events), native / stock
 *   G  per published frame: GPU busy / span / pp / upscale (gov_*), CPU busy (native + burn), the CPU / GPU / balanced
 *      class, 1 ms histograms (the culling on / off GPU comparison of owner decision 1)
 * Points (asm, 40_gpu_timing.asm; each gets g_slow_pm, g_gcal and the frame's slow-down burn so far g_tl_burn):
 *   b   t0d_pt_b    CALL 0x5DBC0 @0xBCCC9 (render_frame_windows -> render_windows), once a frame: candidate (b)
 *   wb  t0d_pt_wb   gm_wb entry (before window begin 0x800E0), every 3D window (kept for the first one)
 *   a   t0d_pt_a    gm_sky entry, before occ_fhook: candidate (a); the FIRST 3D window only (window index 0, not
 *                   the mirror pass: words 0x2FC6C2 / 0x2FC6C0 = 0)
 *   fh  t0d_pt_fh   gm_sky after occ_fhook + clr_fix (the culler's CPU raster, absent on the GPU path)
 *   obj t0d_pt_obj  gm_obj entry (render_objects): the collection point
 *   t0d_frame       occ_publish (after Present)
 * Slack: (a) = fh -> obj (Halo's sky, first person, light visibility), (b) = b -> a plus fh -> obj; wall time and
 * native time (wall minus the slow-down burns inside, 62_telem.asm: mode 1 burns at every GPU phase marker). The stock
 * estimate is native x pm / 1000 (pm = g_slow_pm, >= 1000).
 * Fence probe: 0x181080(slot) (arms the entry: status -1) + one 2-dword push group (gpu_push.c: NV097 GET_REPORT 0x17D0,
 * type 1 = timestamp) + KickOff, on the reserved slots 0x732 (a) / 0x733 (b) (registry, 40_gpu_timing.asm). Read at
 * obj (status != -1), spinning up to t0d_spin_us if asked; not ready -> read again at t0d_frame. The report's
 * timestamp minus the NV2A timer (PTIMER 0xFD009400, the clock reports are stamped with) read at submit = the fence
 * latency L (ticks -> us with g_gcal); "virtually ready" = L <= stock slack + t0d_spin_us. Clock check: a direct read
 * at obj and the timestamps (L vs the timer read at obj) must agree. A slot whose report never landed is not re-armed.
 * Results: t0d_st[] (u32, APPEND-ONLY layout below; tools/measure/t0d_read.py decodes it), t0d_cons[4][32] (frames
 * each consumer id ran per phase), t0d_seq[] / t0d_seqn (last frame's order of first occurrences: id | phase << 8). */
#include "../helpers.h"
#define T0D_SLOT_A        0x732u                 /* registry: governor 0x732..0x734 (T0d uses 0x732 / 0x733) */
#define T0D_SLOT_B        0x733u
#define T0D_SLOT_C        0x734u                 /* clock-bound check */
#define T0D_PTIMER        (*(volatile const u32 *)0xFD009400u)   /* NV_PTIMER_TIME_0 (low word of the GPU timer) */
#define T0D_WIN_MIRROR    (*(volatile const s16 *)0x2FC6C0u)
#define T0D_WIN_INDEX     (*(volatile const s16 *)0x2FC6C2u)
#define T0D_DESC0_PLAYER  (*(volatile const s16 *)0x2E3A40u)    /* render_frame_windows desc 0: local player, -1 none */
#define T0D_DESC0_OVL     (*(volatile const u8 *)0x2E3A42u)     /* overlay flag */
#define T0D_BIN           128u                   /* histogram bin, us (16 bins, last = overflow) */
#define T0D_SEQN          32u
#define T0D_SLOT_E        0x670u                 /* registry: 0x670 + set * 2 + k (end-of-frame probes, 3 sets x 2) */

enum {  /* t0d_st[] layout: APPEND ONLY (design §9.2; tools/measure/t0d_read.py) */
    T_FRAMES, T_FRAMES_B,                        /* frames with a, fh, obj in the first window; of those with b first */
    T_PRE_W, T_PRE_N,                            /* b -> a (layout, PVS 0x539C0, window begin) wall / native us */
    T_WB_W,                                      /* wb -> a: window begin 0x800E0 (+ gm_wb's work), wall us */
    T_FH_W, T_FH_N,                              /* a -> fh: the culler at occ_fhook (+ clr_fix) */
    T_SA_W, T_SA_N,                              /* slack (a) = fh -> obj */
    T_SB_W, T_SB_N,                              /* slack (b) = (b -> a) + (fh -> obj) */
    T_SA_MIN, T_SB_MIN,                          /* minimum native slack us (0 until a frame) */
    T_SA_HIST, T_SB_HIST = T_SA_HIST + 16,       /* native slack histograms */
    T_PA = T_SB_HIST + 16,                       /* probe (a) block, P_N entries (P_* below) */
    T_PB = T_PA + 31,                            /* probe (b) block */
    T_UP = T_PB + 31,                            /* upside: U_* below */
    T_CUM = T_UP + 20,                           /* cumulative culled counts: C_* below */
    T_XF = T_CUM + 18,                           /* transform cost: X_* below */
    T_LAST = T_XF + 8,                           /* last frame (us): pre native, culler native, slack a / b native,
                                                  * latency a / b, transform, tsc per us */
    T_SDA = T_LAST + 8,                          /* F1: (stock slack + W - latency) of probe (a), 32 bins of 64 us from
                                                  * -1024 us (bin 0 also: never landed) to >= +960 us (bin 31) */
    T_SDB = T_SDA + 32,                          /* the same for probe (b) */
    T_STK = T_SDB + 32,                          /* stock estimate, busy only scaled ((native - waits) x pm + waits), us
                                                  * sums: slack a, slack b, waits fh -> obj, waits b -> a */
    T_UP2 = T_STK + 4,                           /* upside split: all-hidden chunks that were frustum rejects only
                                                  * (count, us; not in U_CH_*), frustum-hidden object / part / decal us
                                                  * (not in their hidden us), rdtsc overhead cycles subtracted per test */
    T_CLK = T_UP2 + 6,                           /* clock bound (t0d_clk_req): runs, inside, last ts - g0, last g1 - ts
                                                  * (timer ticks), timeouts */
    T_COL = T_CLK + 5,                           /* (4): slack (a) also counting Halo's BSP surface collection
                                                  * 0x542F0 (inside occ_fhook since ) as available: frames, its us,
                                                  * slack (a)+col native sum, stock sum, min, slack (b)+col stock sum,
                                                  * virtually ready / late (a), (b) with it, 16-bin native histogram */
    T_X = T_COL + 26,                            /* end of the block */
    T_QA = T_X,                                  /* probe (a) joint statistics, Q_N entries (Q_* below) */
    T_QB = T_QA + 228,                           /* probe (b) */
    T_EA = T_QB + 228,                           /* end-of-frame probes: 2 x E_N (k 0 = gm_post, 1 = after Present) */
    T_OC = T_EA + 2 * 124,                       /* obj -> first cull_ranges: OC_* */
    T_G = T_OC + 21,                             /* per published frame: G_* */
    T_M = T_G + 99,                              /* (governor M0, t0d_on bit 64): the culler meter vs spans, M_* */
    T_N = T_M + 12
};
enum { P_ISSUED, P_SKIP, P_READY, P_SPUN, P_SPIN_US, P_LATE, P_LANDED, P_NEVER, P_UNCOLL, P_LAT_N, P_LAT_SUM,
       P_LAT_MAX, P_VREADY, P_VLATE, P_CLOCK, P_LAT_HIST, P_N = P_LAT_HIST + 16 };
enum { U_CH_TESTED, U_CH_ALLHID, U_CH_TRIS, U_CH_HID_US, U_CH_ALL_US, U_K = 5 /* + 5 * kind (0 object, 1 part, 2 decal):
       tested, hidden, hidden by the frustum, us in hidden tests, us in all tests */ };
enum { C_FRAMES, C_WINDOWS, C_PTRIS, C_PTOCC, C_OTESTS, C_OCCL, C_PTEST, C_POCC, C_DECN, C_DECOCC, C_PTLN, C_PTLOCC,
       C_FXCULL, C_SHDOCC, C_RHID, C_CHID, C_TSKIP, C_VTSKIP };
enum { X_FRAMES, X_RANGES, X_TRIS, X_IDX, X_VB_VERTS, X_SC_VERTS, X_US, X_US_MAX };
/* per probe (a / b) joint statistics (T_QA / T_QB). Verdict = virtually ready (R) or late (L) at the margin. */
enum { Q_HR,                                     /* [2][40]: (R, L) x GPU headroom at submit, 1 ms bins (clamped 0..39) */
       Q_RF = Q_HR + 80,                         /* [10]: retired refresh-count joint slots (zero) */
       Q_TR = Q_RF + 10,                         /* 4: R->R, R->L, L->R, L->L (previous verdict of this probe -> this one) */
       Q_PRED = Q_TR + 4,                        /* [16][4], h = 0..15 ms: predicted-yes & R / yes & L / no & R / no & L, yes =
                                                  * last latency < t0d_pred_lat_us and headroom >= h ms */
       Q_PPH = Q_PRED + 64,                      /* [2][16]: (R, L) x pp_us, 128 us bins */
       Q_PH = Q_PPH + 32,                        /* [2][16]: (R, L) x vblank phase at submit, 1/16 refresh bins */
       Q_PP_N = Q_PH + 32, Q_PP_SUM, Q_PP_MAX,   /* pp_us: verdict frames, sum, max (us) */
       Q_NV,                                     /* verdict frames */
       Q_NOEST,                                  /* ... of which no GPU busy estimate (gov_gpu_busy_last = 0): not in Q_HR / Q_PRED */
       Q_PLAT_NA,                                /* ... predictor had no previous latency (first frame / never landed) */
       Q_N };
/* end-of-frame probe k (0 = gm_post, 1 = after Present), at T_EA + k * E_N */
enum { E_ISSUED, E_SKIP, E_A1_N, E_A1_RDY, E_C1_N, E_C1_RDY, E_C2_N, E_C2_RDY, E_NEVER, E_LAT_N, E_LAT_SUM, E_LAT_MAX,
       E_LAT_HIST,                               /* [32]: latency (report stamp - timer at submit), 1 ms bins */
       E_A1HR = E_LAT_HIST + 32,                 /* [2][40]: (ready, late) at (a) of the next frame x headroom at that (a) */
       E_N = E_A1HR + 80 };
enum { OC_N, OC_WALL, OC_NAT, OC_STOCK, OC_MIN, OC_HIST /* [16] native, 128 us bins */, OC_SZ = OC_HIST + 16 };
enum { G_FRAMES, G_VALID, G_BUSY, G_SPAN, G_PP, G_HY, G_PER_N, G_PER_US, G_CPU_N, G_CPU_STOCK, G_CPU_NAT, G_CPUB, G_GPUB,
       G_BAL, G_CAD /* [5] retired cadence slots (zero; layout preserved) */, G_BUSY_HIST = G_CAD + 5 /* [40] 1 ms */,
       G_CPU_HIST = G_BUSY_HIST + 40, G_SZ = G_CPU_HIST + 40 };
/* (governor M0 gate, r3 decision 3 item 3): per published frame with bit 64, native us sums. The meter must agree
 * with the spans within 5%: SPAN = M_FH + M_CL + M_PUB + (M_MTR - M_IN), i.e. the wall time of the culler's frame-start
 * work, its BSP1 level cull and its undo, plus the culler's timed tests that run in other hooks (objects, parts, decals,
 * lights, shadows, particles, sky rects). */
enum { M_FRAMES,                                 /* frames published with bit 64 */
       M_RUN,                                    /* ... of which the culler ran a window (occ_st.windows > 0) */
       M_MTR,                                    /* meter: pf_cull_cyc() of the frame (what pf_us[PQ_CULL] holds next frame) */
       M_GOV,                                    /* pf_us[PQ_CULL] as the governor had it this frame (the previous frame's meter) */
       M_FH, M_CL, M_PUB,                        /* spans: occ_fhook minus 0x542F0, occ_cull, occ_pub's occ_restore */
       M_IN,                                     /* meter cycles inside those spans (the rest of M_MTR ran in other hooks) */
       M_MAX,                                    /* largest meter of one frame (us) */
       M_OFF,                                    /* frames with OCCLUSION CULLING OFF (g_occ_on 0) and a non-zero meter: must stay 0 */
       M_COL,                                    /* Halo's 0x542F0 collection, left out of M_FH (us) */
       M_SPARE, M_SZ };
typedef char t0d_layout_check[(T_PB - T_PA == P_N && T_LAST == 153 && T_CLK == 235 && T_X == 266 && Q_N == 228 &&
                               E_N == 124 && OC_SZ == 21 && G_SZ == 99 && T_M == 1090 && M_SZ == 12 && T_N == 1102) ? 1 : -1];

u32 t0d_on;                               /* PC poke, 0 = off (default) */
u32 t0d_spin_us;                          /* PC poke: wait budget W at collection (0 = poll once) */
u32 t0d_margin_us = 100;                  /* PC poke (F1; 0.1 ms): virtually ready = latency + margin <=
                                           * stock slack + W */
u32 t0d_reset;                            /* PC poke (F2): 1 = clear every T0d result at the end of this frame (also
                                           * done when t0d_on changes); back to 0 when done */
u32 t0d_col_t0, t0d_col_cyc, t0d_col_b0;  /* t0d_col_begin / _end (occ_collect): TSC around Halo's 0x542F0 call (native: minus region burns), summed until pt_fh */
u32 t0d_msc;                              /* the same, summed for the M0 meter spans (never reset; differences only) */
static u32 m_t0, m_c0, m_m0, m_cyc[4], m_col; /* the open span's start (TSC, t0d_msc, meter); this frame: fh / cl / pub / inside */
u32 t0d_clk_req;                          /* PC poke: 1 = one clock-bound check at the end of this frame (slot 0x734) */
u32 t0d_pred_lat_us = 1000;               /* PC poke : the predictor's "last latency <" (us) */
u32 t0d_snap_req;                         /* PC poke : 1 = copy every result into t0d_snap at the end of this frame
                                           * (one consistent window for the reader), back to 0 when done */
struct t0d_src { u32 *vbl_tsc, *vbl_per, *burn; u8 *fps; } t0d_src;   /* asm telem_boot: g_vbl_tsc, g_vbl_per, g_tl_burn, set_fps */
u32 t0d_st[T_N];
u32 t0d_snap[T_N], t0d_snap_cons[4 * 32], t0d_snap_seq[T0D_SEQN], t0d_snap_seqn;
u32 t0d_cons[4 * 32];
u32 t0d_seq[T0D_SEQN], t0d_seqn;
u8 t0d_ra[MAXR];                          /* per range of this window: alpha tested (not an occluder) */
u8 t0d_sco[SC_N];                         /* this window's rasterized scenery occluders (sc[] index) */
u32 t0d_scn;
float t0d_xb[512][4] __attribute__((aligned(16)));   /* transform scratch ring (XYZRHW) */

struct t0dp { u32 e, g0, gobj, st, direct, vslack, vslack2, *sd, *vp, *q, hrb, ph, pp, plat, last_lat, v, pv; };
/* st: 0 none, 1 issued, 2 collected ready, 3 collected late. q = its T_Q block; at submit hrb (headroom ms bin,
 * 0xFF = no estimate), ph (vblank phase /16), pp (gov_pp_us), plat (the previous latency, 0xFFFFFFFF none); last_lat; v =
 * this frame's verdict (0 none, 1 ready, 2 late), pv = the previous one */
static struct t0dp t0p_a = { .sd = t0d_st + T_SDA, .vp = t0d_st + T_COL + 6, .q = t0d_st + T_QA, .last_lat = 0xFFFFFFFFu },
                   t0p_b = { .sd = t0d_st + T_SDB, .vp = t0d_st + T_COL + 8, .q = t0d_st + T_QB, .last_lat = 0xFFFFFFFFu };
struct t0de { u32 e, g0, fn, st, chk, lat; };   /* end-of-frame probe: st 1 armed; chk bits 1 / 2 / 4 = (a), collection, +2 frames done */
static struct t0de t0e[3][2];
static u32 t0_fn;                         /* frames published while on (the end-of-frame probes' age) */
static u32 f_hrb = 0xFFu, f_oc, f_to, f_bo, f_wo, f_pm, f_tprev;
static u32 f_ph;                          /* 0 before b, 1 b -> a, 2 first window a -> obj, 3 after obj */
static u32 f_hb, f_tb, f_bb, f_twb, f_ta, f_ba, f_tfh, f_bfh, f_wbt, f_wb_, f_wa, f_wfh, f_col, f_on, f_ovh = 0xFFFFFFFFu;
static u32 f_seen[4], f_seq[T0D_SEQN], f_sn, f_gcal;
static u32 u_cyc[2 + 6 + 4];              /* upside cycles this frame: chunk hidden / all, per kind hidden / all,
                                           * frustum-only chunks, per kind frustum hidden */

static u32 t0d_k(void) { return pf_k(); }
static u32 t0d_us(u32 cyc, u32 k) { return cyc / k; }
static u32 t0d_nat(u32 dt, u32 db) { return (s32)(dt - db) > 0 ? dt - db : 0; }   /* wall minus the burns inside */
static void t0d_hist(u32 *h, u32 us) { u32 b = us / T0D_BIN; h[b > 15u ? 15u : b]++; }
static u32 t0d_wait(void) { return tl_src.wait_all ? *tl_src.wait_all : 0; }   /* g_wait_all (TSC): limiter / mod waits */
static void t0d_sdhist(u32 *h, s32 d) { s32 b = (d + 1024) / 64; if (d < -1024) b = 0; h[b < 0 ? 0 : b > 31 ? 31 : b]++; }
static u32 t0d_cut(u32 cyc, u32 n) { u32 o = f_ovh == 0xFFFFFFFFu ? 0 : f_ovh * n; return cyc > o ? cyc - o : 0; }

static void t0d_oc(void);
static void t0d_ev(u32 id)
{ DEV_SCOPE();
    u32 b = 1u << (id & 31u), p = f_ph & 3u;
    if (id == 15u && p == 3u && f_oc) t0d_oc();              /* first cull_ranges after the collection */
    if (f_seen[p] & b) return;
    f_seen[p] |= b;
    if (f_sn < T0D_SEQN) f_seq[f_sn++] = (id & 31u) | p << 8;
}

/* ---- what is known at submit (headroom, pp_us, vblank phase, the previous latency) ---- */
static u32 t0d_refresh_us(u32 k)
{
    u32 us = t0d_src.vbl_per ? *t0d_src.vbl_per / k : 0;
    return us < 8000u || us > 30000u ? 16667u : us;         /* (50 / 60 Hz; before the first vblank interval: 60 Hz) */
}
static u32 t0d_hrb(u32 k)                    /* GPU headroom bin (ms, 0..39) = target period - GPU busy; 0xFF: no estimate */
{
    u32 n = t0d_src.fps && *t0d_src.fps ? 1u : 2u, g = gov_gpu_busy_last, hr;
    if (!g) return 0xFFu;
    hr = n * t0d_refresh_us(k);
    hr = hr > g ? hr - g : 0;
    return hr / 1000u > 39u ? 39u : hr / 1000u;
}
static void t0d_qsubmit(struct t0dp *p)
{
    u32 k = t0d_k(), vp = t0d_src.vbl_per ? *t0d_src.vbl_per : 0, dt = t0d_src.vbl_tsc ? rdtsc32() - *t0d_src.vbl_tsc : 0, u = vp >> 4;
    p->hrb = t0d_hrb(k);
    p->ph = u && dt < vp ? dt / u : 15u;                    /* (vblank interrupt time: last vblank -> now) */
    if (p->ph > 15u) p->ph = 15u;
    p->pp = gov_pp_us; p->plat = p->last_lat;
}
static void t0d_verdict(struct t0dp *p, u32 ready, u32 lat) { p->v = ready ? 1u : 2u; p->last_lat = lat; }
static void t0d_qframe(struct t0dp *p)   /* end of frame: this frame's verdict into the joint statistics */
{
    u32 *q = p->q, r, h, pp;
    if (!p->v) return;
    r = p->v == 2u;
    q[Q_NV]++;
    if (p->pv) q[Q_TR + (p->pv - 1u) * 2u + r]++;
    p->pv = p->v;
    if (p->hrb == 0xFFu) q[Q_NOEST]++;
    else {
        q[Q_HR + r * 40u + p->hrb]++;
        for (h = 0; h < 16u; h++) q[Q_PRED + h * 4u + (p->plat < t0d_pred_lat_us && p->hrb >= h ? 0u : 2u) + r]++;
    }
    if (p->plat == 0xFFFFFFFFu) q[Q_PLAT_NA]++;
    pp = p->pp; q[Q_PP_N]++; q[Q_PP_SUM] += pp; if (pp > q[Q_PP_MAX]) q[Q_PP_MAX] = pp;
    q[Q_PPH + r * 16u + (pp / T0D_BIN > 15u ? 15u : pp / T0D_BIN)]++;
    q[Q_PH + r * 16u + p->ph]++;
    p->v = 0;
}

/* ---- fence probe ---- */
static u32 t0d_report(u32 slot, u32 *g0)   /* arm the slot, one reserved GET_REPORT group, kick; entry VA or 0 */
{
    u32 e = gown_report(slot);                                         /* D3D call: before the push group */
    if (!e || !push_begin(2)) { if (e) push_end(); return 0; }
    PUSH_HDR(0x17D0u, 1);
    PUSH_EMIT((e & 0x2FFFFFFu) | 0x1000000u);
    if (!push_end()) return 0;
    *g0 = T0D_PTIMER;                                                   /* the GPU sees the report only after the kick */
    push_kick();
    return e;
}
static void t0d_qsubmit(struct t0dp *p);
static void t0d_fence(struct t0dp *p, u32 slot, u32 *st)
{
    u32 e;
    if (p->st == 1u) { st[P_UNCOLL]++; p->st = 0; }                     /* (a second b before the frame ended) */
    if (p->e && ((volatile const u32 *)p->e)[3] == 0xFFFFFFFFu) { st[P_SKIP]++; return; }   /* last one never landed */
    p->st = 0; p->e = 0;
    if (!(e = t0d_report(slot, &p->g0))) { st[P_SKIP]++; return; }
    p->e = e; p->st = 1; st[P_ISSUED]++;
    t0d_qsubmit(p);
}
static void t0d_landed(struct t0dp *p, u32 *st, u32 gcal, u32 *last)
{
    volatile const u32 *r = (volatile const u32 *)p->e;
    u32 ts = r[0], lat = gs_ns_us(ts - p->g0, gcal ? gcal : 1024u);
    if (p->direct != ((s32)(ts - p->gobj) <= 0)) st[P_CLOCK]++;        /* timer at obj vs the direct read disagree */
    st[P_LAT_N]++; st[P_LAT_SUM] += lat;
    if (lat > st[P_LAT_MAX]) st[P_LAT_MAX] = lat;
    t0d_hist(st + P_LAT_HIST, lat);
    {   s32 d = (s32)(p->vslack + t0d_spin_us) - (s32)lat;           /* F1: kept as a histogram, the margin applies */
        t0d_sdhist(p->sd, d);                                           /* to any recorded run afterwards */
        if (d >= (s32)t0d_margin_us) st[P_VREADY]++; else st[P_VLATE]++;
        t0d_verdict(p, d >= (s32)t0d_margin_us, lat);
        d = (s32)(p->vslack2 + t0d_spin_us) - (s32)lat;                 /* with the 0x542F0 collection as slack */
        p->vp[d >= (s32)t0d_margin_us ? 0 : 1]++; }
    *last = lat;
}
static void t0d_collect(struct t0dp *p, u32 *st, u32 vslack, u32 vslack2, u32 gcal, u32 k, u32 *last)
{
    volatile const u32 *r = (volatile const u32 *)p->e;
    u32 g1, g2;
    if (p->st != 1u) return;
    p->vslack = vslack; p->vslack2 = vslack2;
    g1 = T0D_PTIMER; p->direct = r[3] != 0xFFFFFFFFu; g2 = T0D_PTIMER;   /* landed <=> its stamp <= the timer then */
    p->gobj = p->direct ? g2 : g1;
    if (p->direct) { st[P_READY]++; p->st = 2; }
    else {
        u32 c = t0d_spin_us * k, t0 = rdtsc32(), d = 0;
        if (c) while (r[3] == 0xFFFFFFFFu && (d = rdtsc32() - t0) < c) ;
        if (tl_src.wait_all) *tl_src.wait_all += d;                     /* a wait: the slow-down sim must not burn it */
        if (r[3] != 0xFFFFFFFFu) { st[P_SPUN]++; st[P_SPIN_US] += t0d_us(d, k); p->st = 2; }
        else { st[P_LATE]++; p->st = 3; return; }
    }
    t0d_landed(p, st, gcal, last);
}
static void t0d_close(struct t0dp *p, u32 *st, u32 gcal, u32 *last)
{
    if (p->st == 1u) st[P_UNCOLL]++;
    else if (p->st == 3u) {
        if (((volatile const u32 *)p->e)[3] != 0xFFFFFFFFu) { st[P_LANDED]++; t0d_landed(p, st, gcal, last); }
        else { st[P_NEVER]++; st[P_VLATE]++; p->sd[0]++; p->vp[1]++; t0d_verdict(p, 0, 0xFFFFFFFFu); }
    }
    p->st = 0;
}

/* ---- end-of-frame fence probes (bit 32): GET_REPORT at gm_post and right after Present, slots 0x670 + set * 2 + k
 * (set = frame number mod 3: a probe is read up to two frames later). Read at (a) of the next frame (nothing of that frame
 * is queued yet: the earliest a one-frame-late depth could be used), at its collection, and at the collection two frames
 * after; its latency is the report stamp minus the NV2A timer at submit. A slot whose report never landed is not re-armed. */
static u32 t0d_isready(const struct t0de *p) { return ((volatile const u32 *)p->e)[3] != 0xFFFFFFFFu; }
static void t0d_eof_lat(struct t0de *p, u32 *s, u32 gcal)
{
    u32 lat, b;
    if (p->lat || !t0d_isready(p)) return;
    p->lat = 1;
    lat = gs_ns_us(((volatile const u32 *)p->e)[0] - p->g0, gcal ? gcal : 1024u);
    s[E_LAT_N]++; s[E_LAT_SUM] += lat;
    if (lat > s[E_LAT_MAX]) s[E_LAT_MAX] = lat;
    b = lat / 1000u; s[E_LAT_HIST + (b > 31u ? 31u : b)]++;
}
static void t0d_eof_arm(u32 k)
{
    u32 set = t0_fn % 3u, e, *s = t0d_st + T_EA + k * E_N;
    struct t0de *p = &t0e[set][k];
    if (p->st && p->fn == t0_fn) return;                                 /* once a frame (another window's gm_post) */
    if (p->st) { t0d_eof_lat(p, s, f_gcal); if (!t0d_isready(p)) { s[E_SKIP]++; return; } }
    p->st = 0;
    if (!(e = t0d_report(T0D_SLOT_E + set * 2u + k, &p->g0))) { s[E_SKIP]++; return; }
    p->e = e; p->fn = t0_fn; p->st = 1; p->chk = 0; p->lat = 0; s[E_ISSUED]++;
}
static void t0d_eof_check(u32 stage, u32 gcal, u32 hrb)   /* stage 0 = (a), 1 = collection */
{
    u32 set, k;
    for (set = 0; set < 3u; set++)
        for (k = 0; k < 2u; k++) {
            struct t0de *p = &t0e[set][k];
            u32 age = t0_fn - p->fn, *s = t0d_st + T_EA + k * E_N, bit, rdy;
            if (!p->st) continue;
            bit = stage == 0u ? (age == 1u ? 1u : 0u) : age == 1u ? 2u : age == 2u ? 4u : 0u;
            if (!bit || (p->chk & bit)) continue;
            p->chk |= bit; rdy = t0d_isready(p);
            t0d_eof_lat(p, s, gcal);
            if (bit == 1u) { s[E_A1_N]++; s[E_A1_RDY] += rdy; if (hrb != 0xFFu) s[E_A1HR + (rdy ? 0u : 40u) + hrb]++; }
            else if (bit == 2u) { s[E_C1_N]++; s[E_C1_RDY] += rdy; }
            else { s[E_C2_N]++; s[E_C2_RDY] += rdy; s[E_NEVER] += !rdy; }
        }
}
static void t0d_oc(void)                    /* the first occ_cull_ranges after the collection point (bit 0 events) */
{
    u32 t = rdtsc32(), k = t0d_k(), b = t0d_src.burn ? *t0d_src.burn : f_bo, w = t0d_wait(), *s = t0d_st + T_OC;
    u32 wall = t - f_to, nat = t0d_nat(wall, b - f_bo), wt, stock;
    f_oc = 0;
    wall = t0d_us(wall, k); nat = t0d_us(nat, k); wt = t0d_us(w - f_wo, k); if (wt > nat) wt = nat;
    stock = (nat - wt) * f_pm / 1000u + wt;                              /* busy time scales, waits do not */
    s[OC_N]++; s[OC_WALL] += wall; s[OC_NAT] += nat; s[OC_STOCK] += stock;
    if (s[OC_N] == 1u || nat < s[OC_MIN]) s[OC_MIN] = nat;
    t0d_hist(s + OC_HIST, nat);
}

/* ---- points ---- */
void t0d_pt_b(u32 pm, u32 gcal, u32 burn)
{ DEV_SCOPE();
    (void)pm; (void)gcal;
    if (!t0d_on) return;
    f_ph = 1;
    if ((t0d_on & 4u) && T0D_DESC0_PLAYER != -1 && !T0D_DESC0_OVL) t0d_fence(&t0p_b, T0D_SLOT_B, t0d_st + T_PB);
    f_tb = rdtsc32(); f_bb = burn; f_wb_ = t0d_wait(); f_hb = 1;
    t0d_ev(24);
}
void t0d_pt_wb(u32 pm, u32 gcal, u32 burn)
{ DEV_SCOPE();
    (void)pm; (void)gcal; (void)burn;
    if (!t0d_on) return;
    f_wbt = rdtsc32();
    t0d_ev(25);
}
void t0d_pt_a(u32 pm, u32 gcal, u32 burn)
{ DEV_SCOPE();
    (void)pm; (void)gcal;
    if (!t0d_on || f_ph >= 2u || T0D_WIN_INDEX != 0 || T0D_WIN_MIRROR != 0) return;
    f_ta = rdtsc32(); f_ba = burn; f_wa = t0d_wait(); f_twb = f_wbt; t0d_col_cyc = 0;
    f_ph = 2;
    t0d_ev(26);
    f_hrb = t0d_hrb(t0d_k());
    if (t0d_on & 32u) t0d_eof_check(0, gcal, f_hrb);
    if (t0d_on & 2u) t0d_fence(&t0p_a, T0D_SLOT_A, t0d_st + T_PA);
}
void t0d_pt_gp(u32 pm, u32 gcal, u32 burn)   /* gm_post entry: the end-of-frame probe before the post / HUD work */
{ DEV_SCOPE();
    (void)pm; (void)gcal; (void)burn;
    if (!(t0d_on & 32u) || f_ph < 2u) return;                 /* (f_ph >= 2 only in the first 3D window, as for after Present) */
    t0d_eof_arm(0);
}
void t0d_pt_pr(u32 pm, u32 gcal, u32 burn)   /* right after D3D Present (present_hook) */
{ DEV_SCOPE();
    (void)pm; (void)gcal; (void)burn;
    if (!(t0d_on & 32u) || f_ph < 2u) return;
    t0d_eof_arm(1);
}
void t0d_pt_fh(u32 pm, u32 gcal, u32 burn)
{ DEV_SCOPE();
    (void)pm; (void)gcal;
    if (!t0d_on || f_ph != 2u) return;
    f_tfh = rdtsc32(); f_bfh = burn; f_wfh = t0d_wait(); f_col = t0d_col_cyc;
    t0d_ev(27);
}
static void t0d_xform(u32 *st, u32 k);
void t0d_pt_obj(u32 pm, u32 gcal, u32 burn)
{ DEV_SCOPE();
    u32 t, w, k, col, va2, vb2, pre_w, pre_n, fh_w, fh_n, sa_w, sa_n, sb_n, va, vb, wsa, wpre = 0, *s = t0d_st;
    if (!t0d_on || f_ph != 2u) return;
    t = rdtsc32(); w = t0d_wait(); k = t0d_k(); f_gcal = gcal;
    f_ph = 3;
    t0d_ev(28);
    if (pm < 1000u) pm = 1000u;
    f_oc = 1; f_to = t; f_bo = burn; f_wo = w; f_pm = pm;                  /* obj -> first cull_ranges */
    if (t0d_on & 32u) t0d_eof_check(1, gcal, f_hrb);
    fh_w = f_tfh - f_ta; fh_n = t0d_nat(fh_w, f_bfh - f_ba);
    sa_w = t - f_tfh; sa_n = t0d_nat(sa_w, burn - f_bfh);
    pre_w = 0; pre_n = 0;
    if (f_hb) { pre_w = f_ta - f_tb; pre_n = t0d_nat(pre_w, f_ba - f_bb); }
    pre_w = t0d_us(pre_w, k); pre_n = t0d_us(pre_n, k);
    fh_w = t0d_us(fh_w, k); fh_n = t0d_us(fh_n, k); sa_w = t0d_us(sa_w, k); sa_n = t0d_us(sa_n, k);
    sb_n = pre_n + sa_n;
    wsa = t0d_us(w - f_wfh, k); if (wsa > sa_n) wsa = sa_n;
    if (f_hb) { wpre = t0d_us(f_wa - f_wb_, k); if (wpre > pre_n) wpre = pre_n; }
    va = (sa_n - wsa) * pm / 1000u + wsa;                               /* stock estimates: only busy time scales */
    vb = (sb_n - wsa - wpre) * pm / 1000u + wsa + wpre;
    s[T_STK + 0] += va; s[T_STK + 2] += wsa;
    if (f_hb) { s[T_STK + 1] += vb; s[T_STK + 3] += wpre; }
    col = t0d_us(f_col, k); if (col > fh_n) col = fh_n;              /* (0x542F0 burns no marker: native = wall) */
    va2 = va + col * pm / 1000u; vb2 = vb + col * pm / 1000u;
    s[T_COL + 0]++; s[T_COL + 1] += col; s[T_COL + 2] += sa_n + col; s[T_COL + 3] += va2;
    if (s[T_COL + 0] == 1u || sa_n + col < s[T_COL + 4]) s[T_COL + 4] = sa_n + col;
    if (f_hb) s[T_COL + 5] += vb2;
    t0d_hist(s + T_COL + 10, sa_n + col);
    s[T_FRAMES]++;
    s[T_WB_W] += t0d_us(f_ta - f_twb, k);
    s[T_FH_W] += fh_w; s[T_FH_N] += fh_n;
    s[T_SA_W] += sa_w; s[T_SA_N] += sa_n;
    if (s[T_FRAMES] == 1u || sa_n < s[T_SA_MIN]) s[T_SA_MIN] = sa_n;
    t0d_hist(s + T_SA_HIST, sa_n);
    if (f_hb) {
        s[T_FRAMES_B]++;
        s[T_PRE_W] += pre_w; s[T_PRE_N] += pre_n;
        s[T_SB_W] += pre_w + sa_w; s[T_SB_N] += sb_n;
        if (s[T_FRAMES_B] == 1u || sb_n < s[T_SB_MIN]) s[T_SB_MIN] = sb_n;
        t0d_hist(s + T_SB_HIST, sb_n);
    }
    s[T_LAST + 0] = pre_n; s[T_LAST + 1] = fh_n; s[T_LAST + 2] = sa_n; s[T_LAST + 3] = sb_n; s[T_LAST + 7] = k;
    t0d_collect(&t0p_a, s + T_PA, va, va2, gcal, k, s + T_LAST + 4);
    t0d_collect(&t0p_b, s + T_PB, vb, vb2, gcal, k, s + T_LAST + 5);
    if (t0d_on & 16u) t0d_xform(s, k);
}

/* ---- upside (M4): called from occ_level.c / occ_tests.c / occ_objects.c / occ_scenery.c while bit 3 is on ---- */
void t0d_chunk(u32 ccls, u32 nvis, u32 ntest, u32 cyc, u32 ntri, u32 nfrust)
{ DEV_SCOPE();   /* cyc: tri_hidden + classification TSC (one rdtsc pair each, overhead subtracted); nfrust: of the tests, frustum
     * rejects (behind / off screen: Halo's own culling territory, no query gain) */
    if (ccls || !ntest) return;                  /* decided by its box (hidden / visible) or nothing tested */
    cyc = t0d_cut(cyc, ntest);
    t0d_st[T_UP + U_CH_TESTED]++; u_cyc[1] += cyc;
    if (nvis) return;
    if (nfrust >= ntest) { t0d_st[T_UP2 + 0]++; u_cyc[8] += cyc; return; }
    t0d_st[T_UP + U_CH_ALLHID]++; t0d_st[T_UP + U_CH_TRIS] += ntri; u_cyc[0] += cyc;
}
void t0d_test(u32 kind, u32 t0, u32 f0, u32 hidden)
{ DEV_SCOPE();
    u32 d = t0d_cut(rdtsc32() - t0, 1), *s = t0d_st + T_UP + U_K + 5u * kind;
    if (kind > 2u) return;
    s[0]++; u_cyc[3 + 2u * kind] += d;
    if (!hidden) return;
    s[1]++;
    if (occ_st.frust != f0) { s[2]++; u_cyc[9 + kind] += d; }   /* frustum: reported apart, not in the hidden us */
    else u_cyc[2 + 2u * kind] += d;
}

/* ---- CPU-transform cost (B5 option 2): this window's occluder set to XYZRHW with the §4.2 depth encoding ---- */
static inline void t0d_xf1(const float *w, u32 *wp)
{
    v4f x = { w[0], w[0], w[0], w[0] }, y = { w[1], w[1], w[1], w[1] }, z = { w[2], w[2], w[2], w[2] };
    v4f v = pv_c0 * x + pv_c1 * y + pv_c2 * z + pv_t, o = { 0.0f, 0.0f, 0.0f, 0.0f };
    if (v[2] >= ZN) {
        float iz = 1.0f / v[2];
        v4f vi = { iz, iz, iz, iz }, p = (v * pv_k + pv_kq) * vi + pv_o;
        v4f q = { p[0], p[1], 1.0f - (0.995f * p[2] + 1.0f) * (1.0f / 65535.0f), iz };
        o = q;
    }
    *(v4f *)t0d_xb[*wp & 511u] = o; (*wp)++;
}
static void t0d_xform(u32 *st, u32 k)
{
    u32 t0 = rdtsc32(), r, i, wp = 0, nr = 0, nt = 0, ni = 0, nvb = 0, nvs = 0, d;
    if (!occ_valid) return;
    for (r = 0; r < nrng; r++) {
        const u16 *ix = rng[r].idx;
        u32 n = rng[r].ntri > 20000u ? 20000u : rng[r].ntri, lo = 0xFFFFu, hi = 0;
        if (t0d_ra[r] || !n) continue;
        for (i = 0; i < 3u * n; i++) { u32 v = ix[i]; if (v < lo) lo = v; if (v > hi) hi = v; }
        ni += 3u * n;
        if (rng[r].vcount && hi >= rng[r].vcount) continue;
        nr++; nt += n; nvb += hi - lo + 1u;
        for (i = lo; i <= hi; i++) t0d_xf1((const float *)(rng[r].vb + i * rng[r].stride), &wp);
    }
    for (r = 0; r < t0d_scn; r++) {
        const struct scen *e = &sc[t0d_sco[r]];
        const float *wv = SC_VERT + 3u * e->v0;
        for (i = 0; i < e->nv; i++, wv += 3) t0d_xf1(wv, &wp);
        nvs += e->nv; nt += e->ntri;
    }
    d = t0d_us(rdtsc32() - t0, k);
    st[T_XF + X_FRAMES]++; st[T_XF + X_RANGES] += nr; st[T_XF + X_TRIS] += nt; st[T_XF + X_IDX] += ni;
    st[T_XF + X_VB_VERTS] += nvb; st[T_XF + X_SC_VERTS] += nvs; st[T_XF + X_US] += d;
    if (d > st[T_XF + X_US_MAX]) st[T_XF + X_US_MAX] = d;
    st[T_LAST + 6] = d;
}

/* ---- clock bound (HW check of the latency clock, owner point 1): drain the GPU with one report, then a second
 * report at an idle GPU between two timer reads: g0 <= its stamp <= g1 iff reports are stamped with PTIMER ---- */
static u32 t0d_spinland(volatile const u32 *r, u32 k)
{
    u32 t0 = rdtsc32(), d = 0;
    while (r[3] == 0xFFFFFFFFu && (d = rdtsc32() - t0) < 50000u * k) ;
    if (tl_src.wait_all) *tl_src.wait_all += d;
    return r[3] != 0xFFFFFFFFu;
}
static void t0d_clkbound(u32 k)
{
    static u32 busy;                             /* a report that timed out may still be in flight: never re-arm it */
    u32 *c = t0d_st + T_CLK, e, g0, g1, x;
    if (busy && ((volatile const u32 *)busy)[3] == 0xFFFFFFFFu) { c[4]++; return; }
    busy = 0;
    if (!(e = t0d_report(T0D_SLOT_C, &x))) { c[4]++; return; }
    if (!t0d_spinland((volatile const u32 *)e, k)) { busy = e; c[4]++; return; }
    g0 = T0D_PTIMER;
    if (!(e = t0d_report(T0D_SLOT_C, &x))) { c[4]++; return; }
    if (!t0d_spinland((volatile const u32 *)e, k)) { busy = e; c[4]++; return; }
    g1 = T0D_PTIMER;
    x = ((volatile const u32 *)e)[0];
    c[0]++; c[2] = x - g0; c[3] = g1 - x;
    if ((s32)(x - g0) >= 0 && (s32)(g1 - x) >= 0) c[1]++;
}

/* F2: sums, minima, maxima, histograms, consumers (not the rdtsc overhead calibration) */
static void t0d_clear(void)
{
    u32 i;
    for (i = 0; i < T_N; i++) if (i != T_UP2 + 5) t0d_st[i] = 0;
    for (i = 0; i < 4u * 32u; i++) t0d_cons[i] = 0;
    t0d_seqn = 0; t0d_reset = 0;
    if (t0d_on != f_on) {                        /* probes armed before a pause in measuring are stale; no frame gap */
        u32 s_, k_;
        for (s_ = 0; s_ < 3u; s_++) for (k_ = 0; k_ < 2u; k_++) t0e[s_][k_].chk = 7u;
        f_tprev = 0;
    }
    t0p_a.pv = t0p_b.pv = 0;                     /* a window of its own: no transition / prediction from before the reset */
    t0p_a.last_lat = t0p_b.last_lat = 0xFFFFFFFFu;
    f_on = t0d_on;
}

/* the atomic window: one frame end's copy of every result, read by the PC at leisure (t0d_snap_req) */
static void t0d_snapshot(void)
{
    u32 i;
    for (i = 0; i < T_N; i++) t0d_snap[i] = t0d_st[i];
    for (i = 0; i < 4u * 32u; i++) t0d_snap_cons[i] = t0d_cons[i];
    for (i = 0; i < T0D_SEQN; i++) t0d_snap_seq[i] = t0d_seq[i];
    t0d_snap_seqn = t0d_seqn; t0d_snap_req = 0;
}

/* (owner decision 1): GPU / CPU load of every published frame, the same numbers with the culler on and off */
static void t0d_gframe(u32 k)
{
    u32 *g = t0d_st + T_G, t = rdtsc32(), busy = gov_gpu_busy_last, cpu = 0, have = 0;
    g[G_FRAMES]++;
    if (f_tprev) {
        u32 per = (t - f_tprev) / k;
        if (per < 250000u) { g[G_PER_N]++; g[G_PER_US] += per; }
    }
    f_tprev = t;
    if (tl_src.cpu_last) {                       /* busy (native) + burn = the frame's CPU time at the simulated clock */
        const u32 *cl = tl_src.cpu_last;
        cpu = (cl[0] + cl[1]) / k; have = 1;
        g[G_CPU_N]++; g[G_CPU_STOCK] += cpu; g[G_CPU_NAT] += cl[0] / k;
        g[G_CPU_HIST + (cpu / 1000u > 39u ? 39u : cpu / 1000u)]++;
    }
    if (!busy) return;                           /* no GPU busy estimate yet (frame-2 markers incomplete) */
    g[G_VALID]++; g[G_BUSY] += busy; g[G_SPAN] += gov_gpu_span_last; g[G_PP] += gov_pp_us; g[G_HY] += gov_hy_us;
    g[G_BUSY_HIST + (busy / 1000u > 39u ? 39u : busy / 1000u)]++;
    if (have) {
        if (cpu * 10u > busy * 11u) g[G_CPUB]++;
        else if (busy * 10u > cpu * 11u) g[G_GPUB]++;
        else g[G_BAL]++;
    }
}

/* the asm M0_SPAN_BEGIN / _END pair (45_occ_glue.asm, only while t0d_on bit 64): one culler stretch's wall
 * TSC minus Halo's collection inside it, and the meter cycles it added */
void t0d_msp_begin(void) { DEV_SCOPE(); m_c0 = t0d_msc; m_m0 = pf_cull_cyc(); m_t0 = rdtsc32(); }
void t0d_msp_end(u32 which)
{ DEV_SCOPE();
    u32 t = rdtsc32(), col = t0d_msc - m_c0;
    if (which > 2u) return;
    m_cyc[which] += t - m_t0 - col; m_col += col;
    { s32 dm = (s32)(pf_cull_cyc() - m_m0); m_cyc[3] += dm > 0 ? (u32)dm : 0u; }   /* (the sampled leaf's estimate can step back by a few cycles) */
}
/* Halo's own BSP1 collection 0x542F0 inside occ_collect (src/occ_cull.c, only while t0d_on != 0): its wall TSC (summed in t0d_msc for the M0 spans,
 * native = wall minus the burns inside in t0d_col_cyc, the slack (a) variant) */
void t0d_col_begin(void)
{ DEV_SCOPE();
    t0d_col_t0 = rdtsc32();
    t0d_col_b0 = t0d_src.burn ? *t0d_src.burn : 0u;      /* region points inside Halo's collection burn: t0d wants it native */
}
void t0d_col_end(void)
{ DEV_SCOPE();
    u32 dt = rdtsc32() - t0d_col_t0;
    t0d_msc += dt;
    t0d_col_cyc += dt - (t0d_src.burn ? *t0d_src.burn : 0u) + t0d_col_b0;
}
static void t0d_mframe(u32 k)
{
    u32 *m = t0d_st + T_M, mt = t0d_us(pf_cull_last_cyc, k), i;   /* (latched by pf_frame: it ran before occ_publish) */
    m[M_FRAMES]++;
    if (occ_st.windows) m[M_RUN]++;
    m[M_MTR] += mt; m[M_GOV] += pf_us[PQ_CULL];
    m[M_FH] += t0d_us(m_cyc[0], k); m[M_CL] += t0d_us(m_cyc[1], k); m[M_PUB] += t0d_us(m_cyc[2], k);
    m[M_IN] += t0d_us(m_cyc[3], k); m[M_COL] += t0d_us(m_col, k);
    if (mt > m[M_MAX]) m[M_MAX] = mt;
    if (tl_src.occ_on && !*tl_src.occ_on && (mt || pf_us[PQ_CULL])) m[M_OFF]++;
    for (i = 0; i < 4u; i++) m_cyc[i] = 0;
    m_col = 0;
}

/* ---- end of frame (occ_publish, before occ_st is cleared) ---- */
static void t0d_frame(void)
{ DEV_SCOPE();
    u32 i, p, k, *c = t0d_st + T_CUM;
    if (!t0d_on && !f_ph && !t0p_a.st && !t0p_b.st) {             /* off: only a reset / the on -> 0 change (R1) */
        if (t0d_snap_req) t0d_snapshot();
        if (t0d_reset || f_on) t0d_clear();
        return;
    }
    if (f_ovh == 0xFFFFFFFFu) {                  /* rdtsc pair overhead (min of 8), subtracted from upside cycles */
        u32 m = 0xFFFFFFFFu, a, b;
        for (i = 0; i < 8u; i++) { a = rdtsc32(); b = rdtsc32(); if (b - a < m) m = b - a; }
        f_ovh = m; t0d_st[T_UP2 + 5] = m;
    }
    t0d_close(&t0p_a, t0d_st + T_PA, f_gcal, t0d_st + T_LAST + 4);
    t0d_close(&t0p_b, t0d_st + T_PB, f_gcal, t0d_st + T_LAST + 5);
    k = t0d_k();
    t0d_qframe(&t0p_a); t0d_qframe(&t0p_b);
    t0d_gframe(k);
    if (t0d_on & 64u) t0d_mframe(k);
    if (t0d_on & 1u) {
        for (p = 0; p < 4u; p++)
            for (i = 0; i < 32u; i++) if (f_seen[p] >> i & 1u) t0d_cons[p * 32u + i]++;
        for (i = 0; i < f_sn; i++) t0d_seq[i] = f_seq[i];
        t0d_seqn = f_sn;
        c[C_FRAMES]++; c[C_WINDOWS] += occ_st.windows; c[C_PTRIS] += occ_st.ptris; c[C_PTOCC] += occ_st.ptocc;
        c[C_OTESTS] += occ_st.otests; c[C_OCCL] += occ_st.occl; c[C_PTEST] += occ_st.ptest; c[C_POCC] += occ_st.pocc;
        c[C_DECN] += occ_st.decn; c[C_DECOCC] += occ_st.decocc; c[C_PTLN] += occ_st.ptln; c[C_PTLOCC] += occ_st.ptlocc;
        c[C_FXCULL] += occ_st.fxcull; c[C_SHDOCC] += occ_st.shdocc; c[C_RHID] += occ_st.rhid; c[C_CHID] += occ_st.chid;
        c[C_TSKIP] += occ_st.tskip; c[C_VTSKIP] += occ_st.vtskip;
    }
    t0d_st[T_UP + U_CH_HID_US] += t0d_us(u_cyc[0], k); t0d_st[T_UP + U_CH_ALL_US] += t0d_us(u_cyc[1], k);
    for (i = 0; i < 3u; i++) {
        t0d_st[T_UP + U_K + 5u * i + 3u] += t0d_us(u_cyc[2 + 2u * i], k);
        t0d_st[T_UP + U_K + 5u * i + 4u] += t0d_us(u_cyc[3 + 2u * i], k);
    }
    t0d_st[T_UP2 + 1] += t0d_us(u_cyc[8], k);
    for (i = 0; i < 3u; i++) t0d_st[T_UP2 + 2 + i] += t0d_us(u_cyc[9 + i], k);
    for (i = 0; i < 12u; i++) u_cyc[i] = 0;
    for (p = 0; p < 4u; p++) f_seen[p] = 0;
    f_sn = 0; f_ph = 0; f_hb = 0; f_oc = 0; f_hrb = 0xFFu;
    t0_fn++;
    if (t0d_clk_req && t0d_on) { t0d_clk_req = 0; t0d_clkbound(k); }
    if (t0d_snap_req) t0d_snapshot();
    if (t0d_reset || t0d_on != f_on) t0d_clear();  /* F2: a fresh window */
}
