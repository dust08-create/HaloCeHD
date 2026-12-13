/* SPDX-License-Identifier: GPL-2.0-only
 * Test harness of tools/xbepack/cave_test.go (#827): src/dev/swap.c, the game's cave's copy of the loader's swap code, compiled as the cave compiles it (the
 * file itself, not a copy) around a fake kernel. The cave's kx_export (src/helpers.h) reads the kernel's export table; here every ordinal is a trap address
 * that the test's x86 interpreter answers (0xFFF00000 + 0x10 * slot): the file calls, the three memory calls, and a trap for anything else, which fails the test. */
typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;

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
    }
    return (void *)(0xFFF01000u + ord * 16u); /* anything else: a trap that names its ordinal */
}

#include "../../../src/dev/swap.c"

void _start(void) { for (;;) ; }
