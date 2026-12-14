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
	allowBase          bool
	merge              bool
	self               bool
}

func addCommon(fs *flag.FlagSet, o *opts) {
	fs.StringVar(&o.dir, "C", "", "run in this repository (default: the current directory)")
	fs.StringVar(&o.base, "base", "origin/main", "the ref the change is judged against")
	fs.BoolVar(&o.json, "json", false, "print the report as JSON")
	fs.BoolVar(&o.verbose, "v", false, "one line per check: verdict, wall time, budget, why it ran or was skipped")
	fs.BoolVar(&o.all, "all", false, "run every check whatever the diff is")
	fs.BoolVar(&o.allowBase, "allow-base", false, "gate only: accept a --base other than origin/main (the stamp records it; a merge needs origin/main)")
	fs.BoolVar(&o.merge, "merge", false, "gate only: judge the MERGE of HEAD into the base (made in a temporary worktree), the result a merge needs; the stamp records merge=true")
	fs.BoolVar(&o.self, "self", false, "gate --merge only: judge with the h7 built from the merge result (see h7 help gate)")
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
	if o.merge && mode != ModeGate {
		return emit(&Report{Verdict: VRefused, Message: "--merge is for the gate: h7 gate --merge"})
	}
	if o.self && !(o.merge && mode == ModeGate) {
		return emit(&Report{Verdict: VRefused, Message: "--self goes with the merge verdict: h7 gate --merge --self"})
	}
	if mode == ModeGate && o.base != defaultBase && !o.allowBase {
		return emit(&Report{Verdict: VRefused, Message: fmt.Sprintf("the gate judges against %s; --base %s would shrink the diff (pass --allow-base to try it; the stamp records the base)", defaultBase, o.base)})
	}
	e, refusal, err := prepare(ctx, o.dir, o.base, mode, clk)
	if err != nil {
		return emit(&Report{Verdict: VTool, Message: err.Error()})
	}
	if refusal != nil {
		return emit(refusal)
	}
	if o.self {
		return runSelf(ctx, e, o, c)
	}
	rep := &Report{Base: o.base, BaseSHA: e.BaseSHA, MergeBase: e.MergeBase, Head: e.Head}
	if o.merge {
		rep = runMerged(ctx, e, o)
	} else {
		rep.Checks = runChecksRetry(ctx, e, Select(checks, e.Changes, named, o.all))
		rep.Verdict = aggregate(rep.Checks)
	}
	if mode == ModeGate {
		rep.Command = name
		rep.WallS = clk.Now().Sub(start).Seconds()
		if err := writeStamp(e, rep); err != nil {
			rep.Verdict, rep.Message = VTool, "the gate stamp could not be written: "+err.Error()
		}
	}
	return emit(rep)
}

const defaultBase = "origin/main"

func stampPath(root, head string) string {
	return filepath.Join(root, "builds", "gate", head+".json")
}

// writeStamp records the gate verdict for this head at builds/gate/<head>.json (git-ignored); the report in it
// carries base, base_sha and merge_base. The merge step must require verdict PASS, base origin/main and
// merge_base equal to `git merge-base origin/main <head>`. The old stamp was removed before the run.
func writeStamp(e *Env, rep *Report) error {
	p := stampPath(e.Root, e.Head)
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
		return err
	}
	return os.WriteFile(p, rep.JSON(), 0o644)
}
