/* SPDX-License-Identifier: MIT
 * bootsec.c - #900 (S5d of #889, D-arch-323, D-arch-329): the cave's side of the boot-only section. TELEM + DETCTR builds only (#included by occ.c; 0 bytes in release, playtest and a normal dev build).
 *
 * The code that runs only at boot (src/dev/boot_sec.c: the kernel switch of swap.c and kread.c, 12 KB) is its own object, linked by h7 build at BOOT_VA into the section H7BOOT: flags 5 (writable, executable), NOT preloaded, so
 * the game's loader does not read it and no page is taken for it at start. ks_first (the first statement of fx_ini_load) loads it with the kernel's XeLoadSection (ordinal 327, the same call on the stock kernel, Cerbios and
 * our kernel), calls its entry (the first bytes of the section, BOOT_VA), and frees it with XeUnloadSection (ordinal 328): its pages return before the game allocates. Only this stub and the results the PC reads stay resident.
 * A second boot-only job (the #897 ui.map bake, #802's menu composer) adds its call to boot_main in boot_sec.c: no new stub.
 *
 * bs_state (peek): 0 not run; 1 no section H7BOOT in the image; 2 the kernel has no XeLoadSection / XeUnloadSection; 3 XeLoadSection failed (bs_rc: its status); 4 loaded, run (a switch does not return, so
 * this is the no-op or the refused case) and freed (bs_rc: XeUnloadSection's status). bs_pg[0..2] = MmQueryStatistics' AvailablePages before the load, with the section loaded, after the free
 * (the section's pages are bs_pg[0] - bs_pg[1] = loaded, bs_pg[2] - bs_pg[1] = given back); bs_va, bs_vs: the section's VA and VirtualSize (from its header row). The pages count the whole system, so the numbers are exact
 * only while nothing else allocates in between: nothing does (single thread, before the game's init). */
u32 ks_state, ks_why;
u32 ks_id, ks_idw;
u32 bs_state, bs_rc, bs_va, bs_vs, bs_pg[3];

static u32 bs_pages(void)                                      /* MmQueryStatistics (181): MM_STATISTICS = { Length 36, TotalPhysicalPages, AvailablePages, ... } */
{
    u32 mm[9], i;
    for (i = 0; i < 9u; i++) mm[i] = 0;
    mm[0] = 36u;
    if (((s32 (__attribute__((stdcall)) *)(u32 *))kx_export(181))(mm) < 0) return 0;
    return mm[2];
}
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
    u32 *s = bs_find(); s32 rc;
    if (!s) { bs_state = 1; return; }
    if (!kx_has(327) || !kx_has(328)) { bs_state = 2; return; }
    bs_va = s[1]; bs_vs = s[2];
    bs_pg[0] = bs_pages();
    rc = ((s32 (__attribute__((stdcall)) *)(u32 *))kx_export(327))(s);                   /* XeLoadSection */
    if (rc < 0) { bs_state = 3; bs_rc = (u32)rc; return; }
    bs_pg[1] = bs_pages();
    ((void (*)(void))BOOT_VA)();                                                              /* the switch does not return; every other outcome does */
    bs_rc = (u32)((s32 (__attribute__((stdcall)) *)(u32 *))kx_export(328))(s);          /* XeUnloadSection */
    bs_pg[2] = bs_pages();
    bs_state = 4;
}
