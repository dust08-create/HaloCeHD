/* SPDX-License-Identifier: GPL-2.0-only
 * probe1: the host kernel's answer for each partition (#780, level 2 of D-arch-277). While the host kernel still runs, the loader opens \Device\Harddisk0\PartitionN
 * for N = 1 to 7 with read access only, asks it for the partition information (IOCTL_DISK_GET_PARTITION_INFO), and reads the partition's first sector once for a
 * checksum. The table goes into the version 3 hand-over record (the kernel's titles/hand_over_record.h has the layout); the kernel proves a partition for writing
 * only when its own layout equals the host's answer. Nothing is written, no handle is kept, a missing partition is a normal answer. */
#ifndef PROBE1_PARTS_H
#define PROBE1_PARTS_H
#include "../common/common.h"

#define PARTS_COUNT 8 /* entries for partition numbers 0 to 7; entry 0 stays zero */

/* One entry, 40 bytes, as the record holds it (kernel: HAND_OVER_PART_WORDS = 10). */
struct host_part {
    u32 status;            /* NTSTATUS of the first call that failed, 0 when none */
    u32 flags;             /* PART_* */
    u32 start_lo, start_hi;   /* sectors, as the host reported them */
    u32 len_lo, len_hi;
    u32 sum;               /* PART_SUM: the checksum of the first sector */
    u32 rsv0;              /* zero */
    u32 number;            /* the partition number the host's answer carried, 0 when it carried none */
    u32 rsv1;              /* zero */
};
#define PART_LENGTH 1u /* the host reported a length */
#define PART_START  2u /* the host reported a start (a host that gives only a length leaves it 0) */
#define PART_SUM    4u /* the first sector was read and summed */
#define PART_OPENED 8u /* the partition opened and the host answered the information request */

/* The checksum of a 512-byte sector: for each little-endian dword W in order, S = rol(S, 5) + W, then S ^= index; S starts at 0x3237484C. The kernel's
 * HostSectorSum is the same. Not a hash for secrecy: 32 bits of a sector that holds a volume serial number, which cannot be got back from it. */
u32 part_sum(const u8 *sector);

/* Fills an entry from the 28 bytes (or more) of PARTITION_INFORMATION the host returned (got: the bytes it said it returned). Offsets and lengths are bytes
 * there and sectors here; a value that is not a whole number of sectors, a length of 0 and a start of 0 are "not reported". */
void part_from_info(struct host_part *p, const u8 *info, u32 got);

/* Asks the host for partitions 1 to 7 (out has PARTS_COUNT entries, all rewritten). Needs the host kernel's NtCreateFile, NtDeviceIoControlFile, NtReadFile and
 * NtClose. */
void parts_query(struct host_part *out);
#endif
