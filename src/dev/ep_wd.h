/* ep_wd.h - dev-only EP (MCPX DSP56300) watchdog heartbeat contract (#763 Slice 1a).
 * Strictly TELEM-only: release and playtest compile this to nothing (0 bytes).
 *
 * The includer provides u8/u16/u32 first (occ.c typedefs in the dev TU;
 * stdint typedefs in tools/hosttest).
 *
 * Exact 64-byte little-endian mailbox layout (no implicit padding):
 *   0x00 magic ('H7EW')  0x04 version (1)   0x08 cmd            0x0C seq
 *   0x10 frame           0x14 stage         0x18 last_kick_ms   0x1C timeout_ms
 *   0x20 ep_ticks        0x24 ep_state      0x28 fired_seq      0x2C fired_frame
 *   0x30 fired_stage     0x34 fired_ms      0x38 crc32          0x3C reserved
 * crc32 covers bytes 0x04..0x37 so magic is written last on seal and cleared
 * first on disarm. */
#ifdef TELEM
#ifndef H7_EP_WD_H
#define H7_EP_WD_H
#include <stddef.h>
#include "ep_wd_dsp.h"

#define H7_EPWD_MAGIC           0x57453748u /* 'H7EW' little-endian */
#define H7_EPWD_VERSION         1u
#define H7_EPWD_TIMEOUT_MS      5000u
#define H7_EPWD_LOAD_TIMEOUT_MS 30000u

enum ep_wd_cmd {
    EPWD_CMD_DISARM     = 0u,
    EPWD_CMD_ARM        = 1u,
    EPWD_CMD_PAUSE_LOAD = 2u
};

enum ep_wd_state {
    EPWD_ST_IDLE     = 0u,
    EPWD_ST_ARMED    = 1u,
    EPWD_ST_PAUSED   = 2u,
    EPWD_ST_FIRED    = 3u,
    EPWD_ST_AC3_SKIP = 4u
};

struct h7_epwd_mailbox {
    u32 magic;        /* 0x00 H7_EPWD_MAGIC (written last) */
    u32 version;      /* 0x04 H7_EPWD_VERSION */
    u32 cmd;          /* 0x08 enum ep_wd_cmd */
    u32 seq;          /* 0x0C monotonic P3 pet counter */
    u32 frame;        /* 0x10 occ_frame_no at last pet */
    u32 stage;        /* 0x14 last H7_TELEM_WHERE / RL_CRUMB_* marker */
    u32 last_kick_ms; /* 0x18 KeTickCount (ms) at last pet */
    u32 timeout_ms;   /* 0x1C active timeout threshold (ms) */
    u32 ep_ticks;     /* 0x20 monotonic EP heartbeat echo */
    u32 ep_state;     /* 0x24 enum ep_wd_state */
    u32 fired_seq;    /* 0x28 latched seq on timeout */
    u32 fired_frame;  /* 0x2C latched frame on timeout */
    u32 fired_stage;  /* 0x30 latched stage on timeout */
    u32 fired_ms;     /* 0x34 latched ms on timeout */
    u32 crc32;        /* 0x38 IEEE 802.3 CRC-32 over 0x04..0x37 */
    u32 reserved;     /* 0x3C zero */
};

_Static_assert(sizeof(struct h7_epwd_mailbox) == 64, "h7_epwd_mailbox must be 64 B");
_Static_assert(offsetof(struct h7_epwd_mailbox, version) == 0x04, "crc start offset");
_Static_assert(offsetof(struct h7_epwd_mailbox, crc32) == 0x38, "crc32 offset");
_Static_assert(offsetof(struct h7_epwd_mailbox, reserved) == 0x3C, "reserved offset");

typedef u32 (*ep_wd_mmio_rd_fn)(u32 addr);
typedef void (*ep_wd_mmio_wr_fn)(u32 addr, u32 val);

extern u32 ep_wd_en;          /* opt-in knob (default 0) */
extern u32 ep_wd_dsp_live_en; /* opt-in live DSP SRAM upload gate (default 0) */
extern volatile u32 ep_wd_cohost_req; /* poke 1: one splice attempt next service tick */
extern u32 ep_wd_cohost_rc;   /* last attempt: 1 = spliced + ticking, 0 = refused/rolled back */
extern u32 ep_wd_cohost_live; /* 1 while co-host routine resident; selects pet X target */
extern u32 ep_wd_cohost_stage; /* last splice stage: 1=bad_args 2=fired 3=gated 4=bad_hdr 5=eprst 6=dirty_cave 7=bad_crc 8=stalled_rollback 9=ok */
extern u32 ep_wd_cohost_site;  /* selector index into g_h7_epwd_cohost_sites[5] (default 0) */
extern u32 ep_wd_st;          /* mirrored enum ep_wd_state */
extern u32 ep_wd_ac3_active;  /* manual override ONLY: never overwritten by probe */
extern u32 ep_wd_ac3_probed;  /* last live MMIO probe result (separate from manual override) */
extern u32 ep_wd_ep_base;     /* MCPX APU EP MMIO base (default H7_EPWD_EP_BASE) */
extern ep_wd_mmio_rd_fn ep_wd_mmio_rd; /* injectable MMIO read hook (hosttests / bring-up) */
extern ep_wd_mmio_wr_fn ep_wd_mmio_wr; /* injectable MMIO write hook (hosttests / bring-up) */
struct h7_epwd_status {
    u32 state;         /* enum ep_wd_state */
    u32 cmd;           /* enum ep_wd_cmd */
    u32 seq;           /* last pet seq */
    u32 frame;         /* last pet frame */
    u32 stage;         /* last pet stage */
    u32 last_kick_ms;  /* last pet ms */
    u32 timeout_ms;    /* active timeout ms */
    u32 ep_ticks;      /* echoed EP heartbeat ticks */
    u32 faults;        /* watchdog timeout fault count */
    u32 ac3_skips;     /* fail-closed AC3_SKIP count */
    u32 dsp_loaded;    /* 1 when a validated DSP header was accepted */
    u32 dsp_live_ok;   /* 1 only after Slice 1d SRAM upload verified EP tick progress */
    u32 dsp_validated; /* accepted validate-only DSP header checks */
    u32 self_resets;   /* self-reset triggers latched after timeout */
    u32 dsp_loads;     /* completed Slice 1d SRAM uploads with verified EP tick progress */
};

extern struct h7_epwd_mailbox g_h7_epwd_mb;
extern struct h7_epwd_status g_h7_epwd_stat;

u32 ep_wd_crc32(const struct h7_epwd_mailbox *m);
void ep_wd_seal(struct h7_epwd_mailbox *m);
u32 ep_wd_valid(const struct h7_epwd_mailbox *m);
u32 ep_wd_timed_out(u32 now_ms, u32 last_kick_ms, u32 timeout_ms);
void ep_wd_init(struct h7_epwd_mailbox *m, u32 ac3_active, u32 now_ms);
void ep_wd_pet_mb(struct h7_epwd_mailbox *m, u32 frame, u32 stage, u32 now_ms);
void ep_wd_set_cmd(struct h7_epwd_mailbox *m, u32 cmd, u32 now_ms);
void ep_wd_disarm_mb(struct h7_epwd_mailbox *m);
u32 ep_wd_boot_check(struct h7_epwd_mailbox *m, u32 ac3_active, u32 now_ms,
                     u32 *out_seq, u32 *out_frame, u32 *out_stage, u32 *out_ms);
void ep_wd_pet(u32 frame, u32 stage, u32 now_ms);
void ep_wd_pause_load(u32 now_ms);
void ep_wd_resume_arm(u32 now_ms);
void ep_wd_set_ac3_active(u32 ac3_active, u32 now_ms);
void ep_wd_frame_tick(u32 frame, u32 stage, u32 ac3_active, u32 now_ms);
void ep_wd_stat_sync(const struct h7_epwd_mailbox *m);
u32 ep_wd_arm_with_dsp(struct h7_epwd_mailbox *m, const struct h7_epwd_dsp_hdr *dsp,
                       u32 ac3_active, u32 apu_busy_mask, u32 now_ms);
u32 ep_wd_dsp_try_load(struct h7_epwd_mailbox *m, const struct h7_epwd_dsp_hdr *dsp,
                       u32 ac3_active, u32 apu_busy_mask, u32 now_ms);
u32 ep_wd_poll_timeout(struct h7_epwd_mailbox *m, u32 now_ms, u32 *out_reset_req);
u32 ep_wd_service_tick(struct h7_epwd_mailbox *m, u32 frame, u32 stage, u32 ac3_active,
                       u32 now_ms, u32 *out_timeout_ms, u32 *out_reset_req);
void ep_wd_set_mmio_hooks(ep_wd_mmio_rd_fn rd, ep_wd_mmio_wr_fn wr);
u32 ep_wd_probe_ac3_active(void);
u32 ep_wd_dsp_upload_and_start(struct h7_epwd_mailbox *m, const struct h7_epwd_dsp_hdr *dsp,
                               u32 ac3_override, u32 now_ms, u32 max_tick_polls);
/* Slice 2b PR A (#763) co-host helpers: pure and read-only over caller-read
 * word arrays (hosttest mocks / a later MMIO snapshot reader); they never
 * touch EP MMIO. p_cave/x_cave point at H7_EPWD_COHOST_P_WORDS /
 * H7_EPWD_COHOST_X_WORDS words; pram points at H7_EPWD_COHOST_PRAM_WORDS. */
u32 ep_wd_verify_zero_caves(const u32 *p_cave, const u32 *x_cave, u32 *out_nonzero);
u32 ep_wd_crc32_pram_excl(const u32 *pram, u32 cave_base, u32 cave_words,
                          u32 hook_word_off, u32 orig_word_len);
u32 ep_wd_crc32_pram_span(const u32 *pram, u32 span_base, u32 span_words,
                          u32 hook_word_off, u32 orig_word_len);
const struct h7_epwd_cohost_desc *ep_wd_fingerprint_overlay(
    const u32 *pram, const u32 *x_cave,
    const struct h7_epwd_cohost_desc *descs, u32 desc_count);

/* Slice 2b PR C (#763, task-274): atomic co-host splice + P_EP_TICKS (P:$0174) verify + rollback.
 * Gated behind ep_wd_en && ep_wd_dsp_live_en (both default 0); zero live MMIO
 * writes until owner Stereo + 5.1 AC3 gate passes. */
u32 ep_wd_cohost_splice(struct h7_epwd_mailbox *m,
                        const struct h7_epwd_cohost_desc *descs, u32 desc_count,
                        const struct h7_epwd_dsp_hdr *prog,
                        u32 timeout_iters, u32 max_tick_polls, u32 now_ms);

/* Task-283 (#763 Recovery PR 1): read-only 3-word EP P-RAM fault harvest.
 * Returns 1u iff ep_wd_cohost_live && P_MAGIC == H7_EPWD_X_MAGIC_VAL; zero writes. */
u32 ep_wd_harvest_fault(u32 *out_flag, u32 *out_seq, u32 *out_ticks);

#endif /* H7_EP_WD_H */
#endif /* TELEM */
