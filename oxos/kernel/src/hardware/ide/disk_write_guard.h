// Which disk sectors a write may reach (H720 #780, D-arch-277). Pure checks on plain integers, so the disk driver (hard_disk.cpp) and its host test
// (tests/unit/disk_write_sim.cpp) compile the same code. Everything not allowed here keeps the write-protected answer.
//
//   level 0  no write
//   level 1  the three cache partitions X:, Y:, Z: (partitions 3, 4, 5: the fixed retail places, sectors 0x400 to 0x400 + 3 * 0x177000)
//   level 2  also the one partition of the XBE path the kernel really started (GamePart: set by the kernel at each title launch, never 0 or 2), if its place was
//            proven (the host kernel reported the same start and length). C: (partition 2) and its place are never written, proven or not (D-arch-285)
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

// C: (partition 2) lies at its fixed retail place; no write may touch it, whatever a table or a proof says.
constexpr unsigned long long WRITE_C_FIRST = 0x465400, WRITE_C_SECTORS = 0xFA000;
static inline bool WriteTouchesC(unsigned long long start, unsigned long long length) {
    return start < WRITE_C_FIRST + WRITE_C_SECTORS && start + length > WRITE_C_FIRST && length;
}

// Why a cold start is at level 2 or stays at level 1 (H720HostProof.Level2, #908, D-arch-336): the PC reads one byte.
constexpr unsigned char LEVEL2_UNDECIDED = 0;  // no cold start decided it (a quick restart keeps what it had)
constexpr unsigned char LEVEL2_STARTED = 1;    // the proof ran and a partition other than C: is proven: level 2
constexpr unsigned char LEVEL2_NOT_ASKED = 2;  // the build does not start at level 2
constexpr unsigned char LEVEL2_NO_PROOF = 3;   // no table, a malformed one, or the comparison did not run: level 1
constexpr unsigned char LEVEL2_NOTHING = 4;    // the proof ran and proved no partition for the game (all refused): level 1

// The level a cold start begins at, from the proof's outcome: run 1 = the comparison ran; provenMask bit n = partition n proven. Partition 2 (C:) never counts.
// Level 2 only ever adds the one proven game partition (WriteSectorsAllowed), so this changes nothing a failed proof could not already refuse.
static inline unsigned long WriteStartLevel(bool buildAsks, unsigned run, unsigned long provenMask, unsigned char *why) {
    if (!buildAsks) {
        *why = LEVEL2_NOT_ASKED;
        return WRITE_LEVEL_CACHE;
    }
    if (run != 1) {
        *why = LEVEL2_NO_PROOF;
        return WRITE_LEVEL_CACHE;
    }
    if (!(provenMask & 0xC2)) { // partitions 1, 6, 7: the places a game folder can be (3 to 5 are the cache partitions, already level 1; 2 is C:)
        *why = LEVEL2_NOTHING;
        return WRITE_LEVEL_CACHE;
    }
    *why = LEVEL2_STARTED;
    return WRITE_LEVEL_PROVEN;
}

// A number the game's own partition may be: 1 and 3 up to 7 (never 0, the whole disk, nor 2, C:).
static inline bool WriteGamePartitionValid(unsigned long number) {
    return number >= 1 && number < WRITE_PARTITIONS && number != 2;
}

// The partition of an XBE path "\Device\Harddisk0\PartitionN\...": N (1 to 7), or 0 for any other path (a disc, the network, a symbolic name, N = 0 or 2 or 8 and
// up, a name that is only a prefix of that one). Decided here, in the kernel, from the path the loader really opened; the PC cannot name one.
// The spelling is exact (the loaders and dashboards write it this way): any other spelling of the same place names no game partition, which fails closed.
static inline unsigned long WriteGamePartitionOfPath(const char *path) {
    static const char prefix[] = "\\Device\\Harddisk0\\Partition";
    unsigned long i = 0;
    for (; prefix[i]; i++) {
        if (path[i] != prefix[i])
            return 0;
    }
    unsigned long n = (unsigned char)path[i] - '0';
    if (n > 9 || path[i + 1] != '\\')
        return 0; // one digit, then a backslash: "Partition12\" and "Partition1" alone are no game folder
    return WriteGamePartitionValid(n) ? n : 0;
}

// Partition Number may be written at this level: a cache partition at its fixed place (level 1), or at level 2 the game's own partition (GamePart, kernel-decided)
// at its proven place.
static inline bool WritePartitionAllowed(unsigned long level, unsigned long number, unsigned long long start, unsigned long long length,
                                         const WRITE_PROVEN *proven, unsigned long gamePart) {
    if (level == WRITE_LEVEL_OFF || number < 1 || number >= WRITE_PARTITIONS || start < WRITE_CACHE_FIRST)
        return false;
    if (WriteIsCachePartition(number, start, length))
        return true;
    return level >= WRITE_LEVEL_PROVEN && WriteGamePartitionValid(gamePart) && number == gamePart && !WriteTouchesC(start, length) && proven[number].Length &&
           proven[number].Start == start && proven[number].Length == length;
}

// The absolute sectors of one disk command lie completely in a place a write may reach at this level.
static inline bool WriteSectorsAllowed(unsigned long level, unsigned long long lba, unsigned long long count, const WRITE_PROVEN *proven, unsigned long gamePart) {
    if (level == WRITE_LEVEL_OFF || lba < WRITE_CACHE_FIRST)
        return false;
    if (WriteRangeInside(lba, count, WRITE_CACHE_FIRST, WRITE_CACHE_END - WRITE_CACHE_FIRST))
        return true;
    return level >= WRITE_LEVEL_PROVEN && WriteGamePartitionValid(gamePart) && proven[gamePart].Length && !WriteTouchesC(proven[gamePart].Start, proven[gamePart].Length) &&
           WriteRangeInside(lba, count, proven[gamePart].Start, proven[gamePart].Length);
}

} // namespace xk::hardware::ide
