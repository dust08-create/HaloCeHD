package main

import (
	"context"
	"errors"
	"testing"
	"time"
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
	pass := &Check{ID: "pass", Budget: time.Second, Run: func(context.Context, *Env) ([]Finding, error) { return nil, nil }}
	fail := &Check{ID: "fail", Budget: time.Second, Run: func(context.Context, *Env) ([]Finding, error) {
		return []Finding{{Rule: "r", Msg: "m", Fix: "f"}}, nil
	}}
	tool := &Check{ID: "tool", Budget: time.Second, Run: func(context.Context, *Env) ([]Finding, error) { return nil, errors.New("no such tool") }}
	skipped := &Check{ID: "skipped", Budget: time.Second}
	ds := append(decide(pass, fail, tool), Decision{Check: skipped, Because: "nothing changed"})
	rows := runChecks(context.Background(), e, ds)
	want := []string{VPass, VFail, VTool, VSkipped}
	for i, w := range want {
		if rows[i].Verdict != w {
			t.Errorf("%s: %s, want %s", rows[i].ID, rows[i].Verdict, w)
		}
	}
	if rows[2].ToolError != "no such tool" || len(rows[1].Findings) != 1 || rows[3].SkippedBecause != "nothing changed" {
		t.Errorf("rows lost detail: %+v", rows)
	}
	if got := aggregate(rows); got != VFail {
		t.Errorf("aggregate %s", got)
	}
}

// A check that never returns on its own is cancelled when the injected clock passes its budget: BUDGET, never a
// pass, and the check saw its context cancelled (that is what kills its process tree). No sleeping: the test
// moves the fake clock when the runner has armed the budget timer.
func TestRunnerBudgetOverrun(t *testing.T) {
	clk := newFakeClock()
	e := &Env{Clock: clk}
	cancelled := make(chan struct{})
	slow := &Check{ID: "slow", Budget: 10 * time.Second, Run: func(ctx context.Context, _ *Env) ([]Finding, error) {
		<-ctx.Done()
		close(cancelled)
		return nil, ctx.Err()
	}}
	go func() {
		<-clk.registered
		clk.Advance(10 * time.Second)
	}()
	rows := runChecks(context.Background(), e, decide(slow))
	select {
	case <-cancelled:
	default:
		t.Fatal("the overrun check was not cancelled")
	}
	if rows[0].Verdict != VBudget || rows[0].WallS != 10 || rows[0].BudgetS != 10 {
		t.Fatalf("got %+v", rows[0])
	}
	if aggregate(rows) != VBudget || exitFor(VBudget) != ExitBudget {
		t.Fatal("an overrun must exit 3")
	}
}

// A check that ignores its context is abandoned after the reap grace, still BUDGET.
func TestRunnerAbandonsStuckCheck(t *testing.T) {
	clk := newFakeClock()
	e := &Env{Clock: clk}
	release := make(chan struct{})
	defer close(release)
	stuck := &Check{ID: "stuck", Budget: time.Second, Run: func(context.Context, *Env) ([]Finding, error) {
		<-release
		return nil, nil
	}}
	go func() {
		<-clk.registered // the budget timer
		clk.Advance(time.Second)
		<-clk.registered // the reap-grace timer
		clk.Advance(reapGrace)
	}()
	rows := runChecks(context.Background(), e, decide(stuck))
	if rows[0].Verdict != VBudget {
		t.Fatalf("got %+v", rows[0])
	}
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
		{[]string{VBudget, VPass}, VBudget, 3},
		{[]string{VTool}, VTool, 4},
		{[]string{VTool, VBudget, VFail}, VFail, 1},
		{[]string{VTool, VBudget}, VBudget, 3},
	}
	for _, tc := range tests {
		var rs []CheckResult
		for _, v := range tc.vs {
			rs = append(rs, CheckResult{Verdict: v})
		}
		got := aggregate(rs)
		if got != tc.want {
			t.Errorf("%v: %s want %s", tc.vs, got, tc.want)
		}
		if e := exitFor(got); e != tc.exit {
			t.Errorf("%v: exit %d want %d", tc.vs, e, tc.exit)
		}
	}
	if exitFor(VRefused) != ExitRefused || ExitRefused != 2 {
		t.Error("a refusal must exit 2")
	}
}

func TestRunnerPanicIsATool(t *testing.T) {
	t.Parallel()
	e := &Env{Clock: newFakeClock()}
	boom := &Check{ID: "boom", Budget: time.Second, Run: func(context.Context, *Env) ([]Finding, error) { panic("bug") }}
	rows := runChecks(context.Background(), e, decide(boom))
	if rows[0].Verdict != VTool || rows[0].ToolError != "check panicked: bug" {
		t.Fatalf("%+v", rows[0])
	}
}
