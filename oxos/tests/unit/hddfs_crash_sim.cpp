// Host test of the kernel's FATX write path against power cuts and I/O errors (#780, D-arch-277). The REAL volume.cpp, volume_fatx.cpp, directory_fatx.cpp,
// open_files.cpp and dispatch.cpp are linked (nothing of them is replaced); only what lies below them is a model: the disk (a sparse RAM image that journals
// every sector write), the 4 KB block cache, the I/O manager's share-access rules and the pool. The file system is driven through its own IRP entry points
// (HDDFSDriverObject.MajorFunction): create, read, write, set information (end of file, allocation, rename, delete), cleanup, close.
//
// What is checked:
//  * after a clean run: the disk image (an independent FATX reader, the "checker") equals the model of what the operations meant: names, sizes, bytes; no
//    damage, no leaks; the driver's free count equals the checker's recount; a fresh mount counts the same.
//  * a power cut after EVERY sector write that can change what the checker sees (the boot sector, the FAT, any directory cluster): the image at that point has no
//    damage, and a fresh mount of it works and can create a file. Damage = a chain that enters a free cluster, a cluster owned by two entries, a garbage
//    entry in a directory (the data area holds noise, as a used disk does), a size beyond the chain, a bad or looping chain, a duplicate name. Leaks (clusters
//    marked used that no entry owns) are not damage and are only counted.
//  * an I/O error at each write command (first mode: nothing written; second: the first sector written, the rest lost), the run goes on, then: no damage, and
//    the allocator still terminates (a free count that is too high must not make it spin).
//  * a directory that grows across a cluster boundary and to its limit of 4096 entries, FATX16 and FATX32, 16 KB and 128 KB clusters, a volume above 2^28
//    sectors (sparse), a full volume, the last cluster.
// Built as a 32-bit Windows console program by tools/hosttest/main.go (the kernel's structures are 32-bit); no C library.
#include <filesystems/hddfs/hddfs.h>
#include <hardware/ide/ide.h>
#include <hardware/ide/disk_stats.h>
#include <core/core.h>
#include <memory/memory.h>
#include <objects/objects.h>

using namespace xk;
using namespace xk::filesystems;

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef unsigned long long u64;
typedef long long i64;

// ---------------------------------------------------------------- C library pieces the kernel files call, and kernel32
extern "C" {
void *memcpy(void *d, const void *s, size_t n) { u8 *a = (u8 *)d; const u8 *b = (const u8 *)s; while (n--) *a++ = *b++; return d; }
void *memmove(void *d, const void *s, size_t n) {
    u8 *a = (u8 *)d; const u8 *b = (const u8 *)s;
    if (a < b) while (n--) *a++ = *b++;
    else { a += n; b += n; while (n--) *--a = *--b; }
    return d;
}
void *memset(void *d, int c, size_t n) { u8 *a = (u8 *)d; while (n--) *a++ = (u8)c; return d; }
int memcmp(const void *x, const void *y, size_t n) { const u8 *a = (const u8 *)x, *b = (const u8 *)y; while (n--) { if (*a != *b) return *a - *b; a++; b++; } return 0; }
size_t strlen(const char *s) { size_t n = 0; while (s[n]) n++; return n; }
int toupper(int c) { return c >= 'a' && c <= 'z' ? c - 32 : c; }
int strncasecmp(const char *a, const char *b, size_t n) {
    for (; n; n--, a++, b++) {
        int x = toupper((u8)*a), y = toupper((u8)*b);
        if (x != y) return x - y;
        if (!x) break;
    }
    return 0;
}
// 64-bit division for the compiler's calls (no compiler runtime here)
u64 __stdcall HostUDiv(u64 a, u64 b) { u64 q = 0, r = 0; for (int i = 63; i >= 0; i--) { r = (r << 1) | ((a >> i) & 1); if (r >= b) { r -= b; q |= 1ull << i; } } return q; }
u64 __stdcall HostURem(u64 a, u64 b) { u64 q = 0, r = 0; for (int i = 63; i >= 0; i--) { r = (r << 1) | ((a >> i) & 1); if (r >= b) { r -= b; q |= 1ull << i; } } (void)q; return r; }
__declspec(dllimport) void *__stdcall GetStdHandle(u32);
__declspec(dllimport) int __stdcall WriteFile(void *, const void *, u32, u32 *, void *);
__declspec(dllimport) void __stdcall ExitProcess(u32);
__declspec(dllimport) u32 __stdcall GetTickCount();
__declspec(dllimport) void __stdcall Sleep(u32);
__declspec(dllimport) void *__stdcall AddVectoredExceptionHandler(u32, long(__stdcall *)(void *));
__declspec(dllimport) void *__stdcall CreateThread(void *, u32, u32(__stdcall *)(void *), void *, u32, u32 *);
}

static void out(const char *s) { u32 n = 0, w; while (s[n]) n++; WriteFile(GetStdHandle((u32)-11), s, n, &w, nullptr); }
static void outn(const char *label, u64 v) {
    char b[24]; int i = 23; b[i] = 0; if (!v) b[--i] = '0'; while (v) { b[--i] = (char)('0' + v % 10); v /= 10; }
    out(label); out(b + i); out("\n");
}
static void outhex(const char *label, u64 v) {
    char b[20]; int i = 19; b[i] = 0; if (!v) b[--i] = '0'; while (v) { b[--i] = "0123456789abcdef"[v & 15]; v >>= 4; }
    out(label); out(b + i); out("\n");
}

static int failures;
static const char *gCfgName = "", *gScnName = "";
static u32 gCtxA, gCtxB; // what the current loop is doing (printed with a failure)
#define CHECK(c, label) do { if (!(c)) { failures++; if (failures < 120) { out("FAIL "); out(gCfgName); out(" / "); out(gScnName); out(": " label); outn(" (line ", __LINE__); outn("   ctx ", gCtxA); outn("   ctx2 ", gCtxB); } } } while (0)

// ---------------------------------------------------------------- the PM timer and a watchdog (a spinning allocator would hang the test)
static u32 pmTimer;
extern "C" unsigned long HostPmTimer() { return pmTimer += 100; }
static volatile u32 wdDeadline; // GetTickCount value after which the test is declared hung; 0 = off
static u32 __stdcall WatchdogThread(void *) {
    for (;;) {
        Sleep(200);
        u32 d = wdDeadline;
        if (d && (int)(GetTickCount() - d) > 0) {
            out("FAIL "); out(gCfgName); out(" / "); out(gScnName); out(": the driver does not return (a loop without an end while it holds the volume lock)\n");
            outn("   ctx ", gCtxA);
            out("failures: hung\nFAIL\n");
            ExitProcess(1);
        }
    }
}
struct ExRec { u32 Code, Flags; void *Next; void *Address; u32 NumParams; u32 Info[15]; };
struct ExPtrs { ExRec *Rec; void *Ctx; };
static long __stdcall OnException(void *p) {
    ExRec *r = ((ExPtrs *)p)->Rec;
    if (r->Code >= 0xC0000000u) {
        out("CRASH in "); out(gCfgName); out(" / "); out(gScnName); outhex(": code ", r->Code); outhex("   at ", (u64)(__UINTPTR_TYPE__)r->Address);
        outhex("   address touched ", r->Info[1]); outn("   ctx ", gCtxA);
        out("FAIL\n"); ExitProcess(3);
    }
    return 0;
}
static void armWatchdog(u32 ms) { wdDeadline = GetTickCount() + ms; }
static void disarmWatchdog() { wdDeadline = 0; }

// ---------------------------------------------------------------- pool (reset for every run)
static u8 heapMem[48u << 20];
static u32 heapTop;
static u8 *freeList[28];
static void heapReset() { heapTop = 0; for (auto &f : freeList) f = nullptr; }
static void *halloc(u32 n) {
    u32 c = 5; while ((1u << c) < n + 16) c++;
    u8 *p = freeList[c];
    if (p) { freeList[c] = *(u8 **)(p + 16); memset(p + 16, 0, (1u << c) - 16); return p + 16; }
    if (heapTop + (1u << c) > sizeof heapMem) return nullptr;
    p = heapMem + heapTop; heapTop += 1u << c;
    *(u32 *)p = c;
    memset(p + 16, 0, (1u << c) - 16);
    return p + 16;
}
static void hfree(void *q) {
    if (!q) return;
    u8 *p = (u8 *)q - 16; u32 c = *(u32 *)p;
    *(u8 **)(p + 16) = freeList[c]; freeList[c] = p;
}

// ---------------------------------------------------------------- sparse disk image (4 KB blocks; unwritten data area = noise, everything else zero)
constexpr u32 SB = 4096, MAXB = 8192, HASHN = 16384;
static u64 gDataStart; // bytes below this offset default to zero, the data area to noise
static u8 noiseByte(u64 a) {
    u32 x = (u32)a * 2654435761u ^ (u32)(a >> 32) * 40503u ^ 0x9E3779B9u;
    x ^= x >> 15; x *= 2246822519u; x ^= x >> 13;
    u8 b = (u8)(x % 253 + 1);
    return b == 0xE5 ? 0xE6 : b;
}
struct Store {
    u32 n;
    u32 blk[MAXB];
    u32 hash[HASHN]; // index + 1
    u8 data[MAXB][SB];
    void clear() { n = 0; memset(hash, 0, sizeof hash); }
    int find(u32 b) const { for (u32 h = (b * 2654435761u) >> 18; ; h = (h + 1) & (HASHN - 1)) { if (!hash[h]) return -1; if (blk[hash[h] - 1] == b) return (int)(hash[h] - 1); } }
    u8 *ensure(u32 b, bool fill = true) {
        int i = find(b);
        if (i >= 0) return data[i];
        if (n == MAXB) { out("FAIL: sparse image full\n"); ExitProcess(2); }
        i = (int)n++; blk[i] = b;
        u32 h = (b * 2654435761u) >> 18; while (hash[h]) h = (h + 1) & (HASHN - 1);
        hash[h] = (u32)i + 1;
        u64 base = (u64)b * SB;
        if (fill) for (u32 k = 0; k < SB; k++) data[i][k] = base + k < gDataStart ? 0 : noiseByte(base + k);
        return data[i];
    }
    void read(u64 off, u32 len, void *buf) const {
        u8 *o = (u8 *)buf;
        while (len) {
            u32 b = (u32)(off >> 12), w = (u32)off & (SB - 1), n2 = SB - w < len ? SB - w : len;
            int i = find(b);
            if (i >= 0) memcpy(o, data[i] + w, n2);
            else { u64 base = (u64)b * SB; for (u32 k = 0; k < n2; k++) o[k] = base + w + k < gDataStart ? 0 : noiseByte(base + w + k); }
            o += n2; off += n2; len -= n2;
        }
    }
    void write(u64 off, u32 len, const void *buf) {
        const u8 *o = (const u8 *)buf;
        while (len) {
            u32 b = (u32)(off >> 12), w = (u32)off & (SB - 1), n2 = SB - w < len ? SB - w : len;
            memcpy(ensure(b) + w, o, n2);
            o += n2; off += n2; len -= n2;
        }
    }
    void copyFrom(const Store &s) {
        clear();
        for (u32 i = 0; i < s.n; i++) { memcpy(ensure(s.blk[i], false), s.data[i], SB); }
    }
};
static Store live, baseS, replayS, tmpS;

// ---------------------------------------------------------------- the disk device model
constexpr u32 JMAX = 90000;
struct JEnt { u64 off; u32 cmd, op; u8 d[512]; };
static u32 gOpNo;
static char gOpText[8192][64]; // what request each journal entry belongs to (printed with a failure)
static char gWhat[48];
static void setWhat(const char *kind, const char *a, const char *b = "") {
    const char *parts[5] = {kind, " ", a, " ", b};
    u32 n = 0;
    for (const char *p : parts) for (; *p && n < 46; p++) gWhat[n++] = *p;
    gWhat[n] = 0;
}
static JEnt jr[JMAX];
// Flush mode (the game partition: hddfs.h HDDFSBarrier): the drive flushes (IRP_MJ_FLUSH_BUFFERS) are journalled as the number of sector writes before them. A
// write is only safe once a flush that follows it has finished; until then the drive may have put it on the disk or not, in any order.
constexpr u32 FMAX = 20000;
static u32 jflush[FMAX], nflush;
static u32 opFlush[8192]; // flushes per request (gOpNo)
static bool gFlushMode;   // the volume mounted is the game's partition (partition 1, H720Game.GamePart): barriers and end-of-call flushes on
static u32 nj;
static struct {
    Store *s;
    u64 bytes;
    bool journal;
    u32 cmdNo, reads;
    int failCmd, failMode;
    bool failed;
    u32 failOp;
} D;
static NTSTATUS gDiskStatusLast;

extern "C" NTSTATUS NTAPI IoSynchronousFsdRequest(ULONG Major, PDEVICE_OBJECT, PVOID Buffer, ULONG Length, PLARGE_INTEGER Offset) {
    if (Major == IRP_MJ_FLUSH_BUFFERS) { // a command like any other for the error injection: it can fail, and then nothing is known to be on the disk
        CHECK(gFlushMode, "a flush on a volume that is not the game's partition");
        CHECK(Buffer == nullptr && Length == 0, "a flush carries no data");
        u32 cmd = D.cmdNo++;
        if ((int)cmd == D.failCmd) { D.failed = true; D.failOp = gOpNo; return STATUS_IO_DEVICE_ERROR; }
        if (D.journal && nflush < FMAX) jflush[nflush++] = nj;
        if (gOpNo < 8192) opFlush[gOpNo]++;
        return STATUS_SUCCESS;
    }
    u64 off = (u64)Offset->QuadPart;
    CHECK(!(off & 511) && !(Length & 511) && Length, "disk command not whole sectors");
    CHECK(off + Length <= D.bytes, "disk command past the partition");
    CHECK(Buffer != nullptr, "disk command without a buffer");
    if (Major == IRP_MJ_READ) {
        D.reads++;
        D.s->read(off, Length, Buffer);
        return STATUS_SUCCESS;
    }
    u32 cmd = D.cmdNo++;
    u32 sectors = Length >> 9;
    if ((int)cmd == D.failCmd) {
        D.failed = true;
        D.failOp = gOpNo;
        if (D.failMode == 1) { // the first sector reached the disk
            if (D.journal && nj < JMAX) { jr[nj].off = off; jr[nj].cmd = cmd; jr[nj].op = gOpNo; memcpy(jr[nj].d, Buffer, 512); nj++; }
            D.s->write(off, 512, Buffer);
        }
        return STATUS_IO_DEVICE_ERROR;
    }
    for (u32 i = 0; i < sectors; i++) {
        if (D.journal) {
            if (nj == JMAX) { out("FAIL: journal full\n"); ExitProcess(2); }
            jr[nj].off = off + i * 512ull; jr[nj].cmd = cmd; jr[nj].op = gOpNo; memcpy(jr[nj].d, (u8 *)Buffer + i * 512, 512); nj++;
        }
        D.s->write(off + i * 512ull, 512, (u8 *)Buffer + i * 512);
    }
    return STATUS_SUCCESS;
}

static DEVICE_OBJECT gTarget;
extern "C" NTSTATUS NTAPI IoSynchronousDeviceIoControlRequest(ULONG Code, PDEVICE_OBJECT, PVOID, ULONG, PVOID Out, ULONG, PULONG, BOOLEAN) {
    if (Code == IOCTL_DISK_GET_DRIVE_GEOMETRY) {
        auto g = (PDISK_GEOMETRY)Out;
        memset(g, 0, sizeof *g);
        g->BytesPerSector = 512;
        g->Cylinders.QuadPart = (LONGLONG)(D.bytes >> 9);
        return STATUS_SUCCESS;
    }
    if (Code == IOCTL_DISK_GET_PARTITION_INFO) {
        auto p = (PPARTITION_INFORMATION)Out;
        memset(p, 0, sizeof *p);
        p->PartitionLength.QuadPart = (LONGLONG)D.bytes;
        p->PartitionNumber = 1; // E:, the game's partition when gFlushMode is on
        return STATUS_SUCCESS;
    }
    return STATUS_INVALID_PARAMETER;
}
extern "C" NTSTATUS NTAPI IoCreateDevice(PDRIVER_OBJECT Driver, ULONG ExtSize, POBJECT_STRING, ULONG Type, BOOLEAN, PDEVICE_OBJECT *Out) {
    auto d = (PDEVICE_OBJECT)halloc(sizeof(DEVICE_OBJECT) + ExtSize);
    if (!d) return STATUS_INSUFFICIENT_RESOURCES;
    d->DriverObject = Driver;
    d->DeviceExtension = (u8 *)d + sizeof(DEVICE_OBJECT);
    d->DeviceType = (UCHAR)Type;
    d->StackSize = 1;
    d->Flags = DO_DEVICE_INITIALIZING;
    *Out = d;
    return STATUS_SUCCESS;
}
extern "C" void NTAPI IoDeleteDevice(PDEVICE_OBJECT) {}

// ---------------------------------------------------------------- the block cache (16 pages, as the kernel boots with)
struct CSlot { u64 off; bool valid; u32 maps; u32 age; u8 data[SB]; };
static CSlot cache[16];
static u32 cacheClock;
namespace xk::filesystems {
NTSTATUS MapCacheBuffer(FSCACHE_EXTENSION *, LONGLONG Offset, BOOLEAN, PVOID *Buffer) {
    u64 blk = (u64)Offset & ~(u64)(SB - 1);
    CSlot *pick = nullptr;
    for (auto &c : cache) if (c.valid && c.off == blk) { pick = &c; break; }
    if (!pick) {
        for (auto &c : cache) if (!c.maps && (!pick || !c.valid || (pick->valid && c.age < pick->age))) { pick = &c; if (!c.valid) break; }
        if (!pick) return (NTSTATUS)0xC0000017;
        LARGE_INTEGER o; o.QuadPart = (LONGLONG)blk;
        NTSTATUS st = IoSynchronousFsdRequest(IRP_MJ_READ, nullptr, pick->data, SB, &o);
        if (!NT_SUCCESS(st)) return st;
        pick->off = blk; pick->valid = true;
    }
    pick->maps++; pick->age = ++cacheClock;
    *Buffer = pick->data + ((u64)Offset - blk);
    return STATUS_SUCCESS;
}
void UnmapCacheBuffer(PVOID p) {
    for (auto &c : cache) if ((u8 *)p >= c.data && (u8 *)p < c.data + SB) { CHECK(c.maps, "unmap of an unmapped block"); c.maps--; return; }
    CHECK(false, "unmap of a pointer that is no cache block");
}
void InvalidateCacheRange(FSCACHE_EXTENSION *, LONGLONG Offset, ULONG Length) {
    for (auto &c : cache) if (c.valid && c.off + SB > (u64)Offset && c.off < (u64)Offset + Length) c.valid = false;
}
void InvalidateCacheDevice(FSCACHE_EXTENSION *) { for (auto &c : cache) c.valid = false; }
} // namespace xk::filesystems
static void cacheReset() { for (auto &c : cache) { c.valid = false; c.maps = 0; } cacheClock = 0; }

static bool gSweeperStuck; static u32 gSweeperWaits; // the shutdown publish's wait for the sweeper (see KeWaitForSingleObject below)
// ---------------------------------------------------------------- the rest of what the three files import
extern "C" {
PVOID NTAPI ExAllocatePoolWithTag(SIZE_T n, ULONG) { return halloc(n); }
void NTAPI ExFreePool(PVOID p) { hfree(p); }
void NTAPI KeEnterCriticalRegion() {}
void NTAPI KeLeaveCriticalRegion() {}
void NTAPI KeInitializeEvent(PKEVENT, EVENT_TYPE, BOOLEAN) {}
LONG NTAPI KeSetEvent(PKEVENT, LONG, BOOLEAN) { return 0; }
// The lock waits only when somebody holds it against the caller: in this one-thread test that is a lock taken twice (the wait would never end).
// A wait with a timeout is the shutdown publish waiting for the sweeper's answer (volume.cpp HDDFSPublishAll): the sweeper's work is done right here, or the
// wait times out (gSweeperStuck: the sweeper is blocked on a stuck lock or drive).
NTSTATUS NTAPI KeWaitForSingleObject(PVOID, KWAIT_REASON, KPROCESSOR_MODE, BOOLEAN, PLARGE_INTEGER timeout) {
    if (timeout) {
        gSweeperWaits++;
        if (gSweeperStuck) return STATUS_TIMEOUT;
        HDDFSPublishPending(true);
        return STATUS_SUCCESS;
    }
    CHECK(false, "the volume lock is taken twice (the second wait would never end)");
    return STATUS_SUCCESS;
}
void NTAPI KeQuerySystemTime(PLARGE_INTEGER t) { static LONGLONG n; t->QuadPart = 0x01DB000000000000ll + (n += 10000000); }
void NTAPI RtlTimeToTimeFields(PLARGE_INTEGER, PTIME_FIELDS f) { f->Year = 2026; f->Month = 12; f->Day = 12; f->Hour = 12; f->Minute = 0; f->Second = 0; f->Milliseconds = 0; f->Weekday = 0; }
BOOLEAN NTAPI RtlTimeFieldsToTime(PTIME_FIELDS, PLARGE_INTEGER t) { t->QuadPart = 0x01DB000000000000ll; return TRUE; }
KIRQL NTAPI KeRaiseIrqlToDpcLevel() { return 0; }
void FASTCALL KfLowerIrql(KIRQL) {}
void FASTCALL KiUnlockDispatcherDatabase(KIRQL) {}
PKTHREAD NTAPI KeGetCurrentThread() { return nullptr; }
KIRQL NTAPI KeGetCurrentIrql() { return 0; }
NTSTATUS NTAPI KeDelayExecutionThread(KPROCESSOR_MODE, BOOLEAN, PLARGE_INTEGER) { return STATUS_SUCCESS; } // the sweeper thread never runs here: the test calls its sweep
void FASTCALL ObfDereferenceObject(PVOID) {}
void FASTCALL ObfReferenceObject(PVOID) {}
NTSTATUS NTAPI ObReferenceObjectByHandle(HANDLE, POBJECT_TYPE, PVOID *) { return STATUS_INVALID_PARAMETER; }
NTSTATUS NTAPI NtClose(HANDLE) { return STATUS_SUCCESS; }
OBJECT_TYPE IoFileObjectType;
NTSTATUS NTAPI IoInvalidDeviceRequest(PDEVICE_OBJECT, PIRP) { return STATUS_INVALID_DEVICE_REQUEST; }
NTSTATUS FASTCALL IofCallDriver(PDEVICE_OBJECT, PIRP) { return STATUS_INVALID_DEVICE_REQUEST; }
void FASTCALL IofCompleteRequest(PIRP, CCHAR) {}

// The I/O manager's share-access rules (NT's).
void NTAPI IoSetShareAccess(ACCESS_MASK Access, ULONG Share, PFILE_OBJECT fo, PSHARE_ACCESS sa) {
    bool r = (Access & (FILE_READ_DATA | FILE_EXECUTE)) != 0, w = (Access & (FILE_WRITE_DATA | FILE_APPEND_DATA)) != 0, d = (Access & DELETE) != 0;
    fo->ReadAccess = r; fo->WriteAccess = w; fo->DeleteAccess = d;
    fo->SharedRead = (Share & FILE_SHARE_READ) != 0; fo->SharedWrite = (Share & FILE_SHARE_WRITE) != 0; fo->SharedDelete = (Share & FILE_SHARE_DELETE) != 0;
    memset(sa, 0, sizeof *sa);
    if (r || w || d) {
        sa->OpenCount = 1; sa->Readers = r; sa->Writers = w; sa->Deleters = d;
        sa->SharedRead = r && fo->SharedRead; sa->SharedWrite = w && fo->SharedWrite; sa->SharedDelete = d && fo->SharedDelete;
    }
}
NTSTATUS NTAPI IoCheckShareAccess(ACCESS_MASK Access, ULONG Share, PFILE_OBJECT fo, PSHARE_ACCESS sa, BOOLEAN Update) {
    bool r = (Access & (FILE_READ_DATA | FILE_EXECUTE)) != 0, w = (Access & (FILE_WRITE_DATA | FILE_APPEND_DATA)) != 0, d = (Access & DELETE) != 0;
    bool sr = (Share & FILE_SHARE_READ) != 0, sw = (Share & FILE_SHARE_WRITE) != 0, sd = (Share & FILE_SHARE_DELETE) != 0;
    fo->ReadAccess = r; fo->WriteAccess = w; fo->DeleteAccess = d; fo->SharedRead = sr; fo->SharedWrite = sw; fo->SharedDelete = sd;
    if (r || w || d) {
        if ((r && sa->OpenCount != sa->SharedRead) || (w && sa->OpenCount != sa->SharedWrite) || (d && sa->OpenCount != sa->SharedDelete) ||
            (sa->Readers && !sr) || (sa->Writers && !sw) || (sa->Deleters && !sd))
            return (NTSTATUS)0xC0000043;
        if (Update) { sa->OpenCount++; sa->Readers += r; sa->Writers += w; sa->Deleters += d; sa->SharedRead += r && sr; sa->SharedWrite += w && sw; sa->SharedDelete += d && sd; }
    }
    return STATUS_SUCCESS;
}
void NTAPI IoRemoveShareAccess(PFILE_OBJECT fo, PSHARE_ACCESS sa) {
    if (fo->ReadAccess || fo->WriteAccess || fo->DeleteAccess) {
        sa->OpenCount--; sa->Readers -= fo->ReadAccess; sa->Writers -= fo->WriteAccess; sa->Deleters -= fo->DeleteAccess;
        sa->SharedRead -= fo->ReadAccess && fo->SharedRead; sa->SharedWrite -= fo->WriteAccess && fo->SharedWrite; sa->SharedDelete -= fo->DeleteAccess && fo->SharedDelete;
    }
}
}
namespace xk::io {
NTSTATUS OpenFile(const char *, ACCESS_MASK, ULONG, ULONG, HANDLE *) { return STATUS_INVALID_PARAMETER; }
}
namespace xk::hardware::ide { H720_DISK_STATS H720Stats; H720_GAME_STATUS H720Game; } // FloorOn stays 0 here: the lock's priority floor has its own test (priority_floor_sim)
namespace xk::core {
ULONG FloorEnter(PKTHREAD, SCHAR) { return 0; }
ULONG FloorEnsure(PKTHREAD, SCHAR) { return 0; }
void FloorLeave(PKTHREAD) {}
}
namespace xk::filesystems {
bool EXFATClusterFree(HDDFS_VOLUME *, ULONG, NTSTATUS *) { return false; }
bool EXFATMayAllocate(HDDFS_VOLUME *, ULONG) { return true; }
NTSTATUS EXFATMakeChain(HDDFS_VOLUME *, HDDFS_FCB *) { return STATUS_SUCCESS; }
NTSTATUS EXFATMarkCluster(HDDFS_VOLUME *, ULONG, bool) { return STATUS_SUCCESS; }
NTSTATUS EXFATVolumeTransfer(HDDFS_VOLUME *, PIRP) { return STATUS_INVALID_DEVICE_REQUEST; }
void EXFATVolumeSize(HDDFS_VOLUME *, ULONG *, ULONG *, ULONG *) {}
}

// ---------------------------------------------------------------- volumes: configuration, format, geometry
namespace xk::core { PKTHREAD CreateSystemThread(void(NTAPI *)(PVOID), PVOID, ULONG, LONG) { return (PKTHREAD)1; } } // the sweeper thread is not run in this one-thread test
struct Cfg { const char *name; u64 bytes; u32 cs; bool big; };
static const Cfg cfgs[] = {
    {"FATX16 16K", 4ull << 20, 16384, false},
    {"FATX16 128K", 16ull << 20, 131072, false},
    {"FATX32 16K", 1100ull << 20, 16384, true},
    {"FATX32 128K", 8700ull << 20, 131072, true},
    {"FATX32 128K, 2^28+ sectors", ((1ull << 28) + 8192) * 512, 131072, true},
};
struct Geo { u64 fatOff, dataOff; u32 shift, fes, ncl, cs; };
static Geo G;

static void computeGeo(const Cfg &c) {
    G.cs = c.cs; G.shift = 0; while ((1u << G.shift) < c.cs) G.shift++;
    u32 entries = (u32)(c.bytes >> G.shift) + 1;
    G.fes = entries < 0xFFF0 ? 1 : 2;
    u64 fat = (((u64)entries << G.fes) + 4095) & ~4095ull;
    G.fatOff = 4096; G.dataOff = 4096 + fat;
    G.ncl = (u32)((c.bytes - 4096 - fat) >> G.shift);
    gDataStart = G.dataOff;
}
static void put32(u8 *p, u32 v) { p[0] = (u8)v; p[1] = (u8)(v >> 8); p[2] = (u8)(v >> 16); p[3] = (u8)(v >> 24); }
static u32 get32(const u8 *p) { return p[0] | p[1] << 8 | p[2] << 16 | (u32)p[3] << 24; }
static void fatPut(Store &s, u32 c, u32 v) {
    u8 b[4];
    if (G.fes == 1) { b[0] = (u8)v; b[1] = (u8)(v >> 8); s.write(G.fatOff + ((u64)c << 1), 2, b); }
    else { put32(b, v); s.write(G.fatOff + ((u64)c << 2), 4, b); }
}
static u32 fatGet(const Store &s, u32 c) {
    u8 b[4];
    if (G.fes == 1) { s.read(G.fatOff + ((u64)c << 1), 2, b); u32 e = b[0] | b[1] << 8; return e >= 0xFFF0 ? e | 0xFFFF0000 : e; }
    s.read(G.fatOff + ((u64)c << 2), 4, b);
    return get32(b);
}
static u64 clOff(u32 c) { return G.dataOff + ((u64)(c - 1) << G.shift); }
static void fillFF(Store &s, u32 c) { static u8 ff[4096]; memset(ff, 0xFF, sizeof ff); for (u32 o = 0; o < G.cs; o += 4096) s.write(clOff(c) + o, 4096, ff); }

// A new formatted volume of the configuration in s, with `pre` entries (files f0..f<pre-1>, no data) already in the root directory.
static void formatImage(Store &s, const Cfg &c, u32 pre) {
    computeGeo(c);
    s.clear();
    u8 boot[16] = {};
    memcpy(boot, "FATX", 4); put32(boot + 4, 0x12345678); put32(boot + 8, c.cs >> 9); put32(boot + 12, 1);
    s.write(0, 16, boot);
    fatPut(s, 0, G.fes == 1 ? 0xFFF8 : 0xFFFFFFF8);
    fatPut(s, 1, G.fes == 1 ? 0xFFFF : 0xFFFFFFFF);
    fillFF(s, 1);
    u32 per = c.cs / 64, clusters = pre ? (pre + per - 1) / per : 1, last = 1;
    for (u32 k = 1; k < clusters; k++) { u32 n = k + 1; fatPut(s, last, n); fatPut(s, n, G.fes == 1 ? 0xFFFF : 0xFFFFFFFF); fillFF(s, n); last = n; }
    for (u32 i = 0; i < pre; i++) {
        u8 e[64]; memset(e, 0, 64);
        char nm[16]; u32 n = 0, v = i; char t[12]; int tl = 0; do { t[tl++] = (char)('0' + v % 10); v /= 10; } while (v);
        nm[n++] = 'f'; while (tl) nm[n++] = t[--tl];
        e[0] = (u8)n; e[1] = 0x20; memset(e + 2, 0xFF, 42); memcpy(e + 2, nm, n);
        put32(e + 44, 0); put32(e + 48, 0); put32(e + 52, 0x4C000000 | i); put32(e + 56, 0x4C000000); put32(e + 60, 0x4C000000);
        u32 cl = 1; { u32 q = i / per; while (q--) cl = fatGet(s, cl); }
        s.write(clOff(cl) + (u64)(i % per) * 64, 64, e);
    }
}

// ---------------------------------------------------------------- the checker: an independent FATX reader of an image
struct Found { char path[100]; u32 size, first; u8 dir; };
static Found found[8192];
static u32 nfound;
struct Rep {
    u32 intoFree, crossLink, garbage, sizeBeyond, badChain, dupName, dirNoChain;
    u32 leaks, freeCount, nonzero, files, dirs;
    u32 lostDir, dirAsFile; // only with trackDirs (a run of images in time order): a folder with files in it lost its entry but not its clusters / its first cluster now belongs to a file
    char first[120];
    u32 dirDamage() const { return lostDir + dirAsFile; }
    u32 damage() const { return intoFree + crossLink + garbage + sizeBeyond + badChain + dupName + dirNoChain; }
};
constexpr u32 CMAX = 1u << 21;
static u32 stampArr[CMAX], ownerArr[CMAX], dirStamp[CMAX];
static u32 gen = 1, dirGen = 1, ownerCtr;
static Rep R;
static u64 dupTab[8][16384]; static u32 dupGen[8][16384], dupCur[8]; // one set of names per directory depth (a walk recurses into subdirectories)

static void note(const char *what, const char *path) {
    if (R.first[0]) return;
    u32 i = 0; for (; what[i] && i < 60; i++) R.first[i] = what[i];
    R.first[i++] = ' ';
    for (u32 k = 0; path[k] && i < 118; k++) R.first[i++] = path[k];
    R.first[i] = 0;
}
static bool validName(const u8 *n, u32 len) {
    if (len < 1 || len > 42) return false;
    for (u32 i = 0; i < len; i++) { u8 c = n[i]; if (c < 0x20 || c > 0x7E) return false; for (const char *b = "\"*/:<>?\\|"; *b; b++) if (c == (u8)*b) return false; }
    return true;
}
// Follow a chain from `first`; marks owner; returns its length in *len, false if it is damaged. cl[] gets the first 64 clusters.
static bool walkChain(const Store &s, u32 first, u32 owner, u32 *len, u32 *cl, const char *path) {
    u32 c = first, n = 0;
    for (;;) {
        if (c < 1 || c > G.ncl) { R.badChain++; note("chain leaves the volume:", path); return false; }
        if (stampArr[c] == gen) {
            if (ownerArr[c] != owner) { R.crossLink++; note("cluster owned by two entries:", path); } else { R.badChain++; note("chain loops:", path); }
            return false;
        }
        stampArr[c] = gen; ownerArr[c] = owner;
        u32 v = fatGet(s, c);
        if (v == 0) { R.intoFree++; note("chain enters a free cluster:", path); return false; }
        if (n < 64 && cl) cl[n] = c;
        n++;
        if (v >= 0xFFFFFFF8) break;
        if (v == 0xFFFFFFF7) { R.badChain++; note("chain reaches a bad cluster:", path); return false; }
        c = v;
        if (n > G.ncl) { R.badChain++; note("chain loops:", path); return false; }
    }
    *len = n;
    return true;
}
// "A folder became a file" (review F2): across a run of images in time order (trackDirs) every folder seen with entries in it must stay reachable as a folder, or
// be freed; and no file may ever own a folder's first cluster. Cur = the folders of the image just walked, Prev = those of the one before.
struct DirSeen { u32 first, entries; };
static bool trackDirs;
static DirSeen prevDirs[256], curDirs[256];
static u32 nPrevDirs, nCurDirs;
static void walkDir(const Store &s, u32 first, const char *path, u32 depth) {
    u32 cl[64], len = 0;
    u32 owner = ++ownerCtr;
    int seenAt = -1;
    if (trackDirs && nCurDirs < 256) { seenAt = (int)nCurDirs++; curDirs[seenAt] = {first, 0}; }
    if (!walkChain(s, first, owner, &len, cl, path)) return;
    if (len > 64) { R.badChain++; note("directory chain too long:", path); return; }
    dupCur[depth]++;
    for (u32 k = 0; k < len; k++) dirStamp[cl[k]] = dirGen;
    for (u32 k = 0; k < len; k++) {
        for (u32 i = 0; i < G.cs / 64; i++) {
            u8 e[64];
            s.read(clOff(cl[k]) + (u64)i * 64, 64, e);
            if (e[0] == 0 || e[0] == 0xFF) goto endOfDir;
            if (e[0] == 0xE5) continue;
            char full[100]; { u32 p = 0; for (; path[p] && p < 60; p++) full[p] = path[p]; if (p > 1) full[p++] = '\\'; for (u32 q = 0; q < e[0] && q < 42 && p < 99; q++) full[p++] = (char)e[2 + q]; full[p] = 0; }
            if (!validName(e + 2, e[0])) { R.garbage++; note("garbage entry in", path); continue; }
            u64 h = 1469598103934665603ull; for (u32 q = 0; q < e[0]; q++) { u8 ch = e[2 + q]; if (ch >= 'a' && ch <= 'z') ch -= 32; h = (h ^ ch) * 1099511628211ull; }
            { u32 x = (u32)(h >> 20) & 16383; bool dup = false; for (;; x = (x + 1) & 16383) { if (dupGen[depth][x] != dupCur[depth]) { dupGen[depth][x] = dupCur[depth]; dupTab[depth][x] = h; break; } if (dupTab[depth][x] == h) { dup = true; break; } } if (dup) { R.dupName++; note("duplicate name:", full); } }
            u32 fc = get32(e + 44), size = get32(e + 48);
            bool isDir = (e[1] & 0x10) != 0;
            if (seenAt >= 0) curDirs[seenAt].entries++;
            if (trackDirs && !isDir && fc) for (u32 q = 0; q < nPrevDirs; q++) if (prevDirs[q].first == fc) { R.dirAsFile++; note("a folder became a file:", full); }
            if (nfound < 8192) { Found &f = found[nfound++]; u32 p = 0; for (; full[p]; p++) f.path[p] = full[p]; f.path[p] = 0; f.size = size; f.first = fc; f.dir = isDir; }
            if (isDir) {
                R.dirs++;
                if (!fc) { R.dirNoChain++; note("directory without a cluster:", full); continue; }
                if (depth < 6) walkDir(s, fc, full, depth + 1);
            } else {
                R.files++;
                if (!fc) { if (size) { R.sizeBeyond++; note("size without a chain:", full); } continue; }
                u32 l = 0;
                if (walkChain(s, fc, ++ownerCtr, &l, nullptr, full) && (u64)l * G.cs < size) { R.sizeBeyond++; note("size beyond the chain:", full); }
            }
        }
    }
endOfDir:;
}
static const Rep &check(const Store &s) {
    memset(&R, 0, sizeof R);
    gen++; dirGen++; nfound = 0; nCurDirs = 0;
    u8 boot[16]; s.read(0, 16, boot);
    if (memcmp(boot, "FATX", 4)) { R.garbage++; note("boot sector", ""); return R; }
    walkDir(s, 1, "\\", 0);
    if (trackDirs) {
        for (u32 q = 0; q < nPrevDirs; q++) {
            bool still = false;
            for (u32 z = 0; z < nCurDirs; z++) if (curDirs[z].first == prevDirs[q].first) still = true;
            if (!still && prevDirs[q].entries && prevDirs[q].first >= 1 && prevDirs[q].first <= G.ncl && fatGet(s, prevDirs[q].first) != 0) { R.lostDir++; note("a folder with files in it lost its entry, its clusters stay:", ""); }
        }
        nPrevDirs = nCurDirs; for (u32 z = 0; z < nCurDirs; z++) prevDirs[z] = curDirs[z];
    }
    // recount over the FAT blocks that exist (absent blocks are zero = free)
    u64 fatEnd = G.fatOff + ((u64)(G.ncl + 1) << G.fes);
    u32 nonzero = 0;
    for (u32 i = 0; i < s.n; i++) {
        u64 b0 = (u64)s.blk[i] * SB;
        if (b0 + SB <= G.fatOff || b0 >= fatEnd) continue;
        for (u32 k = 0; k < SB; k += 1u << G.fes) {
            u64 at = b0 + k;
            if (at < G.fatOff || at >= fatEnd) continue;
            u32 c = (u32)((at - G.fatOff) >> G.fes);
            if (c < 1 || c > G.ncl) continue;
            u32 v = G.fes == 1 ? (s.data[i][k] | s.data[i][k + 1] << 8) : get32(&s.data[i][k]);
            if (v) { nonzero++; if (stampArr[c] != gen) R.leaks++; }
        }
    }
    R.nonzero = nonzero; R.freeCount = G.ncl - nonzero;
    return R;
}

// ---------------------------------------------------------------- the model of what the operations meant (clean runs)
struct MF { char path[80]; u8 used, isDir, pending; u32 size, open; };
constexpr u32 MFN = 40;
static MF mf[MFN];
static u8 mdata[16][1u << 20];
static int mfOf(const char *path) { for (u32 i = 0; i < MFN; i++) if (mf[i].used && !mf[i].pending && !strncasecmp(mf[i].path, path, 80)) return (int)i; return -1; }
static int mfNew(const char *path, bool dir) {
    for (u32 i = 0; i < MFN; i++) if (!mf[i].used) { memset(&mf[i], 0, sizeof mf[i]); mf[i].used = 1; mf[i].isDir = dir; u32 k = 0; for (; path[k] && k < 79; k++) mf[i].path[k] = path[k]; return (int)i; }
    return -1;
}

// ---------------------------------------------------------------- driving the file system through its IRP entry points
struct Rq { IRP irp; IO_STACK_LOCATION st[2]; };
struct Hd { FILE_OBJECT fo; u8 used; int m; };
static Hd hd[40];
static PDEVICE_OBJECT gDev;
static HDDFS_VOLUME *gV;
static u32 opFails; // operations that returned an error in this run (the model only holds for runs without any)
static bool modelOn;

static void rqInit(Rq &r, u8 major, PFILE_OBJECT fo) {
    memset(&r, 0, sizeof r);
    r.irp.Tail.Overlay.CurrentStackLocation = &r.st[1];
    r.st[1].MajorFunction = major;
    r.st[1].FileObject = fo;
    r.st[1].DeviceObject = gDev;
}
static NTSTATUS callDriver(Rq &r, PFILE_OBJECT fo) {
    u8 major = r.st[1].MajorFunction;
    if (gOpNo < 8191) { gOpNo++; u32 n = 0; char *t = gOpText[gOpNo]; t[n++] = (char)('0' + major / 10); t[n++] = (char)('0' + major % 10); t[n++] = ' '; for (u32 q = 0; gWhat[q] && n < 62; q++) t[n++] = gWhat[q]; t[n] = 0; }
    HDDFSDriverObject.MajorFunction[major](gDev, &r.irp);
    CHECK(HDDFSLockIsFree(), "the volume lock is still held after the request");
    (void)fo;
    return r.irp.IoStatus.Status;
}
static int hSlot() { for (int i = 0; i < 40; i++) if (!hd[i].used) return i; return -1; }

constexpr ULONG ACC_RW = FILE_READ_DATA | FILE_WRITE_DATA | FILE_APPEND_DATA | DELETE | SYNCHRONIZE, SHARE_ALL = 7;
static int hOpen(const char *path, ULONG disp, ULONG opts, ULONG alloc = 0, ULONG share = SHARE_ALL, NTSTATUS *stOut = nullptr, ULONG *infoOut = nullptr) {
    int i = hSlot();
    if (i < 0) return -1;
    Hd &h = hd[i];
    memset(&h, 0, sizeof h);
    h.fo.DeviceObject = gDev;
    h.fo.Flags = FO_SYNCHRONOUS_IO;
    OBJECT_STRING name = {(USHORT)strlen(path), (USHORT)strlen(path), (PCHAR)path};
    setWhat("create", path);
    Rq r; rqInit(r, IRP_MJ_CREATE, &h.fo);
    r.st[1].Parameters.Create.DesiredAccess = (opts & FILE_DIRECTORY_FILE) ? (FILE_READ_DATA | SYNCHRONIZE) : ACC_RW;
    r.st[1].Parameters.Create.Options = (disp << 24) | opts;
    r.st[1].Parameters.Create.ShareAccess = (USHORT)share;
    r.st[1].Parameters.Create.RemainingName = &name;
    r.irp.Overlay.AllocationSize.QuadPart = alloc;
    NTSTATUS st = callDriver(r, &h.fo);
    if (stOut) *stOut = st;
    if (infoOut) *infoOut = (ULONG)r.irp.IoStatus.Information;
    if (!NT_SUCCESS(st)) { opFails++; return -1; }
    h.used = 1; h.m = -1;
    return i;
}
static NTSTATUS hCleanup(int i) { setWhat("cleanup", hd[i].fo.FsContext ? ((HDDFS_FCB *)hd[i].fo.FsContext)->Name : "?"); Rq r; rqInit(r, IRP_MJ_CLEANUP, &hd[i].fo); return callDriver(r, &hd[i].fo); }
static void hCloseOnly(int i) { Rq r; rqInit(r, IRP_MJ_CLOSE, &hd[i].fo); callDriver(r, &hd[i].fo); hd[i].used = 0; }
static void hClose(int i) { if (i < 0) return; hCleanup(i); hCloseOnly(i); }
static NTSTATUS hSet(int i, FILE_INFORMATION_CLASS cls, void *buf, PFILE_OBJECT target = nullptr) {
    Rq r; rqInit(r, IRP_MJ_SET_INFORMATION, &hd[i].fo);
    r.st[1].Parameters.SetFile.FileInformationClass = cls;
    r.st[1].Parameters.SetFile.FileObject = target;
    r.irp.UserBuffer = buf;
    return callDriver(r, &hd[i].fo);
}
static u32 gBufSeed;
alignas(8) static u8 wbuf[1u << 20], rbuf[1u << 20];
static void fillPat(u8 *b, u32 n, u32 seed, u64 off) { for (u32 i = 0; i < n; i++) { u64 o = off + i; b[i] = (u8)(seed * 131u + (u32)o * 17u + (u32)(o >> 9)); } }
static NTSTATUS hWrite(int i, u32 off, u32 n, u32 seed, bool noCache = false, u32 skew = 0) {
    if (i < 0) return STATUS_INVALID_PARAMETER;
    u8 *b = wbuf + skew;
    setWhat("write", ((HDDFS_FCB *)hd[i].fo.FsContext)->Name);
    fillPat(b, n, seed, off);
    Rq r; rqInit(r, IRP_MJ_WRITE, &hd[i].fo);
    r.st[1].Parameters.Write.Length = n; r.st[1].Parameters.Write.ByteOffset.QuadPart = off;
    r.irp.UserBuffer = b; r.irp.Flags = noCache ? IRP_NOCACHE : 0;
    NTSTATUS st = callDriver(r, &hd[i].fo);
    if (!NT_SUCCESS(st)) opFails++;
    else if (modelOn && hd[i].m >= 0 && hd[i].m < 16) { MF &m = mf[hd[i].m]; if ((u64)off + n <= sizeof mdata[0]) memcpy(mdata[hd[i].m] + off, b, n); if (off + n > m.size) m.size = off + n; }
    return st;
}
static NTSTATUS hRead(int i, u32 off, u32 n, u8 *dst, u32 *got = nullptr) {
    Rq r; rqInit(r, IRP_MJ_READ, &hd[i].fo);
    r.st[1].Parameters.Read.Length = n; r.st[1].Parameters.Read.ByteOffset.QuadPart = off;
    r.irp.UserBuffer = dst;
    NTSTATUS st = callDriver(r, &hd[i].fo);
    if (got) *got = (u32)r.irp.IoStatus.Information;
    return st;
}
static NTSTATUS hEof(int i, u64 size) {
    if (i < 0) return STATUS_INVALID_PARAMETER;
    LARGE_INTEGER s; s.QuadPart = (LONGLONG)size;
    setWhat("eof", ((HDDFS_FCB *)hd[i].fo.FsContext)->Name);
    NTSTATUS st = hSet(i, FileEndOfFileInformation, &s);
    if (!NT_SUCCESS(st)) opFails++;
    else if (modelOn && hd[i].m >= 0 && hd[i].m < 16) { MF &m = mf[hd[i].m]; if (size > m.size && size <= sizeof mdata[0]) memset(mdata[hd[i].m] + m.size, 0, size - m.size); m.size = (u32)size; }
    return st;
}
static NTSTATUS hAlloc(int i, u64 size) {
    if (i < 0) return STATUS_INVALID_PARAMETER;
    LARGE_INTEGER s; s.QuadPart = (LONGLONG)size;
    setWhat("allocation", ((HDDFS_FCB *)hd[i].fo.FsContext)->Name);
    NTSTATUS st = hSet(i, FileAllocationInformation, &s);
    if (!NT_SUCCESS(st)) opFails++;
    return st;
}
// A flush request for the file (NtFlushBuffersFile): the driver publishes a pending size, then passes the request down (the stub below the driver answers
// "invalid device request", which is not the driver's result to judge).
static NTSTATUS hFlush(int i) {
    if (i < 0) return STATUS_INVALID_PARAMETER;
    setWhat("flush", ((HDDFS_FCB *)hd[i].fo.FsContext)->Name);
    Rq r; rqInit(r, IRP_MJ_FLUSH_BUFFERS, &hd[i].fo);
    return callDriver(r, &hd[i].fo);
}
static NTSTATUS hDelete(int i) {
    if (i < 0) return STATUS_INVALID_PARAMETER;
    u8 one = 1;
    setWhat("delete", ((HDDFS_FCB *)hd[i].fo.FsContext)->Name);
    NTSTATUS st = hSet(i, FileDispositionInformation, &one);
    if (!NT_SUCCESS(st)) opFails++;
    else if (modelOn && hd[i].m >= 0) mf[hd[i].m].pending = 1;
    return st;
}
static NTSTATUS hRename(int i, const char *dest, bool replace, const char *parentDir) {
    if (i < 0) return STATUS_INVALID_PARAMETER;
    int dirH = -1;
    if (parentDir) dirH = hOpen(parentDir, FILE_OPEN, FILE_DIRECTORY_FILE);
    u8 buf[16]; memset(buf, 0, sizeof buf);
    setWhat("rename", hd[i].fo.FsContext ? ((HDDFS_FCB *)hd[i].fo.FsContext)->Name : "?", dest);
    OBJECT_STRING nm = {(USHORT)strlen(dest), (USHORT)strlen(dest), (PCHAR)dest};
    buf[0] = replace; memcpy(buf + 8, &nm, sizeof nm);
    NTSTATUS st = hSet(i, FileRenameInformation, buf, dirH >= 0 ? &hd[dirH].fo : nullptr);
    if (dirH >= 0) hClose(dirH);
    if (!NT_SUCCESS(st)) opFails++;
    else if (modelOn && hd[i].m >= 0) {
        int old = mfOf(dest);
        if (old >= 0 && old != hd[i].m) { mf[old].pending = 1; mf[old].open = 0; mf[old].used = 0; }
        MF &m = mf[hd[i].m]; char oldPath[80]; memcpy(oldPath, m.path, 80); u32 k = 0; for (; dest[k] && k < 79; k++) m.path[k] = dest[k]; m.path[k] = 0;
        if (m.isDir) { u32 ol = strlen(oldPath); for (u32 q = 0; q < MFN; q++) if (mf[q].used && q != (u32)hd[i].m && !strncasecmp(mf[q].path, oldPath, ol) && mf[q].path[ol] == '\\') { char t[80]; u32 z = 0; for (; dest[z]; z++) t[z] = dest[z]; for (u32 y = ol; mf[q].path[y] && z < 79; y++) t[z++] = mf[q].path[y]; t[z] = 0; memcpy(mf[q].path, t, 80); } }
    }
    return st;
}
// model-aware helpers
static int mkdirP(const char *path) { int h = hOpen(path, FILE_CREATE, FILE_DIRECTORY_FILE); if (h >= 0) { if (modelOn) hd[h].m = mfNew(path, true); } return h; }
static int newFile(const char *path, ULONG alloc = 0) { int h = hOpen(path, FILE_CREATE, FILE_NON_DIRECTORY_FILE, alloc); if (h >= 0 && modelOn) { int m = mfNew(path, false); hd[h].m = m; if (m >= 0) mf[m].open++; } return h; }
static int openFile(const char *path, ULONG disp = FILE_OPEN) {
    int h = hOpen(path, disp, FILE_NON_DIRECTORY_FILE);
    if (h >= 0 && modelOn) { int m = mfOf(path); hd[h].m = m; if (m >= 0) { mf[m].open++; if (disp == FILE_OVERWRITE_IF || disp == FILE_SUPERSEDE) mf[m].size = 0; } }
    return h;
}
static void closeFile(int h) {
    if (h < 0) return;
    int m = hd[h].m;
    hClose(h);
    if (modelOn && m >= 0 && !mf[m].isDir && mf[m].open) { if (!--mf[m].open && mf[m].pending) mf[m].used = 0; }
}

static u32 gGrowOn = 1, gGrowKb = 0x7FFFFFF, gGrowMs = 0x7FFFFFF;
// ---------------------------------------------------------------- one run: image -> mounted volume
static void startRun(bool journal) {
    heapReset(); cacheReset();
    HDDFSInitialize();
    xk::hardware::ide::H720Stats.SharedOn = 1; // reads hold the lock shared, as the kernel does by default
    // Growing files (probe 17): on in every flush-mode run, with limits no scenario reaches unless it sets them (gGrowKb, gGrowMs): the sizes are published at
    // cleanup, flush and the calls that write the entry.
    xk::hardware::ide::H720Stats.GrowOn = gGrowOn; xk::hardware::ide::H720Stats.GrowKb = gGrowKb; xk::hardware::ide::H720Stats.GrowMs = gGrowMs;
    live.copyFrom(baseS);
    D.s = &live; D.journal = journal; D.cmdNo = 0; D.reads = 0; D.failCmd = -1; D.failed = false; nj = 0; gOpNo = 0; nflush = 0; memset(opFlush, 0, sizeof opFlush);
    xk::hardware::ide::H720Game.GamePart = gFlushMode ? 1 : 0; xk::hardware::ide::H720Game.FlushOn = 1;
    memset(&gTarget, 0, sizeof gTarget);
    gTarget.StackSize = 1;
    memset(hd, 0, sizeof hd); memset(mf, 0, sizeof mf); opFails = 0;
    NTSTATUS st = FATXMountVolume(&gTarget);
    CHECK(NT_SUCCESS(st), "mount");
    gDev = gTarget.MountedOrSelfDevice;
    gV = HDDFSVolume(gDev);
    if (NT_SUCCESS(st)) CHECK(gV->NumberOfClusters == G.ncl && gV->FatEntryShift == G.fes && gV->DataByteOffset == (LONGLONG)G.dataOff, "mount geometry equals the image's");
}
static void closeAllHandles() { for (int i = 0; i < 40; i++) if (hd[i].used) hClose(i); }

// ---------------------------------------------------------------- scenarios
static const char *kSeqName[] = {"basic", "fill", "dirgrow", "drift"};
static void scnBasic() {
    u32 cs = G.cs;
    int d1 = mkdirP("\\d1"); hClose(d1);
    int sub = mkdirP("\\d1\\sub"); hClose(sub);
    u32 sz[5] = {1, cs - 1, cs, cs + 1, 2 * cs + cs / 2};
    const char *nm[5] = {"\\f0", "\\f1", "\\f2", "\\f3", "\\f4"};
    for (int i = 0; i < 5; i++) {
        int h = newFile(nm[i]);
        hWrite(h, 0, sz[i], 10 + i, false, i & 1);
        closeFile(h);
    }
    { int h = openFile("\\f0"); hWrite(h, sz[0], 1024, 20, true); closeFile(h); }               // append, sector aligned, non cached
    { int h = openFile("\\f4"); hWrite(h, cs / 2 + 3, cs, 21, false, 1); hEof(h, cs / 2); closeFile(h); }  // overwrite the middle at an odd offset, shrink
    { int h = openFile("\\f4"); hEof(h, 0); hWrite(h, 0, 100, 22); closeFile(h); }              // truncate to nothing, rewrite
    { int h = newFile("\\alloc", 3 * cs); hWrite(h, 0, 1000, 23); closeFile(h); }               // created with an allocation size, first write
    { int h = openFile("\\alloc", FILE_OVERWRITE_IF); hWrite(h, 0, 700, 24); closeFile(h); }    // overwritten
    { int h = newFile("\\al2", 2 * cs); closeFile(h); }                                          // created with an allocation size, never written
    { int h = openFile("\\f1"); hAlloc(h, 2 * cs); hWrite(h, sz[1], 5, 25); closeFile(h); }    // allocation grows, then the write extends the size
    { int h = openFile("\\f0"); hRename(h, "\\g0", false, nullptr); closeFile(h); }              // rename in place
    { int h = openFile("\\f1"); hRename(h, "\\d1\\f1", false, "\\d1"); closeFile(h); }           // move to another directory
    { int h = openFile("\\f2"); hRename(h, "\\g0", true, nullptr); closeFile(h); }               // replace in the same directory
    { int h = openFile("\\f3"); hRename(h, "\\d1\\f1", true, "\\d1"); closeFile(h); }            // replace across directories
    { int h = openFile("\\f4"); hRename(h, "\\d1\\sub\\f4", false, "\\d1\\sub"); closeFile(h); } // move one level down
    { int h = hOpen("\\d1\\sub", FILE_OPEN, FILE_DIRECTORY_FILE); if (h >= 0) { int m = mfOf("\\d1\\sub"); hd[h].m = m; hRename(h, "\\sub2", false, "\\"); hClose(h); } } // a directory moves up
    { int h = openFile("\\al2"); hDelete(h); closeFile(h); }                                     // delete
    {   // two handles on one file
        int h1 = newFile("\\two"); int h2 = openFile("\\two");
        hWrite(h1, 0, 3000, 30); hWrite(h2, 3000, 3000, 31, false, 2); hWrite(h1, 100, 50, 32);
        closeFile(h1); closeFile(h2);
    }
    {   // a handle stays open across a delete, and writes after it
        int h1 = newFile("\\x"); int h2 = openFile("\\x");
        hWrite(h1, 0, 10, 40);
        hDelete(h1); hCleanup(h1); int m1 = hd[h1].m; hCloseOnly(h1); if (modelOn && m1 >= 0 && mf[m1].open) mf[m1].open--;
        hWrite(h2, 10, 2 * cs, 41);
        closeFile(h2);
        int h3 = newFile("\\x"); hWrite(h3, 0, 10, 42); closeFile(h3);
    }
    { int h = openFile("\\g0"); hDelete(h); closeFile(h); }
    { int h = hOpen("\\sub2", FILE_OPEN, FILE_DIRECTORY_FILE); if (h >= 0) { int m = mfOf("\\sub2"); hd[h].m = m; hDelete(h); hCleanup(h); hCloseOnly(h); } } // remove a directory (not empty: f4 is in it, so it refuses)
    closeAllHandles();
}
// Fill the volume with files made by end-of-file requests, down to the last cluster, then free it all.
static void scnFill() {
    u32 cs = G.cs;
    NTSTATUS st;
    int made = 0;
    ULONG total, freeC, spu;
    char name[16] = "\\fill0";
    u32 chunk = G.ncl > 400 ? G.ncl / 8 : 40;
    for (;; made++) {
        HDDFSVolumeSize(gV, &total, &freeC, &spu);
        if (freeC == 0 || made > 40) break;
        u32 take = freeC < chunk ? freeC : chunk;
        name[5] = (char)('0' + made % 10); name[6] = (char)('0' + made / 10 % 10); name[7] = 0;
        int h = newFile(name);
        if (h < 0) break;
        st = hEof(h, (u64)take * cs);
        if (!NT_SUCCESS(st)) { hEof(h, 0); }
        closeFile(h);
    }
    HDDFSVolumeSize(gV, &total, &freeC, &spu);
    { int h = newFile("\\over"); if (h >= 0) { st = hEof(h, cs); CHECK(modelOn ? !NT_SUCCESS(st) || freeC > 0 : true, "a full volume takes no more"); closeFile(h); } }
    // the last cluster: write its last byte and read it back
    { name[5] = '0'; int h = openFile(name); if (h >= 0) { u32 sz = hd[h].m >= 0 ? mf[hd[h].m].size : 0; if (modelOn && sz) { hWrite(h, sz - 1, 1, 77); } closeFile(h); } }
    for (int i = 0; i < made && i < 41; i++) {
        name[5] = (char)('0' + i % 10); name[6] = (char)('0' + i / 10 % 10); name[7] = 0;
        int h = openFile(name); if (h >= 0) { hDelete(h); closeFile(h); }
    }
    { int h = openFile("\\over"); if (h >= 0) { hDelete(h); closeFile(h); } }
    closeAllHandles();
}
// Growing files (probe 17): appends that cross sector and cluster boundaries on two files at once, a flush request, an overwrite in the unpublished tail and one
// that straddles the published size, a rename and a truncate of a file with an unpublished size, a delete of another, then everything closed. The model checks
// the clean run; the cuts and the reordering check every image.
static void scnGrow() {
    u32 cs = G.cs;
    // On a FAT32 volume (128 entries to a sector) a pad file of 125 clusters puts the next file's growth across a FAT sector boundary: its link and its new entries are
    // in two sectors, which needs the drive flush between them.
    if (G.fes == 2 && G.ncl > 1000) { int pad = newFile("\\pad"); hEof(pad, 125ull * cs); closeFile(pad); }
    int a = newFile("\\a"), b = newFile("\\b"), c = newFile("\\c");
    u32 w[8] = {700, 5000, cs, cs + 3000, 100, 2 * cs + 17, 512, cs - 1};
    u32 offA = 0, offB = 0;
    for (int i = 0; i < 8; i++) {
        hWrite(a, offA, w[i], 100 + i, i == 6, 0); offA += w[i];       // the 512-byte one with no cache: sector aligned
        if (i & 1) { hWrite(b, offB, w[7 - i], 200 + i); offB += w[7 - i]; }
        if (i == 3) hFlush(a);                                          // published here
        if (i == 5) hWrite(a, offA - 4000, 300, 300);                   // inside the unpublished tail
    }
    hWrite(a, 10, 300, 301);                                            // below the published size: the ordinary path
    hWrite(a, 0, offA + 50, 302, false, 1);                             // straddles the published size and grows
    offA += 50;
    hWrite(c, 0, 9000, 400); hWrite(c, 9000, 3 * cs, 401);              // c grows and is never touched again before the close
    hRename(b, "\\b2", false, nullptr);                                  // the entry is written with the pending size
    hWrite(b, offB, 3000, 210); offB += 3000;                            // grows again after the rename
    hEof(a, offA / 2);                                                  // truncate a file with an unpublished size
    hWrite(a, offA / 2, 1234, 303); offA = offA / 2 + 1234;
    int d = newFile("\\d"); hWrite(d, 0, 2 * cs + 5, 500);
    hDelete(d); hCleanup(d); { int m = hd[d].m; hCloseOnly(d); if (modelOn && m >= 0 && mf[m].open) mf[m].open--; } // deleted while its size is unpublished
    closeAllHandles();
}
// ---- more growing-file scenarios (review of probe 17, #790). Each is run like scnGrow: the model, every power cut, the cache's reordering, the I/O errors.
static HDDFS_FCB *fcbOf(int h) { return (HDDFS_FCB *)hd[h].fo.FsContext; }
static bool pendingOf(int h) { return h >= 0 && (fcbOf(h)->Flags & FCB_GROW_PENDING) != 0; }
// What the sweeper thread does at each wake (volume.cpp HDDFSSweeperThread): the lock, the sweep, the lock released.
static void sweepNow() { HDDFSAcquireVolume(gV); HDDFSGrowSweep(); HDDFSReleaseVolume(gV); }
// The size the disk image holds for a path (the independent checker's reading), or ~0 when there is no such entry.
static u32 diskSize(const char *path) {
    check(live);
    for (u32 k = 0; k < nfound; k++) if (!strncasecmp(found[k].path, path, 100)) return found[k].size;
    return ~0u;
}
// The size a directory listing (the driver's own query) gives for `name` in `dir`.
static u32 listedSize(const char *dir, const char *name) {
    int dh = hOpen(dir, FILE_OPEN, FILE_DIRECTORY_FILE);
    if (dh < 0) return ~0u;
    alignas(8) static u8 buf[4096];
    memset(buf, 0, sizeof buf);
    OBJECT_STRING mask = {(USHORT)strlen(name), (USHORT)strlen(name), (PCHAR)name};
    Rq r; rqInit(r, IRP_MJ_DIRECTORY_CONTROL, &hd[dh].fo);
    r.st[1].MinorFunction = 1;
    r.st[1].Parameters.QueryDirectory.FileInformationClass = FileDirectoryInformation;
    r.st[1].Parameters.QueryDirectory.Length = sizeof buf;
    r.st[1].Parameters.QueryDirectory.FileName = &mask;
    r.irp.UserBuffer = buf;
    NTSTATUS st = callDriver(r, &hd[dh].fo);
    u32 size = NT_SUCCESS(st) ? *(u32 *)(buf + 0x28) : ~0u;
    hClose(dh);
    return size;
}
// The expectations below hold in a run without an error, with the deferral on and its limits out of reach.
static bool strict() { return modelOn && !opFails && xk::hardware::ide::H720Stats.GrowOn && xk::hardware::ide::H720Stats.GrowKb > 0x100000; }

// Files that exist already (a save game): overwrite inside, append, grow again past the append, truncate and rewrite, a file that is replaced.
static void scnReopen() {
    u32 cs = G.cs;
    int a = newFile("\\ra"), b = newFile("\\rb");
    hWrite(a, 0, 3000, 600); hWrite(b, 0, cs + 10, 601);
    closeFile(a); closeFile(b);                                       // published at the close
    a = openFile("\\ra");
    hWrite(a, 0, 1500, 602);                                          // overwrite below the published size
    hWrite(a, 3000, 4000, 603);                                       // append at the published size: pending
    hWrite(a, 6000, cs, 604);                                         // overwrite the tail and grow again
    closeFile(a);
    b = openFile("\\rb");
    hWrite(b, cs + 10, 2 * cs, 605);                                  // append across cluster boundaries
    hWrite(b, 20, 50, 606);                                           // overwrite at the front while the tail is pending
    closeFile(b);
    b = openFile("\\rb", FILE_OVERWRITE_IF);                          // the save is rewritten from nothing
    hWrite(b, 0, 800, 607); hWrite(b, 800, cs, 608);
    closeFile(b);
    closeAllHandles();
}
// Two handles on one file: both write beyond the published size, one closes (the size is published at its cleanup), the other writes more.
static void scnTwoHandles() {
    u32 cs = G.cs;
    int h1 = newFile("\\t2");
    hWrite(h1, 0, 2000, 610);
    int h2 = openFile("\\t2");
    hWrite(h2, 2000, 3000, 611); hWrite(h1, 5000, cs, 612);
    if (strict()) CHECK(pendingOf(h1) && fcbOf(h1) == fcbOf(h2), "two handles share one FCB and its pending size");
    closeFile(h1);
    if (strict()) CHECK(!pendingOf(h2), "a close of one handle publishes the size for both");
    hWrite(h2, 5000 + cs, 700, 613);                                  // grows again
    hFlush(h2);
    hWrite(h2, 5700 + cs, 100, 614);
    closeFile(h2);
    closeAllHandles();
}
// The GrowMs path: the sweeper's sweep and the write's own age test; and the 32-bit PM timer, which wraps in 21 minutes (the age is kept in milliseconds).
static void scnGrowTime() {
    auto &st = xk::hardware::ide::H720Stats;
    u32 saveMs = st.GrowMs;
    st.GrowMs = 1500;
    int a = newFile("\\tm");
    hWrite(a, 0, 5000, 630);
    if (strict()) CHECK(pendingOf(a), "a write beyond the entry's size is pending");
    pmTimer += 1000 * 3375; sweepNow();
    if (strict()) CHECK(pendingOf(a), "the sweep leaves a file younger than GrowMs");
    pmTimer += 700 * 3375; sweepNow();
    if (strict()) { CHECK(!pendingOf(a), "the sweep publishes a file older than GrowMs"); CHECK(diskSize("\\tm") == 5000, "the entry on the disk has the size after the sweep"); }
    hWrite(a, 5000, 3000, 631);
    pmTimer += 2000 * 3375;
    hWrite(a, 8000, 10, 632);                                         // the write itself finds the file old enough
    if (strict()) CHECK(!pendingOf(a), "a write publishes the file when it is older than GrowMs");
    st.GrowMs = 1400 * 1000;                                          // 1400 s: more than the 1272 s in which the 32-bit PM timer wraps
    hWrite(a, 8010, 100, 633);
    for (int i = 1; i <= 6; i++) {
        pmTimer += 250 * 1000 * 3375;                                 // 250 s at a time: the sweeper's own pace is far finer
        sweepNow();
        if (strict() && i == 5) CHECK(pendingOf(a), "1250 s: younger than 1400 s");
    }
    if (strict()) CHECK(!pendingOf(a), "1500 s, across the PM timer's wrap: published (the age does not alias)");
    st.GrowMs = saveMs;
    closeFile(a);
    closeAllHandles();
}
// Directory listings of files with pending sizes, and the shutdown publish and the dismount.
static void scnEnum() {
    u32 cs = G.cs;
    int dd = mkdirP("\\dd"); hClose(dd);
    int a = newFile("\\dd\\n");
    hWrite(a, 0, 4000, 620);
    if (strict()) CHECK(listedSize("\\dd", "n") == 4000, "a listing shows the size of a new file whose size is pending");
    hWrite(a, 4000, 2 * cs, 621);
    if (strict()) CHECK(listedSize("\\dd", "n") == 4000 + 2 * cs, "a listing follows the file's growth");
    closeFile(a);
    a = openFile("\\dd\\n");
    hWrite(a, 4000 + 2 * cs, 100, 622);
    if (strict()) CHECK(listedSize("\\dd", "n") == 4100 + 2 * cs, "a listing shows the grown size of a reopened file");
    closeFile(a);
    if (strict()) CHECK(listedSize("\\dd", "n") == 4100 + 2 * cs, "and the same after the close");
    closeAllHandles();
}
// Shutdown: HDDFSPublishAll publishes every pending file, with the handles still open.
static void scnPublishAll() {
    u32 cs = G.cs;
    int a = newFile("\\pa"), b = newFile("\\pb");
    hWrite(a, 0, 3 * cs + 5, 640); hWrite(b, 0, 700, 641);
    int c = newFile("\\pc"); hWrite(c, 0, 10, 642); closeFile(c);
    hWrite(a, 3 * cs + 5, 900, 643);
    {   // the sweeper is stuck (a lock or a drive that does not answer): the shutdown publish times out and returns, and publishes nothing
        auto &hs = xk::hardware::ide::H720Stats;
        u32 to = hs.PublishTimeouts, w0 = gSweeperWaits;
        gSweeperStuck = true; HDDFSPublishAll(1000); gSweeperStuck = false;
        if (strict()) CHECK(hs.PublishTimeouts == to + 1 && gSweeperWaits == w0 + 1 && pendingOf(a) && pendingOf(b), "a stuck sweeper: the shutdown publish times out, nothing is published, nothing blocks");
        // the same request at DISPATCH_LEVEL's shape (no wait): only signals
        w0 = gSweeperWaits; HDDFSPublishAll(0);
        if (strict()) CHECK(gSweeperWaits == w0 && pendingOf(a), "a request without a wait is only signalled");
    }
    HDDFSPublishAll(1000);
    if (strict()) {
        CHECK(!pendingOf(a) && !pendingOf(b), "the shutdown publish leaves nothing pending");
        CHECK(diskSize("\\pa") == 3 * cs + 905 && diskSize("\\pb") == 700, "the disk holds the sizes after the shutdown publish, files still open");
        CHECK(!HDDFSGrowHasPending(), "nothing is on the list");
    }
    hWrite(b, 700, 50, 644);                                          // and writing goes on
    closeAllHandles();
}
// The dismount publishes what is pending (a handle stays open: the volume is gone under it).
static void scnDismount() {
    u32 cs = G.cs;
    int a = newFile("\\dm");
    hWrite(a, 0, 2 * cs + 3, 650);
    Rq r; rqInit(r, IRP_MJ_FILE_SYSTEM_CONTROL, &hd[a].fo);
    r.st[1].Parameters.FileSystemControl.FsControlCode = FSCTL_DISMOUNT_VOLUME;
    callDriver(r, &hd[a].fo);
    if (strict()) {
        CHECK(!HDDFSGrowHasPending(), "a dismount publishes the volume's pending files");
        CHECK(diskSize("\\dm") == 2 * cs + 3, "the disk holds the size after the dismount");
    }
    if (modelOn && a >= 0 && hd[a].m >= 0) mf[hd[a].m].open--; // the handle is not closed: the volume is gone
    hd[a].used = 0;
}
// A set-end-of-file that grows a file that has data (the link in the FAT, then the entry): the file's own bytes are written to the end, so the model can read it.
static void scnEofGrow() {
    u32 cs = G.cs;
    int a = newFile("\\eg");
    hWrite(a, 0, 100, 660); closeFile(a);
    a = openFile("\\eg");
    hEof(a, 3 * cs);
    hWrite(a, 100, 3 * cs - 100, 661);
    closeFile(a);
    a = openFile("\\eg");
    hEof(a, 3 * cs + 10);                                             // one more cluster by the end-of-file request alone
    hWrite(a, 3 * cs, 10, 662);
    closeFile(a);
    closeAllHandles();
}
static void (*const kGrowScn[])() = {scnReopen, scnTwoHandles, scnGrowTime, scnEnum, scnPublishAll, scnDismount, scnEofGrow};
static const char *const kGrowScnName[] = {"reopen", "two handles", "grow time", "listing", "shutdown publish", "dismount", "end-of-file grow"};

// Free count drift: the driver's free count is too high (as after an error); asking for more than exists must end with "disk full", not spin.
static void scnDrift() {
    u32 cs = G.cs;
    if ((u64)G.ncl * cs > 0xFFFFFFFFull) return; // a FATX file cannot be that big: the volume's size limit answers before the allocator
    gV->Alloc->FreeClusters += 7;
    int h = newFile("\\big");
    NTSTATUS st = hEof(h, (u64)G.ncl * cs); // one cluster more than is free (the root directory owns one)
    CHECK(!NT_SUCCESS(st), "more than the volume holds is refused");
    closeFile(h);
    h = newFile("\\small"); st = hEof(h, 3ull * cs); CHECK(NT_SUCCESS(st), "after the refusal the volume still allocates"); closeFile(h);
    closeAllHandles();
}
// Create `n` more files in the root (the directory is pre-filled to the interesting place).
static void scnDirGrow(u32 pre, u32 n) {
    for (u32 i = 0; i < n; i++) {
        char nm[24] = "\\g"; u32 k = 2, v = pre + i; char t[12]; int tl = 0; do { t[tl++] = (char)('0' + v % 10); v /= 10; } while (v); while (tl) nm[k++] = t[--tl]; nm[k] = 0;
        int h = hOpen(nm, FILE_CREATE, FILE_NON_DIRECTORY_FILE);
        if (h >= 0 && modelOn) { int m = mfNew(nm, false); hd[h].m = m; }
        closeFile(h);
    }
    { int h = hOpen("\\dirx", FILE_CREATE, FILE_DIRECTORY_FILE); if (h >= 0 && modelOn) hd[h].m = mfNew("\\dirx", true); hClose(h); } // a directory needs a free slot too
    closeAllHandles();
}

// ---------------------------------------------------------------- verification of a clean run
static u32 cleanRuns;
static void verifyClean() {
    const Rep &r = check(live);
    CHECK(r.damage() == 0, "clean run: no damage"); if (r.damage() && r.first[0]) { out("   first: "); out(r.first); out("\n"); }
    CHECK(r.leaks == 0, "clean run: no leaked clusters");
    CHECK(gV->Alloc->FreeClusters == r.freeCount, "clean run: the driver's free count equals the recount");
    if (gV->Alloc->FreeClusters != r.freeCount) { outn("   driver ", gV->Alloc->FreeClusters); outn("   recount ", r.freeCount); }
    // the tree equals the model
    u32 mcount = 0;
    for (u32 i = 0; i < MFN; i++) if (mf[i].used && !mf[i].pending) mcount++;
    CHECK(nfound == mcount, "clean run: as many entries as the model has"); if (nfound != mcount) { outn("   found ", nfound); outn("   model ", mcount); }
    for (u32 k = 0; k < nfound; k++) {
        int m = mfOf(found[k].path);
        CHECK(m >= 0, "clean run: every entry is in the model"); if (m < 0) { out("   "); out(found[k].path); out("\n"); continue; }
        if (mf[m].isDir) continue;
        CHECK(found[k].size == mf[m].size, "clean run: size");
        if (found[k].size != mf[m].size) { out("   "); out(found[k].path); outn(" size ", found[k].size); outn("   expected ", mf[m].size); }
        if (m < 16 && mf[m].size && mf[m].size <= sizeof mdata[0]) {
            int h = hOpen(found[k].path, FILE_OPEN, FILE_NON_DIRECTORY_FILE);
            if (h >= 0) { u32 got = 0; NTSTATUS st = hRead(h, 0, mf[m].size, rbuf, &got); CHECK(NT_SUCCESS(st) && got == mf[m].size, "clean run: read back");
                // files made only by end-of-file requests hold noise: only the files the scenario wrote are compared
                if (mf[m].size && memcmp(rbuf, mdata[m], mf[m].size)) { CHECK(false, "clean run: the bytes read equal the bytes written"); out("   "); out(found[k].path); out("\n"); }
                hClose(h); }
        }
    }
    cleanRuns++;
}
// A fresh mount of the live image counts the same free clusters.
static void verifyRemount(const Store &s, const Rep &r) {
    heapReset(); cacheReset(); HDDFSInitialize();
    D.s = const_cast<Store *>(&s); D.journal = false; D.failCmd = -1;
    memset(&gTarget, 0, sizeof gTarget); gTarget.StackSize = 1;
    NTSTATUS st = FATXMountVolume(&gTarget);
    CHECK(NT_SUCCESS(st), "a fresh mount of the image works");
    if (NT_SUCCESS(st)) {
        gDev = gTarget.MountedOrSelfDevice; gV = HDDFSVolume(gDev);
        CHECK(gV->Alloc->FreeClusters == r.freeCount, "the fresh mount counts the checker's free clusters");
        if (gV->Alloc->FreeClusters != r.freeCount) { outn("   mount ", gV->Alloc->FreeClusters); outn("   checker ", r.freeCount); outn("   nonzero ", r.nonzero); }
    }
}

// ---------------------------------------------------------------- power cuts: the image after every sector write that can change what the checker sees
struct Totals { u32 cuts, remounts, leakMax, leakSum; u32 runs, errRuns, errDamage; u32 cacheDirLoss; };
static Totals T;
static u32 gLap;
static void lap(const char *what) { u32 t = GetTickCount(); out("   "); out(what); outn(" ms ", t - gLap); gLap = t; }
static void cutTest(void (*scn)(), u32 from, u32 to, u32 remountEvery) {
    startRun(true);
    modelOn = false;
    scn();
    u32 n = nj;
    replayS.copyFrom(baseS);
    D.s = &replayS;
    trackDirs = true; nPrevDirs = 0;
    check(replayS); // marks the directory clusters of the starting image
    u32 sinceRemount = 0;
    for (u32 k = 0; k < n; k++) {
        replayS.write(jr[k].off, 512, jr[k].d);
        bool meta = jr[k].off < G.dataOff;
        if (!meta) { u32 c = (u32)((jr[k].off - G.dataOff) >> G.shift) + 1; meta = c <= G.ncl && dirStamp[c] == dirGen; }
        if (!meta || k < from || k > to) continue;
        gCtxA = k;
        const Rep &r = check(replayS);
        T.cuts++;
        CHECK(r.damage() == 0, "power cut: the image has no damage");
        if (r.dirDamage()) { // a folder lost or turned into a file: damage on the game's partition; on the cache partitions (folder move keeps its old order) counted
            if (gFlushMode) { CHECK(false, "power cut: a folder became a file or lost its entry"); out("   first: "); out(r.first); outn("   (after sector write ", k); out("   request: "); out(gOpText[jr[k].op]); out("\n"); }
            else T.cacheDirLoss++;
        }
        if (r.damage() && r.first[0]) { out("   first: "); out(r.first); outn("   (after sector write ", k); out("   request: "); out(gOpText[jr[k].op]); out("\n"); }
        if (r.leaks > T.leakMax) T.leakMax = r.leaks;
        T.leakSum += r.leaks;
        if (remountEvery && ++sinceRemount >= remountEvery && r.damage() == 0) {
            sinceRemount = 0; T.remounts++;
            Rep keep = r;
            trackDirs = false;
            tmpS.copyFrom(replayS);
            verifyRemount(tmpS, keep);
            // the recovered volume takes a new file and a new directory, and stays free of damage
            {
                int h = hOpen("\\after_cut", FILE_OPEN_IF, FILE_NON_DIRECTORY_FILE); if (h >= 0) { hWrite(h, 0, 300, 5); hEof(h, G.cs + 7); hClose(h); }
                int d = hOpen("\\dir_after_cut", FILE_OPEN_IF, FILE_DIRECTORY_FILE); hClose(d);
                const Rep &r2 = check(tmpS);
                CHECK(r2.damage() == 0, "after a power cut, new files can be made without damage");
                if (r2.damage() && r2.first[0]) { out("   first: "); out(r2.first); out("\n"); }
            }
            D.s = &replayS;
            trackDirs = true;
        }
    }
    trackDirs = false;
    D.s = &live;
    lap(gScnName);
}
// An I/O error at each write command (two modes), the run goes on: no damage, and the allocator ends.
static void errTest(void (*scn)(), u32 stride, u32 from, u32 to) {
    startRun(false); modelOn = false; scn();
    u32 cmds = D.cmdNo;
    for (u32 k = from; k < cmds && k <= to; k += stride) {
        for (int mode = 0; mode < 2; mode++) {
            startRun(false); modelOn = false;
            D.failCmd = (int)k; D.failMode = mode; gCtxA = k; gCtxB = (u32)mode;
            armWatchdog(20000);
            scn();
            disarmWatchdog();
            T.errRuns++;
            const Rep &r = check(live);
            if (r.damage()) { T.errDamage++; CHECK(false, "I/O error: the image has no damage"); if (r.first[0]) { out("   first: "); out(r.first); out("   failed write of request: "); out(gOpText[D.failOp]); out("\n"); } }
            if (r.leaks > T.leakMax) T.leakMax = r.leaks;
            // the allocator still ends: ask for the whole volume and a bit more, with a watchdog
            armWatchdog(20000);
            int h = hOpen("\\probe", FILE_OPEN_IF, FILE_NON_DIRECTORY_FILE);
            if (h >= 0) { LARGE_INTEGER s; s.QuadPart = (LONGLONG)((u64)G.ncl * G.cs > 0xFFFFF000ull ? 0xFFFFF000ull : (u64)G.ncl * G.cs); hSet(h, FileEndOfFileInformation, &s); hClose(h); }
            disarmWatchdog();
            const Rep &r2 = check(live);
            CHECK(r2.damage() == 0 || r.damage() != 0, "I/O error, then a request for more than the volume holds: no damage");
        }
    }
    lap(gScnName);
}

// ---------------------------------------------------------------- the drive's write cache: writes persist in any order until a flush
// What the disk may hold after a power cut right after sector write k: every write up to the last flush that finished before it (they are safe), plus ANY subset of
// the writes after that flush (the drive's cache put some of them on the disk, in whatever order). The checker must find no damage in any of them. honor = false
// ignores the flushes (a file system that never flushes): that must show damage, or the test would prove nothing.
static Store durableS;
static u32 reorderImages, reorderDamage;
static bool reorderPick(u32 mode, u32 seed, u32 i, u32 first, u32 last) {
    switch (mode) {
    case 0: return false;                // nothing of the unflushed writes
    case 1: return i == last;            // only the newest
    case 2: return i != first;           // everything but the oldest
    default: return (((i + 1) * 2654435761u ^ seed * 40503u) >> 11) & 1;
    }
}
static void reorderTest(void (*scn)(), bool honor, u32 randoms) {
    startRun(true);
    modelOn = false;
    scn();
    u32 n = nj, nf = nflush;
    replayS.copyFrom(baseS);
    durableS.copyFrom(baseS);
    D.s = &replayS;
    check(replayS);
    u32 fi = 0, F = 0, dk = 0, bad = 0;
    for (u32 k = 0; k < n; k++) {
        replayS.write(jr[k].off, 512, jr[k].d);
        bool meta = jr[k].off < G.dataOff;
        if (!meta) { u32 c = (u32)((jr[k].off - G.dataOff) >> G.shift) + 1; meta = c <= G.ncl && dirStamp[c] == dirGen; }
        while (honor && fi < nf && jflush[fi] <= k) { F = jflush[fi]; fi++; }
        while (dk < F) { durableS.write(jr[dk].off, 512, jr[dk].d); dk++; }
        if (!meta) continue;
        gCtxA = k;
        for (u32 m = 0; m < 3 + randoms; m++) {
            if (m == 1 && F == k) continue; // only one write pending: "only the newest" is "everything"
            tmpS.copyFrom(durableS);
            for (u32 i = F; i <= k; i++) if (reorderPick(m, m * 7919u + k, i, F, k)) tmpS.write(jr[i].off, 512, jr[i].d);
            const Rep &r = check(tmpS);
            reorderImages++;
            if (r.damage()) {
                reorderDamage++; bad++;
                if (honor) { CHECK(false, "the drive's cache: some order of the unflushed writes leaves damage"); if (r.first[0]) { out("   first: "); out(r.first); outn("   (cut after sector write ", k); outn("   unflushed writes ", k - F + 1); out("   request: "); out(gOpText[jr[k].op]); out("\n"); } }
            }
        }
        check(replayS); // the directory clusters of the in-order image again, for the next write's test of "meta"
    }
    D.s = &live;
    gCtxB = bad;
    lap(gScnName);
}

// Flushes per request of the run just made, by request kind (the IRP major function number): the report of what the barriers cost.
static u32 gFlushesTotal;
static void reportFlushes(const char *what) {
    static const char *names[32] = {"create", "close", "read", "write", "", "set information", "", "", "", "", "", "", "", "cleanup"};
    u32 reqs[32] = {}, fl[32] = {}, mx[32] = {}, withFlush[32] = {};
    for (u32 o = 1; o <= gOpNo && o < 8192; o++) {
        u32 m = (u32)(gOpText[o][0] - '0') * 10 + (u32)(gOpText[o][1] - '0');
        if (m >= 32) continue;
        reqs[m]++; fl[m] += opFlush[o]; withFlush[m] += opFlush[o] != 0;
        if (opFlush[o] > mx[m]) mx[m] = opFlush[o];
    }
    out("   flushes per request: "); out(what); out("\n");
    for (u32 m = 0; m < 32; m++) {
        if (!fl[m]) continue;
        out("     "); out(names[m][0] ? names[m] : "other"); outn(": requests ", reqs[m]); outn("       with a flush ", withFlush[m]); outn("       flushes ", fl[m]); outn("       most in one request ", mx[m]);
        gFlushesTotal += fl[m];
    }
}

// The game's partition refuses a folder move to another parent; the folder keeps its place and name, and a rename inside the parent and the move of a file work.
static void scnFolderMoveRefused() {
    int a = hOpen("\\a", FILE_CREATE, FILE_DIRECTORY_FILE); hClose(a);
    int b = hOpen("\\b", FILE_CREATE, FILE_DIRECTORY_FILE); hClose(b);
    int s = hOpen("\\a\\sub", FILE_CREATE, FILE_DIRECTORY_FILE); hClose(s);
    int f = hOpen("\\a\\sub\\file", FILE_CREATE, FILE_NON_DIRECTORY_FILE); if (f >= 0) { hWrite(f, 0, 3000, 9); } hClose(f);
    int h = hOpen("\\a\\sub", FILE_OPEN, FILE_DIRECTORY_FILE);
    CHECK(h >= 0, "the folder opens");
    NTSTATUS st = hRename(h, "\\b\\sub", false, "\\b");
    CHECK(st == (NTSTATUS)0xC00000D4, "game partition: a folder move to another parent is refused (not the same device)");
    st = hRename(h, "\\a\\renamed", false, nullptr);
    CHECK(NT_SUCCESS(st), "game partition: a folder renamed inside its parent");
    hClose(h);
    f = hOpen("\\a\\renamed\\file", FILE_OPEN, FILE_NON_DIRECTORY_FILE);
    CHECK(f >= 0, "the folder keeps its files");
    if (f >= 0) { st = hRename(f, "\\b\\file", false, "\\b"); CHECK(NT_SUCCESS(st), "game partition: a file moves to another parent"); }
    hClose(f);
    const Rep &r = check(live);
    CHECK(r.damage() == 0 && r.leaks == 0, "after the refused move: no damage, no leaks");
    CHECK(r.files == 1 && r.dirs == 3, "after the refused move: the tree is what it should be");
}

// A create that worked must not fail because the flush that closes the call failed (the file object, the share access and the FCB's reference would stay
// behind): the first run counts the create's commands, the second fails the last one (the end-of-call flush).
static void scnCreateFlushFails(const Cfg &c) {
    gFlushMode = true;
    formatImage(baseS, c, 0); D.bytes = c.bytes;
    startRun(false); modelOn = false;
    u32 c0 = D.cmdNo;
    int h = hOpen("\\x", FILE_CREATE, FILE_NON_DIRECTORY_FILE);
    u32 n = D.cmdNo - c0;
    CHECK(h >= 0 && n >= 2, "the create works and sends commands");
    hClose(h);
    startRun(false); modelOn = false;
    c0 = D.cmdNo;
    xk::hardware::ide::H720Game.CreateFlushLost = 0;
    D.failCmd = (int)(c0 + n - 1); D.failMode = 0;
    NTSTATUS st = 0;
    h = hOpen("\\x", FILE_CREATE, FILE_NON_DIRECTORY_FILE, 0, SHARE_ALL, &st);
    CHECK(D.failed, "the last command of the create (its closing flush) failed");
    CHECK(NT_SUCCESS(st) && h >= 0, "a create that worked stays a success when its closing flush fails");
    CHECK(xk::hardware::ide::H720Game.CreateFlushLost == 1, "the lost flush is counted");
    D.failCmd = -1;
    if (h >= 0) {
        CHECK(NT_SUCCESS(hWrite(h, 0, 3000, 5)), "the new file takes a write");
        hClose(h);
    }
    int g = hOpen("\\x", FILE_OPEN, FILE_NON_DIRECTORY_FILE, 0, 0); // share nothing: nothing of the first open is left behind
    CHECK(g >= 0, "after the close, the file opens with no sharing: the first open left nothing behind");
    hClose(g);
    const Rep &r = check(live);
    CHECK(r.damage() == 0 && r.leaks == 0 && r.files == 1, "after the lost flush: no damage, no leaks, the file is there");
    gFlushMode = false;
}

// ---------------------------------------------------------------- the whole
static u32 timeMs() { return GetTickCount(); }
static void runConfig(const Cfg &c, bool lite) {
    gCfgName = c.name;
    out("== "); out(c.name); outn("  clusters ", 0); // (the number follows below)
    u32 t0 = timeMs(); gLap = t0;
    // 1. basic scenario: clean run with the model, then power cuts at every write, then I/O errors
    gScnName = "basic";
    formatImage(baseS, c, 0);
    D.bytes = c.bytes;
    startRun(false); modelOn = true; scnBasic(); modelOn = false; verifyClean();
    outn("   clusters ", G.ncl);
    gScnName = "basic, power cut"; cutTest(scnBasic, 0, 0xFFFFFFFF, c.big ? 4 : 11);
    gScnName = "basic, I/O error"; errTest(scnBasic, lite ? 6 : 1, 0, 0xFFFFFFFF);
    // 1b. the game's partition (H720 #780, F1): the drive is flushed at the ordering points and at the end of each call; the writes after the last flush may be on
    // the disk in any order. The same scenario, then the cache's reordering at every cut, then the flushes failing one by one.
    gFlushMode = true;
    gScnName = "basic, flush mode";
    startRun(false); modelOn = true; scnBasic(); modelOn = false; verifyClean(); if (c.cs == cfgs[0].cs && !c.big) reportFlushes(c.name);
    gScnName = "folder move refused"; startRun(false); modelOn = false; scnFolderMoveRefused();
    gScnName = "create, closing flush fails"; scnCreateFlushFails(c); gFlushMode = true;
    gScnName = "basic, power cut, flush mode"; cutTest(scnBasic, 0, 0xFFFFFFFF, c.big ? 4 : 11);
    gScnName = "basic, writes in any order until a flush"; reorderTest(scnBasic, true, lite ? 2 : 4);
    gScnName = "basic, I/O error, flush mode"; errTest(scnBasic, lite ? 6 : 1, 0, 0xFFFFFFFF);
    // 1c. growing files (probe 17): the size and the flushes wait for a publish. Once with the limits out of reach (cleanup, flush and the entry's writers
    // publish), once with every write over the byte limit (GrowKb 1), once with the switch off.
    for (int variant = 0; variant < 3; variant++) {
        gGrowKb = variant == 1 ? 1 : 0x7FFFFFF; gGrowOn = variant != 2;
        static const char *names[3][5] = {{"grow", "grow, power cut", "grow, writes in any order until a flush", "grow, I/O error", ""},
                                          {"grow, byte limit", "grow, byte limit, power cut", "grow, byte limit, writes in any order until a flush", "grow, byte limit, I/O error", ""},
                                          {"grow, switch off", "grow, switch off, power cut", "grow, switch off, writes in any order until a flush", "grow, switch off, I/O error", ""}};
        gScnName = names[variant][0];
        startRun(false); modelOn = true; scnGrow(); modelOn = false; verifyClean();
        gScnName = names[variant][1]; cutTest(scnGrow, 0, 0xFFFFFFFF, c.big ? 4 : 11);
        gScnName = names[variant][2]; reorderTest(scnGrow, true, lite ? 2 : 4);
        gScnName = names[variant][3]; errTest(scnGrow, lite ? 6 : 1, 0, 0xFFFFFFFF);
        for (u32 si = 0; si < sizeof kGrowScn / sizeof kGrowScn[0]; si++) {
            static char lab[4][96];
            auto label = [&](u32 k, const char *what) { char *d = lab[k]; u32 n = 0; const char *parts[3] = {kGrowScnName[si], what, variant == 1 ? ", byte limit" : variant == 2 ? ", switch off" : ""}; for (const char *s : parts) for (; *s && n < 90; s++) d[n++] = *s; d[n] = 0; return (const char *)d; };
            gScnName = label(0, "");
            startRun(false); modelOn = true; kGrowScn[si](); modelOn = false;
            if (kGrowScn[si] != scnDismount) verifyClean(); // after a dismount the volume takes no more opens
            gScnName = label(1, ", power cut"); cutTest(kGrowScn[si], 0, 0xFFFFFFFF, c.big ? 4 : 11);
            gScnName = label(2, ", writes in any order until a flush"); reorderTest(kGrowScn[si], true, lite ? 2 : 4);
            gScnName = label(3, ", I/O error"); errTest(kGrowScn[si], lite ? 6 : 1, 0, 0xFFFFFFFF);
        }
    }
    gGrowKb = 0x7FFFFFF; gGrowOn = 1;
    if (c.cs == cfgs[0].cs && !c.big) { // the test's own check: without the flushes the same cuts DO damage
        u32 before = reorderDamage;
        gScnName = "basic, the cache without any flush"; reorderTest(scnBasic, false, 4);
        CHECK(reorderDamage > before, "the reorder test finds damage when the file system never flushes");
        outn("   images with damage when nothing is flushed (must be above 0): ", reorderDamage - before);
    }
    gFlushMode = false;
    // 2. fill the volume (not on the huge sparse volume: its FAT alone is 4 MB)
    if (G.ncl <= 80000) {
        gScnName = "fill";
        startRun(false); modelOn = true; scnFill(); modelOn = false; verifyClean();
        if (G.ncl < 1000) { gScnName = "fill, power cut"; cutTest(scnFill, 0, 0xFFFFFFFF, 0); }
        if (G.ncl < 1000) { gScnName = "fill, I/O error"; errTest(scnFill, 3, 0, 0xFFFFFFFF); }
    }
    // 4. a directory grows across a cluster boundary, and to its limit; every sector write, every I/O error
    u32 per = c.cs / 64;
    u32 pres[3] = {per - 2, 2 * per - 2, 4096 - 3};
    u32 np = per >= 2048 ? 2 : 3; // 128 KB clusters: boundary at 2048 and the limit; 16 KB: also a middle one
    if (per >= 2048) { pres[1] = 4096 - 3; }
    for (u32 pi = 0; pi < np; pi++) {
        gScnName = "directory growth"; gCtxB = pres[pi];
        formatImage(baseS, c, pres[pi]);
        startRun(false); modelOn = true; scnDirGrow(pres[pi], 6); modelOn = false;
        { const Rep &r = check(live); CHECK(r.damage() == 0, "directory growth: no damage"); CHECK(r.leaks == 0, "directory growth: no leaks"); CHECK(gV->Alloc->FreeClusters == r.freeCount, "directory growth: free count"); }
        gScnName = "directory growth, power cut";
        static u32 sPre; sPre = pres[pi];
        cutTest([]() { scnDirGrow(sPre, 6); }, 0, 0xFFFFFFFF, c.big ? 0 : 5);
        gScnName = "directory growth, I/O error";
        errTest([]() { scnDirGrow(sPre, 6); }, 1, 0, 0xFFFFFFFF);
        gFlushMode = true;
        gScnName = "directory growth, writes in any order until a flush";
        reorderTest([]() { scnDirGrow(sPre, 6); }, true, 2);
        gScnName = "directory growth, I/O error, flush mode";
        errTest([]() { scnDirGrow(sPre, 6); }, 1, 0, 0xFFFFFFFF);
        gFlushMode = false;
    }
    if (G.ncl < 1000) { // a small volume: the fill scenario with the drive's cache
        gFlushMode = true;
        gScnName = "fill, writes in any order until a flush"; reorderTest(scnFill, true, 1);
        gFlushMode = false;
    }
    outn("   ms ", timeMs() - t0);
}
// The driver's free count is too high (as after an error): a request for more than is free must end with "disk full" and leak nothing. Last: on the
// old allocator it never returns, and the watchdog ends the program.
static void driftTest(const Cfg &c) {
    gCfgName = c.name; gScnName = "drift";
    formatImage(baseS, c, 0); D.bytes = c.bytes;
    startRun(false); modelOn = false; armWatchdog(15000); scnDrift(); disarmWatchdog();
    const Rep &r = check(live);
    CHECK(r.damage() == 0, "drift: no damage"); CHECK(r.leaks == 0, "drift: a refused allocation leaks nothing");
}
// The level-2 file test of #780 (a file grown to 11.8 MB: 319 drive flushes, 0.46 MB/s): 11.8 MB appended in 112 KB writes on the game's partition, the drive
// flushes counted with the deferral off and on (the kernel's byte limit, 4 MB). The data read back must be what was written, and the disk the checker reads has no
// damage and no leak after the close.
static u32 growRun(const Cfg &c, bool on, u32 *published) {
    gCfgName = c.name; gScnName = on ? "11.8 MB grow, deferral on" : "11.8 MB grow, deferral off";
    gGrowOn = on; gGrowKb = 4096; gGrowMs = 0x7FFFFFF;
    formatImage(baseS, c, 0); D.bytes = c.bytes; gFlushMode = true;
    startRun(true); modelOn = false;
    xk::hardware::ide::H720Stats.GrowPublishes = xk::hardware::ide::H720Stats.GrowByBytes = xk::hardware::ide::H720Stats.AllocNoBarrier = 0;
    constexpr u32 W = 112 * 1024, N = 108;
    int h = newFile("\\big");
    for (u32 i = 0; i < N; i++) CHECK(NT_SUCCESS(hWrite(h, i * W, W, 600 + (i & 7))), "the write works");
    hClose(h);
    u32 flushes = nflush;
    const Rep &r = check(live);
    CHECK(r.damage() == 0 && r.leaks == 0 && r.files == 1, "11.8 MB grow: no damage, no leaks, the file is there");
    CHECK(nfound >= 1 && found[0].size == N * W, "11.8 MB grow: the size on the disk is what was written");
    h = openFile("\\big");
    for (u32 i = 0; i < N && h >= 0; i++) {
        u32 got = 0;
        NTSTATUS st = hRead(h, i * W, W, rbuf, &got);
        fillPat(wbuf, W, 600 + (i & 7), (u64)i * W);
        CHECK(NT_SUCCESS(st) && got == W && !memcmp(rbuf, wbuf, W), "11.8 MB grow: the bytes read are the bytes written");
        if (i == 3) break; // the first 448 KB and the end are enough: the data path is the same
    }
    if (h >= 0) { u32 got = 0; hRead(h, (N - 1) * W, W, rbuf, &got); fillPat(wbuf, W, 600 + ((N - 1) & 7), (u64)(N - 1) * W); CHECK(got == W && !memcmp(rbuf, wbuf, W), "11.8 MB grow: the last write's bytes"); hClose(h); }
    if (published) *published = xk::hardware::ide::H720Stats.GrowPublishes;
    outn("   AllocNoBarrier (links without a flush before them): ", xk::hardware::ide::H720Stats.AllocNoBarrier);
    gFlushMode = false; gGrowOn = 1; gGrowKb = 0x7FFFFFF;
    return flushes;
}
// The directory filled to its limit of 4096 entries by the driver itself (every create looks the name up first: this is the slow one).
static void fullDirectory(const Cfg &c) {
    gCfgName = c.name; gScnName = "4096 entries";
    formatImage(baseS, c, 0); D.bytes = c.bytes;
    startRun(false); modelOn = false;
    u32 ok = 0, refused = 0;
    for (u32 i = 0; i < 4100; i++) {
        char nm[24] = "\\e"; u32 k = 2, v = i; char t[12]; int tl = 0; do { t[tl++] = (char)('0' + v % 10); v /= 10; } while (v); while (tl) nm[k++] = t[--tl]; nm[k] = 0;
        int h = hOpen(nm, FILE_CREATE, FILE_NON_DIRECTORY_FILE);
        if (h >= 0) { ok++; hClose(h); } else refused++;
        if (i == 255 || i == 256 || i == 2047 || i == 2048 || i == 4094 || i == 4095) { const Rep &r = check(live); CHECK(r.damage() == 0, "directory at a boundary: no damage"); }
    }
    CHECK(ok == 4096 && refused == 4, "a directory holds 4096 entries, then refuses");
    outn("   created ", ok); outn("   refused ", refused);
    const Rep &r = check(live);
    CHECK(r.damage() == 0 && r.files == 4096, "full directory: no damage, 4096 files"); CHECK(r.leaks == 0, "full directory: no leaks");
    CHECK(gV->Alloc->FreeClusters == r.freeCount, "full directory: free count");
}

extern "C" void Start() {
    AddVectoredExceptionHandler(1, OnException);
    CreateThread(nullptr, 0, WatchdogThread, nullptr, 0, nullptr);
    u32 t0 = timeMs();
    out("hddfs_crash_sim: the real FATX write path against power cuts and I/O errors\n");
    for (u32 i = 0; i < sizeof cfgs / sizeof cfgs[0]; i++) runConfig(cfgs[i], i >= 2);
    fullDirectory(cfgs[0]);
    fullDirectory(cfgs[1]);
    driftTest(cfgs[0]);
    driftTest(cfgs[2]);
    {
        u32 pubOff = 0, pubOn = 0;
        u32 off = growRun(cfgs[2], false, &pubOff), on = growRun(cfgs[2], true, &pubOn);
        outn("11.8 MB in 108 writes of 112 KB: drive flushes with the deferral off: ", off);
        outn("11.8 MB in 108 writes of 112 KB: drive flushes with the deferral on: ", on);
        outn("   sizes published with it on: ", pubOn);
        CHECK(off >= 2 * 108, "without the deferral every growing write flushes the drive two or three times");
        CHECK(on * 8 < off && on <= 60, "with the deferral the same grow takes a few flushes");
    }
    out("-- totals\n");
    outn("power cuts checked: ", T.cuts); outn("fresh mounts of a cut image: ", T.remounts);
    outn("I/O error runs: ", T.errRuns); outn("I/O error runs with damage: ", T.errDamage);
    outn("clean runs verified: ", cleanRuns);
    outn("cut images where a folder lost its entry or became a file (cache partitions, which keep the folder move; must be above 0, the game partition refuses the move): ", T.cacheDirLoss);
    CHECK(T.cacheDirLoss > 0, "the checker sees a folder lost by a power cut in the folder move of the cache partitions");
    outn("images with the drive's cache in any order (flush mode, and the one without flushes): ", reorderImages);
    outn("   of those with damage (all of them from the run without flushes): ", reorderDamage);
    outn("leaked clusters (counted, not damage), largest in one image: ", T.leakMax);
    outn("leaked clusters, sum over all cut images: ", T.leakSum);
    outn("total ms: ", timeMs() - t0);
    outn("failures: ", (u64)failures);
    out(failures ? "FAIL\n" : "PASS\n");
    ExitProcess(failures ? 1 : 0);
}
