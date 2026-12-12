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
