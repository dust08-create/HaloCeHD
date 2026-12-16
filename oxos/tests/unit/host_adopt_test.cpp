// Host unit tests for #922 (D-arch-337): OXOS adopts host kernel partition layout at switch.
#include <cstdio>
#include <cstdlib>
#include "../../kernel/src/hardware/ide/disk_write_guard.h"

using namespace xk::hardware::ide;
using namespace xk::titles;

static int failures = 0;
#define CHECK(cond, msg) do { if (!(cond)) { std::fprintf(stderr, "FAIL line %d: %s\n", __LINE__, msg); failures++; } } while (0)

int main() {
    constexpr unsigned long long DISK_2TB = 0x74000000ULL;
    constexpr unsigned char KEPT_GOOD = HOST_KEPT_OK | HOST_KEPT_LENGTH | HOST_KEPT_START | HOST_KEPT_SUM;

    // (a) Host layout differs from OXOS default guess (e.g., EvoX F-rest spanning past LBA28, no G:).
    {
        HOST_PART_OUT adopted[WRITE_PARTITIONS] = {};
        WRITE_PROVEN proven[WRITE_PARTITIONS] = {};
        unsigned long provenMask = 0;

        HOST_PART_IN host[WRITE_PARTITIONS] = {};
        host[1] = {0x55F400, 0x9896B0, 0, 0x0F, KEPT_GOOD};   // E:
        host[2] = {0x465400, 0xFA000, 0, 0x0F, KEPT_GOOD};    // C:
        host[3] = {0x400, 0x177000, 0, 0x0F, KEPT_GOOD};      // X:
        host[4] = {0x177400, 0x177000, 0, 0x0F, KEPT_GOOD};   // Y:
        host[5] = {0x2EE400, 0x177000, 0, 0x0F, KEPT_GOOD};   // Z:
        host[6] = {0xEE8AB0, 0x30000000, 0, 0x0F, KEPT_GOOD}; // EvoX F-rest (custom length, no G: in host[7])

        for (unsigned long n = 1; n < WRITE_PARTITIONS; n++) {
            adopted[n] = HostAdoptPartition(n, host[n], DISK_2TB, adopted, true);
            if (adopted[n].Proven) {
                proven[n] = {adopted[n].Start, adopted[n].Length};
                provenMask |= 1ul << n;
            }
        }
        CHECK(adopted[6].Start == 0xEE8AB0 && adopted[6].Length == 0x30000000, "F-rest host layout adopted verbatim");
        CHECK(adopted[6].Proven && adopted[6].Reason == HOST_ADOPT_PROVEN, "F-rest proven for writes");
        CHECK(adopted[7].Length == 0 && !adopted[7].Proven && adopted[7].Reason == HOST_ADOPT_NONE, "absent host G: stays absent");
        CHECK(adopted[2].Length == 0xFA000 && !adopted[2].Proven && adopted[2].Reason == HOST_ADOPT_READONLY_C, "C: adopted read-only, never proven");

        unsigned char why = 0;
        unsigned long level = WriteStartLevel(true, 1, provenMask, &why);
        CHECK(level == WRITE_LEVEL_PROVEN && why == LEVEL2_STARTED, "level 2 enabled with proven game partition");
        CHECK(WritePartitionAllowed(level, 6, adopted[6].Start, adopted[6].Length, proven, 6), "game partition F: writable at level 2");
        CHECK(WriteSectorsAllowed(level, 0xEE8AB0 + 100, 8, proven, 6), "sectors inside F: writable at level 2");
        CHECK(!WritePartitionAllowed(level, 2, adopted[2].Start, adopted[2].Length, proven, 6), "C: write refused at level 2");
        CHECK(!WriteSectorsAllowed(level, WRITE_C_FIRST, 1, proven, 6), "C: sectors refused at level 2");
        CHECK(!WritePartitionAllowed(level, 0, 0, DISK_2TB, proven, 6), "whole-disk write refused");
    }

    // (b) Lying host putting a partition over C:, below 0x400, overlapping another partition, past disk end, or >= 48-bit LBA -> refused;
    //     valid >32-bit LBA (4 TB / 16 TB) partitions are accepted.
    {
        HOST_PART_OUT adopted[WRITE_PARTITIONS] = {};
        adopted[1] = HostAdoptPartition(1, {0x55F400, 0x9896B0, 0, 0x0F, KEPT_GOOD}, DISK_2TB, adopted, true);

        HOST_PART_OUT overC = HostAdoptPartition(6, {0x460000, 0x20000, 0, 0x0F, KEPT_GOOD}, DISK_2TB, adopted, true);
        CHECK(overC.Length == 0 && !overC.Proven && overC.Reason == HOST_ADOPT_TOUCHES_C, "non-C: overlapping C: refused");

        HOST_PART_OUT lowSec = HostAdoptPartition(6, {0x200, 0x10000, 0, 0x0F, KEPT_GOOD}, DISK_2TB, adopted, true);
        CHECK(lowSec.Length == 0 && !lowSec.Proven && lowSec.Reason == HOST_ADOPT_BAD_RANGE, "partition < 0x400 refused");

        HOST_PART_OUT zeroStart = HostAdoptPartition(6, {0, 0x10000, 0, 0x0F, KEPT_GOOD}, DISK_2TB, adopted, true);
        CHECK(zeroStart.Length == 0 && !zeroStart.Proven && zeroStart.Reason == HOST_ADOPT_BAD_RANGE, "partition at sector 0 refused");

        HOST_PART_OUT overlapE = HostAdoptPartition(6, {0x600000, 0x10000, 0, 0x0F, KEPT_GOOD}, DISK_2TB, adopted, true);
        CHECK(overlapE.Length == 0 && !overlapE.Proven && overlapE.Reason == HOST_ADOPT_OVERLAP, "overlapping host partition refused");

        HOST_PART_OUT pastEnd = HostAdoptPartition(6, {DISK_2TB - 10, 20, 0, 0x0F, KEPT_GOOD}, DISK_2TB, adopted, true);
        CHECK(pastEnd.Length == 0 && !pastEnd.Proven && pastEnd.Reason == HOST_ADOPT_BAD_RANGE, "partition past disk end refused");

        constexpr unsigned long long DISK_4TB = 0x200000000ULL;
        HOST_PART_OUT start33 = HostAdoptPartition(6, {0x100000000ULL, 0x10000, 0, 0x0F, KEPT_GOOD}, DISK_4TB, adopted, true);
        CHECK(start33.Start == 0x100000000ULL && start33.Length == 0x10000 && start33.Proven && start33.Reason == HOST_ADOPT_PROVEN,
              "start > 32-bit LBA accepted on 4 TB disk");

        HOST_PART_OUT cross2tb = HostAdoptPartition(6, {0xFFFF0000ULL, 0x20000, 0, 0x0F, KEPT_GOOD}, DISK_4TB, adopted, true);
        CHECK(cross2tb.Start == 0xFFFF0000ULL && cross2tb.Length == 0x20000 && cross2tb.Proven && cross2tb.Reason == HOST_ADOPT_PROVEN,
              "partition crossing 2 TiB boundary accepted");

        constexpr unsigned long long LBA48_DISK = HOST_LBA48_LIMIT;
        HOST_PART_OUT start49 = HostAdoptPartition(6, {HOST_LBA48_LIMIT, 0x10000, 0, 0x0F, KEPT_GOOD}, LBA48_DISK + 0x20000ULL, adopted, true);
        CHECK(start49.Length == 0 && !start49.Proven && start49.Reason == HOST_ADOPT_BAD_RANGE, "start >= 48-bit LBA refused");

        HOST_PART_OUT len49 = HostAdoptPartition(6, {0xEE8AB0, HOST_LBA48_LIMIT, 0, 0x0F, KEPT_GOOD}, LBA48_DISK + 0x1000000ULL, adopted, true);
        CHECK(len49.Length == 0 && !len49.Proven && len49.Reason == HOST_ADOPT_BAD_RANGE, "length >= 48-bit LBA refused");

        HOST_PART_OUT end49 = HostAdoptPartition(6, {HOST_LBA48_LIMIT - 0x100, 0x101, 0, 0x0F, KEPT_GOOD}, LBA48_DISK + 0x100, adopted, true);
        CHECK(end49.Length == 0 && !end49.Proven && end49.Reason == HOST_ADOPT_BAD_RANGE, "start + length > 48-bit LBA refused");

        HOST_PART_OUT wrap64 = HostAdoptPartition(6, {0xFFFFFFFFFFFFFFF0ULL, 0x20, 0, 0x0F, KEPT_GOOD}, 0xFFFFFFFFFFFFFFFFULL, adopted, true);
        CHECK(wrap64.Length == 0 && !wrap64.Proven && wrap64.Reason == HOST_ADOPT_BAD_RANGE, "u64 start + length wrap refused");

        HOST_PART_OUT max48 = HostAdoptPartition(6, {HOST_LBA48_LIMIT - 0x100, 0x100, 0, 0x0F, KEPT_GOOD}, LBA48_DISK, adopted, true);
        CHECK(max48.Start == HOST_LBA48_LIMIT - 0x100 && max48.Length == 0x100 && max48.Proven && max48.Reason == HOST_ADOPT_PROVEN,
              "start + length == 2^48 accepted");
    }

    // (c) Bad FATX header -> partition adopted read-only with HOST_ADOPT_BAD_FATX, writes refused.
    {
        HOST_PART_OUT adopted[WRITE_PARTITIONS] = {};
        WRITE_PROVEN proven[WRITE_PARTITIONS] = {};
        adopted[6] = HostAdoptPartition(6, {0xEE8AB0, 0x2000000, 0, 0x0F, KEPT_GOOD}, DISK_2TB, adopted, false);
        CHECK(adopted[6].Start == 0xEE8AB0 && adopted[6].Length == 0x2000000, "bad FATX partition still visible read-only");
        CHECK(!adopted[6].Proven && adopted[6].Reason == HOST_ADOPT_BAD_FATX, "bad FATX marks read-only reason and not proven");
        CHECK(!WritePartitionAllowed(WRITE_LEVEL_PROVEN, 6, adopted[6].Start, adopted[6].Length, proven, 6), "bad FATX partition refuses writes");
    }

    // (d) No host record (cold boot without hand-over) -> stays at level 1.
    {
        unsigned char why = 0;
        unsigned long level = WriteStartLevel(true, 0, 0, &why);
        CHECK(level == WRITE_LEVEL_CACHE && why == LEVEL2_NO_PROOF, "no host record limits writes to level 1");
    }

    // (e) HOST_KEPT_* flags: HOST_KEPT_BIG, HOST_KEPT_NUMBER, and missing HOST_KEPT_OK all refuse adoption/writes.
    {
        HOST_PART_OUT adopted[WRITE_PARTITIONS] = {};
        HOST_PART_OUT big = HostAdoptPartition(6, {0xEE8AB0, 0x2000000, 0, 0x0F, KEPT_GOOD | HOST_KEPT_BIG}, DISK_2TB, adopted, true);
        CHECK(big.Length == 0 && !big.Proven && big.Reason == HOST_ADOPT_BAD_RANGE, "HOST_KEPT_BIG refused");

        HOST_PART_OUT badNum = HostAdoptPartition(6, {0xEE8AB0, 0x2000000, 0, 0x0F, KEPT_GOOD | HOST_KEPT_NUMBER}, DISK_2TB, adopted, true);
        CHECK(badNum.Length == 0 && !badNum.Proven && badNum.Reason == HOST_ADOPT_BAD_NUMBER, "HOST_KEPT_NUMBER refused");

        HOST_PART_OUT noOk = HostAdoptPartition(6, {0xEE8AB0, 0x2000000, 0, 0x0F, HOST_KEPT_LENGTH | HOST_KEPT_START}, DISK_2TB, adopted, true);
        CHECK(noOk.Length == 0 && !noOk.Proven && noOk.Reason == HOST_ADOPT_NONE, "missing HOST_KEPT_OK refused");

        unsigned char why = 0;
        unsigned long level = WriteStartLevel(true, 1, 0, &why);
        CHECK(level == WRITE_LEVEL_CACHE && why == LEVEL2_NOTHING, "all refused partitions stay at level 1");
    }

    // (f) 64-bit sector-addition overflow in WriteTouchesC and WriteRangesOverlap.
    {
        CHECK(WriteTouchesC(0x100, 0xFFFFFFFFFFFFFF80ULL), "WriteTouchesC catches u64 wrap past C:");
        CHECK(WriteTouchesC(0x400, 0xFFFFFFFFFFFFFC00ULL), "WriteTouchesC catches u64 wrap from cache start");
        CHECK(!WriteTouchesC(0x400, WRITE_C_FIRST - 0x400), "WriteTouchesC allows range ending right before C:");
        CHECK(WriteTouchesC(0x400, WRITE_C_FIRST - 0x400 + 1), "WriteTouchesC catches 1-sector overlap into C:");
        CHECK(!WriteTouchesC(WRITE_C_FIRST + WRITE_C_SECTORS, 0xFFFFFFFFFFFFFFFFULL - (WRITE_C_FIRST + WRITE_C_SECTORS) + 1),
              "WriteTouchesC allows u64 wrap starting after C:");

        CHECK(WriteRangesOverlap(0x100, 0xFFFFFFFFFFFFFF80ULL, 0x55F400, 0x1000), "WriteRangesOverlap catches aStart+aLen overflow");
        CHECK(WriteRangesOverlap(0x55F400, 0x1000, 0x100, 0xFFFFFFFFFFFFFF80ULL), "WriteRangesOverlap catches bStart+bLen overflow");
        CHECK(!WriteRangesOverlap(0x400, 0x177000, 0x177400, 0xFFFFFFFFFFFFFFFFULL - 0x177400 + 1),
              "WriteRangesOverlap allows adjacent range even if second wraps u64");
        CHECK(WriteRangesOverlap(0x400, 0x177000, 0x1773FF, 0xFFFFFFFFFFFFFFFFULL),
              "WriteRangesOverlap catches 1-sector overlap with u64 wrap");
    }

    // (g) End-to-end 4 TB (Stellar single "All on F") and 16 TB partitions via HandOverParts -> HostAdoptPartition -> WRITE_PROVEN.
    {
        auto makeRecord = [](unsigned long *rec, unsigned long long fStart, unsigned long long fLen,
                             unsigned long long gStart, unsigned long long gLen) {
            for (unsigned long i = 0; i < HAND_OVER_V3_BYTES / 4; i++)
                rec[i] = 0;
            rec[0] = HAND_OVER_MAGIC;
            rec[2] = HAND_OVER_VERSION;
            rec[0x3C / 4] = HAND_OVER_V3_BYTES;
            rec[HAND_OVER_TERMINATOR_AT / 4] = HAND_OVER_TERMINATOR;
            rec[HAND_OVER_PARTS_AT / 4] = HAND_OVER_PARTS_MAGIC;
            rec[HAND_OVER_PARTS_AT / 4 + 1] = HAND_OVER_PART_COUNT;
            rec[HAND_OVER_END_AT / 4] = HAND_OVER_END_MAGIC;
            auto setPart = [&](unsigned long n, unsigned long long start, unsigned long long len) {
                if (!len)
                    return;
                unsigned long *w = rec + HAND_OVER_PART_TABLE / 4 + n * HAND_OVER_PART_WORDS;
                w[0] = 0;
                w[1] = HOST_PART_OPENED | HOST_PART_LENGTH | HOST_PART_START | HOST_PART_SUM;
                w[2] = (unsigned long)start;
                w[3] = (unsigned long)(start >> 32);
                w[4] = (unsigned long)len;
                w[5] = (unsigned long)(len >> 32);
                w[6] = 0x12345678;
                w[8] = n;
            };
            setPart(1, 0x55F400, 0x9896B0);
            setPart(2, 0x465400, 0xFA000);
            setPart(3, 0x400, 0x177000);
            setPart(4, 0x177400, 0x177000);
            setPart(5, 0x2EE400, 0x177000);
            setPart(6, fStart, fLen);
            setPart(7, gStart, gLen);
        };

        // 4 TB Stellar "All on F" (Partition6 > 2 TiB)
        constexpr unsigned long long DISK_4TB = 0x1D1C0BE00ULL;
        constexpr unsigned long long F_4TB_LEN = 0x1D0D23350ULL; // 0xEE8AB0 + F_4TB_LEN == DISK_4TB
        unsigned long rec[HAND_OVER_V3_BYTES / 4];
        makeRecord(rec, 0xEE8AB0ULL, F_4TB_LEN, 0, 0);
        HOST_ENTRY entries[HAND_OVER_PART_COUNT];
        CHECK(HandOverParts(rec, entries), "4 TB hand-over table parsed");
        CHECK(!(entries[6].Flags & HOST_KEPT_BIG), "4 TB F: does not set HOST_KEPT_BIG");
        CHECK(entries[6].Start == 0xEE8AB0ULL && entries[6].Length == F_4TB_LEN, "4 TB F: keeps full 64-bit length");

        HOST_PART_OUT adopted[WRITE_PARTITIONS] = {};
        WRITE_PROVEN proven[WRITE_PARTITIONS] = {};
        unsigned long provenMask = 0;
        for (unsigned long n = 1; n < WRITE_PARTITIONS; n++) {
            HOST_PART_IN in = {entries[n].Start, entries[n].Length, entries[n].Status, entries[n].RawFlags, entries[n].Flags};
            adopted[n] = HostAdoptPartition(n, in, DISK_4TB, adopted, true);
            if (adopted[n].Proven) {
                proven[n] = {adopted[n].Start, adopted[n].Length};
                provenMask |= 1ul << n;
            }
        }
        CHECK(adopted[6].Proven && adopted[6].Reason == HOST_ADOPT_PROVEN, "4 TB F: adopted and proven");
        CHECK(adopted[6].Start == 0xEE8AB0ULL && adopted[6].Length == F_4TB_LEN, "4 TB F: adopted range intact");
        unsigned char why = 0;
        unsigned long level = WriteStartLevel(true, 1, provenMask, &why);
        CHECK(level == WRITE_LEVEL_PROVEN && why == LEVEL2_STARTED, "4 TB F: cold start reaches level 2");
        CHECK(WritePartitionAllowed(level, 6, adopted[6].Start, adopted[6].Length, proven, 6), "4 TB F: partition allowed");
        CHECK(WriteSectorsAllowed(level, 0x100000000ULL, 16, proven, 6), "4 TB F: sectors past 2 TiB allowed");
        CHECK(WriteSectorsAllowed(level, DISK_4TB - 8, 8, proven, 6), "4 TB F: last sectors allowed");
        CHECK(!WriteSectorsAllowed(level, DISK_4TB - 4, 8, proven, 6), "4 TB F: past disk end refused");

        // 16 TB disk (Partition6 + Partition7 both > 2 TiB, Partition7 starts > 2 TiB)
        constexpr unsigned long long DISK_16TB = 0x800000000ULL;
        constexpr unsigned long long F_8TB_LEN = 0x3FF117550ULL; // ends at 0x400000000ULL
        constexpr unsigned long long G_8TB_START = 0x400000000ULL;
        constexpr unsigned long long G_8TB_LEN = 0x400000000ULL;
        makeRecord(rec, 0xEE8AB0ULL, F_8TB_LEN, G_8TB_START, G_8TB_LEN);
        CHECK(HandOverParts(rec, entries), "16 TB hand-over table parsed");
        CHECK(!(entries[6].Flags & HOST_KEPT_BIG) && !(entries[7].Flags & HOST_KEPT_BIG), "16 TB F:/G: no HOST_KEPT_BIG");
        CHECK(entries[7].Start == G_8TB_START && entries[7].Length == G_8TB_LEN, "16 TB G: keeps full 64-bit start and length");

        HOST_PART_OUT adopted16[WRITE_PARTITIONS] = {};
        WRITE_PROVEN proven16[WRITE_PARTITIONS] = {};
        unsigned long mask16 = 0;
        for (unsigned long n = 1; n < WRITE_PARTITIONS; n++) {
            HOST_PART_IN in = {entries[n].Start, entries[n].Length, entries[n].Status, entries[n].RawFlags, entries[n].Flags};
            adopted16[n] = HostAdoptPartition(n, in, DISK_16TB, adopted16, true);
            if (adopted16[n].Proven) {
                proven16[n] = {adopted16[n].Start, adopted16[n].Length};
                mask16 |= 1ul << n;
            }
        }
        CHECK(adopted16[6].Proven && adopted16[6].Reason == HOST_ADOPT_PROVEN, "16 TB F: proven");
        CHECK(adopted16[7].Proven && adopted16[7].Reason == HOST_ADOPT_PROVEN, "16 TB G: proven");
        unsigned long level16 = WriteStartLevel(true, 1, mask16, &why);
        CHECK(level16 == WRITE_LEVEL_PROVEN && why == LEVEL2_STARTED, "16 TB: level 2 started");
        CHECK(WritePartitionAllowed(level16, 7, adopted16[7].Start, adopted16[7].Length, proven16, 7), "16 TB G: partition allowed");
        CHECK(WriteSectorsAllowed(level16, DISK_16TB - 16, 16, proven16, 7), "16 TB G: sectors near 16 TB allowed");
        CHECK(!WriteSectorsAllowed(level16, G_8TB_START - 1, 2, proven16, 7), "16 TB G: straddling start into F: refused");
    }

    if (failures) {
        std::fprintf(stderr, "%d check(s) failed\n", failures);
        return 1;
    }
    std::printf("host_adopt_test: ALL PASS\n");
    return 0;
}
