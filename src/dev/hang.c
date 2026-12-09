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
 *        unplanned ones keep counting: crash-catcher relaunch, the watchdog reset, a power cycle. #150: after healthy only a CRASH-MARKED end strikes (hg_crashed: the crash catcher writes state 3 before its relaunch): 2 in a row (forgiven after 300 s up) = bad, good.xbe too (-> dashboard). Power-off, dashboard exit and the watchdog reset (clock ISR: no file write; it ends at the dashboard) carry no mark: no strike. hg_planned after healthy writes state 2.
 *    D: unusable / file unwritable / ini boot_guard=0 -> no guard at all.
 * 2. Watchdog (#184, D-arch-44: hg_isr on the kernel clock interrupt, IDT 0x30 = IRQ0, 1 kHz; one mechanism, no timer / DPC any more): hg_isr counts KeTickCount and calls hg_sec once per 1000 ms, so a CPU stuck at DISPATCH_LEVEL (a DPC never returns, a spin at IRQL 2) still gets reset: a DPC could not run there. NOT covered (docs/modules/crash.md): a spin with interrupts off (IF=0), a CPU frozen on a bus / MMIO access to a wedged GPU, code that never drops below the clock IRQL.
 *    hg_beat (every Present, hg_tick) must advance; before the first Present it counts from arm time with min(hg_limit, HG_PRE_S = 8 s) (#160 / #671: a stall in early boot resets too, and the screen is never dark for 2 minutes). While a known long
 *    stall runs (hg_hold: map_load, the dev core-slot copy; fx_busy: a mod file call; Halo's core_save / core_load / precache bytes)
 *    the limit is HG_HOLDX times longer. Not advanced for hg_limit s (ini hang_s, default 10, 0 = off): dw_hang
 *    (#671: the one fatal path, src/dw/dw_fire.c: a sealed record in the dw arena that the next boot writes to D:\crashes\<id>\report.txt, then the quick reboot or the polled SMC reset). A playtest build refuses hang_s=0 (D-arch-169). The DPC reads memory only: no D3D / game / file call.
 *    hg_isr is image code the IDT gate points at: hg_stop puts the kernel handler back before any quick reboot (asm telem_kexec; bg_launch), after the profiler's hook is out (telem_kexec).
 *    Chain: IDT -> [prof_isr when the profiler is installed: it takes the gate and chains to hg_isr, prof_check accepts that] -> hg_isr -> kernel handler (hg_kern). hg_isr sends no EOI and keeps interrupts as the CPU left them (off).
 * 3. Boot path (#192): hg_boot (asm ini_load, first, before any D: I/O) arms the ISR with the flat default HG_BOOT_S (8 s), so a hang in the D: mount / ini read is reset;
 *    hg_ini (end of fsx.c fx_ini_load, the old body of hg_boot) adopts the ini's hang_s (0 = disarm) and runs the boot guard. hg_stage = one word, a store at each step (HS_*); bg_write copies it
 *    into the record (pending write, first Present, healthy, planned / crash end), hg_ini copies the old record's stage to bg_rec.prev: the next boot's report (xbx reads it, tools/xbx/bootrec.go; was crash_test_job --recover). */
#if defined(PLAYTEST) || defined(TELEM)
#pragma GCC push_options
#pragma GCC optimize("Os")
#pragma GCC target("no-sse,no-mmx")       /* the clock ISR and the boot path: integer only (no FPU state to save) */
#pragma GCC optimize("no-tree-vectorize")
#define HG_KS     __attribute__((stdcall))
#define HG_HOLDX  6u
#define BG_MAGIC  0x47423748u              /* 'H7BG' */
#define BG_ID     40u
#define BG_PLANNED 2u                      /* the attempt ended in a planned relaunch (hg_planned): not pending */
#define BG_CRASH  3u                       /* healthy, then the crash catcher relaunched (hg_crashed): the only end that takes a strike */
/* 100 B (#192: + stage, prev). Older records stay readable: 92 B (no stage fields: read as 0) is taken as is; an 88 B record reads as torn = cleared once.
 * stage = hg_stage at this record's last write; prev = the stage the PREVIOUS attempt's record held when this boot read it (what the last boot reached before it died) */
/* #659 S16 (#635): ini_ok = bg_icrc of the last ini that was stable (0 = unknown), ini_cur = bg_icrc of the ini this attempt booted with, ist bit 0 = the default-ini rung ran in this crash streak
 * (cleared when an attempt is stable). 116 B; a 92 / 100 / 104 B record reads with the missing fields 0 */
struct bg_rec { u32 magic, state; char cur[BG_ID], bad[BG_ID]; u32 strikes, stage, prev, seq, ini_ok, ini_cur, ist; };   /* #594: seq = the boot sequence */
#define BG_OLD    92u                      /* the record before #192: magic .. strikes */
/* #192 boot stages (hg_stage, one word, a plain store at each step; the record keeps the value at its last write: the pending write (2), the first Present (4), healthy (5), a planned / crash end).
 * No stores in kernel_init / telem_boot / crash_init: the asm-frozen check (integ asm, #109) forbids new asm lines there */
#define HS_ARMED   1u                      /* ini_load entered, watchdog armed with the default limit (hg_boot) */
#define HS_INI     2u                      /* the ini read, D: mapped (hg_ini entered): the ini's hang_s adopted; the pending record is written with this */
#define HS_GUARD   3u                      /* hg_ini done: the boot guard has decided */
#define HS_PRESENT 4u                      /* the first Present (hg_tick) */
#define HS_HEALTHY 5u                      /* the healthy mark written */
#define HG_BOOT_S  8u                      /* #192: the limit (s, flat) from ini_load's arm until hg_ini adopts the ini's hang_s (#671: was 20; the D: mount and ini read take ms) */
#define HG_PRE_S   8u                      /* #671 (D-arch-195): the limit before the first Present when hang_s is larger (was hang_s x 12 = 120 s). Measured (#668): kernel_init to the first Present is 0.94 s (quick reboot) and 0.96 s (cold boot); probe 6: no clock gap over 1.2 ms in loads */
#define HG_VEC    0x30u                    /* the clock interrupt's IDT vector (prof_vec's too) */
u32 hg_beat, hg_hold, hg_limit, hg_idle, hg_last, hg_fired, hg_armed, hg_reset;   /* hg_reset = asm smc_reset_polled */
u32 hg_disk_slow = 3u;                     /* #258: ini disk_slow=0|1|2 (3 = no key), read by hg_ini; disk_sim.c dk_tick takes it as the boot mode request */
void (*hg_sec_hook)(void);                 /* #258: called from hg_sec once per second (the slow-disk self-disarm, disk_sim.c dk_watch); 0 = none */
u32 hg_ints, hg_kern, hg_tp, hg_t;         /* hg_ints: clock interrupts seen (hardware check: rises ~1000 / s); hg_kern: the kernel's handler; hg_tp: &KeTickCount; hg_t: its value at the last hg_sec */
u32 bg_on, bg_st;                          /* bg_on: 1 pending written (hg_tick clears it), 2 healthy written, 3 planned written; bg_st: last boot decision (tests) */
u32 hg_coreld;                             /* Halo core_load calls this boot (asm core_load hooks) */
u32 hg_stage, hg_prev, hg_early_ph, hg_booted;   /* #192: boot stage word (HS_*); the previous attempt's recorded stage; nonzero until hg_ini takes the ini's limit over (flat HG_BOOT_S before); hg_boot ran */
static u32 bg_t0;
static const char *bg_tag;                 /* hg_boot's tag, for hg_ini */
static struct bg_rec bg_r;
static char bg_me[BG_ID];
static const char bg_path[] = "\\??\\D:\\h720boot.flg", bg_good[] = "\\??\\D:\\good.xbe";
u32 hg_isp, hg_seq;                       /* #594: hg_isr's ESP once per second (the frame [edx ecx eax EIP CS EFLAGS]); this boot's sequence number (bg_rec.seq) */
static const u32 *hg_bcp;                  /* #594: asm g_bc (the breadcrumb ring, 32 x [frame code v1 v2]), handed in by ini_load through hg_boot */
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
/* crc of the cleaned ini text, never 0 (0 = "unknown" in bg_rec); a missing / empty ini is 1 */
static u32 bg_icrc(const u8 *b) { u32 n = 0; while (b[n]) n++; return n ? fx_crc(b, n) | 1u : 1u; }
static const char bg_ini[] = "\\??\\D:\\halo_hd.ini", bg_ibad[] = "\\??\\D:\\h720ini.bad";
u32 hg_ifell, hg_iok;                      /* #635: this boot's ini rung: the old ini's bg_icrc (0 = none ran) and the last stable ini's; dw_report names the ini in the report and files h720ini.bad under the crash folder */
/* The ini rung (D-arch-206): the failed ini aside as D:\h720ini.bad (evidence for the report, never a restore source), the file gone = the first boot's state (every key at its default).
 * 1 = the file is gone, 0 = it could not be moved or deleted (nothing changed: the guard strikes as before) */
static u32 bg_ini_aside(void)
{
    void *h; u32 ok = 0;
    if (fx_open(bg_ini, sizeof bg_ini - 1u, &h, 0x00110000u, 1, 0x60, 0x80) < 0) return 0;
    ok = fx_rename(h, bg_ibad, sizeof bg_ibad - 1u, 1) >= 0;
    fx_close(h);
    return ok || !fx_rm(bg_ini, sizeof bg_ini - 1u, 0);
}
static u32 bg_eq(const char *a, const char *b) { while (*a && *a == *b) a++, b++; return *a == *b; }
static u32 bg_fb(const char *s) { const char *p = "good.xbe|"; while (*p) if (*s++ != *p++) return 0; return 1; }   /* the fallback's id */
void hg_isr(void);
static u32 bg_write(void)
{
    void *h; u32 ok = 0;
    bg_r.magic = BG_MAGIC; bg_r.stage = hg_stage;
    if (fx_open(bg_path, sizeof bg_path - 1u, &h, 0x40100000u, 5 /* FILE_OVERWRITE_IF */, 0x60, 0x80) >= 0) {
        ok = fx_io(h, 1, &bg_r, sizeof bg_r, 0) && fx_flush(h);
        fx_close(h);
    }
    return ok;
}
void hg_stop(void);
void hg_hwstop(void);
static void hg_arm(void);
static void bg_launch(const char *name)                                     /* D:\<name>: a mod image (same memory setup) */
{
    u8 *pg = fx_ldp(0, 0, name); u32 lim = hg_limit;
    if (!pg) return;
    *(u8 **)kx_export(164) = pg;                                              /* LaunchDataPage */
    hg_hwstop();                                                              /* #698: NIC receive DMA and the APU off before the reboot */
    dw_unhook();                                                              /* #671: the KeBugCheck patch out of the kernel, which survives the quick reboot (a no-op while dw_boot, which runs after the boot guard, has not patched yet; kept for any later caller) */
    hg_stop();                                                               /* #183: no hook of this image alive across the quick reboot (#184: the IDT gate back to the kernel) */
    ((void (HG_KS *)(u32))kx_export(49))(2);                                  /* HalReturnToFirmware(quick reboot): not trapped yet */
    *(u8 **)kx_export(164) = 0;                                               /* (returned: boot on) */
    hg_limit = lim; hg_arm();                                                 /* ... and guarded again */
}
struct hg_idtr { u16 lim; u32 base; } __attribute__((packed));
static u8 *hg_gate(void)                                                    /* the clock vector's IDT entry, or 0 */
{
    struct hg_idtr r;
    __asm__ volatile ("sidt %0" : "=m"(r));
    return r.base ? (u8 *)r.base + HG_VEC * 8u : 0;
}
static void hg_set(u8 *e, u32 h)                                            /* the gate's handler offset, interrupts off (as prof_set) */
{
    u32 fl;
    __asm__ volatile ("pushfl\n\tpopl %0\n\tcli" : "=r"(fl) :: "memory");
    *(u16 *)e = (u16)h; *(u16 *)(e + 6) = (u16)(h >> 16);
    __asm__ volatile ("pushl %0\n\tpopfl" :: "r"(fl) : "memory", "cc");
}
static u32 hg_cur(const u8 *e) { return (u32)*(const u16 *)e | ((u32)*(const u16 *)(e + 6) << 16); }
/* The clock ISR (#184). Per interrupt: one counter, one tick compare; once per 1000 ms hg_sec (C: eax / ecx / edx saved here). The CPU
 * entered with interrupts off and pushed EIP / CS / EFLAGS on the interrupted stack: nothing is touched, then the kernel's handler.
 * `cld` before hg_sec: an interrupt gate does not clear DF (the interrupted code may be mid `std; rep movs`) and C string ops assume DF=0; iret restores it. */
__asm__(".text\n.globl hg_isr\nhg_isr:\n"
        "    incl hg_ints\n    pushl %eax\n"
        "    movl hg_tp, %eax\n    movl (%eax), %eax\n    subl hg_t, %eax\n    cmpl $1000, %eax\n    jb 1f\n"
        "    pushl %ecx\n    pushl %edx\n    movl %esp, hg_isp\n    cld\n    call hg_sec\n    popl %edx\n    popl %ecx\n"
        "1:  popl %eax\n    jmp *hg_kern\n");
static void hg_arm(void)
{
    u8 *e; u32 old;
    if (!hg_limit || hg_armed || !(e = hg_gate())) return;
    old = hg_cur(e);
    if (old < 0x80010000u || old >= 0x80200000u || (*(u32 *)(e + 4) & 0x9F00u) != 0x8E00u) return;   /* not the kernel's present 32-bit interrupt gate: leave it alone */
    hg_tp = (u32)kx_export(156); hg_t = bg_tick(); hg_kern = old;
    hg_armed = 1;
    hg_set(e, (u32)hg_isr);
}
/* asm ini_load (kernel_init, once), FIRST, before any D: I/O (#192): arm the clock-ISR watchdog with the fixed default HG_BOOT_S (flat: no pre-Present x12)
 * so a stall in the D: mount or the ini read is reset too. tag = BUILD_TAG (ends at ')' or NUL), reset = smc_reset_polled; ini is not read yet (ignored).
 * Interrupts are as kernel_init got them; hg_arm only writes the IDT gate (interrupts off for the store). The boot guard is hg_ini. */
/* #698: the quick reboot resets neither the NIC nor the APU. The previous boot's NIC receive ring keeps filling its old physical pages with whatever the PC sends (xbx peek
 * and telemetry traffic) until XNetStartup reprograms the NIC, which is after DSOUND's init has allocated and zeroed its page pool on those pages: a stray packet in a pool
 * node then crashes the page allocator (IRQL_NOT_LESS_OR_EQUAL at 0x19B633 = dsound_pool_alloc_range, presents = 0). So every relaunch of ours stops the bus masters first:
 * NIC irq mask 0xFEF00110, receiver / transmitter control 0xFEF00094 / 0xFEF00084 (the stock XNet stop sequence), busy bits 0x98 / 0x88 bit 0 waited on (bounded);
 * APU SECTL 0xFE802000 = 0 (the voice engine's frame processing, which writes the voice list into main RAM). The DSPs are NOT held in reset (the stock init spins on
 * [0xFE820010] >= 4: t698pta3 hung). Callers: dw_leave (every dw fire, before the disk quiesce), asm telem_kexec (PC 'X' relaunch, crash relaunch), bg_launch (the good.xbe
 * handoff), hg_boot (a warm start we did not request). XNet starts the NIC again by itself. Register writes only: no MMX / SSE. */
void hg_hwstop(void)
{
    volatile u32 *n = (volatile u32 *)0xFEF00000u; u32 i;
    n[0x110 / 4] = 0; n[0x94 / 4] = 0; n[0x84 / 4] = 0;
    *(volatile u32 *)0xFE802000u = 0;
    for (i = 0; i < 200000u && ((n[0x98 / 4] & 1u) || (n[0x88 / 4] & 1u)); i++) __asm__ volatile("pause");
}
void hg_boot(const u32 *bc, const char *tag, u32 reset)
{
    if (hg_booted) return;
    hg_hwstop();
    hg_bcp = bc;
    hg_booted = 1; hg_reset = reset; bg_tag = tag; bg_t0 = bg_tick();
    hg_limit = HG_BOOT_S; hg_early_ph = 1;
    hg_arm();
    hg_stage = HS_ARMED;
}
/* fsx.c fx_ini_load, at its end (#192; formerly the body of hg_boot): ini = the cleaned ini text. The ini's hang_s takes over from the default; the boot guard
 * (may quick-reboot into the fallback: nothing is patched yet) */
void hg_ini(const u8 *ini)
{
    struct fx_astr *img = (struct fx_astr *)kx_export(326); u32 i, k = 0, cut = 0, mine, good = 0, fl, same, n, lim, icrc, strike = 0;
    const char *tag = bg_tag;
    void *h;
    if (!hg_early_ph) return;
    hg_stage = HS_INI;
    lim = bg_key(ini, "hang_s=", 10u); if (lim > 600u) lim = 600u;
#if defined(PLAYTEST) && !defined(TELEM)
    if (!lim) lim = 10u;                                                      /* D-arch-169: a playtest build refuses hang_s=0 (the default limit stays armed); ptagent / telem keep 0 as a dev switch */
#endif
    hg_disk_slow = bg_key(ini, "disk_slow=", 3u);                /* #258 (dev builds only: the file is) */
    hg_idle = 0; hg_limit = lim; hg_early_ph = 0;                             /* #192: the ini's limit takes over (idle first: an interrupt in between sees a fresh count); the pre-Present x12 counts from here */
    if (!lim) hg_stop();                                                      /* hang_s=0: the gate back to the kernel, watchdog off as before */
    hg_arm();                                                                 /* #183: armed before the flag-file I/O (a hung open / read / write is caught too); a no-op when hg_early did it */
    if (!bg_key(ini, "boot_guard=", 1u) || fx_dmap_state == 3u || !img || !img->buf || !img->len) { bg_st = 1; goto arm; }
    for (i = 0; i < img->len; i++) if (img->buf[i] == '\\') cut = i + 1u;
    for (i = cut; i < img->len && k < BG_ID - 12u; i++) { char c = img->buf[i]; bg_me[k++] = c >= 'A' && c <= 'Z' ? (char)(c | 0x20) : c; }
    bg_me[k++] = '|';
    for (i = 0; tag[i] && tag[i] != ')' && k < BG_ID - 1u; i++) bg_me[k++] = tag[i];
    bg_me[k] = 0;
    mine = bg_fb(bg_me);
    if (fx_open(bg_path, sizeof bg_path - 1u, &h, 0x80100000u, 1, 0x60, 0x80) >= 0) { n = fx_rd(h, &bg_r, sizeof bg_r); if (n < BG_OLD) bg_r.magic = 0; else for (i = n; i < sizeof bg_r; i++) ((u8 *)&bg_r)[i] = 0; fx_close(h); }   /* a 92 B record (before #192): the stage fields read 0 */
    if (bg_r.magic != BG_MAGIC) for (i = 0; i < sizeof bg_r; i++) ((u8 *)&bg_r)[i] = 0;
    icrc = bg_icrc(ini);                                                      /* #635: this boot's ini */
    hg_seq = ++bg_r.seq;                                                      /* #594: the boot sequence, in every record this boot writes (the hang record names it) */
    hg_prev = bg_r.prev = bg_r.stage;                                       /* #192: what the previous attempt's record last said; this boot's own stage replaces it at the next write */
    bg_r.cur[BG_ID - 1u] = 0; bg_r.bad[BG_ID - 1u] = 0;
    fl = bg_fb(bg_r.cur); same = bg_eq(bg_r.cur, bg_me); if (!same) bg_r.strikes = 0;
    if (bg_r.state == 1u && same) strike = 1;                                                              /* my attempt never got healthy */
    else if (bg_r.state == 1u && fl && !mine) { bg_st = 4; goto dash; }                                   /* the fallback failed too */
    else if (bg_r.state == BG_CRASH && same && ++bg_r.strikes >= 2u) strike = 1;                          /* #150: a crash-marked end after healthy (good.xbe too): 2 in a row = bad */
    if (strike) {
        /* #635 (D-arch-204 / 206): the first rung, BEFORE the strike: the attempt that just failed booted with THIS ini (ini_cur), a stable one is known (ini_ok != 0; after an upgrade or a lost record it is 0: no rung) and this is not it, a file exists, and the rung has
         * not run in this streak (ist bit 0, cleared when an attempt is stable) -> the ini goes aside and the image gets one more try on the defaults. The next failure (file gone, or the bit set) strikes as always */
        if (icrc != 1u && icrc == bg_r.ini_cur && bg_r.ini_ok && icrc != bg_r.ini_ok && !(bg_r.ist & 1u) && bg_ini_aside()) {
            hg_ifell = icrc; hg_iok = bg_r.ini_ok; bg_r.ist |= 1u; bg_r.strikes = 0; fx_ini_state = 0;
            *(u8 *)ini = 0; icrc = 1u;                                                                       /* the asm ini_load parses an empty text: every key at its default */
            hg_limit = 10u; hg_idle = 0; hg_disk_slow = 3u; hg_arm();                                         /* ... the limits too (the old ini's hang_s / disk_slow were adopted above) */
        } else for (i = 0; i < BG_ID; i++) bg_r.bad[i] = bg_me[i];
    }
    if (bg_eq(bg_r.bad, bg_me)) {
        if (!mine && fx_open(bg_good, sizeof bg_good - 1u, &h, 0x80100000u, 1, 0x60, 0x80) >= 0) { fx_close(h); good = 1; }
        if (good) {
            bg_r.state = 0; bg_r.cur[0] = 0; bg_st = 3;
            if (bg_write()) bg_launch("good.xbe");
            goto arm;                                                         /* (not written / returned: boot on, unguarded) */
        }
        bg_st = 5;
dash:   i = bg_r.ini_ok; for (k = 0; k < sizeof bg_r; k++) ((u8 *)&bg_r)[k] = 0;
        bg_r.prev = hg_prev; bg_r.seq = hg_seq; bg_r.ini_ok = i; bg_r.ini_cur = icrc;
        if (bg_write() && hg_reset) ((void (*)(void))hg_reset)();           /* cold reset -> dashboard (never returns on HW) */
        goto arm;
    }
    bg_r.ini_cur = icrc;
    bg_r.state = 1; for (i = 0; i < BG_ID; i++) bg_r.cur[i] = bg_me[i];
    if (bg_write()) { bg_on = 1; bg_st = 2; } else bg_st = 6;
arm: hg_stage = HS_GUARD;
}
/* asm dbg_present_tick (game thread, every Present): the heartbeat; the healthy mark once */
void hg_tick(void)
{ DEV_SCOPE();
    if (!hg_beat++ && hg_stage < HS_PRESENT) { hg_stage = HS_PRESENT; if (bg_on == 1u) bg_write(); }   /* #192: the first Present: one bounded record write (stage 4, HS_PRESENT) while the attempt is pending */
    if (bg_on == 1u && hg_beat >= 600u && (pbc_mapgen >= 2u || hg_coreld) && bg_tick() - bg_t0 >= 60000u) { hg_stage = HS_HEALTHY; bg_on = 2; if (!bg_r.ini_ok) bg_r.ini_ok = bg_r.ini_cur; bg_r.state = 0; bg_write(); } else if (bg_on == 2u && (bg_r.strikes || bg_r.ini_ok != bg_r.ini_cur) && bg_tick() - bg_t0 >= 300000u) { bg_r.strikes = 0; bg_r.ini_ok = bg_r.ini_cur; bg_r.ist = 0; bg_write(); }   /* #635: the ini is proven stable at 300 s (the first one ever, at healthy) */   /* stable: forgiven */
}
static void bg_end(u32 st, u32 strikes) { bg_on = 3; bg_r.state = st; bg_r.strikes = strikes; bg_write(); }   /* this attempt's last record */
/* asm telem_file_tick, right before an intended reboot (PC 'X' -> telem_kexec, PC cmd 5 -> cold_boot_handler; game thread) */
void hg_planned(void)
{
    dw_planned = 1;                                                /* #671: the cold-boot trap (PC cmd 5 jumps to cold_boot_handler with no routine on the stack) is no crash: no record */
    if (bg_on - 1u > 1u) return;                                   /* no attempt of mine on record. After healthy too (#150): state 2 tells the next boot this was no crash */
    bg_end(BG_PLANNED, 0);
}
/* telem_relaunch_arm, when the crash catcher (asm crash_filter, game thread, PASSIVE) relaunches: after the healthy mark, record the crash so the next boot takes a strike.
 * Skipped with a mod file call in flight (a write there could hang). The watchdog ISR cannot (interrupt: no file call; its reset ends at the dashboard, no loop) */
void hg_crashed(void)
{
    if (bg_on == 2u && !fx_busy && !((u8 (*)(void))kx_export(103))()) bg_end(BG_CRASH, bg_r.strikes);   /* (103 = KeGetCurrentIrql: only at PASSIVE) */
}
#if defined(RCTEST_HANG)
/* H720_RCTEST=HANG_PASSIVE | HANG_DISPATCH | HANG_FXBUSY | HANG_HIGH[:FRAMES] (the hardware proof of the hang record; never in a shipped build: only that environment switch adds it, flavour.rs).
 * RCTEST_HANG = the class (1 passive spin, 2 spin at DISPATCH_LEVEL, 3 spin with fx_busy set, 4 spin at HIGH_LEVEL), after RCTEST_FRAMES frames (gov_frame calls this every frame). */
#ifndef RCTEST_FRAMES
#define RCTEST_FRAMES 900
#endif
void rc_test_frame(void)
{
    static u32 n;
    if (++n != (u32)RCTEST_FRAMES) return;
    if (RCTEST_HANG == 2) ((u8 (__attribute__((fastcall)) *)(u8))*(u32 *)0x1D66B8)(2);           /* KfRaiseIrql(DISPATCH_LEVEL) */
    else if (RCTEST_HANG == 4) ((u8 (__attribute__((fastcall)) *)(u8))*(u32 *)0x1D66B8)(31);     /* KfRaiseIrql(HIGH_LEVEL): the clock interrupt is masked */
    else if (RCTEST_HANG == 3) fx_busy = 1;
    for (;;) __asm__ volatile("pause");
}
#endif

/* from hg_isr (clock interrupt, interrupts off), once per 1000 ms of KeTickCount. Memory only: no D3D / game / file / XNet call */
void __attribute__((used)) hg_sec(void)
{ DEV_SCOPE();
    u32 b = hg_beat, lim;
    hg_t = bg_tick();
    if (hg_sec_hook) hg_sec_hook();                                 /* #258: the slow-disk hook takes itself out when its forwarder stops moving (disk_sim.c dk_watch) */
    if (!hg_limit) return;
    if (b != hg_last) { hg_last = b; hg_idle = 0; return; }
    lim = hg_early_ph || hg_limit < HG_PRE_S ? hg_limit : HG_PRE_S; /* before the first Present: the flat HG_PRE_S (8 s; was hang_s x 12 = 120 s: the screen is dark all that time, owner D-arch-195); until the ini's hang_s is adopted, the flat default (HG_BOOT_S) */
    if (b && !hg_early_ph) lim = (hg_hold || fx_busy || *(volatile u8 *)0x2E36B5 || *(volatile u8 *)0x2E36B6 || *(volatile u8 *)0x2E2CE0) ? hg_limit * HG_HOLDX : hg_limit;   /* held: core_save / core_load / precache */
    if (++hg_idle < lim) return;
    hg_fired++;
    dw_hang(lim);                                                   /* #671: the one fatal path (dw_fire.c): sealed record, then the quick reboot or the SMC reset; returns only when dw is not armed (ini dw=0, arena refused) */
    if (hg_reset) __asm__ volatile("cli; wbinvd; jmp *%0" :: "r"(hg_reset) : "memory");
}
/* asm telem_kexec / bg_launch (before a quick reboot: the kernel and its IDT survive it, hg_isr in this image does not): the kernel's handler back.
 * Only if the gate still is hg_isr (the profiler's hook is out by then: telem_kexec takes it out first). Until then hg_isr stays a harmless pass-through. */
void hg_stop(void)
{
    u8 *e;
    hg_limit = 0;
    if (!hg_armed) return;
    hg_armed = 0;
    if ((e = hg_gate()) && hg_cur(e) == (u32)hg_isr) hg_set(e, hg_kern);
}
#pragma GCC pop_options
#endif
