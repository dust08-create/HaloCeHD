package main

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
)

// push-hook (D-proc-42, replaces tests/host/test_push_hook.py): the pre-push hook refuses direct pushes to
// main and v1, lets other branches through, and refuses deleting main. The hook is run for real under a POSIX
// shell, fed git's stdin format (<local ref> <local sha> <remote ref> <remote sha>).

const hookPath = "tools/hooks/pre-push"

func init() {
	registerCheck(&Check{
		ID:     "push-hook",
		Short:  "tools/hooks/pre-push refuses main and v1, lets other branches through",
		Rule:   "D-proc-42",
		Inputs: []string{"tools/hooks/**"},
		Budget: 10 * time.Second,
		Run:    checkPushHook,
	})
}

var hookSHA = strings.Repeat("a", 40)

type hookCase struct {
	name     string
	line     string
	wantExit int
	wantErr  string // substring of stderr when refused
}

var hookCases = []hookCase{
	{"push to main", "refs/heads/work " + hookSHA + " refs/heads/main " + hookSHA, 1, "pull request"},
	{"push to v1", "refs/heads/work " + hookSHA + " refs/heads/v1 " + hookSHA, 1, "pull request"},
	{"push to a work branch", "refs/heads/work " + hookSHA + " refs/heads/some-ticket " + hookSHA, 0, ""},
	{"push to main-fix (a name that only starts like main)", "refs/heads/work " + hookSHA + " refs/heads/main-fix " + hookSHA, 0, ""},
	{"delete main", "(delete) " + strings.Repeat("0", 40) + " refs/heads/main " + hookSHA, 1, ""},
}

// findShell returns a POSIX shell: `sh` on PATH, else the bash of Git for Windows (never System32's WSL launcher).
func findShell() (string, error) {
	if p, err := exec.LookPath("sh"); err == nil {
		return p, nil
	}
	var cands []string
	if g, err := exec.LookPath("git"); err == nil {
		if r, err := filepath.EvalSymlinks(g); err == nil {
			root := filepath.Dir(filepath.Dir(r))
			cands = append(cands, filepath.Join(root, "bin", "bash.exe"), filepath.Join(root, "usr", "bin", "sh.exe"),
				filepath.Join(filepath.Dir(root), "bin", "bash.exe"))
		}
	}
	for _, v := range []string{"ProgramFiles", "ProgramW6432"} {
		if d := os.Getenv(v); d != "" {
			cands = append(cands, filepath.Join(d, "Git", "bin", "bash.exe"))
		}
	}
	bad := strings.ToLower(filepath.Join(os.Getenv("SystemRoot"), "System32"))
	for _, c := range cands {
		if _, err := os.Stat(c); err == nil && !strings.HasPrefix(strings.ToLower(c), bad) {
			return c, nil
		}
	}
	return "", errors.New("no POSIX shell: put sh on PATH or install Git for Windows")
}

func checkPushHook(ctx context.Context, e *Env) ([]Finding, error) {
	body, err := e.Read(ctx, hookPath)
	if err != nil {
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		return []Finding{{File: hookPath, Rule: "push-hook", Msg: "the pre-push hook is missing", Fix: "restore tools/hooks/pre-push from main"}}, nil
	}
	sh, err := findShell()
	if err != nil {
		return nil, err
	}
	dir, err := os.MkdirTemp("", "h7-hook-")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(dir)
	hook := filepath.Join(dir, "pre-push")
	// a working-tree hook saved with CRLF would break under sh; the committed blob has LF only
	if err := os.WriteFile(hook, bytes.ReplaceAll(body, []byte("\r"), nil), 0o755); err != nil {
		return nil, err
	}
	return runHookCases(ctx, sh, dir, filepath.ToSlash(hook)), nil
}

func runHookCases(ctx context.Context, sh, dir, hook string) []Finding {
	var out []Finding
	bad := func(c hookCase, msg string) {
		out = append(out, Finding{File: hookPath, Rule: "push-hook", Msg: c.name + ": " + msg,
			Fix: "tools/hooks/pre-push must exit 1 with a `pull request` message for pushes to refs/heads/main and refs/heads/v1 (and deleting main), exit 0 otherwise"})
	}
	for _, c := range hookCases {
		_, se, err := runCmd(ctx, dir, []byte(c.line+"\n"), sh, hook, "origin", "url")
		code := 0
		var ee *exec.ExitError
		switch {
		case ctx.Err() != nil:
			return out
		case errors.As(err, &ee):
			code = ee.ExitCode()
		case err != nil:
			bad(c, fmt.Sprintf("could not run the hook: %v", err))
			continue
		}
		if code != c.wantExit {
			bad(c, fmt.Sprintf("exit %d, want %d", code, c.wantExit))
		} else if c.wantErr != "" && !strings.Contains(string(se), c.wantErr) {
			bad(c, fmt.Sprintf("stderr lacks %q", c.wantErr))
		}
	}
	return out
}
