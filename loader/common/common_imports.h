/* SPDX-License-Identifier: GPL-2.0-only
 * The kernel exports every loader program uses, in this order (the order is the xbe's thunk table; the Go tests read it back from the built file).
 * Ordinals: nxdk xboxkrnl.exe.def, as used by the mod (re/names.tsv kimp_* rows). Licence: loader/NOTICE.md. */
#ifndef LOADER_COMMON_IMPORTS_H
#define LOADER_COMMON_IMPORTS_H
#define COMMON_IMPORTS(X) \
    X(K_RAISEIRQL, 160)   /* KfRaiseIrql (fastcall) */ \
    X(K_SMB_READ, 45)     /* HalReadSMBusValue */ \
    X(K_TOFIRMWARE, 49)   /* HalReturnToFirmware */ \
    X(K_MMALLOC, 166)     /* MmAllocateContiguousMemoryEx */ \
    X(K_MMPHYS, 173)      /* MmGetPhysicalAddress */ \
    X(K_MMVALID, 174)     /* MmIsAddressValid */ \
    X(K_MMSTATS, 181)     /* MmQueryStatistics */ \
    X(K_MMMAPIO, 177)     /* MmMapIoSpace */ \
    X(K_MMUNMAPIO, 183)   /* MmUnmapIoSpace */ \
    X(K_KVERSION, 324)    /* XboxKrnlVersion (data: the thunk becomes its address) */ \
    X(K_IMAGENAME, 326)   /* XeImageFileName (data) */ \
    X(K_AVOPT, 2)         /* AvSendTVEncoderOption */ \
    X(K_AVSET, 3)         /* AvSetDisplayMode */
#endif
