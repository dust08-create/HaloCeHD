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

/* Slice 1c validate-only 24-bit DSP56300 microprogram loop skeleton:
 *   P:$0000: 0x000000  NOP           (entry alignment / pipeline settle)
 *   P:$0001: 0x000086  WAIT          (low-power wait for next EP interrupt/tick)
 *   P:$0002: 0x0C0000  JMP $0000     (12-bit short-abs loop back to entry)
 *   P:$0003: 0x000000  NOP           (delay / guard word)
 * CRC-32 (4 B LE per word): 0x1483412E.
 * Flags == 0u (validate-only): no MCPX APU EP SRAM MMIO uploader exists in Slice 1c.
 * Real SRAM upload + mailbox-poll DSP56300 program is deferred to Slice 1d behind
 * the owner 5.1 AC3 audio gate. */
static const u32 g_h7_epwd_dsp_prog_words[4] = { 0x000000u, 0x000086u, 0x0C0000u, 0x000000u };
static const struct h7_epwd_dsp_hdr g_h7_epwd_dsp_prog = {
    H7_EPWD_DSP_MAGIC,
    H7_EPWD_DSP_VERSION,
    4u,
    0u,
    0x1483412Eu,
    0u,
    g_h7_epwd_dsp_prog_words
};

#endif /* H7_EP_WD_DSP_H */
#endif /* TELEM */
