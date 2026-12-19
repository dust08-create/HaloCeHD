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

/* Silicon-verified MCPX APU EP MMIO register map (H7_EPWD_APU_BASE = 0xFE800000,
 * GP aperture = 0xFE830000, EP aperture H7_EPWD_EP_BASE = 0xFE850000; offsets
 * cross-checked against xemu hw/xbox/mcpx/apu/apu_regs.h + live Xbox silicon).
 * NOTE: NV_PAPU_EPRST (0xFE85FFFC) is ACTIVE-LOW reset: 0 = halted in reset,
 * 3 (RST | DSPRST) = released / running. */
#define H7_EPWD_APU_BASE         0xFE800000u
#define H7_EPWD_EP_BASE          0xFE850000u
#define H7_EPWD_REG_SECTL        0x00002000u /* NV_PAPU_SECTL */
#define H7_EPWD_REG_EPSADDR      0x00002048u /* NV_PAPU_EPSADDR (non-zero when EP SGE active) */
#define H7_EPWD_REG_EPFADDR      0x0000204Cu /* NV_PAPU_EPFADDR (non-zero when EP FIFO active) */
#define H7_EPWD_REG_EPOFBASE0    0x00004024u /* NV_PAPU_EPOFBASE0 (AC3/SPDIF output FIFO 0 base) */
#define H7_EPWD_REG_EPOFEND0     0x00004028u /* NV_PAPU_EPOFEND0 */
#define H7_EPWD_REG_EPOFCUR0     0x0000402Cu /* NV_PAPU_EPOFCUR0 (current write cursor) */
#define H7_EPWD_EP_XMEM_OFF      0x00000000u /* NV_PAPU_EPXMEM */
#define H7_EPWD_EP_YMEM_OFF      0x00006000u /* NV_PAPU_EPYMEM */
#define H7_EPWD_EP_PMEM_OFF      0x0000A000u /* NV_PAPU_EPPMEM */
#define H7_EPWD_EP_RST_OFF       0x0000FFFCu /* NV_PAPU_EPRST (active-low reset) */
#define H7_EPWD_EPRST_RST        (1u << 0)   /* active-low: 0 = reset, 1 = EP released */
#define H7_EPWD_EPRST_DSPRST     (1u << 1)   /* active-low: 0 = reset, 1 = DSP56300 core running */
#define H7_EPWD_EPRST_RUN        (H7_EPWD_EPRST_RST | H7_EPWD_EPRST_DSPRST)
#define H7_EPWD_EPRST_HALT       0u          /* active-low: hold EP + DSP56300 in reset */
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

/* Slice 1e 24-bit Motorola DSP56300 mailbox-poll watchdog microprogram (entry P:$0000),
 * assembled and round-trip verified with xemu-project/dsp56300 v1.0.0 (MIT, 0 warnings):
 *
 *   Addr     Hex Word(s)       Disassembly (dsp56300-disasm)   Purpose
 *   P:$0000  0x000000          nop                             entry alignment
 *   P:$0001  0x448100          move x:$0001,x0                 X0 = X_HOST_SEQ
 *   P:$0002  0x468200          move x:$0002,y0                 Y0 = X_LAST_SEQ
 *   P:$0003  0x200041          tfr x0,a                        A1 = X_HOST_SEQ, A0 = 0
 *   P:$0004  0x200055          cmp y0,a                        compare HOST_SEQ vs LAST_SEQ
 *   P:$0005  0x000000          nop                             align 2-word jeq to even P:$0006
 *   P:$0006  0x0AF0AA 0x00000C jeq >$000c                      equal -> countdown DEC (stall)
 *   P:$0008  0x440200          move x0,x:$0002                 changed: X_LAST_SEQ = X_HOST_SEQ
 *   P:$0009  0x448500          move x:$0005,x0                 X0 = X_TIMEOUT_ITERS
 *   P:$000A  0x440400          move x0,x:$0004                 X_COUNTDOWN = X_TIMEOUT_ITERS
 *   P:$000B  0x0C0018          jmp $0018                       -> tick
 *   P:$000C  0x200013          clr a                           stall: clear A
 *   P:$000D  0x508400          move x:$0004,a0                 load X_COUNTDOWN into A0 (bit 0)
 *   P:$000E  0x00000A          dec a                           decrement X_COUNTDOWN
 *   P:$000F  0x500400          move a0,x:$0004                 store updated X_COUNTDOWN
 *   P:$0010  0x200003          tst a                           test countdown == 0
 *   P:$0011  0x000000          nop                             align 2-word jne to even P:$0012
 *   P:$0012  0x0AF0A2 0x000018 jne >$0018                      non-zero -> tick
 *   P:$0014  0x440700          move x0,x:$0007                 snapshot X_FAULT_SEQ = X_HOST_SEQ
 *   P:$0015  0x200013          clr a                           A = 0
 *   P:$0016  0x000008          inc a                           A0 = 1
 *   P:$0017  0x500600          move a0,x:$0006                 latch X_FAULT_FLAG = 1
 *   P:$0018  0x200013          clr a                           tick: A = 0
 *   P:$0019  0x508300          move x:$0003,a0                 load X_EP_TICKS into A0
 *   P:$001A  0x000008          inc a                           increment X_EP_TICKS
 *   P:$001B  0x500300          move a0,x:$0003                 store updated X_EP_TICKS
 *   P:$001C  0x000000          nop                             active spin (no WAIT IRQ hang)
 *   P:$001D  0x0C0001          jmp $0001                       loop back to poll
 *
 * CRC-32 (4 B LE per word): 0xA18EC032.
 * Assembled & round-trip verified via dsp56300-asm / dsp56300-disasm; kept flags=0 (validate-only)
 * until WAIT->NOP poll countdown is calibrated under live 5.1 AC3 + explicit APU audio gate. */
static const u32 g_h7_epwd_dsp_prog_words[30] = {
    0x000000u, 0x448100u, 0x468200u, 0x200041u,
    0x200055u, 0x000000u, 0x0AF0AAu, 0x00000Cu,
    0x440200u, 0x448500u, 0x440400u, 0x0C0018u,
    0x200013u, 0x508400u, 0x00000Au, 0x500400u,
    0x200003u, 0x000000u, 0x0AF0A2u, 0x000018u,
    0x440700u, 0x200013u, 0x000008u, 0x500600u,
    0x200013u, 0x508300u, 0x000008u, 0x500300u,
    0x000000u, 0x0C0001u
};
static const struct h7_epwd_dsp_hdr g_h7_epwd_dsp_prog = {
    H7_EPWD_DSP_MAGIC,
    H7_EPWD_DSP_VERSION,
    30u,
    0u, /* flags=0 until WAIT->NOP countdown calibrated & APU audio gate passes (PR #1094 R1) */
    0xA18EC032u,
    0u,
    g_h7_epwd_dsp_prog_words
};

/* Slice 2b PR A (#763): clean-room co-host caves in the live stock EP overlay.
 * Silicon-verified 2026-12-19 (read-only, 5.1 AC3 playing): P:$012E..P:$017F
 * (MMIO 0xFE85A4B8..0xFE85A5FC) and X:$0FC0..X:$0FFF (MMIO 0xFE853F00..
 * 0xFE853FFF) are 82/82 and 64/64 zero and stable. PR A is read-only:
 * zero live EP MMIO writes, ep_wd_dsp_live_en stays 0, g_h7_epwd_dsp_prog
 * flags stay 0, and no stock microcode bytes are recorded anywhere. */
#define H7_EPWD_COHOST_PRAM_WORDS 4096u  /* full EP P-RAM fingerprint span */
#define H7_EPWD_COHOST_P_BASE     0x012Eu /* P:$012E (MMIO 0xFE85A4B8) */
#define H7_EPWD_COHOST_P_WORDS    82u    /* P:$012E..P:$017F */
#define H7_EPWD_COHOST_PCODE_WORDS 67u   /* P:$012E..P:$0170 (61w body + 1-2w orig + 2w jmp <= 65w) */
#define H7_EPWD_COHOST_PDATA_BASE 0x0171u /* P:$0171 (MMIO 0xFE85A5C4): writable P-RAM mailbox+save */
#define H7_EPWD_COHOST_PDATA_WORDS 15u   /* P:$0171..P:$017F (MMIO 0xFE85A5C4..0xFE85A5FC) */
#define H7_EPWD_COHOST_X_BASE     0x0FC0u /* X:$0FC0 (MMIO 0xFE853F00; non-writable on silicon) */
#define H7_EPWD_COHOST_X_WORDS    64u    /* X:$0FC0..X:$0FFF */
#define H7_EPWD_COHOST_KERN_BASE  0x01A3u /* P:$01A3 immutable kernel span */
#define H7_EPWD_COHOST_KERN_WORDS 0x013Du /* 317 words: P:$01A3..P:$02DF */
#define H7_EPWD_COHOST_WORD_MASK  0x00FFFFFFu /* DSP56300 24-bit word */

/* Relocated co-host P-RAM data layout (task-274, silicon-verified 2026-12-19:
 * 0xFE85A5FC / P:$017F is real writable SRAM; 0xFE853F00..0xFE853FFC / X:$0FC0..$0FFF
 * is NOT writable from CPU MMIO), word offsets from H7_EPWD_COHOST_PDATA_BASE (P:$0171):
 *   +0x00..+0x07 mailbox (MAGIC, HOST_SEQ, LAST_SEQ, EP_TICKS,
 *                COUNTDOWN, TIMEOUT_ITERS, FAULT_FLAG, FAULT_SEQ) -> P:$0171..$0178
 *   +0x08..+0x0D register save area (SR, A1, A0, A2, X0, Y0; no stack use) -> P:$0179..$017E
 *   +0x0E        OVERLAY_ID (1 = Stereo, 2 = 5.1 AC3, 0 = unknown) -> P:$017F
 * Outside immutable kernel span [0x01A3, 0x02E0) -> CRC 0xA14F63EC preserved. */
#define H7_EPWD_COHOST_X_MAILBOX_OFF 0x00u
#define H7_EPWD_COHOST_X_SAVE_OFF    0x08u /* SR/A1/A0/A2/X0/Y0, 6 words */
#define H7_EPWD_COHOST_X_OVERLAY_OFF 0x0Eu
#define H7_EPWD_COHOST_X_FREE_OFF    0x0Fu /* 49 words to X:$0FFF */

enum h7_epwd_overlay_id {
    H7_EPWD_OVERLAY_UNKNOWN = 0u,
    H7_EPWD_OVERLAY_STEREO  = 1u,
    H7_EPWD_OVERLAY_AC3_51  = 2u
};

/* Runtime overlay descriptor: fingerprints only, never stock microcode.
 * crc32_expected is ep_wd_crc32_pram_span() over the immutable kernel span
 * [H7_EPWD_COHOST_KERN_BASE, KERN_BASE+KERN_WORDS) excluding [hook_word_off,
 * hook_word_off+orig_word_len);
 * orig_crc32 is the same CRC byte order over just those displaced original
 * hook words (equals ep_wd_dsp_words_crc32() on the masked words), so a
 * later splice PR can verify/restore them. A zero crc32_expected marks an
 * unpopulated descriptor and never matches. */
struct h7_epwd_cohost_desc {
    u32 overlay_id;     /* enum h7_epwd_overlay_id */
    u32 crc32_expected; /* P-RAM CRC excluding cave + hook words */
    u16 hook_word_off;  /* P-RAM word offset of the trampoline hook */
    u16 orig_word_len;  /* displaced original instruction length (1 or 2) */
    u32 orig_crc32;     /* CRC of the displaced original hook words */
};

_Static_assert(sizeof(struct h7_epwd_cohost_desc) == 16, "cohost desc must be 16 B");
_Static_assert(offsetof(struct h7_epwd_cohost_desc, hook_word_off) == 8, "desc hook offset");
_Static_assert(offsetof(struct h7_epwd_cohost_desc, orig_crc32) == 12, "desc orig crc offset");

/* Slice 2b PR B + task-274 + task-283 (#763 Recovery PR 1): register-preserving
 * DSP56300 co-host watchdog routine assembled at ORG P:$012E using movem to
 * writable P-RAM P:$0171..$017F (64 words <= H7_EPWD_DSP_MAX_WORDS=64u;
 * 1w hook -> 65w code+trampoline, 2w spare before P:$0171). Freezes
 * P_COUNTDOWN ($0175) at 0 after latching P_FAULT_FLAG/P_FAULT_SEQ (eliminates
 * the silicon wrap to 0x00FFFF9B). Assembled, round-trip disassembled, and
 * 24-tick emulated with xemu-project/dsp56300 v1.0.0 (MIT, 0 warnings):
 *
 *   P:$012E..$0139  Save SR, A1, A0, A2, X0, Y0 -> P:$0179..$017E (0 stack use)
 *   P:$013A..$0141  Compare P_HOST_SEQ ($0172) vs P_LAST_SEQ ($0173); jeq >$014A
 *   P:$0142..$0149  Reload: P_LAST_SEQ=P_HOST_SEQ, P_COUNTDOWN=P_TIMEOUT_ITERS; jmp >$015A
 *   P:$014A..$0159  Stall: if P_COUNTDOWN==0 skip dec/latch (jeq >$015A); else dec;
 *                   if !=0 jne >$015A; else latch P_FAULT_SEQ ($0178) & P_FAULT_FLAG=1 ($0177)
 *   P:$015A..$015F  Tick: inc P_EP_TICKS ($0174)
 *   P:$0160..$016B  Restore Y0, X0, A1, A0, A2, SR <- P:$0179..$017E (a1 before a0/a2; SR last)
 *   P:$016C..$016D  2-word jmp >$0000 return placeholder (PR C patches word 63)
 *
 * Clean-room & safety: zero stack (SSH/SSL/SP), zero OMR, zero WAIT (0x000086),
 * zero IRQ-mask writes, zero stock microcode bytes. CRC-32 (4 B LE): 0x3D09743F.
 * Kept flags = 0u (validate-only) until PR C + owner stereo/5.1 audio gate pass. */
#define H7_EPWD_COHOST_PROG_WORDS   64u
#define H7_EPWD_COHOST_RET_JMP_OFF  62u /* opcode 0x0AF080 (jmp >addr) */
#define H7_EPWD_COHOST_RET_PATCH_OFF 63u /* target P-RAM word patched by PR C */
static const u32 g_h7_epwd_cohost_prog_words[H7_EPWD_COHOST_PROG_WORDS] = {
    0x0770B9u, 0x000179u, 0x07708Cu, 0x00017Au,
    0x077088u, 0x00017Bu, 0x07708Au, 0x00017Cu,
    0x077084u, 0x00017Du, 0x077086u, 0x00017Eu,
    0x07F084u, 0x000172u, 0x07F086u, 0x000173u,
    0x200041u, 0x200055u, 0x0AF0AAu, 0x00014Au,
    0x077084u, 0x000173u, 0x07F084u, 0x000176u,
    0x077084u, 0x000175u, 0x0AF080u, 0x00015Au,
    0x200013u, 0x07F088u, 0x000175u, 0x200003u,
    0x0AF0AAu, 0x00015Au, 0x00000Au, 0x077088u,
    0x000175u, 0x0AF0A2u, 0x00015Au, 0x077084u,
    0x000178u, 0x000008u, 0x077088u, 0x000177u,
    0x200013u, 0x07F088u, 0x000174u, 0x000008u,
    0x077088u, 0x000174u, 0x07F086u, 0x00017Eu,
    0x07F084u, 0x00017Du, 0x07F08Cu, 0x00017Au,
    0x07F088u, 0x00017Bu, 0x07F08Au, 0x00017Cu,
    0x07F0B9u, 0x000179u, 0x0AF080u, 0x000000u
};
static const struct h7_epwd_dsp_hdr g_h7_epwd_cohost_prog = {
    H7_EPWD_DSP_MAGIC,
    H7_EPWD_DSP_VERSION,
    H7_EPWD_COHOST_PROG_WORDS,
    0u, /* flags=0 until PR C atomic splice + owner Stereo/5.1 audio gate pass */
    0x3D09743Fu,
    0u,
    g_h7_epwd_cohost_prog_words
};

/* Clean-room silicon-verified overlay descriptors (trace_ep_hook.py metadata only; 0 stock bytes). */
static const struct h7_epwd_cohost_desc g_h7_epwd_cohost_descs[2] = {
    { H7_EPWD_OVERLAY_STEREO, 0xA14F63ECu, 0x01A7u, 1u, 0xE39D3835u },
    { H7_EPWD_OVERLAY_AC3_51, 0xA14F63ECu, 0x01A7u, 1u, 0xE39D3835u }
};

/* Task-276/277/279 (#763): 5-site clean-room runtime hook selector table (all verified 1w,
 * non-PC-rel, non-SR/stack, immutable across 5.1 AC3 + 2 Stereo boots; 0 stock bytes).
 * Site 2 (P:$002B, P7 += 1, 187.5 Hz) is silicon-proven live on lock-free splice
 * (31,254 ticks, 5.1 AC3 listen PASS, stall latch PASS; P_COUNTDOWN wraps past zero
 * to 0x00FFFF9B after latch). Site 4 (P:$0008) is an inert probe pending no-reset /
 * scratch-mirror commit (EPRST=0->3 boot ROM overwrites P:$0000..$07FF). */
#define H7_EPWD_COHOST_SITE_COUNT 5u
static const struct h7_epwd_cohost_desc g_h7_epwd_cohost_sites[H7_EPWD_COHOST_SITE_COUNT] = {
    { H7_EPWD_OVERLAY_STEREO, 0xA14F63ECu, 0x01A7u, 1u, 0xE39D3835u },
    { H7_EPWD_OVERLAY_STEREO, 0x30C09404u, 0x0182u, 1u, 0x5D5FF7D9u },
    { H7_EPWD_OVERLAY_STEREO, 0x30C09404u, 0x002Bu, 1u, 0xA45EBF91u },
    { H7_EPWD_OVERLAY_STEREO, 0x30C09404u, 0x0030u, 1u, 0xF66C03CFu },
    { H7_EPWD_OVERLAY_STEREO, 0x30C09404u, 0x0008u, 1u, 0xD0AC3EBAu }
};

#endif /* H7_EP_WD_DSP_H */
#endif /* TELEM */
