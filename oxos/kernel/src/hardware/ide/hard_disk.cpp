// IDE hard disk: identification, partition devices, DMA transfers, IOCTLs (spec/stock/04 §2, §4, §5), 48-bit addressing for disks over 128 GiB
// (spec/oxos_internal/04_lba48.md).
#include <storage/storage.h>
#include <user_interface/user_interface.h>
#include <diagnostics/diagnostics.h>
#include <arch/arch.h>
#include <hardware/chipset/chipset.h>
#include <runtime/runtime.h>
#include <crypto/crypto.h>
#include <titles/titles.h>
#include <hardware/ide/ide.h>
#include <hardware/ide/disk_stats.h>
#include <core/core.h>
#include <hardware/ide/disk_write_guard.h>
#include <hardware/ide/cache_db.h>
#include <hardware/ide/disk_udma.h>
#include <hardware/ide/host_proof.h>
#include <titles/hand_over_record.h>
#include <memory/memory.h>
#include <storage/storage.h>

// The disk's exported variables (spec/stock/04 §4): outside the namespace, with the names titles import. What the cold boot's IDENTIFY found is kept across
// quick reboots, which send the disk no command (spec/stock/29 §3).
XK_PERSIST static char DiskModel[40], DiskSerial[20]; // the IDENTIFY strings HalDiskModelNumber and HalDiskSerialNumber name
ULONG HalDiskCachePartitionCount = 3;                 // X, Y, Z
STRING HalDiskModelNumber = {0, sizeof(DiskModel), DiskModel};
STRING HalDiskSerialNumber = {0, sizeof(DiskSerial), DiskSerial};

namespace xk::hardware::ide {

XK_PERSIST ULONGLONG DiskLengthInSectors;
XK_PERSIST BOOLEAN DiskSupportsLba48;
XK_PERSIST volatile USHORT DiskSecurityWord; // IDENTIFY word 128, for diagnostics

// H720 probe 1b: the counter block (disk_stats.h) and the PM timer readings of the command being run.
XK_PERSIST H720_DISK_STATS H720Stats; // kept across quick reboots (the block is in the persisted section: no page of its own)
XK_PERSIST static WRITE_PROVEN WriteProven[WRITE_PARTITIONS]; // the partitions whose place was proven (level 2), by number; kept with the level
#if H720_PROBE1
static bool WritesHeld; // the console is going down (SettleDisk): no write command starts any more (only the probe kernel writes: nothing reads these otherwise)
static bool ReadsHeld;  // SettleDisk is running: no read command starts either, so the flush finds the drive idle
static bool HostProofDone; // the host's partitions were compared with our layout (HostProofAfterLayout): no write before; false at every start
#endif
ULONG H720IssueTick, H720IrqTick;
#if H720_PROBE1
// #790 request time stamps (PM timer ticks). One request at a time is on the channel and the file system lock admits one file call, so plain statics do:
ULONG H720FsMark;                  // the file system lock was taken, or the last request of this call came back; 0 = no file call in progress
ULONG H720ReqStart;                // the file system started building the request (IoSynchronousFsdRequest)
PVOID H720ReqIrp;                  // the request IRP that stamp belongs to (the disk driver matches it in its dispatch routine)
static ULONG H720PollTick;         // the current chunk's start (DiskStartTransfer)
static ULONG H720DpcTick;          // the current chunk's finish DPC started; 0 = none since the last completion
// Completed requests whose thread has not run its completion APC yet: the slot is free when Irp is null (written by the DPC, read by the APC, Irp stored last).
static struct H720_WAKE_SLOT {
    volatile PVOID Irp;
    ULONG Done, Queued;
    UCHAR Write, Woken, Lost, Same;
} H720WakeSlot[4];
static UCHAR H720WakeNext;

// poke StatsReset = 1: the #790 counters restart from zero (the byte is cleared first, so a poke during the clearing is not lost)
static void H720CheckReset() {
    H720_DISK_STATS &st = H720Stats;
    if (!st.StatsReset)
        return;
    st.StatsReset = 0;
    memset(&st.Rd, 0, __builtin_offsetof(H720_DISK_STATS, LockWaited) + sizeof(st.LockWaited) - __builtin_offsetof(H720_DISK_STATS, Rd));
    // FloorOn (before Grant) is a switch and CtlUdma (after the counters) a status, not counters
    memset(&st.Grant, 0, __builtin_offsetof(H720_DISK_STATS, CtlUdma) - __builtin_offsetof(H720_DISK_STATS, Grant));
    st.FloorBusy = 0;
    st.CtlMismatch = 0;
    memset(&st.LockRd, 0, sizeof(H720_DISK_STATS) - __builtin_offsetof(H720_DISK_STATS, LockRd)); // probe 17 counters, to the end of the block
    memset(&st.DmaOk, 0, sizeof(st.DmaOk) + sizeof(st.DmaErr) + sizeof(st.DmaBmErr) + sizeof(st.DmaTimeout) + sizeof(st.DmaIcrc));}

static H720_DIR_TIMES &H720Dir(bool Write) {
    return Write ? H720Stats.Wr : H720Stats.Rd;
}

// IoSynchronousFsdRequest begins (a read or write only): the file system's own work since the lock was taken or the last request came back.
void H720NoteRequestStart(ULONG Major) {
    if (Major != IRP_MJ_READ && Major != IRP_MJ_WRITE)
        return;
    H720CheckReset();
    H720ReqStart = H720Now();
    H720ReqIrp = nullptr;
    if (H720FsMark)
        H720StageAdd(H720Dir(Major == IRP_MJ_WRITE).Stage[H720_ST_FS], H720ReqStart - H720FsMark);
}

// IoSynchronousFsdRequest returns (any kind): the file system works on from here.
void H720NoteRequestBack() {
    if (H720FsMark)
        H720FsMark = H720Now();
}

// The file system lock was waited for (volume.cpp).
void H720NoteLock(ULONG Ticks, bool Shared, ULONG SharedPeak, ULONG SharedOverlap) {
    H720_DISK_STATS &st = H720Stats;
    st.LockCount++;
    st.LockSum += Ticks;
    if (Ticks > st.LockMax)
        st.LockMax = Ticks;
    st.LockWaited += Ticks >= 34; // 10 us
    H720_LOCK_CLASS &c = Shared ? st.LockRd : st.LockWr; // #790 probe 17: reads and the rest apart
    c.Count++;
    c.Sum += Ticks;
    if (Ticks > c.Max)
        c.Max = Ticks;
    c.Waited += Ticks >= 34;
    st.SharedPeak = SharedPeak; // the lock's own totals (they restart with the kernel; the reset byte clears these copies)
    st.SharedOverlap = SharedOverlap;
}

// The lock was handed to a waiter Ticks ago and the waiter's acquire returns now (volume.cpp): how long the owner waited for the CPU.
void H720NoteGrantRun(ULONG Ticks) {
    H720_DISK_STATS &st = H720Stats;
    H720StageAdd(st.Grant, Ticks);
    st.GrantHist[H720WakeBucket(Ticks)]++;
}

// The lock is released after Ticks.
void H720NoteHold(ULONG Ticks) {
    H720StageAdd(H720Stats.Hold, Ticks);
}

// The priority floor went on a thread (volume.cpp).
void H720NoteFloor(bool HandOver, ULONG Flags) {
    H720Stats.FloorHandOvers += HandOver;
    H720Stats.FloorRaised += (Flags & core::FLOOR_RAISED) != 0;
    H720Stats.FloorBusy += (Flags & core::FLOOR_BUSY) != 0;
}

// DiskReadWrite is entered: the request is queued for the channel.
static void H720NoteQueued(PIRP Irp, bool Write) {
    H720CheckReset();
    ULONG now = H720Now();
    if (H720ReqIrp == Irp) {
        H720ReqIrp = nullptr;
        H720StageAdd(H720Dir(Write).Stage[H720_ST_BUILD], now - H720ReqStart);
    }
    Irp->Tail.Overlay.DriverContext[4] = (PVOID)now; // free in a queued request (the device queue entry takes 4 words); the completion APC overwrites it later
}

// A chunk starts (DiskStartTransfer): the first one ends the request's wait in the queue.
static void H720NoteChunkStart(PIRP Irp, PIO_STACK_LOCATION S) {
    H720PollTick = H720Now();
    if (S->Parameters.Read.Length == Irp->IoStatus.Information && Irp->Tail.Overlay.DriverContext[4])
        H720StageAdd(H720Dir(S->MajorFunction == IRP_MJ_WRITE).Stage[H720_ST_QUEUE], H720PollTick - (ULONG)Irp->Tail.Overlay.DriverContext[4]);
}

// The completion call is about to run: the thread that waits (if it waits) is classified; after the call, whether its boost survived.
// Queued is the stamp DiskReadWrite left in the IRP (the completion call overwrites that word), read before the call.
static void H720NoteDone(PIRP Irp, bool Write, bool Woken, bool Same, bool Lost, ULONG Done, ULONG Queued) {
    ULONG queued = Queued;
    H720_WAKE_SLOT *w = nullptr;
    for (ULONG i = 0; i < 4 && !w; i++)
        if (!H720WakeSlot[i].Irp)
            w = &H720WakeSlot[i];
    if (!w)
        w = &H720WakeSlot[H720WakeNext++ & 3];
    w->Done = Done;
    w->Queued = queued;
    w->Write = Write;
    w->Woken = Woken;
    w->Same = Same;
    w->Lost = Lost;
    w->Irp = Irp;
}

// The waiting thread runs again: its completion APC starts (CompleteRequest).
void H720NoteWakeRun(PVOID Irp) {
    H720_WAKE_SLOT *w = nullptr;
    for (ULONG i = 0; i < 4; i++)
        if (H720WakeSlot[i].Irp == Irp)
            w = &H720WakeSlot[i];
    if (!w)
        return;
    ULONG now = H720Now();
    H720_DIR_TIMES &d = H720Dir(w->Write);
    if (w->Woken) {
        ULONG wake = now - w->Done;
        H720StageAdd(d.Stage[H720_ST_WAKE], wake);
        d.HistWake[H720WakeBucket(wake)]++;
        d.Wakes++;
        d.SamePrio += w->Same;
        d.BoostLost += w->Lost;
        if (w->Queued)
            H720StageAdd(d.Stage[H720_ST_TOTAL], now - w->Queued);
    }
    w->Irp = nullptr;
}
#endif
#if H720_PROBE1
H720_GAME_STATUS H720Game; // level 2: the game's partition and the flush counters (disk_stats.h); recomputed at every title launch, zero at every start
#endif

static_assert(__builtin_offsetof(H720_DISK_STATS, UdmaMode) + 1 == UDMA_STATS_KEPT_END, "the end of the kept fields (disk_udma.h) is the end of UdmaMode");

// Before anything else of the disk path (and before the first stall calibration, which stores into it): zero, magic, both fixes on. After a quick reboot (the magic
// is already there) the IDENTIFY words, IdentifyValid and LookAheadState are kept until InitDisk's IDENTIFY (every start sends one since #790) replaces them; a title that
// starts in between never sees a block without them.
void H720InitDiskStats() {
    // A block of an older build (smaller Size, same offsets: only ever added to at the end) is kept too, up to and including UdmaMode (#790).
    bool kept = UdmaStatsKept(H720Stats.Magic == H720_STATS_MAGIC, H720Stats.Size, UDMA_STATS_KEPT_END, sizeof(H720Stats), H720Stats.IdentifyValid);
    USHORT ids[8];
    UCHAR valid = H720Stats.IdentifyValid, state = H720Stats.LookAheadState, level = H720Stats.WritesOn, wrote = H720Stats.WroteDisk,
          proven = H720Stats.ProvenMask;
    // The stall calibration is measured at a cold boot only and kept across quick reboots (clock.cpp): its five fields report that measurement.
    static_assert(__builtin_offsetof(H720_DISK_STATS, CpuKhz) + sizeof(ULONG) - __builtin_offsetof(H720_DISK_STATS, StallLoopsPerUs) == 5 * sizeof(ULONG),
                  "the five stall fields are contiguous (disk_stats.h 0x0C-0x1F)");
    ULONG stall[5];
    memcpy(stall, &H720Stats.StallLoopsPerUs, sizeof(stall));
#if H720_UDMA
    UCHAR udma = H720Stats.UdmaMode;
#endif
    memcpy(ids, &H720Stats.Id82, sizeof(ids));
    memset(&H720Stats, 0, sizeof(H720Stats));
    // A cold start: the cache partitions only, until the PC raises the level (or H720_START_LEVEL2 was set at the build: proven partitions too).
    // With the host proof (H720_PROBE1) level 2 is decided after the proof (HostProofAfterLayout); without it the build switch decides here.
    H720Stats.WritesOn = H720_START_LEVEL2 && !H720_PROBE1 ? WRITE_LEVEL_PROVEN : WRITE_LEVEL_CACHE;
    if (kept) {
        memcpy(&H720Stats.Id82, ids, sizeof(ids));
        H720Stats.IdentifyValid = valid;
        H720Stats.LookAheadState = state;
        H720Stats.WritesOn = level <= WRITE_LEVEL_PROVEN ? level : (UCHAR)WRITE_LEVEL_CACHE; // what the PC set survives our own quick reboot
        H720Stats.WroteDisk = wrote;
        H720Stats.ProvenMask = proven;
        memcpy(&H720Stats.StallLoopsPerUs, stall, sizeof(stall));
    }
    // The proof lives over our own quick restarts only: a cold start (a loader's jump, a power-on) finds whatever the memory held, and proves again from the
    // host's table (#780).
    if (!kept || !KiQuickRebootFlag) {
        memset(WriteProven, 0, sizeof(WriteProven));
        H720Stats.ProvenMask = 0;
    }
    H720Stats.LastRefusedPartition = 0xFF;
    H720Stats.BootKind = KiQuickRebootFlag != 0; // #790: what the start before left, for the dashboard question
    H720Stats.PrevFwRoutine = chipset::H720FwLast[0];
    H720Stats.PrevFwCaller = chipset::H720FwLast[1];
#if H720_PROBE1
    memset(&H720Game, 0, sizeof(H720Game)); // the game's partition is decided again at the first title launch of this start
    H720Game.Magic = H720_GAME_MAGIC;
    H720Game.FlushOn = 1;
#endif
#if H720_UDMA
    // Every start begins at UDMA 2. The drive keeps the mode a title raised it to over a quick restart, so it is sent back before the first command.
    H720Stats.UdmaMode = kept && udma <= UDMA_CTL_TOP ? udma : 2;
    H720Stats.UdmaAsk = UdmaAskAtStart(kept); // the first command puts drive and controller at 2 after a quick restart
#endif
    H720Stats.Magic = H720_STATS_MAGIC;
    H720Stats.Size = sizeof(H720Stats);
    H720Stats.SplitOn = 1;
    H720Stats.LookAheadOn = 1;
    H720Stats.FloorOn = 1;
    H720Stats.SharedOn = 1;
    H720Stats.GrowOn = 1;
    H720Stats.GrowKb = 4096;
    H720Stats.GrowMs = 2000;
}

void DiskModelLine(char *Line, ULONG Size) {
    ULONG n = HalDiskModelNumber.Length;
    while (n && HalDiskModelNumber.Buffer[n - 1] == ' ')
        n--;
    if (n)
        snprintf(Line, Size, "Disk: %.*s", (int)(n > 39 ? 39 : n), HalDiskModelNumber.Buffer);
    else
        Line[0] = 0;
}

static PDEVICE_OBJECT DiskPartitionTable[IDE_MAX_PARTITIONS];

struct IDE_DISK_DEVICE {
    IDE_DISK_EXTENSION Extension;
    UCHAR Kind;
};

// On an exFAT disk (disk_layout.cpp), Partition1-6 are folders of the exFAT volume (the file system mounts them through FolderOfPartition), and Partition0's
// retail reserved area (bytes 0-0x7FFFF: refurb record, cache database) lives at disk sectors 1024-2047, before the volume or in its
// unused space before its FAT.
constexpr LONGLONG IDE_RESERVED_LENGTH = 0x80000, IDE_RESERVED_AT = 1024 * 512;
static const char *const DiskFolders[] = {nullptr, "E", "C", "X", "Y", "Z", "F"}; // folder of Partition1-6

constexpr ULONG IDE_MAX_TRANSFER = 0x20000;

static UCHAR DiskKind(PDEVICE_OBJECT dev) {
    return ((IDE_DISK_DEVICE *)dev->DeviceExtension)->Kind;
}

static NTSTATUS NTAPI DiskCreateClose(PDEVICE_OBJECT, PIRP Irp) {
    Irp->IoStatus.Status = STATUS_SUCCESS;
    Irp->IoStatus.Information = 0;
    IofCompleteRequest(Irp, 0);
    return STATUS_SUCCESS;
}

static PIDE_DISK_EXTENSION DiskExtension(PDEVICE_OBJECT dev) {
    return (PIDE_DISK_EXTENSION)dev->DeviceExtension;
}

#if H720_PROBE1
// A write the driver refused: counted, with the partition and first sector of the last one and why (disk_stats.h RefusalReason).
static void RefuseWrite(ULONG Partition, ULONGLONG Lba, UCHAR Reason) {
    H720_DISK_STATS &st = H720Stats;
    st.WritesRefused++;
    st.LastRefusedPartition = Partition;
    st.LastRefusedSector = (ULONG)Lba;
    st.RefusalReason = Reason;
}

// Why a write to this device is refused, 0 = may be written (the level and the places: disk_write_guard.h). A partition device of a FATX disk that is
// neither foreign nor reformatted, whose table entry and device both hold the place the level allows; never the whole disk, never an exFAT folder.
static UCHAR WriteDenied(PDEVICE_OBJECT Device, UCHAR Kind) {
    PPARTITION_INFORMATION p = &DiskExtension(Device)->PartitionInformation;
    ULONG n = p->PartitionNumber;
    if (!H720Stats.WritesOn)
        return 1;
    if (WritesHeld)
        return 5;
    if (!HostProofDone)
        return 6;
    if (Kind != IDE_KIND_PARTITION || n >= WRITE_PARTITIONS || storage::DiskHasEXFATLayout || storage::DiskHasForeignLayout || storage::DiskReformatted)
        return 2;
    ULONGLONG start = (ULONGLONG)p->StartingOffset.QuadPart >> 9, length = (ULONGLONG)p->PartitionLength.QuadPart >> 9;
    const IDE_PARTITION &entry = storage::DiskPartitions[n];
    return entry.Start == start && entry.Length == length && WritePartitionAllowed(H720Stats.WritesOn, n, start, length, WriteProven, H720Game.GamePart) ? 0 : 2;
}

static NTSTATUS DiskCreatePartitionDevice(ULONG Number);

// One copy of the cache database (cache_db.h) in cache partition Number (3 to 5), through that partition's device: a write meets the checks a title's own
// write to X:, Y: or Z: meets (WriteDenied, WriteSectorsAllowed). Only a partition at its fixed retail place holds a copy.
static NTSTATUS CacheDbCopyIo(ULONG Number, bool Write, CACHE_DB_COPY *Copy) {
    if (!WriteIsCachePartition(Number, storage::DiskPartitions[Number].Start, storage::DiskPartitions[Number].Length))
        return STATUS_OBJECT_NAME_NOT_FOUND;
    while (!DiskPartitionTable[Number]) {
        NTSTATUS status = DiskCreatePartitionDevice(Number);
        if (!NT_SUCCESS(status))
            return status;
    }
    LARGE_INTEGER at;
    at.QuadPart = CACHE_DB_COPY_AT;
    return IoSynchronousFsdRequest(Write ? IRP_MJ_WRITE : IRP_MJ_READ, DiskPartitionTable[Number], Copy, sizeof(*Copy), &at);
}

// Partition0's sector 4 on a FATX disk (cache_db.h): a read gets the newest copy made from the sector as it is now, else the sector; a write becomes a new
// copy in each cache partition and never reaches the sector. One title start reads it once and writes it once; two at a time would each leave whole copies.
static NTSTATUS CacheDbTransfer(bool Write, PUCHAR Buffer) {
    struct CACHE_DB_IO {
        CACHE_DB_COPY Copy;
        UCHAR Table[CACHE_DB_BYTES];
    };
    auto io = (CACHE_DB_IO *)ExAllocatePoolWithTag(sizeof(CACHE_DB_IO), 'bdcI');
    if (!io)
        return STATUS_INSUFFICIENT_RESOURCES;
    NTSTATUS status = storage::ReadDiskSectors(CACHE_DB_AT >> 9, io->Table, CACHE_DB_BYTES); // the disk's own table
    if (NT_SUCCESS(status)) {
        ULONG realSum = CacheDbSum(io->Table, CACHE_DB_BYTES), generation = 0;
        bool have = false;
        for (ULONG n = 3; n <= 5; n++) {
            if (NT_SUCCESS(CacheDbCopyIo(n, false, &io->Copy)) && CacheDbNewer(io->Copy, realSum, have, generation)) {
                have = true;
                generation = io->Copy.Generation;
                memcpy(io->Table, io->Copy.Table, CACHE_DB_BYTES);
            }
        }
        if (!Write) {
            memcpy(Buffer, io->Table, CACHE_DB_BYTES);
        } else {
            CacheDbMake(io->Copy, Buffer, generation + 1, realSum);
            ULONG kept = 0;
            for (ULONG n = 3; n <= 5; n++)
                kept += NT_SUCCESS(CacheDbCopyIo(n, true, &io->Copy));
            status = kept ? STATUS_SUCCESS : (NTSTATUS)0xC00000A2; // no copy kept: the answer the sector itself gives (STATUS_MEDIA_WRITE_PROTECTED)
        }
    }
    ExFreePool(io);
    return status;
}
#endif

// READ/WRITE: sector-aligned, inside the partition. The stack location is rewritten for the transfer: Read.ByteOffset.QuadPart = absolute LBA, Read.CacheBuffer
// = current buffer address.
static NTSTATUS NTAPI DiskReadWrite(PDEVICE_OBJECT DeviceObject, PIRP Irp) {
    PIO_STACK_LOCATION s = IoGetCurrentIrpStackLocation(Irp);
    PPARTITION_INFORMATION part = &DiskExtension(DeviceObject)->PartitionInformation;
    ULONG len = s->Parameters.Read.Length;
#if H720_PROBE1
    H720NoteQueued(Irp, s->MajorFunction == IRP_MJ_WRITE);
#endif
    LONGLONG offset = s->Parameters.Read.ByteOffset.QuadPart;
    PUCHAR buffer = (PUCHAR)Irp->UserBuffer + s->Parameters.Read.BufferOffset;
    UCHAR kind = DiskKind(DeviceObject);
#if H720_PROBE1
    // Partition0's cache database sector on a FATX disk: served from the kernel's copies (cache_db.h); the sector itself is never written.
    if (kind == IDE_KIND_PARTITION && !part->PartitionNumber && !storage::DiskHasEXFATLayout && !storage::DiskHasForeignLayout && !storage::DiskReformatted &&
        CacheDbIsAccess(offset, len) && !((ULONG)buffer & 1) && !Irp->SegmentArray) {
        NTSTATUS status = CacheDbTransfer(s->MajorFunction == IRP_MJ_WRITE, buffer);
        Irp->IoStatus.Status = status;
        Irp->IoStatus.Information = NT_SUCCESS(status) ? len : 0;
        IofCompleteRequest(Irp, 0);
        return status;
    }
#endif
    // Partition0 on an exFAT disk: the reserved area only.
    bool remap = storage::DiskHasEXFATLayout && kind == IDE_KIND_PARTITION;
    // Writes refused on a foreign disk, and after a format or a partition delete until the next boot (the old partitions' file systems would write into the new
    // layout); the whole-disk device writes the new layout.
    bool foreignWrite = (storage::DiskHasForeignLayout || storage::DiskReformatted) && s->MajorFunction == IRP_MJ_WRITE && kind != IDE_KIND_PHYSICAL;
#if H720_PROBE1
    // The probe kernel refuses every write that is not proven to land in a place that is known right (disk_write_guard.h; a layout this kernel maps differently
    // from the host kernel would put a write on the wrong sectors): the whole-disk and exFAT devices, the partition tables, the config area, and every
    // partition the write level does not cover. The caller gets STATUS_MEDIA_WRITE_PROTECTED at once; the refusals are counted.
    bool write = s->MajorFunction == IRP_MJ_WRITE;
    if (write && kind != IDE_KIND_FOLDER) {
        UCHAR why = foreignWrite ? 2 : WriteDenied(DeviceObject, kind);
        if (!why && !remap && len && !WriteSectorsAllowed(H720Stats.WritesOn, (part->StartingOffset.QuadPart + offset) >> 9, len >> 9, WriteProven, H720Game.GamePart))
            why = 3;
        if (why) {
            RefuseWrite(DiskExtension(DeviceObject)->PartitionInformation.PartitionNumber, (part->StartingOffset.QuadPart + offset) >> 9, why);
            foreignWrite = true;
        }
    }
#endif
    if (kind == IDE_KIND_FOLDER || (remap && offset + len > IDE_RESERVED_LENGTH) || foreignWrite) {
        Irp->IoStatus.Status = kind == IDE_KIND_FOLDER ? STATUS_INVALID_DEVICE_REQUEST
                               : foreignWrite          ? (NTSTATUS)0xC00000A2 // STATUS_MEDIA_WRITE_PROTECTED
                                                       : STATUS_INVALID_PARAMETER;
        Irp->IoStatus.Information = 0;
        NTSTATUS status = Irp->IoStatus.Status;
        IofCompleteRequest(Irp, 0);
        return status;
    }
    if (remap)
        offset += IDE_RESERVED_AT;
    if (((ULONG)buffer & 1) || (len & 0x1FF) || (offset & 0x1FF) || offset < 0 ||
        offset + len > (remap ? (LONGLONG)DiskLengthInSectors << 9 : part->PartitionLength.QuadPart) || Irp->SegmentArray) {
        Irp->IoStatus.Status = STATUS_INVALID_PARAMETER;
        Irp->IoStatus.Information = 0;
        IofCompleteRequest(Irp, 0);
        return STATUS_INVALID_PARAMETER;
    }
    Irp->IoStatus.Information = len;
    if (!len) {
        Irp->IoStatus.Status = STATUS_SUCCESS;
        IofCompleteRequest(Irp, 0);
        return STATUS_SUCCESS;
    }
    s->Parameters.Read.ByteOffset.QuadPart = (part->StartingOffset.QuadPart + offset) >> 9;
    s->Parameters.Read.CacheBuffer = buffer;
    IoMarkIrpPending(Irp);
    StartIdePacket(DeviceObject, Irp);
    return STATUS_PENDING;
}

static void DiskCompleteIrp(PIRP Irp, NTSTATUS Status) {
    XK_MARK(NT_SUCCESS(Status) ? "mark: disk IRP done" : "mark: disk IRP failed");
    Irp->IoStatus.Status = Status;
    if (!NT_SUCCESS(Status))
        Irp->IoStatus.Information = 0;
#if H720_PROBE1
    // #790: the thread that waits for this request, and the thread that has the CPU now (the DPC runs on whatever the disk interrupt interrupted)
    PIO_STACK_LOCATION cs = IoGetCurrentIrpStackLocation(Irp);
    bool timed = cs->MajorFunction == IRP_MJ_READ || cs->MajorFunction == IRP_MJ_WRITE;
    PKTHREAD waiter = (PKTHREAD)Irp->Tail.Overlay.Thread, running = KiPcr.PrcbData.CurrentThread;
    bool woken = timed && waiter && waiter->State == Waiting;
    bool same = woken && H720SameBasePrio(running == KiPcr.PrcbData.IdleThread, running == waiter, core::FloorRealBase(running), core::FloorRealBase(waiter)); // the floor raises a base: the counters see the thread's own
    bool wr = cs->MajorFunction == IRP_MJ_WRITE;
    ULONG done = H720Now(), queued = (ULONG)Irp->Tail.Overlay.DriverContext[4];
    if (timed && H720DpcTick) {
        H720StageAdd(H720Dir(wr).Stage[H720_ST_FINISH], done - H720DpcTick);
        H720DpcTick = 0;
    }
    IofCompleteRequest(Irp, 1 /*IO_DISK_INCREMENT*/);
    if (timed) // the IRP lives on until its APC has run (the thread is only readied by now, at DISPATCH_LEVEL): the slot is found by its address
        H720NoteDone(Irp, wr, woken, same, woken && H720BoostLost(waiter->State != Waiting, waiter->Priority, core::FloorRealBase(waiter), waiter->DisableBoost, 1),
                     done, queued);
#else
    IofCompleteRequest(Irp, 1 /*IO_DISK_INCREMENT*/);
#endif
    StartNextIdePacket();
}

static bool H720ApplyLookAhead();
#if H720_UDMA
static bool H720ApplyUdma();
static bool H720SetUdma(UCHAR Mode, bool *Worked = nullptr);
#endif

// Program the next chunk of the current IRP (DISPATCH_LEVEL).
static void DiskStartTransfer(PIRP Irp) {
    PIO_STACK_LOCATION s = IoGetCurrentIrpStackLocation(Irp);
    ULONG chunk = s->Parameters.Read.Length < IDE_MAX_TRANSFER ? s->Parameters.Read.Length : IDE_MAX_TRANSFER;
    ULONGLONG lba = s->Parameters.Read.ByteOffset.QuadPart;
    ULONG count = chunk >> 9;
    bool read = s->MajorFunction == IRP_MJ_READ;
    // The 28-bit commands address sectors up to 0x0FFFFFFF; a chunk that reaches past it uses the EXT forms.
    bool ext = DiskSupportsLba48 && lba + count > 0x0FFFFFFF;
#if H720_PROBE1
    if (read && ReadsHeld) { // SettleDisk is between its wait and its flush: nothing may start on the bus
        DiskCompleteIrp(Irp, STATUS_IO_DEVICE_ERROR);
        return;
    }
    // The last word before a write reaches the disk: its absolute sectors lie completely in a place the level allows (disk_write_guard.h), whatever the
    // layers above decided, and the console is not going down. Ahead of any register write, so a refusal touches no hardware.
    if (!read) {
        if (WritesHeld || !HostProofDone || !WriteSectorsAllowed(H720Stats.WritesOn, lba, count, WriteProven, H720Game.GamePart)) {
            RefuseWrite(DiskExtension(s->DeviceObject)->PartitionInformation.PartitionNumber, lba, WritesHeld ? 5 : !HostProofDone ? 6 : H720Stats.WritesOn ? 4 : 1);
            DiskCompleteIrp(Irp, (NTSTATUS)0xC00000A2); // STATUS_MEDIA_WRITE_PROTECTED
            return;
        }
        H720Stats.WroteDisk = 1; // the drive may now hold data in its write cache (SettleDisk flushes it)
    }
#endif
#if H720_PROBE1
    H720CheckReset();
    H720NoteChunkStart(Irp, s);
#if H720_UDMA
    { // the status byte: what the controller holds for the hard disk now (before a pending mode change)
        ULONG flags = save_flags_cli();
        H720Stats.CtlUdma = chipset::ReadPci8(0, 9, UDMA_CTL_BYTE_PCI);
        restore_flags(flags);
    }
#endif
#endif
    PIDE_CHANNEL_OBJECT ch = &IdexChannelObject;
    KIRQL old = KfRaiseIrql(ch->InterruptIrql);
    // A disk not ready within 100 ms has timed out, as in the reference (spec/stock/29 §2, §4): the channel is reset and the chunk tried again, up to the
    // retry limit. H720 probe 1c: that includes the drive after the look-ahead command (a SET FEATURES that leaves it busy): nothing is programmed until it
    // is ready again.
    bool ready = WaitForIdeStatus(IDE_STATUS_BSY | IDE_STATUS_DRDY, IDE_STATUS_DRDY, 100000);
#if H720_UDMA
    if (ready && ((int)H720ApplyLookAhead() | (int)H720ApplyUdma()))
#else
    if (ready && H720ApplyLookAhead())
#endif
        ready = WaitForIdeStatus(IDE_STATUS_BSY | IDE_STATUS_DRDY, IDE_STATUS_DRDY, 100000);
    if (!ready) {
        KfLowerIrql(old);
        StartIdeReset(false);
        return;
    }
    if (!ProgramIdeDma(s->Parameters.Read.CacheBuffer, chunk)) {
        KfLowerIrql(old);
        DiskCompleteIrp(Irp, STATUS_IO_DEVICE_ERROR);
        return;
    }
    if (ext) { // each register takes the high byte first, then the low byte
        outb(IDE_DRIVE, 0xE0);
        outb(IDE_COUNT, (UCHAR)(count >> 8)); // 256 sectors = 0x0100 (0 would mean 65536)
        outb(IDE_LBA0, (UCHAR)(lba >> 24));
        outb(IDE_LBA1, (UCHAR)(lba >> 32));
        outb(IDE_LBA2, (UCHAR)(lba >> 40));
        outb(IDE_COUNT, (UCHAR)count);
        outb(IDE_LBA0, (UCHAR)lba);
        outb(IDE_LBA1, (UCHAR)(lba >> 8));
        outb(IDE_LBA2, (UCHAR)(lba >> 16));
        outb(IDE_COMMAND, read ? 0x25 : 0x35); // READ DMA EXT / WRITE DMA EXT
    } else {
        outb(IDE_DRIVE, 0xE0 | ((lba >> 24) & 0x0F));
        outb(IDE_LBA0, (UCHAR)lba);
        outb(IDE_LBA1, (UCHAR)(lba >> 8));
        outb(IDE_LBA2, (UCHAR)(lba >> 16));
        outb(IDE_COUNT, (UCHAR)count); // 0 = 256 sectors
        outb(IDE_COMMAND, read ? 0xC8 : 0xCA); // READ DMA / WRITE DMA
    }
    ch->ExpectingBusMasterInterrupt = TRUE;
    ch->Timeout = 10;
    H720IssueTick = H720Now();
#if H720_PROBE1
    H720StageAdd(H720Dir(!read).Stage[H720_ST_POLL], H720IssueTick - H720PollTick);
#endif
    outb(IDE_BM_COMMAND, read ? 0x09 : 0x01);
    XK_MARK("mark: disk DMA started");
    KfLowerIrql(old);
}

static void NTAPI DiskFinishIo() {
    PIDE_CHANNEL_OBJECT ch = &IdexChannelObject;
    PIRP irp = ch->CurrentIrp;
    if (!irp)
        return;
    PIO_STACK_LOCATION s = IoGetCurrentIrpStackLocation(irp);
    UCHAR bm, ata = IdeCompletionStatus(&bm);
    ULONG nowTick = H720Now();
    bool write = s->MajorFunction == IRP_MJ_WRITE;
    if ((ata & (IDE_STATUS_ERR | IDE_STATUS_DF)) || (bm & 2)) {
        // A failed or timed-out write is sent again whole: the chunk's data is still in the caller's buffer and the same sectors are written, so a command the
        // drive half did before the error (or the channel reset) is simply done over.
        H720Stats.CmdRetries++;
        H720Stats.WriteRetries += write;
        UCHAR dmode = H720Stats.UdmaMode <= 6 ? H720Stats.UdmaMode : 6; // the mode this command ran in (a step-down is applied before the next one)
        H720Stats.DmaErr[dmode]++;
        if (bm & 2) {
            if (bm & 4)
                H720Stats.DmaBmErr[dmode]++;
            else
                H720Stats.DmaTimeout[dmode]++; // the channel's timer reports a timeout as status 2 without the interrupt bit
        }
#if H720_UDMA
        if ((ata & IDE_STATUS_ERR) && (inb(IDE_ERROR) & 0x80)) { // an interface CRC error: the retry below goes out at UDMA 2 once there have been two
            if (H720Stats.IcrcCount < 255)
                H720Stats.IcrcCount++;
            H720Stats.DmaIcrc[dmode]++;
            if (UdmaStepDown(H720Stats.IcrcCount, H720Stats.UdmaMode)) {
                H720Stats.UdmaAsk = 3; // UDMA 2 (mode + 1)
                H720Stats.UdmaStepped = 1;
            }
        }
#endif
        if (ch->IoRetries++ < ch->MaximumIoRetries) {
            DiskStartTransfer(irp);
            return;
        }
        H720Stats.WriteErrors += write;
        DiskCompleteIrp(irp, STATUS_IO_DEVICE_ERROR);
        return;
    }
    ULONG chunk = s->Parameters.Read.Length < IDE_MAX_TRANSFER ? s->Parameters.Read.Length : IDE_MAX_TRANSFER;
    H720Stats.DmaOk[H720Stats.UdmaMode <= 6 ? H720Stats.UdmaMode : 6]++;
    if (write) { // writes have counters of their own: the read counters and histograms stay what the reads did
        ULONG oldBytes = H720Stats.WriteBytesLow;
        H720Stats.WritesOk++;
        H720Stats.WriteBytesLow = oldBytes + chunk;
        H720Stats.WriteBytesHigh += H720Stats.WriteBytesLow < oldBytes;
    } else {   // H720 probe 1b: one command done
        H720_DISK_STATS &st = H720Stats;
        ULONG cmdTicks = H720IrqTick - H720IssueTick, dpcTicks = nowTick - H720IrqTick;
        st.Cmds++;
        ULONG oldBytes = st.BytesLow;
        st.BytesLow = oldBytes + chunk;
        if (st.BytesLow < oldBytes)
            st.BytesHigh++;
        H720AddTicks(st.CmdTicksLow, st.CmdTicksHigh, cmdTicks);
        H720AddTicks(st.DpcTicksLow, st.DpcTicksHigh, dpcTicks);
        if (cmdTicks > st.CmdTicksMax)
            st.CmdTicksMax = cmdTicks;
        if (dpcTicks > st.DpcTicksMax)
            st.DpcTicksMax = dpcTicks;
        st.HistSize[H720SizeBucket(chunk)]++;
        st.HistCmdTime[H720TimeBucket(cmdTicks)]++;
        st.HistDpc[H720DpcBucket(dpcTicks)]++;
    }
#if H720_PROBE1
    {   // #790: the chunk's disk time and the interrupt-to-DPC time, for reads and writes alike
        H720_DIR_TIMES &d = H720Dir(write);
        H720StageAdd(d.Stage[H720_ST_DISK], H720IrqTick - H720IssueTick);
        H720StageAdd(d.Stage[H720_ST_IRQDPC], nowTick - H720IrqTick);
        H720DpcTick = nowTick;
    }
#endif
    s->Parameters.Read.Length -= chunk;
    if (s->Parameters.Read.Length) {
        s->Parameters.Read.CacheBuffer = (PUCHAR)s->Parameters.Read.CacheBuffer + chunk;
        s->Parameters.Read.ByteOffset.QuadPart += chunk >> 9;
        ch->IoRetries = 0;
        DiskStartTransfer(irp);
        return;
    }
    DiskCompleteIrp(irp, STATUS_SUCCESS);
}

// A chunk that did not interrupt within its time (upstream 4ad1527b): the channel is reset, and the chunk tried again once the devices are back.
static void NTAPI DiskTimeout() {
    UCHAR dmode = H720Stats.UdmaMode <= 6 ? H720Stats.UdmaMode : 6;
    H720Stats.CmdRetries++;
    H720Stats.DmaErr[dmode]++;
    H720Stats.DmaTimeout[dmode]++;
    StartIdeReset(false);
}

static void DiskPassThrough(PIRP Irp);

#if H720_PROBE1
// FLUSH CACHE for the file system's ordering points (hddfs.h HDDFSBarrier), run when its request's turn comes in the channel's queue, as a read or a write is:
// the drive is idle then and nothing else starts. Polled with the interrupt masked at the drive (nIEN), at most 100 ms for the drive to be ready and 4 s for the
// flush; an error or a time-out completes the request as failed (the file system passes it to its caller). The drive's cache is empty after a good flush.
static void DiskDoFlush(PIRP Irp) {
    PIDE_CHANNEL_OBJECT ch = &IdexChannelObject;
    ULONG t0 = H720Now();
    NTSTATUS status = STATUS_SUCCESS;
    KIRQL old = KfRaiseIrql(ch->InterruptIrql);
    outb(IDE_DRIVE, 0xE0);
    if (!WaitForIdeStatus(IDE_STATUS_BSY | IDE_STATUS_DRDY, IDE_STATUS_DRDY, 100000)) {
        status = STATUS_IO_DEVICE_ERROR;
    } else {
        outb(IDE_CONTROL, 2);
        outb(IDE_COMMAND, 0xE7); // FLUSH CACHE
        KeStallExecutionProcessor(1);
        if (!WaitForIdeStatus(IDE_STATUS_BSY, 0, 4000000) || (inb(IDE_ALT_STATUS) & (IDE_STATUS_ERR | IDE_STATUS_DF)))
            status = STATUS_IO_DEVICE_ERROR;
        inb(IDE_STATUS);
        outb(IDE_CONTROL, 0);
    }
    KfLowerIrql(old);
    ULONG ticks = H720Now() - t0;
    if (NT_SUCCESS(status)) {
        H720Stats.WroteDisk = 0;
        H720Game.Flushes++;
    } else {
        H720Game.FlushErrors++;
    }
    if (ticks > H720Game.FlushTicksMax)
        H720Game.FlushTicksMax = ticks;
    DiskCompleteIrp(Irp, status);
}
#endif

static void NTAPI DiskStartIo(PDEVICE_OBJECT, PIRP Irp) {
#if H720_PROBE1
    if (IoGetCurrentIrpStackLocation(Irp)->MajorFunction == IRP_MJ_FLUSH_BUFFERS)
        return DiskDoFlush(Irp);
#endif
    if (IoGetCurrentIrpStackLocation(Irp)->MajorFunction == IRP_MJ_DEVICE_CONTROL)
        return DiskPassThrough(Irp);
    IdexChannelObject.FinishIoRoutine = DiskFinishIo;
    IdexChannelObject.TimeoutExpiredRoutine = DiskTimeout;
    DiskStartTransfer(Irp);
}

static NTSTATUS CompleteIrpWith(PIRP Irp, NTSTATUS Status, ULONG Information) {
    Irp->IoStatus.Status = Status;
    Irp->IoStatus.Information = Information;
    IofCompleteRequest(Irp, 0);
    return Status;
}

#if H720_PROBE1
// The probe kernel passes only commands that read or report (IDENTIFY, SMART read and status, check power mode, the sector reads and verifies), and the one
// SET FEATURES a title may send: the UDMA mode, 0 to 6, which IDENTIFY word 88 lists (disk_udma.h). No other SET FEATURES value passes.
static bool PassThroughReads(const ATA_PASS_THROUGH &Block) {
    UCHAR c = Block.IdeReg.bCommandReg, feature = Block.IdeReg.bFeaturesReg;
#if H720_UDMA
    if (c == 0xEF)
        return feature == 0x03 && !Block.IdeReg.bHostSendsData && H720Stats.IdentifyValid && UdmaCountAllowed(Block.IdeReg.bSectorCountReg, H720Stats.Id88);
#endif
    bool reads = c == 0xEC || c == 0xA1 || c == 0xE5 || c == 0x20 || c == 0x21 || c == 0x24 || c == 0xC8 || c == 0x25 || c == 0x40 || c == 0x41 || c == 0x42 ||
                 (c == 0xB0 && (feature == 0xD0 || feature == 0xD1 || feature == 0xDA));
    return reads && !Block.IdeReg.bHostSendsData;
}
#endif

static NTSTATUS NTAPI DiskDeviceControl(PDEVICE_OBJECT DeviceObject, PIRP Irp) {
    PIO_STACK_LOCATION s = IoGetCurrentIrpStackLocation(Irp);
    ULONG outLen = s->Parameters.DeviceIoControl.OutputBufferLength;
    switch (s->Parameters.DeviceIoControl.IoControlCode) {
    case IOCTL_DISK_GET_DRIVE_GEOMETRY: {
        if (outLen < sizeof(DISK_GEOMETRY))
            return CompleteIrpWith(Irp, STATUS_BUFFER_TOO_SMALL_IO, 0);
        auto g = (PDISK_GEOMETRY)Irp->UserBuffer;
        g->Cylinders.QuadPart = DiskLengthInSectors;
        g->MediaType = 12; // FixedMedia
        g->TracksPerCylinder = 1;
        g->SectorsPerTrack = 1;
        g->BytesPerSector = 512;
        return CompleteIrpWith(Irp, STATUS_SUCCESS, sizeof(DISK_GEOMETRY));
    }
    case IOCTL_DISK_GET_PARTITION_INFO:
        if (outLen < sizeof(PARTITION_INFORMATION))
            return CompleteIrpWith(Irp, STATUS_BUFFER_TOO_SMALL_IO, 0);
        *(PPARTITION_INFORMATION)Irp->UserBuffer = DiskExtension(DeviceObject)->PartitionInformation;
        return CompleteIrpWith(Irp, STATUS_SUCCESS, sizeof(PARTITION_INFORMATION));
    case IOCTL_DISK_VERIFY: {
        struct VERIFY_INFORMATION {
            LARGE_INTEGER StartingOffset;
            ULONG Length;
        };
        if (s->Parameters.DeviceIoControl.InputBufferLength < sizeof(VERIFY_INFORMATION))
            return CompleteIrpWith(Irp, STATUS_INFO_LENGTH_MISMATCH, 0);
        auto v = (VERIFY_INFORMATION *)s->Parameters.DeviceIoControl.InputBuffer;
        PPARTITION_INFORMATION p = &DiskExtension(DeviceObject)->PartitionInformation;
        bool inside = v->StartingOffset.QuadPart >= 0 && v->StartingOffset.QuadPart + v->Length <= p->PartitionLength.QuadPart;
        return CompleteIrpWith(Irp, inside ? STATUS_SUCCESS : STATUS_INVALID_PARAMETER, 0);
    }
    case IOCTL_IDE_PASS_THROUGH: {
#if H720_PROBE1
        {   // the probe kernel passes only commands that read or report (IDENTIFY, SMART read and status, check power mode, the sector reads and verifies)
            if (!Irp->UserBuffer || outLen < sizeof(ATA_PASS_THROUGH) || s->Parameters.DeviceIoControl.InputBufferLength < sizeof(ATA_PASS_THROUGH))
                return CompleteIrpWith(Irp, STATUS_INVALID_PARAMETER, 0);
            ATA_PASS_THROUGH once = *(const ATA_PASS_THROUGH *)Irp->UserBuffer; // read once: this copy is the one checked (DiskPassThrough runs a copy again)
            if (!PassThroughReads(once))
                return CompleteIrpWith(Irp, (NTSTATUS)0xC00000A2, 0); // STATUS_MEDIA_WRITE_PROTECTED
        }
#endif
        // The buffer is used in place: input and output must be the same ATA_PASS_THROUGH (16 bytes or more).
        if (Irp->UserBuffer != s->Parameters.DeviceIoControl.InputBuffer || outLen < sizeof(ATA_PASS_THROUGH) ||
            s->Parameters.DeviceIoControl.InputBufferLength < sizeof(ATA_PASS_THROUGH))
            return CompleteIrpWith(Irp, STATUS_INVALID_PARAMETER, 0);
        IoMarkIrpPending(Irp);
        IdexChannelObject.StartPacketRoutine(DeviceObject, Irp);
        return STATUS_PENDING;
    }
    default:
        return CompleteIrpWith(Irp, STATUS_INVALID_DEVICE_REQUEST, 0);
    }
}

// IDE pass-through (spec/stock/04 §5): the task file is written as given (the drive select is ours), PIO data follows in the direction HostSendsData says, and
// the returned registers are copied back. The command itself may fail (status ERR): the IRP still succeeds. Ours polls at the channel IRQL, up to 10 s like the
// reference timeout.
static NTSTATUS DiskExecutePassThrough(ATA_PASS_THROUGH *p) {
    PIDE_CHANNEL_OBJECT ch = &IdexChannelObject;
    KIRQL old = KfRaiseIrql(ch->InterruptIrql);
    NTSTATUS status = STATUS_SUCCESS;
    outb(IDE_DRIVE, 0xA0);
    if (!WaitForIdeStatus(IDE_STATUS_BSY, 0, 1000000)) {
        status = STATUS_IO_TIMEOUT; // the request's caller resets the channel (DiskPassThrough)
    } else {
        outb(IDE_FEATURES, p->IdeReg.bFeaturesReg);
        outb(IDE_COUNT, p->IdeReg.bSectorCountReg);
        outb(IDE_LBA0, p->IdeReg.bSectorNumberReg);
        outb(IDE_LBA1, p->IdeReg.bCylLowReg);
        outb(IDE_LBA2, p->IdeReg.bCylHighReg);
        outb(IDE_COMMAND, p->IdeReg.bCommandReg);
        KeStallExecutionProcessor(1);
        auto data = (PUCHAR)p->DataBuffer;
        ULONG size = p->DataBufferSize;
        if (size && p->IdeReg.bHostSendsData) {
            if (WaitForIdeStatus(IDE_STATUS_BSY | IDE_STATUS_DRQ, IDE_STATUS_DRQ, 10000000)) {
                for (ULONG i = 0; i + 1 < size; i += 2)
                    outw(IDE_DATA, (USHORT)(data[i] | data[i + 1] << 8));
                if (size & 1)
                    outb(IDE_DATA, data[size - 1]);
            }
        } else if (size && WaitForIdeStatus(IDE_STATUS_BSY, 0, 10000000) && (inb(IDE_ALT_STATUS) & IDE_STATUS_DRQ)) {
            for (ULONG i = 0; i + 1 < size; i += 2) {
                USHORT w = inw(IDE_DATA);
                data[i] = (UCHAR)w, data[i + 1] = (UCHAR)(w >> 8);
            }
            if (size & 1)
                data[size - 1] = inb(IDE_DATA);
        }
        WaitForIdeStatus(IDE_STATUS_BSY, 0, 10000000);
        p->IdeReg.bCommandReg = inb(IDE_STATUS); // the returned status
        p->IdeReg.bFeaturesReg = inb(IDE_ERROR);
        p->IdeReg.bSectorCountReg = inb(IDE_COUNT);
        p->IdeReg.bSectorNumberReg = inb(IDE_LBA0);
        p->IdeReg.bCylLowReg = inb(IDE_LBA1);
        p->IdeReg.bCylHighReg = inb(IDE_LBA2);
    }
    KfLowerIrql(old);
    return status;
}

static void DiskPassThrough(PIRP Irp) {
    Irp->IoStatus.Information = IoGetCurrentIrpStackLocation(Irp)->Parameters.DeviceIoControl.OutputBufferLength;
#if H720_PROBE1
    // The caller's 16-byte block is read once, when the command starts: the copy is checked again (the caller may have changed the block since the dispatch
    // check) and it is what runs; the registers the drive returned are copied back.
    auto user = (ATA_PASS_THROUGH *)Irp->UserBuffer;
    ATA_PASS_THROUGH once = *user;
    if (PassThroughReads(once)) {
#if H720_UDMA
        if (once.IdeReg.bCommandReg == 0xEF) { // the UDMA mode: the driver sends it and notes the mode in use; the registers come back as a plain command's
            KIRQL old = KfRaiseIrql(IdexChannelObject.InterruptIrql);
            bool ok = false; // the answer is what the drive did, not that a command went out
            H720SetUdma(once.IdeReg.bSectorCountReg & 7, &ok);
            KfLowerIrql(old);
            once.IdeReg.bCommandReg = ok ? 0x50 : 0x51; // DRDY | DSC, or with ERR
            once.IdeReg.bFeaturesReg = ok ? 0 : 4;      // ABRT
            Irp->IoStatus.Status = STATUS_SUCCESS;
        } else
#endif
        {
            NTSTATUS status = DiskExecutePassThrough(&once);
            if (status == STATUS_IO_TIMEOUT)
                return StartIdeReset(false);
            Irp->IoStatus.Status = status;
        }
        user->IdeReg = once.IdeReg;
    } else {
        Irp->IoStatus.Status = (NTSTATUS)0xC00000A2; // STATUS_MEDIA_WRITE_PROTECTED
    }
#else
    NTSTATUS status = DiskExecutePassThrough((ATA_PASS_THROUGH *)Irp->UserBuffer);
    if (status == STATUS_IO_TIMEOUT)
        return StartIdeReset(false);
    Irp->IoStatus.Status = status;
#endif
    IofCompleteRequest(Irp, 1);
    StartNextIdePacket();
}

#if H720_PROBE1
// Idle-only ATA SMART READ DATA (0xB0/0xD0) for thermal fan control. Never contends with an active DMA/PIO IRP or stalls >50 ms.
// Returns: 1 = ok (*OutTempC valid), 2 = SMART unsupported/disabled, 3 = drive error/timeout/no temp attr, 4 = channel busy.
UCHAR ReadSmartTempIfIdle(UCHAR *OutTempC) {
    if (!H720Stats.IdentifyValid || !(H720Stats.Id82 & 1) || !(H720Stats.Id85 & 1))
        return 2;
    PIDE_CHANNEL_OBJECT ch = &IdexChannelObject;
    if (ReadsHeld || WritesHeld || ch->CurrentIrp || ch->ExpectingBusMasterInterrupt || ch->StartPacketBusy || ch->DeviceQueue.Busy)
        return 4;
    KIRQL old = KfRaiseIrql(ch->InterruptIrql);
    if (ch->CurrentIrp || ch->ExpectingBusMasterInterrupt || (inb(IDE_ALT_STATUS) & IDE_STATUS_BSY)) {
        KfLowerIrql(old);
        return 4;
    }
    outb(IDE_CONTROL, 2); // nIEN: polled PIO
    outb(IDE_DRIVE, 0xA0);
    outb(IDE_FEATURES, 0xD0); // SMART READ DATA
    outb(IDE_COUNT, 0);
    outb(IDE_LBA0, 0);
    outb(IDE_LBA1, 0x4F);
    outb(IDE_LBA2, 0xC2);
    outb(IDE_COMMAND, 0xB0);
    KeStallExecutionProcessor(1);
    bool ready = WaitForIdeStatus(IDE_STATUS_BSY, 0, 50000);
    UCHAR st = inb(IDE_ALT_STATUS);
    if (!ready || (st & (IDE_STATUS_BSY | IDE_STATUS_ERR | IDE_STATUS_DF)) || !(st & IDE_STATUS_DRQ)) {
        inb(IDE_STATUS);
        outb(IDE_CONTROL, 0);
        KfLowerIrql(old);
        return 3;
    }
    static UCHAR SmartBuf[512];
    for (ULONG i = 0; i < 256; i++) {
        USHORT w = inw(IDE_DATA);
        SmartBuf[2 * i] = (UCHAR)w;
        SmartBuf[2 * i + 1] = (UCHAR)(w >> 8);
    }
    inb(IDE_STATUS);
    outb(IDE_CONTROL, 0);
    KfLowerIrql(old);
    UCHAR t = chipset::SmartParseTempC(SmartBuf);
    if (!t)
        return 3;
    if (OutTempC)
        *OutTempC = t;
    return 1;
}
#endif

static NTSTATUS NTAPI DiskFlush(PDEVICE_OBJECT DeviceObject, PIRP Irp) {
#if H720_PROBE1
    // Through the request queue (DiskDoFlush), behind the commands already queued: never skipped because the channel is busy, and the error goes up.
    IoMarkIrpPending(Irp);
    StartIdePacket(DeviceObject, Irp);
    return STATUS_PENDING;
#else
    // The drive's write cache is flushed with FLUSH CACHE; the command is short, so it is polled.
    KIRQL old = KeRaiseIrqlToDpcLevel();
    NTSTATUS status = STATUS_SUCCESS;
    if (!IdexChannelObject.CurrentIrp) {
        KIRQL o2 = KfRaiseIrql(IdexChannelObject.InterruptIrql);
        outb(IDE_DRIVE, 0xE0);
        outb(IDE_COMMAND, 0xE7);
        if (!WaitForIdeStatus(IDE_STATUS_BSY, 0, 2000000) || (inb(IDE_ALT_STATUS) & IDE_STATUS_ERR))
            status = STATUS_IO_DEVICE_ERROR;
        KfLowerIrql(o2);
    }
    KfLowerIrql(old);
    return CompleteIrpWith(Irp, status, 0);
#endif
}

// Before the console restarts the kernel (a quick reboot), resets or powers off. A write command in flight is let finish, as a quick reboot lets a read: the
// restarted kernel hands the title's buffers out again, and a write still taking its data from them would put whatever it finds there on the disk. No write
// command starts after this (a multi-chunk request ends with an error). Flush: the drive's write cache is written out if something was written since the
// last flush (a power loss would drop it). Every wait is bounded: this also runs from a fatal error, at any IRQL.
void SettleDisk(bool Flush) {
    PIDE_CHANNEL_OBJECT ch = &IdexChannelObject;
    diagnostics::BootStep(diagnostics::STEP_SETTLE);
#if H720_PROBE1
    WritesHeld = true;
    ReadsHeld = true; // until the end: a read that started after the wait would leave the drive busy, and the flush would be skipped
#endif
    for (ULONG i = 0; i < 3000 && *(volatile BOOLEAN *)&ch->ExpectingBusMasterInterrupt && !(inb(IDE_BM_STATUS) & 4); i++)
        KeStallExecutionProcessor(100); // up to 300 ms for a command of at most 128 KB
    if (*(volatile BOOLEAN *)&ch->ExpectingBusMasterInterrupt && !(inb(IDE_BM_STATUS) & 4)) {
        diagnostics::BootStep(diagnostics::STEP_SETTLE_TIMEOUT);
        outb(IDE_BM_COMMAND, 0); // a timeout: stop the bus master, so the transfer cannot go on into memory the restarted kernel hands out
    }
    WaitForIdeStatus(IDE_STATUS_BSY, 0, 300000);
    if (Flush && H720Stats.WroteDisk) {
        outb(IDE_CONTROL, 2); // nIEN: nobody mistakes the drive's interrupt for the end of a transfer
        outb(IDE_DRIVE, 0xE0);
        outb(IDE_COMMAND, 0xE7); // FLUSH CACHE
        KeStallExecutionProcessor(1);
        if (WaitForIdeStatus(IDE_STATUS_BSY, 0, 2000000) && !(inb(IDE_ALT_STATUS) & IDE_STATUS_ERR))
            H720Stats.WroteDisk = 0;
        inb(IDE_STATUS);
        outb(IDE_CONTROL, 0);
    }
#if H720_PROBE1
    ReadsHeld = false;
#endif
}

// A title is being loaded from Path (null: none, or the load failed): the one partition level 2 may write besides X, Y and Z is the partition of that path,
// "\Device\Harddisk0\PartitionN\...", and no other (disk_write_guard.h). A disc, the network, a dashboard on C: and any other path leave it 0. Only the kernel calls
// this, at every launch: the first start from the hand-over, a quick restart, a title that starts another. The PC can lower the level, not name a partition.
#if H720_PROBE1
void SetGamePartition(const char *Path) {
    ULONG n = Path ? WriteGamePartitionOfPath(Path) : 0;
    H720Game.GamePart = (UCHAR)n;
    if (Path) {
        H720Game.Launches++;
        H720Game.LastPath = (UCHAR)(n ? n : Path[0] ? 0xFF : 0);
    }
}
#endif

void ProveWritePartition(ULONG Number, ULONGLONG Start, ULONGLONG Length) {
    if (Number < 1 || Number >= WRITE_PARTITIONS || Number == 2 || !Length || Start < WRITE_CACHE_FIRST || WriteTouchesC(Start, Length) ||
        Start >= titles::HOST_LBA48_LIMIT || Length >= titles::HOST_LBA48_LIMIT || Length > titles::HOST_LBA48_LIMIT - Start)
        return;
    WriteProven[Number] = {Start, Length};
    H720Stats.ProvenMask |= 1u << Number;
}

#if H720_PROBE1
// The layout was just read (storage::DetectDiskLayout, under its lock, before any partition device is used): compare the host's partitions with it while the
// boot-only code is there. When it is not (a quick restart, which keeps the proof of the cold start, or a late first layout read) nothing is compared. Either
// way writes may start now: what is not proven stays read-only.
void HostProofAfterLayout() {
    // A cold start (the boot pages are there) decides its level from host adoption; a quick restart keeps the level it had (#908, #922).
    if (memory::BootPagesPresent()) {
        UCHAR why;
        ULONG level = WriteStartLevel(H720_START_LEVEL2, H720HostProof.Run, H720Stats.ProvenMask, &why);
        H720HostProof.Level2 = why;
        if (level > H720Stats.WritesOn)
            H720Stats.WritesOn = (UCHAR)level;
    }
    HostProofDone = true;
}
#endif

DRIVER_OBJECT DiskDriverObject = {
    DiskStartIo,
    nullptr,
    nullptr,
    {DiskCreateClose, DiskCreateClose, DiskReadWrite, DiskReadWrite, IoInvalidDeviceRequest, IoInvalidDeviceRequest, DiskFlush, IoInvalidDeviceRequest,
     IoInvalidDeviceRequest, IoInvalidDeviceRequest, DiskDeviceControl, IoInvalidDeviceRequest, IoInvalidDeviceRequest, IoInvalidDeviceRequest}};

// --- Partition devices

NTSTATUS CreateDiskDevice(ULONG Number, LONGLONG Start, LONGLONG Length, PDEVICE_OBJECT *Out, UCHAR Kind) {
    PDEVICE_OBJECT dev;
    NTSTATUS status = IoCreateDevice(&DiskDriverObject, sizeof(IDE_DISK_DEVICE), nullptr, FILE_DEVICE_DISK, FALSE, &dev);
    if (!NT_SUCCESS(status))
        return status;
    dev->Flags |= 0x44;
    dev->AlignmentRequirement = 1;
    dev->SectorSize = 512;
    PIDE_DISK_EXTENSION ext = DiskExtension(dev);
    ext->DeviceObject = dev;
    ext->PartitionInformation.StartingOffset.QuadPart = Start;
    ext->PartitionInformation.PartitionLength.QuadPart = Length;
    ext->PartitionInformation.HiddenSectors = (ULONG)(Start >> 9);
    ext->PartitionInformation.PartitionNumber = Number;
    ((IDE_DISK_DEVICE *)ext)->Kind = Kind;
    if (Number == 0)
        dev->Flags |= DO_RAW_MOUNT_ONLY; // the whole disk never carries a file system
    dev->Flags &= ~DO_DEVICE_INITIALIZING;
    *Out = dev;
    return STATUS_SUCCESS;
}

// The folder partitions of an exFAT disk report the retail places and sizes (F: after E:, the whole volume), so partition queries look as on a retail disk
// (spec §6 of the storage spec).
static void DiskFolderGeometry(ULONG Number, LONGLONG *Start, LONGLONG *Length) {
    static const ULONG starts[] = {0, 0x55F400, 0x465400, 0x400, 0x177400, 0x2EE400, 0xEE8AB0};
    *Start = (LONGLONG)starts[Number] << 9;
    switch (Number) {
    case 1: *Length = 0x1312D6000LL; break;
    case 2: *Length = 0x1F400000; break;
    case 3: case 4: case 5: *Length = 0x2EE00000; break;
    default: *Length = DiskExtension(storage::EXFATVolumeDevice)->PartitionInformation.PartitionLength.QuadPart;
    }
}

// Partition N of an exFAT disk is a folder of the volume: its name, or nullptr for any other device.
PCSZ FolderOfPartition(PDEVICE_OBJECT Device) {
    if (Device->DriverObject != &DiskDriverObject || DiskKind(Device) != IDE_KIND_FOLDER)
        return nullptr;
    return DiskFolders[DiskExtension(Device)->PartitionInformation.PartitionNumber];
}

static NTSTATUS DiskCreatePartitionDevice(ULONG Number) {
    PDEVICE_OBJECT dev;
    if (storage::DiskHasEXFATLayout) {
        if (Number < 1 || Number > 6)
            return STATUS_OBJECT_NAME_NOT_FOUND;
        LONGLONG start, length;
        DiskFolderGeometry(Number, &start, &length);
        NTSTATUS status = CreateDiskDevice(Number, start, length, &dev, IDE_KIND_FOLDER);
        if (!NT_SUCCESS(status))
            return status;
        PDEVICE_OBJECT expected = nullptr;
        if (!__atomic_compare_exchange_n(&DiskPartitionTable[Number], &expected, dev, false, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST))
            IoDeleteDevice(dev);
        return STATUS_SUCCESS;
    }
    if (Number < 1 || Number > 14 || !storage::DiskPartitions[Number].Length)
        return STATUS_OBJECT_NAME_NOT_FOUND;
    const IDE_PARTITION &p = storage::DiskPartitions[Number];
    NTSTATUS status = CreateDiskDevice(Number, (LONGLONG)(p.Start << 9), (LONGLONG)(p.Length << 9), &dev);
    if (!NT_SUCCESS(status))
        return status;
    PDEVICE_OBJECT expected = nullptr;
    if (__atomic_compare_exchange_n(&DiskPartitionTable[Number], &expected, dev, false, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST))
        return STATUS_SUCCESS;
    IoDeleteDevice(dev); // somebody else created it first
    return STATUS_SUCCESS;
}

// \Device\Harddisk0 parses "PartitionN[\rest]" and hands the rest to the partition device.
static NTSTATUS NTAPI DiskParseDirectory(PVOID ParseObject, POBJECT_TYPE ObjectType, ULONG Attributes, POBJECT_STRING CompleteName,
                                         POBJECT_STRING RemainingName, PVOID Context, PVOID *Object) {
    *Object = nullptr;
    if (!RemainingName->Length)
        return STATUS_ACCESS_DENIED;
    const char *p = RemainingName->Buffer, *end = p + RemainingName->Length;
    if (*p != '\\')
        return STATUS_OBJECT_NAME_INVALID;
    const char *element = ++p;
    while (p < end && *p != '\\')
        p++;
    OBJECT_STRING rest = {(USHORT)(end - p), (USHORT)(end - p), (PCHAR)p};
    ULONG len = (ULONG)(p - element), number = 0;
    bool ok = len > 9 && strncasecmp(element, "partition", 9) == 0;
    for (ULONG i = 9; ok && i < len; i++) {
        ok = isdigit(element[i]);
        number = number * 10 + (element[i] - '0');
    }
    if (!ok || number >= IDE_MAX_PARTITIONS)
        return rest.Length ? STATUS_OBJECT_PATH_NOT_FOUND : STATUS_OBJECT_NAME_NOT_FOUND;
    storage::DetectDiskLayout();
    while (!DiskPartitionTable[number]) {
        NTSTATUS status = DiskCreatePartitionDevice(number);
        if (status == STATUS_OBJECT_NAME_NOT_FOUND)
            return rest.Length ? STATUS_OBJECT_PATH_NOT_FOUND : STATUS_OBJECT_NAME_NOT_FOUND;
        if (!NT_SUCCESS(status))
            return status;
    }
    return io::ParseDevice(DiskPartitionTable[number], ObjectType, Attributes, CompleteName, &rest, Context, Object);
}

static OBJECT_TYPE DiskDirectoryObjectType = {ExAllocatePoolWithTag, ExFreePool, nullptr, nullptr, DiskParseDirectory, nullptr, 'xedI'};

// --- Initialisation (PIO commands, polled)

volatile UCHAR DiskLastStatus; // diagnostics: the disk's status register when its start-up wait ended

static bool DiskCommand(UCHAR command, UCHAR features, UCHAR count) {
    outb(IDE_DRIVE, 0xE0);
    if (!WaitForIdeStatus(IDE_STATUS_BSY | IDE_STATUS_DRQ, 0, 1000000)) // idle: not busy and no data request (a command half done has DRQ set)
        return false;
    outb(IDE_FEATURES, features);
    outb(IDE_COUNT, count);
    outb(IDE_COMMAND, command);
    KeStallExecutionProcessor(1);
    return WaitForIdeStatus(IDE_STATUS_BSY, 0, 5000000) && !(inb(IDE_ALT_STATUS) & IDE_STATUS_ERR);
}

// H720 probe 1b: bring the drive's look-ahead in line with the switch (H720Stats.LookAheadOn), once per change. The caller is at the channel's IRQL and the
// channel is idle. The drive's interrupt is held off (nIEN) and acknowledged, so nobody mistakes it for the end of a DMA command. A drive that does not
// report look-ahead is never sent the command.
static UCHAR H720LookAheadAsked = 0xFF;

// True when a command was sent: the caller then waits for the drive to be ready again before it programs anything. The state says whether the command
// finished without an error (+0x80: it did not).
static bool H720ApplyLookAhead() {
    H720_DISK_STATS &st = H720Stats;
    UCHAR want = st.LookAheadOn != 0, state = st.LookAheadState & 0x7F;
    if (want == H720LookAheadAsked || !st.IdentifyValid || state < 2)
        return false;
    H720LookAheadAsked = want;
    bool on = state == 3 || state == 4;
    if (on == (want != 0))
        return false;
    outb(IDE_CONTROL, 2); // nIEN
    bool ok = DiskCommand(0xEF, want ? 0xAA : 0x55, 0);
    inb(IDE_STATUS);
    outb(IDE_CONTROL, 0);
    st.LookAheadState = (want ? 4 : 5) | (ok ? 0 : 0x80);
    return true;
}

#if H720_UDMA
// The controller's UDMA timing byte for the hard disk (disk_udma.h): written, then read back into the status byte; true when it reads back as written. Each
// access goes through HalReadWritePCISpace, which does its own cli around the index and data port pair (and ends with sti, so no outer cli would hold): the
// two accesses are each atomic, the write and the read-back are not, and nothing else writes this byte. The caller is at the channel's IRQL, the channel idle.
static bool H720SetController(UCHAR Byte) {
    UCHAR over = H720Stats.CtlOverride; // probe 15e: the PC's byte replaces the table's; a read-back that differs is counted only (no recovery while it is set)
    if (over)
        Byte = over;
    chipset::WritePci8(0, 9, UDMA_CTL_BYTE_PCI, Byte);
    UCHAR back = chipset::ReadPci8(0, 9, UDMA_CTL_BYTE_PCI);
    H720Stats.CtlUdma = back;
    if (over) {
        H720Stats.CtlMismatch += back != Byte;
        return true;
    }
    return back == Byte;
}

// The drive's UDMA mode (N = 0 to 6, only one IDENTIFY word 88 lists): SET FEATURES transfer mode, with the interrupt held off as for the look-ahead. The caller
// is at the channel's IRQL and the channel is idle. True when a command was sent (the caller then waits for the drive to be ready again); *Worked, when given, says
// whether the drive accepted it (the mode in UdmaMode is then the one in use).
// UdmaChangeMode (disk_udma.h) sets the drive and then the controller: this is the driver's side of it.
struct H720_UDMA_ENV {
    bool Listed(UCHAR Mode) { return H720Stats.IdentifyValid && UdmaCountAllowed(0x40 | Mode, H720Stats.Id88); }
    bool Send(UCHAR Mode) {
        outb(IDE_CONTROL, 2); // nIEN
        bool ok = DiskCommand(0xEF, 0x03, 0x40 | Mode);
        inb(IDE_STATUS);
        outb(IDE_CONTROL, 0);
        return ok;
    }
    void Accepted(UCHAR Mode) { H720Stats.UdmaMode = Mode; }
    void Refused() { H720Game.UdmaFail += H720Game.UdmaFail < 255; }
    UCHAR Current() { return H720Stats.UdmaMode; }
    bool SetController(UCHAR Byte) { return H720SetController(Byte); }
    void Mismatch() { H720Stats.CtlMismatch++; }
};

static bool H720SetUdma(UCHAR Mode, bool *Worked) {
    H720_UDMA_ENV env;
    return UdmaChangeMode(env, Mode, Worked);
}

// The byte the PC pokes (UdmaAsk), or the step-down after interface CRC errors, or the mode sent again after a restart or a channel reset: sent before the next
// disk command. The ask stays until the drive accepted the mode, at most three tries (UdmaFail counts the failures); a request nothing can send is dropped.
static bool H720ApplyUdma() {
    static UCHAR tries;
    UCHAR ask = H720Stats.UdmaAsk;
    if (ask < 1 || ask > 7) {
        H720Stats.UdmaAsk = 0;
        return false;
    }
    bool worked = false, sent = H720SetUdma(ask - 1, &worked);
    if (worked || !sent || ++tries >= 3) {
        tries = 0;
        __sync_bool_compare_and_swap(&H720Stats.UdmaAsk, ask, 0); // a poke that came in meanwhile stays
    }
    return sent;
}
#endif

// After a channel reset: the drive is back to its power-on look-ahead (what IDENTIFY word 85 said at the cold boot), whatever the state says we did, so the
// next command applies the switch again (and the UDMA mode we last set).
void H720LookAheadAfterReset() {
    H720_DISK_STATS &st = H720Stats;
#if H720_UDMA
    st.UdmaAsk = UdmaAskAfterReset(st.UdmaMode); // always, mode 2 too: the drive's default after a reset is not necessarily UDMA 2
    H720SetController(UDMA_CTL_SAFE); // the drive's mode is not known until that command has run: the controller is never faster than UDMA 2 meanwhile
#endif
    if (!st.IdentifyValid || (st.LookAheadState & 0x7F) < 2)
        return;
    st.LookAheadState = (st.Id85 & 0x40) ? 3 : 2;
    H720LookAheadAsked = 0xFF;
}

// The string's length: its buffer without the trailing spaces IDENTIFY pads it with.
static void SetIdentifyStringLength(STRING *s) {
    ULONG n = s->MaximumLength;
    while (n && s->Buffer[n - 1] == ' ')
        n--;
    s->Length = (USHORT)n;
}

static void CopyIdentifyString(const USHORT *words, ULONG count, char *out, STRING *s) {
    for (ULONG i = 0; i < count; i++) {
        out[2 * i] = (char)(words[i] >> 8);
        out[2 * i + 1] = (char)words[i];
    }
    SetIdentifyStringLength(s);
}

// End of disk init (cold boot, retail units): count the power cycle in the refurb record (on the disk, so it runs on a system thread: the title launcher calls
// it). Boot-only code (.xkb).
#pragma code_seg(".xkb")
void CountDiskPowerCycle() {
    if (titles::ConsoleGameRegion & 0x80000000)
        return;
    // Only on a disk known to be ours: exFAT (the record goes to the reserved-area copy), or FATX with a FATX volume on C: or E:. A disk taken for FATX by
    // mistake (its layout could not be read) keeps sector 3 untouched.
    storage::DetectDiskLayout();
    if (storage::DiskHasForeignLayout)
        return;
    if (!storage::DiskHasEXFATLayout) {
        auto sector = (PUCHAR)ExAllocatePoolWithTag(512, 'cpLI');
        bool foundFATX = false;
        for (ULONG n = 1; sector && n <= 2 && !foundFATX; n++) {
            foundFATX = storage::DiskPartitions[n].Length && NT_SUCCESS(storage::ReadDiskSectors(storage::DiskPartitions[n].Start, sector, 512)) &&
                        memcmp(sector, "FATX", 4) == 0;
        }
        if (sector)
            ExFreePool(sector);
        if (!foundFATX) {
            XK_SERIAL("disk: no FATX volume on C: or E:; power cycle not counted\n");
            return;
        }
    }
    ULONG info[4];
    if (NT_SUCCESS(ExReadWriteRefurbInfo(info, sizeof(info), FALSE))) {
        info[1]++;
        ExReadWriteRefurbInfo(info, sizeof(info), TRUE);
    }
}
#pragma code_seg()

// #790 (probe 15c): the first thing of every disk start-up, quick or cold, whatever the kernel before left the drive and the bus master doing (probes 15 and 15b
// froze on a start after a title had put the drive above UDMA 2): the bus master is stopped and its status cleared, the controller goes to UDMA 2 (the byte the
// drive is sent to next), the channel is reset (SRST, with the drive's interrupt held off) and the drive waited for: not busy, no data request, ready (or, as
// before, DRDY still missing after 1 s). False after the time limit (30 s the first time, 10 s for each later try); the status is in StartStatus. A reset of both
// devices is what a title's timeout does too (ResetIdeChannel); the DVD drive's start-up (InitDvdDrive) waits for its own device after this.
static bool DiskStartReset() {
    diagnostics::BootStep(diagnostics::STEP_DISK_RESET);
    outb(IDE_BM_COMMAND, 0);                                  // stop the bus master
    outb(IDE_BM_STATUS, (UCHAR)((inb(IDE_BM_STATUS) & 0x60) | 0x06)); // clear its error and interrupt bits (write 1); the two "drive can DMA" bits stay as they were
#if H720_UDMA
    H720SetController(UDMA_CTL_SAFE); // the drive is sent to UDMA 2 below: drive and controller start equal
#endif
    H720LookAheadAsked = 0xFF;
    outb(IDE_DRIVE, 0xE0);
    outb(IDE_CONTROL, 2); // nIEN: nobody mistakes the drive's interrupt for the end of a transfer
    KeStallExecutionProcessor(50);
    outb(IDE_CONTROL, 6); // SRST
    KeStallExecutionProcessor(100);
    outb(IDE_CONTROL, 2);
    KeStallExecutionProcessor(2000); // the devices need 2 ms before their status can be read
    // Wait for the drive: idle and ready, as the reference does, for up to 30 s. OXOS deviations:
    // - a disk that is idle but has not set DRDY after 1 s is used anyway (IDENTIFY decides), as XboxDev/cromwell does; some drives and SATA bridges only set
    //   DRDY once they have seen a command. A disk still busy, or with a data request, after the limit fails the attempt (fatal error 7 after the last);
    // - the wait runs at the caller's IRQL (the reference raises first), so the boot splash keeps running while a hard disk spins up; it only reads the
    //   alternate status. Its limits follow the clock, as other threads take the processor meanwhile.
    const ULONG limit = H720Stats.StartTries <= 1 ? 30000 : 10000;
    const ULONGLONG start = KeQueryInterruptTime();
    for (;;) {
        UCHAR st = inb(IDE_ALT_STATUS);
        ULONG ms = (ULONG)((KeQueryInterruptTime() - start) / 10000);
        if (IdeStartReady(st, ms >= 1000))
            break;
        if (ms >= limit) {
            DiskLastStatus = st, H720Stats.StartStatus = st;
            XK_SERIAL("disk: not idle after %lu s, status %#x\n", limit / 1000, st);
            inb(IDE_STATUS);
            outb(IDE_CONTROL, 0);
            return false;
        }
        KeStallExecutionProcessor(10);
    }
    inb(IDE_STATUS); // the reset's interrupt, acknowledged
    outb(IDE_CONTROL, 0);
    diagnostics::BootStep(diagnostics::STEP_DISK_RESET_DONE);
    return true;
}

// One attempt at the cold or quick start-up: the reset, then SET FEATURES (PIO 4, UDMA 2) and IDENTIFY. 0 when it worked, else the code of the fatal error it
// would be: 7 the reset or the wait for idle, 9 SET FEATURES, 8 IDENTIFY. Mode 2 is the drive's and the controller's from here on (UdmaMode 2, nothing to ask).
static UCHAR IdentifyTry(USHORT *id) {
    if (!DiskStartReset())
        return 7;
    diagnostics::BootStep(diagnostics::STEP_DISK_SETFEAT);
    KIRQL old = KfRaiseIrql(IdexChannelObject.InterruptIrql);
    DiskLastStatus = inb(IDE_ALT_STATUS);
    if (!DiskCommand(0xEF, 0x03, 0x0C) || !DiskCommand(0xEF, 0x03, 0x42)) { // PIO 4, UDMA 2
        KfLowerIrql(old);
        DiskLastStatus = inb(IDE_ALT_STATUS), H720Stats.StartStatus = DiskLastStatus;
        return 9;
    }
    diagnostics::BootStep(diagnostics::STEP_DISK_SETFEAT_DONE);
#if H720_UDMA
    H720Stats.UdmaMode = 2;
    H720Stats.UdmaAsk = 0;
#endif
    diagnostics::BootStep(diagnostics::STEP_DISK_IDENTIFY);
    outb(IDE_DRIVE, 0xE0);
    outb(IDE_COMMAND, 0xEC); // IDENTIFY DEVICE
    KeStallExecutionProcessor(1);
    if (!WaitForIdeStatus(IDE_STATUS_BSY | IDE_STATUS_DRQ, IDE_STATUS_DRQ, 5000000)) {
        KfLowerIrql(old);
        DiskLastStatus = inb(IDE_ALT_STATUS), H720Stats.StartStatus = DiskLastStatus;
        return 8;
    }
    for (ULONG i = 0; i < 256; i++)
        id[i] = inw(IDE_DATA);
    inb(IDE_STATUS);
    diagnostics::BootStep(diagnostics::STEP_DISK_IDENTIFY_DONE);
    // H720 probe 1b: keep the capability words (no serial, no model) and turn look-ahead on if the drive has it, it is off and the switch says so.
    H720Stats.Id82 = id[82], H720Stats.Id83 = id[83], H720Stats.Id85 = id[85], H720Stats.Id86 = id[86];
    H720Stats.Id88 = id[88], H720Stats.Id93 = id[93], H720Stats.Id49 = id[49], H720Stats.Id53 = id[53];
    H720Stats.IdentifyValid = 1;
    if ((id[83] & 0xC000) != 0x4000 || !(id[82] & 0x40))
        H720Stats.LookAheadState = 1;
    else
        H720Stats.LookAheadState = (id[85] & 0x40) ? 3 : 2;
    H720ApplyLookAhead();
    KfLowerIrql(old);
    return 0;
}

// The disk's start-up at every boot, quick or cold (spec/stock/04 §2, changed for #790): reset, set its transfer modes, IDENTIFY it and keep what it reports. A
// failed attempt is counted (StartFails, StartErr, StartStatus) and tried again after a new reset, at most UDMA_START_TRIES times; the last failing is fatal.
static void IdentifyDisk() {
    USHORT id[256];
    for (;;) {
        H720Stats.StartTries++;
        UCHAR err = IdentifyTry(id);
        if (!err)
            break;
        H720Stats.StartFails++;
        H720Stats.StartErr = err;
        XK_SERIAL("disk: start attempt %u failed, step %u, status %#x\n", (unsigned)H720Stats.StartTries, (unsigned)err, (unsigned)H720Stats.StartStatus);
        if (!UdmaStartRetry(H720Stats.StartTries))
            user_interface::ShowFatalError(err);
    }
    CopyIdentifyString(&id[27], 20, DiskModel, &HalDiskModelNumber);
    CopyIdentifyString(&id[10], 10, DiskSerial, &HalDiskSerialNumber);
    // Words 83 and 86 bit 10: the 48-bit feature set, supported and enabled; its size is words 100-103.
    DiskSupportsLba48 = (id[83] & 0xC400) == 0x4400 && (id[86] & 0x0400);
    DiskLengthInSectors = id[60] | ((ULONG)id[61] << 16);
    if (DiskSupportsLba48) {
        ULONGLONG n = id[100] | ((ULONGLONG)id[101] << 16) | ((ULONGLONG)id[102] << 32) | ((ULONGLONG)id[103] << 48);
        if (n > DiskLengthInSectors)
            DiskLengthInSectors = n;
    }
    if (DiskLengthInSectors < 0xEE8AB0)
        user_interface::ShowFatalError((DiskLastStatus = inb(IDE_ALT_STATUS), 9));
    DiskSecurityWord = id[128];
    XK_SERIAL("disk: %.40s, %lu sectors%s, security %#x, status %#x\n", DiskModel, (ULONG)DiskLengthInSectors, DiskSupportsLba48 ? " (LBA48)" : "",
              DiskSecurityWord, DiskLastStatus);
}

// The disk at every boot. The reference sends a quick reboot no command (spec/stock/29 §3), because the drive may still be finishing the last title's transfer.
// Here (#790) every start resets the channel first (the shutdown has flushed the cache and waited for the bus master, SettleDisk) and then runs IDENTIFY, so the
// drive and the controller start in the same mode, UDMA 2, whatever state the kernel before left them in; a locked drive is not unlocked (D-arch-315).
void InitDisk() {
    IdentifyDisk();
    OBJECT_STRING name = objects::ObjectName("\\Device\\Harddisk0");
    OBJECT_ATTRIBUTES attrs = {nullptr, &name, OBJ_PERMANENT | OBJ_CASE_INSENSITIVE};
    PVOID dir;
    HANDLE h;
    if (NT_SUCCESS(ObCreateObject(&DiskDirectoryObjectType, &attrs, sizeof(ULONG), &dir)) && NT_SUCCESS(ObInsertObject(dir, &attrs, 0, &h)))
        NtClose(h);
    CreateDiskDevice(0, 0, (LONGLONG)DiskLengthInSectors << 9, &DiskPartitionTable[0]);
    storage::InitDiskLayout();
    // No ATA security unlock: OXOS holds no drive key (D-arch-315); a locked drive stays locked.
}

} // namespace xk::hardware::ide
