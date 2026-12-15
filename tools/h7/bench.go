package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
)

// The gate's own CPU time is a ratchet row (#913, D-proc-263): `h7 gate --bench` runs every check three times on the tree (no
// diff, so gotest runs nothing; the builds come from the cache) and prints the best CPU time in ms; when a change touches
// tools/h7 or tools/ratchet, the budget stage builds the h7 of the merge base and the h7 of head, runs both on the same tree and
// feeds the two values (milliseconds) to the row tools/h7/bench. No change there: not judged.
// The same branch binary builds the head images when the build code differs from the merge base's, so a build-code change is
// judged by its own output and not by the older code of the h7 that runs the gate.

const (
	benchKey  = "tools/h7/bench"
	benchRuns = 3
)

// benchOf is the best of benchRuns CPU times, in ms, of `exe check --all --base HEAD` on the tree in root: every check runs, the
// diff is empty so gotest runs nothing, the builds come from the cache. The whole process tree is counted (h7 itself and its
// children), so a binary without a --bench flag (the merge base's) is measured the same way as head's. A FAIL (exit 1) still did the work.
func benchOf(ctx context.Context, root, exe string) (best int64, err error) {
	for range benchRuns {
		m := &cpuMeter{}
		_, se, err := runCmd(withMeter(ctx, m), root, nil, exe, "check", "--all", "--base", "HEAD", "-C", root)
		var x *exec.ExitError
		if err != nil && !(errors.As(err, &x) && x.ExitCode() == ExitFail) {
			return 0, fmt.Errorf("%s check --all: %v %s", filepath.Base(exe), err, firstLines(string(se), 3))
		}
		if ms := m.ns.Load() / 1e6; best == 0 || ms < best {
			best = ms
		}
	}
	return best, nil
}

func init() { measurers = append(measurers, measureBench) }

// benchWanted: a Go file of h7 or its ratchet differs between the merge base and head.
func benchWanted(ctx context.Context, e *Env) bool {
	out, err := e.Git(ctx, "diff", "--name-only", e.MergeBase, "HEAD", "--", "tools/h7", "tools/ratchet")
	return err == nil && strings.Contains(string(out), ".go")
}

var h7Exes sync.Map // tools tree id -> *h7Exe

type h7Exe struct {
	once sync.Once
	path string
	err  error
}

// h7At is the h7 of rev's committed tools tree (the merge base's, or head's), built once per run and per tree: a file in the
// temp folder.
func h7At(ctx context.Context, e *Env, rev string) (string, error) {
	id, ok := gitLine(ctx, e.Root, "rev-parse", rev+":tools")
	if !ok {
		return "", fmt.Errorf("the tools tree of %s is unknown", rev)
	}
	v, _ := h7Exes.LoadOrStore(id, &h7Exe{path: filepath.Join(os.TempDir(), "h7-"+id[:12]+".exe")})
	b := v.(*h7Exe)
	b.once.Do(func() {
		if fileExists(b.path) {
			return
		}
		prog, env := goTool(e.Root)
		tmp, err := os.MkdirTemp("", "h7-src-")
		switch {
		case prog == "":
			b.err = errors.New("no Go toolchain: put go on PATH or keep toolchain/go/bin in the project folder")
		case err != nil:
			b.err = err
		default:
			defer os.RemoveAll(tmp)
			if b.err = e.extractPaths(ctx, rev, tmp, "tools", "go.mod"); b.err == nil {
				if out, err := runGo(ctx, tmp, prog, env, "build", "-trimpath", "-o", b.path, "./tools/h7"); err != nil {
					b.err = fmt.Errorf("go build ./tools/h7: %v: %s", err, firstLines(string(out), 6))
				}
			}
		}
	})
	return b.path, b.err
}

// measureBench fills the row when h7 changed: the base's and the head's own binary on the same tree.
func measureBench(ctx context.Context, e *Env, m *vals) error {
	if !benchWanted(ctx, e) {
		return nil
	}
	var v [2]int64 // the merge base's, head's
	for i, rev := range []string{e.MergeBase, "HEAD"} {
		exe, err := h7At(ctx, e, rev)
		if err == nil {
			v[i], err = benchOf(ctx, e.Root, exe)
		}
		if err != nil {
			return fmt.Errorf("%w: the h7 of %s: %v", errNoBase, rev, err)
		}
	}
	m.base[benchKey], m.head[benchKey], m.added[benchKey] = v[0], v[1], v[0]
	return nil
}

// delegateBuild builds the head flavour fb with the h7 of the branch and reads it from the cache the branch's h7 filled: the
// running h7 may carry older build code (#913). A build that cannot be cached cannot be judged this way.
func delegateBuild(ctx context.Context, e *Env, fb *flavBuild, cache *buildCache, key string) (*artifacts, error) {
	if cache == nil || key == "" {
		return nil, errors.New("the build code changed and the build cache is off: the head cannot be built by its own h7")
	}
	exe, err := h7At(ctx, e, "HEAD")
	if err != nil {
		return nil, err
	}
	dir, err := os.MkdirTemp("", "h7-delegate-")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(dir)
	if _, se, err := runCmd(ctx, e.Root, nil, exe, "build", fb.sp.tag, "--flavour", fb.Name, "--root", e.Root, "--out", filepath.Join(dir, "x.xbe")); err != nil {
		return nil, fmt.Errorf("the h7 of the branch: %v: %s", err, errorLines(string(se), 4))
	}
	if a := cache.get(key); a != nil {
		return a, nil
	}
	return nil, errors.New("the h7 of the branch left no cache entry")
}
