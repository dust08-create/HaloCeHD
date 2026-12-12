package main

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"testing"
)

// #789 (D-arch-264 / D-arch-265). The console's boot measurement of the CPU cycle counter rate, src/pf_cal.h, runs here as the console's own code: the test compiles
// that very header with the PC's C compiler behind a driver that supplies the two clocks it reads. The driver models the hardware, not the code under test: a PM timer
// (3.375 MHz, masked to 24 bits by the header; the model gives 32 bits and a start value near the wrap), a cycle counter at a chosen MHz (32 bits, a start value near
// the wrap), and the cost of each read (1000 ns for a port read, 30 ns for rdtsc), so a window of 6750 PM ticks takes about 2000 reads. An optional interrupt adds 150 us
// of time at one chosen read; both clocks see it, as on the console. Nothing of the measurement is re-implemented in Go: the expected value is the MHz the model was built with.

const calDriver = `
typedef unsigned u32;
typedef unsigned long long u64;
#include <stdio.h>
static u64 now_ns;            /* the model's wall time */
static u64 pm_off, tsc_off;   /* counters at time 0 */
static u32 mhz;               /* cycles per us of the modelled CPU (0 = a counter that does not run) */
static int pm_stuck;          /* 1 = the PM timer does not advance */
static u32 reads, isr_at;     /* an interrupt of 150 us at read number isr_at (0 = none) */
static u32 sim_pm(void)
{
    now_ns += 1000;
    if (isr_at && ++reads == isr_at) now_ns += 150000;
    return pm_stuck ? (u32)pm_off : (u32)(pm_off + now_ns * 3375u / 1000000u);
}
static u32 sim_tsc(void)
{
    now_ns += 30;
    return (u32)(tsc_off + now_ns * mhz / 1000u);
}
#define CAL_PM()  sim_pm()
#define CAL_TSC() sim_tsc()
#include "pf_cal.h"
int main(void)
{
    unsigned long long start, po, to;
    unsigned f, stuck, isr;
    while (scanf("%u %llu %llu %llu %u %u", &f, &start, &po, &to, &stuck, &isr) == 6) {
        u32 dt = 0, dp = 0, r;
        mhz = f; now_ns = start; pm_off = po; tsc_off = to; pm_stuck = (int)stuck; isr_at = isr; reads = 0;
        r = cal_measure(&dt, &dp);
        printf("%u %u %u\n", r, dt, dp);
    }
    return 0;
}
`

func buildCalDriver(t *testing.T) string {
	t.Helper()
	src, err := filepath.Abs(filepath.Join("..", "..", "src"))
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	c := filepath.Join(dir, "cal.c")
	if err := os.WriteFile(c, []byte(calDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "cal")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	for _, cc := range hostCCs() {
		cmd := exec.Command(cc, "-Wall", "-Werror", "-O1", "-I", src, "-o", exe, c)
		cmd.Env = append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		out, err := cmd.CombinedOutput()
		if err == nil {
			return exe
		}
		fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
	}
	t.Fatalf("no host C compiler built src/pf_cal.h with the test driver (set H7_HOST_CC to one that has the C library headers):\n%s", tried.String())
	return ""
}

type calCase struct {
	name                 string
	mhz                  uint
	start, pmOff, tscOff uint64
	stuck, isr           uint
}

func runCal(t *testing.T, exe string, cases []calCase) [][3]uint64 {
	t.Helper()
	var in strings.Builder
	for _, c := range cases {
		fmt.Fprintf(&in, "%d %d %d %d %d %d\n", c.mhz, c.start, c.pmOff, c.tscOff, c.stuck, c.isr)
	}
	cmd := exec.Command(exe)
	cmd.Stdin = strings.NewReader(in.String())
	out, err := cmd.Output()
	if err != nil {
		t.Fatal(err)
	}
	lines := strings.Split(strings.TrimSpace(strings.ReplaceAll(string(out), "\r", "")), "\n")
	if len(lines) != len(cases) {
		t.Fatalf("driver answered %d lines for %d cases", len(lines), len(cases))
	}
	res := make([][3]uint64, len(lines))
	for i, l := range lines {
		f := strings.Fields(l)
		if len(f) != 3 {
			t.Fatalf("bad driver line %q", l)
		}
		for j := range f {
			v, err := strconv.ParseUint(f[j], 10, 64)
			if err != nil {
				t.Fatal(err)
			}
			res[i][j] = v
		}
	}
	return res
}

// The rate at each CPU speed the ticket names, from a stock 733 MHz to 2 GHz, with the start of the window and the starting values of both counters varied (a PM start
// just under its 24-bit wrap, a cycle counter just under its 32-bit wrap), with and without an interrupt inside the window: the answer is the model's MHz, within 1.
func TestCpuRateMeasuredAtEverySpeed(t *testing.T) {
	exe := buildCalDriver(t)
	var cases []calCase
	for _, f := range []uint{733, 1000, 1400, 2000} {
		for _, s := range []uint64{0, 333, 1_000_777, 987_654_321} {
			for _, po := range []uint64{0, 0xFFF000, 0xFFFFFFF0 - 3000, 123456789} {
				for _, to := range []uint64{0, 0xFFE00000, 0xFFFFFFFF - 1000, 77777777} {
					for _, isr := range []uint{0, 17, 900} {
						cases = append(cases, calCase{fmt.Sprintf("%d MHz start %d pm %#x tsc %#x isr %d", f, s, po, to, isr), f, s, po, to, 0, isr})
					}
				}
			}
		}
	}
	for i, r := range runCal(t, exe, cases) {
		c := cases[i]
		d := int64(r[0]) - int64(c.mhz)
		if d < -1 || d > 1 {
			t.Errorf("%s: measured %d MHz (window %d cycles over %d PM ticks)", c.name, r[0], r[1], r[2])
		}
		if r[2] < 6750 || r[2] > 6760 {
			t.Errorf("%s: window of %d PM ticks, want 6750 to 6760 (2 ms)", c.name, r[2])
		}
	}
}

// A counter that reads as a stock 733 MHz is measured as 733 (what a BIOS that scales the counter shows the game's own code is what is measured, so nothing is scaled twice),
// and the two failures that must leave the boot default alone give 0: a PM timer that does not run, a cycle counter that does not run.
func TestCpuRateFailuresGiveZero(t *testing.T) {
	exe := buildCalDriver(t)
	cases := []calCase{
		{"a BIOS-scaled counter on a 1400 MHz CPU reads 733", 733, 5, 0, 0, 0, 0},
		{"the PM timer does not run", 1400, 0, 0, 0, 1, 0},
		{"the cycle counter does not run", 0, 0, 0, 0, 0, 0},
		{"a counter at 100 MHz is not a CPU", 100, 0, 0, 0, 0, 0},
		{"a counter at 9000 MHz is not a CPU", 9000, 0, 0, 0, 0, 0},
	}
	want := []uint64{733, 0, 0, 0, 0}
	for i, r := range runCal(t, exe, cases) {
		d := int64(r[0]) - int64(want[i])
		if d < -1 || d > 1 {
			t.Errorf("%s: got %d, want %d", cases[i].name, r[0], want[i])
		}
	}
}
