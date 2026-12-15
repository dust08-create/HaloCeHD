/* SPDX-License-Identifier: MIT
 * boot_sec.c - #900 (S5d of #889): the boot-only code, its own object. TELEM + DETCTR builds only (h7 build compiles it as the second object of the cave link, tools/h7/build_c.go; 0 bytes in every other build).
 *
 * The linker script puts everything of this object at BOOT_VA, in the section H7BOOT (flags 5, not preloaded): boot_main is its first byte (the section .text.boot_entry comes first). src/dev/bootsec.c, the cave's stub,
 * loads the section (XeLoadSection), calls BOOT_VA, and frees it (XeUnloadSection). The code here is swap.c and kread.c as they are (the PC tests compile the same two files): what they share with the cave is declared
 * below, resolved by the one link (fx_open, fx_io, fx_close, memset, memcpy, dv_contig_alloc, dv_contig_free) or copied (the two export-table readers: ten lines of reads, free once the section is freed).
 * The results the PC reads stay in the cave (ks_state, ks_why, ks_id, ks_idw: bootsec.c). Add a boot-only job (#897's bake, #802's composer) by including its file below and calling it from boot_main. */
typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef int s32;
#define BOOT_SEC 1
#define GS_HIGHEST 0x07FFAFFFu                                  /* as src/gpu_surf.c */
struct fx_astr { u16 len, max; char *buf; };                    /* as src/fsx.c */
void *memset(void *d, int c, u32 n);
void *memcpy(void *d, const void *s, u32 n);
s32 fx_open(const char *p, u32 n, void **h, u32 access, u32 disp, u32 opts, u32 attr);   /* src/fsx.c */
void fx_close(void *h);
u32 fx_io(void *h, u32 wr, void *p, u32 n, const u32 *at);
u32 __attribute__((stdcall)) dv_contig_alloc(u32 n, u32 lo, u32 hi, u32 align, u32 prot);   /* src/dev/dv_mem.c */
void __attribute__((stdcall)) dv_contig_free(u32 va, u32 n);

static void *kx_export(u32 ord)             /* as src/helpers.h */
{
    u8 *b = (u8 *)0x80010000u; u32 nt = *(u32 *)(b + 0x3C), ed = *(u32 *)(b + nt + 0x78);
    u32 *fn = (u32 *)(b + *(u32 *)(b + ed + 0x1C));
    return b + fn[ord - *(u32 *)(b + ed + 0x10)];
}
static u32 kx_has(u32 ord)
{
    u8 *b = (u8 *)0x80010000u; u32 nt = *(u32 *)(b + 0x3C), ed = *(u32 *)(b + nt + 0x78);
    u32 i = ord - *(u32 *)(b + ed + 0x10);
    return i < *(u32 *)(b + ed + 0x14) && *(u32 *)(b + *(u32 *)(b + ed + 0x1C) + 4u * i) != 0;
}

#include "swap.c"
#include "kread.c"

void __attribute__((section(".text.boot_entry"))) boot_main(void) { ks_boot(); }
