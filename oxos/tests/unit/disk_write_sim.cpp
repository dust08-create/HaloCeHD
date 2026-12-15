// Host check of the disk write guard (kernel/src/hardware/ide/disk_write_guard.h: the very code hard_disk.cpp runs) and of the kernel's own write loop (HDDFSTransferRun in
// kernel/src/filesystems/hddfs/read_plan.h, with a write) over a model disk: a fake 4 MB partition at the place of X:, a fake 4 KB block cache that writes through, and
// fragmented files. Checks: the guard's edges (the first and last sector, a command that straddles either end, overflow of the 64-bit sums, a wrong partition number
// or place, the config area, the levels), and that random writes (any start, length and buffer alignment, through the cache or straight to the disk) leave the model
// disk equal to what the file system meant, every write command is whole sectors and passes the guard, and no byte outside the file's clusters changes.
// Built like hddfs_split_sim.cpp (tools/hosttest/main.go): a Windows console program with its own memcpy, no C library.
#include <filesystems/hddfs/read_plan.h>
#include <hardware/ide/disk_write_guard.h>

using namespace xk::hardware::ide;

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
static int failures;
#define CHECK(c, label) do { if (!(c)) { failures++; if (failures < 12) outn("FAIL " label " line ", __LINE__); } } while (0)

// The level a cold start begins at (#908): 2 only when the proof ran and a game-folder partition (1, 6, 7) is proven; every other outcome stays at 1 with a reason.
// Whatever the level, C:, the config area, the partition tables and the whole disk stay refused.
static void startLevel() {
    unsigned char why;
    CHECK(WriteStartLevel(true, 1, 1u << 1, &why) == 2 && why == LEVEL2_STARTED, "proven E: starts level 2");
    CHECK(WriteStartLevel(true, 1, 1u << 7, &why) == 2 && why == LEVEL2_STARTED, "proven partition 7 starts level 2");
    CHECK(WriteStartLevel(true, 1, (1u << 3) | (1u << 4) | (1u << 5), &why) == 1 && why == LEVEL2_NOTHING, "cache partitions alone stay at 1");
    CHECK(WriteStartLevel(true, 1, 1u << 2, &why) == 1 && why == LEVEL2_NOTHING, "C: proven alone stays at 1");
    CHECK(WriteStartLevel(true, 1, 0, &why) == 1 && why == LEVEL2_NOTHING, "nothing proven stays at 1");
    CHECK(WriteStartLevel(true, 0, 0xFE, &why) == 1 && why == LEVEL2_NO_PROOF, "no run stays at 1");
    CHECK(WriteStartLevel(true, 2, 0xFE, &why) == 1 && why == LEVEL2_NO_PROOF, "skipped run stays at 1");
    CHECK(WriteStartLevel(false, 1, 0xFE, &why) == 1 && why == LEVEL2_NOT_ASKED, "build without level 2");
    // a started level 2 with C: proven too (a hostile table): C:, the config area and the tables are still refused
    WRITE_PROVEN pr[WRITE_PARTITIONS] = {};
    pr[1] = {0x55F400, 0x9896B0};
    pr[2] = {0x465400, 0xFA000};
    for (unsigned long gp = 0; gp < WRITE_PARTITIONS; gp++) {
        CHECK(!WriteSectorsAllowed(2, 0x465400, 1, pr, gp) && !WriteSectorsAllowed(2, 0x465400 + 0xFA000 - 1, 1, pr, gp), "C: refused at level 2");
        CHECK(!WriteSectorsAllowed(2, 0, 1, pr, gp) && !WriteSectorsAllowed(2, 0x3FF, 1, pr, gp) && !WriteSectorsAllowed(2, 0x200, 0x400, pr, gp), "config area refused");
    }
    CHECK(!WritePartitionAllowed(2, 2, 0x465400, 0xFA000, pr, 2) && !WritePartitionAllowed(2, 0, 0, 0x1000000, pr, 1), "C: and the whole disk refused");
    CHECK(WriteSectorsAllowed(2, 0x55F400, 8, pr, 1) && !WriteSectorsAllowed(2, 0x55F400, 8, pr, 6), "only the game's own partition");
}

// --- The guard's edges

static const unsigned long GP = 1; // the game's partition in these checks: E:

static void guardEdges() {
    WRITE_PROVEN none[WRITE_PARTITIONS] = {}, proven[WRITE_PARTITIONS] = {};
    proven[1] = {0x55F400, 0x9896B0}; // E:
    proven[2] = {0x465400, 0xFA000};  // C:
    const u64 F = WRITE_CACHE_FIRST, E = WRITE_CACHE_END, P = WRITE_CACHE_SECTORS;
    CHECK(F == 0x400 && P == 0x177000 && E == 0x400 + 3 * 0x177000, "constants");
    // level 1: the cache span only
    CHECK(WriteSectorsAllowed(1, F, 1, none, GP), "first sector");
    CHECK(WriteSectorsAllowed(1, E - 1, 1, none, GP), "last sector");
    CHECK(WriteSectorsAllowed(1, F, E - F, none, GP), "the whole span");
    CHECK(!WriteSectorsAllowed(1, F - 1, 1, none, GP), "one before");
    CHECK(!WriteSectorsAllowed(1, F - 1, 2, none, GP), "straddles the start");
    CHECK(!WriteSectorsAllowed(1, E, 1, none, GP), "one after");
    CHECK(!WriteSectorsAllowed(1, E - 1, 2, none, GP), "straddles the end");
    CHECK(!WriteSectorsAllowed(1, F, E - F + 1, none, GP), "span plus one");
    CHECK(!WriteSectorsAllowed(1, F, 0, none, GP), "zero sectors");
    CHECK(!WriteSectorsAllowed(1, 0, 1, none, GP) && !WriteSectorsAllowed(1, 3, 1, none, GP) && !WriteSectorsAllowed(1, 0x3FF, 1, none, GP), "config area");
    CHECK(!WriteSectorsAllowed(1, 0xFFFFFFFFFFFFFFFFull, 1, none, GP), "lba max");
    CHECK(!WriteSectorsAllowed(1, 0xFFFFFFFFFFFFFFFFull - 5, 100, none, GP), "lba plus count overflows");
    CHECK(!WriteSectorsAllowed(1, F, 0xFFFFFFFFFFFFFFFFull, none, GP), "count max");
    CHECK(!WriteSectorsAllowed(1, F + 1, 0xFFFFFFFFFFFFFFFFull - F, none, GP), "sum wraps to below the end");
    CHECK(!WriteSectorsAllowed(0, F, 1, none, GP), "level 0 writes nothing");
    CHECK(!WriteSectorsAllowed(1, 0x55F400, 8, proven, GP), "E: at level 1 even when proven");
    // level 2: proven places too, exactly
    CHECK(WriteSectorsAllowed(2, 0x55F400, 8, proven, GP) && WriteSectorsAllowed(2, 0x55F400 + 0x9896B0 - 1, 1, proven, GP), "E: at level 2");
    CHECK(!WriteSectorsAllowed(2, 0x55F400 + 0x9896B0 - 1, 2, proven, GP), "E: straddles its end");
    CHECK(!WriteSectorsAllowed(2, 0x55F400 - 1, 2, proven, GP), "E: straddles its start");
    CHECK(!WriteSectorsAllowed(2, 0x55F400, 8, none, GP), "E: unproven at level 2");
    CHECK(WriteSectorsAllowed(2, F, 8, none, GP), "cache at level 2 without any proof");
    CHECK(!WriteSectorsAllowed(2, 0, 1, proven, GP) && !WriteSectorsAllowed(2, 0x3FF, 2, proven, GP), "config area at level 2");
    CHECK(!WriteSectorsAllowed(2, 0xEE8AB0, 1, proven, GP), "F: unproven");
    // the partition check
    CHECK(WritePartitionAllowed(1, 3, F, P, none, GP) && WritePartitionAllowed(1, 4, F + P, P, none, GP) && WritePartitionAllowed(1, 5, F + 2 * P, P, none, GP), "X Y Z");
    CHECK(!WritePartitionAllowed(1, 3, F + P, P, none, GP), "number 3 at Y:'s place");
    CHECK(!WritePartitionAllowed(1, 4, F + P, P - 1, none, GP) && !WritePartitionAllowed(1, 4, F + P + 1, P, none, GP), "wrong length or start");
    CHECK(!WritePartitionAllowed(1, 0, F, P, none, GP) && !WritePartitionAllowed(1, 6, F, P, none, GP) && !WritePartitionAllowed(1, 8, F, P, none, GP), "other numbers");
    CHECK(!WritePartitionAllowed(1, 1, 0x55F400, 0x9896B0, proven, GP), "E: at level 1");
    CHECK(WritePartitionAllowed(2, 1, 0x55F400, 0x9896B0, proven, GP), "E: is the game's partition");
    CHECK(!WritePartitionAllowed(2, 2, 0x465400, 0xFA000, proven, GP) && !WritePartitionAllowed(2, 2, 0x465400, 0xFA000, proven, 2), "C: never, proven or named");
    CHECK(!WriteSectorsAllowed(2, 0x465400, 8, proven, 2) && !WriteSectorsAllowed(2, 0x465400, 8, proven, GP), "C: sectors never");
    {   // a proof that puts a partition over C: is no game partition either
        WRITE_PROVEN over[WRITE_PARTITIONS] = {};
        over[6] = {0x465800, 0x1000};
        CHECK(!WritePartitionAllowed(2, 6, 0x465800, 0x1000, over, 6) && !WriteSectorsAllowed(2, 0x465800, 8, over, 6), "a proof overlapping C:");
    }
    // only the game's own partition, whatever else is proven
    CHECK(!WriteSectorsAllowed(2, 0x55F400, 8, proven, 0) && !WriteSectorsAllowed(2, 0x55F400, 8, proven, 3) && !WriteSectorsAllowed(2, 0x55F400, 8, proven, 8),
          "E: when the game is not on it (none, X:, number 8)");
    CHECK(!WritePartitionAllowed(2, 1, 0x55F400, 0x9896B0, proven, 0) && !WritePartitionAllowed(2, 1, 0x55F400, 0x9896B0, proven, 6), "E: not the game's");
    CHECK(WriteSectorsAllowed(2, F, 8, none, 0) && WriteSectorsAllowed(2, F, 8, none, 2), "cache partitions at level 2 whatever the game");
    CHECK(!WriteGamePartitionValid(0) && !WriteGamePartitionValid(2) && !WriteGamePartitionValid(8) && WriteGamePartitionValid(1) && WriteGamePartitionValid(3) &&
          WriteGamePartitionValid(7), "game partition numbers");
    // the partition of an XBE path
    CHECK(WriteGamePartitionOfPath("\\Device\\Harddisk0\\Partition1\\Games\\default.xbe") == 1, "path: E:");
    CHECK(WriteGamePartitionOfPath("\\Device\\Harddisk0\\Partition7\\a.xbe") == 7 && WriteGamePartitionOfPath("\\Device\\Harddisk0\\Partition3\\a") == 3, "path: G: X:");
    CHECK(WriteGamePartitionOfPath("\\DEVICE\\HARDDISK0\\PARTITION1\\a.xbe") == 0, "path: another spelling fails closed");
    CHECK(WriteGamePartitionOfPath("\\Device\\Harddisk0\\Partition2\\xboxdash.xbe") == 0, "path: C: is never the game");
    CHECK(WriteGamePartitionOfPath("\\Device\\Harddisk0\\Partition0\\a.xbe") == 0 && WriteGamePartitionOfPath("\\Device\\Harddisk0\\Partition8\\a.xbe") == 0, "path: 0 and 8");
    CHECK(WriteGamePartitionOfPath("\\Device\\Harddisk0\\Partition1") == 0 && WriteGamePartitionOfPath("\\Device\\Harddisk0\\Partition12\\a.xbe") == 0, "path: no backslash, two digits");
    CHECK(WriteGamePartitionOfPath("\\Device\\CdRom0\\default.xbe") == 0 && WriteGamePartitionOfPath("\\??\\E:\\a.xbe") == 0 && WriteGamePartitionOfPath("") == 0 &&
          WriteGamePartitionOfPath("\\Device\\Harddisk0\\Partition") == 0 && WriteGamePartitionOfPath("\\Device\\Harddisk1\\Partition1\\a") == 0, "path: other places");
    CHECK(!WritePartitionAllowed(2, 1, 0x55F400, 0x9896B1, proven, GP) && !WritePartitionAllowed(2, 2, 0x465401, 0xFA000, proven, GP), "proven but different");
    CHECK(!WritePartitionAllowed(0, 3, F, P, none, GP), "level 0");
    CHECK(!WritePartitionAllowed(2, 3, 0, P, none, GP), "start below the config area");
    // the range helper alone
    CHECK(WriteRangeInside(10, 5, 10, 5) && !WriteRangeInside(10, 6, 10, 5) && !WriteRangeInside(9, 1, 10, 5) && !WriteRangeInside(15, 1, 10, 5), "range helper");
}

// --- A write on the model disk

static const u32 SECTOR = 512, BLOCK = 4096, CLUSTER = 16384, PART_BYTES = 4u << 20, NCL = PART_BYTES / CLUSTER;
static u8 disk[PART_BYTES];     // the model partition (X: shrunk to 4 MB), starting at absolute sector PART_LBA
static u8 expect[PART_BYTES];   // what the disk should hold after the writes
static u8 changed[PART_BYTES];  // bytes some command wrote
static u64 PART_LBA = WRITE_CACHE_FIRST;
static u64 cmds, refused;
static u64 allowLo[64], allowHi[64]; static int nallow;
static WRITE_PROVEN noProof[WRITE_PARTITIONS];

static bool inAllowed(u64 a, u64 n) { for (int i = 0; i < nallow; i++) if (a >= allowLo[i] && a + n <= allowHi[i]) return true; return false; }

// One disk write command: whole sectors, through the guard, as hard_disk.cpp's DiskStartTransfer sees it.
static bool diskWrite(u64 off, const void *buf, u32 n, bool viaCache) {
    CHECK(off % SECTOR == 0 && n % SECTOR == 0 && n > 0, "unaligned write command");
    CHECK(off + n <= PART_BYTES, "write past the partition");
    if (!viaCache) CHECK(inAllowed(off, n), "direct write outside the file's clusters");
    if (!WriteSectorsAllowed(WRITE_LEVEL_CACHE, PART_LBA + off / SECTOR, n / SECTOR, noProof, 0)) { refused++; return false; }
    memcpy(&disk[off], buf, n);
    for (u32 i = 0; i < n; i++) changed[off + i] = 1;
    cmds++;
    return true;
}
static void diskRead(u64 off, void *buf, u32 n) { memcpy(buf, &disk[off], n); }

static u8 cacheData[PART_BYTES / BLOCK][BLOCK]; static bool cacheHave[PART_BYTES / BLOCK];
static u8 *cacheBlockPtr(u64 block) {
    u64 i = block / BLOCK;
    if (!cacheHave[i]) { diskRead(block, cacheData[i], BLOCK); cacheHave[i] = true; }
    return cacheData[i];
}

static u8 raw[70 * CLUSTER + 64];
struct File { u32 clusters[64]; u32 n; u32 size; };

struct SimEnv {
    static constexpr ULONG BLOCK = ::BLOCK;
    void TouchByte(unsigned char *) {}
    // Direct: the dispatcher first invalidates the cache blocks the transfer covers, then writes the caller's buffer.
    NTSTATUS Direct(bool write, LONGLONG d, unsigned char *buffer, ULONG n) {
        if (!write) return 0;
        for (u64 b = (u64)d / BLOCK; b <= ((u64)d + n - 1) / BLOCK; b++) cacheHave[b] = false;
        return diskWrite((u64)d, buffer, n, false) ? 0 : -1;
    }
    // Cache: the block is read, the bytes are copied in, the covering sectors are written back (HDDFSWriteBlockRange, no batch).
    NTSTATUS Cache(bool write, LONGLONG d, unsigned char *buffer, ULONG n) {
        u64 block = (u64)d & ~(u64)(BLOCK - 1), start = (u64)d - block;
        u8 *data = cacheBlockPtr(block);
        if (!write) { memcpy(buffer, data + start, n); return 0; }
        memcpy(data + start, buffer, n);
        u64 first = start & ~(u64)(SECTOR - 1), end = (start + n + SECTOR - 1) & ~(u64)(SECTOR - 1);
        return diskWrite(block + first, data + first, (u32)(end - first), true) ? 0 : -1;
    }
};

static bool transfer(const File &f, u64 offset, u8 *buffer, u32 length) {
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
        ULONG used = 0;
        if (xk::filesystems::HDDFSTransferRun(env, (LONGLONG)d, run, buffer, false, true, SECTOR - 1, used) < 0) return false;
        offset += used; buffer += used; length -= used;
    }
    return true;
}

static u32 seed = 777;
static u32 rnd() { seed = seed * 1103515245u + 12345u; return (seed >> 8) & 0xFFFFFF; }

static void randomWrites() {
    for (u32 i = 0; i < PART_BYTES; i++) disk[i] = expect[i] = (u8)rnd();
    u64 writes = 0;
    for (int iter = 0; iter < 200; iter++) {
        File f; f.n = 1 + rnd() % 40;
        f.size = (f.n - 1) * CLUSTER + 1 + rnd() % CLUSTER;
        u32 c = rnd() % (NCL - 50);
        for (u32 i = 0; i < f.n; i++) { if (rnd() % 4 == 0) c = rnd() % NCL; else c = (c + 1) % NCL; f.clusters[i] = c; }
        for (int k = 0; k < 30; k++) {
            u32 off = rnd() % f.size, left = f.size - off;
            u32 len = k % 5 == 0 ? left : 1 + rnd() % (left < 100000 ? left : 100000);
            u32 mis = rnd() % 8;
            nallow = 0;
            for (u32 i = off / CLUSTER; i <= (off + len - 1) / CLUSTER; i++) {
                u64 lo = i == off / CLUSTER ? off % CLUSTER : 0;
                u64 hi = i == (off + len - 1) / CLUSTER ? (off + len - 1) % CLUSTER + 1 : CLUSTER;
                u64 a = (u64)f.clusters[i] * CLUSTER + lo, b = (u64)f.clusters[i] * CLUSTER + hi;
                if (nallow && allowHi[nallow - 1] == a) allowHi[nallow - 1] = b; else { allowLo[nallow] = a; allowHi[nallow] = b; nallow++; }
            }
            u8 *buf = raw + mis;
            for (u32 i = 0; i < len; i++) buf[i] = (u8)rnd();
            memset(changed, 0, sizeof changed);
            memset(cacheHave, 0, sizeof cacheHave);
            // the file system's own expectation: the bytes land in the file's clusters at their file offsets
            for (u32 i = 0; i < len; i++) expect[(u64)f.clusters[(off + i) / CLUSTER] * CLUSTER + (off + i) % CLUSTER] = buf[i];
            bool ok = transfer(f, off, buf, len);
            CHECK(ok, "write refused or failed");
            CHECK(memcmp(disk, expect, PART_BYTES) == 0, "DISK MISMATCH after a write");
            writes++;
        }
    }
    outn("random writes: ", writes); outn("write commands: ", cmds); outn("refused by the guard: ", refused);
    CHECK(refused == 0, "the guard refused a write inside the partition");
}

static void wrongPlace() {
    // the same partition model at another place: every write command must be refused, nothing may change
    u64 saved = PART_LBA;
    u64 places[] = {0, 0x300, WRITE_CACHE_END, 0x55F400}; // the file's 96 sectors lie wholly below the config end or above the span
    for (u64 p : places) {
        PART_LBA = p;
        memset(changed, 0, sizeof changed);
        File f; f.n = 3; f.size = 3 * CLUSTER; f.clusters[0] = 5; f.clusters[1] = 6; f.clusters[2] = 7;
        u8 *buf = raw; memset(buf, 0xA5, 3 * CLUSTER);
        static u8 before[CLUSTER]; memcpy(before, &disk[5 * CLUSTER], CLUSTER);
        nallow = 0; allowLo[0] = 0; allowHi[0] = PART_BYTES; nallow = 1;
        u64 r = refused;
        bool ok = transfer(f, 0, buf, 3 * CLUSTER);
        CHECK(!ok && refused > r, "a write outside the cache span went through");
        CHECK(memcmp(before, &disk[5 * CLUSTER], CLUSTER) == 0, "disk changed by a refused write");
    }
    PART_LBA = saved;
}

static int run() {
    guardEdges();
    startLevel();
    randomWrites();
    wrongPlace();
    outn("failures: ", (u64)failures);
    out(failures ? "FAIL\n" : "PASS\n");
    return failures != 0;
}

extern "C" void Start() { ExitProcess((u32)run()); }
