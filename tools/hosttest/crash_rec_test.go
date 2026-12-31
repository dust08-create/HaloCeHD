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

// #987 S2/PR1/PR2: host test for src/dev/crash_rec.h + crumb.c, spliced
// verbatim (crumb.c's own #include of the header is dropped) like
// recovery_shell_test.go. Layout is alignment-safe on 64-bit too, so -m32 is
// preferred, not required.

const crashDriver = `
#define H7_CRUMB_HOSTTEST 1
#include <stdio.h>
#include <stdint.h>
#include <string.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef uint64_t u64;
@HEADER@
@CRUMB@
static int fails;
static void eq(const char *n, u32 got, u32 want) {
	if (got != want) { printf("FAIL %s got=0x%x want=0x%x\n", n, got, want); fails++; }
}
static void eqs(const char *n, const char *got, const char *want) {
        if (strcmp(got, want) != 0) { printf("FAIL %s got=%s want=%s\n", n, got, want); fails++; }
}
static int mock_mkdir_calls, mock_write_calls, mock_prune_calls, mock_prune_arg;
static u32 mock_write_len;
static char mock_write_name[13];
static int mock_fail_write;
static int mock_mkdir(void) { mock_mkdir_calls++; return 0; }
static int mock_write(const char *fn, const void *buf, u32 len) {
        (void)buf;
        mock_write_calls++;
        if (mock_fail_write) return -1;
        strncpy(mock_write_name, fn, 12);
        mock_write_name[12] = 0;
        mock_write_len = len;
        return 0;
}
static int mock_prune(u32 keep_max) { mock_prune_calls++; mock_prune_arg = (int)keep_max; return 0; }
#define OFF(f) ((u32)offsetof(struct h7_crash_record, f))
int main(void) {
	struct h7_crash_record r; struct h7_crumb out[16]; u32 i, crc;
	eq("crumb_sz", sizeof(struct h7_crumb), 16);
	eq("rec_sz", sizeof r, 1024);
	eq("magic_off", OFF(magic), 0); eq("version_off", OFF(version), 4);
	eq("size_off", OFF(size), 6); eq("crc_off", OFF(crc32), 8);
	eq("flags_off", OFF(flags), 12); eq("trigger_off", OFF(trigger), 16);
	eq("boot_off", OFF(boot_id), 28); eq("uptime_off", OFF(uptime_ms), 32);
	eq("tag_off", OFF(build_tag), 36); eq("eax_off", OFF(eax), 52);
	eq("cs_off", OFF(cs), 104); eq("telem_off", OFF(telem), 116);
	eq("nv2a_off", OFF(nv2a), 148); eq("mask_off", OFF(stack_valid_mask), 200);
	eq("crumbs_off", OFF(crumbs), 208); eq("stack_off", OFF(stack), 464);
	eq("wd_off", OFF(wd_last_kick_ms), 720); eq("eip_off", OFF(eip_bytes), 732);
	eq("eip_len_off", OFF(eip_bytes_len), 748); eq("res_off", OFF(reserved), 752);
	eq("crumb_arg1_off", (u32)offsetof(struct h7_crumb, arg1), 12);

	for (i = 0; i < 3; i++) h7_crumb_push(100 + i, (u16)i, (u16)(0x8000 + i), i * 10, ~i);
	eq("head3", g_h7_crumb_head, 3);
	h7_crumb_snapshot(out);
	for (i = 0; i < 16; i++) {
		if (i < 3) { eq("pre_ms", out[i].ms, 100 + i); eq("pre_stage", out[i].stage, i); }
		else { eq("tail_ms", out[i].ms, 0); eq("tail_stage", out[i].stage, 0); }
	}
	for (i = 3; i < 20; i++) h7_crumb_push(100 + i, (u16)i, (u16)(0x8000 + i), i * 10, ~i);
	eq("head20", g_h7_crumb_head, 20);
	h7_crumb_snapshot(out); /* wrap: oldest-to-newest is pushes 4..19 */
	for (i = 0; i < 16; i++) {
		eq("wrap_ms", out[i].ms, 104 + i); eq("wrap_stage", out[i].stage, 4 + i);
		eq("wrap_flags", out[i].flags, 0x8004 + i);
		eq("wrap_arg0", out[i].arg0, (4 + i) * 10); eq("wrap_arg1", out[i].arg1, ~(4 + i));
	}

	memset(&r, 0, sizeof r);
	eq("crc_zero_body", h7_crash_crc32(&r), 0x71e7fd90u); /* zlib crc32 of 1008 zero bytes */
	r.magic = H7_CRASH_MAGIC; r.version = 1; r.size = 1024; r.crc32 = 0xdeadbeefu; r.flags = 7;
	eq("crc_header_excluded", h7_crash_crc32(&r), 0x71e7fd90u);
	for (i = 16; i < 1024; i++) ((u8 *)&r)[i] = (u8)i;
	crc = h7_crash_crc32(&r);
	eq("crc_pattern", crc, 0xbe4d0a29u); /* zlib crc32 of bytes 0x10..0x3FF, byte = offset & 0xff */
	((u8 *)&r)[1023] ^= 1;
	if (h7_crash_crc32(&r) == crc) { puts("FAIL crc_last_byte"); fails++; }
	eq("crc_null", h7_crash_crc32(0), 0);

	/* #987 S3 seal: garbage reserved/pad0/telem[6] must not survive. */
	{ u32 sp[70]; for (i = 0; i < 70; i++) sp[i] = 0xA5000000u + i;
	  memset(&r, 0xFF, sizeof r);
	  r.trigger = 3; r.eip = 0x12345678u; r.telem[H7_TELEM_FRAME] = 42;
	  h7_crash_set_stack(&r, sp, 70); /* clamps to 64 */
	  eq("stack_mask_full", (u32)r.stack_valid_mask, 0xFFFFFFFFu);
	  eq("stack63", r.stack[63], 0xA500003Fu);
	  h7_crash_set_stack(&r, sp, 3);
	  eq("stack_mask3", (u32)r.stack_valid_mask, 7);
	  eq("stack_tail_zero", r.stack[3], 0);
	  h7_crash_set_stack(&r, 0, 5);
	  eq("stack_null_mask", (u32)r.stack_valid_mask, 0);
	  h7_crash_set_stack(&r, sp, 3);
	  h7_crash_seal(&r);
	  eq("seal_magic", r.magic, H7_CRASH_MAGIC);
	  eq("seal_version", r.version, 1); eq("seal_size", r.size, 1024);
	  eq("seal_crc", r.crc32, h7_crash_crc32(&r));
	  eq("seal_telem_frame", r.telem[H7_TELEM_FRAME], 42);
	  eq("seal_telem_head", r.telem[H7_TELEM_CRUMB_HEAD], g_h7_crumb_head);
	  eq("seal_pad0", r.pad0, 0); eq("seal_res0", r.reserved[0], 0);
	  eq("seal_res67", r.reserved[67], 0);
	  eq("seal_eip_clamp", r.eip_bytes_len, 16);
	  eq("seal_eip_pad0", r.eip_pad[0], 0);
	  eq("seal_crumb0_ms", r.crumbs[0].ms, 104); /* snapshot of pushes 4..19 */
	  eq("seal_crumb15_ms", r.crumbs[15].ms, 119);
	  h7_crash_seal(0); h7_crash_set_stack(0, sp, 3); /* null no-ops */
	  eq("global_zero_magic", g_h7_crash_record.magic, 0);
	}
	/* #987 PR 1: 1,536 B H7PK packet (1,024 B H7CR + 512 B H7CP trailer) */
	{ struct h7_crash_packet pkt;
	  eq("pkt_sz", sizeof pkt, 1536);
	  eq("ext_sz", sizeof pkt.ext, 512);
	  eq("pkt_ext_off", (u32)offsetof(struct h7_crash_packet, ext), 0x400u);
	  memset(&pkt, 0, sizeof pkt);
	  pkt.rec.boot_id = 7u;
	  pkt.rec.build_tag[0] = 'p'; pkt.rec.build_tag[1] = 't';
	  pkt.ext.map_name[0] = 'b'; pkt.ext.map_name[1] = '3'; pkt.ext.map_name[2] = '0';
	  pkt.ext.cam_pos[0] = 1.0f; pkt.ext.player_pos[2] = 2.0f;
	  pkt.ext.ft_last[15] = 166u;
	  pkt.ext.ext_reserved[0] = 0xDEADBEEFu; pkt.ext.ext_reserved[71] = 0xCAFEBABEu;
	  h7_crash_packet_seal(&pkt);
	  eq("pkt_valid", (u32)h7_crash_packet_valid(&pkt), 1u);
	  eq("pkt_ext_magic", pkt.ext.ext_magic, H7_PKT_EXT_MAGIC);
	  eq("pkt_ext_ver", pkt.ext.ext_version, 1u);
	  eq("pkt_ext_size", pkt.ext.ext_size, 512u);
	  eq("pkt_tag_mirror", (u32)pkt.ext.build_tag[0], (u32)'p');
	  eq("pkt_res0_zero", pkt.ext.ext_reserved[0], 0u);
	  eq("pkt_res71_zero", pkt.ext.ext_reserved[71], 0u);
	  eq("pkt_report_id", pkt.ext.report_id, h7_crash_report_id(&pkt));
          /* build_tag mirror mismatch rejected even if CRC were recomputed */
          pkt.ext.build_tag[0] = 'x';
          pkt.ext.ext_crc32 = h7_crash_ext_crc32(&pkt.ext);
          pkt.ext.report_id = h7_crash_report_id(&pkt);
          eq("pkt_tag_mismatch", (u32)h7_crash_packet_valid(&pkt), 0u);
          pkt.ext.build_tag[0] = 'p';
          pkt.ext.ext_crc32 = h7_crash_ext_crc32(&pkt.ext);
          pkt.ext.report_id = h7_crash_report_id(&pkt);
          eq("pkt_tag_restored", (u32)h7_crash_packet_valid(&pkt), 1u);
	  ((u8 *)&pkt.ext)[0x1FF] ^= 1u; /* 1-bit flip in trailer */
	  eq("pkt_flip_ext", (u32)h7_crash_packet_valid(&pkt), 0u);
	  ((u8 *)&pkt.ext)[0x1FF] ^= 1u;
	  eq("pkt_restored", (u32)h7_crash_packet_valid(&pkt), 1u);
	  ((u8 *)&pkt.rec)[0x200] ^= 1u; /* 1-bit flip in base H7CR */
	  eq("pkt_flip_rec", (u32)h7_crash_packet_valid(&pkt), 0u);
	  eq("pkt_null_valid", (u32)h7_crash_packet_valid(0), 0u);
	  eq("ext_crc_null", h7_crash_ext_crc32(0), 0u);
	  eq("report_id_null", h7_crash_report_id(0), 0u);
	  h7_crash_packet_seal(0);
	}
        /* #987 PR 2: H7RB pending cell, warm-reboot guard, 8.3 name, atomic boot flush */
        { volatile u32 rb[4] = {0, 0, 0, 0};
          struct h7_crash_packet pkt;
          struct h7_crash_ui_state ui;
          struct h7_crash_fs_ops fs = { mock_mkdir, mock_write, mock_prune };
          char fn[13];
          eq("rb_not_pend_zero", (u32)h7_crash_rb_is_pending((const u32 *)rb), 0u);
          eq("choose_warm_0", (u32)h7_crash_rb_choose_reboot(H7_PKT_RB_MAGIC, 0u, 0), H7_RECOVER_WARM);
          eq("choose_warm_1", (u32)h7_crash_rb_choose_reboot(H7_PKT_RB_MAGIC, 1u, 0), H7_RECOVER_WARM);
          eq("choose_warm_2", (u32)h7_crash_rb_choose_reboot(H7_PKT_RB_MAGIC, 2u, 0), H7_RECOVER_WARM);
          eq("choose_none_3", (u32)h7_crash_rb_choose_reboot(H7_PKT_RB_MAGIC, 3u, 0), H7_RECOVER_NONE);
          eq("choose_cold_optin", (u32)h7_crash_rb_choose_reboot(H7_PKT_RB_MAGIC, 0u, 1), H7_RECOVER_COLD);
          h7_crash_fname83(fn, 0x0A1B2C3Du);
          eqs("fname83", fn, "CRASH.BIN");

          memset(&pkt, 0, sizeof pkt);
          memset(&ui, 0, sizeof ui);
          pkt.rec.boot_id = 42u;
          pkt.rec.build_tag[0] = '9';
          h7_crash_packet_seal(&pkt);
          h7_crash_rb_set_pending(rb, 1u, 0x00020001u);
          eq("rb_pend_set", (u32)h7_crash_rb_is_pending((const u32 *)rb), 1u);

          /* Failed write must keep pending bit set so next boot can retry */
          mock_fail_write = 1;
          eq("flush_fail_keeps", (u32)h7_crash_boot_flush(rb, &pkt, &fs, &ui), 0u);
          eq("rb_still_pend", (u32)h7_crash_rb_is_pending((const u32 *)rb), 1u);
          eq("ui_not_flushed", ui.flushed, 0u);

          /* Successful write flushes fixed CRASH.BIN, clears pending, populates UI state */
          mock_fail_write = 0;
          eq("flush_ok", (u32)h7_crash_boot_flush(rb, &pkt, &fs, &ui), 1u);
          eq("rb_cleared", (u32)h7_crash_rb_is_pending((const u32 *)rb), 0u);
          eq("rb_magic_kept", rb[0], H7_PKT_RB_MAGIC);
          eq("ui_pending", ui.pending, 1u);
          eq("ui_flushed", ui.flushed, 1u);
          eq("ui_report_id", ui.report_id, pkt.ext.report_id);
          eq("mock_write_len", mock_write_len, H7_PKT_SIZE);
          eq("mock_prune_calls", (u32)mock_prune_calls, 0u);
          eqs("ui_fname", ui.fname, "CRASH.BIN");
          eqs("mock_fname", mock_write_name, "CRASH.BIN");
        }
	if (fails) return 1;
	puts("ok");
	return 0;
}
`

func runCrashDriver(t *testing.T, define string) {
	t.Helper()
	repo := filepath.Join("..", "..")
	read := func(p string) string {
		b, err := os.ReadFile(filepath.Join(repo, p))
		if err != nil {
			t.Fatalf("read %s: %v", p, err)
		}
		return string(b)
	}
	hdr := strings.Replace(read("src/dev/crash_rec.h"), `#include "../../oxos/kernel/src/diagnostics/wd_rb.h"`, read("oxos/kernel/src/diagnostics/wd_rb.h"), 1)
	src := strings.Replace(crashDriver, "@HEADER@", hdr, 1)
	crumb := strings.Replace(read("src/dev/crumb.c"), `#include "crash_rec.h"`, "", 1)
	src = strings.Replace(src, "@CRUMB@", crumb, 1)
	dir := t.TempDir()
	cpath := filepath.Join(dir, "crash_driver.c")
	if err := os.WriteFile(cpath, []byte(src), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "crash_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("no host C compiler (%s): %v", cc, err)
	}
	args := []string{"-O2", "-std=gnu11", "-Wall", "-Wextra", "-Werror", define, cpath, "-o", exe}
	if out, err := exec.Command(cc, append([]string{"-m32"}, args...)...).CombinedOutput(); err != nil {
		if out2, err2 := exec.Command(cc, args...).CombinedOutput(); err2 != nil {
			t.Fatalf("host compile failed (%s): -m32: %v\n%s\nnative: %v\n%s", define, err, out, err2, out2)
		}
	}
	var out, errb bytes.Buffer
	cmd := exec.Command(exe)
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("driver (%s): %v\nstdout:\n%s\nstderr:\n%s", define, err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "ok" {
		t.Errorf("driver (%s) output = %q, want %q", define, got, "ok")
	}
}

func TestCrashRecord(t *testing.T) {
	t.Run("TELEM", func(t *testing.T) { runCrashDriver(t, "-DTELEM=1") })
	t.Run("PLAYTEST", func(t *testing.T) { runCrashDriver(t, "-DPLAYTEST=1") })
}
