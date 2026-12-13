// H720 #790: a floor under one thread's priority while it holds the file system lock. Pure logic on any thread type with Priority and BasePriority (signed
// char), so the kernel (core/thread.cpp, on KTHREAD) and the host test (tests/unit/priority_floor_sim.cpp, on a plain struct) compile the same code.
//
// Why: the lock is held across the disk wait and handed over to the next waiter without a boost. An owner that lost its boost (or was woken without one) stands
// behind a spinning thread of its own priority for up to two quanta, with the lock, while the disk idles and every other file call waits.
//
// How: the floor raises BasePriority as well as Priority. Every place that lowers a priority (the quantum end, the wake-up decay, yield) clamps at the base, so
// the floor holds without a hook in each of them. What is restored at the end is what the thread had when the floor was put on, unless a title changed the
// thread's priorities meanwhile (KeSetPriorityThread, KeSetBasePriorityThread, KeSetPriorityProcess call Suspend before and Resume after their change, so the
// title's value is what gets saved and later restored). Real-time threads (priority 16 and up) are never touched; a thread whose priority and base are already at
// the level or above keeps them. One thread at a time carries the floor (the lock has one owner); Depth counts nested Enter calls of that thread.
#pragma once

struct PRIORITY_FLOOR {
    void *Thread;          // the thread the floor belongs to; null = none
    unsigned long Depth;   // Enter calls of that thread not yet matched by a Leave
    bool Raised;           // the thread's priorities are changed now (SavedPriority and SavedBase hold what they were)
    signed char Level;     // the floor
    signed char SavedPriority, SavedBase;
    unsigned long Busy;    // Enter calls refused because another thread had the floor (never cleared by the floor itself)
};

// SetPriority(Thread, Priority) changes the current priority the way the scheduler does (ready list position, preemption); the caller is at DISPATCH_LEVEL.

template <class THREAD, class SETPRIORITY>
static inline void PriorityFloorRaise(PRIORITY_FLOOR &F, THREAD *T, SETPRIORITY SetPriority) {
    if (T->Priority >= 16 || (T->Priority >= F.Level && T->BasePriority >= F.Level))
        return; // real-time, or already at or above the level: untouched
    F.SavedPriority = T->Priority;
    F.SavedBase = T->BasePriority;
    F.Raised = true;
    if (T->BasePriority < F.Level)
        T->BasePriority = F.Level;
    if (T->Priority < F.Level)
        SetPriority(T, F.Level);
}

// Put the floor on T (the lock was handed to it, or it took the lock). A second call by the same thread nests; another thread's floor is never replaced.
template <class THREAD, class SETPRIORITY>
static inline void PriorityFloorEnter(PRIORITY_FLOOR &F, THREAD *T, signed char Level, SETPRIORITY SetPriority) {
    if (F.Thread == T) {
        F.Depth++;
        return;
    }
    if (F.Thread) {
        F.Busy++; // another thread has the floor: its owner never reached Leave, or the lock moved on without it (shows in the statistics)
        return;
    }
    F.Thread = T;
    F.Depth = 1;
    F.Raised = false;
    F.Level = Level;
    PriorityFloorRaise(F, T, SetPriority);
}

// Enter unless T already has the floor (the lock was handed to it with the floor on it): the owner's own call after its wait.
template <class THREAD, class SETPRIORITY>
static inline void PriorityFloorEnsure(PRIORITY_FLOOR &F, THREAD *T, signed char Level, SETPRIORITY SetPriority) {
    if (F.Thread != T)
        PriorityFloorEnter(F, T, Level, SetPriority);
}

// Give back what the floor changed.
template <class THREAD, class SETPRIORITY>
static inline void PriorityFloorUnraise(PRIORITY_FLOOR &F, THREAD *T, SETPRIORITY SetPriority) {
    if (!F.Raised)
        return;
    F.Raised = false;
    T->BasePriority = F.SavedBase;
    T->PriorityDecrement = 0; // KeBoostPriorityThread on the raised thread set it against the floor's base: it means nothing against the restored one
    SetPriority(T, F.SavedPriority);
}

// The matching end of Enter. Does nothing for a thread that has no floor (the switch was off at Enter, or it is another thread's).
template <class THREAD, class SETPRIORITY>
static inline void PriorityFloorLeave(PRIORITY_FLOOR &F, THREAD *T, SETPRIORITY SetPriority) {
    if (F.Thread != T)
        return;
    if (--F.Depth)
        return;
    PriorityFloorUnraise(F, T, SetPriority);
    F.Thread = nullptr;
}

// Around a priority change somebody else makes to T (a title's call): the thread shows its own values for the change, the floor goes on again after it.
template <class THREAD, class SETPRIORITY>
static inline void PriorityFloorSuspend(PRIORITY_FLOOR &F, THREAD *T, SETPRIORITY SetPriority) {
    if (F.Thread == T)
        PriorityFloorUnraise(F, T, SetPriority);
}

template <class THREAD, class SETPRIORITY>
static inline void PriorityFloorResume(PRIORITY_FLOOR &F, THREAD *T, SETPRIORITY SetPriority) {
    if (F.Thread == T && !F.Raised)
        PriorityFloorRaise(F, T, SetPriority);
}

// The thread ends: nothing is restored (its priorities die with it).
template <class THREAD>
static inline void PriorityFloorEnded(PRIORITY_FLOOR &F, THREAD *T) {
    if (F.Thread == T) {
        F.Thread = nullptr;
        F.Depth = 0;
        F.Raised = false;
    }
}

// The base priority a thread really has (what a query returns): the saved one while the floor is on it.
template <class THREAD>
static inline signed char PriorityFloorRealBase(const PRIORITY_FLOOR &F, const THREAD *T) {
    return F.Thread == T && F.Raised ? F.SavedBase : T->BasePriority;
}

// #790 (probe 17): the file system lock now has several holders at once (readers), each with a floor. The set keeps one PRIORITY_FLOOR per holder; a thread's
// floor is the slot that names it. Find: the thread's slot or null. Take: the thread's slot, else a free one, else null (more holders than slots: the caller counts
// it as Busy and the thread simply runs without a floor). Slots are never moved, so a pointer stays valid until Leave or Ended frees it.
template <unsigned N>
struct PRIORITY_FLOOR_SET {
    PRIORITY_FLOOR Slot[N];
    unsigned long Busy; // Enter calls that found no slot
};

template <unsigned N, class THREAD>
static inline PRIORITY_FLOOR *PriorityFloorFind(PRIORITY_FLOOR_SET<N> &S, const THREAD *T) {
    for (unsigned i = 0; i < N; i++) {
        if (S.Slot[i].Thread == T)
            return &S.Slot[i];
    }
    return nullptr;
}

template <unsigned N, class THREAD>
static inline PRIORITY_FLOOR *PriorityFloorTake(PRIORITY_FLOOR_SET<N> &S, const THREAD *T) {
    PRIORITY_FLOOR *free = nullptr;
    for (unsigned i = 0; i < N; i++) {
        if (S.Slot[i].Thread == T)
            return &S.Slot[i];
        if (!S.Slot[i].Thread && !free)
            free = &S.Slot[i];
    }
    if (!free)
        S.Busy++;
    return free;
}
