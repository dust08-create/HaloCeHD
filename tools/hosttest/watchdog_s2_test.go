package hosttest

import (
	"bytes"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// #763 slice 2 (rebased onto slice 1): the 1 kHz heartbeat watchdog. Its rules and its 64-byte H7HB block (wd_hb_t) live in
// oxos/kernel/src/diagnostics/wd_rb.h beside slice 1's CRC-sealed H7RB (wd_rb_t), as pure inline functions that the kernel's clock interrupt
// (core/clock.cpp) and the game's heartbeat (src/playtest/playtest.c) compile. The driver below includes the whole header (copied beside it) and drives
// the heartbeat tick by tick: the 64-byte layout, the boot rules (cold start and quick reboot), arming at the first beat, the 8-EIP ring's wrap and order,
// the two limits, pause suppression, the hang latched (cause, stale time, frozen ring) before the tick reports it, the game's take of the record, and that
// none of it touches a sealed H7RB (its CRC still checks after every step). The blocks hold no pointer, so a native (64-bit) host compiler builds the same
// layout; skips cleanly when no host compiler builds a program.

const wdDriver = `
#include <stdio.h>
#include <stddef.h>
#include <string.h>
#include "wd_rb.h"

static int fails;
static void expect(const char *name, long got, long want)
{
	if (got == want)
		printf("%s %ld\n", name, got);
	else {
		printf("FAIL %s got %ld want %ld\n", name, got, want);
		fails++;
	}
}

static wd_u32 paused_thread, paused_calls;
static int paused(wd_u32 t) { paused_calls++; return paused_thread && t == paused_thread; }

/* The two blocks side by side, as two persisted kernel variables may lie: a heartbeat write past its own 64 bytes would break H7RB's CRC. */
static struct { wd_hb_t hb; wd_rb_t rb; } m;
#define hb m.hb
static wd_u32 now;
/* n ticks; the interrupted EIP of each is base + its index; returns the number of ticks that latched */
static int run(wd_u32 n, wd_u32 base)
{
	int latched = 0;
	for (wd_u32 i = 0; i < n; i++) {
		now++;
		latched += (int)WdHbTick(&hb, now, base + i, paused);
	}
	return latched;
}

int main(void)
{
	wd_rb_init(&m.rb);
	wd_rb_boot_enter(&m.rb, WD_FLAG_ARMED);
	printf("size %d %d\n", (int)sizeof(wd_hb_t), (int)sizeof(wd_rb_t));
	printf("offsets %d %d %d %d %d %d %d %d %d %d %d %d %d %d %d\n", (int)offsetof(wd_hb_t, magic), (int)offsetof(wd_hb_t, version),
		(int)offsetof(wd_hb_t, cause), (int)offsetof(wd_hb_t, stage), (int)offsetof(wd_hb_t, flags), (int)offsetof(wd_hb_t, mode),
		(int)offsetof(wd_hb_t, cursor), (int)offsetof(wd_hb_t, fails), (int)offsetof(wd_hb_t, beat), (int)offsetof(wd_hb_t, thread),
		(int)offsetof(wd_hb_t, seen_beat), (int)offsetof(wd_hb_t, beat_tick), (int)offsetof(wd_hb_t, hang_ms), (int)offsetof(wd_hb_t, eip_ring),
		(int)offsetof(wd_hb_t, eip_ring[7]));
	expect("magics differ", WD_HB_MAGIC != WD_RB_MAGIC, 1);

	/* Cold start: junk without the magic becomes zeros, version, magic. */
	memset(&hb, 0xA5, sizeof hb);
	WdHbBootInit(&hb);
	expect("cold magic", hb.magic == WD_HB_MAGIC, 1);
	expect("cold version", hb.version, 1);
	expect("cold flags fails cursor", hb.flags + hb.fails + hb.cursor + hb.mode + hb.cause, 0);

	/* Not armed until the first beat: no ring write, no latch, however long. */
	expect("unarmed latches", run(100000, 0x10000), 0);
	expect("unarmed cursor", hb.cursor, 0);
	expect("unarmed paused calls", paused_calls, 0);

	/* The first beat arms; the ring records every tick and wraps: 11 ticks keep the last 8, oldest first. */
	WdHbBeat(&hb, 0x80123000u, WD_HB_STAGE_GAME);
	expect("armed latches", run(11, 0x20000), 0);
	expect("armed flag", hb.flags & WD_HB_F_ARMED, WD_HB_F_ARMED);
	expect("cursor", hb.cursor, 11);
	{
		wd_u32 o[8];
		WdHbRingOrdered(&hb, o);
		for (int i = 0; i < 8; i++) {
			char buf[32];
			snprintf(buf, sizeof buf, "ring[%d]", i);
			expect(buf, (long)(o[i] - 0x20000), i + 3);
		}
	}
	expect("rb untouched armed", wd_rb_valid(&m.rb), 1);

	/* In game the limit is WD_HB_GAME_MS: a beat restarts the count; one tick short of the limit is no hang. */
	WdHbBeat(&hb, 0x80123000u, WD_HB_STAGE_GAME);
	wd_u32 beat_tick = now + 1;
	expect("game short", run(WD_HB_GAME_MS, 0x30000), 0);
	expect("game stale", (long)(now - hb.beat_tick), WD_HB_GAME_MS - 1);
	expect("game beat tick", hb.beat_tick == beat_tick, 1);
	expect("game paused calls", paused_calls, 0);

	/* The tick that reaches the limit latches, with the cause (slice 1's WD_CAUSE_HANG), the stale time and the ring set before it returns 1. */
	now++;
	expect("game latch", WdHbTick(&hb, now, 0xCAFE0001u, paused), 1);
	expect("game cause", hb.cause, WD_CAUSE_HANG);
	expect("game hang ms", hb.hang_ms, WD_HB_GAME_MS);
	expect("game fails", hb.fails, 1);
	expect("game latched", hb.flags & WD_HB_F_LATCHED, WD_HB_F_LATCHED);
	expect("paused asked once", paused_calls, 1);
	{
		wd_u32 o[8];
		WdHbRingOrdered(&hb, o);
		expect("newest eip", o[7] == 0xCAFE0001u, 1);
		expect("older eip", (long)(o[6] - 0x30000), WD_HB_GAME_MS - 1);
		expect("oldest eip", (long)(o[0] - 0x30000), WD_HB_GAME_MS - 7);
	}
	expect("rb untouched latch", wd_rb_valid(&m.rb) && m.rb.cause == WD_CAUSE_NONE && m.rb.fails == 0, 1);

	/* Latched = frozen: more ticks and even a beat write nothing and latch nothing more. */
	wd_u8 cur = hb.cursor;
	WdHbBeat(&hb, 0x80123000u, WD_HB_STAGE_GAME);
	expect("frozen latches", run(50000, 0x40000), 0);
	expect("frozen cursor", hb.cursor == cur, 1);
	expect("frozen fails", hb.fails, 1);

	/* A quick reboot keeps the latched record, DPC/ISR flags, mode and fails, and forgets the old start's heartbeat. */
	hb.mode = WD_HB_MODE_RECOVER;
	hb.flags = (wd_u8)(hb.flags | WD_HB_F_DPC | WD_HB_F_ISR);
	WdHbBootInit(&hb);
	expect("reboot latched", hb.flags, WD_HB_F_LATCHED | WD_HB_F_DPC | WD_HB_F_ISR);
	expect("reboot cause", hb.cause, WD_CAUSE_HANG);
	expect("reboot mode", hb.mode, WD_HB_MODE_RECOVER);
	expect("reboot fails", hb.fails, 1);
	expect("reboot hang ms", hb.hang_ms, WD_HB_GAME_MS);
	expect("reboot heartbeat", hb.beat + hb.seen_beat + hb.thread + hb.beat_tick + hb.stage, 0);
	expect("reboot cursor", hb.cursor == cur, 1);

	/* The game takes it once: a whole 64-byte copy, then unfrozen (ring, fails, mode stay); a second take finds nothing. */
	wd_hb_t before = hb;
	wd_hb_t prev;
	expect("take", WdHbTakePrevious(&hb, &prev), 1);
	expect("take copy", memcmp(&prev, &before, sizeof(prev)) == 0 && prev.cause == WD_CAUSE_HANG && prev.hang_ms == WD_HB_GAME_MS && prev.cursor == cur, 1);
	expect("take cleared", hb.cause + hb.flags, 0);
	expect("take keeps fails mode", hb.fails * 10 + hb.mode, 11);
	expect("take again", WdHbTakePrevious(&hb, &prev), 0);
	expect("after take unarmed", run(5, 0x50000), 0);
	expect("after take cursor", hb.cursor == cur, 1);

	/* Loading screens and movies get WD_HB_LOAD_MS. */
	WdHbBeat(&hb, 0x80124000u, WD_HB_STAGE_LOAD);
	expect("load past game limit", run(WD_HB_GAME_MS + 5, 0x60000), 0);
	expect("load short", run(WD_HB_LOAD_MS - WD_HB_GAME_MS - 5, 0x60000), 0);
	expect("load latch", run(1, 0x60000), 1);
	expect("load hang ms", hb.hang_ms, WD_HB_LOAD_MS);
	expect("load fails", hb.fails, 2);
	WdHbTakePrevious(&hb, &prev);

	/* Pause: the beating thread suspended when the limit runs out restarts the count (no latch), once per limit; a beat clears the flag; once
	 * resumed, the next limit latches. Another thread being suspended does not count. */
	paused_calls = 0;
	paused_thread = 0x80125000u;
	WdHbBeat(&hb, 0x80125000u, WD_HB_STAGE_GAME);
	expect("paused no latch", run(3 * WD_HB_GAME_MS + 1, 0x70000), 0);
	expect("paused flag", hb.flags & WD_HB_F_PAUSED, WD_HB_F_PAUSED);
	expect("paused calls", paused_calls, 3);
	WdHbBeat(&hb, 0x80125000u, WD_HB_STAGE_GAME);
	expect("beat clears paused", run(1, 0x70000), 0);
	expect("paused cleared", hb.flags & WD_HB_F_PAUSED, 0);
	paused_thread = 0x80999000u;
	expect("other thread paused", run(WD_HB_GAME_MS, 0x70000), 1);
	expect("other fails", hb.fails, 3);
	WdHbTakePrevious(&hb, &prev);

	/* Fails saturates. */
	hb.fails = 0xFFFF;
	paused_thread = 0;
	WdHbBeat(&hb, 0x80125000u, WD_HB_STAGE_GAME);
	expect("sat latch", run(WD_HB_GAME_MS + 1, 0x80000), 1);
	expect("sat fails", hb.fails, 0xFFFF);

	/* The tick count wraps: the stale time is a difference. */
	WdHbTakePrevious(&hb, &prev);
	now = 0xFFFFFF00u;
	WdHbBeat(&hb, 0x80125000u, WD_HB_STAGE_GAME);
	expect("wrap short", run(WD_HB_GAME_MS, 0x90000), 0);
	expect("wrap latch", run(1, 0x90000), 1);
	expect("wrap hang ms", hb.hang_ms, WD_HB_GAME_MS);

	/* A wrong magic: the tick does nothing; the game finds nothing to take; H7RB's magic is not H7HB's. */
	hb.magic = WD_RB_MAGIC;
	expect("no magic tick", run(10, 0), 0);
	expect("no magic take", WdHbTakePrevious(&hb, &prev), 0);
	WdHbBootInit(&hb);
	expect("no magic reinit", hb.magic == WD_HB_MAGIC && hb.fails == 0 && hb.flags == 0, 1);

	/* LOAD -> GAME transition with stale > WD_HB_GAME_MS must not falsely latch WD_CAUSE_HANG:
	 * WdHbBeat bumps beat before lowering stage, so an IRQ0 between the two stores resets beat_tick under LOAD. */
	WdHbBeat(&hb, 0x80126000u, WD_HB_STAGE_LOAD);
	expect("trans load arm", run(WD_HB_GAME_MS + 1000u, 0xA0000), 0);
	hb.beat = hb.beat + 1u;
	expect("trans mid-beat irq0", run(1, 0xA1000), 0);
	hb.stage = (wd_u8)WD_HB_STAGE_GAME;
	expect("trans post-stage irq0", run(1, 0xA2000), 0);
	WdHbBeat(&hb, 0x80126000u, WD_HB_STAGE_GAME);
	expect("trans full beat", run(WD_HB_GAME_MS - 1, 0xA3000), 0);

	/* #1476 Hole #1: WdHbArmEarly arms immediately before first Present/beat with WD_HB_LOAD_MS,
	 * and ClearLatched=1 unfreezes a stale WD_HB_F_LATCHED so a consecutive early-boot hang is never blind. */
	WdHbBootInit(&hb);
	hb.mode = 0u;
	WdHbArmEarly(&hb, now, 0x80127000u, 1);
	expect("early armed flag", hb.flags & WD_HB_F_ARMED, WD_HB_F_ARMED);
	expect("early recover mode", hb.mode & WD_HB_MODE_RECOVER, WD_HB_MODE_RECOVER);
	expect("early stage load", hb.stage, WD_HB_STAGE_LOAD);
	expect("early short", run(WD_HB_LOAD_MS - 1, 0xB0000), 0);
	expect("early latch", run(1, 0xB0000), 1);
	expect("early latched flag", hb.flags & WD_HB_F_LATCHED, WD_HB_F_LATCHED);
	/* Quick reboot with stale latched record -> WdHbArmEarly(ClearLatched=1) catches a second early-boot hang. */
	WdHbBootInit(&hb);
	expect("early reboot still latched", hb.flags & WD_HB_F_LATCHED, WD_HB_F_LATCHED);
	WdHbArmEarly(&hb, now, 0x80127000u, 1);
	expect("early2 unlatched and armed", hb.flags, WD_HB_F_ARMED);
	expect("early2 latch", run(WD_HB_LOAD_MS, 0xC0000), 1);

	/* Slice 1's block came through all of it sealed and unchanged. */
	expect("rb untouched end", wd_rb_valid(&m.rb) && m.rb.cause == WD_CAUSE_NONE && m.rb.fails == 0 && m.rb.stage == WD_STAGE_GAME_INIT, 1);
	puts(fails ? "FAILURES" : "ok");
	return fails != 0;
}
`

func buildWdDriver(t *testing.T) string {
	t.Helper()
	hdr, err := os.ReadFile(filepath.Join("..", "..", "oxos", "kernel", "src", "diagnostics", "wd_rb.h"))
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, "wd_rb.h"), bytes.ReplaceAll(hdr, []byte("\r\n"), []byte("\n")), 0o644); err != nil {
		t.Fatal(err)
	}
	src := filepath.Join(dir, "wd.c")
	if err := os.WriteFile(src, []byte(wdDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	probe := filepath.Join(dir, "probe.c")
	if err := os.WriteFile(probe, []byte("int main(void) { return 0; }\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "wd")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	flags := []string{"-O2", "-Wall", "-Wextra", "-Werror", "-std=gnu11"}
	var tried strings.Builder
	for _, cc := range hostCCs() {
		env := append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		cmd := exec.Command(cc, append(append([]string{}, flags...), "-o", filepath.Join(dir, "probe"), probe)...)
		cmd.Env = env
		if out, err := cmd.CombinedOutput(); err != nil {
			fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
			continue
		}
		cmd = exec.Command(cc, append(append([]string{}, flags...), "-o", exe, src)...)
		cmd.Env = env
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("%s builds programs but not the watchdog driver:\n%s", cc, out)
		}
		return exe
	}
	t.Skipf("no host C compiler can build a program (set H7_HOST_CC to one that can):\n%s", tried.String())
	return ""
}

func TestWatchdogS2(t *testing.T) {
	exe := buildWdDriver(t)
	cmd := exec.Command(exe)
	var out, errb bytes.Buffer
	cmd.Stdout = &out
	cmd.Stderr = &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("driver: %v\nstdout:\n%s\nstderr:\n%s", err, out.String(), errb.String())
	}
	got := strings.ReplaceAll(out.String(), "\r\n", "\n")
	if strings.Contains(got, "FAIL") || !strings.HasSuffix(got, "ok\n") {
		t.Fatalf("driver output:\n%s", got)
	}
	for _, line := range []string{"size 64 64\n", "offsets 0 4 5 6 7 8 9 10 12 16 20 24 28 32 60\n", "game latch 1\n", "paused calls 3\n",
		"load hang ms 12000\n", "rb untouched end 1\n"} {
		if !strings.Contains(got, line) {
			t.Errorf("driver output lacks %q:\n%s", line, got)
		}
	}
}
