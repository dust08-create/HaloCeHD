// Host check of the cache database copies (kernel/src/hardware/ide/cache_db.h, the very header hard_disk.cpp compiles): the checks on one copy, and boot after
// boot of a model console: XAPI's own table code (XapiSelectCachePartition, decomp 0x157A7, ported below), the kernel's read and write of sector 4 as
// hard_disk.cpp's CacheDbTransfer does them, and a format that fills the chosen partition's header with 0xFF (XAPI's format, decomp 0x18C80). Checks: a new
// title (Halo CE HD) formats once and then finds its partition at every later start; stock Halo keeps its partition; the two never share one (D-arch-201);
// a format wipes only the copy in its own partition; a changed real sector (a stock kernel ran) makes every copy stale; with no copy kept the console
// behaves as before (a format at every start).
// Built like hand_over_record_sim.cpp: freestanding, kernel32 only, a Windows console program.
#include <hardware/ide/cache_db.h>

typedef unsigned char u8;
typedef unsigned int u32;
extern "C" {
void *memset(void *d, int c, unsigned long long n) { u8 *a = (u8 *)d; while (n--) *a++ = (u8)c; return d; }
void *memcpy(void *d, const void *s, unsigned long long n) { u8 *a = (u8 *)d; const u8 *b = (const u8 *)s; while (n--) *a++ = *b++; return d; }
__declspec(dllimport) void *__stdcall GetStdHandle(u32);
__declspec(dllimport) int __stdcall WriteFile(void *, const void *, u32, u32 *, void *);
__declspec(dllimport) void __stdcall ExitProcess(u32);
}
static void out(const char *s) { u32 n = 0, w; while (s[n]) n++; WriteFile(GetStdHandle((u32)-11), s, n, &w, nullptr); }

using namespace xk::hardware::ide;
static int failures;
#define CHECK(c, label) do { if (!(c)) { failures++; out("FAIL: " label "\n"); } } while (0)

constexpr u32 STOCK = 0x4D530004, H720 = 0x48373230, OTHER = 0x41560001;

// --- The model disk: sector 4, and the 4 KB header of partitions 3, 4 and 5 (copies at CACHE_DB_COPY_AT)
static u8 sector4[CACHE_DB_BYTES];
static u8 header[6][0x1000];
static bool writable[6] = {false, false, false, true, true, true}; // the guard's answer for partitions 3-5 (level 1)

static void formatPart(u32 n) { memset(header[n], 0xFF, 0x1000); header[n][0] = 'F'; }

// hard_disk.cpp CacheDbTransfer, over the model
static void kernelRead(u8 *buffer) {
    u8 table[CACHE_DB_BYTES];
    memcpy(table, sector4, sizeof table);
    u32 realSum = CacheDbSum(table, CACHE_DB_BYTES), generation = 0;
    bool have = false;
    for (u32 n = 3; n <= 5; n++) {
        const CACHE_DB_COPY &c = *(const CACHE_DB_COPY *)(header[n] + CACHE_DB_COPY_AT);
        if (CacheDbNewer(c, realSum, have, generation)) {
            have = true;
            generation = c.Generation;
            memcpy(table, c.Table, sizeof table);
        }
    }
    memcpy(buffer, table, sizeof table);
}
static bool kernelWrite(const u8 *buffer) {
    u32 realSum = CacheDbSum(sector4, CACHE_DB_BYTES), generation = 0;
    bool have = false;
    for (u32 n = 3; n <= 5; n++) {
        const CACHE_DB_COPY &c = *(const CACHE_DB_COPY *)(header[n] + CACHE_DB_COPY_AT);
        if (CacheDbNewer(c, realSum, have, generation)) {
            have = true;
            generation = c.Generation;
        }
    }
    static CACHE_DB_COPY copy;
    CacheDbMake(copy, buffer, generation + 1, realSum);
    u32 kept = 0;
    for (u32 n = 3; n <= 5; n++) {
        if (writable[n]) {
            memcpy(header[n] + CACHE_DB_COPY_AT, &copy, sizeof copy);
            kept++;
        }
    }
    return kept != 0;
}

// --- XAPI (decomp 000157a7.c), with param_1 = 0 as XMountUtilityDrive passes it and HalDiskCachePartitionCount = 3. The table is 128 dwords: a magic, a
// version, then {title ID, partition index, in use} entries, most recent first, and 0xAA550000 last. Returns the partition number; *Format = 1 for a title the
// table does not list.
static u32 xapiSelect(u32 title, u32 *Format) {
    u32 t[128];
    kernelRead((u8 *)t);
    if (t[0] != 0x97315286 || t[127] != 0xAA550000 || t[1] != 2) {
        memset(t, 0, sizeof t);
        t[0] = 0x97315286, t[1] = 2, t[127] = 0xAA550000;
    }
    const u32 count = 3;
    u32 part = 0, index = count - 1;
    *Format = 1;
    for (u32 i = 0; i < count; i++) {
        if (t[2 + 3 * i] == title && t[4 + 3 * i]) {
            part = t[3 + 3 * i] + 3, *Format = 0, index = i;
            break;
        }
    }
    if (*Format) {
        for (u32 p = 0; p < count; p++) { // the last partition no entry holds
            u32 i = 0;
            while (i < count && !(t[4 + 3 * i] && t[3 + 3 * i] == p))
                i++;
            if (i == count)
                part = p + 3;
        }
        if (!part)
            part = t[3 + 3 * (count - 1)] + 3; // all held: the least recently used entry's
    }
    if (part >= count + 3)
        part = count + 2;
    for (u32 i = index; i; i--) // entries 0 .. index-1 move down one
        for (u32 k = 0; k < 3; k++)
            t[2 + 3 * i + k] = t[2 + 3 * (i - 1) + k];
    t[2] = title, t[3] = part - 3, t[4] = 1;
    kernelWrite((const u8 *)t); // XAPI ignores the result
    return part;
}

// One title start: the select, then the format XMountUtilityDrive does for a title the table did not list.
static u32 boot(u32 title, u32 *Format) {
    u32 part = xapiSelect(title, Format);
    if (*Format)
        formatPart(part);
    return part;
}

static void resetDisk(bool stockListed) {
    memset(sector4, 0, sizeof sector4);
    for (u32 n = 3; n <= 5; n++)
        formatPart(n);
    if (stockListed) { // what the stock kernel left: Halo on Z: (index 2), as seen on a retail disk (spec/oxos_internal/05 §8)
        u32 *t = (u32 *)sector4;
        t[0] = 0x97315286, t[1] = 2, t[2] = STOCK, t[3] = 2, t[4] = 1, t[127] = 0xAA550000;
    }
    for (u32 n = 3; n <= 5; n++)
        writable[n] = true;
}

static void oneCopy() {
    static u8 table[CACHE_DB_BYTES];
    static CACHE_DB_COPY c;
    for (u32 i = 0; i < CACHE_DB_BYTES; i++)
        table[i] = (u8)(i * 7);
    CacheDbMake(c, table, 5, 0x1234);
    CHECK(CacheDbCopyValid(c), "a made copy is valid");
    CHECK(CacheDbNewer(c, 0x1234, false, 0) && CacheDbNewer(c, 0x1234, true, 4) && !CacheDbNewer(c, 0x1234, true, 5) && !CacheDbNewer(c, 0x1234, true, 6),
          "newer only above the best");
    CHECK(!CacheDbNewer(c, 0x1235, false, 0), "a copy made from another real sector is stale");
    CHECK(CacheDbNewer(c, 0x1234, true, 0xFFFFFFF0u), "generations compare across the wrap");
    c.Table[17] ^= 1;
    CHECK(!CacheDbCopyValid(c), "a changed table fails its sum");
    CacheDbMake(c, table, 5, 0x1234);
    c.Magic++;
    CHECK(!CacheDbCopyValid(c), "a wrong magic is not a copy");
    CacheDbMake(c, table, 5, 0x1234);
    c.Version = 2;
    CHECK(!CacheDbCopyValid(c), "an unknown version is not a copy");
    static u8 ff[sizeof(CACHE_DB_COPY)];
    memset(ff, 0xFF, sizeof ff);
    CHECK(!CacheDbCopyValid(*(const CACHE_DB_COPY *)ff), "a formatted header holds no copy");
    memset(ff, 0, sizeof ff);
    CHECK(!CacheDbCopyValid(*(const CACHE_DB_COPY *)ff), "a zeroed header holds no copy");
    CHECK(CacheDbIsAccess(0x800, 0x200) && !CacheDbIsAccess(0x800, 0x400) && !CacheDbIsAccess(0x600, 0x400) && !CacheDbIsAccess(0, 0x80000) &&
              !CacheDbIsAccess(0xA00, 0x200),
          "only the whole sector 4 is served from the copies");
    CHECK(CACHE_DB_COPY_AT >= 0x14 && CACHE_DB_COPY_AT + sizeof(CACHE_DB_COPY) <= 0x1000, "the copy lies in the FATX header's padding");
}

static void boots() {
    u32 format = 0;
    // The owner's disk: the stock kernel listed Halo on Z:. Stock Halo under OXOS keeps it, unformatted.
    resetDisk(true);
    CHECK(boot(STOCK, &format) == 5 && !format, "stock Halo keeps Z:");
    // Halo CE HD: formatted once, on a partition stock Halo does not hold, then found at every start.
    u32 mine = boot(H720, &format);
    CHECK(format && mine != 5, "Halo CE HD gets its own partition, formatted once");
    for (u32 i = 0; i < 4; i++) {
        CHECK(boot(H720, &format) == mine && !format, "Halo CE HD finds its partition again");
        CHECK(boot(STOCK, &format) == 5 && !format, "stock Halo still finds Z:");
    }
    // The first format wiped the copy in its own partition; the next write put it back: all three hold one now.
    for (u32 n = 3; n <= 5; n++)
        CHECK(CacheDbCopyValid(*(const CACHE_DB_COPY *)(header[n] + CACHE_DB_COPY_AT)), "every cache partition holds a copy");
    // Another title takes the last free partition; both Halos keep theirs.
    u32 other = boot(OTHER, &format);
    CHECK(format && other != 5 && other != mine, "a third title takes the third partition");
    CHECK(boot(H720, &format) == mine && !format && boot(STOCK, &format) == 5 && !format, "the two Halos keep theirs");
    // A dashboard formats the partition of the newest copy: the two others keep it.
    formatPart(mine);
    CHECK(boot(H720, &format) == mine && !format, "one partition formatted: the others' copies still list the title");
    // A stock kernel rewrote sector 4 (it ran something): every copy is stale, the real table decides, once.
    u32 *t = (u32 *)sector4;
    t[2] = OTHER, t[3] = 0, t[4] = 1, t[5] = STOCK, t[6] = 2, t[7] = 1;
    CHECK(boot(H720, &format) != 0 && format, "a changed real sector: the title formats once");
    CHECK(boot(H720, &format) && !format, "then it is found again");
}

static void noCopies() {
    u32 format = 0;
    // No cache partition at its retail place (or the level is 0): nothing can be kept, and the console behaves as before the copies: format at every start.
    resetDisk(true);
    for (u32 n = 3; n <= 5; n++)
        writable[n] = false;
    u32 first = boot(H720, &format);
    CHECK(format, "first start formats");
    CHECK(boot(H720, &format) == first && format, "without a copy the title formats the same partition again");
    // A blank disk (no table at all): the first title formats, then finds its partition.
    resetDisk(false);
    u32 p = boot(H720, &format);
    CHECK(format && boot(H720, &format) == p && !format, "blank sector 4: formatted once, then found");
}

static int run() {
    oneCopy();
    boots();
    noCopies();
    out(failures ? "FAIL\n" : "PASS\n");
    return failures != 0;
}
extern "C" void Start() { ExitProcess((u32)run()); }
