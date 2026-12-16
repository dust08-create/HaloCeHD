// The hand-over record's version 3 (spec/oxos_internal/54 §4; H720 probe 2, D-arch-272; #780 level 2, D-arch-277): the version 1 record, the path of the game the
// disk kernel starts by itself as its first title, and the partitions as the host kernel reported them before the jump. Pure checks on plain integers, so the
// kernel (titles/kernel_from_disk.cpp, hardware/ide/host_proof.cpp) and its host test (tests/unit/hand_over_record_sim.cpp) compile the same code, and the
// loader's own code (loader/probe1/stage.c, parts.c) follows the same table. Version 2 (no table) is not understood: a kernel and a loader that do not match
// refuse cleanly, as a record of an unknown version always was.
//
//   0x00-0x3B  the version 1 fields (Magic 'OXKF', Self, Version = 3, Flags, BootFlags, FlashedVersion, ScreenPhysical, ScreenBytes, DisplayMode, DisplayCr25)
//   0x3C       Length: the record's size in bytes, 0x294
//   0x40       PathLength: the game's path in characters, 1 to 255, not counting the NUL
//   0x44       Path: 256 bytes, NUL-terminated, printable ASCII, "\Device\...\default.xbe" (the image; its folder, up to the last backslash, becomes D:)
//   0x144      Terminator of the game part: 'OXKT' (0x544B584F)
//   0x148      Table magic 'OXKP' (0x504B584F)
//   0x14C      Count: 8 (entries for partition numbers 0 to 7; entry 0 is unused and all zero)
//   0x150      8 entries of 40 bytes: Status, Flags, StartLow, StartHigh, LengthLow, LengthHigh, Sum, Reserved (zero), Number, Reserved (zero)
//   0x290      End 'OXKE' (0x454B584F)
// An entry says what the host kernel answered for \Device\Harddisk0\PartitionN opened read only: Status the NTSTATUS of the first call that failed (0: none),
// Flags HOST_PART_*, Start and Length in sectors as the host reported them, Sum the checksum of the partition's first sector (HostSectorSum) when the loader
// read it, Number the partition number the host's answer carried (0: none).
#pragma once

namespace xk::titles {

constexpr unsigned long HAND_OVER_MAGIC = 0x464B584F;                // 'OXKF'
constexpr unsigned long HAND_OVER_V1_BYTES = 0x3C;
constexpr unsigned long HAND_OVER_VERSION = 3;
constexpr unsigned long HAND_OVER_V3_BYTES = 0x294;
// Version 4 (#805) is version 3 plus the host kernel's system time: 0x294 SystemTime low, 0x298 high (KeSystemTime of the host kernel, 100 ns units since 1601,
// read by the loader just before the jump), 0x29C 'OXKD'. Length 0x2A0. Everything below 0x294 is as in version 3; version 3 is still taken (no time).
constexpr unsigned long HAND_OVER_VERSION_4 = 4;
constexpr unsigned long HAND_OVER_V4_BYTES = 0x2A0;
constexpr unsigned long HAND_OVER_TIME_AT = 0x294, HAND_OVER_TIME_END_AT = 0x29C;
constexpr unsigned long HAND_OVER_TIME_END_MAGIC = 0x444B584F;       // 'OXKD'
// Version 5 (#817, #806 S2) is version 4 plus the SHA-256 of the kernel image the loader copied (the bytes of the running kernel), 0x2A0 to 0x2BF, and the end
// mark 0x2C0 'OXKI'. Length 0x2C4. Everything below 0x2A0 is as in version 4 (the time and its 'OXKD' mark too); version 4 is still taken (no id).
constexpr unsigned long HAND_OVER_VERSION_5 = 5;
constexpr unsigned long HAND_OVER_V5_BYTES = 0x2C4;
constexpr unsigned long HAND_OVER_SHA_AT = 0x2A0, HAND_OVER_SHA_BYTES = 32, HAND_OVER_SHA_END_AT = 0x2C0;
constexpr unsigned long HAND_OVER_SHA_END_MAGIC = 0x494B584F;        // 'OXKI'
constexpr unsigned long HAND_OVER_TERMINATOR = 0x544B584F;           // 'OXKT'
constexpr unsigned long HAND_OVER_PATH_BYTES = 256;
constexpr unsigned long HAND_OVER_TERMINATOR_AT = 0x144;
constexpr unsigned long HAND_OVER_PARTS_MAGIC = 0x504B584F;          // 'OXKP'
constexpr unsigned long HAND_OVER_END_MAGIC = 0x454B584F;            // 'OXKE'
constexpr unsigned long HAND_OVER_PARTS_AT = 0x148, HAND_OVER_PART_TABLE = 0x150, HAND_OVER_END_AT = 0x290;
constexpr unsigned long HAND_OVER_PART_COUNT = 8, HAND_OVER_PART_WORDS = 10;
constexpr unsigned long HAND_OVER_ADDRESS_MIN = 0x00100000, HAND_OVER_ADDRESS_END = 0x04000000; // where the record may lie (1 to 64 MB)

// Whether a record of Bytes bytes at the physical Address is inside the range the kernel reads (4-aligned).
static inline bool HandOverAddressOk(unsigned long Address, unsigned long Bytes) {
    return Address >= HAND_OVER_ADDRESS_MIN && Address <= HAND_OVER_ADDRESS_END - Bytes && !(Address & 3);
}

// Whether a record of this version is taken: 1 (the flashed kernel's), 3 and 4; 2 is not.
static inline bool HandOverVersionKnown(unsigned long Version) {
    return Version == 1 || Version == HAND_OVER_VERSION || Version == HAND_OVER_VERSION_4 || Version == HAND_OVER_VERSION_5;
}

// The length a record of this version has when it carries the game and the table (0 for the versions that do not).
static inline unsigned long HandOverRecordBytes(unsigned long Version) {
    return Version == HAND_OVER_VERSION ? HAND_OVER_V3_BYTES : Version == HAND_OVER_VERSION_4 ? HAND_OVER_V4_BYTES : Version == HAND_OVER_VERSION_5 ? HAND_OVER_V5_BYTES : 0;
}

// The host kernel's system time of a version 4 record (Words: the record as 32-bit words, whose Magic, Self and Version the caller has checked). False when
// the version is not 4, or the length or the end mark is wrong; *Time is then 0. A time that is no plausible date is the kernel's to judge (core/system_time.h).
static inline bool HandOverSystemTime(const volatile unsigned long *Words, unsigned long long *Time) {
    *Time = 0;
    if ((Words[2] != HAND_OVER_VERSION_4 && Words[2] != HAND_OVER_VERSION_5) || Words[0x3C / 4] != HandOverRecordBytes(Words[2]) ||
        Words[HAND_OVER_TIME_END_AT / 4] != HAND_OVER_TIME_END_MAGIC)
        return false;
    *Time = (unsigned long long)Words[HAND_OVER_TIME_AT / 4 + 1] << 32 | Words[HAND_OVER_TIME_AT / 4];
    return true;
}

// The kernel id of a version 5 record (Words: as above): copies the 32 bytes of the SHA-256 to Out and returns true. False, with Out zeroed, when the version
// is not 5, the length or an end mark is wrong, or the SHA is all zero (a loader that had none to give).
static inline bool HandOverKernelSha(const volatile unsigned long *Words, unsigned char *Out) {
    for (unsigned long i = 0; i < HAND_OVER_SHA_BYTES; i++)
        Out[i] = 0;
    if (Words[2] != HAND_OVER_VERSION_5 || Words[0x3C / 4] != HAND_OVER_V5_BYTES || Words[HAND_OVER_TIME_END_AT / 4] != HAND_OVER_TIME_END_MAGIC ||
        Words[HAND_OVER_SHA_END_AT / 4] != HAND_OVER_SHA_END_MAGIC)
        return false;
    unsigned long any = 0;
    auto sha = (const volatile unsigned char *)Words + HAND_OVER_SHA_AT;
    for (unsigned long i = 0; i < HAND_OVER_SHA_BYTES; i++) {
        Out[i] = sha[i];
        any |= sha[i];
    }
    if (!any)
        return false;
    return true;
}

// Export 447 (oxos_kernel_id, data, #817): what the mod and a loader read to learn whether this kernel is the build they carry. Magic and Size are always
// set (a cold start writes them), so a reader that finds the export checks both; Flags bit 0 says Sha is the SHA-256 the loader named in its version 5 record
// (the bytes it copied), and it stays 0 on a flashed kernel, a record of an older version, or a record with no SHA. XK_PERSIST: kept across quick reboots.
constexpr unsigned long KERNEL_ID_MAGIC = 0x494B584F;  // 'OXKI'
constexpr unsigned long KERNEL_ID_VERSION = 1;
constexpr unsigned long KERNEL_ID_HAS_SHA = 1;
struct KERNEL_ID {
    unsigned long Magic;    // KERNEL_ID_MAGIC
    unsigned long Size;     // sizeof(KERNEL_ID): 48
    unsigned long Version;  // KERNEL_ID_VERSION
    unsigned long Flags;    // KERNEL_ID_HAS_SHA
    unsigned char Sha[32];  // the SHA-256 of the kernel image the loader copied; zero when Flags is 0
};

// The game path of a version 3 record (Words: the record as 32-bit words, whose Magic, Self and Version the caller has checked). Copies it to Out
// (HAND_OVER_PATH_BYTES bytes) and returns its length; 0, with Out[0] = 0, when the record's length, path length, text or terminator is wrong.
static inline unsigned long HandOverGamePath(const volatile unsigned long *Words, char *Out) {
    Out[0] = 0;
    if (!HandOverRecordBytes(Words[2]) || Words[0x3C / 4] != HandOverRecordBytes(Words[2]) || Words[HAND_OVER_TERMINATOR_AT / 4] != HAND_OVER_TERMINATOR)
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
    unsigned long slash = 0, semi = 0, semis = 0;
    for (unsigned long i = 0; i < length; i++) {
        if (Out[i] == '\\')
            slash = i;
        if (Out[i] == ';') {
            semi = i;
            semis++;
        }
    }
    if (semis) {
        // The launch's own form "root;rest" (the launch data page, #893): root is D:, rest the image under it. One ';', a root that is more than the device
        // prefix and does not end in a backslash, a rest that is not empty, does not start with a backslash and ends in a file name.
        if (semis > 1 || semi <= sizeof(device) - 1 || Out[semi - 1] == '\\' || semi + 1 >= length || Out[semi + 1] == '\\' || Out[length - 1] == '\\') {
            Out[0] = 0;
            return 0;
        }
        return length;
    }
    if (slash + 1 >= length) {
        Out[0] = 0;
        return 0;
    }
    return length;
}

// The length of the folder of a path HandOverGamePath accepted: that is D: when the game starts. "root;rest" (the launch's form) is turned into the plain
// path in place, root\rest, and its folder is root; any other path's folder is up to its last backslash.
static inline unsigned long HandOverGameFolder(char *Path) {
    unsigned long folder = 0;
    for (unsigned long i = 0; Path[i]; i++) {
        if (Path[i] == ';') {
            Path[i] = '\\';
            return i;
        }
        if (Path[i] == '\\')
            folder = i;
    }
    return folder;
}

// ---- The partitions the host kernel reported (#780, D-arch-277)

constexpr unsigned long HOST_PART_LENGTH = 1; // Flags: the host reported a length
constexpr unsigned long HOST_PART_START = 2;  // the host reported a start (a host that gives only a length leaves it out)
constexpr unsigned long HOST_PART_SUM = 4;    // the loader read the partition's first sector and sent its checksum
constexpr unsigned long HOST_PART_OPENED = 8; // the partition opened and the host answered the information request
constexpr unsigned long HOST_PART_KNOWN = 0xF;

// One entry, kept in the compact form the kernel holds until its own layout is known (the 64-bit values were checked to fit 48-bit LBA).
struct HOST_ENTRY {
    unsigned long long Start, Length; // sectors
    unsigned long Sum;                // the checksum
    unsigned char Flags;              // HOST_KEPT_*
    unsigned long Status;             // the loader's status word for this partition, as sent (#908: peekable, not used for the proof)
    unsigned char RawFlags;           // the loader's flags word, as sent (HOST_PART_*)
};
constexpr unsigned long long HOST_LBA48_LIMIT = 1ULL << 48; // 48-bit LBA exclusive upper bound (sectors 0 .. 0xFFFFFFFFFFFF)
constexpr unsigned char HOST_KEPT_OK = 1;     // opened, status 0, the number it carries is this slot's (or none)
constexpr unsigned char HOST_KEPT_LENGTH = 2; // a length was reported (not 0)
constexpr unsigned char HOST_KEPT_START = 4;  // a start was reported
constexpr unsigned char HOST_KEPT_SUM = 8;    // a checksum was sent
constexpr unsigned char HOST_KEPT_BIG = 16;   // a start or length does not fit 48-bit LBA (>= 1ULL << 48), or start plus length exceeds it
constexpr unsigned char HOST_KEPT_NUMBER = 32; // the host's answer carried another partition number

// Why a partition is or is not proven (HOST_PROOF_*): the PC reads one byte per partition.
constexpr unsigned char HOST_PROOF_NOT_RUN = 0;   // the comparison has not run for it
constexpr unsigned char HOST_PROOF_PLACE = 1;     // proven: the host's start and length are ours
constexpr unsigned char HOST_PROOF_SUM = 2;       // unused now (was: proven by length and first-sector checksum)
constexpr unsigned char HOST_PROOF_NO_TABLE = 3;  // no record, a record without a table, or a cold start that left nothing: nothing to compare
constexpr unsigned char HOST_PROOF_MISSING = 4;   // the host has no such partition (it did not open, or answered with an error)
constexpr unsigned char HOST_PROOF_NO_LENGTH = 5; // the host answered but reported no length
constexpr unsigned char HOST_PROOF_LENGTH = 6;    // the lengths differ
constexpr unsigned char HOST_PROOF_START = 7;     // the starts differ
constexpr unsigned char HOST_PROOF_NOT_OURS = 8;  // our layout has no such partition, or it is not the FATX layout the guard knows
constexpr unsigned char HOST_PROOF_NO_SUM = 9;    // the host gave a length and no start: not proven
constexpr unsigned char HOST_PROOF_BIG = 10;      // a value exceeds 48-bit LBA (>= 1ULL << 48), or start plus length exceeds it
constexpr unsigned char HOST_PROOF_NUMBER = 11;   // the host's answer carried another partition number
constexpr unsigned char HOST_PROOF_BAD_TABLE = 12; // the table in the record is malformed: nothing is taken from it
constexpr unsigned char HOST_PROOF_UNREAD = 13;   // unused now
constexpr unsigned char HOST_PROOF_SUM_DIFFERS = 14; // unused now
constexpr unsigned char HOST_PROOF_SKIPPED = 15;  // the boot-only code was already gone when the layout was read: nothing was compared

// The table of a version 3 record (Words: the record as 32-bit words, whose Magic, Self and Version the caller has checked) into Out[HAND_OVER_PART_COUNT].
// False, with every entry zero, when the length, the magics, the count, a flag no one defined, a reserved word, or entry 0 is wrong.
static inline bool HandOverParts(const volatile unsigned long *Words, HOST_ENTRY *Out) {
    for (unsigned long i = 0; i < HAND_OVER_PART_COUNT; i++)
        Out[i] = {0, 0, 0, 0, 0, 0};
    if (!HandOverRecordBytes(Words[2]) || Words[0x3C / 4] != HandOverRecordBytes(Words[2]) || Words[HAND_OVER_PARTS_AT / 4] != HAND_OVER_PARTS_MAGIC || Words[HAND_OVER_PARTS_AT / 4 + 1] != HAND_OVER_PART_COUNT ||
        Words[HAND_OVER_END_AT / 4] != HAND_OVER_END_MAGIC)
        return false;
    HOST_ENTRY e[HAND_OVER_PART_COUNT];
    for (unsigned long n = 0; n < HAND_OVER_PART_COUNT; n++) {
        const volatile unsigned long *w = Words + HAND_OVER_PART_TABLE / 4 + n * HAND_OVER_PART_WORDS;
        unsigned long status = w[0], flags = w[1], startLow = w[2], startHigh = w[3], lengthLow = w[4], lengthHigh = w[5], sum = w[6], number = w[8];
        if ((flags & ~HOST_PART_KNOWN) || w[7] || w[9] || number > 0xFF)
            return false;
        if (!n) {
            if (status || flags || startLow || startHigh || lengthLow || lengthHigh || sum || number)
                return false;
            continue;
        }
        e[n] = {0, 0, 0, 0, 0, 0};
        unsigned char kept = 0;
        if ((flags & HOST_PART_OPENED) && !status)
            kept |= HOST_KEPT_OK;
        if (number && number != n)
            kept |= HOST_KEPT_NUMBER;
        unsigned long long start = (unsigned long long)startHigh << 32 | startLow, length = (unsigned long long)lengthHigh << 32 | lengthLow;
        if ((flags & HOST_PART_LENGTH) && length) {
            kept |= HOST_KEPT_LENGTH;
            e[n].Length = length;
        }
        if (flags & HOST_PART_START) {
            kept |= HOST_KEPT_START;
            e[n].Start = start;
        }
        if (((flags & HOST_PART_LENGTH) && length >= HOST_LBA48_LIMIT) || ((flags & HOST_PART_START) && start >= HOST_LBA48_LIMIT) ||
            ((flags & HOST_PART_LENGTH) && (flags & HOST_PART_START) && length && length > HOST_LBA48_LIMIT - start))
            kept |= HOST_KEPT_BIG;
        if (flags & HOST_PART_SUM) {
            kept |= HOST_KEPT_SUM;
            e[n].Sum = sum;
        }
        e[n].Flags = kept;
        e[n].Status = status;
        e[n].RawFlags = (unsigned char)flags;
    }
    e[0] = {0, 0, 0, 0, 0, 0};
    for (unsigned long i = 0; i < HAND_OVER_PART_COUNT; i++)
        Out[i] = e[i];
    return true;
}

// What this kernel knows of one partition itself.
struct HOST_OURS {
    bool Layout;                  // the layout is the FATX one the write guard knows: not exFAT, not foreign, not formatted since boot
    unsigned long long Start, Length; // sectors; Length 0 = no such partition
};

// Why partition Slot is or is not proven. Only HOST_PROOF_PLACE proves it (the host's start and length are ours); every other answer leaves it read-only. A
// host that gives a length and no start is not proven: the length-plus-checksum proof is gone (the host kernel reports every start).
static inline unsigned char HostProofReason(const HOST_ENTRY &Host, const HOST_OURS &Ours) {
    if (!(Host.Flags & HOST_KEPT_OK))
        return HOST_PROOF_MISSING;
    if (Host.Flags & HOST_KEPT_NUMBER)
        return HOST_PROOF_NUMBER;
    if (!(Host.Flags & HOST_KEPT_LENGTH))
        return HOST_PROOF_NO_LENGTH;
    if ((Host.Flags & HOST_KEPT_BIG) || Ours.Start >= HOST_LBA48_LIMIT || Ours.Length >= HOST_LBA48_LIMIT ||
        (Ours.Length && Ours.Length > HOST_LBA48_LIMIT - Ours.Start))
        return HOST_PROOF_BIG;
    if (!Ours.Layout || !Ours.Length)
        return HOST_PROOF_NOT_OURS;
    if (Host.Length != Ours.Length)
        return HOST_PROOF_LENGTH;
    if (Host.Flags & HOST_KEPT_START)
        return Host.Start == Ours.Start ? HOST_PROOF_PLACE : HOST_PROOF_START;
    return HOST_PROOF_NO_SUM;
}

} // namespace xk::titles
