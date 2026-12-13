// Host check of the kernel's own read step (HDDFSTransferRun and HDDFSPlanRun, kernel/src/filesystems/hddfs/read_plan.h: the very code dispatch.cpp runs) inside
// a copy of HDDFSTransfer's outer loop, over a fake disk and a fake 4 KB block cache and fragmented files. Checks: the bytes equal the file's, every disk
// command is sector-aligned and inside the clusters of the requested range, nothing is written before or after the caller's buffer, and how many commands
// the split saves. No C library is needed (a Windows console program with its own memcpy and kernel32's WriteFile):
//   clang++ -std=c++17 -O1 -ffreestanding -fno-exceptions -fno-rtti -nostdlib --target=x86_64-pc-windows-msvc -Ikernel/src tests/unit/hddfs_split_sim.cpp
//     -o hddfs_split_sim.exe -fuse-ld=lld -Wl,-entry:Start -Wl,-subsystem:console kernel32.lib      (kernel32.lib: llvm-dlltool from a .def with GetStdHandle, WriteFile, ExitProcess)
// or, with a C++ library, as any host program (main below is Start's body).
#include <filesystems/hddfs/read_plan.h>

typedef unsigned char u8;
typedef unsigned int u32;
typedef unsigned long long u64;
extern "C" {
void *memcpy(void *d, const void *s, __SIZE_TYPE__ n) { u8 *a = (u8 *)d; const u8 *b = (const u8 *)s; while (n--) *a++ = *b++; return d; }
void *memset(void *d, int c, __SIZE_TYPE__ n) { u8 *a = (u8 *)d; while (n--) *a++ = (u8)c; return d; }
int memcmp(const void *x, const void *y, __SIZE_TYPE__ n) { const u8 *a = (const u8 *)x, *b = (const u8 *)y; while (n--) { if (*a != *b) return *a - *b; a++; b++; } return 0; }
__declspec(dllimport) void *__stdcall GetStdHandle(u32);
__declspec(dllimport) int __stdcall WriteFile(void *, const void *, u32, u32 *, void *);
__declspec(dllimport) void __stdcall ExitProcess(u32);
}

static void out(const char *s) { u32 n = 0, w; while (s[n]) n++; WriteFile(GetStdHandle((u32)-11), s, n, &w, nullptr); }
static void outn(const char *label, u64 v) {
    char b[24]; int i = 23; b[i] = 0; if (!v) b[--i] = '0'; while (v) { b[--i] = (char)('0' + v % 10); v /= 10; }
    out(label); out(b + i); out("\n");
}

static const u32 SECTOR = 512, BLOCK = 4096, CLUSTER = 16384, DISK_BYTES = 4u << 20, NCL = DISK_BYTES / CLUSTER;
static u8 disk[DISK_BYTES];
static u64 cmds;
static int failures;
static u64 allowLo[64], allowHi[64]; static int nallow;
#define CHECK(c, label) do { if (!(c)) { failures++; if (failures < 10) outn("FAIL " label " line ", __LINE__); } } while (0)

static bool inAllowed(u64 a, u64 n) { for (int i = 0; i < nallow; i++) if (a >= allowLo[i] && a + n <= allowHi[i]) return true; return false; }
static void diskRead(u64 off, void *buf, u32 n, bool cacheBlock) {
    CHECK(off % SECTOR == 0 && n % SECTOR == 0 && n > 0, "unaligned command");
    CHECK(off + n <= DISK_BYTES, "past the disk");
    if (!cacheBlock) CHECK(inAllowed(off, n), "direct command outside the file's clusters");
    memcpy(buf, &disk[off], n);
    cmds++;
}

static u8 cacheData[DISK_BYTES / BLOCK][BLOCK]; static bool cacheHave[DISK_BYTES / BLOCK];
static u8 *cacheBlockPtr(u64 block) {
    u64 i = block / BLOCK;
    if (!cacheHave[i]) { diskRead(block, cacheData[i], BLOCK, true); cacheHave[i] = true; }
    return cacheData[i];
}

struct File { u32 clusters[64]; u32 n; u32 size; };

// What HDDFSExecuteRun needs from its surroundings: the fake disk and cache of this test, reads only.
// The caller's buffer lives in pages that may be reserved but not committed: the processor commits one by touching it (the title's exception handler), the
// disk's transfer refuses it (ProgramDmaPages), so a Direct into an uncommitted page fails.
static u8 raw[70 * CLUSTER + 64], ref[70 * CLUSTER];
static bool committed[(sizeof raw >> 12) + 2];
static u64 rawBase() { return (u64)(__UINTPTR_TYPE__)raw & ~(u64)0xFFF; }
static void commitRange(const u8 *p, u32 n) { for (u64 a = (u64)(__UINTPTR_TYPE__)p; n && a < (u64)(__UINTPTR_TYPE__)p + n; a = (a + 0x1000) & ~(u64)0xFFF) committed[(a - rawBase()) >> 12] = true; }
static bool rangeCommitted(const u8 *p, u32 n) { for (u64 a = (u64)(__UINTPTR_TYPE__)p; a < (u64)(__UINTPTR_TYPE__)p + n; a = (a + 0x1000) & ~(u64)0xFFF) if (!committed[(a - rawBase()) >> 12]) return false; return true; }
static u64 touches, dmaRefused;

// What HDDFSExecuteRun needs from its surroundings: the fake disk and cache of this test, reads only.
struct SimEnv {
    static constexpr ULONG BLOCK = ::BLOCK;
    void TouchByte(unsigned char *address) { touches++; commitRange(address, 1); }
    NTSTATUS Direct(bool, LONGLONG d, unsigned char *buffer, ULONG n) {
        if (!rangeCommitted(buffer, n)) { dmaRefused++; return -1; }
        diskRead((u64)d, buffer, n, false);
        return 0;
    }
    NTSTATUS Cache(bool, LONGLONG d, unsigned char *buffer, ULONG n) {
        u64 block = (u64)d & ~(u64)(BLOCK - 1);
        commitRange(buffer, n); // the processor's copy commits what it writes
        memcpy(buffer, cacheBlockPtr(block) + ((u64)d - block), n);
        return 0;
    }
};

// HDDFSTransfer's outer loop (cluster lookup, run over consecutive clusters, and the switch: with it off a read that would be split goes through the cache
// whole) around the kernel's HDDFSTransferRun. The loop is a copy of dispatch.cpp's, as in the pull request's own test; the step it calls is the kernel's.
static bool transfer(const File &f, u64 offset, u8 *buffer, u32 length, bool throughCache, bool split) {
    SimEnv env;
    while (length) {
        u32 within = (u32)offset & (CLUSTER - 1), idx = (u32)(offset / CLUSTER);
        if (idx >= f.n) return false;
        u32 run = CLUSTER - within, ci = idx;
        while (run < length) {
            if (ci + 1 >= f.n || f.clusters[ci + 1] != f.clusters[ci] + 1) break;
            ci++; run += CLUSTER;
        }
        if (run > length) run = length;
        u64 d = (u64)f.clusters[idx] * CLUSTER + within;
        bool through = throughCache;
        xk::filesystems::HDDFS_PLAN plan = xk::filesystems::HDDFSPlanRun((ULONG)d, run, SECTOR - 1, BLOCK, !through && !((ULONG)(__UINTPTR_TYPE__)buffer & 3), false);
        if (!split && (plan.Kind == xk::filesystems::HDDFS_PIECE_HEAD || plan.Kind == xk::filesystems::HDDFS_PIECE_MIDDLE)) through = true;
        ULONG used = 0;
        if (xk::filesystems::HDDFSTransferRun(env, (LONGLONG)d, run, buffer, through, false, SECTOR - 1, used) < 0) return false;
        offset += used; buffer += used; length -= used;
    }
    return true;
}

static u32 seed = 12345;
static u32 rnd() { seed = seed * 1103515245u + 12345u; return (seed >> 8) & 0xFFFFFF; }
static int run() {
    for (u32 i = 0; i < DISK_BYTES; i++) disk[i] = (u8)rnd();
    u64 cmdsOn = 0, cmdsOff = 0, reads = 0;
    for (int iter = 0; iter < 300; iter++) {
        File f; f.n = 1 + rnd() % 40;
        f.size = (f.n - 1) * CLUSTER + 1 + rnd() % CLUSTER;
        if (iter % 7 == 0) f.size = f.n * CLUSTER;
        u32 c = rnd() % (NCL - 50);
        for (u32 i = 0; i < f.n; i++) { if (rnd() % 4 == 0) c = rnd() % NCL; else c = (c + 1) % NCL; f.clusters[i] = c; }
        for (u32 i = 0; i < f.size; i++) ref[i] = disk[(u64)f.clusters[i / CLUSTER] * CLUSTER + i % CLUSTER];
        for (int k = 0; k < 40; k++) {
            u32 off = rnd() % f.size, left = f.size - off;
            u32 len = k % 5 == 0 ? left : 1 + rnd() % (left < 100000 ? left : 100000);
            if (k % 11 == 0) { off = f.size - 1 - rnd() % (f.size < 600 ? f.size : 600); left = f.size - off; len = left; }
            u32 mis = rnd() % 8;
            bool through = rnd() % 4 == 0;
            nallow = 0;
            for (u32 i = off / CLUSTER; i <= (off + len - 1) / CLUSTER; i++) {
                u64 lo = i == off / CLUSTER ? off % CLUSTER : 0;
                u64 hi = i == (off + len - 1) / CLUSTER ? (off + len - 1) % CLUSTER + 1 : CLUSTER;
                u64 a = (u64)f.clusters[i] * CLUSTER + lo, b = (u64)f.clusters[i] * CLUSTER + hi;
                if (nallow && allowHi[nallow - 1] == a) allowHi[nallow - 1] = b; else { allowLo[nallow] = a; allowHi[nallow] = b; nallow++; }
            }
            bool uncommitted = rnd() % 3 == 0; // the buffer's pages are reserved only
            bool oldOk = false;
            for (int s = 0; s < 2; s++) {
                memset(cacheHave, 0, sizeof cacheHave);
                memset(raw, 0xEE, len + 16);
                memset(committed, !uncommitted, sizeof committed);
                u8 *buf = raw + mis;
                cmds = 0;
                bool ok = transfer(f, off, buf, len, through, s == 1);
                if (s == 0) oldOk = ok; // the switch off is the old rule (a whole piece goes by DMA, the rest through the cache)
                if (!uncommitted) CHECK(ok, "transfer failed");
                else if (s == 1) CHECK(ok || !oldOk, "read into reserved pages worked before the split and fails now");
                if (!ok) continue;
                CHECK(memcmp(buf, ref + off, len) == 0, "DATA MISMATCH");
                for (u32 i = 0; i < mis; i++) CHECK(raw[i] == 0xEE, "wrote before the buffer");
                for (u32 i = mis + len; i < len + 16; i++) CHECK(raw[i] == 0xEE, "wrote after the buffer");
                (s ? cmdsOn : cmdsOff) += cmds;
            }
            reads++;
        }
    }
    outn("random reads: ", reads); outn("commands, split OFF: ", cmdsOff); outn("commands, split ON: ", cmdsOn);
    outn("middle pieces touched first: ", touches); outn("direct transfers refused (reserved page, a whole piece as before the split): ", dmaRefused);
    CHECK(touches > 0, "the touch never ran");
    outn("failures: ", (u64)failures);
    out(failures ? "FAIL\n" : "PASS\n");
    return failures != 0;
}

extern "C" void Start() { ExitProcess((u32)run()); }
