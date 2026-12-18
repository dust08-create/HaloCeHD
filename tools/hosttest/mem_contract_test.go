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

// #477 Phase B3a: host test for src/mem_contract.h, the standalone
// universal `memory` contract header (backbone.md §3.2). Compiles a
// small C harness against the real header with the strict layer flags
// and verifies layout sizes/offsets, enum exhaustiveness (a switch
// with no default per enum, under -Wswitch-enum), and the
// mem_req_valid() / mem_req_is_elastic() edge cases.

const memContractDriver = `
#include <stdio.h>
#include <stdint.h>
#include <stddef.h>
#include "mem_contract.h"
static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=%u want=%u\n", n, got, want); fails++; }
}
/* Exhaustiveness: no default arm, so -Wswitch-enum -Werror fails the
 * compile if an enumerator is ever added without updating here. */
static uint32_t life_tag(mem_lifetime_t v) {
	switch (v) {
	case MEM_LIFE_PERM: return 10;
	case MEM_LIFE_MAP: return 11;
	case MEM_LIFE_FRAME: return 12;
	case MEM_LIFE_DEV: return 13;
	}
	return 0;
}
static uint32_t class_tag(mem_class_t v) {
	switch (v) {
	case MEM_CLASS_CPU: return 20;
	case MEM_CLASS_GPU_CONTIG: return 21;
	case MEM_CLASS_GPU_TILED: return 22;
	case MEM_CLASS_ARENA: return 23;
	}
	return 0;
}
static uint32_t status_tag(mem_status_t v) {
	switch (v) {
	case MEM_ST_GRANTED: return 30;
	case MEM_ST_DEGRADED: return 31;
	case MEM_ST_BLOCKED: return 32;
	case MEM_ST_REFUSED: return 33;
	}
	return 0;
}
static uint32_t oom_tag(mem_oom_policy_t v) {
	switch (v) {
	case MEM_OOM_SHED_ELASTIC: return 40;
	case MEM_OOM_DEGRADE: return 41;
	case MEM_OOM_BLOCK: return 42;
	case MEM_OOM_REFUSE: return 43;
	}
	return 0;
}
static mem_req_t good(void) {
	mem_req_t r;
	r.owner_id = 7;
	r.align = 4096;
	r.min_bytes = 1024;
	r.target_bytes = 4096;
	r.max_bytes = 8192;
	r.flags = 0;
	r.lifetime = (uint8_t)MEM_LIFE_FRAME;
	r.mem_class = (uint8_t)MEM_CLASS_GPU_CONTIG;
	r.oom_policy = (uint8_t)MEM_OOM_DEGRADE;
	r.reserved = 0;
	return r;
}
int main(void) {
	mem_req_t r;
	mem_handle_t h;
	mem_stats_t s;

	/* layout: sizes, alignments, pinned offsets */
	eq("req_sz", (uint32_t)sizeof(mem_req_t), 28);
	eq("handle_sz", (uint32_t)sizeof(mem_handle_t), 20);
	eq("stats_sz", (uint32_t)sizeof(mem_stats_t), 20);
	eq("req_align", (uint32_t)_Alignof(mem_req_t), 4);
	eq("handle_align", (uint32_t)_Alignof(mem_handle_t), 4);
	eq("stats_align", (uint32_t)_Alignof(mem_stats_t), 4);
	eq("req_lifetime_off", (uint32_t)offsetof(mem_req_t, lifetime), 24);
	eq("req_class_off", (uint32_t)offsetof(mem_req_t, mem_class), 25);
	eq("req_oom_off", (uint32_t)offsetof(mem_req_t, oom_policy), 26);
	eq("handle_status_off", (uint32_t)offsetof(mem_handle_t, status), 16);
	eq("handle_lifetime_off", (uint32_t)offsetof(mem_handle_t, lifetime), 17);
	eq("stats_refused_off", (uint32_t)offsetof(mem_stats_t, refused_count), 16);

	/* enum values are dense from 0 and switches cover every arm */
	eq("life_perm", (uint32_t)MEM_LIFE_PERM, 0);
	eq("life_dev", (uint32_t)MEM_LIFE_DEV, 3);
	eq("class_arena", (uint32_t)MEM_CLASS_ARENA, 3);
	eq("status_refused", (uint32_t)MEM_ST_REFUSED, 3);
	eq("oom_refuse", (uint32_t)MEM_OOM_REFUSE, 3);
	eq("life_tag", life_tag(MEM_LIFE_MAP), 11);
	eq("class_tag", class_tag(MEM_CLASS_GPU_TILED), 22);
	eq("status_tag", status_tag(MEM_ST_BLOCKED), 32);
	eq("oom_tag", oom_tag(MEM_OOM_SHED_ELASTIC), 40);

	/* valid shapes: elastic, static, align 0 / 1, min 0 (off allowed) */
	r = good();
	eq("valid_elastic", (uint32_t)mem_req_valid(&r), 1);
	eq("is_elastic", (uint32_t)mem_req_is_elastic(&r), 1);
	r.min_bytes = r.target_bytes = r.max_bytes = 2048;
	eq("valid_static", (uint32_t)mem_req_valid(&r), 1);
	eq("static_not_elastic", (uint32_t)mem_req_is_elastic(&r), 0);
	r = good(); r.align = 0;
	eq("valid_align0", (uint32_t)mem_req_valid(&r), 1);
	r.align = 1;
	eq("valid_align1", (uint32_t)mem_req_valid(&r), 1);
	r = good(); r.min_bytes = 0;
	eq("valid_min0", (uint32_t)mem_req_valid(&r), 1);
	r = good(); r.lifetime = (uint8_t)MEM_LIFE_DEV;
	r.mem_class = (uint8_t)MEM_CLASS_ARENA;
	r.oom_policy = (uint8_t)MEM_OOM_REFUSE;
	eq("valid_enum_max", (uint32_t)mem_req_valid(&r), 1);

	/* fail-closed shapes (backbone.md S5) */
	eq("null", (uint32_t)mem_req_valid(NULL), 0);
	eq("null_elastic", (uint32_t)mem_req_is_elastic(NULL), 0);
	r = good(); r.max_bytes = 0; r.min_bytes = 0; r.target_bytes = 0;
	eq("zero_max", (uint32_t)mem_req_valid(&r), 0);
	r = good(); r.min_bytes = r.target_bytes + 1;
	eq("min_gt_target", (uint32_t)mem_req_valid(&r), 0);
	r = good(); r.target_bytes = r.max_bytes + 1;
	eq("target_gt_max", (uint32_t)mem_req_valid(&r), 0);
	r = good(); r.align = 3;
	eq("align_not_pow2", (uint32_t)mem_req_valid(&r), 0);
	r.align = 4095;
	eq("align_not_pow2b", (uint32_t)mem_req_valid(&r), 0);
	r = good(); r.lifetime = (uint8_t)(MEM_LIFE_DEV + 1);
	eq("lifetime_oob", (uint32_t)mem_req_valid(&r), 0);
	r = good(); r.mem_class = (uint8_t)(MEM_CLASS_ARENA + 1);
	eq("class_oob", (uint32_t)mem_req_valid(&r), 0);
	r = good(); r.oom_policy = (uint8_t)(MEM_OOM_REFUSE + 1);
	eq("oom_oob", (uint32_t)mem_req_valid(&r), 0);
	r = good(); r.min_bytes = r.max_bytes + 1;
	eq("invalid_not_elastic", (uint32_t)mem_req_is_elastic(&r), 0);

	/* handle/stats fields round-trip at their pinned offsets */
	h.id = 5; h.base_addr = 0x80000000u; h.granted_bytes = 4096;
	h.peak_bytes = 3000; h.status = (uint8_t)MEM_ST_DEGRADED;
	h.lifetime = (uint8_t)MEM_LIFE_MAP; h.reserved = 0;
	eq("handle_id", h.id, 5);
	eq("handle_granted", h.granted_bytes, 4096);
	eq("handle_status", h.status, (uint32_t)MEM_ST_DEGRADED);
	s.capacity_bytes = 1u << 20; s.used_bytes = 4096;
	s.high_water_bytes = 8192; s.degraded_count = 2; s.refused_count = 1;
	eq("stats_capacity", s.capacity_bytes, 1u << 20);
	eq("stats_refused", s.refused_count, 1);

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

func TestMemContract(t *testing.T) {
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
	cpath := filepath.Join(dir, "mem_contract_driver.c")
	if err := os.WriteFile(cpath, []byte(memContractDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "mem_contract_driver")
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
