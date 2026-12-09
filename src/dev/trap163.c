/* Camera-cluster trap (FLIGHTREC: telem/study), armed by t163_on.
 * render_portal_flood 0x532E0 indexes by cluster and faults at 0x533DA on an
 * out-of-range UI BSP cluster. Snapshot after render_camera_cluster_update
 * 0x531B0 (CALL 0x5D9A8 in render_player_window); validate before
 * render_visibility_build 0x539C0 (CALL 0x5D4AB in render_window).
 * t163_inr brackets render_windows. Main-window cluster changes are suspect;
 * mirror window 0x5DB75 legitimately uses its own cluster.
 * Camera cluster is [0x2FEDC4], BSP pointer [0x39BE58], cluster count BSP+0x134.
 * On an invalid cluster, capture pointers, stack and writer history, then set -1
 * for stock's camera-outside path: 0x539C0 marks all clusters visible and
 * 0x53540 skips the flood. Known cluster writers: 0x531E1, 0x53210, 0x5DB5F,
 * 0x5DB7F; BSP writers: 0x58D87, 0x58492. Site 7 is t163_force. Changes with
 * no matching writer identify an alias, DMA or another-thread write.
 * t163_load records map/BSP loads during rendering. Captures enter the crash
 * breadcrumb ring immediately and D:\debug.log at Present, at most once per
 * 60 Presents and t163_logmax reports per boot. */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("no-tree-vectorize")
#define T163_CL    (*(volatile s32 *)0x2FEDC4u)       /* camera cluster (render_camera_cluster_update 0x531B0) */
#define T163_BSP   (*(volatile u32 *)0x39BE58u)       /* the loaded structure BSP */
#define T163_FRAME (*(volatile u32 *)0x1F8C70u)       /* Presents since boot (Halo's own counter; the breadcrumbs' frame) */
#define T163_MIRROR_RET 0x5DB7Au                      /* render_window's return address: mirror window (CALL @0x5DB75) */
#define T163_MAIN_RET   0x5DBACu                      /* main window (CALL @0x5DBA7) */
#define T163_MAGIC 0x33363154u                        /* '' */
/* capture kinds (bits) */
#define T163_K_OOR     1u                             /* cluster != -1 and >= the BSP's cluster count (the state) */
#define T163_K_BSP     2u                             /* [0x39BE58] differs from the snapshot after 0x531B0 */
#define T163_K_CL      4u                             /* [0x2FEDC4] differs from the snapshot in the main window */
#define T163_K_UNREAD  8u                             /* the BSP pointer is null / its header unreadable (nothing to clamp: 0x539C0 reads it) */
#define T163_K_LOADINR 0x10u                          /* a map load / BSP switch ran while render_windows was running */
/* t163_st (APPEND ONLY; read with xbx peek) */
enum { T163_WIN, T163_SNAPS, T163_CAPS, T163_OOR, T163_BSPCH, T163_CLCH, T163_MIRROR, T163_CLAMP, T163_NOSNAP, T163_WLOGS,
       T163_LOADS, T163_LOADINR, T163_LOGS, T163_LOGSKIP, T163_RENDERS, T163_FORCED, T163_ST_N };
#define T163_CN 8u                                    /* capture ring */
#define T163_CW 48u                                   /* dwords per capture (layout: t163_cap, read with xbx ram) */
#define T163_WN 32u                                   /* writer ring */
#define T163_LN 8u                                    /* load ring */
u32 t163_on;                                          /* poke: 1 = armed */
u32 t163_inr;                                         /* 1 while render_windows runs (armed frames; asm t163_rw) */
u32 t163_force, t163_force_cl = 11u;                  /* poke: the next t163_force checked windows see cluster t163_force_cl (test) */
u32 t163_logmax = 16u;                                /* debug.log reports per boot */
u32 t163_st[T163_ST_N];
u32 t163_snap[8];                                     /* valid, presents, frame, bsp before, bsp after, cluster, count, window seq */
u32 t163_seq;                                         /* checked windows (sequence number) */
u32 t163_cap[T163_CN][T163_CW], t163_ci;              /* captures (t163_ci = total; slot = n & 7) */
u32 t163_wring[T163_WN][4], t163_wi;                  /* writes: site | inr << 8, value, frame, presents */
u32 t163_wlast[8][4];                                 /* last write per site: value, frame, presents, log number (0 = none) */
u32 t163_lring[T163_LN][6], t163_li;                  /* loads: reason | inr << 8, presents, frame, bsp, cluster, render seq */
u32 t163_logged, t163_logp;                           /* captures already in debug.log, Presents of the last report */

void t163_wlog(u32 site, u32 value)                   /* asm writer stubs (armed only): the store is done */
{
    u32 *e = t163_wring[t163_wi++ & (T163_WN - 1u)], n = ++t163_st[T163_WLOGS];
    e[0] = site | t163_inr << 8; e[1] = value; e[2] = T163_FRAME; e[3] = telem_presents;
    if (site < 8u) { t163_wlast[site][0] = value; t163_wlast[site][1] = e[2]; t163_wlast[site][2] = e[3]; t163_wlast[site][3] = n; }
}
/* the newest logged write among sites [lo, hi] (and 7, the forced cluster, for the cluster sites): its site, 0 = none */
static u32 t163_newest(u32 lo, u32 hi, u32 force)
{
    u32 s, best = 0, bn = 0;
    for (s = lo; s <= hi; s++) if (t163_wlast[s][3] > bn) { bn = t163_wlast[s][3]; best = s; }
    if (force && t163_wlast[7][3] > bn) best = 7;
    return best;
}
static u32 t163_count(u32 bsp)                        /* the cluster count, 0xFFFFFFFF = no / unreadable BSP */
{
    if (!bsp || (bsp != t163_snap[4] && !tl_readable(bsp + 0x134u, 4))) return 0xFFFFFFFFu;
    return *(volatile u32 *)(bsp + 0x134u);
}
static void t163_capture(u32 kind, const u32 *sp, u32 caller, u32 bsp, s32 cl, u32 cnt, u32 action)
{
    u32 *c = t163_cap[t163_ci & (T163_CN - 1u)], i, ws, wb, unl = 0;
    for (i = 0; i < T163_CW; i++) c[i] = 0;
    c[0] = T163_MAGIC; c[1] = kind; c[2] = telem_presents; c[3] = T163_FRAME; c[4] = fr_game_ticks; c[5] = t163_seq; c[6] = caller;
    c[7] = t163_inr; for (i = 0; i < 7u; i++) c[8 + i] = t163_snap[i];
    c[15] = bsp; c[16] = (u32)cl; c[17] = cnt; c[18] = action;
    ws = t163_newest(1, 4, 1); wb = t163_newest(5, 6, 0);       /* who wrote the values the compare sees? */
    /* bit 0 / 1: the cluster / BSP pointer the compare sees is not the newest logged write's value (or it changed since the
     * snapshot and no write was logged at all): an alias / DMA / other-thread write. bit 2 / 3: no write of it logged yet. */
    if (!ws) unl |= 4u | (kind & T163_K_CL ? 1u : 0u); else if (t163_wlast[ws][0] != (u32)cl) unl |= 1u;
    if (!wb) unl |= 8u | (kind & T163_K_BSP ? 2u : 0u); else if (t163_wlast[wb][0] != bsp) unl |= 2u;
    c[19] = unl; c[20] = ws; c[21] = t163_wlast[ws][0]; c[22] = t163_wlast[ws][1]; c[23] = t163_wlast[ws][2];
    c[24] = wb; c[25] = t163_wlast[wb][0]; c[26] = t163_wlast[wb][1]; c[27] = t163_wlast[wb][2];
    c[28] = t163_wi; c[29] = t163_li; c[30] = t163_st[T163_RENDERS]; c[31] = fr_current;
    for (i = 0; i < 16u; i++) c[32 + i] = sp ? sp[i] : 0;
    t163_ci++; t163_st[T163_CAPS]++;
}
void t163_snapshot(u32 bsp_before)                    /* asm, right after CALL 0x531B0 */
{
    u32 bsp = T163_BSP;
    t163_snap[0] = 1; t163_snap[1] = telem_presents; t163_snap[2] = T163_FRAME; t163_snap[3] = bsp_before; t163_snap[4] = bsp;
    t163_snap[5] = (u32)T163_CL; t163_snap[6] = bsp && tl_readable(bsp + 0x134u, 4) ? *(volatile u32 *)(bsp + 0x134u) : 0xFFFFFFFFu;
    t163_snap[7] = t163_seq; t163_st[T163_SNAPS]++;
}
/* asm, before CALL 0x539C0. sp = the stack at the call site (for the dump), caller = render_window's return address.
 * Returns the capture kind (0 = clean): the asm puts a breadcrumb in the crash-log ring. */
u32 t163_check(const u32 *sp, u32 caller)
{
    u32 bsp, cnt, kind = 0, action = 0; s32 cl;
    t163_seq++; t163_st[T163_WIN]++;
    if (t163_force) {                                 /* test: an out-of-range cluster written here, logged as site 7 */
        t163_force--; t163_st[T163_FORCED]++;
        T163_CL = (s32)t163_force_cl; t163_wlog(7, t163_force_cl);
    }
    bsp = T163_BSP; cl = T163_CL; cnt = t163_count(bsp);
    if (cnt == 0xFFFFFFFFu) kind |= T163_K_UNREAD;
    else if (cl != -1 && (u32)cl >= cnt) kind |= T163_K_OOR;
    if (!t163_snap[0]) t163_st[T163_NOSNAP]++;
    else {
        if (bsp != t163_snap[4]) kind |= T163_K_BSP;
        if ((u32)cl != t163_snap[5]) { if (caller == T163_MIRROR_RET) t163_st[T163_MIRROR]++; else kind |= T163_K_CL; }
    }
    if (!kind) return 0;
    if (kind & T163_K_OOR) t163_st[T163_OOR]++;
    if (kind & T163_K_BSP) t163_st[T163_BSPCH]++;
    if (kind & T163_K_CL) t163_st[T163_CLCH]++;
    if (cl != -1 && !(kind & T163_K_UNREAD)) {        /* the guard: stock's camera-outside path for this window */
        T163_CL = -1; action = 1; t163_st[T163_CLAMP]++;
    }
    t163_capture(kind, sp, caller, bsp, cl, cnt, action);
    return kind;
}
void t163_load(u32 reason)                            /* fr_load: 1 map load (after map_load), 2 BSP switch (after the switch) */
{
    u32 *e, sp;
    if (!t163_on) return;
    e = t163_lring[t163_li++ & (T163_LN - 1u)];
    e[0] = reason | t163_inr << 8; e[1] = telem_presents; e[2] = T163_FRAME; e[3] = T163_BSP; e[4] = (u32)T163_CL; e[5] = t163_st[T163_RENDERS];
    t163_st[T163_LOADS]++;
    if (t163_inr) {
        __asm__ volatile("movl %%esp, %0" : "=r"(sp));
        t163_st[T163_LOADINR]++;
        t163_capture(T163_K_LOADINR | reason << 8, (const u32 *)sp, 0, T163_BSP, T163_CL, t163_count(T163_BSP), 0);
    }
}
/* every Present (telem_net_tick): the captures not yet written -> one D:\debug.log report (text) */
static const char *const t163_kn[] = { "OOR", "BSP_CHANGED", "CLUSTER_CHANGED", "BSP_UNREADABLE", "LOAD_IN_RENDER" };
static const char *const t163_cn[T163_CW] = {
    "magic", "kind", "presents", "frame", "ticks", "window", "caller", "in_render", "snap_valid", "snap_presents", "snap_frame",
    "snap_bsp_before", "snap_bsp", "snap_cluster", "snap_count", "bsp", "cluster", "count", "clamped", "unlogged", "cl_site",
    "cl_value", "cl_frame", "cl_presents", "bsp_site", "bsp_value", "bsp_frame", "bsp_presents", "wring_i", "lring_i", "renders",
    "fr_current" };
void t163_tick(void)
{
    u8 *d; u32 k = 0, cap = 0x4000u - 128u, n, i, j;
    if (t163_logged == t163_ci) return;
    if (t163_ci - t163_logged > T163_CN) t163_logged = t163_ci - T163_CN;   /* (older ones were overwritten: the PC reader counts them) */
    if (t163_logp && telem_presents - t163_logp < 60u) return;
    d = tl_src.crash_buf ? *tl_src.crash_buf : 0;
    if (!d || fx_busy || t163_st[T163_LOGS] >= t163_logmax) { t163_st[T163_LOGSKIP]++; t163_logged = t163_ci; return; }
    k = tl_fstr(d, cap, k, "BUG-046 TRAP (task 163a) build ");
    if (tl_src.tag) for (i = 0; i < 23u && tl_src.tag[i]; i++) d[k++] = (u8)tl_src.tag[i];
    k = tl_fhex(d, cap, k, " presents=", telem_presents); k = tl_fhex(d, cap, k, " captures=", t163_ci);
    k = tl_fstr(d, cap, k, "\r\nst");
    for (i = 0; i < T163_ST_N; i++) k = tl_fhex(d, cap, k, " ", t163_st[i]);
    for (n = t163_logged; n != t163_ci; n++) {
        const u32 *c = t163_cap[n & (T163_CN - 1u)];
        k = tl_fhex(d, cap, k, "\r\n\r\ncapture ", n); k = tl_fstr(d, cap, k, ":");
        for (i = 0; i < 5u; i++) if (c[1] >> i & 1u) { k = tl_fstr(d, cap, k, " "); k = tl_fstr(d, cap, k, t163_kn[i]); }
        for (i = 1; i < 32u; i++) {
            char nm[24]; const char *s = t163_cn[i];
            nm[0] = (i % 6u) == 1u ? '\n' : ' '; for (j = 0; s[j] && j < 21u; j++) nm[1 + j] = s[j];
            nm[1 + j] = '='; nm[2 + j] = 0;
            k = tl_fhex(d, cap, k, nm, c[i]);
        }
        if (c[19] & 1u) k = tl_fstr(d, cap, k, "\r\nNOTE: the cluster value is not the newest logged writer's: an alias / DMA / other-thread write");
        if (c[19] & 2u) k = tl_fstr(d, cap, k, "\r\nNOTE: the BSP pointer is not the newest logged writer's: an alias / DMA / other-thread write");
        k = tl_fstr(d, cap, k, "\r\nstack");
        for (i = 32u; i < T163_CW; i++) k = tl_fhex(d, cap, k, " ", c[i]);
    }
    k = tl_fstr(d, cap, k, "\r\n\r\nwriters (site value frame presents n): 1 531E1 2 53210 3 5DB5F 4 5DB7F 5 58D87 6 58492 7 forced");
    for (i = 1; i < 8u; i++) {
        k = tl_fhex(d, cap, k, "\r\n ", i);
        for (j = 0; j < 4u; j++) k = tl_fhex(d, cap, k, " ", t163_wlast[i][j]);
    }
    k = tl_fstr(d, cap, k, "\r\nwrite ring (oldest -> newest: site|inr<<8 value frame presents)");
    for (i = 0; i < T163_WN; i++) {
        const u32 *e = t163_wring[(t163_wi + i) & (T163_WN - 1u)];
        if (!e[0]) continue;
        k = tl_fhex(d, cap, k, "\r\n ", e[0]); for (j = 1; j < 4u; j++) k = tl_fhex(d, cap, k, " ", e[j]);
    }
    k = tl_fstr(d, cap, k, "\r\nload ring (oldest -> newest: reason|inr<<8 presents frame bsp cluster renders)");
    for (i = 0; i < T163_LN; i++) {
        const u32 *e = t163_lring[(t163_li + i) & (T163_LN - 1u)];
        if (!e[0]) continue;
        k = tl_fhex(d, cap, k, "\r\n ", e[0]); for (j = 1; j < 6u; j++) k = tl_fhex(d, cap, k, " ", e[j]);
    }
    d[k++] = '\r'; d[k++] = '\n';
    t163_logged = t163_ci; t163_logp = telem_presents;
    if (fx_log_write("\\??\\D:\\debug.log", d, k, 0x4000u, 0) == 1u) t163_st[T163_LOGS]++; else t163_st[T163_LOGSKIP]++;
}
#pragma GCC pop_options
