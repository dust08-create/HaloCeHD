package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func extractMarkedSlice(t *testing.T, rel, begin, end string) string {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join("..", "..", rel))
	if err != nil {
		t.Fatalf("read %s: %v", rel, err)
	}
	s := string(raw)
	i := strings.Index(s, begin)
	j := strings.Index(s, end)
	if i < 0 || j < 0 || j <= i {
		t.Fatalf("markers %q..%q not found in %s", begin, end, rel)
	}
	return s[i+len(begin) : j]
}

// TestFakeNeedShrinkRealMemory (#1378) compiles verbatim live-need formulas from
// src/occ_level.c and src/occ_scenery.c against real src/memory.c and proves:
//  1. Active load keeps/grows occ_rbc (up to 152 KiB) and dch_t (up to 52 KiB = 1024 * 52 B).
//  2. Idle frames (seen == 0 -> live_need == 0) trigger mem_frame_tick() idle decay
//     and shrink occ_rbc -> 92 KiB and dch_t -> 13 KiB (no fake granted_bytes trap).
//  3. Resumed active load grows both contracts back cleanly via mem_need() without grow_q overshoot.
func TestFakeNeedShrinkRealMemory(t *testing.T) {
	rbcSlice := extractMarkedSlice(t, "src/occ_level.c", "/* OCC_RBC_LIVE_NEED_BEGIN */", "/* OCC_RBC_LIVE_NEED_END */")
	dchSlice := extractMarkedSlice(t, "src/occ_scenery.c", "/* OCC_DCH_LIVE_NEED_BEGIN */", "/* OCC_DCH_LIVE_NEED_END */")

	driver := `
#define H7_MEMORY_HOSTTEST 1
#define H7_MEMORY_HOSTTEST_CUSTOM 1
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
static void *alloc32(size_t sz){ return VirtualAlloc((LPVOID)0x26000000u, sz, MEM_COMMIT|MEM_RESERVE, PAGE_READWRITE); }
#else
#include <sys/mman.h>
static void *alloc32(size_t sz){ void *p=mmap((void*)0x26000000u, sz, PROT_READ|PROT_WRITE, MAP_PRIVATE|MAP_ANONYMOUS, -1, 0); return p==MAP_FAILED?0:p; }
#endif
static uint32_t host_pool_va;
#define HOST_POOL_VA host_pool_va
#include "memory.h"
typedef uint32_t u32; typedef int32_t s32; typedef uint16_t u16; typedef uint8_t u8;
static mem_stats_t g_ga;
const mem_stats_t *gpu_arena_stat_current(void){ return &g_ga; }
static u32 mem_vis_ready(u16 s){ (void)s; return 1u; }
static void mem_copy_reloc(u32 d, u32 s, u32 n){ memmove((void*)(uintptr_t)d, (void*)(uintptr_t)s, n); }
#include "memory.c"
void mem_arena_sweep(void){ mem_swept=1u; (void)mem_chunk_add(host_pool_va, 1024u<<10, (u8)MEM_ZONE_GENERAL); }

struct rbox { u8 raw[60]; };
struct dch  { u8 raw[52]; };
enum { MEM_DOM_CPU_CACHE = 0 };
` + rbcSlice + "\n" + dchSlice + `

static u32 rbc_rebinds, dch_rebinds;
static void rbc_cb(void *b, uint32_t g, void *ctx){ (void)b; (void)g; (void)ctx; rbc_rebinds++; }
static void dch_cb(void *b, uint32_t g, void *ctx){ (void)b; (void)g; (void)ctx; dch_rebinds++; }

static int fails;
static void chk(const char *n, int ok, u32 got, u32 want){
    if (!ok) { printf("FAIL %s got=%u want=%u\n", n, got, want); fails++; }
}

int main(void){
    void *base = alloc32(1024u << 10);
    if (!base) { printf("alloc32 failed\n"); return 2; }
    host_pool_va = (u32)(uintptr_t)base;

    mem_handle_t h_rbc = {0}, h_dch = {0};
    static const mem_client_desc_t d_rbc = {
        .contract = {
            .req = { 0xC105u, 64u, 92u << 10, 152u << 10, 152u << 10, 0u, (u8)MEM_LIFE_MAP, (u8)MEM_CLASS_CPU, (u8)MEM_OOM_DEGRADE, 0 },
            .step_bytes = 0u, .profile = (u8)MEM_PROFILE_CONTINUOUS, .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0
        },
        .fixed_hdr_bytes = 0u, .elem_bytes = 1u, .grow_quantum = 16u << 10, .disk_max_bytes = 0u,
        .on_rebind = rbc_cb, .ctx = 0, .client_id = 0xC105u,
        .pf_stage = 1u, .domain = MEM_DOM_CPU_CACHE, .parent_feat = (u8)MM_FEAT_CULLER, .reserved = { 0, 0, 0 }
    };
    static const mem_client_desc_t d_dch = {
        .contract = {
            .req = { 0xC109u, 64u, 13u << 10, 26u << 10, 52u << 10, 0u, (u8)MEM_LIFE_MAP, (u8)MEM_CLASS_CPU, (u8)MEM_OOM_DEGRADE, 0 },
            .step_bytes = 0u, .profile = (u8)MEM_PROFILE_CONTINUOUS, .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0
        },
        .fixed_hdr_bytes = 0u, .elem_bytes = 1u, .grow_quantum = 16u << 10, .disk_max_bytes = 0u,
        .on_rebind = dch_cb, .ctx = 0, .client_id = 0xC109u,
        .pf_stage = 1u, .domain = MEM_DOM_CPU_CACHE, .parent_feat = (u8)MM_FEAT_CULLER, .reserved = { 0, 0, 0 }
    };

    chk("bind_rbc", mem_bind_client(&h_rbc, &d_rbc) <= (u32)MEM_ST_DEGRADED, h_rbc.granted_bytes, 152u << 10);
    chk("bind_dch", mem_bind_client(&h_dch, &d_dch) <= (u32)MEM_ST_DEGRADED, h_dch.granted_bytes, 26u << 10);

    /* Heavy firefight demand grows dch_t to max (52 KiB = 1024 * 52 B) and keeps occ_rbc at 152 KiB */
    (void)mem_need(&h_rbc, occ_rbc_live_need(1000u));
    (void)mem_need(&h_dch, occ_dch_live_need(512u));
    chk("rbc_peak_152k", h_rbc.granted_bytes == (152u << 10), h_rbc.granted_bytes, 152u << 10);
    chk("dch_peak_52k",  h_dch.granted_bytes == (52u << 10),  h_dch.granted_bytes, 52u << 10);

    /* 1. Normal idle (no pressure): dch_t decays from peak 52 KiB back toward target 26 KiB (+1 KiB gran = 27 KiB). */
    for (u32 f = 0; f < 60u; f++) {
        (void)mem_need(&h_rbc, occ_rbc_live_need(0u));
        (void)mem_need(&h_dch, occ_dch_live_need(0u));
        mem_frame_tick();
    }
    chk("dch_idle_to_target", h_dch.granted_bytes <= (27u << 10), h_dch.granted_bytes, 27u << 10);

    /* 2. Memory pressure + idle (seen == 0): BOTH occ_rbc (152->92 KiB) and dch_t (27->13 KiB) shrink to min_bytes! */
    mem_press_latch = 4u;
    (void)mem_need(&h_rbc, occ_rbc_live_need(0u));
    (void)mem_need(&h_dch, occ_dch_live_need(0u));
    mem_frame_tick();
    chk("rbc_press_shrunk_92k", h_rbc.granted_bytes == (92u << 10), h_rbc.granted_bytes, 92u << 10);
    chk("dch_press_shrunk_13k", h_dch.granted_bytes == (13u << 10), h_dch.granted_bytes, 13u << 10);

    /* 3. Resumed active combat load grows both back cleanly (and grow_q rounding never overshoots max_b!). */
    mem_press_latch = 0u;
    (void)mem_need(&h_rbc, occ_rbc_live_need(1000u));
    (void)mem_need(&h_dch, occ_dch_live_need(512u));
    chk("rbc_regrow_152k", h_rbc.granted_bytes == (152u << 10), h_rbc.granted_bytes, 152u << 10);
    chk("dch_regrow_52k",  h_dch.granted_bytes == (52u << 10),  h_dch.granted_bytes, 52u << 10);

    /* 3b. #1380 floor-crush: under pressure a busy frame still demands 0 B -> dch_t is driven to its 13 KiB floor and stays there. */
    mem_press_latch = 4u;
    chk("dch_need_zero_under_pressure", occ_dch_live_need(512u) == 0u, occ_dch_live_need(512u), 0u);
    for (u32 f = 0; f < 3u; f++) {
        mem_press_latch = 4u;
        (void)mem_need(&h_dch, occ_dch_live_need(512u));
        mem_frame_tick();
    }
    chk("dch_crush_13k", h_dch.granted_bytes == (13u << 10), h_dch.granted_bytes, 13u << 10);
    mem_press_latch = 0u;
    (void)mem_need(&h_dch, occ_dch_live_need(512u));
    (void)mem_need(&h_rbc, occ_rbc_live_need(1000u));

    /* 4. Negative control: passing fake granted_bytes under pressure traps rbc at 152 KiB (proving the bug). */
    mem_press_latch = 4u;
    (void)mem_need(&h_rbc, h_rbc.granted_bytes);
    mem_frame_tick();
    chk("fake_need_traps_152k", h_rbc.granted_bytes == (152u << 10), h_rbc.granted_bytes, 152u << 10);

    mem_release(&h_rbc);
    mem_release(&h_dch);
    return fails ? 1 : 0;
}
`
	dir := t.TempDir()
	src := filepath.Join(dir, "driver.c")
	bin := filepath.Join(dir, "driver.exe")
	if err := os.WriteFile(src, []byte(driver), 0644); err != nil {
		t.Fatal(err)
	}
	inc := filepath.Join("..", "..", "src")
	cmd := exec.Command("gcc", "-O2", "-Wall", "-Wextra", "-I"+inc, src, "-o", bin)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(bin).CombinedOutput(); err != nil {
		t.Fatalf("run failed: %v\n%s", err, out)
	}
}
