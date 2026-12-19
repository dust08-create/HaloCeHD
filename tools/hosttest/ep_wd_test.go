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

        /* 15. Slice 1c (PR #1082 R2): validate-only DSP56300 skeleton, AC3_SKIP, FIRED latch, poll-before-pet */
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
                eq("s1c_prog_not_live", g_h7_epwd_dsp_prog.flags & H7_EPWD_DSP_FLAG_LIVE_OK, 0);
                eq("s1c_live_gate_off", ep_wd_dsp_validate_ex(&live_hdr, 0), 0);
                eq("s1c_live_gate_on", ep_wd_dsp_validate_ex(&live_hdr, 1), 1);
                eq("s1c_try_load_gated", ep_wd_dsp_try_load(&g_h7_epwd_mb, &g_h7_epwd_dsp_prog, 0, 0, 1000), 0);
                eq("s1c_validated_0", g_h7_epwd_stat.dsp_validated, 0);

                ep_wd_dsp_live_en = 1;
                eq("s1c_try_load_ac3", ep_wd_dsp_try_load(&g_h7_epwd_mb, &g_h7_epwd_dsp_prog, 1, 0, 1000), 0);
                eq("s1c_try_load_ac3_st", g_h7_epwd_mb.ep_state, EPWD_ST_AC3_SKIP);
                eq("s1c_try_load_busy", ep_wd_dsp_try_load(&g_h7_epwd_mb, &g_h7_epwd_dsp_prog, 0, 1, 1000), 0);
                eq("s1c_try_load_busy_st", g_h7_epwd_mb.ep_state, EPWD_ST_AC3_SKIP);
                eq("s1c_try_load_ok", ep_wd_dsp_try_load(&g_h7_epwd_mb, &g_h7_epwd_dsp_prog, 0, 0, 1000), 1);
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
                eq("s1c_fired_refuse_try0", ep_wd_dsp_try_load(&g_h7_epwd_mb, &g_h7_epwd_dsp_prog, 0, 0, 6900), 0);
                eq("s1c_fired_keep_try0_st", g_h7_epwd_mb.ep_state, EPWD_ST_FIRED);
                eq("s1c_fired_refuse_try1", ep_wd_dsp_try_load(&g_h7_epwd_mb, &g_h7_epwd_dsp_prog, 1, 0, 6950), 0);
                eq("s1c_fired_keep_try1_st", g_h7_epwd_mb.ep_state, EPWD_ST_FIRED);
                eq("s1c_fired_refuse_arm", ep_wd_arm_with_dsp(&g_h7_epwd_mb, &g_h7_epwd_dsp_prog, 0, 0, 6960), 0);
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
