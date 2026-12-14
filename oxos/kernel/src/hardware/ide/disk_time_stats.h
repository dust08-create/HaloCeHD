// H720 #790: where a request spends its time, from the file system to the thread running again. Plain integers only, so the disk driver and its host test
// (tests/unit/disk_time_stats_sim.cpp) compile the same code. Times are PM timer ticks (3.375 MHz, 3375 per ms). Sums are 32 bits: they wrap after 1272 s of
// summed time (one level load is far below that; poke StatsReset between measurements).
#pragma once

// One stage: how many times it was measured, the sum, the worst.
struct H720_STAGE {
    unsigned int Count, Sum, Max;
};

// The stages of one request (a disk read or write the file system sent), in the order the request passes them.
enum H720_STAGE_ID {
    H720_ST_FS = 0,      // file system work before the request: the lock taken (or the previous request back) to the request being built
    H720_ST_BUILD = 1,   // request built to the disk driver's dispatch routine (IRP, locking the buffer, the driver stack)
    H720_ST_QUEUE = 2,   // queued to the first chunk's start (waiting behind another request on the channel)
    H720_ST_POLL = 3,    // chunk start to the command issued: drive-ready poll, look-ahead/UDMA commands, DMA setup, register writes (every chunk)
    H720_ST_DISK = 4,    // command issued to the disk interrupt (every chunk)
    H720_ST_IRQDPC = 5,  // disk interrupt to the finish DPC running (every chunk)
    H720_ST_FINISH = 6,  // last finish DPC start to the completion call (status, counters, next chunk set-up)
    H720_ST_WAKE = 7,    // completion call to the waiting thread running again (its completion APC starts)
    H720_ST_TOTAL = 8,   // queued to the thread running again
    H720_ST_COUNT = 9
};

static inline void H720StageAdd(H720_STAGE &S, unsigned int Ticks) {
    S.Count++;
    S.Sum += Ticks;
    if (Ticks > S.Max)
        S.Max = Ticks;
}

// The wake histogram (completion call to the thread running): under 0.1, 0.25, 0.5, 1, 2, 5, 10 ms, 10 ms and over.
static inline unsigned int H720WakeBucket(unsigned int Ticks) {
    return Ticks < 338 ? 0 : Ticks < 844 ? 1 : Ticks < 1688 ? 2 : Ticks < 3375 ? 3 : Ticks < 6750 ? 4 : Ticks < 16875 ? 5 : Ticks < 33750 ? 6 : 7;
}

// Everything the request counters keep for one direction. 0x98 bytes: stages at +0 (12 bytes each), HistWake +0x6C, Wakes +0x8C, SamePrio +0x90, BoostLost +0x94.
struct H720_DIR_TIMES {
    H720_STAGE Stage[H720_ST_COUNT];
    unsigned int HistWake[8];
    unsigned int Wakes;       // completions that woke a waiting thread and were timed
    unsigned int SamePrio;    // of those: another thread of the woken thread's base priority was running at the completion
    unsigned int BoostLost;   // of those: the woken thread was readied without its boost (the quantum charge ran out in the same wake)
};

// The completion's view of the woken thread and the thread that was running (all small plain values, so the decision is testable).
// SameBase: a thread other than the woken one, not the idle thread, whose base priority is the woken thread's.
static inline bool H720SameBasePrio(bool CurrentIsIdle, bool CurrentIsWoken, int CurrentBase, int WokenBase) {
    return !CurrentIsIdle && !CurrentIsWoken && CurrentBase == WokenBase;
}

// BoostLost: the woken thread is ready (not waiting any more), is a variable-priority thread whose boosts are on, and its priority after the wake is not above
// its base priority although the completion asked for a boost.
static inline bool H720BoostLost(bool Woken, int PriorityAfter, int Base, bool DisableBoost, int Increment) {
    return Woken && !DisableBoost && Increment > 0 && Base < 15 && PriorityAfter <= Base;
}
