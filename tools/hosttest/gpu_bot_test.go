package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

func TestGpuBotWatchdog(t *testing.T) {
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not in PATH")
	}
	dir := t.TempDir()
	harness := filepath.Join(dir, "bot_test.c")
	bin := filepath.Join(dir, "bot_test.exe")
	src := `#include <stdint.h>
#include <stdio.h>
typedef uint8_t  u8;
typedef uint32_t u32;
#include "gpu_bot.h"

static int fail(const char *msg) { fprintf(stderr, "FAIL: %s\n", msg); return 1; }

static u32 g_tstep, g_mmio_calls, g_kicks;
static volatile u32 g_ref;

static u32 sim_now_short(void) {
    static const u32 us[] = { 0u, 1000u, 2000u, 3000u };
    u32 s = g_tstep++;
    if (s >= 2u) g_ref = 10u;
    return (s < 4u ? us[s] : 4000u) * 733u;
}
static u32 sim_now_long(void) {
    static const u32 us[] = { 0u, 2000u, 6000u, 12000u, 22000u, 30000u, 38000u };
    u32 s = g_tstep++;
    return (s < 7u ? us[s] : 50000u) * 733u;
}
static void sim_mmio_idle(u32 *put, u32 *get, u32 *pg) {
    g_mmio_calls++;
    *put = 0x100u; *get = 0x100u; *pg = 0u;
}
static void sim_kick_advances_ref(void) { g_kicks++; g_ref = 10u; }
static void sim_kick_noop(void) { g_kicks++; }

int main(void) {
    bot_watch_t w = { 0u, 0u, 0u };
    /* 1. Busy GPU never kicks or breaks even over 100 ms */
    if (bot_watch_step(0u, 733u, 0x200u, 0x100u, 0u, &w) != 0u) return fail("busy put!=get");
    if (bot_watch_step(100000u * 733u, 733u, 0x100u, 0x100u, 1u, &w) != 0u) return fail("busy pgraph");
    if (w.active != 0u || w.kicked != 0u) return fail("busy must reset");

    /* 2. Transient idle (< 15 ms) then busy resets timer */
    if (bot_watch_step(1000u * 733u, 733u, 0x100u, 0x100u, 0u, &w) != 0u) return fail("idle start");
    if (bot_watch_step(14000u * 733u, 733u, 0x100u, 0x100u, 0u, &w) != 0u) return fail("idle <15ms");
    if (bot_watch_step(14500u * 733u, 733u, 0x200u, 0x100u, 0u, &w) != 0u) return fail("busy reset");
    if (w.active != 0u) return fail("active not reset");

    /* 3. Sustained idle >= 15 ms triggers KickOff once; 15..29 ms waits; >= 30 ms breaks */
    if (bot_watch_step(20000u * 733u, 733u, 0x100u, 0x100u, 0u, &w) != 0u) return fail("t0");
    if (bot_watch_step(35000u * 733u, 733u, 0x100u, 0x100u, 0u, &w) != 1u) return fail("kick at 15ms");
    if (bot_watch_step(49000u * 733u, 733u, 0x100u, 0x100u, 0u, &w) != 0u) return fail("wait at 29ms");
    if (bot_watch_step(50000u * 733u, 733u, 0x100u, 0x100u, 0u, &w) != 2u) return fail("break at 30ms");

    /* 4. Short normal wait (< 5 ms) makes ZERO MMIO reads */
    g_tstep = 0u; g_mmio_calls = 0u; g_kicks = 0u; g_ref = 5u;
    if (bot_spin_loop(&g_ref, 10u, 0u, 733u, sim_now_short, sim_mmio_idle, sim_kick_noop) != 0u)
        return fail("short wait must return 0");
    if (g_mmio_calls != 0u || g_kicks != 0u) return fail("short wait must touch 0 MMIO");

    /* 5. Unkicked fence recovered by KickOff returns 0 (normal completion) */
    g_tstep = 0u; g_mmio_calls = 0u; g_kicks = 0u; g_ref = 5u;
    if (bot_spin_loop(&g_ref, 10u, 0u, 733u, sim_now_long, sim_mmio_idle, sim_kick_advances_ref) != 0u)
        return fail("kick recovery must return 0");
    if (g_kicks != 1u || g_mmio_calls == 0u) return fail("expected 1 kick");

    /* 6. True deadlock breaks cleanly after 30 ms and returns 1 */
    g_tstep = 0u; g_mmio_calls = 0u; g_kicks = 0u; g_ref = 5u;
    if (bot_spin_loop(&g_ref, 10u, 0u, 733u, sim_now_long, sim_mmio_idle, sim_kick_noop) != 1u)
        return fail("deadlock must break and return 1");
    if (g_kicks != 1u) return fail("deadlock expected 1 kick");
    return 0;
}
`
	if err := os.WriteFile(harness, []byte(src), 0o644); err != nil {
		t.Fatal(err)
	}
	inc := filepath.Join("..", "..", "src")
	cmd := exec.Command(gcc, "-O2", "-Wall", "-Wextra", "-Werror", "-I"+inc, harness, "-o", bin)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(bin).CombinedOutput(); err != nil {
		t.Fatalf("test failed: %v\n%s", err, out)
	}
}
