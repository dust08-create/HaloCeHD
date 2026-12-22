package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync/atomic"
	"testing"
)

func decide(cs ...*Check) []Decision {
	var ds []Decision
	for _, c := range cs {
		ds = append(ds, Decision{Check: c, Run: true, Because: "test"})
	}
	return ds
}

func TestRunnerVerdicts(t *testing.T) {
	clk := newFakeClock()
	e := &Env{Clock: clk}
	pass := &Check{ID: "pass", Run: func(context.Context, *Env) ([]Finding, error) { return nil, nil }}
	fail := &Check{ID: "fail", Run: func(context.Context, *Env) ([]Finding, error) {
		return []Finding{{Rule: "r", Msg: "m", Fix: "f"}}, nil
	}}
	tool := &Check{ID: "tool", Run: func(context.Context, *Env) ([]Finding, error) { return nil, errors.New("no such tool") }}
	skipped := &Check{ID: "skipped"}
	ds := append(decide(pass, fail, tool), Decision{Check: skipped, Because: "nothing changed"})
	rows := runChecks(context.Background(), e, ds)
	want := []string{VPass, VFail, VTool, VSkipped}
	for i, w := range want {
		if rows[i].Verdict != w {
			t.Errorf("%s: %s, want %s", rows[i].ID, rows[i].Verdict, w)
		}
	}
	errIf(t, rows[2].ToolError != "no such tool" || len(rows[1].Findings) != 1 || rows[3].SkippedBecause != "nothing changed", "rows lost detail: %+v", rows)
	if got := aggregate(rows); got != VFail {
		t.Errorf("aggregate %s", got)
	}
}

// No check has a time limit: a slow check is judged on what it finds. Only the whole run has one (gateTimeout): past it the
// checks still going are cancelled (they see their context end, which kills their process trees) and the rows are TOOL,
// never a pass. No sleeping: the test moves the fake clock when the runner has armed the timer.
func TestRunnerGateTimeout(t *testing.T) {
	clk := newFakeClock()
	e := &Env{Clock: clk}
	cancelled, started := make(chan struct{}), make(chan struct{})
	slow := &Check{ID: "slow", Run: func(ctx context.Context, _ *Env) ([]Finding, error) {
		close(started)
		<-ctx.Done()
		close(cancelled)
		return nil, ctx.Err()
	}}
	go func() {
		<-clk.registered
		<-started
		clk.Advance(gateTimeout)
	}()
	rows := runChecks(context.Background(), e, decide(slow))
	select {
	case <-cancelled:
	default:
		t.Fatal("the overrun check was not cancelled")
	}
	if rows[0].Verdict != VTool || rows[0].WallS != gateTimeout.Seconds() || !strings.Contains(rows[0].ToolError, "600 s limit") {
		t.Fatalf("got %+v", rows[0])
	}
	fatalIf(t, aggregate(rows) != VTool || exitFor(VTool) != 4, "the whole-gate limit must exit 4")
}

// A check that ignores its context is abandoned after the reap grace, still TOOL.
func TestRunnerAbandonsStuckCheck(t *testing.T) {
	clk := newFakeClock()
	e := &Env{Clock: clk}
	release := make(chan struct{})
	defer close(release)
	stuck := &Check{ID: "stuck", Run: func(context.Context, *Env) ([]Finding, error) {
		<-release
		return nil, nil
	}}
	go func() {
		<-clk.registered // the whole-gate timer
		clk.Advance(gateTimeout)
		<-clk.registered // the reap-grace timer
		clk.Advance(reapGrace)
	}()
	rows := runChecks(context.Background(), e, decide(stuck))
	if rows[0].Verdict != VTool {
		t.Fatalf("got %+v", rows[0])
	}
}

// The checks another check needs finish before the others start, whatever order they are listed in, and a Needs that came
// to TOOL skips its dependents.
func TestRunnerNeedsFirst(t *testing.T) {
	t.Parallel()
	e := &Env{Clock: newFakeClock()}
	var buildDone atomic.Bool
	var early atomic.Bool
	build := &Check{ID: "build", Run: func(context.Context, *Env) ([]Finding, error) {
		for range 500 {
			runtime.Gosched() // give a wrongly early start a chance to show
		}
		buildDone.Store(true)
		return nil, nil
	}}
	user := &Check{ID: "user", Needs: "build", Run: func(context.Context, *Env) ([]Finding, error) {
		early.Store(!buildDone.Load())
		return nil, nil
	}}
	other := &Check{ID: "other", Run: func(context.Context, *Env) ([]Finding, error) {
		early.Store(early.Load() || !buildDone.Load())
		return nil, nil
	}}
	runChecks(context.Background(), e, decide(user, other, build))
	fatalIf(t, early.Load(), "a check started before the build finished")
	broken := &Check{ID: "build", Run: func(context.Context, *Env) ([]Finding, error) { return nil, errors.New("no gcc") }}
	rows := runChecks(context.Background(), e, decide(user, broken))
	fatalIf(t, rows[0].Verdict != VSkipped || rows[1].Verdict != VTool, "%+v", rows)
}

// A check's row carries the CPU time of the processes it started (a real child here: the test binary itself).
func TestRunnerCPUSeconds(t *testing.T) {
	e := &Env{Clock: newFakeClock()}
	c := &Check{ID: "cpu", Run: func(ctx context.Context, _ *Env) ([]Finding, error) {
		os.Setenv("H7_HELPER", "spin") // the test binary's TestMain spins and exits
		defer os.Unsetenv("H7_HELPER")
		_, _, err := runCmd(ctx, "", nil, os.Args[0])
		return nil, err
	}}
	rows := runChecks(context.Background(), e, decide(c))
	if rows[0].Verdict != VPass || rows[0].CPUS < 0.1 {
		t.Fatalf("%+v", rows[0])
	}
}

// The gate log gets one line per row that ran: time, head, merge, check, verdict, wall, cpu.
func TestGateLog(t *testing.T) {
	d := t.TempDir()
	t.Setenv("H7_STATE", d)
	appendGateLog(&Report{Head: "0123456789abcdef", Merge: true, Checks: []CheckResult{
		{ID: "a", Verdict: VPass, WallS: 1.5, CPUS: 2.25}, {ID: "b", Verdict: VSkipped}}})
	b, err := os.ReadFile(filepath.Join(d, "gate.tsv"))
	if err != nil {
		t.Fatal(err)
	}
	f := strings.Split(strings.TrimSpace(string(b)), "\t")
	fatalIf(t, len(f) != 7 || strings.Count(string(b), "\n") != 1 || f[1] != "01234567" || f[2] != "true" || f[3] != "a" || f[4] != VPass || f[5] != "1.50" || f[6] != "2.25", "gate log %q", b)
}

func TestAggregateAndExit(t *testing.T) {
	t.Parallel()
	tests := []struct {
		vs   []string
		want string
		exit int
	}{
		{nil, VPass, 0},
		{[]string{VPass, VSkipped}, VPass, 0},
		{[]string{VPass, VFail}, VFail, 1},
		{[]string{VTool}, VTool, 4},
		{[]string{VTool, VFail}, VFail, 1},
	}
	for _, tc := range tests {
		var rs []CheckResult
		for _, v := range tc.vs {
			rs = append(rs, CheckResult{Verdict: v})
		}
		got := aggregate(rs)
		errIf(t, got != tc.want, "%v: %s want %s", tc.vs, got, tc.want)
		if e := exitFor(got); e != tc.exit {
			t.Errorf("%v: exit %d want %d", tc.vs, e, tc.exit)
		}
	}
	errIf(t, exitFor(VRefused) != ExitRefused || ExitRefused != 2, "a refusal must exit 2")
}

func TestRunnerPanicIsATool(t *testing.T) {
	t.Parallel()
	e := &Env{Clock: newFakeClock()}
	boom := &Check{ID: "boom", Run: func(context.Context, *Env) ([]Finding, error) { panic("bug") }}
	rows := runChecks(context.Background(), e, decide(boom))
	if rows[0].Verdict != VTool || rows[0].ToolError != "check panicked: bug" {
		t.Fatalf("%+v", rows[0])
	}
}

// A check with no FAIL since the 50th most recent merge run expires; core, caught, new and named checks still run, and a TOOL row is no catch (D-proc-290).
func TestExpiry(t *testing.T) {
	t.Setenv("H7_STATE", t.TempDir())
	find := func(id string) *Check {
		return &Check{ID: id, Core: id == "core", Always: true, AlwaysWhy: "t", Run: func(context.Context, *Env) ([]Finding, error) { return []Finding{{Rule: "r"}}, nil }}
	}
	cs := []*Check{find("quiet"), find("caught"), find("core"), find("tool"), find("new")}
	run := func(ds []Decision) []CheckResult {
		return runChecks(context.Background(), &Env{Clock: newFakeClock()}, ds)
	}
	row := func(i int, id, v string) {
		appendState("gate.tsv", fmt.Sprintf("2026-12-01T00:00:%02dZ\th\ttrue\t%s\t%s\t1\t1\n", i, id, v))
	}
	for i := range 49 {
		row(i, "quiet", VPass)
		row(i, "core", VPass)
		row(i, "tool", VTool)
	}
	if rows := run(Select(cs, nil, nil, false)); rows[0].Verdict != VFail {
		t.Fatalf("49 merge runs expire nothing: %+v", rows[0])
	}
	row(49, "caught", VFail)
	row(49, "quiet", VPass)
	rows := run(Select(cs, nil, nil, false))
	for i, want := range []string{VSkipped, VFail, VFail, VSkipped, VFail} {
		if rows[i].Verdict != want {
			t.Errorf("%s: %s want %s", cs[i].ID, rows[i].Verdict, want)
		}
	}
	if !strings.Contains(rows[0].SkippedBecause, "expired") {
		t.Errorf("reason %q", rows[0].SkippedBecause)
	}
	if r := run(Select(cs[:1], nil, []string{"quiet"}, false)); r[0].Verdict != VFail {
		t.Errorf("a named check still runs: %+v", r[0])
	}
}

// A check pulled in only via Needs for a dependent that expired is skipped; another active dependent keeps it running (#1103).
func TestExpirySkipsOrphanNeeds(t *testing.T) {
	t.Setenv("H7_STATE", t.TempDir())
	for i := range 50 {
		appendState("gate.tsv", fmt.Sprintf("2026-12-01T00:00:%02dZ\th\ttrue\tdep1\t%s\t1\t1\n", i, VPass))
	}
	var buildRan atomic.Int32
	build := &Check{ID: "build", Inputs: []string{"src/**"}, Run: func(context.Context, *Env) ([]Finding, error) { buildRan.Add(1); return nil, nil }}
	dep1 := &Check{ID: "dep1", Inputs: []string{"tools/**"}, Needs: "build", Run: func(context.Context, *Env) ([]Finding, error) { return nil, nil }}
	dep2 := &Check{ID: "dep2", Inputs: []string{"tools/**"}, Needs: "build", Run: func(context.Context, *Env) ([]Finding, error) { return nil, nil }}
	ch := []Change{{Status: 'M', Path: "tools/h7/a.go"}}
	rows := runChecks(context.Background(), &Env{Clock: newFakeClock()}, Select([]*Check{build, dep1}, ch, nil, false))
	if rows[0].Verdict != VSkipped || rows[1].Verdict != VSkipped || buildRan.Load() != 0 {
		t.Fatalf("orphan build must be skipped when sole dependent expired: ran=%d rows=%+v", buildRan.Load(), rows)
	}
	rows = runChecks(context.Background(), &Env{Clock: newFakeClock()}, Select([]*Check{build, dep1, dep2}, ch, nil, false))
	if rows[0].Verdict != VPass || rows[1].Verdict != VSkipped || rows[2].Verdict != VPass || buildRan.Load() != 1 {
		t.Fatalf("active dependent must keep build running: ran=%d rows=%+v", buildRan.Load(), rows)
	}
}
