/* probe0 layout: the one source of every address the probe stages or avoids (#776, probe 0 of #774).
 * Plain `#define NAME NUMBER` lines only: the Go build turns each into a nasm %define (layout.inc), and tools/xbepack's
 * test parses this file to check the ranges. Physical addresses unless stated. Licence: GPL-2.0-only, see loader/NOTICE.md. */
/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef PROBE0_LAYOUT_H
#define PROBE0_LAYOUT_H

/* Where the staging block may come from: whole 4 MB regions 4..14 of RAM (16 MB .. 60 MB). The first 16 MB hold the
 * kernel image, the page directory (0xF000), the splash records (0x2000), the old 2BL area (0x400000) and the splash
 * picture (0xC00000); the last 4 MB of a 64 MB console hold the GPU instance memory and the page-table array.
 * The staging block is asked for inside one region, and that region's page-directory entry must be empty. */
#define STAGE_WIN_LO       0x01000000   /* first byte of region 4 */
#define STAGE_WIN_HI       0x03BFFFFF   /* last byte of region 14 */
#define STAGE_REGION_FIRST 4
#define STAGE_REGION_LAST  14
#define STAGE_SIZE         0x20000      /* 128 KB, page aligned by the allocator */

/* Inside the block (offsets from its start P). */
#define PB_MAGIC     0x00   /* 'PRB0' */
#define PB_SRC       0x04   /* physical address of the test block's source */
#define PB_DST       0x08   /* physical address where the trampoline copies it */
#define PB_LEN       0x0C   /* test block bytes */
#define PB_SUM       0x10   /* expected checksum of the copy (rol 1, add), computed by C from the source */
#define PB_FB        0x14   /* physical address of the frame buffer */
#define PB_FBDW      0x18   /* frame buffer size in dwords */
#define PB_FILL_OK   0x1C   /* dword fill pattern: success */
#define PB_FILL_SUM  0x20   /* failure: the copy's checksum differs */
#define PB_FILL_PG   0x24   /* failure: CR0.PG is still set after clearing it */
#define PB_HOLD      0x28   /* hold time in PM-timer ticks (3.375 MHz) */
#define PB_RESULT    0x2C   /* written by the trampoline: 1 reached with paging off, 2 passed, 3 sum failed, 4 PG failed */
#define PB_LED_OK    0x30   /* three bytes: SMC LED pattern for success, sum failure, paging failure */
#define PB_LED_SUM   0x31
#define PB_LED_PG    0x32
#define PB_GDT       0x80   /* null, flat code 0x08, flat data 0x10 (24 bytes) */
#define PB_GDTR      0x98   /* limit (2 bytes) and base (4 bytes) */
#define TR_CODE      0x100  /* the trampoline's copy */
#define TR_CODE_MAX  0x700  /* it must end before the stack's low end */
#define PB_STACK_LOW 0x800
#define PB_STACK_TOP 0x1000 /* stack grows down from here */
#define BLK_SRC      0x2000 /* test block source */
#define BLK_DST      0x8000 /* test block destination */
#define BLK_LEN      0x4000

/* Forbidden physical ranges (inclusive): nothing is copied, mapped for writing or staged there. */
#define FORBID_LOW_LO     0x00000000  /* page 0 .. the kernel's image, 0x2000 splash records, 0xF000 page directory, 0x10000 kernel */
#define FORBID_LOW_HI     0x00FFFFFF
#define FORBID_PD_LO      0x0000F000  /* the 2BL's page directory (the live one is also checked from CR3 at run time) */
#define FORBID_PD_HI      0x0000FFFF
#define FORBID_KERNEL_LO  0x00010000  /* the kernel image copied by the real jump */
#define FORBID_KERNEL_HI  0x000FFFFF
#define FORBID_TOP_LO     0x03C00000  /* GPU instance memory and page-table array at the top of 64 MB */
#define FORBID_TOP_HI     0x03FFFFFF

/* Where the I/O quiesce reaches (physical, mapped for the moment through MmMapIoSpace). */
#define MMIO_USB0 0xFED00000
#define MMIO_USB1 0xFED08000
#define MMIO_NIC  0xFEF00000
#define MMIO_AC97 0xFEC00000

#endif
