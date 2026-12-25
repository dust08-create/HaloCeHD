package main

import (
	"context"
	"runtime"
	"runtime/debug"
	"slices"
	"strings"
	"time"
)

// reapGrace is how long the runner waits, after cancelling a check, for it to return before it abandons the goroutine.
// Read from the injected clock.
const reapGrace = 5 * time.Second

// gateTimeout is the only time limit (#873): the whole run. A check that is slow is slow; nothing judges it. When the run
// passes this, every check still going is cancelled and the verdict is TOOL, never a pass.
const gateTimeout = 600 * time.Second

// runChecks runs the selected checks and returns one row per decision in the decisions' order. Skipped checks get a
// SKIPPED row. The checks another check Needs (the builds) run first and finish before the rest start together, so the
// compiles never compete with the checks for the machine.
func runChecks(ctx context.Context, e *Env, ds []Decision) []CheckResult {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	go func() {
		select {
		case <-e.Clock.After(gateTimeout):
			cancel()
		case <-ctx.Done():
		}
	}()
	rows := make([]CheckResult, len(ds))
	ds = slices.Clone(ds)
	expired := expiredChecks()
	for i, d := range ds { // a check Select picked by its diff or by Always expires; one named or under --all still runs
		if d.Run && expired[d.Check.ID] && !d.Check.Core && (strings.HasPrefix(d.Because, "changed: ") || strings.HasPrefix(d.Because, "always runs: ")) {
			ds[i].Run, ds[i].Because = false, xsp("expired: no FAIL in the last %d merge runs (D-proc-290); `h7 check %s` still runs it", expiryRuns, d.Check.ID)
		}
	}
	needed := map[string]bool{}
	for _, d := range ds {
		if d.Run && d.Check.Needs != "" {
			needed[d.Check.Needs] = true
		}
	}
	for i, d := range ds { // drop a Needs check pulled in only for dependents that expired (#1103)
		if d.Run && !needed[d.Check.ID] && strings.HasPrefix(d.Because, "needed by ") {
			ds[i].Run, ds[i].Because = false, "skipped: "+strings.TrimPrefix(d.Because, "needed by ")+" expired"
		}
	}
	prevLim := debug.SetMemoryLimit(96 << 20)
	defer debug.SetMemoryLimit(prevLim)
	for phase := range 3 { // 0: needed builds, 1: fast checks, 2: gotest isolated to avoid peak RSS stacking (#1245)
		if phase == 2 {
			runtime.GC()
		}
		done := make(chan struct{}, len(ds))
		n := 0
		for i, d := range ds {
			if !d.Run {
				if phase == 0 {
					rows[i] = CheckResult{ID: d.Check.ID, Verdict: VSkipped, SkippedBecause: d.Because}
				}
				continue
			}
			wantPhase := 1
			switch {
			case needed[d.Check.ID]:
				wantPhase = 0
			case d.Check.ID == "gotest":
				wantPhase = 2
			}
			if phase != wantPhase {
				continue
			}
			n++
			go func() {
				defer func() { done <- struct{}{} }()
				for j := range ds {
					if ds[j].Check.ID == d.Check.Needs && ds[j].Run && rows[j].Verdict == VTool {
						rows[i] = CheckResult{ID: d.Check.ID, Verdict: VSkipped, SkippedBecause: d.Check.Needs + " did not finish (" + VTool + "), so there is nothing to judge"}
						return
					}
				}
				rows[i] = runOne(ctx, e, d)
			}()
		}
		for ; n > 0; n-- {
			<-done
		}
	}
	return rows
}

type checkOut struct {
	fs  []Finding
	err error
}

// runOne runs one check and reports its wall time and the CPU time of the processes it started. A cancelled run (the
// whole-gate limit) is a TOOL row: nothing was judged.
func runOne(parent context.Context, e *Env, d Decision) CheckResult {
	c := d.Check
	start := e.Clock.Now()
	res := CheckResult{ID: c.ID, RanBecause: d.Because}
	m := &cpuMeter{}
	ctx := withMeter(parent, m)
	done := make(chan checkOut, 1)
	go func() {
		defer func() {
			if r := recover(); r != nil { // a bug in a check is a TOOL verdict, never a crash of the gate
				done <- checkOut{nil, xef("check panicked: %v", r)}
			}
		}()
		fs, err := c.Run(ctx, e)
		done <- checkOut{fs, err}
	}()
	var o checkOut
	select {
	case o = <-done:
	case <-parent.Done():
		select {
		case o = <-done:
		case <-e.Clock.After(reapGrace):
			o.err = parent.Err()
		}
	}
	switch {
	case o.err != nil && parent.Err() != nil:
		res.Verdict, res.ToolError = VTool, xsp("the whole gate passed its %.0f s limit, so this check was cancelled", gateTimeout.Seconds())
	case o.err != nil:
		res.Verdict, res.ToolError = VTool, capTool(o.err.Error())
	case len(o.fs) > 0:
		res.Verdict, res.Findings = VFail, o.fs
	default:
		res.Verdict = VPass
	}
	res.WallS = e.Clock.Now().Sub(start).Seconds()
	res.CPUS = m.seconds()
	res.Info = e.takeNotes(c.ID)
	return res
}
