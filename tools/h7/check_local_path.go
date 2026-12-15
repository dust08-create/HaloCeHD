package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	_ "embed"
	"encoding/hex"
	"fmt"
	"regexp"
	"runtime"
	"slices"
	"strings"
	"sync"
)

// local_path (#9): the repo is public, so a changed text file must not hold a local user folder (C:\Users\NAME,
// C:/Users/NAME, /c/Users/NAME, /mnt/c/Users/NAME, /home/NAME, /Users/NAME) or the owner's user name. A folder is
// fine when NAME is a placeholder (USER, me, public, ...). The user name itself is held as a SHA-256 in
// data/user_names.deny, like the email allowlist, and compared with every word. History is not rewritten.

//go:embed data/user_names.deny
var userNameDeny string

var localPathRe = regexp.MustCompile(`(?i)(?:\b[a-z]:[\\/]+(?:users)|/[a-z]/users|/mnt/[a-z]/users|(?:^|[\s"'=(])/(?:users|home))[\\/]+([^\\/\s"'<>|:*?$%{}()\[\],;]+)`)

var placeholderUsers = map[string]bool{"user": true, "users": true, "me": true, "you": true, "name": true, "username": true,
	"public": true, "default": true, "all": true, "x": true, "foo": true, "agent": true, "runner": true, "claude": true, "owner": true, "$user": true}

var wordRe = regexp.MustCompile(`[A-Za-z0-9_]+`)

func init() {
	registerCheck(&Check{
		ID:        "local_path",
		Core:      true,
		Short:     "no local user folder or owner user name in a changed text file",
		Rule:      "#9",
		Always:    true,
		AlwaysWhy: "judges the content of every changed file, whatever its name",
		Run:       checkLocalPath,
	})
}

func nameDigest(w string) string {
	h := sha256.Sum256([]byte(strings.ToLower(w)))
	return hex.EncodeToString(h[:])
}

// localPathHits returns, per offending line, a description that never repeats the user name.
func localPathHits(body []byte, denyText string) (lines []int, kinds []string) {
	return localPathHitsWith(body, parseAllow(denyText), map[string]bool{})
}

// localPathHitsWith is localPathHits with the deny set parsed once and a per-worker memo of word -> denied (the words of a
// tree repeat a lot; a SHA-256 per word occurrence was most of the check's time, #818).
func localPathHitsWith(body []byte, deny map[string]bool, memo map[string]bool) (lines []int, kinds []string) {
	if bytes.IndexByte(body[:min(len(body), 8000)], 0) >= 0 {
		return nil, nil // binary
	}
	// every folder form needs "users" or "home" in the line: skip the regex for a file that has neither
	low := bytes.ToLower(body)
	mayPath := bytes.Contains(low, []byte("users")) || bytes.Contains(low, []byte("home"))
	for i, l := range strings.Split(string(body), "\n") {
		hit := ""
		for _, m := range func() [][]string {
			if !mayPath {
				return nil
			}
			return localPathRe.FindAllStringSubmatch(l, -1)
		}() {
			if !placeholderUsers[strings.ToLower(m[1])] {
				hit = "a local user folder"
			}
		}
		if hit == "" && len(deny) > 0 {
			for _, w := range wordRe.FindAllString(l, -1) {
				d, ok := memo[w]
				if !ok {
					d = deny[nameDigest(w)]
					memo[w] = d
				}
				if d {
					hit = "the owner's user name"
					break
				}
			}
		}
		if hit != "" {
			lines, kinds = append(lines, i+1), append(kinds, hit)
		}
	}
	return
}

func checkLocalPath(ctx context.Context, e *Env) ([]Finding, error) {
	paths, err := gatePaths(ctx, e)
	if err != nil {
		return nil, err
	}
	bodies, err := e.ReadMany(ctx, paths)
	if err != nil {
		return nil, err
	}
	deny := parseAllow(userNameDeny)
	type hit struct {
		lines []int
		kinds []string
	}
	hits := make([]hit, len(bodies))
	workers := min(runtime.NumCPU(), 8)
	var wg sync.WaitGroup
	for w := 0; w < workers; w++ {
		wg.Add(1)
		go func(w int) {
			defer wg.Done()
			memo := map[string]bool{}
			for i := w; i < len(bodies); i += workers {
				hits[i].lines, hits[i].kinds = localPathHitsWith(bodies[i], deny, memo)
			}
		}(w)
	}
	wg.Wait()
	var out []Finding
	for i, h := range hits {
		if len(h.lines) > 0 {
			out = append(out, Finding{
				File: paths[i], Line: h.lines[0], Rule: "local_path",
				Msg: fmt.Sprintf("%d line(s) hold a local user path or the owner's user name; first: %s", len(h.lines), h.kinds[0]),
				Fix: "replace it with a placeholder such as C:/Users/USER/... (the repo is public), then rerun h7 check local_path",
			})
		}
	}
	return out, nil
}

// gatePaths is what a whole-tree check judges: every committed path in the gate (the merge verdict sweeps the whole tree), else the changed paths that still exist.
func gatePaths(ctx context.Context, e *Env) (paths []string, err error) {
	if e.Mode != ModeGate {
		for _, ch := range e.Changes {
			if ch.Status != 'D' {
				paths = append(paths, ch.Path)
			}
		}
		return
	}
	ls, err := e.Git(ctx, "ls-tree", "-r", "-z", "--name-only", "HEAD")
	return slices.DeleteFunc(strings.Split(string(ls), "\x00"), func(p string) bool { return p == "" }), err
}
