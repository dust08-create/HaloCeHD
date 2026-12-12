/* SPDX-License-Identifier: GPL-2.0-only
 * probe1: reading the kernel file and the key block file (#780). */
#ifndef PROBE1_KFILE_H
#define PROBE1_KFILE_H
#include "common.h"

/* Reads the file `file` (file_len characters, no terminator) from the folder (a path up to and including its last backslash) into buf, at most want bytes.
 * Returns 0, or the NTSTATUS of the first call that failed; *got is the number of bytes read. */
u32 read_boot_file(const char *folder, u32 folder_len, const char *file, u32 file_len, u8 *buf, u32 want, u32 *got);
#endif
