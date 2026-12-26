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

// #1206 Slice 2: host test compiling the real src/memory.c runtime (with
// H7_MEMORY_HOSTTEST) to verify hybrid priority stealing, FIXED/ARENA immunity,
// anti-thrash dwell, non-adjacent GENERAL relocation, deferred LOW_DMA
// mem_safe_tick() retirement, and the centralized 0x480..0x4FF NV2A report-slot pool.
const memRuntimeDriver = `
#define H7_MEMORY_HOSTTEST 1
#define H7_MEMORY_HOSTTEST_CUSTOM 1
#include <stdio.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>
typedef uint32_t u32;
typedef int32_t  s32;
typedef uint16_t u16;
typedef uint8_t  u8;
#include "memory.h"

static mem_stats_t host_ga_stats;
const mem_stats_t *gpu_arena_stat_current(void) { return &host_ga_stats; }

static u8  host_vis_ready[MEM_REPORT_COUNT];
static u32 host_reloc_cnt, host_reloc_bytes;
static u32 mem_vis_ready(u16 slot) {
	if (slot < MEM_REPORT_BASE || slot >= MEM_REPORT_BASE + MEM_REPORT_COUNT) return 0u;
	return host_vis_ready[slot - MEM_REPORT_BASE];
}
static void mem_copy_reloc(u32 dst, u32 src, u32 bytes) {
	(void)dst; (void)src;
	host_reloc_cnt++;
	host_reloc_bytes += bytes;
}

#include "memory.c"

void mem_arena_sweep(void) { mem_swept = 1u; }

static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=%u want=%u\n", n, got, want); fails++; }
}

static mem_contract_t mk(u32 owner, u8 prof, u8 zone, u8 life, u32 mn, u32 tg, u32 mx, u32 step, u32 prio) {
	mem_contract_t c;
	memset(&c, 0, sizeof c);
	c.req.owner_id = owner;
	c.req.align = 64u;
	c.req.min_bytes = mn;
	c.req.target_bytes = tg;
	c.req.max_bytes = mx;
	c.req.flags = prio;
	c.req.lifetime = life;
	c.req.mem_class = zone == MEM_ZONE_LOW_DMA ? (u8)MEM_CLASS_GPU_CONTIG : (prof == MEM_PROFILE_ARENA ? (u8)MEM_CLASS_ARENA : (u8)MEM_CLASS_CPU);
	c.req.oom_policy = (u8)MEM_OOM_DEGRADE;
	c.step_bytes = step;
	c.profile = prof;
	c.zone = zone;
	return c;
}

int main(void) {
	mem_handle_t hfix, harena, hlo, hhi, hdma_lo, hdma_hi;
	mem_contract_t c;
	u16 slots[MEM_REPORT_COUNT];
	u32 i;

	/* Seed 1 GENERAL chunk (128 KiB) + 1 LOW_DMA chunk (64 KiB). */
	mem_swept = 1u;
	eq("add_gen", (u32)(mem_chunk_add(0x04000000u, 128u << 10, (u8)MEM_ZONE_GENERAL) >= 0), 1u);
	eq("add_low", (u32)(mem_chunk_add(0x02000000u,  64u << 10, (u8)MEM_ZONE_LOW_DMA) >= 0), 1u);

	/* 1. Report-slot pool bounds (0x480..0x4FF, 128 slots, fail-closed edges). */
	eq("rep_owner0", mem_report_alloc(0u), MEM_REPORT_NONE);
	eq("rep_free_flare", mem_report_free(0x000u), 0u);
	eq("rep_free_flare_hi", mem_report_free(0x3FFu), 0u);
	eq("rep_free_below", mem_report_free(0x47Fu), 0u);
	eq("rep_free_above", mem_report_free(0x500u), 0u);
	eq("rep_free_dev4cc", mem_report_free(0x1000u), 0u);
	for (i = 0; i < MEM_REPORT_COUNT; i++) {
		slots[i] = mem_report_alloc(1u);
		if (slots[i] < MEM_REPORT_BASE || slots[i] >= MEM_REPORT_BASE + MEM_REPORT_COUNT) {
			printf("FAIL rep_range[%u]=0x%x\n", i, slots[i]); fails++;
		}
	}
	eq("rep_used_full", mem_report_used_count(), MEM_REPORT_COUNT);
	eq("rep_exhaust", mem_report_alloc(1u), MEM_REPORT_NONE);
	eq("rep_free0", mem_report_free(slots[0]), 1u);
	eq("rep_double_free", mem_report_free(slots[0]), 0u);
	for (i = 1u; i < MEM_REPORT_COUNT; i++) eq("rep_free_i", mem_report_free(slots[i]), 1u);
	eq("rep_used_zero", mem_report_used_count(), 0u);

	/* 2. FIXED (255) & ARENA (200) priority immunity. */
	c = mk(1u, MEM_PROFILE_FIXED, MEM_ZONE_GENERAL, MEM_LIFE_PERM, 16u << 10, 16u << 10, 16u << 10, 0u, 10u);
	eq("acq_fix", mem_acquire(&c, &hfix), MEM_ST_GRANTED);
	eq("prio_fix", mem_get_priority(&hfix), MEM_PRIO_FIXED);
	eq("set_fix_fail", mem_set_priority(&hfix, 50u), 0u);

	c = mk(2u, MEM_PROFILE_ARENA, MEM_ZONE_GENERAL, MEM_LIFE_FRAME, 16u << 10, 16u << 10, 16u << 10, 0u, 10u);
	eq("acq_arena", mem_acquire(&c, &harena), MEM_ST_GRANTED);
	eq("prio_arena", mem_get_priority(&harena), MEM_PRIO_ARENA);
	eq("set_arena_fail", mem_set_priority(&harena, 50u), 0u);
	mem_frame_tick(); /* reclaims arena */

	/* 3. Fill remaining 112 KiB of GENERAL: hhi (32 KiB, max 80 KiB, prio 120->254) + hlo (80 KiB, min 16 KiB, prio 60). */
	c = mk(3u, MEM_PROFILE_STEPPED, MEM_ZONE_GENERAL, MEM_LIFE_MAP, 16u << 10, 32u << 10, 80u << 10, 16u << 10, 0u);
	eq("acq_hi", mem_acquire(&c, &hhi), MEM_ST_GRANTED);
	eq("prio_def", mem_get_priority(&hhi), MEM_PRIO_DEFAULT);
	c = mk(4u, MEM_PROFILE_STEPPED, MEM_ZONE_GENERAL, MEM_LIFE_MAP, 16u << 10, 80u << 10, 80u << 10, 16u << 10, 60u);
	eq("acq_lo", mem_acquire(&c, &hlo), MEM_ST_GRANTED);
	eq("prio_lo", mem_get_priority(&hlo), 60u);

	/* Equal/lower priority cannot steal. */
	eq("set_hi_60", mem_set_priority(&hhi, 60u), 1u);
	eq("grow_eq_refused", mem_resize(&hhi, 64u << 10), MEM_ST_REFUSED);
	eq("lo_pend_none", mem_pending_shrink(&hlo), 0u);

	/* Boost hhi to 255 -> clamped to 254; grow 32 -> 64 KiB (+32 KiB) steals 32 KiB from hlo (80 -> 48 KiB). */
	eq("set_hi_clamp", mem_set_priority(&hhi, 255u), 1u);
	eq("prio_hi_254", mem_get_priority(&hhi), MEM_PRIO_ELASTIC_MAX);
	eq("grow_steal_blk", mem_resize(&hhi, 64u << 10), MEM_ST_BLOCKED);
	eq("lo_pend_48k", mem_pending_shrink(&hlo), 48u << 10);

	/* Victim acks at safe point -> GENERAL shrinks to 48 KiB; hhi retries and relocates cleanly? No, 32K free is at tail, so wait: 32K free is at [96K..128K), hhi is [16K..48K), hlo is [48K..96K) -> still needs 64K contiguous or shrink hlo to 16K! */
	eq("lo_ack", mem_ack_shrink(&hlo, (u16)MEM_REPORT_NONE), MEM_ST_DEGRADED);
	eq("lo_sz_48k", hlo.granted_bytes, 48u << 10);
	eq("lo_pend_clr", mem_pending_shrink(&hlo), 0u);
	/* hlo is in 90-frame dwell now, and 32 KiB free is non-adjacent to hhi -> hhi cannot steal again yet! */
	eq("dwell_blocks_steal", mem_resize(&hhi, 64u << 10), MEM_ST_REFUSED);
	eq("lo_pend_dwell", mem_pending_shrink(&hlo), 0u);

	/* 4. After dwell expires, hhi steals another 32 KiB from hlo (48 -> 16 KiB) -> 64 KiB contiguous at [64K..128K), hhi relocates! */
	for (i = 0; i < MEM_STEAL_DWELL_FRAMES; i++) mem_frame_tick();
	eq("post_dwell_steal", mem_resize(&hhi, 64u << 10), MEM_ST_BLOCKED);
	eq("lo_pend_16k", mem_pending_shrink(&hlo), 16u << 10);
	eq("post_dwell_ack", mem_ack_shrink(&hlo, (u16)MEM_REPORT_NONE), MEM_ST_DEGRADED);
	eq("hi_grow_ok", mem_resize(&hhi, 64u << 10), MEM_ST_GRANTED);
	eq("hi_sz_64k", hhi.granted_bytes, 64u << 10);
	eq("reloc_copied", host_reloc_cnt, 1u);
	eq("reloc_bytes", host_reloc_bytes, 32u << 10);
	/* Now [16K..48K) is free right BEFORE hlo ([48K..64K)) -> hlo regrows 16 -> 48 KiB via preceding-span coalesce! */
	eq("lo_regrow_prev", mem_resize(&hlo, 48u << 10), MEM_ST_GRANTED);
	eq("lo_sz_48k_again", hlo.granted_bytes, 48u << 10);

	/* 5. Deferred LOW_DMA retirement via managed NV2A report slot & mem_safe_tick(). */
	c = mk(5u, MEM_PROFILE_STEPPED, MEM_ZONE_LOW_DMA, MEM_LIFE_MAP, 16u << 10, 16u << 10, 32u << 10, 16u << 10, 180u);
	eq("acq_dma_hi", mem_acquire(&c, &hdma_hi), MEM_ST_GRANTED);
	c = mk(6u, MEM_PROFILE_STEPPED, MEM_ZONE_LOW_DMA, MEM_LIFE_MAP, 16u << 10, 48u << 10, 48u << 10, 16u << 10, 70u);
	eq("acq_dma_lo", mem_acquire(&c, &hdma_lo), MEM_ST_GRANTED);
	eq("dma_steal_blk", mem_resize(&hdma_hi, 32u << 10), MEM_ST_BLOCKED);
	eq("dma_lo_pend", mem_pending_shrink(&hdma_lo), 32u << 10);

	{
		u16 rslot = mem_report_alloc(6u);
		u32 used_before = mem_stat_current()->used_bytes;
		eq("dma_rslot_valid", (u32)(rslot >= MEM_REPORT_BASE && rslot < MEM_REPORT_BASE + MEM_REPORT_COUNT), 1u);
		/* Invalid / unallocated report slot fails closed. */
		eq("dma_bad_slot", mem_ack_shrink(&hdma_lo, 0x100u), MEM_ST_REFUSED);
		eq("dma_ack_defer", mem_ack_shrink(&hdma_lo, rslot), MEM_ST_DEGRADED);
		eq("dma_lo_sz", hdma_lo.granted_bytes, 32u << 10);
		/* GPU not ready yet: tail stays held (used_bytes unchanged, report slot still allocated). */
		eq("safe_tick_wait", mem_safe_tick(), 0u);
		eq("dma_used_held", mem_stat_current()->used_bytes, used_before);
		eq("dma_rep_held", mem_report_used_count(), 1u);
		/* Release handle BEFORE GPU report lands: retirement still completes cleanly with 0 leaks. */
		mem_release(&hdma_lo);
		host_vis_ready[rslot - MEM_REPORT_BASE] = 1u;
		eq("safe_tick_retire", mem_safe_tick(), 1u);
		eq("dma_rep_freed", mem_report_used_count(), 0u);
		/* Now hdma_hi can grow in-place into the retired+freed LOW_DMA space! */
		eq("dma_hi_grow", mem_resize(&hdma_hi, 32u << 10), MEM_ST_GRANTED);
	}

	/* 6. Disk-backing policy (MEM_FLAG_BACK_Z_LRU): fail-closed on FIXED/ARENA; equal-prio Z_LRU-first tie-breaker. */
	{
		mem_handle_t hbad, hram, hdisk, hneed;
		c = mk(7u, MEM_PROFILE_FIXED, MEM_ZONE_GENERAL, MEM_LIFE_PERM, 16u << 10, 16u << 10, 16u << 10, 0u, MEM_FLAG_BACK_Z_LRU | 80u);
		eq("zlru_fixed_refused", mem_acquire(&c, &hbad), MEM_ST_REFUSED);
		c = mk(7u, MEM_PROFILE_ARENA, MEM_ZONE_GENERAL, MEM_LIFE_FRAME, 16u << 10, 16u << 10, 16u << 10, 0u, MEM_FLAG_BACK_Z_LRU | 80u);
		eq("zlru_arena_refused", mem_acquire(&c, &hbad), MEM_ST_REFUSED);
		mem_release(&hhi); mem_release(&hlo);
		/* Fill 112 KiB of GENERAL: hram (48 KiB, prio 80, NONE), hdisk (48 KiB, prio 80, Z_LRU), hneed (16 KiB, prio 160). */
		c = mk(8u, MEM_PROFILE_STEPPED, MEM_ZONE_GENERAL, MEM_LIFE_MAP, 16u << 10, 48u << 10, 48u << 10, 16u << 10, 80u);
		eq("acq_ram80", mem_acquire(&c, &hram), MEM_ST_GRANTED);
		eq("ram_not_disk", mem_is_disk_backed(&hram), 0u);
		c = mk(9u, MEM_PROFILE_STEPPED, MEM_ZONE_GENERAL, MEM_LIFE_MAP, 16u << 10, 48u << 10, 48u << 10, 16u << 10, MEM_FLAG_BACK_Z_LRU | 80u);
		eq("acq_disk80", mem_acquire(&c, &hdisk), MEM_ST_GRANTED);
		eq("disk_is_backed", mem_is_disk_backed(&hdisk), 1u);
		c = mk(10u, MEM_PROFILE_STEPPED, MEM_ZONE_GENERAL, MEM_LIFE_MAP, 16u << 10, 16u << 10, 32u << 10, 16u << 10, 160u);
		eq("acq_need160", mem_acquire(&c, &hneed), MEM_ST_GRANTED);
		/* Equal priority (80 vs 80): hdisk (Z_LRU) must be stolen BEFORE hram (unbacked)! */
		eq("tie_steal_blk", mem_resize(&hneed, 32u << 10), MEM_ST_BLOCKED);
		eq("tie_disk_shrunk", mem_pending_shrink(&hdisk), 32u << 10);
		eq("tie_ram_spared", mem_pending_shrink(&hram), 0u);
		mem_release(&hram); mem_release(&hdisk); mem_release(&hneed);
	}

	/* 7. Regression tests (#1206 Slice 5): CONTINUOUS OOM termination + multi-handle ARENA refcount. */
	{
		mem_handle_t hoom, ha1, ha2, ha3;
		u32 leaks_before = mem_frame_leaks;
		/* Request CONTINUOUS larger than LOW_DMA capacity with 4 KiB align: must return REFUSED immediately (no infinite loop). */
		c = mk(11u, MEM_PROFILE_CONTINUOUS, MEM_ZONE_LOW_DMA, MEM_LIFE_MAP, 128u << 10, 256u << 10, 512u << 10, 0u, 100u);
		c.req.align = 4096u;
		eq("cont_oom_refused", mem_acquire(&c, &hoom), MEM_ST_REFUSED);
		/* Acquire two sibling ARENA handles; releasing the first must NOT rewind frame_top over the second. */
		c = mk(12u, MEM_PROFILE_ARENA, MEM_ZONE_GENERAL, MEM_LIFE_FRAME, 16u << 10, 16u << 10, 16u << 10, 0u, 0u);
		eq("arena_ha1", mem_acquire(&c, &ha1), MEM_ST_GRANTED);
		eq("arena_ha2", mem_acquire(&c, &ha2), MEM_ST_GRANTED);
		mem_release(&ha1);
		eq("arena_ha3", mem_acquire(&c, &ha3), MEM_ST_GRANTED);
		eq("arena_no_overlap", (u32)(ha3.base_addr + ha3.granted_bytes <= ha2.base_addr), 1u);
		mem_release(&ha3);
		/* Leave ha2 unreleased across mem_frame_tick(): safety net must sweep it and count mem_frame_leaks == 1. */
		mem_frame_tick();
		eq("arena_leak_caught", mem_frame_leaks - leaks_before, 1u);
	}

	/* Clean release -> 0 bytes leaked. */
	mem_release(&hfix);
	mem_release(&hdma_hi);
	eq("zero_leak", mem_stat_current()->used_bytes, 0u);
	eq("zero_rep_leak", mem_report_used_count(), 0u);

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

func TestMemRuntimePriorityAndSlots(t *testing.T) {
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
	cpath := filepath.Join(dir, "mem_runtime_driver.c")
	if err := os.WriteFile(cpath, []byte(memRuntimeDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "mem_runtime_driver")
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

func runHostC(t *testing.T, driver string, extraFlags []string, extraSrc ...string) {
	t.Helper()
	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("no host C compiler (%s): %v", cc, err)
	}
	repo := filepath.Join("..", "..")
	incDir := filepath.Join(repo, "src")
	dir := t.TempDir()
	src := filepath.Join(dir, "driver.c")
	bin := filepath.Join(dir, "driver")
	if runtime.GOOS == "windows" {
		bin += ".exe"
	}
	if err := os.WriteFile(src, []byte(driver), 0o644); err != nil {
		t.Fatal(err)
	}
	args := []string{"-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", "-Wconversion", "-DH7_MEMORY_HOSTTEST"}
	args = append(args, extraFlags...)
	args = append(args, "-I", incDir, src)
	for _, s := range extraSrc {
		args = append(args, filepath.Join(repo, s))
	}
	args = append(args, "-o", bin)
	if out, err := exec.Command(cc, args...).CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	var out, errb bytes.Buffer
	cmd := exec.Command(bin)
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("driver failed: %v\nstdout:\n%s\nstderr:\n%s", err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "ok" {
		t.Errorf("output = %q, want %q", got, "ok")
	}
}

const memElasticLifecycleDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include "memory.h"
MEM_CONTRACT_STATIC_CHECK(MEM_PROFILE_FIXED, MEM_LIFE_MAP, 4096u, 4096u, 4096u, 0u, 0u);
MEM_CONTRACT_STATIC_CHECK(MEM_PROFILE_STEPPED, MEM_LIFE_MAP, 16384u, 16384u, 65536u, 16384u, MEM_FLAG_BACK_Z_LRU);
MEM_CONTRACT_STATIC_CHECK(MEM_PROFILE_ARENA, MEM_LIFE_FRAME, 16384u, 32768u, 65536u, 0u, 0u);
static int fails;
static void eq(const char *n, uint32_t g, uint32_t w) { if (g != w) { printf("FAIL %s %u!=%u\n", n, g, w); fails++; } }
static mem_contract_t mk_step(uint32_t own, uint8_t life, uint32_t flg) {
	mem_contract_t c; memset(&c, 0, sizeof c);
	c.req.owner_id = own; c.req.align = 4096u; c.req.min_bytes = 16384u; c.req.target_bytes = 16384u; c.req.max_bytes = 65536u;
	c.req.flags = flg; c.req.lifetime = life; c.req.mem_class = (uint8_t)MEM_CLASS_CPU; c.req.oom_policy = (uint8_t)MEM_OOM_SHED_ELASTIC;
	c.step_bytes = 16384u; c.profile = (uint8_t)MEM_PROFILE_STEPPED; c.zone = (uint8_t)MEM_ZONE_GENERAL; return c;
}
int main(void) {
	mem_contract_t cs = mk_step(0x31u, (uint8_t)MEM_LIFE_MAP, MEM_FLAG_BACK_Z_LRU), cf = cs;
	mem_contract_t cp = mk_step(0x32u, (uint8_t)MEM_LIFE_PERM, 0u), ca = mk_step(0x33u, (uint8_t)MEM_LIFE_FRAME, 0u);
	mem_handle_t hs = {0}, hf = {0}, hp = {0}, ha = {0}; mem_elastic_stat_t snap[4]; const mem_oom_fault_t *oom; uint32_t i, l0;
	cf.profile = (uint8_t)MEM_PROFILE_FIXED; cf.step_bytes = 0u; cf.req.max_bytes = cf.req.min_bytes; cf.req.flags = 0u;
	eq("acq_fix", mem_acquire(&cf, &hf), (uint32_t)MEM_ST_GRANTED);
	eq("bind_fix", mem_elastic_bind(&hf, 1u, 1u, 120u), 0u);
	eq("acq_step", mem_acquire(&cs, &hs), (uint32_t)MEM_ST_GRANTED);
	eq("bind_ok", mem_elastic_bind(&hs, 0x31u, 3u, 255u), 1u);
	eq("snap_n", mem_elastic_snapshot(snap, 4u), 1u);
	eq("prio_clamp", snap[0].base_prio, MEM_PRIO_ELASTIC_MAX);
	eq("ensure_grow", mem_ensure(&hs, 24000u), (uint32_t)MEM_ST_GRANTED);
	eq("grow_sz", hs.granted_bytes, 32768u);
	eq("ensure_oom", mem_ensure(&hs, 99999u), (uint32_t)MEM_ST_REFUSED);
	oom = mem_last_oom_fault(); eq("oom_need", oom->need_bytes, 99999u); eq("oom_cid", oom->client_id, 0x31u);
	{
		mem_client_desc_t ds; mem_handle_t hi = {0};
		memset(&ds, 0, sizeof ds);
		ds.contract = cs; ds.elem_bytes = 1u; ds.grow_quantum = 16384u;
		ds.client_id = 0x34u; ds.pf_stage = 3u; ds.base_prio = 255u;
		eq("ioc_bind", mem_bind_client(&hi, &ds), (uint32_t)MEM_ST_GRANTED);
		eq("ioc_grow", mem_need(&hi, 24000u) != 0 ? hi.granted_bytes : 0u, 32768u);
		for (i = 0u; i < MEM_STEAL_DWELL_FRAMES + 20u; i++) mem_frame_tick();
		eq("ioc_shrink_sz", hi.granted_bytes, 16384u);
		mem_release(&hi);
	}
	eq("unbind_ok", mem_elastic_unbind(&hs), 1u);
	eq("snap_0", mem_elastic_snapshot(snap, 4u), 0u);
	eq("acq_perm", mem_acquire(&cp, &hp), (uint32_t)MEM_ST_GRANTED);
	eq("map_end", mem_map_end(), 2u);
	mem_release(&hp);
	ca.profile = (uint8_t)MEM_PROFILE_ARENA; ca.req.mem_class = (uint8_t)MEM_CLASS_ARENA; ca.step_bytes = 0u;
	l0 = mem_frame_leak_count(); eq("acq_fr", mem_acquire(&ca, &ha), (uint32_t)MEM_ST_GRANTED);
	mem_frame_tick(); eq("leak_inc", mem_frame_leak_count() > l0 ? 1u : 0u, 1u);
	if (fails) return 1;
	puts("ok");
	return 0;
}
`

const govMemArbiterDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include "gov.h"
#include "memory.h"
uint32_t pf_mean[64];
uint32_t pf_med3[64];
static int fails;
static void eq(const char *n, uint32_t g, uint32_t w) { if (g != w) { printf("FAIL %s %u!=%u\n", n, g, w); fails++; } }
int main(void) {
	mem_contract_t c; memset(&c, 0, sizeof c); mem_handle_t h = {0}, hz = {0};
	uint32_t p1, pz;
	c.req.owner_id = 0x41u; c.req.align = 4096u; c.req.min_bytes = 16384u; c.req.target_bytes = 16384u; c.req.max_bytes = 65536u;
	c.req.lifetime = (uint8_t)MEM_LIFE_MAP; c.req.mem_class = (uint8_t)MEM_CLASS_CPU; c.req.oom_policy = (uint8_t)MEM_OOM_SHED_ELASTIC;
	c.step_bytes = 16384u; c.profile = (uint8_t)MEM_PROFILE_STEPPED; c.zone = (uint8_t)MEM_ZONE_GENERAL;
	eq("acq", mem_acquire(&c, &h), (uint32_t)MEM_ST_GRANTED);
	eq("bind", mem_elastic_bind(&h, 0x41u, 3u, 140u), 1u);
	eq("arb_upd", gov_mem_arbiter_tick(1u, 1u), 1u);
	p1 = mem_get_priority(&h);
	eq("arb_prio_drop", p1, 116u);
	/* Deadband: immediate second tick with same state makes 0 updates. */
	eq("arb_deadband", gov_mem_arbiter_tick(1u, 1u), 0u);
	/* High stage cost boosts priority above base. */
	pf_mean[3] = 200u; pf_med3[3] = 240u;
	eq("arb_boost_upd", gov_mem_arbiter_tick(1u, 0u), 1u);
	eq("arb_boost_gt", mem_get_priority(&h) > 140u ? 1u : 0u, 1u);
	/* Z_LRU client gets spill discount vs unbacked client under memory pressure. */
	c.req.owner_id = 0x42u; c.req.flags = MEM_FLAG_BACK_Z_LRU;
	eq("acq_z", mem_acquire(&c, &hz), (uint32_t)MEM_ST_GRANTED);
	eq("bind_z", mem_elastic_bind(&hz, 0x42u, 4u, 140u), 1u);
	pf_mean[3] = 0u; pf_med3[3] = 0u;
	eq("arb_z_upd", gov_mem_arbiter_tick(1u, 1u), 2u);
	p1 = mem_get_priority(&h); pz = mem_get_priority(&hz);
	eq("arb_z_lower", pz < p1 ? 1u : 0u, 1u);
	mem_release(&h); mem_release(&hz);
	if (fails) return 1;
	puts("ok");
	return 0;
}
`

func TestMemElasticLifecycle(t *testing.T) {
	runHostC(t, memElasticLifecycleDriver, nil, "src/memory.c")
}

func TestGovMemArbiter(t *testing.T) {
	runHostC(t, govMemArbiterDriver, []string{"-DH7_GOV_ARBITER_HOSTTEST"}, "src/memory.c", "src/gov.c")
}
