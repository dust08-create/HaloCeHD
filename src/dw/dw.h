/* dw.h - the debug watchdog / recovery module (#659 design, slice S1 #670): the fixed 4 MB arena layout shared with the Go reader (tools/h7dump).
 * TELEM and PLAYTEST builds only (D-arch-176: release carries no debug code, 0 bytes). The macros below are the ONE source of the layout: tools/h7dump/layout_test.go
 * parses every `#define DW_*` of this file and fails when the Go constants differ, so the two sides cannot drift.
 *
 * The arena: 4 MB at physical 0x04C00000 (76 MB, owner D-arch-192: the upper 64 MB, reserved by dw_boot right AFTER patch_mem_limit_signature widened the kernel's
 * contiguous limit; the #668 probes: a cold boot refuses anything above 64 MB before that patch, the 56-60 MB band hung a quick reboot, 65-81 MB survives both the quick reboot and
 * the SMC reset). Kernel VA = 0x80000000 + physical (contiguous memory is identity mapped there).
 *
 *   0x000000  4 KB    control block (DW_C_* word offsets below)
 *   0x001000  60 KB   sealed crash record (S2, reserved)
 *   0x010000  64 KB   private fatal stack (S2, reserved)
 *   0x020000  128 KB  trace rings (this slice: six rings, DW_R_*; 0x2A000 bytes of the 128 KB used by the rings and their scratch)
 *   0x02C000  44 KB   S4 (#673): the fire-time snapshot of the control block (4 KB) and the six rings (0xA000), taken by dw_hs so the dump shows the crash moment, not the next boot's rings
 *   0x037000  4 KB    S4: the dump file's header page (built here, no allocation)
 *   0x038000  32 KB   S4: the dump's page class map, one byte per 4 KB page (DW_PC_*)
 *   0x040000  16 KB   EP area (S7, reserved)
 *   0x044000  128 KB  page hash table (S4): one u32 per physical page, 0 = not allocated at the crash (or the arena itself), else hash | 1 (1 = an all-zero page)
 *   0x064000  300 KB  page directory / table copy (S4): header page, the crashed process's PD, then up to 73 PTs
 *   0x0AF000  4 KB    (free: the S4 sentinel of tests/emu_mem64.py)
 *   0x0B0000  64 KB   next-boot report text buffer (S2 #671: dw_boot.c builds the report here, no allocation); S4: the dump's 64 KB write bounce buffer afterwards
 *   0x0C0000  to 0x3D0000  stash (S4): header page (magic, count, flags, u16 slot index per page of the first 4 MB), then up to 783 pages the quick reboot destroys
 *   0x3D0000  tail    boot-meter scratch (DW_OFF_METER: a fake control block at +0 and fake rings at +0x20000..+0x2A000; nothing else may use 0x3D0000 and up)
 * Every word is a little-endian u32. A ring is a power-of-two array of fixed records; `head` counts records ever written (never wraps in practice; the newest record is
 * (head - 1) & (nent - 1)), kept in the ring table of the control block so a reader needs nothing but the arena bytes. */
#ifndef DW_H
#define DW_H
#define DW_ARENA_PHYS   0x04C00000u
#define DW_ARENA_SIZE   0x00400000u
#define DW_MAGIC        0x31575744u      /* bytes 'D' 'W' 'W' '1' */
#define DW_VERSION      1u
#define DW_CTL_SIZE     0x1000u
/* S13 (#682): the controller input log, in the part of the 60 KB record area the sealed record does not use (it needs about 2 KB). Prefix DWI_, not DW_: the Go layout test of h7dump covers DW_ only.
 *   DWI_OFF_LOG + 0x000  header words (DWI_W_* in dw_input.c) and two markers     +0x100  trail, 256 x 16 B {tick, seed0, position hash, 0}     +0x1100  the frame stream
 * The bundle file input.bin (D:\crashes\<id>\): a DWI_B_HDR byte header of u32 words [0 magic, 1 version 1, 2 flags (bit 0 stream incomplete), 3 snapshot seq, 4 snapshot tick, 5 seed0, 6 seed1,
 * 7 end tick, 8 end seed0, 9 end position hash, 10 stream bytes, 11 trail entries, 12 crc (fx_crc) of the stream, 13 boot that crashed, 14 difficulty (0xFFFF unknown), 22..29 the map name, 32 bytes NUL padded
 * at byte 0x58], then the stream, then the trail. snap.bin: the Z: slot file (a 4 KB header page and the 0x345000 scene bytes). */
#define DWI_OFF_LOG     0x004000u
#define DWI_LOG_SIZE    0x00C000u
#define DWI_L_MAGIC     0x4C495744u      /* bytes 'D' 'W' 'I' 'L' */
#define DWI_L_TRAIL     0x000100u
#define DWI_L_STREAM    0x001100u
#define DWI_TRAIL_N     256u
#define DWI_B_MAGIC     0x42495744u      /* bytes 'D' 'W' 'I' 'B' */
#define DWI_B_HDR       0x80u
#define DWI_B_MAP       0x58u
#define DW_OFF_RECORD   0x001000u
#define DW_OFF_FSTACK   0x010000u
#define DW_OFF_RINGS    0x020000u
#define DW_OFF_SNAP     0x02C000u        /* S4: control block copy (+0, 4 KB) and rings copy (+0x1000, DW_RINGS_SIZE) taken at the fire */
#define DW_SNAP_RINGS   0x001000u
#define DW_RINGS_SIZE   0x00A000u        /* the six rings: DW_OFF_RINGS .. DW_CLEAR_SIZE */
#define DW_OFF_DHDR     0x037000u
#define DW_OFF_PMAP     0x038000u
#define DW_PMAP_SIZE    0x008000u
#define DW_OFF_EP       0x040000u
#define DW_OFF_HASH     0x044000u
#define DW_OFF_PTCOPY   0x064000u
#define DW_OFF_REPORT   0x0B0000u
#define DW_REPORT_SIZE  0x010000u
#define DW_OFF_STASH    0x0C0000u
#define DW_OFF_METER    0x3D0000u
#define DW_CLEAR_SIZE  0x02A000u        /* the cold-boot clear: the control block through the end of the rings */

/* control block: byte offsets of u32 words */
#define DW_C_MAGIC      0x00u            /* written LAST at a cold init (the arena is valid only with magic + hdr_crc) */
#define DW_C_VERSION    0x04u
#define DW_C_SIZE       0x08u
#define DW_C_PHYS       0x0Cu
#define DW_C_BOOTSEQ    0x10u            /* boots since the arena was created (cold init = 1) */
#define DW_C_SURVIVED   0x14u            /* boots that found the arena intact (a quick reboot / SMC reset kept it) */
#define DW_C_FLAGS      0x18u            /* bit 0: this boot found the arena intact, bit 1: this boot created it */
#define DW_C_HDRCRC     0x1Cu            /* crc over version .. phys and the ring table without the heads */
#define DW_C_STAGE      0x20u            /* S2: the fatal path's stage word */
#define DW_C_STATE      0x24u            /* S2: idle / pending / dumping / done */
#define DW_C_HB_ISR     0x28u            /* S2: heartbeat of the clock ISR */
#define DW_C_HB_PRESENT 0x2Cu            /* heartbeat of Present: dw_frame bumps it (one per governed frame) */
#define DW_C_WAIT_CUR   0x30u            /* the wait site the CPU is in right now (DW_W_*), 0 = none */
#define DW_C_WAIT_T0    0x34u            /* TSC low word at that wait's entry */
#define DW_C_BOOT_TSC   0x38u            /* TSC low word at dw_boot */
#define DW_C_BOOT_TICK  0x3Cu            /* KeTickCount at dw_boot */
#define DW_C_COST       0x40u            /* metered cycles per record, six words in ring order (DW_R_*), x1: the warm-cache cost of one feed call, TSC cycles */
#define DW_C_COST_N     0x58u            /* the meter's iterations per ring */
#define DW_C_COST_BASE  0x5Cu            /* the empty meter loop, cycles per iteration (already subtracted from the six) */
#define DW_C_ARENA_VA   0x60u            /* the arena's kernel VA of this boot */
#define DW_C_BOOT_HEADS 0x68u            /* six words: the ring heads at this boot (records below them are the previous boot's, kept when the arena survived) */
#define DW_C_COST_RAW   0x80u            /* six words: the same cost, the store sequence alone (the feed also carries a dev-ledger scope, dev_begin / dev_end, which books its own cost out, D-arch-170) */
/* S2 (#671): the fatal path's words, all in the part of the control block the header crc does not cover */
#define DW_C_FIRES      0xA0u            /* fatal paths entered since the arena was created */
#define DW_C_STREAK     0xA4u            /* fires in a row without a boot that reached Present DW_HEALTHY_PRES (the quick reboot is used while this is < DW_STREAK_MAX) */
#define DW_C_CSEQ       0xA8u            /* the last crash id sequence number handed out (the id is C<seq>-<crc16 of the record>) */
#define DW_C_DROPPED    0xACu            /* fires whose record was not sealed because an earlier one was still unreported */
#define DW_C_TRIES      0xB0u            /* D: write tries of the pending report (at most DW_TRIES_MAX, then it is dropped) */
#define DW_C_RFAIL      0xB4u            /* reports lost: the writer died or gave up */
#define DW_C_DRILL      0xB8u            /* the drill spec (class << 16 | frame) already fired: an ini drill runs once per spec */
#define DW_C_REPORTED   0xBCu            /* reports written to D: since the arena was created */
#define DW_C_RESULT     0xC0u            /* what the last next-boot pass did (DW_RR_*) */
#define DW_C_FIRE_BOOT  0xC4u            /* DW_C_BOOTSEQ of the boot that fired */
#define DW_C_FIRE_MS    0xC8u            /* ms from the fatal path's entry to the reboot request (KeTickCount delta) */
#define DW_C_RESULT_MS  0xCCu            /* ms the next-boot report pass took */
#define DW_C_LASTID     0xD0u            /* the last report's folder name, 4 words (16 bytes, NUL padded) */
#define DW_C_QSTAT      0xE0u            /* S3 (#672) disk quiesce of the last fire: bit 0 idle reached (after the HDD select), 1 flush issued, 2 flush done (BSY clear, ERR clear), 3 a second try (kept: or-ed onto the first), 4 FLUSH CACHE EXT got ERR: FLUSH CACHE (0xE7) used; bits 8..15 alt status at idle, 16..23 status after the flush, 24..31 error register */
#define DW_C_QIDLE      0xE4u            /* TSC cycles from the quiesce start until the drive was idle (or the limit) */
#define DW_C_QFLUSH     0xE8u            /* TSC cycles the polled FLUSH CACHE EXT took (0 = not issued) */
#define DW_C_QSEL       0xECu            /* the drive-select register: bits 0..7 read before the quiesce changed it (0xA0 master / 0xB0 slave = the DVD was last), 8..15 read after the write of 0xA0 */
/* S4 (#673): the page hash / stash / dump words (the part of the control block the header crc does not cover; the ring table ends at 0x200) */
#define DW_C_HS_STATE   0x200u           /* 1 = the hash table, page table copy, stash and snapshot of the LAST fire are valid (written last by dw_hs); cleared when a fire starts */
#define DW_C_HS_TOP     0x204u           /* physical pages of RAM (MmQueryStatistics at boot), at most DW_HASH_PAGES */
#define DW_C_HS_NHASH   0x208u           /* pages hashed (allocated at the crash, outside the arena) */
#define DW_C_HS_NSTASH  0x20Cu           /* pages in the stash */
#define DW_C_HS_FLAGS   0x210u           /* DW_HF_* */
#define DW_C_HS_CYC     0x214u           /* TSC cycles of the whole dw_hs (snapshot, PT copy, hash, stash, crc) */
#define DW_C_HS_CYC_H   0x218u           /* TSC cycles of the page hash alone */
#define DW_C_HS_SEQ     0x21Cu           /* DW_C_FIRES at the hash: matched against the record by the next boot */
#define DW_C_HS_CRC     0x220u           /* dw_crc over the hash table (the next boot refuses a damaged table) */
#define DW_C_HS_RESET   0x224u           /* 1 = quick reboot requested after the hash, 2 = SMC reset (loses 37-54 MB too, #668 probe 2: the stash covers the quick reboot's loss only) */
#define DW_C_HS_NPT     0x228u           /* page tables copied */
#define DW_C_HS_CYC_S   0x22Cu           /* TSC cycles of the stash alone */
#define DW_C_DM_STATE   0x240u           /* the dump job: DW_DS_* */
#define DW_C_DM_PAGE    0x244u           /* next page the job will classify */
#define DW_C_DM_ERR     0x248u           /* DW_DE_* of the last failed / skipped job, or the NTSTATUS-like detail in the high half */
#define DW_C_DM_BOOT    0x24Cu           /* DW_C_BOOTSEQ of the boot that armed the job */
#define DW_C_DM_CNT     0x250u           /* 7 words: pages per class DW_PC_0..6 of the last job */
#define DW_C_DM_BYTES   0x270u           /* bytes the last job wrote */
#define DW_C_DM_MS      0x274u           /* KeTickCount ms from the job's start to its end */
#define DW_C_DM_FRAMES  0x278u           /* frames (ticks) the job needed */
#define DW_C_DM_MAXCYC  0x27Cu           /* the longest single tick of the job, TSC cycles */
#define DW_C_HS_BKT     0x2C0u           /* 32 words: TSC cycles the identity-map hash pass spent per 4 MB of physical RAM (where the slow memory is) */
#define DW_C_HS_NPASS2  0x2BCu           /* pages hashed through a user VA only (not in the identity map) */
#define DW_C_T_PRES1    0x280u           /* KeTickCount at the first Present of this boot (minus DW_C_BOOT_TICK = kernel_init to first Present, ms) */
#define DW_C_DM_DUMPS   0x284u           /* dumps completed since the arena was created */
#define DW_C_DM_SKIP    0x288u           /* jobs skipped (floor, no hash table, ...) */
#define DW_C_DM_FAILS   0x28Cu           /* jobs that failed or whose writer died */
#define DW_C_DM_PRUNED  0x290u           /* dump files rotated out */
#define DW_C_DM_T0      0x294u           /* KeTickCount at the job's start */
#define DW_C_DM_MODE    0x298u           /* 1 deferred (after the first Present), 2 early (kernel_init, the watchdog petted) */
#define DW_C_DM_FREE    0x29Cu           /* free MiB of D: when the job started */
#define DW_C_DM_ID      0x2A0u           /* the crash id of the job, 4 words */
#define DW_C_DM_CYC     0x2B0u           /* total TSC cycles spent in the job's ticks */
#define DW_C_HOLD_DUMP  0x360u           /* S9 (#678): 1 = `xbx recover dump` asked for a complete dump: the next boot runs this crash's dump in early mode whatever ini dwdump= says (cleared by dw_dump_arm) */
#define DW_C_HOLD_RES   0x364u           /* S9: how the last hold ended (DW_H_*), kept across the relaunch */
#define DW_C_HOLD_MS    0x368u           /* S9: ms the last hold lasted */
#define DWPR_C          0x380u          /* #684 probe (never merged): the shutdown-callback progress of the last quick reboot (dw_fire.c pr_wrap): [0] magic 'PR01', [1] pr_act, [2] nodes seen, [3] last event (slot << 8 | 1 enter, | 2 leave), [4] nodes unlinked (mask), [5] kernel ok, [6] tsc at the wrap, [7] tsc at the last event, then 8 slots x 4 words from +0x20: orig routine, node, tsc enter, tsc leave (0x380..0x41F) */
#define DWPR_N          8u
#define DW_C_RS_FIRE    0x340u          /* S17 C (#716): DW_C_FIRES of the crash the last resume was taken from (0 = none yet): one resume per crash */
#define DW_C_RS_BOOT    0x344u           /* DW_C_BOOTSEQ of that resume boot */
#define DW_C_RS_T0      0x348u           /* KeTickCount when that boot committed to the resume (the 120 s of stable play are counted from here) */
#define DW_C_RS_STABLE  0x34Cu           /* 1 = that boot ran 120 s of stable play (recovered): a later crash may be resumed again; 0 = a crash before that boots normally */
#define DW_C_RS_LAST    0x350u           /* the last pick's DW_RSR_* reason (0 = a resume was picked) */
#define DW_C_RS_COUNT   0x354u           /* resumes committed since the arena was created */
#define DW_RSR_OK       0u               /* the boot-time pick (dw_snap.c dw_rs_pick): a snapshot of the last crash is verified, resume from it; else a reason for a normal boot: */
#define DW_RSR_ARENA    1u               /* no arena */
#define DW_RSR_NOCRASH  2u               /* the last boot did not crash (no fire, or it was not the boot right before this one) */
#define DW_RSR_USED     3u               /* this crash was already resumed from (one resume per crash) */
#define DW_RSR_RAPID    4u               /* the crash happened in a resumed boot that had not yet run 120 s of stable play */
#define DW_RSR_NOZ      5u               /* Z: not usable */
#define DW_RSR_MEM      6u               /* no memory for the read buffer */
#define DW_RSR_NOSNAP   7u               /* no finished snapshot that belongs to this crash (slots, then the bundle) */
#define DW_RSR_VER      8u               /* only a v1 snapshot (no map, tag or crash link) */
#define DW_RSR_TAG      9u               /* the snapshot is from another build */
#define DW_RSR_LINK     10u              /* the bundle's crash link does not name this crash */
#define DW_RSR_MAP      11u              /* the map file is not on D: */
#define DW_RSR_SIZE     12u              /* the file size is not SN_FILE */
#define DW_RSR_READ     13u              /* a payload read failed */
#define DW_RSR_CRC      14u              /* the payload checksum differs from the header's */
#define DW_HASH_PAGES   32768u           /* the table covers 128 MB */
#define DW_STASH_PAGES  1024u            /* the stash covers the first 4 MB (kernel, image, page tables: what the quick reboot destroys, #668 probe 2) */
#define DW_STASH_MAX    783u             /* pages the stash area holds */
#define DW_STASH_MAGIC  0x48534D44u      /* 'D' 'M' 'S' 'H' */
#define DW_PT_MAGIC     0x54504D44u      /* 'D' 'M' 'P' 'T' */
#define DW_PT_MAXPT     73u              /* page tables the copy area holds */
#define DW_HF_STASH_FULL 1u              /* DW_C_HS_FLAGS: the stash filled up */
#define DW_HF_PT_FULL   2u               /* more than DW_PT_MAXPT page tables */
#define DW_HF_SSE       4u               /* the hash ran as SSE (else the scalar twin) */
#define DW_HF_PD_BAD    8u               /* the page directory was not readable */
#define DW_DS_NONE      0u               /* DW_C_DM_STATE */
#define DW_DS_ARMED     1u               /* the report is written, hash table valid: waits for the first Present (mode 1) or runs at once (mode 2) */
#define DW_DS_RUNNING   2u               /* a boot that finds this state found a writer that died: never repeated */
#define DW_DS_DONE      3u
#define DW_DS_FAILED    4u
#define DW_DS_SKIPPED   5u
#define DW_DE_NOHASH    0x101u           /* DW_C_DM_ERR: no valid hash table for this record */
#define DW_DE_CRC       0x102u           /* the table crc differs */
#define DW_DE_FLOOR     0x103u           /* the free-space floor (64 MiB) would be broken even with every older dump gone */
#define DW_DE_OPEN      0x104u
#define DW_DE_WRITE     0x105u
#define DW_DE_FLUSH     0x106u
#define DW_DE_RENAME    0x107u
#define DW_DE_MAP       0x108u           /* the 128 MB are not mappable (MmMapIoSpace failed on every chunk) */
#define DW_DE_DIED      0x109u           /* the previous boot's job was running when the boot ended */
#define DW_DE_VOL       0x10Au           /* D:\crashes unusable */
#define DW_PC_FREE      0u               /* page class map of a dump: not allocated at the crash (no data) */
#define DW_PC_VERIFIED  1u               /* read from RAM, hash equals the fire-time hash: exact pre-crash content (data stored) */
#define DW_PC_ZERO      2u               /* all zero at the crash (no data) */
#define DW_PC_STASH     3u               /* from the stash (the reset destroyed the page), hash verified (data stored) */
#define DW_PC_STALE     4u               /* RAM changed since the crash and no stash copy: no data */
#define DW_PC_UNREAD    5u               /* the page could not be mapped: no data */
#define DW_PC_STASH_UNV 6u               /* from the stash, hash differs (a DMA wrote the page while the stash was taken): data stored, content uncertain */
/* the dump file (.h7d): 4 KB header, then fixed sections, then the stored pages (classes 1, 3, 6) in ascending page order */
#define DW_D_MAGIC      0x31443748u      /* 'H' '7' 'D' '1' */
#define DW_D_VERSION    1u
#define DW_D_OFF_CTL    0x001000u        /* 4 KB: the control block at the fire (ring heads) */
#define DW_D_OFF_REC    0x002000u        /* 4 KB: the sealed record (16 byte header + struct dw_rec) */
#define DW_D_OFF_RING   0x003000u        /* DW_RINGS_SIZE: the six rings at the fire */
#define DW_D_OFF_PT     0x00D000u        /* 0x4B000: the page table copy (DW_OFF_PTCOPY) */
#define DW_D_PT_SIZE    0x04B000u
#define DW_D_OFF_PMAP   0x058000u        /* DW_PMAP_SIZE: one class byte per page */
#define DW_D_OFF_DATA   0x060000u
#define DW_D_FLAG_COMPLETE 1u            /* header word 2 bit 0: written last, after the page map */
#define DW_DUMP_KEEP    2u               /* dump files kept (the third, being written, is the temp: at most 3 files on D: at any moment) */
#define DW_DUMP_FRAME_PG 128u            /* pages the deferred job classifies per frame */
#define DW_DUMP_FILE    "dump.h7d"
#define DW_C_RING_TAB   0x100u           /* DW_NRING_MAX ring descriptors of 16 bytes: off, nent, esize, head */
#define DW_RING_DESC    16u
#define DW_NRING        6u
#define DW_NRING_MAX    16u

#define DW_R_SCOPE      0u               /* 1024 x 8:  tsc, id (bit 31 = exit): HOOK_ENTER / HOOK_EXIT and FR_SCOPE (FLIGHTREC builds) */
#define DW_R_GPU        1u               /* 256 x 32:  tsc, kind (DW_GK_*), presents issued, flips done, push cursor, a, b, c */
#define DW_R_WAIT       2u               /* 256 x 16:  tsc, site (DW_W_*), dir (1 enter, 2 exit), cycles waited (exit) */
#define DW_R_CRUMB      3u               /* 256 x 32:  tsc, frame, code, v1, v2, eflags, irql, 0 */
#define DW_R_FRAME      4u               /* 256 x 32:  tsc, presents, frame us, cpu us, gpu us, hb_present, flags, 0 */
#define DW_R_FOP        5u               /* 64  x 32:  tsc, op (DW_F_*), dir (1 enter, 2 exit), arg, status, fx_busy, frame, 0 */
#define DW_SCOPE_N      1024u
#define DW_GPU_N        256u
#define DW_WAIT_N       256u
#define DW_CRUMB_N      256u
#define DW_FRAME_N      256u
#define DW_FOP_N        64u
#define DW_SCOPE_E      8u
#define DW_GPU_E        32u
#define DW_WAIT_E       16u
#define DW_CRUMB_E      32u
#define DW_FRAME_E      32u
#define DW_FOP_E        32u
#define DW_SCOPE_OFF    (DW_OFF_RINGS + 0x0000u)
#define DW_GPU_OFF      (DW_OFF_RINGS + 0x2000u)
#define DW_WAIT_OFF     (DW_OFF_RINGS + 0x4000u)
#define DW_CRUMB_OFF    (DW_OFF_RINGS + 0x5000u)
#define DW_FRAME_OFF    (DW_OFF_RINGS + 0x7000u)
#define DW_FOP_OFF      (DW_OFF_RINGS + 0x9000u)
#define DW_SCRATCH_OFF  (DW_OFF_RINGS + 0x9800u)   /* 4 KB scratch the boot meter writes into (never a ring) */

#define DW_GK_KICK      1u               /* CDevice_KickOff (a = dev) */
#define DW_GK_PRESENT   2u               /* the governed frame boundary (a = frame us, b = gpu us) */
#define DW_GK_FENCE     3u               /* fence insert (S2+) */
#define DW_W_BOT        1u               /* ld_bot: D3D_BlockOnTime */
#define DW_W_W3         2u               /* w3_spin: Present's frames-in-flight spin */
#define DW_W_W10        3u               /* w10_spin: MakeRequestedSpace's GET spin */
#define DW_W_VBL        4u               /* ld_vbl: BlockUntilVerticalBlank */
#define DW_W_LIM        5u               /* the frame limiter spin */
#define DW_W_SLP        6u               /* Sleep */
#define DW_F_OPEN       1u
#define DW_F_CLOSE      2u
#define DW_F_READ       3u
#define DW_F_WRITE      4u
#define DW_F_SETINFO    5u
#define DW_F_FLUSH      6u
#define DW_F_QVOL       7u
#define DW_F_QDIR       8u
#define DW_F_OTHER      9u

/* the record (DW_OFF_RECORD): a 16 byte header [magic (written LAST), bytes, crc-32 of the body, 0] and the body (struct dw_rec in dw_fire.c) */
#define DW_REC_MAGIC    0x31524D44u      /* bytes 'D' 'M' 'R' '1' */
#define DW_REC_HDR      16u
#define DW_RS_IDLE      0u               /* DW_C_STATE: nothing to report */
#define DW_RS_PENDING   1u               /* a sealed record waits for the next boot's report */
#define DW_RS_DUMPING   2u               /* the next boot is writing it: a boot that finds this state found a report writer that died (never repeated) */
#define DW_RS_DONE      3u               /* reported (or given up) */
#define DW_STG_ENTER    1u               /* DW_C_STAGE: the fatal path's progress; a reset in the middle shows where it died */
#define DW_STG_RECORD   2u
#define DW_STG_SEALED   3u
#define DW_STG_LEAVE    4u
#define DW_STG_KEXEC    5u               /* quick reboot requested: HalReturnToFirmware(2) */
#define DW_STG_SMC      6u               /* SMC reset requested */
#define DW_STG_DFSITE   0x80u            /* + n: the double fault's site read is at step n (dw_detect.c dw_dfs); a reset there shows the step */
#define DW_STG_QUIESCE  8u               /* S3: the polled disk idle + cache flush before the reboot request (a reset here: the drive never answered inside the bound) */
#define DW_Q_IDLE_LIM   0x10000000u      /* TSC ticks the idle polls may take (0x10000000 = 268 435 456: 0.37 s at the 733 MHz of a stock console, 0.19 s at this dev console's 1.4 GHz); a DMA command ends by itself in ~10 ms with interrupts off (#668 probe 7) */
#define DW_Q_FLUSH_LIM  0x20000000u      /* TSC ticks the polled flush(es) may take (0x20000000: 0.73 s at 733 MHz, 0.38 s at 1.4 GHz; probe 7: 0.09 ms) */
#define DW_STG_HASH     9u               /* S4: the page hash and stash before the reboot request (a reset here: the hash or stash itself died) */
#define DW_STG_HOLD     10u              /* S9 (#678): the crash hold (a reset here: the hold itself died; it is bounded, so this is a bug) */
#define DW_STG_NESTED   7u              /* a second fatal event inside the fatal path: straight to the reset */
#define DW_CAUSE_EXC    1u               /* unhandled exception (the top-level filter or the #UD gate) */
#define DW_CAUSE_KBCEX  2u               /* KeBugCheckEx (an IDT[8] double fault ends here with code 0x7F, p1 8) */
#define DW_CAUSE_KBC    3u               /* KeBugCheck */
#define DW_CAUSE_HRTF   4u               /* a fatal HalReturnToFirmware (cold_boot_handler) */
#define DW_CAUSE_HANG   5u               /* the clock-ISR heartbeat watchdog (L1) */
#define DW_CAUSE_DRILL  6u               /* (reserved) */
#define DW_RR_NONE      0u               /* DW_C_RESULT */
#define DW_RR_OK        1u               /* the report is on D: */
#define DW_RR_RETRY     2u               /* the write failed: the record stays pending for another boot */
#define DW_RR_GAVE_UP   3u               /* the write failed DW_TRIES_MAX times, or the record was bad: dropped */
#define DW_RR_WRITER_DIED 4u             /* the previous boot found DW_RS_DUMPING */
#define DW_KEEP         9u               /* crash folders kept on D:\crashes: the tenth rotates the oldest out */
#define DW_TRIES_MAX    3u
#define DW_STREAK_MAX   3u               /* fires in a row before the quick reboot is replaced by the SMC reset (the boot guard then decides) */
#define DW_HEALTHY_PRES 1200u            /* Presents a boot must reach to clear the streak */
#define DW_STACK_WORDS  256u
#define DW_FLOOR_MB     64u              /* free space the volume must keep, MiB */

#ifndef DW_NO_C
#if defined(TELEM) || defined(PLAYTEST)
void dw_boot(const u8 *ini);                              /* kernel_init, right after patch_mem_limit_signature (asm 10_core_hooks.asm), cdecl; ini = the cleaned ini text (dw=0: arena off) */
void dw_scope(u32 id);                                    /* ring feeds: each one store sequence, no kernel calls (dw_trace.c) */
void dw_gpu(u32 kind, u32 a, u32 b, u32 c);
void dw_kick(u32 dev);                                    /* asm: the CDevice_KickOff hook (cdecl, one argument) */
void dw_wait(u32 site, u32 dir);                          /* asm: the D3D wait sites, dir 1 = enter, 2 = exit (the cycles waited are taken here) */
void dw_crumb(u32 code, u32 v1, u32 v2);                  /* asm bc_add (cdecl) */
void dw_frame(u32 frame_us, u32 cpu_us, u32 gpu_us);      /* gov_frame */
void dw_fop(u32 op, u32 dir, u32 arg, u32 status);        /* fsx.c fx_* */
/* S2 (#671): detection and the one fatal path (dw_detect.c, dw_fire.c, dw_boot.c) */
u32 dw_fire(u32 cause, const u32 *p, const u32 *ctx);     /* THE fatal path: cli, private stack, sealed record, quick reboot (or the SMC reset). Returns 0 only when dw is not armed. p = 6 cause words, ctx = 12 CONTEXT-order registers (edi esi ebx edx ecx eax ebp eip cs eflags esp ss) or 0 */
u32 dw_seal(u32 cause, const u32 *p, const u32 *ctx);          /* dw_fire up to the sealed record, then returns (dw_exc: the guard mark runs after the seal); finish with dw_leave_sealed */
void dw_leave_sealed(void);                               /* after dw_seal: the quick reboot / SMC reset, never returns */
u32 dw_exc(const u32 *exc_ptrs);                          /* asm crash_filter (cdecl): EXCEPTION_POINTERS -> dw_fire(EXC). Returns 0 (not armed) only */
u32 dw_hrtf_trap(const u32 *sp, u32 eflags);              /* asm cold_boot_handler: 0 = an ordinary reboot request (continue), 1 = fatal and dw is not armed (reset at once); a fatal one with dw armed never returns */
void dw_unhook(void);                                     /* before any quick reboot that is not a crash recovery (bg_launch, telem_kexec): the kernel's bytes and gates back */
void dw_detect_arm(void);                                 /* dw_boot: the kernel patches (armed from boot) */
void dw_kp_arm(u32 kbc_ok);                               /* S14 (#683, dw_kpatch.c): stale-restore, kernel id + text hash, then each patch behind its signature (called by dw_detect_arm) */
void dw_kp_restore(void);                                 /* S14: the original bytes back at every site that still holds ours, then the text hash compared with the boot hash (dw_unhook, dw_hrtf_trap) */
void dw_kp_p4set(u32 target);                             /* S14: asm install_cold_boot_handler records the push target it wrote (a later boot restores only a trap that goes there) */
extern u32 dw_kp_mod, dw_kp_p4bad, dw_kp_p4va;            /* ini kpmod= (the mismatch drill mask); asm install_cold_boot_handler reads dw_kp_p4bad and dw_kp_p4va (where S14b found P4's signature, 0 = the export start) */
void dw_report(void);                                     /* fx_ini_load, right after the ini: the previous boot's sealed record -> D:\crashes\<id>\report.txt */
void dw_tick(void);                                       /* every governed frame: the streak reset and the drills */
void dw_notice_arm(const char *id, u32 cause);            /* S5 (#674, dw_screen.c): dw_report: the crash notice text for the playtest overlay (id 0 = no report); dw_notice_tick starts it */
void dw_notice_tick(void);                                /* dw_tick */
void dw_snap_tick(u32 frame_us);                          /* S12 (#681, dw_snap.c): every governed frame, from dw_frame */
void dw_snap_cs(const void *base, u32 size);              /* asm dw_cs_hook (cdecl): core_save_file's base and size; sets dw_snap_sw = 1 when the D: write is to be skipped */
extern u32 dw_snap_sw, dwsn_period;                       /* dwsn_period: ini snap= seconds between snapshots (0 = off), also a poke */
void dw_hang(u32 lim);                                    /* hg_sec: the heartbeat limit expired -> dw_fire(HANG) with the ISR frame (returns only when dw is not armed) */
/* S9 (#678, dw_fire.c): the dev shell's crash hold. TELEM builds only (the xl link answers from its receive DPC while the held game thread spins). Off by default: ini dwhold=SECONDS or
 * poke dw_hold_s=u32:SECONDS (0 = off; at most DW_HOLD_MAX). Only a Tier A crash holds (the exception filter: IF on, IRQL 0, no file call in flight, the relaunch available). The hold ALWAYS
 * ends by itself (KeTickCount deadline plus a TSC backstop). `xbx recover status|dump|resume` peeks / pokes the struct dw_hold_w. */
#define DW_HOLD_MAX     300u
#define DW_H_IDLE       0u               /* dw_hold_w.st / DW_C_HOLD_RES */
#define DW_H_HOLD       1u               /* holding now */
#define DW_H_RESUME     2u               /* ended by `recover resume` */
#define DW_H_DUMP       3u               /* ended by `recover dump` (resume + a complete dump at the next boot) */
#define DW_H_TIMEOUT    4u               /* ended by the deadline */
#define DW_H_REFUSED    5u               /* not Tier A: no hold (dw_hold_w.why says why) */
#ifdef TELEM
void dw_hold(void);                                       /* dw_exc, after the record is sealed: the hold (returns when it ends; dw_leave_sealed follows) */
extern u32 dw_hold_s;                                     /* ini dwhold= / poke: hold seconds, 0 = off */
#else
#define dw_hold() ((void)0)                               /* a build without TELEM has no hold: not one byte */
#endif
void dw_drill_ini(u32 cls, u32 at);                       /* dw_boot: the ini drill (dwd=, dwd_at=) */
extern u32 dw_drill;                                      /* poke: a drill class (DW_D_*) fires at the next frame */
#define DW_D_EXC        1u               /* an access violation in the game thread (the top-level filter) */
#define DW_D_KBC        2u               /* KeBugCheckEx(0x290, ...) */
#define DW_D_HANG       3u               /* a PASSIVE spin, interrupts on */
#define DW_D_DISPATCH   4u               /* a spin at DISPATCH_LEVEL */
#define DW_D_HELD       5u               /* a spin with fx_busy set (a file call "in flight": the watchdog's longer limit) */
#define DW_D_DF         6u               /* cli, ESP = 0x10, int3: a double fault (IDT[8]); needs the owner's GO */
#define DW_D_WRITE      7u               /* KeBugCheckEx at the first frame that sees the drive's bus-master DMA active (poke before an `xbx put`: S3 #672 drill) */
#define DW_D_DVDSEL     8u               /* S3 #672: select the DVD (slave, 0xB0) on the IDE channel, then KeBugCheckEx: proves the quiesce re-selects the HDD */
#define DW_D_GPU        10u              /* #726: DISPATCH_LEVEL, PGRAPH FIFO off, jmp the stock int3 0x18A760 (D3D's PGRAPH-error fatal): must come back by the SMC reset */
#define DWPR_D_GSTALL   11u             /* #684 probe: PMC_ENABLE (NV2A 0xFD000200) cleared, then KeBugCheckEx(0x290): a quick reboot after a GPU stall */
#define DW_D_HALT       9u              /* #675: jmp halt_spin (the spin that replaced the reset tails' hlt), IF on: `xbx poke halt_cell=u32:1` ends it with the SMC reset */
/* S13 (#682, dw_input.c): the controller input log and the dev replay */
void dwi_pad(u8 *state, u32 port);                        /* the XInputGetState hook: record the pad the game saw (port 0); in replay overwrite it */
void dwi_frame(void);                                     /* dw_frame, before dw_snap_tick: the state sample of the frame that just ran */
void dwi_mark(u32 seq);                                   /* dw_snap_cs: the snapshot copy was taken; seq = the generation number the slot will get */
u32 dwi_ticks(u32 want);                                  /* asm dw_tk_hook (game_time_update): the ticks this frame runs */
extern u32 dwi_cmd, dwi_opt, dwi_arg, dwi_r[16], dwi_b[8];
/* S4 (#673, dw_dump.c): page hash, stash, the next boot's full dump */
void dw_dump_init(const u8 *ini);                         /* dw_boot: ini dwdump= (0 off, 1 deferred, 2 early; default 1 in TELEM, 0 in PLAYTEST), the RAM size, the SSE flag, a dead writer of the last boot */
void dw_dump_arm(const char *id, u32 fires);              /* dw_report, after the report is written: arm the job for the record with this crash id; mode 2 runs it to the end now */
void dw_dump_tick(void);                                  /* dw_tick, every governed frame: the first-Present stamp and the deferred job */
extern u32 dw_dump_mode;
extern u32 dw_exc_n;
extern u32 dw_kbc_state;                                  /* bits 0 KeBugCheckEx patched, 1 KeBugCheck patched, 2 a bugcheck entry skipped (stale hook / mismatch), 3 no reset address or not a PE, 4 TR healed; 8..15 patches applied (bit = index P1 P2 P3a P3b P4), 16..23 skipped, 24 kernel on the tested list, 25 unknown kernel (S14) */
extern u32 dw_nest, dw_fl0;
extern u32 dw_planned;                                    /* hg_planned ran: the reboot in progress is intended, not a crash */
extern u32 dw_fatal_n;                                   /* cold_boot_handler calls seen in a fatal context (the emulator tests read it) */
extern u32 dw_scope_on;                                  /* poke: 1 = feed the scope ring (default 0) */
extern u8 *dw_base;                                      /* the arena's kernel VA, 0 = not reserved */
extern u32 dw_st[8];                                      /* [0] state (DW_ST_*), [1] allocator VA or 0, [2] survived, [3] bootseq, [4] boot cycles, [5] fault flags */
#define DW_ST_NONE      0u
#define DW_ST_FRESH     1u                                /* reserved, created this boot */
#define DW_ST_KEPT      2u                                /* reserved, found intact (survived the reset) */
#define DW_ST_REFUSED   3u                                /* the kernel refused the reservation */
#define DW_ST_OFF       4u                                /* ini dw=0 */
#endif
#endif
#endif
