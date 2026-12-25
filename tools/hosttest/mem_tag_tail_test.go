package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"testing"
)

// #1293 Slice 1: host test for stock 22 MiB g_tag_cache_base middle gap reclamation
// (tag_data grows bottom-up from 0x803A6000; structure_bsps pack top-down from 0x819A6000).
const memTagTailDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#define H7_MEMORY_HOSTTEST 1
#include "memory.c"

static int fails;
static void check(const char *n, uint32_t cond) {
	if (!cond) { printf("FAIL %s\n", n); fails++; }
}

int main(void) {
	const uint32_t base = 0x803A6000u;
	const uint32_t cap  = 0x01600000u;
	const uint32_t end  = base + cap;
	mem_bsp_span_t bsps[2];
	mem_contract_t cp, cm;
	mem_handle_t hp, hm;
	uint32_t got, cap0, cap1;

	mem_arena_sweep();
	cap0 = mem_stat_current()->capacity_bytes;

	/* 1. Evacuate when inactive is a safe no-op */
	mem_tag_tail_evacuate();
	check("inactive_cap", mem_stat_current()->capacity_bytes == cap0);

	/* 2. ui.map: ~4.5 MiB tags, 1 small BSP at top -> ~16.5 MiB middle gap */
	bsps[0].addr = end - 0x00100000u; bsps[0].size = 0x00100000u;
	got = mem_tag_tail_register_ex(base, 0x00480000u, bsps, 1u);
	check("ui_gap_sz", got == (cap - 0x00580000u));
	cap1 = mem_stat_current()->capacity_bytes;
	check("cap_increased", cap1 == cap0 + got);

	/* 3. Multi-BSP level (exact a30 layout: tag_size=0xEA4660, bsp0=0x813BC800, bsp1=0x812CE800) */
	mem_tag_tail_evacuate();
	bsps[0].addr = 0x813BC800u; bsps[0].size = 0x005E9800u; /* smaller BSP */
	bsps[1].addr = 0x812CE800u; bsps[1].size = 0x006D7800u; /* larger BSP -> lower base */
	got = mem_tag_tail_register_ex(base, 0x00EA4660u, bsps, 2u);
	check("a30_exact_gap", got == (0x812CE000u - 0x8124B000u));

	/* 4. Multi-BSP reverse order (larger BSP first, smaller second -> tests both arms of a < hi) */
	mem_tag_tail_evacuate();
	bsps[0].addr = base + 0x00F00000u; bsps[0].size = 0x00700000u;
	bsps[1].addr = base + 0x01100000u; bsps[1].size = 0x00500000u;
	got = mem_tag_tail_register_ex(base, 0x00900000u, bsps, 2u);
	check("multi_bsp_gap", got == 0x00600000u);

	/* 5. MEM_LIFE_PERM and MEM_LIFE_MAP must NEVER land inside MEM_TAG_TAIL_CH (stale-pointer safety across map_load) */
	memset(&cp, 0, sizeof cp);
	cp.req.owner_id = 0xA001u; cp.req.align = 64u;
	cp.req.min_bytes = 0x00200000u; cp.req.target_bytes = 0x00200000u; cp.req.max_bytes = 0x00200000u; /* 2 MiB > 1 MiB host_pool */
	cp.req.lifetime = (uint8_t)MEM_LIFE_PERM; cp.req.mem_class = (uint8_t)MEM_CLASS_CPU; cp.req.oom_policy = (uint8_t)MEM_OOM_REFUSE;
	cp.profile = (uint8_t)MEM_PROFILE_FIXED; cp.zone = (uint8_t)MEM_ZONE_GENERAL;
	check("perm_blocked_from_tag_tail", mem_acquire(&cp, &hp) == (uint32_t)MEM_ST_REFUSED);
	cm = cp;
	cm.req.lifetime = (uint8_t)MEM_LIFE_MAP;
	check("map_blocked_from_tag_tail", mem_acquire(&cm, &hm) == (uint32_t)MEM_ST_REFUSED);

	/* 6. MEM_LIFE_FRAME CAN allocate 2 MiB from MEM_TAG_TAIL_CH; release + evacuate restores capacity */
	cm.req.lifetime = (uint8_t)MEM_LIFE_FRAME;
	check("frame_alloc_in_tag_tail", mem_acquire(&cm, &hm) == (uint32_t)MEM_ST_GRANTED);
	check("frame_addr_in_gap", hm.base_addr >= base + 0x00900000u && hm.base_addr + hm.granted_bytes <= base + 0x00F00000u);
	mem_release(&hm);
	mem_tag_tail_evacuate();
	check("evac_restores_cap", mem_stat_current()->capacity_bytes == cap0);
	check("evac_clears_used", mem_stat_current()->used_bytes == 0u);

	if (fails) return 1;
	printf("PASS mem_tag_tail\n");
	return 0;
}
`

func TestMemTagTailReclaim(t *testing.T) {
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not in PATH")
	}
	dir := t.TempDir()
	src := filepath.Join(dir, "driver.c")
	exe := filepath.Join(dir, "driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	if err := os.WriteFile(src, []byte(memTagTailDriver), 0644); err != nil {
		t.Fatal(err)
	}
	repoSrc := filepath.Join("..", "..", "src")
	cmd := exec.Command(gcc, "-O2", "-Wall", "-Wextra", "-Werror", "-I", repoSrc, src, "-o", exe)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	out, err := exec.Command(exe).CombinedOutput()
	if err != nil {
		t.Fatalf("driver failed: %v\n%s", err, out)
	}
}
