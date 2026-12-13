// Host test of the file system lock's logic as a shared/exclusive lock (kernel/src/filesystems/hddfs/rw_lock.h: the very code volume.cpp runs), H720 #790
// probe 17. Threads are scripts on a simulated clock; the disk is one FIFO channel; a thread that was handed the lock runs again only after a wake delay (the
// convoy: the new owner stands behind a spinning thread). What is checked:
//  * safety, on random scripts of readers and writers: a writer is never in with anybody, readers never exceed MaxShared, nobody is lost (every thread finishes),
//    the queue is served in arrival order (a reader that arrives after a waiting writer is granted after it), the lock ends free;
//  * the point of fix (b): reads that hold the lock shared overlap their disk waits, so the disk stays busy through the wake delays: the same reads under an
//    exclusive lock (MaxShared 1, every call a writer: the lock of probes 1 to 16) take far longer, the shared run is close to the disk's own limit;
//  * a writer among readers still gets in (no starvation) and the readers behind it wait for it.
// Built like the other sims (tools/hosttest/main.go): a Windows console program, no C library.
#include <filesystems/hddfs/rw_lock.h>

typedef unsigned char u8;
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

static u32 rng = 12345;
static u32 rnd() { rng ^= rng << 13; rng ^= rng >> 17; rng ^= rng << 5; return rng; }

constexpr u32 MAXT = 8, MAXOPS = 64;
struct Op { bool Writer; u32 Think; };
// One simulated thread.
struct Th {
    HDDFS_RWWAITER W;
    Op Ops[MAXOPS];
    u32 NOps, Next;
    enum { Thinking, Waiting, Awake, OnDisk, Done } State;
    u32 At;              // thinking: the tick it asks for the lock; awake: the tick it runs again
    u32 DiskDone;        // on disk: the tick its request ends
    bool Writer;         // what it holds or asked for now
    u32 Seq;             // arrival number of its current request
    u32 GrantedSeq;
};
struct Sim {
    HDDFS_RWLOCK L;
    Th T[MAXT];
    u32 NT;
    u32 Now;
    u32 DiskFree;        // the tick the disk channel is free again
    u32 ServiceRead, ServiceWrite, Wake;
    u32 SeqNo, LastGrantSeq;
    u32 InReaders, InWriter;
    u32 Finished;
    bool OrderOk, SafeOk;
    u32 MaxSeenReaders;
};

static Sim gSim; // one at a time (too big for the stack: no C library, no stack probe)

static void grantTo(Sim &S, Th &t) {
    // the lock logic has already counted t; t runs again after the wake delay
    t.State = Th::Awake;
    t.At = S.Now + S.Wake;
    if (t.Seq < S.LastGrantSeq) S.OrderOk = false; // granted out of arrival order
    S.LastGrantSeq = t.Seq;
}

static void enter(Sim &S, Th &t) { // t holds the lock now: submit its request to the disk
    if (t.Writer) { S.InWriter++; if (S.InWriter > 1 || S.InReaders) S.SafeOk = false; }
    else { S.InReaders++; if (S.InWriter || S.InReaders > S.L.MaxShared) S.SafeOk = false; if (S.InReaders > S.MaxSeenReaders) S.MaxSeenReaders = S.InReaders; }
    u32 start = S.DiskFree > S.Now ? S.DiskFree : S.Now;
    S.DiskFree = start + (t.Writer ? S.ServiceWrite : S.ServiceRead);
    t.DiskDone = S.DiskFree;
    t.State = Th::OnDisk;
}

static void release(Sim &S, Th &t) {
    if (t.Writer) { S.InWriter--; RwReleaseExclusive(S.L); }
    else { S.InReaders--; RwReleaseShared(S.L); }
    RwGrantNext(S.L, [&S](HDDFS_RWWAITER *w) { grantTo(S, *(Th *)((u8 *)w - __builtin_offsetof(Th, W))); });
}

// Run to the end. exclusiveOnly: every call asks as a writer (the old lock).
static u32 run(Sim &S) {
    while (S.Finished < S.NT) {
        // one step of the clock: every thread acts at its tick
        for (u32 i = 0; i < S.NT; i++) {
            Th &t = S.T[i];
            if (t.State == Th::OnDisk && t.DiskDone <= S.Now) {
                release(S, t);
                t.Next++;
                if (t.Next == t.NOps) { t.State = Th::Done; S.Finished++; }
                else { t.State = Th::Thinking; t.At = S.Now + t.Ops[t.Next].Think; }
            }
        }
        for (u32 i = 0; i < S.NT; i++) {
            Th &t = S.T[i];
            if (t.State == Th::Thinking && t.At <= S.Now) {
                t.Writer = t.Ops[t.Next].Writer;
                t.Seq = ++S.SeqNo;
                if (RwTryAcquire(S.L, t.Writer)) { if (t.Seq < S.LastGrantSeq) S.OrderOk = false; S.LastGrantSeq = t.Seq; enter(S, t); }
                else { t.W.Writer = t.Writer; t.W.Thread = &t; RwQueue(S.L, &t.W); t.State = Th::Waiting; }
            } else if (t.State == Th::Awake && t.At <= S.Now) {
                enter(S, t);
            }
        }
        S.Now++;
        if (S.Now > 50000000) { out("FAIL: the simulation does not end\n"); failures++; return S.Now; }
    }
    return S.Now;
}

static void init(Sim &S, u32 nt, u32 maxShared, u32 wake, u32 rd, u32 wr) {
    u8 *p = (u8 *)&S; for (u32 i = 0; i < sizeof S; i++) p[i] = 0;
    S.NT = nt; S.L.MaxShared = maxShared; S.Wake = wake; S.ServiceRead = rd; S.ServiceWrite = wr;
    S.OrderOk = S.SafeOk = true;
}

// The convoy: nt readers, each asks again at once after its read; the wake delay is long against the disk's service time.
static u32 convoy(bool shared, u32 nt, u32 reads, u32 wake, u32 service, u32 *peak) {
    Sim *S = &gSim;
    init(*S, nt, shared ? 4 : 1, wake, service, service);
    for (u32 i = 0; i < nt; i++) {
        Th &t = S->T[i]; t.NOps = reads; t.State = Th::Thinking; t.At = 0;
        for (u32 k = 0; k < reads; k++) t.Ops[k] = {!shared, 0}; // the old lock: every call is exclusive
    }
    u32 end = run(*S);
    CHECK(S->OrderOk, "convoy: served in arrival order");
    CHECK(S->SafeOk, "convoy: no breach of the lock");
    CHECK(!S->L.Readers && !S->L.Writer && !S->L.Head, "convoy: the lock ends free");
    if (peak) *peak = S->MaxSeenReaders;
    return end;
}

extern "C" void Start() {
    // 1. the convoy, 4 threads x 40 reads, disk 2 ms (20 ticks), wake delay 10 ms (100 ticks)
    {
        u32 peak = 0;
        u32 excl = convoy(false, 4, 40, 100, 20, nullptr);
        u32 shr = convoy(true, 4, 40, 100, 20, &peak);
        u32 limit = 4 * 40 * 20; // the disk's own time for 160 reads
        outn("convoy, exclusive lock (ticks, 0.1 ms): ", excl);
        outn("convoy, shared lock (ticks): ", shr);
        outn("disk limit (ticks): ", limit);
        CHECK(peak >= 2, "readers were inside together");
        CHECK(shr * 2 < excl, "shared reads are far faster than the exclusive lock when the owner wakes late");
        CHECK(shr <= limit + limit / 5 + 400, "the shared run is close to the disk's own limit");
        CHECK(excl >= 4 * 40 * (20 + 100) * 9 / 10, "the exclusive lock idles the disk for the wake delay at each hand-over");
    }
    // 2. random scripts: readers and writers, mixed think times; safety, order, no loss, 300 runs
    {
        u32 maxReadersSeen = 0, writersRan = 0, runs = 0;
        for (u32 r = 0; r < 300; r++) {
            Sim *S = &gSim;
            u32 nt = 2 + rnd() % 6, maxShared = 1 + rnd() % 4;
            init(*S, nt, maxShared, rnd() % 120, 5 + rnd() % 40, 5 + rnd() % 40);
            for (u32 i = 0; i < nt; i++) {
                Th &t = S->T[i]; t.NOps = 1 + rnd() % 30; t.State = Th::Thinking;
                t.At = rnd() % 50;
                for (u32 k = 0; k < t.NOps; k++) { t.Ops[k].Writer = rnd() % 4 == 0; t.Ops[k].Think = rnd() % 60 < 20 ? 0 : rnd() % 80; writersRan += t.Ops[k].Writer; }
                t.Ops[0].Think = 0;
            }
            run(*S);
            CHECK(S->OrderOk, "random: served in arrival order");
            CHECK(S->SafeOk, "random: a writer is alone, readers never exceed the limit");
            CHECK(!S->L.Readers && !S->L.Writer && !S->L.Head, "random: the lock ends free");
            CHECK(S->Finished == S->NT, "random: every thread finished");
            if (S->MaxSeenReaders > maxReadersSeen) maxReadersSeen = S->MaxSeenReaders;
            // the lock counts a reader from its grant, the test from the moment it runs again: never fewer, never above the limit
            CHECK(S->L.PeakReaders >= S->MaxSeenReaders && S->L.PeakReaders <= S->L.MaxShared, "random: the lock's peak is what the test saw or a little more");
            runs++;
        }
        outn("random runs: ", runs);
        outn("writer calls made: ", writersRan);
        outn("most readers inside together: ", maxReadersSeen);
        CHECK(maxReadersSeen >= 3, "random runs had several readers inside");
    }
    // 3. a writer is not starved by a stream of readers: a reader that arrives behind it waits for it, and it gets in between two reads
    {
        Sim *S = &gSim;
        init(*S, 4, 4, 0, 30, 30);
        // three readers loop on the lock; the writer asks once at tick 100
        for (u32 i = 0; i < 3; i++) { Th &t = S->T[i]; t.NOps = 60; t.State = Th::Thinking; t.At = i; for (u32 k = 0; k < 60; k++) t.Ops[k] = {false, 0}; }
        Th &w = S->T[3]; w.NOps = 1; w.State = Th::Thinking; w.At = 100; w.Ops[0] = {true, 0};
        run(*S);
        CHECK(S->OrderOk && S->SafeOk, "writer among readers: order and safety");
        CHECK(S->Finished == 4, "the writer got in");
        // the writer asked at 100; readers granted before it were inside then: it is served within the longest reads (3 x 30 ticks of disk) plus its own
        CHECK(w.State == Th::Done, "writer done");
    }
    // 4. plain cases of the logic
    {
        HDDFS_RWLOCK L = {}; L.MaxShared = 2;
        CHECK(RwTryAcquire(L, false) && RwTryAcquire(L, false), "two readers share");
        CHECK(!RwTryAcquire(L, false), "a third reader waits at MaxShared 2");
        CHECK(!RwTryAcquire(L, true), "a writer waits for readers");
        RwReleaseShared(L); RwReleaseShared(L);
        CHECK(RwTryAcquire(L, true), "a writer takes the free lock");
        CHECK(!RwTryAcquire(L, false) && !RwTryAcquire(L, true), "nobody joins a writer");
        RwReleaseExclusive(L);
        HDDFS_RWWAITER a = {}, b = {}, c = {};
        a.Writer = true; RwTryAcquire(L, false); // one reader inside
        RwQueue(L, &a);                          // a writer waits
        CHECK(!RwTryAcquire(L, false), "a reader does not overtake a waiting writer");
        b.Writer = false; RwQueue(L, &b);
        c.Writer = false; RwQueue(L, &c);
        u32 granted = 0; HDDFS_RWWAITER *order[3] = {};
        RwReleaseShared(L);
        RwGrantNext(L, [&](HDDFS_RWWAITER *w) { order[granted++] = w; });
        CHECK(granted == 1 && order[0] == &a, "the writer is granted first, alone");
        RwReleaseExclusive(L);
        RwGrantNext(L, [&](HDDFS_RWWAITER *w) { order[granted++] = w; });
        CHECK(granted == 3 && order[1] == &b && order[2] == &c && L.Readers == 2, "then the two readers together");
    }
    outn("failures: ", failures);
    out(failures ? "FAIL\n" : "PASS\n");
    ExitProcess(failures ? 1 : 0);
}
