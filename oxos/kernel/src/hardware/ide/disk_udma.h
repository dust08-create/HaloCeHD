// The drive's UDMA mode on request (H720 #786, D-arch-271). Pure checks on plain integers, so the disk driver (hard_disk.cpp) and its host test
// (tests/unit/disk_udma_sim.cpp) compile the same code. The kernel starts every title at UDMA 2 and never raises the mode by itself: a running title asks for
// UDMA 0 to 6 (SET FEATURES 0xEF, feature 0x03, count 0x40 + N through the IDE pass-through request), and the driver sends it only if the drive lists it.
#pragma once

#ifndef H720_UDMA
#define H720_UDMA H720_PROBE1 // on in the probe kernel; -DH720_UDMA=0 leaves the request out
#endif

// Whether SET FEATURES transfer mode with this sector count is a UDMA mode the title may ask for (0 to 6) and the drive lists: IDENTIFY word 88, bit N of the
// low byte = UDMA mode N supported.
static inline bool UdmaCountAllowed(unsigned char Count, unsigned short Id88) {
    unsigned char mode = (unsigned char)(Count - 0x40);
    return Count >= 0x40 && Count <= 0x46 && ((Id88 >> mode) & 1);
}

// After an interface CRC error (error register bit 7) in a start: the second one, and every one after it, steps down to UDMA 2 (the transfer itself is tried
// again by the driver's retry) unless the drive is at UDMA 2 already.
static inline bool UdmaStepDown(unsigned char IcrcCount, unsigned char Mode) {
    return IcrcCount >= 2 && Mode > 2;
}

// --- The controller's side of the mode (#790)
// The drive's mode alone changes only what the drive does. For a read the drive gives the strobe, for a write the controller does, and its timing is the IDE
// function's PCI configuration byte for that drive. Sources, facts only: the Linux kernel's pata_amd driver (drivers/ata/pata_amd.c, GPL-2.0, read for the
// register layout and the values, no code taken) lists PCI device 10DE:01BC, the MCPX's IDE function (xboxdevwiki.net, PCI page: vendor 10DE, device 01BC), as its "nForce"
// controller with timing registers from 0x50 and UDMA up to mode 5. There the UDMA timing of drive N (channel * 2 + device, the hard disk is the primary master:
// 0) is the byte at 0x60 + (3 - N), so the hard disk's is 0x63 and the DVD drive's (the primary slave) 0x62. The byte is 0xC0 ORed with a code for the cycle:
// UDMA 0 (120 ns) 2, 1 (80 ns) 1, 2 (60 ns) 0, 3 (45 ns) 4, 4 (30 ns) 5, and 5 (20 ns) 6, which that driver sets as a special case. Mode 2 = 0xC0 is what the
// kernel has written to all four bytes since the first boot (chipset.cpp), which fits. UDMA 6 (#790, D-arch-291): Linux's driver gives it to the later nForce2
// function only, but OpenBSD's pciide_nforce_reg.h (also read for facts only) lists the code 7 for mode 6 in the same table, which makes the byte 0xC7. That is
// the value used here for UDMA 6; the Alt6 switch (UdmaFallback in the statistics block) puts 0xC6 (the UDMA 5 timing, with the drive still at UDMA 6) there
// instead, so the two can be compared in one start. The codes of modes 3 to 5 come from the first source; 0 to 2 agree with it in two of its clock cases.
constexpr unsigned char UDMA_CTL_BYTE_PCI = 0x63; // the hard disk's UDMA timing byte in the IDE function's configuration space (bus 0, device 9, function 0)
constexpr unsigned char UDMA_CTL_SAFE = 0xC0;     // UDMA 2: what the kernel sets at every start, and what the controller falls back to when a mode change failed
constexpr unsigned char UDMA_CTL_TOP = 6;         // the fastest mode there is

// The mode the controller can follow: a request above 6 becomes 6 (the callers refuse it before, UdmaChangeMode).
static inline unsigned char UdmaClampMode(unsigned char Mode) {
    return Mode > UDMA_CTL_TOP ? UDMA_CTL_TOP : Mode;
}

// The byte for a drive mode 0 to 6 (0 for anything else: no value known). Alt6: UDMA 6 takes 0xC6 instead of 0xC7.
static inline unsigned char UdmaCtlByte(unsigned char Mode, bool Alt6 = false) {
    static const unsigned char byMode[7] = {0xC2, 0xC1, 0xC0, 0xC4, 0xC5, 0xC6, 0xC7};
    if (Mode == 6 && Alt6)
        return 0xC6;
    return Mode <= UDMA_CTL_TOP ? byMode[Mode] : 0;
}

// The mode a byte stands for (0xFF for a byte that is none of them): the order of speed, so a test can say "never a faster controller than drive". 0xC6 is
// UDMA 5 (with the Alt6 switch it is the controller's value for a UDMA 6 drive, which this ordering reads as one step slower: never faster than the drive).
static inline unsigned char UdmaCtlMode(unsigned char Byte) {
    for (unsigned char m = 0; m <= UDMA_CTL_TOP; m++)
        if (UdmaCtlByte(m) == Byte)
            return m;
    return 0xFF;
}

// What the controller is set to after a mode change was tried: the new mode's byte when the drive accepted it. A drive that refused stays in the mode it was in
// (Previous, the mode in use before the request); the controller then follows the slower of that and UDMA 2, so it is never faster than the drive (a drive at
// UDMA 0 or 1 is not given a controller at 2) and never above the byte every start has run with.
static inline unsigned char UdmaCtlAfter(bool DriveAccepted, unsigned char Mode, unsigned char Previous, bool Alt6 = false) {
    if (DriveAccepted)
        return UdmaCtlByte(Mode, Alt6);
    return Previous < 2 ? UdmaCtlByte(Previous) : UDMA_CTL_SAFE;
}

// The whole change in one place, so the driver and its host test (tests/unit/disk_udma_sim.cpp) run the same steps. The caller is at the channel's IRQL with the
// channel idle (nothing in flight on the bus): the drive is told first, then the controller follows it. Env supplies:
//   bool Listed(unsigned char Mode)      the drive's IDENTIFY data lists the mode (and there is IDENTIFY data)
//   bool Send(unsigned char Mode)        SET FEATURES transfer mode, true when the drive accepted it
//   void Accepted(unsigned char Mode)    the mode in use is now Mode
//   void Refused()                       the drive did not accept it (counted)
//   unsigned char Current()              the mode in use before this change (the drive stays in it when it refuses)
//   bool SetController(unsigned char Byte)  the controller's timing byte, written and read back; false when the read-back is not what was written
//   void Mismatch()                      the read-back differed (counted)
//   bool Alt6()                          UDMA 6 takes the controller byte 0xC6 instead of 0xC7 (the PC's switch)
// True when a command was sent (the caller waits for the drive to be ready again); *Worked says whether drive and controller are both in the mode now. A mode the
// drive refuses leaves it in its previous mode and puts the controller at the slower of that and UDMA 2 (UdmaCtlAfter). A controller byte that does not read
// back as written (the write did not stick) is counted, the controller goes to UDMA 2 and the drive is sent back to UDMA 2 too, so the two still agree.
template <class Env>
static inline bool UdmaChangeMode(Env &E, unsigned char Mode, bool *Worked) {
    if (Worked)
        *Worked = false;
    if (Mode > 6)
        return false;
    Mode = UdmaClampMode(Mode);
    if (!E.Listed(Mode))
        return false;
    unsigned char previous = E.Current();
    bool ok = E.Send(Mode);
    if (ok)
        E.Accepted(Mode);
    else
        E.Refused();
    if (!E.SetController(UdmaCtlAfter(ok, Mode, previous, E.Alt6()))) {
        E.Mismatch();
        ok = false;
        if (!E.SetController(UDMA_CTL_SAFE))
            E.Mismatch();
        if (E.Current() != 2) { // the drive may be faster than the controller we can be sure of
            if (E.Send(2))
                E.Accepted(2);
            else
                E.Refused();
        }
    }
    if (Worked)
        *Worked = ok;
    return true;
}

// The request the first command of a start sends (UdmaAsk, mode + 1 or 0 for none): after a quick restart the drive may be in any mode (a title raised it, an
// older kernel put it at UDMA 6, or the drive was reset and is at its default) and the controller was just set to UDMA 2 by the boot, so mode 2 is sent whatever
// the kept mode was and both are certain from the first command on. A cold start finds the drive at its power-on mode, assumed 2, and sends nothing.
static inline unsigned char UdmaAskAtStart(bool Kept) {
    return Kept ? 3 : 0;
}

// After a channel reset the drive is back at its default mode: the mode in use is asked for again, mode 2 too (UdmaAsk = mode + 1), and until that command has
// run the controller is at UDMA 2.
static inline unsigned char UdmaAskAfterReset(unsigned char Mode) {
    return (unsigned char)(Mode + 1);
}

// #790 (probe 15 did not start after probe 14): the statistics block is only ever added to at the end, so a block a build with a smaller Size left behind is still
// good for everything the kept fields name (MinSize = the end of the last kept field). Taking only a block of exactly the new Size threw the kept state away at
// every build that grew the block: the drive stayed in the mode the last title left it in (UDMA 5 or 6) while the controller was just set to UDMA 2, and the
// first transfers failed.
static inline bool UdmaStatsKept(bool MagicOk, unsigned int Size, unsigned int MinSize, unsigned int NowSize, unsigned char IdentifyValid) {
    return MagicOk && Size >= MinSize && Size <= NowSize && IdentifyValid;
}

// The end of the last field a block of an older build is kept up to (offsetof(UdmaMode) + 1, asserted in hard_disk.cpp); the block's offsets up to here never change.
constexpr unsigned UDMA_STATS_KEPT_END = 0x161;

// #790 (probe 15c, after 15 and 15b froze on a restart from a drive above UDMA 2): every start, quick or through the loader, begins with the same steps, whatever the
// previous kernel left the drive doing: stop the bus master, clear its status, put the controller at UDMA 2, reset the channel (SRST), wait for the drive to be idle,
// then SET FEATURES (PIO 4, UDMA 2) and IDENTIFY. So drive and controller start equal, and nothing of the old state (a half-done DMA command, a data request, a
// mode above 2) is left to meet the first command. A drive is idle when it is not busy and has no data request (DRQ): not-busy and ready alone also holds for a
// command half done with DRQ set.
constexpr unsigned char IDE_ST_BSY = 0x80, IDE_ST_DRDY = 0x40, IDE_ST_DRQ = 0x08;
static inline bool IdeStartIdle(unsigned char Status) {
    return (Status & (IDE_ST_BSY | IDE_ST_DRQ)) == 0;
}
// The start-up wait is over: idle and ready, or (a drive that only sets DRDY once it saw a command, as before) idle and DRDY still missing after the grace time.
static inline bool IdeStartReady(unsigned char Status, bool GraceOver) {
    return IdeStartIdle(Status) && ((Status & IDE_ST_DRDY) || GraceOver);
}
// The attempts at the start-up (reset, SET FEATURES, IDENTIFY): a failed one is counted and tried again after a new reset; only the last failing is fatal.
constexpr unsigned UDMA_START_TRIES = 3;
static inline bool UdmaStartRetry(unsigned Tried) {
    return Tried < UDMA_START_TRIES;
}
