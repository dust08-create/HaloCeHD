// H720 probe 1b: counters for the disk path, one block of 32-bit words that the PC reads with `xbx peek` (offsets in the comments, little endian), and the
// switches of the two disk-read fixes (a byte each: poke 0 = off, 1 = on, while the title runs). Not part of the stock kernel. The PC writes nothing but the
// two switch bytes. Times are PM timer ticks (3.375 MHz), read directly from the port.
#pragma once
#include <arch/arch.h>
#include <runtime/runtime.h>

namespace xk::hardware::ide {

constexpr ULONG H720_STATS_MAGIC = 0x31423748; // "H7B1"

struct H720_DISK_STATS {
    ULONG Magic;           // 0x00
    ULONG Size;            // 0x04
    UCHAR SplitOn;         // 0x08 switch (a): split reads (direct whole sectors, cache for head and tail), default 1
    UCHAR LookAheadOn;     // 0x09 switch (b): drive look-ahead (SET FEATURES 0xAA on, 0x55 off), applied before the next disk command, default 1
    UCHAR LookAheadState;  // 0x0A 0 = no IDENTIFY seen (quick reboot), 1 = drive has no look-ahead, 2 = supported but off, 3 = on at boot (untouched),
                           //      4 = we turned it on, 5 = we turned it off; +0x80 = the command failed
    UCHAR IdentifyValid;   // 0x0B
    ULONG StallLoopsPerUs; // 0x0C loops KeStallExecutionProcessor runs per us (measured, with its 2 % margin)
    ULONG StallCalTicks;   // 0x10 PM ticks of the fastest calibration run
    ULONG StallCalLoops;   // 0x14 loops of that run
    ULONG StallRawX1000;   // 0x18 measured loops per us times 1000 (no margin); 0 = calibration failed, the fallback is used
    ULONG CpuKhz;          // 0x1C TSC ticks over the same run: CPU kHz
    USHORT Id82, Id83, Id85, Id86, Id88, Id93, Id49, Id53; // 0x20 IDENTIFY words (no serial, no model)
    ULONG Cmds, CmdRetries, BytesLow, BytesHigh;           // 0x30 disk commands completed (reads), retries, bytes
    ULONG CmdTicksLow, CmdTicksHigh, DpcTicksLow, DpcTicksHigh; // 0x40 sums: command issue to interrupt; interrupt to the finish routine
    ULONG CmdTicksMax, DpcTicksMax, IrpCalls, IrpTicksLow;      // 0x50 IRP = a read the file system sent (direct or bounce), issue to return (all waits)
    ULONG IrpTicksHigh, IrpTicksMax, Reserved68, Reserved6C;    // 0x60
    ULONG HistSize[8];     // 0x70 command size: <=512, <=4K, <=8K, <=16K, <=32K, <=64K, <128K, 128K
    ULONG HistCmdTime[12]; // 0x90 issue to interrupt: <0.5, <1, <2, <4, <6, <8, <10, <12, <16, <24, <48, >=48 ms
    ULONG HistDpc[6];      // 0xC0 interrupt to finish routine: <20 us, <100 us, <500 us, <2 ms, <10 ms, >=10 ms
    ULONG ReservedD8, ReservedDC;
    ULONG RdCalls, RdBytes, RdUnalignedStart, RdUnalignedEnd; // 0xE0 file reads (HDDFS): count, bytes, start not sector-aligned, end not sector-aligned
    ULONG HistRdSize[8];   // 0xF0 file read size: <=512, <=2K, <=4K, <=8K, <=16K, <=32K, <=64K, more
    ULONG DirectCmds, DirectBytes, DirectTicksLow, DirectTicksHigh; // 0x110 reads sent straight to the caller's buffer (whole sectors)
    ULONG CacheBlocks, CacheMisses, CacheBytes, CacheTicksLow;      // 0x120 pieces served through the 4 KB block cache; misses = went to disk
    ULONG CacheTicksHigh, SplitDirect, SplitHead, SplitTail;        // 0x130 split pieces: direct middles, heads and tails through the cache
    ULONG Reserved140, Reserved144, ThroughCacheReads, UnalignedBufReads; // 0x140, 0x144: were bounce reads and bounce failures (no bounce buffer any more: 0);
                                                                          // 0x148 random-access file reads; 0x14C reads whose buffer was not 4-aligned
    ULONG SgReads, Reserved154, Reserved158, Reserved15C;                // 0x150 scatter/gather reads
};
static_assert(sizeof(H720_DISK_STATS) == 0x160);
static_assert(__builtin_offsetof(H720_DISK_STATS, Cmds) == 0x30 && __builtin_offsetof(H720_DISK_STATS, HistSize) == 0x70 &&
              __builtin_offsetof(H720_DISK_STATS, RdCalls) == 0xE0 && __builtin_offsetof(H720_DISK_STATS, DirectCmds) == 0x110 &&
              __builtin_offsetof(H720_DISK_STATS, SgReads) == 0x150);

extern H720_DISK_STATS H720Stats; // hard_disk.cpp; XK_PERSIST: the IDENTIFY words, IdentifyValid and LookAheadState survive a quick reboot, the rest restarts at 0
extern ULONG H720IssueTick, H720IrqTick; // PM timer at the start of the command in flight, and at its interrupt
void H720InitDiskStats();
void H720LookAheadAfterReset(); // after a channel reset the drive is back to its power-on look-ahead (hard_disk.cpp)

static inline ULONG H720Now() {
    return inl(0x8008); // the ACPI PM timer, 32 bits
}

static inline void H720AddTicks(ULONG &low, ULONG &high, ULONG ticks) {
    ULONG old = low;
    low = old + ticks;
    if (low < old)
        high = high + 1;
}

static inline ULONG H720SizeBucket(ULONG bytes) {
    return bytes <= 512 ? 0 : bytes <= 4096 ? 1 : bytes <= 8192 ? 2 : bytes <= 16384 ? 3 : bytes <= 32768 ? 4 : bytes <= 65536 ? 5 : bytes < 131072 ? 6 : 7;
}

static inline ULONG H720ReadSizeBucket(ULONG bytes) {
    return bytes <= 512 ? 0 : bytes <= 2048 ? 1 : bytes <= 4096 ? 2 : bytes <= 8192 ? 3 : bytes <= 16384 ? 4 : bytes <= 32768 ? 5 : bytes <= 65536 ? 6 : 7;
}

// Command time in ticks (3375 per ms).
static inline ULONG H720TimeBucket(ULONG ticks) {
    static const ULONG limit[11] = {1688, 3375, 6750, 13500, 20250, 27000, 33750, 40500, 54000, 81000, 162000};
    ULONG i = 0;
    while (i < 11 && ticks >= limit[i])
        i++;
    return i;
}

static inline ULONG H720DpcBucket(ULONG ticks) {
    return ticks < 68 ? 0 : ticks < 338 ? 1 : ticks < 1688 ? 2 : ticks < 6750 ? 3 : ticks < 33750 ? 4 : 5;
}

} // namespace xk::hardware::ide
