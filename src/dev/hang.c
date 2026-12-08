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
 *        unplanned ones keep counting: crash-catcher relaunch, the emergency 'E' 'X' / 'E' 'B', the watchdog reset, a power cycle. #150: after healthy only a CRASH-MARKED end strikes (hg_crashed: the crash catcher writes state 3 before its relaunch): 2 in a row (forgiven after 300 s up) = bad, good.xbe too (-> dashboard). Power-off, dashboard exit, the 'E' 'X' relaunch and the watchdog reset (clock ISR: no file write; it ends at the dashboard) carry no mark: no strike. hg_planned after healthy writes state 2.
 *    D: unusable / file unwritable / ini boot_guard=0 -> no guard at all.
 * 2. Watchdog (#184, D-arch-44: hg_isr on the kernel clock interrupt, IDT 0x30 = IRQ0, 1 kHz; one mechanism, no timer / DPC any more): hg_isr counts KeTickCount and calls hg_sec once per 1000 ms, so a CPU stuck at DISPATCH_LEVEL (a DPC never returns, a spin at IRQL 2) still gets reset: a DPC could not run there. NOT covered (docs/modules/crash.md): a spin with interrupts off (IF=0), a CPU frozen on a bus / MMIO access to a wedged GPU, code that never drops below the clock IRQL.
 *    hg_beat (every Present, hg_tick) must advance; before the first Present it counts from arm time with hg_limit * 12 (#160: a stall in early boot resets too). While a known long
 *    stall runs (hg_hold: map_load, the dev core-slot copy; fx_busy: a mod file call; Halo's core_save / core_load / precache bytes)
 *    the limit is HG_HOLDX times longer. Not advanced for hg_limit s (ini hang_s, default 10, 0 = off): the hang record
 *    (#594: hg_save, memory only; the next boot writes it to D:, see the block below) and the polled SMC reset. A playtest build refuses hang_s=0 (D-arch-169). The DPC reads memory only: no D3D / game / file call.
 *    hg_isr is image code the IDT gate points at: hg_stop puts the kernel handler back before any quick reboot (asm telem_kexec; bg_launch), after the profiler's hook is out (telem_kexec).
 *    Chain: IDT -> [prof_isr when the profiler is installed: it takes the gate and chains to hg_isr, prof_check accepts that] -> hg_isr -> kernel handler (hg_kern). hg_isr sends no EOI and keeps interrupts as the CPU left them (off).
 * 3. Boot path (#192): hg_boot (asm ini_load, first, before any D: I/O) arms the ISR with the flat default HG_BOOT_S (20 s, no x12), so a hang in the D: mount / ini read is reset;
 *    hg_ini (end of fsx.c fx_ini_load, the old body of hg_boot) adopts the ini's hang_s (0 = disarm) and runs the boot guard. hg_stage = one word, a store at each step (HS_*); bg_write copies it
 *    into the record (pending write, first Present, healthy, planned / crash end), hg_ini copies the old record's stage to bg_rec.prev: the next boot's report (crash_test_job --recover). */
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
struct bg_rec { u32 magic, state; char cur[BG_ID], bad[BG_ID]; u32 strikes, stage, prev, seq; };   /* #594: seq = the boot sequence (104 B; a 92 / 100 B record reads with the missing fields 0) */
#define BG_OLD    92u                      /* the record before #192: magic .. strikes */
/* #192 boot stages (hg_stage, one word, a plain store at each step; the record keeps the value at its last write: the pending write (2), the first Present (4), healthy (5), a planned / crash end).
 * No stores in kernel_init / telem_boot / crash_init: the asm-frozen check (integ asm, #109) forbids new asm lines there */
#define HS_ARMED   1u                      /* ini_load entered, watchdog armed with the default limit (hg_boot) */
#define HS_INI     2u                      /* the ini read, D: mapped (hg_ini entered): the ini's hang_s adopted; the pending record is written with this */
#define HS_GUARD   3u                      /* hg_ini done: the boot guard has decided */
#define HS_PRESENT 4u                      /* the first Present (hg_tick) */
#define HS_HEALTHY 5u                      /* the healthy mark written */
#define HG_BOOT_S  20u                     /* #192: the limit (s, flat: no pre-Present x12) from ini_load's arm until hg_ini adopts the ini's hang_s */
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
u32 hg_pgat = 60u, hg_tries, hg_drop;      /* #594: Present the hang page is reserved at (ini hang_pg=, default 60, 30..600); D: write tries so far; records not saved because an unwritten earlier one holds the page */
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
static void hg_arm(void);
static void bg_launch(const char *name)                                     /* D:\<name>: a mod image (same memory setup) */
{
    u8 *pg = fx_ldp(0, 0, name); u32 lim = hg_limit;
    if (!pg) return;
    *(u8 **)kx_export(164) = pg;                                              /* LaunchDataPage */
    hg_stop();                                                                /* #183: no hook of this image alive across the quick reboot (#184: the IDT gate back to the kernel) */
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
void hg_boot(const u32 *bc, const char *tag, u32 reset)
{
    if (hg_booted) return;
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
    struct fx_astr *img = (struct fx_astr *)kx_export(326); u32 i, k = 0, cut = 0, mine, good = 0, fl, same, n, lim;
    const char *tag = bg_tag;
    void *h;
    if (!hg_early_ph) return;
    hg_stage = HS_INI;
    lim = bg_key(ini, "hang_s=", 10u); if (lim > 600u) lim = 600u;
#if defined(PLAYTEST) && !defined(TELEM)
    if (!lim) lim = 10u;                                                      /* D-arch-169: a playtest build refuses hang_s=0 (the default limit stays armed); ptagent / telem keep 0 as a dev switch */
#endif
    hg_pgat = bg_key(ini, "hang_pg=", 60u); if (hg_pgat < 30u) hg_pgat = 30u; if (hg_pgat > 600u) hg_pgat = 600u;   /* #594: the Present the hang page is reserved at */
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
    hg_seq = ++bg_r.seq;                                                      /* #594: the boot sequence, in every record this boot writes (the hang record names it) */
    hg_prev = bg_r.prev = bg_r.stage;                                       /* #192: what the previous attempt's record last said; this boot's own stage replaces it at the next write */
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
        bg_r.prev = hg_prev; bg_r.seq = hg_seq;
        if (bg_write() && hg_reset) ((void (*)(void))hg_reset)();           /* cold reset -> dashboard (never returns on HW) */
        goto arm;
    }
    bg_r.state = 1; for (i = 0; i < BG_ID; i++) bg_r.cur[i] = bg_me[i];
    if (bg_write()) { bg_on = 1; bg_st = 2; } else bg_st = 6;
arm: hg_stage = HS_GUARD;
}
/* asm dbg_present_tick (game thread, every Present): the heartbeat; the healthy mark once */
static u32 hg_pend;                        /* #594: a hang record sits in the page and its D: write did not land yet (retried every 1024 Presents, at most HG_TRIES tries in all) */
#define HG_TRIES 4u
static void hg_page_arm(void);
void hg_tick(void)
{ DEV_SCOPE();
    if (hg_beat == hg_pgat - 1u || (hg_pend && !(hg_beat & 0x3FFu))) hg_page_arm();          /* #594: the hang page (default Present 60: a freeze at ~474 must be recorded; a boot-time reservation gave no video) and the previous boot's record to D: */
    if (!hg_beat++ && hg_stage < HS_PRESENT) { hg_stage = HS_PRESENT; if (bg_on == 1u) bg_write(); }   /* #192: the first Present: one bounded record write (stage 4, HS_PRESENT) while the attempt is pending */
    if (bg_on == 1u && hg_beat >= 600u && (pbc_mapgen >= 2u || hg_coreld) && bg_tick() - bg_t0 >= 60000u) { hg_stage = HS_HEALTHY; bg_on = 2; bg_r.state = 0; bg_write(); } else if (bg_on == 2u && bg_r.strikes && bg_tick() - bg_t0 >= 300000u) { bg_r.strikes = 0; bg_write(); }   /* stable: forgiven */
}
static void bg_end(u32 st, u32 strikes) { bg_on = 3; bg_r.state = st; bg_r.strikes = strikes; bg_write(); }   /* this attempt's last record */
/* asm telem_file_tick, right before an intended reboot (PC 'X' -> telem_kexec, PC cmd 5 -> cold_boot_handler; game thread) */
void hg_planned(void)
{
    if (bg_on - 1u > 1u) return;                                   /* no attempt of mine on record. After healthy too (#150): state 2 tells the next boot this was no crash */
    bg_end(BG_PLANNED, 0);
}
/* telem_relaunch_arm, when the crash catcher (asm crash_filter, game thread, PASSIVE) relaunches: after the healthy mark, record the crash so the next boot takes a strike.
 * Skipped with a mod file call in flight (a write there could hang). The watchdog ISR cannot (interrupt: no file call; its reset ends at the dashboard, no loop) */
void hg_crashed(void)
{
    if (bg_on == 2u && !fx_busy && !((u8 (*)(void))kx_export(103))()) bg_end(BG_CRASH, bg_r.strikes);   /* (103 = KeGetCurrentIrql: only at PASSIVE) */
}
/* ====== #594 (D-arch-168, parent #593): the hang record, every dev flavour (playtest has no network: a hang ends like a crash) ======
 * hg_save (from hg_sec, the fire path: memory only, NO NV2A read, no file / network call) writes one CRC'd record into a reserved 4 KB page (the crash-page candidates + 0x1000,
 * the same physical page every boot, so it survives the SMC reset); the magic goes in last. The next boot, at Present 600, hg_page_arm turns a valid record into one D:\crash.log slot
 * (fx_log_write, the telem / ptagent / playtest reader's format) and one D:\crashes report (hg_rep_write, the writer pt_crash.c shares), then clears the page. tools/crashlog.py
 * decodes the text with builds/<tag>.{map,nm,syms} and re/names.tsv. A hang before Present 600 has no page yet: no record (the reset still happens).
 * Page: [0] magic 'H7HR' (last), [1] record bytes, [2] CRC-32 of the record, [3] 0; the record (struct hg_rec) from byte 16. */
#define HR_MAGIC 0x52483748u               /* 'H7HR' */
#define HR_ST    64u                       /* stack words kept */
#define HR_BC    128u                      /* g_bc: 32 entries x [frame code v1 v2] */
struct hg_rec {
    u32 ver, eip, cs, eflags, esp, eax, ecx, edx;      /* the interrupted context (hg_isr's frame); esp = its stack pointer after the iret */
    u32 irql, beat, idle, limit, hold, fxb, ints, fired, mode, stage, seq, tick, halo, kern;   /* mode = hg_early_ph | hg_armed << 1 | bg_on << 4 | bg_st << 8; halo = the three Halo hold bytes 0x2E36B5 / B6 / 0x2E2CE0 */
    u32 idt30[2], idt2[2], nst, st[HR_ST];
    char tag[24];                           /* the build tag (up to ')') */
    u32 bc[HR_BC];                          /* g_bc raw (the newest entry has the highest frame; tools/crashlog.py orders it) */
};
static u32 *hg_pg, hg_nest;
static u32 hg_crc(const u8 *p, u32 n)      /* CRC-32 (fx_crc's, bit for bit): the ISR's own, so the fire path never leaves this file's no-sse / no-mmx region */
{
    u32 c = 0xFFFFFFFFu, i, k;
    for (i = 0; i < n; i++) { c ^= p[i]; for (k = 0; k < 8u; k++) c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u))); }
    return ~c;
}
static void hg_save(void)
{
    struct hg_rec *r; const u32 *f = (const u32 *)hg_isp, *s; u32 i; const u8 *e;
    u8 (__attribute__((stdcall)) *valid)(const void *);
    if (!hg_pg || !f || hg_nest++) return;
    if (hg_pg[0] == HR_MAGIC) { hg_drop++; return; }                               /* an earlier record is still unwritten: keep the first, count this one as dropped */
    hg_pg[0] = 0;
    r = (struct hg_rec *)(hg_pg + 4);
    for (i = 0; i < sizeof *r / 4u; i++) ((u32 *)r)[i] = 0;
    r->ver = 1; r->edx = f[0]; r->ecx = f[1]; r->eax = f[2]; r->eip = f[3]; r->cs = f[4]; r->eflags = f[5]; r->esp = hg_isp + 24u;
    r->irql = ((u8 (*)(void))kx_export(103))();                                   /* KeGetCurrentIrql */
    r->beat = hg_beat; r->idle = hg_idle; r->limit = hg_limit; r->hold = hg_hold; r->fxb = fx_busy; r->ints = hg_ints; r->fired = hg_fired;
    r->mode = hg_early_ph | hg_armed << 1 | bg_on << 4 | bg_st << 8; r->stage = hg_stage; r->seq = hg_seq; r->tick = bg_tick(); r->kern = hg_kern;
    r->halo = *(volatile u8 *)0x2E36B5 | (u32)*(volatile u8 *)0x2E36B6 << 8 | (u32)*(volatile u8 *)0x2E2CE0 << 16;
    if ((e = hg_gate())) {
        s = (const u32 *)e; r->idt30[0] = s[0]; r->idt30[1] = s[1];
        s = (const u32 *)(e - (HG_VEC - 2u) * 8u); r->idt2[0] = s[0]; r->idt2[1] = s[1];
    }
    valid = (void *)kx_export(174);                                               /* MmIsAddressValid: the first word and every page crossed */
    s = (const u32 *)r->esp;
    if (!((u32)s & 3u) && s) for (i = 0; i < HR_ST; i++) {
        if ((!i || !(((u32)(s + i)) & 0xFFFu)) && !valid(s + i)) break;
        r->st[i] = s[i]; r->nst = i + 1u;
    }
    if (bg_tag) for (i = 0; i < 23u && bg_tag[i] && bg_tag[i] != ')'; i++) r->tag[i] = bg_tag[i];
    if (hg_bcp) for (i = 0; i < HR_BC; i++) r->bc[i] = hg_bcp[i];
    hg_pg[1] = sizeof *r; hg_pg[2] = hg_crc((const u8 *)r, sizeof *r); hg_pg[0] = HR_MAGIC;
}
/* ---- the D:\crashes two-slot writer (moved from pt_crash.c, #321 / #323: the one proven on hardware and on the simulated volume), shared by the playtest stop record and the hang record ---- */
#define HG_DIR "\\??\\D:\\crashes"
static char hg_p[40];
static u32 hg_path(const char *leaf)       /* HG_DIR + leaf into hg_p; the length */
{
    u32 n = 0; const char *s = HG_DIR;
    while (*s) hg_p[n++] = *s++;
    s = leaf; while (*s) hg_p[n++] = *s++;
    hg_p[n] = 0; return n;
}
static u8 *hg_s(u8 *d, const char *s) { while (*s) *d++ = (u8)*s++; return d; }
static u8 *hg_h(u8 *d, const char *s, u32 v) { d = hg_s(d, s); fx_hex(d, v); return d + 8; }
static const char hg_slot[2][15] = { "\\crash0001.txt", "\\crash0002.txt" };
/* t[0..17) is the header's room, t[17..len) the body (it starts "\r\n"): "<tag4> SEQ=<8 hex>" is written over the head, then the report is written as one file. Every step may fail:
 * 1 = on D:, 0 = not. The slot is replaced by the rename itself (replace flag): the old report is never deleted without the new one in place. Full storage (< 64 MiB + 4 KB free) gives up. */
u32 hg_rep_write(u8 *t, u32 len, const char *tag)
{
    u8 c[17]; void *h; u32 n, i, e[2], sq[2], seq, tgt; unsigned long long av;
    n = hg_path(""); if (fx_open(hg_p, n, &h, 0x00100001u, 3, 0x21, 0x10) < 0) return 0;      /* the folder, created when missing */
    i = fx_avail(h, &av); fx_close(h);
    if (i && av < 0x04000000ull + 0x1000u) return 0;
    for (i = 0; i < 2u; i++) {                                                               /* which slots exist, and their sequence numbers */
        n = hg_path(hg_slot[i]); e[i] = fx_open(hg_p, n, &h, 0x00100001u, 1, 0x60, 0x80) >= 0; sq[i] = 0;
        if (e[i]) {
            if (fx_rd(h, c, 17) == 17u) { u32 k; for (k = 9; k < 17u; k++) sq[i] = sq[i] << 4 | (u32)((c[k] & 15u) + (c[k] > '9' ? 9u : 0u)); }
            fx_close(h);
        }
    }
    seq = (e[0] && sq[0] > sq[1] ? sq[0] : e[1] ? sq[1] : sq[0]) + 1u;
    tgt = !e[0] ? 0u : !e[1] ? 1u : (s32)(sq[0] - sq[1]) < 0 ? 0u : 1u;                      /* a free slot, else the older report */
    hg_h(hg_s(hg_s(t, tag), " SEQ="), "", seq);
    n = hg_path("\\crash0000.tmp");
    if (fx_open(hg_p, n, &h, 0x40110000u, 5, 0x60, 0x80) < 0) return 0;                        /* a stray temp of a failed earlier write is overwritten */
    if (!fx_io(h, 1, t, len, 0) || !fx_flush(h)) { fx_unlink(h); fx_close(h); return 0; }
    n = hg_path(hg_slot[tgt]);
    i = fx_rename(h, hg_p, n, e[tgt]) >= 0;                                                   /* over the oldest report: a failure keeps it, and the temp goes */
    if (!i) fx_unlink(h);
    fx_close(h);
    return i;
}
/* the record as text (tools/crashlog.py parses it; every number is 8 hex digits). Returns the length. */
static u32 hg_text(u8 *d0, const struct hg_rec *r)
{
    u8 *d = d0; u32 i;
    d = hg_s(d, "HANG REC v1 build=");
    for (i = 0; i < 23u && r->tag[i]; i++) *d++ = (u8)r->tag[i];
    d = hg_h(d, " boot=", r->seq);
    d = hg_h(d, "\r\neip=", r->eip); d = hg_h(d, " cs=", r->cs); d = hg_h(d, " eflags=", r->eflags); d = hg_h(d, " esp=", r->esp);
    d = hg_h(d, " eax=", r->eax); d = hg_h(d, " ecx=", r->ecx); d = hg_h(d, " edx=", r->edx);
    d = hg_h(d, "\r\nirql=", r->irql); d = hg_h(d, " beat=", r->beat); d = hg_h(d, " idle_s=", r->idle); d = hg_h(d, " limit_s=", r->limit);
    d = hg_h(d, " hold=", r->hold); d = hg_h(d, " fx_busy=", r->fxb); d = hg_h(d, " ints=", r->ints); d = hg_h(d, " fired=", r->fired);
    d = hg_h(d, "\r\nmode=", r->mode); d = hg_h(d, " stage=", r->stage); d = hg_h(d, " tick=", r->tick); d = hg_h(d, " halo=", r->halo); d = hg_h(d, " kern=", r->kern);
    d = hg_h(d, "\r\nidt30=", r->idt30[0]); d = hg_h(d, ":", r->idt30[1]); d = hg_h(d, " idt2=", r->idt2[0]); d = hg_h(d, ":", r->idt2[1]);
    d = hg_h(d, "\r\nstack n=", r->nst);
    for (i = 0; i < r->nst && i < HR_ST; i++) d = hg_h(hg_s(d, i & 7u ? " " : "\r\n"), "", r->st[i]);
    d = hg_s(d, "\r\nbc frame code v1 v2");
    for (i = 0; i < HR_BC; i++) d = hg_h(hg_s(d, i & 3u ? " " : "\r\n"), "", r->bc[i]);
    *d++ = '\r'; *d++ = '\n';
    return (u32)(d - d0);
}
static u32 hg_report(const struct hg_rec *r)   /* 1 = at least one of the two files is on D: */
{
    u8 *b = (u8 *)dv_contig_alloc(0x5000u, 0, GS_HIGHEST, 0x1000u, 0x404u);   /* the 16 KB log buffer + the report header (fx_log_write pads the slot in it); freed after */
    u32 n, a, c;
    if (!b) return 0;
    n = hg_text(b + 19, r);
    b[17] = '\r'; b[18] = '\n';
    c = hg_rep_write(b, 19u + n, "HANG");                                   /* first: fx_log_write space-fills the whole buffer when it preallocates the missing slots */
    a = fx_log_write(fx_crash_path, b + 19, n, 0x4000u, 0) == 1u;
    dv_contig_free((u32)b, 0x5000u);
    return a || c;
}
static const u32 hg_phys[4] = { 0x06001000u, 0x07001000u, 0x05001000u, 0x03F01000u };   /* the crash pages' candidates (telem kbc_phys, pt_crash pc_phys) + 0x1000 */
static void hg_page_arm(void)             /* Present 600, and a retry while a D: write is pending */
{
    u32 i, mm[9];
    if (!hg_pg) {
        u32 (__attribute__((stdcall)) *q)(u32 *) = (void *)kx_export(181);          /* MmQueryStatistics */
        if ((u32)q == 0x80010000u) return;                                           /* (an absent export has RVA 0) */
        for (i = 0; i < 9u; i++) mm[i] = 0;
        mm[0] = sizeof mm; q(mm);
        for (i = 0; i < 4u && !hg_pg; i++) {
            if (mm[1] && hg_phys[i] + 0x1000u > mm[1] * 0x1000u) continue;           /* not on this console */
            hg_pg = (u32 *)dv_page_alloc(hg_phys[i]);                                /* cached RW, 4 KB aligned; counted in dv_mem. (Under mem64's wall a page inside it is refused, and the next candidate is tried: no m64_kbc handback here.) */
        }
        if (!hg_pg) return;
    }
    hg_pend = 0;
    if (hg_pg[0] != HR_MAGIC) return;
    if (hg_pg[1] != sizeof(struct hg_rec) || hg_crc((const u8 *)(hg_pg + 4), sizeof(struct hg_rec)) != hg_pg[2]) hg_pg[0] = 0;   /* torn: not read again */
    else if (hg_report((const struct hg_rec *)(hg_pg + 4))) hg_pg[0] = 0;
    else if (++hg_tries < HG_TRIES) hg_pend = 1;                                     /* not written (busy, full, no folder): the page keeps it, retried */
                                                                                     /* after HG_TRIES tries: dropped from this boot's retries, the page STILL keeps it (the next boot tries again) */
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
    lim = hg_early_ph ? hg_limit : hg_limit * 12u;                  /* #160: before the first Present it counts from arm time, limit x12 (default 120 s); #192: until the ini's hang_s is adopted, the flat default (HG_BOOT_S) */
    if (b && !hg_early_ph) lim = (hg_hold || fx_busy || *(volatile u8 *)0x2E36B5 || *(volatile u8 *)0x2E36B6 || *(volatile u8 *)0x2E2CE0) ? hg_limit * HG_HOLDX : hg_limit;   /* held: core_save / core_load / precache */
    if (++hg_idle < lim) return;
    hg_fired++;
    hg_save();                                                      /* #594 (D-arch-168): the memory-only hang record, every dev flavour; no NV2A / file / network call here */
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
