/* SPDX-License-Identifier: GPL-2.0-only
 * probe1: the kernel file and the key block file, through the running kernel's file calls (#780). Read access only and FILE_OPEN, so nothing can be created,
 * written, renamed or deleted. The Go tests run these functions on the interpreter with the three kernel calls answered by the test, and check what it asked for.
 * Shared with the game's cave (#827, src/dev/swap.c), where kthunk is filled from the kernel's export table. */
#include "kfile.h"

struct astr { u16 len, max; const char *buf; };      /* the kernel's ANSI_STRING */
struct oattr { u32 root; struct astr *name; u32 attr; }; /* OBJECT_ATTRIBUTES on the Xbox: root, name pointer, attributes */
struct iosb { u32 status, info; };
#define SC __attribute__((stdcall))

u32 read_file_at(const char *path, u32 path_len, u32 offset, u8 *buf, u32 want, u32 *got) {
    struct astr as = {(u16)path_len, (u16)(path_len + 1), path};
    struct oattr oa = {0, &as, 0x40 /* OBJ_CASE_INSENSITIVE */};
    struct iosb io = {0, 0};
    u32 at[2] = {offset, 0}; /* LARGE_INTEGER */
    u32 h = 0;
    *got = 0;
    u32 st = ((u32(SC *)(u32 *, u32, struct oattr *, struct iosb *, u32, u32, u32, u32, u32))kthunk[K_NTCREATE])(
        &h, 0x80100000 /* GENERIC_READ | SYNCHRONIZE: no write access */, &oa, &io, 0, 0, 1 /* share read */, 1 /* FILE_OPEN: never creates */,
        0x60 /* FILE_SYNCHRONOUS_IO_NONALERT | FILE_NON_DIRECTORY_FILE */);
    if ((int)st < 0)
        return st;
    io.status = 0;
    io.info = 0;
    st = ((u32(SC *)(u32, u32, u32, u32, struct iosb *, u8 *, u32, u32 *))kthunk[K_NTREAD])(h, 0, 0, 0, &io, buf, want, offset ? at : 0);
    ((u32(SC *)(u32))kthunk[K_NTCLOSE])(h);
    *got = io.info;
    return (int)st < 0 ? st : 0;
}

u32 read_boot_file(const char *folder, u32 folder_len, const char *file, u32 file_len, u8 *buf, u32 want, u32 *got) {
    char name[256];
    u32 n = 0;
    *got = 0;
    if (folder_len + file_len >= sizeof name)
        return 0xC0000106; /* STATUS_NAME_TOO_LONG */
    for (u32 i = 0; i < folder_len; i++)
        name[n++] = folder[i];
    for (u32 i = 0; i < file_len; i++)
        name[n++] = file[i];
    name[n] = 0;
    return read_file_at(name, n, 0, buf, want, got);
}
