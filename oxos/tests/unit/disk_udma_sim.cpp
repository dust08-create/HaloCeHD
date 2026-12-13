// Host check of the UDMA mode request's choices (kernel/src/hardware/ide/disk_udma.h: the very code hard_disk.cpp runs): which sector counts of SET FEATURES
// transfer mode a title may send, against IDENTIFY word 88 (every one of the 256 counts, several words), and when interface CRC errors step the drive down.
// Built like the other sims (tools/hosttest/main.go): a Windows console program, no C library.
#define H720_PROBE1 1
#include <hardware/ide/disk_udma.h>

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef unsigned long long u64;
extern "C" {
__declspec(dllimport) void *__stdcall GetStdHandle(u32);
__declspec(dllimport) int __stdcall WriteFile(void *, const void *, u32, u32 *, void *);
__declspec(dllimport) void __stdcall ExitProcess(u32);
}
static void out(const char *s) { u32 n = 0, w; while (s[n]) n++; WriteFile(GetStdHandle((u32)-11), s, n, &w, nullptr); }
static void outn(const char *label, u64 v) {
    char b[24]; int i = 23; b[i] = 0; if (!v) b[--i] = '0'; while (v) { b[--i] = (char)('0' + v % 10); v /= 10; }
    out(label); out(b + i); out("\n");
}
static int failures;
#define CHECK(c, label) do { if (!(c)) { failures++; if (failures < 12) outn("FAIL " label " line ", __LINE__); } } while (0)

static void choice() {
    // a drive that lists UDMA 0-5 (word 88 low byte 0x3F; the selected mode in the high byte does not matter), 0-2, 0-4, 0-6, and none
    const u16 words[] = {0x3F, 0x0407, 0x1F, 0x7F, 0x203F, 0x0000, 0xFF00, 0x0004, 0x0020};
    for (u16 w : words) {
        for (u32 count = 0; count < 256; count++) {
            bool want = count >= 0x40 && count <= 0x46 && ((w >> (count - 0x40)) & 1);
            CHECK(UdmaCountAllowed((u8)count, w) == want, "the count is allowed exactly when it is UDMA 0-6 and listed");
        }
    }
    CHECK(UdmaCountAllowed(0x45, 0x3F) && UdmaCountAllowed(0x42, 0x3F), "UDMA 5 and 2 on a UDMA 5 drive");
    CHECK(!UdmaCountAllowed(0x45, 0x1F), "UDMA 5 on a UDMA 4 drive");
    CHECK(UdmaCountAllowed(0x40, 0x3F) && UdmaCountAllowed(0x41, 0x3F), "UDMA 0 and 1 are allowed on a drive that lists them");
    CHECK(UdmaCountAllowed(0x46, 0x7F) && !UdmaCountAllowed(0x46, 0x3F) && !UdmaCountAllowed(0x47, 0xFF) && !UdmaCountAllowed(0x40, 0x3E), "UDMA 6 only on a UDMA 6 drive, UDMA 7 never, UDMA 0 only if listed");
    CHECK(!UdmaCountAllowed(0x0C, 0x3F) && !UdmaCountAllowed(0x20, 0x3F) && !UdmaCountAllowed(0x00, 0x3F), "PIO and MWDMA counts are not UDMA requests");
    CHECK(!UdmaCountAllowed(0xC5, 0x3F) && !UdmaCountAllowed(0x85, 0x3F), "a count with other bits is no UDMA 5");
}

static void stepDown() {
    CHECK(!UdmaStepDown(0, 5) && !UdmaStepDown(1, 5), "the first interface CRC error only retries");
    CHECK(UdmaStepDown(2, 5) && UdmaStepDown(2, 3) && UdmaStepDown(200, 4), "the second steps down, and later ones too");
    CHECK(!UdmaStepDown(2, 2) && !UdmaStepDown(255, 2) && !UdmaStepDown(2, 1) && !UdmaStepDown(9, 0), "no step below UDMA 2, none from UDMA 0 or 1");
    CHECK(UdmaStepDown(2, 6), "a UDMA 6 drive steps down too");
    // a run: errors come, the mode follows the decision
    u8 mode = 5, icrc = 0, asks = 0;
    for (int i = 0; i < 6; i++) { icrc++; if (UdmaStepDown(icrc, mode)) { mode = 2; asks++; } }
    CHECK(mode == 2 && asks == 1 && icrc == 6, "five errors after the step make no further request");
}

// --- The controller's byte (#790): the table, and "drive and controller never disagree" over every path that changes a mode.
static void table() {
    // the values, from the source named in disk_udma.h: UDMA 0 to 5
    const u8 want[7] = {0xC2, 0xC1, 0xC0, 0xC4, 0xC5, 0xC6, 0xC7};
    for (u8 m = 0; m < 7; m++) {
        CHECK(UdmaCtlByte(m) == want[m], "the byte of each mode");
        CHECK(UdmaCtlMode(UdmaCtlByte(m)) == m, "and back");
    }
    CHECK(UdmaCtlByte(2) == 0xC0 && UDMA_CTL_SAFE == 0xC0 && UdmaCtlByte(2) == UDMA_CTL_SAFE, "UDMA 2 is the byte every start sets");
    CHECK(UdmaCtlByte(6) == 0xC7 && UdmaCtlByte(6, false) == 0xC7 && UdmaCtlByte(6, true) == 0xC6, "UDMA 6 is 0xC7, with the fallback switch 0xC6");
    for (u8 m = 0; m < 6; m++) CHECK(UdmaCtlByte(m, true) == UdmaCtlByte(m), "the fallback switch changes UDMA 6 only");
    CHECK(UdmaCtlByte(7) == 0 && UdmaCtlByte(255) == 0 && UdmaCtlByte(7, true) == 0, "no value for UDMA 7 and up");
    CHECK(UdmaClampMode(6) == 6 && UdmaClampMode(7) == 6 && UdmaClampMode(5) == 5 && UdmaClampMode(0) == 0 && UdmaClampMode(2) == 2, "6 stays 6, above 6 is limited to 6");
    CHECK(UdmaCtlMode(0xC3) == 0xFF && UdmaCtlMode(0x00) == 0xFF && UdmaCtlMode(0xC7) == 6 && UdmaCtlMode(0xC8) == 0xFF, "other bytes are no mode");
    CHECK(UdmaCtlAfter(true, 6, 2) == 0xC7 && UdmaCtlAfter(true, 6, 2, true) == 0xC6 && UdmaCtlAfter(false, 6, 6) == 0xC0 && UdmaCtlAfter(false, 6, 6, true) == 0xC0, "UDMA 6 accepted: 0xC7 or 0xC6; refused from 6: UDMA 2");
    for (u8 m = 0; m < 7; m++) { // all bytes differ, and each is 0xC0 plus a code below 8
        CHECK((UdmaCtlByte(m) & 0xF8) == 0xC0, "enable bits and a 3-bit code");
        for (u8 k = 0; k < m; k++) CHECK(UdmaCtlByte(k) != UdmaCtlByte(m), "bytes differ");
    }
    CHECK(UDMA_CTL_BYTE_PCI == 0x63 && 0x60 + (3 - 0) == UDMA_CTL_BYTE_PCI, "the hard disk (primary master) is byte 3 of the register at 0x60; the DVD drive's 0x62 is not touched");
    CHECK(UdmaCtlAfter(true, 4, 2) == 0xC5 && UdmaCtlAfter(false, 4, 5) == 0xC0 && UdmaCtlAfter(false, 4, 2) == 0xC0, "a refused change: the controller at UDMA 2 at most");
    CHECK(UdmaCtlAfter(false, 4, 0) == 0xC2 && UdmaCtlAfter(false, 4, 1) == 0xC1 && UdmaCtlAfter(false, 0, 0) == 0xC2, "a drive that stays at UDMA 0 or 1 keeps its slower controller byte");
    for (u8 prev = 0; prev < 8; prev++) CHECK(UdmaCtlMode(UdmaCtlAfter(false, 5, prev)) <= (prev < 2 ? prev : 2), "never faster than the previous mode or UDMA 2");
}

// The drive, the controller and the driver's bookkeeping (UdmaMode, UdmaAsk), driven by the very UdmaChangeMode, UdmaAskAtStart and UdmaAskAfterReset the driver runs.
struct Machine {
    // the world
    u8 driveMode;      // the mode the drive really is in
    u8 ctl;            // the controller's byte for the hard disk (0 = never set)
    bool accept;       // the drive accepts SET FEATURES
    u16 id88;          // IDENTIFY word 88
    u8 defaultMode;    // the drive's mode after a reset
    // the driver
    u8 udmaMode, udmaAsk, icrc, tries, fails, sent;
    u8 SavedCtlAfterBoot;
    bool Listed(u8 m) { return UdmaCountAllowed(0x40 | m, id88); }
    bool Send(u8 m) { sent++; if (!accept) return false; driveMode = m; return true; }
    void Accepted(u8 m) { udmaMode = m; }
    void Refused() { fails += fails < 255; }
    u8 Current() { return udmaMode; }
    bool stick = true; // the controller keeps what is written to it (false: the write does not take, the byte keeps its old value)
    u8 mismatches;
    bool alt6 = false; // the PC's UdmaFallback switch
    bool Alt6() { return alt6; }
    bool SetController(u8 b) { if (stick) ctl = b; return ctl == b; }
    void Mismatch() { mismatches++; }
    // ApplyUdma, as in hard_disk.cpp: the ask stays until the drive accepted it, three tries at most
    bool Apply() {
        if (udmaAsk < 1 || udmaAsk > 7) { udmaAsk = 0; return false; }
        u8 ask = udmaAsk;
        bool worked = false, s = UdmaChangeMode(*this, (u8)(ask - 1), &worked);
        if (worked || !s || ++tries >= 3) { tries = 0; udmaAsk = 0; }
        return s;
    }
    // the point where the next DMA command is programmed: pending changes are applied first, as DiskStartTransfer does
    void BeforeDma() { for (int i = 0; i < 4 && udmaAsk; i++) Apply(); }
    // events
    void Boot(bool kept, u8 keptMode, u8 driveAtBoot) {
        driveMode = driveAtBoot;
        ctl = UDMA_CTL_SAFE; // InitPci
        udmaMode = kept && keptMode <= UDMA_CTL_TOP ? keptMode : 2;
        udmaAsk = UdmaAskAtStart(kept);
        tries = 0;
    }
    // The disk start-up (hard_disk.cpp DiskStartReset, IdentifyTry): the channel reset puts the drive at its default and the controller at 2; SET FEATURES then sends
    // the drive to UDMA 2 (a drive that refuses leaves the pair as the reset did: drive at its default, controller at 2, mode 2 booked as the code does).
    void StartUp() { driveMode = defaultMode; ctl = UDMA_CTL_SAFE; if (accept) driveMode = 2; else driveMode = defaultMode; udmaMode = 2; udmaAsk = 0; tries = 0; }
    void ChannelReset() { driveMode = defaultMode; udmaAsk = UdmaAskAfterReset(udmaMode); ctl = UDMA_CTL_SAFE; }
    void Ask(u8 mode) { udmaAsk = (u8)(mode + 1); }
    void Crc() { icrc += icrc < 255; if (UdmaStepDown(icrc, udmaMode)) udmaAsk = 3; }
    // the invariants at a DMA start
    void Check(bool allowSlowController, const char *what) {
        u8 cm = UdmaCtlMode(ctl);
        CHECK(cm != 0xFF, "the controller byte is always one of the six");
        CHECK(cm <= driveMode, "never a faster controller than drive");
        if (!allowSlowController) CHECK(cm == driveMode && driveMode == udmaMode, "drive, controller and bookkeeping agree");
        (void)what;
    }
};

static void bothAgree() {
    const u16 words[] = {0x3F, 0x7F, 0x1F, 0x07};
    const u8 modes[] = {0, 1, 2, 3, 4, 5, 6}; // a 7 would be UdmaAsk 8: the driver drops it
    for (u16 w : words) for (int acc = 0; acc < 2; acc++) for (u8 def = 2; def <= 5; def++) {
        // a title or the PC asks for each mode in turn, starting at UDMA 2 (cold boot)
        Machine m = {}; m.id88 = w; m.accept = acc; m.defaultMode = def;
        m.Boot(false, 0, 2);
        m.BeforeDma(); m.Check(false, "cold start");
        for (u8 a : modes) for (u8 b : modes) {
            m.Ask(a); m.BeforeDma();
            bool ok = m.accept || UdmaClampMode(a) == 2;
            (void)ok;
            // a request the drive refuses or does not list leaves the controller no faster than the drive
            m.Check(true, "after a request");
            if (m.accept && m.Listed(UdmaClampMode(a))) m.Check(false, "an accepted request");
            m.Ask(b); m.BeforeDma(); m.Check(true, "second request");
        }
    }
    for (u16 w : words) for (u8 def = 2; def <= 5; def++) {
        // the drive accepting: every mode from every mode, both agree after each
        for (u8 from = 0; from < 7; from++) for (u8 to = 0; to < 7; to++) { // the pokeable modes: UDMA 0 to 6 (UdmaAsk 1 to 7)
            Machine m = {}; m.id88 = 0x7F; m.accept = true; m.defaultMode = def;
            m.Boot(false, 0, 2); m.BeforeDma();
            m.Ask(from); m.BeforeDma(); m.Check(false, "from");
            m.Ask(to); m.BeforeDma(); m.Check(false, "to");
            CHECK(m.driveMode == to && UdmaCtlMode(m.ctl) == to, "drive and controller are at the mode asked for, UDMA 6 included (0xC7)");
            CHECK(to != 6 || m.ctl == 0xC7, "UDMA 6 puts the controller at 0xC7");
            CHECK(!(UdmaClampMode(to) > 6), "no mode above 6 reaches the drive");
        }
        (void)w;
    }
    // quick restart: the drive kept a title's mode (any of 0 to 6), the kernel's bookkeeping kept it too (or 6 from an older kernel): the first command makes both 2
    for (u8 kept = 0; kept <= 6; kept++) for (int acc = 0; acc < 2; acc++) {
        Machine m = {}; m.id88 = 0x7F; m.accept = acc; m.defaultMode = 2;
        m.Boot(true, kept, kept);
        if (kept >= 2) m.Check(true, "right after the restart (the controller is at 2, the drive at its kept mode: no DMA yet)");
        m.BeforeDma();
        if (acc) { m.Check(false, "first command"); CHECK(m.driveMode == 2 && m.ctl == 0xC0, "both at 2"); }
        else CHECK(m.ctl == UdmaCtlByte(m.udmaMode < 2 ? m.udmaMode : 2) && UdmaCtlMode(m.ctl) <= (kept <= 5 ? kept : 2), "a drive that refuses leaves the controller at 2 at most, at UDMA 0 or 1 when the drive is");
    }
    // a restart where the drive was reset to a default of 2..5 and the kernel still believes the kept mode
    for (u8 kept = 0; kept <= 6; kept++) for (u8 def = 2; def <= 5; def++) {
        Machine m = {}; m.id88 = 0x7F; m.accept = true; m.defaultMode = def;
        m.Boot(true, kept, def);
        m.BeforeDma(); m.Check(false, "restart with a reset drive");
    }
    // #790 (probe 15 did not start after probe 14): the statistics block grew, so the old block's Size (0x334) was not the new one's. The kept state was thrown away,
    // the drive stayed in the mode the last title left it in and the controller was at 2. Two steps: an older block is taken (Size from the end of UdmaMode to now),
    // and (probe 15c) every start resets the channel and sends SET FEATURES and IDENTIFY, so no kept state is needed to get the drive to UDMA 2.
    const unsigned now = 0x3C8; // sizeof(H720_DISK_STATS), asserted in disk_stats.h
    CHECK(UDMA_STATS_KEPT_END == 0x161, "the kept fields end after UdmaMode (0x160)");
    CHECK(UdmaStatsKept(true, 0x334, UDMA_STATS_KEPT_END, now, 1) && UdmaStatsKept(true, now, UDMA_STATS_KEPT_END, now, 1), "an older, smaller block is kept, and the current one");
    CHECK(!UdmaStatsKept(false, 0x334, UDMA_STATS_KEPT_END, now, 1) && !UdmaStatsKept(true, 0x334, UDMA_STATS_KEPT_END, now, 0) && !UdmaStatsKept(true, 0x100, UDMA_STATS_KEPT_END, now, 1) &&
              !UdmaStatsKept(true, now + 4, UDMA_STATS_KEPT_END, now, 1), "no magic, no IDENTIFY words, a block too small or larger than ours: not kept");
    // The old rule (probe 15: kept only when Size == the new size; a quick restart with nothing kept sends nothing) against the drive left in each mode: it fails
    // exactly where the drive was not at 2 and the block had grown, which is the probe 15 freeze.
    for (u8 mode = 0; mode <= 6; mode++) for (int growth = 0; growth < 2; growth++) {
        Machine m = {}; m.id88 = 0x7F; m.accept = true; m.defaultMode = 2;
        bool kept = (growth ? 0x334u : now) == now; // OldKept: MagicOk && Size == NowSize && IdentifyValid (all true here)
        m.Boot(kept, mode, mode);                   // quick restart: no IDENTIFY, the drive is as the title left it
        m.BeforeDma();
        bool agree = m.driveMode == UdmaCtlMode(m.ctl) && m.driveMode == m.udmaMode;
        CHECK(agree == !(growth && mode != 2), "the old rule disagrees after a grown block unless the drive was at 2");
    }
    // The new start (disk start-up of probe 15c): the channel reset puts the drive at its default and the controller at 2, SET FEATURES puts the drive at 2 and clears
    // the ask. Whatever the kept state was (the block taken, dropped, or a cold start), the first command finds drive, controller and bookkeeping at 2.
    for (u8 mode = 0; mode <= 6; mode++) for (int growth = 0; growth < 2; growth++) for (int quick = 0; quick < 2; quick++) for (u8 def = 2; def <= 5; def++) {
        Machine m = {}; m.id88 = 0x7F; m.accept = true; m.defaultMode = def;
        bool kept = quick && UdmaStatsKept(true, growth ? 0x334 : now, UDMA_STATS_KEPT_END, now, 1);
        m.Boot(kept, mode, mode);
        m.StartUp();
        m.BeforeDma(); m.Check(false, "the first command after the start-up");
        CHECK(m.driveMode == 2 && m.ctl == 0xC0 && m.udmaMode == 2 && m.udmaAsk == 0, "drive, controller and bookkeeping at 2, nothing asked");
    }
    // The start-up's idle test: not busy and no data request. The old test (not busy and ready) also held with a data request, a command half done.
    for (unsigned st = 0; st < 256; st++) CHECK(IdeStartIdle((unsigned char)st) == !(st & 0x88), "idle = not BSY and not DRQ");
    CHECK(!IdeStartIdle(0x58) && !IdeStartIdle(0x48) && !IdeStartIdle(0xD0) && IdeStartIdle(0x50) && IdeStartIdle(0x40) && IdeStartIdle(0x00), "a data request or busy is not idle");
    CHECK(((0x48 & 0x80) == 0 && (0x48 & 0x40)) && !IdeStartReady(0x48, false) && !IdeStartReady(0x48, true), "DRDY with DRQ set (half-done DMA command) passed the old wait, fails the new one");
    CHECK(IdeStartReady(0x50, false) && !IdeStartReady(0x10, false) && IdeStartReady(0x10, true) && !IdeStartReady(0x90, true), "ready, or idle without DRDY after the grace time; never busy");
    CHECK(UdmaStartRetry(0) && UdmaStartRetry(1) && UdmaStartRetry(2) && !UdmaStartRetry(3) && UDMA_START_TRIES == 3, "three attempts, the third failing is final");
    // channel reset in the middle of a run at each mode: until the mode is asked again the controller is at 2; after it both agree again
    for (u8 mode = 0; mode <= 6; mode++) for (u8 def = 2; def <= 5; def++) for (int acc = 0; acc < 2; acc++) {
        Machine m = {}; m.id88 = 0x7F; m.accept = true; m.defaultMode = def;
        m.Boot(false, 0, 2); m.BeforeDma(); m.Ask(mode); m.BeforeDma(); m.Check(false, "before the reset");
        m.ChannelReset();
        m.Check(true, "right after the reset");
        CHECK(m.ctl == UDMA_CTL_SAFE, "the controller is at 2 until the mode is sent again");
        m.accept = acc;
        m.BeforeDma();
        if (acc) m.Check(false, "after the reset, the mode asked for again");
        else CHECK(m.ctl == UdmaCtlByte(mode < 2 ? mode : 2) && UdmaCtlMode(m.ctl) <= m.driveMode, "a drive that refuses after the reset: the controller stays at 2 or below");
    }
    // interface CRC errors: the second steps both down to 2
    for (u8 mode = 3; mode <= 6; mode++) {
        Machine m = {}; m.id88 = 0x7F; m.accept = true; m.defaultMode = 2;
        m.Boot(false, 0, 2); m.BeforeDma(); m.Ask(mode); m.BeforeDma(); m.Check(false, "raised");
        m.Crc(); m.BeforeDma(); m.Check(false, "first error: no change");
        CHECK(m.driveMode == mode, "the first error keeps the mode");
        m.Crc(); m.BeforeDma(); m.Check(false, "second error");
        CHECK(m.driveMode == 2 && m.ctl == 0xC0 && m.udmaMode == 2, "the second error steps both down to UDMA 2");
    }
    // three tries at most, then the request is dropped; the controller never ends faster than the drive
    {
        Machine m = {}; m.id88 = 0x7F; m.accept = false; m.defaultMode = 2;
        m.Boot(false, 0, 2); m.BeforeDma();
        m.Ask(5); m.BeforeDma();
        CHECK(m.sent == 3 && m.udmaAsk == 0 && m.fails == 3, "a refused mode is tried three times");
        m.Check(false, "after three refusals everything is still at 2");
    }
    // a refusal while the drive is at UDMA 0 or 1: the controller follows the drive, not UDMA 2
    for (u8 from = 0; from < 2; from++) {
        Machine m = {}; m.id88 = 0x7F; m.accept = true; m.defaultMode = 2;
        m.Boot(false, 0, 2); m.BeforeDma(); m.Ask(from); m.BeforeDma(); m.Check(false, "slow mode");
        m.accept = false; m.Ask(5); m.BeforeDma();
        CHECK(m.driveMode == from && m.ctl == UdmaCtlByte(from) && m.udmaMode == from, "drive and controller stay at the slow mode after a refusal");
    }
    // the write does not stick: counted, controller at UDMA 2 (the byte it still has), the drive sent back to 2, no request left over
    for (u8 to = 3; to <= 6; to++) {
        Machine m = {}; m.id88 = 0x7F; m.accept = true; m.defaultMode = 2;
        m.Boot(false, 0, 2); m.BeforeDma(); m.stick = false; m.Ask(to); m.BeforeDma();
        CHECK(m.mismatches >= 1 && m.ctl == UDMA_CTL_SAFE && m.driveMode == 2 && m.udmaMode == 2, "a controller byte that does not read back puts both at UDMA 2");
        CHECK(m.udmaAsk == 0 || m.tries > 0, "the request is retried or dropped, not left pending forever");
        m.Check(false, "after the mismatch");
    }
    // a mismatch while the drive is at UDMA 2 anyway: no second drive command is needed
    {
        Machine m = {}; m.id88 = 0x7F; m.accept = true; m.defaultMode = 2;
        m.Boot(false, 0, 2); m.BeforeDma(); m.stick = false; m.sent = 0; m.Ask(2); m.BeforeDma();
        CHECK(m.sent == 1 && m.mismatches == 0, "UDMA 2 over UDMA 2: the byte is 0xC0 already and reads back");
    }
    // the fallback switch: UDMA 6 puts the controller at 0xC6 with the drive at 6 (never faster than the drive); other modes unchanged; a step-down still goes to 2
    for (int alt = 0; alt < 2; alt++) {
        Machine m = {}; m.id88 = 0x7F; m.accept = true; m.defaultMode = 2; m.alt6 = alt;
        m.Boot(false, 0, 2); m.BeforeDma(); m.Ask(6); m.BeforeDma();
        CHECK(m.driveMode == 6 && m.udmaMode == 6 && m.ctl == (alt ? 0xC6 : 0xC7), "UDMA 6: controller 0xC7, or 0xC6 with the fallback");
        m.Check(true, "fallback");
        m.Ask(5); m.BeforeDma();
        CHECK(m.driveMode == 5 && m.ctl == 0xC6 && m.udmaMode == 5, "UDMA 5 is 0xC6 either way");
        m.Ask(6); m.alt6 = !alt; m.BeforeDma(); m.Ask(6); m.BeforeDma();
        CHECK(m.ctl == (alt ? 0xC7 : 0xC6), "the switch applies to the next mode change");
        m.Crc(); m.Crc(); m.BeforeDma();
        CHECK(m.driveMode == 2 && m.ctl == 0xC0, "two CRC errors at UDMA 6 step both to 2");
    }
    // the controller byte does not stick at UDMA 6: recovery is the same as for the other modes
    {
        Machine m = {}; m.id88 = 0x7F; m.accept = true; m.defaultMode = 2;
        m.Boot(false, 0, 2); m.BeforeDma(); m.stick = false; m.Ask(6); m.BeforeDma();
        CHECK(m.mismatches >= 1 && m.ctl == 0xC0 && m.driveMode == 2 && m.udmaMode == 2, "UDMA 6: a byte that does not read back puts both at UDMA 2");
    }
    // a mode the drive does not list is never sent and changes nothing
    {
        Machine m = {}; m.id88 = 0x07; m.accept = true; m.defaultMode = 2;
        m.Boot(false, 0, 2); m.BeforeDma();
        m.Ask(5); m.BeforeDma();
        CHECK(m.sent == 0 && m.driveMode == 2 && m.ctl == 0xC0, "an unlisted mode is not sent and the controller stays");
    }
}

extern "C" void Start() {
    choice();
    stepDown();
    table();
    bothAgree();
    outn("failures: ", (u64)failures);
    out(failures ? "FAIL\n" : "PASS\n");
    ExitProcess(failures ? 1 : 0);
}
