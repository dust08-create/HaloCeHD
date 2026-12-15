// H720 #780, level 2 of D-arch-277; the layout of #922, D-arch-337: the host kernel (whatever it was: Cerbios, the retail kernel, OXOS) answered the loader's query
// for each partition before the jump, and the loader put the answers in the version 3 hand-over record (titles/hand_over_record.h). The kernel keeps them at its cold
// start (HostProofTake) and, when the record holds partitions, takes them as its partition table (storage::DetectDiskLayout, DiskTakeHostLayout): a partition the host
// did not answer does not exist, every other one is checked with DiskCheckFATXVolume and proven (ProveWritePartition) when its header is fine. Without a record the
// kernel's own detection stays, at level 1. Nothing writes before that is over (HostProofDone). Only the probe kernel (H720_PROBE1) has any of this; the other builds
// compile it to nothing.
#pragma once
#include <arch/arch.h>
#include <runtime/runtime.h>

// The write level a cold start begins at: 1 (the cache partitions) unless the build says 2 (also the partitions the host's table proves). Default off.
#ifndef H720_START_LEVEL2
#define H720_START_LEVEL2 0
#endif

namespace xk::hardware::ide {

// What the PC reads (xbx peek, the symbol H720HostProof in the map): the host's values and the reason per partition, kept over our own quick restarts like the
// proof itself. A cold start writes it afresh.
struct H720_HOST_PROOF {
    ULONG Magic;         // 0x00 "H7HP" once written
    UCHAR RecordVersion; // 0x04 the hand-over record's version taken at this cold start (0: none)
    UCHAR Table;         // 0x05 0 the record held no table, 1 table taken, 2 table malformed
    UCHAR Run;           // 0x06 0 the host's layout was not taken (no usable record), 1 taken, 2 not taken: the boot-only code was gone when the layout was read
    UCHAR Level2;        // 0x07 why this cold start is at level 2 or stays at level 1: LEVEL2_* (disk_write_guard.h); 0 not decided
    UCHAR Reason[8];     // 0x08 per partition number: HOST_PROOF_* (hand_over_record.h)
    UCHAR Flags[8];      // 0x10 per partition number: HOST_KEPT_*
    ULONG Start[8];      // 0x18 the host's start, sectors
    ULONG Length[8];     // 0x38 the host's length, sectors
    ULONG Sum[8];        // 0x58 the checksum of the partition's first sector the loader sent
    ULONG Status[8];     // 0x78 per partition number: the NTSTATUS the loader kept (open or information request; 0 = none failed) (#908)
    UCHAR RawFlags[8];   // 0x98 per partition number: the loader's own flags word (HOST_PART_*: 1 length, 2 start, 4 sum, 8 opened and answered)
    UCHAR Ran;           // 0xA0 1 when the record's table shows the loader's query ran (any status or flag set), 0 when every entry is empty
    UCHAR Pad2[3];
};
static_assert(sizeof(H720_HOST_PROOF) == 0xA4);

#if H720_PROBE1
extern H720_HOST_PROOF H720HostProof;
void HostProofClear();                                // cold start, boot-only: nothing known
void HostProofTake(const volatile ULONG *Record);     // cold start, boot-only: the table of a version 3 record
void HostProofAfterLayout();                          // the layout was just read (under its lock): the level is decided, then writes may start
#else
static inline void HostProofClear() {}
static inline void HostProofTake(const volatile ULONG *) {}
#endif

} // namespace xk::hardware::ide
