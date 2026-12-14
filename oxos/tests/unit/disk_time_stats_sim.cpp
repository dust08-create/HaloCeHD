// Host check of the request time counters (kernel/src/hardware/ide/disk_time_stats.h: the very code hard_disk.cpp runs): the wake histogram's bucket edges, the
// stage sums, and the two decisions about the woken thread (same base priority running, boost lost). H720 #790.
// Built like the other sims (tools/hosttest/main.go): a Windows console program, no C library.
#include <hardware/ide/disk_time_stats.h>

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

static void buckets() {
    // edges in ticks (3375 per ms): 0.1 ms = 337.5, 0.25 = 843.75, 0.5 = 1687.5, 1 = 3375, 2 = 6750, 5 = 16875, 10 = 33750; a value on an edge goes up
    const u32 edge[7] = {338, 844, 1688, 3375, 6750, 16875, 33750};
    for (u32 b = 0; b < 7; b++) {
        CHECK(H720WakeBucket(edge[b] - 1) == b, "one tick below an edge is the bucket under it");
        CHECK(H720WakeBucket(edge[b]) == b + 1, "a tick on the edge is the next bucket");
    }
    CHECK(H720WakeBucket(0) == 0 && H720WakeBucket(1) == 0, "zero and one tick are under 0.1 ms");
    CHECK(H720WakeBucket(67500) == 7 && H720WakeBucket(0xFFFFFFFFu) == 7, "20 ms and the largest value are over 10 ms");
    // every tick up to 40000 maps to a non-decreasing bucket in 0..7
    u32 last = 0;
    for (u32 t = 0; t < 40000; t++) {
        u32 b = H720WakeBucket(t);
        CHECK(b >= last && b <= 7, "buckets never go down as the time grows");
        last = b;
    }
    // a 20 ms quantum wait (67500 ticks) and a 3 ms one (10125 ticks) land where the study expects
    CHECK(H720WakeBucket(10125) == 5 && H720WakeBucket(67500) == 7, "3 ms is the 2-5 ms bucket, 20 ms the last");
}

static void sums() {
    H720_STAGE s = {};
    H720StageAdd(s, 10);
    H720StageAdd(s, 300);
    H720StageAdd(s, 20);
    CHECK(s.Count == 3 && s.Sum == 330 && s.Max == 300, "count, sum and worst of three values");
    H720StageAdd(s, 0);
    CHECK(s.Count == 4 && s.Sum == 330 && s.Max == 300, "a zero counts but changes nothing else");
    static_assert(sizeof(H720_STAGE) == 12 && sizeof(H720_DIR_TIMES) == 0x98, "the layout the PC reads with peeks");
    static_assert(__builtin_offsetof(H720_DIR_TIMES, HistWake) == 0x6C && __builtin_offsetof(H720_DIR_TIMES, Wakes) == 0x8C &&
                  __builtin_offsetof(H720_DIR_TIMES, SamePrio) == 0x90 && __builtin_offsetof(H720_DIR_TIMES, BoostLost) == 0x94, "offsets in one direction");
}

static void threads() {
    // another thread of the same base priority is running: yes; the idle thread, the woken thread itself, another base: no
    CHECK(H720SameBasePrio(false, false, 8, 8), "a running thread of base 8 against a woken one of base 8");
    CHECK(!H720SameBasePrio(true, false, 8, 8), "the idle thread does not count");
    CHECK(!H720SameBasePrio(false, true, 8, 8), "the woken thread itself does not count");
    CHECK(!H720SameBasePrio(false, false, 9, 8) && !H720SameBasePrio(false, false, 7, 8), "other base priorities do not count");
    // boost lost: readied (not waiting) at or below its base although a boost of 1 was asked and boosts are on
    CHECK(H720BoostLost(true, 8, 8, false, 1), "base 8, priority 8 after the wake: the boost is gone");
    CHECK(!H720BoostLost(true, 9, 8, false, 1), "base 8, priority 9: the boost stayed");
    CHECK(!H720BoostLost(false, 8, 8, false, 1), "still waiting: not woken, nothing lost");
    CHECK(!H720BoostLost(true, 8, 8, true, 1) && !H720BoostLost(true, 8, 8, false, 0), "boosts off, or none asked: nothing lost");
    CHECK(!H720BoostLost(true, 16, 16, false, 1) && !H720BoostLost(true, 15, 15, false, 1), "real-time priorities get no boost to lose");
}

extern "C" void Start() {
    buckets();
    sums();
    threads();
    outn("failures: ", (u64)failures);
    out(failures ? "FAIL\n" : "PASS\n");
    ExitProcess(failures ? 1 : 0);
}
