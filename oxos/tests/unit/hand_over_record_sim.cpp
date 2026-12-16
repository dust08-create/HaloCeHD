// Host check of the hand-over record version 3 (kernel/src/titles/hand_over_record.h, the very header the kernel compiles): the game path checks (a good record, and
// one case for every field that must be refused), the version table (2 is not taken), the partition table of the host's answers (a good one, and every malformed
// field), the 32-bit overflow cases, the first-sector checksum, and every reason the comparison with this kernel's layout can end in (#780, D-arch-277). Built like
// hddfs_split_sim.cpp (see its first lines): freestanding, kernel32 only, a Windows console program.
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

static unsigned long rec[HAND_OVER_V5_BYTES / 4];
static char got[HAND_OVER_PATH_BYTES];
// The entry n's words in the record.
static unsigned long *ent(u32 n) { return rec + HAND_OVER_PART_TABLE / 4 + n * HAND_OVER_PART_WORDS; }
static void build(const char *path) {
    memset(rec, 0, sizeof rec);
    rec[0] = HAND_OVER_MAGIC; rec[2] = HAND_OVER_VERSION;
    rec[0x3C / 4] = HAND_OVER_V3_BYTES;
    u32 n = 0; while (path[n]) { ((u8 *)rec)[0x44 + n] = (u8)path[n]; n++; }
    rec[0x40 / 4] = n;
    rec[HAND_OVER_TERMINATOR_AT / 4] = HAND_OVER_TERMINATOR;
    rec[HAND_OVER_PARTS_AT / 4] = HAND_OVER_PARTS_MAGIC;
    rec[HAND_OVER_PARTS_AT / 4 + 1] = HAND_OVER_PART_COUNT;
    rec[HAND_OVER_END_AT / 4] = HAND_OVER_END_MAGIC;
}
// Partition n as a host reports it: opened, start and length, a checksum.
static void part(u32 n, unsigned long long start, unsigned long long length, unsigned long sum, unsigned long flags) {
    unsigned long *w = ent(n);
    w[0] = 0; w[1] = flags; w[2] = (unsigned long)start; w[3] = (unsigned long)(start >> 32); w[4] = (unsigned long)length; w[5] = (unsigned long)(length >> 32);
    w[6] = sum; w[7] = 0; w[8] = n; w[9] = 0;
}
static unsigned long take() { return HandOverGamePath(rec, got); }
static bool same(const char *a, const char *b) { while (*a && *a == *b) { a++; b++; } return *a == *b; }

static HOST_ENTRY tab[HAND_OVER_PART_COUNT];
static bool parts() { return HandOverParts(rec, tab); }
static bool zeroTable() { for (u32 i = 0; i < HAND_OVER_PART_COUNT; i++) if (tab[i].Start || tab[i].Length || tab[i].Sum || tab[i].Flags) return false; return true; }

static void gamePath() {
    static const char good[] = "\\Device\\Harddisk0\\Partition2\\Games\\Halo\\default.xbe";
    build(good);
    CHECK(take() == sizeof good - 1 && same(got, good), "a good record is taken");
    build(good); rec[0x3C / 4] = 0x3C;                       CHECK(take() == 0 && !got[0], "wrong length");
    build(good); rec[0x3C / 4] = 0x148;                      CHECK(take() == 0 && !got[0], "the version 2 length is refused");
    build(good); rec[0x3C / 4] = 0x298;                      CHECK(take() == 0 && !got[0], "wrong length (larger)");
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
    { // the launch's own form "root;rest" (#893): D: is root
        static const char root[] = "\\Device\\Harddisk0\\Partition2\\Games\\Halo;h720dev\\xbx\\default.xbe";
        build(root);
        CHECK(take() == sizeof root - 1 && same(got, root), "root;rest is taken as it is");
        CHECK(HandOverGameFolder(got) == 39 && same(got, "\\Device\\Harddisk0\\Partition2\\Games\\Halo\\h720dev\\xbx\\default.xbe"), "root;rest: the folder is root, the path root\\rest");
        build(good); take();
        CHECK(HandOverGameFolder(got) == 39 && same(got, good), "a plain path: the folder is up to its last backslash, the path is unchanged");
        build("\\Device\\Harddisk0\\Partition2\\Games\\Halo;test.xbe");   CHECK(take() > 0, "root;file at the root");
        build("\\Device\\Harddisk0\\Partition2;a;b.xbe");                 CHECK(take() == 0 && !got[0], "two semicolons");
        build("\\Device\\Harddisk0\\Partition2\\;a.xbe");                 CHECK(take() == 0, "root ends in a backslash");
        build("\\Device\\Harddisk0\\Partition2;\\a.xbe");                 CHECK(take() == 0, "rest starts with a backslash");
        build("\\Device\\Harddisk0\\Partition2;");                        CHECK(take() == 0, "empty rest");
        build("\\Device\\Harddisk0\\Partition2;sub\\");                   CHECK(take() == 0, "rest ends in a backslash");
        build("\\Device\\;a.xbe");                                        CHECK(take() == 0, "no root beyond the device prefix");
        build(";a.xbe");                                                  CHECK(take() == 0, "no root at all");
        build("Games\\Halo;a.xbe");                                       CHECK(take() == 0, "root is no device path");
    }
    build(good); rec[HAND_OVER_TERMINATOR_AT / 4] = 0;       CHECK(take() == 0 && !got[0], "wrong terminator");
    build(good); rec[HAND_OVER_TERMINATOR_AT / 4] = HAND_OVER_TERMINATOR ^ 1; CHECK(take() == 0, "terminator off by one bit");
    { // the longest path: 255 characters
        char longest[256]; for (int i = 0; i < 255; i++) longest[i] = 'a'; longest[255] = 0;
        longest[0] = '\\'; longest[1] = 'D'; longest[2] = 'e'; longest[3] = 'v'; longest[4] = 'i'; longest[5] = 'c'; longest[6] = 'e'; longest[7] = '\\'; longest[100] = '\\';
        build(longest); CHECK(take() == 255, "255 characters");
    }
    CHECK(HandOverAddressOk(0x01000000, HAND_OVER_V3_BYTES), "address 16 MB");
    CHECK(!HandOverAddressOk(0x000FFFFC, HAND_OVER_V3_BYTES), "address below 1 MB");
    CHECK(!HandOverAddressOk(0x01000002, HAND_OVER_V3_BYTES), "address not 4-aligned");
    CHECK(HandOverAddressOk(0x04000000 - HAND_OVER_V3_BYTES, HAND_OVER_V3_BYTES), "record ends exactly at 64 MB");
    CHECK(!HandOverAddressOk(0x04000000 - HAND_OVER_V3_BYTES + 4, HAND_OVER_V3_BYTES), "record past 64 MB");
    CHECK(HandOverVersionKnown(1) && HandOverVersionKnown(3), "versions 1 and 3 are taken");
    CHECK(!HandOverVersionKnown(2) && !HandOverVersionKnown(0) && !HandOverVersionKnown(6) && !HandOverVersionKnown(0xFFFFFFFF), "version 2 and the others are not");
    CHECK(HAND_OVER_V3_BYTES == HAND_OVER_END_AT + 4 && HAND_OVER_END_AT == HAND_OVER_PART_TABLE + HAND_OVER_PART_COUNT * HAND_OVER_PART_WORDS * 4, "the table's layout adds up");
}

static void table() {
    build("\\Device\\Harddisk0\\Partition2\\Games\\Halo\\default.xbe");
    part(1, 0x55F400, 0x9896B0, 0, HOST_PART_OPENED | HOST_PART_LENGTH | HOST_PART_START);
    part(2, 0x465400, 0xFA000, 0, HOST_PART_OPENED | HOST_PART_LENGTH | HOST_PART_START);
    part(3, 0, 0x177000, 0x1234, HOST_PART_OPENED | HOST_PART_LENGTH | HOST_PART_SUM);
    // 4 and 5: a host without such a partition: everything zero
    part(6, 0xEE8AB0, 0x200000, 0, HOST_PART_OPENED | HOST_PART_LENGTH | HOST_PART_START);
    CHECK(parts(), "a good table");
    CHECK(tab[0].Flags == 0 && tab[0].Start == 0 && tab[0].Length == 0, "entry 0 stays empty");
    CHECK(tab[1].Start == 0x55F400 && tab[1].Length == 0x9896B0 && tab[1].Flags == (HOST_KEPT_OK | HOST_KEPT_LENGTH | HOST_KEPT_START), "E: as reported");
    CHECK(tab[3].Start == 0 && tab[3].Length == 0x177000 && tab[3].Sum == 0x1234 && tab[3].Flags == (HOST_KEPT_OK | HOST_KEPT_LENGTH | HOST_KEPT_SUM), "length and sum only");
    CHECK(tab[4].Flags == 0 && tab[5].Flags == 0 && tab[7].Flags == 0, "partitions the host does not have");
    // a failed open: the status is set, the flags are not
    ent(4)[0] = 0xC0000034; ent(4)[8] = 0; CHECK(parts() && tab[4].Flags == 0 && tab[4].Status == 0xC0000034 && tab[4].RawFlags == 0 && tab[1].Status == 0 && tab[1].RawFlags == 0x0B, "a failed open keeps no flags, but its status stays readable (#908)");
    ent(4)[1] = HOST_PART_LENGTH | HOST_PART_START; ent(4)[4] = 5; ent(4)[2] = 7;
    CHECK(parts() && !(tab[4].Flags & HOST_KEPT_OK) && (tab[4].Flags & HOST_KEPT_LENGTH), "values with an error status are never OK");
    part(4, 0, 0, 0, 0);
    // malformed tables
    build("\\Device\\Harddisk0\\Partition2\\default.xbe"); part(1, 1, 1, 0, HOST_PART_OPENED | HOST_PART_LENGTH);
    rec[0x3C / 4] = 0x148;                      CHECK(!parts() && zeroTable(), "version 2 length");
    build("\\Device\\Harddisk0\\Partition2\\default.xbe"); rec[HAND_OVER_PARTS_AT / 4] ^= 1;      CHECK(!parts() && zeroTable(), "table magic");
    build("\\Device\\Harddisk0\\Partition2\\default.xbe"); rec[HAND_OVER_PARTS_AT / 4 + 1] = 7;   CHECK(!parts(), "count 7");
    build("\\Device\\Harddisk0\\Partition2\\default.xbe"); rec[HAND_OVER_PARTS_AT / 4 + 1] = 9;   CHECK(!parts(), "count 9");
    build("\\Device\\Harddisk0\\Partition2\\default.xbe"); rec[HAND_OVER_END_AT / 4] = 0;         CHECK(!parts(), "end magic");
    build("\\Device\\Harddisk0\\Partition2\\default.xbe"); part(2, 1, 1, 0, 0x10);                CHECK(!parts() && zeroTable(), "an undefined flag");
    build("\\Device\\Harddisk0\\Partition2\\default.xbe"); part(2, 1, 1, 0, 8); ent(2)[7] = 1;    CHECK(!parts(), "a reserved word");
    build("\\Device\\Harddisk0\\Partition2\\default.xbe"); part(2, 1, 1, 0, 8); ent(2)[9] = 1;    CHECK(!parts(), "the other reserved word");
    build("\\Device\\Harddisk0\\Partition2\\default.xbe"); ent(0)[1] = 8;                         CHECK(!parts(), "entry 0 with a flag");
    build("\\Device\\Harddisk0\\Partition2\\default.xbe"); ent(0)[4] = 1;                         CHECK(!parts(), "entry 0 with a length");
    build("\\Device\\Harddisk0\\Partition2\\default.xbe"); part(2, 1, 1, 0, 8); ent(2)[8] = 0x100; CHECK(!parts(), "a number over 255");
    // 64-bit / 48-bit LBA: >32-bit (4 TB / 16 TB) fits; >= 48-bit LBA or start + length > 2^48 sets HOST_KEPT_BIG
    build("\\Device\\Harddisk0\\Partition2\\default.xbe");
    part(2, 0x100000000ull, 5, 0, HOST_PART_OPENED | HOST_PART_LENGTH | HOST_PART_START);         CHECK(parts() && !(tab[2].Flags & HOST_KEPT_BIG) && tab[2].Start == 0x100000000ull, "start over 32 bits fits");
    part(2, 5, 0x100000000ull, 0, HOST_PART_OPENED | HOST_PART_LENGTH | HOST_PART_START);         CHECK(parts() && !(tab[2].Flags & HOST_KEPT_BIG) && tab[2].Length == 0x100000000ull, "length over 32 bits fits");
    part(2, 0xEE8AB0ull, 0x1D0D23350ull, 0, HOST_PART_OPENED | HOST_PART_LENGTH | HOST_PART_START); CHECK(parts() && !(tab[2].Flags & HOST_KEPT_BIG) && tab[2].Length == 0x1D0D23350ull, "4 TB partition fits");
    part(2, 0x400000000ull, 0x400000000ull, 0, HOST_PART_OPENED | HOST_PART_LENGTH | HOST_PART_START); CHECK(parts() && !(tab[2].Flags & HOST_KEPT_BIG) && tab[2].Start == 0x400000000ull && tab[2].Length == 0x400000000ull, "16 TB partition fits");
    part(2, HOST_LBA48_LIMIT, 5, 0, HOST_PART_OPENED | HOST_PART_LENGTH | HOST_PART_START);       CHECK(parts() && (tab[2].Flags & HOST_KEPT_BIG), "start >= 48-bit LBA");
    part(2, 5, HOST_LBA48_LIMIT, 0, HOST_PART_OPENED | HOST_PART_LENGTH | HOST_PART_START);       CHECK(parts() && (tab[2].Flags & HOST_KEPT_BIG), "length >= 48-bit LBA");
    part(2, 0xFFFFFFFFFFFFFFF0ull, 0x20, 0, HOST_PART_OPENED | HOST_PART_LENGTH | HOST_PART_START); CHECK(parts() && (tab[2].Flags & HOST_KEPT_BIG), "start plus length wraps u64");
    part(2, HOST_LBA48_LIMIT - 0x10, 0x10, 0, HOST_PART_OPENED | HOST_PART_LENGTH | HOST_PART_START); CHECK(parts() && !(tab[2].Flags & HOST_KEPT_BIG), "start plus length is 2^48 (last 48-bit sector)");
    part(2, HOST_LBA48_LIMIT - 0x10, 0x11, 0, HOST_PART_OPENED | HOST_PART_LENGTH | HOST_PART_START); CHECK(parts() && (tab[2].Flags & HOST_KEPT_BIG), "start plus length exceeds 2^48");
    part(2, 5, 0, 0, HOST_PART_OPENED | HOST_PART_LENGTH | HOST_PART_START);               CHECK(parts() && !(tab[2].Flags & HOST_KEPT_LENGTH), "a length of 0 is no length");
    part(2, 0, 5, 0, HOST_PART_OPENED | HOST_PART_LENGTH);                                  ent(2)[8] = 4; CHECK(parts() && (tab[2].Flags & HOST_KEPT_NUMBER), "another partition number");
    ent(2)[8] = 0;                                                                          CHECK(parts() && !(tab[2].Flags & HOST_KEPT_NUMBER), "no number is fine");
}

static HOST_ENTRY host(unsigned long long start, unsigned long long length, unsigned long sum, unsigned char flags) { return {start, length, sum, flags, 0, 0}; }
static HOST_OURS ours(unsigned long long start, unsigned long long length) { return {true, start, length}; }

static void compare() {
    const unsigned char ok = HOST_KEPT_OK, len = HOST_KEPT_LENGTH, st = HOST_KEPT_START, sm = HOST_KEPT_SUM;
    // proven by place
    CHECK(HostProofReason(host(0x55F400, 0x9896B0, 0, ok | len | st), ours(0x55F400, 0x9896B0)) == HOST_PROOF_PLACE, "equal start and length");
    CHECK(HostProofReason(host(0x55F401, 0x9896B0, 0, ok | len | st), ours(0x55F400, 0x9896B0)) == HOST_PROOF_START, "start differs by one");
    CHECK(HostProofReason(host(0x55F400, 0x9896B1, 0, ok | len | st), ours(0x55F400, 0x9896B0)) == HOST_PROOF_LENGTH, "length differs by one");
    CHECK(HostProofReason(host(0x55F400, 0x9896B0, 0, ok | len | st | sm), ours(0x55F400, 0x9896B0)) == HOST_PROOF_PLACE, "a sum with a start is not needed");
    // the host did not have it, did not answer, or answered nothing usable
    CHECK(HostProofReason(host(0, 0, 0, 0), ours(0x400, 0x177000)) == HOST_PROOF_MISSING, "the host has no such partition");
    CHECK(HostProofReason(host(0x400, 0x177000, 0, len | st), ours(0x400, 0x177000)) == HOST_PROOF_MISSING, "values without OK");
    CHECK(HostProofReason(host(0x400, 0, 0, ok | st), ours(0x400, 0x177000)) == HOST_PROOF_NO_LENGTH, "no length");
    CHECK(HostProofReason(host(0x400, 0x177000, 0, ok | len | st | HOST_KEPT_NUMBER), ours(0x400, 0x177000)) == HOST_PROOF_NUMBER, "another number");
    CHECK(HostProofReason(host(0x400, 0x177000, 0, ok | len | st | HOST_KEPT_BIG), ours(0x400, 0x177000)) == HOST_PROOF_BIG, "host value too big");
    // ours
    CHECK(HostProofReason(host(0x400, 0x177000, 0, ok | len | st), ours(0x400, 0)) == HOST_PROOF_NOT_OURS, "we have no such partition");
    { HOST_OURS o = ours(0x400, 0x177000); o.Layout = false; CHECK(HostProofReason(host(0x400, 0x177000, 0, ok | len | st), o) == HOST_PROOF_NOT_OURS, "not the FATX layout"); }
    CHECK(HostProofReason(host(0x100000000ull, 5, 0, ok | len | st), ours(0x100000000ull, 5)) == HOST_PROOF_PLACE, "start over 32 bits proven");
    CHECK(HostProofReason(host(0xEE8AB0ull, 0x1D0D23350ull, 0, ok | len | st), ours(0xEE8AB0ull, 0x1D0D23350ull)) == HOST_PROOF_PLACE, "4 TB partition proven");
    CHECK(HostProofReason(host(0x400, 0x177000, 0, ok | len | st), ours(HOST_LBA48_LIMIT, 5)) == HOST_PROOF_BIG, "our start >= 48-bit LBA");
    CHECK(HostProofReason(host(0x400, 0x177000, 0, ok | len | st), ours(HOST_LBA48_LIMIT - 0x10, 0x11)) == HOST_PROOF_BIG, "our start plus length exceeds 2^48");
    CHECK(HostProofReason(host(0x400, 0x177000, 0, ok | len | st), ours(5, HOST_LBA48_LIMIT)) == HOST_PROOF_BIG, "our length >= 48-bit LBA");
    // length only: not proven, whatever else the host sent (a checksum included)
    { HOST_ENTRY h = host(0, 0x177000, 0x595B5C73, ok | len | sm); HOST_OURS o = ours(0x400, 0x177000);
      CHECK(HostProofReason(h, o) == HOST_PROOF_NO_SUM, "equal length, no start, a checksum: not proven");
      h.Flags = ok | len; CHECK(HostProofReason(h, o) == HOST_PROOF_NO_SUM, "length only: not proven");
      o.Length = 0x177001; CHECK(HostProofReason(h, o) == HOST_PROOF_LENGTH, "length differs");
    }
}

// Version 4 (#805): version 3 plus the host kernel's system time; version 3 stays valid and carries none.
static void version4() {
    static const char good[] = "\\Device\\Harddisk0\\Partition2\\Games\\Halo\\default.xbe";
    build(good);
    unsigned long long t = 0;
    CHECK(!HandOverSystemTime(rec, &t) && t == 0, "a version 3 record carries no time");
    CHECK(take() == sizeof good - 1 && HandOverRecordBytes(3) == HAND_OVER_V3_BYTES, "version 3 still takes its game");
    rec[2] = HAND_OVER_VERSION_4; rec[0x3C / 4] = HAND_OVER_V4_BYTES;
    rec[HAND_OVER_TIME_AT / 4] = 0x89ABCDEF; rec[HAND_OVER_TIME_AT / 4 + 1] = 0x01DC0123; rec[HAND_OVER_TIME_END_AT / 4] = HAND_OVER_TIME_END_MAGIC;
    CHECK(HandOverSystemTime(rec, &t) && t == 0x01DC012389ABCDEFull, "a version 4 record gives its time");
    CHECK(take() == sizeof good - 1 && same(got, good), "version 4 gives its game too");
    CHECK(parts(), "version 4 gives its table too");
    rec[HAND_OVER_TIME_END_AT / 4] = 0;                          CHECK(!HandOverSystemTime(rec, &t) && t == 0, "no end mark: no time");
    rec[HAND_OVER_TIME_END_AT / 4] = HAND_OVER_TIME_END_MAGIC;
    rec[0x3C / 4] = HAND_OVER_V3_BYTES;                          CHECK(!HandOverSystemTime(rec, &t) && take() == 0 && !parts(), "version 4 with a version 3 length is refused");
    rec[0x3C / 4] = HAND_OVER_V4_BYTES; rec[2] = HAND_OVER_VERSION; CHECK(take() == 0 && !parts(), "version 3 with a version 4 length is refused");
    CHECK(HandOverRecordBytes(1) == 0 && HandOverRecordBytes(2) == 0 && HandOverRecordBytes(6) == 0, "no length for the other versions");
    CHECK(HandOverVersionKnown(4) && HandOverVersionKnown(5) && !HandOverVersionKnown(6), "versions 4 and 5 are taken, 6 is not");
    CHECK(HAND_OVER_V4_BYTES == HAND_OVER_TIME_END_AT + 4 && HAND_OVER_TIME_AT == HAND_OVER_V3_BYTES, "the time's layout adds up");
}

// Version 5 (#817): version 4 plus the kernel's SHA-256 and the end mark 'OXKI'; version 4 gives no id.
static void version5() {
    static const char good[] = "\\Device\\Harddisk0\\Partition2\\Games\\Halo\\default.xbe";
    unsigned char sha[HAND_OVER_SHA_BYTES];
    build(good);
    rec[2] = HAND_OVER_VERSION_4; rec[0x3C / 4] = HAND_OVER_V4_BYTES;
    rec[HAND_OVER_TIME_AT / 4] = 0x89ABCDEF; rec[HAND_OVER_TIME_AT / 4 + 1] = 0x01DC0123; rec[HAND_OVER_TIME_END_AT / 4] = HAND_OVER_TIME_END_MAGIC;
    CHECK(!HandOverKernelSha(rec, sha) && !sha[0] && !sha[31], "a version 4 record carries no id");
    rec[2] = HAND_OVER_VERSION_5; rec[0x3C / 4] = HAND_OVER_V5_BYTES;
    for (u32 i = 0; i < HAND_OVER_SHA_BYTES; i++) ((u8 *)rec)[HAND_OVER_SHA_AT + i] = (u8)(0xA0 + i);
    rec[HAND_OVER_SHA_END_AT / 4] = HAND_OVER_SHA_END_MAGIC;
    unsigned long long t = 0;
    CHECK(HandOverKernelSha(rec, sha) && sha[0] == 0xA0 && sha[31] == 0xBF, "a version 5 record gives its id");
    CHECK(HandOverSystemTime(rec, &t) && t == 0x01DC012389ABCDEFull, "version 5 gives its time too");
    CHECK(take() == sizeof good - 1 && same(got, good) && parts(), "version 5 gives its game and table too");
    rec[HAND_OVER_SHA_END_AT / 4] = 0;                           CHECK(!HandOverKernelSha(rec, sha) && !sha[0], "no end mark: no id");
    rec[HAND_OVER_SHA_END_AT / 4] = HAND_OVER_SHA_END_MAGIC;
    rec[HAND_OVER_TIME_END_AT / 4] = 0;                          CHECK(!HandOverKernelSha(rec, sha), "no time mark: no id");
    rec[HAND_OVER_TIME_END_AT / 4] = HAND_OVER_TIME_END_MAGIC;
    rec[0x3C / 4] = HAND_OVER_V4_BYTES;                          CHECK(!HandOverKernelSha(rec, sha) && take() == 0, "version 5 with a version 4 length is refused");
    rec[0x3C / 4] = HAND_OVER_V5_BYTES;
    for (u32 i = 0; i < HAND_OVER_SHA_BYTES; i++) ((u8 *)rec)[HAND_OVER_SHA_AT + i] = 0;
    CHECK(!HandOverKernelSha(rec, sha), "an all-zero SHA is no id");
    CHECK(HAND_OVER_V5_BYTES == HAND_OVER_SHA_END_AT + 4 && HAND_OVER_SHA_AT == HAND_OVER_V4_BYTES && HAND_OVER_SHA_END_AT == HAND_OVER_SHA_AT + HAND_OVER_SHA_BYTES,
          "the id's layout adds up");
    CHECK(sizeof(KERNEL_ID) == 48, "the export's block is 48 bytes");
}

static int run() {
    version5();
    version4();
    gamePath();
    table();
    compare();
    out(failures ? "FAIL\n" : "PASS\n");
    return failures != 0;
}
extern "C" void Start() { ExitProcess((u32)run()); }
