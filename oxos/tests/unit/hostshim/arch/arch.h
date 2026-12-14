// Host test shim (tests/unit/hddfs_crash_sim.cpp): the kernel's own <arch/arch.h>, except that the PM timer read (port 0x8008) answers from the test, because a
// Windows program cannot execute IN. Everything else in the header is the kernel's.
#pragma once
#define inl XkRealInl
#include "../../../../kernel/src/arch/arch.h"
#undef inl
extern "C" unsigned long HostPmTimer();
static inline ULONG inl(USHORT port) {
    (void)port;
    return HostPmTimer();
}
