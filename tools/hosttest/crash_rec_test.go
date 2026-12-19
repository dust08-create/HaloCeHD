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

// #987 S2: host test for src/dev/crash_rec.h + crumb.c, spliced verbatim
// (crumb.c's own #include of the header is dropped) like recovery_shell_test.go.
// Layout is alignment-safe on 64-bit too, so -m32 is preferred, not required.

const crashDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef uint64_t u64;
#define TELEM 1
@HEADER@
@CRUMB@
static int fails;
static void eq(const char *n, u32 got, u32 want) {
	if (got != want) { printf("FAIL %s got=0x%x want=0x%x\n", n, got, want); fails++; }
}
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
	eq("wd_off", OFF(wd_last_kick_ms), 720); eq("res_off", OFF(reserved), 732);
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
	  eq("seal_res72", r.reserved[72], 0);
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
	  pkt.ext.gov_lv[0] = 3u; pkt.ext.gov_allow = 0x3Fu; pkt.ext.ft_last[15] = 166u;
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
	if (fails) return 1;
	puts("ok");
	return 0;
}
`

func TestCrashRecord(t *testing.T) {
	repo := filepath.Join("..", "..")
	read := func(p string) string {
		b, err := os.ReadFile(filepath.Join(repo, p))
		if err != nil {
			t.Fatalf("read %s: %v", p, err)
		}
		return string(b)
	}
	src := strings.Replace(crashDriver, "@HEADER@", read("src/dev/crash_rec.h"), 1)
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
	args := []string{"-O2", "-std=gnu11", "-Wall", "-Wextra", "-Werror", cpath, "-o", exe}
	if out, err := exec.Command(cc, append([]string{"-m32"}, args...)...).CombinedOutput(); err != nil {
		if out2, err2 := exec.Command(cc, args...).CombinedOutput(); err2 != nil {
			t.Fatalf("host compile failed: -m32: %v\n%s\nnative: %v\n%s", err, out, err2, out2)
		}
	}
	var out, errb bytes.Buffer
	cmd := exec.Command(exe)
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("driver: %v\nstdout:\n%s\nstderr:\n%s", err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "ok" {
		t.Errorf("driver output = %q, want %q", got, "ok")
	}
}
