// Host unit tests for #922 (D-arch-337): OXOS adopts host kernel partition layout at switch.
#include <cstdio>
#include <cstdlib>
#include "../../kernel/src/hardware/ide/disk_write_guard.h"

using namespace xk::hardware::ide;

static int failures = 0;
#define CHECK(cond, msg) do { if (!(cond)) { std::fprintf(stderr, "FAIL line %d: %s\n", __LINE__, msg); failures++; } } while (0)

int main() {
    constexpr unsigned long long DISK_2TB = 0x74000000ULL;

    // (a) Host layout differs from OXOS default guess (e.g., EvoX F-rest spanning past LBA28, no G:).
    {
        HOST_PART_OUT adopted[WRITE_PARTITIONS] = {};
        WRITE_PROVEN proven[WRITE_PARTITIONS] = {};
        unsigned long provenMask = 0;

        HOST_PART_IN host[WRITE_PARTITIONS] = {};
        host[1] = {0x55F400, 0x9896B0, 0, 0x0F};        // E:
        host[2] = {0x465400, 0xFA000, 0, 0x0F};         // C:
        host[3] = {0x400, 0x177000, 0, 0x0F};           // X:
        host[4] = {0x177400, 0x177000, 0, 0x0F};        // Y:
        host[5] = {0x2EE400, 0x177000, 0, 0x0F};        // Z:
        host[6] = {0xEE8AB0, 0x30000000, 0, 0x0F};      // EvoX F-rest (custom length, no G: in host[7])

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

    // (b) Lying host putting a partition over C:, below 0x400, overlapping another partition, or past disk end -> refused.
    {
        HOST_PART_OUT adopted[WRITE_PARTITIONS] = {};
        adopted[1] = HostAdoptPartition(1, {0x55F400, 0x9896B0, 0, 0x0F}, DISK_2TB, adopted, true);

        HOST_PART_OUT overC = HostAdoptPartition(6, {0x460000, 0x20000, 0, 0x0F}, DISK_2TB, adopted, true);
        CHECK(overC.Length == 0 && !overC.Proven && overC.Reason == HOST_ADOPT_TOUCHES_C, "non-C: overlapping C: refused");

        HOST_PART_OUT lowSec = HostAdoptPartition(6, {0x200, 0x10000, 0, 0x0F}, DISK_2TB, adopted, true);
        CHECK(lowSec.Length == 0 && !lowSec.Proven && lowSec.Reason == HOST_ADOPT_BAD_RANGE, "partition < 0x400 refused");

        HOST_PART_OUT zeroStart = HostAdoptPartition(6, {0, 0x10000, 0, 0x0F}, DISK_2TB, adopted, true);
        CHECK(zeroStart.Length == 0 && !zeroStart.Proven && zeroStart.Reason == HOST_ADOPT_BAD_RANGE, "partition at sector 0 refused");

        HOST_PART_OUT overlapE = HostAdoptPartition(6, {0x600000, 0x10000, 0, 0x0F}, DISK_2TB, adopted, true);
        CHECK(overlapE.Length == 0 && !overlapE.Proven && overlapE.Reason == HOST_ADOPT_OVERLAP, "overlapping host partition refused");

        HOST_PART_OUT pastEnd = HostAdoptPartition(6, {DISK_2TB - 10, 20, 0, 0x0F}, DISK_2TB, adopted, true);
        CHECK(pastEnd.Length == 0 && !pastEnd.Proven && pastEnd.Reason == HOST_ADOPT_BAD_RANGE, "partition past disk end refused");
    }

    // (c) Bad FATX header -> partition adopted read-only with HOST_ADOPT_BAD_FATX, writes refused.
    {
        HOST_PART_OUT adopted[WRITE_PARTITIONS] = {};
        WRITE_PROVEN proven[WRITE_PARTITIONS] = {};
        adopted[6] = HostAdoptPartition(6, {0xEE8AB0, 0x2000000, 0, 0x0F}, DISK_2TB, adopted, false);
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

    if (failures) {
        std::fprintf(stderr, "%d check(s) failed\n", failures);
        return 1;
    }
    std::printf("host_adopt_test: ALL PASS\n");
    return 0;
}
