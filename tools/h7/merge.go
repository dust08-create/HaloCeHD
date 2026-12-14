package main

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// The merge result (#757, S9): `h7 gate --merge` judges the merge of HEAD into the base, not HEAD alone. A branch can
// merge textually clean onto a newer main and still not build (#746 did not compile after S3's toolCC change). The gate
// makes the merge in a temporary worktree under builds/merge/<head>-<pid>-<n> (unique per run, so concurrent runs never touch each other), runs every check there with the base unchanged, and
// stamps the PR head.

// mergeOf is what the temporary merge made.
type mergeOf struct {
	Dir       string   // the worktree builds/merge/<head8>-<pid>-<n>, unique per run (removed by Close)
	Merged    string   // sha of the merge commit (HEAD itself when it already contains the base)
	Conflicts []string // paths git could not merge; Dir is gone then
	root      string
}

// ident is the author of HEAD: the merge commit gets it, so the `emails` check judges the same identity as the branch.
func headIdentity(ctx context.Context, e *Env) (name, email string, err error) {
	o, err := e.Git(ctx, "log", "-1", "--format=%an%x00%ae", "HEAD")
	if err != nil {
		return "", "", err
	}
	f := strings.SplitN(strings.TrimRight(string(o), "\r\n"), "\x00", 2)
	if len(f) != 2 || f[1] == "" {
		return "", "", fmt.Errorf("cannot read the author of HEAD")
	}
	return f[0], f[1], nil
}

// newMerge makes the temporary worktree at the base and merges HEAD into it.
func newMerge(ctx context.Context, e *Env) (*mergeOf, error) {
	name, email, err := headIdentity(ctx, e)
	if err != nil {
		return nil, err
	}
	m := &mergeOf{root: e.Root, Dir: filepath.Join(e.Root, "builds", "merge", fmt.Sprintf("%s-%d-%d", short(e.Head), os.Getpid(), time.Now().UnixNano()%1000000))}
	if err := os.MkdirAll(filepath.Dir(m.Dir), 0o755); err != nil {
		return nil, err
	}
	if _, err := e.Git(ctx, "-c", "core.autocrlf=false", "worktree", "add", "-q", "--detach", m.Dir, e.BaseSHA); err != nil {
		return nil, err
	}
	_, err = gitIn(ctx, m.Dir, "-c", "user.name="+name, "-c", "user.email="+email, "-c", "commit.gpgsign=false",
		"-c", "core.autocrlf=false", "merge", "-q", "--no-edit", "-m", "h7 gate --merge: "+short(e.Head)+" into "+short(e.BaseSHA), e.Head)
	if err != nil {
		if ctx.Err() != nil {
			m.Close(context.Background())
			return nil, ctx.Err()
		}
		u, uerr := gitIn(ctx, m.Dir, "diff", "--name-only", "--diff-filter=U")
		for _, p := range strings.Split(strings.TrimSpace(string(u)), "\n") {
			if p = strings.TrimSpace(p); p != "" {
				m.Conflicts = append(m.Conflicts, p)
			}
		}
		m.Close(context.Background())
		if uerr != nil || len(m.Conflicts) == 0 {
			return nil, fmt.Errorf("the merge of %s into %s failed: %v", short(e.Head), short(e.BaseSHA), err)
		}
		return m, nil
	}
	o, err := gitIn(ctx, m.Dir, "rev-parse", "HEAD")
	if err != nil {
		m.Close(context.Background())
		return nil, err
	}
	m.Merged = strings.TrimSpace(string(o))
	return m, nil
}

// Close removes the worktree: its checkout, its git entry. It never fails the caller.
func (m *mergeOf) Close(ctx context.Context) {
	if m == nil {
		return
	}
	if _, err := os.Stat(m.Dir); err == nil {
		gitIn(ctx, m.root, "worktree", "remove", "--force", m.Dir)
		os.RemoveAll(m.Dir)
	}
	gitIn(ctx, m.root, "worktree", "prune")
}

// runMerged is `h7 gate --merge` after prepare accepted the committed HEAD: it judges the merge of HEAD into the base.
func runMerged(ctx context.Context, e *Env, o opts) *Report {
	rep := &Report{Base: o.base, BaseSHA: e.BaseSHA, MergeBase: e.MergeBase, Head: e.Head, Merge: true}
	tool := func(format string, a ...any) *Report {
		rep.Verdict, rep.Message = VTool, fmt.Sprintf(format, a...)
		return rep
	}
	m, err := newMerge(ctx, e)
	if err != nil {
		return tool("%v", err)
	}
	if len(m.Conflicts) > 0 {
		r := CheckResult{ID: "merge", Verdict: VFail}
		for _, p := range m.Conflicts {
			r.Findings = append(r.Findings, Finding{File: p, Rule: "merge",
				Msg: "conflicts with " + o.base + " (" + short(e.BaseSHA) + ")",
				Fix: "in the branch's worktree: h7 merge-check --apply, resolve the conflicts, commit, push, rerun h7 gate --merge"})
		}
		rep.Checks, rep.Verdict = []CheckResult{r}, VFail
		return rep
	}
	defer m.Close(context.Background())
	e2, refusal, err := prepare(ctx, m.Dir, o.base, ModeGate, clk)
	if err != nil {
		return tool("%v", err)
	}
	if refusal != nil {
		return tool("the merge worktree was refused: %s", refusal.Message)
	}
	if e2.BaseSHA != e.BaseSHA {
		return tool("%s moved from %s to %s while the merge was made; rerun", o.base, short(e.BaseSHA), short(e2.BaseSHA))
	}
	rep.Merged = e2.Head
	e2.Merged = true
	rep.Checks = runChecks(ctx, e2, Select(checks, e2.Changes, nil, o.all))
	addBudget(ctx, e2, rep)
	rep.Verdict = aggregate(rep.Checks)
	return rep
}
