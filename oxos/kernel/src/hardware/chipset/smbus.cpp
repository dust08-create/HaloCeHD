// SMBus host controller (MCPX, I/O 0xC000), SMC services, firmware return (spec/stock/12).
#include <hardware/chipset/chipset.h>
#include <hardware/video/video.h>
#include <hardware/ide/ide.h>
#include <arch/arch.h>
#include <diagnostics/diagnostics.h>
#include <core/core.h>
#include <titles/titles.h>
#include <extensions/extensions.h>
#include <filesystems/filesystems.h>

namespace xk::hardware::chipset {

// The SMC (SMBus address 0x20) and its registers that more than one section uses.
constexpr UCHAR SMC_ADDRESS = 0x20, SMC_RESET = 0x02, SMC_TRAY_STATE = 0x03, SMC_SCRATCH = 0x1B;
#if H720_PROBE1
constexpr UCHAR SMC_FAN_MODE = 0x05, SMC_FAN_SPEED = 0x06, SMC_CPU_TEMP = 0x09, SMC_BOARD_TEMP = 0x0A, SMC_FAN_READBACK = 0x10;
constexpr UCHAR ADM1032_ADDRESS = 0x98, ADM1032_BOARD_TEMP = 0x00, ADM1032_CPU_TEMP = 0x01;
XK_PERSIST H720_THERMAL_BLOCK H720Thermal;
static KDPC ThermalDpc;
static KTIMER ThermalTimer;
static UCHAR ThermalLastWritten, ThermalAutoSent, ThermalUseAdm;
#endif

static volatile ULONG CurrentTrayState = 0xFFFFFFFF, TrayStateChanges; // updated by SMC events
static volatile UCHAR ShutdownPending;                                 // a shutdown or reset is under way
#if H720_PROBE1 && H720_WATCHDOG
[[maybe_unused]] static ULONG SmcScratch;                              // the scratch register as last written
#else
static ULONG SmcScratch;                                               // the scratch register as last written
#endif
volatile LONG ConsoleStopping;                                         // an extension's launch or reset is under way: the first one wins
// Boot flags (the reference's 0x8003B138, kept across quick reboots), derived from the SMC at cold boot (spec/stock/12 §4): 0x08 SMC "reset on eject" off (0x19
// = 1), 0x10/0x20/0x80 from the scratch register, 0x40 tray ejected at boot.
XK_PERSIST volatile ULONG BootFlags;

// --- SMBus host controller (MCPX, I/O 0xC000)
constexpr USHORT SMB_STATUS = 0xC000, SMB_CONTROL = 0xC002, SMB_ADDRESS = 0xC004, SMB_DATA = 0xC006, SMB_COMMAND = 0xC008, SMB_FIFO = 0xC009;
constexpr UCHAR SMB_STATUS_COLLISION = 0x02, SMB_STATUS_PROTOCOL = 0x04,
                SMB_STATUS_DONE = 0x10, SMB_STATUS_TIMEOUT = 0x20;
constexpr NTSTATUS STATUS_IO_TIMEOUT_ = (NTSTATUS)0xC00000B5, STATUS_IO_DEVICE_ERROR_ = (NTSTATUS)0xC0000185;
constexpr NTSTATUS SMB_TRY_AGAIN = 0x103; // an attempt ended in a collision or protocol error
#if H720_PROBE1
constexpr NTSTATUS STATUS_ACCESS_DENIED_ = (NTSTATUS)0xC0000022;
#endif

// One transaction at a time: threads wait for the lock; callers at DISPATCH_LEVEL and above cannot wait, and go ahead.
static KEVENT SMBusLock;
static bool SMBusLockReady;

// Diagnostics.
volatile ULONG SMBusRaisedWhileBusy; // SMBus calls at DISPATCH_LEVEL+ while a thread held the lock
volatile ULONG SMBusLastBlock;       // (host status << 8) | byte count of the last block transfer

static bool AcquireSMBus() {
    if (!SMBusLockReady) {
        KeInitializeEvent(&SMBusLock, SynchronizationEvent, TRUE);
        SMBusLockReady = true;
    }
    if (KeGetCurrentIrql() >= DISPATCH_LEVEL) {
        if (!SMBusLock.Header.SignalState) {
            SMBusRaisedWhileBusy = SMBusRaisedWhileBusy + 1;
            return false; // #1499: fail closed instead of stomping an in-flight SMBus/I2C transfer
        }
        return true;
    }
    core::WaitForObject(&SMBusLock);
    return true;
}

static void ReleaseSMBus() {
    if (KeGetCurrentIrql() < DISPATCH_LEVEL)
        core::SignalEvent(&SMBusLock);
}

// Transfer size: 1 byte, or with the word flag 2 bytes, or 4 bytes for the 32-bit devices at 0xE0-0xE7 (the 1.6 video encoder; the 5838 kernel's rule,
// spec/stock/20 §1).
static ULONG SMBusSize(UCHAR Address, BOOLEAN WordFlag) {
    return !WordFlag ? 1 : (Address & 0xF8) == 0xE0 ? 4 : 2;
}

// One attempt: SMB_TRY_AGAIN for a collision or protocol error (try again), else the result.
static NTSTATUS SMBusAttempt(UCHAR Address, UCHAR Command, ULONG Size, bool Read, ULONG *Value, UCHAR *Status) {
    outb(SMB_ADDRESS, Read ? (UCHAR)(Address | 1) : (UCHAR)(Address & 0xFE));
    outb(SMB_COMMAND, Command);
    if (!Read && Size == 4) {
        for (int i = 0; i < 4; i++)
            outb(SMB_FIFO, (UCHAR)(*Value >> (8 * i)));
        outb(SMB_DATA, 4);
    } else if (!Read) {
        outw(SMB_DATA, (USHORT)*Value);
    }
    outw(SMB_STATUS, inw(SMB_STATUS)); // clear
    outb(SMB_CONTROL, Size == 4 ? 0x0D : Size == 2 ? 0x0B : 0x0A); // start; block/word/byte (polled)
    UCHAR status = 0;
    const ULONG maxUs = (Size == 4) ? 15000 : 4000; // #1499: Xcalibur 4-byte block transfers clock-stretch > 2 ms
    for (ULONG us = 0; us < maxUs; us += 10) {
        status = inb(SMB_STATUS);
        if (status & (SMB_STATUS_DONE | SMB_STATUS_TIMEOUT | SMB_STATUS_COLLISION | SMB_STATUS_PROTOCOL))
            break;
        KeStallExecutionProcessor(10);
    }
    if (!(status & (SMB_STATUS_DONE | SMB_STATUS_TIMEOUT | SMB_STATUS_COLLISION | SMB_STATUS_PROTOCOL))) {
        outw(SMB_STATUS, inw(SMB_STATUS)); // #1499: clear latched status; never yank 0x20 mid-byte (wedges Xcalibur SDA)
        *Status = SMB_STATUS_TIMEOUT;
        return SMB_TRY_AGAIN;
    }
    if (status & SMB_STATUS_DONE) {
        if (Read && Size == 4) {
            SMBusLastBlock = (ULONG)status << 8 | inb(SMB_DATA);
            if ((inb(SMB_DATA) & 0x3F) != 4)
                return STATUS_IO_DEVICE_ERROR_;
            ULONG v = 0;
            for (int i = 0; i < 4; i++)
                v |= (ULONG)inb(SMB_FIFO) << (8 * i);
            *Value = v;
        } else if (Read) {
            *Value = Size == 2 ? inw(SMB_DATA) : inb(SMB_DATA);
        }
        return STATUS_SUCCESS;
    }
    if (Size == 4)
        SMBusLastBlock = (ULONG)status << 8 | 0xFF;
    *Status = status;
    if (!(status & (SMB_STATUS_COLLISION | SMB_STATUS_PROTOCOL)))
        return (status & SMB_STATUS_TIMEOUT) ? STATUS_IO_TIMEOUT_ : STATUS_IO_DEVICE_ERROR_;
    return SMB_TRY_AGAIN;
}

// One byte/word/block transaction, polled. The reference retries collisions/protocol errors up to 20 times, 2 ms apart. A 4-byte transfer uses the block
// protocol: the bytes go through the FIFO (0xC009), low byte first, with the byte count in the data register. Each attempt runs with interrupts disabled:
// callers at DISPATCH_LEVEL and above (DPCs, a title's interrupt routine) cannot take the lock, and one of them preempting a transaction half-way overwrote its
// address, command and data registers (a write could reach the wrong SMC register). An attempt takes well under 1 ms.
static NTSTATUS SMBusTransaction(UCHAR Address, UCHAR Command, ULONG Size, bool Read, ULONG *Value) {
#if H720_PROBE1
    // The probe kernel never writes the EEPROM (SMBus 0xA8, either form of the address byte): the one place every SMBus transfer of this kernel passes, so
    // the exported write, the HAL and the error history all stop here.
    if (!Read && (Address & 0xFE) == 0xA8)
        return STATUS_ACCESS_DENIED_;
#endif
    XK_MARK("mark: SMBus transaction");
    for (int attempt = 0; attempt < 20; attempt++) {
        UCHAR status;
        const bool raised = (KeGetCurrentIrql() >= DISPATCH_LEVEL);
        ULONG flags = raised ? save_flags_cli() : 0; // cli-bounded: only at DISPATCH_LEVEL; bounded PM-timer poll
        NTSTATUS result = SMBusAttempt(Address, Command, Size, Read, Value, &status); // cli-bounded: bounded PM-timer leaf
        if (raised) restore_flags(flags);
        if (result != SMB_TRY_AGAIN) {
            XK_MARK(NT_SUCCESS(result) ? "mark: SMBus done" : "mark: SMBus failed");
            return result;
        }
        XK_MARK("mark: SMBus retry");
        KeStallExecutionProcessor(2000);
    }
    return STATUS_IO_DEVICE_ERROR_;
}

static NTSTATUS SMBusTransaction(UCHAR Address, UCHAR Command, ULONG Size, bool Read, PULONG Value);

NTSTATUS SMBusWriteLocked(UCHAR SlaveAddress, UCHAR CommandCode, ULONG DataValue) {
    ULONG v = DataValue;
    return SMBusTransaction(SlaveAddress, CommandCode, 1, false, &v);
}

XBAPI NTSTATUS NTAPI HalReadSMBusValue(UCHAR SlaveAddress, UCHAR CommandCode, BOOLEAN ReadWordValue, PULONG DataValue) {
    if (!AcquireSMBus())
        return (NTSTATUS)0xC0000010; // STATUS_DEVICE_BUSY (#1499)
    ULONG v = 0;
    NTSTATUS status = SMBusTransaction(SlaveAddress, CommandCode, SMBusSize(SlaveAddress, ReadWordValue), true, &v);
    ReleaseSMBus();
    *DataValue = v;
    return status;
}

XBAPI NTSTATUS NTAPI HalWriteSMBusValue(UCHAR SlaveAddress, UCHAR CommandCode, BOOLEAN WriteWordValue, ULONG DataValue) {
    XK_MARK("mark: SMBus write, taking the lock");
    if (!AcquireSMBus())
        return (NTSTATUS)0xC0000010; // STATUS_DEVICE_BUSY (#1499)
    ULONG v = DataValue;
    NTSTATUS status = SMBusTransaction(SlaveAddress, CommandCode, SMBusSize(SlaveAddress, WriteWordValue), false, &v);
    ReleaseSMBus();
    return status;
}

// --- SMC tray state

// Tray state: 0x10 open/closing, 0x40 no media, 0x60 media present (other values read as 0x10).
XBAPI NTSTATUS NTAPI HalReadSMCTrayState(PULONG TrayState, PULONG TrayStateChangeCount) {
    ULONG state = CurrentTrayState, count = TrayStateChanges;
    NTSTATUS status = STATUS_SUCCESS;
    if (state == 0xFFFFFFFF) {
        ULONG v;
        status = HalReadSMBusValue(SMC_ADDRESS, SMC_TRAY_STATE, FALSE, &v);
        if (NT_SUCCESS(status)) {
            state = v & 0x70;
            if (state != 0x40 && state != 0x60)
                state = 0x10;
        }
    }
    *TrayState = state;
    if (TrayStateChangeCount)
        *TrayStateChangeCount = count;
    return status;
}

// --- Shutdown notifications (priority-ordered, highest first) and SMC housekeeping

typedef void(NTAPI *PHAL_SHUTDOWN_NOTIFICATION)(struct _HAL_SHUTDOWN_REGISTRATION *ShutdownRegistration);
typedef struct _HAL_SHUTDOWN_REGISTRATION {
    PHAL_SHUTDOWN_NOTIFICATION NotificationRoutine;
    LONG Priority;
    LIST_ENTRY ListEntry;
} HAL_SHUTDOWN_REGISTRATION, *PHAL_SHUTDOWN_REGISTRATION;

static LIST_ENTRY ShutdownList = {&ShutdownList, &ShutdownList};

XBAPI void NTAPI HalRegisterShutdownNotification(PHAL_SHUTDOWN_REGISTRATION ShutdownRegistration, BOOLEAN Register) {
    KIRQL old = KeRaiseIrqlToDpcLevel();
    if (!Register) {
        for (PLIST_ENTRY e = ShutdownList.Flink; e != &ShutdownList; e = e->Flink) {
            if (e == &ShutdownRegistration->ListEntry) {
                RemoveEntryList(e);
                break;
            }
        }
    } else {
        PLIST_ENTRY e = ShutdownList.Flink;
        while (e != &ShutdownList &&
               CONTAINING_RECORD(e, HAL_SHUTDOWN_REGISTRATION, ListEntry)->Priority >= ShutdownRegistration->Priority)
            e = e->Flink;
        InsertTailList(e, &ShutdownRegistration->ListEntry); // in front of the first lower priority
    }
    KfLowerIrql(old);
}

static void RunShutdownNotifications() {
    diagnostics::BootStep(diagnostics::STEP_SHUT_CALLBACKS);
    for (;;) {
        KIRQL old = KeRaiseIrqlToDpcLevel();
        PLIST_ENTRY e = IsListEmpty(&ShutdownList) ? nullptr : RemoveHeadList(&ShutdownList);
        KfLowerIrql(old);
        if (!e)
            break;
        auto r = CONTAINING_RECORD(e, HAL_SHUTDOWN_REGISTRATION, ListEntry);
        diagnostics::BootMarkCallback((const char *)r->NotificationRoutine); // the callback's own address names it if it hangs
        titles::ArmShutdownGuard();
        CallTitleRoutine((PVOID)r->NotificationRoutine, r);
        titles::DisarmShutdownGuard();
    }
}

XBAPI BOOLEAN NTAPI HalIsResetOrShutdownPending() {
    return ShutdownPending != 0;
}

XBAPI void NTAPI HalWriteSMCScratchRegister(ULONG ScratchRegister) {
    SmcScratch = ScratchRegister;
#if H720_PROBE1
    return; // the probe kernel leaves the SMC scratch register as the host kernel set it
#endif
    HalWriteSMBusValue(SMC_ADDRESS, SMC_SCRATCH, FALSE, ScratchRegister);
}

XBAPI void NTAPI HalEnableSecureTrayEject() {
    if (BootFlags & 8) {
        BootFlags &= ~8;
        for (int i = 0; i < 8 && !NT_SUCCESS(HalWriteSMBusValue(SMC_ADDRESS, 0x19, FALSE, 0)); i++) {
            // #1499: bounded retry (never spin forever on wedged SMC/I2C)
        }
    }
}

// Boot status on the front LED (spec/oxos_internal/03_debug_serial.md §6): an SMC LED sequence (register 0x08: bits 7-4 red, 3-0 green, one bit per quarter of
// the cycle) in custom mode (0x07 = 1).
void SetBootLed(UCHAR Pattern) {
    HalWriteSMBusValue(SMC_ADDRESS, 0x08, FALSE, Pattern);
    HalWriteSMBusValue(SMC_ADDRESS, 0x07, FALSE, 1);
}

// --- Firmware return: quick reboot and reset (spec/stock/12 §2)
// Stop bus masters that could write into memory the restarted kernel hands out again.
extern "C" void KiQuickRebootQuiesce() {
    diagnostics::BootStep(diagnostics::STEP_QUIESCE);
    outb(0x21, 0xFF); // mask both PICs
    outb(0xA1, 0xFF);
    // The IDE bus master is left running, as the reference leaves it (spec/stock/29 §2): the drive finishes the command in flight (at most 128 KB, a few ms)
    // and the restarted kernel sends the disk nothing. Stopping it here cut a transfer short and left the drive holding the rest of a read, which the next
    // boot's IDENTIFY then read as the drive's identity (a launch during a download, 2026-11-25).
    // OHCI host controller resets (USB 0 and 1). A controller leaves its reset in USBSUSPEND, so put it back in USBRESET (HcControl 0), the state a title finds
    // after a cold boot: a title's USB library that finds the controller suspended resumes it with a 20 ms sleep inside XInitDevices, and a title whose other
    // thread asks for its input devices meanwhile initializes them twice (spec/oxos_internal/25 §5).
    static const ULONG OHCI[] = {0xFED00000, 0xFED08000};
    for (ULONG base : OHCI) {
        auto hc = (volatile ULONG *)base;
        hc[2] = 1; // HcCommandStatus: HostControllerReset (done within 10 us)
        for (int i = 0; i < 10000 && (hc[2] & 1); i++) {
            // Wait for the reset to finish (within 10 us; bounded).
        }
        hc[1] = 0; // HcControl: USBRESET, every list off
    }
    // AC'97: both output channels stopped. The codec's cold reset is left alone, as the stock kernel leaves it: asserting it on a codec that had been running
    // froze the codec until the power was removed, about one quick reboot in 13 (spec/oxos_internal/46 §2).
    *(volatile UCHAR *)0xFEC0011B = 0;  // PCM out: stopped
    *(volatile UCHAR *)0xFEC0017B = 0;  // S/PDIF out: stopped
    *(volatile ULONG *)0xFD000140 = 0; // NV2A interrupts off
#if H720_BESPOKE && !H720_WATCHDOG
    {
        auto nv = [](ULONG offset) -> volatile ULONG & { return *(volatile ULONG *)(0xFD000000 + offset); };
        ULONG enable = nv(0x200);
        if ((enable & 0x1100) != 0) {
            bool fifoOn = (enable & 0x0100) != 0, graphOn = (enable & 0x1000) != 0;
            ULONG start = inl(0x8008);
            while ((fifoOn && nv(0x3244) != nv(0x3240)) || (graphOn && nv(0x400700) != 0)) {
                if (inl(0x8008) - start >= 337500)
                    break;
            }
            if (fifoOn) {
                nv(0x3220) = 0;
                nv(0x3200) = 0;
                nv(0x3250) = 0;
                nv(0x2500) = 0;
            }
            if (graphOn)
                nv(0x400720) = 0;
            nv(0x200) = enable & ~0x1100u;
            (void)nv(0x200);
            KeStallExecutionProcessor(10);
            nv(0x200) = enable;
            (void)nv(0x200);
            nv(0x100) = 0xFFFFFFFFu;
            if (graphOn)
                nv(0x400100) = 0xFFFFFFFFu;
            if (fifoOn)
                nv(0x2100) = 0xFFFFFFFFu;
            if ((nv(0x200) & 0x1000) && nv(0x400700) != 0)
                HalReturnToFirmware(4);
        }
    }
#else
    if (!diagnostics::H720Hang.GpuOff) {
        // The GPU's graphics stop (H720 #780: the new title's start-up waits for PGRAPH 0x400700 = 0 for ever when the engine is left busy). The title's threads
        // are stopped, so nobody adds commands. In this order: (a) wait, 100 ms at most, until the command FIFO has run empty (DMA_GET 0x3244 = DMA_PUT 0x3240)
        // and the engine is idle; (b) the FIFO's pusher and puller off, as the error screens do (spec/oxos_internal/29 §3 step 2) and the stock graphics device's
        // teardown (spec/stock/29 §6); (c) the FIFO and graphics engines reset (PMC_ENABLE 0xFD000200 bits 8 and 12 off, then the old value back), as
        // QuiesceBusMasters does at a cold boot (spec/oxos_internal/10 §2 step 7.2), in every case: it is what helps when the engine is stuck and would never
        // drain. Only the scan-out (PCRTC, PRAMDAC) and the overlay stay. A block that is switched off is never touched (reading it can hang).
        auto &hang = diagnostics::H720Hang;
        auto nv = [](ULONG offset) -> volatile ULONG & { return *(volatile ULONG *)(0xFD000000 + offset); };
        ULONG enable = nv(0x200);
        hang.GpuPmcBefore = enable;
        if ((enable & 0x1100) != 0) {
            bool fifoOn = (enable & 0x0100) != 0, graphOn = (enable & 0x1000) != 0;
            if (graphOn)
                hang.GpuStBefore = nv(0x400700);
            ULONG start = inl(0x8008), waited = 0; // the ACPI PM timer, 3.375 MHz: 337500 ticks = 100 ms
            while ((fifoOn && nv(0x3244) != nv(0x3240)) || (graphOn && nv(0x400700) != 0)) {
                waited = inl(0x8008) - start;
                if (waited >= 337500)
                    break;
            }
            hang.GpuWaitTicks = waited;
            hang.GpuWaitOut = waited >= 337500;
            if (hang.GpuWaitOut && hang.GpuOuts < 255)
                hang.GpuOuts++;
            if (fifoOn) {
                hang.GpuDmaGet = nv(0x3244);
                hang.GpuDmaPut = nv(0x3240);
            }
            hang.GpuIntr[0] = nv(0x100);
            hang.GpuIntr[1] = graphOn ? nv(0x400100) : 0;
            hang.GpuIntr[2] = fifoOn ? nv(0x2100) : 0;
            if (fifoOn) {
                nv(0x3220) = 0; // the push buffer fetch (the pusher) off
                nv(0x3200) = 0; // CACHE1 access off
                nv(0x3250) = 0; // the puller off
                nv(0x2500) = 0; // no channel switches
            }
            if (graphOn)
                nv(0x400720) = 0; // the graphics engine's FIFO off
            nv(0x200) = enable & ~0x1100u;
            (void)nv(0x200);
            KeStallExecutionProcessor(10); // hold PFIFO/PGRAPH reset cleanly (matching NIC reset below)
            nv(0x200) = enable;
            (void)nv(0x200);
            nv(0x100) = 0xFFFFFFFFu;
            if (graphOn)
                nv(0x400100) = 0xFFFFFFFFu;
            if (fifoOn)
                nv(0x2100) = 0xFFFFFFFFu;
            hang.GpuRuns++;
            hang.GpuPmcAfter = nv(0x200);
            if (hang.GpuPmcAfter & 0x1000) {
                hang.GpuStAfter = nv(0x400700);
                if (hang.GpuStAfter != 0) {
#if H720_PROBE1 && H720_WATCHDOG
                    diagnostics::WdNoteColdReset('G', hang.GpuStAfter, hang.GpuIntr[1]); HalReturnToFirmware(4); // #1053: escalate wedged PGRAPH
#else
                    HalReturnToFirmware(4); // PGRAPH still wedged after PMC_ENABLE reset: escalate to cold reset
#endif
                }
            }
        } else {
            hang.GpuPmcAfter = nv(0x200);
        }
        diagnostics::BootStep(diagnostics::STEP_QUIESCE_GPU);
    }
#endif
    // NIC (spec/oxos_internal/25 §7): transmitter and receiver off, then the descriptor engine reset and the card left as the 2BL leaves it at a cold boot
    // (shared/network/network_card.h ResetCard). A receiver left on writes every frame the network sends into the receive buffers of the title that just ended,
    // memory the next title is given. The engine's place in each ring survives a title driver's own reset (TxRxControl 0x10 alone): the next title starts
    // its ring at entry 0 while the card fills entry N, and its network never sees a frame (2026-11-28, spec 25 §7.1).
    auto nic = [](ULONG offset) -> volatile ULONG & { return *(volatile ULONG *)(0xFEF00000 + offset); };
    nic(0x084) = 0; // NvTxControl
    nic(0x094) = 0; // NvRxControl
    for (int i = 0; i < 100000 && (nic(0x098) & 1); i++) {
        // Wait for a frame being received to finish (NvRxStatus busy; bounded).
    }
    nic(0x144) = 0x14; // NvTxRxControl: reset, with bit 2 (the ring positions go back to entry 0 only with it)
    (void)nic(0x144);
    KeStallExecutionProcessor(10);
    nic(0x144) = 0x04;
    nic(0x104) = 0;     // NvRxRing
    nic(0x100) = 0;     // NvTxRing
    nic(0x188) = 0;     // NvAdapterControl
    nic(0x004) = 0;     // NvIrqMask
    nic(0x000) = 0x1FF; // NvIrqStatus: every pending cause acknowledged
    diagnostics::BootStep(diagnostics::STEP_QUIESCE_DONE);
}

// A power cycle through the SMC (register 0x02 = 0x40, the SMC's power-cycle command, xboxdevwiki "PIC"), so the next boot is a cold one: the in-game
// reset's reboot (spec/oxos_internal/22 §6), now the kernel's last resort and oxos_console_reset(OXOS_RESET_COLD). A reset (0x02 = 1, then port 0xCF9) while a
// title is using the GPU left most of the X-codes' GPU and memory set-up undone at the next boot (spec/oxos_internal/22 §5). The SMBus is polled, so this works
// at any IRQL. If the SMC does not cut the power within two seconds, the reference reset follows.
void PowerCycle() {
    filesystems::HDDFSPublishAll(1000); // a title's growing files keep their tail (#790); bounded: the sweeper does the work, this waits at most 1 s
    ide::SettleDisk(true); // the drive's write cache is lost with the power
    for (int i = 0; i < 5 && !NT_SUCCESS(HalWriteSMBusValue(SMC_ADDRESS, 0x02, FALSE, 0x40)); i++) {
        // Retry until the SMC accepts the power cycle (up to five tries).
    }
    for (ULONG ms = 0; ms < 2000; ms++)
        KeStallExecutionProcessor(1000);
    HalReturnToFirmware(1);
}

// oxos_console_reset (spec/oxos_internal/34 §7.3): 1 powers the console off and on (PowerCycle), 2 resets it through the SMC. Returns only on failure.
NTSTATUS ResetConsole(ULONG Kind) {
    if (Kind != 1 && Kind != 2)
        return (NTSTATUS)0xC000000D; // STATUS_INVALID_PARAMETER
    if (InterlockedExchange(&ConsoleStopping, 1))
        return (NTSTATUS)0x80000011; // STATUS_DEVICE_BUSY
    XK_SERIAL("reset: an extension asks for a %s\n", Kind == 1 ? "power cycle" : "reset");
    if (Kind == 1)
        PowerCycle();
    HalReturnToFirmware(1);
    return (NTSTATUS)0xC0000001; // STATUS_UNSUCCESSFUL: not reached
}

// Routine 2 (quick reboot) runs the shutdown notifications and re-enters the kernel; every other routine resets at once: 4 (fatal error) first leaves scratch 2
// for the next boot (spec/stock/12 §2).
XK_PERSIST volatile ULONG H720FwLast[2];

XBAPI void NTAPI HalReturnToFirmware(ULONG Routine) {
    H720FwLast[0] = Routine;
    H720FwLast[1] = (ULONG)__builtin_return_address(0);
    XK_SERIAL("firmware: HalReturnToFirmware(%lu) from %p\n", Routine, __builtin_return_address(0));
#if XK_DEBUG_SERIAL
#endif
#if H720_PROBE1 && H720_WATCHDOG
    if (Routine != 2) {
        ULONG caller = (ULONG)__builtin_return_address(0);
        if (!diagnostics::WdIsInHandoff()) diagnostics::WdNoteColdReset('F', Routine, caller);
        if (diagnostics::WdIsArmed() && !diagnostics::WdIsInHandoff()) {
            ULONG esp;
            __asm__ volatile("mov %%esp, %0" : "=r"(esp));
            diagnostics::WdHandoff(WD_CAUSE_FW_RET, Routine, caller, esp, 0, 0);
        }
    }
#endif
    if (Routine != 2) {
        if (Routine == 1) // not a fatal error (4): the scheduler and the file system are not trusted then
            filesystems::HDDFSPublishAll(1000); // growing files whose size waits for its publish (#790): the sweeper publishes, this waits at most 1 s
        ide::SettleDisk(true); // a write in flight finishes, the drive's cache is flushed (only if something was written)
#if !H720_PROBE1
        if (Routine == 4)
            HalWriteSMBusValue(SMC_ADDRESS, SMC_SCRATCH, FALSE, 2);
#endif
        // OXOS: the SMC's reset alone, and port 0xCF9 only if the SMC has not reset the console within two seconds. The reference writes 0xCF9 right after the
        // SMC request: the chipset then restarts and runs the X-codes at once, and the SMC's reset, which arrives later over the SMBus, can undo their GPU and
        // memory set-up (1 warm reboot in 10 on the 1.4 test console: every X-code setting at its power-on value, the next boot stopped; spec/oxos_internal/22
        // §7). The SMBus is polled, so the request works at any IRQL.
        for (int i = 0; i < 5 && !NT_SUCCESS(HalWriteSMBusValue(SMC_ADDRESS, SMC_RESET, FALSE, 1)); i++) {
            // Retry until the SMC accepts the reset (up to five tries).
        }
        for (ULONG ms = 0; ms < 2000; ms++)
            KeStallExecutionProcessor(1000);
        outb(0xCF9, 0x0E); // full reset through the reset control register
        for (;;) {
            // Wait for the reset to take the console down.
        }
    }
#if H720_PROBE1 && H720_WATCHDOG
    // Intentional quick reboot (Save Transfer RESTART TO APPLY, xbx relaunch, or L4 rl_kexec):
    // disarm H7HB so shutdown notifications cannot trip the hang timer; when no L4 packet is pending
    // (H720H7Rb[3] bit 1 == 0), clear fault state so the next boot never shows a false crash banner.
    diagnostics::H720WdHb.flags = (wd_u8)(diagnostics::H720WdHb.flags & ~WD_HB_F_ARMED);
    if (!diagnostics::WdIsInHandoff() && (diagnostics::H720H7Rb[0] != WD_RB_MAGIC || !(diagnostics::H720H7Rb[3] & 2u))) {
        wd_rb_mark_healthy(&diagnostics::H720WdRb);
        diagnostics::H720H7Rb[0] = 0u;
        __asm__ volatile("" ::: "memory");
        diagnostics::H720H7Rb[1] = 0u; diagnostics::H720H7Rb[2] = 0u; diagnostics::H720H7Rb[3] = 1u;
        __asm__ volatile("" ::: "memory");
        diagnostics::H720H7Rb[0] = WD_RB_MAGIC;
    }
#endif
    // The kernel extensions' exit event, their threads' end and Unload (spec/oxos_internal/34 §4.3).
    diagnostics::BootMarksResume();
    diagnostics::BootStep(diagnostics::STEP_SHUT_BEGIN);
    extensions::TitleExiting();
    diagnostics::BootStep(diagnostics::STEP_SHUT_EXT);
    titles::SuspendTitleThreadsForShutdown();
    diagnostics::BootStep(diagnostics::STEP_SHUT_SUSPENDED);
    filesystems::HDDFSPublishAll(1000); // the title's threads are stopped (outside the lock: it is held in a critical region): its open files keep what they wrote
    RunShutdownNotifications();
    ide::SettleDisk(false); // the restarted kernel hands the title's buffers out again: a write still reading them must be over first
    diagnostics::BootStep(diagnostics::STEP_SHUT_DONE);
    KiQuickReboot();
}

// --- SMC events (spec/stock/12 §4). The SMC raises EXTSMI# (ACPI GPE0 bit 1) on the SCI, IRQ 12. The reference runs an
// asynchronous SMBus state machine; ours runs the same register writes in a DPC (SmcDpcRoutine).

constexpr UCHAR SMC_AV_PACK = 0x04, SMC_SHUTDOWN_NOTICE = 0x0B, SMC_TRAY_EJECT = 0x0C, SMC_OS_RESPONSE = 0x0D, SMC_INTERRUPT_REASON = 0x11,
                SMC_RESET_ON_EJECT = 0x19;
volatile ULONG SmcEventCount, SmcLastReason, SciCount; // diagnostics (boot tests)
// These two survive quick reboots, as in the reference (its STICKY section, 0x8003AFEC and 0x8003AFE8): a title started from the dashboard still knows the
// cold-boot AV pack (re-plugging the same cable must not reset) and counts as a running title for eject and tray events even before its image is loaded.
XK_PERSIST static ULONG BootAvPack = 7;            // AV pack at cold boot (7 = none)
XK_PERSIST static volatile BOOLEAN SmcEventsArmed; // set once the first image is loaded; never cleared

// An eject handled before the first image is loaded: a title launch is refused.
static volatile BOOLEAN EjectBeforeLaunch;

// The SMC DPC, queued by the SCI interrupt for SMC events, or with a shutdown or reset write (register, value) to make.
static volatile UCHAR RequestRegister, RequestValue;
static KDPC SmcDpc;
static KTIMER SmcRetryTimer; // the SMBus was in use when the DPC ran
static KINTERRUPT SciInterrupt;

static void WriteSmc(UCHAR Register, ULONG Value) {
    ULONG v = Value;
    for (int i = 0; i < 8 && !NT_SUCCESS(SMBusTransaction(SMC_ADDRESS, Register, 1, false, &v)); i++) {
        // #1499: bounded retry while SmcDpc holds SMBusLock (never spin forever at DISPATCH_LEVEL)
    }
}

// Cold boot only (start-up's !quick call): boot-only code, freed before the first title (spec/oxos_internal/18 §2).
#pragma code_seg(".xkb")

// Cold boot (the reference's 0x80054f2d): AV pack, events pending from before the kernel, the scratch register. HandedOver: a kernel from disk
// (spec/oxos_internal/54 §4), whose BootFlags came with the hand-over record: the flashed kernel already took the SMC's events and scratch bits, opened the
// tray for an eject-button power-on and wrote the scratch register.
void InitSmcColdBoot(bool HandedOver) {
    ULONG v;
#if H720_PROBE1
    // Start immediately at the 40% minimum floor (SMC duty 20/50, manual mode 1) until the 2 s ThermalDpc curve takes over.
    for (int i = 0; i < 5 && !NT_SUCCESS(HalWriteSMBusValue(SMC_ADDRESS, SMC_FAN_SPEED, FALSE, 20)); i++) {
    }
    for (int i = 0; i < 5 && !NT_SUCCESS(HalWriteSMBusValue(SMC_ADDRESS, SMC_FAN_MODE, FALSE, 1)); i++) {
    }
#endif
    if (NT_SUCCESS(HalReadSMBusValue(SMC_ADDRESS, SMC_AV_PACK, FALSE, &v)))
        BootAvPack = v & 7;
    if (HandedOver) {
        if (BootFlags & 0x40)
            CurrentTrayState = 0x20;
        return;
    }
    bool eject = false;
    if (NT_SUCCESS(HalReadSMBusValue(SMC_ADDRESS, SMC_INTERRUPT_REASON, FALSE, &v))) {
        eject = v & 0x20;
        if (v & 0x24)
            HalWriteSMBusValue(SMC_ADDRESS, SMC_OS_RESPONSE, FALSE, 4);
    }
    ULONG scratch = 0;
    if (NT_SUCCESS(HalReadSMBusValue(SMC_ADDRESS, SMC_SCRATCH, FALSE, &scratch)) && (scratch & 1))
        eject = true;
    HalWriteSMCScratchRegister(4);
    if (scratch & 4)
        BootFlags |= 0x10;
    if (scratch & 2)
        BootFlags |= 0x20; // the previous boot ended in a fatal error
    if (scratch & 8)
        BootFlags |= 0x80;
    if (eject) {
        BootFlags |= 0x48;
        HalWriteSMBusValue(SMC_ADDRESS, SMC_RESET_ON_EJECT, FALSE, 1);
        HalWriteSMBusValue(SMC_ADDRESS, SMC_TRAY_EJECT, FALSE, 0); // open the tray
        CurrentTrayState = 0x20;
    }
}

#pragma code_seg()

// Final step of every SMC-driven shutdown or reset (the reference's 0x80014867 chain).
// #790: this runs in the SMC's DPC, where no thread (the sweeper) can run, so a growing file's pending size is not published here: a power-off by the power
// button or the eject reset loses the tail the entries do not name, at most GrowMs (2 s) plus the sweeper's 500 ms of writing. No damage (hddfs.h, growing files).
[[noreturn]] static void SmcShutdown(UCHAR Register, UCHAR Value) {
    ShutdownPending = 1;
    { ULONG one = 1; SMBusTransaction(SMC_ADDRESS, SMC_SHUTDOWN_NOTICE, 1, false, &one); }
    outb(0x80D3, 5);
    if ((Register == SMC_OS_RESPONSE && Value == 1) || (Register == SMC_RESET && Value == 0x80)) {
        // Powering off: flush the disk cache and spin it down first, then give it 125 ms.
        ide::SettleDisk(false); // a write in flight finishes first (the flush below would be ignored while the drive is busy)
        outb(0x1F6, 0xA0);
        outb(0x1F7, 0xE7); // FLUSH CACHE
        for (ULONG i = 0; i < 1000000 && (inb(0x3F6) & 0x80); i++)
            KeStallExecutionProcessor(1);
        outb(0x1F7, 0xE0); // STANDBY IMMEDIATE
        KeStallExecutionProcessor(125000);
    }
    WriteSmc(Register, Value);
    for (;;)
        __asm__ volatile("sti; hlt");
}

static void RequestSmc(UCHAR Register, UCHAR Value) {
    ShutdownPending = 1;
    RequestRegister = Register;
    RequestValue = Value;
    KeInsertQueueDpc(&SmcDpc, nullptr, nullptr);
}

XBAPI void NTAPI HalInitiateShutdown() {
    RequestSmc(SMC_RESET, 0x80); // power off
}

void HandleSmcEvents(ULONG reason) {
    bool manufacturing = titles::ConsoleGameRegion & 0x80000000;
    if (reason & 0x01) { // power button
#if H720_PROBE1 && H720_WATCHDOG
        diagnostics::WdNoteColdReset('P', reason, 0);
#endif
        WriteSmc(SMC_OS_RESPONSE, 2);
        SmcShutdown(SMC_OS_RESPONSE, 1);
    }
    if ((reason & 0x10) && !manufacturing) // AV pack removed: outputs off
        video::SmcSetOutputs(false);
    if ((reason & 0x08) && !manufacturing) { // AV pack inserted: a different kind needs a reset
        ULONG v = 0;
        if (NT_SUCCESS(SMBusTransaction(SMC_ADDRESS, SMC_AV_PACK, 1, true, &v)) && (v & 7) != 7) {
            if ((v & 7) != BootAvPack) {
#if H720_PROBE1 && H720_WATCHDOG
                diagnostics::WdNoteColdReset('S', reason, BootAvPack | ((v & 7) << 8));
                if (diagnostics::WdIsArmed() && !diagnostics::WdIsInHandoff())
                    diagnostics::WdHandoff(WD_CAUSE_SMC, reason, (ULONG)__builtin_return_address(0), 0, BootAvPack, v & 7);
#else
                SmcShutdown(SMC_RESET, 1);
#endif
            }
            video::SmcSetOutputs(true);
        }
    }
    if (reason & 0x20) { // eject button
        TrayStateChanges = TrayStateChanges + 1;
        CurrentTrayState = 0x20;
        WriteSmc(SMC_OS_RESPONSE, 4);
        if (!(BootFlags & 8)) {
            if (SmcEventsArmed) { // a title is running: reboot, and open the tray during the next boot
#if H720_PROBE1 && H720_WATCHDOG
                diagnostics::WdNoteColdReset('S', reason, SmcEventCount);
                if (diagnostics::WdIsArmed() && !diagnostics::WdIsInHandoff())
                    diagnostics::WdHandoff(WD_CAUSE_SMC, reason, (ULONG)__builtin_return_address(0), 0, BootAvPack, SmcEventCount);
#else
                WriteSmc(SMC_SCRATCH, SmcScratch | 1);
                SmcShutdown(SMC_RESET, 1);
#endif
            }
            BootFlags |= 0x48;
            EjectBeforeLaunch = TRUE;
            WriteSmc(SMC_RESET_ON_EJECT, 1);
        }
        WriteSmc(SMC_TRAY_EJECT, 0);
    }
    if (reason & 0x04) { // tray closed (new media)
        CurrentTrayState = 0xFFFFFFFF;
        TrayStateChanges = TrayStateChanges + 1;
        titles::TitleDiscAuthenticated = 0;
        titles::DiscTitleId = 0;
        if (!(BootFlags & 8) && SmcEventsArmed) {
#if H720_PROBE1 && H720_WATCHDOG
            diagnostics::WdNoteColdReset('S', reason, SmcEventCount);
            if (diagnostics::WdIsArmed() && !diagnostics::WdIsInHandoff())
                diagnostics::WdHandoff(WD_CAUSE_SMC, reason, (ULONG)__builtin_return_address(0), 0, BootAvPack, SmcEventCount);
#else
            SmcShutdown(SMC_OS_RESPONSE, 8);
#endif
        }
        WriteSmc(SMC_OS_RESPONSE, 4);
        if (!(BootFlags & 8)) {
            BootFlags |= 8;
            EjectBeforeLaunch = TRUE;
            WriteSmc(SMC_RESET_ON_EJECT, 1);
        }
    }
    if (reason & 0x40) { // tray opening
        TrayStateChanges = TrayStateChanges + 1;
        CurrentTrayState = 0;
    }
    if (reason & 0x02) { // tray state changed: read it from the SMC again
        TrayStateChanges = TrayStateChanges + 1;
        CurrentTrayState = 0xFFFFFFFF;
    }
}

// SMC events and shutdown requests run in a DPC, as the reference's (no thread: its stack would cost the title 3 pages, spec/stock/09 §7). The SMBus is polled,
// so it works at DISPATCH_LEVEL; when a passive-level caller is in the middle of a transaction (its lock is taken), the DPC tries again 1 ms later.
static void NTAPI SmcDpcRoutine(PKDPC, PVOID, PVOID, PVOID) {
    AcquireSMBus(); // initialises the lock on first use; no wait at DISPATCH_LEVEL
    if (!SMBusLock.Header.SignalState) {
        LARGE_INTEGER due;
        due.QuadPart = -10000;
        KeSetTimer(&SmcRetryTimer, due, &SmcDpc);
        return;
    }
    KeResetEvent(&SMBusLock);
    if (RequestRegister)
        SmcShutdown(RequestRegister, RequestValue);
    ULONG reason = 0;
    if (NT_SUCCESS(SMBusTransaction(SMC_ADDRESS, SMC_INTERRUPT_REASON, 1, true, &reason))) {
        SmcLastReason = reason;
        SmcEventCount = SmcEventCount + 1;
        XK_SERIAL("smc: event %#lx\n", reason);
        HandleSmcEvents(reason);
    }
    core::SignalEvent(&SMBusLock);
}

#if H720_PROBE1
static void NTAPI ThermalDpcRoutine(PKDPC, PVOID, PVOID, PVOID) {
    if (ShutdownPending || ConsoleStopping)
        return;
    if (!SMBusLockReady)
        AcquireSMBus();
    if (!SMBusLock.Header.SignalState) {
        H720Thermal.BusySkips++;
        return;
    }
    KeResetEvent(&SMBusLock);
    auto &b = H720Thermal;
    ULONG cpu = 0, board = 0, fan = 0;
    UCHAR tAddr = ThermalUseAdm ? ADM1032_ADDRESS : SMC_ADDRESS;
    UCHAR rCpu = ThermalUseAdm ? ADM1032_CPU_TEMP : SMC_CPU_TEMP;
    UCHAR rBoard = ThermalUseAdm ? ADM1032_BOARD_TEMP : SMC_BOARD_TEMP;
    bool ok = NT_SUCCESS(SMBusTransaction(tAddr, rCpu, 1, true, &cpu)) && NT_SUCCESS(SMBusTransaction(tAddr, rBoard, 1, true, &board));
    bool fanOk = NT_SUCCESS(SMBusTransaction(SMC_ADDRESS, SMC_FAN_READBACK, 1, true, &fan));
    if (ok && cpu >= 10 && cpu <= 115 && board >= 10 && board <= 100) {
        b.CpuC = (UCHAR)cpu;
        b.BoardC = (UCHAR)board;
        b.ConsecErrs = 0;
        b.Flags |= 1u;
        if (b.CpuC > b.PeakCpuC)
            b.PeakCpuC = b.CpuC;
        if (b.BoardC > b.PeakBoardC)
            b.PeakBoardC = b.BoardC;
    } else {
        b.SmbErrors++;
        if (b.ConsecErrs < 255)
            b.ConsecErrs++;
    }
    if (fanOk && fan <= 50)
        b.FanRead = (UCHAR)fan;
    // Poll ATA SMART temp every 30 s (15 ticks) plus first tick (or retry after busy_skip), while not unsupported or disabled by errors.
    if (b.SmartState != 2 && b.SmartState != 3 && (b.Samples == 0 || b.SmartState == 4 || (b.Samples % 15u) == 0)) {
        UCHAR hdd = 0;
        UCHAR st = ide::ReadSmartTempIfIdle(&hdd);
        if (st == 1) {
            b.SmartState = 1;
            b.HddC = hdd;
            b.SmartSamples++;
            b.Flags |= 2u;
            if (hdd > b.PeakHddC)
                b.PeakHddC = hdd;
        } else if (st == 3) {
            b.SmartFails++;
            b.SmartState = b.SmartFails >= 2 ? 3 : 0; // retry once, then fail-closed for rest of boot
        } else {
            b.SmartState = st; // 2 = unsupported, 4 = busy_skip (retries next 2 s tick)
        }
    }
    if (b.Mode == 0) {
        if (!ThermalAutoSent) {
            ULONG z = 0;
            if (NT_SUCCESS(SMBusTransaction(SMC_ADDRESS, SMC_FAN_MODE, 1, false, &z)))
                ThermalAutoSent = 1;
        }
    } else {
        ThermalAutoSent = 0;
        UCHAR duty = ThermalComputeDuty(b, b.CpuC, b.BoardC, b.HddC);
        b.FanCmd = duty;
        if (duty > b.PeakFanCmd)
            b.PeakFanCmd = duty;
        if (duty != ThermalLastWritten || (b.Samples % 15u) == 0) {
            ULONG dv = duty, mv = 1;
            if (NT_SUCCESS(SMBusTransaction(SMC_ADDRESS, SMC_FAN_SPEED, 1, false, &dv)) &&
                NT_SUCCESS(SMBusTransaction(SMC_ADDRESS, SMC_FAN_MODE, 1, false, &mv)))
                ThermalLastWritten = duty;
        }
    }
    b.Samples++;
    core::SignalEvent(&SMBusLock);
}
#endif

// SCI: the PM timer overflow (folded into the performance counter) and the SMC's GPE.
static BOOLEAN NTAPI SciService(PKINTERRUPT, PVOID) {
    BOOLEAN handled = FALSE;
    SciCount = SciCount + 1;
    if (inw(0x8000) & 1) {
        outw(0x8000, 1);
        core::PerfCounterOverflow();
        handled = TRUE;
    }
    if (inw(0x8020) & 2) {
        outw(0x8020, 2);
        KeInsertQueueDpc(&SmcDpc, nullptr, nullptr);
        handled = TRUE;
    }
    return handled;
}

void StartSmcEvents() {
    KeInitializeDpc(&SmcDpc, SmcDpcRoutine, nullptr);
    KeInitializeTimerEx(&SmcRetryTimer, NotificationTimer);
    KIRQL irql;
    ULONG vector = HalGetInterruptVector(12, &irql);
    KeInitializeInterrupt(&SciInterrupt, SciService, nullptr, vector, irql, LevelSensitive, TRUE);
    KeConnectInterrupt(&SciInterrupt);
#if H720_PROBE1
    auto &b = H720Thermal;
    if (b.Magic != H720_THERMAL_MAGIC || b.Size != sizeof(b)) {
        memset(&b, 0, sizeof(b));
        b.Magic = H720_THERMAL_MAGIC;
        b.Size = sizeof(b);
        b.TargetCpuC = 60;
        b.TargetBoardC = 55;
        b.TargetHddC = 50;
        b.FloorDuty = 20; // 40%
        b.Mode = 1;
    }
    // Probe ADM1032 (0x98, rev 1.0-1.5) once at PASSIVE_LEVEL for independent CPU (0x01) vs board (0x00) sensors; fall back to SMC 0x20 (0x09/0x0A) on rev 1.6.
    ULONG pCpu = 0, pBoard = 0;
    if (NT_SUCCESS(HalReadSMBusValue(ADM1032_ADDRESS, ADM1032_CPU_TEMP, FALSE, &pCpu)) &&
        NT_SUCCESS(HalReadSMBusValue(ADM1032_ADDRESS, ADM1032_BOARD_TEMP, FALSE, &pBoard)) && pCpu >= 10 && pCpu <= 115 && pBoard >= 10 && pBoard <= 100) {
        ThermalUseAdm = 1;
        b.Flags |= 8u;
    } else {
        ThermalUseAdm = 0;
        b.Flags &= ~8u;
    }
    ThermalLastWritten = 0;
    ThermalAutoSent = 0;
    KeInitializeDpc(&ThermalDpc, ThermalDpcRoutine, nullptr);
    KeInitializeTimerEx(&ThermalTimer, NotificationTimer);
    LARGE_INTEGER due;
    due.QuadPart = -20000000LL; // 2 s periodic thermal control
    KeSetTimerEx(&ThermalTimer, due, 2000, &ThermalDpc);
#endif
}

// The XBE loader, after the image is in memory (the reference's 0x80014cc9): from now on an eject resets. The dashboard turns the SMC's own reset-on-eject off
// on cold boot. Returns TRUE when an eject was handled before this launch (a disc title must then not start).
BOOLEAN ArmSmcEvents(BOOLEAN Dashboard) {
    SmcEventsArmed = TRUE;
    if (!KiQuickRebootFlag && Dashboard && !(BootFlags & 8)) {
        BootFlags |= 8;
        HalWriteSMBusValue(SMC_ADDRESS, SMC_RESET_ON_EJECT, FALSE, 1);
    }
    return EjectBeforeLaunch;
}

} // namespace xk::hardware::chipset
