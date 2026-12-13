// The volume layer both formats share: the lock, the block cache, FAT access, cluster allocation, file sizes, names and timestamps (spec/stock/04 §6,
// spec/stock/04b).
#include <filesystems/hddfs/hddfs.h>
#include <filesystems/filesystems.h>
#include <diagnostics/diagnostics.h>
#include <hardware/ide/disk_stats.h>
#include <io/io.h>
#include <filesystems/hddfs/rw_lock.h>

namespace xk::filesystems {

// #790 (probe 17): the lock is a shared/exclusive lock (rw_lock.h). File reads and plain queries hold it shared (HDDFSAcquireShared) and overlap, also across the
// disk wait; everything that writes or changes the file system's structures holds it exclusive (HDDFSAcquireVolume). Waiters are served in arrival order. A
// shared holder that is not at the head of the queue never overtakes a waiting writer.
static HDDFS_RWLOCK HDDFSRw;
// #790: while a thread owns the lock, or the lock was handed to it, it runs at no less than this priority (core/priority_floor.h; switch H720Stats.FloorOn).
// The title's threads run at 8 and 9 and the kernel's own at 8 and below (the hang dump thread at 1); real-time threads (16 and up) are not touched, and a thread
// above the floor keeps its priority. 12 leaves 13 to 15 free for a title's own threads that must beat the file system. Every holder, shared or not, has the floor.
constexpr SCHAR HDDFS_FLOOR_PRIORITY = 12;

// Blocks mapped under the lock; unmapped when it is released (the oldest earlier if many are mapped). Each holder has its own set: the exclusive holder's is
// HDDFSExcl (it is also what code outside the lock sees), a shared holder's is in its slot. The file cache has only 16 pages at boot, so a shared holder keeps
// at most HDDFS_SHARED_HELD blocks mapped (the FAT block it walks and the data block it copies) and HDDFS_SHARED_SLOTS holders keep their share below that.
constexpr ULONG HDDFS_MAX_HELD = 12, HDDFS_SHARED_HELD = 2, HDDFS_SHARED_SLOTS = 4;
struct HDDFS_HELDSET {
    struct {
        PVOID Buffer;
        HDDFS_VOLUME *Volume;
        LONGLONG Block;
    } Held[HDDFS_MAX_HELD];
    ULONG Count;
    ULONG Max;     // blocks this holder may keep mapped
    ULONG Changed; // bit N: Held[N] was changed in a batch and is not written yet (only the exclusive holder changes blocks)
};
static HDDFS_HELDSET HDDFSExcl;
// A shared holder: its thread, its blocks, and the PM timer reading when it took the lock (the hold time).
static struct HDDFS_HOLDER {
    bool Used;
    PKTHREAD Thread;
    HDDFS_HELDSET Set;
    ULONG HoldTick;
} HDDFSHolder[HDDFS_SHARED_SLOTS];
#if H720_PROBE1
static ULONG HDDFSExclHoldTick; // the same for the exclusive holder (there is one)
#endif
// Above 0 while clusters are allocated or freed: HDDFSWriteBlockRange then only marks the block changed, and HDDFSEndBatch writes each changed block once,
// not a sector per cluster. Halo 2 formats its cache partition at every start and creates 80 MB files there: one cluster at a time, emptying the folder
// took 7 s and creating the files 17 s (2026-11-15). Batches belong to the exclusive holder.
static ULONG HDDFSBatchDepth;
// Files whose size runs ahead of their entry (FCB_GROW_PENDING), oldest first; the exclusive holder's.
static LIST_ENTRY HDDFSGrowList;

static void HDDFSStartSweeper();
#if H720_PROBE1
static bool HDDFSPublishing, HDDFSAfterPublish; // the exclusive holder is the sweeper publishing; the lock was last released by one (the readers that queued behind it)
#endif

void HDDFSInitialize() {
    InitializeListHead(&HDDFSGrowList);
    memset(&HDDFSRw, 0, sizeof(HDDFSRw));
    HDDFSRw.MaxShared = HDDFS_SHARED_SLOTS;
    memset(HDDFSHolder, 0, sizeof(HDDFSHolder));
    memset(&HDDFSExcl, 0, sizeof(HDDFSExcl));
    HDDFSExcl.Max = HDDFS_MAX_HELD;
    HDDFSStartSweeper();
}

bool HDDFSLockIsFree() {
    return !HDDFSRw.Writer && !HDDFSRw.Readers && !HDDFSRw.Head;
}

// The calling thread's mapped blocks: its slot's set when it holds the lock shared, else the exclusive holder's.
static HDDFS_HELDSET &HDDFSHeldSet() {
    PKTHREAD me = KeGetCurrentThread();
    for (auto &h : HDDFSHolder) {
        if (h.Used && h.Thread == me)
            return h.Set;
    }
    return HDDFSExcl;
}

static HDDFS_HOLDER *HDDFSFindHolder(PKTHREAD Thread) {
    for (auto &h : HDDFSHolder) {
        if (h.Used && h.Thread == Thread)
            return &h;
    }
    return nullptr;
}

// A slot for a thread that was granted the lock shared (DISPATCH_LEVEL: two threads never pick the same). There is always one: the lock admits as many
// shared holders as there are slots.
static HDDFS_HOLDER *HDDFSClaimHolder(PKTHREAD Thread) {
    for (auto &h : HDDFSHolder) {
        if (!h.Used) {
            h.Used = true;
            h.Thread = Thread;
            h.Set.Count = h.Set.Changed = 0;
            h.Set.Max = HDDFS_SHARED_HELD;
            return &h;
        }
    }
    return nullptr;
}

// A waiter: what the lock logic queues, the event that wakes it, and (probe) when the lock was handed to it.
struct HDDFS_WAITER : HDDFS_RWWAITER {
    KEVENT Wake;
    ULONG GrantTick; // PM timer reading at the hand-over; 0 = it did not wait
};

// The lock is held inside a critical region (normal kernel APCs off), as NT's file systems hold theirs: a thread suspended while it holds the lock (a
// launch's or a screenshot's pause of the title, spec/oxos_internal/22 §9.3) would leave every other file call waiting for ever.
static void HDDFSAcquire(bool Shared) {
    KeEnterCriticalRegion();
#if H720_PROBE1
    ULONG t0 = hardware::ide::H720Now();
#endif
    PKTHREAD me = KeGetCurrentThread();
    HDDFS_WAITER w;
    w.GrantTick = 0;
    bool waited = false;
    KIRQL old = KeRaiseIrqlToDpcLevel();
    if (RwTryAcquire(HDDFSRw, !Shared)) {
        if (Shared)
            HDDFSClaimHolder(me);
        KiUnlockDispatcherDatabase(old);
    } else {
        KeInitializeEvent(&w.Wake, NotificationEvent, FALSE);
        w.Writer = !Shared;
        w.Thread = me;
        RwQueue(HDDFSRw, &w);
        KiUnlockDispatcherDatabase(old);
        KeWaitForSingleObject(&w.Wake, Executive, KernelMode, FALSE, nullptr);
        waited = true;
    }
    (void)waited;
#if H720_PROBE1
    ULONG run = hardware::ide::H720Now(); // the holder runs
#endif
    if (hardware::ide::H720Stats.FloorOn) { // the holder normally has the floor from the hand-over already; this is the call for a lock that was free
        KIRQL fl = KeRaiseIrqlToDpcLevel();
        ULONG raised = core::FloorEnsure(me, HDDFS_FLOOR_PRIORITY);
        KiUnlockDispatcherDatabase(fl);
#if H720_PROBE1
        hardware::ide::H720NoteFloor(false, raised);
#else
        (void)raised;
#endif
    }
#if H720_PROBE1
    if (w.GrantTick) // the lock was handed to this thread: the time from the hand-over to here
        hardware::ide::H720NoteGrantRun(run - w.GrantTick);
    if (Shared) {
        if (HDDFS_HOLDER *h = HDDFSFindHolder(me))
            h->HoldTick = run;
    } else {
        HDDFSExclHoldTick = run;
    }
    hardware::ide::H720FsMark = run; // #790: the file system's own time (approximate while shared holders overlap)
    hardware::ide::H720NoteLock(run - t0, Shared, HDDFSRw.PeakReaders, HDDFSRw.Overlaps);
    if (Shared && waited && HDDFSAfterPublish && run - t0 > hardware::ide::H720Stats.PublishRdWorst)
        hardware::ide::H720Stats.PublishRdWorst = run - t0; // a reader that queued behind the sweeper's publish (approximate: the last exclusive release was its)
#endif
}

static void HDDFSRelease(bool Shared) {
    PKTHREAD me = KeGetCurrentThread();
    HDDFS_HOLDER *h = Shared ? HDDFSFindHolder(me) : nullptr;
    HDDFS_HELDSET &set = h ? h->Set : HDDFSExcl;
    while (set.Count)
        UnmapCacheBuffer(set.Held[--set.Count].Buffer);
    // The holder's floor ends and the next holders' begin in one step at DISPATCH_LEVEL, before the hand-over wakes them: the waiters at the head of the queue are
    // the ones the lock goes to, so each is made ready already above the spinning title thread and runs at once instead of after its slice.
    KIRQL old = KeRaiseIrqlToDpcLevel();
#if H720_PROBE1
    ULONG now = hardware::ide::H720Now();
    hardware::ide::H720NoteHold(now - (h ? h->HoldTick : HDDFSExclHoldTick));
    hardware::ide::H720FsMark = 0;
    if (!h) {
        HDDFSAfterPublish = HDDFSPublishing;
        HDDFSPublishing = false;
    }
#endif
    core::FloorLeave(me);
    if (h) {
        h->Used = false;
        h->Thread = nullptr;
        RwReleaseShared(HDDFSRw);
    } else {
        RwReleaseExclusive(HDDFSRw);
    }
    RwGrantNext(HDDFSRw, [](HDDFS_RWWAITER *rw) {
        auto w = static_cast<HDDFS_WAITER *>(rw);
        PKTHREAD thread = (PKTHREAD)w->Thread;
        bool writer = w->Writer;
        if (!writer)
            HDDFSClaimHolder(thread);
#if H720_PROBE1
        ULONG tick = hardware::ide::H720Now();
        w->GrantTick = tick ? tick : 1; // never 0: that means "did not wait"
#endif
        if (hardware::ide::H720Stats.FloorOn) {
            ULONG raised = core::FloorEnter(thread, HDDFS_FLOOR_PRIORITY);
#if H720_PROBE1
            hardware::ide::H720NoteFloor(true, raised);
#else
            (void)raised;
#endif
        }
        KeSetEvent(&w->Wake, 0, FALSE); // last: the waiter may run and its frame go away
    });
    KiUnlockDispatcherDatabase(old);
    KeLeaveCriticalRegion();
}

void HDDFSAcquireVolume(HDDFS_VOLUME *) {
    HDDFSAcquire(false);
}

void HDDFSReleaseVolume(HDDFS_VOLUME *) {
    HDDFSRelease(false);
}

// For a call that only reads (file data, information): shares the lock with other such calls. With the switch off (H720Stats.SharedOn = 0) it is exclusive, as
// before probe 17; HDDFSReleaseShared sees from the thread's slot which it got.
void HDDFSAcquireShared(HDDFS_VOLUME *) {
    HDDFSAcquire(hardware::ide::H720Stats.SharedOn != 0);
}

void HDDFSReleaseShared(HDDFS_VOLUME *) {
    HDDFSRelease(HDDFSFindHolder(KeGetCurrentThread()) != nullptr);
}

#if H720_FLUSH
static bool HDDFSWroteSinceFlush; // a write went to the game's partition since the last flush

bool HDDFSIsGamePartition(HDDFS_VOLUME *v) {
    ULONG game = hardware::ide::H720Game.GamePart;
    return !v->IsEXFAT && game && v->PartitionNumber == game && (game < 3 || game > 5);
}

NTSTATUS HDDFSBarrier(HDDFS_VOLUME *v, bool Force) {
    if (!HDDFSWroteSinceFlush || (!Force && !hardware::ide::H720Game.FlushOn) || !HDDFSIsGamePartition(v))
        return STATUS_SUCCESS;
    LARGE_INTEGER o;
    o.QuadPart = 0;
    NTSTATUS status = IoSynchronousFsdRequest(IRP_MJ_FLUSH_BUFFERS, v->TargetDevice, nullptr, 0, &o);
    if (NT_SUCCESS(status))
        HDDFSWroteSinceFlush = false; // on an error the next barrier tries again
    return status;
}

NTSTATUS HDDFSEndCall(HDDFS_VOLUME *v, NTSTATUS Status) {
    NTSTATUS flushed = HDDFSBarrier(v);
    return NT_SUCCESS(Status) ? flushed : Status;
}
#endif

NTSTATUS HDDFSDeviceIo(HDDFS_VOLUME *v, UCHAR Major, LONGLONG Offset, PVOID Buffer, ULONG Length) {
#if H720_FLUSH
    if (Major == IRP_MJ_WRITE && HDDFSIsGamePartition(v))
        HDDFSWroteSinceFlush = true;
#endif
    LARGE_INTEGER o;
    o.QuadPart = Offset;
    return IoSynchronousFsdRequest(Major, v->TargetDevice, Buffer, Length, &o);
}

// --- Blocks (4 KB, through the file system cache; written through, never dirty once a batch ends). The lock is held.

// The HDDFSHeld entry HDDFSMapBlock returned last (the exclusive holder's: only it changes blocks).
static ULONG HDDFSMappedIndex;

// Write a held block that a batch changed: the whole block. Safe: a block holds what the disk holds (every change is written, a direct transfer invalidates
// the blocks it covers), and blocks never overlap (HDDFSMapBlock aligns them on the disk).
static NTSTATUS HDDFSWriteChanged(HDDFS_HELDSET &S, ULONG Index) {
    auto &h = S.Held[Index];
    if (!(S.Changed & (1u << Index)) || !h.Volume) // unchanged, or invalidated: a direct transfer rewrites it
        return STATUS_SUCCESS;
    return HDDFSDeviceIo(h.Volume, IRP_MJ_WRITE, h.Block, h.Buffer, HDDFS_BLOCK_SIZE);
}

NTSTATUS HDDFSMapBlock(HDDFS_VOLUME *v, LONGLONG Offset, PUCHAR *Data) {
    HDDFS_HELDSET &set = HDDFSHeldSet();
    LONGLONG block = Offset & ~(LONGLONG)(HDDFS_BLOCK_SIZE - 1);
    for (ULONG i = set.Count; i--;) { // already held under this lock (FAT scans map the same block repeatedly)
        if (set.Held[i].Volume == v && set.Held[i].Block == block) {
            HDDFSMappedIndex = i;
            *Data = (PUCHAR)set.Held[i].Buffer + (ULONG)(Offset - block);
            return STATUS_SUCCESS;
        }
    }
    if (set.Count == set.Max) { // the oldest block makes room, written first if a batch changed it
        NTSTATUS status = HDDFSWriteChanged(set, 0);
        if (!NT_SUCCESS(status))
            return status;
        UnmapCacheBuffer(set.Held[0].Buffer);
        memmove(set.Held, set.Held + 1, (set.Max - 1) * sizeof(set.Held[0]));
        set.Count--;
        set.Changed >>= 1;
    }
    PVOID p;
    NTSTATUS status = MapCacheBuffer(v->Cache, block, TRUE, &p);
    if (!NT_SUCCESS(status))
        return status;
    HDDFSMappedIndex = set.Count;
    set.Held[set.Count++] = {p, v, block};
    *Data = (PUCHAR)p + (ULONG)(Offset - block);
    return STATUS_SUCCESS;
}

// Write back the sectors [Start, Start+Length) of a mapped block; in a batch, the block is written when the batch ends.
NTSTATUS HDDFSWriteBlockRange(HDDFS_VOLUME *v, LONGLONG BlockOffset, ULONG Start, ULONG Length) {
    PUCHAR data;
    NTSTATUS status = HDDFSMapBlock(v, BlockOffset, &data);
    if (!NT_SUCCESS(status))
        return status;
    if (HDDFSBatchDepth) {
        HDDFSExcl.Changed |= 1u << HDDFSMappedIndex; // batches are the exclusive holder's
        return STATUS_SUCCESS;
    }
    ULONG mask = v->SectorSize - 1, first = Start & ~mask, end = (Start + Length + mask) & ~mask;
    NTSTATUS written = HDDFSDeviceIo(v, IRP_MJ_WRITE, BlockOffset + first, data + first, end - first);
#if H720_FLUSH
    if (!NT_SUCCESS(written))
        HDDFSInvalidateRange(v, BlockOffset, HDDFS_BLOCK_SIZE); // the change never reached the disk: the block is read again
#endif
    return written;
}

void HDDFSBeginBatch() {
    HDDFSBatchDepth++;
}

NTSTATUS HDDFSEndBatch(NTSTATUS Status) {
    if (--HDDFSBatchDepth)
        return Status;
    bool failed = false;
    for (ULONG i = 0; i < HDDFSExcl.Count; i++) {
        NTSTATUS written = HDDFSWriteChanged(HDDFSExcl, i);
        failed |= !NT_SUCCESS(written);
        if (NT_SUCCESS(Status))
            Status = written;
    }
#if H720_FLUSH
    // A block that did not reach the disk still holds the change in memory, and a later write of that block would put it there (review F4): after a failed
    // batch every block it touched is dropped from the cache, so the next use reads what the disk really holds.
    if (failed) {
        for (ULONG i = 0; i < HDDFSExcl.Count; i++) {
            if ((HDDFSExcl.Changed & (1u << i)) && HDDFSExcl.Held[i].Volume)
                HDDFSInvalidateRange(HDDFSExcl.Held[i].Volume, HDDFSExcl.Held[i].Block, HDDFS_BLOCK_SIZE);
        }
    }
#endif
    (void)failed;
    HDDFSExcl.Changed = 0;
    return Status;
}

void HDDFSInvalidateRange(HDDFS_VOLUME *v, LONGLONG Offset, ULONG Length) {
    HDDFS_HELDSET &set = HDDFSHeldSet(); // callers write, so they hold the lock exclusive: no shared holder keeps a block mapped meanwhile
    for (ULONG i = 0; i < set.Count; i++) { // held blocks of the range are not reused either
        if (set.Held[i].Volume == v && set.Held[i].Block + HDDFS_BLOCK_SIZE > Offset && set.Held[i].Block < Offset + Length)
            set.Held[i].Volume = nullptr;
    }
    InvalidateCacheRange(v->Cache, Offset, Length);
}

// The volume is going away: its blocks must not match a later volume allocated at the same address. An exFAT folder volume's key is the disk's, which outlives
// it (and its blocks stay valid: every write goes through).
void HDDFSForgetVolume(HDDFS_VOLUME *v) {
    if (v->Cache == &v->CacheExtension)
        InvalidateCacheDevice(v->Cache);
}

// --- FAT

bool HDDFSIsValidCluster(HDDFS_VOLUME *v, ULONG Cluster) {
    return Cluster >= v->FirstClusterNumber && Cluster - v->FirstClusterNumber < v->NumberOfClusters;
}

LONGLONG HDDFSClusterOffset(HDDFS_VOLUME *v, ULONG Cluster) {
    return v->DataByteOffset + ((LONGLONG)(Cluster - v->FirstClusterNumber) << v->ClusterShift);
}

// The block holding Cluster's FAT entry, and the entry's place in it (the FAT may start at any sector).
static void HDDFSFatLocation(HDDFS_VOLUME *v, ULONG Cluster, LONGLONG *Block, ULONG *Within) {
    LONGLONG byte = (LONGLONG)v->FatByteOffset + ((LONGLONG)Cluster << v->FatEntryShift);
    *Block = byte & ~(LONGLONG)(HDDFS_BLOCK_SIZE - 1);
    *Within = (ULONG)(byte - *Block);
}

NTSTATUS HDDFSGetFatEntry(HDDFS_VOLUME *v, ULONG Cluster, ULONG *Value) {
    LONGLONG block;
    ULONG within;
    HDDFSFatLocation(v, Cluster, &block, &within);
    PUCHAR data;
    NTSTATUS status = HDDFSMapBlock(v, block, &data);
    if (!NT_SUCCESS(status))
        return status;
    if (v->FatEntryShift == 1) {
        ULONG e = *(USHORT *)(data + within);
        *Value = e >= 0xFFF0 ? e | 0xFFFF0000 : e; // special values keep their FATX32 meaning
    } else {
        *Value = *(ULONG *)(data + within);
    }
    return STATUS_SUCCESS;
}

NTSTATUS HDDFSSetFatEntry(HDDFS_VOLUME *v, ULONG Cluster, ULONG Value) {
    LONGLONG block;
    ULONG within;
    HDDFSFatLocation(v, Cluster, &block, &within);
    PUCHAR data;
    NTSTATUS status = HDDFSMapBlock(v, block, &data);
    if (!NT_SUCCESS(status))
        return status;
    if (v->FatEntryShift == 1)
        *(USHORT *)(data + within) = (USHORT)Value;
    else
        *(ULONG *)(data + within) = Value;
    return HDDFSWriteBlockRange(v, block, within, 1u << v->FatEntryShift);
}

static bool HDDFSIsLast(ULONG e) {
    return e >= 0xFFFFFFF8;
}

static NTSTATUS HDDFSFreeInBatch(HDDFS_VOLUME *v, ULONG First, ULONG Limit);

// The lowest and highest cluster the last allocation took (the exclusive holder's; HDDFSAllocateClusters tests whether all their FAT entries share a sector).
static ULONG HDDFSAllocLow, HDDFSAllocHigh;

// The sector (of the volume) that holds Cluster's FAT entry. FATX only: entries are 2 or 4 bytes, never across a sector.
static ULONG HDDFSFatSector(HDDFS_VOLUME *v, ULONG Cluster) {
    return (v->FatByteOffset + (Cluster << v->FatEntryShift)) / v->SectorSize;
}

// Allocate Count clusters chained together, linked to nothing yet. In a batch. The free count is only a hint (an error can leave it too high), so the scan
// looks at each cluster once: a scan that does not find Count free clusters ends with "disk full", takes back what it marked and corrects the count (it
// went round the volume for ever before).
static NTSTATUS HDDFSAllocateInBatch(HDDFS_VOLUME *v, ULONG Count, ULONG *First) {
    HDDFSAllocLow = ~0u;
    HDDFSAllocHigh = 0;
    if (Count > v->Alloc->FreeClusters || (v->IsEXFAT && !EXFATMayAllocate(v, Count)))
        return (NTSTATUS)0xC000007F; // STATUS_DISK_FULL
    ULONG prev = 0, c = v->Alloc->AllocationHint, n = 0, scanned = 0;
    NTSTATUS status = STATUS_SUCCESS;
    while (n < Count) {
        if (scanned++ >= v->NumberOfClusters) {
            status = (NTSTATUS)0xC000007F; // STATUS_DISK_FULL
            break;
        }
        if (!HDDFSIsValidCluster(v, c))
            c = v->FirstClusterNumber;
        ULONG e = 1;
        bool free;
        if (v->IsEXFAT) {
            free = EXFATClusterFree(v, c, &status);
        } else {
            status = HDDFSGetFatEntry(v, c, &e);
            free = e == HDDFS_CLUSTER_FREE;
        }
        if (!NT_SUCCESS(status))
            break;
        if (free) { // exFAT: the allocation bitmap says which clusters are free; the FAT links them
            if (v->IsEXFAT)
                status = EXFATMarkCluster(v, c, true);
            if (NT_SUCCESS(status))
                status = HDDFSSetFatEntry(v, c, HDDFS_CLUSTER_LAST);
            if (NT_SUCCESS(status) && prev)
                status = HDDFSSetFatEntry(v, prev, c);
            if (!NT_SUCCESS(status))
                break;
            if (!prev)
                *First = c;
            if (c < HDDFSAllocLow)
                HDDFSAllocLow = c;
            if (c > HDDFSAllocHigh)
                HDDFSAllocHigh = c;
            prev = c;
            v->Alloc->FreeClusters--;
            v->UsedClusters++;
            n++;
        }
        c++;
    }
    if (NT_SUCCESS(status)) {
        v->Alloc->AllocationHint = c;
        return STATUS_SUCCESS;
    }
    if (n)
        HDDFSFreeInBatch(v, *First, n); // the clusters of a request that fails are not kept
    if (scanned > v->NumberOfClusters)
        v->Alloc->FreeClusters = n; // every cluster was seen: the n found free are all there are
    return status;
}

// Allocate Count clusters and link them after PreviousLast (0 = new chain). The link is written after the batch: the new clusters are on the disk before a
// chain reaches them, so a power cut leaves at most clusters no file owns, never a chain into clusters marked free.
// SameSectorLink (a growing file on the game's partition, HDDFSGrowOn): when the link and every new entry are in one sector, no drive flush is needed between
// them. The link write carries the whole sector, new entries included, so whichever of the writes the drive puts on the disk (in any order, or only one), the
// sector is either as before (nothing linked) or has the new entries and the link together.
NTSTATUS HDDFSAllocateClusters(HDDFS_VOLUME *v, ULONG PreviousLast, ULONG Count, ULONG *First, bool SameSectorLink) {
    HDDFSBeginBatch();
    NTSTATUS status = HDDFSEndBatch(HDDFSAllocateInBatch(v, Count, First));
    bool oneSector = SameSectorLink && !v->IsEXFAT && PreviousLast && NT_SUCCESS(status) && HDDFSAllocLow <= HDDFSAllocHigh &&
                     HDDFSFatSector(v, PreviousLast) == HDDFSFatSector(v, HDDFSAllocLow) && HDDFSFatSector(v, PreviousLast) == HDDFSFatSector(v, HDDFSAllocHigh);
    if (oneSector)
        hardware::ide::H720Stats.AllocNoBarrier++;
    else if (NT_SUCCESS(status))
        status = HDDFSBarrier(v); // the new clusters are on the disk before anything links to them
    if (NT_SUCCESS(status) && PreviousLast)
        status = HDDFSSetFatEntry(v, PreviousLast, *First);
    return status;
}

// Free a chain: at most Limit clusters (exFAT: the file's length decides where its chain ends). In a batch.
static NTSTATUS HDDFSFreeInBatch(HDDFS_VOLUME *v, ULONG First, ULONG Limit) {
    ULONG c = First;
    for (ULONG guard = 0; HDDFSIsValidCluster(v, c) && guard <= v->NumberOfClusters && guard < Limit; guard++) {
        ULONG next;
        NTSTATUS status = HDDFSGetFatEntry(v, c, &next);
        if (!NT_SUCCESS(status))
            return status;
        status = v->IsEXFAT ? EXFATMarkCluster(v, c, false) : HDDFSSetFatEntry(v, c, HDDFS_CLUSTER_FREE);
        if (!NT_SUCCESS(status))
            return status;
        v->Alloc->FreeClusters++;
        v->UsedClusters--;
        if (c < v->Alloc->AllocationHint)
            v->Alloc->AllocationHint = c;
        if (HDDFSIsLast(next))
            break;
        c = next;
    }
    return STATUS_SUCCESS;
}

NTSTATUS HDDFSFreeChain(HDDFS_VOLUME *v, ULONG First, ULONG Limit) {
    HDDFSBeginBatch();
    return HDDFSEndBatch(HDDFSFreeInBatch(v, First, Limit));
}

NTSTATUS HDDFSChainLength(HDDFS_VOLUME *v, ULONG First, ULONG *Count, ULONG *Last) {
    ULONG n = 0, c = First, last = 0;
    while (HDDFSIsValidCluster(v, c)) {
        n++;
        last = c;
        if (n > v->NumberOfClusters)
            return (NTSTATUS)0xC0000032; // STATUS_DISK_CORRUPT_ERROR
        NTSTATUS status = HDDFSGetFatEntry(v, c, &c);
        if (!NT_SUCCESS(status))
            return status;
    }
    *Count = n;
    *Last = last;
    return STATUS_SUCCESS;
}

// exFAT: a file's or directory's allocation is its DataLength rounded up to clusters (EXFATAllocClusters); FAT entries past it mean nothing (another file may
// own those clusters now), so a chain is never followed beyond it. Only the root directory has no length: its chain ends at the end-of-chain mark, as on FATX.
static bool HDDFSChainIsBounded(HDDFS_VOLUME *v, const HDDFS_FCB *f) {
    return v->IsEXFAT && !(f->Flags & FCB_EXFAT_DISK_ROOT);
}

// The length of f's chain and its last cluster (Count = 0 for no allocation).
NTSTATUS HDDFSFileChain(HDDFS_VOLUME *v, HDDFS_FCB *f, ULONG *Count, ULONG *Last) {
    if (!f->FirstCluster) {
        *Count = *Last = 0;
        return STATUS_SUCCESS;
    }
    if (!HDDFSChainIsBounded(v, f)) {
        // FATX: from the last position looked up, which a growing file's writes keep near its end. From the first cluster, each write that grows a file
        // walked its whole chain, and a 4 GB upload slowed to 3 MB/s by 1 GB (console, 2026-11-24).
        if (!f->HintCluster)
            return HDDFSChainLength(v, f->FirstCluster, Count, Last);
        NTSTATUS status = HDDFSChainLength(v, f->HintCluster, Count, Last);
        if (NT_SUCCESS(status))
            *Count += f->HintClusterIndex;
        return status;
    }
    *Count = f->EXFATAllocClusters;
    if (!*Count) { // a first cluster without a length: owns nothing
        *Last = 0;
        return STATUS_SUCCESS;
    }
    NTSTATUS status = HDDFSClusterAtIndex(v, f, *Count - 1, Last);
    return status == STATUS_END_OF_FILE ? (NTSTATUS)0xC0000032 : status; // chain shorter than the length: corrupt
}

// Cluster number of the Index-th cluster of a file; STATUS_END_OF_FILE past the chain.
NTSTATUS HDDFSClusterAtIndex(HDDFS_VOLUME *v, HDDFS_FCB *f, ULONG Index, ULONG *Cluster) {
    if ((f->EXFATFlags & EXFAT_NOFATCHAIN) || HDDFSChainIsBounded(v, f)) {
        if (Index >= f->EXFATAllocClusters)
            return STATUS_END_OF_FILE;
    }
    if (f->EXFATFlags & EXFAT_NOFATCHAIN) { // consecutive clusters
        *Cluster = f->FirstCluster + Index;
        return STATUS_SUCCESS;
    }
    ULONG i = 0, c = f->FirstCluster;
    // The hint is a pair that readers of one file (shared holders) update while others use it: read and written with no thread switch between the two words.
    KIRQL hintIrql = KeRaiseIrqlToDpcLevel();
    ULONG hintIndex = f->HintClusterIndex, hintCluster = f->HintCluster;
    KfLowerIrql(hintIrql);
    if (hintCluster && hintIndex <= Index) {
        i = hintIndex;
        c = hintCluster;
    }
    while (i < Index) {
        if (!HDDFSIsValidCluster(v, c))
            return STATUS_END_OF_FILE;
        NTSTATUS status = HDDFSGetFatEntry(v, c, &c);
        if (!NT_SUCCESS(status))
            return status;
        i++;
    }
    if (!HDDFSIsValidCluster(v, c))
        return STATUS_END_OF_FILE;
    hintIrql = KeRaiseIrqlToDpcLevel();
    f->HintClusterIndex = Index;
    f->HintCluster = c;
    KfLowerIrql(hintIrql);
    *Cluster = c;
    return STATUS_SUCCESS;
}

// The cluster after Cluster in f's allocation (HDDFS_CLUSTER_LAST at the end).
NTSTATUS HDDFSNextCluster(HDDFS_VOLUME *v, HDDFS_FCB *f, ULONG Cluster, ULONG *Next) {
    if (f->EXFATFlags & EXFAT_NOFATCHAIN) {
        *Next = Cluster + 1 < f->FirstCluster + f->EXFATAllocClusters ? Cluster + 1 : HDDFS_CLUSTER_LAST;
        return STATUS_SUCCESS;
    }
    return HDDFSGetFatEntry(v, Cluster, Next);
}

// FileFsSizeInformation: total and free allocation units and sectors per unit.
void HDDFSVolumeSize(HDDFS_VOLUME *v, ULONG *Total, ULONG *Free, ULONG *SectorsPerUnit) {
    if (v->IsEXFAT)
        return EXFATVolumeSize(v, Total, Free, SectorsPerUnit);
    *Total = v->NumberOfClusters;
    *Free = v->Alloc->FreeClusters;
    *SectorsPerUnit = v->BytesPerCluster / v->SectorSize;
}

// --- Names and timestamps

// FATX: 1-42 characters from 0x20 to 0x7E. exFAT: 1-255 characters, any from 0x20 up (the names are Latin-1). Neither: " * / : < > ? \ |, "." or "..".
bool HDDFSIsValidName(const HDDFS_VOLUME *v, const OBJECT_STRING *Name) {
    if (Name->Length < 1 || Name->Length > (v->IsEXFAT ? HDDFS_MAX_NAME : FATX_MAX_NAME))
        return false;
    if (Name->Buffer[0] == '.' && (Name->Length == 1 || (Name->Length == 2 && Name->Buffer[1] == '.')))
        return false;
    for (ULONG i = 0; i < Name->Length; i++) {
        UCHAR c = (UCHAR)Name->Buffer[i];
        if (c < 0x20 || (c > 0x7E && !v->IsEXFAT))
            return false;
        for (const char *bad = "\"*/:<>?\\|"; *bad; bad++) {
            if (c == (UCHAR)*bad)
                return false;
        }
    }
    return true;
}

bool HDDFSNameEqual(const CHAR *a, ULONG alen, const CHAR *b, ULONG blen) {
    return alen == blen && strncasecmp(a, b, alen) == 0;
}

bool HDDFSWildcardMatch(const CHAR *mask, ULONG mlen, const CHAR *name, ULONG nlen) {
    if (!mlen)
        return nlen == 0;
    if (*mask == '*') {
        for (ULONG skip = 0; skip <= nlen; skip++) {
            if (HDDFSWildcardMatch(mask + 1, mlen - 1, name + skip, nlen - skip))
                return true;
        }
        return false;
    }
    if (!nlen)
        return false;
    if (*mask != '?' && toupper(*mask) != toupper(*name))
        return false;
    return HDDFSWildcardMatch(mask + 1, mlen - 1, name + 1, nlen - 1);
}

// FAT-style stamp: date (high word: day, month, year-2000) and time (low word: seconds/2, minute, hour).
ULONG HDDFSTimeToTimestamp(const LARGE_INTEGER *Time) {
    TIME_FIELDS f;
    LARGE_INTEGER t = *Time;
    RtlTimeToTimeFields(&t, &f);
    if (f.Year < 2000)
        return (1 << 5 | 1) << 16; // 2000-01-01
    ULONG date = ((ULONG)(f.Year - 2000) << 9) | ((ULONG)f.Month << 5) | (ULONG)f.Day;
    ULONG time = ((ULONG)f.Hour << 11) | ((ULONG)f.Minute << 5) | ((ULONG)f.Second >> 1);
    return (date << 16) | time;
}

void HDDFSTimestampToTime(ULONG Stamp, PLARGE_INTEGER Time) {
    TIME_FIELDS f = {};
    f.Year = (SHORT)(2000 + (Stamp >> 25));
    f.Month = (SHORT)((Stamp >> 21) & 15);
    f.Day = (SHORT)((Stamp >> 16) & 31);
    f.Hour = (SHORT)((Stamp >> 11) & 31);
    f.Minute = (SHORT)((Stamp >> 5) & 63);
    f.Second = (SHORT)((Stamp & 31) * 2);
    if (!RtlTimeFieldsToTime(&f, Time))
        Time->QuadPart = 0;
}

ULONG HDDFSCurrentTimestamp() {
    LARGE_INTEGER now;
    KeQuerySystemTime(&now);
    return HDDFSTimeToTimestamp(&now);
}

// --- File size

// Grow or shrink the cluster chain to cover NewSize bytes. FATX sizes are 32-bit; exFAT files may be 4 GB or more (spec/oxos_internal/07_exfat_driver.md §2).
// STATUS_DISK_FULL for a size the format or the volume cannot hold.
NTSTATUS HDDFSSetFileSize(HDDFS_VOLUME *v, HDDFS_FCB *f, ULONGLONG NewSize, bool LeaveSize) {
    ULONGLONG clusters = (NewSize + v->BytesPerCluster - 1) >> v->ClusterShift;
    if ((!v->IsEXFAT && NewSize > 0xFFFFFFFFull) || clusters > v->NumberOfClusters)
        return (NTSTATUS)0xC000007F; // STATUS_DISK_FULL
    if (f->EXFATFlags & EXFAT_NOFATCHAIN) { // exFAT: chain the clusters before the allocation changes
        NTSTATUS status = EXFATMakeChain(v, f);
        if (!NT_SUCCESS(status))
            return status;
    }
    ULONG need = (ULONG)clusters;
    ULONG have = 0, last = 0;
    NTSTATUS status = HDDFSFileChain(v, f, &have, &last);
    if (!NT_SUCCESS(status))
        return status;
    if (need > have) {
        ULONG first;
        status = HDDFSAllocateClusters(v, last, need - have, &first, LeaveSize && HDDFSGrowOn(v));
        if (!NT_SUCCESS(status))
            return status;
        if (!f->FirstCluster)
            f->FirstCluster = first;
    } else if (need < have) {
        f->HintCluster = 0;
        ULONG oldFirst = f->FirstCluster;
        if (!v->IsEXFAT) {
            // FATX (as the stock driver, spec/stock/04b): the entry first, with the new size and no first cluster when the file is empty, then the chain is cut
            // and freed, so a power loss never leaves an entry that names clusters that are free.
            f->FileSize = (ULONG)NewSize;
            f->FileSizeHigh = 0;
            if (need == 0)
                f->FirstCluster = 0;
            f->Flags |= FCB_DIRENT_DIRTY;
            status = HDDFSFlushFcb(v, f);
            if (NT_SUCCESS(status))
                status = HDDFSBarrier(v); // the entry is on the disk before the chain is cut and freed
            if (!NT_SUCCESS(status))
                return status;
        }
        if (need == 0) {
            status = HDDFSFreeChain(v, oldFirst, have);
            f->FirstCluster = 0;
        } else {
            ULONG keep;
            status = HDDFSClusterAtIndex(v, f, need - 1, &keep);
            ULONG next = 0;
            if (NT_SUCCESS(status))
                status = HDDFSGetFatEntry(v, keep, &next);
            if (NT_SUCCESS(status))
                status = HDDFSSetFatEntry(v, keep, HDDFS_CLUSTER_LAST);
            if (NT_SUCCESS(status))
                status = HDDFSBarrier(v); // the cut is on the disk before the tail is freed
            if (NT_SUCCESS(status))
                status = HDDFSFreeChain(v, next, have - need);
        }
        if (!NT_SUCCESS(status))
            return status;
    }
    f->EXFATAllocClusters = need;
    if (LeaveSize) // a growing write: the caller publishes the new size, with the entry, after its data is on the disk
        return STATUS_SUCCESS;
    if (need > have && last && !v->IsEXFAT) {
        // The link to the new clusters is on the disk before the entry names the larger size: a drive that reorders must not land the entry first (a size beyond
        // the chain). The file is not pending here, so HDDFSFlushFcb adds no barrier of its own.
        status = HDDFSBarrier(v);
        if (!NT_SUCCESS(status))
            return status;
    }
    f->FileSize = (ULONG)NewSize;
    f->FileSizeHigh = (ULONG)(NewSize >> 32);
    f->Flags |= FCB_DIRENT_DIRTY;
    return HDDFSFlushFcb(v, f);
}

// --- Growing files (#790 probe 17; the rules are at HDDFSGrowOn in hddfs.h)

constexpr ULONG HDDFS_TICKS_PER_MS = 3375; // ticks of the PM timer per millisecond
static ULONG HDDFSNowMs();
static void HDDFSStartSweeper();

bool HDDFSGrowOn(HDDFS_VOLUME *v) {
#if H720_FLUSH
    return hardware::ide::H720Stats.GrowOn && hardware::ide::H720Game.FlushOn && !v->IsEXFAT && HDDFSIsGamePartition(v);
#else
    (void)v;
    return false;
#endif
}

// A write raised f's FileSize beyond the entry (or wrote inside what is already beyond it): f waits on the list for its publish. The first such write stamps the time.
void HDDFSGrowDefer(HDDFS_VOLUME *v, HDDFS_FCB *f) {
    hardware::ide::H720Stats.GrowWrites++;
    if (f->Flags & FCB_GROW_PENDING)
        return;
    f->Flags |= FCB_GROW_PENDING;
    f->GrowSince = HDDFSNowMs();
    f->GrowVolume = v;
    InsertTailList(&HDDFSGrowList, &f->GrowLink);
}

// The entry was written with FileSize (HDDFSFlushFcb): what the disk holds is what the file is.
void HDDFSGrowPublished(HDDFS_FCB *f) {
    f->PublishedSize = f->FileSize;
    if (f->Flags & FCB_GROW_PENDING) {
        f->Flags &= ~FCB_GROW_PENDING;
        RemoveEntryList(&f->GrowLink);
        hardware::ide::H720Stats.GrowPublishes++;
    }
}

void HDDFSGrowForget(HDDFS_FCB *f) {
    if (f->Flags & FCB_GROW_PENDING) {
        f->Flags &= ~FCB_GROW_PENDING;
        RemoveEntryList(&f->GrowLink);
    }
}

NTSTATUS HDDFSGrowPublish(HDDFS_VOLUME *v, HDDFS_FCB *f, ULONG Why) {
    auto &st = hardware::ide::H720Stats;
    st.GrowByBytes += Why == HDDFS_GROW_BYTES;
    st.GrowByTime += Why == HDDFS_GROW_TIME;
    st.GrowFlushes += Why == HDDFS_GROW_FLUSH;
    NTSTATUS status = HDDFSFlushFcb(v, f); // the drive flush for the data and the link, then the entry
    if (NT_SUCCESS(status))
        status = HDDFSBarrier(v, true); // and the entry on the disk
    return status;
}

// Milliseconds since the first call, from the 32-bit PM timer (3375 ticks per ms, so it wraps in 21 minutes). The elapsed ticks are added up at every call, and the
// sweeper thread calls twice a second while anything is pending, so no wrap is missed and a file's age never aliases. Under the lock.
static ULONG HDDFSNowMs() {
    static ULONG lastTick, ms, rem;
    ULONG tick = hardware::ide::H720Now(), delta = tick - lastTick; // modulo 2^32: right for any gap under 21 minutes
    lastTick = tick;
    ms += delta / HDDFS_TICKS_PER_MS;
    rem += delta % HDDFS_TICKS_PER_MS;
    if (rem >= HDDFS_TICKS_PER_MS) {
        rem -= HDDFS_TICKS_PER_MS;
        ms++;
    }
    return ms;
}

bool HDDFSGrowHasPending() {
    return !IsListEmpty(&HDDFSGrowList);
}

void HDDFSGrowSweep(bool All) {
    if (IsListEmpty(&HDDFSGrowList))
        return;
    ULONG now = HDDFSNowMs();
    PLIST_ENTRY next;
    for (PLIST_ENTRY l = HDDFSGrowList.Flink; l != &HDDFSGrowList; l = next) {
        next = l->Flink; // publishing takes f off the list
        auto f = CONTAINING_RECORD(l, HDDFS_FCB, GrowLink);
        if (f->GrowVolume->Dismounted)
            continue; // its pending files were published, or dropped, at the dismount
        if (All || now - f->GrowSince >= hardware::ide::H720Stats.GrowMs)
            HDDFSGrowPublish(f->GrowVolume, f, HDDFS_GROW_TIME); // a failure leaves it pending: the next call tries again
    }
}

// The volume goes away: what it still has pending is published now. A file that cannot be published (an I/O error) is dropped from the list: a later sweep
// must not write its entry through this volume's cache over whatever is mounted next.
void HDDFSGrowPublishVolume(HDDFS_VOLUME *v) {
    PLIST_ENTRY next;
    for (PLIST_ENTRY l = HDDFSGrowList.Flink; l != &HDDFSGrowList; l = next) {
        next = l->Flink;
        auto f = CONTAINING_RECORD(l, HDDFS_FCB, GrowLink);
        if (f->GrowVolume != v)
            continue;
        HDDFSGrowPublish(v, f, HDDFS_GROW_TIME);
        HDDFSGrowForget(f);
    }
}

// The sweeper: a system thread that publishes the files whose size has waited GrowMs, whether or not the title writes again (a title that keeps its handle open
// and idles, or leaves, would otherwise keep the tail unpublished for ever). It starts at HDDFSInitialize (outside every lock: the thread-create notify routines
// of a title run in its creation) and wakes twice a second, or at once when a shutdown asks (HDDFSPublishAll).
static KEVENT HDDFSPublishRequest, HDDFSPublishDone; // both auto-reset: the shutdown asks, the sweeper answers
static bool HDDFSSweeperUp;                           // the sweeper thread exists
// What the sweeper does when it wakes (and the host test, which has no thread): the lock, the publish, the lock released. All: every pending file, else the old ones.
void HDDFSPublishPending(bool All) {
    HDDFSAcquireVolume(nullptr);
#if H720_PROBE1
    HDDFSPublishing = true;
#endif
    HDDFSGrowSweep(All);
    HDDFSReleaseVolume(nullptr);
}

static void NTAPI HDDFSSweeperThread(PVOID) {
    for (;;) {
        LARGE_INTEGER t;
        t.QuadPart = -10000LL * 500;
        bool asked = KeWaitForSingleObject(&HDDFSPublishRequest, Executive, KernelMode, FALSE, &t) != STATUS_TIMEOUT;
        if (asked || HDDFSGrowHasPending())
            HDDFSPublishPending(asked);
        if (asked)
            KeSetEvent(&HDDFSPublishDone, 0, FALSE);
    }
}

static void HDDFSStartSweeper() {
    KeInitializeEvent(&HDDFSPublishRequest, SynchronizationEvent, FALSE);
    KeInitializeEvent(&HDDFSPublishDone, SynchronizationEvent, FALSE);
    HDDFSSweeperUp = core::CreateSystemThread(HDDFSSweeperThread, nullptr, 0x4000, 8) != nullptr; // when it cannot start, the other publish points stay
}

// Shutdown (HalReturnToFirmware, PowerCycle): publish everything pending, so a title that left its files open keeps what it wrote. It never blocks on the file
// system: the sweeper thread does the work and this waits for its answer at most WaitMs (a stuck lock or a drive that does not answer costs the tail, which is
// safe, not the reset). At DISPATCH_LEVEL no wait is possible: the request is signalled and the caller goes on. Above that nothing is done.
void HDDFSPublishAll(ULONG WaitMs) {
    if (!HDDFSSweeperUp || !HDDFSGrowHasPending())
        return;
    KIRQL irql = KeGetCurrentIrql();
    if (irql > DISPATCH_LEVEL)
        return;
    KeSetEvent(&HDDFSPublishRequest, 0, FALSE);
    if (irql != PASSIVE_LEVEL || !WaitMs)
        return;
    LARGE_INTEGER t;
    t.QuadPart = -10000LL * WaitMs;
    if (KeWaitForSingleObject(&HDDFSPublishDone, Executive, KernelMode, FALSE, &t) == STATUS_TIMEOUT)
        hardware::ide::H720Stats.PublishTimeouts++;
}

// The cache may be shrunk by a title (FscSetCacheSize). A reader keeps up to two blocks mapped, so with fewer than 2 x readers pages, readers that each hold one
// block and wait for a second could wait for ever: at most half the pages (and at least one) hold the lock shared at once. Readers already inside stay.
void HDDFSLimitShared(ULONG CachePages) {
    ULONG n = CachePages / HDDFS_SHARED_HELD;
    if (n > HDDFS_SHARED_SLOTS)
        n = HDDFS_SHARED_SLOTS;
    if (n < 1)
        n = 1;
    KIRQL old = KeRaiseIrqlToDpcLevel();
    HDDFSRw.MaxShared = n;
    KiUnlockDispatcherDatabase(old);
}

// A cache shrink (FscSetCacheSize, a title's call) discards every unmapped page. Readers inside the lock, each holding one block and waiting for a second, would
// wait for ever once too few pages are left: the shrink takes the lock exclusive first (the readers drain: they hold it shared), and sets the readers' limit for
// the new size before anybody comes in again. The lock order, file system lock then cache lock, is every other path's.
void HDDFSShrinkBegin() {
    HDDFSAcquireVolume(nullptr);
}

void HDDFSShrinkEnd(ULONG CachePages) {
    HDDFSLimitShared(CachePages); // no reader is inside (the lock is ours): the limit is in place when the first one comes in
    HDDFSReleaseVolume(nullptr);
}

NTSTATUS HDDFSGrowAfterWrite(HDDFS_VOLUME *v, HDDFS_FCB *f) {
    auto &st = hardware::ide::H720Stats;
    NTSTATUS status = STATUS_SUCCESS;
    if (f->Flags & FCB_GROW_PENDING) {
        ULONG ahead = f->FileSize - f->PublishedSize, age = HDDFSNowMs() - f->GrowSince;
        if ((ahead >> 10) >= st.GrowKb)
            status = HDDFSGrowPublish(v, f, HDDFS_GROW_BYTES);
        else if (age >= st.GrowMs)
            status = HDDFSGrowPublish(v, f, HDDFS_GROW_TIME);
    }
    HDDFSGrowSweep();
    return status;
}

} // namespace xk::filesystems
