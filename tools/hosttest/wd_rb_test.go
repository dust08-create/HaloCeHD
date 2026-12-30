package hosttest

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// #763 Slice 1: compiles oxos/kernel/src/diagnostics/wd_rb.h verbatim with the host C compiler and verifies:
//   1) Exact 64-byte ABI layout & offsets
//   2) RB init, CRC-32 validation, and single-bit corruption rejection across all 64 bytes
//   3) Warm-reboot boot_enter preservation & cold-boot (uninitialized/corrupt RAM) fresh init
//   4) Cause/register/eip_ring[4] recording for EXC, BUGCHECK, HANG, and DF
//   5) Fail-counter escalation (0->1->2->3 -> mode=1) and saturation at 255
//   6) Healthy reset (fails=0, mode=0, WD_FLAG_HEALTHY set)

const wdRbDriver = `
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include "diagnostics/wd_rb.h"

static int fails;

static void expect_u32(const char *name, wd_u32 got, wd_u32 want)
{
    if (got != want) {
        printf("FAIL %s: got 0x%08x (%u) want 0x%08x (%u)\n", name, got, got, want, want);
        fails++;
    }
}

int main(void)
{
    wd_rb_t rb;
    wd_u8 *raw = (wd_u8 *)&rb;
    wd_u32 i;

    /* 1. Exact 64-byte ABI layout */
    expect_u32("sizeof(wd_rb_t)", (wd_u32)sizeof(wd_rb_t), 64u);
    expect_u32("off magic",       (wd_u32)offsetof(wd_rb_t, magic),       0x00u);
    expect_u32("off version",     (wd_u32)offsetof(wd_rb_t, version),     0x04u);
    expect_u32("off size",        (wd_u32)offsetof(wd_rb_t, size),        0x06u);
    expect_u32("off crc32",       (wd_u32)offsetof(wd_rb_t, crc32),       0x08u);
    expect_u32("off fails",       (wd_u32)offsetof(wd_rb_t, fails),       0x0Cu);
    expect_u32("off cause",       (wd_u32)offsetof(wd_rb_t, cause),       0x0Du);
    expect_u32("off stage",       (wd_u32)offsetof(wd_rb_t, stage),       0x0Eu);
    expect_u32("off mode",        (wd_u32)offsetof(wd_rb_t, mode),        0x0Fu);
    expect_u32("off flags",       (wd_u32)offsetof(wd_rb_t, flags),       0x10u);
    expect_u32("off code",        (wd_u32)offsetof(wd_rb_t, code),        0x14u);
    expect_u32("off eip",         (wd_u32)offsetof(wd_rb_t, eip),         0x18u);
    expect_u32("off esp",         (wd_u32)offsetof(wd_rb_t, esp),         0x1Cu);
    expect_u32("off cr2",         (wd_u32)offsetof(wd_rb_t, cr2),         0x20u);
    expect_u32("off frame",       (wd_u32)offsetof(wd_rb_t, frame),       0x24u);
    expect_u32("off boot_id",     (wd_u32)offsetof(wd_rb_t, boot_id),     0x28u);
    expect_u32("off fault_extra", (wd_u32)offsetof(wd_rb_t, fault_extra), 0x2Cu);
    expect_u32("off eip_ring",    (wd_u32)offsetof(wd_rb_t, eip_ring),    0x30u);
    expect_u32("sizeof(wd_game_ctx_t)", (wd_u32)sizeof(wd_game_ctx_t),    72u);
    expect_u32("wd_game_ctx_off",       WD_GAME_CTX_OFF,                  0x700u);
    expect_u32("cause_fw_ret",          WD_CAUSE_FW_RET,                  5u);
    expect_u32("cause_smc",             WD_CAUSE_SMC,                     6u);
    expect_u32("cause_gpu_quiesce",     WD_CAUSE_GPU_QUIESCE,             7u);
    expect_u32("cause_reentrant",       WD_CAUSE_REENTRANT,               8u);

    /* 2. Null & uninitialized rejection */
    expect_u32("null invalid", (wd_u32)wd_rb_valid(NULL), 0u);
    memset(&rb, 0, sizeof rb);
    expect_u32("zeroed invalid", (wd_u32)wd_rb_valid(&rb), 0u);
    memset(&rb, 0xA5, sizeof rb);
    expect_u32("garbage invalid", (wd_u32)wd_rb_valid(&rb), 0u);

    /* 3. Init & checksum validation */
    wd_rb_init(&rb);
    expect_u32("init valid",   (wd_u32)wd_rb_valid(&rb), 1u);
    expect_u32("init magic",   rb.magic,   WD_RB_MAGIC);
    expect_u32("init version", rb.version, WD_RB_VERSION);
    expect_u32("init size",    rb.size,    WD_RB_SIZE);
    expect_u32("init fails",   rb.fails,   0u);
    expect_u32("init cause",   rb.cause,   WD_CAUSE_NONE);
    expect_u32("init stage",   rb.stage,   WD_STAGE_EARLY);
    expect_u32("init mode",    rb.mode,    WD_MODE_NORMAL);
    expect_u32("init boot_id", rb.boot_id, 1u);

    /* 4. Single-bit flip in EVERY byte of the 64-byte RB must be rejected */
    for (i = 0; i < WD_RB_SIZE; i++) {
        raw[i] ^= 0x01u;
        expect_u32("bitflip rejected", (wd_u32)wd_rb_valid(&rb), 0u);
        raw[i] ^= 0x01u;
        expect_u32("bitflip restored", (wd_u32)wd_rb_valid(&rb), 1u);
    }

    /* Wrong version / size rejected even if CRC recomputed */
    rb.version = 2u;
    rb.crc32 = wd_rb_crc32(&rb);
    expect_u32("bad version rejected", (wd_u32)wd_rb_valid(&rb), 0u);
    rb.version = WD_RB_VERSION;
    rb.size = 32u;
    rb.crc32 = wd_rb_crc32(&rb);
    expect_u32("bad size rejected", (wd_u32)wd_rb_valid(&rb), 0u);

    /* 5. Cold boot enter from corrupt RAM + stage breadcrumbs */
    memset(&rb, 0xFF, sizeof rb);
    wd_rb_boot_enter(&rb, WD_FLAG_ARMED);
    expect_u32("cold boot valid",   (wd_u32)wd_rb_valid(&rb), 1u);
    expect_u32("cold boot_id",      rb.boot_id, 1u);
    expect_u32("cold stage",        rb.stage, WD_STAGE_GAME_INIT);
    expect_u32("cold flags",        rb.flags, WD_FLAG_ARMED);
    wd_rb_set_stage(&rb, WD_STAGE_MENU);
    expect_u32("stage menu",        rb.stage, WD_STAGE_MENU);
    expect_u32("stage menu valid",  (wd_u32)wd_rb_valid(&rb), 1u);
    wd_rb_set_stage(&rb, WD_STAGE_IN_GAME);
    expect_u32("stage in_game",     rb.stage, WD_STAGE_IN_GAME);

    /* 6. Fail escalation 0 -> 1 -> 2 -> 3 -> mode=1 + cause/register/eip_ring recording */
    wd_rb_record_fault(&rb, WD_CAUSE_EXC, 0xC0000005u, 0x00112233u, 0xD0001000u, 0xDEADBEEFu, 1u);
    expect_u32("f1 valid",   (wd_u32)wd_rb_valid(&rb), 1u);
    expect_u32("f1 fails",   rb.fails, 1u);
    expect_u32("f1 mode",    rb.mode,  WD_MODE_NORMAL);
    expect_u32("f1 cause",   rb.cause, WD_CAUSE_EXC);
    expect_u32("f1 code",    rb.code,  0xC0000005u);
    expect_u32("f1 eip",     rb.eip,   0x00112233u);
    expect_u32("f1 esp",     rb.esp,   0xD0001000u);
    expect_u32("f1 cr2",     rb.cr2,   0xDEADBEEFu);
    expect_u32("f1 extra",   rb.fault_extra, 1u);
    expect_u32("f1 ring[0]", rb.eip_ring[0], 0x00112233u);

    /* Warm reboot preserves fault history and increments boot_id */
    wd_rb_set_stage(&rb, WD_STAGE_OXOS_INIT);
    wd_rb_boot_enter(&rb, WD_FLAG_ARMED);
    expect_u32("warm1 boot_id", rb.boot_id, 2u);
    expect_u32("warm1 fails",   rb.fails,   1u);
    expect_u32("warm1 cause",   rb.cause,   WD_CAUSE_EXC);
    expect_u32("warm1 eip",     rb.eip,     0x00112233u);

    /* Second consecutive fault (BUGCHECK): fails=2, still mode=0 */
    wd_rb_record_fault(&rb, WD_CAUSE_BUGCHECK, 0x0000000Eu, 0x80021000u, 0xD0002000u, 0x00000042u, 0x1234u);
    expect_u32("f2 fails",   rb.fails, 2u);
    expect_u32("f2 mode",    rb.mode,  WD_MODE_NORMAL);
    expect_u32("f2 cause",   rb.cause, WD_CAUSE_BUGCHECK);
    expect_u32("f2 ring[0]", rb.eip_ring[0], 0x80021000u);
    expect_u32("f2 ring[1]", rb.eip_ring[1], 0x00112233u);

    /* Third consecutive fault (DF): fails=3 -> escalates to WD_MODE_RECOVERY_SHELL (1) */
    wd_rb_record_fault(&rb, WD_CAUSE_DF, 8u, 0x80015555u, 0xD0003000u, 0x00000000u, 0u);
    expect_u32("f3 valid",   (wd_u32)wd_rb_valid(&rb), 1u);
    expect_u32("f3 fails",   rb.fails, 3u);
    expect_u32("f3 mode",    rb.mode,  WD_MODE_RECOVERY_SHELL);
    expect_u32("f3 cause",   rb.cause, WD_CAUSE_DF);
    expect_u32("f3 ring[0]", rb.eip_ring[0], 0x80015555u);
    expect_u32("f3 ring[1]", rb.eip_ring[1], 0x80021000u);
    expect_u32("f3 ring[2]", rb.eip_ring[2], 0x00112233u);

    /* Fourth fault (HANG): ring fills [0..3], fails=4, mode stays 1 */
    wd_rb_record_fault(&rb, WD_CAUSE_HANG, 0xDEAD0001u, 0x00224466u, 0xD0004000u, 0u, 99u);
    expect_u32("f4 fails",   rb.fails, 4u);
    expect_u32("f4 mode",    rb.mode,  WD_MODE_RECOVERY_SHELL);
    expect_u32("f4 cause",   rb.cause, WD_CAUSE_HANG);
    expect_u32("f4 ring[0]", rb.eip_ring[0], 0x00224466u);
    expect_u32("f4 ring[3]", rb.eip_ring[3], 0x00112233u);

    /* 7. Healthy reset clears fails=0, mode=0, sets WD_FLAG_HEALTHY */
    wd_rb_mark_healthy(&rb);
    expect_u32("healthy valid", (wd_u32)wd_rb_valid(&rb), 1u);
    expect_u32("healthy fails", rb.fails, 0u);
    expect_u32("healthy cause", rb.cause, WD_CAUSE_NONE);
    expect_u32("healthy mode",  rb.mode,  WD_MODE_NORMAL);
    expect_u32("healthy flag",  (rb.flags & WD_FLAG_HEALTHY) != 0u, 1u);

    /* Subsequent fault after healthy reset starts back at fails=1, clears WD_FLAG_HEALTHY */
    wd_rb_record_fault(&rb, WD_CAUSE_EXC, 0xC000001Du, 0x00334455u, 0xD0005000u, 0u, 0u);
    expect_u32("post-healthy fails", rb.fails, 1u);
    expect_u32("post-healthy mode",  rb.mode,  WD_MODE_NORMAL);
    expect_u32("post-healthy flag",  (rb.flags & WD_FLAG_HEALTHY) == 0u, 1u);

    /* Fail counter saturates at 255 without wrapping */
    rb.fails = 254u;
    wd_rb_seal(&rb);
    wd_rb_record_fault(&rb, WD_CAUSE_EXC, 1u, 1u, 1u, 0u, 0u);
    expect_u32("sat 255", rb.fails, 255u);
    wd_rb_record_fault(&rb, WD_CAUSE_EXC, 1u, 1u, 1u, 0u, 0u);
    expect_u32("sat stays 255", rb.fails, 255u);
    expect_u32("sat mode", rb.mode, WD_MODE_RECOVERY_SHELL);

    /* #1476 Hole #2: scratch XBE fallback policy (never crash-loop broken scratch XBEs) */
    expect_u32("is_def back",  (wd_u32)wd_path_is_default_xbe("\\Device\\Harddisk0\\Partition1\\Games\\Halo\\default.xbe"), 1u);
    expect_u32("is_def semi",  (wd_u32)wd_path_is_default_xbe("\\Device\\Harddisk0\\Partition1\\Games\\Halo;DEFAULT.XBE"), 1u);
    expect_u32("is_def scr",   (wd_u32)wd_path_is_default_xbe("\\Device\\Harddisk0\\Partition1\\Games\\Halo\\h720dev\\xbx\\p55w5bdev.xbe"), 0u);
    expect_u32("is_def empty", (wd_u32)wd_path_is_default_xbe(""), 0u);

    wd_rb_init(&rb);
    wd_rb_boot_enter(&rb, WD_FLAG_ARMED);
    expect_u32("fb healthy scratch", (wd_u32)wd_should_fallback_default("\\Games\\Halo\\h720dev\\xbx\\p55.xbe", &rb, WD_STAGE_GAME_INIT), 0u);
    wd_rb_record_fault(&rb, WD_CAUSE_HANG, WD_HB_BUGCHECK, 0x3b5000u, 0u, 12000u, 0u);
    expect_u32("fb early scratch", (wd_u32)wd_should_fallback_default("\\Games\\Halo\\h720dev\\xbx\\p55.xbe", &rb, WD_STAGE_GAME_INIT), 1u);
    expect_u32("fb early default", (wd_u32)wd_should_fallback_default("\\Games\\Halo\\default.xbe", &rb, WD_STAGE_GAME_INIT), 0u);
    expect_u32("fb ingame1 scratch", (wd_u32)wd_should_fallback_default("\\Games\\Halo\\h720dev\\xbx\\p1004.xbe", &rb, WD_STAGE_IN_GAME), 0u);
    wd_rb_record_fault(&rb, WD_CAUSE_EXC, 14u, 0x493e6u, 0u, 0x34u, 0u);
    wd_rb_record_fault(&rb, WD_CAUSE_EXC, 14u, 0x493e6u, 0u, 0x34u, 0u);
    expect_u32("fb maxfails scratch", (wd_u32)wd_should_fallback_default("\\Games\\Halo\\h720dev\\xbx\\p1004.xbe", &rb, WD_STAGE_IN_GAME), 1u);
    expect_u32("fb maxfails default", (wd_u32)wd_should_fallback_default("\\Games\\Halo\\default.xbe", &rb, WD_STAGE_IN_GAME), 0u);

    puts(fails ? "FAILURES" : "ok");
    return fails != 0;
}
`

func TestWdRb(t *testing.T) {
	inc, err := filepath.Abs(filepath.Join("..", "..", "oxos", "kernel", "src"))
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	c := filepath.Join(dir, "wd_rb_drv.c")
	if err := os.WriteFile(c, []byte(wdRbDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "wd_rb_drv")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	built := false
	for _, cc := range hostCCs() {
		cmd := exec.Command(cc, "-Wall", "-Werror", "-O1", "-I", inc, "-o", exe, c)
		cmd.Env = append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		out, err := cmd.CombinedOutput()
		if err == nil {
			built = true
			break
		}
		fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
	}
	if !built {
		t.Fatalf("no host C compiler built oxos/kernel/src/diagnostics/wd_rb.h:\n%s", tried.String())
	}
	out, err := exec.Command(exe).CombinedOutput()
	if err != nil {
		t.Fatalf("wd_rb_drv failed: %v\n%s", err, out)
	}
	if strings.TrimSpace(string(out)) != "ok" {
		t.Fatalf("unexpected wd_rb_drv output:\n%s", out)
	}
}
