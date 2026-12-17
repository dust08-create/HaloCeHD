/* rl.c - the recovery module's H0 probe harness (#764, child of #763; dev flavour only, release and playtest 0 bytes, D-arch-245). #included by occ.c after dv_mem.c.
 *
 * 1. QUICK RELAUNCH into a named xbe, poke-driven (`xbx relaunch [xbe]`). The request is two cells, not a new xl op: no protocol change, the PC writes them with the ordinary poke
 *    (symbols resolve in the console's own build), the answer is the next hello with a new boot id. rl_name = the xbe path relative to the GAME ROOT, the target of the D: link (empty = our own image; #767), rl_mask / rl_drill are meant for the next boot (see the carry note below), rl_req written LAST: 1 = relaunch, 2 = snapshot now. The game thread (telem_net_tick, once per Present, PASSIVE_LEVEL, interrupts on) calls rl_service; it builds the
 *    LaunchDataPage (the proven shape, #668: u32 0xFFFFFFFF, path "root;rest" at +8 (root = the D: link target, rest = the D:\ path under it), persisted contiguous page, allocated NOW from dv_*, never at boot: #668's 56-60 MB boot arena hung a
 *    quick reboot) then restores HalReturnToFirmware's own six bytes (saved by rl_boot, before install_cold_boot_handler overwrites them: rl_boot runs inside telem_boot) and calls the stock routine 2. All C, no asm (D-arch-129).
 *    It never jumps to the kernel restart (0x8001DF90 locked the console, #668 drill 3b). Refused (rl_st): the trap bytes are not saved, the profiler's IDT hook or the slow-disk hook is in.
 * 2. SNAPSHOT page rl_snap, filled from a register list by group mask (APU, NIC, OHCI x2, AC97, NV2A). Plain loads of registers without read side effects. Only rl_req=2 (snapshot now, from the
 *    game thread, mask = rl_mask) works. At kernel_init rl_boot takes the mask 0 (RL_DEF): a normal boot reads no register (t764dev2 froze with the groups on at boot; the cause was GEAA saved ON, #622, but the opt-in stays).
 *    No PCI config access at all (never 00:00.1 / .2). NV2A only when the mask asks for it, with the GPU known alive.
 *    THE CARRY DOES NOT WORK (hardware 23:47, t764dev3): the kernel's LaunchDataPage pointer reads 0 at kernel_init on the relaunched boot, so the drill, mask and count written at +0x400 never arrive
 *    (rl_boot_ldp = 0, rl_mask_in = 0). The recovery block carrier is the kernel STICKY slack instead: rl_rb_cell (#767), 20/20. xbx relaunch refuses --drill / --snap / --snap-gpu. Memory: static in the dev image (counted in dv_img, 4 KB LaunchDataPage per relaunch from dv_contig_alloc).
 * 3. DRILL selector: rl_drill is written into the LaunchData area at +0x400 with a magic; rl_boot would read it back as rl_drill_in (plumbing only, no drill exists) but see the carry note: it reads 0.
 * LaunchData area (+0x400): magic 'H7RL', drill, mask, relaunch count. A page without the magic (dashboard, other loader) gives defaults.
 * Cost: none until a request; boot: 0 register loads at the default mask (a few memory reads: HalReturnToFirmware's six bytes, the LaunchDataPage pointer). SIMD: n/a (boot-time register reads, a relaunch). */
#if defined(TELEM)
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os,no-tree-vectorize")
#define RL_MAGIC 0x4C523748u                    /* 'H7RL' */
#define RL_G_APU  1u
#define RL_G_NIC  2u
#define RL_G_OHCI 4u
#define RL_G_AC97 8u
#define RL_G_NV2A 16u
#define RL_DEF    0u                            /* t764dev2 froze at the menu load with the groups on by default: opt-in only, a normal boot reads no register (#764) */
#define RL_ALL4   0x0Fu                         /* every group except the GPU */
#define RL_MAXE   60u
u32 rl_req, rl_mask = RL_DEF, rl_drill;         /* PC pokes: rl_req last */
char rl_name[48];                               /* PC pokes: the xbe to relaunch ("" = ours; a name is relative to the game root (the D: link target), may hold a subfolder; a name starting with '\\' is an absolute device path) */
static char rl_full[540];
u8 rl_hrtf[8];                                  /* rl_boot: HalReturnToFirmware's first six bytes, saved before install_cold_boot_handler's trap */
u32 rl_st, rl_err, rl_tries;
u32 rl_shell_mode, rl_shell_ticks;              /* #763 L5: 0 normal, 1 armed at boot (fails >= 3), 2 parked in xbx shell */                    /* state (0 idle, 1 asked, 4 relaunching, 5 snapshot done, 2/3 refused: see rl_go), last error, requests seen */
u32 rl_drill_in, rl_count_in, rl_mask_in, rl_boot_ldp;   /* what kernel_init read from the LaunchData area; the page pointer it found (0 = none) */
u32 rl_snap[2u * RL_MAXE + 8u];                 /* [0] 'SNAP', [1] version, [2] mask, [3] entries, [4] TSC cycles taken, [5] 0 = kernel_init / 1 = poke, [8..] addr, value pairs */

struct rl_reg { u32 grp, addr; };
static const struct rl_reg rl_regs[] = {
    { RL_G_APU, 0xFE801000u }, { RL_G_APU, 0xFE801004u }, { RL_G_APU, 0xFE801100u }, { RL_G_APU, 0xFE802000u }, { RL_G_APU, 0xFE820010u },
    { RL_G_NIC, 0xFEF00000u }, { RL_G_NIC, 0xFEF00004u }, { RL_G_NIC, 0xFEF00084u }, { RL_G_NIC, 0xFEF00088u }, { RL_G_NIC, 0xFEF00094u }, { RL_G_NIC, 0xFEF00098u },
    { RL_G_NIC, 0xFEF00100u }, { RL_G_NIC, 0xFEF00104u }, { RL_G_NIC, 0xFEF00108u },
    { RL_G_OHCI, 0xFED00000u }, { RL_G_OHCI, 0xFED00004u }, { RL_G_OHCI, 0xFED00008u }, { RL_G_OHCI, 0xFED0000Cu }, { RL_G_OHCI, 0xFED00010u }, { RL_G_OHCI, 0xFED00018u }, { RL_G_OHCI, 0xFED00034u },
    { RL_G_OHCI, 0xFED08000u }, { RL_G_OHCI, 0xFED08004u }, { RL_G_OHCI, 0xFED08008u }, { RL_G_OHCI, 0xFED0800Cu }, { RL_G_OHCI, 0xFED08010u }, { RL_G_OHCI, 0xFED08018u }, { RL_G_OHCI, 0xFED08034u },
    { RL_G_AC97, 0xFEC00100u }, { RL_G_AC97, 0xFEC00104u }, { RL_G_AC97, 0xFEC00108u }, { RL_G_AC97, 0xFEC0010Cu },
    { RL_G_AC97, 0xFEC00110u }, { RL_G_AC97, 0xFEC00114u }, { RL_G_AC97, 0xFEC00118u }, { RL_G_AC97, 0xFEC0011Cu }, { RL_G_AC97, 0xFEC0012Cu }, { RL_G_AC97, 0xFEC00130u },
    { RL_G_NV2A, 0xFD000000u }, { RL_G_NV2A, 0xFD000100u }, { RL_G_NV2A, 0xFD000140u }, { RL_G_NV2A, 0xFD000200u }, { RL_G_NV2A, 0xFD002100u },
    { RL_G_NV2A, 0xFD400100u }, { RL_G_NV2A, 0xFD600100u }, { RL_G_NV2A, 0xFD009400u },
};
static void rl_snap_take(u32 mask, u32 how)
{
    u32 i, n = 0, t0 = rdtsc32();
    for (i = 0; i < sizeof rl_regs / sizeof rl_regs[0] && n < RL_MAXE; i++) {
        if (!(rl_regs[i].grp & mask)) continue;
        rl_snap[8u + 2u * n] = rl_regs[i].addr;
        rl_snap[9u + 2u * n] = *(volatile const u32 *)rl_regs[i].addr;
        n++;
    }
    rl_snap[1] = 1; rl_snap[2] = mask; rl_snap[3] = n; rl_snap[4] = rdtsc32() - t0; rl_snap[5] = how; rl_snap[0] = 0x50414E53u;   /* 'SNAP', the seal last */
}
static u8 *rl_ldp_now(void)                     /* the kernel's LaunchDataPage pointer if it looks like a contiguous kernel page, else 0 */
{
    u8 *p = *(u8 **)kx_export(164);
    return ((u32)p >= 0x80000000u && (u32)p < 0x88000000u && !((u32)p & 0xFFFu)) ? p : 0;
}
/* RB carrier (#767, P7 of #763): the kernel's STICKY section survives the quick reboot (20/20, hardware), and so does the slack between its VirtualSize and its raw size: 28 bytes at 0x80048dc4
 * on Cerbios 3.1.0 Beta, resolved from the PE section header at run time (D-arch-189). Measured: the kernel's LaunchDataPage pointer in that section reads 0 on the relaunched boot while this slack
 * is kept; the cause of the pointer reading 0 is not determined.
 * Layout, 16 bytes: 'H7RB', boot counter, drill id, healthy flag. A cold boot (dashboard, then title launch) leaves it zero: magic absent = no history.
 * WRITE RULE: clear the magic first, write the fields, write the magic LAST (rl_rb_write), so a cut-off write reads as no history, never as a valid magic over mixed fields. A wrong magic reads as all zero.
 * rl_rb_cell() fails safe = 0 and callers write nothing: no STICKY section, a section without the PE write flag, VirtualSize 0 or above the raw size, a slack under 16 bytes, arithmetic that wraps, or a page
 * MmIsAddressValid (kernel export 174) refuses. rl_stk_st says why (1 none, 2 bad section or no room, 3 not valid, 4 ok).
 * rl_boot only READS it into rl_stk_in[]; rl_req=4 (poke) writes magic, count+1, rl_drill, 1. Untested: writing at boot, and the drill and healthy fields beyond the value 1. */
#ifndef RL_RBMAGIC
#define RL_RBMAGIC 0x42523748u
#endif                  /* 'H7RB' */
u32 rl_stk_adr, rl_stk_room, rl_stk_st, rl_stk_in[4], rl_stk_sec[4];   /* sec: VA, VirtualSize, raw size, characteristics */
static u32 rl_valid(const void *p) { return ((u32 (WS_STDCALL *)(const void *))kx_export(174))(p) & 0xFFu; }
/* pure: the RB address for a section (va = its address in memory), or 0 if the section cannot carry 16 bytes safely. No memory access. */
static u32 rl_rb_addr(u32 va, u32 vs, u32 raw, u32 flags)
{
    u32 a, end;
    if (!(flags & 0x80000000u) || !vs || vs > raw) return 0;
    end = va + raw; if (end < va) return 0;                      /* wraps */
    if (vs > 0xFFFFFFFFu - va - 3u) return 0;
    a = (va + vs + 3u) & ~3u;
    if (a < va || a > end || end - a < 16u) return 0;
    return a;
}
static volatile u32 *rl_rb_cell(void)           /* the RB cell in the STICKY slack, validated; 0 if none (rl_stk_st says why) */
{
    const u8 *b = (const u8 *)0x80010000u;
    u32 nt = *(const u32 *)(b + 0x3C), ns = *(const u16 *)(b + nt + 6), oh = *(const u16 *)(b + nt + 0x14), i, j, a;
    const u8 *s = b + nt + 0x18 + oh;
    rl_stk_st = 1;
    if (ns > 32u) return 0;                     /* not a plausible PE header */
    for (i = 0; i < ns; i++, s += 40) {
        if (!(s[0] == 'S' && s[1] == 'T' && s[2] == 'I' && s[3] == 'C' && s[4] == 'K' && s[5] == 'Y' && !s[6])) continue;
        for (j = 0; j < 4u; j++) rl_stk_sec[j] = 0;
        rl_stk_sec[0] = 0x80010000u + *(const u32 *)(s + 12); rl_stk_sec[1] = *(const u32 *)(s + 8); rl_stk_sec[2] = *(const u32 *)(s + 16); rl_stk_sec[3] = *(const u32 *)(s + 36);
        a = rl_rb_addr(rl_stk_sec[0], rl_stk_sec[1], rl_stk_sec[2], rl_stk_sec[3]);
        rl_stk_adr = a; rl_stk_room = a ? rl_stk_sec[0] + rl_stk_sec[2] - a : 0;
        if (!a) { rl_stk_st = 2; return 0; }
        if (!rl_valid((const void *)a) || !rl_valid((const void *)(a + 15u))) { rl_stk_st = 3; return 0; }
        rl_stk_st = 4; return (volatile u32 *)a;
    }
    return 0;
}
static void rl_rb_write(volatile u32 *r, u32 count, u32 drill, u32 healthy)   /* the write rule: magic cleared, fields, magic last */
{
    r[0] = 0; r[1] = count; r[2] = drill; r[3] = healthy; r[0] = RL_RBMAGIC;
}
/* kernel_init, from pf_pmc_boot (the dev-only call of telem_boot, before install_cold_boot_handler): save HalReturnToFirmware's stock bytes, read the LaunchData area, run the drill selector, take the boot snapshot */
void rl_boot(void)
{
    u8 *pg = rl_ldp_now(), *h = (u8 *)kx_export(49);
    u32 mask = RL_DEF, i;
    if (!(h[0] == 0x68 && h[5] == 0xC3)) for (i = 0; i < 6u; i++) rl_hrtf[i] = h[i];   /* (not the trap itself) */
    rl_boot_ldp = (u32)pg;
    {   /* #767 (e): read the STICKY slack, guarded, read-only */
        volatile u32 *r = rl_rb_cell();
        if (r && r[0] == RL_RBMAGIC) for (i = 0; i < 4u; i++) rl_stk_in[i] = r[i];   /* a wrong magic leaves rl_stk_in zero: garbage is never read as a count */
    }
    if (pg && *(u32 *)(pg + 0x400) == RL_MAGIC) {
        rl_drill_in = *(u32 *)(pg + 0x404); mask = *(u32 *)(pg + 0x408) & 0x1Fu; rl_count_in = *(u32 *)(pg + 0x40C);
    }
    rl_mask_in = mask;
    rl_snap_take(mask, 0);
    if (rl_l5_decide(rl_stk_in[0], rl_stk_in[1], 1u, 0u) == RL_L5_SHELL) rl_shell_mode = 1u;
    switch (rl_drill_in) {                      /* numbered drills: none yet (#763 slices add theirs here) */
    default: break;
    }
}
static u32 rl_prepare(void);
static void __attribute__((noreturn)) rl_kexec(void);
void __attribute__((noreturn)) rl_l4_recover(u32 cause, u32 stage);
/* telem_net_tick, game thread, only when rl_req is set: a snapshot, or the relaunch (never returns) */
void rl_service(void)
{
    if (rl_prepare()) rl_kexec();
}
static void __attribute__((noreturn)) rl_kexec(void)
{
    u8 *h = (u8 *)kx_export(49); u32 cr0, i;
    __asm__ volatile("cli; movl %%cr0, %0" : "=r"(cr0) :: "memory");
    __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & 0xFFFEFFFFu) : "memory");           /* WP off: the kernel's code pages are read-only */
    if (rl_hrtf[0] && !(rl_hrtf[0] == 0x68 && rl_hrtf[5] == 0xC3)) for (i = 0; i < 6u; i++) h[i] = rl_hrtf[i];                                        /* the stock bytes back (else the trap turns routine 2 into a cold boot) */
    __asm__ volatile("movl %0, %%cr0; wbinvd; sti" :: "r"(cr0) : "memory");
    ((void (WS_STDCALL *)(u32))h)(2u);                                                 /* HalReturnToFirmware(ReturnFirmwareQuickReboot) */
    for (;;) __asm__ volatile("" ::: "memory");                                         /* not reached */
}
/* #763 Slice 3 L4 clean hardware quiesce + H7RB fails++ + quick relaunch (bypasses D3D 0x18B498 / DSOUND 0x19AE4B) */
void __attribute__((noreturn)) rl_l4_recover(u32 cause, u32 stage)
{
    volatile u32 *r = rl_rb_cell();
    u32 fails = (r && r[0] == RL_RBMAGIC) ? r[1] + 1u : 1u;
    if (r) rl_rb_write(r, fails, (cause & 0xFFFFu) | ((stage & 0xFFFFu) << 16), 0u);
    rl_quiesce_hw();
    rl_kexec();
}
/* The launch path is "root;rest" (XLaunchNewImageA, q_launch_data_page_init): root = the target of the \??\D: link (the game folder), rest = the D:\ path under it, subfolders included. The kernel makes the
 * root the next boot's D:. The old split at the LAST backslash made h720dev\xbx the next boot's D: (#768 hardware: levels failed with the dirty disc screen), so a relative name is always relative to the
 * game root, never to the running image's folder. Errors (rl_err): 8 D: link unreadable, 9 no name and the running image is not under the root, 10 empty or bad name, 11 path too long. */
static char rl_root[272];
static u32 rl_read_root(void)                   /* length of the D: link target without a trailing backslash, 0 if it cannot be read */
{
    struct { u16 len, max; char *buf; } ln, tg;
    struct { void *root; void *name; u32 attr; } oa;
    static char nm[] = "\\??\\D:";
    void *h = 0; s32 r; u32 n;
    ln.len = 6; ln.max = 7; ln.buf = nm; oa.root = 0; oa.name = &ln; oa.attr = 0x40u;
    if (((s32 (WS_STDCALL *)(void **, void *))kx_export(203))(&h, &oa) < 0 || !h) return 0;              /* NtOpenSymbolicLinkObject */
    tg.len = 0; tg.max = (u16)(sizeof rl_root - 1u); tg.buf = rl_root;
    r = ((s32 (WS_STDCALL *)(void *, void *, u32 *))kx_export(215))(h, &tg, 0);                          /* NtQuerySymbolicLinkObject */
    ((s32 (WS_STDCALL *)(void *))kx_export(187))(h);                                                    /* NtClose */
    if (r < 0) return 0;
    n = tg.len;
    while (n && rl_root[n - 1u] == '\\') n--;
    rl_root[n] = 0;
    return n;
}
static u32 rl_fold(u32 c) { return (c >= 'A' && c <= 'Z') ? c + 32u : c; }
static u32 rl_under(const char *s, u32 n, const char *root, u32 rn)    /* s = root + '\\' + something (device paths, case-insensitive) */
{
    u32 i;
    if (n <= rn + 1u || s[rn] != '\\') return 0;
    for (i = 0; i < rn; i++) if (rl_fold((u8)s[i]) != rl_fold((u8)root[i])) return 0;
    return 1;
}
/* pure: "root;rest" into out (cap bytes with the NUL); returns its length, or 0 with *err. Nothing is touched. A name outside the root keeps the old split at the last backslash. */
static u32 rl_mkpath(char *out, u32 cap, const char *root, u32 rn, const char *img, u32 in, const char *nm, u32 nn, u32 *err)
{
    const char *rest; u32 rl, i, k = 0;
    if (!rn) { *err = 8; return 0; }
    if (!nn) {
        if (!rl_under(img, in, root, rn)) { *err = 9; return 0; }
        rest = img + rn + 1u; rl = in - rn - 1u;
    } else if (nm[0] == '\\') {
        if (rl_under(nm, nn, root, rn)) { rest = nm + rn + 1u; rl = nn - rn - 1u; }
        else {
            for (i = 0, rn = 0; i < nn; i++) if (nm[i] == '\\') rn = i;
            if (!rn || rn + 1u >= nn) { *err = 10; return 0; }
            root = nm; rest = nm + rn + 1u; rl = nn - rn - 1u;
        }
    } else { rest = nm; rl = nn; }
    if (!rl) { *err = 10; return 0; }
    if (rn + 1u + rl + 1u > cap) { *err = 11; return 0; }
    for (i = 0; i < rn; i++) out[k++] = root[i];
    out[k++] = ';';
    for (i = 0; i < rl; i++) out[k++] = rest[i];
    out[k] = 0;
    return k;
}
static u32 rl_prepare(void)
{
    u32 req = rl_req, i, k = 8, nl = 0, n = 0;
    u8 *pg;
    const struct { u16 len, max; const char *buf; } *img = kx_export(326);   /* XeImageFileName */
    if (!req) return 0;
    rl_req = 0; rl_tries++;
    if (req == 2u) { rl_snap_take(rl_mask & 0x1Fu, 1); rl_st = 5; return 0; }
    if (req == 4u) {                                                                                         /* write the RB into the STICKY slack (nothing if no carrier) */
        volatile u32 *r = rl_rb_cell();
        if (!r) { rl_st = 2; rl_err = 7; return 0; }
        rl_rb_write(r, (r[0] == RL_RBMAGIC ? r[1] : 0u) + 1u, rl_drill, 1u);
        rl_st = 7; return 0;
    }
    rl_st = 1;
    if (req == 5u) rl_l4_recover(rl_drill & 0xFFFFu, (rl_drill >> 16) & 0xFFFFu);
    if (req != 1u) { rl_st = 2; rl_err = 1; return 0; }
    if (!rl_hrtf[0] || (rl_hrtf[0] == 0x68 && rl_hrtf[5] == 0xC3)) { rl_st = 2; rl_err = 2; return 0; }   /* the trap bytes were not saved (or are the trap itself) */
    if (prof_installed) { rl_st = 2; rl_err = 3; return 0; }                                               /* the profiler's clock-ISR hook would survive in the IDT: prof_req=2 first */
    if (dk_mode) { rl_st = 2; rl_err = 4; return 0; }                                                       /* the slow-disk hook would survive in the driver object: ds_req off first */
    if (!img || !img->buf || !img->len) { rl_st = 2; rl_err = 5; return 0; }
    rl_name[sizeof rl_name - 1u] = 0;
    while (rl_name[nl]) nl++;
    { u32 rn = rl_read_root(), e = 8u;                                                                       /* every check before anything is allocated or the launch page pointer is touched */
      n = rl_mkpath(rl_full, 0x207u, rl_root, rn, img->buf, img->len, rl_name, nl, &e);
      if (!n) { rl_st = 2; rl_err = e; return 0; } }
    pg = (u8 *)dv_contig_alloc(0x1000u, 0, 0x03FFFFFFu, 0x1000u, 4u);                                              /* dev memory; PAGE_READWRITE */
    if (!pg) { rl_st = 2; rl_err = 6; return 0; }
    ((void (WS_STDCALL *)(void *, u32, u32))kx_export(178))(pg, 0x1000u, 1u);                               /* MmPersistContiguousMemory: the page survives the quick reboot */
    for (i = 0; i < 0x1000u; i++) pg[i] = 0;
    *(u32 *)pg = 0xFFFFFFFFu;
    for (i = 0; i <= n; i++) pg[k + i] = (u8)rl_full[i];                                                    /* "root;rest" at +8, NUL included */
    *(u32 *)(pg + 0x400) = RL_MAGIC; *(u32 *)(pg + 0x404) = rl_drill; *(u32 *)(pg + 0x408) = rl_mask & 0x1Fu; *(u32 *)(pg + 0x40C) = rl_count_in + 1u;
    rl_drill = 0;
    *(u8 **)kx_export(164) = pg;
    if (rl_shell_mode) {
        volatile u32 *r = rl_rb_cell();
        if (r) rl_rb_write(r, 0u, 0u, 1u);
    }
    rl_st = 4;
    return 1;
}
#pragma GCC pop_options
#endif
