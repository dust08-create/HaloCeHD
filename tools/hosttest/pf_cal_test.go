package hosttest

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
static int pm_stuck;          /* 1 = the PM timer does not advance; 2 = it stops 1 ms after the start */
static u64 start_ns;
static u32 reads, isr_at;     /* an interrupt of 150 us at read number isr_at, PM and TSC reads counted together (0 = none) */
static int irq_off, irq_pend; /* the interrupt flag; an interrupt that comes while it is off waits for the flag to come back */
static void sim_isr(void)     /* called at every read, before it: the interrupt comes here, or waits */
{
    if (isr_at && ++reads == isr_at) { if (irq_off) irq_pend = 1; else now_ns += 150000; }
}
static u32 sim_pm(void)
{
    u64 t;
    sim_isr();
    now_ns += 1000;
    t = now_ns;
    if (pm_stuck == 2 && t > start_ns + 1000000) t = start_ns + 1000000;
    return pm_stuck == 1 ? (u32)pm_off : (u32)(pm_off + t * 3375u / 1000000u);
}
static u32 sim_tsc(void)
{
    sim_isr();
    now_ns += 30;
    return (u32)(tsc_off + now_ns * mhz / 1000u);
}
__attribute__((unused)) static u32 sim_cli(void) { u32 f = irq_off; irq_off = 1; return f; }
__attribute__((unused)) static void sim_sti(u32 f) { irq_off = (int)f; if (!irq_off && irq_pend) { irq_pend = 0; now_ns += 150000; } }
#define CAL_PM()  sim_pm()
#define CAL_TSC() sim_tsc()
#ifdef CAL_NOCLI              /* the mutation: the interrupt switch does nothing (the code before the fix) */
#define CAL_IRQ_OFF() 0u
#define CAL_IRQ_ON(f) ((void)(f))
#else
#define CAL_IRQ_OFF() sim_cli()
#define CAL_IRQ_ON(f) sim_sti(f)
#endif
#include "pf_cal.h"
int main(void)
{
    unsigned long long start, po, to;
    unsigned f, stuck, isr;
    while (scanf("%u %llu %llu %llu %u %u", &f, &start, &po, &to, &stuck, &isr) == 6) {
        u32 dt = 0, dp = 0, r;
        mhz = f; now_ns = start; start_ns = start; pm_off = po; tsc_off = to; pm_stuck = (int)stuck; isr_at = isr; reads = 0; irq_off = 0; irq_pend = 0;
        r = cal_measure(&dt, &dp);
        printf("%u %u %u %llu\n", r, dt, dp, now_ns - start);
    }
    return 0;
}
`

func buildCalDriver(t *testing.T, defs ...string) string {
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
		args := append([]string{"-Wall", "-Werror", "-O1", "-I", src, "-o", exe, c}, defs...)
		cmd := exec.Command(cc, args...)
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

func runCal(t *testing.T, exe string, cases []calCase) [][4]uint64 {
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
	res := make([][4]uint64, len(lines))
	for i, l := range lines {
		f := strings.Fields(l)
		if len(f) != 4 {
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
	t.Parallel()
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
	t.Parallel()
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

// An interrupt of 150 us at EVERY single read of the window, PM reads and cycle counter reads alike (so also between a PM read and the rdtsc next to it, which moves one clock
// and not the other). With each pair of reads under cli the answer is the model's MHz for all of them; the returned count is the number of wrong answers.
func calSweepBad(t *testing.T, exe string) (bad, n int) {
	t.Helper()
	var cases []calCase
	for _, f := range []uint{733, 1400} {
		for isr := uint(1); isr <= 4600; isr++ {
			cases = append(cases, calCase{fmt.Sprintf("%d MHz interrupt at read %d", f, isr), f, 12345, 0xFFFFF000, 0xFFFFFC00, 0, isr})
		}
	}
	for i, r := range runCal(t, exe, cases) {
		d := int64(r[0]) - int64(cases[i].mhz)
		if d < -1 || d > 1 {
			bad++
		}
	}
	return bad, len(cases)
}

func TestCpuRateInterruptAtAnyRead(t *testing.T) {
	t.Parallel()
	if bad, n := calSweepBad(t, buildCalDriver(t)); bad != 0 {
		t.Errorf("%d of %d interrupt positions gave a wrong rate", bad, n)
	}
}

// The same sweep with the interrupt switch made a no-op (the code before the fix) must fail: the test sees the gap between a PM read and its rdtsc.
func TestCpuRateInterruptSweepSeesMissingCli(t *testing.T) {
	t.Parallel()
	if bad, _ := calSweepBad(t, buildCalDriver(t, "-DCAL_NOCLI")); bad == 0 {
		t.Errorf("no interrupt position gave a wrong rate without the interrupt switch: the model does not see the gap")
	}
}

// A PM timer that stops (never starts, or stops inside the window) ends the measurement with 0 within about 16 ms of model time (2^14 port reads of 1 us), not 1 s.
func TestCpuRateStoppedTimerEndsQuickly(t *testing.T) {
	t.Parallel()
	exe := buildCalDriver(t)
	cases := []calCase{
		{"the PM timer never runs", 1400, 0, 0, 0, 1, 0},
		{"the PM timer stops after 1 ms", 1400, 777, 0, 0, 2, 0},
	}
	for i, r := range runCal(t, exe, cases) {
		if r[0] != 0 {
			t.Errorf("%s: got %d, want 0", cases[i].name, r[0])
		}
		if r[3] > 20_000_000 {
			t.Errorf("%s: took %d us of model time, want at most 20000", cases[i].name, r[3]/1000)
		}
	}
}
