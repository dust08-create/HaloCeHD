package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"testing"
)

// #1294: host test for dev-only artificial memory-pressure & low-watermark harness.
const memPressureDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#define H7_MEM_PRESSURE_HOSTTEST 1
#include "dev/mem_pressure.c"

static uint32_t g_avail, g_freed;
static uint32_t fake_alloc(uint32_t idx) {
	(void)idx;
	if (!g_avail) return 0u;
	g_avail--;
	return 1u;
}
static void fake_free(uint32_t idx) {
	(void)idx;
	g_freed++;
}

int main(void) {
	mem_pressure_stat_t st;
	uint32_t cli[2] = { 800u, 400u };
	uint32_t big[20];
	int i;

	memset(&st, 0, sizeof st);
	memset(big, 0, sizeof big);
	for (i = 0; i < 20; i++) big[i] = 100u + (uint32_t)i;

	/* 1. Clamp >6 MiB -> 24 chunks, hit OOM after 3 available chunks */
	g_avail = 3u; g_freed = 0u;
	mp_step_ex(&st, 99u, fake_alloc, fake_free, 4096u, cli, 2u);
	if (st.target_chunks != MP_MAX_CHUNKS || st.pinned_chunks != 3u || st.oom_trips != 1u) return 1;
	if (st.min_free_kb != 4096u || st.client_lo_kb[0] != 800u || st.client_lo_kb[1] != 400u) return 2;

	/* 2. Shrink from 3 chunks -> 4 chunks? No, req_mb=0 shrinks 3 -> 0 and updates min_free_kb */
	cli[0] = 600u; cli[1] = 500u;
	mp_step_ex(&st, 0u, fake_alloc, fake_free, 2048u, cli, 2u);
	if (st.pinned_chunks != 0u || g_freed != 3u || st.min_free_kb != 2048u) return 3;
	if (st.client_lo_kb[0] != 600u || st.client_lo_kb[1] != 400u) return 4;

	/* 3. >MP_MAX_CLIENTS clamps cleanly; higher free_kb does not overwrite min_free_kb */
	mp_record_sample(&st, 5000u, big, 20u);
	if (st.min_free_kb != 2048u || st.client_lo_kb[15] != 115u) return 5;

	printf("PASS mem_pressure\n");
	return 0;
}
`

func TestMemPressureHarness(t *testing.T) {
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
	if err := os.WriteFile(src, []byte(memPressureDriver), 0644); err != nil {
		t.Fatal(err)
	}
	repoSrc := filepath.Join("..", "..", "src")
	cmd := exec.Command(gcc, "-O2", "-Wall", "-Wextra", "-Werror", "-I", repoSrc, src, "-o", exe)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(exe).CombinedOutput(); err != nil {
		t.Fatalf("driver failed: %v\n%s", err, out)
	}
}
