package main

import (
	"context"
	"flag"
	"fmt"
	"os"
	"path/filepath"
)

// check and gate share one flow (runVerdict) and one flag set.

type opts struct {
	dir, base          string
	json, verbose, all bool
}

func addCommon(fs *flag.FlagSet, o *opts) {
	fs.StringVar(&o.dir, "C", "", "run in this repository (default: the current directory)")
	fs.StringVar(&o.base, "base", "origin/main", "the ref the change is judged against")
	fs.BoolVar(&o.json, "json", false, "print the report as JSON")
	fs.BoolVar(&o.verbose, "v", false, "one line per check: verdict, wall time, budget, why it ran or was skipped")
	fs.BoolVar(&o.all, "all", false, "run every check whatever the diff is")
}

func init() {
	register(&Cmd{
		Name:  "check",
		Short: "author pass: the checks the diff selects, on the working tree",
		Usage: "h7 check [ID...] [flags]",
		Help: `
Judges the working tree (staged, unstaged and untracked files) against --base. Only the checks the diff selects
run; each is listed with why it ran or was skipped in -v and --json. Naming IDs runs exactly those.
Example: h7 check            h7 check no-python exec-bit -v`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			var o opts
			addCommon(fs, &o)
			return func(c *Ctx, pos []string) int { return runVerdict(c, ModeCheck, o, pos) }
		},
	})
}

func knownID(id string) bool {
	for _, c := range checks {
		if c.ID == id {
			return true
		}
	}
	return false
}

// runVerdict is the flow behind `h7 check` and `h7 gate`: resolve the range, select by the diff, run under
// budgets, print the verdict and return its exit code.
func runVerdict(c *Ctx, mode Mode, o opts, named []string) int {
	name := "check"
	if mode == ModeGate {
		name = "gate"
	}
	ctx := context.Background()
	start := clk.Now()
	emit := func(r *Report) int {
		r.Command = name
		r.WallS = clk.Now().Sub(start).Seconds()
		if o.json {
			c.Out.Write(r.JSON())
		} else {
			fmt.Fprint(c.Out, r.Text(o.verbose))
		}
		return exitFor(r.Verdict)
	}
	for _, id := range named {
		if !knownID(id) {
			return emit(&Report{Verdict: VRefused, Message: fmt.Sprintf("unknown check %q; the checks are: %s", id, allIDs())})
		}
	}
	if mode == ModeGate && len(named) > 0 {
		return emit(&Report{Verdict: VRefused, Message: "the gate runs the whole selection; name checks with `h7 check ID...`"})
	}
	e, refusal, err := prepare(ctx, o.dir, o.base, mode, clk)
	if err != nil {
		return emit(&Report{Verdict: VTool, Message: err.Error()})
	}
	if refusal != nil {
		return emit(refusal)
	}
	rep := &Report{Base: o.base, MergeBase: e.MergeBase, Head: e.Head}
	rep.Checks = runChecks(ctx, e, Select(checks, e.Changes, named, o.all))
	rep.Verdict = aggregate(rep.Checks)
	code := emit(rep)
	if mode == ModeGate {
		if err := writeStamp(e, rep); err != nil {
			fmt.Fprintf(c.Err, "h7: warning: stamp not written: %v\n", err)
		}
	}
	return code
}

// writeStamp records the gate verdict for this head at builds/gate/<head>.json (git-ignored). A merge needs a
// stamp whose verdict is PASS for the PR head.
func writeStamp(e *Env, rep *Report) error {
	dir := filepath.Join(e.Root, "builds", "gate")
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return err
	}
	return os.WriteFile(filepath.Join(dir, e.Head+".json"), rep.JSON(), 0o644)
}
