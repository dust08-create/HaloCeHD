/* SPDX-License-Identifier: GPL-2.0-only
 * probe1: the stage block builder (#780). Everything the trampoline reads is written here, by one function with no hardware access, so the Go tests
 * run it and then the trampoline on the same small x86 interpreter and check the machine state at the call into the kernel. Licence: loader/NOTICE.md. */
#ifndef PROBE1_STAGE_H
#define PROBE1_STAGE_H

#include "../common/common.h"
#include "parts.h"

struct stage_args {
    u8 *P;            /* the block as the loader sees it (virtual) */
    u32 ph;           /* the same block, physical */
    u32 entry;        /* the kernel's entry, virtual */
    u32 image_len;    /* the kernel image at P + ST_IMAGE: copied to K_PHYS */
    u32 bss_len;      /* bytes to zero above the image's end after the copy; 0 when the file holds its bss */
    u32 fb_phys, fb_dwords;
    u32 fill_jump, fill_bad, fill_pg; /* screen fills, already in the frame buffer's pixel format */
    const char *game; /* the game's path for the record (version 2): "\Device\...\default.xbe" */
    u32 game_len;     /* its characters, 1 to REC_PATH_MAX */
    const struct host_part *parts; /* the host's answer for partitions 0 to 7 (parts.h, PARTS_COUNT entries): copied into the record */
    u32 time_lo, time_hi;          /* the host kernel's KeSystemTime read just before (0 and 0 when it could not be read): copied into the record's time (version 4) */
    const u8 *kernel_sha;          /* 32 bytes: the SHA-256 of the kernel file at ST_IMAGE (version 5, export 447); null is STAGE_NO_SHA */
};
enum { STAGE_OK = 0, STAGE_TRAMP_BIG = 1, STAGE_TRAMP_COPY = 2, STAGE_BAD_GAME = 3, STAGE_NO_PARTS = 4, STAGE_NO_SHA = 5 };
/* Writes the parameters, the GDT, the trampoline's copy, the zero page and the record. Returns a STAGE_ code. The kernel file at ST_IMAGE and the live-range list at
 * ST_LIVE are not touched (the clear stops at ST_LIVE). The key argument is written 0. */
int stage_build(const struct stage_args *a);

#endif
