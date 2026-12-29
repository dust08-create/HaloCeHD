package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// #1413: Real production hosttest compiling oxos/kernel/src/memory/xkf_reclaim.h directly under
// -O2 -Wall -Wextra -Werror, verifying 4 KB section alignment, active-guard protection,
// all 4 boot media (FATX HDD, exFAT HDD, .iso vDVD, retail DVD + dashboard), zero-alias
// disjointness, callback error propagation, and zero 64-bit libgcc __udivdi3 helpers.
const xkfReclaimDriverC = `
#include <assert.h>
#include <stdio.h>
#include <stdint.h>
#include <string.h>

#include "xkf_reclaim.h"

static uint32_t g_freed[64];
static uint32_t g_freed_n;
static int      g_fail_at = -1;

static void reset_cb(void) {
    memset(g_freed, 0, sizeof(g_freed));
    g_freed_n = 0;
    g_fail_at = -1;
}

static int mock_free_page(uint32_t va) {
    if (g_fail_at >= 0 && (int)g_freed_n == g_fail_at) return -1;
    if (g_freed_n < 64u) g_freed[g_freed_n] = va;
    g_freed_n++;
    return 0;
}

static void test_reclaim_guard_and_align(void) {
    volatile uint8_t guard = 1u;
    reset_cb();
    /* Active guard: keep resident, 0 pages freed */
    assert(oxos_reclaim_xkf_region(0x80042000u, 0x80045000u, &guard, mock_free_page) == 0);
    assert(g_freed_n == 0u);
    assert(guard == 1u);

    /* Inactive guard: frees exact 5 aligned VAs */
    guard = 0u;
    reset_cb();
    assert(oxos_reclaim_xkf_region(0x80042000u, 0x80047000u, &guard, mock_free_page) == 5);
    assert(g_freed_n == 5u);
    for (uint32_t i = 0; i < 5u; ++i) {
        assert(g_freed[i] == 0x80042000u + (i << 12));
    }
    assert(guard == 0u);

    /* Unaligned start / end rejected */
    guard = 0u;
    reset_cb();
    assert(oxos_reclaim_xkf_region(0x80042004u, 0x80045000u, &guard, mock_free_page) == -1);
    assert(oxos_reclaim_xkf_region(0x80042000u, 0x80045004u, &guard, mock_free_page) == -1);
    assert(g_freed_n == 0u);

    /* Zero start, end <= start, pages > 64 rejected */
    assert(oxos_reclaim_xkf_region(0u, 0x00001000u, &guard, mock_free_page) == -1);
    assert(oxos_reclaim_xkf_region(0x80045000u, 0x80045000u, &guard, mock_free_page) == -1);
    assert(oxos_reclaim_xkf_region(0x80046000u, 0x80045000u, &guard, mock_free_page) == -1);
    assert(oxos_reclaim_xkf_region(0x80040000u, 0x80040000u + (65u << 12), &guard, mock_free_page) == -1);
    assert(g_freed_n == 0u);

    /* Null guard / callback rejected */
    assert(oxos_reclaim_xkf_region(0x80042000u, 0x80045000u, NULL, mock_free_page) == -1);
    assert(oxos_reclaim_xkf_region(0x80042000u, 0x80045000u, &guard, NULL) == -1);

    /* Callback failure propagates immediately */
    reset_cb();
    g_fail_at = 2;
    assert(oxos_reclaim_xkf_region(0x80042000u, 0x80047000u, &guard, mock_free_page) == -1);
    assert(g_freed_n == 2u);
}

static void test_all_four_boot_media(void) {
    uint8_t exfat, vdvd, dvd;

    /* 1. FATX HDD (extracted folder): reclaim ALL 3 (.xkf_exfat, .xkf_vdvd, .xkf_dvd) */
    oxos_xkf_select_active(0, 0, 0, 0, &exfat, &vdvd, &dvd);
    assert(exfat == 0 && vdvd == 0 && dvd == 0);

    /* 2. exFAT HDD (extracted folder): keep .xkf_exfat, reclaim .xkf_vdvd + .xkf_dvd */
    oxos_xkf_select_active(1, 0, 0, 0, &exfat, &vdvd, &dvd);
    assert(exfat == 1 && vdvd == 0 && dvd == 0);

    /* 3a. Uncompressed .iso vDVD on FATX HDD: keep .xkf_vdvd + .xkf_dvd (xdvdfs), reclaim .xkf_exfat */
    oxos_xkf_select_active(0, 1, 0, 0, &exfat, &vdvd, &dvd);
    assert(exfat == 0 && vdvd == 1 && dvd == 1);

    /* 3b. Uncompressed .iso vDVD on exFAT HDD: keep all 3 */
    oxos_xkf_select_active(1, 1, 0, 0, &exfat, &vdvd, &dvd);
    assert(exfat == 1 && vdvd == 1 && dvd == 1);

    /* 4a. Retail physical DVD on FATX HDD: keep .xkf_dvd, reclaim .xkf_exfat + .xkf_vdvd */
    oxos_xkf_select_active(0, 0, 1, 0, &exfat, &vdvd, &dvd);
    assert(exfat == 0 && vdvd == 0 && dvd == 1);

    /* 4b. Retail physical DVD on exFAT HDD: keep .xkf_exfat + .xkf_dvd, reclaim .xkf_vdvd */
    oxos_xkf_select_active(1, 0, 1, 0, &exfat, &vdvd, &dvd);
    assert(exfat == 1 && vdvd == 0 && dvd == 1);

    /* 5. Dashboard launch on FATX HDD: keep vDVD + DVD so dashboard can still launch disc/ISO */
    oxos_xkf_select_active(0, 0, 0, 1, &exfat, &vdvd, &dvd);
    assert(exfat == 0 && vdvd == 1 && dvd == 1);

    /* End-to-end simulation across the 4 media with actual page counts (dvd=3, exfat=3, vdvd=1) */
    const oxos_xkf_range_t secs[3] = {
        {0x80045000u, 0x80048000u}, /* .xkf_exfat: 3 pages */
        {0x80048000u, 0x80049000u}, /* .xkf_vdvd:  1 page  */
        {0x80042000u, 0x80045000u}, /* .xkf_dvd:   3 pages */
    };
    assert(oxos_xkf_regions_disjoint(secs, 3u) == 1);

    const struct {
        uint8_t is_exfat, is_vdvd, is_dvd;
        int want_pages;
    } cases[4] = {
        {0, 0, 0, 7}, /* FATX HDD -> all 7 pages reclaimed */
        {1, 0, 0, 4}, /* exFAT HDD -> vdvd(1) + dvd(3) = 4 pages reclaimed */
        {0, 1, 0, 3}, /* .iso vDVD on FATX -> exfat(3) = 3 pages reclaimed */
        {0, 0, 1, 4}, /* Retail DVD on FATX -> exfat(3) + vdvd(1) = 4 pages reclaimed */
    };
    for (int c = 0; c < 4; ++c) {
        uint8_t g[3];
        oxos_xkf_select_active(cases[c].is_exfat, cases[c].is_vdvd, cases[c].is_dvd, 0, &g[0], &g[1], &g[2]);
        reset_cb();
        int total = 0;
        for (int i = 0; i < 3; ++i) {
            volatile uint8_t flag = g[i];
            int n = oxos_reclaim_xkf_region(secs[i].start_va, secs[i].end_va, &flag, mock_free_page);
            assert(n >= 0);
            total += n;
        }
        assert(total == cases[c].want_pages);
        assert((int)g_freed_n == cases[c].want_pages);
    }
}

static void test_zero_alias_disjoint(void) {
    /* Adjacent 4 KB boundaries: valid and zero-alias */
    const oxos_xkf_range_t ok[4] = {
        {0x80010000u, 0x80042000u}, /* resident + boot */
        {0x80042000u, 0x80045000u}, /* .xkf_dvd */
        {0x80045000u, 0x80048000u}, /* .xkf_exfat */
        {0x80048000u, 0x80049000u}, /* .xkf_vdvd */
    };
    assert(oxos_xkf_regions_disjoint(ok, 4u) == 1);

    /* Overlapping by 1 page: rejected */
    const oxos_xkf_range_t overlap[2] = {
        {0x80042000u, 0x80046000u},
        {0x80045000u, 0x80048000u},
    };
    assert(oxos_xkf_regions_disjoint(overlap, 2u) == 0);

    /* Unaligned boundary (aliasing a shared 4 KB page): rejected */
    const oxos_xkf_range_t unaligned[2] = {
        {0x80042000u, 0x80044f82u},
        {0x80045000u, 0x80048000u},
    };
    assert(oxos_xkf_regions_disjoint(unaligned, 2u) == 0);

    /* Null / reversed bounds: rejected */
    assert(oxos_xkf_regions_disjoint(NULL, 1u) == 0);
    const oxos_xkf_range_t rev[1] = {{0x80045000u, 0x80042000u}};
    assert(oxos_xkf_regions_disjoint(rev, 1u) == 0);
}

int main(void) {
    test_reclaim_guard_and_align();
    test_all_four_boot_media();
    test_zero_alias_disjoint();
    printf("XKF_RECLAIM_HOSTTEST_PASS\n");
    return 0;
}
`

func TestXkfBootReclaimGuardAndAlign(t *testing.T) {
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not found in PATH")
	}
	repoRoot, err := filepath.Abs(filepath.Join("..", ".."))
	if err != nil {
		t.Fatal(err)
	}
	incDir := filepath.Join(repoRoot, "oxos", "kernel", "src", "memory")
	tmp := t.TempDir()
	srcPath := filepath.Join(tmp, "xkf_driver.c")
	if err := os.WriteFile(srcPath, []byte(xkfReclaimDriverC), 0o644); err != nil {
		t.Fatal(err)
	}
	binPath := filepath.Join(tmp, "xkf_driver")
	if runtime.GOOS == "windows" {
		binPath += ".exe"
	}
	objPath := filepath.Join(tmp, "xkf_driver.o")
	cArgs := []string{"-std=c99", "-O2", "-Wall", "-Wextra", "-Werror", "-I", incDir, "-c", srcPath, "-o", objPath}
	if out, err := exec.Command(gcc, cArgs...).CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	// Verify zero 64-bit libgcc division helpers (__udivdi3).
	if nm, err := exec.LookPath("nm"); err == nil {
		if nmOut, err := exec.Command(nm, "-u", objPath).CombinedOutput(); err == nil {
			if strings.Contains(string(nmOut), "__udivdi3") {
				t.Fatalf("unexpected __udivdi3 reference in xkf_reclaim:\n%s", nmOut)
			}
		}
	}
	if out, err := exec.Command(gcc, objPath, "-o", binPath).CombinedOutput(); err != nil {
		t.Fatalf("link failed: %v\n%s", err, out)
	}
	out, err := exec.Command(binPath).CombinedOutput()
	if err != nil {
		t.Fatalf("xkf_reclaim hosttest failed: %v\n%s", err, out)
	}
	if !strings.Contains(string(out), "XKF_RECLAIM_HOSTTEST_PASS") {
		t.Fatalf("missing PASS marker:\n%s", out)
	}
}
