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

// #477 Backbone Phase B5a: host test for src/sched_contract.h, the
// standalone top-level `scheduler` CPU DAG, GPU N+1 slot, and
// stall-reordering contract header (backbone.md §3.6). Compiles a
// small C harness with strict layer flags and verifies pinned layout
// sizes/offsets, enum exhaustiveness (no default under -Wswitch-enum),
// fail-closed validators, and DAG self-dep / cycle rejection.

const schedContractDriver = `
#include <stdio.h>
#include <stdint.h>
#include <stddef.h>
#include "sched_contract.h"
static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=%u want=%u\n", n, got, want); fails++; }
}
/* Exhaustiveness: no default arm, so -Wswitch-enum -Werror fails the
 * compile if an enumerator is ever added without updating here. */
static uint32_t dom_tag(sched_domain_t v) {
	switch (v) {
	case SCHED_DOM_CPU: return 10;
	case SCHED_DOM_GPU: return 11;
	case SCHED_DOM_SYNC: return 12;
	case SCHED_DOM_IO: return 13;
	}
	return 0;
}
static uint32_t pass_tag(sched_pass_id_t v) {
	switch (v) {
	case SCHED_PASS_NONE: return 20;
	case SCHED_PASS_FRAME_BEGIN: return 21;
	case SCHED_PASS_CULL: return 22;
	case SCHED_PASS_SHADOW: return 23;
	case SCHED_PASS_WORLD: return 24;
	case SCHED_PASS_FX: return 25;
	case SCHED_PASS_GEAA: return 26;
	case SCHED_PASS_UI: return 27;
	case SCHED_PASS_SAFE_POINT: return 28;
	case SCHED_PASS_N_PLUS_1: return 29;
	}
	return 0;
}
static uint32_t act_tag(sched_stall_action_t v) {
	switch (v) {
	case SCHED_STALL_NONE: return 40;
	case SCHED_STALL_REORDER: return 41;
	case SCHED_STALL_PIPELINE: return 42;
	case SCHED_STALL_DEFER: return 43;
	case SCHED_STALL_SKIP: return 44;
	}
	return 0;
}
static sched_slot_t good_slot(void) {
	sched_slot_t s;
	s.slot_id = 1;
	s.owner_id = 5;
	s.est_cost_us = 350;
	s.domain = (uint8_t)SCHED_DOM_GPU;
	s.enabled = 1;
	s.reserved = 0;
	return s;
}
static sched_node_t good_node(uint32_t pass_id, uint16_t deps) {
	sched_node_t n;
	n.pass_id = pass_id;
	n.owner_id = 5;
	n.est_cost_us = 1200;
	n.deadline_us = 16666;
	n.dep_mask = deps;
	n.phase_mask = 0x1;
	n.domain = (uint8_t)SCHED_DOM_CPU;
	n.stall_action = (uint8_t)SCHED_STALL_NONE;
	n.flags = 0;
	n.reserved = 0;
	return n;
}
static sched_plan_t good_plan(void) {
	sched_plan_t p;
	uint8_t i;
	p.seq = 1;
	p.frame_id = 42;
	p.budget_us = 16666;
	p.node_count = 3;
	p.slot_count = 1;
	p.oom_skip_opt = 0;
	p.reserved = 0;
	p.slots[0] = good_slot();
	for (i = 1; i < (uint8_t)SCHED_MAX_SLOTS; i++) {
		p.slots[i] = good_slot();
		p.slots[i].slot_id = (uint32_t)(i + 1u);
		p.slots[i].enabled = 0;
	}
	p.nodes[0] = good_node((uint32_t)SCHED_PASS_FRAME_BEGIN, 0u);
	p.nodes[1] = good_node((uint32_t)SCHED_PASS_CULL, 1u);
	p.nodes[2] = good_node((uint32_t)SCHED_PASS_WORLD, 3u);
	for (i = 3; i < (uint8_t)SCHED_MAX_NODES; i++) {
		p.nodes[i] = good_node((uint32_t)SCHED_PASS_FX, 0u);
	}
	return p;
}
int main(void) {
	sched_slot_t s;
	sched_node_t n;
	sched_plan_t p;

	/* layout: sizes, alignments, pinned offsets */
	eq("slot_sz", (uint32_t)sizeof(sched_slot_t), 16);
	eq("node_sz", (uint32_t)sizeof(sched_node_t), 24);
	eq("plan_sz", (uint32_t)sizeof(sched_plan_t), 464);
	eq("slot_align", (uint32_t)_Alignof(sched_slot_t), 4);
	eq("node_align", (uint32_t)_Alignof(sched_node_t), 4);
	eq("plan_align", (uint32_t)_Alignof(sched_plan_t), 4);
	eq("slot_dom_off", (uint32_t)offsetof(sched_slot_t, domain), 12);
	eq("slot_en_off", (uint32_t)offsetof(sched_slot_t, enabled), 13);
	eq("slot_res_off", (uint32_t)offsetof(sched_slot_t, reserved), 14);
	eq("node_dep_off", (uint32_t)offsetof(sched_node_t, dep_mask), 16);
	eq("node_ph_off", (uint32_t)offsetof(sched_node_t, phase_mask), 18);
	eq("node_dom_off", (uint32_t)offsetof(sched_node_t, domain), 20);
	eq("node_act_off", (uint32_t)offsetof(sched_node_t, stall_action), 21);
	eq("node_res_off", (uint32_t)offsetof(sched_node_t, reserved), 23);
	eq("plan_nc_off", (uint32_t)offsetof(sched_plan_t, node_count), 12);
	eq("plan_sc_off", (uint32_t)offsetof(sched_plan_t, slot_count), 13);
	eq("plan_oom_off", (uint32_t)offsetof(sched_plan_t, oom_skip_opt), 14);
	eq("plan_res_off", (uint32_t)offsetof(sched_plan_t, reserved), 15);
	eq("plan_slots_off", (uint32_t)offsetof(sched_plan_t, slots), 16);
	eq("plan_nodes_off", (uint32_t)offsetof(sched_plan_t, nodes), 80);

	/* enum values & exhaustive switches */
	eq("dom_tag", dom_tag(SCHED_DOM_SYNC), 12);
	eq("pass_tag", pass_tag(SCHED_PASS_SAFE_POINT), 28);
	eq("act_tag", act_tag(SCHED_STALL_PIPELINE), 42);

	/* valid slot / node / plan shapes */
	s = good_slot();
	eq("slot_valid", (uint32_t)sched_slot_valid(&s), 1);
	s.enabled = 0; s.domain = (uint8_t)SCHED_DOM_IO;
	eq("slot_disabled_io", (uint32_t)sched_slot_valid(&s), 1);
	n = good_node((uint32_t)SCHED_PASS_N_PLUS_1, 0u);
	n.stall_action = (uint8_t)SCHED_STALL_SKIP;
	eq("node_valid", (uint32_t)sched_node_valid(&n), 1);
	p = good_plan();
	eq("plan_valid", (uint32_t)sched_plan_valid(&p), 1);
	p.node_count = 0; p.slot_count = 0;
	eq("plan_empty_valid", (uint32_t)sched_plan_valid(&p), 1);

	/* fail-closed slot shapes */
	eq("slot_null", (uint32_t)sched_slot_valid(NULL), 0);
	s = good_slot(); s.reserved = 1;
	eq("slot_res_nz", (uint32_t)sched_slot_valid(&s), 0);
	s = good_slot(); s.slot_id = 0;
	eq("slot_id_zero", (uint32_t)sched_slot_valid(&s), 0);
	s = good_slot(); s.domain = (uint8_t)(SCHED_DOM_IO + 1);
	eq("slot_dom_oob", (uint32_t)sched_slot_valid(&s), 0);
	s = good_slot(); s.enabled = 2;
	eq("slot_en_oob", (uint32_t)sched_slot_valid(&s), 0);

	/* fail-closed node shapes */
	eq("node_null", (uint32_t)sched_node_valid(NULL), 0);
	n = good_node((uint32_t)SCHED_PASS_WORLD, 0u); n.reserved = 1;
	eq("node_res_nz", (uint32_t)sched_node_valid(&n), 0);
	n = good_node((uint32_t)SCHED_PASS_NONE, 0u);
	eq("node_pass_none", (uint32_t)sched_node_valid(&n), 0);
	n = good_node((uint32_t)(SCHED_PASS_N_PLUS_1 + 1), 0u);
	eq("node_pass_oob", (uint32_t)sched_node_valid(&n), 0);
	n = good_node((uint32_t)SCHED_PASS_WORLD, 0u);
	n.domain = (uint8_t)(SCHED_DOM_IO + 1);
	eq("node_dom_oob", (uint32_t)sched_node_valid(&n), 0);
	n = good_node((uint32_t)SCHED_PASS_WORLD, 0u);
	n.stall_action = (uint8_t)(SCHED_STALL_SKIP + 1);
	eq("node_act_oob", (uint32_t)sched_node_valid(&n), 0);

	/* fail-closed plan shapes: bounds, OOB dep, self-dep, 2-cycle, 3-cycle */
	eq("plan_null", (uint32_t)sched_plan_valid(NULL), 0);
	p = good_plan(); p.reserved = 1;
	eq("plan_res_nz", (uint32_t)sched_plan_valid(&p), 0);
	p = good_plan(); p.node_count = (uint8_t)(SCHED_MAX_NODES + 1);
	eq("plan_nc_oob", (uint32_t)sched_plan_valid(&p), 0);
	p = good_plan(); p.slot_count = (uint8_t)(SCHED_MAX_SLOTS + 1);
	eq("plan_sc_oob", (uint32_t)sched_plan_valid(&p), 0);
	p = good_plan(); p.nodes[2].dep_mask = (uint16_t)(1u << 3);
	eq("plan_dep_oob", (uint32_t)sched_plan_valid(&p), 0);
	p = good_plan(); p.nodes[1].dep_mask = (uint16_t)(1u << 1);
	eq("plan_self_dep", (uint32_t)sched_plan_valid(&p), 0);
	p = good_plan();
	p.nodes[0].dep_mask = (uint16_t)(1u << 1);
	p.nodes[1].dep_mask = (uint16_t)(1u << 0);
	eq("plan_2cycle", (uint32_t)sched_plan_valid(&p), 0);
	p = good_plan();
	p.nodes[0].dep_mask = (uint16_t)(1u << 2);
	p.nodes[1].dep_mask = (uint16_t)(1u << 0);
	p.nodes[2].dep_mask = (uint16_t)(1u << 1);
	eq("plan_3cycle", (uint32_t)sched_plan_valid(&p), 0);
	/* full 16-node linear chain (valid boundary check for shift width) */
	p = good_plan();
	p.node_count = (uint8_t)SCHED_MAX_NODES;
	p.nodes[0] = good_node((uint32_t)SCHED_PASS_FRAME_BEGIN, 0u);
	for (uint8_t i = 1; i < (uint8_t)SCHED_MAX_NODES; i++) {
		p.nodes[i] = good_node((uint32_t)SCHED_PASS_WORLD, (uint16_t)(1u << (i - 1u)));
	}
	eq("plan_full16_valid", (uint32_t)sched_plan_valid(&p), 1);

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

func TestSchedContract(t *testing.T) {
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
	cpath := filepath.Join(dir, "sched_contract_driver.c")
	if err := os.WriteFile(cpath, []byte(schedContractDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "sched_contract_driver")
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

// #1206 Slice 5b: host test compiling the real src/sched.c runtime (with
// H7_SCHED_HOSTTEST) to verify the 5-pass culler DAG topological ordering,
// sched_safe_point() stall draining + OOM skipping, sched_occ_slot_late(),
// and sched_mem_bump() priority boost + safe-point restoration.
const schedRuntimeDriver = `
#define H7_SCHED_HOSTTEST 1
#include <stdio.h>
#include <stdint.h>
#include <stddef.h>
#include "mem_contract.h"
#include "pf_contract.h"
#include "gov_contract.h"
#include "sched_contract.h"

typedef uint8_t  u8;
typedef uint32_t u32;

#define OCC_PATH_CPU 0u
#define OCC_PATH_GPU 1u
#define PQ_CULL      1u
#define PQ_CULL_GPU  2u
#define PQ_CULL_HYB  3u
#define PQ_SEAM      4u
#define PF_ON(x)     0

static u32 host_mem_pressure;
static u32 pf_med3[8];
static u32 gov_occ_path;
static pf_pass_stall_t pf_stall_ring[16];
static u8  pf_stall_head;

struct host_prio_ent { u32 id; u8 prio; u8 fixed; };
static struct host_prio_ent host_prios[8];

static uint32_t mem_pressure_active(void) { return host_mem_pressure; }
static uint32_t mem_get_priority(const mem_handle_t *h) {
	u32 i;
	if (!h || !h->id) return 0u;
	for (i = 0u; i < 8u; i++) if (host_prios[i].id == h->id) return host_prios[i].prio;
	return 0u;
}
static uint32_t mem_set_priority(const mem_handle_t *h, uint8_t p) {
	u32 i;
	if (!h || !h->id) return 0u;
	for (i = 0u; i < 8u; i++) {
		if (host_prios[i].id == h->id) {
			if (host_prios[i].fixed) return 0u;
			host_prios[i].prio = p > 254u ? 254u : p;
			return 1u;
		}
	}
	return 0u;
}
static uint32_t pf_stall_record(const pf_pass_stall_t *s) {
	if (!pf_pass_stall_valid(s)) return 0u;
	pf_stall_ring[pf_stall_head & 15u] = *s;
	pf_stall_head = (u8)((pf_stall_head + 1u) & 15u);
	return 1u;
}

#include "sched.c"

static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=%u want=%u\n", n, got, want); fails++; }
}

int main(void) {
	gov_plan_t gp;
	const uint8_t *ord;
	const sched_plan_t *cur;
	mem_handle_t hfix, h1, h2, h3, h4, h5, hbad;
	u8 *z = (u8 *)&gp;
	u32 i;

	for (i = 0u; i < (u32)sizeof(gp); i++) z[i] = 0u;
	gp.frame_id = 10u;
	gp.target_frame_us = 33333u;
	pf_med3[PQ_CULL] = 1200u;
	pf_med3[PQ_CULL_GPU] = 900u;
	pf_med3[PQ_SEAM] = 2000u;
	gov_occ_path = OCC_PATH_GPU;

	sched_reset();
	sched_frame_begin(&gp, 0u);
	cur = sched_plan_current();
	ord = sched_plan_order();
	eq("cur_valid", cur != NULL, 1u);
	eq("ord_valid", ord != NULL, 1u);
	eq("node_cnt", cur->node_count, 5u);
	eq("slot_occ_en", sched_slot_is_enabled(SCHED_SLOT_N_PLUS_1_OCC), 1u);
	/* Kahn order for 0->{1,2,3}, 3->4 must be 0,1,2,3,4. */
	for (i = 0u; i < 5u; i++) eq("dag_ord", ord[i], i);

	/* sched_occ_slot_late() records PF_STALL_GPU and increments fallback count. */
	eq("occ_late_act", sched_occ_slot_late(10u, 0xC101u), (uint32_t)SCHED_STALL_PIPELINE);
	eq("occ_late_cnt", sched_occ_late_fallbacks, 1u);

	/* sched_safe_point() drains pf_stall_ring and skips optional passes under OOM. */
	host_mem_pressure = 1u;
	eq("safe_oom_skip", sched_safe_point(1u, 0xC102u), (uint32_t)SCHED_STALL_SKIP);
	eq("safe_stall_pipe", sched_stall_actions[SCHED_STALL_PIPELINE], 1u);
	eq("safe_skip_cnt", sched_safe_skips, 1u);
	host_mem_pressure = 0u;
	eq("safe_normal", sched_safe_point(1u, 0xC102u), (uint32_t)SCHED_STALL_NONE);

	/* sched_mem_bump(): fail-closed on null/stale/FIXED, clamped to 254, bounded to 4, restored at safe point. */
	host_prios[0].id = 1u; host_prios[0].prio = 255u; host_prios[0].fixed = 1u; /* FIXED */
	host_prios[1].id = 2u; host_prios[1].prio = 80u;  host_prios[1].fixed = 0u;
	host_prios[2].id = 3u; host_prios[2].prio = 90u;  host_prios[2].fixed = 0u;
	host_prios[3].id = 4u; host_prios[3].prio = 100u; host_prios[3].fixed = 0u;
	host_prios[4].id = 5u; host_prios[4].prio = 110u; host_prios[4].fixed = 0u;
	host_prios[5].id = 6u; host_prios[5].prio = 120u; host_prios[5].fixed = 0u;
	hbad.id = 0u; hfix.id = 1u;
	h1.id = 2u; h2.id = 3u; h3.id = 4u; h4.id = 5u; h5.id = 6u;

	eq("bump_null", sched_mem_bump(NULL, 1u, 200u), 0u);
	eq("bump_stale", sched_mem_bump(&hbad, 1u, 200u), 0u);
	eq("bump_owner0", sched_mem_bump(&h1, 0u, 200u), 0u);
	eq("bump_fixed", sched_mem_bump(&hfix, 1u, 200u), 0u);
	eq("bump_h1_clamp", sched_mem_bump(&h1, 0xC100u, 255u), 1u);
	eq("h1_prio_254", mem_get_priority(&h1), 254u);
	/* Re-bump same handle must keep original saved prio (80). */
	eq("bump_h1_again", sched_mem_bump(&h1, 0xC100u, 220u), 1u);
	eq("h1_prio_220", mem_get_priority(&h1), 220u);
	eq("bump_h2", sched_mem_bump(&h2, 0xC101u, 200u), 1u);
	eq("bump_h3", sched_mem_bump(&h3, 0xC102u, 200u), 1u);
	eq("bump_h4", sched_mem_bump(&h4, 0xC103u, 200u), 1u);
	eq("bump_h5_full", sched_mem_bump(&h5, 0xC104u, 200u), 0u);
	eq("h5_untouched", mem_get_priority(&h5), 120u);

	/* Next safe point restores all prior priorities and frees bump slots. */
	(void)sched_safe_point(0u, 0xC102u);
	eq("h1_restored", mem_get_priority(&h1), 80u);
	eq("h2_restored", mem_get_priority(&h2), 90u);
	eq("h3_restored", mem_get_priority(&h3), 100u);
	eq("h4_restored", mem_get_priority(&h4), 110u);
	eq("bump_h5_after_restore", sched_mem_bump(&h5, 0xC104u, 190u), 1u);
	eq("h5_prio_190", mem_get_priority(&h5), 190u);
	(void)sched_safe_point(0u, 0xC102u);
	eq("h5_restored", mem_get_priority(&h5), 120u);

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

func TestSchedRuntimeDAGAndSafePoint(t *testing.T) {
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
	cpath := filepath.Join(dir, "sched_runtime_driver.c")
	if err := os.WriteFile(cpath, []byte(schedRuntimeDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "sched_runtime_driver")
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
