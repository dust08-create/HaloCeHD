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

// #1380 Wave B1 production hosttest: compiles the real src/memory.c together with
// the real tick_tables lifecycle (tick_tables_rebind / tick_tables_release /
// tick_tables_ensure) extracted from src/tick.c and verifies:
//   1. 0 B allocated in main menu (STK_MAP_TYPE == 2), returning 0 without binding.
//   2. Gameplay lazy bind allocates 108 KiB (44 KiB nmx_t + 64 KiB tkd_st) via mem_bind_client.
//   3. Pressure shrink degrades cleanly 108 KiB -> 44 KiB (keeps lossless nmx_t, drops tkd_st).
//   4. Returning to ui.map (STK_MAP_TYPE == 2) or calling mem_map_end() releases to 0 B.
const tickTablesDriver = `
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

typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int32_t  s32;

static u16 host_map_type = 2u;
#define STK_MAP_TYPE ((uintptr_t)&host_map_type)
#define PQ_TICK 4u

enum { GOV_DOM_CPU_CACHE = 0, GOV_DOM_GPU_RT = 1, GOV_DOM_DMA_STREAM = 2, GOV_DOM_IO_LRU = 3 };
static void gov_cache_register(void *h, u32 owner_id, u8 domain, u8 base_prio, u32 min_b, u32 max_b, u32 step_b, u8 pf_cost_q)
{ (void)h; (void)owner_id; (void)domain; (void)base_prio; (void)min_b; (void)max_b; (void)step_b; (void)pf_cost_q; }
static u32 pf_us[64];
static u32 rt_tsc(void) { return 1000u; }

static u32 host_pool_va;
#define HOST_POOL_VA host_pool_va
#include "memory.h"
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

#define NMX_N 2048u
struct nmx_e { u32 h, f1, f2, ck; };
struct tkd_s { u32 h, rh; float p[3]; u32 gt, gh; u8 n, gc, pad[2]; };
static struct nmx_e *nmx_t;
static u32 *nmx_fck;
static u8  *nmx_nn;
#define TICK_NMX_BYTES   (((NMX_N * (sizeof(struct nmx_e) + 4u + 1u)) + 0xFFFu) & ~0xFFFu)
#define TICK_TKD_BYTES   (NMX_N * sizeof(struct tkd_s))
#define TICK_TOTAL_BYTES (TICK_NMX_BYTES + TICK_TKD_BYTES)

/* TICK_TABLES_PROD_SLICE */

static int fails;
static void check(const char *name, int cond)
{
    if (!cond) { printf("FAIL %s\n", name); fails++; }
}

int main(void)
{
    void *pool = host_alloc_low32(2048u << 10);
    if (!pool) { printf("FAIL host_alloc_low32\n"); return 1; }
    host_pool_va = (u32)(uintptr_t)pool;
    mem_arena_sweep();

    /* 1. Main menu (map_type == 2): 0 B allocated */
    host_map_type = 2u;
    check("menu_nmx_zero", tick_tables_ensure(0u) == 0);
    check("menu_tkd_zero", tick_tables_ensure(1u) == 0);
    check("menu_no_handle", tick_h_tbl.id == 0u && nmx_t == 0 && tkd_st == 0);

    /* 2. Gameplay (map_type == 0): lazy bind allocates 108 KiB (nmx_t + tkd_st) */
    host_map_type = 0u;
    check("game_bind_nmx", tick_tables_ensure(0u) == 1);
    check("game_both_live", tick_h_tbl.id != 0u && nmx_t != 0 && tkd_st != 0);
    check("game_tkd_alloc", tkd_alloc() == 1);
    check("game_granted_108k", tick_h_tbl.granted_bytes == TICK_TOTAL_BYTES);

    /* 3. OOM pressure shrink: 108 KiB -> 44 KiB keeps lossless nmx_t, drops lossy tkd_st */
    {
        struct mem_slot *sl = mem_slot_find(tick_h_tbl.id);
        check("slot_found", sl != 0);
        if (sl) {
            sl->flags |= MEM_FL_SHRINK;
            sl->want_size = TICK_NMX_BYTES;
        }
        check("shrink_keeps_nmx", tick_tables_ensure(0u) == 1);
        check("shrink_drops_tkd", nmx_t != 0 && tkd_st == 0);
    }

    /* 4. Re-grow back to 108 KiB when tkd_alloc() asks and pressure clears */
    check("regrow_tkd", tkd_alloc() == 1);
    check("regrow_both_live", nmx_t != 0 && tkd_st != 0);

    /* 5. mem_map_end() auto-releases MEM_LIFE_MAP client to 0 B */
    check("map_end_swept", mem_map_end() >= 1u);
    check("map_end_zero", tick_h_tbl.id == 0u && nmx_t == 0 && tkd_st == 0);

    /* 6. Re-acquire in gameplay, then return to ui.map (map_type == 2) -> explicit release to 0 B */
    check("game_rebind", tick_tables_ensure(1u) == 1 && tick_h_tbl.id != 0u);
    host_map_type = 2u;
    check("menu_return_releases", tick_tables_ensure(0u) == 0);
    check("menu_return_zero", tick_h_tbl.id == 0u && nmx_t == 0 && tkd_st == 0);

    if (fails) return 1;
    puts("ok");
    return 0;
}
`

func TestTickTablesLifecycleAndShrink(t *testing.T) {
	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("no host C compiler (%s): %v", cc, err)
	}

	repo, err := filepath.Abs(filepath.Join("..", ".."))
	if err != nil {
		t.Fatal(err)
	}
	srcDir := filepath.Join(repo, "src")

	tickRaw, err := os.ReadFile(filepath.Join(srcDir, "tick.c"))
	if err != nil {
		t.Fatal(err)
	}
	const startMark = "static struct tkd_s *tkd_st;"
	const endMark = "static inline u32 tkd_tick"
	src := string(tickRaw)
	i0 := strings.Index(src, startMark)
	i1 := strings.Index(src, endMark)
	if i0 < 0 || i1 <= i0 {
		t.Fatalf("could not extract tick_tables lifecycle from src/tick.c (i0=%d i1=%d)", i0, i1)
	}
	driverSrc := strings.Replace(tickTablesDriver, "/* TICK_TABLES_PROD_SLICE */", src[i0:i1], 1)

	dir := t.TempDir()
	cpath := filepath.Join(dir, "tick_tables_driver.c")
	if err := os.WriteFile(cpath, []byte(driverSrc), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "tick_tables_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	args := []string{"-Os", "-std=c11", "-Wall", "-Wextra", "-Wno-unused-function", "-Wno-unused-variable", "-I", srcDir, cpath, "-o", exe}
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
