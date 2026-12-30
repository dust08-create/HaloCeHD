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

// #1380 Wave D production hosttest: compiles the real src/memory.h (with default
// #pragma GCC poison active!) + real src/memory.c together with the real occ_rng
// (src/occ_cull.c) and occ_fxs (src/occ_objects.c) client code extracted verbatim,
// verifying real demand-driven grow/shrink, relocation preservation, lazy bind,
// hybrid snapshot invalidation, and 0 B release on mem_map_end().
const waveDDriverHeader = `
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

#define PQ_CULL 3u
#define OCC_HYB 1
#define FX_N 384

enum { MEM_DOM_CPU_CACHE = 0, MEM_DOM_GPU_RT = 1, MEM_DOM_DMA_STREAM = 2, MEM_DOM_IO_LRU = 3 };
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

static u32 host_hy_n, host_hy_ok, host_hy_inval_calls;
static void hyb_snap_invalidate(u32 cap)
{
    host_hy_inval_calls++;
    if (host_hy_n > cap || !cap) { host_hy_ok = 0; host_hy_n = 0; }
}

static float (*occ_fxs)[4];
static u32 occ_fxs_cap;
static mem_handle_t occ_h_fxs;
static u16 fxs_stamp[FX_N];
static void occ_fx_stamps_wrap(void) { u32 i; for (i = 0; i < FX_N; i++) fxs_stamp[i] = 0; }
`

const waveDDriverMain = `
static int fail(const char *msg) { fprintf(stderr, "FAIL: %s\n", msg); return 1; }

int main(void)
{
    void *pool = host_alloc_low32(1536u << 10);
    u32 i, grown_rng_b, shrunk_rng_b, grown_fxs_b, shrunk_fxs_b;
    if (!pool) return fail("host_alloc_low32");
    host_pool_va = (u32)(uintptr_t)pool;
    mem_arena_sweep();

    /* 1. Boot / pre-gameplay: 0 B resident for both occ_rng and occ_fxs. */
    if (rng || occ_rng_cap || occ_h_rng.id) return fail("occ_rng non-zero before init");
    if (occ_fxs || occ_fxs_cap || occ_h_fxs.id) return fail("occ_fxs non-zero before lazy bind");
    if (mem_stat_current()->used_bytes != 0u) return fail("used_bytes != 0 at boot");

    /* 2. Gameplay bind: occ_rng binds at 8 KiB target; occ_fxs still 0 B. */
    occ_cull_mem_init();
    {
        u32 init_cap = (8u << 10) / (u32)sizeof(struct range);
        u32 grow_n   = (24u << 10) / (u32)sizeof(struct range);
        u32 keep_n   = init_cap > 2u ? init_cap - 2u : 1u;
        if (!rng || !occ_h_rng.id || occ_h_rng.granted_bytes != (8u << 10) || occ_rng_cap != init_cap)
            return fail("occ_rng initial 8 KiB bind failed");
        if (occ_h_fxs.id != 0u) return fail("occ_fxs should remain 0 B until transparent submit");

        /* 3. Populate ranges + grow via real demand mem_need() up to ~24 KiB; verify preservation. */
        for (i = 0u; i < keep_n; i++) { rng[i].ntri = 1000u + i; rng[i].stride = 32u; }
        nrng = keep_n;
        (void)mem_need(&occ_h_rng, grow_n);
        grown_rng_b = occ_h_rng.granted_bytes;
        if (!rng || occ_rng_cap < grow_n || grown_rng_b > (28u << 10))
            return fail("occ_rng failed to grow to target ranges within 28 KiB cap");
        for (i = 0u; i < keep_n; i++) {
            if (rng[i].ntri != 1000u + i || rng[i].stride != 32u)
                return fail("occ_rng data lost across mem_need relocation");
        }

        /* 4. Drop real demand to 20 ranges + tick decay -> occ_rng shrinks and invalidates stale hy_n. */
        host_hy_n = grow_n - 10u; host_hy_ok = 1u;
        occ_rng_last_peak = 20u;
        nrng = 20u;
        for (i = 0u; i < 48u; i++) {
            occ_cull_mem_init();
            mem_frame_tick();
        }
        shrunk_rng_b = occ_h_rng.granted_bytes;
        if (shrunk_rng_b >= grown_rng_b || shrunk_rng_b < (4u << 10))
            return fail("occ_rng failed to shrink on low live demand");
        if (host_hy_ok != 0u || host_hy_n != 0u)
            return fail("hyb_snap_invalidate did not clear stale hy_n on shrink");
    }

    /* 5. Lazy bind occ_fxs on first transparent submit, grow to 350 entries preserving data, then shrink. */
    occ_fxs_ensure(16u);
    if (!occ_fxs || !occ_h_fxs.id || occ_h_fxs.granted_bytes != (4u << 10) || occ_fxs_cap != 256u)
        return fail("occ_fxs lazy 4 KiB bind failed");
    for (i = 0u; i < 16u; i++) {
        occ_fxs[i][0] = (float)i; occ_fxs[i][3] = 2.5f;
        fxs_stamp[i] = 7u;
    }
    occ_fxs_ensure(350u);
    grown_fxs_b = occ_h_fxs.granted_bytes;
    if (!occ_fxs || occ_fxs_cap < 350u || grown_fxs_b > (6u << 10))
        return fail("occ_fxs failed to grow to >=350 entries within 6 KiB cap");
    for (i = 0u; i < 16u; i++) {
        if (occ_fxs[i][0] != (float)i || occ_fxs[i][3] != 2.5f)
            return fail("occ_fxs data lost across mem_need grow");
    }
    fxs_stamp[340] = 7u;
    for (i = 0u; i < 48u; i++) {
        occ_fxs_ensure(8u);
        mem_frame_tick();
    }
    shrunk_fxs_b = occ_h_fxs.granted_bytes;
    if (shrunk_fxs_b >= grown_fxs_b || shrunk_fxs_b < (2u << 10))
        return fail("occ_fxs failed to shrink on low live demand");
    if (fxs_stamp[340] != 0u)
        return fail("occ_fxs_rebind did not zero truncated tail fxs_stamp");

    /* 6. mem_map_end() auto-releases both MEM_LIFE_MAP contracts back to 0 B. */
    (void)mem_map_end();
    if (rng || occ_rng_cap || occ_h_rng.id) return fail("occ_rng not released by mem_map_end");
    if (occ_fxs || occ_fxs_cap || occ_h_fxs.id) return fail("occ_fxs not released by mem_map_end");
    if (mem_stat_current()->used_bytes != 0u) return fail("used_bytes != 0 after mem_map_end");

    printf("OK occ_rng=%u->%u occ_fxs=%u->%u\n", grown_rng_b, shrunk_rng_b, grown_fxs_b, shrunk_fxs_b);
    return 0;
}
`

func extractBetween(t *testing.T, path, startMark, endMark string) string {
	t.Helper()
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("read %s: %v", path, err)
	}
	s := string(raw)
	i := strings.Index(s, startMark)
	if i < 0 {
		t.Fatalf("%s missing start marker %q", path, startMark)
	}
	j := strings.Index(s[i:], endMark)
	if j < 0 {
		t.Fatalf("%s missing end marker %q", path, endMark)
	}
	return s[i : i+j]
}

func TestWaveDOccRngAndFxsRealContracts(t *testing.T) {
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not in PATH")
	}
	root, err := filepath.Abs(filepath.Join("..", ".."))
	if err != nil {
		t.Fatal(err)
	}
	occRngBlock := extractBetween(t, filepath.Join(root, "src", "occ_cull.c"),
		"#define MAXR 1024", "OCC_HOT_BEGIN")
	occFxsBlock := extractBetween(t, filepath.Join(root, "src", "occ_objects.c"),
		"MEM_CLIENT_CHECK(MEM_PROFILE_CONTINUOUS, MEM_LIFE_MAP, 2u << 10", "static void occ_pcache_rebind")

	tmp := t.TempDir()
	cPath := filepath.Join(tmp, "wave_d_driver.c")
	bin := filepath.Join(tmp, "wave_d_driver")
	if runtime.GOOS == "windows" {
		bin += ".exe"
	}
	src := waveDDriverHeader + "\n/* extracted from src/occ_cull.c */\n" + occRngBlock +
		"\n/* extracted from src/occ_objects.c */\n" + occFxsBlock + "\n" + waveDDriverMain
	if err := os.WriteFile(cPath, []byte(src), 0644); err != nil {
		t.Fatalf("write driver: %v", err)
	}
	var out bytes.Buffer
	cmd := exec.Command(gcc, "-O2", "-std=c11", "-Wall", "-Wextra", "-Werror",
		"-Wno-unused-function", "-Wno-unused-variable",
		"-I"+filepath.Join(root, "src"), cPath, "-o", bin)
	cmd.Stdout, cmd.Stderr = &out, &out
	if err := cmd.Run(); err != nil {
		t.Fatalf("gcc build failed: %v\n%s", err, out.String())
	}
	out.Reset()
	run := exec.Command(bin)
	run.Stdout, run.Stderr = &out, &out
	if err := run.Run(); err != nil {
		t.Fatalf("driver failed: %v\n%s", err, out.String())
	}
	if !strings.Contains(out.String(), "OK occ_rng=") {
		t.Fatalf("unexpected output: %s", out.String())
	}
}

func TestWaveDZeroExceptionsAndPoisonEnforced(t *testing.T) {
	root, err := filepath.Abs(filepath.Join("..", ".."))
	if err != nil {
		t.Fatal(err)
	}

	// 1. mem_exceptions.tsv must have 0 data rows.
	exRaw, err := os.ReadFile(filepath.Join(root, "tools", "h7", "data", "mem_exceptions.tsv"))
	if err != nil {
		t.Fatalf("read mem_exceptions.tsv: %v", err)
	}
	for _, line := range strings.Split(string(exRaw), "\n") {
		tr := strings.TrimSpace(line)
		if tr != "" && !strings.HasPrefix(tr, "#") {
			t.Fatalf("mem_exceptions.tsv must have 0 grandfathered rows, found: %q", tr)
		}
	}

	// 2. Verify retired legacy sites stay gone.
	occSrc, _ := os.ReadFile(filepath.Join(root, "src", "occ.c"))
	if strings.Contains(string(occSrc), "EXALLOC_OCC") {
		t.Fatalf("src/occ.c still contains dead EXALLOC_OCC")
	}
	cullSrc, _ := os.ReadFile(filepath.Join(root, "src", "occ_cull.c"))
	if strings.Contains(string(cullSrc), "rng[MAXR]") {
		t.Fatalf("src/occ_cull.c still declares static rng[MAXR] BSS")
	}
	objSrc, _ := os.ReadFile(filepath.Join(root, "src", "occ_objects.c"))
	if strings.Contains(string(objSrc), "fxs[FX_N]") {
		t.Fatalf("src/occ_objects.c still declares static fxs[FX_N] BSS")
	}
	if strings.Contains(string(objSrc), "occ_pc_bytes") || !strings.Contains(string(objSrc), "mem_miss(&occ_h_pcache)") {
		t.Fatalf("src/occ_objects.c must pass live occ_pc_live demand and record mem_miss(&occ_h_pcache)")
	}

	// 3. Negative compile-fail proof that #pragma GCC poison fires by default on non-allocator TUs.
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not in PATH")
	}
	tmp := t.TempDir()
	cases := []struct {
		name string
		code string
	}{
		{"malloc", "#include \"memory.h\"\nvoid *f(void) { return malloc(16); }\n"},
		{"ExAllocatePoolWithTag", "#include \"memory.h\"\nvoid *f(void) { return ExAllocatePoolWithTag(16, 0); }\n"},
		{"MmAllocateContiguousMemoryEx", "#include \"memory.h\"\nvoid *f(void) { return MmAllocateContiguousMemoryEx(4096, 0, 0x3FFFFFF, 4096, 4); }\n"},
	}
	for _, tc := range cases {
		p := filepath.Join(tmp, tc.name+".c")
		obj := filepath.Join(tmp, tc.name+".o")
		if err := os.WriteFile(p, []byte(tc.code), 0644); err != nil {
			t.Fatalf("write %s: %v", tc.name, err)
		}
		var out bytes.Buffer
		cmd := exec.Command(gcc, "-c", "-std=c11", "-I"+filepath.Join(root, "src"), p, "-o", obj)
		cmd.Stdout, cmd.Stderr = &out, &out
		if err := cmd.Run(); err == nil {
			t.Fatalf("expected #pragma GCC poison to reject %s, but compile succeeded", tc.name)
		}
		if !strings.Contains(out.String(), "poisoned") {
			t.Fatalf("expected poison diagnostic for %s, got:\n%s", tc.name, out.String())
		}
	}
}
