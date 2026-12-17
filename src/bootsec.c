/* SPDX-License-Identifier: MIT
 * bootsec.c - #900 (S5d of #889, D-arch-323, D-arch-329), #889 S5e: the cave's side of the boot-only section. Every flavour (#included by occ.c; release and playtest keep only bs_find and ks_first resident).
 *
 * The code that runs only at boot (src/dev/boot_sec.c: the kernel switch of swap.c and kread.c, 12 KB) is its own object, linked by h7 build at BOOT_VA into the section H7BOOT: flags 5 (writable, executable), NOT preloaded, so
 * the game's loader does not read it and no page is taken for it at start. ks_first (the first statement of fx_ini_load) loads it with the kernel's XeLoadSection (ordinal 327, the same call on the stock kernel, Cerbios and
 * our kernel), calls its entry (the first bytes of the section, BOOT_VA), and frees it with XeUnloadSection (ordinal 328): its pages return before the game allocates. Only this stub and the results the PC reads stay resident.
 * A second boot-only job (the #897 ui.map bake, #802's menu composer) adds its call to boot_main in boot_sec.c: no new stub.
 *
 * #889 S5e (D-arch-316): in release and playtest (no TELEM) a section that cannot run is never a reason to stay on the host kernel: no H7BOOT, no XeLoadSection / XeUnloadSection, or a failed
 * load ends at the dashboard (HalReturnToFirmware(2), ordinal 49), as a refusal does. The counters below are dev only (TELEM).
 * bs_state (peek, dev): 0 not run; 1 no section H7BOOT in the image; 2 the kernel has no XeLoadSection / XeUnloadSection; 3 XeLoadSection failed (bs_rc: its status); 4 loaded, run (a switch does not return, so
 * this is the no-op or the refused case) and freed (bs_rc: XeUnloadSection's status). bs_pg[0..2] = MmQueryStatistics' AvailablePages before the load, with the section loaded, after the free
 * (the section's pages are bs_pg[0] - bs_pg[1] = loaded, bs_pg[2] - bs_pg[1] = given back); bs_va, bs_vs: the section's VA and VirtualSize (from its header row). The pages count the whole system, so the numbers are exact
 * only while nothing else allocates in between: nothing does (single thread, before the game's init). */
u32 ks_state, ks_why;
u32 uibake_state, uibake_err;   /* #897 S1: the ui.map bake decision (src/dev/ui_bake.h: UIBAKE_* state, NTSTATUS error); the bake itself is boot-only (H7BOOT) */
u32 ks_id, ks_idw;
/* #976: Extended XBE Kernel Import Thunk Table (134 original Halo CE ordinals + 7 extra ordinals + 0 terminator).
 * Populated at build time by tools/h7/build_xbe.go (extendKernelThunks) and pointed to by XBE header
 * KernelImageThunkAddress (0x158). On boot, the host kernel (Stock, Cerbios, StellarOS, OXOS) resolves every
 * slot in-place; h7_xbe_entry copies [0..133] back to Halo CE's original thunk table at 0x001D6620.
 * Non-zero initializer keeps the array in .data (occupying real bytes inside .cave in the XBE). */
#define H7_TK_MMSTATS    29u   /* MmQueryStatistics (181) */
#define H7_TK_TOFIRMWARE 48u   /* HalReturnToFirmware (49) */
#define H7_TK_XELOAD     97u   /* XeLoadSection (327) */
#define H7_TK_XEUNLOAD   98u   /* XeUnloadSection (328) */
volatile u32 h7_kthunk[142] = { 1u };
static u32 bs_done;
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")                 /* cold code, integer only; called before resolve_kernel_exports without occ_xsave */
#ifndef BOOT_VA
#error "#889 S5e: every flavour carries the boot section H7BOOT: h7 build must pass BOOT_VA (tools/h7/build_c.go cmodSpec.bootVA)"
#endif
#ifdef TELEM
u32 bs_state, bs_rc, bs_va, bs_vs, bs_pg[3];

static u32 bs_pages(void)                                      /* MmQueryStatistics (181): MM_STATISTICS = { Length 36, TotalPhysicalPages, AvailablePages, ... } */
{
    u32 mm[9], i, fn = h7_kthunk[H7_TK_MMSTATS];
    if (!fn) return 0;
    for (i = 0; i < 9u; i++) mm[i] = 0;
    mm[0] = 36u;
    if (((s32 (__attribute__((stdcall)) *)(u32 *))fn)(mm) < 0) return 0;
    return mm[2];
}
#else
static void __attribute__((noreturn)) bs_refuse(void)          /* release, playtest: the section cannot run, so the game does not either: back to the host's dashboard (nothing was written) */
{
    u32 fn = h7_kthunk[H7_TK_TOFIRMWARE];
    if (fn) ((void (__attribute__((stdcall)) *)(u32))fn)(2u);  /* HalReturnToFirmware(quick reboot); never reject Stellar 0xC10Dxxxx hooks */
    for (;;) __asm__ volatile("hlt");
}
#endif
/* the section row named H7BOOT in the image header (mapped at 0x10000): its address, 0 when there is none */
static u32 *bs_find(void)
{
    const u8 *hd = (const u8 *)0x10000u; u32 n = *(const u32 *)(hd + 0x11C), tab = *(const u32 *)(hd + 0x120), hs = *(const u32 *)(hd + 0x108), i, k;
    static const char nm[7] = "H7BOOT";
    if (n == 0 || n > 64u || hs < 0x200u || hs > 0x4000u || tab < 0x10000u || tab + 0x38u * n > 0x10000u + hs) return 0;
    for (i = 0; i < n; i++) {
        u32 *s = (u32 *)(tab + 0x38u * i); const char *c = (const char *)s[5];
        if ((u32)c < 0x10000u || (u32)c + 7u > 0x10000u + hs) continue;
        for (k = 0; k < 7u && c[k] == nm[k]; k++) ;
        if (k == 7u) return s;
    }
    return 0;
}
void ks_first(void)
{
    u32 *s; u32 fn_load, fn_unload; s32 rc;
    if (bs_done) return;
    bs_done = 1u;
    s = bs_find();
    fn_load = h7_kthunk[H7_TK_XELOAD];
    fn_unload = h7_kthunk[H7_TK_XEUNLOAD];
#ifdef TELEM
    if (!s) { bs_state = 1; return; }
    if (!fn_load || !fn_unload) { bs_state = 2; return; }
    bs_va = s[1]; bs_vs = s[2];
    bs_pg[0] = bs_pages();
    rc = ((s32 (__attribute__((stdcall)) *)(u32 *))fn_load)(s);                              /* XeLoadSection */
    if (rc < 0) { bs_state = 3; bs_rc = (u32)rc; return; }
    bs_pg[1] = bs_pages();
    ((void (*)(void))BOOT_VA)();                                                              /* the switch does not return; every other outcome does */
    bs_rc = (u32)((s32 (__attribute__((stdcall)) *)(u32 *))fn_unload)(s);                     /* XeUnloadSection */
    bs_pg[2] = bs_pages();
    bs_state = 4;
#else
    if (!s || !fn_load || !fn_unload) bs_refuse();
    rc = ((s32 (__attribute__((stdcall)) *)(u32 *))fn_load)(s);                              /* XeLoadSection */
    if (rc < 0) bs_refuse();
    ((void (*)(void))BOOT_VA)();                                                              /* the switch and a refusal do not return; our kernel (KA_NOOP) or the playtest marker do */
    ((s32 (__attribute__((stdcall)) *)(u32 *))fn_unload)(s);                                  /* XeUnloadSection: its pages return before the game allocates */
#endif
}
#pragma GCC pop_options
