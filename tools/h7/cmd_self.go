package main

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
)

// runSelf is `h7 gate --merge --self` (#818): the verdict of the h7 that the merge result would install. The installed h7
// judges with the rules of main; a change to tools/h7 itself is judged by its own rules only here. It makes the merge in a
// temporary worktree, builds tools/h7 from it into a temporary directory, removes the worktree, and runs that binary as
// `gate --merge` on the same repository (it stamps builds/gate/<head>.json, replacing the installed h7's stamp: the merge
// step reads the stamp after each run and needs a PASS from both). The binary and its directory are removed after.
func runSelf(ctx context.Context, e *Env, o opts, c *Ctx) int {
	fail := func(format string, a ...any) int {
		fmt.Fprintf(c.Err, "h7 gate --self: "+format+"\n", a...)
		return ExitTool
	}
	m, err := newMerge(ctx, e)
	if err != nil {
		return fail("%v", err)
	}
	if len(m.Conflicts) > 0 {
		fmt.Fprintf(c.Err, "h7 gate --self: the merge conflicts with %s in %v; run h7 gate --merge for the verdict\n", o.base, m.Conflicts)
		return ExitFail
	}
	defer m.Close(context.Background())
	prog, env := goTool(selfStarts(e.Root)...)
	if prog == "" {
		return fail("no Go toolchain: put go on PATH or keep toolchain/go/bin in the project folder")
	}
	tmpRoot := ""
	for _, kv := range env {
		if len(kv) > 10 && kv[:10] == "GOTMPDIR=" {
			tmpRoot = kv[10:]
		}
	}
	dir, err := os.MkdirTemp(tmpRoot, "h7self")
	if err != nil {
		return fail("%v", err)
	}
	defer os.RemoveAll(dir)
	bin := filepath.Join(dir, "h7.exe")
	if out, err := runGo(ctx, m.Dir, prog, env, "build", "-o", bin, "./tools/h7"); err != nil {
		return fail("the merge result's tools/h7 does not build: %v\n%s", err, out)
	}
	m.Close(context.Background())
	args := []string{"gate", "--merge", "-C", e.Root, "--base", o.base}
	for _, f := range []struct {
		on   bool
		flag string
	}{{o.json, "--json"}, {o.verbose, "-v"}, {o.all, "--all"}, {o.allowBase, "--allow-base"}} {
		if f.on {
			args = append(args, f.flag)
		}
	}
	cmd := exec.CommandContext(ctx, bin, args...)
	cmd.Stdout, cmd.Stderr = c.Out, c.Err
	cmd.Cancel = func() error { return killTree(cmd.Process.Pid) }
	cmd.WaitDelay = killGrace
	fmt.Fprintf(c.Err, "h7 gate --self: judging with the h7 built from the merge result\n")
	if err := cmd.Run(); err != nil {
		if ee, ok := err.(*exec.ExitError); ok {
			return ee.ExitCode()
		}
		return fail("%v", err)
	}
	return 0
}
