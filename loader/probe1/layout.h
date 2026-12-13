/* SPDX-License-Identifier: GPL-2.0-only */
/* probe1 layout: the one source of every address the loader stages, copies to or avoids (#780, probe 1 of #774).
 * Plain `#define NAME NUMBER` lines are read by the Go build (nasm %define in layout.inc) and by tools/xbepack's tests, which check the ranges.
 * Physical addresses unless stated. The kernel's side of each number is in agent/oxos/probe1/CONTRACT.md. Licence: loader/NOTICE.md. */
#ifndef PROBE1_LAYOUT_H
#define PROBE1_LAYOUT_H

#define KFILE_NAME "oxos_probe1_kernel.bin" /* beside the loader's own xbe, same folder */
#define KEYFILE_NAME "oxos_probe1_keys.bin" /* the key block of CONTRACT section 2, same folder: used where it is read, never shown */
#define GAME_NAME "default.xbe"             /* the game the kernel starts: in the folder two levels above the loader's (<game>\h720dev\xbx\probe1.xbe) */
#define GAME_FOLDER_ABOVE "h720dev"         /* the loader's folder is <game>\h720dev\xbx\: its last two names */
#define GAME_FOLDER_OWN "xbx"

/* Where the staging block may come from: whole 4 MB regions 4..14 of RAM (16 MB .. 60 MB), asked for inside one region whose page-directory entry
 * is empty. CONTRACT section 5: nothing below 1 MB, not 0x400000-0x405FFF, not 0xC00000-0xC3FFFF, nothing at or above 0x03FE0000. */
#define STAGE_WIN_LO       0x01000000
#define STAGE_WIN_HI       0x03BFFFFF
#define STAGE_REGION_FIRST 4
#define STAGE_REGION_LAST  14

/* The staging block: page 0 holds the trampoline's parameters, its GDT, its code and its stack; page 1 is zeros (the source of the copy to page 2);
 * the record, the key block (read here, used where it lies, never shown) and the kernel file as read follow. */
#define ST_ZERO     0x1000  /* 4 KB of zeros */
#define ST_RECORD   0x2000  /* the 660-byte hand-over record, version 3 (CONTRACT section 3; the kernel's titles/hand_over_record.h) */
#define ST_KEYS     0x2400  /* the key block file as read, at most KEYS_MAX bytes */
#define ST_LIVE     0x2800  /* scratch for the live-range list (#827: not bss; the cave has none to spare): LIVE_MAX x 8 bytes, up to ST_IMAGE; stage_build leaves it alone */
#define LIVE_MAX    256     /* the game is about 750 pages: live.c merges physically adjacent pages, so the list stays short and a longer one is a refusal */
#define ST_IMAGE    0x3000  /* the kernel file as read: the image, byte for byte */
#define FILE_MAX    0x200000
#define KEYS_MIN    0x28
#define KEYS_MAX    0x400
#define STAGE_SLACK 0x1000  /* one page beyond the file, so a read of one byte more than expected shows a file that is too big */

/* Inside page 0 (offsets from the block's start P). */
#define PB_MAGIC     0x00   /* 'PRB1' */
#define PB_ENTRY     0x04   /* the kernel's entry, virtual (0x80010000 + AddressOfEntryPoint) */
#define PB_KEYS      0x08   /* physical address of the key block (KernelEntry's second argument) */
#define PB_RECORD    0x0C   /* physical address of the record (third argument) */
#define PB_NCOPY     0x10   /* number of copies, at most 4 */
#define PB_COPY      0x14   /* 4 x {source, destination, bytes}, physical; copy 0 is checksummed after the copy */
#define PB_BSS_DST   0x44   /* zero this range after the copies (physical); length 0 when the file already holds its bss */
#define PB_BSS_LEN   0x48
#define PB_SUM       0x4C   /* expected checksum of copy 0 (rol 1, add, per dword), computed by C from the staged file */
#define PB_FB        0x50   /* physical address of the frame buffer */
#define PB_FBDW      0x54   /* frame buffer size in dwords */
#define PB_FILL_JUMP 0x58   /* dword fill pattern: the checksum passed, the kernel is called next */
#define PB_FILL_BAD  0x5C   /* failure: the checksum of the copy differs, or the page-zero check failed */
#define PB_FILL_PG   0x60   /* failure: CR0.PG is still set after clearing it */
#define PB_HOLD      0x64   /* hold time in PM-timer ticks (3.375 MHz): before the jump, and on a failure */
#define PB_RESULT    0x68   /* written by the trampoline: 1 reached with paging off, 2 copy and checksum passed, 3 checksum failed, 4 PG failed */
#define PB_LED_JUMP  0x6C   /* three bytes: SMC LED pattern right before the jump, after a failed checksum, after a paging failure */
#define PB_LED_BAD   0x6D
#define PB_LED_PG    0x6E
#define PB_HOLD_GOOD 0x70   /* hold time in PM-timer ticks before the jump when all checks passed (0: none; PB_HOLD stays the time of the failure signs) */
#define PB_GDT       0x80   /* null, flat code 0x08, flat data 0x10 (24 bytes) */
#define PB_GDTR      0x98   /* limit (2 bytes) and base (4 bytes) */
#define TR_CODE      0x100  /* the trampoline's copy */
#define TR_CODE_MAX  0x700  /* it must end before the stack's low end */
#define PB_STACK_LOW 0x800
#define PB_STACK_TOP 0x1000 /* stack grows down from here: the three arguments and the return address land in this page */

/* What the kernel needs from the loader (CONTRACT sections 1, 3, 4, 6). */
#define K_PHYS      0x00010000  /* the image goes here, virtual 0x80010000 */
#define K_BASE      0x80010000
#define K_NT_MAGIC  0x4550
#define PAGE2_PHYS  0x00002000  /* zeroed: the 2BL's records live here, and Cerbios's own data would be misread */
#define PAGE2_LEN   0x1000
#define PD_PHYS     0x0000F000  /* the page directory the trampoline writes (4 KB) */
#define PD_LEN      0x1000
#define REC_SIZE    0x2C4       /* version 5 (#817): version 4 (#805: version 3, the 60 bytes of version 1, Length, PathLength, Path[256], Terminator, the partition table, its end mark, plus the host's system time) plus the kernel's SHA-256 and 'OXKI' */
#define REC_V1_SIZE 0x3C
#define REC_VERSION 5
#define REC_SHA_AT  0x2A0       /* the SHA-256 of the kernel file the loader copied (32 bytes: expect.h's, checked against the staged bytes) */
#define REC_SHA_END_AT 0x2C0    /* 'OXKI', the last four bytes */
#define REC_SHA_END_MAGIC 0x494B584F
#define REC_TIME_AT 0x294       /* the host kernel's KeSystemTime (100 ns since 1601): low word, then high word */
#define REC_TIME_END_AT 0x29C   /* 'OXKD', the last four bytes */
#define REC_TIME_END_MAGIC 0x444B584F
#define REC_PATH    0x44        /* the game's path, 256 bytes, NUL-terminated */
#define REC_PATH_MAX 255        /* characters */
#define REC_TERM    0x544B584F  /* 'OXKT' at offset 0x144, the end of the game part */
#define REC_TERM_AT 0x144
#define REC_PARTS_AT 0x148      /* 'OXKP', then the count (8), then the entries */
#define REC_PARTS_MAGIC 0x504B584F
#define REC_PARTS_COUNT 8
#define REC_PART_TABLE 0x150    /* 8 entries of 40 bytes (struct host_part) */
#define REC_PART_BYTES 40
#define REC_END_AT  0x290       /* 'OXKE', the last four bytes */
#define REC_END_MAGIC 0x454B584F
#define ARG_OXOS    0x534F584F  /* 'OXOS', KernelEntry's first argument */

/* Physical ranges (inclusive) the staging block, the record and the key block must stay out of: the kernel overwrites or hands them out. */
#define FORBID_A_LO 0x00000000  /* below 1 MB: page directory, 2BL records, the kernel's early data; with K_PHYS the image itself is a copy target */
#define FORBID_A_HI 0x000FFFFF
#define FORBID_B_LO 0x00400000  /* the 2BL's old area, zeroed at the kernel's start */
#define FORBID_B_HI 0x00405FFF
#define FORBID_C_LO 0x00C00000  /* the splash area */
#define FORBID_C_HI 0x00C3FFFF
#define FORBID_D_LO 0x03FE0000  /* GPU instance memory and the page tables, and everything above 64 MB */
#define FORBID_D_HI 0xFFFFFFFF

/* Where the I/O quiesce reaches (physical, mapped for the moment through MmMapIoSpace). */
#define MMIO_USB0 0xFED00000
#define MMIO_USB1 0xFED08000
#define MMIO_NIC  0xFEF00000
#define MMIO_AC97 0xFEC00000

#endif
