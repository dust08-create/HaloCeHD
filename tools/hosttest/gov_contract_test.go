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

// #477 Backbone Phase B4a2: host test for src/gov_contract.h, the
// standalone `governor` lever & plan contract header (backbone.md §3.5).
// Compiles a small C harness against the real header with the strict
// layer flags and verifies pinned layout sizes/offsets (for Phase B4b
// ASM glue), enum exhaustiveness (switches with no default under
// -Wswitch-enum), and fail-closed validation edge cases.

const govContractDriver = `
#include <stdio.h>
#include <stdint.h>
#include <stddef.h>
#include "gov_contract.h"
static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=%u want=%u\n", n, got, want); fails++; }
}
/* Exhaustiveness: no default arm, so -Wswitch-enum -Werror fails the
 * compile if an enumerator is ever added without updating here. */
static uint32_t lev_tag(gov_lever_id_t v) {
	switch (v) {
	case GOV_LEV_RAD: return 10;
	case GOV_LEV_DEC: return 11;
	case GOV_LEV_RES: return 12;
	case GOV_LEV_SHD: return 13;
	case GOV_LEV_GEAA: return 14;
	case GOV_LEV_PTL: return 16;
	case GOV_LEV_TL: return 17;
	case GOV_LEV_AI: return 18;
	}
	return 0;
}
static uint32_t shed_tag(gov_shed_reason_t v) {
	switch (v) {
	case GOV_SHED_NONE: return 30;
	case GOV_SHED_GPU_BOUND: return 31;
	case GOV_SHED_CPU_BOUND: return 32;
	case GOV_SHED_MEM_PRESSURE: return 33;
	}
	return 0;
}
static gov_lever_cfg_t good_cfg(uint8_t id) {
	gov_lever_cfg_t c;
	c.lever_id = id;
	c.max_step = 3;
	c.current_step = 0;
	c.shed_reason = (uint8_t)GOV_SHED_NONE;
	c.visual_weight = 1;
	c.gameplay_weight = 0;
	c.est_saving_us = 400;
	c.flags = 0;
	return c;
}
static gov_plan_t good_plan(void) {
	gov_plan_t p;
	uint8_t i;
	p.seq = 1;
	p.frame_id = 42;
	p.target_frame_us = 16666;
	p.res_target_w = 1280;
	p.res_target_h = 720;
	p.active_shed_reason = (uint8_t)GOV_SHED_NONE;
	p.mem_pressure = 0;
	p.lever_count = 2;
	p.reserved = 0;
	for (i = 0; i < (uint8_t)GOV_LEVER_COUNT; i++) {
		p.levers[i] = good_cfg(i);
	}
	return p;
}
int main(void) {
	gov_lever_cfg_t c;
	gov_plan_t p;

	/* layout: sizes, alignments, pinned ASM-readable offsets */
	eq("cfg_sz", (uint32_t)sizeof(gov_lever_cfg_t), 16);
	eq("plan_sz", (uint32_t)sizeof(gov_plan_t), 152);
	eq("cfg_align", (uint32_t)_Alignof(gov_lever_cfg_t), 4);
	eq("plan_align", (uint32_t)_Alignof(gov_plan_t), 4);
	eq("cfg_id_off", (uint32_t)offsetof(gov_lever_cfg_t, lever_id), 0);
	eq("cfg_max_off", (uint32_t)offsetof(gov_lever_cfg_t, max_step), 1);
	eq("cfg_cur_off", (uint32_t)offsetof(gov_lever_cfg_t, current_step), 2);
	eq("cfg_reason_off", (uint32_t)offsetof(gov_lever_cfg_t, shed_reason), 3);
	eq("cfg_vis_off", (uint32_t)offsetof(gov_lever_cfg_t, visual_weight), 4);
	eq("cfg_game_off", (uint32_t)offsetof(gov_lever_cfg_t, gameplay_weight), 6);
	eq("cfg_save_off", (uint32_t)offsetof(gov_lever_cfg_t, est_saving_us), 8);
	eq("cfg_flags_off", (uint32_t)offsetof(gov_lever_cfg_t, flags), 12);
	eq("plan_seq_off", (uint32_t)offsetof(gov_plan_t, seq), 0);
	eq("plan_frame_off", (uint32_t)offsetof(gov_plan_t, frame_id), 4);
	eq("plan_tgt_off", (uint32_t)offsetof(gov_plan_t, target_frame_us), 8);
	eq("plan_rw_off", (uint32_t)offsetof(gov_plan_t, res_target_w), 12);
	eq("plan_rh_off", (uint32_t)offsetof(gov_plan_t, res_target_h), 16);
	eq("plan_reason_off", (uint32_t)offsetof(gov_plan_t, active_shed_reason), 20);
	eq("plan_mem_off", (uint32_t)offsetof(gov_plan_t, mem_pressure), 21);
	eq("plan_lcnt_off", (uint32_t)offsetof(gov_plan_t, lever_count), 22);
	eq("plan_res_off", (uint32_t)offsetof(gov_plan_t, reserved), 23);
	eq("plan_levers_off", (uint32_t)offsetof(gov_plan_t, levers), 24);

	/* enum values are dense from 0 and switches cover every arm */
	eq("lev_count", (uint32_t)GOV_LEVER_COUNT, 8);
	eq("lev_rad", (uint32_t)GOV_LEV_RAD, 0);
	eq("lev_ptl", (uint32_t)GOV_LEV_PTL, 5);
	eq("lev_tl", (uint32_t)GOV_LEV_TL, 6);
	eq("lev_ai", (uint32_t)GOV_LEV_AI, 7);
	eq("shed_none", (uint32_t)GOV_SHED_NONE, 0);
	eq("shed_mem", (uint32_t)GOV_SHED_MEM_PRESSURE, 3);
	eq("lev_tag", lev_tag(GOV_LEV_SHD), 13);
	eq("shed_tag", shed_tag(GOV_SHED_MEM_PRESSURE), 33);

	/* valid lever cfg shapes */
	c = good_cfg((uint8_t)GOV_LEV_RES);
	eq("cfg_valid_full", (uint32_t)gov_lever_cfg_valid(&c), 1);
	c.current_step = c.max_step;
	c.shed_reason = (uint8_t)GOV_SHED_GPU_BOUND;
	eq("cfg_valid_at_max", (uint32_t)gov_lever_cfg_valid(&c), 1);
	c = good_cfg((uint8_t)GOV_LEV_AI);
	c.max_step = 0; c.current_step = 0;
	c.visual_weight = 0; c.gameplay_weight = 5;
	eq("cfg_valid_max_zero", (uint32_t)gov_lever_cfg_valid(&c), 1);

	/* fail-closed lever cfg shapes */
	eq("cfg_null", (uint32_t)gov_lever_cfg_valid(NULL), 0);
	c = good_cfg((uint8_t)(GOV_LEV_AI + 1));
	eq("cfg_id_oob", (uint32_t)gov_lever_cfg_valid(&c), 0);
	c = good_cfg((uint8_t)GOV_LEV_DEC);
	c.shed_reason = (uint8_t)(GOV_SHED_MEM_PRESSURE + 1);
	eq("cfg_reason_oob", (uint32_t)gov_lever_cfg_valid(&c), 0);
	c = good_cfg((uint8_t)GOV_LEV_PTL);
	c.current_step = c.max_step + 1;
	eq("cfg_step_gt_max", (uint32_t)gov_lever_cfg_valid(&c), 0);
	c = good_cfg((uint8_t)GOV_LEV_RES);
	c.visual_weight = 6;
	eq("cfg_visual_oob", (uint32_t)gov_lever_cfg_valid(&c), 0);
	c = good_cfg((uint8_t)GOV_LEV_AI);
	c.gameplay_weight = 6;
	eq("cfg_gameplay_oob", (uint32_t)gov_lever_cfg_valid(&c), 0);

	/* valid plan shapes */
	p = good_plan();
	eq("plan_valid", (uint32_t)gov_plan_valid(&p), 1);
	eq("plan_not_shedding", (uint32_t)gov_plan_is_shedding(&p), 0);
	p.res_target_w = 0; p.res_target_h = 0;
	eq("plan_valid_res_zero", (uint32_t)gov_plan_valid(&p), 1);
	p = good_plan(); p.lever_count = 0;
	eq("plan_valid_no_levers", (uint32_t)gov_plan_valid(&p), 1);
	p = good_plan(); p.lever_count = (uint8_t)GOV_LEVER_COUNT;
	eq("plan_valid_all_levers", (uint32_t)gov_plan_valid(&p), 1);
	p = good_plan(); p.active_shed_reason = (uint8_t)GOV_SHED_MEM_PRESSURE;
	p.mem_pressure = 1;
	eq("plan_shedding_reason", (uint32_t)gov_plan_is_shedding(&p), 1);
	p = good_plan(); p.levers[1].current_step = 1;
	eq("plan_shedding_step", (uint32_t)gov_plan_is_shedding(&p), 1);

	/* fail-closed plan shapes */
	eq("plan_null", (uint32_t)gov_plan_valid(NULL), 0);
	eq("plan_null_shed", (uint32_t)gov_plan_is_shedding(NULL), 0);
	p = good_plan(); p.reserved = 1;
	eq("plan_reserved_nz", (uint32_t)gov_plan_valid(&p), 0);
	p = good_plan(); p.active_shed_reason = (uint8_t)(GOV_SHED_MEM_PRESSURE + 1);
	eq("plan_reason_oob", (uint32_t)gov_plan_valid(&p), 0);
	p = good_plan(); p.lever_count = (uint8_t)(GOV_LEVER_COUNT + 1);
	eq("plan_lcnt_oob", (uint32_t)gov_plan_valid(&p), 0);
	p = good_plan(); p.res_target_h = 0;
	eq("plan_half_res_h", (uint32_t)gov_plan_valid(&p), 0);
	p = good_plan(); p.res_target_w = 0;
	eq("plan_half_res_w", (uint32_t)gov_plan_valid(&p), 0);
	p = good_plan(); p.levers[1].current_step = p.levers[1].max_step + 1;
	eq("plan_bad_lever", (uint32_t)gov_plan_valid(&p), 0);
	eq("plan_bad_lever_not_shed", (uint32_t)gov_plan_is_shedding(&p), 0);

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

func TestGovContract(t *testing.T) {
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
	cpath := filepath.Join(dir, "gov_contract_driver.c")
	if err := os.WriteFile(cpath, []byte(govContractDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "gov_contract_driver")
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
