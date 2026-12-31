package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

const seamWaveB2Prefix = `
#define H7_MEMORY_HOSTTEST 1
#define H7_MEMORY_HOSTTEST_CUSTOM 1
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
#else
#include <sys/mman.h>
#endif
#include "memory.h"

#ifndef H7_TYPES_DEFINED
typedef uint32_t u32;
typedef int32_t  s32;
typedef uint16_t u16;
typedef uint8_t  u8;
#define H7_TYPES_DEFINED 1
#endif

#define SE_NI static
#define PQ_SEAM 5u

static uint8_t *host_pool_ptr;
static u32      host_pool_va;
#define HOST_POOL_GEN_SZ (4u << 20)
#define HOST_POOL_LOW_SZ (2u << 20)
#define HOST_POOL_TOT_SZ (HOST_POOL_GEN_SZ + HOST_POOL_LOW_SZ)
static mem_stats_t host_ga_stats;
const mem_stats_t *gpu_arena_stat_current(void) { return &host_ga_stats; }
static u32 mem_vis_ready(u16 slot) { (void)slot; return 1u; }
static void mem_copy_reloc(u32 dst, u32 src, u32 bytes)
{
    if (dst < host_pool_va || src < host_pool_va) return;
    if ((dst - host_pool_va) + bytes > HOST_POOL_TOT_SZ) return;
    if ((src - host_pool_va) + bytes > HOST_POOL_TOT_SZ) return;
    memmove((void *)(uintptr_t)dst, (const void *)(uintptr_t)src, bytes);
}

#include "memory.c"

void mem_arena_sweep(void)
{
    mem_swept = 1u;
    (void)mem_chunk_add(host_pool_va, HOST_POOL_GEN_SZ, (u8)MEM_ZONE_GENERAL);
    (void)mem_chunk_add(host_pool_va + HOST_POOL_GEN_SZ, HOST_POOL_LOW_SZ, (u8)MEM_ZONE_LOW_DMA);
}

static int alloc_low_pool(void)
{
#ifdef _WIN32
    uintptr_t cand;
    for (cand = 0x20000000u; cand < 0x70000000u; cand += 0x01000000u) {
        void *p = VirtualAlloc((LPVOID)cand, HOST_POOL_TOT_SZ, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE);
        if (p && (uintptr_t)p < 0x80000000u) {
            host_pool_ptr = (uint8_t *)p;
            host_pool_va = (u32)(uintptr_t)p;
            return 1;
        }
        if (p) VirtualFree(p, 0, MEM_RELEASE);
    }
    return 0;
#else
    void *p = mmap((void *)0x20000000u, HOST_POOL_TOT_SZ, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (p == MAP_FAILED || (uintptr_t)p >= 0x80000000u) return 0;
    host_pool_ptr = (uint8_t *)p;
    host_pool_va = (u32)(uintptr_t)p;
    return 1;
#endif
}
`

const seamWaveB2Main = `
static int fails;
static void chk(const char *name, u32 cond)
{
    if (!cond) { printf("FAIL %s\n", name); fails++; }
}
static void eq(const char *name, u32 got, u32 want)
{
    if (got != want) { printf("FAIL %s got=%u want=%u\n", name, got, want); fails++; }
}

int main(void)
{
    u32 a, b, c, g1, g2, scr, u0;
    struct mem_slot *sl;
    if (!alloc_low_pool()) { printf("FAIL alloc_low_pool\n"); return 2; }

    /* 1. GEAA OFF / boot = 0 B committed across CPU, GPU WC, and scratch */
    eq("boot_cpu_zero", seam_mm_bytes[0], 0u);
    eq("boot_gpu_zero", seam_mm_bytes[1], 0u);
    eq("boot_mem_zero", mem_stat_current()->used_bytes, 0u);

    /* 2. CPU Z_LRU multi-block alloc, page alignment, real memory write, best-fit reuse & coalescing */
    a = se_mm_alloc(48u << 10, 4u);
    b = se_mm_alloc(64u << 10, 4u);
    chk("cpu_a_nonnull", a != 0u && (a & 0xFFFu) == 0u);
    chk("cpu_b_nonnull", b != 0u && (b & 0xFFFu) == 0u);
    chk("cpu_ext_disk_backed", mem_is_disk_backed(&se_mm_exts[0].h) == 1u);
    eq("cpu_packed_one_ext", seam_mm_bytes[0], 256u << 10);
    memset((void *)(uintptr_t)a, 0xA5, 48u << 10);
    memset((void *)(uintptr_t)b, 0x5A, 64u << 10);

    /* Free a, reallocate 32K -> reuses a's slot without acquiring a second extent */
    se_mm_free(a);
    c = se_mm_alloc(32u << 10, 4u);
    eq("cpu_best_fit_reuse", c, a);
    eq("cpu_still_one_ext", seam_mm_bytes[0], 256u << 10);

    /* 3. GPU LOW_DMA WC alloc (prot 0x404) lands in LOW_DMA zone (< host_pool_va + GEN + LOW, >= GEN) */
    g1 = se_mm_alloc(32u << 10, 0x404u);
    g2 = se_mm_alloc(48u << 10, 0x404u);
    chk("gpu_g1_low_dma", g1 >= host_pool_va + HOST_POOL_GEN_SZ && (g1 & 0xFFFu) == 0u);
    chk("gpu_g2_low_dma", g2 >= host_pool_va + HOST_POOL_GEN_SZ && (g2 & 0xFFFu) == 0u);
    eq("gpu_packed_one_ext", seam_mm_bytes[1], 128u << 10);

    /* 4. Pending shrink on CPU extent with free tail -> real mem_ack_shrink() deflates bytes */
    se_mm_free(b);
    sl = mem_slot_find(se_mm_exts[0].h.id);
    chk("cpu_slot_found", sl != 0);
    if (sl) {
        eq("cpu_continuous", sl->profile, (u32)MEM_PROFILE_CONTINUOUS);
        eq("cpu_step_zero", sl->step_b, 0u);
        if (!(sl->flags & MEM_FL_SHRINK)) mem_shrink_pend++;
        sl->flags |= MEM_FL_SHRINK;
        sl->want_size = 32u << 10;
    }
    eq("poll_shrink_hit", se_mm_poll_extents(), 1u);
    eq("cpu_shrunk_to_32k", seam_mm_bytes[0], 32u << 10);
    eq("cpu_handle_shrunk", se_mm_exts[0].h.granted_bytes, 32u << 10);

    /* 4b. #1380 zero-veto: pending shrink on pinned extent (tail block in use) signals unacked (bit 1 -> 3) so seam_frame_begin() forcibly sheds to 0 B floor (no mem_settle_shrink). */
    if (sl) {
        if (!(sl->flags & MEM_FL_SHRINK)) mem_shrink_pend++;
        sl->flags |= MEM_FL_SHRINK;
        sl->want_size = 0u;
    }
    eq("poll_pinned_unacked", se_mm_poll_extents(), 3u);
    chk("poll_pinned_not_vetoed", mem_pending_shrink(&se_mm_exts[0].h) != 0u);

    /* 5. Transient bake scratch grows continuously (4KB-page elastic) via mem_ensure() and returns to 0 B on release */
    u0 = mem_stat_current()->used_bytes;
    eq("scr_continuous", k_seam_scr_c.profile, (u32)MEM_PROFILE_CONTINUOUS);
    eq("scr_step_zero", k_seam_scr_c.step_bytes, 0u);
    scr = se_scratch_acquire(50000u);
    chk("scr_64k_ok", scr != 0u && se_mm_scr_h.granted_bytes == (64u << 10));
    scr = se_scratch_acquire(300000u);
    chk("scr_cont_ok", scr != 0u && se_mm_scr_h.granted_bytes >= 300000u &&
        se_mm_scr_h.granted_bytes <= (320u << 10) && (se_mm_scr_h.granted_bytes & 0xFFFu) == 0u);
    memset((void *)(uintptr_t)scr, 0x3C, 300000u);
    se_scratch_release();
    eq("scr_released_zero", se_mm_scr_h.id, 0u);
    eq("scr_returned_ram", mem_stat_current()->used_bytes, u0);

    /* 6. Freeing all live blocks immediately releases extents -> 0 B across both zones */
    se_mm_free(c);
    se_mm_free(g1);
    se_mm_free(g2);
    eq("all_freed_cpu_zero", seam_mm_bytes[0], 0u);
    eq("all_freed_gpu_zero", seam_mm_bytes[1], 0u);
    eq("all_freed_mem_zero", mem_stat_current()->used_bytes, 0u);

    if (fails) { printf("FAILS=%d\n", fails); return 1; }
    printf("SEAM_WAVE_B2_REAL_OK\n");
    return 0;
}
`

func TestSeamWaveB2RealContractsAndShrink(t *testing.T) {
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not on PATH")
	}
	root := filepath.Join("..", "..")
	srcDir := filepath.Join(root, "src")

	// 1. Verify all 4 seam*.c files retired from mem_exceptions.tsv and zero raw allocators remain.
	excB, err := os.ReadFile(filepath.Join(root, "tools", "h7", "data", "mem_exceptions.tsv"))
	if err != nil {
		t.Fatal(err)
	}
	for _, fn := range []string{"src/seam.c", "src/seam_model.c", "src/seam_model_cache.c", "src/seam_skin.c"} {
		if strings.Contains(string(excB), fn) {
			t.Fatalf("%s must be removed from mem_exceptions.tsv", fn)
		}
		raw, err := os.ReadFile(filepath.Join(root, filepath.FromSlash(fn)))
		if err != nil {
			t.Fatal(err)
		}
		for _, ban := range []string{"se_kalloc", "GS_KFREE", "gsurf_perm_alloc", "kx_export(181)"} {
			if strings.Contains(string(raw), ban) {
				t.Fatalf("%s must not contain retired allocator/64MB-split symbol %q", fn, ban)
			}
		}
	}

	// 2. Verify all 3 Optimality Ladder contracts exist in mem_contracts.tsv.
	ctB, err := os.ReadFile(filepath.Join(root, "tools", "h7", "data", "mem_contracts.tsv"))
	if err != nil {
		t.Fatal(err)
	}
	for _, cid := range []string{"seam_cpu\tsrc/seam.c\tCONTINUOUS\t0\t256\t6144\tZ_LRU\t6144",
		"seam_gpu_wc\tsrc/seam.c\tCONTINUOUS\t0\t128\t2048\tNONE\t0",
		"seam_build_scratch\tsrc/seam.c\tCONTINUOUS\t0\t64\t2048\tNONE\t0"} {
		if !strings.Contains(string(ctB), cid) {
			t.Fatalf("mem_contracts.tsv missing Wave B2 contract prefix %q", cid)
		}
	}

	// 3. Extract verbatim SEAM_MM_SLICE from src/seam.c and compile against real src/memory.c.
	seamRaw, err := os.ReadFile(filepath.Join(srcDir, "seam.c"))
	if err != nil {
		t.Fatal(err)
	}
	s := string(seamRaw)
	i0 := strings.Index(s, "/* SEAM_MM_SLICE_BEGIN */")
	i1 := strings.Index(s, "/* SEAM_MM_SLICE_END */")
	if i0 < 0 || i1 < 0 || i1 <= i0 {
		t.Fatalf("SEAM_MM_SLICE markers missing in src/seam.c")
	}
	slice := s[i0:i1]

	tmp := t.TempDir()
	cPath := filepath.Join(tmp, "seam_b2_driver.c")
	driver := seamWaveB2Prefix + "\n" + slice + "\n" + seamWaveB2Main
	if err := os.WriteFile(cPath, []byte(driver), 0o644); err != nil {
		t.Fatal(err)
	}
	bin := filepath.Join(tmp, "seam_b2_driver")
	if runtime.GOOS == "windows" {
		bin += ".exe"
	}
	if out, err := exec.Command(gcc, "-O2", "-Wall", "-Wextra", "-Wno-unused-function", "-I", srcDir, cPath, "-o", bin).CombinedOutput(); err != nil {
		t.Fatalf("gcc build failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(bin).CombinedOutput(); err != nil || !strings.Contains(string(out), "SEAM_WAVE_B2_REAL_OK") {
		t.Fatalf("driver failed: %v\n%s", err, out)
	}
}
