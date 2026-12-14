// HDDFS file transfers (filesystems/hddfs/read_plan.h): how a run is cut into cache pieces and whole-sector disk commands, and the loop step the kernel runs
// on it (HDDFSTransferRun, with its page touching), over a fake disk, a fake block cache and fragmented files. What this does not cover is the wiring in
// dispatch.cpp: HDDFS_TRANSFER_IO's disk and cache calls and HDDFSTransfer's loop around the step are copied here, not compiled from there.
#include "kernel_test.h"

#include <filesystems/hddfs/read_plan.h>

#include <cstring>
#include <vector>

using namespace xk::filesystems;

namespace {

constexpr ULONG SECTOR_SIZE = 512, BLOCK_SIZE = 4096, CLUSTER_SIZE = 16384, DISK_SIZE = 4u << 20, CLUSTERS = DISK_SIZE / CLUSTER_SIZE;
constexpr ULONG MASK = SECTOR_SIZE - 1;

HDDFS_PLAN PlanRead(ULONG disk, ULONG run, bool directBuffer = true) {
    return HDDFSPlanRun(disk, run, MASK, BLOCK_SIZE, directBuffer, false);
}

} // namespace

// --- The plan

TEST(HddfsReadPlan, SectorAlignedRunGoesStraightToTheDisk) {
    HDDFS_PLAN plan = PlanRead(0x10000, 0x8000);
    EXPECT_EQ(plan.Kind, HDDFS_PIECE_DIRECT);
    EXPECT_EQ(plan.Length, 0x8000u);
}

TEST(HddfsReadPlan, AlignedStartWithPartialEndSendsTheWholeSectorsFirst) {
    HDDFS_PLAN plan = PlanRead(0x10000, 0x8000 + 100);
    EXPECT_EQ(plan.Kind, HDDFS_PIECE_MIDDLE);
    EXPECT_EQ(plan.Length, 0x8000u);
    EXPECT_EQ(PlanRead(0x18000, 100).Kind, HDDFS_PIECE_CACHE); // the 100 bytes left are a run of their own
}

TEST(HddfsReadPlan, UnalignedStartTakesTheBytesToTheSectorBoundaryThroughTheCache) {
    HDDFS_PLAN plan = PlanRead(0x10000 + 100, 40000);
    EXPECT_EQ(plan.Kind, HDDFS_PIECE_HEAD);
    EXPECT_EQ(plan.Length, 412u);
}

TEST(HddfsReadPlan, ReadsWithLessThanABlockOfWholeSectorsStayInTheCache) {
    EXPECT_EQ(PlanRead(0x10000 + 100, 3000).Kind, HDDFS_PIECE_CACHE);
    EXPECT_EQ(PlanRead(0x10000, 3000).Kind, HDDFS_PIECE_CACHE);
    EXPECT_EQ(PlanRead(0x10000 + 100, 412 + 4095).Kind, HDDFS_PIECE_CACHE);
    EXPECT_EQ(PlanRead(0x10000 + 100, 412 + 4096).Kind, HDDFS_PIECE_HEAD);
    EXPECT_EQ(PlanRead(0x10000 + 100, 50).Kind, HDDFS_PIECE_CACHE); // ends before the sector does
}

TEST(HddfsReadPlan, WritesAndBuffersTheDiskMayNotFillKeepTheOldRule) {
    EXPECT_EQ(HDDFSPlanRun(0x10000, 0x8000 + 100, MASK, BLOCK_SIZE, true, true).Kind, HDDFS_PIECE_CACHE);
    EXPECT_EQ(HDDFSPlanRun(0x10000 + 100, 40000, MASK, BLOCK_SIZE, true, true).Kind, HDDFS_PIECE_CACHE);
    EXPECT_EQ(HDDFSPlanRun(0x10000, 0x8000, MASK, BLOCK_SIZE, true, true).Kind, HDDFS_PIECE_DIRECT);
    EXPECT_EQ(PlanRead(0x10000, 0x8000, false).Kind, HDDFS_PIECE_CACHE);
    EXPECT_EQ(PlanRead(0x10000, 0x8000 + 100, false).Kind, HDDFS_PIECE_CACHE);
    EXPECT_EQ(PlanRead(0x10000 + 100, 40000, false).Kind, HDDFS_PIECE_CACHE);
}

TEST(HddfsReadPlan, PiecesCoverTheRunExactly) {
    for (ULONG start = 0; start < 1024; start += 37) {
        for (ULONG run = 1; run < 70000; run += 997) {
            ULONG position = 0;
            while (position < run) {
                ULONG disk = 0x20000 + start + position;
                HDDFS_PLAN plan = PlanRead(disk, run - position);
                ASSERT_GT(plan.Length, 0u);
                ASSERT_LE(plan.Length, run - position);
                if (plan.Kind == HDDFS_PIECE_MIDDLE || plan.Kind == HDDFS_PIECE_DIRECT) {
                    EXPECT_EQ(disk & MASK, 0u);
                    EXPECT_EQ(plan.Length & MASK, 0u);
                }
                ULONG step = plan.Length;
                if (plan.Kind == HDDFS_PIECE_CACHE && step > BLOCK_SIZE - (disk & (BLOCK_SIZE - 1))) // the loop step cuts a cache piece at its block's end
                    step = BLOCK_SIZE - (disk & (BLOCK_SIZE - 1));
                position += step;
            }
            EXPECT_EQ(position, run);
        }
    }
}

// --- The loop step over a fake disk

namespace {

// A file: the disk clusters it occupies, in order.
struct TestFile {
    std::vector<ULONG> Clusters;
    ULONG Size;
};

// What HDDFSTransferRun needs from the volume, reads only: a disk of random bytes and a block cache over it. The caller's buffer lives in pages that may be
// reserved but not committed: the processor commits a page by touching it (a title's exception handler), a disk command into one fails.
class FakeVolume {
public:
    static constexpr ULONG BLOCK = BLOCK_SIZE;

    FakeVolume() : Disk(DISK_SIZE), CacheLoaded(DISK_SIZE / BLOCK_SIZE) {
        ULONG seed = 12345;
        for (UCHAR &byte : Disk) {
            seed = seed * 1103515245u + 12345u;
            byte = (UCHAR)(seed >> 16);
        }
    }

    void TouchByte(PUCHAR address) {
        Touches++;
        if (Touching)
            Commit(address, 1);
    }

    NTSTATUS Direct(bool, LONGLONG disk, PUCHAR buffer, ULONG bytes) {
        if (!Committed(buffer, bytes)) {
            DirectRefused++;
            return (NTSTATUS)0xC0000001; // STATUS_UNSUCCESSFUL
        }
        ReadSectors((ULONG)disk, buffer, bytes, false);
        return STATUS_SUCCESS;
    }

    NTSTATUS Cache(bool, LONGLONG disk, PUCHAR buffer, ULONG bytes) {
        ULONG block = (ULONG)disk & ~(BLOCK_SIZE - 1);
        EXPECT_LE((ULONG)disk - block + bytes, BLOCK_SIZE) << "a cache piece crosses its block";
        if (!CacheLoaded[block / BLOCK_SIZE]) {
            CacheData.resize(DISK_SIZE);
            ReadSectors(block, &CacheData[block], BLOCK_SIZE, true);
            CacheLoaded[block / BLOCK_SIZE] = true;
        }
        Commit(buffer, bytes); // the processor's copy commits what it writes
        memcpy(buffer, &CacheData[disk], bytes);
        return STATUS_SUCCESS;
    }

    // Starts one read: the bytes the file's clusters may be read from, the pages of the buffer committed or not.
    void Begin(const std::vector<std::pair<ULONG, ULONG>> &allowed, const UCHAR *buffer, ULONG bytes, bool committed) {
        Allowed = allowed;
        Commands = 0;
        CacheLoaded.assign(CacheLoaded.size(), false);
        PageBase = (ULONG_PTR)buffer & ~(ULONG_PTR)0xFFF;
        PageCommitted.assign((((ULONG_PTR)buffer + bytes - PageBase) >> 12) + 1, committed);
    }

    std::vector<UCHAR> Disk;
    ULONG Commands = 0, Touches = 0, DirectRefused = 0;
    bool Touching = true; // false: the processor's write does not happen, to show that the disk pieces need it

private:
    void ReadSectors(ULONG disk, PUCHAR to, ULONG bytes, bool cacheBlock) {
        EXPECT_EQ(disk % SECTOR_SIZE, 0u) << "a command not on a sector";
        EXPECT_EQ(bytes % SECTOR_SIZE, 0u) << "a command of part of a sector";
        EXPECT_LE(disk + bytes, DISK_SIZE);
        bool inside = cacheBlock;
        for (const auto &range : Allowed)
            inside |= disk >= range.first && disk + bytes <= range.second;
        EXPECT_TRUE(inside) << "a direct command outside the file's clusters";
        memcpy(to, &Disk[disk], bytes);
        Commands++;
    }

    void Commit(const UCHAR *buffer, ULONG bytes) {
        for (ULONG_PTR page = (ULONG_PTR)buffer & ~(ULONG_PTR)0xFFF; bytes && page < (ULONG_PTR)buffer + bytes; page += 0x1000)
            PageCommitted[(page - PageBase) >> 12] = true;
    }

    bool Committed(const UCHAR *buffer, ULONG bytes) {
        for (ULONG_PTR page = (ULONG_PTR)buffer & ~(ULONG_PTR)0xFFF; page < (ULONG_PTR)buffer + bytes; page += 0x1000) {
            if (!PageCommitted[(page - PageBase) >> 12])
                return false;
        }
        return true;
    }

    std::vector<UCHAR> CacheData;
    std::vector<bool> CacheLoaded;                       // per block: the cache holds it
    std::vector<std::pair<ULONG, ULONG>> Allowed;        // disk ranges of the clusters the read covers
    ULONG_PTR PageBase = 0;                              // the page the buffer starts in
    std::vector<bool> PageCommitted;                     // per page from PageBase: committed
};

// HDDFSTransfer's loop (cluster lookup, the run over consecutive clusters) around the kernel's HDDFSTransferRun.
NTSTATUS ReadFile(FakeVolume &volume, const TestFile &file, ULONG offset, PUCHAR buffer, ULONG length, bool throughCache) {
    while (length) {
        ULONG within = offset & (CLUSTER_SIZE - 1), index = offset / CLUSTER_SIZE;
        if (index >= file.Clusters.size())
            return (NTSTATUS)0xC0000011; // STATUS_END_OF_FILE
        ULONG run = CLUSTER_SIZE - within, last = index;
        while (run < length && last + 1 < file.Clusters.size() && file.Clusters[last + 1] == file.Clusters[last] + 1) {
            last++;
            run += CLUSTER_SIZE;
        }
        if (run > length)
            run = length;
        ULONG used;
        NTSTATUS status = HDDFSTransferRun(volume, (LONGLONG)file.Clusters[index] * CLUSTER_SIZE + within, run, buffer, throughCache, false, MASK, used);
        if (!NT_SUCCESS(status))
            return status;
        offset += used;
        buffer += used;
        length -= used;
    }
    return STATUS_SUCCESS;
}

} // namespace

TEST(HddfsReadPlan, RandomReadsOfFragmentedFilesReturnTheFilesBytes) {
    FakeVolume volume;
    ULONG seed = 99;
    auto random = [&]() {
        seed = seed * 1103515245u + 12345u;
        return (seed >> 8) & 0xFFFFFF;
    };
    std::vector<UCHAR> raw(70 * CLUSTER_SIZE + 64), expected(70 * CLUSTER_SIZE);
    ULONG reads = 0;
    for (int fileNumber = 0; fileNumber < 300; fileNumber++) {
        TestFile file;
        ULONG count = 1 + random() % 40;
        file.Size = (count - 1) * CLUSTER_SIZE + 1 + random() % CLUSTER_SIZE;
        if (fileNumber % 7 == 0)
            file.Size = count * CLUSTER_SIZE;
        ULONG cluster = random() % (CLUSTERS - 50);
        for (ULONG i = 0; i < count; i++) {
            cluster = random() % 4 == 0 ? random() % CLUSTERS : (cluster + 1) % CLUSTERS;
            file.Clusters.push_back(cluster);
        }
        for (ULONG i = 0; i < file.Size; i++)
            expected[i] = volume.Disk[(ULONG)file.Clusters[i / CLUSTER_SIZE] * CLUSTER_SIZE + i % CLUSTER_SIZE];
        for (int k = 0; k < 40; k++) {
            ULONG offset = random() % file.Size, length = file.Size - offset;
            if (k % 5 != 0)
                length = 1 + random() % (length < 100000 ? length : 100000);
            if (k % 11 == 0) { // the end of the file
                offset = file.Size - 1 - random() % (file.Size < 600 ? file.Size : 600);
                length = file.Size - offset;
            }
            ULONG misalign = random() % 8;
            bool throughCache = random() % 4 == 0, committed = random() % 3 != 0;
            std::vector<std::pair<ULONG, ULONG>> allowed;
            for (ULONG i = offset / CLUSTER_SIZE; i <= (offset + length - 1) / CLUSTER_SIZE; i++) {
                ULONG low = i == offset / CLUSTER_SIZE ? offset % CLUSTER_SIZE : 0;
                ULONG high = i == (offset + length - 1) / CLUSTER_SIZE ? (offset + length - 1) % CLUSTER_SIZE + 1 : CLUSTER_SIZE;
                ULONG from = file.Clusters[i] * CLUSTER_SIZE + low, to = file.Clusters[i] * CLUSTER_SIZE + high;
                if (!allowed.empty() && allowed.back().second == from)
                    allowed.back().second = to;
                else
                    allowed.push_back({from, to});
            }
            PUCHAR buffer = &raw[misalign];
            memset(raw.data(), 0xEE, length + 16);
            volume.Begin(allowed, buffer, length, committed);
            NTSTATUS status = ReadFile(volume, file, offset, buffer, length, throughCache);
            // A page that is only reserved fails a disk command into it, as on the console; every read into committed pages succeeds.
            if (committed)
                ASSERT_TRUE(NT_SUCCESS(status));
            if (!NT_SUCCESS(status))
                continue;
            ASSERT_EQ(memcmp(buffer, &expected[offset], length), 0) << "wrong bytes";
            for (ULONG i = 0; i < misalign; i++)
                ASSERT_EQ(raw[i], 0xEE) << "wrote before the buffer";
            for (ULONG i = misalign + length; i < length + 16; i++)
                ASSERT_EQ(raw[i], 0xEE) << "wrote after the buffer";
            reads++;
        }
    }
    EXPECT_GT(reads, 1000u);
    EXPECT_GT(volume.Touches, 0u); // the touch ran: a middle piece went to the disk
}

TEST(HddfsReadPlan, ReadIntoReservedPagesWorksWhenTheDiskPiecesTouchThemFirst) {
    FakeVolume volume;
    TestFile file;
    file.Size = 40000;
    file.Clusters = {10, 11, 12};
    std::vector<UCHAR> raw(file.Size + 16);
    PUCHAR buffer = (PUCHAR)(((ULONG_PTR)raw.data() + 3) & ~(ULONG_PTR)3);
    volume.Begin({{10 * CLUSTER_SIZE, 13 * CLUSTER_SIZE}}, buffer, 39000, false);
    ASSERT_TRUE(NT_SUCCESS(ReadFile(volume, file, 100, buffer, 39000, false)));
    EXPECT_GT(volume.Touches, 0u);
    EXPECT_EQ(volume.DirectRefused, 0u);
    EXPECT_EQ(memcmp(buffer, &volume.Disk[10 * CLUSTER_SIZE + 100], 39000), 0);
}

TEST(HddfsReadPlan, WithoutTheTouchTheDiskPieceIntoAReservedPageFails) {
    FakeVolume volume;
    volume.Touching = false;
    TestFile file;
    file.Size = 40000;
    file.Clusters = {10, 11, 12};
    std::vector<UCHAR> raw(file.Size + 16);
    PUCHAR buffer = (PUCHAR)(((ULONG_PTR)raw.data() + 3) & ~(ULONG_PTR)3);
    volume.Begin({{10 * CLUSTER_SIZE, 13 * CLUSTER_SIZE}}, buffer, 39000, false);
    EXPECT_TRUE(!NT_SUCCESS(ReadFile(volume, file, 100, buffer, 39000, false)));
    EXPECT_GT(volume.DirectRefused, 0u);
}

TEST(HddfsReadPlan, AnUnalignedReadTakesThreeCommandsInsteadOfOnePerBlock) {
    FakeVolume volume;
    TestFile file;
    file.Size = 3 * CLUSTER_SIZE;
    file.Clusters = {20, 21, 22};
    std::vector<UCHAR> raw(file.Size + 16);
    PUCHAR buffer = (PUCHAR)(((ULONG_PTR)raw.data() + 3) & ~(ULONG_PTR)3);
    volume.Begin({{20 * CLUSTER_SIZE, 23 * CLUSTER_SIZE}}, buffer, 39000, true);
    ASSERT_TRUE(NT_SUCCESS(ReadFile(volume, file, 100, buffer, 39000, false)));
    // The head and the tail each load a cache block, and the whole sectors between them are one command: 3 commands, not the 10 blocks of 4 KB.
    EXPECT_EQ(volume.Commands, 3u);
}
