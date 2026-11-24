/* cv0.c - culler v2 stage V0 (docs/modules/culler.md V0 / decision D11). TELEM builds only (telem / study /
 * ptagent): #included by occ.c after t0d.c (it reuses t0d's fence probe t0d_report, its PTIMER / window words and gs_ns_us);
 * release and playtest have none of it (the asm points and the C scopes compile out). Nothing runs while the PC poke cv0_on is
 * 0: the asm points test it first, every scope tests its bit.
 *
 * cv0_on bits:
 *   1  COST SPLIT. Every culler entry point opens an EXCLUSIVE-time scope (CV_SCOPE in occ*.c, cv_enter / cv_leave below: the TSC
 *      since the last switch goes to the category that was running, so nested scopes never double count). The walk of BSP1's
 *      surface lists (Halo's 0x54010 with our callbacks, the range walk SEAM depends on, design F6) is bracketed in asm
 *      (45_occ_glue.asm occ_src_cpu -> cv0_walk). The per-triangle raster inside the BSP occluder draw is the existing TELEM
 *      counter occ_rast_cyc (one rdtsc pair per triangle, every telem build). Folded per frame at occ_publish into V_CAT (us/16
 *      sums) + the meter parts (occ_st.c_bsp / c_scn / c_hiz / c_env, cyc_r + cyc_t = gov_meter[0] = the 106a CULL bucket) +
 *      a per-frame total histogram and a per-frame raster-share histogram (what HYBRID removes: CV_BSP + CV_SCN, design §8.2).
 *      Not scoped (asm or tiny): clr_fix (41_clear.asm), the culler's asm glue, occ_publish's own bookkeeping.
 *   2  GPU AT E. Per frame N: the CPU's linear push position (pbj_track's lap accounting) at every GPU phase marker of window 0
 *      (gpu_mark), right before D3D Present (index 26) and right after it (27); four GET_REPORT fences on slots 0x680 + set*4 + k
 *      (k 0 = gm_post of N, 1 = right before Present, 2 = right after Present, 3 = E of N+1; 4 record sets, registry in
 *      40_gpu_timing.asm). At E (CALL render_windows @0xBCCC9, T0d point (b)) of N+1: GET (pbj_gpos: a GET inside an index copy
 *      maps to its JUMP word) and the kicked PUT are read once (MMIO) and placed against N's marker positions -> V_POS
 *      (0 idle = GET == PUT, 1 still before N's first marker, 2 + k = inside N's phase k, k 26 = Present's own packets (flip +
 *      FLIP_STALL), 27 = after Present (N+1's pushes before E)); the kicked backlog PUT - GET in bytes -> V_BEH. When the E
 *      report has landed (polled at every E and publish, given up after CV_AGE frames): the measured fence latency at E
 *      L = stamp(E) - PTIMER at submit (-> V_LAT, today's order: behind N's flip stall), the D-STALL estimate
 *      Lnd = max(0, stamp(before Present) - PTIMER at submit) (-> V_LND: what L would be with the stall moved behind the E pass,
 *      decision D2; the flip packets themselves are a few us and not added), N's flip + stall = stamp(after) - stamp(before)
 *      (V_STALL), N's GPU tail after gm_post = stamp(before Present) - stamp(gm_post) (V_TAIL, the V5 slot's gain), and the
 *      CPU slack from E to the frame's first occ_cull_ranges (wall TSC: at g_slow_pm 1910 the wall IS the stock simulation)
 *      -> ready-at-cull_ranges counts for L and Lnd (design §13 V0 gate "E-readiness with D-STALL >= 90 %").
 *      D-STALL itself is NOT switched (no SetRenderTarget before Present): RE-2 (D3D use between Present and E) and RE-3 (the MSAA
 *      Present path) are open and present_hook draws / switches after Present, so it is not a safe unattended poke .
 *   Classes (index c of every per-class block): the LAST published frame's load class, the T0d-2 rule (cpu busy + burn vs the
 *   busy model's GPU busy, +-10 %): 0 CPU-bound, 1 GPU-bound, 2 balanced, 3 no estimate.
 * Results: cv0_st[V_N] (u32, APPEND-ONLY layout below; tools/hw.py cv0_decode reads it, tests/emu_t0d.py checks it). Pokes:
 * cv0_reset (1 = clear at the next frame end, then 0; also done when cv0_on changes), cv0_hold (1 = from the next frame end on
 * nothing is folded into cv0_st: one consistent window for the reader, no 4 KB snapshot copy; the meters keep running; 0 = fold
 * again: reset first for a fresh window). cv0_held = 1 once the hold took effect.
 * Cost when on: bit 1 = 2 rdtsc per culler entry (~150-400 entries a frame in battle, ~10-30 us); bit 2 = 4 reports + 30 small
 * C calls + 2 MMIO reads a frame. Telem only. */
#include "../helpers.h"
#define CV_K          24u                  /* categories (CV_* in occ.c, append only) */
#define CV_SLOT0      0x680u               /* registry: 0x680..0x68F = CV_SLOT0 + set * 4 + k */
#define CV_SETS       4u
#define CV_NPOS       30u                  /* 0 idle, 1 before N, 2 + k (k = 0..27) */
#define CV_NPUT       28u                  /* 0..25 GM markers, 26 before Present, 27 after Present */
#define CV_AGE        4u                   /* frames before an unlanded record is given up */
#define CV_DEV        ((u32 *)GC_DEV)            /* the static device (= *0x192390 on HW; gpu_ctx.c) */

enum {  /* cv0_st[] layout: APPEND ONLY (tools/hw.py CV0_*; tests/emu_t0d.py "cv0") */
    V_FRAMES,                              /* frames folded with bit 1 and a culler window */
    V_CAT,                                 /* [CV_K] exclusive us/16 per category (index CV_*) */
    V_RAST = V_CAT + CV_K,                 /* us/16: raster inside the BSP occluder draw (occ_rast_cyc delta; inside CV_BSP) */
    V_CBSP, V_CSCN, V_CHIZ, V_CENV,        /* us/16: the meter's own parts (occ_st.c_bsp / c_scn / c_hiz / c_env) */
    V_MTR,                                 /* us/16: the meter cyc_r + cyc_t (gov_meter[0], 106a CULL) */
    V_TOT_HIST,                            /* [40] per-frame total of the categories, 0.25 ms bins (native) */
    V_RS_HIST = V_TOT_HIST + 40,           /* [20] per-frame raster share (CV_BSP + CV_SCN) / total, 5 % bins */
    V_TOT_MAX = V_RS_HIST + 20,            /* max per-frame total (us) */
    V_WIN, V_RTRIS, V_PTRIS,               /* sums: culler windows, occluder triangles rasterized, level triangles tested */
    V_FR_SPARE,
    V_POS = V_FR_SPARE + 1,                /* [4][CV_NPOS] GPU position at E (bit 2) */
    V_LAT = V_POS + 4 * CV_NPOS,           /* [4][40] measured fence latency at E, 1 ms bins */
    V_LND = V_LAT + 160,                   /* [4][40] D-STALL estimate, 1 ms bins */
    V_STALL = V_LND + 160,                 /* [40] N's flip + stall (after - before Present), 0.5 ms bins */
    V_TAIL = V_STALL + 40,                 /* [40] N's GPU tail after gm_post (before Present - gm_post), 0.25 ms bins */
    V_BEH = V_TAIL + 40,                   /* [4][32] kicked backlog at E (PUT - GET), 16 KB bins */
    V_PC = V_BEH + 128,                    /* [4][CV0C_N] per-class counters (CV0C_* below) */
    V_GEN = V_PC + 64,                     /* [16] CV0G_* below */
    V_SLK = V_GEN + 16,                    /* [4][40] E -> first cull_ranges wall slack, 1 ms bins */
    V_TL = V_SLK + 160,                    /* [32]  CPU stage timeline (bit 2), wall us since the previous frame's
                                            * after-Present point, sums: 0..25 GM markers (window 0), 26 before Present, 27 after Present
                                            * (= the frame), 28 E, 29 BSP1 surface list known (occ_frame after Halo's 0x542F0: the
                                            * earliest N+1 occluder list), 30 first occ_cull_ranges, 31 spare */
    V_TLN = V_TL + 32,                     /* [32] samples per timeline point */
    V_N = V_TLN + 32
};
enum { CV0C_E, CV0C_RES, CV0C_NEVER, CV0C_PREFLIP, CV0C_IDLE, CV0C_LSUM, CV0C_LNDSUM, CV0C_SLK_N, CV0C_SLK_SUM, CV0C_RDY, CV0C_RDY_ND, CV0C_TAILSUM, CV0C_TAIL_N,
       CV0C_STALLSUM, CV0C_ORDER, CV0C_LMAX, CV0C_N };
enum { CV0G_ARMED, CV0G_BUSY, CV0G_NOE, CV0G_REFUSED, CV0G_NOPOS, CV0G_GCAL, CV0G_K, CV0G_PM, CV0G_CLS, CV0G_NOREC, CV0G_FRAMES2, CV0G_SPARE };
typedef char cv0_layout_check[(V_RAST == 25 && V_TOT_HIST == 31 && V_POS == 96 && V_LAT == 216 && V_PC == 744 && CV0C_N == 16 &&
                               V_GEN == 808 && V_SLK == 824 && V_TL == 984 && V_N == 1048 && CV_K == 24) ? 1 : -1];

u32 cv0_on;                                /* PC poke, 0 = off (default) */
u32 cv0_reset;                             /* PC poke: 1 = clear every result at the next frame end; back to 0 */
u32 cv0_hold, cv0_held;                    /* PC poke: 1 = freeze cv0_st at the next frame end (cv0_held = 1 then) */
u32 cv0_st[V_N];
u32 cv0_cyc[CV_K];                         /* this frame's exclusive TSC per category (index 0 = outside: never counted) */
static u32 cv_cur, cv_t, cv_w, cv_walk_p = 0xFFu, cv_rast0, cv_f_on;
static void cv_book(u32 t, u32 w)
{
    if (cv_cur) { cull_time[0] += t - cv_t; cull_time[1] += w - cv_w; }
    cv_w = w;
}
static u32 cv_cls = 3u;                    /* the last published frame's load class */
static u32 cv_gcal = 1024u, cv_pm = 1000u;

/* ---- bit 1: exclusive scopes ---- */
void cv_ranges_hit(u32 t);
void cv_frame_hit(u32 t);
u32 cv_enter(u32 c)
{
    u32 t = rdtsc32(), p = cv_cur;
    cv_book(t, gpu_wait_clock());
    if (p) cv0_cyc[p] += t - cv_t;
    cv_t = t; cv_cur = c < CV_K ? c : 0u;
    if (c == CV_RANGES) cv_ranges_hit(t);
    else if (c == CV_FRAME) cv_frame_hit(t);
    return p;
}
void cv_leave(u32 *pp)
{
    u32 t, p = *pp;
    if (p == 0xFFu) return;
    t = rdtsc32();
    cv_book(t, gpu_wait_clock());
    if (cv_cur) cv0_cyc[cv_cur] += t - cv_t;
    cv_t = t; cv_cur = p;
}
void cv0_walk(u32 on)                      /* asm: around Halo's 0x54010 walk in occ_src_cpu */
{
    if (on) { cv_walk_p = (cv0_on & 1u) ? cv_enter(CV_WALK) : 0xFFu; return; }
    cv_leave(&cv_walk_p); cv_walk_p = 0xFFu;
}
static u32 cv_us16(u32 cyc, u32 k) { return cyc > 0x0FFFFFFFu ? 0xFFFFFFFFu / k : cyc * 16u / k; }
static void cv_hist(u32 *h, u32 v, u32 bin, u32 n) { u32 b = v / bin; h[b >= n ? n - 1u : b]++; }
static void cv_split_frame(u32 k)
{
    u32 i, tot = 0, ras, *s = cv0_st, r = occ_rast_cyc - cv_rast0;
    cv_rast0 = occ_rast_cyc;
    if (!occ_st.windows) { for (i = 0; i < CV_K; i++) cv0_cyc[i] = 0; return; }
    s[V_FRAMES]++;
    for (i = 1; i < CV_K; i++) { s[V_CAT + i] += cv_us16(cv0_cyc[i], k); tot += cv0_cyc[i]; }
    ras = cv0_cyc[CV_BSP] + cv0_cyc[CV_SCN];
    s[V_RAST] += cv_us16(r, k);
    s[V_CBSP] += cv_us16(occ_st.c_bsp, k); s[V_CSCN] += cv_us16(occ_st.c_scn, k);
    s[V_CHIZ] += cv_us16(occ_st.c_hiz, k); s[V_CENV] += cv_us16(occ_st.c_env, k);
    s[V_MTR] += cv_us16(occ_st.cyc_r + occ_st.cyc_t, k);
    s[V_WIN] += occ_st.windows; s[V_RTRIS] += occ_st.rtris; s[V_PTRIS] += occ_st.ptris;
    cv_hist(s + V_TOT_HIST, tot / k, 250u, 40u);
    if (tot / k > s[V_TOT_MAX]) s[V_TOT_MAX] = tot / k;
    {   u32 a = ras, b = tot;                                   /* (no 64-bit divide: scale both down) */
        while (b > 0x01000000u) { a >>= 4; b >>= 4; }
        cv_hist(s + V_RS_HIST, b ? a * 100u / b : 0u, 5u, 20u); }
    for (i = 0; i < CV_K; i++) cv0_cyc[i] = 0;
}

/* ---- bit 2: GPU position at E, fence latencies ---- */
struct cvr { u32 st, iss, e[4], g0[4], cls, slk, fn; };    /* st: 0 free, 1 open (frame N's reports), 2 E issued, 3 draining; fn = frame of E */
static struct cvr cvr[CV_SETS];
static u32 cv_seq, cv_fn, cv_open = 0xFFu, cv_erec = 0xFFu;     /* record of this frame (POST / P0 / P1), the one with the last E */
static u32 cv_put[CV_NPUT], cv_putm, cv_pput[CV_NPUT], cv_pputm;   /* linear Put at the markers: this frame, frame N */
static u32 cv_te, cv_tcr;                                 /* TSC at E, at the frame's first cull_ranges after E (0 none) */
static u32 cv_cur_e = 0xFFu;                              /* the record whose E ran this frame */
static u32 cv_tp1, cv_tlm;                                /* TSC after the last Present (0 none); timeline points taken this frame */
static void cv_tl(u32 i, u32 t)                           /* one timeline point (first per frame), wall us since the last Present */
{
    u32 k = tl_src.tsc_per_us && *tl_src.tsc_per_us ? *tl_src.tsc_per_us : 733u;
    if (!cv_tp1 || (cv_tlm >> i & 1u) || !(cv0_on & 2u) || cv0_held) return;
    cv_tlm |= 1u << i; cv0_st[V_TL + i] += (t - cv_tp1) / k; cv0_st[V_TLN + i]++;
}

static u32 cv_lin_w(const u32 *dev) { pbj_track(dev); return pbj_lap + (dev[0] - dev[4]); }
static u32 cv_ts(u32 e) { return ((volatile const u32 *)e)[0]; }
static u32 cv_ok(const struct cvr *r)                    /* every report it issued has landed (slots may be re-armed) */
{
    u32 k;
    for (k = 0; k < 4u; k++) if ((r->iss >> k & 1u) && !gown_landed(r->e[k])) return 0;
    return 1;
}
static u32 cv_rec(void)                                  /* this frame's record, opened at its first report */
{
    struct cvr *r;
    u32 s;
    if (cv_open != 0xFFu) return cv_open;
    s = cv_seq % CV_SETS; r = &cvr[s];
    if (r->st == 3u && cv_ok(r)) r->st = 0;
    if (r->st == 1u) { cv0_st[V_GEN + CV0G_NOE]++; r->st = cv_ok(r) ? 0u : 3u; }   /* (opened, never got its E) */
    if (r->st) { cv0_st[V_GEN + CV0G_BUSY]++; return 0xFFu; }
    r->st = 1; r->iss = 0; r->slk = 0xFFFFFFFFu; cv_seq++;
    cv0_st[V_GEN + CV0G_ARMED]++;
    return cv_open = s;
}
static void cv_report(u32 k)             /* k 0 / 1 may open this frame's record; 2 only completes an open one */
{
    u32 s = k < 2u ? cv_rec() : cv_open, e, g0;
    struct cvr *r;
    if (s == 0xFFu) return;
    r = &cvr[s];
    if (!(e = t0d_report(CV_SLOT0 + s * 4u + k, &g0))) { cv0_st[V_GEN + CV0G_REFUSED]++; return; }
    r->e[k] = e; r->g0[k] = g0; r->iss |= 1u << k;
}
static void cv_put_at(u32 i) { cv_put[i] = cv_lin_w(CV_DEV); cv_putm |= 1u << i; }
static void cv_resolve(struct cvr *r)
{
    u32 *pc = cv0_st + V_PC + r->cls * CV0C_N, tE = cv_ts(r->e[3]), g = r->g0[3], L, Lnd = 0, p0, p1;
    pc[CV0C_RES]++;
    L = gs_ns_us(tE - g, cv_gcal);
    pc[CV0C_LSUM] += L; if (L > pc[CV0C_LMAX]) pc[CV0C_LMAX] = L;
    cv_hist(cv0_st + V_LAT + r->cls * 40u, L, 1000u, 40u);
    if (r->iss & 2u) {
        p0 = cv_ts(r->e[1]);
        if ((s32)(p0 - g) > 0) Lnd = gs_ns_us(p0 - g, cv_gcal);
        if ((s32)(tE - p0) < 0) pc[CV0C_ORDER]++;
        if (r->iss & 1u) {
            u32 tl = (s32)(p0 - cv_ts(r->e[0])) > 0 ? gs_ns_us(p0 - cv_ts(r->e[0]), cv_gcal) : 0;
            pc[CV0C_TAILSUM] += tl; pc[CV0C_TAIL_N]++; cv_hist(cv0_st + V_TAIL, tl, 250u, 40u);
        }
        if (r->iss & 4u) {
            p1 = cv_ts(r->e[2]);
            if ((s32)(p1 - p0) < 0 || (s32)(tE - p1) < 0) pc[CV0C_ORDER]++;
            else { u32 sl = gs_ns_us(p1 - p0, cv_gcal); pc[CV0C_STALLSUM] += sl; cv_hist(cv0_st + V_STALL, sl, 500u, 40u); }
            if ((s32)(p1 - g) > 0) pc[CV0C_PREFLIP]++;             /* the GPU had not passed N's flip when E was submitted */
        }
    } else Lnd = L;                                             /* (no stamp before Present: no estimate, take L) */
    pc[CV0C_LNDSUM] += Lnd;
    cv_hist(cv0_st + V_LND + r->cls * 40u, Lnd, 1000u, 40u);
    if (r->slk != 0xFFFFFFFFu) {
        pc[CV0C_SLK_N]++; pc[CV0C_SLK_SUM] += r->slk; cv_hist(cv0_st + V_SLK + r->cls * 40u, r->slk, 1000u, 40u);
        if (L <= r->slk) pc[CV0C_RDY]++;
        if (Lnd <= r->slk) pc[CV0C_RDY_ND]++;
    }
}
static void cv_poll(void)                                /* resolve every waiting record whose E report landed */
{
    u32 s;
    for (s = 0; s < CV_SETS; s++) {
        struct cvr *r = &cvr[s];
        if (r->st != 2u) { if (r->st == 3u && cv_ok(r)) r->st = 0; continue; }
        if (gown_landed(r->e[3])) { if (cv_ok(r)) { cv_resolve(r); r->st = 0; } continue; }
    }
}
static void cv_age(void)                                 /* frame end: give up records waiting too long */
{
    u32 s;
    for (s = 0; s < CV_SETS; s++) {
        struct cvr *r = &cvr[s];
        if (r->st == 2u && cv_fn - r->fn > CV_AGE) { cv0_st[V_PC + r->cls * CV0C_N + CV0C_NEVER]++; r->st = 3; }
    }
}
void cv_frame_hit(u32 t) { cv_tl(29, t); }              /* occ_frame: Halo's BSP1 surface list (0x542F0) of this frame exists */
void cv_ranges_hit(u32 t)                                /* first occ_cull_ranges after E (bit 1 or 2) */
{
    cv_tl(30, t);
    if (cv_te && !cv_tcr) cv_tcr = t ? t : 1u;
}

/* asm points: (g_slow_pm, g_gcal, g_tl_burn) like T0D_PT; only while cv0_on != 0 */
void cv0_mark(u32 m)                                     /* gpu_mark (every GPU phase marker, any flavour of stats) */
{ DEV_SCOPE();
    if (!(cv0_on & 2u) || cv0_held || m > 25u) return;
    if (m < 25u && (T0D_WIN_INDEX != 0 || T0D_WIN_MIRROR != 0)) return;   /* window 0 only (PRESENT: once a frame) */
    if (m == 22u) cv_report(0);                          /* GM_POST: N's tail starts here */
    cv_put_at(m); cv_tl(m, rdtsc32());
}
void cv0_pt_p0(u32 pm, u32 gcal, u32 burn)               /* right before D3D Present */
{ DEV_SCOPE();
    (void)burn;
    if (!(cv0_on & 2u) || cv0_held) return;
    cv_pm = pm < 1000u ? 1000u : pm; if (gcal) cv_gcal = gcal;
    cv_put_at(26); cv_tl(26, rdtsc32()); cv_report(1);
}
void cv0_pt_p1(u32 pm, u32 gcal, u32 burn)               /* right after D3D Present */
{ DEV_SCOPE();
    u32 i;
    (void)pm; (void)gcal; (void)burn;
    if (!(cv0_on & 2u) || cv0_held) return;
    cv_report(2); cv_put_at(27);
    {   u32 t = rdtsc32(); cv_tl(27, t); cv_tp1 = t; cv_tlm = 0; }
    for (i = 0; i < CV_NPUT; i++) cv_pput[i] = cv_put[i];
    cv_pputm = cv_putm; cv_putm = 0;
    cv_erec = cv_open; cv_open = 0xFFu;                  /* E of the next frame completes this record */
}
void cv0_pt_e(u32 pm, u32 gcal, u32 burn)                /* E = CALL render_windows @0xBCCC9 (t0d_rw) */
{ DEV_SCOPE();
    const u32 *dev = CV_DEV;
    u32 g, put, lin_g, lin_p, pos, i, c = cv_cls, *s = cv0_st, e, g0;
    struct cvr *r;
    (void)pm; (void)burn;
    if (!(cv0_on & 2u) || cv0_held) return;
    if (gcal) cv_gcal = gcal;
    cv_poll();
    if (T0D_DESC0_PLAYER == -1 || T0D_DESC0_OVL) { cv_erec = 0xFFu; return; }
    cv_te = rdtsc32(); cv_tcr = 0; cv_tl(28, cv_te);
    s[V_PC + c * CV0C_N + CV0C_E]++;
    pbj_track(dev);
    g = *(volatile const u32 *)(dev[0x2304u / 4u] + 0x44u) | 0x80000000u;      /* one GET read (MMIO) */
    put = *(volatile const u32 *)(dev[0x2304u / 4u] + 0x40u) | 0x80000000u;    /* the kicked PUT */
    if (g == put) { pos = 0; s[V_PC + c * CV0C_N + CV0C_IDLE]++; lin_g = lin_p = 0; }
    else {
        lin_g = pbj_lin(dev, pbj_gpos_at(g)); lin_p = pbj_lin(dev, put);
        if (!cv_pputm) { pos = 0xFFu; s[V_GEN + CV0G_NOPOS]++; }
        else {
            pos = 1;                                      /* before every marker of N: still in N-1 */
            for (i = 0; i < CV_NPUT; i++) if ((cv_pputm >> i & 1u) && (s32)(lin_g - cv_pput[i]) >= 0) pos = 2u + i;
        }
        cv_hist(s + V_BEH + c * 32u, (s32)(lin_p - lin_g) > 0 ? lin_p - lin_g : 0u, 16384u, 32u);
    }
    if (pos < CV_NPOS) s[V_POS + c * CV_NPOS + pos]++;
    if (cv_erec == 0xFFu) { s[V_GEN + CV0G_NOREC]++; return; }
    r = &cvr[cv_erec]; cv_erec = 0xFFu;
    if (r->st != 1u) return;
    if (!(e = t0d_report(CV_SLOT0 + (u32)(r - cvr) * 4u + 3u, &g0))) { s[V_GEN + CV0G_REFUSED]++; r->st = cv_ok(r) ? 0u : 3u; return; }
    r->e[3] = e; r->g0[3] = g0; r->iss |= 8u; r->cls = c; r->st = 2; r->fn = cv_fn;
    cv_cur_e = (u32)(r - cvr);
}

static void cv_frame_reset(void)                         /* a fresh window: records in flight are drained, never counted */
{
    u32 s_;
    for (s_ = 0; s_ < CV_SETS; s_++) if (cvr[s_].st) cvr[s_].st = cv_ok(&cvr[s_]) ? 0u : 3u;
    cv_open = cv_erec = cv_cur_e = 0xFFu; cv_putm = cv_pputm = 0; cv_te = cv_tcr = 0; cv_tp1 = 0; cv_tlm = 0;
}
static void cv_clear(void)
{
    u32 i;
    for (i = 0; i < V_N; i++) cv0_st[i] = 0;
    cv0_reset = 0; cv_f_on = cv0_on; cv_rast0 = occ_rast_cyc;
}
/* occ_publish (frame end, before occ_st is cleared) */
void cv0_frame(void)
{ DEV_SCOPE();
    u32 k = tl_src.tsc_per_us && *tl_src.tsc_per_us ? *tl_src.tsc_per_us : 733u, i;
    {   /* Present totals beside the hook, including work that delays it.
         * No GPU execution-time claim: a later GEAA push-buffer wait stays a GEAA wait. */
        static u32 prev[2];
        u32 w = tl_us(cull_time[1] - prev[1]), wall = tl_us(cull_time[0] - prev[0]), cpu = wall > w ? wall - w : 0u;
        prev[0] = cull_time[0]; prev[1] = cull_time[1];
        if (cv0_on & 1u) {
            seam_culler[0] = 1; seam_culler[1]++;
            seam_culler[3] += cpu; seam_culler[4] += w;
            seam_culler[7] = cpu; seam_culler[8] = w;
        }
    }
    if (cv0_reset || cv0_on != cv_f_on) { cv_clear(); cv_frame_reset(); }
    if (cv0_hold) cv0_held = 1;
    if (cv0_held) {                                      /* frozen window: drop this frame's numbers, keep the records moving */
        if (!cv0_hold) cv0_held = 0;
        cv_rast0 = occ_rast_cyc; for (i = 0; i < CV_K; i++) cv0_cyc[i] = 0;
        cv_cur_e = 0xFFu; cv_te = 0; cv_tcr = 0;
        return;
    }
    if (cv0_on & 1u) cv_split_frame(k); else { cv_rast0 = occ_rast_cyc; for (i = 0; i < CV_K; i++) cv0_cyc[i] = 0; }
    if (cv0_on & 2u) {
        if (cv_cur_e != 0xFFu && cv_te) {                /* this frame's E: its slack to the first cull_ranges */
            struct cvr *r = &cvr[cv_cur_e];
            if (r->st == 2u && cv_tcr) r->slk = (cv_tcr - cv_te) / k;
        }
        cv_cur_e = 0xFFu; cv_te = 0; cv_tcr = 0;
        cv_fn++; cv_poll(); cv_age();
        {   u32 busy = gov_gpu_busy_last, cpu = tl_src.cpu_last ? (tl_src.cpu_last[0] + tl_src.cpu_last[1]) / k : 0;
            cv_cls = !busy || !cpu ? 3u : cpu * 10u > busy * 11u ? 0u : busy * 10u > cpu * 11u ? 1u : 2u; }
        cv0_st[V_GEN + CV0G_FRAMES2]++;
        cv0_st[V_GEN + CV0G_GCAL] = cv_gcal; cv0_st[V_GEN + CV0G_K] = k; cv0_st[V_GEN + CV0G_PM] = cv_pm; cv0_st[V_GEN + CV0G_CLS] = cv_cls;
    }
}
