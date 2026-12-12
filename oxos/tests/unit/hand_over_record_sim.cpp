// Host check of the hand-over record's game path checks (kernel/src/titles/hand_over_record.h, the very header the kernel compiles): a good record, and one
// case for every field that must be refused (length, path length, a NUL early, a missing NUL, a bad character, not a device path, a trailing backslash, a wrong
// terminator, an address outside 1 to 64 MB). Built like hddfs_split_sim.cpp (see its first lines): freestanding, kernel32 only, a Windows console program.
#include <titles/hand_over_record.h>

typedef unsigned char u8;
typedef unsigned int u32;
extern "C" {
void *memset(void *d, int c, unsigned long long n) { u8 *a = (u8 *)d; while (n--) *a++ = (u8)c; return d; }
__declspec(dllimport) void *__stdcall GetStdHandle(u32);
__declspec(dllimport) int __stdcall WriteFile(void *, const void *, u32, u32 *, void *);
__declspec(dllimport) void __stdcall ExitProcess(u32);
}
static void out(const char *s) { u32 n = 0, w; while (s[n]) n++; WriteFile(GetStdHandle((u32)-11), s, n, &w, nullptr); }

using namespace xk::titles;
static int failures;
#define CHECK(c, label) do { if (!(c)) { failures++; out("FAIL: " label "\n"); } } while (0)

static unsigned long rec[HAND_OVER_V2_BYTES / 4];
static char got[HAND_OVER_PATH_BYTES];
static void build(const char *path) {
    memset(rec, 0, sizeof rec);
    rec[0] = HAND_OVER_MAGIC; rec[2] = HAND_OVER_VERSION_GAME;
    rec[0x3C / 4] = HAND_OVER_V2_BYTES;
    u32 n = 0; while (path[n]) { ((u8 *)rec)[0x44 + n] = (u8)path[n]; n++; }
    rec[0x40 / 4] = n;
    rec[HAND_OVER_V2_BYTES / 4 - 1] = HAND_OVER_TERMINATOR;
}
static unsigned long take() { return HandOverGamePath(rec, got); }
static bool same(const char *a, const char *b) { while (*a && *a == *b) { a++; b++; } return *a == *b; }

static int run() {
    static const char good[] = "\\Device\\Harddisk0\\Partition2\\Games\\Halo\\default.xbe";
    build(good);
    CHECK(take() == sizeof good - 1 && same(got, good), "a good record is taken");
    build(good); rec[0x3C / 4] = 0x3C;                       CHECK(take() == 0 && !got[0], "wrong length");
    build(good); rec[0x3C / 4] = 0x14C;                      CHECK(take() == 0 && !got[0], "wrong length (larger)");
    build(good); rec[0x40 / 4] = 0;                          CHECK(take() == 0, "path length 0");
    build(good); rec[0x40 / 4] = 256;                        CHECK(take() == 0, "path length 256");
    build(good); rec[0x40 / 4] = 5;                          CHECK(take() == 0 && !got[0], "path length shorter than the text");
    build(good); rec[0x40 / 4] = sizeof good + 3;            CHECK(take() == 0 && !got[0], "path length longer than the text");
    build(good); ((u8 *)rec)[0x44 + 12] = 0;                 CHECK(take() == 0 && !got[0], "a NUL inside the path");
    build(good); ((u8 *)rec)[0x44 + 12] = 0x07;              CHECK(take() == 0 && !got[0], "a control character");
    build(good); ((u8 *)rec)[0x44 + 12] = 0xC3;              CHECK(take() == 0 && !got[0], "a byte above 0x7E");
    build("Games\\Halo\\default.xbe");                       CHECK(take() == 0, "not a device path");
    build("\\Device\\Harddisk0\\Partition2\\Games\\");       CHECK(take() == 0, "trailing backslash");
    build("\\Device\\default.xbe");                          CHECK(take() == 19, "a file directly under the device name is a path");
    build(good); rec[HAND_OVER_V2_BYTES / 4 - 1] = 0;        CHECK(take() == 0 && !got[0], "wrong terminator");
    build(good); rec[HAND_OVER_V2_BYTES / 4 - 1] = HAND_OVER_TERMINATOR ^ 1; CHECK(take() == 0, "terminator off by one bit");
    { // the longest path: 255 characters
        char longest[256]; for (int i = 0; i < 255; i++) longest[i] = 'a'; longest[255] = 0;
        longest[0] = '\\'; longest[1] = 'D'; longest[2] = 'e'; longest[3] = 'v'; longest[4] = 'i'; longest[5] = 'c'; longest[6] = 'e'; longest[7] = '\\'; longest[100] = '\\';
        build(longest); CHECK(take() == 255, "255 characters");
    }
    CHECK(HandOverAddressOk(0x01000000, HAND_OVER_V2_BYTES), "address 16 MB");
    CHECK(!HandOverAddressOk(0x000FFFFC, HAND_OVER_V2_BYTES), "address below 1 MB");
    CHECK(!HandOverAddressOk(0x01000002, HAND_OVER_V2_BYTES), "address not 4-aligned");
    CHECK(HandOverAddressOk(0x04000000 - HAND_OVER_V2_BYTES, HAND_OVER_V2_BYTES), "record ends exactly at 64 MB");
    CHECK(!HandOverAddressOk(0x04000000 - HAND_OVER_V2_BYTES + 4, HAND_OVER_V2_BYTES), "record past 64 MB");
    out(failures ? "FAIL\n" : "PASS\n");
    return failures != 0;
}
extern "C" void Start() { ExitProcess((u32)run()); }
