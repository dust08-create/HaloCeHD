// FATX: IRP dispatch — create, cleanup/close, read/write, information, directory and volume queries (spec/stock/04b).
#include <filesystems/hddfs/hddfs.h>
#include <diagnostics/diagnostics.h>
#include <hardware/ide/ide.h>
#include <hardware/ide/disk_stats.h>
#include <filesystems/hddfs/read_plan.h>
#define OXOS_SDK_IN_KERNEL // oxos_sdk.h without oxos_kernel.h: the kernel has its own types
#include <oxos_sdk.h>

namespace xk::filesystems {

XK_PERSIST bool ExfatShownAsFatx; // filesystems.h

static NTSTATUS HDDFSComplete(PIRP Irp, NTSTATUS Status, ULONG_PTR Information = 0) {
    Irp->IoStatus.Status = Status;
    Irp->IoStatus.Information = Information;
    IofCompleteRequest(Irp, 0);
    return Status;
}

static HDDFS_FCB *HDDFSFcbOf(PFILE_OBJECT f) {
    return (HDDFS_FCB *)f->FsContext;
}

// Access allowed by the attributes (spec/stock/04b): rights FATX has no use for, and the volume-label, device and "normal" attribute bits, are refused; a
// read-only file or directory refuses write rights once it exists (a new one is created with the attribute and any access: titles extract read-only files and
// write them), and delete-on-close always.
static NTSTATUS HDDFSCheckAttributes(ACCESS_MASK access, ULONG options, UCHAR attributes, bool creating) {
    if ((attributes & 0xC8) || (access & 0xFEE0FE00))
        return STATUS_ACCESS_DENIED;
    if (attributes & FILE_ATTRIBUTE_READONLY) {
        if (!creating && (access & 0xFEE0FE46)) // write data, append, write EA, and the bits above
            return STATUS_ACCESS_DENIED;
        if (options & FILE_DELETE_ON_CLOSE)
            return (NTSTATUS)0xC0000121; // STATUS_CANNOT_DELETE
    }
    return STATUS_SUCCESS;
}

static void HDDFSSplitElement(OBJECT_STRING *rest, OBJECT_STRING *element) {
    if (rest->Length && rest->Buffer[0] == '\\') {
        rest->Buffer++;
        rest->Length--;
    }
    USHORT n = 0;
    while (n < rest->Length && rest->Buffer[n] != '\\')
        n++;
    *element = {n, n, rest->Buffer};
    rest->Buffer += n;
    rest->Length = (USHORT)(rest->Length - n);
}

// Opens hold one FCB reference (dropped at CLOSE) and one cleanup count (dropped at CLEANUP).
static NTSTATUS HDDFSOpenFcb(HDDFS_VOLUME *v, PIO_STACK_LOCATION s, HDDFS_FCB *f, PFILE_OBJECT fo) {
    ACCESS_MASK access = s->Parameters.Create.DesiredAccess;
    ULONG share = s->Parameters.Create.ShareAccess;
    NTSTATUS status = f->CleanupCount ? IoCheckShareAccess(access, share, fo, &f->ShareAccess, TRUE) : (IoSetShareAccess(access, share, fo, &f->ShareAccess),
                                      STATUS_SUCCESS);
    if (!NT_SUCCESS(status))
        return status;
    auto ccb = (HDDFS_CCB *)ExAllocatePoolWithTag(sizeof(HDDFS_CCB), 'cxtF');
    if (!ccb) {
        IoRemoveShareAccess(fo, &f->ShareAccess);
        return STATUS_INSUFFICIENT_RESOURCES;
    }
    memset(ccb, 0, sizeof(*ccb));
    f->ReferenceCount++;
    f->CleanupCount++;
    fo->FsContext = f;
    fo->FsContext2 = ccb;
    return STATUS_SUCCESS;
}

static NTSTATUS HDDFSCommonCreate(HDDFS_VOLUME *v, PIRP Irp, ULONG_PTR *Information) {
    PIO_STACK_LOCATION s = IoGetCurrentIrpStackLocation(Irp);
    PFILE_OBJECT fo = s->FileObject;
    ULONG options = s->Parameters.Create.Options & 0xFFFFFF, disposition = s->Parameters.Create.Options >> 24;
    UCHAR attributes = (UCHAR)(s->Parameters.Create.FileAttributes & 0x37) & ~FILE_ATTRIBUTE_DIRECTORY;
    OBJECT_STRING rest = *s->Parameters.Create.RemainingName;
    bool openTarget = s->Flags & 4; // SL_OPEN_TARGET_DIRECTORY (rename)

    if (v->Dismounted)
        return (NTSTATUS)0xC000026E; // STATUS_VOLUME_DISMOUNTED
    if (options & 0x2000)
        return (NTSTATUS)0xC0000002; // FILE_OPEN_BY_FILE_ID: STATUS_NOT_IMPLEMENTED
    if (Irp->Overlay.AllocationSize.HighPart)
        return STATUS_INVALID_PARAMETER;

    HDDFS_FCB *dir;
    PFILE_OBJECT related = fo->RelatedFileObject;
    if (related) {
        dir = HDDFSFcbOf(related);
        if (!dir || !(dir->Flags & FCB_DIRECTORY))
            return STATUS_INVALID_PARAMETER;
        if (dir->Flags & FCB_DELETE_PENDING)
            return (NTSTATUS)0xC0000056; // STATUS_DELETE_PENDING
        if (rest.Length && rest.Buffer[0] == '\\')
            return STATUS_OBJECT_NAME_INVALID;
    } else {
        if (!rest.Length) { // the volume itself
            if (disposition != FILE_OPEN && disposition != FILE_OPEN_IF)
                return STATUS_ACCESS_DENIED;
            if (options & FILE_DIRECTORY_FILE)
                return (NTSTATUS)0xC0000103; // STATUS_NOT_A_DIRECTORY
            if (options & FILE_DELETE_ON_CLOSE)
                return (NTSTATUS)0xC0000121; // STATUS_CANNOT_DELETE
            NTSTATUS status = HDDFSOpenFcb(v, s, &v->VolumeFcb, fo);
            *Information = FILE_OPENED;
            return status;
        }
        if (rest.Buffer[0] != '\\')
            return STATUS_OBJECT_NAME_INVALID;
        dir = &v->RootFcb;
    }
    if (!v->IsEXFAT && rest.Length > FATX_MAX_PATH)
        return STATUS_OBJECT_NAME_INVALID;
    bool trailingSlash = rest.Length > 1 && rest.Buffer[rest.Length - 1] == '\\';
    if (trailingSlash)
        rest.Length--;

    // Opening the root directory ("\") or the related directory itself (empty name).
    if (!rest.Length || (rest.Length == 1 && rest.Buffer[0] == '\\' && !related)) {
        if (openTarget)
            return STATUS_INVALID_PARAMETER;
        if (disposition != FILE_OPEN && disposition != FILE_OPEN_IF)
            return STATUS_OBJECT_NAME_COLLISION;
        if (options & FILE_NON_DIRECTORY_FILE)
            return (NTSTATUS)0xC00000BA; // STATUS_FILE_IS_A_DIRECTORY
        *Information = FILE_OPENED;
        return HDDFSOpenFcb(v, s, dir, fo);
    }

    // Walk to the parent of the final element, creating FCBs for the directories on the way.
    HDDFS_FCB *parent = dir;
    parent->ReferenceCount++; // held while walking
    OBJECT_STRING element;
    NTSTATUS status = STATUS_SUCCESS;
    // A doubled separator ("dir\\name") is accepted once, as the reference does: its walk through already-open directories stops at the first "\\" or at the
    // first directory it must look up on disk, and the slower walk that takes over drops one leading '\' of the rest; after that a doubled separator is
    // invalid. Brute Force opens its textures as "z:\splash_screen\\textures-splash_screen.tex".
    // Also at the start ("\Device\Harddisk0\Partition1\\name").
    bool slow = false;
    if (rest.Length >= 2 && rest.Buffer[0] == '\\' && rest.Buffer[1] == '\\') {
        rest.Buffer++;
        rest.Length--;
        slow = true;
    }
    for (;;) {
        HDDFSSplitElement(&rest, &element);
        if (!HDDFSIsValidName(v, &element)) {
            status = STATUS_OBJECT_NAME_INVALID;
            break;
        }
        if (rest.Length >= 2 && rest.Buffer[1] == '\\') {
            if (slow) {
                status = STATUS_OBJECT_NAME_INVALID;
                break;
            }
            rest.Buffer++;
            rest.Length--;
            slow = true;
        }
        if (!rest.Length)
            break;
        HDDFS_FCB *child = HDDFSFindOpenFcb(parent, element.Buffer, element.Length);
        if (!child) {
            slow = true;
            HDDFS_ENTRY e;
            ULONG index;
            status = HDDFSLookup(v, parent, &element, &e, &index);
            if (status == STATUS_OBJECT_NAME_NOT_FOUND)
                status = STATUS_OBJECT_PATH_NOT_FOUND;
            if (NT_SUCCESS(status) && !(e.FileAttributes & FILE_ATTRIBUTE_DIRECTORY))
                status = STATUS_OBJECT_PATH_NOT_FOUND;
            if (NT_SUCCESS(status) && !(child = HDDFSCreateFcb(parent, &e, index)))
                status = STATUS_INSUFFICIENT_RESOURCES;
            if (!NT_SUCCESS(status))
                break;
        } else if (!(child->Flags & FCB_DIRECTORY)) {
            status = STATUS_OBJECT_PATH_NOT_FOUND;
            break;
        }
        child->ReferenceCount++;
        HDDFSDereferenceFcb(parent);
        parent = child;
    }
    if (!NT_SUCCESS(status)) {
        HDDFSDereferenceFcb(parent);
        return status;
    }

    if (openTarget) {
        // Rename target: open the parent directory; Information says whether the final name exists.
        HDDFS_ENTRY e;
        ULONG index;
        NTSTATUS look = HDDFSLookup(v, parent, &element, &e, &index);
        status = HDDFSOpenFcb(v, s, parent, fo);
        *Information = NT_SUCCESS(look) ? FILE_OPENED /*FILE_EXISTS*/ : FILE_CREATED /*FILE_DOES_NOT_EXIST*/;
        HDDFSDereferenceFcb(parent);
        return status;
    }

    ACCESS_MASK access = s->Parameters.Create.DesiredAccess;
    HDDFS_FCB *f = HDDFSFindOpenFcb(parent, element.Buffer, element.Length);
    bool created = false;
    if (f && (f->Flags & FCB_DELETE_PENDING)) {
        HDDFSDereferenceFcb(parent);
        return (NTSTATUS)0xC0000056; // STATUS_DELETE_PENDING
    }
    if (!f) {
        HDDFS_ENTRY e;
        ULONG index;
        status = HDDFSLookup(v, parent, &element, &e, &index);
        if (status == STATUS_OBJECT_NAME_NOT_FOUND) {
            if (parent->Flags & FCB_DELETE_PENDING) {
                status = (NTSTATUS)0xC0000056;
            } else if (disposition == FILE_OPEN || disposition == FILE_OVERWRITE) {
                status = STATUS_OBJECT_NAME_NOT_FOUND;
            } else if (trailingSlash && (options & FILE_NON_DIRECTORY_FILE)) {
                status = STATUS_OBJECT_NAME_INVALID;
            } else {
                bool isDir = options & FILE_DIRECTORY_FILE;
                UCHAR attrs = (UCHAR)(attributes | (isDir ? FILE_ATTRIBUTE_DIRECTORY : 0));
                status = HDDFSCheckAttributes(access, options, attrs, true);
                ULONG first = 0;
                if (NT_SUCCESS(status) && isDir) // a new directory gets one cluster of end markers
                    status = HDDFSInitDirectory(v, &first);
                if (NT_SUCCESS(status))
                    status = HDDFSCreateDirent(v, parent, &element, attrs, first, &index);
                // The new directory's one cluster is given back only when the entry was refused before any write ("disk full": the directory is at its limit).
                // After a failed write the entry may be on the disk all the same, and a cluster it names must stay allocated: a leak, not a chain into a free one.
                if (status == (NTSTATUS)0xC000007F && first)
                    HDDFSFreeChain(v, first, 1);
                if (NT_SUCCESS(status)) {
                    HDDFS_ENTRY pe;
                    status = HDDFSReadEntry(v, parent, index, &pe);
                    if (NT_SUCCESS(status) && !(f = HDDFSCreateFcb(parent, &pe, index)))
                        status = STATUS_INSUFFICIENT_RESOURCES;
                    created = true;
                    // Preallocate; the file size stays 0 (the first write publishes it, after its data). Not on exFAT: an entry set cannot hold more clusters
                    // than its length, and a PC's check would free the rest (spec 07 §3a); clusters come with the writes.
                    if (NT_SUCCESS(status) && Irp->Overlay.AllocationSize.LowPart && !isDir && !v->IsEXFAT) {
                        status = HDDFSSetFileSize(v, f, Irp->Overlay.AllocationSize.LowPart, true);
                        if (NT_SUCCESS(status))
                            status = HDDFSFlushFcb(v, f); // the entry owns the clusters, with size 0
                    }
                }
            }
        } else if (NT_SUCCESS(status) && !(f = HDDFSCreateFcb(parent, &e, index))) {
            status = STATUS_INSUFFICIENT_RESOURCES;
        }
        if (!NT_SUCCESS(status)) {
            HDDFSDereferenceFcb(parent);
            return status;
        }
    }

    if (!created) {
        if (!(f->Flags & FCB_DIRECTORY)) {
            if (disposition == FILE_CREATE)
                status = STATUS_OBJECT_NAME_COLLISION;
            else if (trailingSlash || (options & FILE_DIRECTORY_FILE))
                status = (NTSTATUS)0xC0000103; // STATUS_NOT_A_DIRECTORY
        } else if (disposition != FILE_OPEN && disposition != FILE_OPEN_IF) {
            status = STATUS_OBJECT_NAME_COLLISION;
        } else if (options & FILE_NON_DIRECTORY_FILE) {
            status = (NTSTATUS)0xC00000BA; // STATUS_FILE_IS_A_DIRECTORY
        }
        if (NT_SUCCESS(status))
            status = HDDFSCheckAttributes(access, options, f->Attributes, false);
    }
    ULONG info = created ? FILE_CREATED : FILE_OPENED;
    if (NT_SUCCESS(status))
        status = HDDFSOpenFcb(v, s, f, fo);
    if (NT_SUCCESS(status) && !created &&
        (disposition == FILE_SUPERSEDE || disposition == FILE_OVERWRITE || disposition == FILE_OVERWRITE_IF)) {
        f->Attributes = (UCHAR)(attributes | FILE_ATTRIBUTE_ARCHIVE);
        f->LastWriteTime = HDDFSCurrentTimestamp();
        status = HDDFSSetFileSize(v, f, 0);
        if (NT_SUCCESS(status)) {
            info = disposition == FILE_SUPERSEDE ? FILE_SUPERSEDED : FILE_OVERWRITTEN;
        } else {
            IoRemoveShareAccess(fo, &f->ShareAccess);
            f->CleanupCount--;
            f->ReferenceCount--;
            ExFreePool(fo->FsContext2);
            fo->FsContext = fo->FsContext2 = nullptr;
        }
    }
    if (NT_SUCCESS(status) && (options & FILE_DELETE_ON_CLOSE) && !(f->Flags & FCB_DIRECTORY))
        f->Flags |= FCB_DELETE_PENDING;
    if (!NT_SUCCESS(status) && f && f->ReferenceCount == 0) {
        f->ReferenceCount++; // drop an FCB nobody uses
        HDDFSDereferenceFcb(f);
    }
    HDDFSDereferenceFcb(parent);
    *Information = info;
    return status;
}

static NTSTATUS NTAPI HDDFSFsdCreate(PDEVICE_OBJECT DeviceObject, PIRP Irp) {
    HDDFS_VOLUME *v = HDDFSVolume(DeviceObject);
    HDDFSAcquireVolume(v);
    ULONG_PTR info = 0;
    NTSTATUS status = HDDFSCommonCreate(v, Irp, &info);
#if H720_FLUSH
    // A create that worked stays a success when the flush that closes the call fails: the caller would get an error with the file object, the share access and
    // the FCB's reference left behind (the I/O manager sends no cleanup or close for a failed create). The flush is counted, and the next barrier or end of
    // call flushes again (HDDFSWroteSinceFlush stays set).
    NTSTATUS flushed = HDDFSEndCall(v, status);
    if (NT_SUCCESS(status) && !NT_SUCCESS(flushed))
        hardware::ide::H720Game.CreateFlushLost++;
    else
        status = flushed;
#else
    status = HDDFSEndCall(v, status);
#endif
    HDDFSGrowSweep(); // a growing file that waited long enough is published here (its errors are counted, not this create's)
    HDDFSReleaseVolume(v);
    return HDDFSComplete(Irp, status, NT_SUCCESS(status) ? info : 0);
}

static NTSTATUS NTAPI HDDFSFsdCleanup(PDEVICE_OBJECT DeviceObject, PIRP Irp) {
    HDDFS_VOLUME *v = HDDFSVolume(DeviceObject);
    PFILE_OBJECT fo = IoGetCurrentIrpStackLocation(Irp)->FileObject;
    HDDFS_FCB *f = HDDFSFcbOf(fo);
    NTSTATUS status = STATUS_SUCCESS;
    if (f) {
        HDDFSAcquireVolume(v);
        IoRemoveShareAccess(fo, &f->ShareAccess);
        if (--f->CleanupCount == 0 && (f->Flags & FCB_DELETE_PENDING) && !(f->Flags & (FCB_ROOT | FCB_VOLUME))) {
            HDDFSGrowForget(f); // a deleted file has no size to publish
            status = HDDFSDeleteDirent(v, f);
        } else if (f->Flags & (FCB_DIRENT_DIRTY | FCB_GROW_PENDING)) {
            status = HDDFSFlushFcb(v, f); // a growing file's size is published here: the drive flush, the entry, and the end of the call's flush below
        }
        status = HDDFSEndCall(v, status);
        HDDFSReleaseVolume(v);
    }
    return HDDFSComplete(Irp, status);
}

static NTSTATUS NTAPI HDDFSFsdClose(PDEVICE_OBJECT DeviceObject, PIRP Irp) {
    HDDFS_VOLUME *v = HDDFSVolume(DeviceObject);
    PFILE_OBJECT fo = IoGetCurrentIrpStackLocation(Irp)->FileObject;
    HDDFS_FCB *f = HDDFSFcbOf(fo);
    if (f) {
        HDDFSAcquireVolume(v);
        if (fo->FsContext2)
            ExFreePool(fo->FsContext2);
        fo->FsContext = fo->FsContext2 = nullptr;
        HDDFSDereferenceFcb(f);
        HDDFSReleaseVolume(v);
    }
    return HDDFSComplete(Irp, STATUS_SUCCESS);
}

// --- Read / write

// One disk read of whole sectors, timed for the counters.
static NTSTATUS HDDFSTimedRead(HDDFS_VOLUME *v, LONGLONG disk, PVOID buffer, ULONG length) {
    auto &st = hardware::ide::H720Stats;
    ULONG t0 = hardware::ide::H720Now();
    NTSTATUS status = HDDFSDeviceIo(v, IRP_MJ_READ, disk, buffer, length);
    ULONG dt = hardware::ide::H720Now() - t0;
    hardware::ide::H720AddTicks(st.DirectTicksLow, st.DirectTicksHigh, dt);
    hardware::ide::H720AddTicks(st.IrpTicksLow, st.IrpTicksHigh, dt);
    st.IrpCalls++;
    if (dt > st.IrpTicksMax)
        st.IrpTicksMax = dt;
    st.DirectCmds++;
    st.DirectBytes += length;
    return status;
}

static_assert(HDDFS_TOUCH_PAGE_SIZE == PAGE_SIZE);

// throughCache: the caller's buffer must be written by the processor (a random-access file's cached read), never by a disk transfer. Reads are cut by
// HDDFSPlanRun and HDDFSTransferRun (read_plan.h, the pull request's code): whole sectors in one command straight to the buffer, the bytes before and after them
// (and every read the disk may not fill) through the block cache. What HDDFSTransferRun needs from the volume: the disk, the block cache, one byte touched; ours
// adds the counters (the split pieces are counted in HDDFSTransfer from the same plan) and the read of a write's pages.
struct HDDFS_RUN_ENV {
    static constexpr ULONG BLOCK = HDDFS_BLOCK_SIZE;
    HDDFS_VOLUME *V;
    // One byte of a page of a split read's destination, read and written back by the processor: a reserved page is committed through the title's exception
    // handler, as the old copy out of the cache did, before the disk is programmed (its transfer refuses an uncommitted page).
    void TouchByte(PUCHAR address) {
        volatile UCHAR *q = address;
        *q = *q;
    }
    NTSTATUS Direct(bool write, LONGLONG disk, PUCHAR buffer, ULONG bytes) {
        if (write) {
            // The disk takes the data from the caller's pages: one byte of every page is read first (never written: the buffer may be read-only), so a reserved
            // page is committed through the title's exception handler, as the processor's copy would, before the transfer refuses it.
            for (PUCHAR p = buffer; p < buffer + bytes; p = (PUCHAR)(((ULONG_PTR)p + PAGE_SIZE) & ~(ULONG_PTR)(PAGE_SIZE - 1)))
                (void)*(volatile UCHAR *)p;
            HDDFSInvalidateRange(V, disk, bytes);
            return HDDFSDeviceIo(V, IRP_MJ_WRITE, disk, buffer, bytes);
        }
        return HDDFSTimedRead(V, disk, buffer, bytes);
    }
    NTSTATUS Cache(bool write, LONGLONG disk, PUCHAR buffer, ULONG bytes) {
        auto &st = hardware::ide::H720Stats;
        LONGLONG block = disk & ~(LONGLONG)(HDDFS_BLOCK_SIZE - 1);
        ULONG start = (ULONG)(disk - block);
        PUCHAR data;
        ULONG cmdsBefore = st.Cmds, t0 = hardware::ide::H720Now();
        NTSTATUS status = HDDFSMapBlock(V, block, &data);
        hardware::ide::H720AddTicks(st.CacheTicksLow, st.CacheTicksHigh, hardware::ide::H720Now() - t0);
        st.CacheBlocks++;
        st.CacheBytes += bytes;
        if (st.Cmds != cmdsBefore)
            st.CacheMisses++;
        if (NT_SUCCESS(status)) {
            if (write) {
                memcpy(data + start, buffer, bytes);
                status = HDDFSWriteBlockRange(V, block, start, bytes);
            } else {
                memcpy(buffer, data + start, bytes);
            }
        }
        return status;
    }
};

static NTSTATUS HDDFSTransfer(HDDFS_VOLUME *v, HDDFS_FCB *f, bool write, ULONGLONG offset, PUCHAR buffer, ULONG length, bool throughCache = false) {
    HDDFS_RUN_ENV env = {v};
    bool afterMiddle = false; // the previous piece was whole sectors of a split read: a piece of the cache that follows is its tail
    while (length) {
        ULONG within = (ULONG)offset & (v->BytesPerCluster - 1), cluster;
        NTSTATUS status = HDDFSClusterAtIndex(v, f, (ULONG)(offset >> v->ClusterShift), &cluster);
        if (!NT_SUCCESS(status))
            return status == STATUS_END_OF_FILE ? (NTSTATUS)0xC0000032 : status;
        // Extend the run over physically consecutive clusters.
        ULONG run = v->BytesPerCluster - within, c = cluster;
        while (run < length) {
            ULONG next;
            status = HDDFSNextCluster(v, f, c, &next);
            if (!NT_SUCCESS(status) || next != c + 1)
                break;
            c = next;
            run += v->BytesPerCluster;
        }
        if (run > length)
            run = length;
        LONGLONG disk = HDDFSClusterOffset(v, cluster) + within;
        ULONG mask = v->SectorSize - 1;
        // The plan HDDFSTransferRun will make (the same arguments), for the split counters and the switch: with SplitOn clear, a read that would be split goes
        // through the block cache whole, as before the split.
        auto &stats = hardware::ide::H720Stats;
        bool through = throughCache, directBuffer = !through && !((ULONG)(ULONG_PTR)buffer & 3);
        HDDFS_PLAN plan = HDDFSPlanRun((ULONG)disk, run, mask, HDDFS_RUN_ENV::BLOCK, directBuffer, write);
        if ((plan.Kind == HDDFS_PIECE_HEAD || plan.Kind == HDDFS_PIECE_MIDDLE) && !stats.SplitOn) {
            through = true;
            plan.Kind = HDDFS_PIECE_CACHE;
        }
        stats.SplitHead += plan.Kind == HDDFS_PIECE_HEAD;
        stats.SplitDirect += plan.Kind == HDDFS_PIECE_MIDDLE;
        stats.SplitTail += plan.Kind == HDDFS_PIECE_CACHE && afterMiddle; // the bytes after the whole sectors of a split read (fewer than a block)
        ULONG used = 0;
        status = HDDFSTransferRun(env, disk, run, buffer, through, write, mask, used);
        if (!NT_SUCCESS(status))
            return status;
        afterMiddle = plan.Kind == HDDFS_PIECE_MIDDLE;
        run = used;
        offset += run;
        buffer += run;
        length -= run;
    }
    return STATUS_SUCCESS;
}

// Scatter/gather: one page-sized piece of the transfer per segment element (spec/stock/11 §5).
static NTSTATUS HDDFSTransferIrp(HDDFS_VOLUME *v, HDDFS_FCB *f, PIRP Irp, bool write, ULONGLONG offset, PUCHAR buffer, ULONG length,
                                 bool throughCache = false) {
    if (!Irp->SegmentArray)
        return HDDFSTransfer(v, f, write, offset, buffer, length, throughCache);
    for (ULONG i = 0; length; i++) {
        ULONG run = length < PAGE_SIZE ? length : PAGE_SIZE;
        NTSTATUS status = HDDFSTransfer(v, f, write, offset, (PUCHAR)Irp->SegmentArray[i].Buffer, run);
        if (!NT_SUCCESS(status))
            return status;
        offset += run;
        length -= run;
    }
    return STATUS_SUCCESS;
}

#if XK_DEBUG_SERIAL
// Debug (serial builds): a title that reads the same thing again and again. The last 8 reads are kept; when a read repeats the one before it exactly, they are
// printed once, then the repeat count at each power of two. Each keeps a copy of the file's name and size: its FCB may be closed and freed by the time the
// log is printed (a dashboard's repeated read after a quick reboot stopped a serial kernel on a freed FCB, 2026-11-17).
constexpr ULONG READ_LOG_NAME = 32; // characters of the file's name kept
struct HDDFS_READ_LOG {
    HDDFS_FCB *Fcb;            // which file (compared, never followed)
    char Name[READ_LOG_NAME];  // its name, cut to READ_LOG_NAME characters
    ULONG NameLength;
    ULONG FileSize;
    ULONGLONG Offset;
    ULONG Length, Done;
    NTSTATUS Status;
};
static HDDFS_READ_LOG HDDFSReadLog[8];
static ULONG HDDFSReadCount, HDDFSRepeats;

static void HDDFSLogRead(HDDFS_FCB *f, ULONGLONG offset, ULONG length, NTSTATUS status, ULONG done) {
    HDDFS_READ_LOG &last = HDDFSReadLog[(HDDFSReadCount - 1) & 7];
    if (HDDFSReadCount && last.Fcb == f && last.Offset == offset && last.Length == length) {
        HDDFSRepeats++;
        if (HDDFSRepeats == 1) {
            for (ULONG i = HDDFSReadCount > 8 ? HDDFSReadCount - 8 : 0; i < HDDFSReadCount; i++) {
                HDDFS_READ_LOG &r = HDDFSReadLog[i & 7];
                XK_SERIAL("hddfs: read %.*s size %lx offset %lx length %lx -> %08lx, %lx bytes\n", (int)r.NameLength, r.Name, r.FileSize, (ULONG)r.Offset,
                          r.Length, (ULONG)r.Status, r.Done);
            }
        }
        if (!(HDDFSRepeats & (HDDFSRepeats - 1))) {
            XK_SERIAL("hddfs: the same read %lu times (%.*s offset %lx -> %08lx, %lx bytes)\n", HDDFSRepeats + 1, (int)f->NameLength, f->Name, (ULONG)offset,
                      (ULONG)status, done);
        }
        return;
    }
    HDDFSRepeats = 0;
    HDDFS_READ_LOG &entry = HDDFSReadLog[HDDFSReadCount++ & 7];
    entry.Fcb = f;
    entry.NameLength = f->NameLength < READ_LOG_NAME ? f->NameLength : READ_LOG_NAME;
    memcpy(entry.Name, f->Name, entry.NameLength);
    entry.FileSize = f->FileSize;
    entry.Offset = offset;
    entry.Length = length;
    entry.Done = done;
    entry.Status = status;
}
#endif

static NTSTATUS NTAPI HDDFSFsdReadWrite(PDEVICE_OBJECT DeviceObject, PIRP Irp) {
    HDDFS_VOLUME *v = HDDFSVolume(DeviceObject);
    PIO_STACK_LOCATION s = IoGetCurrentIrpStackLocation(Irp);
    PFILE_OBJECT fo = s->FileObject;
    HDDFS_FCB *f = HDDFSFcbOf(fo);
    bool write = s->MajorFunction == IRP_MJ_WRITE;
    ULONG length = s->Parameters.Read.Length;
    LARGE_INTEGER offset = s->Parameters.Read.ByteOffset;
    PUCHAR buffer = (PUCHAR)Irp->UserBuffer;
    if (!f || (f->Flags & FCB_DIRECTORY))
        return HDDFSComplete(Irp, STATUS_INVALID_DEVICE_REQUEST);
    if (f->Flags & FCB_VOLUME) {
        // Raw access to the partition through a volume handle: pass down unchanged (exFAT: a folder partition has no sectors of its own, see
        // EXFATVolumeTransfer).
        if (v->IsEXFAT)
            return EXFATVolumeTransfer(v, Irp);
        IoCopyCurrentIrpStackLocationToNext(Irp);
        return IofCallDriver(v->TargetDevice, Irp);
    }
    // Non-cached and scatter/gather transfers must be sector-aligned (offset and requested length). For reads the reference checks this only after the
    // end-of-file test: a read at the end of a file whose size is not whole sectors reports STATUS_END_OF_FILE, not an invalid parameter (the stock dashboard
    // reads files that way).
    bool unaligned = ((fo->Flags & FO_NO_INTERMEDIATE_BUFFERING) || Irp->SegmentArray) && ((offset.LowPart | length) & (v->SectorSize - 1));
    if (write && unaligned)
        return HDDFSComplete(Irp, STATUS_INVALID_PARAMETER);
    // The reference pends exactly one kind of transfer (spec/stock/04b, asynchronous completion): a non-cached one on an asynchronous file object (no
    // FO_SYNCHRONOUS_IO) that reaches the disk: length above 0, sector-aligned, a read starting inside the file, a write that does not extend it. It decides
    // before the transfer, so the caller gets STATUS_PENDING whatever the disk then reports, and the result arrives in its I/O status block. Titles depend on
    // it (an overlapped streaming loop that only advances on a pending read; XMV playback). Ours transfers synchronously, then completes the request as a
    // pended one.
    bool asyncNoCache = !(fo->Flags & FO_SYNCHRONOUS_IO) && (Irp->Flags & IRP_NOCACHE) && length && !unaligned;
    bool pend = false, defer = false, skipEnd = false;
    // #790 (probe 17): a read holds the lock shared, so reads of one or of several files overlap across the disk wait; a write holds it alone.
    if (write)
        HDDFSAcquireVolume(v);
    else
        HDDFSAcquireShared(v);
    NTSTATUS status = STATUS_SUCCESS;
    ULONG done = 0;
    if (write) {
        ULONGLONG size = HDDFSFileSize64(f);
        if (offset.HighPart == -1 && offset.LowPart == 0xFFFFFFFF) // FILE_WRITE_TO_END_OF_FILE
            offset.QuadPart = (LONGLONG)size;
        ULONGLONG end = (ULONGLONG)offset.QuadPart + length;
        pend = asyncNoCache && end <= size;
        // Growing the file checks the size: past 4 GB only on exFAT (HDDFSSetFileSize).
        // FATX (as the stock driver, spec/stock/04b): the chain grows first, the entry gets the new size after the data is written.
        bool growLate = offset.QuadPart >= 0 && length && end > size && !v->IsEXFAT;
        // #790 probe 17: a write wholly beyond the entry's size on the game's FATX partition leaves the entry and the drive flushes to a later publish.
        defer = offset.QuadPart >= 0 && length && (ULONGLONG)offset.QuadPart >= f->PublishedSize && HDDFSGrowOn(v);
        if (offset.QuadPart < 0)
            status = (NTSTATUS)0xC000007F; // STATUS_DISK_FULL
        else if (length && end > size)
            status = HDDFSSetFileSize(v, f, end, growLate);
        if (NT_SUCCESS(status) && length)
            status = HDDFSTransferIrp(v, f, Irp, true, (ULONGLONG)offset.QuadPart, buffer, length);
        if (NT_SUCCESS(status) && growLate && !defer)
            status = HDDFSBarrier(v); // the data is on the disk before the entry publishes the new size
        if (NT_SUCCESS(status) && growLate) {
            f->FileSize = (ULONG)end;
            f->Flags |= FCB_DIRENT_DIRTY;
            if (defer)
                HDDFSGrowDefer(v, f); // the entry, and the drive flushes for it, wait (hddfs.h, "growing files")
            else
                status = HDDFSFlushFcb(v, f);
        }
        if (NT_SUCCESS(status)) {
            done = length;
            f->LastWriteTime = HDDFSCurrentTimestamp();
            f->Attributes |= FILE_ATTRIBUTE_ARCHIVE;
            f->Flags |= FCB_DIRENT_DIRTY;
        }
        skipEnd = defer && NT_SUCCESS(status);
    } else {
        ULONGLONG size = HDDFSFileSize64(f);
        if (offset.QuadPart < 0 || (ULONGLONG)offset.QuadPart >= size) {
            status = length ? STATUS_END_OF_FILE : STATUS_SUCCESS;
        } else if (unaligned) {
            status = STATUS_INVALID_PARAMETER;
        } else {
            ULONGLONG left = size - (ULONGLONG)offset.QuadPart;
            done = left < length ? (ULONG)left : length;
            pend = asyncNoCache;
            // A cached read of a file opened for random access is copied out of cache buffers in full, as the reference (spec/stock/16, reads). The
            // processor then writes the caller's buffer itself, so a title that reserves memory and commits each page from its exception handler when it is
            // first touched gets its data, where a disk transfer would leave pages it has not committed yet empty.
            bool throughCache = !(Irp->Flags & IRP_NOCACHE) && !Irp->SegmentArray && (fo->Flags & FO_RANDOM_ACCESS);
            {   // H720 probe 1b counters: what the title asks for
                auto &st = hardware::ide::H720Stats;
                st.RdCalls++;
                st.RdBytes += done;
                st.HistRdSize[hardware::ide::H720ReadSizeBucket(done)]++;
                st.RdUnalignedStart += (offset.LowPart & (v->SectorSize - 1)) != 0;
                st.RdUnalignedEnd += ((offset.LowPart + done) & (v->SectorSize - 1)) != 0;
                st.ThroughCacheReads += throughCache;
                st.UnalignedBufReads += ((ULONG)buffer & 3) != 0;
                st.SgReads += Irp->SegmentArray != nullptr;
            }
            status = HDDFSTransferIrp(v, f, Irp, false, (ULONGLONG)offset.QuadPart, buffer, done, throughCache);
            if (!NT_SUCCESS(status))
                done = 0;
        }
    }
    if (write && skipEnd) {
        // No flush at the end of this call: its data and link are flushed by the publish. The publish comes when the limits are reached; an error of it is the
        // call's, as an error of the old end-of-call flush was.
        status = HDDFSGrowAfterWrite(v, f);
        if (!NT_SUCCESS(status))
            done = 0;
    } else if (write) {
        status = HDDFSEndCall(v, status);
        if (!NT_SUCCESS(status))
            done = 0;
    }
    if (NT_SUCCESS(status) && (fo->Flags & FO_SYNCHRONOUS_IO))
        fo->CurrentByteOffset.QuadPart = offset.QuadPart + done;
#if XK_DEBUG_SERIAL
    if (!write)
        HDDFSLogRead(f, (ULONGLONG)offset.QuadPart, length, status, done);
#endif
    if (write)
        HDDFSReleaseVolume(v);
    else
        HDDFSReleaseShared(v);
    if (pend) {
        IoMarkIrpPending(Irp);
        HDDFSComplete(Irp, status, done);
        return STATUS_PENDING;
    }
    return HDDFSComplete(Irp, status, done);
}

// --- Information

static void HDDFSFillTimes(HDDFS_FCB *f, PLARGE_INTEGER times /*creation, access, write, change*/) {
    HDDFSTimestampToTime(f->CreationTime, &times[0]);
    HDDFSTimestampToTime(f->LastAccessTime, &times[1]);
    HDDFSTimestampToTime(f->LastWriteTime, &times[2]);
    times[3] = times[2];
}

static ULONG HDDFSAttributesOut(UCHAR a) {
    return a ? a : FILE_ATTRIBUTE_NORMAL;
}

static ULONGLONG HDDFSAllocationSize(HDDFS_VOLUME *v, HDDFS_FCB *f) {
    if (f->Flags & FCB_DIRECTORY)
        return 0;
    return (HDDFSFileSize64(f) + v->BytesPerCluster - 1) & ~(ULONGLONG)(v->BytesPerCluster - 1);
}

static ULONG HDDFSFullName(HDDFS_FCB *f, PCHAR out, ULONG max) {
    if (f->Flags & FCB_ROOT) {
        if (max)
            out[0] = '\\';
        return 1;
    }
    ULONG n = HDDFSFullName(f->Parent, out, max);
    if (f->Parent->Flags & FCB_ROOT)
        n = 0;
    if (n < max)
        out[n] = '\\';
    n++;
    for (ULONG i = 0; i < f->NameLength; i++, n++) {
        if (n < max)
            out[n] = f->Name[i];
    }
    return n;
}

static NTSTATUS NTAPI HDDFSFsdQueryInformation(PDEVICE_OBJECT DeviceObject, PIRP Irp) {
    HDDFS_VOLUME *v = HDDFSVolume(DeviceObject);
    PIO_STACK_LOCATION s = IoGetCurrentIrpStackLocation(Irp);
    PFILE_OBJECT fo = s->FileObject;
    HDDFS_FCB *f = HDDFSFcbOf(fo);
    ULONG len = s->Parameters.QueryFile.Length;
    auto out = (PUCHAR)Irp->UserBuffer;
    if (!f || (f->Flags & FCB_VOLUME))
        return HDDFSComplete(Irp, STATUS_INVALID_PARAMETER);
    HDDFSAcquireShared(v); // reads FCB fields only; a writer changes them under the exclusive lock
    NTSTATUS status = STATUS_SUCCESS;
    ULONG info = 0;
    LARGE_INTEGER times[4];
    HDDFSFillTimes(f, times);
    switch (s->Parameters.QueryFile.FileInformationClass) {
    case FileBasicInformation:
        memcpy(out, times, 32);
        *(PULONG)(out + 32) = HDDFSAttributesOut(f->Attributes);
        info = 40;
        break;
    case FileStandardInformation: {
        auto p = (PULONG)out;
        *(ULONGLONG *)p = HDDFSAllocationSize(v, f);
        p[2] = f->FileSize;
        p[3] = f->FileSizeHigh;
        p[4] = 1;
        out[20] = (f->Flags & FCB_DELETE_PENDING) != 0;
        out[21] = (f->Flags & FCB_DIRECTORY) != 0;
        info = 24;
        break;
    }
    case FileInternalInformation:
        ((PULONG)out)[0] = f->FirstCluster;
        ((PULONG)out)[1] = 0;
        info = 8;
        break;
    case FileEaInformation:
        *(PULONG)out = 0;
        info = 4;
        break;
    case FilePositionInformation:
        *(PLARGE_INTEGER)out = fo->CurrentByteOffset;
        info = 8;
        break;
    case FileNameInformation: {
        ULONG n = HDDFSFullName(f, (PCHAR)out + 4, len - 4);
        *(PULONG)out = n;
        info = 4 + (n < len - 4 ? n : len - 4);
        if (n > len - 4)
            status = (NTSTATUS)0x80000005; // STATUS_BUFFER_OVERFLOW
        break;
    }
    case FileNetworkOpenInformation: {
        memcpy(out, times, 32);
        auto p = (PULONG)(out + 32);
        *(ULONGLONG *)p = HDDFSAllocationSize(v, f);
        p[2] = f->FileSize;
        p[3] = f->FileSizeHigh;
        p[4] = HDDFSAttributesOut(f->Attributes);
        p[5] = 0;
        info = 56;
        break;
    }
    case FileAllInformation: {
        // Basic, Standard, Internal, Ea, Access, Position, Mode, Alignment, Name.
        memset(out, 0, 0x68);
        memcpy(out, times, 32);
        *(PULONG)(out + 32) = HDDFSAttributesOut(f->Attributes);
        *(ULONGLONG *)(out + 40) = HDDFSAllocationSize(v, f);
        *(PULONG)(out + 48) = f->FileSize;
        *(PULONG)(out + 52) = f->FileSizeHigh;
        *(PULONG)(out + 56) = 1;
        out[60] = (f->Flags & FCB_DELETE_PENDING) != 0;
        out[61] = (f->Flags & FCB_DIRECTORY) != 0;
        *(PULONG)(out + 64) = f->FirstCluster;
        *(PLARGE_INTEGER)(out + 80) = fo->CurrentByteOffset;
        ULONG room = len - 0x64;
        ULONG n = HDDFSFullName(f, (PCHAR)out + 0x64, room);
        *(PULONG)(out + 0x60) = n;
        info = 0x64 + (n < room ? n : room);
        if (n > room)
            status = (NTSTATUS)0x80000005;
        break;
    }
    default:
        status = STATUS_INVALID_PARAMETER;
    }
    HDDFSReleaseShared(v);
    return HDDFSComplete(Irp, status, info);
}

static NTSTATUS HDDFSRename(HDDFS_VOLUME *v, HDDFS_FCB *f, PFILE_OBJECT target, PUCHAR in) {
    // FILE_RENAME_INFORMATION: {BOOLEAN ReplaceIfExists; HANDLE RootDirectory; OBJECT_STRING FileName}
    BOOLEAN replace = in[0];
    auto name = (POBJECT_STRING)(in + 8);
    OBJECT_STRING rest = *name, element;
    // The I/O manager resolved the target directory when one is given (RootDirectory or an absolute name).
    HDDFS_FCB *dir = target ? HDDFSFcbOf(target) : f->Parent;
    while (rest.Length) // final element of the new name
        HDDFSSplitElement(&rest, &element);
    if (!dir || !HDDFSIsValidName(v, &element) || (f->Flags & FCB_ROOT))
        return STATUS_OBJECT_NAME_INVALID;
    for (HDDFS_FCB *p = dir; p; p = p->Parent) {
        if (p == f)
            return STATUS_INVALID_PARAMETER; // into its own subtree
    }
    if (f->Flags & FCB_DIRECTORY && !IsListEmpty(&f->ChildList))
        return STATUS_ACCESS_DENIED; // open children
    // The game's partition (H720 #780, review F2): moving a folder to another parent takes several sector writes, and a power cut inside them leaves the folder
    // as an empty file with its whole tree unreachable. Refused there (the folder keeps its place; renaming it inside its parent is one sector and stays); nothing
    // in the game or the mod moves a folder. The cache partitions keep the move, as a cache is rebuilt.
    if ((f->Flags & FCB_DIRECTORY) && dir != f->Parent && HDDFSIsGamePartition(v))
        return (NTSTATUS)0xC00000D4; // STATUS_NOT_SAME_DEVICE
    HDDFS_ENTRY existing;
    HDDFS_FCB tmp = {}; // a stand-in for the entry a replace deletes (it has no FCB)
    ULONG index = ~0u; // set by HDDFSLookup only when the name exists
    NTSTATUS status = HDDFSLookup(v, dir, &element, &existing, &index);
    bool same = NT_SUCCESS(status) && dir == f->Parent && index == f->DirentIndex;
    if (NT_SUCCESS(status) && !same) {
        if (!replace || (existing.FileAttributes & FILE_ATTRIBUTE_DIRECTORY) ||
            HDDFSFindOpenFcb(dir, element.Buffer, element.Length))
            return STATUS_OBJECT_NAME_COLLISION;
        tmp.Parent = dir;
        tmp.DirentIndex = index;
        tmp.FirstCluster = existing.FirstCluster;
        tmp.EXFATFlags = existing.EXFATFlags;
        tmp.EXFATEntries = existing.EXFATEntries;
        tmp.EXFATAllocClusters = existing.EXFATAllocClusters;
        status = HDDFSDeleteDirent(v, &tmp);
        if (!NT_SUCCESS(status))
            return status;
    } else if (status != STATUS_OBJECT_NAME_NOT_FOUND && !NT_SUCCESS(status)) {
        return status;
    }
    if (same || dir == f->Parent) {
        f->NameLength = (UCHAR)element.Length;
        memcpy(f->Name, element.Buffer, element.Length);
        return HDDFSFlushFcb(v, f);
    }
    // Move. FATX: an empty entry in the target directory first (a directory's as a file's), then the old entry goes, then the new one gets the clusters, the
    // size and the attributes. At no point do two entries own one chain: a power cut leaves the file where it was (with an extra empty entry), or an empty
    // file and clusters nobody owns (a leak, the data is gone). exFAT keeps its order: new entry set with the clusters, then the old one goes.
    bool late = !v->IsEXFAT;
    status = HDDFSCreateDirent(v, dir, &element, late ? (UCHAR)(f->Attributes & ~FILE_ATTRIBUTE_DIRECTORY) : f->Attributes, late ? 0 : f->FirstCluster, &index);
    if (NT_SUCCESS(status))
        status = HDDFSBarrier(v); // the new, empty entry is on the disk before the old one goes
    if (!NT_SUCCESS(status))
        return status;
    status = HDDFSRemoveDirent(v, f);
    NTSTATUS barrier = NT_SUCCESS(status) ? HDDFSBarrier(v) : STATUS_SUCCESS; // the old entry is gone on the disk before the new one owns the chain
    if (!NT_SUCCESS(status) && late)
        return status; // the old entry stays, and so does the new, empty one
    RemoveEntryList(&f->SiblingLink);
    HDDFS_FCB *oldParent = f->Parent;
    InsertTailList(&dir->ChildList, &f->SiblingLink);
    dir->ReferenceCount++;
    f->Parent = dir;
    f->DirentIndex = index;
    f->NameLength = (UCHAR)element.Length;
    memcpy(f->Name, element.Buffer, element.Length);
    HDDFSDereferenceFcb(oldParent);
    if (NT_SUCCESS(status))
        status = HDDFSFlushFcb(v, f);
    return NT_SUCCESS(status) ? barrier : status; // a failed flush of the drive goes up as the call's error
}

static NTSTATUS NTAPI HDDFSFsdSetInformation(PDEVICE_OBJECT DeviceObject, PIRP Irp) {
    HDDFS_VOLUME *v = HDDFSVolume(DeviceObject);
    PIO_STACK_LOCATION s = IoGetCurrentIrpStackLocation(Irp);
    PFILE_OBJECT fo = s->FileObject;
    HDDFS_FCB *f = HDDFSFcbOf(fo);
    auto in = (PUCHAR)Irp->UserBuffer;
    if (!f || (f->Flags & FCB_VOLUME))
        return HDDFSComplete(Irp, STATUS_INVALID_PARAMETER);
    HDDFSAcquireVolume(v);
    NTSTATUS status = STATUS_SUCCESS;
    switch (s->Parameters.SetFile.FileInformationClass) {
    case FileBasicInformation: {
        auto t = (PLARGE_INTEGER)in;
        if (t[0].QuadPart)
            f->CreationTime = HDDFSTimeToTimestamp(&t[0]);
        if (t[1].QuadPart)
            f->LastAccessTime = HDDFSTimeToTimestamp(&t[1]);
        if (t[2].QuadPart)
            f->LastWriteTime = HDDFSTimeToTimestamp(&t[2]);
        ULONG a = *(PULONG)(in + 32);
        if (a) {
            a &= 0x27; // READONLY HIDDEN SYSTEM ARCHIVE
            f->Attributes = (UCHAR)(a | (f->Flags & FCB_DIRECTORY ? FILE_ATTRIBUTE_DIRECTORY : 0));
        }
        status = HDDFSFlushFcb(v, f);
        break;
    }
    case FileDispositionInformation:
        if (!*in) {
            f->Flags &= ~FCB_DELETE_PENDING;
        } else if (f->Flags & FCB_ROOT) {
            status = (NTSTATUS)0xC0000121; // STATUS_CANNOT_DELETE
        } else if (f->Attributes & FILE_ATTRIBUTE_READONLY) {
            status = (NTSTATUS)0xC0000121;
        } else if (f->Flags & FCB_DIRECTORY) {
            status = HDDFSIsDirectoryEmpty(v, f);
            if (NT_SUCCESS(status))
                f->Flags |= FCB_DELETE_PENDING;
        } else {
            f->Flags |= FCB_DELETE_PENDING;
        }
        break;
    case FilePositionInformation:
        fo->CurrentByteOffset = *(PLARGE_INTEGER)in;
        break;
    case FileEndOfFileInformation:
    case FileAllocationInformation: {
        LARGE_INTEGER size = *(PLARGE_INTEGER)in;
        if (f->Flags & FCB_DIRECTORY) {
            status = STATUS_INVALID_PARAMETER;
        } else if (size.QuadPart < 0) {
            status = (NTSTATUS)0xC000007F; // STATUS_DISK_FULL
        } else if (s->Parameters.SetFile.FileInformationClass == FileEndOfFileInformation || (ULONGLONG)size.QuadPart < HDDFSFileSize64(f)) {
            status = HDDFSSetFileSize(v, f, (ULONGLONG)size.QuadPart);
        } else if (v->IsEXFAT) { // allocation only: exFAT cannot hold clusters past the length (spec 07 §3a)
        } else { // allocation only grows the chain (FATX: sizes below 4 GB, FileSizeHigh stays 0); the size is the writes' to publish
            status = HDDFSSetFileSize(v, f, (ULONGLONG)size.QuadPart, true);
            if (NT_SUCCESS(status))
                status = HDDFSFlushFcb(v, f);
        }
        break;
    }
    case FileRenameInformation:
        status = HDDFSRename(v, f, s->Parameters.SetFile.FileObject, in);
        break;
    default:
        status = STATUS_INVALID_PARAMETER;
    }
    status = HDDFSEndCall(v, status);
    HDDFSReleaseVolume(v);
    return HDDFSComplete(Irp, status);
}

// --- Directory enumeration (IRP_MJ_DIRECTORY_CONTROL / IRP_MN_QUERY_DIRECTORY)

static NTSTATUS NTAPI HDDFSFsdDirectoryControl(PDEVICE_OBJECT DeviceObject, PIRP Irp) {
    HDDFS_VOLUME *v = HDDFSVolume(DeviceObject);
    PIO_STACK_LOCATION s = IoGetCurrentIrpStackLocation(Irp);
    PFILE_OBJECT fo = s->FileObject;
    HDDFS_FCB *f = HDDFSFcbOf(fo);
    auto ccb = (HDDFS_CCB *)fo->FsContext2;
    if (s->MinorFunction != 1 || !f || !(f->Flags & FCB_DIRECTORY))
        return HDDFSComplete(Irp, STATUS_INVALID_PARAMETER);
    FILE_INFORMATION_CLASS cls = s->Parameters.QueryDirectory.FileInformationClass;
    ULONG fixed = cls == FileNamesInformation ? 12 : cls == FileDirectoryInformation ? 0x40 : 0;
    if (!fixed)
        return HDDFSComplete(Irp, STATUS_INVALID_INFO_CLASS);
    HDDFSAcquireVolume(v);
    bool first = !ccb->HaveMask;
    POBJECT_STRING mask = s->Parameters.QueryDirectory.FileName;
    if (first || (s->Flags & SL_RESTART_SCAN)) {
        ccb->NextIndex = 0;
        if ((mask && mask->Length) || first) {
            ccb->HaveMask = TRUE;
            ccb->MaskLength = 1;
            ccb->Mask[0] = '*';
            if (mask && mask->Length && mask->Length <= HDDFS_MAX_NAME + 2) {
                ccb->MaskLength = mask->Length;
                memcpy(ccb->Mask, mask->Buffer, mask->Length);
            }
        }
        first = true;
    }
    auto out = (PUCHAR)Irp->UserBuffer;
    ULONG len = s->Parameters.QueryDirectory.Length, used = 0, lastEntry = 0;
    bool single = s->Flags & SL_RETURN_SINGLE_ENTRY, any = false;
    NTSTATUS status = STATUS_SUCCESS;
    for (;;) {
        HDDFS_ENTRY entry, *e = &entry;
        NTSTATUS st = HDDFSNextEntry(v, f, &ccb->NextIndex, e);
        if (st == STATUS_END_OF_FILE)
            break;
        if (!NT_SUCCESS(st)) {
            status = st;
            break;
        }
        if (!HDDFSWildcardMatch(ccb->Mask, ccb->MaskLength, e->FileName, e->FileNameLength)) {
            ccb->NextIndex++;
            continue;
        }
        if (HDDFSGrowHasPending() && !(e->FileAttributes & FILE_ATTRIBUTE_DIRECTORY)) {
            // An open file whose size waits for its publish: the entry on the disk is behind, the open file's size is the file's.
            HDDFS_FCB *open = HDDFSFindOpenFcb(f, e->FileName, e->FileNameLength);
            if (open && (open->Flags & FCB_GROW_PENDING)) {
                e->FileSize = open->FileSize;
                e->FileSizeHigh = open->FileSizeHigh;
            }
        }
        ULONG offset = (used + 7) & ~7u, need = fixed + e->FileNameLength;
        if (offset + fixed > len) {
            if (!any)
                status = STATUS_BUFFER_TOO_SMALL_IO;
            break;
        }
        if (any && offset + need > len)
            break;
        PUCHAR p = out + offset;
        memset(p, 0, fixed);
        ULONG nameLen = e->FileNameLength, room = len - offset - fixed;
        if (cls == FileDirectoryInformation) {
            *(PULONG)(p + 4) = ccb->NextIndex;
            HDDFSTimestampToTime(e->CreationTime, (PLARGE_INTEGER)(p + 8));
            HDDFSTimestampToTime(e->LastAccessTime, (PLARGE_INTEGER)(p + 0x10));
            HDDFSTimestampToTime(e->LastWriteTime, (PLARGE_INTEGER)(p + 0x18));
            *(PLARGE_INTEGER)(p + 0x20) = *(PLARGE_INTEGER)(p + 0x18);
            bool isDir = e->FileAttributes & FILE_ATTRIBUTE_DIRECTORY;
            ULONGLONG size = isDir ? 0 : (ULONGLONG)e->FileSizeHigh << 32 | e->FileSize;
            *(ULONGLONG *)(p + 0x28) = size;
            *(ULONGLONG *)(p + 0x30) = (size + v->BytesPerCluster - 1) & ~(ULONGLONG)(v->BytesPerCluster - 1);
            *(PULONG)(p + 0x38) = HDDFSAttributesOut(e->FileAttributes);
            *(PULONG)(p + 0x3C) = nameLen;
        } else {
            *(PULONG)(p + 4) = ccb->NextIndex;
            *(PULONG)(p + 8) = nameLen;
        }
        if (any)
            *(PULONG)(out + lastEntry) = offset - lastEntry;
        memcpy(p + fixed, e->FileName, nameLen < room ? nameLen : room);
        lastEntry = offset;
        used = offset + fixed + (nameLen < room ? nameLen : room);
        any = true;
        ccb->NextIndex++;
        if (nameLen > room) {
            status = (NTSTATUS)0x80000005; // STATUS_BUFFER_OVERFLOW
            break;
        }
        if (single)
            break;
    }
    if (NT_SUCCESS(status) && !any)
        status = first ? (NTSTATUS)0xC000000F /*STATUS_NO_SUCH_FILE*/ : (NTSTATUS)0x80000006 /*NO_MORE_FILES*/;
    HDDFSReleaseVolume(v);
    return HDDFSComplete(Irp, status, any ? used : 0);
}

// --- Volume information

// The folder D: names when a title runs from the hard disk, held open while the title runs (null for a disc or an image). A title that asks the sector size of
// a path in it is told 2048, a DVD's, as some games require (spec/oxos_internal/25 §2).
static HDDFS_FCB *HDDFSTitleFolder;
static HANDLE HDDFSTitleFolderHandle;

// The title deleted its D: link (a dashboard such as XBMC links D: to the DVD drive instead): its folder is no disc, and reports the disk's own sector size
// again (spec/oxos_internal/25 §2).
void HDDFSForgetTitleFolder() {
    if (HDDFSTitleFolderHandle) {
        NtClose(HDDFSTitleFolderHandle);
        HDDFSTitleFolderHandle = nullptr;
    }
    HDDFSTitleFolder = nullptr;
}

void HDDFSRememberTitleFolder() {
    HDDFSForgetTitleFolder(); // the previous one (the boot self-tests call this before the title does)
    HANDLE h;
    if (!NT_SUCCESS(io::OpenFile("\\??\\D:\\", 0x0001 /*FILE_LIST_DIRECTORY*/, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, FILE_DIRECTORY_FILE,
                                 &h)))
        return;
    PFILE_OBJECT fo;
    if (NT_SUCCESS(ObReferenceObjectByHandle(h, &IoFileObjectType, (PVOID *)&fo))) {
        if (fo->DeviceObject && fo->DeviceObject->DriverObject == &HDDFSDriverObject) {
            HDDFSTitleFolder = (HDDFS_FCB *)fo->FsContext; // the open handle keeps it
        }
        ObfDereferenceObject(fo);
    }
    if (HDDFSTitleFolder)
        HDDFSTitleFolderHandle = h; // kept open on purpose, for as long as the title runs
    else
        NtClose(h);
}

static bool HDDFSInTitleFolder(PFILE_OBJECT fo) {
    for (auto f = fo ? (HDDFS_FCB *)fo->FsContext : nullptr; f && HDDFSTitleFolder; f = f->Parent) {
        if (f == HDDFSTitleFolder)
            return true;
    }
    return false;
}

static NTSTATUS NTAPI HDDFSFsdQueryVolumeInformation(PDEVICE_OBJECT DeviceObject, PIRP Irp) {
    HDDFS_VOLUME *v = HDDFSVolume(DeviceObject);
    PIO_STACK_LOCATION s = IoGetCurrentIrpStackLocation(Irp);
    auto out = (PUCHAR)Irp->UserBuffer;
    ULONG len = s->Parameters.QueryVolume.Length, info = 0;
    NTSTATUS status = STATUS_SUCCESS;
    HDDFSAcquireVolume(v);
    ULONG spc, total, free;
    HDDFSVolumeSize(v, &total, &free, &spc);
    switch (s->Parameters.QueryVolume.FsInformationClass) {
    case FileFsVolumeInformation: // {CreationTime, SerialNumber, LabelLength, SupportsObjects, Label[]}
        if (len < 18) {
            status = STATUS_INFO_LENGTH_MISMATCH;
            break;
        }
        memset(out, 0, 18);
        *(PULONG)(out + 8) = v->SerialNumber;
        info = 18;
        break;
    case FileFsSizeInformation: // {Total, Available, SectorsPerAllocationUnit, BytesPerSector}
    case FileFsFullSizeInformation: {
        bool full = s->Parameters.QueryVolume.FsInformationClass == FileFsFullSizeInformation;
        ULONG need = full ? 32 : 24;
        if (len < need) {
            status = STATUS_INFO_LENGTH_MISMATCH;
            break;
        }
        auto p = (PULONG)out;
        ULONG bps = v->SectorSize;
        if (bps < 2048 && HDDFSInTitleFolder(s->FileObject) && spc * bps % 2048 == 0) {
            spc = spc * bps / 2048;
            bps = 2048; // same cluster size, in DVD sectors
        }
        p[0] = total;
        p[1] = 0;
        p[2] = free;
        p[3] = 0;
        if (full) {
            p[4] = free;
            p[5] = 0;
            p[6] = spc;
            p[7] = bps;
        } else {
            p[4] = spc;
            p[5] = bps;
        }
        info = need;
        break;
    }
    case FileFsDeviceInformation: // {DeviceType, Characteristics}
        if (len < 8) {
            status = STATUS_INFO_LENGTH_MISMATCH;
            break;
        }
        ((PULONG)out)[0] = FILE_DEVICE_DISK;
        ((PULONG)out)[1] = 0;
        info = 8;
        break;
    case FileFsAttributeInformation: // {Attributes, MaxComponentNameLength, NameLength, Name[]}
        if (len < 12) {
            status = STATUS_INFO_LENGTH_MISMATCH;
            break;
        }
        ((PULONG)out)[0] = 2; // FILE_CASE_PRESERVED_NAMES
        ((PULONG)out)[1] = v->IsEXFAT ? HDDFS_MAX_NAME : FATX_MAX_NAME;
        { // the name: "FATX", or "exFAT" on an exFAT volume unless [storage] show_exfat_as_fatx = yes (spec/oxos_internal/05 §3.1)
            const char *name = v->IsEXFAT && !ExfatShownAsFatx ? "exFAT" : "FATX";
            ULONG nameLength = strlen(name);
            ((PULONG)out)[2] = nameLength;
            info = 12;
            if (len < 12 + nameLength) {
                status = (NTSTATUS)0x80000005; // STATUS_BUFFER_OVERFLOW: the fixed part only
                break;
            }
            memcpy(out + 12, name, nameLength);
            info = 12 + nameLength;
        }
        break;
    default:
        status = STATUS_INVALID_PARAMETER;
    }
    HDDFSReleaseVolume(v);
    return HDDFSComplete(Irp, status, info);
}

// --- Flush, device and file-system control, dismount, and the driver object
static NTSTATUS NTAPI HDDFSFsdFlushOrDeviceControl(PDEVICE_OBJECT DeviceObject, PIRP Irp) {
    // Flushing: the cache is write-through, so only the drive cache is left: pass down. Device controls on a volume handle go to the partition.
    // #790 probe 17: a flush of a file whose size is not published yet publishes it first (the drive flush the request passes down then makes the entry durable).
    PIO_STACK_LOCATION cur = IoGetCurrentIrpStackLocation(Irp);
    if (cur->MajorFunction == IRP_MJ_FLUSH_BUFFERS && cur->FileObject) {
        HDDFS_FCB *f = HDDFSFcbOf(cur->FileObject);
        if (f && (f->Flags & FCB_GROW_PENDING)) {
            HDDFS_VOLUME *v = HDDFSVolume(DeviceObject);
            HDDFSAcquireVolume(v);
            NTSTATUS published = (f->Flags & FCB_GROW_PENDING) ? HDDFSGrowPublish(v, f, HDDFS_GROW_FLUSH) : STATUS_SUCCESS;
            HDDFSReleaseVolume(v);
            if (!NT_SUCCESS(published))
                return HDDFSComplete(Irp, published);
        }
    }
    IoCopyCurrentIrpStackLocationToNext(Irp);
    return IofCallDriver(HDDFSVolume(DeviceObject)->MountTarget, Irp);
}

static NTSTATUS NTAPI HDDFSDismountVolume(PDEVICE_OBJECT DeviceObject);

// FSCTL_DISMOUNT_VOLUME (used by the utility-drive format: XAPI rewrites the FATX metadata through the volume handle, then dismounts so the next open mounts
// the new file system). The reference also accepts 0x9411C / 0x98120.
static NTSTATUS NTAPI HDDFSFsdFileSystemControl(PDEVICE_OBJECT DeviceObject, PIRP Irp) {
    if (IoGetCurrentIrpStackLocation(Irp)->Parameters.FileSystemControl.FsControlCode == FSCTL_DISMOUNT_VOLUME)
        return HDDFSComplete(Irp, HDDFSDismountVolume(DeviceObject));
    return HDDFSComplete(Irp, STATUS_INVALID_DEVICE_REQUEST);
}

// Dismount: new opens remount; the volume device goes away with its last file object.
static NTSTATUS NTAPI HDDFSDismountVolume(PDEVICE_OBJECT DeviceObject) {
    HDDFS_VOLUME *v = HDDFSVolume(DeviceObject);
    HDDFSAcquireVolume(v);
    HDDFSGrowPublishVolume(v); // files still waiting for their size are published through this mount, never later through a stale one
    HDDFSEndCall(v, STATUS_SUCCESS);
    v->Dismounted = TRUE;
    KIRQL old = KeRaiseIrqlToDpcLevel();
    if (v->MountTarget->MountedOrSelfDevice == DeviceObject)
        v->MountTarget->MountedOrSelfDevice = nullptr;
    KfLowerIrql(old);
    HDDFSReleaseVolume(v);
    IoDeleteDevice(DeviceObject);
    return STATUS_SUCCESS;
}

static void NTAPI HDDFSDeleteVolume(PDEVICE_OBJECT DeviceObject) {
    HDDFS_VOLUME *v = HDDFSVolume(DeviceObject);
    HDDFSForgetVolume(v);
    ObfDereferenceObject(v->MountTarget);
}

DRIVER_OBJECT HDDFSDriverObject = {
    nullptr,
    HDDFSDeleteVolume,
    HDDFSDismountVolume,
    {HDDFSFsdCreate, HDDFSFsdClose, HDDFSFsdReadWrite, HDDFSFsdReadWrite, HDDFSFsdQueryInformation, HDDFSFsdSetInformation, HDDFSFsdFlushOrDeviceControl,
     HDDFSFsdQueryVolumeInformation, HDDFSFsdDirectoryControl, HDDFSFsdFileSystemControl, HDDFSFsdFlushOrDeviceControl, IoInvalidDeviceRequest,
     IoInvalidDeviceRequest, HDDFSFsdCleanup}};


// Export 415, oxos_file_sectors (spec/oxos_internal/53 §8.2): the open File's place on the hard disk, as runs of absolute sectors of the whole disk, in file
// order: each cluster's sectors (HDDFSClusterOffset) from the volume's device's start on the disk, contiguous clusters merged. STATUS_BUFFER_TOO_SMALL (Count:
// the runs needed) when there are more than MaxRuns.
NTSTATUS GetFileSectors(HANDLE File, OXOS_SECTOR_RUN *Runs, ULONG MaxRuns, ULONG *Count) {
    PFILE_OBJECT fo;
    NTSTATUS status = ObReferenceObjectByHandle(File, &IoFileObjectType, (PVOID *)&fo);
    if (!NT_SUCCESS(status))
        return status;
    status = STATUS_INVALID_DEVICE_REQUEST;
    if (fo->DeviceObject && fo->DeviceObject->DriverObject == &HDDFSDriverObject && fo->FsContext) {
        HDDFS_VOLUME *v = HDDFSVolume(fo->DeviceObject);
        auto f = (HDDFS_FCB *)fo->FsContext;
        HDDFSAcquireVolume(v);
        if (!(f->Flags & (FCB_DIRECTORY | FCB_VOLUME | FCB_ROOT)) && v->TargetDevice && v->TargetDevice->DeviceExtension) {
            LONGLONG base = ((PIDE_DISK_EXTENSION)v->TargetDevice->DeviceExtension)->PartitionInformation.StartingOffset.QuadPart;
            ULONG perCluster = v->BytesPerCluster >> 9, n = 0, cluster = f->FirstCluster;
            ULONGLONG clusters = (HDDFSFileSize64(f) + v->BytesPerCluster - 1) >> v->ClusterShift;
            status = STATUS_SUCCESS;
            for (ULONGLONG i = 0; i < clusters && NT_SUCCESS(status); i++) {
                if (!HDDFSIsValidCluster(v, cluster)) {
                    status = (NTSTATUS)0xC0000102; // STATUS_FILE_CORRUPT_ERROR
                    break;
                }
                ULONGLONG sector = (ULONGLONG)(base + HDDFSClusterOffset(v, cluster)) >> 9;
                if (n && n <= MaxRuns && Runs[n - 1].FirstSector + Runs[n - 1].Sectors == sector) {
                    Runs[n - 1].Sectors += perCluster;
                } else {
                    if (n < MaxRuns) {
                        Runs[n].FirstSector = sector;
                        Runs[n].Sectors = perCluster;
                    }
                    n++;
                }
                if (i + 1 < clusters)
                    status = HDDFSNextCluster(v, f, cluster, &cluster);
            }
            *Count = n;
            if (NT_SUCCESS(status) && n > MaxRuns)
                status = STATUS_BUFFER_TOO_SMALL;
        }
        HDDFSReleaseVolume(v);
    }
    ObfDereferenceObject(fo);
    return status;
}

} // namespace xk::filesystems
