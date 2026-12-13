/* SPDX-License-Identifier: GPL-2.0-only
 * probe1: the host kernel's partitions (#780); see parts.h. Read access only: the open asks for GENERIC_READ | SYNCHRONIZE and FILE_OPEN, the one information
 * request is IOCTL_DISK_GET_PARTITION_INFO (a query), the one read is 512 bytes at offset 0. The Go tests run this code on the interpreter with the four kernel
 * calls answered by the test and check what it asked for. */
#include "parts.h"

#ifndef KFILE_STRUCTS /* kfile.c defines the same three structs and SC: one translation unit in the game's cave (#841) */
struct astr { u16 len, max; const char *buf; };          /* the kernel's ANSI_STRING */
struct oattr { u32 root; struct astr *name; u32 attr; }; /* OBJECT_ATTRIBUTES on the Xbox: root, name pointer, attributes */
struct iosb { u32 status, info; };
#define SC __attribute__((stdcall))
#endif
#define IOCTL_DISK_GET_PARTITION_INFO 0x74004u
#define INFO_BYTES 32

u32 part_sum(const u8 *s) {
    u32 sum = 0x3237484Cu;
    for (u32 i = 0; i < 128; i++) {
        u32 w = (u32)s[4 * i] | (u32)s[4 * i + 1] << 8 | (u32)s[4 * i + 2] << 16 | (u32)s[4 * i + 3] << 24;
        sum = ((sum << 5) | (sum >> 27)) + w;
        sum ^= i;
    }
    return sum;
}

static u32 le32(const u8 *p) { return (u32)p[0] | (u32)p[1] << 8 | (u32)p[2] << 16 | (u32)p[3] << 24; }

/* The low dword of a 64-bit byte count divided by 512 (the shift is two plain ones, added: no double shift instruction). */
static u32 shr9(u32 lo, u32 hi) { return (lo >> 9) + ((hi & 0x1FF) << 23); }

void part_from_info(struct host_part *p, const u8 *info, u32 got) {
    if (got < 24)
        return; /* StartingOffset, PartitionLength, HiddenSectors and PartitionNumber are 24 bytes */
    p->flags |= PART_OPENED;
    u32 s_lo = le32(info), s_hi = le32(info + 4), l_lo = le32(info + 8), l_hi = le32(info + 12), number = le32(info + 20);
    if ((s_lo | s_hi) && !(s_lo & 0x1FF)) {
        p->flags |= PART_START;
        p->start_lo = shr9(s_lo, s_hi);
        p->start_hi = s_hi >> 9;
    }
    if ((l_lo | l_hi) && !(l_lo & 0x1FF)) {
        p->flags |= PART_LENGTH;
        p->len_lo = shr9(l_lo, l_hi);
        p->len_hi = l_hi >> 9;
    }
    if (number <= 0xFF)
        p->number = number;
}

static u8 sector[512] __attribute__((aligned(16)));

static u32 close_h(u32 h) { return ((u32(SC *)(u32))kthunk[K_NTCLOSE])(h); }

void parts_query(struct host_part *out) {
    static char name[] = "\\Device\\Harddisk0\\Partition0";
    for (u32 i = 0; i < PARTS_COUNT; i++) {
        u32 *w = (u32 *)&out[i];
        for (u32 j = 0; j < sizeof out[i] / 4; j++)
            w[j] = 0;
    }
    for (u32 n = 1; n < PARTS_COUNT; n++) {
        struct host_part *p = &out[n];
        name[sizeof name - 2] = (char)('0' + n);
        struct astr as = {(u16)(sizeof name - 1), (u16)sizeof name, name};
        struct oattr oa = {0, &as, 0x40 /* OBJ_CASE_INSENSITIVE */};
        struct iosb io = {0, 0};
        u32 h = 0;
        u32 st = ((u32(SC *)(u32 *, u32, struct oattr *, struct iosb *, u32, u32, u32, u32, u32))kthunk[K_NTCREATE])(
            &h, 0x80100000 /* GENERIC_READ | SYNCHRONIZE: no write access */, &oa, &io, 0, 0, 3 /* share read and write: a mounted volume is open already */,
            1 /* FILE_OPEN: never creates */, 0x20 /* FILE_SYNCHRONOUS_IO_NONALERT: no directory or file flag, the partition may open as its volume */);
        if ((int)st < 0) {
            p->status = st; /* a partition the host does not have */
            continue;
        }
        u8 info[INFO_BYTES];
        for (u32 j = 0; j < INFO_BYTES; j++)
            info[j] = 0;
        io.status = 0;
        io.info = 0;
        st = ((u32(SC *)(u32, u32, u32, u32, struct iosb *, u32, u8 *, u32, u8 *, u32))kthunk[K_NTIOCTL])(h, 0, 0, 0, &io, IOCTL_DISK_GET_PARTITION_INFO, 0, 0,
                                                                                                  info, INFO_BYTES);
        if ((int)st < 0) {
            p->status = st;
            close_h(h);
            continue;
        }
        part_from_info(p, info, io.info);
        /* the first sector, once, for the checksum (a host that reports no start is compared by it) */
        io.status = 0;
        io.info = 0;
        st = ((u32(SC *)(u32, u32, u32, u32, struct iosb *, u8 *, u32, u32))kthunk[K_NTREAD])(h, 0, 0, 0, &io, sector, 512, 0);
        if ((int)st >= 0 && io.info == 512) {
            p->flags |= PART_SUM;
            p->sum = part_sum(sector);
        }
        for (u32 j = 0; j < 512; j++)
            sector[j] = 0; /* no serial number stays in memory */
        close_h(h);
    }
}
