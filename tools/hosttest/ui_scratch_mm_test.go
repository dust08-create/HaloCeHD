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

// #1380 Wave A production hosttest: compiles the REAL src/memory.c together with
// the REAL production lifecycle slice (k_ui_scratch_c, ui_scratch_release,
// ui_scratch_acquire, ui_inject, ui_boot) extracted verbatim from src/ui_inject.c.
// Verifies:
//  1. ui_boot() leaves used_bytes == 0 and g_ui_scratch == 0.
//  2. ui.map load (cnt == UI_TAGS) transitions used_bytes 0 -> 256 KiB and sets g_ui_scratch != 0.
//  3. Cached ui.map re-entry (cnt == UI_TAGS + K_TOTAL) survives mem_map_end() and restores STK_TAG_ARRAY.
//  4. Gameplay map load (cnt != UI_TAGS && cnt != UI_TAGS + K_TOTAL) transitions used_bytes 256 KiB -> 0
//     and zeroes g_ui_scratch, mod_newtags, g_sv_status_buf, g_sv_help_refs, g_sv_ui.
//  5. R4 pressure path: setting MEM_FL_SHRINK on g_ui_scratch_h causes real ui_scratch_acquire() to
//     honor mem_pending_shrink() / mem_ensure() (re-acquiring when room exists, failing closed to 0 B on OOM).
//  6. Error paths (template mismatch or failed ui_build) release back to 0 B (zero retention).
const uiScratchDriver = `
#define H7_MEMORY_HOSTTEST 1
#define H7_MEMORY_HOSTTEST_CUSTOM 1
#include <stdio.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
#else
#include <sys/mman.h>
#endif

static void *host_alloc_low32(size_t sz)
{
#ifdef _WIN32
    uintptr_t addr;
    for (addr = 0x20000000u; addr < 0x70000000u; addr += 0x01000000u) {
        void *p = VirtualAlloc((LPVOID)addr, sz, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
        if (p && ((uintptr_t)p + sz) < 0x100000000ULL) return p;
        if (p) VirtualFree(p, 0, MEM_RELEASE);
    }
    return 0;
#else
    void *p = mmap((void *)0x20000000u, sz, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    return (p == MAP_FAILED) ? 0 : p;
#endif
}

static uint32_t host_pool_va;
#define HOST_POOL_VA host_pool_va
#include "memory.h"
typedef uint32_t u32; typedef int32_t s32; typedef uint16_t u16; typedef uint8_t u8;
static mem_stats_t host_ga_stats;
const mem_stats_t *gpu_arena_stat_current(void) { return &host_ga_stats; }
static u32 mem_vis_ready(u16 slot) { (void)slot; return 1u; }
static void mem_copy_reloc(u32 dst, u32 src, u32 bytes) { memmove((void *)(uintptr_t)dst, (void *)(uintptr_t)src, bytes); }
#include "memory.c"

void mem_arena_sweep(void)
{
    mem_swept = 1u;
    (void)mem_chunk_add(host_pool_va, 1024u << 10, (u8)MEM_ZONE_GENERAL);
    (void)mem_chunk_add(host_pool_va + (1024u << 10), 512u << 10, (u8)MEM_ZONE_LOW_DMA);
}

#define UI_TAGS            983u
#define K_TOTAL            195u
#define UI_SCRATCH         0x40000u
#define MEM_OWN_UI_SCRATCH 0x4101u

static u32 g_ui_scratch, g_ui_bump, g_ui_inject_status;
static u32 mod_newtags;
static u16 *g_sv_status_buf;
static u32 g_sv_help_refs;
static void *g_sv_ui;
static u32 g_tmpl_data[17];
static u32 ud_wait, ud_loaded_calls;
static void ud_loaded(void) { ud_loaded_calls++; ud_wait = 0u; }

/* Simulated low-32-bit stock tag header + tag array inside host_pool_va tail */
static u32 sim_hdr_va, sim_arr_va, sim_tag_hdr_slot_va, sim_tag_arr_slot_va;
#define STK_TAG_HEADER sim_tag_hdr_slot_va
#define STK_TAG_ARRAY  sim_tag_arr_slot_va
#define W32(p, o) (*(u32 *)(uintptr_t)((u32)(p) + (u32)(o)))

struct tmpl_chk { u32 index; const char *name; };
static const struct tmpl_chk mod_tmpl_check[] = {
    { 0u, "ui\\shell\\main" },
    { 0xFFFFFFFFu, 0 },
};

static u32 sim_build_ok = 1u;
static u32 sim_build_calls = 0u;
static u32 ui_wp_off(u32 *fl) { *fl = 0u; return 0u; }
static void ui_wp_on(u32 c, u32 fl) { (void)c; (void)fl; }
static void ui_build(u32 orig)
{
    (void)orig;
    sim_build_calls++;
    if (!sim_build_ok) {
        g_ui_inject_status = 5u;
        return;
    }
    mod_newtags = g_ui_scratch + 0x1000u;
    g_sv_status_buf = (u16 *)(uintptr_t)(g_ui_scratch + 0x2000u);
    g_sv_help_refs = g_ui_scratch + 0x2100u;
    g_sv_ui = (void *)(uintptr_t)(g_ui_scratch + 0x2200u);
    W32(STK_TAG_ARRAY, 0) = mod_newtags;
    W32(sim_hdr_va, 0x0C) = UI_TAGS + K_TOTAL;
    g_ui_inject_status = 1u;
}

/* UI_INJECT_PROD_SLICE */

static int fails;
static void eq(const char *n, u32 got, u32 want)
{
    if (got != want) { printf("FAIL %s got=%u want=%u\n", n, got, want); fails++; }
}

int main(void)
{
    void *base = host_alloc_low32(2048u << 10);
    u32 sim_str_va, cycle;
    if (!base) { printf("FAIL host_alloc_low32\n"); return 1; }
    host_pool_va = (u32)(uintptr_t)base;

    /* Put simulated tag header / slots in the upper 512 KB (outside the 1536 KB arena chunks). */
    sim_hdr_va          = host_pool_va + (1536u << 10);
    sim_arr_va          = sim_hdr_va + 0x100u;
    sim_tag_hdr_slot_va = sim_hdr_va + 0x400u;
    sim_tag_arr_slot_va = sim_hdr_va + 0x404u;
    sim_str_va          = sim_hdr_va + 0x500u;
    strcpy((char *)(uintptr_t)sim_str_va, "ui\\shell\\main");
    W32(sim_tag_hdr_slot_va, 0) = sim_hdr_va;
    W32(sim_tag_arr_slot_va, 0) = sim_arr_va;
    W32(sim_arr_va, 0x10) = sim_str_va;
    W32(sim_arr_va, 0x14) = 0x12345678u;

    /* 1. Boot floor: real ui_boot() leaves 0 B resident */
    ui_boot();
    eq("boot_used_zero", mem_stat_current()->used_bytes, 0u);
    eq("boot_scratch_zero", g_ui_scratch, 0u);
    eq("contract_min_zero", k_ui_scratch_c.req.min_bytes, 0u);
    eq("contract_continuous", k_ui_scratch_c.profile, (u32)MEM_PROFILE_CONTINUOUS);
    eq("contract_step_zero", k_ui_scratch_c.step_bytes, 0u);

    /* 2. Menu <-> gameplay cycles exercising REAL ui_inject() + ui_scratch_acquire() + ui_scratch_release() */
    for (cycle = 0u; cycle < 3u; cycle++) {
        W32(sim_hdr_va, 0x0C) = UI_TAGS;
        W32(sim_tag_arr_slot_va, 0) = sim_arr_va;
        ui_inject();
        eq("ui_status_ok", g_ui_inject_status, 1u);
        eq("ui_used_256k", mem_stat_current()->used_bytes, UI_SCRATCH);
        if (g_ui_scratch == 0u) { printf("FAIL ui_scratch_null\n"); fails++; }

        /* Cached ui.map re-entry (cnt == UI_TAGS + K_TOTAL) survives mem_map_end() and restores STK_TAG_ARRAY */
        (void)mem_map_end();
        eq("ui_survives_map_end", mem_stat_current()->used_bytes, UI_SCRATCH);
        W32(sim_tag_arr_slot_va, 0) = sim_arr_va;
        ui_inject();
        eq("ui_cached_status6", g_ui_inject_status, 6u);
        eq("ui_cached_restores_tags", W32(sim_tag_arr_slot_va, 0), mod_newtags);

        /* Gameplay map load (cnt != UI_TAGS && cnt != UI_TAGS + K_TOTAL) drops to 0 B and zeroes all pointers */
        W32(sim_hdr_va, 0x0C) = 1542u;
        ud_wait = 1u;
        ui_inject();
        eq("game_used_zero", mem_stat_current()->used_bytes, 0u);
        eq("game_scratch_zero", g_ui_scratch, 0u);
        eq("game_newtags_zero", mod_newtags, 0u);
        eq("game_sv_status_zero", (u32)(uintptr_t)g_sv_status_buf, 0u);
        eq("game_sv_refs_zero", g_sv_help_refs, 0u);
        eq("game_sv_ui_zero", (u32)(uintptr_t)g_sv_ui, 0u);
        eq("game_handle_zero", g_ui_scratch_h.id, 0u);
    }

    /* 3. R4 pressure path: real ui_scratch_acquire() honors mem_pending_shrink() and fails closed under OOM */
    {
        struct mem_slot *sl;
        W32(sim_hdr_va, 0x0C) = UI_TAGS;
        W32(sim_tag_arr_slot_va, 0) = sim_arr_va;
        ui_inject();
        eq("r4_live_256k", mem_stat_current()->used_bytes, UI_SCRATCH);
        sl = mem_slot_find(g_ui_scratch_h.id);
        if (!sl) { printf("FAIL r4_slot_null\n"); fails++; }
        else {
            sl->flags |= MEM_FL_SHRINK;
            /* Re-acquiring under pending shrink releases and re-acquires cleanly when room exists */
            if (ui_scratch_acquire() == 0u) { printf("FAIL r4_reacquire\n"); fails++; }
            eq("r4_reacquired_256k", mem_stat_current()->used_bytes, UI_SCRATCH);
            /* Now exhaust the remaining 768 KiB of the 1024 KiB GENERAL chunk so re-acquire hits REAL OOM */
            {
                mem_contract_t fc;
                mem_handle_t fh[3];
                u32 fi;
                memset(&fc, 0, sizeof fc);
                fc.req.owner_id = 0x4999u; fc.req.align = 0x1000u;
                fc.req.min_bytes = UI_SCRATCH; fc.req.target_bytes = UI_SCRATCH; fc.req.max_bytes = UI_SCRATCH;
                fc.req.flags = 200u; fc.req.lifetime = (uint8_t)MEM_LIFE_PERM;
                fc.req.mem_class = (uint8_t)MEM_CLASS_CPU; fc.req.oom_policy = (uint8_t)MEM_OOM_REFUSE;
                fc.profile = (uint8_t)MEM_PROFILE_FIXED; fc.zone = (uint8_t)MEM_ZONE_GENERAL;
                for (fi = 0u; fi < 3u; fi++) { memset(&fh[fi], 0, sizeof fh[fi]); eq("r4_fill", mem_acquire(&fc, &fh[fi]), (u32)MEM_ST_GRANTED); }
                /* Also take the last 256 KiB slot right after shrink releases g_ui_scratch_h -> test real OOM when 1024 KiB full */
                sl = mem_slot_find(g_ui_scratch_h.id);
                if (sl) sl->flags |= MEM_FL_SHRINK;
                /* First release g_ui_scratch_h via gameplay transition, take all 4x256KB = 1024KB, then ui_scratch_acquire fails closed */
                W32(sim_hdr_va, 0x0C) = 1542u;
                ui_inject();
                {
                    mem_handle_t fh4;
                    memset(&fh4, 0, sizeof fh4);
                    eq("r4_fill4", mem_acquire(&fc, &fh4), (u32)MEM_ST_GRANTED);
                    eq("r4_oom_returns_0", ui_scratch_acquire(), 0u);
                    eq("r4_oom_scratch_zero", g_ui_scratch, 0u);
                    mem_release(&fh4);
                }
                for (fi = 0u; fi < 3u; fi++) mem_release(&fh[fi]);
                eq("r4_cleanup_zero", mem_stat_current()->used_bytes, 0u);
            }
        }
    }

    /* 4. NIT-1 error paths: failed ui_build() and template mismatch release back to 0 B */
    {
        sim_build_ok = 0u;
        W32(sim_hdr_va, 0x0C) = UI_TAGS;
        W32(sim_tag_arr_slot_va, 0) = sim_arr_va;
        ui_inject();
        eq("err_build_status5", g_ui_inject_status, 5u);
        eq("err_build_used_zero", mem_stat_current()->used_bytes, 0u);
        eq("err_build_scratch_zero", g_ui_scratch, 0u);
        sim_build_ok = 1u;

        strcpy((char *)(uintptr_t)sim_str_va, "wrong\\tag\\name");
        W32(sim_hdr_va, 0x0C) = UI_TAGS;
        W32(sim_tag_arr_slot_va, 0) = sim_arr_va;
        ui_inject();
        eq("err_tmpl_status4", g_ui_inject_status, 4u);
        eq("err_tmpl_used_zero", mem_stat_current()->used_bytes, 0u);
        eq("err_tmpl_scratch_zero", g_ui_scratch, 0u);
    }

    if (fails) { printf("TOTAL FAILS=%d\n", fails); return 1; }
    printf("UI_SCRATCH_MM_OK\n");
    return 0;
}
`

func TestUiScratchLifecycleZeroGameplayAndContract(t *testing.T) {
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not on PATH")
	}
	root := filepath.Join("..", "..")
	srcDir := filepath.Join(root, "src")

	uiSrcB, err := os.ReadFile(filepath.Join(srcDir, "ui_inject.c"))
	if err != nil {
		t.Fatalf("read src/ui_inject.c: %v", err)
	}
	uiSrc := string(uiSrcB)
	if strings.Contains(uiSrc, "MEM_KALLOC") || strings.Contains(uiSrc, "MmAllocateContiguousMemory") {
		t.Fatalf("src/ui_inject.c must not use raw MEM_KALLOC/MmAllocateContiguousMemory")
	}

	const startMark = "static mem_handle_t g_ui_scratch_h;"
	const endMark = "#pragma GCC pop_options"
	i0 := strings.Index(uiSrc, startMark)
	i1 := strings.LastIndex(uiSrc, endMark)
	if i0 < 0 || i1 <= i0 {
		t.Fatalf("could not extract production lifecycle slice from src/ui_inject.c (i0=%d i1=%d)", i0, i1)
	}
	driverSrc := strings.Replace(uiScratchDriver, "/* UI_INJECT_PROD_SLICE */", uiSrc[i0:i1], 1)

	excB, err := os.ReadFile(filepath.Join(root, "tools", "h7", "data", "mem_exceptions.tsv"))
	if err != nil {
		t.Fatalf("read mem_exceptions.tsv: %v", err)
	}
	if strings.Contains(string(excB), "src/ui_inject.c") {
		t.Fatalf("src/ui_inject.c must be removed from mem_exceptions.tsv")
	}
	conB, err := os.ReadFile(filepath.Join(root, "tools", "h7", "data", "mem_contracts.tsv"))
	if err != nil {
		t.Fatalf("read mem_contracts.tsv: %v", err)
	}
	if !strings.Contains(string(conB), "ui_scratch\tsrc/ui_inject.c\tCONTINUOUS\t0\t256\t256\tNONE\t0") {
		t.Fatalf("mem_contracts.tsv missing CONTINUOUS 0->256KB ui_scratch contract row")
	}

	tmp := t.TempDir()
	cPath := filepath.Join(tmp, "ui_scratch_driver.c")
	exePath := filepath.Join(tmp, "ui_scratch_driver")
	if runtime.GOOS == "windows" {
		exePath += ".exe"
	}
	if err := os.WriteFile(cPath, []byte(driverSrc), 0o644); err != nil {
		t.Fatalf("write driver: %v", err)
	}
	cmd := exec.Command(gcc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Wno-unused-function", "-Wno-unused-variable", "-I", srcDir, "-o", exePath, cPath)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("compile ui_scratch_driver: %v\n%s", err, string(out))
	}
	var out, errb bytes.Buffer
	run := exec.Command(exePath)
	run.Stdout, run.Stderr = &out, &errb
	if err := run.Run(); err != nil {
		t.Fatalf("run ui_scratch_driver: %v\nstdout:\n%s\nstderr:\n%s", err, out.String(), errb.String())
	}
	if !strings.Contains(out.String(), "UI_SCRATCH_MM_OK") {
		t.Fatalf("unexpected output: %s", out.String())
	}
}
