// H720 probe 1b: counters for the disk path, one block of 32-bit words that the PC reads with `xbx peek` (offsets in the comments, little endian), and the
// switches of the two disk-read fixes and the write level (a byte each: poke while the title runs). Not part of the stock kernel. Times are PM timer ticks
// (3.375 MHz), read directly from the port. The PC pokes nothing but these bytes.
#pragma once
#include <arch/arch.h>
#include <runtime/runtime.h>
#include <hardware/ide/disk_time_stats.h>

namespace xk::hardware::ide {

constexpr ULONG H720_STATS_MAGIC = 0x31423748; // "H7B1"

// One class of file system lock acquisitions (#790 probe 17): how many, the time they waited in all, the worst wait, and how many waited 10 us or more.
struct H720_LOCK_CLASS {
    ULONG Count, Sum, Max, Waited;
};

// The block is only ever added to at the end: offsets up to and including UdmaMode (0x160) are frozen (a block of an older build is kept up to there,
// UdmaStatsKept, UDMA_STATS_KEPT_END); a field there never changes its meaning or place.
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
    ULONG IrpTicksHigh, IrpTicksMax, WritesOk, WriteBytesLow;           // 0x60 (0x68, 0x6C: write commands completed, their bytes)
    ULONG HistSize[8];     // 0x70 command size: <=512, <=4K, <=8K, <=16K, <=32K, <=64K, <128K, 128K
    ULONG HistCmdTime[12]; // 0x90 issue to interrupt: <0.5, <1, <2, <4, <6, <8, <10, <12, <16, <24, <48, >=48 ms
    ULONG HistDpc[6];      // 0xC0 interrupt to finish routine: <20 us, <100 us, <500 us, <2 ms, <10 ms, >=10 ms
    ULONG WriteBytesHigh, WriteRetries; // 0xD8 bytes written (high word), write commands tried again
    ULONG RdCalls, RdBytes, RdUnalignedStart, RdUnalignedEnd; // 0xE0 file reads (HDDFS): count, bytes, start not sector-aligned, end not sector-aligned
    ULONG HistRdSize[8];   // 0xF0 file read size: <=512, <=2K, <=4K, <=8K, <=16K, <=32K, <=64K, more
    ULONG DirectCmds, DirectBytes, DirectTicksLow, DirectTicksHigh; // 0x110 reads sent straight to the caller's buffer (whole sectors)
    ULONG CacheBlocks, CacheMisses, CacheBytes, CacheTicksLow;      // 0x120 pieces served through the 4 KB block cache; misses = went to disk
    ULONG CacheTicksHigh, SplitDirect, SplitHead, SplitTail;        // 0x130 split pieces: direct middles, heads and tails through the cache
    ULONG WritesRefused, LastRefusedPartition, ThroughCacheReads, UnalignedBufReads; // 0x140 writes answered write-protected, the last one's partition (0xFF = none);
                                                                                     // 0x148 random-access file reads; 0x14C reads whose buffer was not 4-aligned
    ULONG SgReads, LastRefusedSector; // 0x150 scatter/gather reads; 0x154 first sector of the last refused write
    UCHAR WritesOn, WroteDisk, RefusalReason, ProvenMask; // 0x158 write level (0 none, 1 cache partitions, 2 also proven ones: poke it); 0x159 the drive may hold
                                                          // unflushed writes; 0x15A why the last write was refused (1 level 0, 2 device, 3 request range, 4 command
                                                          // range, 5 shutting down, 6 the host's partitions are not compared yet); 0x15B proven partitions (bit N)
    ULONG WriteErrors; // 0x15C write requests that failed after their retries
    UCHAR UdmaMode;    // 0x160 the UDMA mode the drive is in (2 at every start, until a request changes it; read-only for the PC)
    UCHAR UdmaAsk;     // 0x161 poke mode + 1 (1 = UDMA 0 ... 7 = UDMA 6; 0 = nothing): the driver sends SET FEATURES for that UDMA mode before its next disk command, once (if IDENTIFY word 88 lists it),
                       //       then clears the byte; the same request a title can make through the IDE pass-through (0xEF, features 3, count 0x40 + N)
    UCHAR UdmaStepped; // 0x162 1 = the second interface CRC error of this start sent the drive back to UDMA 2
    UCHAR IcrcCount;   // 0x163 transfers that ended with an interface CRC error (error register bit 7) in this start (up to 255)
    // #790: where a request spends its time. All ULONG, little endian, PM timer ticks (3375 per ms); the layout of one direction is H720_DIR_TIMES (disk_time_stats.h).
    UCHAR StatsReset;  // 0x164 poke 1: the counters from 0x168 on are cleared before the next disk command, then the byte reads 0 again
    UCHAR TimePad[3];  // 0x165
    H720_DIR_TIMES Rd; // 0x168 reads (a disk read request the file system sent): 9 stages of {Count, Sum, Max} from 0x168, wake histogram at 0x1D4, Wakes 0x1F4, SamePrio, BoostLost
    H720_DIR_TIMES Wr; // 0x200 writes, the same layout (stages from 0x200, histogram 0x26C, Wakes 0x28C, SamePrio 0x290, BoostLost 0x294)
    ULONG LockCount;   // 0x298 file system lock taken (every file call, every partition)
    ULONG LockSum;     // 0x29C summed ticks spent waiting for it
    ULONG LockMax;     // 0x2A0 the worst wait
    ULONG LockWaited;  // 0x2A4 acquisitions that waited 10 us or more
    // #790 (probe 13), added at the end again. FloorOn is a poke byte and is not cleared by StatsReset.
    UCHAR FloorOn;     // 0x2A8 poke 0/1: the lock's owner (and the thread the lock is handed to) runs at no less than the floor priority (default 1); the switch can change while the title runs
    UCHAR FloorPad[3]; // 0x2A9
    H720_STAGE Grant;  // 0x2AC lock handed over to a waiter, to that waiter running again: count, sum, worst (PM timer ticks); acquisitions that did not wait are not counted
    ULONG GrantHist[8]; // 0x2B8 the same, in the buckets of the wake histogram (H720WakeBucket: <0.1, <0.25, <0.5, <1, <2, <5, <10 ms, 10 ms and over)
    H720_STAGE Hold;   // 0x2D8 lock held: taken (its owner running) to released, every acquisition: count, sum, worst
    ULONG FloorHandOvers; // 0x2E4 hand-overs where the next owner was put on the floor (the switch on)
    ULONG FloorRaised; // 0x2E8 floors that changed a thread's priorities (owner or next owner below the level)
    UCHAR CtlUdma;     // 0x2EC read-only: the IDE controller's UDMA timing byte for the hard disk (PCI 0x63) read back from configuration space before each disk command
                       //       (0xC2 UDMA 0, 0xC1 1, 0xC0 2, 0xC4 3, 0xC5 4, 0xC6 5 and 6 (UDMA 6 = drive at 6, controller at the UDMA 5 timing, measured fastest, #790); it should equal the byte of UdmaMode, or 0xC0 after a mode change the drive refused); 0 = not read yet
    UCHAR CtlPad[3];   // 0x2ED
    // #790 (probe 14), added at the end again; cleared by the reset byte.
    ULONG FloorBusy;   // 0x2F0 floors refused because another thread still had one (its owner never reached Release: the lock is dead, a stuck floor shows here)
    ULONG CtlMismatch; // 0x2F4 controller byte writes whose read-back differed (the controller then went to 0xC0 and the drive back to UDMA 2)
    // #805: where the system time of this start came from (core/clock.cpp InitializeSystemTime, core/system_time.h). All times are NT time, 100 ns since 1601, as low and high
    // words; 0 = that source gave none. Written once at the start and not cleared by the reset byte.
    UCHAR TimeSource;  // 0x2F8 1 = kept from the last start (quick restart), 2 = the host kernel's time from the hand-over record, 3 = the clock chip, 4 = the build's date, 5 = the floor (2020-01-01)
    UCHAR TimeOk;      // 0x2F9 bit 0 kept, 1 record, 2 chip, 3 build: the candidate was a plausible date (year 2020 to 2099)
    UCHAR TimeSrcPad[2]; // 0x2FA
    ULONG TimeUsed[2]; // 0x2FC the time the system started from
    ULONG TimeRecord[2]; // 0x304 the hand-over record's time as the loader sent it
    ULONG TimeChip[2]; // 0x30C the clock chip's date and time as a time (0 when its fields were no date)
    ULONG TimeKept[2]; // 0x314 the time kept over a quick restart, with the gap added
    ULONG TimeBuild[2]; // 0x31C the build's date and time
    UCHAR RtcRaw[16];  // 0x324 the clock chip's bytes 0x00 to 0x0D at the start, [14] = byte 0x7F (century), [15] = 0
    // #790 (probe 15), added at the end again. UDMA 6 is in (D-arch-291): the controller byte for it is 0xC6 (disk_udma.h).
    UCHAR UdmaSpare;    // 0x334 reserved (was the probe 15 fallback switch, not needed now: UDMA 6 is the drive at 6 with the controller at 0xC6); keeps the offsets below
    UCHAR FallbackPad[3]; // 0x335
    // Per UDMA mode (index 0 to 6 = the mode the drive was in when the transfer ended); cleared by the reset byte. A chunk is one DMA command (one retry is another chunk try).
    ULONG DmaOk[7];      // 0x338 DMA commands that ended well
    ULONG DmaErr[7];     // 0x354 DMA commands that failed (ATA error or device fault status, or the bus master's error bit, or a timeout): the sum of the causes below, a command can have several
    ULONG DmaBmErr[7];   // 0x370 bus master status error bit (bit 1) set together with the interrupt bit (the controller saw a transfer error)
    ULONG DmaTimeout[7]; // 0x38C no interrupt in time (the channel's timer stopped the bus master)
    ULONG DmaIcrc[7];    // 0x3A8 interface CRC error bit (error register bit 7) with the ATA error status
    // #790 (probe 15c): the disk start-up (reset, SET FEATURES, IDENTIFY), counted at every start (zeroed with the block, not kept).
    UCHAR StartTries;    // 0x3C4 attempts made (1 = the first worked)
    UCHAR StartFails;    // 0x3C5 attempts that failed (each followed by a new reset, unless it was the last)
    UCHAR StartErr;      // 0x3C6 the step of the last failed attempt: 7 the reset or wait for idle, 9 SET FEATURES, 8 IDENTIFY (the fatal error codes); 0 = none failed
    UCHAR StartStatus;   // 0x3C7 the drive's status register when that attempt gave up
    // #790 (probe 15c): why the console is on the dashboard (probes 15 and 15b started, then the dashboard came up within seconds). Zero when it did not.
    ULONG DashCaller;    // 0x3C8 the return address of LaunchDashboard's caller (look it up in the map); 0 = the dashboard was not launched in this start
    ULONG DashReason;    // 0x3CC the reason LaunchDashboardWithReason was given (0 when called without)
    ULONG DashCode;      // 0x3D0 and its code
    ULONG LoadFailStatus; // 0x3D4 the status of the last image load that failed in this start (0 = none)
    ULONG PrevFwRoutine; // 0x3D8 the routine of the last HalReturnToFirmware of the start before (2 = quick reboot, 1 reset, 4 fatal error); meaningful when BootKind is 1
    ULONG PrevFwCaller;  // 0x3DC and its caller (a return address of the kernel before: look it up in that build's map)
    UCHAR BootKind;      // 0x3E0 1 = quick reboot, 0 = cold (power-on, or the loader's jump into this kernel)
    UCHAR HandedOver;    // 0x3E1 1 = a host kernel handed the console over (set when the dashboard is launched)
    UCHAR LoadFails;     // 0x3E2 image loads that failed in this start
    UCHAR DashCount;     // 0x3E3 dashboard launches in this start
    // #790 (probe 15e): a dev poke. Nonzero = every controller timing write of a mode change (and of the re-ask after a channel reset) writes exactly this byte to PCI 0x63 instead of the table's
    // value; the read-back is compared and counted in CtlMismatch, and with the byte set a mismatch is only counted (no recovery to 0xC0, no drive step back to UDMA 2). Cleared at every start.
    UCHAR CtlOverride;   // 0x3E4
    UCHAR CtlOverridePad[3]; // 0x3E5
    // #790 (probe 17): the file system lock shared for reads, and growing files that publish their size later. SharedOn, GrowOn, GrowKb and GrowMs are pokes (not
    // cleared by the reset byte); everything from LockRd on is counters, cleared by it.
    UCHAR SharedOn;      // 0x3E8 poke 0/1 (default 1): file data reads and information queries hold the lock shared; 0 = exclusive as before probe 17
    UCHAR GrowOn;        // 0x3E9 poke 0/1 (default 1): a write beyond the published size of a file on the game's FATX partition leaves the size, and the drive flushes, to
                         //       a later publish (close, flush, GrowKb, GrowMs, any call that needs the entry); 0 = every growing write publishes at once, as before
    UCHAR GrowPad[2];    // 0x3EA
    ULONG GrowKb;        // 0x3EC poke: publish a growing file's size when this many KB were written beyond the published size (default 4096)
    ULONG GrowMs;        // 0x3F0 poke: and when the oldest unpublished write is this old, ms (default 2000), tested at the next write or create
    H720_LOCK_CLASS LockRd; // 0x3F4 acquisitions of the lock shared: count, wait sum, worst wait, waits of 10 us or more (PM timer ticks)
    H720_LOCK_CLASS LockWr; // 0x404 the same for exclusive acquisitions (writes, creates, metadata, and reads while SharedOn is 0)
    ULONG SharedPeak;    // 0x414 most shared holders at one time (the lock's own total since the start, refreshed at each acquisition; counted from the grant)
    ULONG SharedOverlap; // 0x418 shared acquisitions that found another shared holder inside (the same)
    ULONG GrowWrites;    // 0x41C writes that left the size and the flushes to a later publish
    ULONG GrowPublishes; // 0x420 sizes published (any reason)
    ULONG GrowByBytes;   // 0x424 of those: GrowKb reached
    ULONG GrowByTime;    // 0x428 of those: GrowMs reached (at a later write or create)
    ULONG GrowFlushes;   // 0x42C file flush requests that published a size
    ULONG AllocNoBarrier; // 0x430 allocations whose new FAT entries and the link share one sector: linked without the drive flush before it
    ULONG PublishRdWorst; // 0x434 worst wait (PM ticks) of a shared acquisition that queued behind the sweeper's publish (approximate)
    ULONG PublishTimeouts; // 0x438 shutdown publishes (HDDFSPublishAll) the sweeper did not answer within the wait: the tail is left to the next mount
};
static_assert(sizeof(H720_DIR_TIMES) == 0x98 && __builtin_offsetof(H720_DISK_STATS, Rd) == 0x168 && __builtin_offsetof(H720_DISK_STATS, Wr) == 0x200 &&
              __builtin_offsetof(H720_DISK_STATS, LockCount) == 0x298);
static_assert(__builtin_offsetof(H720_DISK_STATS, FloorOn) == 0x2A8 && __builtin_offsetof(H720_DISK_STATS, Grant) == 0x2AC &&
              __builtin_offsetof(H720_DISK_STATS, GrantHist) == 0x2B8 && __builtin_offsetof(H720_DISK_STATS, Hold) == 0x2D8 &&
              __builtin_offsetof(H720_DISK_STATS, FloorHandOvers) == 0x2E4 && __builtin_offsetof(H720_DISK_STATS, CtlUdma) == 0x2EC);
static_assert(__builtin_offsetof(H720_DISK_STATS, FloorBusy) == 0x2F0);
static_assert(__builtin_offsetof(H720_DISK_STATS, CtlMismatch) == 0x2F4);
static_assert(__builtin_offsetof(H720_DISK_STATS, TimeUsed) == 0x2FC && __builtin_offsetof(H720_DISK_STATS, TimeBuild) == 0x31C &&
              __builtin_offsetof(H720_DISK_STATS, RtcRaw) == 0x324);
static_assert(__builtin_offsetof(H720_DISK_STATS, UdmaSpare) == 0x334 && __builtin_offsetof(H720_DISK_STATS, DmaOk) == 0x338 &&
              __builtin_offsetof(H720_DISK_STATS, DmaErr) == 0x354 && __builtin_offsetof(H720_DISK_STATS, DmaBmErr) == 0x370 &&
              __builtin_offsetof(H720_DISK_STATS, DmaTimeout) == 0x38C && __builtin_offsetof(H720_DISK_STATS, DmaIcrc) == 0x3A8);
static_assert(__builtin_offsetof(H720_DISK_STATS, StartTries) == 0x3C4 && __builtin_offsetof(H720_DISK_STATS, StartStatus) == 0x3C7);
static_assert(__builtin_offsetof(H720_DISK_STATS, DashCaller) == 0x3C8 && __builtin_offsetof(H720_DISK_STATS, PrevFwCaller) == 0x3DC && __builtin_offsetof(H720_DISK_STATS, DashCount) == 0x3E3);
static_assert(__builtin_offsetof(H720_DISK_STATS, CtlOverride) == 0x3E4);
static_assert(__builtin_offsetof(H720_DISK_STATS, SharedOn) == 0x3E8 && __builtin_offsetof(H720_DISK_STATS, GrowKb) == 0x3EC &&
              __builtin_offsetof(H720_DISK_STATS, LockRd) == 0x3F4 && __builtin_offsetof(H720_DISK_STATS, LockWr) == 0x404 &&
              __builtin_offsetof(H720_DISK_STATS, SharedPeak) == 0x414 && __builtin_offsetof(H720_DISK_STATS, AllocNoBarrier) == 0x430);
static_assert(__builtin_offsetof(H720_DISK_STATS, PublishRdWorst) == 0x434 && __builtin_offsetof(H720_DISK_STATS, PublishTimeouts) == 0x438);
static_assert(sizeof(H720_DISK_STATS) == 0x43C);
// Everything from StatsReset on is #790 and was added at the end: the offsets before it are unchanged.
// Read by the OXOS mod through export 446 (oxos_disk_stats, the address of H720Stats): it checks Magic and Size, then reads CmdRetries (ULONG) and IcrcCount (UCHAR).
static_assert(__builtin_offsetof(H720_DISK_STATS, CmdRetries) == 0x34 && sizeof(H720_DISK_STATS::CmdRetries) == 4);
static_assert(__builtin_offsetof(H720_DISK_STATS, IcrcCount) == 0x163 && sizeof(H720_DISK_STATS::IcrcCount) == 1);
static_assert(__builtin_offsetof(H720_DISK_STATS, Cmds) == 0x30 && __builtin_offsetof(H720_DISK_STATS, HistSize) == 0x70 &&
              __builtin_offsetof(H720_DISK_STATS, RdCalls) == 0xE0 && __builtin_offsetof(H720_DISK_STATS, DirectCmds) == 0x110 &&
              __builtin_offsetof(H720_DISK_STATS, SgReads) == 0x150 && __builtin_offsetof(H720_DISK_STATS, WritesOn) == 0x158);

constexpr ULONG H720_GAME_MAGIC = 0x31474837; // "7HG1"

// Level 2 and the drive flushes, read by the PC with `xbx peek` (the symbol H720Game in the map); a block of its own, so H720Stats keeps its size. Zero at every
// start of the kernel, then set by the kernel only.
struct H720_GAME_STATUS {
    ULONG Magic;       // 0x00 H720_GAME_MAGIC
    UCHAR GamePart;    // 0x04 the partition of the XBE path the kernel really started (1, 3 to 7), 0 = none: level 2 writes X, Y, Z and this one only
    UCHAR LastPath;    // 0x05 what the last launch's path was: its partition number, 0xFF = a path that names no usable partition (a disc, C:, the network), 0 = none yet
    UCHAR FlushOn;     // 0x06 1 = the file system flushes the drive at its ordering points and at the end of a call on the game partition (the PC may clear it)
    UCHAR UdmaFail;    // 0x07 SET FEATURES (UDMA mode) commands the drive did not accept (up to 255); the request is tried again, three times at most
    ULONG Launches;    // 0x08 title loads of this start
    ULONG Flushes;     // 0x0C FLUSH CACHE commands that were queued and finished well (the file system's)
    ULONG FlushErrors; // 0x10 flushes that failed or timed out (the error went up to the caller)
    ULONG FlushTicksMax; // 0x14 the slowest flush, PM timer ticks (3.375 MHz)
    ULONG CreateFlushLost; // 0x18 creates that worked although the flush that closed the call failed (the create returned success; the flush is counted in FlushErrors too)
};
static_assert(sizeof(H720_GAME_STATUS) == 0x1C);
extern H720_GAME_STATUS H720Game;

// hard_disk.cpp; XK_PERSIST: the IDENTIFY words, IdentifyValid, LookAheadState, WritesOn, WroteDisk and ProvenMask survive a quick reboot, the rest restarts at 0
extern H720_DISK_STATS H720Stats;
extern ULONG H720IssueTick, H720IrqTick; // PM timer at the start of the command in flight, and at its interrupt
void H720InitDiskStats();
#if H720_PROBE1
// #790 request time stamps (hard_disk.cpp). The I/O manager and the file system call these; each is a few PM timer reads and adds.
extern ULONG H720FsMark, H720ReqStart; // file system lock taken or last request back (0 = none); the request being built started
extern PVOID H720ReqIrp;               // the request IRP the stamp belongs to
void H720NoteRequestStart(ULONG Major); // IoSynchronousFsdRequest begins
void H720NoteRequestBack();             // IoSynchronousFsdRequest returns
void H720NoteLock(ULONG Ticks, bool Shared, ULONG SharedPeak, ULONG SharedOverlap); // the file system lock was taken (shared or not) after Ticks of waiting
void H720NoteGrantRun(ULONG Ticks);     // the lock was handed to a waiter Ticks ago and its owner runs now
void H720NoteHold(ULONG Ticks);         // the lock is released after being held Ticks
void H720NoteFloor(bool HandOver, ULONG Flags); // the floor was put on a thread (hand-over or the owner's own call); Flags = core FLOOR_RAISED, FLOOR_BUSY
void H720NoteWakeRun(PVOID Irp);        // the completion APC of a disk request starts: its thread runs again
#endif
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
