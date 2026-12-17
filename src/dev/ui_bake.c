/* SPDX-License-Identifier: MIT
 * ui_bake.c - #897 S1: the boot-only ui.map Z: cache bake skeleton, inside H7BOOT (#included by src/dev/boot_sec.c after swap.c; freed with the section
 * after boot, so 0 bytes resident RAM and 0 bytes in .cave). S1 only decides HIT vs MISS and records it; S2 plugs the inflate/compose/stamp-write into the
 * MISS arm. Nothing here writes to Z: yet, and every failure is non-fatal (the game boots; uibake_state/uibake_err in src/bootsec.c say what happened).
 *
 * boot_main calls uibake_run only when no kernel swap is about to happen (ks_front == KA_NOOP, our pinned kernel already runs, or KA_NONE, the kswap.skip
 * marker in playtest/dev): never write to Z: before swapping kernels. Kernel calls go through kthunk[]/h7_kthunk[] and swap_core.c's sw_open/sw_read/sw_close
 * only: ZERO kx_export()/kx_has() in H7BOOT (#976, StellarOS). */
#include "ui_bake.h"

extern u32 uibake_state, uibake_err;                            /* src/bootsec.c: the results stay resident for xbx peek */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")                                      /* cold boot code, integer only */

/* NtQueryInformationFile (ordinal 211) is in Halo CE's original 134 kernel thunks at h7_kthunk[54] (0x1D6620 + 54*4). */
#define UIBAKE_TK_QUERYINFO 54u

/* The source file's size and last-write time via FileNetworkOpenInformation (class 34; class 5 returned 0xC000000D on Cerbios, #898):
 * { Creation, LastAccess, LastWrite, Change, AllocationSize, EndOfFile } as 64-bit words, then attributes/reserved: 56 bytes. 0, or the NTSTATUS. */
static s32 uibake_src_meta(void *h, u32 *size, u32 *mtime_lo, u32 *mtime_hi)
{
    u8 info[56]; struct sw_iosb io; u32 fn, i; s32 st;
    fn = UIBAKE_TK_QUERYINFO ? h7_kthunk[UIBAKE_TK_QUERYINFO] : 0;
    if (!fn) return (s32)0xC0000002u;                           /* STATUS_NOT_IMPLEMENTED: see UIBAKE_TK_QUERYINFO above */
    for (i = 0; i < sizeof info; i++) info[i] = 0;
    io.status = 0; io.info = 0;
    st = ((s32 (SW_SC *)(void *, void *, void *, u32, u32))fn)(h, &io, info, sizeof info, 34u);
    if (st < 0) return st;
    if (uibake_r32(info + 44)) return (s32)0xC000000Du;         /* EndOfFile above 4 GB is not a ui.map */
    *mtime_lo = uibake_r32(info + 16);
    *mtime_hi = uibake_r32(info + 20);
    *size = uibake_r32(info + 40);
    return 0;
}

void uibake_run(void)
{
    static const char src[] = "\\??\\D:\\maps\\ui.map";
    static const char dst[] = "\\??\\Z:\\cache002.map";         /* slot 2 = ui.map; Z: is mounted at kernel_init on Cerbios and OXOS (#898) */
    static u8 hdr[UIBAKE_HDR_BYTES];                            /* static: 2 KB stays off the boot stack, in H7BOOT bss freed after boot */
    void *h; s32 st; u32 got, size, mtime_lo, mtime_hi;
    uibake_state = UIBAKE_ERR_META; uibake_err = 0;
    if (!kthunk[K_NTCREATE] || !kthunk[K_NTREAD] || !kthunk[K_NTCLOSE]) { uibake_err = 0xC0000002u; return; }  /* swap_bind has not run: do not call through empty slots */
    st = sw_open(src, sizeof src - 1u, 1u, 0x60u, &h);
    if (st < 0 || !h) { uibake_state = UIBAKE_ERR_SRC; uibake_err = st < 0 ? (u32)st : 0xC0000001u; return; }
    st = uibake_src_meta(h, &size, &mtime_lo, &mtime_hi);
    sw_close(h);
    if (st < 0) { uibake_err = (u32)st; return; }               /* state stays UIBAKE_ERR_META */
    st = sw_open(dst, sizeof dst - 1u, 1u, 0x60u, &h);          /* read-only in S1: the bake (S2) reopens for write on a MISS */
    if (st < 0 || !h) { uibake_state = UIBAKE_ERR_Z; uibake_err = st < 0 ? (u32)st : 0xC0000001u; return; }
    st = sw_read(h, hdr, UIBAKE_HDR_BYTES, 0, &got);
    sw_close(h);
    if (st < 0 || got != UIBAKE_HDR_BYTES) { uibake_state = UIBAKE_ERR_Z; uibake_err = st < 0 ? (u32)st : 0; return; }
    if (!uibake_header_valid(hdr)) { uibake_state = UIBAKE_ERR_Z; return; }
    /* S2: on MISS, inflate/compose here and write the payload plus uibake_stamp_fill's stamp back; S1 records the decision and leaves cache002.map untouched. */
    uibake_state = uibake_stamp_match(hdr, UIBAKE_RECIPE_VER, size, mtime_lo, mtime_hi) ? UIBAKE_HIT : UIBAKE_MISS;
}
#pragma GCC pop_options
