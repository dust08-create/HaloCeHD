package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"os/exec"
	"strconv"
	"strings"
)

// merge-check: replaces tools/merge_main.sh (#757, S9). The generated code map that script regenerated is gone
// (h7 map writes into git-ignored builds/), so what is left of it is: does HEAD merge cleanly with the base, and merge
// the base into the branch.

func init() {
	register(&Cmd{
		Name:  "merge-check",
		Short: "does HEAD merge cleanly with origin/main; --apply merges it into the branch",
		Usage: "h7 merge-check [--ref origin/main] [--apply] [--offline] [-C DIR]",
		Help: `
Fetches origin's main (skip with --offline), then says whether HEAD merges cleanly with --ref without touching the
working tree (git merge-tree): CLEAN with how far behind HEAD is, or CONFLICT with the files. With --apply it merges
--ref into the checked-out branch (a clean tracked tree is required); a conflict stops there, exit 1, the merge state
left for a person to resolve and commit. This is the conflict check; the verdict a merge needs is h7 gate --merge,
which also builds and judges the merge result.
Exit: 0 clean (or merged), 1 conflict, 2 refused (dirty tree with --apply, ref does not resolve), 4 tool (git failed).
Example: h7 merge-check          h7 merge-check --apply`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			var dir, ref string
			var apply, offline bool
			fs.StringVar(&dir, "C", "", "run in this repository (default: the current directory)")
			fs.StringVar(&ref, "ref", defaultBase, "the ref HEAD is merged with")
			fs.BoolVar(&apply, "apply", false, "merge --ref into the checked-out branch")
			fs.BoolVar(&offline, "offline", false, "do not fetch first")
			return func(c *Ctx, pos []string) int {
				if len(pos) > 0 {
					fmt.Fprintf(c.Out, "h7 merge-check: REFUSED  unexpected argument %q\n", pos[0])
					return ExitRefused
				}
				return runMergeCheck(context.Background(), c, dir, ref, apply, offline)
			}
		},
	})
}

func runMergeCheck(ctx context.Context, c *Ctx, dir, ref string, apply, offline bool) int {
	refuse := func(format string, a ...any) int {
		fmt.Fprintf(c.Out, "h7 merge-check: REFUSED  "+format+"\n", a...)
		return ExitRefused
	}
	tool := func(err error) int {
		fmt.Fprintf(c.Out, "h7 merge-check: TOOL  %v\n", err)
		return ExitTool
	}
	if ref == "" || strings.HasPrefix(ref, "-") {
		return refuse("--ref must be a ref name, not %q", ref)
	}
	if dir == "" {
		dir = "."
	}
	if _, err := gitIn(ctx, dir, "rev-parse", "--show-toplevel"); err != nil {
		if errors.Is(err, exec.ErrNotFound) {
			return tool(err)
		}
		return refuse("not inside a git repository (%v)", err)
	}
	if !offline && strings.HasPrefix(ref, "origin/") {
		if _, err := gitIn(ctx, dir, "fetch", "-q", "origin", strings.TrimPrefix(ref, "origin/")); err != nil {
			return tool(fmt.Errorf("fetch failed (use --offline to judge the refs as they are): %v", err))
		}
	}
	if _, err := gitIn(ctx, dir, "rev-parse", "--verify", "--quiet", ref+"^{commit}"); err != nil {
		return refuse("%s does not resolve; run `git fetch origin` or pass --ref", ref)
	}
	if apply {
		st, err := gitIn(ctx, dir, "status", "--porcelain", "--untracked-files=no")
		if err != nil {
			return tool(err)
		}
		if strings.TrimSpace(string(st)) != "" {
			return refuse("tracked files are modified; commit or stash first")
		}
	}
	behind := 0
	if o, err := gitIn(ctx, dir, "rev-list", "--count", "HEAD.."+ref); err != nil {
		return tool(err)
	} else {
		behind, _ = strconv.Atoi(strings.TrimSpace(string(o)))
	}
	if behind == 0 {
		fmt.Fprintf(c.Out, "h7 merge-check: CLEAN  HEAD already contains %s\n", ref)
		return ExitPass
	}
	so, se, err := runCmd(ctx, dir, nil, "git", "merge-tree", "--write-tree", "--name-only", "--no-messages", ref, "HEAD")
	var xe *exec.ExitError
	switch {
	case err == nil:
		fmt.Fprintf(c.Out, "h7 merge-check: CLEAN  HEAD is %d commits behind %s; the merge is tree %s\n", behind, ref, short(strings.TrimSpace(strings.SplitN(string(so), "\n", 2)[0])))
	case errors.As(err, &xe) && xe.ExitCode() == 1:
		var files []string
		for i, l := range strings.Split(strings.TrimRight(string(so), "\r\n"), "\n") {
			if i == 0 || l == "" {
				continue
			}
			files = append(files, l)
		}
		fmt.Fprintf(c.Out, "h7 merge-check: CONFLICT  HEAD is %d commits behind %s; %d files conflict\n", behind, ref, len(files))
		for _, f := range files {
			fmt.Fprintf(c.Out, "FAIL merge %s  fix: h7 merge-check --apply, resolve the conflict, commit\n", f)
		}
		if !apply {
			return ExitFail
		}
	default:
		return tool(fmt.Errorf("git merge-tree: %v: %s", err, strings.TrimSpace(string(se))))
	}
	if !apply {
		return ExitPass
	}
	if _, err := gitIn(ctx, dir, "merge", "--no-edit", ref); err != nil {
		fmt.Fprintf(c.Out, "h7 merge-check: CONFLICT  the merge stopped; resolve the files above (git status), commit, then rerun the gate\n")
		return ExitFail
	}
	head, _ := gitIn(ctx, dir, "rev-parse", "--short", "HEAD")
	fmt.Fprintf(c.Out, "h7 merge-check: merged %s into the branch; HEAD is %s\n", ref, strings.TrimSpace(string(head)))
	return ExitPass
}
