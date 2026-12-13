/* SPDX-License-Identifier: GPL-2.0-only
 * Test harness of tools/xbepack/cave_test.go and kswap_test.go (#827, #841): src/dev/swap.c and src/dev/kread.c, the game's cave's copy of the loader's swap code and its
 * boot hook, compiled as the cave compiles them (the files themselves, not copies) around a fake kernel. The cave's kx_export (src/helpers.h) reads the kernel's export
 * table; here every ordinal is a trap address that the test's x86 interpreter answers (0xFFF00000 + 0x10 * slot): the file calls, the three memory calls, and a trap for
 * anything else, which fails the test. Export 447 (the kernel id block) and 326 (XeImageFileName) are memory the test writes (0x00F10000, 0x00F10100). What stands in for the
 * rest of the game's cave is only what the two files call and the tests do not judge: the dev region's allocator (it forwards to the kernel's allocation trap), S1's file layer
 * (it counts its calls and fails the open) and the ini key reader (the same text as src/fsx.c, a test compares them). */
typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef int s32;

#define GS_HIGHEST 0x07FFAFFFu
struct fx_astr { u16 len, max; char *buf; };

void *memset(void *d, int c, u32 n) { u8 *p = d; while (n--) *p++ = (u8)c; return d; }
void *memcpy(void *d, const void *s, u32 n) { u8 *p = d; const u8 *q = s; while (n--) *p++ = *q++; return d; }

static void *kx_export(u32 ord)
{
    switch (ord) {
    case 190: return (void *)0xFFF00010u; /* NtCreateFile */
    case 219: return (void *)0xFFF00020u; /* NtReadFile */
    case 187: return (void *)0xFFF00030u; /* NtClose */
    case 166: return (void *)0xFFF00040u; /* MmAllocateContiguousMemoryEx */
    case 173: return (void *)0xFFF00050u; /* MmGetPhysicalAddress */
    case 174: return (void *)0xFFF00060u; /* MmIsAddressValid */
    case 326: return (void *)0x00F10100u; /* XeImageFileName: a struct fx_astr the test writes */
    case 447: return (void *)0x00F10000u; /* oxos_kernel_id: the 48-byte block the test writes */
    }
    return (void *)(0xFFF01000u + ord * 16u); /* anything else: a trap that names its ordinal */
}
static u32 kx_has(u32 ord) { return ord != 447u || *(volatile u32 *)0x00F10000u != 0u; } /* absent: the block's first word is 0 */

/* the dev region's allocator: the cave's dv_contig_alloc, here the kernel's allocation call itself (the test's trap answers it) */
u32 __attribute__((stdcall)) dv_contig_alloc(u32 n, u32 lo, u32 hi, u32 align, u32 prot);
u32 h_free;
void __attribute__((stdcall)) dv_contig_free(u32 va, u32 n) { (void)va; (void)n; h_free++; }

#include "../../../src/dev/swap.c"

u32 __attribute__((stdcall)) dv_contig_alloc(u32 n, u32 lo, u32 hi, u32 align, u32 prot)
{
    return ((u32(__attribute__((stdcall)) *)(u32, u32, u32, u32, u32))0xFFF00040u)(n, lo, hi, align, prot); /* the test's MmAllocateContiguousMemoryEx trap (not through kthunk: the real dv_contig_alloc does not use it either) */
}

/* S1's file layer, as kread.c calls it: counted, and the open fails (the S1 read itself is not under test here) */
u32 h_fx_open, h_fx_io, h_fx_close;
static s32 fx_open(const char *p, u32 n, void **h, u32 access, u32 disp, u32 opts, u32 attr) { (void)p; (void)n; (void)h; (void)access; (void)disp; (void)opts; (void)attr; h_fx_open++; return -1; }
static u32 fx_io(void *h, u32 wr, void *p, u32 n, const u32 *at) { (void)h; (void)wr; (void)p; (void)n; (void)at; h_fx_io++; return 0; }
static void fx_close(void *h) { (void)h; h_fx_close++; }
/* the ini key reader: the same text as src/fsx.c's (a test compares them) */
static u32 fx_ini_key(const u8 *b, const char *key, u32 def)
{
    u32 i, v;
    while (*b) {
        for (i = 0; key[i] && b[i] == (u8)key[i]; i++) ;
        if (!key[i]) { for (v = 0, b += i; *b >= '0' && *b <= '9'; b++) v = v * 10u + (*b - '0'); return v; }
        while (*b && *b++ != 0x0A) ;
    }
    return def;
}

#include "../../../src/dev/kread.c"

void h_ks_boot(const u8 *ini) { ks_boot(ini); } /* (ks_boot is static) */

_Static_assert(__builtin_offsetof(struct ksw, ram_pages) == 0 && __builtin_offsetof(struct ksw, pde) == 16 && __builtin_offsetof(struct ksw, fb_lo) == 36 &&
               __builtin_offsetof(struct ksw, fill_jump) == 56 && __builtin_offsetof(struct ksw, game) == 68 && __builtin_offsetof(struct ksw, sec_raw) == 76 &&
               __builtin_offsetof(struct ksw, time_lo) == 84 && __builtin_offsetof(struct ksw, stage_va) == 92 && __builtin_offsetof(struct ksw, arg) == 108 &&
               __builtin_offsetof(struct ksw, parts) == 112, "kswap_test.go's offsets of struct ksw");

void _start(void) { for (;;) ; }
