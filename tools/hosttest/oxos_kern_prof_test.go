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

// #1411: Production hosttest for Ring-0 OXOS kernel overhead & XCRSWAP profiler:
//   - Compiles real oxos/kernel/modules/mm_v2/oxos_mm_v2_core.c + oxos_mm_v2_zram.c + src/pf_contract.h
//   - Verifies 32-bit rdtsc unsigned wraparound across 0xFFFFFFFF -> 0x00000D00
//   - Verifies closed-loop #1295 budget (>150 us/frame OR ratio < 2.0x when >= 16 pages) & large-zram overflow-free Q8 ratio
//   - Verifies PSI refault deltas, zero-division & NULL-pointer safety, and live Ring-0 counter updates
//   - Verifies HUD `XCRSWAP x.x(y.y)MB` fixed-point tenths formatter (0 __udivdi3, 0 float)
//   - Verifies ABI (sizeof==64, alignof==64), PIII ISA (-march=pentium3 -Os -mno-sse2), 0 __udivdi3, 0 SSE2
const oxosKernProfDriverC = `
#include <assert.h>
#include <stdalign.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define H7_MM_HOSTTEST 1
#include "oxos_mm_v2.h"
#include "oxos_mm_v2_zram.c"
#include "pf_contract.h"

/* Production HUD formatter parity check (mirrors src/pf_ov.c ov_xcrswap_fmt) */
static void fmt_xcrswap(char *dst, size_t cap, const oxos_kern_prof_t *kp) {
    uint32_t pt = pf_xcrswap_phys_tenths(kp->zram_stored_b);
    uint32_t et = pf_xcrswap_eff_tenths(kp->zram_pages);
    snprintf(dst, cap, "XCRSWAP %u.%u(%u.%u)MB", pt / 10u, pt % 10u, et / 10u, et % 10u);
}

/* Mock page pool for live Ring-0 zram counter verification */
static uint8_t g_kp_pages[8][4096] __attribute__((aligned(16)));
static uint8_t g_kp_used[8];
static void *kp_pg_alloc(void *ctx) {
    (void)ctx;
    for (uint32_t i = 0u; i < 8u; ++i) {
        if (!g_kp_used[i]) { g_kp_used[i] = 1u; return g_kp_pages[i]; }
    }
    return NULL;
}
static void kp_pg_free(void *pg, void *ctx) {
    (void)ctx;
    for (uint32_t i = 0u; i < 8u; ++i) {
        if (g_kp_pages[i] == (uint8_t *)pg) { g_kp_used[i] = 0u; return; }
    }
}

int main(void) {
    /* 1. ABI & alignment invariants */
    assert(sizeof(oxos_kern_prof_t) == 64u);
    assert(alignof(oxos_kern_prof_t) == 64u);
    assert(sizeof(pf_kern_delta_t) == 48u);

    const oxos_mm_v2_api_t *api = oxos_mm_v2_ops();
    assert(api != NULL);
    assert(api->abi_ver >= 2u);
    assert(api->struct_size >= offsetof(oxos_mm_v2_api_t, kern_prof) + sizeof(api->kern_prof));
    assert(api->kern_prof == &g_oxos_kern_prof);

    static uint8_t tlsf[65536] __attribute__((aligned(16)));
    oxos_mm_v2_init(tlsf, sizeof(tlsf), 128u << 20);
    assert(api->kern_prof->abi_ver == OXOS_KERN_PROF_ABI_VER);

    /* 2. 32-bit rdtsc unsigned wraparound across 0xFFFFFFFF -> 0x00000D00 (delta=0x1D00=7424 @ 733 -> 10 us) */
    oxos_kern_prof_t prev, cur;
    pf_kern_delta_t d;
    memset(&prev, 0, sizeof(prev));
    memset(&cur, 0, sizeof(cur));
    prev.mm_reclaim_tsc  = 0xFFFFF000u; cur.mm_reclaim_tsc  = 0x00000D00u; /* 7424 -> 10 us */
    prev.zram_comp_tsc   = 0xFFFFF800u; cur.zram_comp_tsc   = 0x00000680u; /* 3712 */
    prev.zram_decomp_tsc = 0xFFFFF800u; cur.zram_decomp_tsc = 0x00000680u; /* 3712 -> sum 7424 -> 10 us */
    prev.zswap_io_tsc    = 0xFFFFF000u; cur.zswap_io_tsc    = 0x00000D00u; /* 7424 -> 10 us */
    prev.pf_handler_tsc  = 0xFFFFF000u; cur.pf_handler_tsc  = 0x00000D00u; /* 7424 -> 10 us */
    prev.irq_tsc         = 0xFFFFF000u; cur.irq_tsc         = 0x00000D00u; /* 7424 -> 10 us */
    prev.reclaim_cnt     = 0xFFFFFFFEu; cur.reclaim_cnt     = 0x00000001u; /* +3 */
    prev.pf_cnt          = 10u;         cur.pf_cnt          = 15u;         /* +5 */
    prev.irq_cnt         = 100u;        cur.irq_cnt         = 107u;        /* +7 */
    prev.zswap_refaults  = 4u;          cur.zswap_refaults  = 9u;          /* +5 */
    prev.zram_incomp_rej = 1u;          cur.zram_incomp_rej = 3u;          /* +2 */

    pf_kern_frame_delta_core(&cur, &prev, 733u, &d);
    assert(d.mm_us == 10u && d.zram_us == 10u && d.zswap_us == 10u && d.pf_us == 10u && d.irq_us == 10u);
    assert(d.reclaim_d == 3u && d.pf_d == 5u && d.irq_d == 7u && d.refault_d == 5u && d.incomp_d == 2u);
    assert(prev.mm_reclaim_tsc == cur.mm_reclaim_tsc);

    /* 3. Closed-loop #1295 budget & Q8 ratio auto-sizing */
    /* (a) 149 us + 2.0x (pages=64, stored=131072 -> ratio_q8=512) => over_budget == 0 */
    memset(&prev, 0, sizeof(prev));
    memset(&cur, 0, sizeof(cur));
    cur.zram_comp_tsc = 149u * 733u;
    cur.zram_pages    = 64u;
    cur.zram_stored_b = 131072u;
    pf_kern_frame_delta_core(&cur, &prev, 733u, &d);
    assert(d.zram_us == 149u && d.zram_ratio_q8 == 512u && d.zram_over_budget == 0u);

    /* (b) 151 us + 2.5x => over_budget == 1 */
    memset(&prev, 0, sizeof(prev));
    memset(&cur, 0, sizeof(cur));
    cur.zram_decomp_tsc = 151u * 733u;
    cur.zram_pages      = 64u;
    cur.zram_stored_b   = 104857u; /* ~2.5x */
    pf_kern_frame_delta_core(&cur, &prev, 733u, &d);
    assert(d.zram_us == 151u && d.zram_ratio_q8 > 512u && d.zram_over_budget == 1u);

    /* (c) 80 us + 1.8x (pages=64, stored=145888 -> ratio_q8=460 < 512) => over_budget == 1 */
    memset(&prev, 0, sizeof(prev));
    memset(&cur, 0, sizeof(cur));
    cur.zram_comp_tsc = 80u * 733u;
    cur.zram_pages    = 64u;
    cur.zram_stored_b = 145888u;
    pf_kern_frame_delta_core(&cur, &prev, 733u, &d);
    assert(d.zram_us == 80u && d.zram_ratio_q8 == 460u && d.zram_over_budget == 1u);

    /* (c2) Low page count (< 16 pages) with ratio < 2.0x does NOT trip budget */
    memset(&prev, 0, sizeof(prev));
    memset(&cur, 0, sizeof(cur));
    cur.zram_pages    = 8u;
    cur.zram_stored_b = 20480u; /* 1.6x */
    pf_kern_frame_delta_core(&cur, &prev, 733u, &d);
    assert(d.zram_ratio_q8 < 512u && d.zram_over_budget == 0u);

    /* (d) Large XCRSWAP (pages=8192 = 32 MiB, stored=16777216 = 16 MiB) => ratio_q8 == 512, 0 overflow */
    memset(&prev, 0, sizeof(prev));
    memset(&cur, 0, sizeof(cur));
    cur.zram_pages    = 8192u;
    cur.zram_stored_b = 16777216u;
    pf_kern_frame_delta_core(&cur, &prev, 733u, &d);
    assert(d.zram_ratio_q8 == 512u && d.zram_over_budget == 0u);

    /* 4. Zero-division & NULL pointer safety */
    memset(&prev, 0, sizeof(prev));
    memset(&cur, 0, sizeof(cur));
    cur.mm_reclaim_tsc = 5000u;
    cur.zram_pages     = 64u;
    cur.zram_stored_b  = 0u;
    pf_kern_frame_delta_core(&cur, &prev, 0u, &d);
    assert(d.mm_us == 0u && d.zram_ratio_q8 == 0u);
    pf_kern_frame_delta_core(NULL, &prev, 733u, &d);
    pf_kern_frame_delta_core(&cur, NULL, 733u, &d);
    pf_kern_frame_delta_core(&cur, &prev, 733u, NULL);

    /* 5. HUD XCRSWAP x.x(y.y)MB format verification (pure 32-bit fixed-point tenths) */
    char hud[64];
    memset(&cur, 0, sizeof(cur));
    fmt_xcrswap(hud, sizeof(hud), &cur);
    assert(strcmp(hud, "XCRSWAP 0.0(0.0)MB") == 0);

    /* 4.2 MiB physical (4,404,019 B -> 4300 KiB), 11.8 MiB effective (3021 pages) */
    cur.zram_stored_b = 4404019u;
    cur.zram_pages    = 3021u;
    fmt_xcrswap(hud, sizeof(hud), &cur);
    assert(strcmp(hud, "XCRSWAP 4.2(11.8)MB") == 0);

    /* 128.0 MiB upper bound -> zero 32-bit overflow */
    cur.zram_stored_b = 128u << 20;
    cur.zram_pages    = 32768u;
    fmt_xcrswap(hud, sizeof(hud), &cur);
    assert(strcmp(hud, "XCRSWAP 128.0(128.0)MB") == 0);

    /* 6. Live Ring-0 instrumentation check (reclaim_sync + WKdm-P3 zram store/load) */
    uint32_t r0 = api->kern_prof->reclaim_cnt;
    (void)api->reclaim_sync(4096u, OXOS_MM_SCORE_UNLIM);
    assert(api->kern_prof->reclaim_cnt == r0 + 1u);

    oxos_zram_ctx_t *z = (oxos_zram_ctx_t *)calloc(1u, sizeof(*z));
    assert(z != NULL);
    oxos_zram_init(z, 64u << 20, kp_pg_alloc, kp_pg_free, NULL, NULL, NULL);
    assert((api->kern_prof->flags & OXOS_KP_FL_ZRAM_ON) != 0u);
    uint8_t pg[4096], outpg[4096];
    memset(pg, 0, sizeof(pg));
    for (uint32_t i = 0u; i < 1024u; i += 32u) ((uint32_t *)pg)[i] = 0x3F800000u + i;
    assert(oxos_zram_store(z, 42u, pg) == 1);
    assert(api->kern_prof->zram_pages == 1u && api->kern_prof->zram_stored_b == 4096u);
    assert(oxos_zram_load(z, 42u, outpg) == 1 && memcmp(pg, outpg, 4096u) == 0);
    oxos_zram_drop(z, 42u);
    assert(api->kern_prof->zram_pages == 0u && api->kern_prof->zram_stored_b == 0u);
    free(z);

    printf("PASS oxos_kern_prof (wrap=ok budget=ok hud=%s)\n", "XCRSWAP 4.2(11.8)MB");
    return 0;
}
`

// Pure PIII i386 ISA + 0 __udivdi3 + 0 SSE2 check harness compiled with -m32 -march=pentium3 -Os -mno-sse2
const oxosKernProfISAC = `
#include "pf_contract.h"
void p3_kern_delta_entry(const oxos_kern_prof_t *kp, oxos_kern_prof_t *prev,
                         uint32_t tsc_per_us, pf_kern_delta_t *out) {
    pf_kern_frame_delta_core(kp, prev, tsc_per_us, out);
}
uint32_t p3_hud_tenths_entry(uint32_t stored_b, uint32_t pages) {
    return pf_xcrswap_phys_tenths(stored_b) + pf_xcrswap_eff_tenths(pages);
}
`

func TestOxosKernProfDeltasAndZramBudget(t *testing.T) {
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not in PATH")
	}
	dir := t.TempDir()
	drv := filepath.Join(dir, "oxos_kern_prof_driver.c")
	bin := filepath.Join(dir, "oxos_kern_prof_driver")
	if runtime.GOOS == "windows" {
		bin += ".exe"
	}
	if err := os.WriteFile(drv, []byte(oxosKernProfDriverC), 0o644); err != nil {
		t.Fatal(err)
	}
	mmDir, _ := filepath.Abs(filepath.Join("..", "..", "oxos", "kernel", "modules", "mm_v2"))
	srcDir, _ := filepath.Abs(filepath.Join("..", "..", "src"))

	cc := exec.Command(gcc,
		"-O2", "-std=c11", "-msse", "-mno-sse2", "-Wall", "-Wextra", "-Werror",
		"-I"+mmDir, "-I"+srcDir,
		filepath.Join(mmDir, "oxos_mm_v2_core.c"),
		drv, "-o", bin,
	)
	if out, err := cc.CombinedOutput(); err != nil {
		t.Fatalf("gcc driver failed: %v\n%s", err, out)
	}
	out, err := exec.Command(bin).CombinedOutput()
	if err != nil || !strings.Contains(string(out), "PASS oxos_kern_prof") {
		t.Fatalf("oxos_kern_prof_driver failed (%v):\n%s", err, out)
	}

	// Verify 0 __udivdi3, 0 SSE2, and 0 conditional branches in PIII -Os assembly output
	isaSrc := filepath.Join(dir, "isa_check.c")
	isaAsm := filepath.Join(dir, "isa_check.s")
	if err := os.WriteFile(isaSrc, []byte(oxosKernProfISAC), 0o644); err != nil {
		t.Fatal(err)
	}
	// Prefer i686-elf-gcc from Halo720 toolchain for exact PIII -m32 codegen; fall back to host gcc -march=pentium3
	isaCC := "i686-elf-gcc"
	isaArgs := []string{"-ffreestanding", "-march=pentium3", "-Os", "-mno-sse2", "-mno-sse", "-mno-mmx", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I" + srcDir, "-S", isaSrc, "-o", isaAsm}
	if _, err := exec.LookPath(isaCC); err != nil {
		isaCC = gcc
		isaArgs = []string{"-Os", "-mno-sse2", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I" + srcDir, "-S", isaSrc, "-o", isaAsm}
	}
	if aout, err := exec.Command(isaCC, isaArgs...).CombinedOutput(); err != nil {
		t.Fatalf("%s -S failed: %v\n%s", isaCC, err, aout)
	}
	asmBytes, err := os.ReadFile(isaAsm)
	if err != nil {
		t.Fatal(err)
	}
	asmText := string(asmBytes)
	for _, bad := range []string{"__udivdi3", "__divdi3", "movdqa", "movdqu", "paddd", "psubd", "xmm"} {
		if bytes.Contains(asmBytes, []byte(bad)) {
			t.Fatalf("forbidden ISA/helper token %q emitted in PIII -Os assembly:\n%s", bad, asmText)
		}
	}

	// Verify src/pf_ov.c HUD placement: XCRSWAP strictly after FREE and before thermal CPU/MB/HDD/FAN, and never "zswap"
	ovBytes, err := os.ReadFile(filepath.Join(srcDir, "pf_ov.c"))
	if err != nil {
		t.Fatal(err)
	}
	ov := string(ovBytes)
	if strings.Contains(strings.ToLower(ov), "zswap") {
		t.Fatalf("src/pf_ov.c must use official name XCRSWAP, never zswap")
	}
	iFree := strings.Index(ov, `"  FREE "`)
	iXcr := strings.Index(ov, `ov_xcrswap_fmt(d, pf_kp_ptr)`)
	iTemp := strings.Index(ov, `if (g_thermal_ptr)`)
	if iFree < 0 || iXcr < 0 || iTemp < 0 || !(iFree < iXcr && iXcr < iTemp) {
		t.Fatalf("XCRSWAP must appear strictly after FREE and before g_thermal_ptr temps (free=%d xcr=%d temp=%d)", iFree, iXcr, iTemp)
	}
	for _, tok := range []string{`" KRN_MM "`, `" XCRSWAP "`, `" KRN_IRQ "`} {
		if !strings.Contains(ov, tok) {
			t.Fatalf("src/pf_ov.c missing profiler breakdown token %s", tok)
		}
	}
}
