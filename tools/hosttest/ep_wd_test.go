package hosttest

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// #763 Slice 1a: host test for src/dev/ep_wd.h + ep_wd.c, spliced verbatim
// (dropping ep_wd.c's local #include of ep_wd.h) like crash_rec_test.go.

const epWdDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32;
#define TELEM 1
@DSP@
@HEADER@
@IMPL@
static int fails;
static u32 fake_epsaddr, fake_epfaddr, fake_epofbase0, fake_epofcur0, fake_eprst;
static u32 fake_ep_xmem[16], fake_ep_pmem[64];
static u32 fake_mmio_writes, fake_tick_auto, fake_first_rst_wr, fake_rst_wr_seen;
static u32 coh_pram[H7_EPWD_COHOST_PRAM_WORDS];
static u32 coh_xram[H7_EPWD_COHOST_PRAM_WORDS];
static u32 coh_eprst, coh_writes, coh_xwrites, coh_tick_auto;
static u32 coh_eprst_writes, coh_fence_before_hook, coh_rb_after_restore;
static u32 coh_track_hook, coh_last_wr_hook, coh_fence_seen;
static u32 coh_rd(u32 addr) {
	if (addr == H7_EPWD_EP_BASE + H7_EPWD_EP_RST_OFF) return coh_eprst;
	if (addr >= H7_EPWD_EP_BASE + H7_EPWD_EP_PMEM_OFF && addr < H7_EPWD_EP_BASE + H7_EPWD_EP_PMEM_OFF + H7_EPWD_COHOST_PRAM_WORDS * 4u) {
		u32 idx = (addr - (H7_EPWD_EP_BASE + H7_EPWD_EP_PMEM_OFF)) / 4u;
		if (idx == H7_EPWD_COHOST_P_BASE + H7_EPWD_COHOST_RET_JMP_OFF + 2u) coh_fence_seen = 1u;
		if (coh_track_hook && coh_last_wr_hook && idx == coh_track_hook) coh_rb_after_restore = 1u;
		if (idx == H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_EP_TICKS && coh_tick_auto && coh_eprst == H7_EPWD_EPRST_RUN && coh_pram[H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_MAGIC] == H7_EPWD_X_MAGIC_VAL)
			coh_pram[idx]++;
		return coh_pram[idx];
	}
	if (addr >= H7_EPWD_EP_BASE + H7_EPWD_EP_XMEM_OFF && addr < H7_EPWD_EP_BASE + H7_EPWD_EP_XMEM_OFF + H7_EPWD_COHOST_PRAM_WORDS * 4u)
		return coh_xram[(addr - (H7_EPWD_EP_BASE + H7_EPWD_EP_XMEM_OFF)) / 4u];
	return 0u;
}
static void coh_wr(u32 addr, u32 val) {
	coh_writes++;
	if (addr == H7_EPWD_EP_BASE + H7_EPWD_EP_RST_OFF) { coh_eprst_writes++; coh_eprst = val; return; }
	if (addr >= H7_EPWD_EP_BASE + H7_EPWD_EP_PMEM_OFF && addr < H7_EPWD_EP_BASE + H7_EPWD_EP_PMEM_OFF + H7_EPWD_COHOST_PRAM_WORDS * 4u) {
		u32 idx = (addr - (H7_EPWD_EP_BASE + H7_EPWD_EP_PMEM_OFF)) / 4u;
		if (coh_track_hook && idx == coh_track_hook) {
			coh_last_wr_hook = 1u;
			if (coh_fence_seen) coh_fence_before_hook = 1u;
		}
		coh_pram[idx] = val;
		return;
	}
	if (addr >= H7_EPWD_EP_BASE + H7_EPWD_EP_XMEM_OFF && addr < H7_EPWD_EP_BASE + H7_EPWD_EP_XMEM_OFF + H7_EPWD_COHOST_PRAM_WORDS * 4u)
		coh_xwrites++; /* model real Xbox silicon: EP_XMEM writes do not persist */
}
static u32 fake_rd(u32 addr) {
	if (addr == H7_EPWD_APU_BASE + H7_EPWD_REG_EPSADDR) return fake_epsaddr;
	if (addr == H7_EPWD_APU_BASE + H7_EPWD_REG_EPFADDR) return fake_epfaddr;
	if (addr == H7_EPWD_APU_BASE + H7_EPWD_REG_EPOFBASE0) return fake_epofbase0;
	if (addr == H7_EPWD_APU_BASE + H7_EPWD_REG_EPOFCUR0) return fake_epofcur0;
	if (addr == H7_EPWD_EP_BASE + H7_EPWD_EP_RST_OFF) return fake_eprst;
	if (addr >= H7_EPWD_EP_BASE + H7_EPWD_EP_XMEM_OFF && addr < H7_EPWD_EP_BASE + H7_EPWD_EP_XMEM_OFF + 64u) {
		u32 idx = (addr - (H7_EPWD_EP_BASE + H7_EPWD_EP_XMEM_OFF)) / 4u;
		if (idx == H7_EPWD_X_EP_TICKS && fake_tick_auto && fake_eprst == H7_EPWD_EPRST_RUN) fake_ep_xmem[idx]++;
		return fake_ep_xmem[idx];
	}
	return 0u;
}
static void fake_wr(u32 addr, u32 val) {
	fake_mmio_writes++;
	if (addr == H7_EPWD_EP_BASE + H7_EPWD_EP_RST_OFF) {
		if (!fake_rst_wr_seen) { fake_first_rst_wr = val; fake_rst_wr_seen = 1u; }
		fake_eprst = val;
		return;
	}
	if (addr >= H7_EPWD_EP_BASE + H7_EPWD_EP_PMEM_OFF && addr < H7_EPWD_EP_BASE + H7_EPWD_EP_PMEM_OFF + 256u) {
		fake_ep_pmem[(addr - (H7_EPWD_EP_BASE + H7_EPWD_EP_PMEM_OFF)) / 4u] = val;
		return;
	}
	if (addr >= H7_EPWD_EP_BASE + H7_EPWD_EP_XMEM_OFF && addr < H7_EPWD_EP_BASE + H7_EPWD_EP_XMEM_OFF + 64u) {
		fake_ep_xmem[(addr - (H7_EPWD_EP_BASE + H7_EPWD_EP_XMEM_OFF)) / 4u] = val;
	}
}
static void fake_reset(void) {
	fake_epsaddr = fake_epfaddr = fake_epofbase0 = fake_epofcur0 = 0u;
	fake_eprst = H7_EPWD_EPRST_HALT;
	memset(fake_ep_xmem, 0, sizeof fake_ep_xmem);
	memset(fake_ep_pmem, 0, sizeof fake_ep_pmem);
	fake_mmio_writes = fake_tick_auto = fake_first_rst_wr = fake_rst_wr_seen = 0u;
}
static void eq(const char *n, u32 got, u32 want) {
	if (got != want) { printf("FAIL %s got=0x%x want=0x%x\n", n, got, want); fails++; }
}
int main(void) {
	struct h7_epwd_mailbox mb;
	u32 fseq = 0, fframe = 0, fstage = 0, fms = 0;

	/* 1. Layout & offsets */
	eq("mb_sz", (u32)sizeof mb, 64);
	eq("off_ver", (u32)offsetof(struct h7_epwd_mailbox, version), 0x04);
	eq("off_crc", (u32)offsetof(struct h7_epwd_mailbox, crc32), 0x38);
	eq("off_res", (u32)offsetof(struct h7_epwd_mailbox, reserved), 0x3C);

	/* 2. Default ep_wd_en == 0 is a strict no-op */
	eq("en_def", ep_wd_en, 0);
	ep_wd_init(&mb, 0, 100);
	eq("init_idle", mb.ep_state, EPWD_ST_IDLE);
	eq("init_valid", ep_wd_valid(&mb), 1);
	ep_wd_pet_mb(&mb, 10, 2, 200);
	eq("pet_noop_seq", mb.seq, 0);
	eq("pet_noop_ms", mb.last_kick_ms, 100);

	/* 3. AC3_SKIP fail-closed behavior */
	ep_wd_en = 1;
	ep_wd_init(&mb, 1, 500);
	eq("ac3_state", mb.ep_state, EPWD_ST_AC3_SKIP);
	eq("ac3_cmd", mb.cmd, EPWD_CMD_DISARM);
	ep_wd_set_cmd(&mb, EPWD_CMD_ARM, 600);
	eq("ac3_refuse_arm", mb.ep_state, EPWD_ST_AC3_SKIP);
	ep_wd_pet_mb(&mb, 1, 1, 700);
	eq("ac3_pet_noop", mb.seq, 0);

	/* 4. Armed pet + CRC integrity + corruption rejection */
	ep_wd_init(&mb, 0, 1000);
	eq("arm_state", mb.ep_state, EPWD_ST_ARMED);
	eq("arm_to", mb.timeout_ms, H7_EPWD_TIMEOUT_MS);
	ep_wd_pet_mb(&mb, 42, 7, 1500);
	eq("pet_seq", mb.seq, 1);
	eq("pet_frame", mb.frame, 42);
	eq("pet_stage", mb.stage, 7);
	eq("pet_valid", ep_wd_valid(&mb), 1);
	mb.frame ^= 1u;
	eq("crc_bad", ep_wd_valid(&mb), 0);
	mb.frame ^= 1u;
	eq("crc_ok", ep_wd_valid(&mb), 1);

	/* 5. Pause/load extends timeout; disarm clears magic */
	ep_wd_set_cmd(&mb, EPWD_CMD_PAUSE_LOAD, 2000);
	eq("pause_st", mb.ep_state, EPWD_ST_PAUSED);
	eq("pause_to", mb.timeout_ms, H7_EPWD_LOAD_TIMEOUT_MS);
	ep_wd_disarm_mb(&mb);
	eq("disarm_magic", mb.magic, 0);
	eq("disarm_valid", ep_wd_valid(&mb), 0);

	/* 6. Timeout threshold math incl. 32-bit wrap */
	eq("to_before", ep_wd_timed_out(5999, 1000, 5000), 0);
	eq("to_exact", ep_wd_timed_out(6000, 1000, 5000), 1);
	eq("to_zero", ep_wd_timed_out(9999, 1000, 0), 0);
	eq("to_wrap_no", ep_wd_timed_out(0x00001377u, 0xFFFFFFF0u, 5000), 0);
	eq("to_wrap_yes", ep_wd_timed_out(0x00001378u, 0xFFFFFFF0u, 5000), 1);

	/* 7. Boot check surfaces fired sentinel and resets mailbox */
	ep_wd_init(&mb, 0, 100);
	mb.ep_state = EPWD_ST_FIRED;
	mb.fired_seq = 99;
	mb.fired_frame = 321;
	mb.fired_stage = 5;
	mb.fired_ms = 5100;
	ep_wd_seal(&mb);
	eq("boot_fired", ep_wd_boot_check(&mb, 0, 200, &fseq, &fframe, &fstage, &fms), 1);
	eq("fired_seq", fseq, 99);
	eq("fired_frame", fframe, 321);
	eq("fired_stage", fstage, 5);
	eq("fired_ms", fms, 5100);
	eq("boot_reset", mb.ep_state, EPWD_ST_ARMED);
	eq("boot_clean", ep_wd_boot_check(&mb, 0, 300, &fseq, &fframe, &fstage, &fms), 0);

	/* 8. Stale ARMED/PAUSED mailbox fails closed to IDLE when ep_wd_en == 0 */
	ep_wd_en = 1;
	ep_wd_init(&mb, 0, 100);
	eq("stale_arm_pre", mb.ep_state, EPWD_ST_ARMED);
	ep_wd_en = 0;
	eq("stale_arm_boot", ep_wd_boot_check(&mb, 0, 200, &fseq, &fframe, &fstage, &fms), 0);
	eq("stale_arm_st", mb.ep_state, EPWD_ST_IDLE);
	eq("stale_arm_cmd", mb.cmd, EPWD_CMD_DISARM);
	eq("stale_arm_to", mb.timeout_ms, 0);
	eq("stale_arm_valid", ep_wd_valid(&mb), 1);

	/* 9. Stale PAUSED mailbox fails closed to IDLE when ep_wd_en == 0 */
	ep_wd_en = 1;
	ep_wd_init(&mb, 0, 100);
	ep_wd_set_cmd(&mb, EPWD_CMD_PAUSE_LOAD, 150);
	eq("stale_pause_pre", mb.ep_state, EPWD_ST_PAUSED);
	ep_wd_en = 0;
	eq("stale_pause_boot", ep_wd_boot_check(&mb, 0, 300, &fseq, &fframe, &fstage, &fms), 0);
	eq("stale_pause_st", mb.ep_state, EPWD_ST_IDLE);
	eq("stale_pause_cmd", mb.cmd, EPWD_CMD_DISARM);

	/* 10. IEEE 802.3 CRC-32 KAT over zeroed 52-byte payload (0x04..0x37) */
	memset(&mb, 0, sizeof mb);
	eq("crc_zero52", ep_wd_crc32(&mb), 0xCC2B0FB0u);

        /* 11. Slice 1b: DSP header validation */
        {
                struct h7_epwd_dsp_hdr bad = g_h7_epwd_dsp_stub;
                u32 badw[2] = { 0x01000000u, 0u };
                u32 reset_req = 0;
                eq("dsp_stub_ok", ep_wd_dsp_validate(&g_h7_epwd_dsp_stub), 1);
                eq("dsp_stub_not_live", g_h7_epwd_dsp_stub.flags & H7_EPWD_DSP_FLAG_LIVE_OK, 0);
                bad.crc32 ^= 1u;
                eq("dsp_bad_crc", ep_wd_dsp_validate(&bad), 0);
                bad = g_h7_epwd_dsp_stub; bad.word_count = 0;
                eq("dsp_bad_cnt0", ep_wd_dsp_validate(&bad), 0);
                bad = g_h7_epwd_dsp_stub; bad.word_count = H7_EPWD_DSP_MAX_WORDS + 1u;
                eq("dsp_bad_cntmax", ep_wd_dsp_validate(&bad), 0);
                bad = g_h7_epwd_dsp_stub; bad.words = badw; bad.crc32 = ep_wd_dsp_words_crc32(badw, 2);
                eq("dsp_bad_24bit", ep_wd_dsp_validate(&bad), 0);
                bad = g_h7_epwd_dsp_stub; bad.flags = 0x00000002u;
                eq("dsp_bad_flag_unk", ep_wd_dsp_validate(&bad), 0);
                bad = g_h7_epwd_dsp_stub; bad.flags = H7_EPWD_DSP_FLAG_LIVE_OK;
                eq("dsp_bad_flag_live", ep_wd_dsp_validate(&bad), 0);

                /* 12. Slice 1b: ep_wd_arm_with_dsp off / AC3_SKIP / busy APU / bad flags / armed */
                memset(&g_h7_epwd_stat, 0, sizeof g_h7_epwd_stat);
                ep_wd_en = 0;
                eq("arm_dsp_off", ep_wd_arm_with_dsp(&mb, &g_h7_epwd_dsp_stub, 0, 0, 1000), 0);
                eq("arm_dsp_off_st", mb.ep_state, EPWD_ST_IDLE);
                eq("arm_dsp_off_ld", g_h7_epwd_stat.dsp_loaded, 0);

                ep_wd_en = 1;
                eq("arm_dsp_ac3", ep_wd_arm_with_dsp(&mb, &g_h7_epwd_dsp_stub, 1, 0, 1000), 0);
                eq("arm_dsp_ac3_st", mb.ep_state, EPWD_ST_AC3_SKIP);
                eq("arm_dsp_ac3_cnt", g_h7_epwd_stat.ac3_skips, 1);

                eq("arm_dsp_busy", ep_wd_arm_with_dsp(&mb, &g_h7_epwd_dsp_stub, 0, 1, 1000), 0);
                eq("arm_dsp_busy_st", mb.ep_state, EPWD_ST_AC3_SKIP);
                eq("arm_dsp_busy_cnt", g_h7_epwd_stat.ac3_skips, 2);

                bad = g_h7_epwd_dsp_stub; bad.flags = H7_EPWD_DSP_FLAG_LIVE_OK;
                eq("arm_dsp_live_rej", ep_wd_arm_with_dsp(&mb, &bad, 0, 0, 1000), 0);
                eq("arm_dsp_live_ld", g_h7_epwd_stat.dsp_loaded, 0);
                eq("arm_dsp_live_ok", g_h7_epwd_stat.dsp_live_ok, 0);
                bad = g_h7_epwd_dsp_stub; bad.flags = 0x00000002u;
                eq("arm_dsp_unk_rej", ep_wd_arm_with_dsp(&mb, &bad, 0, 0, 1000), 0);
                eq("arm_dsp_unk_ld", g_h7_epwd_stat.dsp_loaded, 0);

                eq("arm_dsp_ok", ep_wd_arm_with_dsp(&mb, &g_h7_epwd_dsp_stub, 0, 0, 1000), 1);
                eq("arm_dsp_ok_st", mb.ep_state, EPWD_ST_ARMED);
                eq("arm_dsp_ok_ld", g_h7_epwd_stat.dsp_loaded, 1);
                eq("arm_dsp_ok_live", g_h7_epwd_stat.dsp_live_ok, 0);

                /* 13. Slice 1b: timeout transition latches fault + reset request */
                ep_wd_pet_mb(&mb, 77, 9, 1500);
                eq("poll_early", ep_wd_poll_timeout(&mb, 6499, &reset_req), 0);
                eq("poll_early_req", reset_req, 0);
                eq("poll_fire", ep_wd_poll_timeout(&mb, 6500, &reset_req), 1);
                eq("poll_fire_req", reset_req, 1);
                eq("poll_fire_st", mb.ep_state, EPWD_ST_FIRED);
                eq("poll_fire_valid", ep_wd_valid(&mb), 1);
                eq("poll_fire_seq", mb.fired_seq, 1);
                eq("poll_fire_frame", mb.fired_frame, 77);
                eq("poll_fire_stage", mb.fired_stage, 9);
                eq("poll_fire_ms", mb.fired_ms, 6500);
                eq("poll_fire_cnt", g_h7_epwd_stat.faults, 1);
                eq("poll_repeat", ep_wd_poll_timeout(&mb, 9000, &reset_req), 0);
                eq("poll_repeat_req", reset_req, 0);
        }

        /* 14. Task 218: live-caller sequence (boot -> arm -> pet -> pause_load -> resume -> AC3_SKIP) */
        {
                memset(&g_h7_epwd_stat, 0, sizeof g_h7_epwd_stat);
                ep_wd_ac3_active = 0;
                ep_wd_en = 1;
                eq("live_boot", ep_wd_boot_check(&g_h7_epwd_mb, ep_wd_ac3_active, 100, &fseq, &fframe, &fstage, &fms), 0);
                eq("live_arm", ep_wd_arm_with_dsp(&g_h7_epwd_mb, &g_h7_epwd_dsp_stub, ep_wd_ac3_active, 0, 100), 1);
                eq("live_arm_st", g_h7_epwd_mb.ep_state, EPWD_ST_ARMED);
                ep_wd_frame_tick(10, 3, 0, 116);
                eq("live_pet1_seq", g_h7_epwd_mb.seq, 1);
                eq("live_pet1_frame", g_h7_epwd_mb.frame, 10);
                eq("live_pet1_ms", g_h7_epwd_mb.last_kick_ms, 116);
                eq("live_stat_seq", g_h7_epwd_stat.seq, 1);
                ep_wd_pause_load(200);
                eq("live_pause_st", g_h7_epwd_mb.ep_state, EPWD_ST_PAUSED);
                eq("live_pause_cmd", g_h7_epwd_mb.cmd, EPWD_CMD_PAUSE_LOAD);
                eq("live_pause_to", g_h7_epwd_mb.timeout_ms, H7_EPWD_LOAD_TIMEOUT_MS);
                ep_wd_resume_arm(500);
                eq("live_resume_st", g_h7_epwd_mb.ep_state, EPWD_ST_ARMED);
                eq("live_resume_to", g_h7_epwd_mb.timeout_ms, H7_EPWD_TIMEOUT_MS);
                ep_wd_frame_tick(11, 3, 0, 516);
                eq("live_pet2_seq", g_h7_epwd_mb.seq, 2);
                /* AC3 flips live -> immediate fail-closed AC3_SKIP */
                ep_wd_frame_tick(12, 3, 1, 532);
                eq("live_ac3_st", g_h7_epwd_mb.ep_state, EPWD_ST_AC3_SKIP);
                eq("live_ac3_cmd", g_h7_epwd_mb.cmd, EPWD_CMD_DISARM);
                eq("live_ac3_seq_reset", g_h7_epwd_mb.seq, 0);
                eq("live_ac3_cnt", g_h7_epwd_stat.ac3_skips, 1);
                eq("live_ac3_valid", ep_wd_valid(&g_h7_epwd_mb), 1);
                ep_wd_resume_arm(600);
                eq("live_ac3_refuse_resume", g_h7_epwd_mb.ep_state, EPWD_ST_AC3_SKIP);
                eq("live_ac3_cnt2", g_h7_epwd_stat.ac3_skips, 2);
                /* PR #1082 blocker #1 fix: AC3 clearing (1 -> 0) re-arms when ep_wd_en == 1 */
                ep_wd_set_ac3_active(0, 700);
                eq("live_ac3_clear_rearm", g_h7_epwd_mb.ep_state, EPWD_ST_ARMED);
                eq("live_ac3_clear_valid", ep_wd_valid(&g_h7_epwd_mb), 1);
        }

        /* 15. Slice 1c/1d: DSP56300 mailbox-poll prog, live gate, AC3_SKIP, FIRED latch, poll-before-pet */
        {
                u32 reset_req = 0, to_ms = 0;
                u32 prev_fseq, prev_fms;
                struct h7_epwd_dsp_hdr live_hdr = g_h7_epwd_dsp_prog;
                live_hdr.flags = H7_EPWD_DSP_FLAG_LIVE_OK;

                memset(&g_h7_epwd_stat, 0, sizeof g_h7_epwd_stat);
                ep_wd_en = 1;
                ep_wd_dsp_live_en = 0;
                ep_wd_ac3_active = 0;
                eq("s1c_prog_crc", ep_wd_dsp_words_crc32(g_h7_epwd_dsp_prog.words, g_h7_epwd_dsp_prog.word_count), g_h7_epwd_dsp_prog.crc32);
                eq("s1c_prog_live_ok", g_h7_epwd_dsp_prog.flags, 0u);
                eq("s1c_prog_jeq", g_h7_epwd_dsp_prog.words[6], 0x0AF0AAu);
                eq("s1c_prog_store_x0", g_h7_epwd_dsp_prog.words[8], 0x440200u);
                eq("s1c_prog_dec_cd", g_h7_epwd_dsp_prog.words[14], 0x00000Au);
                eq("s1c_prog_fault_wr", g_h7_epwd_dsp_prog.words[23], 0x500600u);
                eq("s1c_prog_tick_inc", g_h7_epwd_dsp_prog.words[26], 0x000008u);
                eq("s1c_prog_no_wait", g_h7_epwd_dsp_prog.words[28], 0x000000u);
                eq("s1c_loads_after_rst", offsetof(struct h7_epwd_status, dsp_loads) > offsetof(struct h7_epwd_status, self_resets), 1);
                eq("s1c_live_gate_off", ep_wd_dsp_validate_ex(&live_hdr, 0), 0);
                eq("s1c_live_gate_on", ep_wd_dsp_validate_ex(&live_hdr, 1), 1);
                eq("s1c_try_load_gated", ep_wd_dsp_try_load(&g_h7_epwd_mb, &live_hdr, 0, 0, 1000), 0);
                eq("s1c_validated_0", g_h7_epwd_stat.dsp_validated, 0);

                ep_wd_dsp_live_en = 1;
                eq("s1c_try_load_ac3", ep_wd_dsp_try_load(&g_h7_epwd_mb, &live_hdr, 1, 0, 1000), 0);
                eq("s1c_try_load_ac3_st", g_h7_epwd_mb.ep_state, EPWD_ST_AC3_SKIP);
                eq("s1c_try_load_busy", ep_wd_dsp_try_load(&g_h7_epwd_mb, &live_hdr, 0, 1, 1000), 0);
                eq("s1c_try_load_busy_st", g_h7_epwd_mb.ep_state, EPWD_ST_AC3_SKIP);
                eq("s1c_try_load_ok", ep_wd_dsp_try_load(&g_h7_epwd_mb, &live_hdr, 0, 0, 1000), 1);
                eq("s1c_try_load_ok_st", g_h7_epwd_mb.ep_state, EPWD_ST_ARMED);
                eq("s1c_validated_1", g_h7_epwd_stat.dsp_validated, 1);
                eq("s1c_live_ok_0", g_h7_epwd_stat.dsp_live_ok, 0);

                /* R2 Blocker 1a: normal cadence pets without firing */
                eq("s1c_svc_pet", ep_wd_service_tick(&g_h7_epwd_mb, 5, 8, 0, 1500, &to_ms, &reset_req), 0);
                eq("s1c_svc_pet_req", reset_req, 0);
                eq("s1c_svc_pet_seq", g_h7_epwd_mb.seq, 1);
                eq("s1c_svc_pet_frame", g_h7_epwd_mb.frame, 5);

                /* R2 Blocker 1b: stale ARMED deadline (>5 s) fires on poll before pet */
                eq("s1c_svc_arm_fire", ep_wd_service_tick(&g_h7_epwd_mb, 6, 8, 0, 6500, &to_ms, &reset_req), 1);
                eq("s1c_svc_arm_req", reset_req, 1);
                eq("s1c_svc_arm_to", to_ms, H7_EPWD_TIMEOUT_MS);
                eq("s1c_svc_arm_frame", g_h7_epwd_mb.fired_frame, 5);
                eq("s1c_self_resets", g_h7_epwd_stat.self_resets, 1);
                prev_fseq = g_h7_epwd_mb.fired_seq;
                prev_fms = g_h7_epwd_mb.fired_ms;

                /* R2 Blocker 2: FIRED resists pause/resume/AC3 AND arm_with_dsp/try_load (ac3=0/1) */
                ep_wd_pause_load(6600);
                eq("s1c_fired_keep_pause", g_h7_epwd_mb.ep_state, EPWD_ST_FIRED);
                ep_wd_resume_arm(6700);
                eq("s1c_fired_keep_resume", g_h7_epwd_mb.ep_state, EPWD_ST_FIRED);
                ep_wd_set_ac3_active(1, 6800);
                eq("s1c_fired_keep_ac3", g_h7_epwd_mb.ep_state, EPWD_ST_FIRED);
                eq("s1c_fired_refuse_try0", ep_wd_dsp_try_load(&g_h7_epwd_mb, &live_hdr, 0, 0, 6900), 0);
                eq("s1c_fired_keep_try0_st", g_h7_epwd_mb.ep_state, EPWD_ST_FIRED);
                eq("s1c_fired_refuse_try1", ep_wd_dsp_try_load(&g_h7_epwd_mb, &live_hdr, 1, 0, 6950), 0);
                eq("s1c_fired_keep_try1_st", g_h7_epwd_mb.ep_state, EPWD_ST_FIRED);
                eq("s1c_fired_refuse_arm", ep_wd_arm_with_dsp(&g_h7_epwd_mb, &live_hdr, 0, 0, 6960), 0);
                eq("s1c_fired_keep_seq", g_h7_epwd_mb.fired_seq, prev_fseq);
                eq("s1c_fired_keep_ms", g_h7_epwd_mb.fired_ms, prev_fms);

                /* R2 Blocker 1c: stale PAUSED deadline (>30 s) fires with LOAD_TIMEOUT_MS */
                ep_wd_ac3_active = 0;
                eq("s1c_p_boot", ep_wd_boot_check(&g_h7_epwd_mb, 0, 10000, &fseq, &fframe, &fstage, &fms), 1);
                ep_wd_pause_load(10000);
                eq("s1c_p_st", g_h7_epwd_mb.ep_state, EPWD_ST_PAUSED);
                eq("s1c_p_early", ep_wd_service_tick(&g_h7_epwd_mb, 10, 8, 0, 39999, &to_ms, &reset_req), 0);
                eq("s1c_p_fire", ep_wd_service_tick(&g_h7_epwd_mb, 11, 8, 0, 70000, &to_ms, &reset_req), 1);
                eq("s1c_p_fire_req", reset_req, 1);
                eq("s1c_p_fire_to", to_ms, H7_EPWD_LOAD_TIMEOUT_MS);
                ep_wd_dsp_live_en = 0;
        }

        /* 16. Slice 1d: fake-MMIO APU AC3 probe (no override latch) + SRAM loader + X_HOST_SEQ pet */
        {
                u32 i, to_ms = 0u, reset_req = 0u;
                struct h7_epwd_dsp_hdr live_hdr = g_h7_epwd_dsp_prog;
                live_hdr.flags = H7_EPWD_DSP_FLAG_LIVE_OK;
                ep_wd_set_mmio_hooks(fake_rd, fake_wr);
                memset(&g_h7_epwd_stat, 0, sizeof g_h7_epwd_stat);
                ep_wd_en = 1;
                ep_wd_dsp_live_en = 0;
                ep_wd_ac3_active = 0;
                ep_wd_ac3_probed = 0;
                ep_wd_st = EPWD_ST_IDLE;
                ep_wd_init(&g_h7_epwd_mb, 0, 100);

                /* 16a. live_en == 0 OR validate-only (flags==0): ZERO MMIO writes, dsp_live_ok == 0 */
                fake_reset();
                eq("s1d_gated_ret", ep_wd_dsp_upload_and_start(&g_h7_epwd_mb, &live_hdr, 0, 200, 4), 0);
                eq("s1d_gated_wr", fake_mmio_writes, 0);
                eq("s1d_gated_live", g_h7_epwd_stat.dsp_live_ok, 0);
                eq("s1d_gated_loads", g_h7_epwd_stat.dsp_loads, 0);

                ep_wd_dsp_live_en = 1;
                {
                        struct h7_epwd_dsp_hdr val_hdr = g_h7_epwd_dsp_prog;
                        val_hdr.flags = 0u;
                        fake_reset();
                        eq("s1d_valonly_ret", ep_wd_dsp_upload_and_start(&g_h7_epwd_mb, &val_hdr, 0, 205, 4), 0);
                        eq("s1d_valonly_wr", fake_mmio_writes, 0);
                }

                /* 16b. Stale EPSADDR/EPOFBASE0 while cleanly halted in reset -> idle (0); partial reset -> fail closed (1) */
                fake_reset(); fake_epsaddr = 0x1000u; fake_epofbase0 = 0x2000u;
                eq("s1d_stale_halted_ok", ep_wd_probe_ac3_active(), 0);
                eq("s1d_stale_probed_0", ep_wd_ac3_probed, 0);

                fake_reset(); fake_eprst = H7_EPWD_EPRST_RST;
                eq("s1d_part_rst_1", ep_wd_probe_ac3_active(), 1);
                fake_reset(); fake_eprst = H7_EPWD_EPRST_DSPRST;
                eq("s1d_part_rst_2", ep_wd_probe_ac3_active(), 1);

                /* 16b2. Manual override vs live probe separation: busy -> clear -> re-arms! */
                fake_reset(); fake_eprst = H7_EPWD_EPRST_RUN; fake_ep_xmem[H7_EPWD_X_MAGIC] = 0x123456u;
                eq("s1d_foreign_probe", ep_wd_probe_ac3_active(), 1);
                eq("s1d_foreign_ov_0", ep_wd_ac3_active, 0);
                ep_wd_service_tick(&g_h7_epwd_mb, 1, 8, ep_wd_probe_ac3_active(), 210, &to_ms, &reset_req);
                eq("s1d_busy_skip_st", g_h7_epwd_mb.ep_state, EPWD_ST_AC3_SKIP);
                eq("s1d_busy_ov_still_0", ep_wd_ac3_active, 0);
                /* EP goes idle (halted in reset) -> probe clears to 0 -> next tick cleanly re-arms */
                fake_reset();
                eq("s1d_clear_probe_0", ep_wd_probe_ac3_active(), 0);
                ep_wd_service_tick(&g_h7_epwd_mb, 2, 8, ep_wd_probe_ac3_active(), 226, &to_ms, &reset_req);
                eq("s1d_clear_rearm_st", g_h7_epwd_mb.ep_state, EPWD_ST_ARMED);
                eq("s1d_clear_pet_seq", g_h7_epwd_mb.seq, 1u);

                /* Override argument forces AC3_SKIP with ZERO writes */
                fake_reset();
                eq("s1d_ov_ret", ep_wd_dsp_upload_and_start(&g_h7_epwd_mb, &live_hdr, 1, 230, 4), 0);
                eq("s1d_ov_st", g_h7_epwd_mb.ep_state, EPWD_ST_AC3_SKIP);
                eq("s1d_ov_wr", fake_mmio_writes, 0);

                /* 16c. FIRED latch refuses upload, ZERO writes, fired_* intact */
                fake_reset();
                g_h7_epwd_mb.ep_state = EPWD_ST_FIRED;
                g_h7_epwd_mb.fired_seq = 55u;
                g_h7_epwd_mb.fired_ms = 9999u;
                ep_wd_st = EPWD_ST_FIRED;
                ep_wd_seal(&g_h7_epwd_mb);
                eq("s1d_fired_ret", ep_wd_dsp_upload_and_start(&g_h7_epwd_mb, &live_hdr, 0, 240, 4), 0);
                eq("s1d_fired_wr", fake_mmio_writes, 0);
                eq("s1d_fired_seq", g_h7_epwd_mb.fired_seq, 55u);
                eq("s1d_fired_ms", g_h7_epwd_mb.fired_ms, 9999u);

                /* 16d. Idle EP with stalled ticks fails closed and re-halts EP */
                ep_wd_init(&g_h7_epwd_mb, 0, 300);
                fake_reset(); fake_tick_auto = 0u;
                eq("s1d_stall_ret", ep_wd_dsp_upload_and_start(&g_h7_epwd_mb, &live_hdr, 0, 310, 4), 0);
                eq("s1d_stall_halted", fake_eprst, H7_EPWD_EPRST_HALT);
                eq("s1d_stall_live", g_h7_epwd_stat.dsp_live_ok, 0);

                /* 16e. Full happy path: halt -> P-RAM words -> X-RAM scratch -> release -> tick verified -> X_HOST_SEQ pet */
                ep_wd_init(&g_h7_epwd_mb, 0, 400);
                fake_reset(); fake_tick_auto = 1u;
                eq("s1d_ok_ret", ep_wd_dsp_upload_and_start(&g_h7_epwd_mb, &live_hdr, 0, 410, 4), 1);
                eq("s1d_ok_first_halt", fake_first_rst_wr, H7_EPWD_EPRST_HALT);
                eq("s1d_ok_running", fake_eprst, H7_EPWD_EPRST_RUN);
                eq("s1d_ok_xmagic", fake_ep_xmem[H7_EPWD_X_MAGIC], H7_EPWD_X_MAGIC_VAL);
                eq("s1d_ok_live", g_h7_epwd_stat.dsp_live_ok, 1);
                eq("s1d_ok_loads", g_h7_epwd_stat.dsp_loads, 1);
                eq("s1d_ok_ticks", g_h7_epwd_mb.ep_ticks, 1u);
                for (i = 0u; i < live_hdr.word_count; i++)
                        eq("s1d_ok_pmem", fake_ep_pmem[i], live_hdr.words[i]);
                /* Subsequent service_tick pets advance X_HOST_SEQ in fake EP X-RAM */
                ep_wd_service_tick(&g_h7_epwd_mb, 10, 8, 0, 426, &to_ms, &reset_req);
                eq("s1d_pet_xhost_1", fake_ep_xmem[H7_EPWD_X_HOST_SEQ], 1u);
                ep_wd_service_tick(&g_h7_epwd_mb, 11, 8, 0, 442, &to_ms, &reset_req);
                eq("s1d_pet_xhost_2", fake_ep_xmem[H7_EPWD_X_HOST_SEQ], 2u);

                /* 16f. Validate-only program (flags==0) + live_en==1 over 5 wired ticks:
                 * validation refusal must NOT disarm mailbox; seq advances 1..5, valid stays 1, 0 MMIO writes */
                {
                        struct h7_epwd_dsp_hdr val_only_hdr = g_h7_epwd_dsp_prog;
                        val_only_hdr.flags = 0u;
                        ep_wd_init(&g_h7_epwd_mb, 0, 500);
                        g_h7_epwd_stat.dsp_live_ok = 0u;
                        fake_reset(); fake_tick_auto = 0u;
                        for (i = 1u; i <= 5u; i++) {
                                eq("s1d_ship_up", ep_wd_dsp_upload_and_start(&g_h7_epwd_mb, &val_only_hdr, 0, 500u + i * 16u, 4), 0u);
                                eq("s1d_ship_valid", ep_wd_valid(&g_h7_epwd_mb), 1u);
                                eq("s1d_ship_st", g_h7_epwd_mb.ep_state, EPWD_ST_ARMED);
                                eq("s1d_ship_tick", ep_wd_service_tick(&g_h7_epwd_mb, i, 8, 0, 500u + i * 16u, &to_ms, &reset_req), 0u);
                                eq("s1d_ship_seq", g_h7_epwd_mb.seq, i);
                        }
                        eq("s1d_ship_wr", fake_mmio_writes, 0u);
                }

                ep_wd_set_mmio_hooks(0, 0);
                ep_wd_dsp_live_en = 0;
        }

	/* 17. Slice 2b PR A: co-host zero caves + overlay fingerprint (read-only) */
	{
		static u32 pram[H7_EPWD_COHOST_PRAM_WORDS];
		static u32 xcave[H7_EPWD_COHOST_X_WORDS];
		struct h7_epwd_cohost_desc descs[2];
		const struct h7_epwd_cohost_desc *hit;
		u32 i, nz = 0xFFFFu, crc0;
		eq("co_p_base", H7_EPWD_COHOST_P_BASE, 0x012Eu);
		eq("co_p_words", H7_EPWD_COHOST_P_WORDS, 82u);
		eq("co_x_base", H7_EPWD_COHOST_X_BASE, 0x0FC0u);
		eq("co_x_words", H7_EPWD_COHOST_X_WORDS, 64u);
		eq("co_desc_sz", (u32)sizeof descs[0], 16u);
		eq("co_live_en", ep_wd_dsp_live_en, 0u);
		eq("co_prog_flags", g_h7_epwd_dsp_prog.flags, 0u);
		for (i = 0u; i < H7_EPWD_COHOST_PRAM_WORDS; i++)
			pram[i] = ((i * 0x9E37u) + 0x123u) & H7_EPWD_COHOST_WORD_MASK;
		memset(pram + H7_EPWD_COHOST_P_BASE, 0,
		       H7_EPWD_COHOST_P_WORDS * sizeof(u32));
		memset(xcave, 0, sizeof xcave);
		/* Clean caves pass; pre-written X_MAGIC passes; high bits masked. */
		eq("co_clean", ep_wd_verify_zero_caves(pram + H7_EPWD_COHOST_P_BASE, xcave, &nz), 1u);
		eq("co_clean_nz", nz, 0u);
		xcave[H7_EPWD_COHOST_X_MAILBOX_OFF] = H7_EPWD_X_MAGIC_VAL;
		eq("co_magic", ep_wd_verify_zero_caves(pram + H7_EPWD_COHOST_P_BASE, xcave, &nz), 1u);
		eq("co_magic_nz", nz, 0u);
		xcave[H7_EPWD_COHOST_X_MAILBOX_OFF] = 0u;
		pram[H7_EPWD_COHOST_P_BASE] = 0xFF000000u;
		eq("co_masked", ep_wd_verify_zero_caves(pram + H7_EPWD_COHOST_P_BASE, xcave, &nz), 1u);
		pram[H7_EPWD_COHOST_P_BASE] = 0u;
		/* One non-zero word in either cave fails closed with its count. */
		pram[H7_EPWD_COHOST_P_BASE + H7_EPWD_COHOST_P_WORDS - 1u] = 1u;
		eq("co_p_dirty", ep_wd_verify_zero_caves(pram + H7_EPWD_COHOST_P_BASE, xcave, &nz), 0u);
		eq("co_p_dirty_nz", nz, 1u);
		pram[H7_EPWD_COHOST_P_BASE + H7_EPWD_COHOST_P_WORDS - 1u] = 0u;
		xcave[H7_EPWD_COHOST_X_OVERLAY_OFF] = H7_EPWD_OVERLAY_AC3_51;
		eq("co_x_dirty", ep_wd_verify_zero_caves(pram + H7_EPWD_COHOST_P_BASE, xcave, &nz), 0u);
		eq("co_x_dirty_nz", nz, 1u);
		xcave[H7_EPWD_COHOST_X_OVERLAY_OFF] = 0u;
		eq("co_null", ep_wd_verify_zero_caves(0, xcave, &nz), 0u);
		eq("co_null_nz", nz, H7_EPWD_COHOST_P_WORDS + H7_EPWD_COHOST_X_WORDS);
		/* CRC excludes cave + hook words, but nothing else. */
		crc0 = ep_wd_crc32_pram_excl(pram, H7_EPWD_COHOST_P_BASE,
			H7_EPWD_COHOST_P_WORDS, 0x200u, 1u);
		pram[H7_EPWD_COHOST_P_BASE + 3u] ^= 0xABCDEu;
		pram[0x200u] ^= 0x12345u;
		eq("co_crc_excl", ep_wd_crc32_pram_excl(pram, H7_EPWD_COHOST_P_BASE,
			H7_EPWD_COHOST_P_WORDS, 0x200u, 1u), crc0);
		pram[H7_EPWD_COHOST_P_BASE + 3u] ^= 0xABCDEu;
		pram[0x201u] ^= 1u;
		eq("co_crc_outside", ep_wd_crc32_pram_excl(pram, H7_EPWD_COHOST_P_BASE,
			H7_EPWD_COHOST_P_WORDS, 0x200u, 1u) != crc0, 1u);
		pram[0x201u] ^= 1u;
		eq("co_crc_null", ep_wd_crc32_pram_excl(0, 0u, 0u, 0u, 0u), 0u);
		/* Span CRC over immutable kernel span [0x01A3, 0x02E0) (#763 task-273). */
		{
			u32 scrc0 = ep_wd_crc32_pram_span(pram, H7_EPWD_COHOST_KERN_BASE,
				H7_EPWD_COHOST_KERN_WORDS, 0x01A7u, 1u);
			eq("co_span_null", ep_wd_crc32_pram_span(0, H7_EPWD_COHOST_KERN_BASE,
				H7_EPWD_COHOST_KERN_WORDS, 0x01A7u, 1u), 0u);
			eq("co_span_zero", ep_wd_crc32_pram_span(pram, H7_EPWD_COHOST_KERN_BASE,
				0u, 0x01A7u, 1u), 0u);
			eq("co_span_oob", ep_wd_crc32_pram_span(pram, H7_EPWD_COHOST_PRAM_WORDS,
				4u, 0x01A7u, 1u), 0u);
			pram[0x0100u] ^= 0x11111u; /* dynamic overlay area outside kernel span */
			pram[0x02E0u] ^= 0x22222u; /* first word past kernel span */
			pram[0x01A7u] ^= 0x33333u; /* excluded hook word */
			eq("co_span_dyn_ok", ep_wd_crc32_pram_span(pram, H7_EPWD_COHOST_KERN_BASE,
				H7_EPWD_COHOST_KERN_WORDS, 0x01A7u, 1u), scrc0);
			pram[0x01A7u] ^= 0x33333u;
			pram[0x0100u] ^= 0x11111u;
			pram[0x02E0u] ^= 0x22222u;
		}
		/* Fingerprint: Stereo image matches Stereo via immutable kernel span, not 5.1. */
		memset(descs, 0, sizeof descs);
		descs[0].overlay_id = H7_EPWD_OVERLAY_STEREO;
		descs[0].hook_word_off = 0x01A7u;
		descs[0].orig_word_len = 1u;
		descs[0].crc32_expected = ep_wd_crc32_pram_span(pram,
			H7_EPWD_COHOST_KERN_BASE, H7_EPWD_COHOST_KERN_WORDS, 0x01A7u, 1u);
		descs[0].orig_crc32 = ep_wd_dsp_words_crc32(&pram[0x01A7u], 1u);
		descs[1].overlay_id = H7_EPWD_OVERLAY_AC3_51;
		descs[1].hook_word_off = 0x0200u;
		descs[1].orig_word_len = 2u;
		descs[1].crc32_expected = descs[0].crc32_expected ^ 1u; /* some other image */
		descs[1].orig_crc32 = ep_wd_dsp_words_crc32(&pram[0x0200u], 2u);
		ep_wd_set_mmio_hooks(fake_rd, fake_wr);
		fake_reset();
		hit = ep_wd_fingerprint_overlay(pram, xcave, descs, 2u);
		eq("co_fp_stereo", hit ? hit->overlay_id : 0u, H7_EPWD_OVERLAY_STEREO);
		eq("co_fp_no_writes", fake_mmio_writes, 0u);
		/* Dynamic overlay swap outside kernel span still matches Stereo. */
		pram[0x10u] ^= 1u;
		hit = ep_wd_fingerprint_overlay(pram, xcave, descs, 2u);
		eq("co_fp_dyn_swap_ok", hit ? hit->overlay_id : 0u, H7_EPWD_OVERLAY_STEREO);
		/* Unknown kernel (one word inside [0x01A3, 0x02E0) changed) -> NULL. */
		pram[H7_EPWD_COHOST_KERN_BASE] ^= 1u;
		eq("co_fp_unknown", ep_wd_fingerprint_overlay(pram, xcave, descs, 2u) != 0, 0u);
		/* Same image described as the 5.1 descriptor -> 5.1 match. */
		descs[1].crc32_expected = ep_wd_crc32_pram_span(pram,
			H7_EPWD_COHOST_KERN_BASE, H7_EPWD_COHOST_KERN_WORDS, 0x0200u, 2u);
		hit = ep_wd_fingerprint_overlay(pram, xcave, descs, 2u);
		eq("co_fp_ac3", hit ? hit->overlay_id : 0u, H7_EPWD_OVERLAY_AC3_51);
		/* Non-zero cave fails closed even though the CRC still matches. */
		pram[H7_EPWD_COHOST_P_BASE] = 7u;
		eq("co_fp_dirty_cave", ep_wd_fingerprint_overlay(pram, xcave, descs, 2u) != 0, 0u);
		pram[H7_EPWD_COHOST_P_BASE] = 0u;
		/* Unpopulated / malformed descriptors and empty tables -> NULL. */
		descs[1].crc32_expected = 0u;
		eq("co_fp_unpopulated", ep_wd_fingerprint_overlay(pram, xcave, descs, 2u) != 0, 0u);
		eq("co_fp_empty", ep_wd_fingerprint_overlay(pram, xcave, descs, 0u) != 0, 0u);
		eq("co_fp_null", ep_wd_fingerprint_overlay(0, xcave, descs, 2u) != 0, 0u);
		eq("co_fp_no_writes2", fake_mmio_writes, 0u);
		ep_wd_set_mmio_hooks(0, 0);
	}

	/* 18. Slice 2b PR B + task-274: register-preserving P-RAM co-host routine sim (63 words at ORG P:$012E) */
	{
		static u32 pdata[H7_EPWD_COHOST_PDATA_WORDS];
		static u32 prog[H7_EPWD_COHOST_PROG_WORDS];
		u32 i, sp, pc, steps, sr, a2, a1, a0, x0, y0;
		u32 init_sr = 0x00D3B5u; /* non-zero CCR, S1:S0, I1:I0 bits */
		u32 init_a2 = 0x00005Au, init_a1 = 0xABCDEFu, init_a0 = 0x123456u;
		u32 init_x0 = 0x765432u, init_y0 = 0xFEDCB9u;
		const u32 ret_va = 0x000456u;
		int pass;

		eq("coh_words", g_h7_epwd_cohost_prog.word_count, 64u);
		eq("coh_fit_max", g_h7_epwd_cohost_prog.word_count <= H7_EPWD_DSP_MAX_WORDS, 1u);
		eq("coh_fit_pcode", g_h7_epwd_cohost_prog.word_count + 2u <= H7_EPWD_COHOST_PCODE_WORDS, 1u);
		eq("coh_pdata_end", H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_COHOST_PDATA_WORDS, H7_EPWD_COHOST_P_BASE + H7_EPWD_COHOST_P_WORDS);
		eq("coh_pdata_no_kern", H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_COHOST_PDATA_WORDS <= H7_EPWD_COHOST_KERN_BASE, 1u);
		eq("coh_flags0", g_h7_epwd_cohost_prog.flags, 0u);
		eq("coh_live0", ep_wd_dsp_live_en, 0u);
		eq("coh_valid", ep_wd_dsp_validate(&g_h7_epwd_cohost_prog), 1u);
		eq("coh_valid_live", ep_wd_dsp_validate_ex(&g_h7_epwd_cohost_prog, 1u), 1u);
		eq("coh_crc", g_h7_epwd_cohost_prog.crc32, 0x3D09743Fu);
		eq("coh_ret_op", g_h7_epwd_cohost_prog_words[H7_EPWD_COHOST_RET_JMP_OFF], 0x0AF080u);
		eq("coh_ret_zero", g_h7_epwd_cohost_prog_words[H7_EPWD_COHOST_RET_PATCH_OFF], 0x000000u);
		for (i = 0u; i < H7_EPWD_COHOST_PROG_WORDS; i++) {
			u32 w = g_h7_epwd_cohost_prog_words[i];
			eq("coh_24bit", w & 0xFF000000u, 0u);
			eq("coh_no_wait", w == 0x000086u, 0u); /* no WAIT instruction */
			eq("coh_no_omr", w == 0x0770BAu || w == 0x07F0BAu, 0u);
			eq("coh_no_ori_mr", w == 0x0003F8u, 0u);
		}
		memcpy(prog, g_h7_epwd_cohost_prog_words, sizeof prog);
		prog[H7_EPWD_COHOST_RET_PATCH_OFF] = ret_va;

		/* Run 3 passes: 0=reload, 1=countdown dec, 2=fault latch */
		for (pass = 0; pass < 3; pass++) {
			memset(pdata, 0, sizeof pdata);
			pdata[H7_EPWD_X_MAGIC] = H7_EPWD_X_MAGIC_VAL;
			pdata[H7_EPWD_X_TIMEOUT_ITERS] = 2u;
			if (pass == 0) {
				pdata[H7_EPWD_X_HOST_SEQ] = 7u;
				pdata[H7_EPWD_X_LAST_SEQ] = 6u;
				pdata[H7_EPWD_X_COUNTDOWN] = 99u;
				pdata[H7_EPWD_X_EP_TICKS] = 10u;
			} else if (pass == 1) {
				pdata[H7_EPWD_X_HOST_SEQ] = 7u;
				pdata[H7_EPWD_X_LAST_SEQ] = 7u;
				pdata[H7_EPWD_X_COUNTDOWN] = 2u;
				pdata[H7_EPWD_X_EP_TICKS] = 11u;
			} else {
				pdata[H7_EPWD_X_HOST_SEQ] = 7u;
				pdata[H7_EPWD_X_LAST_SEQ] = 7u;
				pdata[H7_EPWD_X_COUNTDOWN] = 1u;
				pdata[H7_EPWD_X_EP_TICKS] = 12u;
			}
			sr = init_sr; a2 = init_a2; a1 = init_a1; a0 = init_a0;
			x0 = init_x0; y0 = init_y0; sp = 0u;
			pc = H7_EPWD_COHOST_P_BASE;
			for (steps = 0u; steps < 64u && pc != ret_va; steps++) {
				u32 idx = pc - H7_EPWD_COHOST_P_BASE;
				u32 op = prog[idx];
				u32 ea = (idx + 1u < H7_EPWD_COHOST_PROG_WORDS) ? prog[idx + 1u] : 0u;
				u32 off = ea - H7_EPWD_COHOST_PDATA_BASE;
				if (op == 0x0770B9u) { pdata[off] = sr & 0xFFFFFFu; pc += 2u; }
				else if (op == 0x07F0B9u) { sr = pdata[off] & 0xFFFFFFu; pc += 2u; }
				else if (op == 0x07708Cu) { pdata[off] = a1 & 0xFFFFFFu; pc += 2u; }
				else if (op == 0x077088u) { pdata[off] = a0 & 0xFFFFFFu; pc += 2u; }
				else if (op == 0x07708Au) { pdata[off] = a2 & 0xFFu; pc += 2u; }
				else if (op == 0x077084u) { pdata[off] = x0 & 0xFFFFFFu; pc += 2u; }
				else if (op == 0x077086u) { pdata[off] = y0 & 0xFFFFFFu; pc += 2u; }
				else if (op == 0x07F08Cu) { a1 = pdata[off] & 0xFFFFFFu; a0 = 0u; a2 = (a1 & 0x800000u) ? 0xFFu : 0x00u; pc += 2u; }
				else if (op == 0x07F088u) { a0 = pdata[off] & 0xFFFFFFu; pc += 2u; }
				else if (op == 0x07F08Au) { a2 = pdata[off] & 0xFFu; pc += 2u; }
				else if (op == 0x07F084u) { x0 = pdata[off] & 0xFFFFFFu; pc += 2u; }
				else if (op == 0x07F086u) { y0 = pdata[off] & 0xFFFFFFu; pc += 2u; }
				else if (op == 0x200041u) { a1 = x0 & 0xFFFFFFu; a0 = 0u; a2 = (a1 & 0x800000u) ? 0xFFu : 0x00u; pc += 1u; }
				else if (op == 0x200055u) { sr = (a1 == y0 && a0 == 0u) ? (sr | 4u) : (sr & ~4u); pc += 1u; }
				else if (op == 0x200013u) { a2 = a1 = a0 = 0u; pc += 1u; }
				else if (op == 0x200003u) { sr = (a2 == 0u && a1 == 0u && a0 == 0u) ? (sr | 4u) : (sr & ~4u); pc += 1u; }
				else if (op == 0x00000Au) {
					uint64_t v = (((uint64_t)a2 << 48) | ((uint64_t)a1 << 24) | a0) - 1ull;
					a2 = (u32)((v >> 48) & 0xFFu); a1 = (u32)((v >> 24) & 0xFFFFFFu); a0 = (u32)(v & 0xFFFFFFu);
					sr = (a2 == 0u && a1 == 0u && a0 == 0u) ? (sr | 4u) : (sr & ~4u);
					pc += 1u;
				} else if (op == 0x000008u) {
					uint64_t v = (((uint64_t)a2 << 48) | ((uint64_t)a1 << 24) | a0) + 1ull;
					a2 = (u32)((v >> 48) & 0xFFu); a1 = (u32)((v >> 24) & 0xFFFFFFu); a0 = (u32)(v & 0xFFFFFFu);
					pc += 1u;
				} else if (op == 0x0AF080u) { pc = ea; }
				else if (op == 0x0AF0AAu) { pc = (sr & 4u) ? ea : (pc + 2u); }
				else if (op == 0x0AF0A2u) { pc = (sr & 4u) ? (pc + 2u) : ea; }
				else { eq("coh_bad_op", op, 0u); break; }
			}
			eq("coh_ret_pc", pc, ret_va);
			eq("coh_sp_zero", sp, 0u);
			eq("coh_sr_pres", sr, init_sr);
			eq("coh_a2_pres", a2, init_a2);
			eq("coh_a1_pres", a1, init_a1);
			eq("coh_a0_pres", a0, init_a0);
			eq("coh_x0_pres", x0, init_x0);
			eq("coh_y0_pres", y0, init_y0);
			if (pass == 0) {
				eq("coh_p0_last", pdata[H7_EPWD_X_LAST_SEQ], 7u);
				eq("coh_p0_cd", pdata[H7_EPWD_X_COUNTDOWN], 2u);
				eq("coh_p0_tick", pdata[H7_EPWD_X_EP_TICKS], 11u);
				eq("coh_p0_flt", pdata[H7_EPWD_X_FAULT_FLAG], 0u);
			} else if (pass == 1) {
				eq("coh_p1_cd", pdata[H7_EPWD_X_COUNTDOWN], 1u);
				eq("coh_p1_tick", pdata[H7_EPWD_X_EP_TICKS], 12u);
				eq("coh_p1_flt", pdata[H7_EPWD_X_FAULT_FLAG], 0u);
			} else {
				eq("coh_p2_cd", pdata[H7_EPWD_X_COUNTDOWN], 0u);
				eq("coh_p2_tick", pdata[H7_EPWD_X_EP_TICKS], 13u);
				eq("coh_p2_flt", pdata[H7_EPWD_X_FAULT_FLAG], 1u);
				eq("coh_p2_fseq", pdata[H7_EPWD_X_FAULT_SEQ], 7u);
			}
		}
		/* Task-283: 20 post-latch ticks keep P_COUNTDOWN==0, FAULT_FLAG==1, FAULT_SEQ==7, ticks climbing */
		for (pass = 0; pass < 20; pass++) {
			sr = init_sr; a2 = init_a2; a1 = init_a1; a0 = init_a0;
			x0 = init_x0; y0 = init_y0; sp = 0u;
			pc = H7_EPWD_COHOST_P_BASE;
			for (steps = 0u; steps < 64u && pc != ret_va; steps++) {
				u32 idx = pc - H7_EPWD_COHOST_P_BASE;
				u32 op = prog[idx];
				u32 ea = (idx + 1u < H7_EPWD_COHOST_PROG_WORDS) ? prog[idx + 1u] : 0u;
				u32 off = ea - H7_EPWD_COHOST_PDATA_BASE;
				if (op == 0x0770B9u) { pdata[off] = sr & 0xFFFFFFu; pc += 2u; }
				else if (op == 0x07F0B9u) { sr = pdata[off] & 0xFFFFFFu; pc += 2u; }
				else if (op == 0x07708Cu) { pdata[off] = a1 & 0xFFFFFFu; pc += 2u; }
				else if (op == 0x077088u) { pdata[off] = a0 & 0xFFFFFFu; pc += 2u; }
				else if (op == 0x07708Au) { pdata[off] = a2 & 0xFFu; pc += 2u; }
				else if (op == 0x077084u) { pdata[off] = x0 & 0xFFFFFFu; pc += 2u; }
				else if (op == 0x077086u) { pdata[off] = y0 & 0xFFFFFFu; pc += 2u; }
				else if (op == 0x07F08Cu) { a1 = pdata[off] & 0xFFFFFFu; a0 = 0u; a2 = (a1 & 0x800000u) ? 0xFFu : 0x00u; pc += 2u; }
				else if (op == 0x07F088u) { a0 = pdata[off] & 0xFFFFFFu; pc += 2u; }
				else if (op == 0x07F08Au) { a2 = pdata[off] & 0xFFu; pc += 2u; }
				else if (op == 0x07F084u) { x0 = pdata[off] & 0xFFFFFFu; pc += 2u; }
				else if (op == 0x07F086u) { y0 = pdata[off] & 0xFFFFFFu; pc += 2u; }
				else if (op == 0x200041u) { a1 = x0 & 0xFFFFFFu; a0 = 0u; a2 = (a1 & 0x800000u) ? 0xFFu : 0x00u; pc += 1u; }
				else if (op == 0x200055u) { sr = (a1 == y0 && a0 == 0u) ? (sr | 4u) : (sr & ~4u); pc += 1u; }
				else if (op == 0x200013u) { a2 = a1 = a0 = 0u; pc += 1u; }
				else if (op == 0x200003u) { sr = (a2 == 0u && a1 == 0u && a0 == 0u) ? (sr | 4u) : (sr & ~4u); pc += 1u; }
				else if (op == 0x00000Au) {
					uint64_t v = (((uint64_t)a2 << 48) | ((uint64_t)a1 << 24) | a0) - 1ull;
					a2 = (u32)((v >> 48) & 0xFFu); a1 = (u32)((v >> 24) & 0xFFFFFFu); a0 = (u32)(v & 0xFFFFFFu);
					sr = (a2 == 0u && a1 == 0u && a0 == 0u) ? (sr | 4u) : (sr & ~4u);
					pc += 1u;
				} else if (op == 0x000008u) {
					uint64_t v = (((uint64_t)a2 << 48) | ((uint64_t)a1 << 24) | a0) + 1ull;
					a2 = (u32)((v >> 48) & 0xFFu); a1 = (u32)((v >> 24) & 0xFFFFFFu); a0 = (u32)(v & 0xFFFFFFu);
					pc += 1u;
				} else if (op == 0x0AF080u) { pc = ea; }
				else if (op == 0x0AF0AAu) { pc = (sr & 4u) ? ea : (pc + 2u); }
				else if (op == 0x0AF0A2u) { pc = (sr & 4u) ? (pc + 2u) : ea; }
				else { eq("coh_bad_op2", op, 0u); break; }
			}
			eq("coh_pl_ret", pc, ret_va);
			eq("coh_pl_sp", sp, 0u);
			eq("coh_pl_sr", sr, init_sr);
			eq("coh_pl_cd0", pdata[H7_EPWD_X_COUNTDOWN], 0u);
			eq("coh_pl_flt1", pdata[H7_EPWD_X_FAULT_FLAG], 1u);
			eq("coh_pl_fseq", pdata[H7_EPWD_X_FAULT_SEQ], 7u);
			eq("coh_pl_tick", pdata[H7_EPWD_X_EP_TICKS], (u32)(14 + pass));
		}
	}

	/* 19. Slice 2b PR C + task-279: lock-free 1w co-host splice + fence + rollback (0 EPRST writes) */
	{
		struct h7_epwd_cohost_desc d, d2;
		u32 i, hook = 0x0050u, orig0 = 0x112233u, orig1 = 0x445566u, orig_words[2];
		struct h7_epwd_dsp_hdr coh_prog = g_h7_epwd_cohost_prog;
		coh_prog.flags = H7_EPWD_DSP_FLAG_LIVE_OK;
		orig_words[0] = orig0; orig_words[1] = orig1;
		memset(coh_pram, 0, sizeof coh_pram);
		memset(coh_xram, 0, sizeof coh_xram);
		for (i = 0u; i < H7_EPWD_COHOST_PRAM_WORDS; i++) {
			if (i < H7_EPWD_COHOST_P_BASE || i >= H7_EPWD_COHOST_P_BASE + H7_EPWD_COHOST_P_WORDS)
				coh_pram[i] = (0x010000u + i) & H7_EPWD_COHOST_WORD_MASK;
		}
		coh_pram[hook] = orig0;
		coh_pram[hook + 1u] = orig1;
		d.overlay_id = H7_EPWD_OVERLAY_AC3_51;
		d.hook_word_off = (u16)hook;
		d.orig_word_len = 1u;
		d.crc32_expected = ep_wd_crc32_pram_span(coh_pram, H7_EPWD_COHOST_KERN_BASE, H7_EPWD_COHOST_KERN_WORDS, hook, 1u);
		d.orig_crc32 = ep_wd_dsp_words_crc32(orig_words, 1u);
		d2.overlay_id = H7_EPWD_OVERLAY_AC3_51;
		d2.hook_word_off = (u16)hook;
		d2.orig_word_len = 2u;
		d2.crc32_expected = ep_wd_crc32_pram_span(coh_pram, H7_EPWD_COHOST_KERN_BASE, H7_EPWD_COHOST_KERN_WORDS, hook, 2u);
		d2.orig_crc32 = ep_wd_dsp_words_crc32(orig_words, 2u);

		ep_wd_set_mmio_hooks(coh_rd, coh_wr);
		coh_eprst = H7_EPWD_EPRST_RUN;
		coh_writes = 0u; coh_xwrites = 0u; coh_tick_auto = 1u;
		coh_eprst_writes = 0u; coh_fence_before_hook = 0u; coh_rb_after_restore = 0u;
		coh_track_hook = hook; coh_last_wr_hook = 0u; coh_fence_seen = 0u;

		/* 19a. Default gates off -> 0 writes */
		ep_wd_en = 0u; ep_wd_dsp_live_en = 0u;
		ep_wd_init(&mb, 0u, 100u);
		eq("prc_gated_off", ep_wd_cohost_splice(&mb, &d, 1u, &coh_prog, 0x100u, 4u, 200u), 0u);
		eq("prc_gated_w0", coh_writes, 0u);

		/* 19a2. Shipped flags=0 prog refused even with live_en=1 -> 0 writes */
		ep_wd_en = 1u; ep_wd_dsp_live_en = 1u;
		eq("prc_flags0_fail", ep_wd_cohost_splice(&mb, &d, 1u, &g_h7_epwd_cohost_prog, 0x100u, 4u, 200u), 0u);
		eq("prc_flags0_w0", coh_writes, 0u);

		/* 19b. EPRST != 3 (halted / partial reset) -> fail closed, 0 writes */
		coh_eprst = H7_EPWD_EPRST_HALT;
		eq("prc_halt_fail", ep_wd_cohost_splice(&mb, &d, 1u, &coh_prog, 0x100u, 4u, 200u), 0u);
		eq("prc_halt_w0", coh_writes, 0u);
		coh_eprst = H7_EPWD_EPRST_RST; /* partial reset */
		eq("prc_part_fail", ep_wd_cohost_splice(&mb, &d, 1u, &coh_prog, 0x100u, 4u, 200u), 0u);
		eq("prc_part_w0", coh_writes, 0u);

		/* 19c. Non-zero P cave -> fail closed, 0 writes */
		coh_eprst = H7_EPWD_EPRST_RUN;
		coh_pram[H7_EPWD_COHOST_P_BASE + 10u] = 0x000001u;
		eq("prc_dirty_fail", ep_wd_cohost_splice(&mb, &d, 1u, &coh_prog, 0x100u, 4u, 200u), 0u);
		eq("prc_dirty_w0", coh_writes, 0u);
		coh_pram[H7_EPWD_COHOST_P_BASE + 10u] = 0u;

		/* 19d. Unknown overlay -> fail closed, 0 writes */
		d.crc32_expected ^= 1u;
		eq("prc_ovl_fail", ep_wd_cohost_splice(&mb, &d, 1u, &coh_prog, 0x100u, 4u, 200u), 0u);
		eq("prc_ovl_w0", coh_writes, 0u);
		d.crc32_expected ^= 1u;

		/* 19d2. orig_word_len == 2 refused in lock-free mode -> stage=1, 0 writes */
		coh_writes = 0u; ep_wd_cohost_stage = 0u;
		eq("prc_2w_refuse", ep_wd_cohost_splice(&mb, &d2, 1u, &coh_prog, 0x100u, 4u, 200u), 0u);
		eq("prc_2w_stage1", ep_wd_cohost_stage, 1u);
		eq("prc_2w_w0", coh_writes, 0u);

		/* 19e. Stalled X_EP_TICKS -> lock-free rollback (0 EPRST writes, fence before hook, readback after restore) */
		coh_tick_auto = 0u; coh_writes = 0u; coh_eprst_writes = 0u;
		coh_fence_seen = 0u; coh_fence_before_hook = 0u; coh_last_wr_hook = 0u; coh_rb_after_restore = 0u;
		memset(&g_h7_epwd_stat, 0, sizeof g_h7_epwd_stat);
		eq("prc_stall_ret", ep_wd_cohost_splice(&mb, &d, 1u, &coh_prog, 0x200u, 3u, 300u), 0u);
		eq("prc_stall_eprst", coh_eprst, H7_EPWD_EPRST_RUN);
		eq("prc_stall_eprst_w0", coh_eprst_writes, 0u);
		eq("prc_stall_fence", coh_fence_before_hook, 1u);
		eq("prc_stall_rb", coh_rb_after_restore, 1u);
		eq("prc_stall_hk0", coh_pram[hook], orig0);
		eq("prc_stall_hk1", coh_pram[hook + 1u], orig1);
		for (i = 0u; i < H7_EPWD_COHOST_P_WORDS; i++)
			eq("prc_stall_cz", coh_pram[H7_EPWD_COHOST_P_BASE + i], 0u);
		for (i = 0u; i < H7_EPWD_COHOST_X_WORDS; i++)
			eq("prc_stall_xz", coh_xram[H7_EPWD_COHOST_X_BASE + i], 0u);
		eq("prc_stall_live0", g_h7_epwd_stat.dsp_live_ok, 0u);
		eq("prc_stall_st", mb.ep_state, EPWD_ST_IDLE);

		/* 19f. Retry after rollback succeeds WITHOUT manual memset (0 EPRST writes, fence before hook) */
		coh_tick_auto = 1u; coh_writes = 0u; coh_eprst_writes = 0u;
		coh_fence_seen = 0u; coh_fence_before_hook = 0u; coh_last_wr_hook = 0u;
		memset(&g_h7_epwd_stat, 0, sizeof g_h7_epwd_stat);
		eq("prc_ok_ret", ep_wd_cohost_splice(&mb, &d, 1u, &coh_prog, 0x345u, 4u, 400u), 1u);
		eq("prc_ok_eprst", coh_eprst, H7_EPWD_EPRST_RUN);
		eq("prc_ok_eprst_w0", coh_eprst_writes, 0u);
		eq("prc_ok_fence", coh_fence_before_hook, 1u);
		eq("prc_ok_magic", coh_pram[H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_MAGIC], H7_EPWD_X_MAGIC_VAL);
		eq("prc_ok_to", coh_pram[H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_TIMEOUT_ITERS], 0x345u);
		eq("prc_ok_ovl", coh_pram[H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_COHOST_X_OVERLAY_OFF], H7_EPWD_OVERLAY_AC3_51);
		eq("prc_ok_xw0", coh_xwrites, 0u);
		eq("prc_ok_jmp", coh_pram[hook], 0x0C0000u | H7_EPWD_COHOST_P_BASE);
		eq("prc_ok_hk1_untouched", coh_pram[hook + 1u], orig1);
		eq("prc_ok_replay0", coh_pram[H7_EPWD_COHOST_P_BASE + H7_EPWD_COHOST_RET_JMP_OFF], orig0);
		eq("prc_ok_ret_jmp", coh_pram[H7_EPWD_COHOST_P_BASE + H7_EPWD_COHOST_RET_JMP_OFF + 1u], 0x0AF080u);
		eq("prc_ok_patch", coh_pram[H7_EPWD_COHOST_P_BASE + H7_EPWD_COHOST_RET_JMP_OFF + 2u], hook + 1u);
		eq("prc_ok_live1", g_h7_epwd_stat.dsp_live_ok, 1u);
		eq("prc_ok_loads", g_h7_epwd_stat.dsp_loads, 1u);
		eq("prc_ok_ticks", mb.ep_ticks, 1u);

		/* 19f2. 1-word hook case: orig_w[0] at +61, jmp >hook+1 at +62..+63; plus shipped descs check */
		{
			u32 hk1 = 0x0060u, w1 = 0x13579Bu;
			struct h7_epwd_cohost_desc d1;
			memset(coh_pram + H7_EPWD_COHOST_P_BASE, 0, H7_EPWD_COHOST_P_WORDS * sizeof(u32));
			memset(coh_xram + H7_EPWD_COHOST_X_BASE, 0, H7_EPWD_COHOST_X_WORDS * sizeof(u32));
			coh_pram[hk1] = w1;
			d1.overlay_id = H7_EPWD_OVERLAY_STEREO;
			d1.hook_word_off = (u16)hk1;
			d1.orig_word_len = 1u;
			d1.crc32_expected = ep_wd_crc32_pram_span(coh_pram, H7_EPWD_COHOST_KERN_BASE, H7_EPWD_COHOST_KERN_WORDS, hk1, 1u);
			d1.orig_crc32 = ep_wd_dsp_words_crc32(&w1, 1u);
			eq("prc_1w_ret", ep_wd_cohost_splice(&mb, &d1, 1u, &coh_prog, 0x123u, 4u, 500u), 1u);
			eq("prc_1w_jmp", coh_pram[hk1], 0x0C0000u | H7_EPWD_COHOST_P_BASE);
			eq("prc_1w_replay0", coh_pram[H7_EPWD_COHOST_P_BASE + H7_EPWD_COHOST_RET_JMP_OFF], w1);
			eq("prc_1w_ret_jmp", coh_pram[H7_EPWD_COHOST_P_BASE + H7_EPWD_COHOST_RET_JMP_OFF + 1u], 0x0AF080u);
			eq("prc_1w_patch", coh_pram[H7_EPWD_COHOST_P_BASE + H7_EPWD_COHOST_RET_JMP_OFF + 2u], hk1 + 1u);
			eq("prc_descs_st_id", g_h7_epwd_cohost_descs[0].overlay_id, H7_EPWD_OVERLAY_STEREO);
			eq("prc_descs_st_crc", g_h7_epwd_cohost_descs[0].crc32_expected, 0xA14F63ECu);
			eq("prc_descs_ac_id", g_h7_epwd_cohost_descs[1].overlay_id, H7_EPWD_OVERLAY_AC3_51);
			eq("prc_descs_ac_crc", g_h7_epwd_cohost_descs[1].crc32_expected, 0xA14F63ECu);
			eq("prc_descs_off", g_h7_epwd_cohost_descs[0].hook_word_off, 0x01A7u);
			eq("prc_descs_orig", g_h7_epwd_cohost_descs[0].orig_crc32, 0xE39D3835u);
		}

		/* 19g. Restore defaults */
		ep_wd_set_mmio_hooks(NULL, NULL);
		ep_wd_en = 0u; ep_wd_dsp_live_en = 0u;
	}

	/* 21. Task-276/277: ep_wd_cohost_stage diagnostic + 5-site runtime hook selector */
	{
		struct h7_epwd_cohost_desc d;
		u32 i, hook = 0x0050u, orig_w[2] = { 0x112233u, 0x445566u };
		u32 to_ms = 0u, reset_req = 0u;
		struct h7_epwd_dsp_hdr coh_prog = g_h7_epwd_cohost_prog;
		coh_prog.flags = H7_EPWD_DSP_FLAG_LIVE_OK;
		memset(coh_pram, 0, sizeof coh_pram);
		memset(coh_xram, 0, sizeof coh_xram);
		for (i = 0u; i < H7_EPWD_COHOST_PRAM_WORDS; i++) {
			if (i < H7_EPWD_COHOST_P_BASE || i >= H7_EPWD_COHOST_P_BASE + H7_EPWD_COHOST_P_WORDS)
				coh_pram[i] = (0x010000u + i) & H7_EPWD_COHOST_WORD_MASK;
		}
		coh_pram[hook] = orig_w[0];
		coh_pram[hook + 1u] = orig_w[1];
		d.overlay_id = H7_EPWD_OVERLAY_STEREO;
		d.hook_word_off = (u16)hook;
		d.orig_word_len = 1u;
		d.crc32_expected = ep_wd_crc32_pram_span(coh_pram, H7_EPWD_COHOST_KERN_BASE, H7_EPWD_COHOST_KERN_WORDS, hook, 1u);
		d.orig_crc32 = ep_wd_dsp_words_crc32(orig_w, 1u);

		ep_wd_set_mmio_hooks(coh_rd, coh_wr);
		coh_eprst = H7_EPWD_EPRST_RUN;
		coh_writes = 0u; coh_xwrites = 0u; coh_tick_auto = 1u;
		ep_wd_cohost_site = 0u; ep_wd_cohost_stage = 0u; ep_wd_cohost_live = 0u;
		memset(&g_h7_epwd_stat, 0, sizeof g_h7_epwd_stat);
		ep_wd_en = 1u; ep_wd_dsp_live_en = 1u;
		ep_wd_init(&mb, 0u, 100u);
		ep_wd_init(&g_h7_epwd_mb, 0u, 100u);

		/* 5-site table integrity (index 4 = P:$0008 reset-entry test site) */
		eq("s276_cnt", H7_EPWD_COHOST_SITE_COUNT, 5u);
		eq("s276_s0_crc", g_h7_epwd_cohost_sites[0].crc32_expected, 0xA14F63ECu);
		eq("s276_s0_off", g_h7_epwd_cohost_sites[0].hook_word_off, 0x01A7u);
		eq("s276_s0_orig", g_h7_epwd_cohost_sites[0].orig_crc32, 0xE39D3835u);
		eq("s276_s1_crc", g_h7_epwd_cohost_sites[1].crc32_expected, 0x30C09404u);
		eq("s276_s1_off", g_h7_epwd_cohost_sites[1].hook_word_off, 0x0182u);
		eq("s276_s1_orig", g_h7_epwd_cohost_sites[1].orig_crc32, 0x5D5FF7D9u);
		eq("s276_s2_crc", g_h7_epwd_cohost_sites[2].crc32_expected, 0x30C09404u);
		eq("s276_s2_off", g_h7_epwd_cohost_sites[2].hook_word_off, 0x002Bu);
		eq("s276_s2_orig", g_h7_epwd_cohost_sites[2].orig_crc32, 0xA45EBF91u);
		eq("s276_s3_crc", g_h7_epwd_cohost_sites[3].crc32_expected, 0x30C09404u);
		eq("s276_s3_off", g_h7_epwd_cohost_sites[3].hook_word_off, 0x0030u);
		eq("s276_s3_orig", g_h7_epwd_cohost_sites[3].orig_crc32, 0xF66C03CFu);
		eq("s277_s4_crc", g_h7_epwd_cohost_sites[4].crc32_expected, 0x30C09404u);
		eq("s277_s4_off", g_h7_epwd_cohost_sites[4].hook_word_off, 0x0008u);
		eq("s277_s4_len", g_h7_epwd_cohost_sites[4].orig_word_len, 1u);
		eq("s277_s4_orig", g_h7_epwd_cohost_sites[4].orig_crc32, 0xD0AC3EBAu);

		/* Stage 1: bad args + bad site selector via service_tick */
		eq("s276_bad_arg", ep_wd_cohost_splice(0, &d, 1u, &coh_prog, 0x100u, 4u, 200u), 0u);
		eq("s276_st_1", ep_wd_cohost_stage, 1u);
		ep_wd_cohost_site = 5u;
		ep_wd_cohost_req = 1u;
		ep_wd_cohost_rc = 7u;
		ep_wd_cohost_stage = 0u;
		eq("s276_bad_site_tick", ep_wd_service_tick(&g_h7_epwd_mb, 1u, 8u, 0u, 200u, &to_ms, &reset_req), 0u);
		eq("s276_bad_site_rc", ep_wd_cohost_rc, 0u);
		eq("s276_bad_site_st", ep_wd_cohost_stage, 1u);
		eq("s276_bad_site_w0", coh_writes, 0u);
		ep_wd_cohost_site = 0u;

		/* Stage 2: fired */
		mb.ep_state = EPWD_ST_FIRED;
		eq("s276_fired", ep_wd_cohost_splice(&mb, &d, 1u, &coh_prog, 0x100u, 4u, 200u), 0u);
		eq("s276_st_2", ep_wd_cohost_stage, 2u);
		ep_wd_init(&mb, 0u, 100u);

		/* Stage 3: gated */
		ep_wd_dsp_live_en = 0u;
		eq("s276_gated", ep_wd_cohost_splice(&mb, &d, 1u, &coh_prog, 0x100u, 4u, 200u), 0u);
		eq("s276_st_3", ep_wd_cohost_stage, 3u);
		ep_wd_dsp_live_en = 1u;

		/* Stage 4: bad hdr (flags==0) */
		eq("s276_hdr", ep_wd_cohost_splice(&mb, &d, 1u, &g_h7_epwd_cohost_prog, 0x100u, 4u, 200u), 0u);
		eq("s276_st_4", ep_wd_cohost_stage, 4u);

		/* Stage 5: eprst != 3 */
		coh_eprst = H7_EPWD_EPRST_HALT;
		eq("s276_eprst", ep_wd_cohost_splice(&mb, &d, 1u, &coh_prog, 0x100u, 4u, 200u), 0u);
		eq("s276_st_5", ep_wd_cohost_stage, 5u);
		coh_eprst = H7_EPWD_EPRST_RUN;

		/* Stage 6: dirty cave */
		coh_pram[H7_EPWD_COHOST_P_BASE] = 1u;
		eq("s276_dirty", ep_wd_cohost_splice(&mb, &d, 1u, &coh_prog, 0x100u, 4u, 200u), 0u);
		eq("s276_st_6", ep_wd_cohost_stage, 6u);
		coh_pram[H7_EPWD_COHOST_P_BASE] = 0u;

		/* Stage 7: bad crc */
		d.crc32_expected ^= 1u;
		eq("s276_crc", ep_wd_cohost_splice(&mb, &d, 1u, &coh_prog, 0x100u, 4u, 200u), 0u);
		eq("s276_st_7", ep_wd_cohost_stage, 7u);
		d.crc32_expected ^= 1u;

		/* Stage 8: stalled rollback */
		coh_tick_auto = 0u;
		eq("s276_stall", ep_wd_cohost_splice(&mb, &d, 1u, &coh_prog, 0x100u, 3u, 200u), 0u);
		eq("s276_st_8", ep_wd_cohost_stage, 8u);

		/* Stage 9: ok */
		coh_tick_auto = 1u;
		eq("s276_ok", ep_wd_cohost_splice(&mb, &d, 1u, &coh_prog, 0x100u, 3u, 200u), 1u);
		eq("s276_st_9", ep_wd_cohost_stage, 9u);

		/* Restore defaults */
		ep_wd_set_mmio_hooks(NULL, NULL);
		ep_wd_en = 0u; ep_wd_dsp_live_en = 0u;
		ep_wd_cohost_req = 0u; ep_wd_cohost_rc = 0u; ep_wd_cohost_live = 0u;
		ep_wd_cohost_stage = 0u; ep_wd_cohost_site = 0u;
	}

	/* 20. On-demand ep_wd_cohost_req trigger + cave pet target (#763) */
	{
		struct h7_epwd_cohost_desc d;
		u32 i, hook = 0x0050u, orig_words[2], to_ms = 0u, reset_req = 0u, seq_before;
		struct h7_epwd_dsp_hdr coh_prog = g_h7_epwd_cohost_prog;
		coh_prog.flags = H7_EPWD_DSP_FLAG_LIVE_OK; /* listen-test build flip, local copy only */
		orig_words[0] = 0x112233u; orig_words[1] = 0x445566u;
		memset(coh_pram, 0, sizeof coh_pram);
		memset(coh_xram, 0, sizeof coh_xram);
		for (i = 0u; i < H7_EPWD_COHOST_PRAM_WORDS; i++) {
			if (i < H7_EPWD_COHOST_P_BASE || i >= H7_EPWD_COHOST_P_BASE + H7_EPWD_COHOST_P_WORDS)
				coh_pram[i] = (0x010000u + i) & H7_EPWD_COHOST_WORD_MASK;
		}
		coh_pram[hook] = orig_words[0];
		coh_pram[hook + 1u] = orig_words[1];
		d.overlay_id = H7_EPWD_OVERLAY_AC3_51;
		d.hook_word_off = (u16)hook;
		d.orig_word_len = 1u;
		d.crc32_expected = ep_wd_crc32_pram_span(coh_pram, H7_EPWD_COHOST_KERN_BASE, H7_EPWD_COHOST_KERN_WORDS, hook, 1u);
		d.orig_crc32 = ep_wd_dsp_words_crc32(orig_words, 1u);
		ep_wd_set_mmio_hooks(coh_rd, coh_wr);
		coh_eprst = H7_EPWD_EPRST_RUN;
		coh_writes = 0u; coh_xwrites = 0u; coh_tick_auto = 1u;
		ep_wd_en = 1u; ep_wd_dsp_live_en = 1u;
		ep_wd_cohost_req = 0u; ep_wd_cohost_live = 0u;
		memset(&g_h7_epwd_stat, 0, sizeof g_h7_epwd_stat);
		ep_wd_init(&g_h7_epwd_mb, 0u, 1000u);

		/* 20a. Default req == 0: service tick attempts no splice (rc sentinel
		 * untouched, zero MMIO writes; the ordinary pet still runs). */
		ep_wd_cohost_rc = 7u;
		eq("req_def_ret", ep_wd_service_tick(&g_h7_epwd_mb, 1u, 8u, 0u, 1000u, &to_ms, &reset_req), 0u);
		eq("req_def_req", ep_wd_cohost_req, 0u);
		eq("req_def_rc", ep_wd_cohost_rc, 7u);
		eq("req_def_w0", coh_writes, 0u);
		eq("req_def_live", ep_wd_cohost_live, 0u);

		/* 20b. req == 1 with shipped flags == 0: splice attempted exactly
		 * once, refused with zero MMIO writes, req cleared, rc == 0. */
		ep_wd_cohost_req = 1u;
		eq("req_ship_ret", ep_wd_service_tick(&g_h7_epwd_mb, 2u, 8u, 0u, 1016u, &to_ms, &reset_req), 0u);
		eq("req_ship_req", ep_wd_cohost_req, 0u);
		eq("req_ship_rc", ep_wd_cohost_rc, 0u);
		eq("req_ship_w0", coh_writes, 0u);
		eq("req_ship_live", ep_wd_cohost_live, 0u);
		eq("req_ship_flags0", g_h7_epwd_cohost_prog.flags, 0u);

		/* 20c. Poke with live gate off stays pending, no attempt. */
		ep_wd_dsp_live_en = 0u;
		ep_wd_cohost_req = 1u;
		ep_wd_cohost_rc = 7u;
		eq("req_gate_ret", ep_wd_service_tick(&g_h7_epwd_mb, 3u, 8u, 0u, 1032u, &to_ms, &reset_req), 0u);
		eq("req_gate_req", ep_wd_cohost_req, 1u);
		eq("req_gate_rc", ep_wd_cohost_rc, 7u);
		eq("req_gate_w0", coh_writes, 0u);
		ep_wd_cohost_req = 0u; /* operator withdraws the poke */
		ep_wd_dsp_live_en = 1u;

		/* 20d. Listen-test splice (flags flipped on the local prog copy)
		 * latches cohost_live; pet_mb then kicks cave X:$0FC1 and leaves
		 * the stock overlay word X:$0001 untouched. */
		eq("req_splice_ret", ep_wd_cohost_splice(&g_h7_epwd_mb, &d, 1u, &coh_prog, 0x100u, 4u, 2000u), 1u);
		eq("req_splice_live", ep_wd_cohost_live, 1u);
		coh_xram[H7_EPWD_X_HOST_SEQ] = 0x00ABCDEFu; /* stock overlay sentinel */
		ep_wd_pet_mb(&g_h7_epwd_mb, 4u, 8u, 2016u);
		eq("req_pet_cave", coh_pram[H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_HOST_SEQ], g_h7_epwd_mb.seq);
		eq("req_pet_stock", coh_xram[H7_EPWD_X_HOST_SEQ], 0x00ABCDEFu);
		eq("req_pet_xw0", coh_xwrites, 0u);

		/* 20e. AC3 active + co-host live: frame tick pets instead of
		 * AC3-skipping, keeping dsp_live_ok and the cave kick going. */
		seq_before = g_h7_epwd_mb.seq;
		ep_wd_frame_tick(5u, 8u, 1u, 2032u);
		eq("req_ac3_state", g_h7_epwd_mb.ep_state, EPWD_ST_ARMED);
		eq("req_ac3_live_ok", g_h7_epwd_stat.dsp_live_ok, 1u);
		eq("req_ac3_seq", g_h7_epwd_mb.seq, seq_before + 1u);
		eq("req_ac3_cave", coh_pram[H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_HOST_SEQ], g_h7_epwd_mb.seq);
		eq("req_ac3_stock", coh_xram[H7_EPWD_X_HOST_SEQ], 0x00ABCDEFu);

		/* 20f. Re-poke while live: shipped-flags splice refuses (rc == 0,
		 * req cleared) but the resident co-host stays live and petting. */
		ep_wd_cohost_req = 1u;
		ep_wd_cohost_rc = 7u;
		seq_before = g_h7_epwd_mb.seq;
		eq("req_re_ret", ep_wd_service_tick(&g_h7_epwd_mb, 6u, 8u, 1u, 2048u, &to_ms, &reset_req), 0u);
		eq("req_re_req", ep_wd_cohost_req, 0u);
		eq("req_re_rc", ep_wd_cohost_rc, 0u);
		eq("req_re_live", ep_wd_cohost_live, 1u);
		eq("req_re_seq", g_h7_epwd_mb.seq, seq_before + 1u);
		eq("req_re_cave", coh_pram[H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_HOST_SEQ], g_h7_epwd_mb.seq);
		eq("req_re_xw0", coh_xwrites, 0u);

		/* 20g. Restore defaults */
		ep_wd_set_mmio_hooks(NULL, NULL);
		ep_wd_en = 0u; ep_wd_dsp_live_en = 0u;
		ep_wd_cohost_req = 0u; ep_wd_cohost_rc = 0u; ep_wd_cohost_live = 0u;
	}

	/* Task-283 (#763 Recovery PR 1): ep_wd_harvest_fault() read-only 3-word helper */
	{
		u32 hf = 99u, hs = 99u, ht = 99u, wr_before;
		memset(coh_pram, 0, sizeof coh_pram);
		coh_xwrites = 0u; coh_tick_auto = 0u;
		ep_wd_set_mmio_hooks(coh_rd, coh_wr);
		/* not live -> 0 */
		ep_wd_cohost_live = 0u;
		coh_pram[H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_MAGIC] = H7_EPWD_X_MAGIC_VAL;
		eq("harv_not_live", ep_wd_harvest_fault(&hf, &hs, &ht), 0u);
		/* live + bad magic -> 0 */
		ep_wd_cohost_live = 1u;
		coh_pram[H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_MAGIC] = 0x123456u;
		eq("harv_bad_magic", ep_wd_harvest_fault(&hf, &hs, &ht), 0u);
		/* live + healthy -> 1 (flag=0) */
		coh_pram[H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_MAGIC] = H7_EPWD_X_MAGIC_VAL;
		coh_pram[H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_FAULT_FLAG] = 0u;
		coh_pram[H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_FAULT_SEQ] = 0u;
		coh_pram[H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_EP_TICKS] = 123u;
		wr_before = coh_xwrites;
		eq("harv_healthy", ep_wd_harvest_fault(&hf, &hs, &ht), 1u);
		eq("harv_h_flag", hf, 0u); eq("harv_h_seq", hs, 0u); eq("harv_h_ticks", ht, 123u);
		eq("harv_h_nowr", coh_xwrites, wr_before);
		/* live + faulted -> 1 (flag=1, seq=0x42, ticks=456) */
		coh_pram[H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_FAULT_FLAG] = 1u;
		coh_pram[H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_FAULT_SEQ] = 0x42u;
		coh_pram[H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_EP_TICKS] = 456u;
		eq("harv_faulted", ep_wd_harvest_fault(&hf, &hs, &ht), 1u);
		eq("harv_f_flag", hf, 1u); eq("harv_f_seq", hs, 0x42u); eq("harv_f_ticks", ht, 456u);
		eq("harv_f_nowr", coh_xwrites, wr_before);
		ep_wd_cohost_live = 0u;
	}
	if (!fails) printf("TEST_EP_WD OK\n");
	return fails ? 1 : 0;
}
`

func TestEpWatchdog(t *testing.T) {
	cc, err := exec.LookPath("gcc")
	if err != nil {
		cc, err = exec.LookPath("cc")
		if err != nil {
			t.Skip("no C compiler in PATH")
		}
	}
	root := filepath.Join("..", "..")
	dsp, err := os.ReadFile(filepath.Join(root, "src", "dev", "ep_wd_dsp.h"))
	if err != nil {
		t.Fatalf("read ep_wd_dsp.h: %v", err)
	}
	hdr, err := os.ReadFile(filepath.Join(root, "src", "dev", "ep_wd.h"))
	if err != nil {
		t.Fatalf("read ep_wd.h: %v", err)
	}
	impl, err := os.ReadFile(filepath.Join(root, "src", "dev", "ep_wd.c"))
	if err != nil {
		t.Fatalf("read ep_wd.c: %v", err)
	}
	src := strings.Replace(epWdDriver, "@DSP@", string(dsp), 1)
	src = strings.Replace(src, "@HEADER@", strings.Replace(string(hdr), `#include "ep_wd_dsp.h"`, "", 1), 1)
	src = strings.Replace(src, "@IMPL@", strings.Replace(string(impl), `#include "ep_wd.h"`, "", 1), 1)
	dir := t.TempDir()
	cpath := filepath.Join(dir, "ep_wd_test.c")
	if err := os.WriteFile(cpath, []byte(src), 0o600); err != nil {
		t.Fatal(err)
	}
	bin := filepath.Join(dir, "ep_wd_test")
	if runtime.GOOS == "windows" {
		bin += ".exe"
	}
	cmd := exec.Command(cc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", cpath, "-o", bin)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	run := exec.Command(bin)
	var buf bytes.Buffer
	run.Stdout = &buf
	run.Stderr = &buf
	if err := run.Run(); err != nil {
		t.Fatalf("test failed: %v\n%s", err, buf.String())
	}
	if !strings.Contains(buf.String(), "TEST_EP_WD OK") {
		t.Fatalf("unexpected output: %s", buf.String())
	}
}
