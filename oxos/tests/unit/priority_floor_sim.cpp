// Host check of the priority floor under the file system lock's owner (kernel/src/core/priority_floor.h: the very code core/thread.cpp runs on KTHREAD, here on a
// plain struct): raise, exact restore, no change above the level, real-time threads untouched, nesting, a title changing the priorities meanwhile, the thread
// ending, the hand-over from one owner to the next, and the decay that every scheduler path applies (never below the base). H720 #790.
// Built like the other sims (tools/hosttest/main.go): a Windows console program, no C library.
#include <core/priority_floor.h>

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

struct T { signed char Priority, BasePriority, PriorityDecrement; };
static int sets; // how often the scheduler's priority change was called
struct Set { void operator()(T *t, signed char p) const { t->Priority = p; sets++; } };

constexpr signed char LEVEL = 12;

// What the quantum end, the wake-up decay and yield do to a variable-priority thread: one step down, never below the base.
static void decay(T &t) {
    if (t.Priority < 16) {
        signed char p = (signed char)(t.Priority - 1);
        t.Priority = p < t.BasePriority ? t.BasePriority : p;
    }
}

// A title's KeSetBasePriorityThread / KeSetPriorityThread on a thread that may carry the floor (thread.cpp: Suspend, the change, Resume).
static void titleSetsBase(PRIORITY_FLOOR &F, T &t, signed char base) {
    PriorityFloorSuspend(F, &t, Set());
    t.BasePriority = base;
    t.Priority = base;
    PriorityFloorResume(F, &t, Set());
}
static void titleSetsPriority(PRIORITY_FLOOR &F, T &t, signed char p) {
    PriorityFloorSuspend(F, &t, Set());
    t.Priority = p;
    PriorityFloorResume(F, &t, Set());
}

extern "C" void Start() {
    {   // raise and exact restore: a title thread (base 8, priority 8), and one that was boosted (9)
        for (int boosted = 0; boosted < 2; boosted++) {
            PRIORITY_FLOOR F = {};
            T t = {(signed char)(8 + boosted), 8};
            PriorityFloorEnter(F, &t, LEVEL, Set());
            CHECK(t.Priority == LEVEL && t.BasePriority == LEVEL, "raised to the level");
            for (int i = 0; i < 20; i++) { decay(t); CHECK(t.Priority >= LEVEL, "decay never goes below the floor"); }
            PriorityFloorLeave(F, &t, Set());
            CHECK(t.Priority == 8 + boosted && t.BasePriority == 8, "restored exactly");
            CHECK(F.Thread == nullptr && F.Depth == 0, "the floor is free again");
        }
    }
    {   // a thread below base (a title's KeSetPriorityThread(7) leaves the priority under the base): restored as it was
        PRIORITY_FLOOR F = {};
        T t = {7, 8};
        PriorityFloorEnter(F, &t, LEVEL, Set());
        PriorityFloorLeave(F, &t, Set());
        CHECK(t.Priority == 7 && t.BasePriority == 8, "a priority under the base comes back as it was");
    }
    {   // no change at or above the level, and real-time threads untouched
        signed char prio[] = {12, 13, 15, 16, 24, 31};
        for (signed char p : prio) {
            PRIORITY_FLOOR F = {};
            T t = {p, p};
            sets = 0;
            PriorityFloorEnter(F, &t, LEVEL, Set());
            CHECK(t.Priority == p && t.BasePriority == p && sets == 0, "a thread at or above the level keeps its priorities");
            PriorityFloorLeave(F, &t, Set());
            CHECK(t.Priority == p && t.BasePriority == p && sets == 0, "and still does after the leave");
        }
        PRIORITY_FLOOR F = {};
        T rt = {20, 16};   // a real-time thread: never touched, also when its base is low
        PriorityFloorEnter(F, &rt, LEVEL, Set());
        CHECK(rt.Priority == 20 && rt.BasePriority == 16 && !F.Raised, "a priority of 16 and up is never changed");
        PriorityFloorLeave(F, &rt, Set());
        CHECK(rt.Priority == 20 && rt.BasePriority == 16, "and stays as it was");
        PRIORITY_FLOOR G = {};
        T b = {15, 8};
        PriorityFloorEnter(G, &b, LEVEL, Set());
        CHECK(b.Priority == 15 && b.BasePriority == LEVEL, "boosted above the level: only the base is held");
        decay(b); decay(b); decay(b); decay(b);
        CHECK(b.Priority == LEVEL, "it decays to the floor, not below");
        PriorityFloorLeave(G, &b, Set());
        CHECK(b.BasePriority == 8 && b.Priority == 15, "the saved priority comes back");
    }
    {   // KeBoostPriorityThread on the raised owner leaves a decrement against the floor's base: the restore clears it
        PRIORITY_FLOOR F = {};
        T t = {8, 8};
        PriorityFloorEnter(F, &t, LEVEL, Set());
        t.PriorityDecrement = 1;
        PriorityFloorLeave(F, &t, Set());
        CHECK(t.Priority == 8 && t.BasePriority == 8 && t.PriorityDecrement == 0, "the decrement is gone after the floor");
    }
    {   // another thread's floor is never replaced, and the refusal is counted
        PRIORITY_FLOOR F = {};
        T a = {8, 8}, b = {8, 8};
        PriorityFloorEnter(F, &a, LEVEL, Set());
        PriorityFloorEnter(F, &b, LEVEL, Set());
        CHECK(F.Busy == 1 && F.Thread == &a && b.Priority == 8, "a refused floor is counted");
        PriorityFloorEnter(F, &a, LEVEL, Set());
        CHECK(F.Busy == 1, "the owner's own nested Enter is not a refusal");
        PriorityFloorLeave(F, &a, Set());
        PriorityFloorLeave(F, &a, Set());
    }
    {   // nested: the second Enter of the owner, the second Leave frees
        PRIORITY_FLOOR F = {};
        T t = {8, 8};
        PriorityFloorEnter(F, &t, LEVEL, Set());
        PriorityFloorEnter(F, &t, LEVEL, Set());
        CHECK(F.Depth == 2 && t.Priority == LEVEL, "nested");
        PriorityFloorLeave(F, &t, Set());
        CHECK(t.Priority == LEVEL && t.BasePriority == LEVEL && F.Thread == &t, "after the inner leave the floor still holds");
        PriorityFloorLeave(F, &t, Set());
        CHECK(t.Priority == 8 && t.BasePriority == 8 && F.Thread == nullptr, "after the outer leave it is restored");
        // Ensure after a hand-over that already put the floor on the thread does not nest
        PriorityFloorEnter(F, &t, LEVEL, Set());
        PriorityFloorEnsure(F, &t, LEVEL, Set());
        CHECK(F.Depth == 1, "Ensure does not nest");
        PriorityFloorLeave(F, &t, Set());
        CHECK(t.Priority == 8 && t.BasePriority == 8, "one leave frees after Ensure");
        PriorityFloorEnsure(F, &t, LEVEL, Set());
        CHECK(F.Thread == &t && t.Priority == LEVEL, "Ensure enters when the thread has no floor");
        PriorityFloorLeave(F, &t, Set());
    }
    {   // another thread's floor is never replaced, and its Leave does nothing
        PRIORITY_FLOOR F = {};
        T a = {8, 8}, b = {8, 8};
        PriorityFloorEnter(F, &a, LEVEL, Set());
        PriorityFloorEnter(F, &b, LEVEL, Set());
        CHECK(F.Thread == &a && b.Priority == 8 && b.BasePriority == 8, "a second thread gets no floor while the first has it");
        PriorityFloorLeave(F, &b, Set());
        CHECK(F.Thread == &a && a.Priority == LEVEL, "its leave changes nothing");
        PriorityFloorLeave(F, &a, Set());
        CHECK(a.Priority == 8 && F.Thread == nullptr, "the owner's leave frees it");
    }
    {   // the hand-over: the owner leaves, the first waiter enters, before it runs; then it leaves in turn
        PRIORITY_FLOOR F = {};
        T a = {8, 8}, b = {9, 8};
        PriorityFloorEnter(F, &a, LEVEL, Set());
        PriorityFloorLeave(F, &a, Set());
        PriorityFloorEnter(F, &b, LEVEL, Set());
        CHECK(a.Priority == 8 && b.Priority == LEVEL && F.Thread == &b, "the next owner has the floor, the old one is back");
        PriorityFloorEnsure(F, &b, LEVEL, Set()); // its own call after the wait
        PriorityFloorLeave(F, &b, Set());
        CHECK(b.Priority == 9 && b.BasePriority == 8 && F.Thread == nullptr, "the next owner is restored at its release");
    }
    {   // the switch was off at the hand-over: Leave of a thread without the floor does nothing, also when the switch goes on later
        PRIORITY_FLOOR F = {};
        T t = {8, 8};
        sets = 0;
        PriorityFloorLeave(F, &t, Set());
        CHECK(sets == 0 && t.Priority == 8, "leave without enter does nothing");
        // switched off while the floor is on: the release still restores (the kernel's Leave does not look at the switch)
        PriorityFloorEnter(F, &t, LEVEL, Set());
        PriorityFloorLeave(F, &t, Set());
        CHECK(t.Priority == 8 && t.BasePriority == 8, "restored whatever the switch says");
    }
    {   // the title changes the priorities while the floor is on: its values win and come back at the leave
        PRIORITY_FLOOR F = {};
        T t = {8, 8};
        PriorityFloorEnter(F, &t, LEVEL, Set());
        titleSetsBase(F, t, 9);
        CHECK(t.Priority == LEVEL && t.BasePriority == LEVEL, "the floor is on again after the title's change");
        PriorityFloorLeave(F, &t, Set());
        CHECK(t.Priority == 9 && t.BasePriority == 9, "the title's new base is what comes back");
        // the same with a priority change
        PriorityFloorEnter(F, &t, LEVEL, Set());
        titleSetsPriority(F, t, 7);
        CHECK(t.Priority == LEVEL && t.BasePriority == LEVEL, "floor on after KeSetPriorityThread");
        PriorityFloorLeave(F, &t, Set());
        CHECK(t.Priority == 7 && t.BasePriority == 9, "the title's new priority comes back");
        // the title raises the thread above the level: no floor needed any more, nothing to restore wrongly
        PriorityFloorEnter(F, &t, LEVEL, Set());
        titleSetsBase(F, t, 14);
        CHECK(t.Priority == 14 && t.BasePriority == 14 && !F.Raised, "a base above the level: not touched");
        PriorityFloorLeave(F, &t, Set());
        CHECK(t.Priority == 14 && t.BasePriority == 14, "and left as the title set it");
        // a change to a thread that has no floor goes through untouched
        titleSetsBase(F, t, 10);
        CHECK(t.Priority == 10 && t.BasePriority == 10, "no floor: the change is the title's alone");
    }
    {   // the thread ends while it has the floor: the floor is free, nothing is written to the dead thread
        PRIORITY_FLOOR F = {};
        T t = {8, 8}, o = {8, 8};
        PriorityFloorEnter(F, &t, LEVEL, Set());
        sets = 0;
        PriorityFloorEnded(F, &o);
        CHECK(F.Thread == &t, "another thread ending changes nothing");
        PriorityFloorEnded(F, &t);
        CHECK(F.Thread == nullptr && !F.Raised && sets == 0, "the floor is free when its thread ends");
        PriorityFloorEnter(F, &o, LEVEL, Set());
        CHECK(o.Priority == LEVEL, "the next thread can take it");
        PriorityFloorLeave(F, &o, Set());
    }
    {   // a query shows the thread's own base
        PRIORITY_FLOOR F = {};
        T t = {8, 8}, o = {9, 9};
        PriorityFloorEnter(F, &t, LEVEL, Set());
        CHECK(PriorityFloorRealBase(F, &t) == 8 && PriorityFloorRealBase(F, &o) == 9, "the real base is the saved one");
        PriorityFloorLeave(F, &t, Set());
        CHECK(PriorityFloorRealBase(F, &t) == 8, "and the plain one after");
    }
    {   // several holders (probe 17: readers share the lock): one slot each, restored exactly and independently, a full set refuses and counts
        PRIORITY_FLOOR_SET<3> S = {};
        T a = {8, 8}, b = {9, 9}, c = {8, 8}, d = {8, 8};
        // a slot is taken by Enter (as the kernel's FloorEnter does: Take, then Enter at once)
        PRIORITY_FLOOR *fa = PriorityFloorTake(S, &a);
        PriorityFloorEnter(*fa, &a, LEVEL, Set());
        PRIORITY_FLOOR *fb = PriorityFloorTake(S, &b);
        PriorityFloorEnter(*fb, &b, LEVEL, Set());
        PRIORITY_FLOOR *fc = PriorityFloorTake(S, &c);
        PriorityFloorEnter(*fc, &c, LEVEL, Set());
        CHECK(fa && fb && fc && fa != fb && fb != fc && fa != fc, "three holders get three slots");
        CHECK(a.Priority == LEVEL && b.Priority == LEVEL && c.Priority == LEVEL, "all three are raised");
        CHECK(PriorityFloorTake(S, &d) == nullptr && S.Busy == 1, "a fourth holder finds no slot and is counted");
        CHECK(PriorityFloorTake(S, &a) == fa && PriorityFloorFind(S, &b) == fb && PriorityFloorFind(S, &d) == nullptr, "a thread finds its own slot again");
        PriorityFloorLeave(*PriorityFloorFind(S, &b), &b, Set());
        CHECK(b.Priority == 9 && b.BasePriority == 9 && a.Priority == LEVEL && c.Priority == LEVEL, "one leaves, the others keep the floor");
        PRIORITY_FLOOR *fd = PriorityFloorTake(S, &d);
        CHECK(fd == fb, "its slot is free for the next");
        PriorityFloorEnter(*fd, &d, LEVEL, Set());
        PriorityFloorEnded(*PriorityFloorFind(S, &a), &a); // a ends while holding
        CHECK(PriorityFloorFind(S, &a) == nullptr && a.Priority == LEVEL, "an ended thread frees its slot and nothing is written to it");
        PriorityFloorLeave(*PriorityFloorFind(S, &c), &c, Set()); PriorityFloorLeave(*PriorityFloorFind(S, &d), &d, Set());
        CHECK(c.Priority == 8 && d.Priority == 8 && !S.Slot[0].Thread && !S.Slot[1].Thread && !S.Slot[2].Thread, "all restored, all free");
    }
    outn("failures: ", (u64)failures);
    out(failures ? "FAIL\n" : "PASS\n");
    ExitProcess(failures ? 1 : 0);
}
