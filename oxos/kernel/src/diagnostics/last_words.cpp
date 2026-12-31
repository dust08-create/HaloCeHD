// Last words: a record in CMOS that survives a power cycle (a serial build prints it at the next boot). CMOS bytes 0x70-0x7F (free; 0x10-0x6F and 0x80-0xFF
// hold the clock signature): 'X', vector, EIP, MCG_STATUS low, bank 1 status low and high; or 'B' and a bug check.
#include <diagnostics/diagnostics.h>
#include <arch/arch.h>
#include <hardware/chipset/chipset.h>
#if H720_PROBE1
#include <hardware/ide/ide.h>
#include <core/core.h>
#include <memory/memory.h>
#include <runtime/runtime.h>
#include <titles/titles.h>
#endif

namespace xk::diagnostics {

#if !H720_BESPOKE || H720_WATCHDOG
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
#endif // !H720_BESPOKE || H720_WATCHDOG

// --- Watchdog #763 Slice 1: L0 Recovery Block (XK_PERSIST) + L1 OXOS-native handoff.
// Dev/playtest only (H720_WATCHDOG=1); omitted from release builds (#763 / D-arch-305 update 2026-12-19).
#if H720_WATCHDOG
XK_PERSIST wd_rb_t H720WdRb;

#if H720_PROBE1
XK_PERSIST char H720WdRelaunchPath[160];
XK_PERSIST static char WdLastFolder[160];
XK_PERSIST static ULONG WdLastFolderLen;
static ULONG WdFolderLen;
static volatile ULONG WdInHandoff;
volatile ULONG WdOomCaller, WdOomBytes, WdOomCount;

void WdNoteOom(ULONG Caller, ULONG Bytes) {
    WdOomCaller = Caller;
    WdOomBytes = Bytes;
    WdOomCount = WdOomCount + 1;
}

void WdNoteTitleLoaded(ULONG FolderLength) {
    WdFolderLen = FolderLength;
    const char *src = XeImageFileName.Buffer;
    ULONG n = XeImageFileName.Length;
    if (src && FolderLength && FolderLength <= n && FolderLength < sizeof(WdLastFolder) - 16) {
        memcpy(WdLastFolder, src, FolderLength);
        WdLastFolder[FolderLength] = 0;
        WdLastFolderLen = FolderLength;
    }
}

bool WdFallbackPath(char *Out, ULONG Cap, ULONG *FolderLen) {
    static const char def[] = "\\default.xbe";
    if (!Out || !WdLastFolderLen || WdLastFolderLen + sizeof(def) > Cap)
        return false;
    memcpy(Out, WdLastFolder, WdLastFolderLen);
    memcpy(Out + WdLastFolderLen, def, sizeof(def));
    if (FolderLen)
        *FolderLen = WdLastFolderLen;
    return true;
}

void WdArmForTitle() {
    wd_rb_boot_enter(&H720WdRb, WD_FLAG_ARMED);
    ULONG flags = save_flags_cli();
    // #1476 Hole #1: arm H7HB immediately with 12 s LOAD limit before CallTitleEntry()
    // and clear stale WD_HB_F_LATCHED (WdBuildFullPacket already saved prior hang in H7PK).
    WdHbArmEarly(&H720WdHb, core::WatchdogNowTicks(), (wd_u32)(ULONG)KeGetCurrentThread(), 1);
    restore_flags(flags);
}

void WdSetStage(ULONG Stage) {
    wd_rb_set_stage(&H720WdRb, (wd_u8)Stage);
}

bool WdIsArmed() {
    return wd_rb_valid(&H720WdRb) && (H720WdRb.flags & WD_FLAG_ARMED) != 0;
}

bool WdIsInHandoff() {
    return WdInHandoff != 0;
}

void WdNoteColdReset(UCHAR Kind, ULONG Code, ULONG Eip) {
    hardware::chipset::WriteCmos(0x61, Kind);
    hardware::chipset::WriteCmos(0x62, (UCHAR)Code);
    CmosPut32(0x63, Eip);
    hardware::chipset::WriteCmos(0x67, (UCHAR)(Code >> 8));
}

static ULONG WdCrc32(const UCHAR *p, ULONG start, ULONG end) {
    ULONG crc = 0xFFFFFFFFu;
    for (ULONG i = start; i < end; i++) {
        crc ^= p[i];
        for (int b = 0; b < 8; b++)
            crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return crc ^ 0xFFFFFFFFu;
}

static bool WdReadable(ULONG va, ULONG n) {
    if (va < 0x10000u || va + n < va)
        return false;
    if (!MmIsAddressValid((PVOID)va))
        return false;
    if (((va + n - 1u) ^ va) & ~0xFFFu)
        return MmIsAddressValid((PVOID)(va + n - 1u)) != FALSE;
    return true;
}

static void WdPut32(UCHAR *b, ULONG off, ULONG v) { memcpy(b + off, &v, 4); }
static void WdPut16(UCHAR *b, ULONG off, USHORT v) { memcpy(b + off, &v, 2); }

// Populate full 1,536 B H7PK inside H720H7Pk (export 451) at fault time so real GPRs,
// stack dwords, NV2A/APU/NIC/free-RAM state, and live Halo map/crumbs/coords survive warm reboot.
static void WdBuildFullPacket(ULONG Cause, ULONG Code, const WdFaultRegs *R, ULONG Cr2, ULONG Extra,
                              bool haveEp, wd_u32 epFlag, wd_u32 epSeq) {
    // Snapshot any registered live game context from H720H7Pk + WD_GAME_CTX_OFF before clearing body.
    wd_game_ctx_t gctx = {};
    bool hasCtx = false;
    auto *regCtx = (wd_game_ctx_t *)(H720H7Pk + WD_GAME_CTX_OFF);
    if (regCtx->magic == WD_GAME_CTX_MAGIC && regCtx->version == WD_GAME_CTX_VER) {
        memcpy(&gctx, regCtx, sizeof(gctx));
        hasCtx = true;
    }
    regCtx->magic = 0u; // consume so next boot must register fresh addresses

    // Zero persist header + 1,536 B packet (bytes 0x000..0x60F); leaves 0x610..0x7FF untouched.
    memset(H720H7Pk, 0, 0x610);
    UCHAR *rec = H720H7Pk + 0x010;
    UCHAR *ext = H720H7Pk + 0x410;

    ULONG cr0, cr3, tscLo;
    __asm__ volatile("mov %%cr0, %0" : "=r"(cr0));
    __asm__ volatile("mov %%cr3, %0" : "=r"(cr3));
    __asm__ volatile("rdtsc" : "=a"(tscLo) :: "edx");

    WdPut32(rec, 0x00C, H720WdRb.flags);
    WdPut32(rec, 0x010, Cause);
    WdPut32(rec, 0x014, R->Vector ? R->Vector : Code);
    WdPut32(rec, 0x018, R->ErrCode ? R->ErrCode : Extra);
    WdPut32(rec, 0x01C, H720WdRb.boot_id);
    WdPut32(rec, 0x020, KeTickCount);
    if (hasCtx && gctx.build_tag[0])
        memcpy(rec + 0x024, gctx.build_tag, 16);
    else
        memcpy(rec + 0x024, "OXOS-WD", 8);
    rec[0x033] = 0;

    // Full x86 registers (0x034..0x073)
    WdPut32(rec, 0x034, R->Eax); WdPut32(rec, 0x038, R->Ebx); WdPut32(rec, 0x03C, R->Ecx); WdPut32(rec, 0x040, R->Edx);
    WdPut32(rec, 0x044, R->Esi); WdPut32(rec, 0x048, R->Edi); WdPut32(rec, 0x04C, R->Ebp); WdPut32(rec, 0x050, R->Esp);
    WdPut32(rec, 0x054, R->Eip); WdPut32(rec, 0x058, R->EFlags);
    WdPut32(rec, 0x05C, cr0);    WdPut32(rec, 0x060, Cr2);    WdPut32(rec, 0x064, cr3);
    WdPut16(rec, 0x068, R->Cs);  WdPut16(rec, 0x06A, R->Ss);  WdPut16(rec, 0x06C, R->Ds);
    WdPut16(rec, 0x06E, R->Es);  WdPut16(rec, 0x070, R->Fs);  WdPut16(rec, 0x072, R->Gs);

    // telem[8] (0x074..0x093)
    ULONG frame = H720WdRb.frame, dvMem = 0, crumbHead = 0;
    if (hasCtx && gctx.frame_va && WdReadable(gctx.frame_va, 4))
        frame = *(const volatile ULONG *)gctx.frame_va;
    if (hasCtx && gctx.dv_mem_va && WdReadable(gctx.dv_mem_va, 4))
        dvMem = *(const volatile ULONG *)gctx.dv_mem_va;
    if (hasCtx && gctx.crumb_head_va && WdReadable(gctx.crumb_head_va, 4))
        crumbHead = *(const volatile ULONG *)gctx.crumb_head_va;
    WdPut32(rec, 0x074, frame);
    WdPut32(rec, 0x078, H720WdRb.stage);
    WdPut32(rec, 0x07C, H720WdRb.fails);
    WdPut32(rec, 0x080, dvMem);
    WdPut32(rec, 0x084, WdOomCaller);
    WdPut32(rec, 0x088, tscLo);
    WdPut32(rec, 0x08C, crumbHead);
    WdPut32(rec, 0x090, WdOomCount);

    // Safe read-only HW + memory + SMC snapshot in nv2a[12] (0x094..0x0C3)
    ULONG pmc = *(const volatile ULONG *)0xFD000200u;
    WdPut32(rec, 0x094, (pmc & 0x0100u) ? *(const volatile ULONG *)0xFD003240u : 0u); // PFIFO_DMA_PUT
    WdPut32(rec, 0x098, (pmc & 0x0100u) ? *(const volatile ULONG *)0xFD003244u : 0u); // PFIFO_DMA_GET
    WdPut32(rec, 0x09C, (pmc & 0x0100u) ? *(const volatile ULONG *)0xFD002100u : 0u); // PFIFO_INTR
    WdPut32(rec, 0x0A0, (pmc & 0x1000u) ? *(const volatile ULONG *)0xFD400700u : 0u); // PGRAPH_STATUS
    WdPut32(rec, 0x0A4, (pmc & 0x1000u) ? *(const volatile ULONG *)0xFD400100u : 0u); // PGRAPH_INTR
    WdPut32(rec, 0x0A8, *(const volatile ULONG *)0xFD600800u);                        // PCRTC_START
    WdPut32(rec, 0x0AC, *(const volatile ULONG *)WD_EP_MMIO_EPRST);                   // NV_PAPU_EPRST
    WdPut32(rec, 0x0B0, haveEp ? epFlag : 0u);
    WdPut32(rec, 0x0B4, haveEp ? epSeq : 0u);
    WdPut32(rec, 0x0B8, ((*(const volatile ULONG *)0xFEF00094u & 0xFFFFu) << 16) |
                        (*(const volatile ULONG *)0xFEF00084u & 0xFFFFu));            // NIC RX|TX_CTL
    WdPut32(rec, 0x0BC, memory::AvailablePages);                                      // free RAM pages
    WdPut32(rec, 0x0C0, (hardware::chipset::SmcLastReason & 0xFFFFu) |
                        ((ULONG)KiPcr.Irql << 16) | ((WdOomCount & 0xFFu) << 24));

    // Prior-boot crumbs[16] oldest-first (0x0D0..0x1CF)
    if (hasCtx && gctx.crumbs_va && WdReadable(gctx.crumbs_va, 256)) {
        ULONG n = crumbHead < 16u ? crumbHead : 16u;
        for (ULONG i = 0; i < n; i++) {
            ULONG idx = (crumbHead - n + i) & 15u;
            memcpy(rec + 0x0D0 + i * 16u, (const UCHAR *)gctx.crumbs_va + idx * 16u, 16u);
        }
    }

    // Validated real stack[64] (0x1D0..0x2CF) + stack_valid_mask (0x0C8)
    ULONGLONG smask = 0;
    ULONG sbase = 0;
    if (Cause == WD_CAUSE_HANG && H720WdHb.magic == WD_HB_MAGIC) {
        wd_u32 ring[8];
        WdHbRingOrdered(&H720WdHb, ring);
        for (ULONG i = 0; i < 8; i++) {
            WdPut32(rec, 0x1D0 + i * 4u, ring[i]);
            smask |= (1ULL << i);
        }
        sbase = 8;
        ULONG per = H720WdHb.stage == WD_HB_STAGE_LOAD ? WD_HB_LOAD_MS : WD_HB_GAME_MS;
        WdPut32(rec, 0x2D0, H720WdHb.beat_tick);
        WdPut32(rec, 0x2D4, H720WdHb.beat_tick + H720WdHb.hang_ms);
        WdPut32(rec, 0x2D8, per);
    }
    ULONG sp = R->Esp & ~3u;
    for (ULONG i = sbase; i < 64u && sp >= 0x10000u; i++, sp += 4u) {
        if (!WdReadable(sp, 4u))
            break;
        WdPut32(rec, 0x1D0 + i * 4u, *(const volatile ULONG *)sp);
        smask |= (1ULL << i);
    }
    memcpy(rec + 0x0C8, &smask, 8);

    // #1473 / #1476: page-present-checked 16-byte faulting EIP opcode capture (H7CR 0x2DC..0x2EC).
    UCHAR eipLen = 0;
    for (ULONG i = 0; i < 16u; i++) {
        ULONG va = R->Eip + i;
        if (va < 0x10000u || va < R->Eip || !MmIsAddressValid((PVOID)va))
            break;
        rec[0x2DC + i] = *(const volatile UCHAR *)va;
        eipLen++;
    }
    rec[0x2EC] = eipLen;

    // Trailer H7CP (ext 0x000..0x1FF): live map_name, build_tag mirror, cam, bsp, gov, ft_last
    if (hasCtx && gctx.map_va && WdReadable(gctx.map_va, 32)) {
        const char *m = (const char *)gctx.map_va;
        ULONG k = 0;
        for (; k < 31u && m[k] >= ' ' && m[k] < 127; k++)
            ext[0x010 + k] = (UCHAR)m[k];
        ext[0x010 + k] = 0;
    }
    if (!ext[0x010])
        memcpy(ext + 0x010, "boot", 5);
    memcpy(ext + 0x030, rec + 0x024, 16); // exact build_tag mirror
    if (hasCtx && gctx.cam_va && WdReadable(gctx.cam_va, 0x2C)) {
        auto copyF3 = [&](ULONG src, ULONG dst) {
            for (ULONG i = 0; i < 3; i++) {
                ULONG bits = *(const volatile ULONG *)(src + i * 4u);
                if ((bits & 0x7F800000u) == 0x7F800000u)
                    bits = 0; // scrub NaN/Inf
                WdPut32(ext, dst + i * 4u, bits);
            }
        };
        copyF3(gctx.cam_va, 0x040);        // cam_pos
        copyF3(gctx.cam_va + 0x20u, 0x04C); // cam_fwd
    }
    ULONG bsp = H720WdRb.stage;
    if (hasCtx && gctx.bsp_va && WdReadable(gctx.bsp_va, 2))
        bsp = (ULONG)(LONG)*(const volatile SHORT *)gctx.bsp_va;
    WdPut32(ext, 0x078, bsp);
    WdPut32(ext, 0x07C, H720WdRb.flags);
    if (hasCtx && gctx.gov_lv_va && WdReadable(gctx.gov_lv_va, 6)) {
        const UCHAR *gl = (const UCHAR *)gctx.gov_lv_va;
        for (ULONG i = 0; i < 6; i++)
            WdPut32(ext, 0x080 + i * 4u, gl[i]);
    }
    if (hasCtx && gctx.gov_allow_va && WdReadable(gctx.gov_allow_va, 4))
        WdPut32(ext, 0x098, *(const volatile ULONG *)gctx.gov_allow_va);
    if (hasCtx && gctx.gov_res_va && WdReadable(gctx.gov_res_va, 4))
        WdPut32(ext, 0x09C, *(const volatile ULONG *)gctx.gov_res_va);
    if (hasCtx && gctx.pt_ft_va && gctx.pt_ft_n_va && WdReadable(gctx.pt_ft_n_va, 4) && WdReadable(gctx.pt_ft_va, 1024u * 6u)) {
        ULONG fn = *(const volatile ULONG *)gctx.pt_ft_n_va;
        ULONG cnt = fn < 16u ? fn : 16u;
        const USHORT *ft = (const USHORT *)gctx.pt_ft_va;
        for (ULONG i = 0; i < cnt; i++) {
            ULONG slot = (fn - cnt + i) & 1023u;
            WdPut32(ext, 0x0A0 + i * 4u, ft[slot * 3u] / 100u); // 10 us units -> ms
        }
    }

    // Seal H7CR, H7CP, report_id, persist header ('H7PK'), and H720H7Rb PKT_PEND flag.
    WdPut16(rec, 0x004, 1);
    WdPut16(rec, 0x006, 1024);
    ULONG rcrc = WdCrc32(rec, 0x010, 0x400);
    WdPut32(rec, 0x008, rcrc);
    WdPut32(rec, 0x000, 0x52433748u); // 'H7CR'

    WdPut16(ext, 0x004, 1);
    WdPut16(ext, 0x006, 512);
    ULONG ecrc = WdCrc32(ext, 0x010, 0x200);
    WdPut32(ext, 0x008, ecrc);
    WdPut32(ext, 0x00C, rcrc ^ ecrc ^ (H720WdRb.boot_id * 0x9E3779B1u));
    WdPut32(ext, 0x000, 0x50433748u); // 'H7CP'

    WdPut32(H720H7Pk, 0x004, 1u);
    WdPut32(H720H7Pk, 0x008, 1536u);
    WdPut32(H720H7Pk, 0x00C, 0u);
    __asm__ volatile("" ::: "memory");
    WdPut32(H720H7Pk, 0x000, 0x4B503748u); // 'H7PK' last

    H720H7Rb[0] = 0u;
    __asm__ volatile("" ::: "memory");
    H720H7Rb[1] = H720WdRb.fails;
    H720H7Rb[2] = (Cause & 0xFFFFu) | (((ULONG)H720WdRb.stage & 0xFFFFu) << 16);
    H720H7Rb[3] = 2u; // H7_RB_FLAG_PKT_PEND
    __asm__ volatile("" ::: "memory");
    H720H7Rb[0] = WD_RB_MAGIC;
}

[[noreturn]] void WdHandoffRegs(ULONG Cause, ULONG Code, const WdFaultRegs *Regs, ULONG Cr2, ULONG Extra) {
    cli(); WdFaultRegs local = {}; // cli-bounded: noreturn watchdog handoff into KiQuickReboot
    if (Regs)
        local = *Regs;
    if (WdInHandoff) {
        WdNoteColdReset('R', Code, local.Eip);
        HalReturnToFirmware(4); // re-entrant fault during handoff: immediate fatal reset (no FS wait under cli())
    }
    WdInHandoff = 1; BootMarksResume(); BootStep(STEP_SHUT_BEGIN); // #1053: CMOS steps survive handoff stall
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
    if (H720WdRb.stage <= WD_STAGE_GAME_INIT && H720WdHb.magic == WD_HB_MAGIC && H720WdHb.beat > 1u)
        wd_rb_set_stage(&H720WdRb, (wd_u8)WD_STAGE_MENU); // title already reached Present loop; reseal CRC before record_fault (#1476)
    wd_rb_record_fault(&H720WdRb, (wd_u8)Cause, Code, local.Eip, local.Esp, Cr2, Extra);
    if (haveEpFault)
        wd_rb_store_ep_fault(&H720WdRb, epFlag, epSeq, epTicks);
    WdBuildFullPacket(Cause, Code, &local, Cr2, Extra, haveEpFault, epFlag, epSeq);
    const char *src = XeImageFileName.Buffer;
    ULONG n = XeImageFileName.Length;
    if (src && n && n < sizeof(H720WdRelaunchPath)) {
        memcpy(H720WdRelaunchPath, src, n);
        H720WdRelaunchPath[n] = 0;
        if (WdFolderLen && WdFolderLen < n && H720WdRelaunchPath[WdFolderLen] == '\\')
            H720WdRelaunchPath[WdFolderLen] = ';';
    }
    hardware::ide::SettleDisk(false);
    KiQuickReboot();
}

[[noreturn]] void WdHandoff(ULONG Cause, ULONG Code, ULONG Eip, ULONG Esp, ULONG Cr2, ULONG Extra) {
    WdFaultRegs r = {};
    r.Eip = Eip;
    r.Esp = Esp;
    r.Vector = Code;
    r.ErrCode = Extra;
    __asm__ volatile("mov %%ebp, %0" : "=r"(r.Ebp));
    __asm__ volatile("pushfl; popl %0" : "=r"(r.EFlags));
    __asm__ volatile("mov %%cs, %0" : "=r"(r.Cs));
    __asm__ volatile("mov %%ss, %0" : "=r"(r.Ss));
    __asm__ volatile("mov %%ds, %0" : "=r"(r.Ds));
    __asm__ volatile("mov %%es, %0" : "=r"(r.Es));
    __asm__ volatile("mov %%fs, %0" : "=r"(r.Fs));
    WdHandoffRegs(Cause, Code, &r, Cr2, Extra);
}
#endif
#endif // H720_WATCHDOG

} // namespace xk::diagnostics
