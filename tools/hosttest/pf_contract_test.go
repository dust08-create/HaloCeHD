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

// #477 Backbone Phase B2a: host test for src/pf_contract.h, the
// standalone narrowed `profiling` ingestion / intra-frame consumer
// contract header (backbone.md §3.3). Compiles a small C harness
// against the real header with the strict layer flags and verifies
// layout sizes/offsets, enum exhaustiveness (a switch with no
// default per enum, under -Wswitch-enum), and the fail-closed
// validation helpers' edge cases.

const pfContractDriver = `
#include <stdio.h>
#include <stdint.h>
#include <stddef.h>
#include "pf_contract.h"
static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=%u want=%u\n", n, got, want); fails++; }
}
/* Exhaustiveness: no default arm, so -Wswitch-enum -Werror fails the
 * compile if an enumerator is ever added without updating here. */
static uint32_t wait_tag(pf_wait_kind_t v) {
	switch (v) {
	case PF_WAIT_NONE: return 10;
	case PF_WAIT_GPU_FENCE: return 11;
	case PF_WAIT_READBACK: return 12;
	case PF_WAIT_VSYNC: return 13;
	case PF_WAIT_IO: return 14;
	case PF_WAIT_LOCK: return 15;
	}
	return 0;
}
static uint32_t src_tag(pf_stall_src_t v) {
	switch (v) {
	case PF_STALL_NONE: return 20;
	case PF_STALL_GPU: return 21;
	case PF_STALL_CPU: return 22;
	case PF_STALL_DEP: return 23;
	case PF_STALL_MEMORY: return 24;
	case PF_STALL_PRESENT: return 25;
	}
	return 0;
}
static pf_lifetime_sample_t good_life(void) {
	pf_lifetime_sample_t s;
	s.buffer_id = 3;
	s.owner_id = 7;
	s.live_bytes = 4096;
	s.high_water_bytes = 8192;
	s.first_use_us = 100;
	s.last_use_us = 900;
	s.phase_mask = 0x5;
	s.flags = 0;
	s.reserved = 0;
	return s;
}
static pf_pass_stall_t good_stall(void) {
	pf_pass_stall_t s;
	s.pass_id = 9;
	s.dep_pass_id = 4;
	s.ready_us = 200;
	s.start_us = 260;
	s.stall_us = 120;
	s.wait_kind = (uint8_t)PF_WAIT_GPU_FENCE;
	s.stall_src = (uint8_t)PF_STALL_DEP;
	s.reserved = 0;
	return s;
}
static pf_ov_state_t good_ov(void) {
	pf_ov_state_t s;
	s.frame_id = 42;
	s.frame_us = 16666;
	s.cpu_us = 9000;
	s.gpu_us = 14000;
	s.wait_us = 3000;
	s.headroom_us = 2000;
	s.visible_count = 512;
	s.culled_count = 128;
	s.gov_level = 2;
	s.flags = 0;
	s.reserved = 0;
	return s;
}
int main(void) {
	pf_lifetime_sample_t l;
	pf_pass_stall_t p;
	pf_ov_state_t o;

	/* layout: sizes, alignments, pinned offsets */
	eq("life_sz", (uint32_t)sizeof(pf_lifetime_sample_t), 28);
	eq("stall_sz", (uint32_t)sizeof(pf_pass_stall_t), 24);
	eq("ov_sz", (uint32_t)sizeof(pf_ov_state_t), 36);
	eq("life_align", (uint32_t)_Alignof(pf_lifetime_sample_t), 4);
	eq("stall_align", (uint32_t)_Alignof(pf_pass_stall_t), 4);
	eq("ov_align", (uint32_t)_Alignof(pf_ov_state_t), 4);
	eq("life_phase_off", (uint32_t)offsetof(pf_lifetime_sample_t, phase_mask), 24);
	eq("life_flags_off", (uint32_t)offsetof(pf_lifetime_sample_t, flags), 26);
	eq("stall_kind_off", (uint32_t)offsetof(pf_pass_stall_t, wait_kind), 20);
	eq("stall_src_off", (uint32_t)offsetof(pf_pass_stall_t, stall_src), 21);
	eq("ov_headroom_off", (uint32_t)offsetof(pf_ov_state_t, headroom_us), 20);
	eq("ov_gov_off", (uint32_t)offsetof(pf_ov_state_t, gov_level), 32);

	/* enum values are dense from 0 and switches cover every arm */
	eq("wait_none", (uint32_t)PF_WAIT_NONE, 0);
	eq("wait_lock", (uint32_t)PF_WAIT_LOCK, 5);
	eq("src_none", (uint32_t)PF_STALL_NONE, 0);
	eq("src_present", (uint32_t)PF_STALL_PRESENT, 5);
	eq("wait_tag", wait_tag(PF_WAIT_READBACK), 12);
	eq("src_tag", src_tag(PF_STALL_MEMORY), 24);

	/* valid lifetime shapes: ordinary, touched once, unassigned
	 * phase, empty buffer at its high-water mark */
	l = good_life();
	eq("life_valid", (uint32_t)pf_lifetime_sample_valid(&l), 1);
	l.last_use_us = l.first_use_us;
	eq("life_instant", (uint32_t)pf_lifetime_sample_valid(&l), 1);
	l = good_life(); l.phase_mask = 0;
	eq("life_no_phase", (uint32_t)pf_lifetime_sample_valid(&l), 1);
	l = good_life(); l.live_bytes = l.high_water_bytes;
	eq("life_at_hwm", (uint32_t)pf_lifetime_sample_valid(&l), 1);
	l.live_bytes = 0; l.high_water_bytes = 0;
	eq("life_empty", (uint32_t)pf_lifetime_sample_valid(&l), 1);

	/* fail-closed lifetime shapes (backbone.md S5) */
	eq("life_null", (uint32_t)pf_lifetime_sample_valid(NULL), 0);
	l = good_life(); l.buffer_id = 0;
	eq("life_no_buffer", (uint32_t)pf_lifetime_sample_valid(&l), 0);
	l = good_life(); l.high_water_bytes = l.live_bytes - 1;
	eq("life_hwm_lt_live", (uint32_t)pf_lifetime_sample_valid(&l), 0);
	l = good_life(); l.last_use_us = l.first_use_us - 1;
	eq("life_backwards", (uint32_t)pf_lifetime_sample_valid(&l), 0);

	/* valid stall shapes: attributed stall, no stall, no named
	 * predecessor, start exactly at ready */
	p = good_stall();
	eq("stall_valid", (uint32_t)pf_pass_stall_valid(&p), 1);
	p.stall_us = 0;
	p.wait_kind = (uint8_t)PF_WAIT_NONE;
	p.stall_src = (uint8_t)PF_STALL_NONE;
	eq("stall_none", (uint32_t)pf_pass_stall_valid(&p), 1);
	p = good_stall(); p.dep_pass_id = 0;
	eq("stall_no_dep", (uint32_t)pf_pass_stall_valid(&p), 1);
	p = good_stall(); p.start_us = p.ready_us;
	eq("stall_start_at_ready", (uint32_t)pf_pass_stall_valid(&p), 1);
	p = good_stall();
	p.wait_kind = (uint8_t)PF_WAIT_LOCK;
	p.stall_src = (uint8_t)PF_STALL_PRESENT;
	eq("stall_enum_max", (uint32_t)pf_pass_stall_valid(&p), 1);

	/* fail-closed stall shapes */
	eq("stall_null", (uint32_t)pf_pass_stall_valid(NULL), 0);
	p = good_stall(); p.pass_id = 0; p.dep_pass_id = 0;
	eq("stall_no_pass", (uint32_t)pf_pass_stall_valid(&p), 0);
	p = good_stall(); p.dep_pass_id = p.pass_id;
	eq("stall_self_dep", (uint32_t)pf_pass_stall_valid(&p), 0);
	p = good_stall(); p.wait_kind = (uint8_t)(PF_WAIT_LOCK + 1);
	eq("stall_kind_oob", (uint32_t)pf_pass_stall_valid(&p), 0);
	p = good_stall(); p.stall_src = (uint8_t)(PF_STALL_PRESENT + 1);
	eq("stall_src_oob", (uint32_t)pf_pass_stall_valid(&p), 0);
	p = good_stall(); p.start_us = p.ready_us - 1;
	eq("stall_early_start", (uint32_t)pf_pass_stall_valid(&p), 0);
	p = good_stall(); p.wait_kind = (uint8_t)PF_WAIT_NONE;
	eq("stall_timed_no_kind", (uint32_t)pf_pass_stall_valid(&p), 0);
	p = good_stall(); p.stall_src = (uint8_t)PF_STALL_NONE;
	eq("stall_timed_no_src", (uint32_t)pf_pass_stall_valid(&p), 0);
	p = good_stall(); p.stall_us = 0;
	eq("stall_untimed_attributed", (uint32_t)pf_pass_stall_valid(&p), 0);

	/* valid snapshot shapes: ordinary, pre-first-close zero frame,
	 * negative headroom, GPU pipelined past the frame boundary */
	o = good_ov();
	eq("ov_valid", (uint32_t)pf_ov_state_valid(&o), 1);
	o.frame_id = 0; o.frame_us = 0; o.cpu_us = 0; o.gpu_us = 0;
	o.wait_us = 0; o.headroom_us = 0; o.visible_count = 0;
	o.culled_count = 0; o.gov_level = 0;
	eq("ov_zero_frame", (uint32_t)pf_ov_state_valid(&o), 1);
	o = good_ov(); o.headroom_us = -500;
	eq("ov_over_budget", (uint32_t)pf_ov_state_valid(&o), 1);
	o = good_ov(); o.gpu_us = o.frame_us + 4000;
	eq("ov_gpu_pipelined", (uint32_t)pf_ov_state_valid(&o), 1);
	o = good_ov(); o.cpu_us = o.frame_us; o.wait_us = o.frame_us;
	eq("ov_at_frame", (uint32_t)pf_ov_state_valid(&o), 1);

	/* fail-closed snapshot shapes */
	eq("ov_null", (uint32_t)pf_ov_state_valid(NULL), 0);
	o = good_ov(); o.cpu_us = o.frame_us + 1;
	eq("ov_cpu_gt_frame", (uint32_t)pf_ov_state_valid(&o), 0);
	o = good_ov(); o.wait_us = o.frame_us + 1;
	eq("ov_wait_gt_frame", (uint32_t)pf_ov_state_valid(&o), 0);

	/* fields round-trip at their pinned offsets */
	l = good_life();
	eq("life_buffer", l.buffer_id, 3);
	eq("life_hwm", l.high_water_bytes, 8192);
	eq("life_phase", (uint32_t)l.phase_mask, 0x5);
	p = good_stall();
	eq("stall_pass", p.pass_id, 9);
	eq("stall_us", p.stall_us, 120);
	o = good_ov();
	eq("ov_frame", o.frame_id, 42);
	eq("ov_visible", o.visible_count, 512);
	eq("ov_gov", (uint32_t)o.gov_level, 2);

	/* #1390: pf_intra_t layout (88 B) and signed Queue N+1 lead math */
	eq("intra_sz", (uint32_t)sizeof(pf_intra_t), 88);
	eq("intra_align", (uint32_t)_Alignof(pf_intra_t), 4);
	eq("intra_lead_off", (uint32_t)offsetof(pf_intra_t, n_plus_1_lead_us), 12);
	eq("intra_preempt_off", (uint32_t)offsetof(pf_intra_t, q_n1_preempt_us), 84);
	eq("lead_ahead", (uint32_t)(pf_calc_n1_lead(16000u, 14500u, 250u) == 1750), 1);
	eq("lead_late", (uint32_t)(pf_calc_n1_lead(14000u, 15200u, 100u) == -1100), 1);
	eq("lead_zero", (uint32_t)(pf_calc_n1_lead(10000u, 10000u, 0u) == 0), 1);
	eq("lead_slack_recover", (uint32_t)(pf_calc_n1_lead(15000u, 15200u, 500u) == 300), 1);
	eq("lead_u32_wrap", (uint32_t)(pf_calc_n1_lead(100u, 0xFFFFFFFCu, 0u) == 104), 1);

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

func TestPfContract(t *testing.T) {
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
	cpath := filepath.Join(dir, "pf_contract_driver.c")
	if err := os.WriteFile(cpath, []byte(pfContractDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "pf_contract_driver")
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
