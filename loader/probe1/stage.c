/* SPDX-License-Identifier: GPL-2.0-only
 * probe1: the stage block builder (#780); see stage.h. The record is the version 1 hand-over record of agent/oxos/probe1/CONTRACT.md section 3. */
#include "stage.h"
#include "../common/check.h"

#define LED_JUMP_SIGN 0xF5 /* quarters: orange, red, orange, red: the loader's last sign, before the kernel's own fast green blink (0x0A) */
#define LED_BAD_SUM   0xF0 /* RRRR: the copy did not check out */
#define LED_BAD_PG    0x3C /* R R G G in quarter order: paging did not switch off */

int stage_build(const struct stage_args *a) {
    u32 tramp_len = (u32)((u8 *)tramp_end - (u8 *)tramp_start);
    if (tramp_len > TR_CODE_MAX)
        return STAGE_TRAMP_BIG;
    if (a->game_len < 1 || a->game_len > REC_PATH_MAX)
        return STAGE_BAD_GAME;
    if (!a->parts)
        return STAGE_NO_PARTS;
    if (!a->kernel_sha)
        return STAGE_NO_SHA;
    for (u32 i = 0; i < a->game_len; i++)
        if ((u8)a->game[i] < 0x20 || (u8)a->game[i] > 0x7E)
            return STAGE_BAD_GAME; /* the kernel takes printable ASCII only */
    u8 *P = a->P;
    u32 ph = a->ph;
    memset(P, 0, ST_LIVE); /* page 0, the zero page and the record: the live-range list and the file above are left alone */
    u32 *p = (u32 *)P;
    p[PB_MAGIC / 4] = 0x31425250; /* PRB1 */
    p[PB_ENTRY / 4] = a->entry;
    p[PB_KEYS / 4] = 0; /* no key block (#834): the kernel's second argument is 0 */
    p[PB_RECORD / 4] = ph + ST_RECORD;
    p[PB_NCOPY / 4] = 2;
    p[PB_COPY / 4 + 0] = ph + ST_IMAGE; /* the kernel image, to 0x10000 */
    p[PB_COPY / 4 + 1] = K_PHYS;
    p[PB_COPY / 4 + 2] = a->image_len;
    p[PB_COPY / 4 + 3] = ph + ST_ZERO; /* a page of zeros, to page 2 */
    p[PB_COPY / 4 + 4] = PAGE2_PHYS;
    p[PB_COPY / 4 + 5] = PAGE2_LEN;
    p[PB_BSS_DST / 4] = K_PHYS + a->image_len; /* CONTRACT section 1: the file holds its bss, so nothing above its end to clear */
    p[PB_BSS_LEN / 4] = a->bss_len;
    p[PB_SUM / 4] = sumdw(P + ST_IMAGE, a->image_len);
    p[PB_FB / 4] = a->fb_phys;
    p[PB_FBDW / 4] = a->fb_dwords;
    p[PB_FILL_JUMP / 4] = a->fill_jump;
    p[PB_FILL_BAD / 4] = a->fill_bad;
    p[PB_FILL_PG / 4] = a->fill_pg;
    p[PB_HOLD / 4] = 5062500; /* 1.5 s: the failure signs stay long enough to see */
    p[PB_HOLD_GOOD / 4] = 0;  /* nothing shown when every check passed: no wait before the jump */
    P[PB_LED_JUMP] = LED_JUMP_SIGN;
    P[PB_LED_BAD] = LED_BAD_SUM;
    P[PB_LED_PG] = LED_BAD_PG;
    u32 *g = (u32 *)(P + PB_GDT);
    g[2] = 0x0000FFFF; g[3] = 0x00CF9A00; /* 0x08 flat code */
    g[4] = 0x0000FFFF; g[5] = 0x00CF9200; /* 0x10 flat data */
    P[PB_GDTR] = 23; P[PB_GDTR + 1] = 0;
    u32 gb = ph + PB_GDT;
    P[PB_GDTR + 2] = (u8)gb; P[PB_GDTR + 3] = (u8)(gb >> 8); P[PB_GDTR + 4] = (u8)(gb >> 16); P[PB_GDTR + 5] = (u8)(gb >> 24);
    memcpy(P + TR_CODE, (const void *)tramp_start, tramp_len);
    for (u32 i = 0; i < tramp_len; i++)
        if (P[TR_CODE + i] != ((const u8 *)tramp_start)[i])
            return STAGE_TRAMP_COPY;
    u32 *rec = (u32 *)(P + ST_RECORD); /* version 5, 708 bytes (version 4 with the SHA at the end; version 4 is 672 bytes: version 3 with the time at the end), version 3 as it was: the 60 bytes of version 1, Length, PathLength, Path[256], Terminator, the partition table, the end */
    rec[0] = 0x464B584F;               /* 'OXKF' */
    rec[1] = ph + ST_RECORD;           /* Self */
    rec[2] = REC_VERSION;              /* Version */
    rec[3] = 0;                        /* Flags 0: the kernel checks the X and B buttons itself during its splash (hold X for the File Manager) */
    rec[4] = 0;                        /* BootFlags */
    {
        static const char who[] = "H720 probe1 loader"; /* FlashedVersion, NUL-terminated, at most 23 characters */
        for (u32 i = 0; i < sizeof who; i++)
            ((char *)(rec + 5))[i] = who[i];
    }
    rec[REC_V1_SIZE / 4] = REC_SIZE;    /* Length */
    rec[REC_V1_SIZE / 4 + 1] = a->game_len; /* PathLength */
    for (u32 i = 0; i < a->game_len; i++)
        ((char *)rec)[REC_PATH + i] = a->game[i]; /* Path: the block above was cleared, so it ends in NULs */
    rec[REC_TERM_AT / 4] = REC_TERM;    /* Terminator of the game part */
    rec[REC_PARTS_AT / 4] = REC_PARTS_MAGIC;
    rec[REC_PARTS_AT / 4 + 1] = REC_PARTS_COUNT;
    for (u32 n = 0; n < REC_PARTS_COUNT; n++) {
        const u32 *e = (const u32 *)&a->parts[n];
        u32 *d = rec + REC_PART_TABLE / 4 + n * (REC_PART_BYTES / 4);
        for (u32 i = 0; i < REC_PART_BYTES / 4; i++)
            d[i] = n ? e[i] : 0; /* entry 0 is never used: zero, whatever was passed */
        if (n) {
            d[7] = 0; /* the reserved words are zero in the record, whatever was passed */
            d[9] = 0;
        }
    }
    rec[REC_END_AT / 4] = REC_END_MAGIC; /* End */
    rec[REC_TIME_AT / 4] = a->time_lo;   /* version 4: the host kernel's system time, for the kernel to start its own clock from */
    rec[REC_TIME_AT / 4 + 1] = a->time_hi;
    rec[REC_TIME_END_AT / 4] = REC_TIME_END_MAGIC;
    for (u32 i = 0; i < 32; i++)         /* version 5 (#817): the kernel file's SHA-256, then 'OXKI' (the kernel keeps it for export 447) */
        ((u8 *)rec)[REC_SHA_AT + i] = a->kernel_sha[i];
    rec[REC_SHA_END_AT / 4] = REC_SHA_END_MAGIC;
    return STAGE_OK; /* ScreenPhysical, ScreenBytes, DisplayMode, DisplayCr25 stay 0: the kernel sets its own mode */
}
