package main

import (
	"bytes"
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// A check that overran is rerun once alone: a pass the second time is PASS with the first wall kept; the info line names both.
func TestRunnerBudgetRerun(t *testing.T) {
	clk := newFakeClock()
	e := &Env{Clock: clk}
	calls := 0
	c := &Check{ID: "slow", Budget: 10 * time.Second, Run: func(ctx context.Context, _ *Env) ([]Finding, error) {
		calls++
		if calls == 1 {
			<-ctx.Done()
			return nil, ctx.Err()
		}
		return nil, nil
	}}
	go func() {
		<-clk.registered
		clk.Advance(10 * time.Second)
	}()
	rows := runChecksRetry(context.Background(), e, decide(c))
	if calls != 2 || rows[0].Verdict != VPass || rows[0].FirstWallS != 10 || len(rows[0].Info) != 1 || !strings.Contains(rows[0].Info[0], "rerun alone") {
		t.Fatalf("calls %d, row %+v", calls, rows[0])
	}
}

// The seat: a second run waits for the first, and the waiting message names the holder.
func TestSeatQueues(t *testing.T) {
	t.Setenv("H7_GATE_LOCK", filepath.Join(t.TempDir(), "gate.lock"))
	t.Setenv("H7_GATE_LOCKED", "")
	var e1, e2 bytes.Buffer
	rel1 := acquireGateLock(&e1, "check")
	os.Setenv("H7_GATE_LOCKED", "") // the first holder's marker is for its children, not for this test's second taker
	got := make(chan func(), 1)
	go func() { got <- acquireGateLock(&e2, "test") }()
	select {
	case <-got:
		t.Fatal("the second run took the seat while it was held")
	case <-time.After(300 * time.Millisecond): // real time: the lock uses real timers
	}
	rel1()
	rel2 := <-got
	rel2()
	if !strings.Contains(e2.String(), "held by [h7 check, pid ") {
		t.Fatalf("waiting message: %q", e2.String())
	}
}
