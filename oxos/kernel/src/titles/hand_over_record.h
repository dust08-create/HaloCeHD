// The hand-over record's version 2 (spec/oxos_internal/54 §4; H720 probe 2, D-arch-272): the version 1 record plus the path of the game the disk kernel starts
// by itself as its first title. Pure checks on plain integers, so the kernel (titles/kernel_from_disk.cpp) and its host test
// (tests/unit/hand_over_record_sim.cpp) compile the same code, and the loader's own checks (loader/probe1/stage.c) follow the same table:
//
//   0x00-0x3B  the version 1 fields (Magic 'OXKF', Self, Version = 2, Flags, BootFlags, FlashedVersion, ScreenPhysical, ScreenBytes, DisplayMode, DisplayCr25)
//   0x3C       Length: the record's size in bytes, 0x148
//   0x40       PathLength: the game's path in characters, 1 to 255, not counting the NUL
//   0x44       Path: 256 bytes, NUL-terminated, printable ASCII, "\Device\...\default.xbe" (the image; its folder, up to the last backslash, becomes D:)
//   0x144      Terminator: 'OXKT' (0x544B584F)
#pragma once

namespace xk::titles {

constexpr unsigned long HAND_OVER_MAGIC = 0x464B584F;                // 'OXKF'
constexpr unsigned long HAND_OVER_V1_BYTES = 0x3C;
constexpr unsigned long HAND_OVER_VERSION_GAME = 2;
constexpr unsigned long HAND_OVER_V2_BYTES = 0x148;
constexpr unsigned long HAND_OVER_TERMINATOR = 0x544B584F;           // 'OXKT'
constexpr unsigned long HAND_OVER_PATH_BYTES = 256;
constexpr unsigned long HAND_OVER_ADDRESS_MIN = 0x00100000, HAND_OVER_ADDRESS_END = 0x04000000; // where the record may lie (1 to 64 MB)

// Whether a record of Bytes bytes at the physical Address is inside the range the kernel reads (4-aligned).
static inline bool HandOverAddressOk(unsigned long Address, unsigned long Bytes) {
    return Address >= HAND_OVER_ADDRESS_MIN && Address <= HAND_OVER_ADDRESS_END - Bytes && !(Address & 3);
}

// The game path of a version 2 record (Words: the record as 32-bit words, whose Magic, Self and Version the caller has checked). Copies it to Out
// (HAND_OVER_PATH_BYTES bytes) and returns its length; 0, with Out[0] = 0, when the record's length, path length, text or terminator is wrong.
static inline unsigned long HandOverGamePath(const volatile unsigned long *Words, char *Out) {
    Out[0] = 0;
    if (Words[0x3C / 4] != HAND_OVER_V2_BYTES || Words[HAND_OVER_V2_BYTES / 4 - 1] != HAND_OVER_TERMINATOR)
        return 0;
    unsigned long length = Words[0x40 / 4];
    if (length < 1 || length >= HAND_OVER_PATH_BYTES)
        return 0;
    auto path = (const volatile unsigned char *)Words + 0x44;
    for (unsigned long i = 0; i < HAND_OVER_PATH_BYTES; i++) {
        unsigned char c = path[i];
        if (i == length) {
            if (c != 0) {
                Out[0] = 0;
                return 0;
            }
            break;
        }
        if (c < 0x20 || c > 0x7E) { // a NUL before its length, or a character that is no part of a path
            Out[0] = 0;
            return 0;
        }
        Out[i] = (char)c;
    }
    Out[length] = 0;
    // An absolute device path with a file name: "\Device\" first, a backslash before the name, no trailing backslash.
    static const char device[] = "\\Device\\";
    for (unsigned long i = 0; i < sizeof(device) - 1; i++) {
        if (i >= length || Out[i] != device[i]) {
            Out[0] = 0;
            return 0;
        }
    }
    unsigned long slash = 0;
    for (unsigned long i = 0; i < length; i++) {
        if (Out[i] == '\\')
            slash = i;
    }
    if (slash + 1 >= length) {
        Out[0] = 0;
        return 0;
    }
    return length;
}

} // namespace xk::titles
