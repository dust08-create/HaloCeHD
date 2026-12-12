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

// The rest of HDDFSTransfer's loop body, from the plan to the pieces: the kernel (dispatch.cpp) and its host test (tests/unit/hddfs_split_sim.cpp) both compile
// this one function, so the test cannot drift from the loop it checks. Env supplies what differs:
//   typedef Status; static constexpr HDDFS_ULONG BLOCK (cache block), BOUNCE_SIZE;  bool SplitOn();  unsigned char *GetBounce() (null: none);
//   bool Ok(Status);  Status Direct(bool write, long long disk, unsigned char *buffer, HDDFS_ULONG bytes, bool split) (straight to the caller's buffer);
//   Status Bounced(long long disk, unsigned char *bounce, HDDFS_ULONG bytes) (whole sectors into the bounce buffer);
//   Status Cache(bool write, long long disk, unsigned char *buffer, HDDFS_ULONG bytes, bool head, bool tail) (bytes inside one cache block, at most to its end).
// disk/run: the run (physically consecutive clusters, at most the rest of the request). Sets Used to the bytes handled; afterMiddle carries from piece to piece.
template <class Env>
static inline typename Env::Status HDDFSExecuteRun(Env &E, long long disk, HDDFS_ULONG run, unsigned char *buffer, bool throughCache, bool write,
                                                   HDDFS_ULONG mask, bool &afterMiddle, HDDFS_ULONG &Used) {
    bool bufDma = !throughCache && !((HDDFS_ULONG)(__UINTPTR_TYPE__)buffer & 3);
    HDDFS_PLAN plan = HDDFSPlanRun((HDDFS_ULONG)disk, run, mask, Env::BLOCK, bufDma, write, E.SplitOn());
    unsigned char *bounce = nullptr;
    if (plan.Kind == HDDFS_PIECE_MIDDLE && !bufDma) {
        bounce = E.GetBounce();
        if (!bounce)
            plan = {HDDFS_PIECE_CACHE, run};
    }
    typename Env::Status status;
    if (plan.Kind == HDDFS_PIECE_WHOLE || (plan.Kind == HDDFS_PIECE_MIDDLE && bufDma)) {
        run = plan.Length;
        status = E.Direct(write, disk, buffer, run, plan.Kind == HDDFS_PIECE_MIDDLE);
    } else if (plan.Kind == HDDFS_PIECE_MIDDLE) {
        // Whole sectors into the bounce buffer in one command, then copied out by the processor.
        run = plan.Length < Env::BOUNCE_SIZE ? plan.Length : Env::BOUNCE_SIZE;
        status = E.Bounced(disk, bounce, run);
        if (E.Ok(status))
            __builtin_memcpy(buffer, bounce, run);
    } else {
        // Partial sectors go through the block cache, up to the end of the block.
        bool head = plan.Kind == HDDFS_PIECE_HEAD;
        if (head)
            run = plan.Length;
        HDDFS_ULONG room = Env::BLOCK - (HDDFS_ULONG)(disk & (Env::BLOCK - 1));
        run = run < room ? run : room;
        status = E.Cache(write, disk, buffer, run, head, !head && afterMiddle);
    }
    if (E.Ok(status)) {
        afterMiddle = plan.Kind == HDDFS_PIECE_MIDDLE;
        Used = run;
    }
    return status;
}
