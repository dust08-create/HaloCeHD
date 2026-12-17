/* SPDX-License-Identifier: MIT
 * boot_sec.c - #900 (S5d of #889), #889 S5e: the boot-only code, its own object. EVERY flavour (release, playtest, dev): h7 build compiles it as the second object of the cave link (tools/h7/build_c.go).
 *
 * The linker script puts everything of this object at BOOT_VA, in the section H7BOOT (flags 5, not preloaded): boot_main is its first byte (the section .text.boot_entry comes first). src/dev/bootsec.c, the cave's stub,
 * loads the section (XeLoadSection), calls BOOT_VA, and frees it (XeUnloadSection). The code here is swap.c (and, in dev, kread.c) as they are (the PC tests compile the same files): what they share with the cave is declared
 * below, resolved by the one link (memset, memcpy; in dev also fx_open, fx_io, fx_close, dv_contig_alloc, dv_contig_free) or copied (the two export-table readers: ten lines of reads, free once the section is freed).
 * The results the PC reads stay in the cave (ks_state, ks_why, ks_id, ks_idw: bootsec.c). Add a boot-only job (#897's bake, #802's composer) by including its file below and calling it from boot_main.
 *
 * Flavour policy (#889 S5e; D-arch-303, D-arch-311, D-arch-316, D-arch-318):
 *   release   no marker check at all (D:\kswap.skip is not compiled in): bind the kernel calls, then every kernel but ours with the pinned SHA goes (ks_front(1) == KA_GO -> ksw_run, which
 *             swaps or refuses to the dashboard; a 64 MB console is refused there, KR_RAM). No kread.c, no fx_*, no dv_* (k_alloc is the kernel's MmAllocateContiguousMemoryEx, swap.c).
 *   playtest  the same, but the marker file kswap.skip beside the running xbe turns the swap off (ks_front(0)): read with swap_core.c's own sw_open, so this object still needs no fx_* of the cave.
 *   dev       unchanged: kread.c's ks_boot (the marker, the S1 read), with the cave's fx_* and dv_mem. */
typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef int s32;
#define BOOT_SEC 1
#define GS_HIGHEST 0x07FFAFFFu                                  /* as src/gpu_surf.c */
#if !defined(TELEM) && !defined(KS_SIZE)
#error "#889 S5e: a release or playtest build must carry the kernel pin (KS_SIZE, KS_H0..KS_H7 from src/recipe/kernel.tsv): without it every boot would refuse (KR_NOPIN)"
#endif
struct fx_astr { u16 len, max; char *buf; };                    /* as src/fsx.c */
void *memset(void *d, int c, u32 n);
void *memcpy(void *d, const void *s, u32 n);
#ifdef TELEM
u32 __attribute__((stdcall)) dv_contig_alloc(u32 n, u32 lo, u32 hi, u32 align, u32 prot);   /* src/dev/dv_mem.c (dev only) */
void __attribute__((stdcall)) dv_contig_free(u32 va, u32 n);
#endif
extern volatile u32 h7_kthunk[];                                /* #976: XBE kernel import thunk table (src/bootsec.c) — ZERO kx_export() in H7BOOT */

#include "swap.c"
#include "ui_bake.c"                                          /* #897 S1: after swap.c (sw_open/sw_read/sw_close, kthunk); called from boot_main only when no swap is about to happen */

#if defined(TELEM) || defined(PLAYTEST)
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")
/* 1 when the marker file kswap.skip sits beside the running xbe (its folder from XeImageFileName via kthunk, the host kernel's own path form; read access, nothing written, the handle closed again). */
static u32 bs_skip(void)
{
    static const char nm[] = "kswap.skip";
    static char p[272];
    const struct fx_astr *img = (const struct fx_astr *)kthunk[K_IMAGENAME];
    u32 n, i; void *h; s32 st;
    if (!img || !img->buf || !img->len) return 0;
    for (n = img->len; n && img->buf[n - 1u] != '\\'; n--) ;            /* n: the folder with its backslash */
    if (!n || n + sizeof nm > sizeof p) return 0;
    for (i = 0; i < n; i++) p[i] = img->buf[i];
    for (i = 0; i < sizeof nm; i++) p[n + i] = nm[i];
    st = sw_open(p, n + sizeof nm - 1u, 1u, 0x60u, &h);
    if (st < 0 || !h) return 0;
    sw_close(h);
    return 1;
}
#pragma GCC pop_options
#endif

#ifdef TELEM
#include "kread.c"

/* ks_boot returns only when no swap or refusal took the machine (KA_NOOP/KA_NONE); then the ui.map bake decision may run. */
void __attribute__((section(".text.boot_entry"))) boot_main(void) { ks_boot(); uibake_run(); }
#else
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")
void __attribute__((section(".text.boot_entry"))) boot_main(void)
{
    u32 mode = 1u;
    swap_bind();                                        /* kthunk first: ks_idcheck, k_alloc, sw_open and the refusal path use it */
#ifdef PLAYTEST
    if (bs_skip()) mode = 0;                            /* D-arch-303, D-arch-318: playtest only; release never looks */
#endif
    if (ks_front(mode) == KA_GO) ksw_run();             /* does not return: the swap, or a refusal that ends at the dashboard */
    uibake_run();                                       /* KA_NOOP (our kernel runs) or KA_NONE (playtest marker): no swap follows, so Z: may be touched (#897) */
}
#pragma GCC pop_options
#endif
