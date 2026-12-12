// H720 probe 1b: how HDDFSTransfer cuts one run of a read (physically consecutive clusters, at most the rest of the request) into pieces. Pure arithmetic, so
// the host test (tests/unit/test_hddfs_split.cpp) runs the very same function.
#pragma once

typedef unsigned long HDDFS_ULONG;

enum HDDFS_PIECE {
    HDDFS_PIECE_CACHE,  // through the 4 KB block cache (the caller caps the length at the end of the block)
    HDDFS_PIECE_WHOLE,  // the whole run straight to the caller's buffer (sector-aligned start and length: the old rule)
    HDDFS_PIECE_HEAD,   // the bytes up to the next sector boundary, through the cache; the whole sectors after them go to the disk in one command
    HDDFS_PIECE_MIDDLE, // the whole sectors of the run, one command (straight to the buffer, or through a bounce buffer); the tail is a later piece
};

struct HDDFS_PLAN {
    HDDFS_PIECE Kind;
    HDDFS_ULONG Length; // bytes of this piece (CACHE: the run, to be capped by the caller)
};

// disk: the run's disk offset (low 32 bits are enough), run: its length, mask: sector size - 1, block: the cache block size (a multiple of the sector size),
// bufDma: the caller's buffer may take a DMA transfer as it is (4-aligned, not a random-access file), write: a write, split: the switch.
// Reads only: a run that starts inside a sector first takes the bytes up to the boundary through the cache, then at least `block` bytes of whole sectors.
static inline HDDFS_PLAN HDDFSPlanRun(HDDFS_ULONG disk, HDDFS_ULONG run, HDDFS_ULONG mask, HDDFS_ULONG block, bool bufDma, bool write, bool split) {
    if (bufDma && !(disk & mask) && !(run & mask))
        return {HDDFS_PIECE_WHOLE, run};
    if (write || !split)
        return {HDDFS_PIECE_CACHE, run};
    if (disk & mask) {
        HDDFS_ULONG head = (mask + 1) - (disk & mask);
        if (run >= head && run - head >= block)
            return {HDDFS_PIECE_HEAD, head};
        return {HDDFS_PIECE_CACHE, run};
    }
    HDDFS_ULONG whole = run & ~mask;
    if (whole >= block)
        return {HDDFS_PIECE_MIDDLE, whole};
    return {HDDFS_PIECE_CACHE, run};
}
