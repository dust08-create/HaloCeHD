/* rl.c - the recovery module's H0 probe harness (#764, child of #763; dev flavour only, release and playtest 0 bytes, D-arch-245). #included by occ.c after dv_mem.c.
 *
 * 1. QUICK RELAUNCH into a named xbe, poke-driven (`xbx relaunch [xbe]`). The request is two cells, not a new xl op: no protocol change, the PC writes them with the ordinary poke
 *    (symbols resolve in the console's own build), the answer is the next hello with a new boot id. rl_name = the xbe path relative to our folder (empty = our own), rl_mask / rl_drill are meant for the next boot (see the carry note below), rl_req written LAST: 1 = relaunch, 2 = snapshot now. The game thread (telem_net_tick, once per Present, PASSIVE_LEVEL, interrupts on) calls rl_service; it builds the
 *    LaunchDataPage (the proven shape, #668: u32 0xFFFFFFFF, path "dir;name" at +8, persisted contiguous page, allocated NOW from dv_*, never at boot: #668's 56-60 MB boot arena hung a
 *    quick reboot) then restores HalReturnToFirmware's own six bytes (saved by rl_boot, before install_cold_boot_handler overwrites them: rl_boot runs inside telem_boot) and calls the stock routine 2. All C, no asm (D-arch-129).
 *    It never jumps to the kernel restart (0x8001DF90 locked the console, #668 drill 3b). Refused (rl_st): the trap bytes are not saved, the profiler's IDT hook or the slow-disk hook is in.
 * 2. SNAPSHOT page rl_snap, filled from a register list by group mask (APU, NIC, OHCI x2, AC97, NV2A). Plain loads of registers without read side effects. Only rl_req=2 (snapshot now, from the
 *    game thread, mask = rl_mask) works. At kernel_init rl_boot takes the mask 0 (RL_DEF): a normal boot reads no register (t764dev2 froze with the groups on at boot; the cause was GEAA saved ON, #622, but the opt-in stays).
 *    No PCI config access at all (never 00:00.1 / .2). NV2A only when the mask asks for it, with the GPU known alive.
 *    THE CARRY DOES NOT WORK (hardware 23:47, t764dev3): the kernel's LaunchDataPage pointer reads 0 at kernel_init on the relaunched boot, so the drill, mask and count written at +0x400 never arrive
 *    (rl_boot_ldp = 0, rl_mask_in = 0). Moves to #763 P7. xbx relaunch refuses --drill / --snap / --snap-gpu. Memory: static in the dev image (counted in dv_img, 4 KB LaunchDataPage per relaunch from dv_contig_alloc).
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
char rl_name[48];                               /* PC pokes: the xbe to relaunch ("" = ours; a name is relative to the image's folder, may hold a subfolder; a name starting with '\\' is an absolute device path) */
static char rl_full[540];
u8 rl_hrtf[8];                                  /* rl_boot: HalReturnToFirmware's first six bytes, saved before install_cold_boot_handler's trap */
u32 rl_st, rl_err, rl_tries;                    /* state (0 idle, 1 asked, 4 relaunching, 5 snapshot done, 2/3 refused: see rl_go), last error, requests seen */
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
/* #767 P7 probes, all request-driven (rl_req 3, 4, 5), nothing at kernel_init except pure reads:
 * (b) rl_req=3: guarded scan of the first 64 MB (MmIsAddressValid, kernel export 174, per page) for a page with word 0 = 0xFFFFFFFF and +0x400 = RL_MAGIC; highest relaunch count (+0x40C) wins.
 *     rl_sc_hits = matching pages (a leak shows as > 1), rl_sc_pg[] the first 8, rl_sc_cyc the cost, rl_sc_inv = pages the guard refused.
 * rl_req=5: plants a persisted page with the same layout (count 777) so the scan has something to find without a relaunch (rl_plant_pg).
 * (e) the kernel's STICKY section (PE section header at run time; D-arch-189): the slack between its VirtualSize and its raw size (about 28 bytes) holds the RB: 'H7RB', count, drill, healthy.
 *     rl_boot only READS it (guarded) into rl_stk_in[]; rl_req=4 writes magic, count+1, rl_drill, 1. rl_stk_st: 0 not looked, 1 no section, 2 no room, 3 not valid, 4 ok. */
#define RL_RBMAGIC 0x42523748u                  /* 'H7RB' */
u32 rl_sc_hits, rl_sc_cyc, rl_sc_best, rl_sc_inv, rl_sc_pg[8], rl_plant_pg;
u32 rl_stk_adr, rl_stk_room, rl_stk_st, rl_stk_in[4], rl_stk_sec[4];   /* sec: VA, VirtualSize, raw size, characteristics */
static u32 rl_valid(const void *p) { return ((u32 (WS_STDCALL *)(const void *))kx_export(174))(p) & 0xFFu; }
static u8 *rl_scan(void)
{
    u32 p, t0 = rdtsc32(), bc = 0;
    u8 *best = 0;
    rl_sc_hits = 0; rl_sc_best = 0; rl_sc_inv = 0;
    for (p = 0; p < 0x04000000u; p += 0x1000u) {
        const volatile u32 *w = (const volatile u32 *)(0x80000000u + p);
        if (!rl_valid((const void *)w) || !rl_valid((const void *)(w + 0x103))) { rl_sc_inv++; continue; }
        if (w[0x100] == RL_MAGIC && w[0] == 0xFFFFFFFFu) {
            if (rl_sc_hits < 8u) rl_sc_pg[rl_sc_hits] = 0x80000000u + p;
            rl_sc_hits++;
            if (!best || w[0x103] > bc) { best = (u8 *)(0x80000000u + p); bc = w[0x103]; }
        }
    }
    rl_sc_cyc = rdtsc32() - t0; rl_sc_best = (u32)best;
    return best;
}
static volatile u32 *rl_stk_find(void)          /* the RB cell in the STICKY slack, validated; 0 if none (rl_stk_st says why) */
{
    const u8 *b = (const u8 *)0x80010000u;
    u32 nt = *(const u32 *)(b + 0x3C), ns = *(const u16 *)(b + nt + 6), oh = *(const u16 *)(b + nt + 0x14), i, j, a;
    const u8 *s = b + nt + 0x18 + oh;
    rl_stk_st = 1;
    for (i = 0; i < ns; i++, s += 40) {
        if (!(s[0] == 'S' && s[1] == 'T' && s[2] == 'I' && s[3] == 'C' && s[4] == 'K' && s[5] == 'Y' && !s[6])) continue;
        for (j = 0; j < 4u; j++) rl_stk_sec[j] = 0;
        rl_stk_sec[0] = 0x80010000u + *(const u32 *)(s + 12); rl_stk_sec[1] = *(const u32 *)(s + 8); rl_stk_sec[2] = *(const u32 *)(s + 16); rl_stk_sec[3] = *(const u32 *)(s + 36);
        a = (rl_stk_sec[0] + rl_stk_sec[1] + 3u) & ~3u;
        rl_stk_adr = a; rl_stk_room = rl_stk_sec[0] + rl_stk_sec[2] > a ? rl_stk_sec[0] + rl_stk_sec[2] - a : 0;
        if (rl_stk_room < 16u) { rl_stk_st = 2; return 0; }
        if (!rl_valid((const void *)a) || !rl_valid((const void *)(a + 15u))) { rl_stk_st = 3; return 0; }
        rl_stk_st = 4; return (volatile u32 *)a;
    }
    return 0;
}
/* kernel_init, from pf_pmc_boot (the dev-only call of telem_boot, before install_cold_boot_handler): save HalReturnToFirmware's stock bytes, read the LaunchData area, run the drill selector, take the boot snapshot */
void rl_boot(void)
{
    u8 *pg = rl_ldp_now(), *h = (u8 *)kx_export(49);
    u32 mask = RL_DEF, i;
    if (!(h[0] == 0x68 && h[5] == 0xC3)) for (i = 0; i < 6u; i++) rl_hrtf[i] = h[i];   /* (not the trap itself) */
    rl_boot_ldp = (u32)pg;
    {   /* #767 (e): read the STICKY slack, guarded, read-only */
        volatile u32 *r = rl_stk_find();
        if (r) for (i = 0; i < 4u; i++) rl_stk_in[i] = r[i];
    }
    if (pg && *(u32 *)(pg + 0x400) == RL_MAGIC) {
        rl_drill_in = *(u32 *)(pg + 0x404); mask = *(u32 *)(pg + 0x408) & 0x1Fu; rl_count_in = *(u32 *)(pg + 0x40C);
    }
    rl_mask_in = mask;
    rl_snap_take(mask, 0);
    switch (rl_drill_in) {                      /* numbered drills: none yet (#763 slices add theirs here) */
    default: break;
    }
}
static u32 rl_prepare(void);
static void __attribute__((noreturn)) rl_kexec(void);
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
    for (i = 0; i < 6u; i++) h[i] = rl_hrtf[i];                                        /* the stock bytes back (else the trap turns routine 2 into a cold boot) */
    __asm__ volatile("movl %0, %%cr0; wbinvd; sti" :: "r"(cr0) : "memory");
    ((void (WS_STDCALL *)(u32))h)(2u);                                                 /* HalReturnToFirmware(ReturnFirmwareQuickReboot) */
    for (;;) __asm__ volatile("" ::: "memory");                                         /* not reached */
}
static u32 rl_prepare(void)
{
    u32 req = rl_req, i, k = 8, cut = 0, nl = 0, n = 0;
    u8 *pg;
    const struct { u16 len, max; const char *buf; } *img = kx_export(326);   /* XeImageFileName */
    if (!req) return 0;
    rl_req = 0; rl_tries++;
    if (req == 2u) { rl_snap_take(rl_mask & 0x1Fu, 1); rl_st = 5; return 0; }
    if (req == 3u) { rl_scan(); rl_st = 6; return 0; }
    if (req == 4u) {                                                                                         /* (e) write the RB into the STICKY slack */
        volatile u32 *r = rl_stk_find();
        if (!r) { rl_st = 2; rl_err = 7; return 0; }
        { u32 c = r[0] == RL_RBMAGIC ? r[1] : 0; r[1] = c + 1u; r[2] = rl_drill; r[3] = 1u; r[0] = RL_RBMAGIC; }
        rl_st = 7; return 0;
    }
    if (req == 5u) {                                                                                         /* plant a persisted page for the scan */
        u8 *q = (u8 *)dv_contig_alloc(0x1000u, 0, 0x03FFFFFFu, 0x1000u, 4u);
        if (!q) { rl_st = 2; rl_err = 6; return 0; }
        ((void (WS_STDCALL *)(void *, u32, u32))kx_export(178))(q, 0x1000u, 1u);
        for (i = 0; i < 0x1000u; i++) q[i] = 0;
        *(u32 *)q = 0xFFFFFFFFu; *(u32 *)(q + 0x400) = RL_MAGIC; *(u32 *)(q + 0x40C) = 777u;
        rl_plant_pg = (u32)q; rl_st = 8; return 0;
    }
    rl_st = 1;
    if (req != 1u) { rl_st = 2; rl_err = 1; return 0; }
    if (!rl_hrtf[0] || (rl_hrtf[0] == 0x68 && rl_hrtf[5] == 0xC3)) { rl_st = 2; rl_err = 2; return 0; }   /* the trap bytes were not saved (or are the trap itself) */
    if (prof_installed) { rl_st = 2; rl_err = 3; return 0; }                                               /* the profiler's clock-ISR hook would survive in the IDT: prof_req=2 first */
    if (dk_mode) { rl_st = 2; rl_err = 4; return 0; }                                                       /* the slow-disk hook would survive in the driver object: ds_req off first */
    if (!img || !img->buf || !img->len) { rl_st = 2; rl_err = 5; return 0; }
    rl_name[sizeof rl_name - 1u] = 0;
    pg = (u8 *)dv_contig_alloc(0x1000u, 0, 0x03FFFFFFu, 0x1000u, 4u);                                              /* dev memory; PAGE_READWRITE */
    if (!pg) { rl_st = 2; rl_err = 6; return 0; }
    ((void (WS_STDCALL *)(void *, u32, u32))kx_export(178))(pg, 0x1000u, 1u);                               /* MmPersistContiguousMemory: the page survives the quick reboot */
    for (i = 0; i < 0x1000u; i++) pg[i] = 0;
    *(u32 *)pg = 0xFFFFFFFFu;
    while (rl_name[nl]) nl++;
    if (nl && rl_name[0] == '\\') {                                                                          /* an absolute device path */
        for (i = 0; i < nl && n < sizeof rl_full - 1u; i++) rl_full[n++] = rl_name[i];
    } else {                                                                                                 /* relative to the running image's folder ("" = the image itself) */
        for (i = 0; i < img->len; i++) if (img->buf[i] == '\\') cut = i;
        for (i = 0; i < cut && n < sizeof rl_full - 1u; i++) rl_full[n++] = img->buf[i];
        rl_full[n++] = '\\';
        if (nl) for (i = 0; i < nl && n < sizeof rl_full - 1u; i++) rl_full[n++] = rl_name[i];
        else for (i = cut + 1u; i < img->len && n < sizeof rl_full - 1u; i++) rl_full[n++] = img->buf[i];
    }
    for (cut = 0, i = 0; i < n; i++) if (rl_full[i] == '\\') cut = i;
    for (i = 0; i < cut && k < 508u; i++) pg[k++] = (u8)rl_full[i];                                         /* "dir;name" */
    pg[k++] = ';';
    for (i = cut + 1u; i < n && k < 526u; i++) pg[k++] = (u8)rl_full[i];
    *(u32 *)(pg + 0x400) = RL_MAGIC; *(u32 *)(pg + 0x404) = rl_drill; *(u32 *)(pg + 0x408) = rl_mask & 0x1Fu; *(u32 *)(pg + 0x40C) = rl_count_in + 1u;
    rl_drill = 0;
    *(u8 **)kx_export(164) = pg;
    rl_st = 4;
    return 1;
}
#pragma GCC pop_options
#endif
