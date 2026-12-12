// HDDFS read split (filesystems/hddfs/split.h): how a run of a read is cut into cache pieces and whole-sector disk commands.
#include "kernel_test.h"
#include <filesystems/hddfs/split.h>

namespace {
constexpr HDDFS_ULONG MASK = 511, BLOCK = 4096;
}

TEST(HddfsSplit, AlignedWholeSectorsGoStraightAsBefore) {
    auto p = HDDFSPlanRun(0x10000, 0x8000, MASK, BLOCK, true, false, true);
    EXPECT_EQ(p.Kind, HDDFS_PIECE_WHOLE);
    EXPECT_EQ(p.Length, 0x8000u);
}

TEST(HddfsSplit, AlignedStartPartialEndTakesWholeSectorsThenTail) {
    auto p = HDDFSPlanRun(0x10000, 0x8000 + 100, MASK, BLOCK, true, false, true);
    EXPECT_EQ(p.Kind, HDDFS_PIECE_MIDDLE);
    EXPECT_EQ(p.Length, 0x8000u);
    // the tail, 100 bytes, is a run of its own: through the cache
    p = HDDFSPlanRun(0x18000, 100, MASK, BLOCK, true, false, true);
    EXPECT_EQ(p.Kind, HDDFS_PIECE_CACHE);
}

TEST(HddfsSplit, UnalignedStartTakesTheHeadThroughTheCacheFirst) {
    auto p = HDDFSPlanRun(0x10000 + 100, 40000, MASK, BLOCK, true, false, true);
    EXPECT_EQ(p.Kind, HDDFS_PIECE_HEAD);
    EXPECT_EQ(p.Length, 412u);
}

TEST(HddfsSplit, ShortReadsStayInTheCache) {
    EXPECT_EQ(HDDFSPlanRun(0x10000 + 100, 3000, MASK, BLOCK, true, false, true).Kind, HDDFS_PIECE_CACHE);
    EXPECT_EQ(HDDFSPlanRun(0x10000, 3000, MASK, BLOCK, true, false, true).Kind, HDDFS_PIECE_CACHE);
    EXPECT_EQ(HDDFSPlanRun(0x10000 + 100, 412 + 4095, MASK, BLOCK, true, false, true).Kind, HDDFS_PIECE_CACHE);
    EXPECT_EQ(HDDFSPlanRun(0x10000 + 100, 412 + 4096, MASK, BLOCK, true, false, true).Kind, HDDFS_PIECE_HEAD);
}

TEST(HddfsSplit, SwitchOffWritesAndForeignBuffersKeepTheOldRule) {
    EXPECT_EQ(HDDFSPlanRun(0x10000, 0x8000 + 100, MASK, BLOCK, true, false, false).Kind, HDDFS_PIECE_CACHE);
    EXPECT_EQ(HDDFSPlanRun(0x10000, 0x8000 + 100, MASK, BLOCK, true, true, true).Kind, HDDFS_PIECE_CACHE);
    EXPECT_EQ(HDDFSPlanRun(0x10000, 0x8000, MASK, BLOCK, true, true, true).Kind, HDDFS_PIECE_WHOLE); // a sector-aligned write goes straight, as before
    // no DMA to the caller's buffer (random access, a buffer that is not 4-aligned): everything through the cache, as before the split
    EXPECT_EQ(HDDFSPlanRun(0x10000, 0x8000, MASK, BLOCK, false, false, true).Kind, HDDFS_PIECE_CACHE);
    EXPECT_EQ(HDDFSPlanRun(0x10000 + 100, 40000, MASK, BLOCK, false, false, true).Kind, HDDFS_PIECE_CACHE);
    EXPECT_EQ(HDDFSPlanRun(0x10000, 0x8000, MASK, BLOCK, false, false, false).Kind, HDDFS_PIECE_CACHE);
}

TEST(HddfsSplit, PiecesCoverTheRunExactly) {
    for (HDDFS_ULONG start = 0; start < 1024; start += 37) {
        for (HDDFS_ULONG run = 1; run < 70000; run += 997) {
            HDDFS_ULONG pos = 0;
            while (pos < run) {
                auto p = HDDFSPlanRun(0x20000 + start + pos, run - pos, MASK, BLOCK, true, false, true);
                ASSERT_GT(p.Length, 0u);
                ASSERT_LE(p.Length, run - pos);
                if (p.Kind == HDDFS_PIECE_MIDDLE || p.Kind == HDDFS_PIECE_WHOLE) {
                    EXPECT_EQ((0x20000 + start + pos) & MASK, 0u);
                    EXPECT_EQ(p.Length & MASK, 0u);
                }
                // the cache pieces are capped at the end of their block by the caller; the planner's length stays inside the run
                HDDFS_ULONG step = p.Length;
                if (p.Kind == HDDFS_PIECE_CACHE) {
                    HDDFS_ULONG cap = BLOCK - ((0x20000 + start + pos) & (BLOCK - 1));
                    if (step > cap)
                        step = cap;
                }
                pos += step;
            }
            EXPECT_EQ(pos, run);
        }
    }
}
