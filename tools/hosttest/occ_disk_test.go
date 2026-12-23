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

// #1206 Slice 6b: host unit test compiling the real src/occ_disk.c runtime
// (with H7_OCC_DISK_HOSTTEST) against an in-memory mock filesystem to verify
// dual-slot header ping-pong, CRC-32 validation & corruption fail-closed,
// 1,344 KB total cap enforcement, fc_pred-driven prefetch selection, and
// OOM prefetch suppression.
const occDiskDriver = `
#define H7_OCC_DISK_HOSTTEST 1
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include "hal/fctx.h"
#include "sched_contract.h"

typedef uint8_t  u8;
typedef uint32_t u32;
typedef int32_t  s32;

struct fx_iosb { u32 status, info; };

static u32 host_disk_sz;
static u8  host_disk[OCC_DISK_MAX_BYTES_TEST];
static char fx_pb[96];
static u32 host_mapgen, host_mapsum, host_occ_on = 1u, host_loading, host_oom, host_bad_crc;
static u32 host_async_pending;
static struct fx_iosb *host_async_io;
static u8 *host_async_dst;
static u32 host_async_off, host_async_len;

#define OD_MAPSUM host_mapsum
#define OD_MAPNAME "b30"
#define OD_MAPGEN host_mapgen
#define OD_OCC_ON host_occ_on

fc_pred_t fc_pred;

static u32 mem_pressure_active(void) { return host_oom; }
static u32 sched_safe_point(u32 opt_pass, u32 pass_id) {
	(void)pass_id;
	return (opt_pass && host_oom) ? (u32)SCHED_STALL_SKIP : (u32)SCHED_STALL_NONE;
}

static u32 fx_crc(const u8 *p, u32 n) {
	u32 c = 0xFFFFFFFFu, i, k;
	for (i = 0; i < n; i++) {
		c ^= p[i];
		for (k = 0; k < 8u; k++) c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u)));
	}
	return ~c;
}
static u32 fz_loading(void) { return host_loading; }
static u32 fz_mok(const char *leaf) { return leaf && leaf[0] != 0; }
static u32 fz_dirp(const char *leaf) {
	size_t n = strlen(leaf);
	if (n >= sizeof(fx_pb)) n = sizeof(fx_pb) - 1u;
	memcpy(fx_pb, leaf, n); fx_pb[n] = 0;
	return (u32)n;
}
static u32 fz_mbegin(const char *leaf, u32 bytes, u32 grow) {
	(void)leaf; (void)grow;
	return bytes <= (u32)sizeof(host_disk);
}
static void fz_note(const char *leaf, u32 bytes) { (void)leaf; if (bytes > host_disk_sz) host_disk_sz = bytes; }
static void fz_rbad(const char *leaf) { (void)leaf; host_bad_crc++; }
static s32 fx_open(const char *p, u32 n, void **h, u32 access, u32 disp, u32 opts, u32 attr) {
	(void)p; (void)n; (void)access; (void)disp; (void)opts; (void)attr;
	*h = (void *)1;
	return 0;
}
static void fx_close(void *h) { (void)h; }
static u32 fx_flush(void *h) { (void)h; return 1u; }
static u32 fx_io(void *h, u32 wr, void *p, u32 n, const u32 *at) {
	u32 off = at ? at[0] : 0u;
	(void)h;
	if (off + n > (u32)sizeof(host_disk)) return 0u;
	if (wr) {
		memcpy(host_disk + off, p, n);
		if (off + n > host_disk_sz) host_disk_sz = off + n;
	} else {
		if (off + n > host_disk_sz) return 0u;
		memcpy(p, host_disk + off, n);
	}
	return 1u;
}
static s32 fx_aread(void *h, struct fx_iosb *io, void *p, u32 n, const u32 *at) {
	(void)h;
	host_async_io = io;
	host_async_dst = (u8 *)p;
	host_async_off = at[0];
	host_async_len = n;
	host_async_pending = 1u;
	io->status = 0x103u;
	io->info = 0u;
	return 0x103;
}
static void complete_async(void) {
	if (!host_async_pending) return;
	memcpy(host_async_dst, host_disk + host_async_off, host_async_len);
	host_async_io->info = host_async_len;
	host_async_io->status = 0u;
	host_async_pending = 0u;
}

#include "occ_disk.c"

static int fails;
static void eq(const char *n, u32 got, u32 want) {
	if (got != want) { printf("FAIL %s got=%u want=%u\n", n, got, want); fails++; }
}

static void write_rec(u32 off, u32 kind, u32 key, const u8 *payload, u32 len) {
	struct od_rec r;
	memset(&r, 0, sizeof(r));
	r.magic = OCC_DISK_REC_MAGIC;
	r.kind = kind;
	r.key = key;
	r.len = len;
	r.crc = fx_crc(payload, len);
	memcpy(host_disk + off, &r, sizeof(r));
	memcpy(host_disk + off + sizeof(r), payload, len);
	if (off + (u32)sizeof(r) + len > host_disk_sz) host_disk_sz = off + (u32)sizeof(r) + len;
}

int main(void) {
	static const u8 p1[] = "scenery_ok_1";
	static const u8 p2[] = "scenery_bad_2";
	u32 off1, off2;

	host_mapgen = 1u; host_mapsum = 0x12345678u;
	od_mapgen = host_mapgen; od_mapsum = host_mapsum;
	od_close_reset();

	/* 1. Register entries + dual-slot header ping-pong commit */
	eq("reg1", od_register_entry(OD_KIND_SCEN, 0xAAu, (u32)sizeof(p1), 10.0f, 0.0f, 0.0f), 1u);
	off1 = od_dir[0].off;
	write_rec(off1, OD_KIND_SCEN, 0xAAu, p1, (u32)sizeof(p1));
	eq("commit_g1", od_commit_header(), 1u);
	eq("gen_1", occ_disk_gen, 1u);
	eq("slot0_magic", *(const u32 *)(host_disk + 0u), OCC_DISK_MAGIC);

	eq("reg2", od_register_entry(OD_KIND_SCEN, 0xBBu, (u32)sizeof(p2), 2.0f, 0.0f, 0.0f), 1u);
	off2 = od_dir[1].off;
	write_rec(off2, OD_KIND_SCEN, 0xBBu, p2, (u32)sizeof(p2));
	eq("commit_g2", od_commit_header(), 1u);
	eq("gen_2", occ_disk_gen, 2u);
	eq("slot1_magic", *(const u32 *)(host_disk + 1024u), OCC_DISK_MAGIC);

	/* 2. Corrupt slot 1 header -> od_load_header() falls back to valid slot 0 (gen 1) */
	host_disk[1024u + 8u] ^= 0xFFu;
	od_load_header();
	eq("fallback_gen1", occ_disk_gen, 1u);

	/* 3. Total 1,344 KB & staging-size cap enforcement */
	eq("cap_reject_stage", od_register_entry(OD_KIND_PC, 0xCCu, 2048u, 0.0f, 0.0f, 0.0f), 0u);
	eq("cap_max_check", (u32)(OCC_DISK_MAX_BYTES == (1344u << 10)), 1u);

	/* 4. OOM suppresses speculative fc_pred prefetch */
	fc_pred.valid = 1u;
	fc_pred.pos_n1[0] = 10.0f; fc_pred.pos_n2[0] = 10.0f; fc_pred.pos_med[0] = 10.0f;
	od_dir[0].state = OD_DIR_DISK;
	od_dir[1].state = OD_DIR_DISK;
	host_oom = 1u;
	occ_disk_tick();
	eq("oom_no_pf", occ_disk_pf_iss, 0u);
	host_oom = 0u;

	/* 5. Re-load slot 0 restored dir[0] cleanly; re-seed dir[1] and verify fc_pred picks closer dir[0] */
	od_dir[1].off = off2; od_dir[1].key = 0xBBu; od_dir[1].bytes = 512u; od_dir[1].px = 2.0f; od_dir[1].kind = OD_KIND_SCEN; od_dir[1].state = OD_DIR_DISK;
	occ_disk_tick();
	eq("pf_issued", occ_disk_pf_iss, 1u);
	eq("pf_picked_0", od_dir[0].state, OD_DIR_INFLIGHT);
	complete_async();
	od_poll_inflight();
	eq("pf_crc_ok", od_dir[0].state, OD_DIR_RAM);
	eq("pf_hits", occ_disk_hits, 1u);

	/* 6. Corrupt payload fails closed (OD_DIR_BAD, occ_disk_bad incremented) */
	host_disk[off2 + (u32)sizeof(struct od_rec)] ^= 0x5Au;
	fc_pred.pos_n1[0] = 2.0f; fc_pred.pos_n2[0] = 2.0f; fc_pred.pos_med[0] = 2.0f;
	occ_disk_tick();
	complete_async();
	od_poll_inflight();
	eq("pf_bad_crc", od_dir[1].state, OD_DIR_BAD);
	eq("pf_bad_cnt", occ_disk_bad >= 1u, 1u);

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

func TestOccDiskLRU(t *testing.T) {
	repo := filepath.Join("..", "..")
	incDir := filepath.Join(repo, "src")

	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("no host C compiler (%s): %v", cc, err)
	}

	dir := t.TempDir()
	cpath := filepath.Join(dir, "occ_disk_driver.c")
	src := "#define OCC_DISK_MAX_BYTES_TEST (1344u << 10)\n" + occDiskDriver
	if err := os.WriteFile(cpath, []byte(src), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "occ_disk_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	args := []string{
		"-O2", "-std=c11", "-Wall", "-Wextra", "-Werror",
		"-Wconversion", "-Wswitch-enum", "-I", incDir,
		cpath, "-o", exe,
	}
	if out, err := exec.Command(cc, args...).CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	var out, errb bytes.Buffer
	cmd := exec.Command(exe)
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("run failed: %v\nstdout:\n%s\nstderr:\n%s", err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "ok" {
		t.Errorf("output = %q, want %q", got, "ok")
	}
}
