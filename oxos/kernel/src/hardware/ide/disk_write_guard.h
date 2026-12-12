// Which disk sectors a write may reach (H720 #780, D-arch-277). Pure checks on plain integers, so the disk driver (hard_disk.cpp) and its host test
// (tests/unit/disk_write_guard_sim.cpp) compile the same code. Everything not allowed here keeps the write-protected answer.
//
//   level 0  no write
//   level 1  the three cache partitions X:, Y:, Z: (partitions 3, 4, 5: the fixed retail places, sectors 0x400 to 0x400 + 3 * 0x177000)
//   level 2  also every partition whose place was proven (the host kernel reported the same start and length)
// Sectors below 0x400 (the config area, the boot sectors), the whole-disk device and the partition tables are never allowed.
#pragma once

namespace xk::hardware::ide {

constexpr unsigned long long WRITE_CACHE_FIRST = 0x400, WRITE_CACHE_SECTORS = 0x177000, WRITE_CACHE_END = WRITE_CACHE_FIRST + 3 * WRITE_CACHE_SECTORS;
constexpr unsigned long WRITE_LEVEL_OFF = 0, WRITE_LEVEL_CACHE = 1, WRITE_LEVEL_PROVEN = 2, WRITE_PARTITIONS = 8; // partition numbers 1-7 are indexes

struct WRITE_PROVEN {
    unsigned long Start, Length; // sectors; Length 0 = not proven
};

// [lba, lba + count) lies completely in [start, start + length): no overflow for any 64-bit input.
static inline bool WriteRangeInside(unsigned long long lba, unsigned long long count, unsigned long long start, unsigned long long length) {
    return count && lba >= start && lba - start < length && count <= length - (lba - start);
}

// Partition Number is the fixed place of X:, Y: or Z: (start and length in sectors).
static inline bool WriteIsCachePartition(unsigned long number, unsigned long long start, unsigned long long length) {
    return number >= 3 && number <= 5 && start == WRITE_CACHE_FIRST + (number - 3) * WRITE_CACHE_SECTORS && length == WRITE_CACHE_SECTORS;
}

// Partition Number may be written at this level: a cache partition at its fixed place (level 1), or a proven one at the proven place (level 2).
static inline bool WritePartitionAllowed(unsigned long level, unsigned long number, unsigned long long start, unsigned long long length,
                                         const WRITE_PROVEN *proven) {
    if (level == WRITE_LEVEL_OFF || number < 1 || number >= WRITE_PARTITIONS || start < WRITE_CACHE_FIRST)
        return false;
    if (WriteIsCachePartition(number, start, length))
        return true;
    return level >= WRITE_LEVEL_PROVEN && proven[number].Length && proven[number].Start == start && proven[number].Length == length;
}

// The absolute sectors of one disk command lie completely in a place a write may reach at this level.
static inline bool WriteSectorsAllowed(unsigned long level, unsigned long long lba, unsigned long long count, const WRITE_PROVEN *proven) {
    if (level == WRITE_LEVEL_OFF || lba < WRITE_CACHE_FIRST)
        return false;
    if (WriteRangeInside(lba, count, WRITE_CACHE_FIRST, WRITE_CACHE_END - WRITE_CACHE_FIRST))
        return true;
    for (unsigned long n = 1; level >= WRITE_LEVEL_PROVEN && n < WRITE_PARTITIONS; n++) {
        if (proven[n].Length && WriteRangeInside(lba, count, proven[n].Start, proven[n].Length))
            return true;
    }
    return false;
}

} // namespace xk::hardware::ide
