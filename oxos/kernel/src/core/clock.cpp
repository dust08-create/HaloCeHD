// Clock interrupt and time keeping. PIT channel 0 ticks every 1 ms (spec/stock/02 §3.5).
#include <core/core.h>
#include <core/scheduler.h>
#include <arch/arch.h>
#include <hardware/chipset/chipset.h>
#include <hardware/ide/disk_stats.h>
#include <core/system_time.h>
#include <diagnostics/diagnostics.h>

// Exported variables: outside the namespace, with the names titles import.
volatile ULONG KeTickCount;
volatile KSYSTEM_TIME KeInterruptTime;
volatile KSYSTEM_TIME KeSystemTime;

namespace xk::core {

constexpr ULONG CLOCK_INCREMENT = 10000; // 1 ms in 100 ns units

XBAPI ULONG KeTimeIncrement = CLOCK_INCREMENT;

// --- The clock interrupt: interrupt time, system time and the tick count

// KSYSTEM_TIME is read lock-free: High1Time == High2Time means a consistent snapshot.
static void AdvanceSystemTime(volatile KSYSTEM_TIME &t, ULONG increment) {
    ULONGLONG v = ((ULONGLONG)(ULONG)t.High1Time << 32 | t.LowPart) + increment;
    t.High2Time = (LONG)(v >> 32);
    t.LowPart = (ULONG)v;
    t.High1Time = (LONG)(v >> 32);
}

static LONGLONG ReadSystemTime(const volatile KSYSTEM_TIME &t) {
    for (;;) {
        LONG high = t.High1Time;
        ULONG low = t.LowPart;
        if (high == t.High2Time)
            return (LONGLONG)high << 32 | low;
    }
}

static void SaveKeptTime(ULONGLONG Time); // #805 (below)
static volatile bool TimeStarted; // InitializeSystemTime has set the time: until then the tick must not overwrite what a quick restart kept

// IRQ0 at CLOCK_LEVEL (see KiDispatchHardwareInterrupt).
void ClockInterrupt(KIRQL interruptedIrql) {
    AdvanceSystemTime(KeInterruptTime, CLOCK_INCREMENT);
    AdvanceSystemTime(KeSystemTime, CLOCK_INCREMENT);
    KeTickCount = KeTickCount + 1;
    if (!(KeTickCount & 63) && TimeStarted)
        SaveKeptTime(((ULONGLONG)(ULONG)KeSystemTime.High1Time << 32) | KeSystemTime.LowPart); // #805: for a quick restart's next start
    CheckTimers();
    UpdateRunTime(interruptedIrql);
}

#if H720_WATCHDOG
// --- #763 slice 2: the heartbeat watchdog (rules and the H7HB block in diagnostics/wd_rb.h). KiDispatchHardwareInterrupt calls WatchdogTick on IRQ0 with
// interrupts still off, before the tick count moves. The game bumps H720WdHb.beat once per Present (dev and playtest builds); a beat older than the stage's
// limit while the beating thread is not suspended latches WD_CAUSE_HANG in H7HB with the last 8 interrupted EIPs. H7RB (Slice 1, CRC-sealed) is not touched
// by the tick. Recovery runs only when the PC set WD_HB_MODE_RECOVER: from a DPC, or from this interrupt when the DPC has not run after WD_HB_DPC_GRACE_MS
// (a hang at or above DISPATCH_LEVEL). It goes to Slice 1's L1 handoff when that is armed (H7RB records the hang as WD_CAUSE_HANG), else to the bug check.
// Never through the title's shutdown callbacks (D3D drain, DSOUND FIFO poll). Slice 3 replaces the bug check with the clean quiesce and the quick relaunch.

// The beating thread is suspended (PauseTitle, a debugger): only a thread found in the system process's list is read, so a stale pointer is never followed.
// Asked once when the limit runs out, with interrupts off (IRQ0); InitializeThread and TerminateThread mutate ThreadListHead under save_flags_cli() so the
// list links cannot be torn on single-CPU OXOS.
static int WatchdogThreadSuspended(wd_u32 Thread) {
    ULONG count = 0;
    for (PLIST_ENTRY e = SystemProcess.ThreadListHead.Flink; e != &SystemProcess.ThreadListHead && count < 64; e = e->Flink, count++) {
        PKTHREAD t = CONTAINING_RECORD(e, KTHREAD, ThreadListEntry);
        if ((ULONG)t == Thread)
            return t->SuspendCount > 0;
    }
    return 0;
}

static KDPC WatchdogDpc;
static volatile bool WatchdogDpcQueued, WatchdogDpcRan;
static volatile bool WatchdogQueuePending, WatchdogIsrRecoverPending;
static ULONG WatchdogLatchTick;
static volatile ULONG WatchdogIrq0Ticks;

ULONG WatchdogNowTicks() {
    return WatchdogIrq0Ticks;
}

static void WatchdogRecover(UCHAR How) {
    auto &h = diagnostics::H720WdHb;
    h.flags = (UCHAR)(h.flags | How);
    wd_u32 ring[8];
    WdHbRingOrdered(&h, ring);
    diagnostics::SaveBugCheckLastWords(WD_HB_BUGCHECK, h.hang_ms, ring[7]);
#if H720_PROBE1
    // Slice 1's L1 handoff: H7RB records the hang (cause WD_CAUSE_HANG, code H7WD, the newest EIP, the stale time in cr2, stage and path in extra), counts
    // the fail toward the recovery shell, and relaunches. H7HB keeps the whole ring.
    if (diagnostics::WdIsArmed())
        diagnostics::WdHandoff(WD_CAUSE_HANG, WD_HB_BUGCHECK, ring[7], 0, h.hang_ms, (ULONG)h.stage | (ULONG)How << 8);
#endif
    KeBugCheckEx(WD_HB_BUGCHECK, h.hang_ms, ring[7], h.stage, How); // the screen and CMOS last words name the hang; H7HB keeps the ring
}

static void NTAPI WatchdogRecoverDpc(PKDPC, PVOID, PVOID, PVOID) {
    WatchdogDpcRan = true;
    WatchdogRecover(WD_HB_F_DPC);
}

bool WatchdogTick(ULONG Eip, bool DeferredClock) {
    ULONG now = WatchdogIrq0Ticks + 1;
    WatchdogIrq0Ticks = now;
    auto &h = diagnostics::H720WdHb;
    if (WdHbTick(&h, now, Eip, WatchdogThreadSuspended)) {
        if (!(h.mode & WD_HB_MODE_RECOVER))
            return false; // record only (the default): the block stays latched for xbx peek and the game's next take
        WatchdogLatchTick = now;
        WatchdogDpcRan = false;
        if (DeferredClock) {
            WatchdogDpcQueued = true; // cannot queue DPC at IRQL >= CLOCK_LEVEL; wait WD_HB_DPC_GRACE_MS then recover from ISR (#1476 Hole B)
        } else {
            WatchdogQueuePending = true; // deferred until IRQ0 epilogue (after SendEoi + KiPcr.Irql restored)
        }
        return false;
    }
    if (WatchdogDpcQueued && !WatchdogDpcRan && now - WatchdogLatchTick >= WD_HB_DPC_GRACE_MS) {
        WatchdogDpcQueued = false;
        WatchdogIsrRecoverPending = true; // deferred until after SendEoi in IRQ0 epilogue
        return true;
    }
    return false;
}

// Called from KiDispatchHardwareInterrupt after SendEoi, ClockInterrupt, and restoring KiPcr.Irql (interrupts disabled).
// Safe to call KeInsertQueueDpc here because EOI is sent and KiPcr.Irql reflects the interrupted level (normal DPC epilogue).
void WatchdogServicePending() {
    if (WatchdogIsrRecoverPending) {
        WatchdogIsrRecoverPending = false;
        WatchdogRecover(WD_HB_F_ISR); // the DPC could not run (the hang holds DISPATCH_LEVEL or above): the hard path
    }
    if (WatchdogQueuePending) {
        WatchdogQueuePending = false;
        KeInitializeDpc(&WatchdogDpc, WatchdogRecoverDpc, nullptr);
        WatchdogDpcQueued = KeInsertQueueDpc(&WatchdogDpc, nullptr, nullptr);
        if (!WatchdogDpcQueued)
            WatchdogRecover(WD_HB_F_ISR);
    }
}
#endif

XBAPI ULONGLONG NTAPI KeQueryInterruptTime() {
    return ReadSystemTime(KeInterruptTime);
}

XBAPI void NTAPI KeQuerySystemTime(PLARGE_INTEGER CurrentTime) {
    CurrentTime->QuadPart = ReadSystemTime(KeSystemTime);
}

// --- Performance counter and short delays: the MCPX ACPI PM timer, 32 bits at 3.375 MHz (27 MHz / 8), I/O 0x8008
// (spec/stock/06 §7). Bits 63-31 of the counter are kept in software: the SCI reports every toggle of timer bit 31 (PM1 status bit 0), and a reader corrects
// for a toggle not handled yet.

constexpr USHORT ACPI_PM_TIMER = 0x8008;
constexpr ULONG ACPI_PM_FREQUENCY = 3375000;

static volatile ULONG KiPerfBaseLow, KiPerfHigh, PerfHigh2; // base (bit 31 + high part), written high2/low/high

XBAPI LARGE_INTEGER NTAPI KeQueryPerformanceCounter() {
    ULONG high, low;
    do {
        high = KiPerfHigh;
        low = KiPerfBaseLow;
    } while (high != PerfHigh2);
    ULONG now = inl(ACPI_PM_TIMER);
    ULONGLONG value = ((ULONGLONG)high << 32) | ((now & 0x7FFFFFFF) | (low & 0x80000000));
    value += (now ^ low) & 0x80000000; // bit 31 toggled since the last overflow event
    LARGE_INTEGER r;
    r.QuadPart = (LONGLONG)value;
    return r;
}

// From the SCI handler: timer bit 31 toggled.
void PerfCounterOverflow() {
    ULONG now = inl(ACPI_PM_TIMER);
    ULONGLONG base = ((ULONGLONG)KiPerfHigh << 32 | KiPerfBaseLow) + 0x80000000;
    base += (now ^ (ULONG)base) & 0x80000000;
    PerfHigh2 = (ULONG)(base >> 32);
    KiPerfBaseLow = (ULONG)base;
    KiPerfHigh = (ULONG)(base >> 32);
}

XBAPI LARGE_INTEGER NTAPI KeQueryPerformanceFrequency() {
    LARGE_INTEGER r;
    r.QuadPart = ACPI_PM_FREQUENCY;
    return r;
}

// A fixed busy loop, as the reference: cpuid, then MicroSeconds x 367 iterations (its constant at 0x8003AFF0, sized for the 733 MHz CPU; the product is
// 32-bit). Not timed against a clock: an emulator that runs the loop faster than the console also shortens the stalls, which titles and xemu are used to (e.g.
// PhyInitialize's 3.5 s of waits with no link, spec/stock/16, pass in a fraction of a second in xemu).
// H720 probe 1b: the loop count per microsecond is measured once at boot against the PM timer (CalibrateStall), so a stall is never shorter than asked on a
// faster CPU (the 5 ms EEPROM write cycle, the drive's 100 ms ready wait). Before the measurement, and if it fails, a count for CPUs up to about 2.8 GHz.
// Calibrated once at a cold boot and kept across quick reboots (the CPU does not change over one, as the microcode load already relies on): the
// initializer is the fallback before/without a measurement, and a quick reboot neither re-copies nor zeroes .persist.
XK_PERSIST static ULONG StallLoopsPerUs = 2000;

// The one loop both the calibration and the stall run, so they take the same time per count.
static __attribute__((noinline)) void StallLoop(ULONG loops) {
    __asm__ volatile(".p2align 4\n1: subl $1, %0\n\tjnz 1b" : "+r"(loops));
}

XBAPI void NTAPI KeStallExecutionProcessor(ULONG MicroSeconds) {
    ULONG a = 0, b, c, d;
    __asm__ volatile("cpuid" : "+a"(a), "=b"(b), "=c"(c), "=d"(d));
    while (MicroSeconds) {
        // At most 1 s, and never so long that piece x StallLoopsPerUs leaves 32 bits (the count is up to 20000 per us: 214748 us at most).
        ULONG most = 0xFFFFFFFFUL / StallLoopsPerUs;
        ULONG piece = MicroSeconds < 1000000 ? MicroSeconds : 1000000;
        if (piece > most)
            piece = most;
        StallLoop(piece * StallLoopsPerUs);
        MicroSeconds -= piece;
    }
}

// Cold boot only (start-up guards the call with !KiQuickRebootFlag): boot-only code, freed before the first title (spec/oxos_internal/18 §2).
#pragma code_seg(".xkb")

// Once, early in the boot (interrupts are still off; an interrupt inside a run only makes it slower, and the fastest of three runs counts).
void CalibrateStall() {
    constexpr ULONG LOOPS = 1000000;
    ULONG best = 0xFFFFFFFF, bestTsc = 0;
    for (int i = 0; i < 3; i++) {
        ULONG tscLow0, tscLow1, hi;
        ULONG t0 = inl(ACPI_PM_TIMER);
        __asm__ volatile("rdtsc" : "=a"(tscLow0), "=d"(hi));
        StallLoop(LOOPS);
        __asm__ volatile("rdtsc" : "=a"(tscLow1), "=d"(hi));
        ULONG ticks = inl(ACPI_PM_TIMER) - t0;
        if (ticks < best) {
            best = ticks;
            bestTsc = tscLow1 - tscLow0;
        }
    }
    auto &st = hardware::ide::H720Stats;
    st.StallCalTicks = best;
    st.StallCalLoops = LOOPS;
    if (best < 100 || best > 20000000) // not running, or absurd
        return;
    ULONG raw = (ULONG)((ULONGLONG)LOOPS * 3375 / best); // loops per us times 1000
    ULONG perUs = (ULONG)(((ULONGLONG)raw * 102 + 99999) / 100000); // 2 % margin, rounded up
    st.StallRawX1000 = raw;
    st.CpuKhz = (ULONG)((ULONGLONG)bestTsc * 3375 / best);
    if (perUs >= 100 && perUs <= 20000)
        StallLoopsPerUs = perUs;
    st.StallLoopsPerUs = StallLoopsPerUs;
}

#pragma code_seg()

// --- System time: initialised from the RTC, changed by NtSetSystemTime (which also sets the RTC).
static void SetSystemTime(LONGLONG t) {
    ULONG flags = save_flags_cli();
    KeSystemTime.High2Time = (LONG)(t >> 32);
    KeSystemTime.LowPart = (ULONG)t;
    KeSystemTime.High1Time = (LONG)(t >> 32);
    restore_flags(flags);
}

// #805: the probe kernel starts its time from, in order, the time the last start kept (a quick restart), the host kernel's time from the hand-over record, the
// clock chip, and the build's date (core/system_time.h); never 0. The chip is only read. The clock tick saves the time in the persisted section every 64 ms.
LONGLONG HandedSystemTime;
static constexpr ULONG KEPT_TIME_MAGIC = 0x544B3548; // "H5KT"
struct KEPT_TIME {
    ULONG Magic;
    ULONG Pm;       // the PM timer when Time was saved
    ULONG TimeLow, TimeHigh;
};
XK_PERSIST static KEPT_TIME KiKeptTime;

static void SaveKeptTime(ULONGLONG Time) {
    KiKeptTime.Pm = inl(ACPI_PM_TIMER);
    KiKeptTime.TimeLow = (ULONG)Time;
    KiKeptTime.TimeHigh = (ULONG)(Time >> 32);
    KiKeptTime.Magic = KEPT_TIME_MAGIC;
}

void InitializeSystemTime() {
    TIME_FIELDS f;
    hardware::chipset::QueryRealTimeClock(&f);
    auto &st = hardware::ide::H720Stats;
    hardware::chipset::ReadRtcRaw(st.RtcRaw);
    LONGLONG chip = SystemTimeFromDate(f.Year, f.Month, f.Day, f.Hour, f.Minute, f.Second);
    LONGLONG kept = 0;
    if (KiQuickRebootFlag && KiKeptTime.Magic == KEPT_TIME_MAGIC)
        kept = KeptSystemTime((LONGLONG)((ULONGLONG)KiKeptTime.TimeHigh << 32 | KiKeptTime.TimeLow), KiKeptTime.Pm, inl(ACPI_PM_TIMER));
    LONGLONG build = SystemTimeFromBuild(XK_BUILD_DATE, XK_BUILD_TIME);
    SYSTEM_TIME_CHOICE c = ChooseSystemTime(kept, HandedSystemTime, chip, build);
    SetSystemTime(c.Time);
    SaveKeptTime((ULONGLONG)c.Time);
    TimeStarted = true;
    st.TimeSource = c.Source;
    st.TimeOk = c.Flags;
    auto put = [](ULONG *Out, LONGLONG V) {
        Out[0] = (ULONG)V;
        Out[1] = (ULONG)((ULONGLONG)V >> 32);
    };
    put(st.TimeUsed, c.Time);
    put(st.TimeRecord, HandedSystemTime);
    put(st.TimeChip, chip);
    put(st.TimeKept, kept);
    put(st.TimeBuild, build);
}

XBAPI NTSTATUS NTAPI NtSetSystemTime(PLARGE_INTEGER SystemTime, PLARGE_INTEGER PreviousTime) {
    LARGE_INTEGER t = *SystemTime;
    if (t.HighPart < 0 || t.HighPart > 0x20000000)
        return (NTSTATUS)0xC000000D;
    if (PreviousTime)
        KeQuerySystemTime(PreviousTime);
    SetSystemTime(t.QuadPart);
    TIME_FIELDS f;
    RtlTimeToTimeFields(&t, &f);
    hardware::chipset::SetRealTimeClock(&f);
    hardware::chipset::WriteCmosSignature();
    return STATUS_SUCCESS;
}

} // namespace xk::core
