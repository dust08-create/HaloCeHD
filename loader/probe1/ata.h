/* SPDX-License-Identifier: GPL-2.0-only
 * probe1 dry build only (#786): in which transfer mode does the host kernel run the hard drive? Three read-only looks, on any kernel:
 *  1. IDENTIFY DEVICE (ATA command 0xEC) through the kernel's IDE pass-through request (IOCTL 0x4D028) on \Device\Harddisk0\Partition0, opened for read.
 *     Only words 63, 80, 83, 88 and 93 are copied out; the 512 bytes (serial number, model text, security words) are zeroed before the function returns
 *     and are never shown, stored or logged.
 *  2. The IDE controller's timing registers in PCI config space (00:09.0, offsets 0x50, 0x58, 0x60), read only. One port write: the PCI address port.
 *  3. A timed sequential read of about 32 MB from one partition opened read only, in 128 KB requests, at most 4 s, the buffer zeroed afterwards.
 * No SET FEATURES, no mode change, no write of any kind. This file is part of the dry build only (xbepack's Probe1Dry); probe1.xbe holds none of it. */
#ifndef PROBE1_ATA_H
#define PROBE1_ATA_H
#include "common.h"

#define ATA_REQ_BYTES 0x20000u   /* one read request: 128 KB */
#define ATA_READ_BYTES 0x2000000u /* about 32 MB */
#define ATA_READ_MAX_TICKS 13500000u /* 4 s of the 3.375 MHz PM timer */

/* The result words, in the order the result block (dry_result, version 2) holds them: 20 words, 80 bytes. */
struct ata_result {
    u32 id_status;   /* NTSTATUS of the first failed call of the IDENTIFY look, 0 when none */
    u32 id_ok;       /* 1: the drive answered IDENTIFY and the words below are valid */
    u32 id_regs;     /* the returned status register (bits 15-8) and error register (bits 7-0); 0 when no answer */
    u32 w63, w80, w83, w88, w93; /* IDENTIFY words (16 bits each): multiword DMA, ATA major version, command sets, UDMA modes, hardware reset result / cable */
    u32 cfg50, cfg58, cfg60;     /* PCI 00:09.0 config dwords 0x50, 0x58, 0x60 (nForce IDE: enables, drive timing, UDMA timing; one byte per drive, see ata.c) */
    u32 sp_status;   /* NTSTATUS of the first failed call of the speed look, 0 when none */
    u32 sp_part;     /* the partition number read (1 to 7), 0 when none opened */
    u32 sp_bytes;    /* bytes read */
    u32 sp_ticks;    /* PM timer ticks (3.375 MHz) they took */
    u32 sp_req;      /* the request size used */
    u32 sp_tenth_mbs; /* MB/s times 10 (1 MB = 1048576 bytes), 0 when nothing was measured */
    u32 sp_nreq;     /* requests that completed */
    u32 rsv[2];      /* zero */
};

/* The highest set bit of word 88's low byte (supported) and the set bit of its high byte (selected): the UDMA mode number, -1 when none. */
int ata_udma_max(u32 w88);
int ata_udma_selected(u32 w88);
/* Word 93: 1 when it is valid (bit 15 clear, bit 14 set) and says an 80-conductor cable was seen (bit 13), 0 when it says no, -1 when not valid. */
int ata_cable80(u32 w93);
/* The UDMA timing byte for drive slot 0 (the console's disk) out of config dword 0x60: bits 31-24, config byte 0x63. Bit 7 and bit 6 enable; the low 3 bits are the field. */
u32 ata_udma_byte(u32 cfg60);

void ata_identify(struct ata_result *r);  /* look 1 */
void ata_timing(struct ata_result *r);    /* look 2 */
void ata_speed(struct ata_result *r);     /* look 3 */
#endif
