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
		/* Fingerprint: Stereo image matches Stereo, not 5.1. */
		memset(descs, 0, sizeof descs);
		descs[0].overlay_id = H7_EPWD_OVERLAY_STEREO;
		descs[0].hook_word_off = 0x200u;
		descs[0].orig_word_len = 1u;
		descs[0].crc32_expected = crc0;
		descs[0].orig_crc32 = ep_wd_dsp_words_crc32(&pram[0x200u], 1u);
		descs[1].overlay_id = H7_EPWD_OVERLAY_AC3_51;
		descs[1].hook_word_off = 0x300u;
		descs[1].orig_word_len = 2u;
		descs[1].crc32_expected = crc0 ^ 1u; /* some other (5.1) image */
		descs[1].orig_crc32 = ep_wd_dsp_words_crc32(&pram[0x300u], 2u);
		ep_wd_set_mmio_hooks(fake_rd, fake_wr);
		fake_reset();
		hit = ep_wd_fingerprint_overlay(pram, xcave, descs, 2u);
		eq("co_fp_stereo", hit ? hit->overlay_id : 0u, H7_EPWD_OVERLAY_STEREO);
		eq("co_fp_no_writes", fake_mmio_writes, 0u);
		/* Unknown overlay (one word outside cave/hook changed) -> NULL. */
		pram[0x10u] ^= 1u;
		eq("co_fp_unknown", ep_wd_fingerprint_overlay(pram, xcave, descs, 2u) != 0, 0u);
		/* Same image described as the 5.1 descriptor -> 5.1 match. */
		descs[1].crc32_expected = ep_wd_crc32_pram_excl(pram,
			H7_EPWD_COHOST_P_BASE, H7_EPWD_COHOST_P_WORDS, 0x300u, 2u);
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
