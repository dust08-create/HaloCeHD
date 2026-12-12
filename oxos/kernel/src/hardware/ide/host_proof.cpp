// What the host kernel reported for the partitions, kept and compared with this kernel's own layout (host_proof.h; #780, D-arch-277). Probe kernel only.
#include <storage/storage.h>
#include <diagnostics/diagnostics.h>
#include <arch/arch.h>
#include <runtime/runtime.h>
#include <hardware/ide/ide.h>
#include <hardware/ide/host_proof.h>
#include <hardware/ide/disk_write_guard.h>
#include <titles/hand_over_record.h>

#if H720_PROBE1

namespace xk::hardware::ide {

XK_PERSIST H720_HOST_PROOF H720HostProof; // kept over quick restarts with the proof; a cold start writes it afresh (HostProofClear)

// The comparison and the proof run once, at a cold start, while the boot-only pages are there.
#pragma code_seg(".xkb")

void HostProofClear() {
    memset(&H720HostProof, 0, sizeof(H720HostProof));
    H720HostProof.Magic = 0x50483748; // "H7HP"
    for (ULONG n = 0; n < WRITE_PARTITIONS; n++)
        H720HostProof.Reason[n] = titles::HOST_PROOF_NO_TABLE;
}

void HostProofTake(const volatile ULONG *Record) {
    titles::HOST_ENTRY e[titles::HAND_OVER_PART_COUNT];
    H720HostProof.RecordVersion = (UCHAR)Record[2];
    if (!titles::HandOverParts(Record, e)) {
        H720HostProof.Table = 2;
        for (ULONG n = 0; n < WRITE_PARTITIONS; n++)
            H720HostProof.Reason[n] = titles::HOST_PROOF_BAD_TABLE;
        return;
    }
    H720HostProof.Table = 1;
    for (ULONG n = 0; n < WRITE_PARTITIONS; n++) {
        H720HostProof.Reason[n] = titles::HOST_PROOF_NOT_RUN;
        H720HostProof.Flags[n] = e[n].Flags;
        H720HostProof.Start[n] = e[n].Start;
        H720HostProof.Length[n] = e[n].Length;
        H720HostProof.Sum[n] = e[n].Sum;
    }
}

void HostProofRun() {
    H720_HOST_PROOF &p = H720HostProof;
    if (p.Table != 1 || p.Run)
        return;
    p.Run = 1;
    bool layout = !storage::DiskHasEXFATLayout && !storage::DiskHasForeignLayout && !storage::DiskReformatted;
    auto sector = (PUCHAR)ExAllocatePoolWithTag(512, 'pHzX');
    for (ULONG n = 1; n < WRITE_PARTITIONS; n++) {
        titles::HOST_ENTRY host = {p.Start[n], p.Length[n], p.Sum[n], p.Flags[n]};
        titles::HOST_OURS ours = {layout, storage::DiskPartitions[n].Start, storage::DiskPartitions[n].Length, 0, 0};
        if (titles::HostNeedsSum(host, ours)) {
            ours.SumState = 2;
            if (sector && NT_SUCCESS(storage::ReadDiskSectors(ours.Start, sector, 512)) && memcmp(sector, "FATX", 4) == 0) {
                ours.SumState = 1;
                ours.Sum = titles::HostSectorSum(sector);
            }
        }
        UCHAR why = titles::HostProofReason(host, ours);
        p.Reason[n] = why;
        if (why == titles::HOST_PROOF_PLACE || why == titles::HOST_PROOF_SUM)
            ProveWritePartition(n, ours.Start, ours.Length);
        XK_SERIAL("host proof: partition %lu start %lu length %lu: reason %u\n", n, (ULONG)ours.Start, (ULONG)ours.Length, (ULONG)why);
    }
    if (sector)
        ExFreePool(sector);
}

#pragma code_seg()

} // namespace xk::hardware::ide

#endif
