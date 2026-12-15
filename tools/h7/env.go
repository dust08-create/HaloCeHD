package main

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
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
	BaseSHA   string // what Base resolved to
	MergeBase string // sha the diff starts from
	Head      string // sha of HEAD
	Mode      Mode
	Changes   []Change
	Clock     Clock
	Merged    bool // the checks run in the temporary merge worktree of gate --merge (the merge result, not the branch)

	notesMu sync.Mutex
	notes   map[string][]string
	stage   atomic.Pointer[buildStage]       // the build stage's result, set by the `build` check (gate_stage.go)
	pages   atomic.Pointer[[2][]pcItem]      // the page items of the release at head and at the merge base, set by `pagecost`
	cover   atomic.Pointer[map[string]int64] // statement coverage in tenths of a percent by package dir, set by `gotest`
}

// Note records a fact a check reports whatever its verdict (shown under the verdict line and in the JSON).
func (e *Env) Note(id, format string, a ...any) {
	e.notesMu.Lock()
	defer e.notesMu.Unlock()
	if e.notes == nil {
		e.notes = map[string][]string{}
	}
	e.notes[id] = append(e.notes[id], fmt.Sprintf(format, a...))
}

func (e *Env) takeNotes(id string) []string {
	e.notesMu.Lock()
	defer e.notesMu.Unlock()
	n := e.notes[id]
	delete(e.notes, id)
	return n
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
		return so, fmt.Errorf("git %s: %w: %s", strings.Join(args, " "), err, strings.TrimSpace(string(se)))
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

// ReadMany returns the content of each path, in order. In gate mode it asks one `git cat-file --batch`, not one
// process per file (a spawn costs about 80 ms on Windows).
func (e *Env) ReadMany(ctx context.Context, rels []string) ([][]byte, error) {
	out := make([][]byte, len(rels))
	if e.Mode != ModeGate {
		for i, r := range rels {
			b, err := e.Read(ctx, r)
			if err != nil {
				return nil, fmt.Errorf("read %s: %v", r, err)
			}
			out[i] = b
		}
		return out, nil
	}
	if len(rels) == 0 {
		return out, nil
	}
	var in bytes.Buffer
	for _, r := range rels {
		in.WriteString("HEAD:" + r + "\n")
	}
	so, se, err := runCmd(ctx, e.Root, in.Bytes(), "git", "cat-file", "--batch")
	if err != nil {
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		return nil, fmt.Errorf("git cat-file --batch: %v: %s", err, strings.TrimSpace(string(se)))
	}
	return parseBatch(so, rels)
}

// parseBatch reads `git cat-file --batch` output: "<sha> <type> <size>\n<size bytes>\n" per object, or "<name> missing\n".
func parseBatch(b []byte, rels []string) ([][]byte, error) {
	out := make([][]byte, len(rels))
	for i, r := range rels {
		nl := bytes.IndexByte(b, '\n')
		if nl < 0 {
			return nil, fmt.Errorf("cat-file --batch: output ends before %s", r)
		}
		f := strings.Fields(string(b[:nl]))
		if len(f) != 3 || f[1] != "blob" {
			return nil, fmt.Errorf("read %s: not a blob at HEAD (%s)", r, string(b[:nl]))
		}
		n, err := strconv.Atoi(f[2])
		if err != nil || len(b) < nl+1+n+1 {
			return nil, fmt.Errorf("cat-file --batch: bad record for %s", r)
		}
		out[i] = b[nl+1 : nl+1+n]
		b = b[nl+1+n+1:]
	}
	return out, nil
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
		if errors.Is(err, exec.ErrNotFound) {
			return nil, nil, fmt.Errorf("git is not installed or not on PATH: %w", err)
		}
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
	if mode == ModeGate {
		// a verdict from an earlier run must never outlive this one, whatever happens next
		if err := os.Remove(stampPath(e.Root, e.Head)); err != nil && !os.IsNotExist(err) {
			return nil, nil, fmt.Errorf("cannot remove the old stamp: %v", err)
		}
	}
	if e.BaseSHA, ok = rev(base); !ok {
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
