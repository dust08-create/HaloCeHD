// Start-up marks and the start-up watchdog (spec/oxos_internal/03 §8): CMOS records that name where a start-up that froze stopped, for the next boot to report.
// Off once the title starts, or once a last-words record owns the CMOS bytes (last_words.cpp).
#include <diagnostics/diagnostics.h>
#include <diagnostics/hang_pack.h>
#include <arch/arch.h>
#include <hardware/chipset/chipset.h>
#include <runtime/runtime.h>

namespace xk::diagnostics {

#if H720_BESPOKE && !H720_WATCHDOG
extern "C" void KiQuickRebootMark() {}
#else
volatile BOOLEAN BootMarksOn;
static ULONG BootMarkCount;
#if XK_DEBUG_SERIAL // the previous start's record is only reported on the serial port (ReportPreviousBootMarks); the hang block has what the PC reads
static ULONG PrevMark, PrevMarkCount;
[[maybe_unused]] static ULONG PrevMarkCaller;
static bool PrevMarkFound, PrevStallFound;
static ULONG PrevStallEip, PrevStallIrql, PrevStallSeconds;
#endif
extern "C" volatile ULONG LastMarkTick;
volatile ULONG LastMarkTick;         // WatchdogTicks at the last mark (the clock interrupt's start-up watchdog)
static volatile ULONG WatchdogTicks; // clock interrupts the watchdog has seen
static volatile BOOLEAN TitleRunning; // the title started and the 'T' record is the newest one: the watchdog keeps CMOS 0x72 current

extern "C" const char H720StepMarks[48];
static volatile BOOLEAN ShutdownMarksOnly; // during a title's shutdown only step marks and callback addresses count (a live title thread's log lines do not)
static volatile ULONG LastStep;            // the last named step + 1 (0 = none), for a bug check's record

static void SetMark(const char *Format) {
    ULONG flags = save_flags_cli(); // the index / data pairs must not interleave with another CMOS access
    if (BootMarkCount++ == 0)
        hardware::chipset::WriteCmos(0x70, 'P');
    for (int i = 0; i < 4; i++)
        hardware::chipset::WriteCmos((UCHAR)(0x71 + i), (UCHAR)((ULONG)Format >> (8 * i)));
    hardware::chipset::WriteCmos(0x75, (UCHAR)BootMarkCount);
    hardware::chipset::WriteCmos(0x76, (UCHAR)(BootMarkCount >> 8));
    if (LastMarkTick + 3000 <= WatchdogTicks)
        hardware::chipset::WriteCmos(0x77, 0); // a stall record of an earlier pause is stale now
    LastMarkTick = WatchdogTicks;
    restore_flags(flags);
}

void BootMark(const char *Format) {
    if (!BootMarksOn)
        return;
    if (ShutdownMarksOnly && !(Format >= H720StepMarks && Format < H720StepMarks + 48))
        return;
    SetMark(Format);
}

// A shutdown callback's address: counts during the shutdown too.
void BootMarkCallback(const char *Routine) {
    if (BootMarksOn)
        SetMark(Routine);
}

// The last step named, for a bug check's record: 0 = none, else the step number + 1.
ULONG LastBootStep() {
    return LastStep;
}

#if H720_PROBE1
static ULONG SampleEip[2]; // the title-time samples before the newest (the newest is in the call), for the CMOS record
#endif

// Start-up watchdog (clock interrupt, all builds): no mark for 3 s while the marks are on means start-up is stuck. Each tick from then on leaves the
// interrupted EIP and IRQL in CMOS ('W' 0x77, EIP 0x78-0x7B, IRQL 0x7C, seconds since the last mark 0x7D): a CPU that idles shows the idle loop, one that spins
// shows where. No record at all means the clock interrupt stopped too.
void BootMarkWatchdog(ULONG Eip, UCHAR Irql, [[maybe_unused]] bool Idle) {
    ULONG now = WatchdogTicks + 1;
    WatchdogTicks = now;
    if (!BootMarksOn) {
        if (TitleRunning && !(now & 0xFFF)) { // every 4.096 s while the 'T' record stands: how long this start has run, in those units (0xFF = 255 or more)
            if (hardware::chipset::ReadCmos(0x70) != 'T') // a last-words record has taken the bytes
                TitleRunning = FALSE;
            else {
#if H720_PROBE1
                // Where the processor was, the last three times (CMOS 0x73-0x7E, free while 'T' stands; 0x7F is the clock's century): newest EIP 0x78-0x7B,
                // its IRQL (bits 0-4) and idle-thread flag (bit 5) 0x7C, the two before it as 28 and 26 bits (hang_pack.h) in 0x73-0x77 and 0x7D-0x7E. Bits 6 and 7 of 0x7D
                // are never used (the self-test showed they do not hold what is written), nor are bits 6 and 7 of 0x7C. Before 0x72.
                // Each byte is read back, written once more when it did not stay, and HungPad counts the bytes that still did not (a bit of a sample read back
                // wrong once, 12-12: the count says whether the CMOS keeps what it is given).
                UCHAR packed[7];
                HangPackSamples(SampleEip[0], SampleEip[1], packed);
                SampleEip[1] = SampleEip[0];
                SampleEip[0] = Eip;
                for (int i = 0; i < 7; i++) {
                    hardware::chipset::WriteCmos(HANG_SAMPLE_CMOS[i], packed[i]);
                    if (hardware::chipset::ReadCmos(HANG_SAMPLE_CMOS[i]) != packed[i]) {
                        hardware::chipset::WriteCmos(HANG_SAMPLE_CMOS[i], packed[i]);
                        if (hardware::chipset::ReadCmos(HANG_SAMPLE_CMOS[i]) != packed[i] && H720Hang.HungPad < 255)
                            H720Hang.HungPad++;
                    }
                }
                for (int i = 0; i < 4; i++)
                    hardware::chipset::WriteCmos((UCHAR)(0x78 + i), (UCHAR)(Eip >> (8 * i)));
                hardware::chipset::WriteCmos(0x7C, HangPackIrql(Irql, Idle));
#if H720_WATCHDOG
                hardware::chipset::WriteCmos(0x60, now >> 12 > 255 ? 255 : (UCHAR)(now >> 12)); // Cerbios-safe HungRun mirror (#763)
#endif
#endif
                hardware::chipset::WriteCmos(0x72, now >> 12 > 255 ? 255 : (UCHAR)(now >> 12));
            }
        }
#if H720_PROBE1 && H720_WATCHDOG
        else if (TitleRunning && now >= 64u && now < 4096u && !(now & 0x3Fu)) {
            // #1476: sub-4 s early-boot EIP + IRQL|Idle trace in Cerbios-safe CMOS 0x68..0x6D (64 ms cadence).
            if (hardware::chipset::ReadCmos(0x70) != 'T')
                TitleRunning = FALSE;
            else {
                for (int i = 0; i < 4; i++)
                    hardware::chipset::WriteCmos((UCHAR)(0x68 + i), (UCHAR)(Eip >> (8 * i)));
                hardware::chipset::WriteCmos(0x6C, (UCHAR)(now >> 6));
                hardware::chipset::WriteCmos(0x6D, (UCHAR)((Irql & 0x7Fu) | (Idle ? 0x80u : 0u)));
            }
        }
#endif
        return;
    }
    if (now - LastMarkTick < 3000)
        return;
    hardware::chipset::WriteCmos(0x77, 'W');
    for (int i = 0; i < 4; i++)
        hardware::chipset::WriteCmos((UCHAR)(0x78 + i), (UCHAR)(Eip >> (8 * i)));
    hardware::chipset::WriteCmos(0x7C, Irql);
    ULONG s = (now - LastMarkTick) / 1000;
    hardware::chipset::WriteCmos(0x7D, (UCHAR)(s > 255 ? 255 : s));
#if H720_PROBE1 && H720_WATCHDOG && !defined(XK_HOST_TEST)
    if (now - LastMarkTick >= 10000u) {
        // #1476 Hole #3a: recover automatically if OXOS boot or title shutdown stalls >= 10 s with IRQs alive.
        WdNoteColdReset('W', LastStep, Eip);
        KiQuickReboot();
    }
#endif
}

#if H720_PROBE1
// Once per start, as the marks end and nothing else writes CMOS (interrupts off, so not even the clock tick): which bits of the bytes 0x70 to 0x7E (the marks, the
// title record and the hang samples) keep what is written. Each byte gets 0x00, 0xFF and every single bit; a bit that reads back different in any of them is
// set in H720Hang.CmosBad[byte - 0x70]. The byte's old contents are put back. The result stands in the block for the PC to read.
static void TestCmosBits() {
    H720_HANG_BLOCK &b = H720Hang;
    if (b.CmosTested)
        return;
    ULONG flags = save_flags_cli();
    for (UCHAR reg = 0x70; reg <= 0x7E; reg++) {
        UCHAR old = hardware::chipset::ReadCmos(reg), bad = 0;
        for (int i = 0; i < 10; i++) {
            UCHAR pattern = i == 0 ? 0x00 : i == 1 ? 0xFF : (UCHAR)(1u << (i - 2));
            hardware::chipset::WriteCmos(reg, pattern);
            bad |= (UCHAR)(hardware::chipset::ReadCmos(reg) ^ pattern);
        }
        hardware::chipset::WriteCmos(reg, old);
        b.CmosBad[reg - 0x70] = bad;
    }
    for (ULONG n = 0; n < 18; n++) { // the same for 0x0E, 0x0F and 0x60 to 0x6F (CmosFreeBad)
        UCHAR reg = n < 2 ? (UCHAR)(0x0E + n) : (UCHAR)(0x60 + n - 2);
        UCHAR old = hardware::chipset::ReadCmos(reg), bad = 0;
        for (int i = 0; i < 10; i++) {
            UCHAR pattern = i == 0 ? 0x00 : i == 1 ? 0xFF : (UCHAR)(1u << (i - 2));
            hardware::chipset::WriteCmos(reg, pattern);
            bad |= (UCHAR)(hardware::chipset::ReadCmos(reg) ^ pattern);
        }
        hardware::chipset::WriteCmos(reg, old);
        b.CmosFreeBad[n] = bad;
    }
    b.CmosTested = 1;
    restore_flags(flags);
}
#endif

// The title is starting: the marks stop, and the record says start-up finished ('T').
// The record also names the title: CMOS 0x71 = the low byte of BootSeq, 0x72 = how long this start has run (the watchdog updates it every 4.096 s), for the next
// start to copy into H720Hang (HungSeq, HungRun) when a lock-up leaves 'T' standing.
void BootMarksDone() {
    BootMarksOn = FALSE;
    ShutdownMarksOnly = FALSE;
#if H720_PROBE1
    TestCmosBits();
#endif
    hardware::chipset::WriteCmos(0x71, (UCHAR)H720Hang.BootSeq);
    hardware::chipset::WriteCmos(0x72, 0);
#if H720_PROBE1 && H720_WATCHDOG
    hardware::chipset::WriteCmos(0x60, 0);
    hardware::chipset::WriteCmos(0x6C, 0);
    hardware::chipset::WriteCmos(0x6D, 0);
#endif
    hardware::chipset::WriteCmos(0x70, 'T');
    TitleRunning = TRUE;
}

// The step marks: one byte each, so a step's address names it. Distinct values keep them out of .bss and apart in the image.
extern "C" const char H720StepMarks[48] = {1,  2,  3,  4,  5,  6,  7,  8,  9,  10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20,
                                           21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40,
                                           41, 42, 43, 44, 45, 46, 47, 48};

XK_PERSIST H720_HANG_BLOCK H720Hang; // kept across quick reboots (in the persisted section: no page of its own)
#if H720_WATCHDOG
XK_PERSIST wd_hb_t H720WdHb; // #763 slice 2 (wd_rb.h): the heartbeat block beside H7RB, kept across quick reboots like H720Hang
XK_PERSIST ULONG H720H7Rb[4]; // #763 / #987 dedicated 16 B H7RB carrier (export 450 oxos_h7rb; never aliases wd_rb_t 448)
XK_PERSIST UCHAR H720H7Pk[2048]; // #763 / #987 dedicated 2048 B H7PK carrier (export 451 oxos_h7pk; survives warm reboot without LaunchDataPage)
XK_PERSIST UCHAR H720Cmos60[16]; // #1476 raw Cerbios-safe CMOS 0x60..0x6F snapshot taken at STEP_ENTRY before any clear
#endif

void BootStep(ULONG Step) {
    if (BootMarksOn)
        LastStep = Step + 1;
    BootMark(&H720StepMarks[Step]);
}

// The shutdown of a title that quick-reboots: the marks and the watchdog cover it too, so a hang in an extension's exit, a shutdown callback or the quiesce is
// named. Not over a last-words record ('X', 'Y', 'B' in CMOS 0x70), which the next start reports first.
void BootMarksResume() {
    ULONG flags = save_flags_cli();
    if (hardware::chipset::ReadCmos(0x70) != 'T') {
        restore_flags(flags);
        return;
    }
    BootMarkCount = 0; // the next mark writes 'P' again
    LastMarkTick = WatchdogTicks;
    hardware::chipset::WriteCmos(0x77, 0);
    ShutdownMarksOnly = TRUE;
    BootMarksOn = TRUE;
    TitleRunning = FALSE;
    restore_flags(flags);
}

// KiQuickReboot, after the quiesce and before the data is restored (which zeroes the flags the marks need): the last mark of a shutdown that went through.
extern "C" void KiQuickRebootMark() {
    BootStep(STEP_JUMP);
}

static ULONG Cmos32(UCHAR At) {
    ULONG v = 0;
    for (int i = 0; i < 4; i++)
        v |= (ULONG)hardware::chipset::ReadCmos((UCHAR)(At + i)) << (8 * i);
    return v;
}

// Copies the previous start's CMOS record (if it ended badly) into the hang block, newest in the slot the older one does not occupy.
static void TakeHangRecord(UCHAR Kind) {
    H720_HANG_BLOCK &b = H720Hang;
    H720_HANG_RECORD r = {};
    r.Kind = Kind;
    switch (Kind) {
    case 'P': {
        ULONG mark = Cmos32(0x71);
        bool stall = hardware::chipset::ReadCmos(0x77) == 'W';
        if (mark == (ULONG)&H720StepMarks[STEP_JUMP] && !stall)
            return; // the shutdown reached the jump into the restarted kernel: not a hang
        r.W[0] = mark;
        r.W[1] = hardware::chipset::ReadCmos(0x75) | hardware::chipset::ReadCmos(0x76) << 8;
        r.W[2] = stall;
        if (stall) {
            r.W[3] = Cmos32(0x78);
            r.W[4] = hardware::chipset::ReadCmos(0x7C);
            r.W[5] = hardware::chipset::ReadCmos(0x7D);
        }
        break;
    }
    case 'X':
        r.W[0] = hardware::chipset::ReadCmos(0x71);
        r.W[1] = Cmos32(0x72);
        r.W[2] = Cmos32(0x76);
        r.W[3] = Cmos32(0x7A);
        r.W[4] = hardware::chipset::ReadCmos(0x7E);
        break;
    case 'Y':
        r.W[0] = hardware::chipset::ReadCmos(0x71);
        r.W[1] = Cmos32(0x72);
        r.W[2] = Cmos32(0x76);
        break;
    default: // 'B'
        r.W[0] = Cmos32(0x71);
        r.W[1] = Cmos32(0x75);
        r.W[2] = Cmos32(0x79);
        r.W[3] = hardware::chipset::ReadCmos(0x7D);
        break;
    }
    ULONG slot = b.Taken ? (b.Newest ^ 1) : 0;
    r.Seq = b.BootSeq;
    b.Rec[slot] = r;
    b.Newest = slot;
    b.Taken++;
    b.CleanSince = 0;
}

void TakePreviousBootMarks() {
    // The hang block first: a quick reboot keeps it, a cold start finds zeros (or junk without the magic).
    H720_HANG_BLOCK &b = H720Hang;
    if (b.Magic != H720_HANG_MAGIC || b.Size != sizeof(b)) {
        memset(&b, 0, sizeof(b));
        b.Magic = H720_HANG_MAGIC;
        b.Size = sizeof(b);
    }
    b.BootSeq++;
#if H720_WATCHDOG
    for (int i = 0; i < 16; i++)
        H720Cmos60[i] = hardware::chipset::ReadCmos((UCHAR)(0x60 + i));
    WdHbBootInit(&H720WdHb); // #763 slice 2: a cold start's block is made; a quick reboot keeps a latched record for the game to take
#endif
    UCHAR last = hardware::chipset::ReadCmos(0x70);
    b.LastMarkSeen = (last == 'P' || last == 'T' || last == 'X' || last == 'Y' || last == 'B') ? last : 0;
    b.HungSeq = b.HungRun = 0;
    memset(b.HungEip, 0, sizeof(b.HungEip));
    b.HungIrql = b.HungIdle = b.HungSamples = 0;
    b.CmosTested = 0; // the self-test of the CMOS bits runs once in this start (BootMarksDone); the mask of the last start stands until then
    if (last == 'T') { // which title was running, and for how long
        b.HungSeq = hardware::chipset::ReadCmos(0x71);
        b.HungRun = hardware::chipset::ReadCmos(0x72);
#if H720_PROBE1
#if H720_WATCHDOG
        if (!b.HungRun)
            b.HungRun = hardware::chipset::ReadCmos(0x60); // recover HungRun if host BIOS zeroed 0x72 (#763)
#endif
        if (b.HungRun) { // the first tick (4 s) writes the samples before it writes 0x72
            UCHAR packed[7];
            for (int i = 0; i < 7; i++)
                packed[i] = hardware::chipset::ReadCmos(HANG_SAMPLE_CMOS[i]);
            b.HungEip[0] = Cmos32(0x78);
            HangUnpackSamples(packed, &b.HungEip[1], &b.HungEip[2]);
            UCHAR at = hardware::chipset::ReadCmos(0x7C);
            b.HungIrql = HangUnpackIrql(at);
            b.HungIdle = HangUnpackIdle(at);
            b.HungSamples = b.HungRun > 3 ? 3 : b.HungRun;
        }
#if H720_WATCHDOG
        else {
            UCHAR earlyTicks = hardware::chipset::ReadCmos(0x6C);
            if (earlyTicks) {
                b.HungEip[0] = Cmos32(0x68);
                b.HungSamples = 1;
                b.HungPad = earlyTicks; // 256 ms ticks before < 4 s lockup (#1476)
                hardware::chipset::WriteCmos(0x6C, 0);
            }
        }
#endif
#endif
    }
    if (last == 'P' || last == 'X' || last == 'Y' || last == 'B')
        TakeHangRecord(last);
    else
        b.CleanSince++;
#if H720_PROBE1 && H720_WATCHDOG
    { // Capture Cerbios-safe cold-reset / trap reason from CMOS 0x61..0x67 (#763 / #1476).
        UCHAR cr = hardware::chipset::ReadCmos(0x61);
        if (cr == 'E' || cr == 'F' || cr == 'S' || cr == 'G' || cr == 'R' || cr == 'P' || cr == 'W') {
            H720_HANG_RECORD r = {};
            r.Seq = b.BootSeq;
            r.Kind = cr;
            r.W[0] = hardware::chipset::ReadCmos(0x62) | ((ULONG)hardware::chipset::ReadCmos(0x67) << 8);
            r.W[1] = Cmos32(0x63);
            ULONG slot = b.Taken ? (b.Newest ^ 1) : 0;
            b.Rec[slot] = r;
            b.Newest = slot;
            b.Taken++;
            hardware::chipset::WriteCmos(0x61, 0);
        }
    }
#endif
#if XK_DEBUG_SERIAL
    // The previous boot's start-up record, before this boot's first mark overwrites it.
    if (hardware::chipset::ReadCmos(0x70) == 'P') {
        PrevMarkFound = true;
        for (int i = 0; i < 4; i++)
            PrevMark |= (ULONG)hardware::chipset::ReadCmos((UCHAR)(0x71 + i)) << (8 * i);
        PrevMarkCount = hardware::chipset::ReadCmos(0x75) | hardware::chipset::ReadCmos(0x76) << 8;
        if (hardware::chipset::ReadCmos(0x77) == 'W') {
            PrevStallFound = true;
            for (int i = 0; i < 4; i++)
                PrevStallEip |= (ULONG)hardware::chipset::ReadCmos((UCHAR)(0x78 + i)) << (8 * i);
            PrevStallIrql = hardware::chipset::ReadCmos(0x7C);
            PrevStallSeconds = hardware::chipset::ReadCmos(0x7D);
        }
    }
#endif
    if (last != 'X' && last != 'Y' && last != 'B') // those records keep data in 0x77 until ReportLastWords has shown it
        hardware::chipset::WriteCmos(0x77, 0);    // else a stall record of the last start ('P' or 'T') is stale now
    if (last != 'X' && last != 'Y' && last != 'B')
        BootMarksOn = TRUE; // else the fault record stays until ReportLastWords has shown it
}

void ReportPreviousBootMarks() {
#if XK_DEBUG_SERIAL
    if (PrevMarkFound) {
        XK_SERIAL("*** previous boot stopped in start-up: last mark %08lx (mark %lu; the address of a log line's " "format string in that boot's image)\n",
                  PrevMark, PrevMarkCount);
    }
    if (PrevMarkFound) {
        XK_SERIAL("*** previous boot's last mark was set from a function called at %08lx (if that boot recorded it)\n", PrevMarkCaller);
    }
    if (PrevStallFound) {
        XK_SERIAL("*** previous boot's start-up watchdog: %lu s after that mark the clock interrupt still ran, last " "interrupted eip %08lx at IRQL %lu\n",
                  PrevStallSeconds, PrevStallEip, PrevStallIrql);
    } else if (PrevMarkFound) {
        XK_SERIAL("*** previous boot's start-up watchdog: no record (the clock interrupt stopped, or start-up " "had not stalled for 3 s)\n");
    }
#endif
}
#endif // !(H720_BESPOKE && !H720_WATCHDOG)

} // namespace xk::diagnostics
