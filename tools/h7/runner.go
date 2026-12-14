package main

import (
	"context"
	"fmt"
	"sync"
	"time"
)

// reapGrace is how long the runner waits, after cancelling an overrun check, for it to return before it
// abandons the goroutine. Read from the injected clock.
const reapGrace = 5 * time.Second

// runChecks runs every selected check in parallel, each under its own budget, and returns one row per decision
// in the decisions' order. Skipped checks get a SKIPPED row.
func runChecks(ctx context.Context, e *Env, ds []Decision) []CheckResult {
	rows := make([]CheckResult, len(ds))
	fin := make([]chan struct{}, len(ds)) // closed when row i is final
	for i := range fin {
		fin[i] = make(chan struct{})
	}
	var wg sync.WaitGroup
	for i, d := range ds {
		if !d.Run {
			rows[i] = CheckResult{ID: d.Check.ID, Verdict: VSkipped, BudgetS: d.Check.Budget.Seconds(), SkippedBecause: d.Because}
			close(fin[i])
			continue
		}
		wg.Add(1)
		go func() {
			defer wg.Done()
			defer close(fin[i])
			if n := d.Check.Needs; n != "" {
				for j := range ds {
					if ds[j].Check.ID == n && ds[j].Run {
						<-fin[j] // the needed check honours ctx and its own budget, so this ends
						if rows[j].Verdict == VBudget || rows[j].Verdict == VTool {
							rows[i] = CheckResult{ID: d.Check.ID, Verdict: VSkipped, BudgetS: d.Check.Budget.Seconds(),
								SkippedBecause: n + " did not finish (" + rows[j].Verdict + "), so there is nothing to judge"}
							return
						}
					}
				}
			}
			rows[i] = runOne(ctx, e, d)
		}()
	}
	wg.Wait()
	return rows
}

type checkOut struct {
	fs  []Finding
	err error
}

// runOne runs one check under its budget. On overrun it cancels the check's context (which kills the process
// tree of every command the check started) and reports BUDGET: an overrun is never a pass, whatever the check
// would have said.
func runOne(parent context.Context, e *Env, d Decision) CheckResult {
	c := d.Check
	start := e.Clock.Now()
	res := CheckResult{ID: c.ID, BudgetS: c.Budget.Seconds(), RanBecause: d.Because}
	ctx, cancel := context.WithCancel(parent)
	defer cancel()
	done := make(chan checkOut, 1)
	go func() {
		defer func() {
			if r := recover(); r != nil { // a bug in a check is a TOOL verdict, never a crash of the gate
				done <- checkOut{nil, fmt.Errorf("check panicked: %v", r)}
			}
		}()
		fs, err := c.Run(ctx, e)
		done <- checkOut{fs, err}
	}()
	select {
	case o := <-done:
		switch {
		case o.err != nil:
			res.Verdict, res.ToolError = VTool, capTool(o.err.Error())
		case len(o.fs) > 0:
			res.Verdict, res.Findings = VFail, o.fs
		default:
			res.Verdict = VPass
		}
	case <-e.Clock.After(c.Budget):
		cancel()
		select {
		case <-done:
		case <-e.Clock.After(reapGrace):
		}
		res.Verdict = VBudget
	}
	res.WallS = e.Clock.Now().Sub(start).Seconds()
	res.Info = e.takeNotes(c.ID)
	return res
}

// runChecksRetry is runChecks plus one rerun (#866): a check that failed only on its time budget is rerun once, alone (after
// every other check ended, the caller still holds the PC seat), and its second row replaces the first with the first run's
// wall time kept in FirstWallS. A check skipped because its Needs overran is rerun after the one it needs. A second overrun
// stays BUDGET.
func runChecksRetry(ctx context.Context, e *Env, ds []Decision) []CheckResult {
	rows := runChecks(ctx, e, ds)
	redone := map[string]bool{}
	for i, d := range ds {
		skippedByNeed := rows[i].Verdict == VSkipped && d.Run && d.Check.Needs != "" && redone[d.Check.Needs]
		if rows[i].Verdict != VBudget && !skippedByNeed {
			continue
		}
		first := rows[i].WallS
		rows[i] = runOne(ctx, e, d)
		rows[i].FirstWallS = first
		redone[d.Check.ID] = true
		if rows[i].Verdict == VBudget {
			rows[i].Info = append(rows[i].Info, fmt.Sprintf("%s overran twice (%.1fs, then %.1fs alone)", d.Check.ID, first, rows[i].WallS))
		} else if first > 0 {
			rows[i].Info = append(rows[i].Info, fmt.Sprintf("%s overran its %.0fs budget once (%.1fs under load) and passed its rerun alone in %.1fs", d.Check.ID, rows[i].BudgetS, first, rows[i].WallS))
		}
	}
	return rows
}
