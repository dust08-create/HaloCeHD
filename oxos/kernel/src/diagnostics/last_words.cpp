// Last words: a record in CMOS that survives a power cycle (a serial build prints it at the next boot). CMOS bytes 0x70-0x7F (free; 0x10-0x6F and 0x80-0xFF
// hold the clock signature): 'X', vector, EIP, MCG_STATUS low, bank 1 status low and high; or 'B' and a bug check.
#include <diagnostics/diagnostics.h>
#include <arch/arch.h>
#include <hardware/chipset/chipset.h>
#if H720_PROBE1
#include <hardware/ide/ide.h>
#include <runtime/runtime.h>
#include <titles/titles.h>
#endif

namespace xk::diagnostics {

static void CmosPut32(UCHAR at, ULONG v) {
    for (int i = 0; i < 4; i++)
        hardware::chipset::WriteCmos((UCHAR)(at + i), (UCHAR)(v >> (8 * i)));
}

[[maybe_unused]] static ULONG CmosGet32(UCHAR at) {
    ULONG v = 0;
    for (int i = 0; i < 4; i++)
        v |= (ULONG)hardware::chipset::ReadCmos((UCHAR)(at + i)) << (8 * i);
    return v;
}

void SaveExceptionLastWords(ULONG Vector, ULONG Eip) {
    BootMarksOn = FALSE;
    // 'X' keeps the machine-check words (0x76-0x7E); without machine-check banks the record is 'Y' with CR2 in their place (the address a page fault or the
    // first fault of a double fault touched), so a fault that halts silently leaves its vector, EIP and CR2.
    hardware::chipset::WriteCmos(0x70, MachineCheckBanks ? 'X' : 'Y');
    hardware::chipset::WriteCmos(0x71, (UCHAR)Vector);
    CmosPut32(0x72, Eip);
    if (!MachineCheckBanks)
        CmosPut32(0x76, read_cr2());
    if (MachineCheckBanks) {
        CmosPut32(0x76, (ULONG)rdmsr(0x17A));
        ULONGLONG st = rdmsr(0x405);
        CmosPut32(0x7A, (ULONG)st);
        hardware::chipset::WriteCmos(0x7E, (UCHAR)(st >> 56));
    }
}

// Bug checks: 'B', the code (0x71), the first parameter (0x75) and the caller (0x79); for 0x1E the access violation's address (0x75) and the faulting eip
// (0x79).
void SaveBugCheckLastWords(ULONG Code, ULONG P1, ULONG Caller) {
    BootMarksOn = FALSE;
    hardware::chipset::WriteCmos(0x7D, (UCHAR)LastBootStep());
    hardware::chipset::WriteCmos(0x70, 'B');
    CmosPut32(0x71, Code);
    CmosPut32(0x75, P1);
    CmosPut32(0x79, Caller);
}

void ReportLastWords() {
    if (hardware::chipset::ReadCmos(0x70) == 'B') {
        if (CmosGet32(0x71) == 0x1E) {
            XK_SERIAL("*** previous boot ended in bug check 0x1e: unhandled exception at eip %08lx (an access " "violation's address: %08lx)\n",
                      CmosGet32(0x79), CmosGet32(0x75));
        } else {
            XK_SERIAL("*** previous boot ended in bug check %#lx (%#lx), called from %08lx\n", CmosGet32(0x71), CmosGet32(0x75), CmosGet32(0x79));
        }
        hardware::chipset::WriteCmos(0x70, 0);
        BootMarksOn = TRUE;
        return;
    }
    if (hardware::chipset::ReadCmos(0x70) == 'Y') {
        XK_SERIAL("*** previous boot ended in exception %u at eip %08lx; cr2 %08lx\n", hardware::chipset::ReadCmos(0x71), CmosGet32(0x72), CmosGet32(0x76));
        hardware::chipset::WriteCmos(0x70, 0);
        BootMarksOn = TRUE;
        return;
    }
    if (hardware::chipset::ReadCmos(0x70) != 'X')
        return;
    XK_SERIAL("*** previous boot ended in exception %u at eip %08lx; MCG_STATUS %08lx, bank 1 status %02x..%08lx\n", hardware::chipset::ReadCmos(0x71),
              CmosGet32(0x72), CmosGet32(0x76), hardware::chipset::ReadCmos(0x7E), CmosGet32(0x7A));
    hardware::chipset::WriteCmos(0x70, 0);
    BootMarksOn = TRUE;
}

// --- Watchdog #763 Slice 1: L0 Recovery Block (XK_PERSIST) + L1 OXOS-native handoff.
// Dev/playtest only (H720_WATCHDOG=1); omitted from release builds (#763 / D-arch-305 update 2026-12-19).
#if H720_WATCHDOG
XK_PERSIST wd_rb_t H720WdRb;

#if H720_PROBE1
XK_PERSIST char H720WdRelaunchPath[160];
static ULONG WdFolderLen;
static volatile ULONG WdInHandoff;

void WdNoteTitleLoaded(ULONG FolderLength) {
    WdFolderLen = FolderLength;
}

void WdSetStage(ULONG Stage) {
    wd_rb_set_stage(&H720WdRb, (wd_u8)Stage);
}

bool WdIsArmed() {
    return wd_rb_valid(&H720WdRb) && (H720WdRb.flags & WD_FLAG_ARMED) != 0;
}

[[noreturn]] void WdHandoff(ULONG Cause, ULONG Code, ULONG Eip, ULONG Esp, ULONG Cr2, ULONG Extra) {
    if (WdInHandoff)
        HalReturnToFirmware(4); // re-entrant fault during handoff: immediate fatal reset (no FS wait under cli())
    WdInHandoff = 1;
    // Read-only pre-quiesce EP fault harvest (before KiQuickRebootQuiesce halts the APU; store nothing to MMIO).
    // Guard on NV_PAPU_EPRST == 3 (EP+DSP running): reading EP P-RAM while EPRST=0 can wedge MCPX silicon.
    bool haveEpFault = false;
    wd_u32 epFlag = 0, epSeq = 0, epTicks = 0;
    if (((*(const volatile wd_u32 *)WD_EP_MMIO_EPRST) & WD_EP_EPRST_RUN) == WD_EP_EPRST_RUN &&
        (*(const volatile wd_u32 *)WD_EP_MMIO_MAGIC & 0x00FFFFFFu) == WD_EP_MAGIC_VALUE) {
        epFlag = *(const volatile wd_u32 *)WD_EP_MMIO_FAULT_FLAG & 0x00FFFFFFu;
        epSeq = *(const volatile wd_u32 *)WD_EP_MMIO_FAULT_SEQ & 0x00FFFFFFu;
        epTicks = *(const volatile wd_u32 *)WD_EP_MMIO_TICKS & 0x00FFFFFFu;
        haveEpFault = true;
    }
    wd_rb_record_fault(&H720WdRb, (wd_u8)Cause, Code, Eip, Esp, Cr2, Extra);
    if (haveEpFault)
        wd_rb_store_ep_fault(&H720WdRb, epFlag, epSeq, epTicks);
    const char *src = XeImageFileName.Buffer;
    ULONG n = XeImageFileName.Length;
    if (src && n && n < sizeof(H720WdRelaunchPath)) {
        memcpy(H720WdRelaunchPath, src, n);
        H720WdRelaunchPath[n] = 0;
        if (WdFolderLen && WdFolderLen < n && H720WdRelaunchPath[WdFolderLen] == '\\')
            H720WdRelaunchPath[WdFolderLen] = ';';
    }
    if ((H720WdRb.flags & (WD_FLAG_PLAYTEST | WD_FLAG_COLD_OPT_IN)) == (WD_FLAG_PLAYTEST | WD_FLAG_COLD_OPT_IN) && H720WdRb.fails >= WD_RB_MAX_FAILS) {
        HalReturnToFirmware(4); // fatal cold reset only when explicitly opted in; warm recovery is default
    }
    hardware::ide::SettleDisk(false);
    KiQuickReboot();
}
#endif
#endif // H720_WATCHDOG

} // namespace xk::diagnostics
