/* dw_resume.c - the resume boot (#716 slice D of #659 S17; owner D-arch-227 / D-arch-228). PLAYTEST builds only (playtest and ptagent; release and telem carry none: 0 bytes).
 * #included by occ.c after dw_snap.c (the pick, the snapshot helpers and the result arrays are its). Three entry points from the asm hooks (10_core_hooks.asm), one per-frame tick from dw_snap.c rs_poll.
 *
 * WHAT IT DOES (owner D-arch-228): after a crash that left a snapshot, the next boot goes straight into the snapshot's map, restores the snapshot with Halo's own core_load, and arrives PAUSED with a
 * notice until START. No intro, no menu, no new file (the payload is read from the Z: slot, or the crash bundle's snap.bin, in place), core.bin is never touched. One resume per crash; a crash inside
 * the resumed boot's first 120 s of stable play boots normally (dw_rs_pick's rules: DW_C_RS_*).
 *   dw_rs_boot(ini)      the call at 0xBD467 (q_main_loop's prologue: after effects_initialize, before q_map_load_init 0xBD120, so before the ui map, the intro Bink and the menu; the hook ends in a jump to
 *                        0xBD120). It decides (ini resume=, default 1 in playtest, 0 in ptagent), runs dw_rs_pick(deep), and on a pick: writes the map name into main_map_name 0x2E36CD, clears 0x2E36BB (0xBD120
 *                        then takes its "load that map" branch), sets main_core_load_at_startup_req 0x2E36B7 (q_initialize_game_state turns it into main_core_load_req 0x2E36B6, which the main loop's
 *                        first pass serves), clears the intro flag 0x20F169 (the first exit to the menu must not replay the intro Bink: slice A) and sets the attract clocks. A refusal (any DW_RSR_ reason, a payload
 *                        header that does not match, resume off) is a normal boot, and a line goes into the crash's report.txt.
 *   dw_rs_name(n)        the core_load call at 0xBD6B9 (asm dw_rs_load_hook, EAX = name): the two format pushes of core_load_file's halves (0x310ED, 0x3107C) point at "%s" in this build, so the name must carry the
 *                        directory: the resume load gets the NT path minus "\??\" ("Z:\h720\snapN.bin"), every other load "d:\core\" + the stock name (a scene load, a checkpoint, a bug snapshot: as stock).
 *   dw_rs_loaded()       after that core_load: the resume load is judged by the game clock (a restored state has ticks, a fresh level has none: core_load_file's AL is not a result), the game is paused
 *                        (game_time_globals byte 2) and the notice text goes up.
 *   dw_rs_tick()         paused: the notice is refreshed, a START press (after a release) unpauses and puts the standard crash notice (dw_screen.c) up; a note when the 120 s of stable play are done.
 * dwr_r[] (xbx peek dwr_r): 0 state (0 not run, 1 resume off, 2 normal boot: the pick said no (1 = DW_RSR_*, 100 payload header, 101 no memory), 3 map only (resume=3 test), 4 load pending, 5 loaded and paused,
 *   6 running, 7 core_load did not take (the level starts fresh)), 1 reason, 2 ini value, 3 tick of dw_boot, 4 tick at the hook, 5 tick after the pick, 6 tick core_load entered, 7 tick core_load returned,
 *   8 game ticks after the load, 9 tick START, 10 tick the paused notice was first drawn, 11 snapshot seq, 12 Presents at the hook, 13 Presents at the load, 14 report note written (1 / 0), 15 tick recovered.
 * Test (ptagent only): ini resume=2 takes the newest finished slot of any boot (no crash needed: dwrs_force), resume=3 only boots into that slot's map (the stock boot-into-map path, no core_load).
 * Cost: one boot, about 70 ms of I/O on the resume path (the pick 61 ms measured in slice C), nothing per frame but a state test. SIMD: none (no loop of any size: a few string copies). */
#if defined(PLAYTEST)
#pragma GCC push_options
#pragma GCC optimize("Os,no-tree-vectorize")
#ifdef PTAGENT
#define DWR_DEF 0u
#else
#define DWR_DEF 1u
#endif
#define DWR_PAD0      0x276A5Cu                  /* gamepad_state: 4 pads, stride 0x28; +0x18 digital ticks (byte i = button i, 4 = START, 5 = BACK, as the XInput bit order) */
#define DWR_HOLD_MS   120000u                    /* the paused hold ends by itself after this (no pad connected: the game must not stay held forever) */
#define DWR_NSTATE    0u
#define DWR_REASON    1u
#define DWR_TRY       0x7E7E7E7Eu                /* DW_C_RS_LAST while a pick is running */
#define DWR_STR_TRY   102u
#define DWR_STR_NOMEM 101u
#define DWR_STR_HDR   100u
u32 dwr_r[16];
static u32 rs_took, rs_up, rs_seen_stable, rs_mode;
static char rs_nm[96], rs_tx[360], rs_id[16];
static const char *const rs_why[15] = { "ok", "no arena", "no crash before this boot", "this crash was already resumed", "crashed inside a resumed boot", "no Z:", "no memory", "no snapshot",
                                         "old snapshot format", "snapshot of another build", "bundle names another crash", "map file missing", "snapshot size wrong", "read failed", "checksum differs" };

static u32 rs_ms(void) { return *(volatile u32 *)kx_export(156); }
static u32 rs_crash_boot(void)                          /* this boot follows a crash whose report this boot wrote: its folder is the note's home */
{
    const u32 *w = (const u32 *)dw_base; u32 k;
    if (!dw_base || !w[DW_C_FIRES / 4u] || w[DW_C_FIRE_BOOT / 4u] + 1u != w[DW_C_BOOTSEQ / 4u] || w[DW_C_RESULT / 4u] != DW_RR_OK) return 0;
    for (k = 0; k < 16u; k++) rs_id[k] = ((const char *)(w + DW_C_LASTID / 4u))[k];
    rs_id[15] = 0;
    return rs_id[0] != 0;
}
static void rs_note(u8 *e)                              /* rs_tx .. e = one line: appended to D:\crashes\<id>\report.txt (the report says what the boot did with the snapshot) */
{
    void *h; u32 n, at[2];
    dwr_r[14] = 0;
    if (!rs_crash_boot()) return;
    *e++ = '\n';
    n = dw_path(dw_pa, rs_id, "report.txt");
    hg_hold++;
    if (fx_open(dw_pa, n, &h, 0xC0100000u, 1, 0x60, 0x80) >= 0) {
        at[0] = sn_fsize(h); at[1] = 0;
        if (at[0] && at[0] < 0x100000u && fx_io(h, 1, rs_tx, (u32)(e - (u8 *)rs_tx), at) && fx_flush(h)) dwr_r[14] = 1;
        fx_close(h);
    }
    hg_hold--;
}
/* Halo's own pause (0xD04E0) and unpause (0xD0B20): game_time_update 0xFA920 gates on byte +1 (active), +2 is the paused flag. Same here, so the game time really stops. */
static u32 rs_held;
static void rs_hold(u8 *g) { if (!g[2]) { if (*g) g[1] = 0; g[2] = 1; } rs_held = 1; }
static void rs_release(u8 *g) { if (rs_held) { if (*g) g[1] = 1; g[2] = 0; rs_held = 0; } }
static u8 *rs_begin(const char *s) { return dw_ps((u8 *)rs_tx, s); }
static u8 *rs_kv(u8 *d, const char *k, u32 v) { d = dw_ps(d, k); return dw_pn(d, v); }

/* the call at 0xBD467 (asm dw_rs_boot_hook) */
void dw_rs_boot(const u8 *ini)
{
    u32 *const w = (u32 *)dw_base; u32 on, r, i, k; u8 *d; char *mm = (char *)0x2E36CDu;
    for (i = 0; i < 16u; i++) dwr_r[i] = 0;
    rs_took = 0; rs_up = 0; rs_seen_stable = 0;
    dwr_r[3] = dw_base ? w[DW_C_BOOT_TICK / 4u] : 0; dwr_r[4] = rs_ms(); dwr_r[12] = hg_beat;
    on = bg_key(ini, "resume=", DWR_DEF);
    dwr_r[2] = on;
#ifndef PTAGENT
    if (on > 1u) on = 1u;                                          /* the force / map-only tests are ptagent's */
#endif
    rs_mode = on;
    if (!on || !dw_base) { dwr_r[DWR_NSTATE] = 1; return; }
    dwrs_force = on >= 2u;
    if (w[DW_C_RS_LAST / 4u] == DWR_TRY) {                         /* the last boot died inside the pick (before it could write its reason): refuse once, never the same pick twice */
        w[DW_C_RS_LAST / 4u] = DWR_STR_TRY; dwr_r[DWR_NSTATE] = 2; dwr_r[DWR_REASON] = DWR_STR_TRY; dwr_r[5] = rs_ms();
        d = rs_begin("resume: normal boot, the previous boot died inside the snapshot pick"); rs_note(d);
        return;
    }
    w[DW_C_RS_LAST / 4u] = DWR_TRY;                                /* try-marker; dw_rs_pick overwrites it with its reason when it returns */
    r = dw_rs_pick(1u);
    dwr_r[5] = rs_ms(); dwr_r[11] = dwrs_r[2];
    if (!r) w[DW_C_RS_LAST / 4u] = DWR_TRY;                        /* (the marker stays up through the header read below) */
    if (!r) {                                                     /* the payload's own header: the build string the stock validate compares (+0x104 against 0x1F7230) */
        void *h; static u8 *hb;
        if (!hb) { u32 a = (u32)dv_pool_alloc(0x1000u + 4096u); if (a) hb = (u8 *)((a + 4095u) & ~4095u); }
        r = DWR_STR_NOMEM;
        if (hb) {
            u32 at[2]; at[0] = dwrs_poff; at[1] = 0; r = DWR_STR_HDR; hg_hold++;
            if (fx_open(dwrs_path, fx_len(dwrs_path), &h, 0x80100000u, 1, 0x60, 0x80) >= 0) {
                if (fx_io(h, 0, hb, 0x14Cu, at)) {
                    const char *a = (const char *)hb + 0x104, *b = (const char *)0x1F7230u;
                    for (k = 0; k < 64u && a[k] == b[k] && a[k]; k++) ;
                    if (a[k] == b[k]) r = 0;
                }
                fx_close(h);
            }
            hg_hold--;
        }
    }
    dwr_r[DWR_REASON] = r;
    w[DW_C_RS_LAST / 4u] = r;
    d = rs_begin("resume: ");
    if (r) {
        dwr_r[DWR_NSTATE] = 2;
        d = dw_ps(d, "normal boot, reason "); d = dw_pn(d, r); d = dw_ps(d, " ("); d = dw_ps(d, r < 15u ? rs_why[r] : r == DWR_STR_NOMEM ? "no memory" : "payload header differs from this build"); d = dw_ps(d, ")");
        d = rs_kv(d, " pick_ms=", dwr_r[5] - dwr_r[4]);
        rs_note(d);
        return;
    }
    {   const char *m = dwrs_map; char *p = mm; u32 st = 0;       /* main_map_name: the header's name is the game's own (a path name stays as it is; a bare leaf gets levels\<leaf>\<leaf>) */
        for (i = 0; m[i]; i++) if (m[i] == '\\' || m[i] == '/') st = 1;
        if (!st) { for (i = 0; "levels\\"[i]; i++) *p++ = "levels\\"[i]; for (i = 0; m[i]; i++) *p++ = m[i]; *p++ = '\\'; }
        for (i = 0; m[i]; i++) *p++ = m[i];
        *p = 0;
    }
    *(volatile u8 *)0x2E36BB = 0;                                  /* 0xBD120's third branch: load main_map_name directly */
    *(volatile u8 *)0x20F169 = 0;                                  /* the intro is over: skip the intro Bink and its init thread (also on the first exit to the menu) */
    *(volatile u32 *)0x2E440C = dwr_r[4];                          /* attract clocks (the gate is closed anyway: 0x2E4068 stays 0 until the ui map loads) */
    *(volatile u32 *)0x2E4570 = dwr_r[4];
    if (rs_mode == 3u) {                                           /* test: the stock boot-into-map path only */
        dwr_r[DWR_NSTATE] = 3;
        d = dw_ps(d, "map only (test) "); d = dw_ps(d, dwrs_map); rs_note(d);
        return;
    }
    dw_rs_commit();                                                /* before any load: this crash is used, the 120 s counter starts */
    *(volatile u8 *)0x2E36B7 = 1;                                  /* main_core_load_at_startup_req -> main_core_load_req in q_initialize_game_state */
    rs_took = 1; dwr_r[DWR_NSTATE] = 4;
    dw_nstate = 2;                                                 /* the standard crash notice waits for START (dw_rs_tick re-arms it) */
    d = dw_ps(d, "resuming map "); d = dw_ps(d, dwrs_map); d = rs_kv(d, " snapshot seq ", dwr_r[11]); d = dw_ps(d, " from "); d = dw_ps(d, dwrs_path);
    d = rs_kv(d, " boot_to_hook_ms=", dwr_r[4] - dwr_r[3]); d = rs_kv(d, " pick_ms=", dwr_r[5] - dwr_r[4]); d = rs_kv(d, " presents=", hg_beat);
    rs_note(d);
}

/* the core_load call at 0xBD6B9 (asm dw_rs_load_hook): the full name the format "%s" takes */
const char *dw_rs_name(const char *n)
{
    u32 i = 0;
    if (rs_took == 1u) {
        const char *p = dwrs_path + 4;                             /* "\??\Z:\h720\snap1.bin" -> "Z:\h720\snap1.bin" (the XAPI form) */
        rs_took = 2u; dwr_r[6] = rs_ms(); dwr_r[13] = hg_beat;
        while (*p && i < sizeof rs_nm - 1u) rs_nm[i++] = *p++;
        rs_nm[i] = 0;
        return rs_nm;
    }
    { const char *p = "d:\\core\\"; while (*p) rs_nm[i++] = *p++; }
    while (*n && i < sizeof rs_nm - 1u) rs_nm[i++] = *n++;
    rs_nm[i] = 0;
    return rs_nm;
}

/* after the core_load: judged by the clock, then paused */
void dw_rs_loaded(void)
{
    u8 *const g = *(u8 *const *)0x2F8CA0; u8 *d; u32 ticks;
    if (rs_took != 2u) return;
    rs_took = 3u;
    dwr_r[7] = rs_ms();
    ticks = g ? *(const u32 *)(g + 0xC) : 0;
    dwr_r[8] = ticks;
    d = rs_begin("resume: ");
    if (!ticks) {                                                  /* core_load_file refused (validate: scenario, spawn count, build) or could not open: the level starts at its beginning. Never retried */
        dwr_r[DWR_NSTATE] = 7;
        d = dw_ps(d, "core_load did not take (fresh level)"); d = rs_kv(d, " load_ms=", dwr_r[7] - dwr_r[6]); rs_note(d);
        dw_nstate = 1;                                             /* the crash notice goes up as for a normal recovered boot */
        return;
    }
    rs_hold(g);                                                    /* paused: the game time does not run until START */
    dwr_r[DWR_NSTATE] = 5; rs_up = 0;
    d = dw_ps(d, "snapshot restored, paused until START"); d = rs_kv(d, " game_ticks=", ticks); d = rs_kv(d, " load_ms=", dwr_r[7] - dwr_r[6]);
    d = rs_kv(d, " hook_to_loaded_ms=", dwr_r[7] - dwr_r[4]); d = rs_kv(d, " boot_to_loaded_ms=", dwr_r[7] - dwr_r[3]); d = rs_kv(d, " presents=", hg_beat);
    rs_note(d);
}

static void rs_text(const char *a, const char *b, u32 ms)       /* the overlay text a + b (UTF-16 in g_pt_ntext), shown for ms */
{
    u16 *t; u32 i = 0, k;
    if (!dw_pt_ntext || !dw_pt_nuntil) return;
    t = (u16 *)dw_pt_ntext;
    for (k = 0; a[k] && i < 62u; k++) t[i++] = (u16)(u8)a[k];
    for (k = 0; b && b[k] && i < 63u; k++) t[i++] = (u16)(u8)b[k];
    t[i] = 0;
    *(volatile u32 *)dw_pt_nuntil = rs_ms() + ms;
}

/* per governed frame (dw_snap.c rs_poll) */
void dw_rs_tick(void)
{
    u32 *const w = (u32 *)dw_base; u32 st = dwr_r[DWR_NSTATE], k, down = 0;
    u8 *const g = *(u8 *const *)0x2F8CA0;
    if (rs_took == 1u && !*(volatile u8 *)0x2E36B6 && !*(volatile u8 *)0x2E36B7) {  /* (0x2E36B7 becomes 0x2E36B6 at the end of q_initialize_game_state, after the map load's own frames) */            /* the core_load request is gone and the resume load never took the name: expire the swap, a later scene / checkpoint load is stock */
        u8 *d;
        rs_took = 0; dwr_r[DWR_NSTATE] = 7; dw_nstate = 1;
        d = rs_begin("resume: core_load was never served, swap dropped"); rs_note(d);
    }
    if (rs_held && st != 5u && g) rs_release(g);                   /* the state left "paused" by any path (a test poke of dwr_r[0], a failure): the game is never left held */
    if (st == 5u && g) {
        if (!rs_held || !g[2]) rs_hold(g);                         /* held: nothing else may run the game time before START */
        if (!dwr_r[10]) dwr_r[10] = rs_ms();
        rs_text("CRASH RECOVERED - PRESS START ", rs_id[0] ? rs_id : 0, 1500u);
        for (k = 0; k < 4u; k++) if (*(volatile u8 *)(DWR_PAD0 + 0x28u * k + 0x18u + 4u)) down = 1;
        if (!down) rs_up = 1;
        if ((down && rs_up) || rs_ms() - dwr_r[7] > DWR_HOLD_MS) {      /* START pressed after it was seen released; or no pad ever came: the hold ends after DWR_HOLD_MS */
            u8 *d;
            rs_release(g); dwr_r[DWR_NSTATE] = 6; dwr_r[9] = rs_ms();
            rs_text("", 0, 0u);                                    /* the paused text goes out; the standard notice follows */
            if (rs_crash_boot()) { const struct dw_rec *r = (const struct dw_rec *)((const u8 *)w + DW_OFF_RECORD + DW_REC_HDR); dw_notice_arm(rs_id, r->cause); }
            d = rs_begin("resume: START pressed, running"); d = rs_kv(d, " ms_since_loaded=", dwr_r[9] - dwr_r[7]); rs_note(d);
        }
        return;
    }
    if (st == 6u && !rs_seen_stable && w[DW_C_RS_STABLE / 4u]) {   /* the 120 s of stable play (dw_snap.c rs_poll) */
        u8 *d;
        rs_seen_stable = 1; dwr_r[15] = rs_ms();
        d = rs_begin("resume: recovered (120 s of stable play)"); rs_note(d);
    }
}
#pragma GCC pop_options
#endif
