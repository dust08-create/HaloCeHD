/* Included by playtest, ptagent, telem and study builds.
 * hang.c - BOOT-ATTEMPT GUARD + HEARTBEAT WATCHDOG. Dev flavours only (PLAYTEST / TELEM: playtest, ptagent, telem, study);
 * release has none of it (retail stays tight). #included by occ.c after fsx.c (fx_* file layer, fx_ldp, fx_busy).
 *
 * 1. Boot guard (hg_boot, from asm ini_load: kernel_init, after the ini is read and D: is remapped, BEFORE the cold-boot trap on
 *    HalReturnToFirmware and before any patch of Halo, so a quick reboot from here is a plain launch of Halo; NOT of the kernel, which
 *    keeps a previous mod image's memory expansion across a quick reboot). D:\h720boot.flg (struct bg_rec)
 *    names the image that is attempting a boot ("<leaf>|<tag>", state 1) and the image known to be bad. At boot:
 *      - my own attempt is still pending (it never reached healthy) -> I am bad;
 *      - the pending attempt is good.xbe's (the fallback failed too) -> clear the record, COLD reset to the dashboard ;
 *      - I am bad: launch good.xbe (same folder; not when I am good.xbe or it is missing), with the record at state 0 so the
 *        fallback starts fresh; else clear the record and cold-reset to the dashboard (a dashboard that autoboots me gets a fresh
 *        try: never a tight loop). At most ONE hop per boot; a launch that returns just boots on (guard off).
 *        the dashboard is reached by the SMC cold reset (`reset` = smc_reset_polled), never by a quick reboot: the kernel
 *        survives a quick reboot, so after any 'X' / launch_net chain it still carries the PREVIOUS mod image's memory expansion
 *        (10_core_hooks.asm patch_mem_limit_signature: MmAllocateContiguousMemory's 64 MB limit widened) and the dashboard, then the
 *        title it launches, would run on it (Hardware: the next dev.xbe boot came up corrupted, hard reset). good.xbe is a mod image
 *        too (InitFlags 0x4 cleared, the same expansion): its quick launch stays.
 *      - otherwise: write my pending attempt and boot. hg_tick clears it (state 0) once healthy: >= 60 s since boot, >= 600 Presents
 *        and a map load or a core load done (a sweep's scene restore is Halo's core_load; it needs the map loaded, and the
 *        menu load already counts as a map load). A new tag (every deploy) is never "known bad".
 *      - hg_planned (asm telem_file_tick before an INTENDED reboot: PC 'X' = agent launch_net / deploy_net, PC cmd 5
 *        reboot): my attempt ends as BG_PLANNED (state 2, not pending), so a relaunch before healthy is not a failed boot. The
 *        unplanned ones keep counting: crash-catcher relaunch, the emergency 'E' 'X' / 'E' 'B', the watchdog reset, a power cycle. #150: after healthy only a CRASH-MARKED end strikes (hg_crashed: the crash catcher writes state 3 before its relaunch): 2 in a row (forgiven after 300 s up) = bad, good.xbe too (-> dashboard). Power-off, dashboard exit, the 'E' 'X' relaunch and the watchdog reset (DPC: no file write; it ends at the dashboard) carry no mark: no strike. hg_planned after healthy writes state 2.
 *    D: unusable / file unwritable / ini boot_guard=0 -> no guard at all.
 * 2. Watchdog (hg_dpc, a 1 s periodic kernel timer DPC armed here): hg_beat (every Present, hg_tick) must advance; before the first Present it counts from arm time with hg_limit * 12 (#160: a stall in early boot resets too). While a known long
 *    stall runs (hg_hold: map_load, the dev core-slot copy; fx_busy: a mod file call; Halo's core_save / core_load / precache bytes)
 *    the limit is HG_HOLDX times longer. Not advanced for hg_limit s (ini hang_s, default 10, 0 = off): the catcher's record
 *    (FLIGHTREC: telem_hang_rec, code HANG) and the catcher's polled SMC reset. The DPC reads memory only: no D3D / game / file call.
 *    The timer object lives in the image: hg_stop cancels it before any quick reboot (asm telem_kexec). */
#if defined(PLAYTEST) || defined(TELEM)
#pragma GCC push_options
#pragma GCC optimize("Os")
#pragma GCC target("no-sse,no-mmx")       /* the DPC and the boot path: integer only (no FPU state to save) */
#pragma GCC optimize("no-tree-vectorize")
#define HG_KS     __attribute__((stdcall))
#define HG_HOLDX  6u
#define BG_MAGIC  0x47423748u              /* 'H7BG' */
#define BG_ID     40u
#define BG_PLANNED 2u                      /* the attempt ended in a planned relaunch (hg_planned): not pending */
#define BG_CRASH  3u                       /* healthy, then the crash catcher relaunched (hg_crashed): the only end that takes a strike */
struct bg_rec { u32 magic, state; char cur[BG_ID], bad[BG_ID]; u32 strikes; };   /* 92 B; an older 88 B record reads as torn = cleared once */
u32 hg_beat, hg_hold, hg_limit, hg_idle, hg_last, hg_fired, hg_armed, hg_reset;   /* hg_reset = asm smc_reset_polled */
u32 bg_on, bg_st;                          /* bg_on: 1 pending written (hg_tick clears it), 2 healthy written, 3 planned written; bg_st: last boot decision (tests) */
u32 hg_coreld;                             /* Halo core_load calls this boot (asm core_load hooks) */
static u32 bg_t0;
static struct bg_rec bg_r;
static char bg_me[BG_ID];
static u32 hg_timer[10] __attribute__((aligned(8))), hg_dpco[8];
static const char bg_path[] = "\\??\\D:\\h720boot.flg", bg_good[] = "\\??\\D:\\good.xbe";
#ifdef FLIGHTREC
void telem_hang_rec(u32 beat, u32 idle);
#endif
static u32 bg_tick(void) { return *(volatile u32 *)kx_export(156); }   /* KeTickCount (ms) */
/* key=<digits> at a line start of the (cleaned) ini text; def when absent */
static u32 bg_key(const u8 *b, const char *key, u32 def)
{
    u32 i, v;
    while (*b) {
        for (i = 0; key[i] && b[i] == (u8)key[i]; i++) ;
        if (!key[i]) { for (v = 0, b += i; *b >= '0' && *b <= '9'; b++) v = v * 10u + (*b - '0'); return v; }
        while (*b && *b++ != 0x0A) ;
    }
    return def;
}
static u32 bg_eq(const char *a, const char *b) { while (*a && *a == *b) a++, b++; return *a == *b; }
static u32 bg_fb(const char *s) { const char *p = "good.xbe|"; while (*p) if (*s++ != *p++) return 0; return 1; }   /* the fallback's id */
void HG_KS hg_dpc_entry(void *dpc, void *ctx, void *a1, void *a2);
static u32 bg_write(void)
{
    void *h; u32 ok = 0;
    bg_r.magic = BG_MAGIC;
    if (fx_open(bg_path, sizeof bg_path - 1u, &h, 0x40100000u, 5 /* FILE_OVERWRITE_IF */, 0x60, 0x80) >= 0) {
        ok = fx_io(h, 1, &bg_r, sizeof bg_r, 0) && fx_flush(h);
        fx_close(h);
    }
    return ok;
}
void hg_stop(void);
static void hg_arm(void);
static void bg_launch(const char *name)                                     /* D:\<name>: a mod image (same memory setup) */
{
    u8 *pg = fx_ldp(0, 0, name); u32 lim = hg_limit;
    if (!pg) return;
    *(u8 **)kx_export(164) = pg;                                              /* LaunchDataPage */
    hg_stop();                                                                /* #183: no timer object of this image alive across the quick reboot */
    ((void (HG_KS *)(u32))kx_export(49))(2);                                  /* HalReturnToFirmware(quick reboot): not trapped yet */
    *(u8 **)kx_export(164) = 0;                                               /* (returned: boot on) */
    hg_limit = lim; hg_arm();                                                 /* ... and guarded again */
}
static void hg_arm(void)
{
    if (!hg_limit || hg_armed || !kx_has(113) || !kx_has(107) || !kx_has(150) || !kx_has(97) || !kx_has(137)) return;
    ((void (HG_KS *)(void *, u32))kx_export(113))(hg_timer, 0);              /* KeInitializeTimerEx (notification) */
    ((void (HG_KS *)(void *, void *, void *))kx_export(107))(hg_dpco, (void *)hg_dpc_entry, 0);   /* KeInitializeDpc */
    hg_armed = 1;
    ((u8 (HG_KS *)(void *, long long, u32, void *))kx_export(150))(hg_timer, -10000000LL, 1000u, hg_dpco);   /* KeSetTimerEx: 1 s, every 1 s */
}
/* asm ini_load (kernel_init, once): ini = the cleaned ini text, tag = BUILD_TAG (ends at ')' or NUL), reset = smc_reset_polled */
void hg_boot(const u8 *ini, const char *tag, u32 reset)
{
    struct fx_astr *img = (struct fx_astr *)kx_export(326); u32 i, k = 0, cut = 0, mine, good = 0, fl, same;
    void *h;
    if (hg_reset) return;
    hg_reset = reset; bg_t0 = bg_tick();
    hg_limit = bg_key(ini, "hang_s=", 10u); if (hg_limit > 600u) hg_limit = 600u;
    hg_arm();                                                                 /* #183: armed before the flag-file I/O (a hung open / read / write is caught too) */
    if (!bg_key(ini, "boot_guard=", 1u) || fx_dmap_state == 3u || !img || !img->buf || !img->len) { bg_st = 1; goto arm; }
    for (i = 0; i < img->len; i++) if (img->buf[i] == '\\') cut = i + 1u;
    for (i = cut; i < img->len && k < BG_ID - 12u; i++) { char c = img->buf[i]; bg_me[k++] = c >= 'A' && c <= 'Z' ? (char)(c | 0x20) : c; }
    bg_me[k++] = '|';
    for (i = 0; tag[i] && tag[i] != ')' && k < BG_ID - 1u; i++) bg_me[k++] = tag[i];
    bg_me[k] = 0;
    mine = bg_fb(bg_me);
    if (fx_open(bg_path, sizeof bg_path - 1u, &h, 0x80100000u, 1, 0x60, 0x80) >= 0) { if (fx_rd(h, &bg_r, sizeof bg_r) != sizeof bg_r) bg_r.magic = 0; fx_close(h); }
    if (bg_r.magic != BG_MAGIC) for (i = 0; i < sizeof bg_r; i++) ((u8 *)&bg_r)[i] = 0;
    bg_r.cur[BG_ID - 1u] = 0; bg_r.bad[BG_ID - 1u] = 0;
    fl = bg_fb(bg_r.cur); same = bg_eq(bg_r.cur, bg_me); if (!same) bg_r.strikes = 0;
    if (bg_r.state == 1u && same) for (i = 0; i < BG_ID; i++) bg_r.bad[i] = bg_me[i];      /* my attempt never got healthy */
    else if (bg_r.state == 1u && fl && !mine) { bg_st = 4; goto dash; }                                   /* the fallback failed too */ else if (bg_r.state == BG_CRASH && same && ++bg_r.strikes >= 2u) for (i = 0; i < BG_ID; i++) bg_r.bad[i] = bg_me[i];   /* #150: a crash-marked end after healthy (good.xbe too): 2 in a row = bad */
    if (bg_eq(bg_r.bad, bg_me)) {
        if (!mine && fx_open(bg_good, sizeof bg_good - 1u, &h, 0x80100000u, 1, 0x60, 0x80) >= 0) { fx_close(h); good = 1; }
        if (good) {
            bg_r.state = 0; bg_r.cur[0] = 0; bg_st = 3;
            if (bg_write()) bg_launch("good.xbe");
            goto arm;                                                         /* (not written / returned: boot on, unguarded) */
        }
        bg_st = 5;
dash:   for (i = 0; i < sizeof bg_r; i++) ((u8 *)&bg_r)[i] = 0;
        if (bg_write() && hg_reset) ((void (*)(void))hg_reset)();           /* cold reset -> dashboard (never returns on HW) */
        goto arm;
    }
    bg_r.state = 1; for (i = 0; i < BG_ID; i++) bg_r.cur[i] = bg_me[i];
    if (bg_write()) { bg_on = 1; bg_st = 2; } else bg_st = 6;
arm: ;
}
/* asm dbg_present_tick (game thread, every Present): the heartbeat; the healthy mark once */
void hg_tick(void)
{ DEV_SCOPE();
    hg_beat++;
    if (bg_on == 1u && hg_beat >= 600u && (pbc_mapgen >= 2u || hg_coreld) && bg_tick() - bg_t0 >= 60000u) { bg_on = 2; bg_r.state = 0; bg_write(); } else if (bg_on == 2u && bg_r.strikes && bg_tick() - bg_t0 >= 300000u) { bg_r.strikes = 0; bg_write(); }   /* stable: forgiven */
}
static void bg_end(u32 st, u32 strikes) { bg_on = 3; bg_r.state = st; bg_r.strikes = strikes; bg_write(); }   /* this attempt's last record */
/* asm telem_file_tick, right before an intended reboot (PC 'X' -> telem_kexec, PC cmd 5 -> cold_boot_handler; game thread) */
void hg_planned(void)
{
    if (bg_on - 1u > 1u) return;                                   /* no attempt of mine on record. After healthy too (#150): state 2 tells the next boot this was no crash */
    bg_end(BG_PLANNED, 0);
}
/* telem_relaunch_arm, when the crash catcher (asm crash_filter, game thread, PASSIVE) relaunches: after the healthy mark, record the crash so the next boot takes a strike.
 * Skipped with a mod file call in flight (a write there could hang). The watchdog DPC cannot (DISPATCH: no file call; its reset ends at the dashboard, no loop) */
void hg_crashed(void)
{
    if (bg_on == 2u && !fx_busy && !((u8 (*)(void))kx_export(103))()) bg_end(BG_CRASH, bg_r.strikes);   /* (103 = KeGetCurrentIrql: only at PASSIVE) */
}
/* KDPC DeferredRoutine (DISPATCH level), once a second */
void HG_KS hg_dpc_entry(void *dpc, void *ctx, void *a1, void *a2)
{ DEV_SCOPE();
    u32 b = hg_beat, lim;
    (void)dpc; (void)ctx; (void)a1; (void)a2;
    if (!hg_limit) return;
    if (b != hg_last) { hg_last = b; hg_idle = 0; return; }
    lim = hg_limit * 12u;                                           /* #160: before the first Present it counts from arm time, limit x12 (default 120 s) */
    if (b) lim = (hg_hold || fx_busy || *(volatile u8 *)0x2E36B5 || *(volatile u8 *)0x2E36B6 || *(volatile u8 *)0x2E2CE0) ? hg_limit * HG_HOLDX : hg_limit;   /* held: core_save / core_load / precache */
    if (++hg_idle < lim) return;
    hg_fired++;
#ifdef FLIGHTREC
    telem_hang_rec(b, hg_idle);
#endif
    if (hg_reset) __asm__ volatile("cli; wbinvd; jmp *%0" :: "r"(hg_reset) : "memory");
}
/* asm telem_kexec (before a quick reboot: the kernel survives it, the timer object in this image does not) */
void hg_stop(void)
{
    hg_limit = 0;
    if (!hg_armed) return;
    hg_armed = 0;
    ((u8 (HG_KS *)(void *))kx_export(97))(hg_timer);                         /* KeCancelTimer */
    ((u8 (HG_KS *)(void *))kx_export(137))(hg_dpco);                         /* KeRemoveQueueDpc */
}
#pragma GCC pop_options
#endif
