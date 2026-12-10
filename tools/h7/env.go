package main

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

// Mode says what the checks read: the working tree (author pass) or committed HEAD (merge verdict).
type Mode int

const (
	ModeCheck Mode = iota
	ModeGate
)

// Env is what a check sees: the repository, the range, the diff.
type Env struct {
	Root      string
	Base      string // the ref the author named (origin/main)
	MergeBase string // sha the diff starts from
	Head      string // sha of HEAD
	Mode      Mode
	Changes   []Change
	Clock     Clock
}

// Git runs git in the repository under ctx.
func (e *Env) Git(ctx context.Context, args ...string) ([]byte, error) {
	return gitIn(ctx, e.Root, args...)
}

func gitIn(ctx context.Context, dir string, args ...string) ([]byte, error) {
	so, se, err := runCmd(ctx, dir, nil, "git", args...)
	if err != nil {
		if ctx.Err() != nil {
			return so, ctx.Err()
		}
		return so, fmt.Errorf("git %s: %v: %s", strings.Join(args, " "), err, strings.TrimSpace(string(se)))
	}
	return so, nil
}

// Read returns the content of a path: the committed HEAD blob in gate mode, the file on disk in check mode.
func (e *Env) Read(ctx context.Context, rel string) ([]byte, error) {
	if e.Mode == ModeGate {
		return e.Git(ctx, "cat-file", "blob", "HEAD:"+rel)
	}
	return os.ReadFile(filepath.Join(e.Root, filepath.FromSlash(rel)))
}

// prepare resolves the repository, the base and the diff. A non-nil refusal report means h7 did not start.
// A non-nil err is a tool problem (git missing).
func prepare(ctx context.Context, dir, base string, mode Mode, clk Clock) (*Env, *Report, error) {
	name := "check"
	if mode == ModeGate {
		name = "gate"
	}
	refuse := func(format string, a ...any) (*Env, *Report, error) {
		return nil, &Report{Command: name, Verdict: VRefused, Message: fmt.Sprintf(format, a...)}, nil
	}
	if dir == "" {
		dir = "."
	}
	top, err := gitIn(ctx, dir, "rev-parse", "--show-toplevel")
	if err != nil {
		return refuse("not inside a git repository (%v)", err)
	}
	e := &Env{Root: strings.TrimSpace(string(top)), Base: base, Mode: mode, Clock: clk}
	rev := func(r string) (string, bool) {
		o, err := e.Git(ctx, "rev-parse", "--verify", "--quiet", r+"^{commit}")
		return strings.TrimSpace(string(o)), err == nil
	}
	var ok bool
	if e.Head, ok = rev("HEAD"); !ok {
		return refuse("HEAD does not resolve to a commit")
	}
	if _, ok = rev(base); !ok {
		return refuse("base %q does not resolve; run `git fetch origin` or pass --base REF", base)
	}
	mb, err := e.Git(ctx, "merge-base", base, "HEAD")
	if err != nil {
		return refuse("no merge base between %s and HEAD: %v", base, err)
	}
	e.MergeBase = strings.TrimSpace(string(mb))
	if mode == ModeGate {
		st, err := e.Git(ctx, "status", "--porcelain", "--untracked-files=no")
		if err != nil {
			return nil, nil, err
		}
		if s := strings.TrimSpace(string(st)); s != "" {
			first := strings.SplitN(s, "\n", 2)[0]
			return refuse("tracked files are modified (%s ...); the gate judges committed HEAD: commit or stash, then rerun", strings.TrimSpace(first))
		}
		d, err := e.Git(ctx, "diff", "--name-status", "-z", "-M", e.MergeBase, "HEAD")
		if err != nil {
			return nil, nil, err
		}
		if e.Changes, err = parseNameStatus(d); err != nil {
			return nil, nil, err
		}
		return e, nil, nil
	}
	d, err := e.Git(ctx, "diff", "--name-status", "-z", "-M", e.MergeBase)
	if err != nil {
		return nil, nil, err
	}
	if e.Changes, err = parseNameStatus(d); err != nil {
		return nil, nil, err
	}
	u, err := e.Git(ctx, "ls-files", "--others", "--exclude-standard", "-z")
	if err != nil {
		return nil, nil, err
	}
	for _, p := range strings.Split(strings.TrimRight(string(u), "\x00"), "\x00") {
		if p != "" {
			e.Changes = append(e.Changes, Change{Status: 'A', Path: p})
		}
	}
	return e, nil, nil
}
