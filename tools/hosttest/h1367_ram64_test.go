package hosttest

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

const h1367Driver = `
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define SIM64_CAP_KB 65536u
#define OXOS_WD_DELTA_B 16384u

static uint32_t g_ram_mb, g_ram64, g_sim64_oom_hit, g_sim64_raw_kb, g_sim64_dv_kb, g_sim64_est_rel_kb, g_sim64_peak_kb;
static uint8_t set_sim64;

static void detect_ram(uint32_t tot_pg)
{
	g_ram_mb = tot_pg >> 8;
	g_ram64 = (uint32_t)(tot_pg <= 16384u);
}

static void sim64_sample(uint32_t tot_pg, uint32_t avail_pg, uint32_t arena_free_b, uint32_t dv_mem, uint32_t dv_img)
{
	uint32_t krnl_kb = (tot_pg > avail_pg) ? ((tot_pg - avail_pg) << 2) : 0u;
	uint32_t arena_kb = arena_free_b >> 10;
	uint32_t raw_kb = krnl_kb > arena_kb ? (krnl_kb - arena_kb) : 0u;
	uint32_t dv_kb = (dv_mem + dv_img + OXOS_WD_DELTA_B) >> 10;
	uint32_t est_kb = raw_kb > dv_kb ? (raw_kb - dv_kb) : 0u;
	g_sim64_raw_kb = raw_kb; g_sim64_dv_kb = dv_kb; g_sim64_est_rel_kb = est_kb;
	if (est_kb > g_sim64_peak_kb) g_sim64_peak_kb = est_kb;
	if (set_sim64 && !g_ram64 && est_kb > SIM64_CAP_KB) g_sim64_oom_hit = 5u;
	if (!set_sim64) g_sim64_oom_hit = 0u;
}

static int sim64_banner_tick(void)
{
	if (set_sim64 && g_sim64_oom_hit) {
		g_sim64_oom_hit -= (uint32_t)(g_sim64_est_rel_kb <= SIM64_CAP_KB);
		if (g_sim64_oom_hit) return 1; /* shown in red */
	}
	return 0; /* cleared cleanly without yellow flash */
}

int main(void)
{
	/* 64 MB vs 128 MB detection */
	detect_ram(16384u);
	assert(g_ram_mb == 64u && g_ram64 == 1u);
	detect_ram(32768u);
	assert(g_ram_mb == 128u && g_ram64 == 0u);

	/* Release-equivalent RAM subtraction: kernel 77380 KiB - 22000 KiB idle arena - 1633 KiB dv = 53747 KiB <= 65536 (main menu clean!) */
	set_sim64 = 1u;
	sim64_sample(32768u, 32768u - (77380u >> 2), 22000u << 10, 1400u << 10, 217u << 10);
	assert(g_sim64_raw_kb == 55380u);
	assert(g_sim64_oom_hit == 0u && sim64_banner_tick() == 0);

	/* In-level 720p: kernel 80000 KiB - 6000 KiB idle arena - 4368 KiB dv = 69632 KiB > 65536 (OOM armed for 4 full ticks hold) */
	sim64_sample(32768u, 32768u - (80000u >> 2), 6000u << 10, 4u << 20, 256u << 10);
	assert(g_sim64_dv_kb == 4368u);
	assert(g_sim64_est_rel_kb == 69632u);
	assert(g_sim64_oom_hit == 5u);
	assert(g_sim64_peak_kb == 69632u);
	assert(sim64_banner_tick() == 1 && g_sim64_oom_hit == 5u);

	/* Drop back <= 64 MiB (e.g. main menu / reclaim): shows red for 4 ticks then auto-clears with zero yellow flash */
	sim64_sample(32768u, 32768u - (77380u >> 2), 22000u << 10, 1400u << 10, 217u << 10);
	assert(g_sim64_est_rel_kb <= SIM64_CAP_KB && g_sim64_oom_hit == 5u);
	assert(sim64_banner_tick() == 1 && g_sim64_oom_hit == 4u);
	assert(sim64_banner_tick() == 1 && g_sim64_oom_hit == 3u);
	assert(sim64_banner_tick() == 1 && g_sim64_oom_hit == 2u);
	assert(sim64_banner_tick() == 1 && g_sim64_oom_hit == 1u);
	assert(sim64_banner_tick() == 0 && g_sim64_oom_hit == 0u);

	/* Re-arm and verify toggling 64MB SIM off clears immediately */
	sim64_sample(32768u, 32768u - (80000u >> 2), 6000u << 10, 4u << 20, 256u << 10);
	assert(g_sim64_oom_hit == 5u);
	set_sim64 = 0u;
	assert(sim64_banner_tick() == 0);
	sim64_sample(32768u, 32768u - (80000u >> 2), 6000u << 10, 4u << 20, 256u << 10);
	assert(g_sim64_oom_hit == 0u);

	puts("OK h1367_ram64");
	return 0;
}
`

func TestH1367Ram64AndSim64(t *testing.T) {
	dir := t.TempDir()
	src := filepath.Join(dir, "h1367_driver.c")
	if err := os.WriteFile(src, []byte(h1367Driver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "h1367_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	built := ""
	for _, cc := range hostCCs() {
		cmd := exec.Command(cc, "-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", src, "-o", exe)
		if out, err := cmd.CombinedOutput(); err != nil {
			fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
			continue
		}
		built = cc
		break
	}
	if built == "" {
		t.Skipf("no working host C compiler found:\n%s", tried.String())
	}
	out, err := exec.Command(exe).CombinedOutput()
	if err != nil || !strings.Contains(string(out), "OK h1367_ram64") {
		t.Fatalf("h1367_driver failed (%v):\n%s", err, out)
	}
}
