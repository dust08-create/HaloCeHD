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
                proven[n] = {(unsigned long)adopted[n].Start, (unsigned long)adopted[n].Length};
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

    // (b) Lying host putting a partition over C:, below 0x400, overlapping another partition, past disk end, or > 32-bit LBA -> refused.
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
        CHECK(start33.Length == 0 && !start33.Proven && start33.Reason == HOST_ADOPT_BAD_RANGE, "start > 32-bit LBA refused");

        HOST_PART_OUT end33 = HostAdoptPartition(6, {0xFFFF0000ULL, 0x20000, 0, 0x0F, KEPT_GOOD}, DISK_4TB, adopted, true);
        CHECK(end33.Length == 0 && !end33.Proven && end33.Reason == HOST_ADOPT_BAD_RANGE, "start + length > 32-bit LBA refused");

        HOST_PART_OUT max32 = HostAdoptPartition(6, {0xFFFF0000ULL, 0xFFFFULL, 0, 0x0F, KEPT_GOOD}, DISK_4TB, adopted, true);
        CHECK(max32.Length == 0xFFFFULL && max32.Proven && max32.Reason == HOST_ADOPT_PROVEN, "start + length == 0xFFFFFFFF accepted");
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

    if (failures) {
        std::fprintf(stderr, "%d check(s) failed\n", failures);
        return 1;
    }
    std::printf("host_adopt_test: ALL PASS\n");
    return 0;
}
