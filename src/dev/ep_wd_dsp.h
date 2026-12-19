/* ep_wd_dsp.h - dev-only MCPX DSP56300 EP Watchdog microprogram header & validator (#763 Slice 1b).
 * Strictly TELEM-only: release and playtest compile this to nothing (0 bytes).
 *
 * Clean-room note: contains only a minimal descriptor + safe non-live stub word array
 * (H7_EPWD_DSP_FLAG_LIVE_OK == 0). Live DSP SRAM loading remains gated until the
 * mandatory console APU audio verification gate passes. */
#ifdef TELEM
#ifndef H7_EP_WD_DSP_H
#define H7_EP_WD_DSP_H
#include <stddef.h>

#define H7_EPWD_DSP_MAGIC     0x44573748u /* 'H7WD' little-endian */
#define H7_EPWD_DSP_VERSION   1u
#define H7_EPWD_DSP_MAX_WORDS 64u
#define H7_EPWD_DSP_FLAG_LIVE_OK 0x00000001u

struct h7_epwd_dsp_hdr {
    u32 magic;        /* 0x00 H7_EPWD_DSP_MAGIC */
    u32 version;      /* 0x04 H7_EPWD_DSP_VERSION */
    u32 word_count;   /* 0x08 24-bit DSP56300 instruction words (1..H7_EPWD_DSP_MAX_WORDS) */
    u32 flags;        /* 0x0C H7_EPWD_DSP_FLAG_* (0 = stub / not cleared for live APU load) */
    u32 crc32;        /* 0x10 IEEE 802.3 CRC-32 over words[0..word_count-1] (4 B LE each) */
    u32 reserved;     /* 0x14 must be 0 */
    const u32 *words; /* DSP56300 24-bit words stored in low 24 bits of each u32 */
};

static inline u32 ep_wd_dsp_words_crc32(const u32 *words, u32 count)
{
    u32 crc = 0xFFFFFFFFu, i, b, j;
    if (!words || !count) return 0u;
    for (i = 0u; i < count; i++) {
        u32 w = words[i];
        for (b = 0u; b < 4u; b++) {
            crc ^= (w >> (b * 8u)) & 0xFFu;
            for (j = 0u; j < 8u; j++)
                crc = (crc & 1u) ? ((crc >> 1) ^ 0xEDB88320u) : (crc >> 1);
        }
    }
    return ~crc;
}

static inline u32 ep_wd_dsp_validate_ex(const struct h7_epwd_dsp_hdr *h, u32 live_en)
{
    u32 i;
    if (!h || !h->words) return 0u;
    if (h->magic != H7_EPWD_DSP_MAGIC || h->version != H7_EPWD_DSP_VERSION) return 0u;
    if (h->reserved != 0u) return 0u;
    if ((h->flags & ~H7_EPWD_DSP_FLAG_LIVE_OK) != 0u) return 0u; /* reject unknown flag bits */
    if ((h->flags & H7_EPWD_DSP_FLAG_LIVE_OK) != 0u && !live_en) return 0u; /* gated behind ep_wd_dsp_live_en */
    if (h->word_count == 0u || h->word_count > H7_EPWD_DSP_MAX_WORDS) return 0u;
    for (i = 0u; i < h->word_count; i++) {
        if (h->words[i] & 0xFF000000u) return 0u; /* DSP56300 words are 24-bit */
    }
    return h->crc32 == ep_wd_dsp_words_crc32(h->words, h->word_count);
}

static inline u32 ep_wd_dsp_validate(const struct h7_epwd_dsp_hdr *h)
{
    return ep_wd_dsp_validate_ex(h, 0u);
}

/* Fail-closed APU safety gate: returns 1 only when AC3/DD5.1 is inactive and APU EP is idle. */
static inline u32 ep_wd_dsp_check_ac3_safe(u32 ac3_active, u32 apu_busy_mask)
{
    return (ac3_active == 0u && apu_busy_mask == 0u) ? 1u : 0u;
}

/* Minimal non-live stub microprogram (2x DSP56300 NOP = 0x000000; CRC = 0x6522DF69).
 * Flags == 0 ensures it never writes retail APU SRAM until hardware audio verification passes. */
static const u32 g_h7_epwd_dsp_stub_words[2] = { 0x000000u, 0x000000u };
static const struct h7_epwd_dsp_hdr g_h7_epwd_dsp_stub = {
    H7_EPWD_DSP_MAGIC,
    H7_EPWD_DSP_VERSION,
    2u,
    0u,
    0x6522DF69u,
    0u,
    g_h7_epwd_dsp_stub_words
};

/* Verified MCPX APU EP MMIO register map (relative to H7_EPWD_APU_BASE = 0xFE800000
 * and EP aperture H7_EPWD_EP_BASE = 0xFE830000; offsets cross-checked against
 * nxdk-audio/audio_apu_regs.h / QEMU MCPX APU layout). */
#define H7_EPWD_APU_BASE         0xFE800000u
#define H7_EPWD_EP_BASE          0xFE830000u
#define H7_EPWD_REG_SECTL        0x00002000u /* NV_PAPU_SECTL */
#define H7_EPWD_REG_EPSADDR      0x00002048u /* NV_PAPU_EPSADDR (non-zero when EP SGE active) */
#define H7_EPWD_REG_EPFADDR      0x0000204Cu /* NV_PAPU_EPFADDR (non-zero when EP FIFO active) */
#define H7_EPWD_REG_EPOFBASE0    0x00004024u /* NV_PAPU_EPOFBASE0 (AC3/SPDIF output FIFO 0 base) */
#define H7_EPWD_REG_EPOFEND0     0x00004028u /* NV_PAPU_EPOFEND0 */
#define H7_EPWD_REG_EPOFCUR0     0x0000402Cu /* NV_PAPU_EPOFCUR0 (current write cursor) */
#define H7_EPWD_EP_XMEM_OFF      0x00000000u /* NV_PAPU_EPXMEM */
#define H7_EPWD_EP_YMEM_OFF      0x00006000u /* NV_PAPU_EPYMEM */
#define H7_EPWD_EP_PMEM_OFF      0x0000A000u /* NV_PAPU_EPPMEM */
#define H7_EPWD_EP_RST_OFF       0x0000FFFCu /* NV_PAPU_EPRST */
#define H7_EPWD_EPRST_RST        (1u << 0)   /* 1 = hold EP in reset */
#define H7_EPWD_EPRST_DSPRST     (1u << 1)   /* 1 = hold EP DSP56300 core in reset */
#define H7_EPWD_EPRST_NMI        (1u << 2)   /* EP non-maskable interrupt */
#define H7_EPWD_EPRST_ABORT      (1u << 3)   /* EP abort */

/* EP X-RAM scratch mailbox word indices (stride 4 B in MMIO space from EP_XMEM_OFF). */
#define H7_EPWD_X_MAGIC          0u          /* 'H7E' = 0x00483745 written by CPU before start */
#define H7_EPWD_X_HOST_SEQ       1u          /* monotonic kick seq written by ep_wd_frame_tick */
#define H7_EPWD_X_LAST_SEQ       2u          /* last HOST_SEQ observed by EP */
#define H7_EPWD_X_EP_TICKS       3u          /* monotonic EP heartbeat counter */
#define H7_EPWD_X_COUNTDOWN      4u          /* remaining stall iterations before fault */
#define H7_EPWD_X_TIMEOUT_ITERS  5u          /* reload value for COUNTDOWN */
#define H7_EPWD_X_FAULT_FLAG     6u          /* 1 = EP latched watchdog fault */
#define H7_EPWD_X_FAULT_SEQ      7u          /* HOST_SEQ snapshot on EP fault */
#define H7_EPWD_X_MAGIC_VAL      0x00483745u
#define H7_EPWD_DEFAULT_TIMEOUT_ITERS 0x00001000u

/* Slice 1d 24-bit Motorola DSP56300 mailbox-poll watchdog microprogram (entry P:$0000):
 * Fixes all PR #1086 R1 Blocker #2 logic defects (conditional branch, store NEW HOST_SEQ,
 * real tick INC, countdown DEC, fault latch = 1).
 *
 *   Addr     Hex Word   Mnemonic             Purpose
 *   P:$0000  0x000000   NOP                  entry alignment / reset settle
 *   P:$0001  0x468001   MOVE X:$0001,X0      load X_HOST_SEQ -> X0 (new seq)
 *   P:$0002  0x448002   MOVE X:$0002,Y0      load X_LAST_SEQ -> Y0 (old seq)
 *   P:$0003  0x200013   CLR A                clear accumulator A
 *   P:$0004  0x56F400   MOVE X0,A            A = X_HOST_SEQ
 *   P:$0005  0x200045   CMP Y0,A             compare HOST_SEQ vs LAST_SEQ
 *   P:$0006  0x0EA00B   JEQ P:$000B          conditional branch: equal -> countdown DEC
 *   P:$0007  0x460002   MOVE X0,X:$0002      changed: store NEW X_HOST_SEQ (X0) -> X_LAST_SEQ
 *   P:$0008  0x468005   MOVE X:$0005,X0      load X_TIMEOUT_ITERS -> X0
 *   P:$0009  0x460004   MOVE X0,X:$0004      reload X_COUNTDOWN = TIMEOUT_ITERS
 *   P:$000A  0x0C0013   JMP P:$0013          skip decrement/fault -> tick increment
 *   P:$000B  0x4E8004   MOVE X:$0004,A       load X_COUNTDOWN -> A
 *   P:$000C  0x200024   DEC A                decrement X_COUNTDOWN
 *   P:$000D  0x4E0004   MOVE A,X:$0004       store updated X_COUNTDOWN
 *   P:$000E  0x0EA010   JEQ P:$0010          conditional branch: zero -> latch fault
 *   P:$000F  0x0C0013   JMP P:$0013          non-zero -> tick increment
 *   P:$0010  0x200013   CLR A                A = 0
 *   P:$0011  0x200026   INC A                A = 1 (fault flag value)
 *   P:$0012  0x4E0006   MOVE A,X:$0006       latch X_FAULT_FLAG = 1
 *   P:$0013  0x4E8003   MOVE X:$0003,A       load X_EP_TICKS -> A
 *   P:$0014  0x200026   INC A                increment X_EP_TICKS (real INC, not NOP)
 *   P:$0015  0x4E0003   MOVE A,X:$0003       store updated X_EP_TICKS
 *   P:$0016  0x000086   WAIT                 low-power wait for next EP frame/interrupt
 *   P:$0017  0x0C0001   JMP P:$0001          loop back to mailbox poll
 *
 * CRC-32 (4 B LE per word): 0x9DCB3835.
 * Honest gate: flags stays 0u (validate-only) until every 24-bit opcode encoding is
 * verified against an external Motorola DSP56300 assembler/disassembler (e.g.
 * xemu-project/dsp56300) AND the owner 5.1 AC3 audio listen gate passes.
 * ep_wd_dsp_upload_and_start() requires H7_EPWD_DSP_FLAG_LIVE_OK to write EP SRAM. */
static const u32 g_h7_epwd_dsp_prog_words[24] = {
    0x000000u, 0x468001u, 0x448002u, 0x200013u,
    0x56F400u, 0x200045u, 0x0EA00Bu, 0x460002u,
    0x468005u, 0x460004u, 0x0C0013u, 0x4E8004u,
    0x200024u, 0x4E0004u, 0x0EA010u, 0x0C0013u,
    0x200013u, 0x200026u, 0x4E0006u, 0x4E8003u,
    0x200026u, 0x4E0003u, 0x000086u, 0x0C0001u
};
static const struct h7_epwd_dsp_hdr g_h7_epwd_dsp_prog = {
    H7_EPWD_DSP_MAGIC,
    H7_EPWD_DSP_VERSION,
    24u,
    0u,
    0x9DCB3835u,
    0u,
    g_h7_epwd_dsp_prog_words
};

#endif /* H7_EP_WD_DSP_H */
#endif /* TELEM */
