/* SPDX-License-Identifier: GPL-2.0-only
 * probe1: reading the kernel file and the key block file (#780). */
#ifndef PROBE1_KFILE_H
#define PROBE1_KFILE_H
#include "../common/common.h"

/* Reads the file `file` (file_len characters, no terminator) from the folder (a path up to and including its last backslash) into buf, at most want bytes.
 * Returns 0, or the NTSTATUS of the first call that failed; *got is the number of bytes read. */
u32 read_boot_file(const char *folder, u32 folder_len, const char *file, u32 file_len, u8 *buf, u32 want, u32 *got);
/* The same for a whole path (path_len characters) and a byte offset into the file: the game's own xbe, whose section H7KRNL holds the kernel (#827). Offset 0
 * asks for no offset. Same access: read only, FILE_OPEN. */
u32 read_file_at(const char *path, u32 path_len, u32 offset, u8 *buf, u32 want, u32 *got);
#endif
